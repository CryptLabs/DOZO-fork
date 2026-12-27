"""Read-only inventory and retirement queries must never bootstrap or migrate a store."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from dozo.core import workspace_settings
from dozo.data import store
from dozo.model_arena import imports as arena
from dozo.scenes import worlds, world_studies
from dozo.training import queue


class CatalogStoreTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def seed(self, relative, sql):
        path = self.root / "var/dozo" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            db.executescript(sql)
        return path

    def test_empty_installation(self):
        self.assertFalse(store.has_version(self.root, "version"))
        self.assertFalse(queue.has_job(self.root, "job"))
        self.assertEqual(queue.job_names(self.root), [])
        for module in (arena, worlds, world_studies, workspace_settings):
            self.assertFalse(module.has_workspace_records(self.root, "alpha"))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_dataset_versions(self):
        self.seed("datasets/catalog.sqlite3", "CREATE TABLE versions(id); INSERT INTO versions VALUES('v1');")
        self.assertTrue(store.has_version(self.root, "v1"))
        self.assertFalse(store.has_version(self.root, "v2"))

    def test_training_inventory(self):
        self.seed("training/queue.sqlite3", """
            CREATE TABLE jobs(id,recipe,created_at);
            INSERT INTO jobs VALUES('a','first',1), ('b','second',2);
        """)
        self.assertTrue(queue.has_job(self.root, "b"))
        self.assertFalse(queue.has_job(self.root, "c"))
        self.assertEqual(queue.job_names(self.root), [("b", "second"), ("a", "first")])
        self.assertEqual(queue.job_names(self.root, ["a", "c"]), [("a", "first")])
        self.assertEqual(queue.job_names(self.root, []), [])

    def test_arena_records(self):
        with arena._db(self.root) as db:
            db.execute("INSERT INTO boards(workspace,id) VALUES ('alpha','board')")
        self.assertTrue(arena.has_workspace_records(self.root, "alpha"))
        self.assertFalse(arena.has_workspace_records(self.root, "empty"))
        with arena._db(self.root) as db:
            db.executescript("""
                CREATE TABLE import_jobs(workspace,state);
                INSERT INTO import_jobs VALUES('finished','done'), ('worker','reading'), ('pending','queued');
                CREATE TABLE papers(workspace);
                INSERT INTO papers VALUES('paper');
                CREATE TABLE agent_submissions(workspace);
                INSERT INTO agent_submissions VALUES('submission');
                CREATE TABLE agent_artifacts(workspace);
                INSERT INTO agent_artifacts VALUES('artifact');
            """)
        for workspace in ("worker", "pending", "paper", "submission", "artifact"):
            self.assertTrue(arena.has_workspace_records(self.root, workspace), workspace)
        self.assertFalse(arena.has_workspace_records(self.root, "finished"))

    def test_world_records(self):
        with worlds.WorldStore(self.root, "alpha")._db() as db:
            db.execute("INSERT INTO families VALUES ('alpha','family',0,'{}','{}')")
            db.execute("INSERT INTO physics_fits VALUES ('beta','fit',0,'{}','{}')")
        self.assertTrue(worlds.has_workspace_records(self.root, "alpha"))
        self.assertTrue(worlds.has_workspace_records(self.root, "beta"))
        self.assertFalse(worlds.has_workspace_records(self.root, "empty"))

    def test_world_studies(self):
        db, _ = world_studies._catalog(self.root)
        with closing(db), db:
            db.execute("INSERT INTO studies VALUES('alpha','study','Study',0,'{}')")
        self.assertTrue(world_studies.has_workspace_records(self.root, "alpha"))
        self.assertFalse(world_studies.has_workspace_records(self.root, "empty"))

    def test_workspace_settings(self):
        with closing(workspace_settings.WorkspaceSettings(self.root, "alpha").connect()) as db, db:
            db.execute("INSERT INTO versions(workspace,kind) VALUES ('alpha','simulation'), ('beta','training')")
        self.assertTrue(workspace_settings.has_workspace_records(self.root, "alpha"))
        self.assertFalse(workspace_settings.has_workspace_records(self.root, "beta"))

    def test_unrecognized_schema_is_never_empty(self):
        for module, name in ((arena, "arena/leaderboards"), (worlds, "scenes/worlds/families"),
                             (world_studies, "world-studies/registry"), (workspace_settings, "settings/versions")):
            with self.subTest(store=name):
                path = self.seed(name + ".sqlite3", "CREATE TABLE renamed(workspace);")
                before = path.read_bytes()
                with self.assertRaises(sqlite3.OperationalError):
                    module.has_workspace_records(self.root, "alpha")
                self.assertEqual(path.read_bytes(), before)
