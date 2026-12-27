#!/usr/bin/env python3
"""DOZO compute agent: report this machine's GPUs, processes, CPU, memory and disk to the research gateway.

Standard library only, so it runs on a fresh GPU server, a cloud pod or a Jetson:

    python3 dozo-agent.py --server https://lab.example --join <code>   # first run, prints nothing secret
    python3 dozo-agent.py --server https://lab.example                 # later runs reuse the saved key

The agent only opens outgoing requests and never listens on the network. It runs no command it receives:
a study phase placed on this machine runs as `python -m <registered recipe module>` from a code bundle whose
SHA-256 the gateway names, with parent files checked against their pinned digests. Every file the recipe writes
is uploaded with its digest. Start with --no-jobs to report measurements only.
Process reports carry a short label (a module or script name), never full command lines or environments.
Each recipe runs under a small guard process, this same file with --guard, which stops the recipe at its time limit
or when the agent is gone.
The gateway imports `sample` and `hardware` to measure its own host.
"""
import argparse
import base64
from contextlib import nullcontext
import fcntl
import csv
import json
import os
import platform
import re
import hashlib
import http.client
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import uuid
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "0.3.5"
KEY_FILE = Path.home() / ".config/dozo-agent/key.json"
WORK_DIR = Path.home() / ".cache/dozo-agent"
MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*")
RUN_ID = re.compile(r"study-run-[0-9a-f]{32}")
HARDWARE_S = 600  # Addresses change with DHCP and VPNs, so the hardware is reported again this often.
SELF = os.path.abspath(__file__)
CODE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*(?:/[A-Za-z0-9_][A-Za-z0-9._-]*)*")
_cards = threading.Lock()  # One runner takes a card, or the sampler checks the locks, at a time.


def _run(args, timeout=3):
    try:
        return subprocess.run(args, text=True, capture_output=True, timeout=timeout, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def _num(value, cast=float):
    try:
        return cast(value)
    except (TypeError, ValueError):
        return None


def _smi(query):
    out = _run(["nvidia-smi", query, "--format=csv,noheader,nounits"])
    return list(csv.reader(out.splitlines(), skipinitialspace=True)) if out else None


def _cpu_times():
    try:
        fields = Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]
        values = [int(v) for v in fields]
        # Guest and guest_nice (fields 9 and 10) are already counted in user and nice.
        return sum(values[:8]), values[3] + (values[4] if len(values) > 4 else 0)
    except (OSError, ValueError, IndexError):
        return None


def _meminfo():
    try:
        rows = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines() if ":" in line)
        total = int(rows["MemTotal"].split()[0]) * 1024
        free = int(rows.get("MemAvailable", rows["MemFree"]).split()[0]) * 1024
        return total - free, total
    except (OSError, KeyError, ValueError):
        return None, None


def label(pid):
    """A short, non-secret name for a process: the Python module or script, else the executable."""
    try:
        parts = [p for p in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if p]
        args = [p.decode(errors="replace") for p in parts]
    except OSError:
        return None
    if not args:
        return None
    if "-m" in args[:-1]:
        return args[args.index("-m") + 1][:80]
    script = next((a for a in args[1:] if a.endswith(".py")), None)
    return os.path.basename(script or args[0])[:80]


def _tegrastats():
    """One reading on a Jetson. tegrastats streams; read its first line."""
    try:
        proc = subprocess.Popen(["tegrastats", "--interval", "500"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        line = proc.stdout.readline()
        proc.kill()
        proc.wait(timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_tegrastats(line)


def parse_tegrastats(line):
    util = re.search(r"GR3D_FREQ (\d+)%", line)
    ram = re.search(r"RAM (\d+)/(\d+)MB", line)
    temp = re.search(r"(?:GPU|gpu)@([\d.]+)C", line)
    power = re.search(r"VDD_GPU_SOC (\d+)mW", line) or re.search(r"POM_5V_GPU (\d+)/", line)
    if not util:
        return None
    return {"index": 0, "util": int(util.group(1)), "memory_used": int(ram.group(1)) * 2**20 if ram else None,
            "memory_total": int(ram.group(2)) * 2**20 if ram else None, "temperature": _num(temp.group(1)) if temp else None,
            "power": int(power.group(1)) / 1000 if power else None, "power_limit": None, "shared_memory": True}


def interfaces():
    """Each network interface with its MAC and routable addresses, to tell machines apart; never an identity.

    Container bridges and loopback are left out. Without iproute2 (some minimal images) nothing is reported.
    """
    try:
        links = json.loads(_run(["ip", "-j", "addr", "show"]) or "[]")
    except ValueError:
        return []
    out = []
    for link in links:
        name = link.get("ifname") or ""
        if link.get("link_type") == "loopback" or name.startswith(("docker", "veth", "br-", "virbr")):
            continue
        mac = link["address"] if link.get("link_type") == "ether" and link.get("address", "").strip("0:") else None
        ips = [a["local"] for a in link.get("addr_info", []) if a.get("scope") == "global" and a.get("local")]
        if mac or ips:
            out.append({"name": name[:16], "mac": mac, "ips": ips[:8]})
    return out[:8]


def hardware():
    cards = _smi("--query-gpu=index,uuid,name,memory.total,driver_version") or []
    cuda = None
    head = _run(["nvidia-smi"]) or ""
    match = re.search(r"CUDA Version: ([\d.]+)", head)
    if match:
        cuda = match.group(1)
    jetson = Path("/etc/nv_tegra_release").exists()
    model = None
    try:
        model = next((line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines() if line.lower().startswith("model name")), None)
    except OSError:
        pass
    if jetson and model is None:
        try:
            model = Path("/proc/device-tree/model").read_text().strip("\0 \n")
        except OSError:
            pass
    return {
        "agent": VERSION, "python": platform.python_version(), "hostname": socket.gethostname()[:64], "os": f"{platform.system()} {platform.release()}"[:80],
        "cpu_model": (model or platform.processor() or "")[:120], "cpu_count": os.cpu_count(), "memory_total": _meminfo()[1],
        "driver": cards[0][4] if cards else None, "cuda": cuda, "jetson": jetson, "interfaces": interfaces(),
        "gpus": [{"index": _num(c[0], int), "uuid": c[1][:64], "name": c[2][:64], "memory_total": (_num(c[3], int) or 0) * 2**20} for c in cards],
    }


def disk_paths(configured, root):
    """The filesystem holding DOZO first, then each configured disk on another filesystem. Missing paths are skipped."""
    mount = os.path.realpath(root)
    while not os.path.ismount(mount):
        mount = os.path.dirname(mount)
    paths, devices = [], set()
    for path in (mount, *configured):
        try:
            device = os.stat(path).st_dev
        except OSError:
            continue
        if device not in devices:
            devices.add(device)
            paths.append(path)
    return tuple(paths)


class Sampler:
    """Measures this machine. CPU use is the difference between two readings, so keep one Sampler.

    With the agent's work folder it also says which cards a study run holds, before the run allocates memory."""

    def __init__(self, disks=("/",), work=None):
        self.previous = _cpu_times()
        self.disks = disks
        self.work = work

    def sample(self):
        now = _cpu_times()
        cpu = None
        if now and self.previous and now[0] > self.previous[0]:
            cpu = round(100 * (1 - (now[1] - self.previous[1]) / (now[0] - self.previous[0])), 1)
        self.previous = now
        used, total = _meminfo()
        gpus, processes = [], []
        rows = _smi("--query-gpu=index,uuid,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit")
        if rows:
            uuids = {}
            for r in rows:
                uuids[r[1]] = _num(r[0], int)
                gpus.append({"index": _num(r[0], int), "util": _num(r[2], int), "memory_used": (_num(r[3], int) or 0) * 2**20,
                             "memory_total": (_num(r[4], int) or 0) * 2**20, "temperature": _num(r[5]), "power": _num(r[6]),
                             "power_limit": _num(r[7])})
                if self.work is not None:
                    gpus[-1]["held"] = _card_held(self.work, r[1])
            for r in _smi("--query-compute-apps=gpu_uuid,pid,used_memory,process_name") or []:
                pid = _num(r[1], int)
                if pid is None:
                    continue
                processes.append({"pid": pid, "gpu_index": uuids.get(r[0]), "memory_used": (_num(r[2], int) or 0) * 2**20,
                                  "name": os.path.basename(r[3])[:64], "label": label(pid)})
        else:
            jetson = _tegrastats() if Path("/etc/nv_tegra_release").exists() else None
            if jetson:
                gpus.append(jetson)
        disks = []
        for path in self.disks:
            try:
                usage = shutil.disk_usage(path)
                disks.append({"path": path, "used": usage.used, "total": usage.total})
            except OSError:
                pass
        return {"time": time.time(), "cpu_percent": cpu, "memory_used": used, "memory_total": total,
                "load1": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                "disks": disks, "gpus": gpus, "processes": processes[:64]}


def _open(server, path, key=None, ca=None, method="GET", data=None, headers=None, timeout=10):
    request = urllib.request.Request(server.rstrip("/") + path, data=data, method=method,
                                     headers={"User-Agent": f"dozo-agent/{VERSION}", **(headers or {}),
                                              **({"Authorization": "Bearer " + key} if key else {})})
    context = ssl.create_default_context(cafile=ca) if ca else None
    return urllib.request.urlopen(request, timeout=timeout, context=context)


def _post(server, path, body, key=None, ca=None):
    with _open(server, path, key, ca, "POST", json.dumps(body).encode(), {"Content-Type": "application/json"}) as response:
        return json.loads(response.read() or b"{}")


def _download(server, path, key, ca, target, expected):
    """Stream a file to `target`, accepting it only if its SHA-256 is the expected one."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial, digest = target.with_name(target.name + ".part"), hashlib.sha256()
    with _open(server, path, key, ca, timeout=60) as response, partial.open("wb") as out:
        for block in iter(lambda: response.read(1 << 20), b""):
            digest.update(block)
            out.write(block)
    if digest.hexdigest() != expected:
        partial.unlink()
        raise ValueError(f"{target.name} did not match its pinned digest.")
    os.replace(partial, target)


def _code(server, key, ca, work, code, folder):
    """Share the SHA-verified archive; each recipe executes its own clean copy."""
    sha = code["sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("The gateway named an invalid code bundle.")
    directory = work / "code"
    directory.mkdir(parents=True, exist_ok=True)
    archive = directory / f"{sha}.tar.gz"
    with (directory / (sha + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cached = False
        if archive.is_file() and not archive.is_symlink():
            with archive.open("rb") as stream:
                cached = _digest_file(stream) == sha
        if not cached:
            _download(server, f"/api/compute/agent/code/{sha}.tar.gz", key, ca, archive, sha)
    # An interrupted setup may have left a partial extraction in this run's private staging directory.
    if folder.exists():
        shutil.rmtree(folder)
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if not member.isfile() or not CODE_NAME.fullmatch(member.name) or ".." in member.name.split("/"):
                raise ValueError(f"The code bundle holds an unexpected entry: {member.name}")
            target = folder / member.name
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as source, target.open("xb") as out:
                shutil.copyfileobj(source, out)
    return folder


def _lock_card(path):
    """The locked file of one card, or None while a run holds it. The caller holds _cards."""
    lock = path.open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lock
    except BlockingIOError:
        lock.close()
        return None


def _card_held(work, card):
    path = work / "gpus" / f"{card}.lock"
    with _cards:
        if not path.exists():
            return False
        lock = _lock_card(path)
        if lock:
            lock.close()
        return lock is None


def _take_card(work, need_gb=None):
    """Reserve the card with the most free memory that no study run holds.

    Returns the value for CUDA_VISIBLE_DEVICES and the lock file, or None while no card is free for a study that
    needs `need_gb`. The recipe inherits the lock, so the card stays reserved until its last process ends."""
    if Path("/etc/nv_tegra_release").exists():
        return "0", None  # A Jetson has one GPU, which it shares with other work.
    rows = _smi("--query-gpu=uuid,memory.used,memory.total")
    if not rows:
        raise ValueError("This study needs a GPU and none is visible.")
    free = sorted(((_num(r[2], int) or 0) - (_num(r[1], int) or 0), r[0]) for r in rows)
    (work / "gpus").mkdir(parents=True, exist_ok=True)
    with _cards:
        for mib, card in reversed(free):
            if mib < (need_gb or 0) * 1024:
                break
            lock = _lock_card(work / "gpus" / f"{card}.lock")
            if lock:
                return card, lock
    return None


def _digest_file(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        digest.update(block)
    return digest.hexdigest()


def _save_state(path, state):
    temp = path.with_suffix(".tmp")
    with temp.open("w") as stream:
        json.dump(state, stream, separators=(",", ":"))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)
    _sync_directory(path.parent)


def _sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _remove_delivered(path):
    try:
        # A scanner may arrive directly after rename. Persist the name before unlinking any files.
        _sync_directory(path.parent)
        shutil.rmtree(path)
    except FileNotFoundError:
        pass  # A concurrent agent already removed this acknowledged directory.
    except OSError as error:
        print(f"Result cleanup will retry for {path.name}: {error}", file=sys.stderr)


def _log_size(log):
    try:
        return log.stat().st_size
    except FileNotFoundError:
        return 0  # Setup may have failed before the recipe created a log.


def _log_block(stream, state, offset, final):
    # The offset counts gateway bytes. Reserve the tail until the original length is known.
    limit = state["log_limit"]
    prefix = limit - state.get("log_tail_reserve", 0)
    if final is None or (final > limit and offset < prefix):
        end, source = prefix, offset
    else:
        end, source = min(final, limit), offset + max(0, final - limit)
    stream.seek(source)
    return stream.read(max(0, min(256 << 10, end - offset)))


def _log_status(base):
    """Read the length and check for helpers still holding the recipe's stdout."""
    try:
        fd = os.open(base / "log.txt", os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return 0, False
    with os.fdopen(fd, "rb"):
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return os.fstat(fd).st_size, True
        return os.fstat(fd).st_size, False


def _snapshot_log(base, state):
    """Copy only the gateway bytes at the length recorded when the recipe finished."""
    size = state["log_bytes"]
    snapshot = base / "delivery.log"
    snapshot.unlink(missing_ok=True)  # Discard a partial copy after an interrupted write.
    with os.fdopen(os.open(base / "log.txt", os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream, \
            os.fdopen(os.open(snapshot, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        while out.tell() < min(size, state["log_limit"]):
            block = _log_block(stream, state, out.tell(), size)
            if not block:
                raise ValueError("The study log ended while preparing delivery.")
            out.write(block)
        out.flush()
        os.fsync(out.fileno())
        return out.tell()


def _retain_log(work, identity, log):
    """Keep the original across outbox cleanup, including retries after a lost receipt."""
    archive = work / "retained-logs"
    archive.mkdir(mode=0o700, exist_ok=True)
    info = archive.lstat()
    if archive.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("A private retained-logs directory is required to keep the full study log.")
    target = archive / (identity + ".log")
    with os.fdopen(os.open(log, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        os.fsync(stream.fileno())
        try:
            os.link(log, target, follow_symlinks=False)
        except FileExistsError:
            pass  # A prior attempt may have published this exact file.
        if not os.path.samestat(os.fstat(stream.fileno()), target.lstat()):
            raise ValueError(f"Retained log conflict for {identity}. Local files preserved.")
    _sync_directory(archive)
    _sync_directory(work)


def _pending(work, server, key):
    """Recover only runs belonging to this gateway and these machine credentials."""
    owner = hashlib.sha256(key.encode()).hexdigest()
    pending = []
    base = work / "runs"
    for path in base.glob(".delivered-study-run-*"):
        if RUN_ID.fullmatch(path.name.removeprefix(".delivered-")) and not path.is_symlink():
            _remove_delivered(path)
    for path in sorted(base.glob("study-run-*/delivery.json")):
        if not RUN_ID.fullmatch(path.parent.name):
            continue
        try:
            state = json.loads(path.read_bytes())
            if state["server"] == server and state["owner"] == owner and not state.get("blocked"):
                pending.append(path.parent.name)
        except (KeyError, ValueError, OSError):
            continue
    return pending


def _admission_space(work, limit):
    """Count bytes still awaiting delivery, and free space, without opening any result files.

    A blocked run never delivers; it waits for an operator, so it must not pause new work.
    The free-space floor still applies to every retained byte."""
    held = 0
    for run in (work / "runs").glob("*"):
        if run.is_symlink():
            continue
        try:
            if json.loads((run / "delivery.json").read_bytes()).get("blocked"):
                continue
        except (OSError, ValueError, AttributeError):
            pass  # No journal yet, or a directory mid-cleanup: count what is there.
        for path in run.rglob("*"):
            try:
                if path.is_file() and not path.is_symlink():
                    held += path.stat().st_size
            except FileNotFoundError:
                continue  # Another runner just received its receipt and removed these files.
    return held < limit and shutil.disk_usage(work).free >= min(limit, 1 << 30)


class OutOfTime(ValueError):
    """The time limit of a run passed before its recipe started."""


def _stop_group(child):
    """End the recipe's process group and wait until it is gone.

    SIGTERM, up to 10 s for the leader to exit, then SIGKILL for what is left. The leader may have ended before.
    Its helpers can outlive it and would go on using a card that the next run takes."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(child.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass  # Nothing is left in the group. macOS reports a group of exited processes as a permission error.
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        try:
            os.killpg(child.pid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.05)


def _process_info(pid):
    """Linux start time in clock ticks since boot, parent and process group. No PID-only fallback."""
    if not sys.platform.startswith("linux") or type(pid) is not int or pid <= 1:
        return None
    try:
        # The comm field in /proc/PID/stat may itself contain spaces and parentheses.
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] not in ("Z", "X"):
            return int(fields[19]), int(fields[1]), int(fields[2])
    except (OSError, ValueError, IndexError):
        pass
    return None


def _orphaned_recipe(record):
    """Verify the original group leader is still running after losing its guard and agent."""
    pid = record.get("pid")
    if ("exit_code" in record or type(pid) is not int or pid <= 1 or type(record.get("start_ticks")) is not int
            or type(record.get("agent_pid")) is not int or type(record.get("guard_pid")) is not int):
        return False
    if _process_info(record["agent_pid"]) or _process_info(record["guard_pid"]):
        return False
    live = _process_info(pid)
    return bool(live and live[0] == record["start_ticks"] and live[1] != record["guard_pid"] and live[2] == pid)


def guard(agent, stop_at, base, locks, command):
    """Run one recipe and record how it ended in exit.json, also when the agent that asked for it is gone.

    The recipe has its own process group. The guard stops the group when the recipe ends, at `stop_at` on the
    monotonic clock of this machine, on SIGTERM and when its parent is no longer the process `agent`. A restarted
    agent reads the record once the inherited locks are free."""
    asked, stopped, own = [], None, os.getpid()
    signal.signal(signal.SIGTERM, lambda *_: asked.append(True))
    if os.getppid() != agent:
        return
    if time.monotonic() >= stop_at:
        _save_state(base / "exit.json", {"exit_code": None, "stopped": "timeout"})
        return

    def name_recipe():
        """Record the PID in the recipe's own process, before its program starts, and start only under a living guard.

        The agent stops the recipe by this record when the guard is killed."""
        record = {"pid": os.getpid()}
        info = _process_info(record["pid"])
        if info:
            record.update(start_ticks=info[0], guard_pid=own, agent_pid=agent)
        _save_state(base / "exit.json", record)
        if os.getppid() != own:
            os._exit(1)

    child = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True, pass_fds=locks, preexec_fn=name_recipe)
    try:
        while child.poll() is None and stopped is None:
            if asked or os.getppid() != agent:
                stopped = "agent"
            elif time.monotonic() >= stop_at:
                stopped = "timeout"
            else:
                time.sleep(0.1)
    finally:
        _stop_group(child)
    if child.returncode and stopped is None and (asked or os.getppid() != agent):
        stopped = "agent"  # A service manager signals the agent, the guard and the recipe together.
    _save_state(base / "exit.json", {"exit_code": child.returncode, "stopped": stopped})


def _exit_record(base):
    try:
        record = json.loads((base / "exit.json").read_bytes())
        return record if isinstance(record, dict) else {}
    except (OSError, ValueError):
        return {}


def _outcome(record):
    """The exit code and stop reason a guard recorded."""
    if "exit_code" not in record:
        raise ValueError("Agent stopped before recording the recipe exit status.")
    if record["stopped"] == "agent":
        raise ValueError("The compute agent stopped during the run, so the recipe was stopped too.")
    return record["exit_code"], record["stopped"]


def _refusal(error):
    """Retain just the gateway's short diagnostic, never a proxy page or the submitted body."""
    message = f"Gateway returned HTTP {error.code}."
    try:
        detail = json.loads(error.read(4096)).get("error")
        if isinstance(detail, str) and detail.strip():
            message += " " + detail.strip()
    except (OSError, ValueError, AttributeError, RecursionError, http.client.HTTPException):
        pass
    return message[:300]


class Runner(threading.Thread):
    """Runs one study phase placed on this machine and reports it until the gateway has closed it."""

    def __init__(self, server, key, ca, run_id, work, python, interval=2.0):
        super().__init__(daemon=True, name=run_id)
        self.server, self.key, self.ca, self.id, self.work, self.python, self.interval = server, key, ca, run_id, work, python, interval
        self.base = work / "runs" / run_id
        self.result = None

    def _call(self, action, body):
        return _post(self.server, f"/api/compute/agent/jobs/{self.id}/{action}", body, self.key, self.ca)

    def _recover_recipe(self, lock, owner):
        """A killed guard and agent can leave their recipe holding worker.lock indefinitely."""
        record = _exit_record(self.base)
        if "exit_code" in record or "pid" not in record or not self.journal.is_file():
            return False
        state = json.loads(self.journal.read_bytes())
        if (state.get("server") != self.server or state.get("owner") != owner or state.get("phase") != "executing"
                or state.get("blocked") or state.get("refusal")):
            return False
        time.sleep(5)  # Allow the original guard to stop its recipe and record the outcome first.
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            pass
        if _exit_record(self.base) != record or not _orphaned_recipe(record):
            print(f"{self.id}: cannot verify an abandoned recipe group; left it running.", file=sys.stderr)
            return False
        try:
            os.killpg(record["pid"], signal.SIGKILL)
        except ProcessLookupError:
            pass
        until = time.monotonic() + 2
        while time.monotonic() < until:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except BlockingIOError:
                time.sleep(.05)
        return False

    def run(self):
        self.base.mkdir(parents=True, exist_ok=True)
        self.journal = self.base / "delivery.json"
        try:
            owner = hashlib.sha256(self.key.encode()).hexdigest()
            with (self.base / "worker.lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    if not self._recover_recipe(lock, owner):
                        return
                if self.journal.exists():
                    state = json.loads(self.journal.read_bytes())
                    if state["server"] != self.server or state["owner"] != owner or state.get("blocked"):
                        return
                else:
                    state = {"run_id": self.id, "server": self.server, "owner": owner,
                             "claim": uuid.uuid4().hex, "phase": "claim", "log_offset": 0}
                    _save_state(self.journal, state)
                if not state.get("refusal"):
                    # A refused claim may belong to a different agent. Never finish it.
                    spec = self._call("start", {"claim": state["claim"], "gpu_timing": True}) if state["phase"] == "claim" else None
                    try:
                        self._resume(state, lock, spec)
                    except urllib.error.HTTPError as error:
                        if error.code not in (400, 409):
                            raise
                        with error:
                            state["refusal"] = _refusal(error)
                        _save_state(self.journal, state)
                if state.get("refusal"):
                    # A lost reply retries only this idempotent notice. Keep every local artifact.
                    ack = self._call("finish", {"problem": state["refusal"]})
                    if ack.get("state") not in ("failed", "completed", "cancelled"):
                        raise ValueError("Gateway did not acknowledge the failure notice.")
                    state["blocked"] = state["refusal"]
                    _save_state(self.journal, state)
                    return
                if self.result is not None and not state.get("blocked"):
                    # Atomic rename makes even a half-removed directory discoverable after a crash.
                    delivered = self.base.with_name(".delivered-" + self.id)
                    self.base.rename(delivered)
                    _remove_delivered(delivered)
        except urllib.error.HTTPError as error:
            if error.code in (400, 401, 403, 404, 409) and self.journal.is_file():
                state["blocked"] = f"Gateway returned HTTP {error.code}; retained for inspection."
                _save_state(self.journal, state)
            print(f"{self.id}: gateway returned HTTP {error.code}; local files retained.", file=sys.stderr)
        except (OSError, ValueError, KeyError) as error:
            print(f"{self.id}: {error}; local files retained.", file=sys.stderr)

    def _resume(self, state, lock, spec):
        if state["phase"] == "executing":
            # The previous agent is gone. The guard and the recipe inherited the lock, so both have
            # ended. Preserve any output, with the exit status the guard recorded.
            try:
                rc, stopped = _outcome(_exit_record(self.base))
            except ValueError as error:
                self._queue_delivery(state, None, None, str(error))
            else:
                self._queue_delivery(state, rc, stopped, None)
        if spec is not None:
            if spec.get("delivery") != "outbox-v1":
                raise ValueError("Update the gateway to receive durable study results.")
            state["log_limit"] = spec["max_log_bytes"]
            if "log_tail_reserve" in spec:
                state["log_tail_reserve"] = spec["log_tail_reserve"]
            try:
                rc, stopped = self._execute(spec, state, lock)
            except (FileNotFoundError, PermissionError, ValueError, subprocess.SubprocessError) as error:
                self._queue_delivery(state, None, "timeout" if isinstance(error, OutOfTime) else None, str(error)[:300])
            else:
                self._queue_delivery(state, rc, stopped, None)
        self.result = self._deliver(state)

    def _execute(self, spec, state, lock):
        # The gateway sends the remaining budget, not its wall-clock deadline: machine clocks may disagree.
        stop_at = time.monotonic() + spec.get("timeout_s", float("inf"))
        if not MODULE.fullmatch(spec.get("module") or ""):
            raise ValueError("The gateway named an invalid recipe module.")
        code = _code(self.server, self.key, self.ca, self.work, spec["code"], self.base / "code")
        runtime = subprocess.run([self.python, "-c",
            "import importlib.metadata as m,json,platform,sys;"
            "v={d.metadata['Name'].lower():d.version for d in m.distributions() if d.metadata['Name']};"
            "print(json.dumps(dict(python=platform.python_version(),os=platform.system(),kernel=platform.release(),"
            "architecture=platform.machine(),dependencies={k:v[k] for k in ('numpy','torch','mujoco','scipy','transformers') if k in v})))"],
            capture_output=True, text=True, check=True, timeout=30)
        state["runtime"] = {**json.loads(runtime.stdout), "code_sha256": spec["code"]["sha256"]}
        _save_state(self.journal, state)
        out, parents = self.base / "out", {}
        out.mkdir(parents=True, exist_ok=True)
        for phase, parent in spec["parents"].items():
            folder = self.base / "parents" / phase
            for name, sha in parent["files"].items():
                if not FILE_NAME.fullmatch(name):
                    raise ValueError(f"Unexpected parent file name {name}.")
                _download(self.server, f"/api/compute/agent/jobs/{self.id}/parents/{phase}/{name}", self.key, self.ca, folder / name, sha)
            folder.mkdir(parents=True, exist_ok=True)
            parents[phase] = str(folder)
        (out / "request.json").write_text(json.dumps({"study_id": spec["study_id"], "phase": spec["phase"], "params": spec["params"],
                                                      "parents": parents, "seed_note": spec["seed_note"]}))
        taken = self._wait_for_card(spec, state, stop_at) if spec["needs_gpu"] else ("", None)
        if taken is None:
            return None, "cancelled"
        gpu, card = taken
        acquired = time.monotonic()
        try:
            with card or nullcontext():
                if acquired >= stop_at:
                    raise OutOfTime("The time limit of this run passed before its recipe started.")
                if spec.get("gpu_timing"):
                    # The gateway knows the deadline. Report remaining seconds to avoid clock skew.
                    state["gpu_lease"] = {"remaining_s": stop_at - acquired}
                return self._run_recipe(spec, state, code, gpu, [f.fileno() for f in (lock, card) if f], stop_at)
        finally:
            if "gpu_lease" in state:
                state["gpu_lease"] = {**state["gpu_lease"], "held_s": time.monotonic() - acquired}
                _save_state(self.journal, state)

    def _wait_for_card(self, spec, state, stop_at):
        """Take a card, or wait until one is free. Returns None when the gateway cancels the run meanwhile."""
        need, progress = spec.get("gpu_memory_gb"), self.base / "out/progress.json"
        taken = _take_card(self.work, need)
        if taken is None:
            progress.write_text(json.dumps({"stage": "Waiting for a free GPU", "done": 0, "total": 1}))
            while taken is None:
                reply = self._poll(state)
                if reply.get("stop") and reply.get("reason") == "cancelled":
                    return None
                if reply.get("stop") or time.monotonic() >= stop_at:
                    raise OutOfTime("No GPU became free before the time limit of this run.")
                time.sleep(self.interval)
                try:
                    taken = _take_card(self.work, need)
                except ValueError:
                    continue  # nvidia-smi listed the cards before and may fail for a moment.
            progress.write_text("{}")  # Clears the stage on the page until the recipe reports its own.
        return taken

    def _poll(self, state):
        """Report, and read whether the run must stop. A lost connection is no reason to stop."""
        try:
            return self._report(state)
        except urllib.error.HTTPError as error:
            if error.code in (400, 401, 403, 404, 409):
                raise
        except (OSError, ValueError):
            pass
        return {}

    def _run_recipe(self, spec, state, code, gpu, locks, stop_at):
        out = self.base / "out"
        env = {**os.environ, "PYTHONPATH": str(code), "PYTHONUNBUFFERED": "1", "CUDA_VISIBLE_DEVICES": gpu}
        log, stopped = self.base / "log.txt", None
        state["phase"] = "executing"
        _save_state(self.journal, state)
        with os.fdopen(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "wb") as stream:
            # The lock follows stdout and stderr into helpers, even across an agent restart.
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            recipe = [self.python, "-m", spec["module"], "--phase", spec["phase"], "--out", str(out), "--request", str(out / "request.json")]
            process = subprocess.Popen([sys.executable, "-I", SELF, "--guard", str(os.getpid()), str(stop_at),
                                        str(self.base), ",".join(map(str, locks)), *recipe], cwd=code, env=env, stdin=subprocess.DEVNULL,
                                       stdout=stream, stderr=subprocess.STDOUT, start_new_session=True, pass_fds=locks)
            try:
                while process.poll() is None:
                    reply = self._poll(state)
                    if reply.get("stop"):
                        stopped = "cancelled" if reply.get("reason") == "cancelled" else "timeout"
                        self._stop_guard(process)
                    else:
                        time.sleep(self.interval)
            finally:
                self._stop_guard(process)
        record = _exit_record(self.base)
        return (record.get("exit_code"), stopped) if stopped else _outcome(record)

    def _stop_guard(self, process):
        """End the guard, which stops its recipe first. A guard that was killed leaves the recipe to the agent."""
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        record = _exit_record(self.base)
        if "exit_code" not in record and "pid" in record:
            try:
                os.killpg(record["pid"], signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def _log_path(self, state):
        return self.base / ("delivery.log" if "log_snapshot_bytes" in state else "log.txt")

    def _report(self, state):
        offset = state["log_offset"]
        block = b""
        log = self._log_path(state)
        if log.is_file():
            with log.open("rb") as stream:
                block = _log_block(stream, state, offset, state.get("log_snapshot_bytes", state.get("log_bytes")))
        body = {"log_offset": offset, "log_b64": base64.b64encode(block).decode("ascii")}
        if "gpu_lease" in state:
            body["gpu_lease"] = state["gpu_lease"]
        try:
            # Match the gateway's read_progress contract. Recipe-specific metrics can be large or non-finite.
            progress = json.loads((self.base / "out/progress.json").read_bytes())
            if isinstance(progress, dict):
                stage, done, total = (progress.get(k) for k in ("stage", "done", "total"))
                if (isinstance(stage, str) and len(stage) <= 200 and type(done) is int
                        and type(total) is int and 0 <= done <= total):
                    body["progress"] = {"stage": stage, "done": done, "total": total}
                else:
                    body["progress"] = {}  # Clear the waiting-for-GPU stage.
        except (OSError, ValueError, RecursionError):
            pass
        reply = self._call("report", body)
        if reply.get("log_offset") != offset + len(block):
            if reply.get("stop"):
                return reply
            raise ValueError("Gateway acknowledged a different log offset.")
        if block:
            state["log_offset"] = reply["log_offset"]
            _save_state(self.journal, state)
        return reply

    def _queue_delivery(self, state, rc, stopped, problem):
        # Helpers can still write to inherited stdout while large artifacts are hashed.
        size, live = _log_status(self.base)
        files = {}
        out = self.base / "out"
        for path in sorted(out.rglob("*")):
            name = path.relative_to(out).as_posix()
            if path.is_symlink() or (not path.is_file() and not path.is_dir()) or not FILE_NAME.fullmatch(name):
                problem = f"Recipe left an unsupported output: {name}"[:300]
                continue
            if path.is_dir() or name in ("request.json", "progress.json"):
                continue
            with path.open("rb") as stream:
                sha = _digest_file(stream)
            files[name] = {"size": path.stat().st_size, "sha256": sha}
        # A failed copy must preserve the recipe's exit status and the original tail boundary.
        state.update(phase="snapshot" if live else "deliver", files=files, exit_code=rc,
                     stopped=stopped, problem=problem, log_bytes=size)
        _save_state(self.journal, state)

    def _deliver(self, state):
        if state["phase"] == "snapshot":
            state.update(phase="deliver", log_snapshot_bytes=_snapshot_log(self.base, state))
            _save_state(self.journal, state)
        log = self._log_path(state)
        size = _log_size(log)
        original = state.setdefault("log_bytes", size)
        if size != state.get("log_snapshot_bytes", original):
            raise ValueError("The study log size changed during delivery.")
        retention_error = None
        if original > state["log_limit"] or "log_snapshot_bytes" in state:
            try:
                _retain_log(self.work, self.id, self.base / "log.txt")
            except (OSError, ValueError) as error:
                # Keep the only full copy in the outbox, but still publish the result.
                retention_error = str(error)
        log_end = min(size, state["log_limit"])
        if not state.get("log_complete"):
            while True:
                previous = state["log_offset"]
                reply = self._report(state)
                if reply.get("stop") and reply.get("log_offset") is None:
                    state["blocked"] = "Gateway closed the run before delivery. Local files are retained for inspection."
                    _save_state(self.journal, state)
                    raise ValueError(state["blocked"])
                if state["log_offset"] >= log_end:
                    break
                if state["log_offset"] <= previous:
                    raise ValueError("The study log ended before its recorded length.")
            state["log_complete"] = True
            _save_state(self.journal, state)
        for name, file in state["files"].items():
            if file.get("received"):
                continue
            with (self.base / "out" / name).open("rb") as stream:
                with _open(self.server, f"/api/compute/agent/jobs/{self.id}/files/{name}", self.key, self.ca, "PUT", stream,
                           {"Content-Length": str(file["size"]), "X-Content-SHA256": file["sha256"],
                            "Content-Type": "application/octet-stream"}, timeout=120) as response:
                    ack = json.loads(response.read())
            if ack != {"name": name, "sha256": file["sha256"], "size": file["size"]}:
                raise ValueError(f"Invalid upload receipt for {name}.")
            file["received"] = True
            _save_state(self.journal, state)
        finish = {key: state[key] for key in ("exit_code", "stopped", "problem")}
        finish["artifacts"] = {name: f["sha256"] for name, f in state["files"].items()}
        finish["runtime"] = state.get("runtime")
        if "log_tail_reserve" in state:
            finish["log_bytes"] = original
        payload = json.dumps(dict(run_id=self.id, **finish), sort_keys=True, separators=(",", ":")).encode()
        if _log_size(log) != size:
            raise ValueError("The study log size changed during delivery.")
        ack = self._call("finish", finish)
        if ack.get("delivery_receipt") != hashlib.sha256(payload).hexdigest():
            raise ValueError("The gateway did not acknowledge this delivery manifest.")
        if _log_size(log) != size:
            raise ValueError("The study log changed while awaiting the receipt. Keeping the local files.")
        if retention_error is not None:
            state["delivery_receipt"] = ack["delivery_receipt"]
            state["blocked"] = f"Delivered. Archive the full log from the run directory before cleanup: {retention_error}"
            _save_state(self.journal, state)
            print(f"{self.id}: {state['blocked']}", file=sys.stderr)
        return ack


def main(argv=None):
    parser = argparse.ArgumentParser(description="Report this machine to a DOZO research gateway.")
    parser.add_argument("--server", required=True, help="Gateway origin, e.g. https://lab.example or https://127.0.0.1:9101 through a tunnel")
    parser.add_argument("--join", help="One-time join code from Compute → Add a machine")
    parser.add_argument("--key-file", type=Path, default=KEY_FILE)
    parser.add_argument("--ca", help="CA certificate for a gateway with a lab certificate")
    parser.add_argument("--disk", action="append", default=None, help="A path whose disk use is reported; repeatable. Default /")
    parser.add_argument("--once", action="store_true", help="Send one report and exit")
    parser.add_argument("--no-jobs", action="store_true", help="Report measurements only; never run placed study phases")
    parser.add_argument("--python", default=sys.executable, help="Interpreter for study recipes (needs their packages, e.g. NumPy)")
    parser.add_argument("--work", type=Path, default=WORK_DIR, help="Folder for code bundles and running phases")
    parser.add_argument("--outbox-bytes", type=int, default=10 << 30, help="Pause new assignments above this many retained run bytes (default 10 GiB)")
    args = parser.parse_args(argv)
    if args.outbox_bytes <= 0:
        parser.error("--outbox-bytes must be positive")
    # Recipes run with the code bundle as their working directory, so every path they receive is absolute.
    args.work = args.work.expanduser().resolve()
    args.python = shutil.which(args.python) or args.python
    args.python = str(Path(args.python).expanduser().absolute())
    if args.join:
        reply = _post(args.server, "/api/compute/agent/join", {"code": args.join, "hardware": hardware()}, ca=args.ca)
        args.key_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(args.key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump({"server": args.server, "machine": reply["machine"], "key": reply["key"]}, stream)
        print(f"Joined as {reply['machine']}. The key is saved in {args.key_file}.")
    try:
        saved = json.loads(args.key_file.read_text())
    except (OSError, ValueError):
        sys.exit("No saved key. Run once with --join <code> from Compute → Add a machine.")
    # Runs on a Jetson share its GPU, so there are no held cards to report.
    held_cards = None if Path("/etc/nv_tegra_release").exists() else args.work
    sampler, interval, hardware_at, runners = Sampler(tuple(args.disk or ["/"]), held_cards), 2.0, 0.0, {}
    while True:
        body = {"sample": sampler.sample()}
        if time.time() - hardware_at >= HARDWARE_S:
            body["hardware"] = hardware()
        try:
            reply = _post(args.server, "/api/compute/agent/heartbeat", body, saved["key"], args.ca)
            interval = float(reply.get("interval_s", interval))
            hardware_at = time.time() if "hardware" in body else hardware_at
            assignments = []
            if not args.no_jobs and not args.once:
                args.work.mkdir(parents=True, exist_ok=True)
                runners = {identity: runner for identity, runner in runners.items() if runner.is_alive()}
                assignments.extend(_pending(args.work, args.server, saved["key"]))
                recovering = any(_orphaned_recipe(_exit_record(args.work / "runs" / run)) for run in assignments)
                if recovering:
                    print("Recovering an abandoned recipe before accepting new assignments.", file=sys.stderr)
                elif _admission_space(args.work, args.outbox_bytes):
                    assignments.extend(reply.get("jobs", []))
                elif reply.get("jobs"):
                    print("Local result storage is full; pausing new assignments until delivery or cleanup.", file=sys.stderr)
            for run_id in dict.fromkeys(assignments):
                if RUN_ID.fullmatch(run_id) and not (run_id in runners and runners[run_id].is_alive()):
                    runners[run_id] = Runner(args.server, saved["key"], args.ca, run_id, args.work, args.python)
                    runners[run_id].start()
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                sys.exit("The gateway no longer accepts this machine's key. It was removed from Compute; join again.")
            print(f"Gateway answered HTTP {error.code}; retrying.", file=sys.stderr)
        except (OSError, ValueError) as error:
            print(f"Gateway unreachable ({error}); retrying.", file=sys.stderr)
        if args.once:
            return
        time.sleep(max(1.0, interval))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--guard"]:
        guard(int(sys.argv[2]), float(sys.argv[3]), Path(sys.argv[4]), tuple(map(int, sys.argv[5].split(","))), sys.argv[6:])
    else:
        main()
