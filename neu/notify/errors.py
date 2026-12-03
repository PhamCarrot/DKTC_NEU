from __future__ import annotations

import json
import urllib.request

MAX_RETRY_AFTER = 120.0


class DeliveryRejected(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_notification(request, *, timeout: float):
    return urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout)


def permanent_http_error(code: int) -> bool:
    return code in (400, 401, 403, 404, 410) or 300 <= code < 400


class RateLimited(Exception):
    def __init__(self, seconds: float, *, remaining: str | None = None):
        super().__init__(f"bị giới hạn tốc độ, thử lại sau {seconds:g}s")
        self.seconds = max(0.0, min(MAX_RETRY_AFTER, float(seconds)))
        self.remaining = remaining


def retry_after_of(headers, body: bytes | str | None, default: float = 1.0) -> float:
    try:
        value = headers.get("Retry-After") if headers is not None else None
        if value is not None:
            return max(0.0, float(value))
    except (TypeError, ValueError):
        pass
    try:
        data = json.loads(body.decode("utf-8") if isinstance(body, bytes) else (body or "{}"))
    except (ValueError, UnicodeDecodeError, AttributeError):
        return default
    if isinstance(data, dict):
        for source in (data, data.get("parameters")):
            if isinstance(source, dict) and source.get("retry_after") is not None:
                try:
                    return max(0.0, float(source["retry_after"]))
                except (TypeError, ValueError):
                    pass
    return default
