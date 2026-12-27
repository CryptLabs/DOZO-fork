"""Compare recorded outcomes and profile measurement coverage in the visible run library."""

from functools import lru_cache
import re

from workbench_project import load_project

load_project()
from dozo.robot_learning.evaluation.archive import experiment_record, summarize_records
from dozo.simulation.grasp_settings import grasp_revision
from workbench_native import RUN, cli_folder, directory, read, regular


@lru_cache(maxsize=8192)
def _read_version(path, stamp):
    return read(path, strict=True)


def _native(archives, row, name):
    run_id = row["id"]
    try:
        folder = archives / run_id if re.fullmatch(RUN, run_id) else cli_folder(archives, run_id)
        if folder is None or not directory(folder):
            return {}
        path = folder / name
        stamp = regular(path)
        if not stamp:
            return {}
        if row.get("state") in ("queued", "starting", "running", "stopping"):
            return read(path)
        return _read_version(path, (stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns))
    except (OSError, ValueError):
        # The cache stores only successful reads. Retry transient failures even if the file did not change.
        return {}


def _method(row):
    if row.get("method"):
        return row["method"]
    return "Method unrecorded"


def _partial(archives, row, result):
    """What the files of a run say about its model and conditions when its result does not.

    The localizer names its model in decision.json. The agentic policy names it in policy_manifest.json before
    its first model call, so a run that reaches its time limit or gets no tool call still has a model.
    """
    if result.get("model"):
        return {}
    partial = {**_native(archives, row, "policy_manifest.json"), **_native(archives, row, "decision.json")}
    if not result and (settings := _native(archives, row, "grasp-config.json")):
        try:
            partial["grasp_config_revision"] = grasp_revision(settings)
        except ValueError:
            pass  # The file holds a number that is not finite, so no simulator ran with it.
    return partial


def run_insights(root, rows):
    """Summarize operator-visible records, scored by simulator/task/method/model and recorded engine/revisions.

    Reads the native result of a run, or its decision and policy manifest when it stopped without one. The
    directory index supplies record identity and launcher state. A completed camera hold and
    a budget-limited policy episode therefore stay in the coverage counts without becoming
    failed task trials.
    """
    archives = root / "var/runs"
    records = []
    for row in rows:
        if row["trashed"]:
            continue
        result = _native(archives, row, "result.json")
        records.append(experiment_record(row, result, _method(row), _partial(archives, row, result)))
    return summarize_records(records)
