"""Installed assistant profile, data root, and field checks shared by settings and transcripts.

The profile file is ``configs/assistant/assistant.json``. Its top-level object has
``schema_version`` (int, must be 1), ``providers``, ``workspace_defaults``,
``personal_defaults``, and ``worker``. Provider entries carry the registry fields
``registry.check`` validates. Callers must not cache the return value across a process
restart; ``profile`` is cached for the life of the process.
"""
from functools import lru_cache
import json
from pathlib import Path

from dozo.core.paths import CONFIG_DIR

# Lowest and highest value of the numbers under ``worker``. The configuration manual lists the same ranges.
WORKER_LIMITS = {
    "approval_timeout_s": (1, 86400),
    "turn_timeout_s": (1, 86400),
    "text_artifact_bytes": (1024, 1048576),
    "catalog_refresh_s": (60, 2592000),
    "catalog_retry_s": (1, 86400),
    "catalog_scan_s": (1, 3600),
}


@lru_cache(maxsize=1)
def profile():
    """Load and check the installed assistant profile.

    Returns:
        dict: The parsed profile. ``schema_version`` is ``1``. ``providers``
        maps a provider id (``"anthropic"``, ``"openai"``, ``"google"``,
        ``"openrouter"``, ``"flock"``, ``"local"``, ``"claude-code"``,
        ``"codex"``) to ``label``, ``api``, ``kind``, and for a hosted provider
        ``models_url`` plus ``catalog_format``.
        Hosted ``catalog_format`` is ``"anthropic"``, ``"google"``, or ``"bearer"``.

    Raises:
        ValueError: The file is not an object, ``schema_version`` is not the
        integer ``1``, or a number under ``worker`` is missing or out of range.
        OSError: The profile file cannot be read.
        json.JSONDecodeError: The profile is not JSON.

    Example:
        ``profile()["worker"]["text_artifact_bytes"]`` is the integer byte cap
        for a workspace text tool, currently 24576 in the checked-in profile.
    """
    data = json.loads((CONFIG_DIR / "assistant/assistant.json").read_text())
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("Unsupported assistant profile schema_version (expected 1).")
    from . import registry
    registry.check(data)
    for name, (low, high) in WORKER_LIMITS.items():
        _int(data["worker"].get(name), low, high, f"worker.{name} in configs/assistant/assistant.json")
    return data


def home(root):
    """Return the assistant data directory, creating it as a private directory.

    Args:
        root (str | pathlib.Path): Research data root, the same root training
            runs and the arena use.

    Returns:
        pathlib.Path: ``{root}/var/dozo/ra``, mode ``0o700``. This directory
        holds ``settings.sqlite3``, ``keys.json``, and ``sessions/``.

    Example:
        ``home("/tmp/lab")`` is ``Path("/tmp/lab/var/dozo/ra")``.
    """
    path = Path(root) / "var/dozo/ra"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _choice(value, options, label):
    """Require ``value`` to be one of ``options``.

    Args:
        value: Candidate. Compared with ``in``, so the type must match the
            options. ``options`` may be a tuple, dict, or dict keys view.
        options: Allowed values.
        label (str): Field name used in the error, for example ``"origin"``.

    Returns:
        The same object as ``value`` when it is allowed.

    Raises:
        ValueError: ``value`` is not in ``options``. The message is
        ``"Choose a valid {label}."``.
    """
    if value not in options:
        raise ValueError(f"Choose a valid {label}.")
    return value


def _int(value, low, high, label):
    """Require a real ``int`` inside a closed range. Booleans are rejected.

    Args:
        value: Candidate. ``type(value) is int``; ``True`` and ``False`` fail.
        low (int): Inclusive lower bound.
        high (int): Inclusive upper bound.
        label (str): Field name used in the error.

    Returns:
        int: ``value`` unchanged.

    Raises:
        ValueError: The value is not an int or is outside ``[low, high]``.
    """
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label} must be a whole number from {low} to {high}.")
    return value


def _bool(value, label):
    """Require a real ``bool``. The integers 0 and 1 are rejected.

    Args:
        value: Candidate. ``isinstance(value, bool)`` must be true.
        label (str): Field name used in the error.

    Returns:
        bool: ``value`` unchanged.

    Raises:
        ValueError: ``value`` is not a bool. The message says the field must
        be on or off.
    """
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be on or off.")
    return value


def validate_text(value, limit, label, *, empty=False):
    """Require a short string and return it stripped.

    Control characters other than newline and tab are rejected. The length
    check uses the string before stripping, so surrounding spaces count.

    Args:
        value: Candidate. Must be ``str``.
        limit (int): Maximum length in characters, inclusive.
        label (str): Field name used in the error.
        empty (bool): When false, a blank or whitespace-only string is rejected.
            When true, ``""`` is returned as ``""``.

    Returns:
        str: ``value.strip()``.

    Raises:
        ValueError: The value is not a string, is too long, is blank when
        ``empty`` is false, or contains a forbidden control character.
        The message is ``"Enter a valid {label} (up to {limit} characters)."``.

    Example:
        ``validate_text("  gripper\\n", 160, "title")`` returns ``"gripper"``.
        ``validate_text("", 4000, "instruction", empty=True)`` returns ``""``.
    """
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()) \
            or any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise ValueError(f"Enter a valid {label} (up to {limit} characters).")
    return value.strip()
