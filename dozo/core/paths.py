"""Locate the authored Python packages, configuration tree and shipped example data.

In a checkout they share a parent. On the lab GPU host the Python packages
sit under runtime/ while configs/ and examples/ sit together at the release root.
"""
from pathlib import Path
import re

from dozo.core.records import IntegrityError


def configuration_directory(package_root: Path) -> Path:
    for candidate in (package_root / 'configs', package_root.parent / 'configs'):
        if (candidate / 'project/site.json').is_file():
            return candidate
    raise FileNotFoundError(f"Cannot locate DOZO configs/project/site.json from {package_root}")


PACKAGE_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = configuration_directory(PACKAGE_ROOT)
EXAMPLES_DIR = CONFIG_DIR.parent / "examples"

RUN_ID = re.compile(r"vla-[a-f0-9]{32}")


def vla_run_path(root, identity):
    """The folder of run ``identity``, which need not exist.

    Raises KeyError for a value that is not a run ID and IntegrityError when the folder is a symbolic link.
    Applies no workspace rule.
    """
    if not isinstance(identity, str) or not RUN_ID.fullmatch(identity):
        raise KeyError("Unknown VLA run")
    folder = root / "var/dozo/vla/runs" / identity
    if folder.is_symlink():
        raise IntegrityError("Invalid VLA run directory")
    return folder
