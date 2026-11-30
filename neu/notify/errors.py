from __future__ import annotations

import json

MAX_RETRY_AFTER = 120.0


class RateLimited(Exception):
    def __init__(self, seconds: float):
        super().__init__(f"bị giới hạn tốc độ, thử lại sau {seconds:g}s")
        self.seconds = max(0.0, min(MAX_RETRY_AFTER, float(seconds)))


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
