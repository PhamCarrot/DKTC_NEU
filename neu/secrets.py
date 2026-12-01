from __future__ import annotations

import logging

log = logging.getLogger("neu.secrets")

REDESIGN_SERVICE = "neu-monitor-v2"


class KeyringUnavailable(RuntimeError):
    pass


def _keyring():
    try:
        import keyring  # noqa: PLC0415
        return keyring
    except ImportError as e:
        raise KeyringUnavailable(
            "the 'keyring' package is not installed — run: .venv\\Scripts\\python.exe -m pip install keyring"
        ) from e


def store_password(secret: str, key: str, service: str = REDESIGN_SERVICE) -> bool:
    kr = _keyring()
    kr.set_password(service, key, secret)
    try:
        return kr.get_password(service, key) == secret
    except Exception:
        return False


class KeyringSecretStore:

    def __init__(self, service: str = REDESIGN_SERVICE):
        self.service = service

    def get(self, key: str) -> str | None:
        return _keyring().get_password(self.service, key)

    def set(self, key: str, value: str) -> None:
        if not store_password(value, key, self.service):
            raise KeyringUnavailable("ghi vào Windows Credential Manager không đọc lại được")

    def delete(self, key: str) -> None:
        kr = _keyring()
        try:
            kr.delete_password(self.service, key)
        except Exception as e:
            log.info("không xóa được bí mật %s/%s (%s)", self.service, key, type(e).__name__)

    def has(self, key: str) -> bool:
        try:
            return bool(self.get(key))
        except Exception:
            return False


class MemorySecretStore(KeyringSecretStore):

    def __init__(self):
        super().__init__("memory")
        self._data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def set(self, key: str, value: str) -> None:
        self._data[key] = value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)
