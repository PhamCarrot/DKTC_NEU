from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path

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

    def __init__(self, service: str = REDESIGN_SERVICE, *, profile_dir: Path | str | None = None,
                 migrate_legacy: bool = False):
        scope = os.path.normcase(str(Path(profile_dir).resolve())) if profile_dir is not None else None
        self.service = f"{service}-{hashlib.sha256(scope.encode('utf-8')).hexdigest()[:20]}" if scope else service
        self._legacy_service = service if scope and migrate_legacy else None

    def get(self, key: str) -> str | None:
        kr = _keyring()
        value = kr.get_password(self.service, key)
        if value is None and self._legacy_service:
            value = kr.get_password(self._legacy_service, key)
            if value is not None:
                try:
                    self.set(key, value)
                except Exception as error:
                    log.warning("Không chuyển được bí mật sang hồ sơ mới: %s", type(error).__name__)
                else:
                    self._delete(kr, self._legacy_service, key)
        return value

    def set(self, key: str, value: str) -> None:
        if not store_password(value, key, self.service):
            raise KeyringUnavailable("ghi vào Windows Credential Manager không đọc lại được")

    def delete(self, key: str) -> None:
        kr = _keyring()
        self._delete(kr, self.service, key)
        if self._legacy_service:
            self._delete(kr, self._legacy_service, key)

    @staticmethod
    def _delete(kr, service: str, key: str) -> None:
        try:
            kr.delete_password(service, key)
        except Exception as e:
            log.info("không xóa được bí mật (%s)", type(e).__name__)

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
