"""Request identity and authenticated workcell transport shared by the browser and station gateways."""
from contextlib import nullcontext
from hashlib import sha256
import hmac
import http.client
from http.cookies import CookieError, SimpleCookie
import json
import re

from lab_tls import peer_connection
from site_config import eligible_operator_address, site

COOKIE = "dozo_session"


def session_token(handler):
    raw = handler.headers.get("Cookie", "")
    if len(raw) > 8192:
        return ""
    cookie = SimpleCookie()
    try:
        cookie.load(raw)
    except CookieError:
        return ""
    return cookie[COOKIE].value if COOKIE in cookie else ""


def _reply(handler, status, data, *, cookie=None, retry=None):
    if status == 200 and handler.command in ("GET", "HEAD") and handler.path == "/api/admin/directory":
        # The caller has already checked the current administrator role. Only its
        # directory view shares the ordinary JSON response validator.
        handler.json_reply(status, data)
        return True
    if status == 200 and data.get("required") and data.get("user"):
        from access_capabilities import effective_access
        limits = handler.server.accounts.policy
        data = {
            **data,
            "access": effective_access(data),
            "password_limits": {"min": limits["password_min_chars"], "max": limits["password_max_chars"]},
        }
    payload = json.dumps(data, separators=(",", ":")).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Content-Length", str(len(payload)))
    if cookie is not None:
        handler.send_header("Set-Cookie", cookie)
    if retry is not None:
        handler.send_header("Retry-After", str(retry))
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(payload)
    return True


def _body(handler):
    from json_request import request_body
    return request_body(handler, 8192)


def research_can_edit(handler, *, admin_only=False):
    """Use the active workspace resolved from the authenticated request."""
    scope = getattr(handler, "resource_scope", None)
    if scope is not None:
        return scope.admin if admin_only else scope.editor
    # Local integration fixtures can exercise writable and read-only transports without accounts.
    return (getattr(handler.server, "allow_unauthenticated_fixture", False)
            and handler.server.server_address[0] == "127.0.0.1"
            and getattr(handler.server, "accounts", None) is None
            and handler.client_address[0] in getattr(handler.server, "operators", ()))


def principal(h):
    token = session_token(h)
    return h.server.accounts.principal(token) if token else None


def _service_key(root):
    try:
        key = (root / "var/dozo/private/snapshot.key").read_bytes().strip()
    except OSError:
        return b""
    return key if re.fullmatch(b"[a-f0-9]{64}", key) else b""


def _workcell_signature(key, method, path, scope, stamp):
    # The native snapshot credential is never sent on a browser-initiated request.
    message = f"DOZO workcell request v1\n{method}\n{path}\n{scope}\n{stamp}".encode()
    return hmac.digest(key, message, "sha256").hex()


def trusted_operator_client(client):
    """Only a directly connected, explicitly configured operator on a private network qualifies."""
    network = site()["network"]
    if client not in network["operator_clients"]:
        return False
    # A local process, SSH tunnel, or unsigned gateway request cannot identify the operator's device.
    return eligible_operator_address(client, network)


def _json_result(h, status, value, *, etag=False, peer_date=None):
    body = json.dumps(value, allow_nan=False, separators=(",", ":")).encode()
    tag = '"' + sha256(body).hexdigest() + '"' if etag and status == 200 else None
    not_modified = tag and h.headers.get("If-None-Match") == tag
    h.send_response(304 if not_modified else status)
    h.send_header("Cache-Control", "private, no-cache" if tag else "no-store")
    if peer_date:
        h.send_header("X-Dozo-Workcell-Date", peer_date)
    if tag:
        h.send_header("ETag", tag)
    if not not_modified:
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    if not not_modified and h.command != "HEAD":
        try:
            h.wfile.write(body)
        except OSError:
            pass
    return False


def _workcell_json(nodes, path, headers, method="GET"):
    conn = None
    try:
        conn = peer_connection("workcell", nodes, timeout=site()["ui"]["request_timeout_ms"] / 1000)
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            try:
                message = json.loads(response.read()).get("error")
            except (ValueError, AttributeError):
                message = None
            return response.status, {"error": message or "The workcell could not serve this observation."}, None
        # The archive bounds its own page size. Browser cache budgets do not limit valid history.
        packet = json.load(response)
        if not isinstance(packet, dict):
            raise ValueError("Invalid workcell observation")
        return 200, packet, response.getheader("Date")
    except (OSError, ValueError, http.client.HTTPException):
        return 502, {"error": "The workcell observation is unavailable."}, None
    finally:
        if conn is not None:
            conn.close()


def visible_rows(handler, kind, rows):
    """Keep the rows of ``kind`` that the selected workspace may see, in their order.

    ``rows`` holds record IDs or dicts with an ``id``. Without a resource scope (the unauthenticated fixture)
    the rows are returned unchanged.
    """
    ctx = getattr(handler, "resource_scope", None)
    if not ctx:
        return rows
    entries = ctx.grants(kind)
    return [r for r in rows if ctx.allowed(kind, r if isinstance(r, str) else r["id"], entries)]


def ownership_write(handler, *, member=False, assistant=False):
    """Serialize a workspace store's first publication with retirement, after reading the request.

    Returns a context manager that holds the account authority's writer lock and rechecks that the user is
    still an active editor of the selected workspace (``Directory.ownership_write``). It raises
    ``PermissionError`` without an ``errno`` when access was revoked while the request was being read. Workspace
    deletion takes the same lock before it checks for remaining records, so nothing is written into a workspace
    being retired. Callers enter it after validating and hashing their input, so the lock covers only the
    write. ``member`` accepts any active role in the workspace, for a record that belongs to the account itself.
    Without a resource scope the unauthenticated fixture gets a no-op and anything else raises
    ``PermissionError``.
    """
    ctx = getattr(handler, "resource_scope", None)
    if ctx is None and getattr(handler.server, "allow_unauthenticated_fixture", False):
        return nullcontext()
    if ctx is None:
        raise PermissionError("Select an authorized workspace.")
    options = {"member": True} if member else {}
    if assistant:
        options["assistant"] = True
    return handler.server.accounts.ownership_write(ctx.workspace, ctx.user, ctx.user, **options)
