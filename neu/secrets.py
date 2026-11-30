from __future__ import annotations

import logging
from pathlib import Path

from neu.statefiles import atomic_write_json

log = logging.getLogger("neu.secrets")

KEYRING_SERVICE = "neu-monitor"

DEFAULT_KEY = "portal-password"

MARKER_PREFIX = "keyring:"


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


def is_marker(value) -> bool:
    return isinstance(value, str) and value.startswith(MARKER_PREFIX)


def store_password(secret: str, key: str = DEFAULT_KEY, service: str = KEYRING_SERVICE) -> bool:
    kr = _keyring()
    kr.set_password(service, key, secret)
    try:
        return kr.get_password(service, key) == secret
    except Exception:
        return False


def read_password(key: str = DEFAULT_KEY, service: str = KEYRING_SERVICE) -> str | None:
    return _keyring().get_password(service, key)


def resolve_or_migrate(raw: dict, path: Path | None) -> dict:
    if not isinstance(raw, dict):
        return raw
    password = raw.get("password")
    if not isinstance(password, str) or not password:
        return raw

    out = dict(raw)

    if is_marker(password):
        key = password[len(MARKER_PREFIX):].strip() or DEFAULT_KEY
        try:
            secret = read_password(key)
        except Exception as e:
            raise KeyringUnavailable(
                f"config password is stored as '{password}' but the OS credential store is unusable ({e}). "
                f"Recovery: edit config.json and replace the password value with your plaintext portal password — "
                f"it will be re-migrated on the next start once keyring works."
            ) from e
        if not secret:
            raise KeyringUnavailable(
                f"config password points at credential '{KEYRING_SERVICE}/{key}' but nothing is stored there. "
                f"Recovery: edit config.json and replace the password value with your plaintext portal password "
                f"(it migrates back into the vault automatically), or re-store it manually with: "
                f"python -c \"import keyring; keyring.set_password('{KEYRING_SERVICE}', '{key}', '<password>')\""
            )
        out["password"] = secret
        log.info("password resolved from OS credential store (%s/%s)", KEYRING_SERVICE, key)
        return out

    try:
        migrated = store_password(password)
    except Exception as e:
        log.warning(
            "PASSWORD MIGRATION SKIPPED — cannot reach the OS credential store (%s). "
            "Your password stays plaintext in config.json. Install/repair keyring or ignore if intentional.",
            e,
        )
        return out

    if not migrated:
        log.warning(
            "PASSWORD MIGRATION FAILED — vault write did not round-trip. "
            "Your password stays plaintext in config.json; nothing was changed."
        )
        return out

    if path is not None:
        disk = dict(raw)
        disk["password"] = MARKER_PREFIX + DEFAULT_KEY
        try:
            atomic_write_json(path, disk, indent=2)
            log.info(
                "password migrated to Windows Credential Manager (%s/%s) — config.json now stores only the marker '%s%s'",
                KEYRING_SERVICE, DEFAULT_KEY, MARKER_PREFIX, DEFAULT_KEY,
            )
        except Exception as e:
            log.warning("config rewrite after password migration failed (%s) — will retry next start", e)
    out["password"] = password
    return out


REDESIGN_SERVICE = "neu-monitor-v2"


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
