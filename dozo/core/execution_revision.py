"""Content identity of the Python sources and project configuration a Study can run."""
import hashlib
from importlib.machinery import PathFinder
import json
import os
from pathlib import Path
import subprocess
import sys

from dozo.core.records import file_hash

# Settings an operator saved on the page (see dozo/core/research_config.py). They stay on this installation
# and have a revision of their own, so saving one does not make a waiting run stale.
SAVED_SETTINGS = "workbench.overrides.json"
SKIPPED = {"__pycache__", "node_modules", "dist", ".git"}
MAX_BESIDE = 5000  # Files and folders next to a single-file recipe that are searched for modules it can import.


def is_operator_file(name):
    """Whether the manifest name ``name`` is a local override or a saved setting instead of released code."""
    filename = name.rsplit("/", 1)[-1]
    return ".local." in filename or name.startswith("configs/") and filename == SAVED_SETTINGS


def is_code(name):
    """Whether the code revision covers the manifest name ``name``. A remote run's bundle starts from the same files."""
    return Path(name).suffix in {".py", ".json", ".toml"} and not is_operator_file(name)


def _beside(top, recipe):
    """A single-file recipe and the Python files it can import from its own folder: ``{name: path}``.

    Which of them it imports is known only while it runs, so all of them count. A folder of installed
    packages, or a large tree, would tie the run to files it has nothing to do with and is refused.
    """
    advice = f"Move the recipe module {top} into its own package folder. {recipe.parent} "
    if recipe.parent.name in ("site-packages", "dist-packages"):
        raise ValueError(advice + "holds installed packages.")
    files, seen = {top: recipe}, 0
    for folder, dirs, filenames in os.walk(recipe.parent):
        folder = Path(folder)
        # Python imports only from folders named like identifiers, and dozo always comes from the platform.
        dirs[:] = sorted(d for d in dirs if d.isidentifier() and d not in SKIPPED
                         and not (folder == recipe.parent and d in ("dozo", "configs")))
        seen += len(dirs) + len(filenames)
        if seen > MAX_BESIDE:
            raise ValueError(advice + f"holds more than {MAX_BESIDE} files, too many to pin.")
        for path in (folder / filename for filename in sorted(filenames)):
            name = path.relative_to(recipe.parent).as_posix()
            if path != recipe and path.suffix == ".py" and is_code(name) and path.is_file():
                files[name] = path
    return files


def _has_source(folders, parts):
    """Whether the dotted path ``parts`` names a Python file or a package below one of the package ``folders``."""
    for folder in folders:
        path = folder.joinpath(*parts)
        if (parts and path.with_suffix(".py").is_file()
                or any((path / name).is_file() for name in ("__init__.py", "__main__.py"))):
            return True
    return False


def execution_revision(package, module=None):
    return execution_manifest(package, module)[0]


def execution_manifest(package, module=None):
    """Return the runtime revision and the source paths and digests used to compute it.

    They cover the ``dozo`` package, the released configuration and the recipe: the whole package folder of
    ``module``, with or without an ``__init__.py``, or the Python files beside a single-file module. Raises
    ValueError when no source file of ``module`` can be found or pinned, because a run would then record a
    revision that says nothing about its recipe. The package alone does not count: a release can drop one
    module of a package and keep the others.
    """
    package = Path(package)
    checkout = (package / ".git").exists()
    release = package if (package / "configs").is_dir() else package.parent
    roots, files = [("dozo", package / "dozo"), ("configs", release / "configs")], {}
    top, *parts = module.split(".") if module else [None]
    found = not module or top == "dozo" and _has_source([package / "dozo"], parts)
    if module and top != "dozo":
        search = [str(package), *filter(None, os.environ.get("PYTHONPATH", "").split(os.pathsep)), *sys.path]
        spec = PathFinder.find_spec(top, search)
        origin = Path(spec.origin) if spec and spec.origin and Path(spec.origin).is_file() else None
        if origin and not spec.submodule_search_locations:
            files.update((name, (path, file_hash(path))) for name, path in _beside(top, origin).items())
            found = not parts
        elif spec and spec.submodule_search_locations:
            # A package without __init__.py has no origin, and its parts can lie on several search paths.
            folders = [origin.parent] if origin else list(dict.fromkeys(Path(part).resolve() for part in spec.submodule_search_locations))
            roots += [(top, folder) for folder in folders]
            found = _has_source(folders, parts)
    first = {}  # The folder that holds each subpackage first on the search path.
    for name, root in roots:
        for folder, dirs, filenames in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in SKIPPED)
            inside = "/".join((name, *Path(folder).relative_to(root).parts))
            other = first.setdefault(inside, folder)
            # Python imports a subpackage with an __init__.py from one folder. The revision and a remote run's
            # bundle merge the parts of a package and would mix in files that no import here reads.
            if folder not in (other, str(root)) and any((Path(f) / "__init__.py").is_file() for f in (other, folder)):
                raise ValueError(f"The recipe package {inside} is in both {other} and {folder}, and Python imports it from "
                                 "one of them only. Keep it in one place.")
            for filename in sorted(filenames):
                path = Path(folder) / filename
                if not is_code(name + "/" + filename):
                    continue
                if path.is_symlink():
                    if not path.exists():
                        continue  # For example the lock an editor leaves beside a file with unsaved changes.
                    target = path.resolve(strict=True)
                    if is_operator_file(name + "/" + target.name) or not any(target.is_relative_to(base.resolve()) for base in
                                                            (root, release / "examples")):
                        continue
                # The first part on the search path wins, as in an import.
                files.setdefault(name + "/" + path.relative_to(root).as_posix(), (path, file_hash(path)))
    for name, (path, _) in files.items():
        other = files.get(name.removesuffix(".py") + "/__init__.py")
        # Of a module and a package of one name in two folders, Python imports the first on the search path. In the
        # single folder of a remote run's bundle it imports the package.
        if other and other[0].parent.parent != path.parent:
            raise ValueError(f"The recipe holds both the module {path} and the package {other[0].parent}, and Python imports "
                             "one of them only. Keep one.")
    if module and not (found and any(name.split("/", 1)[0] == top for name in files)):
        raise ValueError(f"No source files were found for the recipe module {module}. " + (
            "This DOZO release does not contain it. Install the recipe in a package folder of its own and register "
            "that module." if top == "dozo" else
            "Install its package folder on a Python path that both the gateway and the study interpreter read."))
    if not files:
        return None, files
    content = {name: digest for name, (_, digest) in files.items()}
    runtime_digest = hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    result = {"source": "checkout-runtime" if checkout else "installed-runtime", "revision": runtime_digest, "dirty": False}
    if checkout:
        def git(*args):
            return subprocess.check_output(["git", "-C", str(package), *args], stderr=subprocess.DEVNULL,
                                           stdin=subprocess.DEVNULL, timeout=8, text=True).strip()
        result.update(commit=git("rev-parse", "HEAD"), dirty=bool(git("status", "--porcelain", "--", "dozo", "configs")))
    else:
        receipt = release / "var/dozo/releases/simulation.json"
        result["release_receipt_sha256"] = file_hash(receipt) if receipt.is_file() else None
    return result, files
