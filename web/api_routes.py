"""One row per API address. Logging, admission, dispatch, validators, compression and workspace rules read it."""
from dataclasses import dataclass
from importlib import import_module
import re


@dataclass(frozen=True)
class Route:
    """``prefix`` and every path below it; the longest matching prefix wins.

    ``etag``, ``gzip``, ``creates`` and ``shared`` hold suffixes of the prefix: "" is the prefix itself and
    "*" is everything at or below it.
    """
    prefix: str
    handler: str              # "module:function", called as function(h, path, actor)
    # Some administrative endpoints have no subresources. Conversely, a bare family name
    # need not enter a handler which accepts only subresources.
    paths: tuple = ("*",)     # exact suffixes, "*" for all, "/*" for descendants only
    own_auth: str | None = None  # "machine" verifies a credential, "account" owns login or session checks
    scoped: bool = False      # workspace_scope.authorize runs first
    admin: bool = False       # platform administrators only
    etag: tuple = ()
    gzip: tuple = ()
    rows: tuple | None = None  # (record kind, response key) of a list filtered to the workspace
    owned: bool = False       # each row gains its owner from the grant
    records: tuple = ()       # ((pattern below the prefix, record kind), ...); group 1 is the ID
    creates: tuple = ()       # editor POSTs that create a record in the workspace
    shared: tuple = ()        # reads open to every member


READ = re.compile(
    r"/api/arena/imports/(?:jobs(?:/[a-f0-9]{32})?|papers(?:/[a-f0-9]{32}/evidence)?|submissions(?:/[a-f0-9]{32}/evidence)?|credentials)"
)
SNAPSHOT = re.compile(r"/api/arena/imports/(import-[0-9a-f]{32})/snapshot/([a-f0-9]{64})")
PREFERENCES = "/api/arena/preferences"


ALL = ("*",)
SCENE = r"/(scene-[0-9a-f]{64})(?:/.*)?"
ROUTES = (
    Route("/api/v1/arena", "arena_exchange:machine", paths=("/*",), own_auth="machine"),
    Route("/api/compute/agent.py", "compute_api:serve_agent", paths=("",), own_auth="machine"),
    Route("/api/compute/agent", "compute_api:serve_agent", paths=("/*",), own_auth="machine"),
    Route("/api/auth", "auth_routes:serve_auth", paths=("/*",), own_auth="account"),
    Route("/api/admin/directory", "auth_routes:serve_auth", paths=("",), own_auth="account", etag=("",)),
    Route("/api/workcell/admission", "hardware_registry:serve_admission", paths=("",)),
    Route("/api/integrations/adapters", "adapter_api:serve", etag=ALL),
    Route("/api/compute", "compute_api:serve", paths=("/*",)),
    Route("/api/notifications", "notification_api:serve"),
    Route("/api/home", "home_api:serve", paths=("/*",)),
    Route("/api/hub/imports", "hub_api:serve_hub", etag=ALL),
    Route("/api/hardware/instances", "hardware_instances:serve", paths=("",)),
    Route("/api/hardware/observations", "hardware_observations:serve"),
    Route("/api/hardware/library", "hardware_library:serve", etag=("",)),
    Route("/api/admin/hardware", "hardware_registry:serve_inventory", paths=("",), admin=True),
    Route("/api/admin/listener", "listener_settings:serve_listener", paths=("", "/apply"), admin=True),
    Route("/api/calibrations", "calibration_api:serve_calibrations"),
    Route("/api/access", "workspace_scope:serve_management", paths=("/*",), etag=("/resources", "/audit")),
    Route("/api/scenes", "scene_api:serve_scenes", scoped=True, etag=ALL, rows=("scene", "scenes"), records=((SCENE, "scene"),),
          creates=("",), shared=("/catalog", "/discover", "/package", "/asset-thumbnail", "/asset-preview", "/asset-mesh", "/asset-material")),
    Route("/api/scenes/files", "scene_api:serve_scenes", scoped=True, etag=ALL, rows=("scene", "files"), records=((SCENE, "scene"),)),
    Route("/api/scenes/runs", "scene_api:serve_scenes", scoped=True, etag=ALL, gzip=("",), rows=("scene-run", "runs"), owned=True,
          records=((r"/(scene-run-[0-9a-f]{32})(?:/.*)?", "scene-run"),), creates=("",)),
    Route("/api/research", "research_api:serve_research", paths=("/*",), scoped=True, etag=ALL, shared=("/config", "/settings")),
    Route("/api/data", "research_api:serve_research", paths=("/*",), scoped=True, etag=ALL),
    Route("/api/data/sources", "research_api:serve_research", scoped=True, etag=ALL, rows=("run", "sources")),
    Route("/api/data/versions", "research_api:serve_research", scoped=True, etag=ALL, rows=("dataset", "versions"),
          records=((r"/(ds-[0-9a-f]{32})(?:/.*)?", "dataset"),), creates=("",)),
    Route("/api/training", "research_api:serve_research", paths=("/*",), scoped=True, etag=ALL,
          creates=("/foundation/datasets",), shared=("/foundation/preflight",)),
    Route("/api/training/jobs", "research_api:serve_research", scoped=True, etag=ALL, gzip=("",), rows=("training", "jobs"), owned=True,
          records=((r"/(train-[0-9a-f]{32})(?:/.*)?", "training"),), creates=("",)),
    Route("/api/training/vla", "research_api:serve_research", scoped=True, etag=ALL, gzip=("",), rows=("vla", "runs"), owned=True,
          records=((r"/runs/(vla-[0-9a-f]{32})(?:/.*)?", "vla"),), creates=("/runs",)),
    Route("/api/training/checkpoints", "research_api:serve_research", scoped=True, etag=ALL, gzip=("",),
          records=((r"/(train-[0-9a-f]{32})", "training"), (r"/(vla-[0-9a-f]{32})", "vla"))),
    Route("/api/studies", "study_api:serve_studies", paths=("/*",), scoped=True, etag=ALL, gzip=("/catalog", "/runs")),
    Route("/api/rsi", "rsi_api:serve_rsi", paths=("/*",), scoped=True, etag=ALL, gzip=("/lines",)),
    Route("/api/arena", "arena_api:serve", scoped=True, etag=ALL, gzip=("",), creates=("/pull", "/stop", "/review"), shared=("",)),
    Route("/api/ra", "ra_api:serve", paths=("/*",), scoped=True, etag=("/sessions",)),
    Route("/api/mujoco", "live_events:serve", scoped=True),
    Route("/api/isaac-grasp", "live_events:serve", scoped=True),
    Route("/api/sim/telemetry", "telemetry_archive:serve", paths=("",), scoped=True, gzip=("",)),
    Route("/api/sim/catalog", "launch_api:serve_catalog", paths=("",), scoped=True, etag=("",), shared=("",)),
    Route("/api/runs", "workbench_runs:serve", scoped=True, etag=ALL, records=((r"/([^/]+)/(?:[^/]+)", "run"),)),
    Route("/api/runs/library", "workbench_runs:serve", scoped=True, etag=ALL, rows=("run", "records"), owned=True),
    Route("/api/launch", "launch_api:serve", paths=("",), scoped=True, creates=("",), shared=("",)),
)
_ORDER = sorted(ROUTES, key=lambda r: len(r.prefix), reverse=True)


def match(path):
    """The route that owns ``path``, or None."""
    for route in _ORDER:
        if has(route, "paths", path):
            return route
    return None


def has(route, field, path):
    """Whether ``path`` is listed in the route's suffix field ``field``."""
    if route is None or not path.startswith(route.prefix):
        return False
    suffix = path[len(route.prefix):]
    if suffix and not suffix.startswith("/"):
        return False
    listed = getattr(route, field)
    return "*" in listed or suffix in listed or (suffix.startswith("/") and "/*" in listed)


FAMILIES = {r.prefix.split("/")[2] for r in ROUTES}
LISTS = {r.prefix: r.rows for r in ROUTES if r.rows}
OWNED_LISTS = {r.prefix for r in ROUTES if r.owned}
DETAILS = tuple((re.escape(r.prefix) + pattern, kind) for r in _ORDER for pattern, kind in r.records)
CREATE = {r.prefix + s for r in ROUTES for s in r.creates}
SHARED_READS = {r.prefix + s for r in ROUTES for s in r.shared}


def handler(route):
    """The route's handler, imported on first use."""
    module, name = route.handler.split(":")
    return getattr(import_module(module), name)
