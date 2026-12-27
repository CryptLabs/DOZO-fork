import json
import sqlite3
import unittest
from contextlib import closing

from dozo.data import DatasetStore
import test_dataset_store as fixtures


class FrozenSplitTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.DatasetStoreTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.store = self.fixture.store
        self.rows = [self.fixture.source(f"e{i}", offset=i) for i in range(16)]

    def test_ten_extensions_keep_groups_and_published_manifests(self):
        first = self.store.create("Capture", self.rows[:4], split_groups={"e0": "Monday", "e1": "Monday"})
        plan = first["split_policy"]["plan_id"]
        old = {r["run_id"]: r["split"] for r in first["sources"]}
        self.assertEqual(old["e0"], old["e1"])
        for n in range(5, 15):
            version = DatasetStore(self.fixture.root).create("Capture", self.rows[:n], split_groups={"e4": "Monday"})
            current = {r["run_id"]: r["split"] for r in version["sources"]}
            self.assertEqual(current["e4"], old["e0"])
            self.assertEqual({key: current[key] for key in old}, old)
            self.assertEqual(version["split_policy"]["plan_id"], plan)
            old = current
        self.assertEqual(self.store.get(first["id"]), first)
        repeated = self.store.create("Capture", self.rows[:4], split_groups={"e0": "Monday", "e1": "Monday"})
        self.assertEqual(repeated["id"], first["id"])

    def test_extension_of_historical_manifest_keeps_its_original_bytes(self):
        from dozo.data.integrity import digest_json
        first = self.store.create("Archive", self.rows[:4])
        # Reconstruct the exact v1 hashing and ranking contract of an existing catalog.
        sources = [{k: v for k, v in s.items() if k not in {"split_group", "group_origin", "group_label"}}
                   for s in first["sources"]]
        fraction = first["split_policy"]["validation_fraction"]
        ranked = sorted({s["channel_sha256"] for s in sources})
        held = set(ranked[:max(1, int(len(ranked) * fraction))])
        for s in sources:
            s["split"] = "validation" if s["channel_sha256"] in held else "train"
        legacy = {**first, "sources": sources, "split_policy": {"validation_fraction": fraction},
                  "digest": digest_json([first["channel"], sources]),
                  "splits": {side: sum(s["sample_count"] for s in sources if s["split"] == side)
                             for side in ("train", "validation")}}
        summary = {k: v for k, v in legacy.items() if k not in {"schema", "sources"}}
        with closing(self.store._connect()) as db, db:
            db.execute("UPDATE versions SET digest=?,summary=?,manifest=? WHERE id=?",
                       (legacy["digest"], json.dumps(summary), json.dumps(legacy), legacy["id"]))
        self.assertEqual(self.store.get(legacy["id"]), legacy)
        expanded = self.store.create("Archive", self.rows[:6], split_from=legacy["id"])
        self.assertEqual({s["run_id"]:s["split"] for s in expanded["sources"] if s["run_id"] in {v["run_id"] for v in sources}},
                         {s["run_id"]:s["split"] for s in sources})
        self.assertEqual(self.store.get(legacy["id"]), legacy)

    def test_conflicting_groups_and_workspace_parent(self):
        first = self.store.create("Capture", self.rows[:4], workspace="a")
        with self.assertRaisesRegex(ValueError, "workspace"):
            self.store.create("Capture", self.rows[:5], split_from=first["id"], workspace="b")
        sides = {s["split"]: s["run_id"] for s in first["sources"]}
        with self.assertRaisesRegex(ValueError, "frozen"):
            self.store.create("Capture", self.rows[:4], workspace="a", split_from=first["id"],
                              split_groups={s: "joined" for s in sides.values()})
        new = self.store.create("Capture", self.rows[:4], workspace="a", split_seed=29)
        self.assertNotEqual(first["split_policy"]["plan_id"], new["split_policy"]["plan_id"])

    def sides(self, version):
        return {s["run_id"]: s["split"] for s in version["sources"]}

    def labels(self, version):
        return {s["run_id"]: (s["group_origin"], s.get("group_label")) for s in version["sources"]}

    def test_removing_and_restoring_an_episode_keeps_the_assigned_sides(self):
        # Ten groups hold out two episodes. A plan drawn again for the other nine would hold out one.
        first = self.store.create("Capture", self.rows[:10])
        sides = self.sides(first)
        dropped = next(run for run, side in sides.items() if side == "train")
        reduced = self.store.create("Capture", [row for row in self.rows[:10] if row[0]["id"] != dropped])
        self.assertEqual(self.sides(reduced), {run: side for run, side in sides.items() if run != dropped})
        self.assertEqual(reduced["split_policy"]["plan_id"], first["split_policy"]["plan_id"])
        grown = self.store.create("Capture", self.rows[:12])
        self.assertEqual({run: self.sides(grown)[run] for run in sides}, sides)
        self.assertEqual(self.store.get(first["id"]), first)

    def test_default_parent_shares_the_most_episodes_and_the_newest_wins_a_tie(self):
        large = self.store.create("Capture", self.rows[:8], split_seed=3)
        small = self.store.create("Capture", self.rows[6:10], split_seed=4)
        def plan(rows):
            return self.store.create("Capture", rows)["split_policy"]["plan_id"]
        self.assertEqual(plan(self.rows[1:10]), large["split_policy"]["plan_id"])
        newest = self.store.create("Capture", self.rows[:8], split_seed=5)
        self.assertEqual(plan(self.rows[:7]), newest["split_policy"]["plan_id"])
        self.assertNotIn(plan(self.rows[12:]), {v["split_policy"]["plan_id"] for v in (large, small, newest)})

    def test_repeating_a_version_finds_it_after_a_larger_one_with_another_seed(self):
        first = self.store.create("Capture", self.rows[:8], split_seed=3)
        larger = self.store.create("Capture", self.rows[:9], split_seed=4)
        self.assertNotEqual(larger["split_policy"]["plan_id"], first["split_policy"]["plan_id"])
        self.assertEqual(self.store.create("Capture", self.rows[:8])["id"], first["id"])
        self.assertEqual(self.store.create("Capture", self.rows[:9])["id"], larger["id"])

    def test_a_new_plan_keeps_the_declared_sessions(self):
        groups = {f"e{i}": f"session {i // 2}" for i in range(12)}
        first = self.store.create("Capture", self.rows[:12], split_groups=groups)
        for seed in range(20):
            version = self.store.create("Capture", self.rows[:12], split_seed=seed)
            self.assertEqual(self.labels(version), self.labels(first))
            sides = self.sides(version)
            self.assertTrue(all(sides[f"e{i}"] == sides[f"e{i + 1}"] for i in range(0, 12, 2)))
        relabeled = self.store.create("Capture", self.rows[:12], split_seed=30, split_groups={"e0": "repeat"})
        self.assertEqual(self.labels(relabeled)["e0"], ("declared_session", "repeat"))
        self.assertEqual(self.labels(relabeled)["e1"], ("declared_session", "session 0"))
        # The most recent declaration applies, also to an episode that the parent does not contain.
        partial = self.store.create("Capture", self.rows[1:12], split_seed=31)
        restored = self.store.create("Capture", self.rows[:12], split_from=partial["id"])
        self.assertEqual(self.labels(restored)["e0"], ("declared_session", "repeat"))

    def test_a_later_session_also_applies_to_the_episodes_of_the_default_parent(self):
        first = self.store.create("Capture", self.rows[:12])
        held = {run for run, side in self.sides(first).items() if side == "validation"}
        monday, tuesday = {"e0": "Monday", "e1": "Monday"}, {"e2": "Tuesday", "e3": "Tuesday"}
        self.assertEqual(held & {"e0", "e1", "e2", "e3"}, {"e2"})
        self.store.create("Capture", self.rows[:8], split_seed=3, split_groups=monday)
        grown = self.store.create("Capture", self.rows[:12])
        self.assertEqual(self.sides(grown), self.sides(first))
        self.assertEqual({run: label for run, (_, label) in self.labels(grown).items() if label}, monday)
        # This session joins both sides of the closest plan, so the request has to say which of the two to keep.
        self.store.create("Capture", self.rows[:8], split_seed=4, split_groups=tuesday)
        with self.assertRaisesRegex(ValueError, "joins frozen.*split seed"):
            self.store.create("Capture", self.rows[:12])
        self.assertEqual(self.store.create("Capture", self.rows[:12], split_from=first["id"])["id"], first["id"])
        redrawn = self.store.create("Capture", self.rows[:12], split_seed=5)
        self.assertEqual({run: label for run, (_, label) in self.labels(redrawn).items() if label}, monday | tuesday)

    def test_sessions_stay_inside_their_workspace_and_dataset(self):
        groups = {"e0": "Monday", "e1": "Monday"}
        self.store.create("Capture", self.rows[:4], split_groups=groups, workspace="a")
        for name, workspace in (("Capture", "b"), ("Other", "a")):
            version = self.store.create(name, self.rows[:4], split_seed=1, workspace=workspace)
            self.assertEqual({origin for origin, _ in self.labels(version).values()}, {"projection"})

    def test_failed_native_insert_has_no_publication_callback(self):
        self.store._initialize()
        with closing(self.store._connect()) as db, db:
            db.execute("CREATE TRIGGER fail BEFORE INSERT ON versions BEGIN SELECT RAISE(ABORT, 'fixture'); END")
        rows = []
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create("Lost", self.rows[:3], on_create=rows.append)
        self.assertEqual(rows, [])
        self.assertEqual(self.store.list(), [])
