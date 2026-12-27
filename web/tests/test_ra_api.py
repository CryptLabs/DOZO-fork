"""Research assistant over the authenticated gateway: members chat, editors set keys and workspace
settings, keys never come back, and conversations stay with their account and workspace."""
import json
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_workcell_entry as fixture


def start_with_providers_on(test):
    """Start from a workspace that turned on the providers these tests use. Providers now ship off."""
    from dozo.assistant import store
    defaults = store.profile()["workspace_defaults"]["providers"]
    for name in ("anthropic", "openai", "flock", "claude-code", "codex"):
        patcher = patch.dict(defaults[name], {"enabled": True})
        patcher.start()
        test.addCleanup(patcher.stop)


class AssistantGatewayTest(unittest.TestCase):
    setUp = fixture.WorkcellEntryTest.setUp
    call = fixture.WorkcellEntryTest.call

    def request(self, suffix, token, data=None, workspace="bench", headers=None):
        status, _, body = self.call(self.research, "/api/ra/" + suffix, "GET" if data is None else "POST", token=token, data=data,
                                    headers={"X-Workcell-Action": "assistant", "X-Dozo-Workspace": workspace, **(headers or {})})
        return status, json.loads(body or b"{}")

    def test_partial_sends_only_the_rest(self):
        import ra_api
        turn = SimpleNamespace(partial={"seq": 3, "text": "🚀"*1000, "thinking": "abc"})
        self.assertEqual(ra_api._partial(turn, "3:900:2"),
                         {"seq": 3, "text": "🚀"*100, "thinking": "c", "text_from": 900, "thinking_from": 2})

    def test_partial_restarts_with_a_new_segment(self):
        import ra_api
        turn = SimpleNamespace(partial={"seq": 3, "text": "abc", "thinking": "ok"})
        for cursor in ("2:2:1", "3:4:1", "3:2:9", "x:y:z"):
            self.assertEqual(ra_api._partial(turn, cursor), ra_api._partial(turn, None))

    def test_partial_without_the_parameter_is_complete(self):
        import ra_api
        turn = SimpleNamespace(partial={"seq": 3, "text": "abc", "thinking": "ok"})
        self.assertEqual(ra_api._partial(turn, None), {**turn.partial, "text_from": 0, "thinking_from": 0})

    def test_streamed_reply_transfers_less_than_twice_its_length(self):
        import ra_api
        turn = SimpleNamespace(partial={"seq": 0, "text": "", "thinking": ""})
        total = transferred = 0
        for _ in range(240):
            turn.partial["text"] += "a"*100
            part = ra_api._partial(turn, f"0:{total}:0")
            total += len(part["text"])
            transferred += len(json.dumps(part))
        self.assertEqual(total, 24000)
        self.assertLess(transferred, 48000)

    def _private_data(self, workspace):
        from dozo.assistant import conversations, store
        self.research.accounts.manage("admin", {"action": "create_workspace", "id": workspace, "name": workspace})
        conversations.create(self.root, "alice", workspace, "Private", "window")
        store.set_key(self.root, "alice", workspace, "openai", "test-only")
        return conversations._folder(self.root, "alice", workspace)

    def test_deleted_workspace_forgets_assistant_data(self):
        from dozo.assistant import store
        private = self._private_data("bench")
        self.research.accounts.manage("admin", {"action": "delete_workspace", "id": "bench"})
        self.assertFalse(private.exists())
        self.assertNotIn("bench", store._read_keys(self.root))

    def test_deleted_account_forgets_assistant_data(self):
        from dozo.assistant import store
        accounts = self.research.accounts
        accounts.manage("admin", {"action": "create_account", "user": "alice", "password": "temporary test password"})
        private = self._private_data("bench")
        accounts.manage("admin", {"action": "delete_account", "user": "alice"})
        self.assertFalse(private.exists())
        self.assertNotIn("openai", store._read_keys(self.root)["bench"])

    def test_rollback_directory_enqueues_both_deletions_in_the_original_transaction(self):
        from dozo.assistant import store
        start_with_providers_on(self)
        accounts = self.research.accounts
        accounts.manage("admin", {"action": "create_account", "user": "alice", "password": "temporary test password"})
        self._private_data("bench")
        self._private_data("removed")
        store.set_key(self.root, "admin", "removed", "anthropic", "old-workspace-key")
        store.set_key(self.root, "admin", "bench", "anthropic", "active-key")
        # Earlier releases only write these two directory updates. Neither calls the new cleanup code.
        for commit in (False, True):
            with accounts.transaction() as db:
                self.assertFalse(db.execute("SELECT 1 FROM assistant_cleanup").fetchone())
                db.execute("UPDATE accounts SET enabled=0,admin=0,deleted=1 WHERE user='alice'")
                db.execute("UPDATE workspaces SET deleted=1 WHERE id='removed'")
                self.assertEqual(set(map(tuple, db.execute("SELECT * FROM assistant_cleanup"))),
                                 {("account", "alice"), ("workspace", "removed")})
                if not commit:
                    db.rollback()
        upgraded = type(accounts)(self.root)
        with patch.object(store.model_catalog, "fetch", return_value=[]) as fetch:
            store.refresh_due_catalogs(self.root, threading.Event(), upgraded.cleanup_assistant())
        self.assertEqual([call.args[:2] for call in fetch.call_args_list], [("anthropic", "active-key")])
        self.assertEqual(set(store._read_keys(self.root)), {"bench"})

    def test_reissued_admin_waits_for_cleanup_and_keeps_new_credentials(self):
        from dozo.assistant import store
        accounts = self.research.accounts
        self._private_data("bench")
        store.set_key(self.root, "admin", "bench", "anthropic", "retired-secret")
        with accounts.transaction() as db:
            db.execute("UPDATE accounts SET deleted=1,enabled=0 WHERE user='admin'")
        self.assertTrue(accounts.provision_deployment_admin())
        accounts.set_password("admin", "new temporary password")
        token = accounts.sign_in("admin", "new temporary password")["token"]
        accounts.select_workspace(token, "bench")
        new_key = {"provider": "anthropic", "key": "current-secret"}
        with patch.object(store.model_catalog, "fetch", return_value=[]) as fetch:
            self.assertEqual(self.request("sessions", token)[0], 503)
            self.assertEqual(self.request("keys", token, new_key)[0], 503)
            fetch.assert_not_called()
            accounts.cleanup_assistant()
            self.assertIsNone(store.provider_key(self.root, "bench", "anthropic"))
            self.assertEqual(self.request("keys", token, new_key)[0], 200)
        # A stale worker and a one-time upgrade must both spare the new identity.
        accounts._retire_assistant_data("account", "admin")
        with accounts.transaction() as db:
            db.execute("DELETE FROM metadata WHERE id='assistant-cleanup-v2'")
        type(accounts)(self.root).cleanup_assistant()
        self.assertEqual(store.provider_key(self.root, "bench", "anthropic"), "current-secret")

    def test_pending_retirement_rejects_manual_refresh_turn_and_local_probe_but_permits_rotation(self):
        from dozo.assistant import store
        start_with_providers_on(self)
        accounts = self.research.accounts
        accounts.manage("admin", {"action": "create_account", "user": "alice", "password": "temporary test password"})
        self._private_data("bench")
        accounts.select_workspace(self.admin, "bench")
        store.set_key(self.root, "alice", "bench", "anthropic", "old-secret")
        store.set_key(self.root, "alice", "bench", "local", "old-local")
        sid = self.request("sessions", self.admin, {"title": "Question"})[1]["id"]
        with patch.object(store, "forget", side_effect=OSError("cannot erase")), self.assertLogs():
            accounts.manage("admin", {"action": "delete_account", "user": "alice"})
        with patch.object(store.model_catalog, "fetch", return_value=[]) as fetch, patch("ra_api.runner.start") as start, \
                patch("ra_api.local_servers._cached") as probe, patch.dict(os.environ, {"DOZO_RA_FAUX": "1"}):
            body = {"provider": "anthropic"}
            self.assertEqual(self.request("models/refresh", self.admin, body)[0], 400)
            self.assertEqual(self.request("keys", self.admin, dict(body, key="old-secret"))[0], 400)
            self.assertEqual(self.request(f"sessions/{sid}/turns", self.admin, {"text": "Hello"})[0], 400)
            self.assertEqual(self.request("sources?kind=local", self.admin)[0], 400)
            probe.assert_not_called()
            fetch.assert_not_called()
            start.assert_not_called()
            self.assertEqual(self.request("keys", self.admin, dict(body, key="replacement"))[0], 200)
            self.assertEqual(fetch.call_args.args[:2], ("anthropic", "replacement"))
        accounts.cleanup_assistant()
        self.assertEqual(store.provider_key(self.root, "bench", "anthropic"), "replacement")

    def test_retirement_of_another_key_owner_after_discovery_stops_turn_registration(self):
        import ra_api
        from dozo.assistant import store
        start_with_providers_on(self)
        accounts = self.research.accounts
        accounts.manage("admin", {"action": "create_account", "user": "alice", "password": "temporary test password"})
        self._private_data("bench")
        accounts.select_workspace(self.admin, "bench")
        store.set_key(self.root, "alice", "bench", "anthropic", "old-secret")
        sid = self.request("sessions", self.admin, {"title": "Question"})[1]["id"]
        original = ra_api._caller

        def retire(handler):
            accounts.manage("admin", {"action": "delete_account", "user": "alice"})
            return original(handler)

        with patch("ra_api._caller", retire), patch("ra_api.runner.status", return_value={"ready": True}), \
                patch("ra_api.runner.start") as start, patch.dict(os.environ, {"DOZO_RA_FAUX": "1"}):
            self.assertEqual(self.request(f"sessions/{sid}/turns", self.admin, {"text": "Hello"})[0], 400)
            start.assert_not_called()

    def test_retirement_retries_after_a_committed_directory_change(self):
        from dozo.assistant import store
        accounts = self.research.accounts
        private, kept = self._private_data("bench"), self._private_data("lab")
        with patch.object(store, "forget", side_effect=OSError("private failure detail")), self.assertLogs() as logs:
            result = accounts.manage("admin", {"action": "delete_workspace", "id": "bench"})
        self.assertNotIn("private failure detail", str(logs.output))
        self.assertNotIn("bench", [w["id"] for w in result["workspaces"]])
        self.assertTrue(private.exists())
        restarted = type(accounts)(self.root)
        restarted.cleanup_assistant()
        self.assertFalse(private.exists())
        self.assertNotIn("bench", store._read_keys(self.root))
        self.assertTrue(kept.exists())
        with patch.object(store, "forget") as forget:
            restarted.cleanup_assistant()
            forget.assert_not_called()

    def test_one_failed_retirement_only_excludes_its_workspace_or_owned_keys(self):
        from dozo.assistant import store
        start_with_providers_on(self)
        accounts = self.research.accounts
        for workspace in ("removed", "lab", "cleaned"):
            self._private_data(workspace)
        for workspace in ("removed", "lab"):
            store.set_key(self.root, "admin", workspace, "anthropic", "retained-" + workspace)
        with accounts.transaction() as db:
            db.executemany("INSERT INTO assistant_cleanup VALUES(?,?)",
                           [("account", "alice"), ("workspace", "removed"), ("workspace", "cleaned")])
        forget = store.forget

        def blocked(root, **owner):
            if owner["workspace"] != "cleaned":
                raise OSError("private storage failure")
            forget(root, **owner)

        scanned = threading.Event()
        original = store.refresh_due_catalogs

        def refresh(*args):
            try:
                return original(*args)
            finally:
                scanned.set()

        with patch.object(store, "forget", side_effect=blocked), patch.object(store.model_catalog, "fetch", return_value=[]) as fetch, \
                patch.object(store, "refresh_due_catalogs", side_effect=refresh), self.assertLogs() as logs:
            stop = store.start_catalog_maintenance(self.root, before_scan=accounts.cleanup_assistant)
            try:
                self.assertTrue(scanned.wait(3))
            finally:
                stop.set()
        self.assertNotIn("private storage failure", str(logs.output))
        self.assertEqual([call.args[:2] for call in fetch.call_args_list], [("anthropic", "retained-lab")])
        self.assertNotIn("cleaned", store._read_keys(self.root))
        with accounts.transaction(write=False) as db:
            pending = set(map(tuple, db.execute("SELECT kind,target FROM assistant_cleanup")))
        self.assertEqual(pending, {("account", "alice"), ("workspace", "removed")})

    def test_unreadable_queue_scan_rechecks_exact_owners_before_catalog_fetch(self):
        from dozo.assistant import store
        start_with_providers_on(self)
        accounts = self.research.accounts
        self._private_data("bench")
        self._private_data("removed")
        store.set_key(self.root, "admin", "bench", "anthropic", "recycled-admin-secret")
        store.set_key(self.root, "alice", "bench", "openai", "active-owner-key")
        with accounts.transaction() as db:
            # One undecodable target breaks a full scan, not indexed checks for unrelated owners.
            db.execute("INSERT INTO assistant_cleanup VALUES('account',CAST(X'80' AS TEXT))")
            db.execute("INSERT INTO assistant_cleanup VALUES('workspace','removed')")
            db.execute("INSERT INTO assistant_cleanup VALUES('account','admin')")
            db.execute("UPDATE accounts SET enabled=0,deleted=1 WHERE user='admin'")
        accounts.provision_deployment_admin()
        with patch.object(store.model_catalog, "fetch", return_value=[]) as fetch, self.assertLogs() as logs:
            store.refresh_due_catalogs(self.root, threading.Event(), accounts.cleanup_assistant())
        self.assertNotIn("recycled-admin-secret", str(logs.output))
        self.assertEqual([call.args[:2] for call in fetch.call_args_list], [("openai", "active-owner-key")])

    def test_unreadable_owner_ledger_stops_scheduled_use_until_recovery(self):
        from dozo.assistant import store
        start_with_providers_on(self)
        accounts = self.research.accounts
        self._private_data("bench")
        # The queue can become unavailable between a successful scan and admission.
        admission = accounts.cleanup_assistant()
        with accounts.transaction() as db:
            db.execute("ALTER TABLE assistant_cleanup RENAME TO unavailable")
        with patch.object(store.model_catalog, "fetch", return_value=[]) as fetch:
            with self.assertLogs():
                store.refresh_due_catalogs(self.root, threading.Event(), admission)
            fetch.assert_not_called()
            with accounts.transaction() as db:
                db.execute("ALTER TABLE unavailable RENAME TO assistant_cleanup")
            store.refresh_due_catalogs(self.root, threading.Event(), accounts.cleanup_assistant())
            fetch.assert_called_once()

    def test_upgrade_retires_legacy_account_data_before_refresh(self):
        from dozo.assistant import store
        accounts = self.research.accounts
        accounts.manage("admin", {"action": "create_account", "user": "alice", "password": "temporary test password"})
        private = self._private_data("bench")
        store.set_key(self.root, "admin", "bench", "anthropic", "other-editor")
        with accounts.transaction() as db:
            # A rollback after the original v1 scan, before the directory had triggers.
            db.execute("INSERT OR IGNORE INTO metadata VALUES('assistant-cleanup-v1')")
            db.execute("DELETE FROM metadata WHERE id='assistant-cleanup-v2'")
            db.execute("DROP TRIGGER assistant_retire_account")
            db.execute("UPDATE accounts SET deleted=1, enabled=0 WHERE user='alice'")
        upgraded = type(accounts)(self.root)
        scanned = threading.Event()
        with patch.object(store, "refresh_due_catalogs", side_effect=lambda *_: scanned.set()):
            stop = store.start_catalog_maintenance(self.root, before_scan=upgraded.cleanup_assistant)
            try:
                self.assertTrue(scanned.wait(10))
            finally:
                stop.set()
        self.assertFalse(private.exists())
        self.assertEqual(set(store._read_keys(self.root)["bench"]), {"anthropic"})

    def test_forgetting_one_workspace_keeps_the_others(self):
        from dozo.assistant import store
        deleted, kept = self._private_data("bench"), self._private_data("lab")
        store.forget(self.root, workspace="bench")
        self.assertFalse(deleted.exists())
        self.assertTrue(kept.exists())
        self.assertIn("openai", store._read_keys(self.root)["lab"])

    def test_poll_during_the_end_or_start_of_a_turn_is_not_an_interruption(self):
        import ra_api
        from dozo.assistant import conversations
        conversations.create(self.root, "alice", "bench", "Question", "window")
        sid = conversations.sessions(self.root, "alice", "bench", 30)[0]["id"]
        path = (self.root, "alice", "bench", sid)
        turn = SimpleNamespace(active_user_seq=1, partial={"text": "The final", "thinking": ""})
        live, read = {sid: turn}, conversations.events_since

        def ends(*args):
            result = read(*args)
            conversations.append(*path, [{"type": "assistant", "text": "The final answer."}, {"type": "turn", "state": "done", "error": None}])
            live.clear()
            return result

        def starts(*args):
            conversations.append(*path, [{"type": "turn", "state": "running"}])
            live[sid] = turn
            return read(*args)

        conversations.append(*path, [{"type": "turn", "state": "running"}])
        with patch("ra_api.runner.live", side_effect=live.get):
            with patch("ra_api.conversations.events_since", side_effect=ends):
                during = ra_api._events(*path, 0)
            self.assertEqual(during["state"], "running", "the page polls once more")
            after = ra_api._events(*path, during["cursor"])
            self.assertEqual((after["state"], after["events"][0]["text"]), ("done", "The final answer."))
            with patch("ra_api.conversations.events_since", side_effect=starts):
                self.assertEqual(ra_api._events(*path, after["cursor"])["state"], "running")
            following = SimpleNamespace(active_user_seq=9, partial={"text": "Another reply", "thinking": ""})

            def replaced(*args):
                live[sid] = following
                return read(*args)
            with patch("ra_api.conversations.events_since", side_effect=replaced):
                data = ra_api._events(*path, after["cursor"])
            self.assertEqual((data["active_user_seq"], data["partial"]["text"]), (9, "Another reply"))
            live.clear()
            self.assertEqual(ra_api._events(*path, 0)["state"], "interrupted")

        # The list of conversations reads the same two sources.
        listed = conversations.sessions

        def starts_in_list(*args):
            conversations.append(*path, [{"type": "turn", "state": "running"}])
            running.append(SimpleNamespace(sid=sid))
            return listed(*args)

        def ends_in_list(*args):
            result = listed(*args)
            running.clear()
            return result

        conversations.append(*path, [{"type": "turn", "state": "done", "error": None}])
        running = []
        handler = SimpleNamespace(command="GET", server=self.research, resource_scope=SimpleNamespace(
            user="alice", workspace="bench", editor=True, visible=lambda *key: True), json_reply=lambda status, data: data)
        with patch("ra_api.runner.running", side_effect=lambda *args: list(running)):
            for change in (starts_in_list, ends_in_list):
                with self.subTest(change=change.__name__), patch("ra_api.conversations.sessions", side_effect=change):
                    reply = ra_api.serve(handler, "/api/ra/sessions")
                    self.assertEqual((reply["sessions"][0]["state"], reply["running"]), ("running", [sid]))
            reply = ra_api.serve(handler, "/api/ra/sessions")
            self.assertEqual((reply["sessions"][0]["state"], reply["running"]), ("interrupted", []))

    def test_a_file_the_host_may_not_read_is_no_lost_access(self):
        from dozo.assistant import tools
        self.research.accounts.manage("admin", {"action": "create_workspace", "id": "bench", "name": "Benchmark lab"})
        self.research.accounts.select_workspace(self.admin, "bench")
        fault = PermissionError(13, "Permission denied", str(self.root / "record.json"))
        with patch("ra_api.conversations.create", side_effect=fault) as failing:
            status, reply = self.request("sessions", self.admin, {"title": "Question"})
            self.assertTrue(failing.called)
        self.assertEqual((status, set(reply)), (503, {"error"}))
        self.assertNotIn(str(self.root), reply["error"])

        # The answer of a tool enters the conversation and is sent to the model provider.
        def resource(name, **args):
            raise fault

        caller = SimpleNamespace(resource=resource)
        name = next(name for name, tool in tools.TOOLS.items() if tool.run is None)
        with self.assertRaises(tools.ToolError) as refused:
            tools.call(caller, name, {})
        self.assertNotIn(str(self.root), str(refused.exception))

    def test_retirement_between_route_selection_and_turn_registration(self):
        import ra_api

        accounts = self.research.accounts
        accounts.manage("admin", {"action": "create_workspace", "id": "bench", "name": "Benchmark lab"})
        accounts.select_workspace(self.admin, "bench")
        sid = self.request("sessions", self.admin, {"title": "Question"})[1]["id"]
        caller = ra_api._caller

        def retire(handler):
            admitted = caller(handler)
            accounts.manage("admin", {"action": "delete_workspace", "id": "bench"})
            return admitted

        route = ({"limits": {"spend_per_day_usd": 0}}, {"page_context": False}, object())
        with patch("ra_api._caller", retire), patch("ra_api.routes.turn", return_value=route), \
                patch("ra_api.runner.status", return_value={"ready": True}), patch("ra_api.runner.start") as start:
            self.assertEqual(self.request(f"sessions/{sid}/turns", self.admin, {"text": "Hello"})[0], 403)
            start.assert_not_called()

    def test_a_stop_does_not_hold_the_account_authority(self):
        """A worker that no longer reads its input can delay a stop for seconds. Nobody else may wait for that."""
        accounts = self.research.accounts
        accounts.manage("admin", {"action": "create_workspace", "id": "bench", "name": "Benchmark lab"})
        accounts.select_workspace(self.admin, "bench")
        sid = self.request("sessions", self.admin, {"title": "Question"})[1]["id"]
        waited = []

        def stop():
            other = threading.Thread(target=accounts.sign_in, args=("admin", "temporary test password"), daemon=True)
            other.start()
            other.join(3)
            waited.append(other.is_alive())

        with patch("ra_api.runner.live", return_value=SimpleNamespace(stop=stop)):
            self.assertEqual(self.request(f"sessions/{sid}/stop", self.admin, {}), (200, {"stopping": True}))
        self.assertEqual(waited, [False])

    def test_roles_keys_and_private_conversations(self):
        start_with_providers_on(self)
        auth = self.research.accounts
        auth.manage("admin", {"action": "create_workspace", "id": "bench", "name": "Benchmark lab"})
        auth.manage("admin", {"action": "create_workspace", "id": "other", "name": "Other lab"})
        tokens = {}
        for user, role in (("reader", "viewer"), ("curator", "editor")):
            auth.manage("admin", {"action": "create_account", "user": user, "password": "temporary test password"})
            auth.manage("admin", {"action": "grant_workspace", "id": "bench", "subject_type": "user", "subject": user, "role": role})
            tokens[user] = auth.sign_in(user, "temporary test password")["token"]
            auth.select_workspace(tokens[user], "bench")
        reader, curator = tokens["reader"], tokens["curator"]

        discovery_patch = patch("dozo.assistant.model_catalog.fetch", return_value=["test-model", "second-model"])
        discovery = discovery_patch.start()
        self.addCleanup(discovery_patch.stop)
        status, settings = self.request("settings", reader)
        discovery.assert_not_called()
        self.assertEqual(status, 200)
        self.assertFalse(settings["editor"])
        team = settings["workspace"]
        self.assertEqual(self.request("settings", reader, {"scope": "account", "values": {}, "revision": 0})[0], 400)
        self.assertEqual(self.request("settings", reader, {"changes": {"workspace": {"values": team["values"], "revision": 0}}})[0], 403)
        self.assertEqual(self.request("keys", reader, {"provider": "anthropic", "key": "sk-ant-reader"})[0], 403)
        with patch("ra_api._public_settings", side_effect=AssertionError("The launcher must not load the full catalog")):
            self.assertEqual(self.request("launcher", reader), (200, settings["personal"]))
            # GET requests use the account’s active workspace even with an unrelated write-intent header.
            self.assertEqual(self.request("launcher", reader, workspace="unassigned"), (200, settings["personal"]))
        mine = json.loads(json.dumps(settings["personal"]["values"]))
        mine["models"]["chat"]["effort"] = "low"
        self.assertEqual(self.request("models/refresh", reader, {"provider": "flock"})[0], 403)
        self.assertEqual(self.request("settings", reader, {"changes": {"account": {"values": mine, "revision": 0}}})[0], 200)
        self.assertEqual(self.request("settings", reader, {"changes": {"account": {"values": mine, "revision": 0}}})[0], 409)
        self.assertEqual(self.request("settings", reader, {"changes": {"account": {"values": mine, "revision": 1}}},
                                      headers={"X-Workcell-Action": ""})[0], 403)

        status, saved = self.request("keys", curator, {"provider": "anthropic", "key": "sk-ant-curator-9z9z"})
        self.assertEqual((status, saved["keys"]["anthropic"]["hint"]), (200, "9z9z"))
        for token in (reader, curator):
            raw = self.call(self.research, "/api/ra/settings", "GET", token=token, headers={"X-Dozo-Workspace": "bench"})[2]
            self.assertNotIn(b"sk-ant-curator", raw)

        status, session = self.request("sessions", reader, {"title": "Reader's question", "origin": "window"})
        self.assertEqual(status, 200)
        turns = "sessions/" + session["id"] + "/turns"
        prompt = {"text": "Hello", "place": "window"}
        with patch.dict(os.environ, {"DOZO_RA_FAUX": ""}), patch("ra_api.runner.start") as start:
            status, error = self.request(turns, reader, prompt)
            self.assertEqual(status, 400)
            self.assertIn("Choose a model enabled", error["error"])
            start.assert_not_called()
            key = "flock-fixture-workspace-key"
            status, saved = self.request("keys", curator, {"provider": "flock", "key": key})
            self.assertEqual((status, saved["keys"]["flock"]["set"]), (200, True))
            self.assertNotIn(key, json.dumps(self.request("settings", reader)[1]))
            self.assertEqual(saved["providers"]["flock"]["models"], ["test-model", "second-model"])
            mine["models"]["window"] = {"provider": "flock", "model": "test-model"}
            self.assertEqual(self.request("settings", reader, {"changes": {"account": {"values": mine, "revision": 1}}})[0], 400)
            team["values"]["enabled_models"] = {"flock": ["test-model", "second-model"]}
            self.assertEqual(self.request("settings", curator, {"changes": {"workspace": {"values": team["values"], "revision": 0}}})[0], 200)
            self.assertEqual(self.request("settings", reader, {"changes": {"account": {"values": mine, "revision": 1}}})[0], 200)
            self.assertEqual(self.request("models/refresh", curator, {"provider": "flock"})[0], 200)
            self.assertEqual(discovery.call_count, 3)
            with patch("ra_api.runner.status", return_value={"ready": True}):
                self.assertEqual(self.request(turns, reader, prompt)[0], 202)
            start.assert_called_once()
            self.assertEqual((start.call_args.args[-1].provider, start.call_args.args[-1].key), ("flock", key))
        self.assertEqual(self.request("sessions/" + session["id"], curator)[0], 404)
        with patch("ra_api.runner.live") as live:
            for action in ("delete", "stop", "approvals"):
                self.assertEqual(self.request("sessions/" + session["id"] + "/" + action, curator, {})[0], 404)
            live.assert_not_called()
        self.assertEqual([s["id"] for s in self.request("sessions", reader)[1]["sessions"]], [session["id"]])
        self.assertEqual(self.request("sessions", curator)[1]["sessions"], [])
        status, events = self.request("sessions/" + session["id"] + "?after=0", reader)
        self.assertEqual((status, events["state"], events["events"]), (200, "idle", []))
        from dozo.assistant.runner import TurnUpdates
        self.assertIsNone(events["active_user_seq"])
        active = SimpleNamespace(active_user_seq=None, updates=TurnUpdates(), partial={"text": "", "thinking": ""})
        with patch("ra_api.runner.live", return_value=active):
            path = "sessions/" + session["id"] + "?after=0"
            self.assertEqual(self.request(path + "&wait=5", reader)[0], 400)
            pending = self.request(path, reader)[1]
            self.assertIsNone(pending["active_user_seq"])
            revision = pending["revision"]
            active.active_user_seq = 7
            active.partial["text"] = "Partial reply"
            active.updates.notify(delta=True)
            with patch.object(active.updates.condition, "wait", side_effect=AssertionError("Missed a token update")):
                status, update = self.request(path + f"&since={revision}&wait=5", reader)
            self.assertEqual(update["active_user_seq"], 7)
            self.assertEqual((status, update["partial"]["text"], update["revision"]), (200, "Partial reply", revision + 1))
        self.assertEqual(self.request("sessions/" + session["id"] + "/turns", reader, {"text": "", "place": "chat"})[0], 400)
        self.assertEqual(self.request("sessions", reader, {"title": "Elsewhere"}, workspace="other")[0], 409)

    def test_local_and_plan_discovery_are_independent(self):
        auth = self.research.accounts
        auth.manage("admin", {"action": "create_workspace", "id": "bench", "name": "Benchmark lab"})
        auth.select_workspace(self.admin, "bench")
        settings = self.request("settings", self.admin)[1]
        self.assertEqual(self.request("plan-access", self.admin, {
            "engine": "codex", "accounts": ["admin"], "revision": settings["plan_access"]["revision"]})[0], 200)
        endpoints = settings["local_endpoints"]
        self.assertEqual(self.request("keys", self.admin, {
            "provider": "local", "key": "test-endpoint-key", "endpoint": endpoints[1]})[0], 200)

        def scan(approved, key_for):
            self.assertEqual(approved, endpoints)
            for endpoint in approved:
                self.assertEqual(key_for(endpoint), "test-endpoint-key" if endpoint == endpoints[1] else None)
            return [{"endpoint": endpoint} for endpoint in approved]

        with patch("ra_api.local_servers.scan", side_effect=scan) as local, \
                patch("ra_api.plans.status", return_value={"installed": False}) as status:
            self.assertEqual(self.request("sources?kind=other", self.admin)[0], 400)
            self.assertEqual(self.request("sources?kind=local", self.admin),
                             (200, {"local": [{"endpoint": endpoint} for endpoint in endpoints]}))
            status.assert_not_called()
            code, answer = self.request("sources?kind=plans", self.admin)
            self.assertEqual((code, set(answer)), (200, {"plans"}))
            self.assertFalse(answer["plans"]["claude-code"]["allowed"])
            self.assertTrue(answer["plans"]["codex"]["allowed"])
            status.assert_called_once_with("codex")
            local.assert_called_once()

    def test_site_administrator_opens_plans_to_accounts(self):
        auth = self.research.accounts
        for workspace in ("bench", "other"):
            auth.manage("admin", {"action": "create_workspace", "id": workspace, "name": workspace})
        tokens = {}
        for user, workspace in (("curator", "bench"), ("outsider", "other")):
            auth.manage("admin", {"action": "create_account", "user": user, "password": "temporary test password"})
            auth.manage("admin", {"action": "grant_workspace", "id": workspace, "subject_type": "user", "subject": user, "role": "editor"})
            tokens[user] = auth.sign_in(user, "temporary test password")["token"]
            auth.select_workspace(tokens[user], workspace)
        auth.select_workspace(self.admin, "bench")
        curator, outsider = tokens["curator"], tokens["outsider"]

        status, mine = self.request("settings", curator)
        self.assertEqual((status, mine["plans"]["codex"], mine["plan_access"]), (200, {"allowed": False}, None))
        status, admin = self.request("settings", self.admin)
        access = admin["plan_access"]
        self.assertEqual((status, access["accounts"], access["profile"]), (200, {"claude-code": [], "codex": []},
                                                                           {"claude-code": [], "codex": []}))
        grant = {"engine": "codex", "accounts": ["curator"], "revision": access["revision"]}
        # Workspace editors, here or in another workspace, cannot open a plan.
        for token, workspace in ((curator, "bench"), (outsider, "other")):
            status, error = self.request("plan-access", token, grant, workspace=workspace)
            self.assertEqual(status, 403)
            self.assertIn("site administrator", error["error"])
        self.assertFalse(self.request("settings", curator)[1]["plans"]["codex"]["allowed"])
        self.assertEqual(self.request("plan-access", self.admin, {**grant, "accounts": ["nobody"]})[0], 400)
        self.assertEqual(self.request("plan-access", self.admin, {**grant, "extra": True})[0], 400)
        self.assertEqual(self.request("plan-access", self.admin, grant, headers={"X-Workcell-Action": ""})[0], 403)
        status, saved = self.request("plan-access", self.admin, grant)
        self.assertEqual((status, saved["plan_access"]["accounts"]["codex"]), (200, ["curator"]))
        self.assertEqual(self.request("plan-access", self.admin, grant)[0], 409)
        self.assertTrue(self.request("settings", curator)[1]["plans"]["codex"]["allowed"])
        self.assertTrue(self.request("sources", curator)[1]["plans"]["codex"]["allowed"])
        self.assertFalse(self.request("settings", curator)[1]["plans"]["claude-code"]["allowed"])
        self.assertFalse(self.request("settings", outsider, workspace="other")[1]["plans"]["codex"]["allowed"])
        self.assertFalse(saved["plans"]["codex"]["allowed"], "the administrator opened it to curator only")
        # The grant belongs to the account, so it follows the account into any workspace it works in.
        revision = saved["plan_access"]["revision"]
        status, saved = self.request("plan-access", self.admin, {"engine": "codex", "accounts": ["curator", "outsider"], "revision": revision})
        self.assertEqual(status, 200)
        self.assertTrue(self.request("settings", outsider, workspace="other")[1]["plans"]["codex"]["allowed"])
        with auth.transaction(write=False) as db:
            actions = [tuple(r) for r in db.execute("SELECT actor,action,target FROM audit WHERE action='assistant_plan_access'")]
        self.assertEqual(actions, [("admin", "assistant_plan_access", "codex"), ("admin", "assistant_plan_access", "codex")])

    def test_plan_access_rechecks_session_and_serializes_account_changes(self):
        import sqlite3
        from contextlib import closing
        from dozo.assistant import store
        from ra_api import _body

        auth = self.research.accounts
        auth.manage("admin", {"action": "create_workspace", "id": "bench", "name": "Benchmark lab"})
        auth.select_workspace(self.admin, "bench")
        before = store.plan_access(self.root)
        grant = {"engine": "codex", "accounts": ["admin"], "revision": before["revision"]}

        def revoke(handler):
            auth.manage("admin", {"action": "revoke_sessions", "user": "admin"})
            return _body(handler)

        with patch("ra_api._body", revoke):
            self.assertEqual(self.request("plan-access", self.admin, grant)[0], 403)
        self.assertEqual(store.plan_access(self.root), before)
        self.assertFalse(any(row["action"] == "assistant_plan_access" for row in auth.directory("admin")["audit"]))

        token = auth.sign_in("admin", "temporary test password")["token"]
        auth.select_workspace(token, "bench")
        save = store.save_plan_access

        def save_while_authorized(*args):
            # A concurrent demotion must wait until the grant has been saved.
            with closing(sqlite3.connect(auth.db_path, timeout=0)) as other:
                with self.assertRaises(sqlite3.OperationalError) as busy:
                    other.execute("BEGIN IMMEDIATE")
                self.assertEqual(busy.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
            return save(*args)

        with patch.object(store, "save_plan_access", save_while_authorized):
            status, saved = self.request("plan-access", token, grant)
        self.assertEqual((status, saved["plan_access"]["accounts"]["codex"]), (200, ["admin"]))

    def test_workspace_artifacts_are_audited_and_isolated(self):
        import ra_api
        from ra_resources import workspace_operation
        from workspace_scope import Scope
        auth = self.research.accounts
        actor = "admin"
        for name in ("labone", "labtwo"):
            auth.manage(actor, {"action": "create_workspace", "id": name, "name": name})
        def scoped(workspace):
            return Scope(SimpleNamespace(server=self.research), {"user": actor, "admin": True}, workspace)
        one, two = scoped("labone"), scoped("labtwo")
        first = json.loads(workspace_operation(one, "workspace_write_text", name="summarize.py", content="print(1)\n")["text"])
        second = json.loads(workspace_operation(one, "workspace_write_text", name="summarize.py", content="print(2)\n",
                                                source_file_id=first["id"], expected_sha256=first["sha256"])["text"])
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(second["source_file_id"], first["id"])
        self.assertEqual(json.loads(workspace_operation(one, "workspace_read_text", file_id=first["id"])["text"])["content"], "print(1)\n")
        with self.assertRaisesRegex(ValueError, "digest"):
            workspace_operation(one, "workspace_write_text", name="bad.py", content="", source_file_id=first["id"], expected_sha256="bad")
        with self.assertRaises(PermissionError):
            workspace_operation(two, "workspace_read_text", file_id=first["id"])
        with self.assertRaises(PermissionError):
            workspace_operation(two, "workspace_manage_file", file_id=first["id"], action="archive")
        self.assertEqual(json.loads(workspace_operation(two, "workspace_resources")["text"]), [])
        rows = [{"kind": "file", "id": f"file-{i}", "name": f"trial-{i}.csv", "bytes": 1, "state": "active" if i else "archived"} for i in range(71)]
        with patch("ra_resources.managed_rows", return_value=iter(rows)):
            many = workspace_operation(one, "workspace_resources", query="trial")
        listed = json.loads(many["text"])
        self.assertEqual((len(listed["resources"]), listed["total"]), (60, 70))
        self.assertIn("query", listed["note"])
        self.assertEqual(many["summary"], "60 of 70 matching resources. Search by name or ID to see the others.")
        workspace_operation(one, "workspace_manage_file", file_id=second["id"], action="rename", name="analysis.py")
        workspace_operation(one, "workspace_manage_file", file_id=second["id"], action="archive")
        with self.assertRaises(PermissionError):
            workspace_operation(one, "workspace_read_text", file_id=second["id"])
        workspace_operation(one, "workspace_manage_file", file_id=second["id"], action="restore")
        self.assertEqual(json.loads(workspace_operation(one, "workspace_read_text", file_id=second["id"])["text"])["name"], "analysis.py")
        self.assertEqual([r["action"] for r in one.catalog.audit() if r["object_id"] == second["id"]], ["restore", "archive", "rename", "upload"])
        options = {"enabled": True, "tables": False, "selection": False}
        captured = ra_api._context({"label": "Model arena", "items": [], "selection": "private", "tables": [{}], "url": "?key=private"}, options)
        self.assertEqual(captured, {"label": "Model arena", "items": []})
        options["tables"] = True
        table = {"caption": "Runs", "columns": ["Run"], "rows": [["one"], ["two"]]}
        for total, kept in ((312, {"rows_total": 312}), (2, {}), (None, {}), ("312", {}), (True, {})):
            captured = ra_api._context({"label": "Runs", "items": [], "tables": [{**table, "rows_total": total}]}, options)
            self.assertEqual(captured["tables"], [{**table, **kept}], total)
        # A caller of the API may send more rows than are kept. The size of its table stays known.
        rows = [[str(n)] for n in range(45)]
        for total, size in ((45, 45), (90, 90), (3, 45), (None, 45)):
            captured = ra_api._context({"label": "Runs", "items": [], "tables": [{**table, "rows": rows, "rows_total": total}]}, options)
            self.assertEqual(captured["tables"], [{**table, "rows": rows[:40], "rows_total": size}], total)


if __name__ == "__main__":
    unittest.main()
