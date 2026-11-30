from __future__ import annotations

import json as jsonlib
import os
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from neu import adapter
from neu.engine.budget import (PRIO_CATALOG, PRIO_QUOTA, PRIO_READBACK, PRIO_WATCH, PRIO_WRITE,
                               BudgetBlocked, RequestBudget)


class PortalError(RuntimeError):
    pass


class PortalNotAllowed(PortalError):
    pass


class PortalNotSent(PortalError):

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class PortalAmbiguous(PortalError):
    pass


@dataclass
class PortalResponse:
    endpoint: str
    status: int
    headers: dict
    text: str
    data: object = None
    json_ok: bool = False
    latency_ms: int = 0
    sent_at: float = field(default_factory=time.time)

    @property
    def message(self) -> str:
        return adapter.portal_message(self.data if self.json_ok else None, self.text)


def default_priority(endpoint: str) -> int:
    if endpoint in adapter.WRITE_ENDPOINTS:
        return PRIO_WRITE
    if endpoint in (adapter.EP_REGISTED, adapter.EP_LOGIN, adapter.EP_CHECK_EXITS):
        return PRIO_READBACK
    if endpoint == adapter.EP_QUOTA:
        return PRIO_QUOTA
    if endpoint == adapter.EP_CLASSES:
        return PRIO_WATCH
    return PRIO_CATALOG


def _retry_after(value) -> float | None:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


class PortalClient:
    def __init__(self, api_base: str, budget: RequestBudget, *, timeout: float = 10.0,
                 transport: httpx.BaseTransport | None = None):
        base = api_base if api_base.endswith("/") else api_base + "/"
        parts = urlsplit(base)
        host = (parts.hostname or "").lower()
        loopback = host in adapter.LOOPBACK_HOSTS
        if not loopback and host not in adapter.REAL_PORTAL_HOSTS:
            raise PortalNotAllowed(f"host không nằm trong danh sách cho phép: {host!r}")
        if not loopback and parts.scheme != "https":
            raise PortalNotAllowed("portal thật chỉ được gọi qua https")
        if not loopback and os.environ.get("NEU_FORBID_REAL_PORTAL"):
            raise PortalNotAllowed("NEU_FORBID_REAL_PORTAL đang bật: chỉ cho phép simulator loopback")
        self.api_base = base
        self.host = host
        self.loopback = loopback
        self.destructive_locked = adapter.destructive_locked_for(base)
        self.budget = budget
        self.timeout = float(timeout)
        self._http = httpx.Client(
            follow_redirects=False, trust_env=False, headers=dict(adapter.STATIC_HEADERS), timeout=self.timeout,
            transport=transport, limits=httpx.Limits(max_connections=16, max_keepalive_connections=16),
        )

    def close(self) -> None:
        self._http.close()

    def check_allowed(self, method: str, endpoint: str, purpose: str) -> None:
        expected = adapter.ALLOWED_ENDPOINTS.get(endpoint)
        if expected is None or expected != method.upper():
            raise PortalNotAllowed(f"endpoint không có trong danh sách cho phép: {method} {endpoint}")
        if purpose == "read" and endpoint in adapter.WRITE_ENDPOINTS:
            raise PortalNotAllowed(f"đường đọc không được gọi endpoint ghi: {endpoint}")
        if purpose == "write" and endpoint not in adapter.WRITE_ENDPOINTS:
            raise PortalNotAllowed(f"đường ghi chỉ gọi endpoint ghi: {endpoint}")
        if endpoint in adapter.DESTRUCTIVE_ENDPOINTS and self.destructive_locked:
            raise PortalNotAllowed(adapter.DESTRUCTIVE_LOCK_REASON)

    def send(self, method: str, endpoint: str, *, params: dict | None = None, json=None, token: str | None = None,
             purpose: str = "read", priority: int | None = None, timeout: float | None = None,
             budget_wait: float | None = 15.0, on_sent=None) -> PortalResponse:
        method = method.upper()
        self.check_allowed(method, endpoint, purpose)
        prio = default_priority(endpoint) if priority is None else priority
        try:
            ticket = self.budget.acquire(prio, timeout=budget_wait)
        except BudgetBlocked as e:
            raise PortalNotSent(e.reason, str(e)) from e
        headers = {"Authorization": f"Bearer {token}"} if token else None
        started = time.monotonic()
        sent_at = time.time()
        if on_sent is not None:
            on_sent(sent_at)
        try:
            resp = self._http.request(method, self.api_base + endpoint, params=params, json=json, headers=headers,
                                      timeout=timeout or self.timeout)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
            self.budget.release(ticket, error=f"không kết nối được portal: {type(e).__name__}")
            raise PortalNotSent("connect", f"không kết nối được portal ({type(e).__name__})") from e
        except httpx.HTTPError as e:
            self.budget.release(ticket, latency_s=time.monotonic() - started, error=f"{type(e).__name__}")
            raise PortalAmbiguous(f"không có phản hồi tin được từ portal ({type(e).__name__})") from e
        latency = time.monotonic() - started
        text = resp.text
        data, json_ok = None, False
        if resp.content:
            try:
                data = jsonlib.loads(text)
                json_ok = True
            except ValueError:
                pass
        soft_block = resp.status_code == 200 and bool(resp.content) and not json_ok
        self.budget.release(ticket, status=resp.status_code, latency_s=latency,
                            retry_after=_retry_after(resp.headers.get("Retry-After")) if resp.status_code == 429 else None,
                            soft_block=soft_block, error=None)
        return PortalResponse(endpoint=endpoint, status=resp.status_code, headers=dict(resp.headers), text=text,
                              data=data, json_ok=json_ok, latency_ms=int(latency * 1000), sent_at=sent_at)


class PortalSession:

    def __init__(self, client: PortalClient, auth):
        self.client = client
        self.auth = auth
        self.httpx_shim = _HttpxShim(client)

    def token(self) -> str:
        return self.auth.ensure_token(self.httpx_shim)

    def read(self, method: str, endpoint: str, *, params=None, json=None, priority=None, timeout=None) -> PortalResponse:
        token = self.token()
        resp = self.client.send(method, endpoint, params=params, json=json, token=token, priority=priority, timeout=timeout)
        if resp.status == 401:
            self.auth.invalidate(token)
            resp = self.client.send(method, endpoint, params=params, json=json, token=self.token(),
                                    priority=priority, timeout=timeout)
        return resp


class _HttpxShim:

    def __init__(self, client: PortalClient):
        self.client = client

    def _do(self, method: str, url: str, *, json=None, headers=None, params=None, timeout=None) -> httpx.Response:
        if not url.startswith(self.client.api_base):
            raise PortalNotAllowed(f"URL ngoài api_base: {url}")
        rest = url[len(self.client.api_base):]
        endpoint, _, query = rest.partition("?")
        merged = dict(httpx.QueryParams(query))
        merged.update(params or {})
        token = None
        auth_header = (headers or {}).get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[len("Bearer "):]
        r = self.client.send(method, endpoint, params=merged or None, json=json, token=token, timeout=timeout)
        hdrs = {k: v for k, v in r.headers.items()
                if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")}
        return httpx.Response(r.status, headers=hdrs, content=r.text.encode("utf-8"),
                              request=httpx.Request(method, url))

    def post(self, url, *, json=None, headers=None, params=None, timeout=None):
        return self._do("POST", url, json=json, headers=headers, params=params, timeout=timeout)

    def get(self, url, *, headers=None, params=None, timeout=None):
        return self._do("GET", url, headers=headers, params=params, timeout=timeout)


class AuthShim:

    def __init__(self, session: PortalSession):
        self.session = session

    def ensure_token(self, _client) -> str:
        return self.session.token()

    def invalidate(self) -> None:
        self.session.auth.invalidate(self.session.auth._token)
