"""Bounded JSON object requests with unique keys and finite numbers."""

import json
import math
import re


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field.")
        result[key] = value
    return result


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Input numbers must be finite.")
    return number


def request_body(h, limit, optional=False):
    """Read exactly the advertised number of bytes. Optional means an empty body, never a truncated one."""
    lengths = h.headers.get_all("Content-Length", []) if hasattr(h.headers, "get_all") else (
        [h.headers["Content-Length"]] if "Content-Length" in h.headers else [])
    if (len(lengths) > 1 or "Transfer-Encoding" in h.headers
            or lengths and not re.fullmatch(r"[0-9]{1,10}", lengths[0])):
        raise ValueError("Invalid request framing.")
    length = int(lengths[0]) if lengths else 0
    if optional and length == 0:
        return {}
    if not 0 < length <= limit:
        raise ValueError("The request size is outside the allowed limit.")
    if h.headers.get("Content-Type", "").partition(";")[0].strip().lower() != "application/json":
        raise ValueError("Send an application/json object.")
    raw = h.rfile.read(length)
    if len(raw) != length:
        raise ValueError("Incomplete request.")
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("Invalid UTF-8 JSON.") from None
    except RecursionError:
        raise ValueError("The JSON request is nested too deeply.") from None
    if not isinstance(body, dict):
        raise ValueError("Supply a JSON object.")
    return body
