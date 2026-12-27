"""A read-only SSH snapshot holds camera demand until a matched product arrives."""
from contextlib import closing
import fcntl
import http.client
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import task_feed  # noqa: E402


def publish(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def camera(folder, stop):
    """Publish like camera_probe.cpp: on wake-up, then once a second while a reader holds the lease."""
    frame, last = 0, None
    with (folder / "snapshot.lease").open("rb") as lease:
        while not stop.wait(.02):
            publish(folder / "monitor-status.json", json.dumps({"updated_unix_s": time.time()}).encode())
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(lease, fcntl.LOCK_UN)
                last = None
            except BlockingIOError:
                if last is None or time.monotonic() - last >= 1:
                    frame, last = frame + 1, time.monotonic()
                    publish(folder / "cloud.ply", b"cloud %d" % frame)
                    publish(folder / "cloud-rgb.jpg", b"image %d" % frame)
                    publish(folder / "cloud-meta.json", json.dumps({"frame": frame}).encode())


SCHEDULE = """#include "camera_products.h"
#include <iostream>
int main() {
    unsigned long long published;
    bool wanted, was_wanted, reader, had_reader;
    while (std::cin >> published >> wanted >> was_wanted >> reader >> had_reader)
        std::cout << camera_cloud_due(published, wanted, was_wanted, reader, had_reader);
}
"""


class SnapshotDemandTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("c++"), "needs a C++ compiler")
    def test_a_snapshot_gets_its_cloud_at_once_while_a_viewer_is_open(self):
        with TemporaryDirectory() as tmp:
            program = Path(tmp) / "schedule"
            subprocess.run(["c++", "-std=c++17", "-I", Path(task_feed.__file__).parent, "-x", "c++", "-", "-o", program],
                           input=SCHEDULE, text=True, check=True)

            def clouds(viewer, reading):
                rows, was_wanted, had_reader = [], True, False
                for published in range(1, 40):
                    reader = published in reading
                    wanted = viewer or reader
                    rows.append(f"{published} {wanted:d} {was_wanted:d} {reader:d} {had_reader:d}")
                    was_wanted, had_reader = wanted, reader
                due = subprocess.run([program], input="\n".join(rows), capture_output=True, text=True, check=True).stdout
                return [published for published, answer in enumerate(due, 1) if answer == "1"]

            self.assertEqual(clouds(True, ()), [1, 16, 31])
            self.assertEqual(clouds(True, (5, 6, 20)), [1, 5, 16, 20, 31])
            self.assertEqual(clouds(False, (5, 6, 20)), [1, 5, 20])

    def test_first_snapshot_wakes_a_dormant_producer(self):
        script = Path(__file__).resolve().parents[2] / "scripts/roarm_observation/snapshot.py"
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / "captures/monitor"
            folder.mkdir(parents=True)
            lease = folder / "snapshot.lease"
            lease.touch(mode=0o444)
            with lease.open("rb") as producer, subprocess.Popen(
                [sys.executable, script], env={**os.environ, "DOZO_ROOT": tmp},
                stdout=subprocess.PIPE, stderr=subprocess.PIPE
            ) as proc:
                deadline = time.monotonic() + 2
                while True:
                    try:
                        fcntl.flock(producer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        break
                    fcntl.flock(producer, fcntl.LOCK_UN)
                    if time.monotonic() >= deadline:
                        self.fail("The snapshot consumer did not request a cloud")
                    time.sleep(.005)
                (folder / "cloud.ply").write_bytes(b"fixture cloud")
                (folder / "cloud-rgb.jpg").write_bytes(b"fixture image")
                (folder / "cloud-meta.json").write_text("{}")
                (folder / "monitor-status.json").write_text(json.dumps({"updated_unix_s": time.time()}))
                data, errors = proc.communicate(timeout=4)
                self.assertEqual(proc.returncode, 0, errors)
                with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                    self.assertEqual(archive.extractfile("cloud.ply").read(), b"fixture cloud")
                fcntl.flock(producer, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_two_route_captures_return_two_exposures_without_a_viewer(self):
        script = Path(__file__).resolve().parents[2] / "scripts/roarm_observation/snapshot.py"
        with TemporaryDirectory() as tmp:
            root, stop = Path(tmp), Event()
            folder = root / "captures/monitor"
            folder.mkdir(parents=True)
            (folder / "snapshot.lease").touch()
            (root / "src").mkdir()
            shutil.copy(script, root / "src")
            server = ThreadingHTTPServer(("127.0.0.1", 0), task_feed.Handler)
            threads = [Thread(target=camera, args=(folder, stop)), Thread(target=server.serve_forever)]

            def capture():
                with closing(http.client.HTTPConnection(*server.server_address, timeout=10)) as conn:
                    conn.request("GET", "/api/isaac-snapshot")
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    with tarfile.open(fileobj=io.BytesIO(response.read())) as archive:
                        return json.load(archive.extractfile("cloud-meta.json"))["frame"]

            with patch.object(task_feed, "ROOT", root), patch("access_gateway.allow", return_value=True), \
                    patch.dict(os.environ, DOZO_ROOT=tmp):
                for thread in threads:
                    thread.start()
                try:
                    first = capture()
                    # The calibration takes its second exposure one second later, inside the default 3 s limit.
                    time.sleep(1)
                    self.assertGreater(capture(), first)
                finally:
                    stop.set()
                    server.shutdown()
                    server.server_close()
                    for thread in threads:
                        thread.join()
