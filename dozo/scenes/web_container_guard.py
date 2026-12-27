"""Keep web simulation leases until Docker confirms the run's container is gone."""

import json
import os
from pathlib import Path

from dozo.core import run_guard
from dozo.core.paths import CONFIG_DIR
from dozo.scenes.process_guard import CONTAINER_RUN, remove_container


def cleanup_container(marker, settings=None):
    """A missing receipt means no container was created, e.g. a failed camera preflight."""
    if marker.is_file() and not marker.is_symlink() and CONTAINER_RUN.fullmatch(marker.stem):
        remove_container(marker.stem, settings or _settings())
        marker.unlink(missing_ok=True)


def _settings():
    return json.loads((CONFIG_DIR / "simulation/scene-runtime.json").read_text())["container_cleanup"]


if __name__ == "__main__":
    identity = os.environ["DOZO_SIM_RUN_ID"]
    if not identity.startswith("web-") or not CONTAINER_RUN.fullmatch(identity):
        raise ValueError("Invalid web container identity")
    marker = Path(os.environ["DOZO_ROOT"]) / "logs" / (identity + ".cid")
    # Pin cleanup policy before the client can ask Docker to create anything.
    settings = _settings()
    raise SystemExit(run_guard.main(release=lambda: cleanup_container(marker, settings)))
