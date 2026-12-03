from __future__ import annotations

import json as jsonlib
import math
import os
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

from neu import adapter
from neu.engine.budget import (PRIO_CATALOG, PRIO_QUOTA, PRIO_READBACK, PRIO_WATCH, PRIO_WRITE,
                               BudgetBlocked, RequestBudget)


READ_ONLY_REASON = "Chế độ chỉ đọc (--read-only): app không gửi lệnh ghi nào tới portal."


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
    if endpoint in (adapter.EP_REGISTED, adapter.EP_LOGIN, adapter.EP_CHECK_EXITS, adapter.EP_CHECK_EXITS_CHANGE):
        return PRIO_READBACK
    if endpoint == adapter.EP_QUOTA:
        return PRIO_QUOTA
    if endpoint == adapter.EP_CLASSES:
        return PRIO_WATCH
    return PRIO_CATALOG


def _retry_after(value) -> float | None:
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0.0, min(seconds, 120.0)) if math.isfinite(seconds) else None


class PortalClient:
    def __init__(self, api_base: str, budget: RequestBudget, *, timeout: float = 10.0,
                 transport: httpx.BaseTransport | None = None, read_only: bool = False):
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
        self.destructive_manual_locked = adapter.destructive_manual_locked_for(base)
        self.destructive_auto_locked = adapter.destructive_auto_locked_for(base)
        self.read_only = bool(read_only)
        self.budget = budget
        self.timeout = float(timeout)
        self._http = httpx.Client(
            follow_redirects=False, trust_env=False, headers=dict(adapter.STATIC_HEADERS), timeout=self.timeout,
            transport=transport, limits=httpx.Limits(max_connections=16, max_keepalive_connections=16),
        )

    @property
    def destructive_locked(self) -> bool:
        return self.destructive_manual_locked and self.destructive_auto_locked

    def close(self) -> None:
        self._http.close()

    def check_allowed(self, method: str, endpoint: str, purpose: str, *, params: dict | None = None,
                      auto: bool = False) -> None:
        expected = adapter.ALLOWED_ENDPOINTS.get(endpoint)
        if expected is None or expected != method.upper():
            raise PortalNotAllowed(f"endpoint không có trong danh sách cho phép: {method} {endpoint}")
        if purpose == "read" and endpoint in adapter.WRITE_ENDPOINTS:
            raise PortalNotAllowed(f"đường đọc không được gọi endpoint ghi: {endpoint}")
        if purpose == "write" and endpoint not in adapter.WRITE_ENDPOINTS:
            raise PortalNotAllowed(f"đường ghi chỉ gọi endpoint ghi: {endpoint}")
        if self.read_only and endpoint in adapter.WRITE_ENDPOINTS:
            raise PortalNotAllowed(READ_ONLY_REASON)
        if adapter.is_destructive_request(endpoint, params):
            if auto and self.destructive_auto_locked:
                raise PortalNotAllowed(adapter.DESTRUCTIVE_AUTO_LOCK_REASON)
            if not auto and self.destructive_manual_locked:
                raise PortalNotAllowed(adapter.DESTRUCTIVE_MANUAL_LOCK_REASON)

    def send(self, method: str, endpoint: str, *, params: dict | None = None, json=None, token: str | None = None,
             purpose: str = "read", priority: int | None = None, timeout: float | None = None,
             budget_wait: float | None = 15.0, on_sent=None, pre_send=None, auto: bool = False) -> PortalResponse:
        method = method.upper()
        self.check_allowed(method, endpoint, purpose, params=params, auto=auto)
        prio = default_priority(endpoint) if priority is None else priority
        try:
            ticket = self.budget.acquire(prio, timeout=budget_wait)
        except BudgetBlocked as e:
            raise PortalNotSent(e.reason, str(e)) from e
        accounting = {}
        try:
            if pre_send is not None:
                pre_send()
            headers = {"Authorization": f"Bearer {token}"} if token else None
            started = time.monotonic()
            sent_at = time.time()
            if on_sent is not None:
                on_sent(sent_at)
            self.budget.mark_dispatched(ticket)
            try:
                resp = self._http.request(method, self.api_base + endpoint, params=params, json=json, headers=headers,
                                          timeout=timeout or self.timeout)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
                accounting["error"] = f"không kết nối được portal: {type(e).__name__}"
                raise PortalNotSent("connect", f"không kết nối được portal ({type(e).__name__})") from e
            except httpx.HTTPError as e:
                accounting.update(latency_s=time.monotonic() - started, error=type(e).__name__)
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
            retry_after = _retry_after(resp.headers.get("Retry-After")) if resp.status_code == 429 else None
            accounting.update(status=resp.status_code, latency_s=latency, retry_after=retry_after, soft_block=soft_block)
            return PortalResponse(endpoint=endpoint, status=resp.status_code, headers=dict(resp.headers), text=text,
                                  data=data, json_ok=json_ok, latency_ms=int(latency * 1000), sent_at=sent_at)
        finally:
            self.budget.release(ticket, **accounting)


class PortalSession:

    def __init__(self, client: PortalClient, auth):
        self.client = client
        self.auth = auth

    def token(self) -> str:
        return self.auth.ensure_token(self.client)

    def read(self, method: str, endpoint: str, *, params=None, json=None, priority=None, timeout=None) -> PortalResponse:
        token = self.token()
        resp = self.client.send(method, endpoint, params=params, json=json, token=token, priority=priority, timeout=timeout)
        if resp.status == 401:
            self.auth.invalidate(token)
            resp = self.client.send(method, endpoint, params=params, json=json, token=self.token(),
                                    priority=priority, timeout=timeout)
        return resp
