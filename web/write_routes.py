"""Every write that a signed-in browser may send to the research gateway, as ``METHOD path``.

``access_gateway.allow`` answers 404 for a write that is not listed here, after the session check and before a
handler runs. A name in braces stands for one path segment, which the handler itself validates. A person can lose
a role while a long request is still arriving, so the handler of each route rechecks the role where the change is
stored. ``web/tests/test_write_routes.py`` takes the role away between the headers and the body of every route
in this list, and fails for a route it does not know.

Sign-in and account administration (``/api/auth/``, ``/api/admin/directory``) keep their own list,
``auth_routes.MUTATIONS``. Requests with a machine key or an Arena credential never pass this list.
"""

import re

WRITES = (
    # Simulation, scenes and runs
    "POST /api/launch",
    "POST /api/runs/{run}/trash",
    "POST /api/runs/{run}/restore",
    "POST /api/runs/{run}/cancel",
    "POST /api/scenes",
    "POST /api/scenes/files/{scene}",
    "POST /api/scenes/templates",
    "POST /api/scenes/runs",
    "POST /api/scenes/runs/{run}/cancel",
    "POST /api/scenes/reconstructions",
    "POST /api/scenes/assets/download",
    "POST /api/scenes/assets/register",
    "POST /api/scenes/assets/{asset}/install",
    # World transfer
    "POST /api/scenes/worlds",
    "POST /api/scenes/worlds/pendulum-fit",
    "POST /api/scenes/worlds/physics-fit",
    "POST /api/scenes/worlds/studies/jobs",
    "POST /api/scenes/worlds/studies/jobs/{campaign}/cancel",
    "POST /api/scenes/worlds/{family}/measured-reference",
    "POST /api/scenes/worlds/{family}/materialize",
    "POST /api/scenes/worlds/{family}/matrix",
    "POST /api/scenes/worlds/{family}/station-protocol",
    "POST /api/scenes/worlds/{family}/position-check",
    "POST /api/scenes/worlds/{family}/evaluation",
    "POST /api/scenes/worlds/{family}/handover",
    "POST /api/scenes/worlds/{family}/trial-plan",
    "POST /api/scenes/worlds/{family}/physical-trial",
    "POST /api/scenes/worlds/{family}/physical-assessment",
    "POST /api/scenes/worlds/{family}/trials/{trial}/frame",
    "POST /api/scenes/worlds/{family}/trials/{trial}/finalize",
    "POST /api/scenes/worlds/{family}/trials/{trial}/release",
    "POST /api/scenes/worlds/{family}/trials/{trial}/revision",
    # Data, training and research settings
    "POST /api/data/versions",
    "PUT /api/data/versions/{version}/annotations/{run}",
    "PUT /api/data/versions/{version}/augmentation",
    "POST /api/training/jobs",
    "POST /api/training/jobs/{job}/cancel",
    "POST /api/training/jobs/{job}/retry",
    "POST /api/training/vla/runs",
    "POST /api/training/vla/runs/{run}/cancel",
    "POST /api/training/foundation/datasets",
    "PUT /api/training/checkpoints/{run}",
    "PUT /api/research/workspace-defaults",
    "PUT /api/research/config",
    "PUT /api/research/node-reclamation",
    # Studies and RSI lines
    "POST /api/studies/runs",
    "POST /api/studies/sweeps",
    "POST /api/studies/registry",
    "POST /api/studies/runs/{run}/notes",
    "POST /api/studies/runs/{run}/cancel",
    "POST /api/studies/sweeps/{sweep}/pause",
    "POST /api/studies/sweeps/{sweep}/resume",
    "POST /api/studies/sweeps/{sweep}/cancel",
    "POST /api/studies/sweeps/{sweep}/stop",
    "POST /api/rsi/lines",
    "POST /api/rsi/lines/{line}/pause",
    "POST /api/rsi/lines/{line}/resume",
    "POST /api/rsi/lines/{line}/cancel",
    "POST /api/rsi/lines/{line}/approve",
    "POST /api/rsi/lines/{line}/decline",
    "POST /api/rsi/lines/{line}/retry",
    "POST /api/rsi/lines/{line}/rollback",
    # Arena
    "POST /api/arena/pull",
    "POST /api/arena/stop",
    "POST /api/arena/review",
    "POST /api/arena/preferences",
    "POST /api/arena/imports/preview",
    "POST /api/arena/imports/save",
    "POST /api/arena/imports/refresh",
    "POST /api/arena/imports/remove",
    "POST /api/arena/imports/jobs",
    "POST /api/arena/imports/jobs/upload",
    "POST /api/arena/imports/jobs/table",
    "POST /api/arena/imports/papers/save",
    "POST /api/arena/imports/credentials/issue",
    "POST /api/arena/imports/credentials/revoke",
    "POST /api/arena/imports/submissions/review",
    # Research assistant
    "POST /api/ra/settings",
    "POST /api/ra/plan-access",
    "POST /api/ra/keys",
    "POST /api/ra/models/refresh",
    "POST /api/ra/sessions",
    "POST /api/ra/sessions/{session}/turns",
    "POST /api/ra/sessions/{session}/stop",
    "POST /api/ra/sessions/{session}/approvals",
    "POST /api/ra/sessions/{session}/rename",
    "POST /api/ra/sessions/{session}/delete",
    "POST /api/ra/sessions/{session}/fork",
    # Integrations, machines and workspace files
    "POST /api/integrations/adapters",
    "POST /api/integrations/adapters/wheels",
    "POST /api/integrations/adapters/wheels/{digest}/delete",
    "POST /api/integrations/adapters/{adapter}/{version}/predict",
    "POST /api/integrations/adapters/{adapter}/{version}/archive",
    "POST /api/integrations/adapters/{adapter}/{version}/restore",
    "POST /api/integrations/adapters/{adapter}/{version}/delete",
    "POST /api/hub/imports",
    "POST /api/hub/imports/{import}/cancel",
    "POST /api/hub/imports/{import}/delete",
    "POST /api/compute/settings",
    "POST /api/compute/machines",
    "POST /api/access/files",
    "POST /api/access/resources",
    # The account's own records
    "POST /api/notifications/read",
    "POST /api/notifications/dismiss",
    "POST /api/notifications/preferences",
    "POST /api/home/layout",
    # Workcell, hardware and the listener
    "POST /api/workcell/admission",
    "POST /api/workcell-controls/{request}/prepare",
    "POST /api/workcell-controls/{request}/cancel",
    "POST /api/table/refit",
    "POST /api/calibrations",
    "POST /api/calibrations/{calibration}/capture",
    "POST /api/calibrations/{calibration}/mark",
    "POST /api/calibrations/{calibration}/accept",
    "POST /api/hardware/observations/{device}",
    "POST /api/hardware/library",
    "POST /api/hardware/library/packages",
    "POST /api/admin/hardware",
    "POST /api/admin/listener",
    "POST /api/admin/listener/apply",
)
# Distinguish the board editor from the exchange API while keeping one list of writable addresses.
_ARENA = {line.split()[1] for line in WRITES if line.startswith("POST /api/arena/imports/")}
ARENA_EXCHANGE = {path for path in _ARENA if path.split("/")[4] in {"jobs", "papers", "credentials", "submissions"}}
IMPORT_ACTIONS = _ARENA - ARENA_EXCHANGE

_PATTERNS = {route: re.compile(re.sub(r"\\\{[a-z]+\\\}", "[^/]+", re.escape(route)) + r"\Z") for route in WRITES}


def match(method, path):
    """The entry of ``WRITES`` that names this write, or None. A literal segment wins over a name in braces."""
    line = f"{method} {path}"
    if line in _PATTERNS:
        return line
    return next((route for route, pattern in _PATTERNS.items() if pattern.fullmatch(line)), None)
