"""The assistant uses scoped read models without initiating device or arena discovery."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from dozo.assistant import conversations, tools
from dozo.model_arena.snapshot import ArenaSnapshot


class AssistantReadTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_unchanged_polls_share_only_the_current_scoped_summary(self):
        args = self.root, "reader", "workspace"
        sid = conversations.create(*args, "Trial", "page")["id"]
        conversations.append(*args, sid, [{"type": "user", "text": "First"}])
        item, events = conversations.events_since(*args, sid, 1)
        self.assertEqual(events, [])
        item["title"] = "Request-local change"
        with patch.object(conversations.session_index, "connect", side_effect=AssertionError("Opened SQLite on a cache hit")):
            self.assertEqual(conversations.events_since(*args, sid, 1)[0]["title"], "Trial")
        conversations.rename(*args, sid, "Renamed")
        self.assertEqual(conversations.events_since(*args, sid, 1)[0]["title"], "Renamed")
        with self.assertRaises(KeyError):
            conversations.events_since(self.root, "different", "workspace", sid, 1)
        conversations.append(*args, sid, [{"type": "turn", "state": "done"}])
        item, events = conversations.events_since(*args, sid, 1)
        self.assertEqual((item["state"], [e["seq"] for e in events]), ("done", [2]))
        conversations.remove(*args, sid)
        with self.assertRaises(KeyError):
            conversations.events_since(*args, sid, 2)

    def test_snapshot_filters_both_parents_without_rescanning(self):
        snapshot = ArenaSnapshot(self.root)
        row = {"checkpoint": "visible", "suite": "test", "value": 0, "episodes": 1, "comparable": True}
        snapshot.lab = {"lab_suites": [], "lab_attempts": [], "checkpoints": [], "lab": [
            dict(row, run_id="visible"), dict(row, run_id="private-run"), dict(row, run_id="visible", checkpoint="private-model")]}
        caller = tools.Caller(self.root, "a", "lab", False, include=lambda rid: rid == "visible", arena_view=snapshot.view)
        with patch("dozo.model_arena.lab.overview", side_effect=AssertionError("Unexpected lab scan")):
            data = json.loads(tools.arena_results(caller)["text"])
            self.assertTrue(data["published"])
            self.assertEqual([r["run"] for r in data["lab"]], ["visible"])
            self.assertTrue(json.loads(tools.arena_models(caller)["text"]))

    def results(self, lab=(), checkpoints=(), **filters):
        """Call arena_results on the shipped published rows and the given lab rows."""
        snapshot = ArenaSnapshot(self.root)
        snapshot.lab = {"lab_suites": [], "lab_attempts": [], "checkpoints": list(checkpoints), "lab": list(lab)}
        caller = tools.Caller(self.root, "a", "lab", False, arena_view=snapshot.view)
        result = tools.arena_results(caller, **filters)
        return result, json.loads(result["text"])

    def test_cut_arena_results_name_what_is_missing_and_how_to_read_it(self):
        result, data = self.results(benchmark="robodojo-sim")
        total = data["published_total"]
        self.assertGreater(total, 60)
        self.assertEqual(len(data["published"]), 60)
        shown = {row["suite"] for row in data["published"]}
        hidden = data["not_shown"]["published"]["robodojo-sim"]
        self.assertEqual(sum(hidden.values()), total - 60)
        missing = next(suite for suite in hidden if suite not in shown)
        self.assertIn("suite", data["note"])
        self.assertIn(f"60 of {total} published values", result["summary"])
        self.assertIn(f"robodojo-sim {missing}", result["summary"])
        self.assertIn(f"60 of {total}", result["parts"][0]["title"])
        result, data = self.results(benchmark="robodojo-sim", suite=missing.upper())
        self.assertEqual({row["suite"] for row in data["published"]}, {missing})
        self.assertEqual(data["published_total"], hidden[missing])
        self.assertNotIn("not_shown", data)
        self.assertEqual(result["summary"], f"{hidden[missing]} published values")
        with self.assertRaisesRegex(tools.ToolError, "Unknown suite. Known: .*" + missing):
            self.results(benchmark="robodojo-sim", suite="no-such-suite")
        limit = tools.TOOLS["arena_results"].parameters["properties"]["limit"]
        self.assertEqual(limit["default"], 60)

    def test_largest_arena_answer_is_whole_json_that_counts_the_rest(self):
        result, data = self.results(limit=200)
        self.assertLessEqual(len(result["text"]), tools.LIMIT)
        hidden = sum(sum(suites.values()) for suites in data["not_shown"]["published"].values())
        self.assertEqual(len(data["published"]) + hidden, data["published_total"])
        self.assertLess(len(data["published"]), 200)
        self.assertNotIn("limit", data["note"], "a larger limit does not help a full answer")
        self.assertIn("robodojo-sim", data["benchmarks"])
        self.assertEqual(len(result["parts"][0]["data"]["rows"]), len(data["published"]))

    def test_lab_rows_follow_the_model_filter_and_report_their_cut(self):
        lab = [{"run_id": f"run-{i}", "checkpoint": "tuned" if i % 2 else "other", "suite": "bench-a" if i < 100 else "bench-b",
                "value": i, "episodes": 10, "comparable": True, "at": i} for i in range(130)]
        checkpoints = [{"id": "tuned", "label": "Cube policy", "base_model": "openvla"}, {"id": "other", "label": "Other", "base_model": None}]
        result, data = self.results(lab, checkpoints, model="openvla")
        self.assertEqual({row["checkpoint"] for row in data["lab"]}, {"tuned"})
        self.assertEqual((len(data["lab"]), data["lab_total"]), (60, 65))
        self.assertEqual(data["not_shown"]["lab"], {"bench-b": 5})
        self.assertIn("60 of 65 lab values", result["summary"])
        self.assertEqual(self.results(lab, checkpoints, model="cube")[1]["lab_total"], 65)
        self.assertEqual(self.results(lab, checkpoints, model="no-such-model")[1]["lab"], [])
        self.assertEqual(self.results(lab, checkpoints, model="tuned", suite="bench-b")[1]["lab_total"], 15)

    def test_listed_runs_skip_device_inventory_and_private_parents(self):
        ids = ["vla-" + ch * 32 for ch in "abc"]
        for i, rid in enumerate(ids):
            folder = self.root / "var/dozo/vla/runs" / rid
            folder.mkdir(parents=True)
            job = dict(id=rid, kind="benchmark" if i == 2 else "finetune", state="done", created_at=i,
                       has_checkpoint=False, parent_id=ids[1] if i == 2 else None)
            (folder / "job.json").write_text(json.dumps(job))
        caller = tools.Caller(self.root, "a", "lab", False, include=lambda rid: rid != ids[1])
        with patch("dozo.training.gpu_devices.inventory", side_effect=AssertionError("Unexpected GPU probe")):
            result = json.loads(tools.runs_list(caller)["text"])
        self.assertEqual([r["id"] for r in result], ids[:1])
        self.assertFalse(result[0]["has_checkpoint"])

    def test_a_cut_run_list_and_history_say_how_much_is_left_out(self):
        for i in range(25):
            rid = f"vla-{i:032x}"
            folder = self.root / "var/dozo/vla/runs" / rid
            folder.mkdir(parents=True)
            (folder / "job.json").write_text(json.dumps(dict(id=rid, kind="finetune", state="done", created_at=i, has_checkpoint=False)))
        caller = tools.Caller(self.root, "a", "lab", False)
        answer = tools.runs_list(caller)
        listed = json.loads(answer["text"])
        self.assertEqual((listed["total"], len(listed["runs"])), (25, 20))
        self.assertEqual(listed["runs"][0]["id"], f"vla-{24:032x}")
        self.assertIn("20 newest of 25", listed["note"])
        self.assertEqual(answer["summary"], "20 newest of 25 runs")
        whole = tools.runs_list(caller, limit=100)
        self.assertEqual((len(json.loads(whole["text"])), whole["summary"]), (25, "25 runs"))
        with patch("dozo.training.vla_runs.detail", return_value={"id": rid, "state": "done", "history": [{"step": i} for i in range(50)]}):
            detail = json.loads(tools.run_detail(caller, rid)["text"])
        self.assertEqual((detail["history_rows"], len(detail["history_tail"]), detail["history_tail"][-1]), (50, 20, {"step": 49}))

    def test_transcript_flush_does_not_block_another_folder(self):
        args = self.root, "alice", "lab"
        other = self.root, "bob", "lab"
        sid = conversations.create(*args, "", "page")["id"]
        sid2 = conversations.create(*other, "", "page")["id"]
        entered, release = threading.Event(), threading.Event()
        real_tail = conversations._tail
        def slow_tail(stream, *rest):
            if Path(stream.name).stem == sid:
                entered.set()
                if not release.wait(5):
                    raise AssertionError("Another folder waited for this transcript.")
            return real_tail(stream, *rest)
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(conversations, "_tail", slow_tail):
            first = pool.submit(conversations.append, *args, sid, [{"type": "user"}])
            try:
                self.assertTrue(entered.wait(3))
                second = pool.submit(conversations.append, *other, sid2, [{"type": "user"}])
                self.assertEqual(second.result(timeout=2)[0]["seq"], 1)
            finally:
                release.set()
            self.assertEqual(first.result()[0]["seq"], 1)

    def test_concurrent_append_rename_and_branch_preserve_sequences(self):
        args = self.root, "alice", "lab"
        sid = conversations.create(*args, "", "page")["id"]
        def append(i):
            return conversations.append(*args, sid, [{"type": "user", "text": str(i)}])[0]["seq"]
        with ThreadPoolExecutor(max_workers=5) as pool:
            additions = [pool.submit(append, i) for i in range(16)]
            rename = pool.submit(conversations.rename, *args, sid, "Renamed")
            self.assertEqual(sorted(f.result() for f in additions), list(range(1, 17)))
            rename.result()
        meta, events = conversations.read(*args, sid)
        self.assertEqual(meta["title"], "Renamed")
        self.assertEqual([e["seq"] for e in events], list(range(1, 17)))
        new, _ = conversations.fork(*args, sid, 8)
        self.assertEqual((new["messages"], new["cursor"]), (7, 7))
        self.assertEqual(conversations.read(*args, new["id"])[1], events[:7])
        with patch.object(conversations, "read", side_effect=AssertionError("Unexpected transcript read")):
            conversations.require_session(*args, sid)
            with self.assertRaises(KeyError):
                conversations.require_session(self.root, "bob", "lab", sid)
