from __future__ import annotations

import math
import re

from neu.discord import valid_webhook_url
from neu.engine import ApiError

TELEGRAM_TOKEN_KEY = "telegram-bot-token"
DISCORD_WEBHOOK_KEY = "discord-webhook-url"

SETTING_RULES = {
    "auto_register_enabled": ("bool", None),
    "max_req_per_sec": ("int", (1, 10)),
    "gate_concurrency": ("int", (1, 6)),
    "precheck_auto": ("bool", None),
    "sound_enabled": ("bool", None),
    "browser_notify_enabled": ("bool", None),
    "telegram_enabled": ("bool", None),
    "discord_enabled": ("bool", None),
}


class SettingsMixin:
    def settings_view(self) -> dict:
        def has(key):
            try:
                return bool(self.secrets.get(key))
            except Exception:
                return False
        chat = self.setting("telegram_chat_id")
        return {
            "auto_register_enabled": bool(self.setting("auto_register_enabled")),
            "max_req_per_sec": int(self.setting("max_req_per_sec")),
            "gate_concurrency": int(self.setting("gate_concurrency")),
            "precheck_auto": bool(self.setting("precheck_auto")),
            "sound_enabled": bool(self.setting("sound_enabled")),
            "browser_notify_enabled": bool(self.setting("browser_notify_enabled")),
            "telegram": {"enabled": bool(self.setting("telegram_enabled")) and has(TELEGRAM_TOKEN_KEY),
                         "configured": has(TELEGRAM_TOKEN_KEY),
                         "chat_id_masked": ("***" + str(chat)[-4:]) if chat else None},
            "discord": {"enabled": bool(self.setting("discord_enabled")) and has(DISCORD_WEBHOOK_KEY),
                        "configured": has(DISCORD_WEBHOOK_KEY)},
        }

    def patch_settings(self, patch: dict) -> dict:
        if not isinstance(patch, dict) or not patch:
            raise ApiError(400, "invalid_setting", "Không có cài đặt nào để đổi.")
        updates, secrets = {}, {}
        for k, v in patch.items():
            if k in SETTING_RULES:
                kind, bounds = SETTING_RULES[k]
                if kind == "bool":
                    if not isinstance(v, bool):
                        raise ApiError(400, "invalid_setting", f"{k} phải là true/false.")
                else:
                    if (isinstance(v, bool) or not isinstance(v, (int, float))
                            or isinstance(v, float) and (not math.isfinite(v) or not v.is_integer())):
                        raise ApiError(400, "invalid_setting", f"{k} phải là số nguyên.")
                    if not bounds[0] <= v <= bounds[1]:
                        raise ApiError(400, "invalid_setting", f"{k} phải trong khoảng {bounds[0]}–{bounds[1]}.")
                    v = int(v)
                updates[k] = v
            elif k in ("telegram_bot_token", "discord_webhook_url"):
                if v is not None and (not isinstance(v, str) or not v.strip()):
                    raise ApiError(400, "invalid_setting", f"{k} không hợp lệ.")
                value = v.strip() if v else None
                valid = (valid_webhook_url(v) if k == "discord_webhook_url"
                         else bool(re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", value))) if value else True
                if not valid:
                    raise ApiError(400, "invalid_setting", f"{k} không hợp lệ.")
                secrets[k] = value
            elif k == "telegram_chat_id":
                if v is not None and (not isinstance(v, (str, int)) or not re.fullmatch(r"-?[0-9]+", str(v).strip())):
                    raise ApiError(400, "invalid_setting", "Chat ID Telegram phải là số.")
                updates[k] = str(v).strip() if v is not None else None
            else:
                raise ApiError(400, "invalid_setting", f"Cài đặt không hỗ trợ: {k}.")
        key_of = {"telegram_bot_token": TELEGRAM_TOKEN_KEY, "discord_webhook_url": DISCORD_WEBHOOK_KEY}
        with self._settings_lock:
            for k, v in secrets.items():
                try:
                    if v is None:
                        self.secrets.delete(key_of[k])
                    else:
                        self.secrets.set(key_of[k], v)
                except Exception as e:
                    raise ApiError(500, "secret_store_failed", f"Không lưu được vào Windows Credential Manager ({type(e).__name__}).") from e
            for k, v in updates.items():
                self.store.set_setting(k, v)
            if "max_req_per_sec" in updates:
                self.budget.set_hard_cap(updates["max_req_per_sec"])
            self.notifier.refresh_configuration()
            settings = self.settings_view()
            self.publish("settings", settings)
        self.on_settings_changed(updates)
        self.publish("credits", self.credits_view())
        return settings

    def _check_expected_auto(self, body: dict) -> None:
        if "expected_auto_register_enabled" not in body:
            return
        expected = body["expected_auto_register_enabled"]
        if not isinstance(expected, bool):
            raise ApiError(400, "invalid_body", "Trạng thái Tự đăng ký phải là true/false.")
        if expected != self.setting("auto_register_enabled"):
            raise ApiError(409, "stale_settings", "Tự đăng ký vừa thay đổi. Hãy kiểm tra công tắc rồi thử lại.")

    def on_settings_changed(self, updates: dict) -> None:
        self.decider.kick()
