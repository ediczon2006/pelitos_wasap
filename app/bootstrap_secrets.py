"""First-boot secret auto-generation in persistent `data/` volume and non-secret branding overrides."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import secrets
import threading
from pathlib import Path
from typing import Any

HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def is_placeholder_secret(value: str | None) -> bool:
    if not value or not value.strip():
        return True
    cleaned = value.strip()
    return cleaned.startswith("REEMPLAZA_CON_") or cleaned.upper() == "AUTO_GENERATE"


class AuthTokenHolder:
    """Thread-safe holder for the active ADMIN_TOKEN (updatable once during Step 1 of Setup Wizard)."""

    def __init__(self, initial_token: str) -> None:
        self._lock = threading.RLock()
        self._token = initial_token

    def get(self) -> str:
        with self._lock:
            return self._token

    def set(self, new_token: str) -> None:
        with self._lock:
            self._token = new_token


class RuntimeVault:
    """
    Stores auto-generated `ADMIN_TOKEN` and `ENCRYPTION_KEY` in `data/.runtime_secrets.json`
    (inside the Docker persistent volume, excluded from Git) when not explicitly set in `.env`.
    """

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.secrets_path = data_dir / ".runtime_secrets.json"
        self.branding_path = data_dir / "branding_override.json"
        self._lock = threading.RLock()

    def _read_json(self, path: Path) -> dict[str, Any]:
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_json_secure(self, path: Path, payload: dict[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(tmp_path, 0o600)
        tmp_path.replace(path)

    def resolve_startup_secrets(
        self,
        env_admin_token: str,
        env_encryption_key: str,
    ) -> tuple[str, str, bool]:
        """
        Return `(admin_token, encryption_key, admin_claimed)`.
        - If explicit non-placeholder env vars are given, uses them directly (`admin_claimed=True`).
        - If missing or placeholder, loads or generates strong secrets in `data/.runtime_secrets.json`.
        """
        with self._lock:
            admin_from_env = not is_placeholder_secret(env_admin_token)
            enc_from_env = not is_placeholder_secret(env_encryption_key)

            if admin_from_env and enc_from_env:
                return env_admin_token.strip(), env_encryption_key.strip(), True

            stored = self._read_json(self.secrets_path)
            changed = False

            if admin_from_env:
                final_admin = env_admin_token.strip()
                admin_claimed = True
            else:
                saved_admin = str(stored.get("admin_token") or "").strip()
                if len(saved_admin) >= 32:
                    final_admin = saved_admin
                    admin_claimed = bool(stored.get("admin_claimed", False))
                else:
                    final_admin = secrets.token_urlsafe(36)
                    stored["admin_token"] = final_admin
                    stored["admin_claimed"] = False
                    admin_claimed = False
                    changed = True

            if enc_from_env:
                final_enc = env_encryption_key.strip()
            else:
                saved_enc = str(stored.get("encryption_key") or "").strip()
                if saved_enc:
                    final_enc = saved_enc
                else:
                    final_enc = base64.b64encode(os.urandom(32)).decode("ascii")
                    stored["encryption_key"] = final_enc
                    changed = True

            if "setup_completed" not in stored:
                stored["setup_completed"] = False
                changed = True

            if changed:
                self._write_json_secure(self.secrets_path, stored)

            return final_admin, final_enc, admin_claimed

    def can_claim_admin(self) -> bool:
        with self._lock:
            if not self.secrets_path.exists():
                return False
            stored = self._read_json(self.secrets_path)
            return not bool(stored.get("admin_claimed", True))

    def claim_admin_token(self, new_admin_token: str) -> None:
        cleaned = new_admin_token.strip()
        if len(cleaned) < 32:
            raise ValueError("La clave de administrador debe tener al menos 32 caracteres.")
        with self._lock:
            stored = self._read_json(self.secrets_path)
            if stored.get("admin_claimed", False):
                raise PermissionError("La clave de administrador ya fue configurada.")
            stored["admin_token"] = cleaned
            stored["admin_claimed"] = True
            self._write_json_secure(self.secrets_path, stored)

    def is_setup_completed(self) -> bool:
        with self._lock:
            stored = self._read_json(self.secrets_path)
            return bool(stored.get("setup_completed", False))

    def mark_setup_completed(self) -> None:
        with self._lock:
            stored = self._read_json(self.secrets_path)
            stored["setup_completed"] = True
            stored["admin_claimed"] = True
            self._write_json_secure(self.secrets_path, stored)

    def get_branding_overrides(self) -> dict[str, str]:
        with self._lock:
            raw = self._read_json(self.branding_path)
            out: dict[str, str] = {}
            if isinstance(raw.get("business_name"), str) and raw["business_name"].strip():
                out["business_name"] = raw["business_name"].strip()[:80]
            if isinstance(raw.get("brand_color"), str) and HEX_COLOR_RE.match(raw["brand_color"].strip()):
                out["brand_color"] = raw["brand_color"].strip()
            if isinstance(raw.get("hours_schedule"), str) and raw["hours_schedule"].strip():
                out["hours_schedule"] = raw["hours_schedule"].strip()[:120]
            return out

    def save_branding_overrides(
        self,
        business_name: str | None = None,
        brand_color: str | None = None,
        hours_schedule: str | None = None,
    ) -> dict[str, str]:
        with self._lock:
            current = self.get_branding_overrides()
            if business_name and business_name.strip():
                current["business_name"] = business_name.strip()[:80]
            if brand_color and HEX_COLOR_RE.match(brand_color.strip()):
                current["brand_color"] = brand_color.strip()
            if hours_schedule and hours_schedule.strip():
                current["hours_schedule"] = hours_schedule.strip()[:120]
            self._write_json_secure(self.branding_path, current)
            return current
