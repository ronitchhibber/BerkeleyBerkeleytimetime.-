"""Tiny JSON-over-HTTPS helper on the standard library, with retries.

`transport` is injectable so tests can assert on request shapes without a network.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

Transport = Callable[[str, str, dict, bytes | None, float], tuple[int, bytes]]


class HttpError(RuntimeError):
    def __init__(self, status: int, url: str, body: str):
        super().__init__(f"HTTP {status} from {urllib.parse.urlsplit(url).netloc}: {body[:300]}")
        self.status = status
        self.body = body


def _urllib_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def request_json(
    method: str,
    url: str,
    *,
    headers: dict | None = None,
    params: dict | None = None,
    body: dict | None = None,
    timeout: float = 30.0,
    retries: int = 3,
    transport: Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
):
    """Send a request and decode a JSON response. Retries 429/5xx and network errors."""
    if params:
        clean = {k: v for k, v in params.items() if v is not None}
        url = f"{url}?{urllib.parse.urlencode(clean)}"
    hdrs = {"Accept": "application/json", "User-Agent": "trading-desk/0.1"}
    hdrs.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    send = transport or _urllib_transport
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            status, raw = send(method, url, hdrs, data, timeout)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last_error = exc
        else:
            if status < 300:
                return json.loads(raw) if raw.strip() else None
            last_error = HttpError(status, url, raw.decode(errors="replace"))
            if status != 429 and status < 500:
                raise last_error
        if attempt < retries:
            sleep(min(2.0**attempt, 8.0))
    raise last_error  # type: ignore[misc]
