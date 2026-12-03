from __future__ import annotations

import ipaddress
import json
import re
import logging
import time
import urllib.request
import urllib.error
from urllib.parse import urlsplit

from neu.notify.errors import DeliveryRejected, RateLimited, open_notification, permanent_http_error, retry_after_of

log = logging.getLogger("neu.discord")

MAX_LEN = 1900


def valid_webhook_url(value: str) -> bool:
    if not value or len(value) > 1024 or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        return False
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").rstrip(".")
        port = parts.port
    except ValueError:
        return False
    if (parts.scheme != "https" or not host or parts.username is not None or parts.password is not None
            or port == 0 or host in ("localhost", "neu.edu.vn") or host.endswith((".localhost", ".neu.edu.vn"))):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "." in host and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split("."))
    return address.is_global and not address.is_multicast


def deliver(webhook_url: str, content: str, username: str = "DKTC_NEU") -> bool:
    if not valid_webhook_url(webhook_url) or "XXXX" in webhook_url:
        raise DeliveryRejected("Webhook Discord chưa cấu hình hoặc không hợp lệ.")
    text = content[:MAX_LEN * 4]
    for offset in range(0, len(text), MAX_LEN):
        if offset:
            time.sleep(0.5)
        try:
            req = urllib.request.Request(webhook_url, method="POST",
                                         data=json.dumps({"content": text[offset:offset + MAX_LEN],
                                                          "username": username}).encode("utf-8"),
                                         headers={"Content-Type": "application/json", "User-Agent": "DKTC_NEU/2.0"})
            with open_notification(req, timeout=15) as resp:
                if resp.status not in (200, 204):
                    return False
        except urllib.error.HTTPError as e:
            with e:
                if e.code == 429:
                    raise RateLimited(retry_after_of(e.headers, e.read(8192)), remaining=text[offset:]) from None
                if permanent_http_error(e.code):
                    raise DeliveryRejected(f"Discord HTTP {e.code}") from None
            log.warning("Discord HTTP %s", e.code)
            return False
        except Exception as e:
            log.warning("Discord gửi lỗi: %s", type(e).__name__)
            return False
    return True
