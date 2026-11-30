from __future__ import annotations

import base64
import json
import logging
import re
import threading
import time

from neu import adapter

log = logging.getLogger("neu.auth")

_TOKEN_KEY = re.compile(r"(access_?token|^token$|id_?token|jwt|refresh_?token)", re.I)


def _jwt_expiry(token: str) -> float | None:
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
        exp = data.get("exp")
        return float(exp) if exp else None
    except Exception:
        return None


def _looks_like_jwt(value: str) -> bool:
    return value.count(".") == 2 and len(value) > 40


def find_token(obj):
    best = None
    best_score = -99

    def walk(node, path):
        nonlocal best, best_score
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{path}.{k}" if path else k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")
        elif isinstance(node, str) and len(node) > 20 and _TOKEN_KEY.search(path):
            score = 0
            if _looks_like_jwt(node):
                score += 2
            if "refresh" in path.lower():
                score -= 4
            if score > best_score:
                best_score = score
                best = (path, node)

    walk(obj, "")
    return best


class AuthClient:

    def __init__(self, api_base: str, username: str, password: str):
        self.api_base = api_base.rstrip("/") + "/"
        self.username = username
        self.password = password
        self._token: str | None = None
        self._expires_at: float = 0.0

    @property
    def token(self) -> str | None:
        if self._token is None:
            return None
        if self._expires_at and time.time() > self._expires_at - 300:
            return None
        return self._token

    def invalidate(self) -> None:
        self._token = None
        self._expires_at = 0.0

    def login(self, client) -> str:
        raise NotImplementedError

    def ensure_token(self, client) -> str:
        token = self.token
        if token is None:
            token = self.login(client)
        return token


NON_CREDENTIAL_STATUSES = frozenset({403, 408, 429})


class AuthLocked(RuntimeError):
    pass


class AuthRejected(RuntimeError):

    def __init__(self, status: int, message: str, failures: int, locked: bool):
        super().__init__(message)
        self.status = status
        self.failures = failures
        self.locked = locked


class SingleFlightAuth(AuthClient):

    def __init__(self, api_base: str, username: str, password: str, *, max_failures: int = 3):
        super().__init__(api_base, username, password)
        self.max_failures = int(max_failures)
        self.failures = 0
        self.locked = False
        self.login_count = 0
        self.login_data: dict = {}
        self.last_error: str | None = None
        self._flight = threading.Lock()
        self._state = threading.Lock()

    def ensure_token(self, client) -> str:
        with self._flight:
            token = self.token
            if token is None:
                token = self.login(client)
            return token

    def invalidate(self, token: str | None = None) -> None:
        with self._state:
            if token is None or token == self._token:
                self._token = None
                self._expires_at = 0.0

    def unlock(self) -> None:
        with self._state:
            self.failures = 0
            self.locked = False
            self.last_error = None

    def set_password(self, password: str) -> None:
        with self._state:
            self.password = password

    def login(self, client) -> str:
        if self.locked:
            raise AuthLocked(self.last_error or "Đăng nhập đang bị ngắt mạch sau nhiều lần sai mật khẩu.")
        self.login_count += 1
        resp = client.post(self.api_base + adapter.EP_LOGIN,
                           json={"username": self.username, "password": self.password}, timeout=30)
        status = int(resp.status_code)
        if 400 <= status < 500 and status not in NON_CREDENTIAL_STATUSES:
            try:
                message = adapter.portal_message(resp.json(), resp.text)
            except Exception:
                message = resp.text[:200]
            with self._state:
                self.failures += 1
                self.locked = self.failures >= self.max_failures
                self.last_error = message or f"HTTP {status}"
                failures, locked = self.failures, self.locked
            raise AuthRejected(status, self.last_error, failures, locked)
        if status != 200:
            raise RuntimeError(f"đăng nhập lỗi: HTTP {status}")
        try:
            data = resp.json()
        except Exception as e:
            raise RuntimeError("đăng nhập trả về không phải JSON") from e
        found = find_token(data)
        if not found:
            raise RuntimeError("không tìm thấy token trong phản hồi đăng nhập")
        token = found[1]
        exp = _jwt_expiry(token)
        with self._state:
            self._token = token
            self._expires_at = exp or 0.0
            self.failures = 0
            self.last_error = None
            self.login_data = data if isinstance(data, dict) else {}
        log.info("đăng nhập thành công (%s)", self.username)
        return token
