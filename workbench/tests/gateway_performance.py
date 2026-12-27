"""Measure a signed-in Home visit and one idle minute on a disposable TLS gateway.

Run after make build. The relay delays the initial connection by one round
trip and each direction of the byte stream by half a round trip. Pass --concurrent
to test 16 cold Home visits from the same client address instead. The result
measures latency on loopback with no bandwidth limit, loss or real devices.
"""

import argparse
import asyncio
import base64
import datetime as dt
from functools import partial
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import ssl
import sys
import tempfile
import threading
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "web"), str(ROOT / "scripts"), str(ROOT)]
from accounts import Accounts
from preview_server import Handler, serve_gateway
from provision_gateway_tls import issue, key_bytes, pem
from site_config import site
from telemetry_archive import TelemetryArchive
from workbench_http import WorkbenchHTTPServer

RTT = 0.186


async def stream(reader, writer):
    # Delay a packet from its arrival time. Sleeping after every write would
    # accidentally impose a throughput limit on large responses.
    queue = asyncio.Queue(maxsize=256)
    loop = asyncio.get_running_loop()

    async def receive():
        while True:
            chunk = await reader.read(65536)
            await queue.put((loop.time() + RTT / 2, chunk))
            if not chunk:
                break

    async def send():
        while True:
            at, chunk = await queue.get()
            await asyncio.sleep(max(at - loop.time(), 0))
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()

    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(receive())
            group.create_task(send())
    except* OSError:
        pass  # Chrome closes speculative connections and outstanding requests on navigation.
    finally:
        writer.close()


def gateway(root):
    shutil.copytree(ROOT / "workbench/dist", root / "workbench")
    shutil.copytree(ROOT / "configs/project", root / "configs/project")
    (root / "logs").mkdir()
    server = WorkbenchHTTPServer(("127.0.0.1", 0), partial(Handler, directory=root))
    server.launch_root = root
    server.gateway_role = "research"
    server.accounts = Accounts(root)
    password = secrets.token_urlsafe(24)
    server.accounts.bootstrap("admin", password)
    token = server.accounts.sign_in("admin", password)["token"]
    server.telemetry = TelemetryArchive(root, "research")
    server.operators = {"127.0.0.1"}
    server.gpu_mutex = threading.Lock()
    server.gpu_expires = float("inf")
    server.gpu_state = {"ready": False, "message": "Fixture"}
    now = dt.datetime.now(dt.timezone.utc)
    end = now + dt.timedelta(days=1)
    key = ec.generate_private_key(ec.SECP256R1())
    cert = issue("Lab", key, now, end, depth=0)
    host = ec.generate_private_key(ec.SECP256R1())
    pair = issue("127.0.0.1", host, now, end, cert, key, hosts=["127.0.0.1"])
    chain = root / "server.pem"
    chain.write_bytes(pem(pair) + key_bytes(host))
    server.research_tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.research_tls_context.load_cert_chain(chain)
    trusted = host.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return server, token, base64.b64encode(hashlib.sha256(trusted).digest()).decode()


async def measure(root, concurrent=False):
    server, token, trust = gateway(root)
    if concurrent:
        # The disposable server simulates a shared exit address. Keep the site policy intact.
        server.max_pending = 512

    async def relay(reader, writer):
        await asyncio.sleep(RTT)
        try:
            incoming, outgoing = await asyncio.open_connection("127.0.0.1", server.server_port)
            await asyncio.gather(stream(incoming, writer), stream(reader, outgoing))
        except OSError:
            writer.close()

    async with await asyncio.start_server(relay, "127.0.0.1", 0) as proxy:
        origin = f"https://127.0.0.1:{proxy.sockets[0].getsockname()[1]}"
        server.approved_tls_origins = {origin}
        thread = threading.Thread(target=serve_gateway, args=(server.serve_forever, root), daemon=True)
        thread.start()
        try:
            process = await asyncio.create_subprocess_exec(
                "node", str(Path(__file__).with_suffix(".mjs")), stdin=asyncio.subprocess.PIPE
            )
            await process.communicate(json.dumps(dict(origin=origin, token=token, trust=trust, concurrent=concurrent)).encode())
            if process.returncode:
                raise RuntimeError("Browser measurement failed.")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--concurrent", action="store_true")
    args = parser.parse_args()
    profile = json.loads(json.dumps(site()))
    profile["network"]["workcell"]["enabled"] = False
    disabled = dict(workcell=False, camera=False, arm_A=False, arm_B=False)
    with (tempfile.TemporaryDirectory(prefix="dozo-timing-") as root,
          patch("site_config.site", return_value=profile),
          patch("hardware_registry.initial_admission", return_value=disabled)):
        asyncio.run(measure(Path(root), args.concurrent))
