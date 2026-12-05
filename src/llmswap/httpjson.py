"""One small JSON GET that never follows a redirect.

Provider usage calls carry the account's bearer token, so they must only go to
the address the provider module names. A redirect would hand the token to
another host; here it is an error instead.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request


class HttpFailure(Exception):
    """``status`` is the HTTP status, or 0 for a network failure."""

    def __init__(self, status: int) -> None:
        super().__init__(f"http {status}" if status else "network")
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def get_json(url: str, headers: dict[str, str], *, timeout: float = 20.0) -> dict:
    return _request(url, headers, None, timeout)


def post_json(url: str, headers: dict[str, str], body: dict, *, timeout: float = 20.0) -> dict:
    return _request(url, headers, json.dumps(body).encode(), timeout)


def _request(url: str, headers: dict[str, str], data: bytes | None, timeout: float) -> dict:
    hdrs = {"Accept": "application/json", "User-Agent": "llmswap", **headers}
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, headers=hdrs, data=data)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise HttpFailure(exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise HttpFailure(0) from None
