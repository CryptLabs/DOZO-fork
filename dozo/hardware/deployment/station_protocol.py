"""Export the installed station receiver's compatibility without opening a device."""
import argparse
import json
import math
from pathlib import Path
import re
import time

from dozo.data.integrity import digest_json

EXECUTABLE_VERSIONS = (2,)
# Encoder angles in radians of the commissioned jaw. Reports of older receivers do not have them.
JAW_ENDPOINTS = ("gripper_open_rad", "gripper_closed_rad")


def report(config, timestamp=None):
    if config.get("schema") != "dozo.physical.ros_station.v1" or config.get("commissioned") is not True:
        raise ValueError("Select the commissioned station profile.")
    record = {"schema":"dozo.physical.station_protocol.v1", "supported_handover_versions":list(EXECUTABLE_VERSIONS),
              "max_handover_version":max(EXECUTABLE_VERSIONS), "commissioning_sha256":digest_json(config),
              "reported_at":time.time() if timestamp is None else timestamp}
    for k in ("device_id", "camera_id", "camera_serial", "calibration_id"):
        record[k] = config.get(k)
    if all(k in config for k in JAW_ENDPOINTS):
        record.update({k: config[k] for k in JAW_ENDPOINTS})
    return validate(record)


def validate(record):
    required = {"schema","device_id","camera_id","camera_serial","calibration_id","supported_handover_versions",
                "max_handover_version","commissioning_sha256","reported_at"}
    if not isinstance(record, dict) or set(record) not in (required, required | set(JAW_ENDPOINTS)) or record["schema"] != "dozo.physical.station_protocol.v1":
        raise ValueError("Expected a station receiver capability report.")
    versions = record["supported_handover_versions"]
    if (not isinstance(versions, list) or not versions or len(versions) > 32
            or any(type(v) is not int or not 1 <= v <= 32 for v in versions) or len(set(versions)) != len(versions)
            or type(record["max_handover_version"]) is not int or record["max_handover_version"] != max(versions)
            or any(not isinstance(record[k], str) or not 0 < len(record[k]) <= 128
                   for k in ("device_id","camera_id","camera_serial","calibration_id"))
            or not re.fullmatch("[0-9a-f]{64}", str(record["commissioning_sha256"]))
            or type(record["reported_at"]) not in (int,float) or not math.isfinite(record["reported_at"]) or record["reported_at"] <= 0):
        raise ValueError("Invalid station capability fields or supported protocol versions.")
    jaw = [record[k] for k in JAW_ENDPOINTS if k in record]
    if jaw and (any(type(v) not in (int, float) or not math.isfinite(v) for v in jaw) or jaw[0] <= jaw[1]):
        raise ValueError("The reported open jaw angle must be larger than the closed jaw angle.")
    return record


def matches(active, pinned):
    """Compare two reports of one receiver, whenever they were made.

    A report without jaw endpoints matches one that has them. The commissioning digest covers their values.
    """
    return all(active.get(k) == pinned.get(k) for k in active.keys() | pinned.keys()
               if k != "reported_at" and not (k in JAW_ENDPOINTS and (k not in active or k not in pinned)))


def latest(family, device_id):
    return next((e["receipt"]["protocol"] for e in reversed(family["events"]) if e["event"] == "station_protocol"
                 and e["receipt"]["protocol"]["device_id"] == device_id), None)


def current(family, package):
    active = latest(family, package["device_id"])
    pinned = package.get("station_protocol")
    if not active or not pinned or not matches(active, pinned):
        raise ValueError("The station capability or commissioning profile changed. Prepare a new handover.")
    if pinned.keys() - active.keys():  # A receiver that does not report a field refuses a package that has it.
        raise ValueError("The station runs an older receiver than this handover was prepared for. Prepare a new handover.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commissioning", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(report(json.loads(args.commissioning.read_bytes())),indent=2,allow_nan=False))


if __name__ == "__main__":
    main()
