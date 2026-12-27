"""Authenticated external evaluation, human review, paper evidence and durable source reads."""

from contextlib import closing
from http.client import HTTPConnection
import json
import hashlib
import time
import unittest
from unittest.mock import patch

import test_workcell_entry as fixture
from dozo.model_arena import imports as arena_imports, jobs as arena_jobs


class ArenaExchangeTest(unittest.TestCase):
    setUp = fixture.WorkcellEntryTest.setUp
    call = fixture.WorkcellEntryTest.call

    def prepare(self):
        a = self.research.accounts
        a.manage(
            "admin",
            {"action": "create_workspace", "id": "bench", "name": "Arena tests"},
        )
        a.manage(
            "admin",
            {
                "action": "create_account",
                "user": "curator",
                "password": "temporary test password",
            },
        )
        self.grant("editor")
        self.curator = a.sign_in("curator", "temporary test password")["token"]
        a.select_workspace(self.curator, "bench")
        a.select_workspace(self.admin, "bench")

    def grant(self, role):
        self.research.accounts.manage(
            "admin",
            {
                "action": "grant_workspace",
                "id": "bench",
                "subject_type": "user",
                "subject": "curator",
                "role": role,
            },
        )

    def browser(self, path, data=None, token=None, expected=200):
        status, _, raw = self.call(
            self.research,
            "/api/arena/imports/" + path,
            "GET" if data is None else "POST",
            token=token or self.curator,
            headers={"X-Workcell-Action": "arena", "X-Dozo-Workspace": "bench"},
            data=data,
        )
        self.assertEqual(status, expected, "Unexpected credential response" if path == "credentials/issue" else raw)
        return json.loads(raw)

    def test_issue_retry_reconciles_once_without_returning_the_secret(self):
        self.prepare()
        body = {"request_id": "1" * 32, "name": "offline evaluator"}
        path = "credentials/issue"
        first = self.browser(path, body, expected=201)
        retry = self.browser(path, body)
        self.assertEqual(retry["id"], first["id"])
        self.assertTrue(retry["already_issued"])
        self.assertNotIn("token", retry)
        self.assertEqual(len(self.browser("credentials")["credentials"]), 1)
        self.browser(path, {**body, "name": "another label"}, expected=400)
        self.browser(path, {**body, "request_id": "not-an-id"}, expected=400)
        second = self.browser(path, body, token=self.admin, expected=201)
        self.assertNotEqual(second["id"], first["id"])
        self.browser("credentials/revoke", {"id": first["id"]})
        self.browser(path, {"name": "clear retired rows"}, expected=201)
        self.assertTrue(self.browser(path, body)["revoked"])
        self.grant("viewer")
        self.browser(path, body, expected=403)

    def raw(self, path, method="GET", data=None, headers=None):
        with closing(HTTPConnection(*self.research.server_address, timeout=8)) as conn:
            conn.request(method, path, body=data, headers=headers or {})
            res = conn.getresponse()
            return res.status, res.read()

    def api(self, path, bearer, data=None, expected=200, **extra):
        status, raw = self.raw(
            "/api/v1/arena/" + path,
            "POST" if data is not None else "GET",
            data,
            {
                "Authorization": "Bearer " + bearer,
                "Content-Type": "application/json",
                **extra,
            },
        )
        self.assertEqual(status, expected, raw)
        return json.loads(raw)

    def wait_job(self, key):
        for _ in range(100):
            j = self.browser("jobs/" + key)
            if j["state"] not in ("reading", "queued"):
                return j
            time.sleep(0.04)
        self.fail("Source read did not finish")

    def test_external_run_review_persistence_revocation_and_deduplication(self):
        self.prepare()
        token = self.browser(
            "credentials/issue", {"name": "test runner"}, expected=201
        )["token"]
        self.assertNotIn(token, json.dumps(self.browser("credentials")))
        catalog = self.api("protocols", token)
        p = catalog["evaluation_runs"]["libero-spatial-smoke"]
        model = "pi05"
        common = dict(
            schema_version=1,
            model_id=model,
            checkpoint_revision="test-checkpoint",
            checkpoint_sha256="a" * 64,
            evaluator_revision="b" * 64,
            protocol_sha256=p["protocol_sha256"],
        )
        episodes = [
            {
                "task": t,
                "seed": p["seed"],
                "initial_state": i,
                "outcome": ("success" if t == p["tasks"][0] else "timeout"),
            }
            for t in p["tasks"]
            for i in p["initial_states"]
        ]
        evidence = {
            **common,
            "environment_revision": p["environment_revision"],
            "episodes": episodes,
        }

        def upload(e):
            return self.api("artifacts", token, json.dumps(e).encode(), expected=201)[
                "sha256"
            ]

        sha = upload(evidence)
        body = {
            **common,
            "kind": "evaluation_run",
            "protocol_id": "libero-spatial-smoke",
            "artifact_sha256": sha,
        }

        def submit(payload=body, key="case-1", code=202):
            return self.api(
                "submissions",
                token,
                json.dumps(payload).encode(),
                expected=code,
                **{"Idempotency-Key": key},
            )

        r = submit()
        self.assertEqual(
            (
                r["state"],
                r["measurement"]["successes"],
                r["measurement"]["episodes"],
                r["measurement"]["value"],
            ),
            ("pending_review", 1, 2, 50),
        )
        self.assertEqual(submit()["id"], r["id"])
        # The workspace is asked to review once, even when the evaluator retries.
        from dozo.core.notifications import Notifications
        reviews = Notifications(self.root).listing("reviewer", ["bench"], False, "reviews")["items"]
        self.assertEqual([(n["kind"], n["resource"]["id"]) for n in reviews], [("review", r["id"])])
        self.assertTrue(reviews[0]["title"].startswith("Review requested · "))
        submit({**body, "checkpoint_revision": "other"}, code=409)
        submit({**body, "rank": 1}, key="bad", code=400)
        submit(
            {**body, "artifact_sha256": upload({**evidence, "episodes": episodes[:1]})},
            key="bad",
            code=400,
        )
        submit(
            {
                **body,
                "artifact_sha256": upload(
                    {**evidence, "episodes": [episodes[0], episodes[0]]}
                ),
            },
            key="bad",
            code=400,
        )
        submit({**body, "protocol_sha256": "c" * 64}, key="bad", code=400)
        self.assertFalse(arena_imports.boards(self.root, "bench"))
        b = self.browser(
            "submissions/review",
            {
                "id": r["id"],
                "decision": "accept",
                "note": "Artifacts and trials checked.",
            },
            token=self.admin,
        )
        self.assertEqual(b["state"], "accepted")
        published = arena_imports.boards(self.root, "bench")[0]
        self.assertEqual(
            (
                published["id"],
                published["submission_kind"],
                published["rows"][0]["receipt"],
            ),
            (b["board_id"], "evaluation_run", r["id"]),
        )
        self.assertIsNone(published["rows"][0]["model"])
        self.assertEqual(self.api("submissions/" + r["id"], token)["reviewer"], "admin")
        self.assertEqual(
            self.browser("submissions")["submissions"][0]["board_id"], published["id"]
        )
        self.browser(
            "remove",
            {"id": published["id"], "revision": published["revision"]},
            expected=400,
        )
        self.browser(
            "submissions/review",
            {"id": r["id"], "decision": "reject", "note": "duplicate"},
            expected=409,
        )
        self.grant("viewer")
        self.api("protocols", token, expected=403)
        self.browser("credentials/issue", {"name": "new"}, expected=403)
        self.assertEqual(
            self.browser("submissions")["submissions"][0]["state"], "accepted"
        )
        self.research.accounts.manage("admin", {"action": "create_workspace", "id": "other", "name": "Other workspace"})
        self.research.accounts.select_workspace(self.admin, "other")
        st, _, _ = self.call(
            self.research,
            "/api/arena/imports/submissions/" + r["id"] + "/evidence",
            token=self.admin,
        )
        self.assertEqual(st, 404)
        self.grant("editor")
        key = self.browser("credentials")["credentials"][0]["id"]
        self.browser("credentials/revoke", {"id": key})
        self.api("protocols", token, expected=401)

    def test_uploaded_paper_without_tables_and_recovery(self):
        self.prepare()
        import pymupdf

        with pymupdf.open() as pdf:
            pdf.new_page().insert_text(
                (50, 50), "A test research paper without a table"
            )
            raw = pdf.tobytes()
        with patch.object(arena_jobs, "kick"):
            status, resp = self.raw(
                "/api/arena/imports/jobs/upload",
                "POST",
                raw,
                {
                    "Content-Type": "application/pdf",
                    "X-Dozo-Workspace": "bench",
                    "X-Workcell-Action": "arena",
                    "Origin": "http://127.0.0.1:" + str(self.research.server_port),
                    "Cookie": "dozo_session=" + self.curator,
                    "X-Arena-Source": "https://example.org/paper.pdf",
                },
            )
        self.assertEqual(status, 202, resp)
        key = json.loads(resp)["id"]
        with arena_imports._db(self.root) as db:
            db.execute("UPDATE import_jobs SET state='reading' WHERE id=?", (key,))
        arena_jobs.kick(self.root)
        self.assertEqual(self.wait_job(key)["state"], "reference_only")
        body = {"job_id": key, "title": "Citation only"}
        saved = self.browser("papers/save", body)
        self.assertEqual(saved, self.browser("papers/save", body))
        self.assertEqual(
            self.browser("papers")["papers"][0]["sha"], hashlib.sha256(raw).hexdigest()
        )
        status, headers, content = self.call(
            self.research,
            "/api/arena/imports/papers/" + saved["id"] + "/evidence",
            token=self.curator,
        )
        self.assertEqual((status, content), (200, raw))
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertFalse(arena_imports.boards(self.root, "bench"))

    def test_source_switch_uses_identical_bytes_and_claim_keeps_evidence(self):
        self.prepare()
        html = (
            "<html>"
            + "".join(
                f"<table><caption>{n}</caption><tr><th>Model</th><th>Score</th></tr><tr><td>Method A</td><td>{i}</td></tr></table>"
                for i, n in enumerate(("Table A", "Table B"), 1)
            )
            + "</html>"
        )
        with patch.object(
            arena_imports, "_fetch", return_value=html.encode()
        ) as network:
            job = self.browser(
                "jobs", {"source_url": "https://example.org/paper"}, expected=202
            )
            first = self.wait_job(job["id"])["preview"]
            self.browser("jobs/table", {"id": job["id"], "table": 1}, expected=202)
            second = self.wait_job(job["id"])["preview"]
        self.assertEqual(network.call_count, 1)
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(second["document"]["table"], 1)
        add = dict(
            preview_id=job["id"],
            label="Table B",
            metric="Score",
            protocol="Test protocols",
            unit="points",
            higher_is_better=True,
            model_column="Model",
            score_column="Score",
            mapping={},
            table=1,
        )
        board = self.browser("save", add)
        self.assertEqual(board["table_locator"]["caption"], "Table B")
        with patch.object(
            arena_imports,
            "_fetch",
            return_value=html.replace("Table B", "Other table").encode(),
        ):
            self.browser(
                "refresh",
                {"id": board["id"], "revision": board["revision"]},
                expected=400,
            )
        token = self.browser(
            "credentials/issue", {"name": "paper agent"}, expected=201
        )["token"]
        art = self.api(
            "artifacts",
            token,
            html.encode(),
            expected=201,
            **{"Content-Type": "text/html"},
        )
        claim = dict(
            schema_version=1,
            kind="published_claim",
            model_id="pi05",
            benchmark_id="libero",
            suite_id="spatial",
            source_url="https://example.org/paper",
            artifact_sha256=art["sha256"],
            protocol="Reported protocol",
            checkpoint_revision="test variant",
            value=2,
            locator="Table B, Method A, Score",
        )
        receipt = self.api(
            "submissions",
            token,
            json.dumps(claim),
            expected=202,
            **{"Idempotency-Key": "paper1"},
        )
        self.browser(
            "submissions/review",
            {
                "id": receipt["id"],
                "decision": "reject",
                "note": "Wrong checkpoint association.",
            },
        )
        self.assertEqual(len(arena_imports.boards(self.root, "bench")), 1)

    def test_the_inbox_names_accepted_results_of_the_same_weights_under_another_label(self):
        self.prepare()
        token = self.browser("credentials/issue", {"name": "test runner"}, expected=201)["token"]
        protocol = self.api("protocols", token)["evaluation_runs"]["libero-spatial-smoke"]

        def submit(label, sha, wins):
            common = dict(schema_version=1, model_id="pi05", checkpoint_revision=label, checkpoint_sha256=sha * 64,
                          evaluator_revision="b" * 64, protocol_sha256=protocol["protocol_sha256"])
            trials = [(t, i) for t in protocol["tasks"] for i in protocol["initial_states"]]
            episodes = [dict(task=t, seed=protocol["seed"], initial_state=i, outcome="success" if n < wins else "failure")
                        for n, (t, i) in enumerate(trials)]
            raw = json.dumps({**common, "environment_revision": protocol["environment_revision"], "episodes": episodes})
            artifact = self.api("artifacts", token, raw.encode(), expected=201)["sha256"]
            return self.api("submissions", token, json.dumps({**common, "kind": "evaluation_run", "protocol_id": "libero-spatial-smoke",
                            "artifact_sha256": artifact}), expected=202, **{"Idempotency-Key": f"{label[-1]}-{sha}-{wins}"})["id"]

        def review(key, decision):
            self.browser("submissions/review", {"id": key, "decision": decision, "note": "Checked"})

        def inbox():
            return {r["id"]: r.get("same_weights") for r in self.browser("submissions")["submissions"]}

        first = submit("run 1", "a", 1)
        self.assertEqual(inbox(), {first: []})
        review(first, "accept")
        again, relabelled, rejected, other = submit("run 1", "a", 2), submit("run 2", "a", 2), submit("run 3", "a", 0), submit("run 2", "c", 1)
        review(rejected, "reject")
        found = inbox()
        [match] = found[relabelled]
        self.assertEqual((match["id"], match["checkpoint_revision"], match["value"], match["unit"]), (first, "run 1", 50, "%"))
        self.assertIn("external", match["label"])
        # Its own label, a rejected result and other weights are not a match.
        self.assertEqual((found[first], found[again], found[other]), ([], [], []))
        # The archived record of the board and the receipt of the evaluator keep their format.
        self.assertNotIn("same_weights", self.api("submissions/" + relabelled, token))

    def test_only_evidence_in_use_counts_and_unused_uploads_expire(self):
        self.prepare()
        token = self.browser("credentials/issue", {"name": "paper agent"}, expected=201)["token"]
        settings = {**arena_imports.settings(), "agent_artifacts_per_workspace": 2}

        def upload(text, expected=201):
            return self.api("artifacts", token, text.encode(), expected=expected, **{"Content-Type": "text/plain"})

        def claim(text, expected=202):
            body = dict(schema_version=1, kind="published_claim", model_id="pi05", benchmark_id="libero", suite_id="spatial",
                        source_url="https://example.org/paper", artifact_sha256=hashlib.sha256(text.encode()).hexdigest(),
                        protocol="Reported protocol", checkpoint_revision=text, value=2, locator="Table B")
            return self.api("submissions", token, json.dumps(body), expected=expected, **{"Idempotency-Key": text})

        def stored():
            with arena_imports._db(self.root) as db:
                return {row[0].decode() for row in db.execute("SELECT raw FROM agent_artifacts WHERE workspace='bench'")}

        with patch.object(arena_imports, "settings", return_value=settings):
            for name in ("first", "second", "third", "abandoned"):
                upload(name)
            first = claim("first")
            claim("second")
            for refused in (claim("third", 400), upload("fourth", 400)):
                self.assertIn("agent_artifacts_per_workspace", refused["error"])
                self.assertIn("configs/model_arena/imports.json", refused["error"])
            # A rejected submission gives its place back and keeps its evidence.
            self.browser("submissions/review", {"id": first["id"], "decision": "reject", "note": "Wrong table"})
            claim("third")
            self.assertEqual(stored(), {"first", "second", "third", "abandoned"})
            old = time.time() - 3600 * settings["agent_artifact_expiry_hours"] - 1
            with arena_imports._db(self.root) as db:
                db.execute("UPDATE agent_artifact_uploads SET at=?", (old,))
                # An upload of an earlier release has no recorded time. Its retention starts now.
                db.execute("DELETE FROM agent_artifact_uploads WHERE sha=?", (hashlib.sha256(b"abandoned").hexdigest(),))
            upload("fifth", 400)
            self.assertEqual(stored(), {"first", "second", "third", "abandoned"})
            with arena_imports._db(self.root) as db:
                db.execute("UPDATE agent_artifact_uploads SET at=?", (old,))
            upload("fifth", 400)
            # The evidence of every submission stays, also of a rejected one.
            self.assertEqual(stored(), {"first", "second", "third"})

