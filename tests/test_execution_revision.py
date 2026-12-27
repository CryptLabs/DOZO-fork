"""Which files the code revision of a study covers, for every form a recipe can take."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import fixture_study_coin_flip as coin
import test_study_runs as fixtures
from dozo.core import execution_revision, research_config
from dozo.core.execution_revision import execution_manifest
from dozo.robot_learning.evaluation import study_records, study_runs
from scripts.stage_modules import stage


class ExecutionManifestTest(unittest.TestCase):
    """The manifest of a small package with one recipe folder on PYTHONPATH."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.package, self.recipes = self.root / "runtime", self.root / "recipes"
        self.write(self.package / "dozo/core.py")
        self.write(self.root / "configs/research/workbench.json", "{}")
        self.recipes.mkdir()
        self.enterContext(patch.dict(os.environ, {"PYTHONPATH": str(self.recipes)}))

    def write(self, path, text="version = 1\n"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def names(self, module=None):
        return set(execution_manifest(self.package, module)[1])

    def revision(self, module=None):
        return execution_manifest(self.package, module)[0]["revision"]

    def test_saved_settings_are_not_code_but_the_profile_is(self):
        before = self.revision()
        overrides = self.write(self.root / "configs/research/workbench.overrides.json", '{"ui": {}}')
        (self.root / "configs/research/linked.json").symlink_to(overrides.name)
        self.assertEqual(self.revision(), before)
        self.assertEqual(self.names(), {"dozo/core.py", "configs/research/workbench.json"})
        self.write(self.root / "configs/research/workbench.json", '{"ui": {}}')
        self.assertNotEqual(self.revision(), before)
        # A recipe may ship a file of the same name. It is part of that recipe.
        self.write(self.recipes / "regular_recipe/study.py")
        self.write(self.recipes / "regular_recipe/workbench.overrides.json", "{}")
        self.assertIn("regular_recipe/workbench.overrides.json", self.names("regular_recipe.study"))

    def test_a_package_without_init_is_covered_in_every_portion(self):
        self.write(self.recipes / "open_recipe/study.py")
        second = self.write(self.root / "more/open_recipe/parts/helper.py")
        with patch.dict(os.environ, {"PYTHONPATH": os.pathsep.join((str(self.recipes), str(self.root / "more")))}):
            before = self.revision("open_recipe.study")
            self.assertLessEqual({"open_recipe/study.py", "open_recipe/parts/helper.py"}, self.names("open_recipe.study"))
            second.write_text("version = 2\n")
            self.assertNotEqual(self.revision("open_recipe.study"), before)

    def test_a_subpackage_in_two_portions_is_refused_when_python_reads_only_one(self):
        more = self.root / "more"
        self.write(self.recipes / "open_recipe/parts/helper.py")
        package = self.write(more / "open_recipe/parts/__init__.py")
        self.write(more / "open_recipe/parts/helper.py", "version = 2\n")
        for order in ((self.recipes, more), (more, self.recipes)):
            with self.subTest(first=order[0].name), patch.dict(os.environ, {"PYTHONPATH": os.pathsep.join(map(str, order))}):
                with self.assertRaisesRegex(ValueError, "open_recipe/parts is in both .* Keep it in one place"):
                    self.revision("open_recipe")
        package.unlink()
        (self.root / "link").symlink_to(self.recipes)
        self.write(self.recipes / "open_recipe/inner/__init__.py")
        # Portions without an __init__.py are merged, and a folder that is on the path twice is one folder.
        with patch.dict(os.environ, {"PYTHONPATH": os.pathsep.join(map(str, (self.recipes, self.root / "link", more)))}):
            files = execution_manifest(self.package, "open_recipe.parts.helper")[1]
        self.assertEqual(files["open_recipe/parts/helper.py"][0], self.recipes / "open_recipe/parts/helper.py")
        self.assertIn("open_recipe/inner/__init__.py", files)

    def test_a_module_and_a_package_of_one_name_in_two_portions_are_refused(self):
        """Python imports the first of them here, and always the package once a remote run has merged the portions."""
        more = self.root / "more"
        self.write(self.recipes / "open_recipe/part.py")
        package = self.write(more / "open_recipe/part/__init__.py")
        for order in ((self.recipes, more), (more, self.recipes)):
            with self.subTest(first=order[0].name), patch.dict(os.environ, {"PYTHONPATH": os.pathsep.join(map(str, order))}):
                with self.assertRaisesRegex(ValueError, "the module .*open_recipe/part.py and the package .*more/open_recipe/part"):
                    self.revision("open_recipe")
        # In one folder Python imports the package, here as in the merged copy. A folder without __init__.py never wins.
        package.unlink()
        self.write(more / "open_recipe/part/data.py")
        self.write(self.recipes / "open_recipe/both.py")
        self.write(self.recipes / "open_recipe/both/__init__.py")
        with patch.dict(os.environ, {"PYTHONPATH": os.pathsep.join(map(str, (self.recipes, more)))}):
            self.assertLessEqual({"open_recipe/part.py", "open_recipe/both.py", "open_recipe/both/__init__.py"},
                                 self.names("open_recipe.part"))

    def test_a_single_file_recipe_covers_the_python_files_beside_it(self):
        self.write(self.recipes / "flat_recipe.py")
        helper = self.write(self.recipes / "helper.py")
        self.write(self.recipes / "parts/deep.py")
        self.write(self.recipes / "data.json", "{}")
        self.write(self.recipes / "venv/lib/python3.12/site-packages/other.py")
        self.write(self.recipes / "dozo/shadowed.py")
        names = self.names("flat_recipe")
        self.assertEqual(names - {"dozo/core.py", "configs/research/workbench.json"},
                         {"flat_recipe", "helper.py", "parts/deep.py"})
        before = self.revision("flat_recipe")
        helper.write_text("version = 2\n")
        self.assertNotEqual(self.revision("flat_recipe"), before)

    def test_a_single_file_recipe_in_an_unsuitable_folder_is_refused(self):
        self.write(self.root / "site-packages/installed_recipe.py")
        with patch.dict(os.environ, {"PYTHONPATH": str(self.root / "site-packages")}), \
                self.assertRaisesRegex(ValueError, "own package folder"):
            execution_manifest(self.package, "installed_recipe")
        self.write(self.recipes / "flat_recipe.py")
        for i in range(4):
            self.write(self.recipes / f"other{i}.py")
        with patch.object(execution_revision, "MAX_BESIDE", 4), self.assertRaisesRegex(ValueError, "own package folder"):
            execution_manifest(self.package, "flat_recipe")

    def test_a_recipe_without_source_files_is_refused(self):
        with self.assertRaisesRegex(ValueError, "missing_recipe"):
            execution_manifest(self.package, "missing_recipe.study")
        (self.recipes / "empty_recipe").mkdir()
        with self.assertRaisesRegex(ValueError, "empty_recipe"):
            execution_manifest(self.package, "empty_recipe.study")

    def test_a_module_missing_from_a_package_that_exists_is_refused(self):
        self.write(self.package / "dozo/kept_recipe/study.py")
        self.assertIn("dozo/kept_recipe/study.py", self.names("dozo.kept_recipe.study"))
        # An operator's note keeps the folder of a removed recipe in place.
        self.write(self.package / "dozo/retired_recipe/notes.txt")
        for module in ("dozo.retired_recipe.study", "dozo.retired_recipe", "dozo.kept_recipe.retired"):
            with self.subTest(module), self.assertRaisesRegex(ValueError, f"{module}. This DOZO release does not contain it"):
                execution_manifest(self.package, module)
        self.write(self.recipes / "regular_recipe/__init__.py")
        self.write(self.recipes / "open_recipe/other.py")
        self.write(self.recipes / "flat_recipe.py")
        for module in ("regular_recipe.study", "open_recipe.study", "flat_recipe.study"):
            with self.subTest(module), self.assertRaisesRegex(ValueError, f"{module}. Install its package folder"):
                execution_manifest(self.package, module)

    def test_an_editor_lock_does_not_break_the_revision(self):
        self.write(self.recipes / "regular_recipe/__init__.py")
        before = self.revision("regular_recipe")
        # Emacs marks unsaved edits with a link that names no file.
        (self.recipes / "regular_recipe/.#study.py").symlink_to("user@host.1:2")
        self.assertEqual(self.revision("regular_recipe"), before)


class RecipeFormsTest(unittest.TestCase):
    """Admission, dispatch and the module check for a coin-flip recipe installed outside the release."""

    def setUp(self):
        self.fixture = fixtures.StudyRunTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = self.fixture.root
        self.recipes = self.root / "recipes"
        self.recipes.mkdir()

    def path(self, *folders):
        self.enterContext(patch.dict(os.environ, {"PYTHONPATH": os.pathsep.join(map(str, folders))}))

    def launch(self, **extra):
        return study_runs.launch(self.root, "alpha", "alice", {"study_id": "coin-flip", "phase": "pilot", **extra})

    def queue(self):
        with patch.object(study_runs, "_standalone_active", return_value=1):
            return self.launch(queue=True)

    def test_a_waiting_run_notices_a_change_in_a_package_without_init(self):
        folder = self.recipes / "open_recipe"
        folder.mkdir()
        recipe = Path(shutil.copy(coin.__file__, folder / "study.py"))
        self.path(self.recipes)
        self.fixture.register(module="open_recipe.study")
        self.assertTrue(study_runs.check_module(self.root, "open_recipe.study")["ok"])
        self.assertEqual(self.fixture.wait(self.launch())["state"], "completed")
        for change in (lambda: recipe.write_text(recipe.read_text() + "\n"), lambda: shutil.rmtree(folder)):
            waiting = self.queue()
            change()
            self.assertEqual(study_runs.dispatch(self.root), [])
            self.assertEqual(study_records.get(self.root, "alpha", waiting["id"])[1]["reason"], "code_changed")

    def test_a_run_records_that_its_sources_changed_while_it_was_active(self):
        folder = self.recipes / "open_recipe"
        folder.mkdir()
        self.path(self.recipes)
        self.fixture.register(module="open_recipe.study")
        for edit in ("pass", 'Path(__file__).with_name("helper.py").write_text("version = 2")'):
            # The recipe edits its own package, as somebody working in the checkout would.
            main = 'if __name__ == "__main__":\n'
            (folder / "study.py").write_text(Path(coin.__file__).read_text().replace(main, f"{main}    {edit}\n"))
            done = self.fixture.wait(self.launch())
            environment = done["runtime_environment"]
            self.assertEqual((done["state"], environment["code_changed"]), ("completed", False), done)
            self.assertEqual(environment["code_revision"]["revision"], done["code_revision"]["revision"])
            self.assertEqual(environment["code_revision_at_end"]["revision"] == done["code_revision"]["revision"], edit == "pass")

    def test_a_run_says_when_its_sources_cannot_be_read_again(self):
        folder = self.recipes / "open_recipe"
        folder.mkdir()
        self.path(self.recipes)
        self.fixture.register(module="open_recipe.study")
        main = 'if __name__ == "__main__":\n'
        remove = '    import shutil; shutil.rmtree(Path(__file__).parent)\n'
        (folder / "study.py").write_text(Path(coin.__file__).read_text().replace(main, main + remove))
        done = self.fixture.wait(self.launch())
        self.assertEqual((done["state"], done["runtime_environment"]["code_changed"]), ("completed", False), done)
        self.assertRegex(done["runtime_environment"]["code_revision_at_end"]["error"], "No source files were found")

    def test_a_recipe_the_gateway_cannot_find_fails_the_check_and_is_not_launched(self):
        study_only = self.root / "study-only"
        study_only.mkdir()
        shutil.copy(coin.__file__, study_only / "study_only_recipe.py")
        python = self.root / "python"
        python.write_text(f'#!/bin/sh\nPYTHONPATH="$PYTHONPATH:{study_only}" exec "{sys.executable}" "$@"\n')
        python.chmod(0o755)
        self.path(self.recipes)
        self.fixture.register(module="study_only_recipe")
        with patch.dict(os.environ, {study_records.INTERPRETER_ENV: str(python)}):
            check = study_runs.check_module(self.root, "study_only_recipe")
            self.assertEqual([row["ok"] for row in check["checks"]], [True, True, False], check)
            self.assertIn("both the gateway and the study interpreter", check["checks"][-1]["detail"])
            with self.assertRaisesRegex(ValueError, "study_only_recipe"):
                self.launch()
            self.assertEqual(study_records.runs(self.root, "alpha"), [])
            # The gateway finds the module, but the interpreter also has another part of its package.
            for base in (self.recipes, study_only):
                (base / "split_recipe").mkdir()
            shutil.copy(coin.__file__, self.recipes / "split_recipe/study.py")
            (study_only / "split_recipe/extra.py").write_text("")
            check = study_runs.check_module(self.root, "split_recipe.study")
            self.assertFalse(check["ok"])
            self.assertIn("different files", check["checks"][-1]["detail"])
        with patch.object(study_records, "code_revision", side_effect=PermissionError(13, "Permission denied", "helper.py")):
            check = study_runs.check_module(self.root, "split_recipe.study")
        self.assertIn("helper.py", check["checks"][-1]["detail"])


class SavedSettingsTest(unittest.TestCase):
    """Runs of an installed layout in a temporary folder, where a test may save the operator's settings."""

    def setUp(self):
        self.fixture = fixtures.StudyRunTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = self.fixture.root
        stage(TESTS.parent, self.root)
        self.enterContext(patch.object(study_runs, "PACKAGE_ROOT", self.root / "runtime"))
        self.enterContext(patch.object(study_records, "PACKAGE_ROOT", self.root / "runtime"))
        self.enterContext(patch.object(research_config, "CONFIG_PATH", self.root / "configs/research/workbench.json"))

    def save(self, **changes):
        return research_config.save_research_defaults(research_config.settings_revision(), changes).revision

    def test_a_waiting_run_starts_after_a_setting_was_saved_and_records_both_revisions(self):
        body = {"study_id": "coin-flip", "phase": "pilot", "queue": True}
        shipped = research_config.settings_revision()
        with patch.object(study_runs, "_standalone_active", return_value=1):
            job = study_runs.launch(self.root, "alpha", "alice", body)
        self.assertEqual((job["state"], job["settings_revision"]), ("waiting", {"admitted": shipped, "started": None}))
        saved = self.save(ui={"jobs_poll_ms": 3000})
        self.assertNotEqual(saved, shipped)
        self.assertEqual(study_runs.dispatch(self.root), [job["id"]])
        done = self.fixture.wait(job)
        self.assertEqual((done["state"], done["settings_revision"]), ("completed", {"admitted": shipped, "started": saved}), done)
        self.assertFalse(done["runtime_environment"]["code_changed"])


if __name__ == "__main__":
    unittest.main()
