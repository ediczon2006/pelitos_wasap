"""Multi-account WhatsApp credential vault, short-TTL memory cache, and legacy env bootstrapper."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from app.config import Settings
from app.crypto import CryptoError, EncryptedEnvelope, EncryptionManager, timing_safe_equal
from app.db.repository import ConversationRepository
from app.logging_config import mask_phone, register_runtime_secret
from app.models.domain import AccountConfig

E164_PHONE_RE = re.compile(r"^\+[1-9]\d{7,14}$")
DIGITS_ONLY_ID_RE = re.compile(r"^\d{5,32}$")
NO_WHITESPACE_RE = re.compile(r"^\S+$")


def validate_account_payload(payload: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """
    Validate POST /admin/config fields strictly without ever echoing secret values in error messages.
    Returns (cleaned_fields, errors_by_field).
    """
    errors: dict[str, str] = {}
    cleaned: dict[str, str] = {}

    phone = str(payload.get("phone") or "").strip()
    if not E164_PHONE_RE.match(phone):
        errors["phone"] = "Debe estar en formato E.164 válido (ej. +51927301122)."
    else:
        cleaned["phone"] = phone

    phone_number_id = str(payload.get("phone_number_id") or "").strip()
    if not DIGITS_ONLY_ID_RE.match(phone_number_id):
        errors["phone_number_id"] = "Debe contener únicamente dígitos numéricos (5 a 32 dígitos)."
    else:
        cleaned["phone_number_id"] = phone_number_id

    waba_id = str(payload.get("waba_id") or "").strip()
    if not DIGITS_ONLY_ID_RE.match(waba_id):
        errors["waba_id"] = "Debe contener únicamente dígitos numéricos (5 a 32 dígitos)."
    else:
        cleaned["waba_id"] = waba_id

    access_token = str(payload.get("access_token") or "").strip()
    if not access_token:
        errors["access_token"] = "El access_token es obligatorio."
    elif len(access_token) > 1024 or not NO_WHITESPACE_RE.match(access_token):
        errors["access_token"] = "Longitud o formato inválido (máximo 1024 caracteres, sin espacios)."
    else:
        cleaned["access_token"] = access_token

    app_secret = str(payload.get("app_secret") or "").strip()
    if not app_secret:
        errors["app_secret"] = "El app_secret es obligatorio."
    elif len(app_secret) < 8 or len(app_secret) > 256 or not NO_WHITESPACE_RE.match(app_secret):
        errors["app_secret"] = "Debe tener entre 8 y 256 caracteres sin espacios."
    else:
        cleaned["app_secret"] = app_secret

    verify_token = str(payload.get("verify_token") or "").strip()
    if len(verify_token) < 16 or len(verify_token) > 256:
        errors["verify_token"] = "Debe tener entre 16 y 256 caracteres."
    else:
        cleaned["verify_token"] = verify_token

    return cleaned, errors


class AccountService:
    """
    Encrypts/decrypts account credentials with AES-256-GCM, caches active accounts
    in memory with a short TTL, and invalidates immediately on config mutations.
    """

    def __init__(
        self,
        settings: Settings,
        repository: ConversationRepository,
        encryption: EncryptionManager,
        clock: Callable[[], float] = time.monotonic,
        logger: logging.Logger | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.encryption = encryption
        self.clock = clock
        self.ttl_seconds = max(1.0, settings.account_cache_ttl_seconds)
        self.logger = logger or logging.getLogger("whatsapp_bot")
        self._lock = threading.RLock()
        self._by_phone_id_cache: dict[str, tuple[float, AccountConfig | None]] = {}
        self._active_all_cache: tuple[float, list[AccountConfig]] | None = None

    def invalidate_cache(self) -> None:
        with self._lock:
            self._by_phone_id_cache.clear()
            self._active_all_cache = None

    def upsert_account(
        self,
        phone: str,
        phone_number_id: str,
        waba_id: str,
        access_token: str,
        app_secret: str,
        verify_token: str,
    ) -> dict[str, Any]:
        """Encrypt secrets with a fresh 12-byte IV + 16-byte GCM tag and upsert by `phone_number_id`."""
        register_runtime_secret(access_token)
        register_runtime_secret(app_secret)
        register_runtime_secret(verify_token)

        envelope = self.encryption.encrypt_json(
            {
                "access_token": access_token,
                "app_secret": app_secret,
                "verify_token": verify_token,
            },
            aad=phone_number_id,
        )
        phone_masked = mask_phone(phone)
        saved_row = self.repository.upsert_account_row(
            phone=phone,
            phone_masked=phone_masked,
            phone_number_id=phone_number_id,
            waba_id=waba_id,
            secrets_iv=envelope.iv_b64,
            secrets_ciphertext=envelope.ciphertext_b64,
            secrets_auth_tag=envelope.auth_tag_b64,
            key_version=envelope.key_version,
        )
        self.invalidate_cache()
        self.logger.info(
            "Cuenta de WhatsApp guardada/actualizada de forma cifrada.",
            extra={
                "event": "account_upserted",
                "context": {
                    "phone_number_id": phone_number_id,
                    "phone_masked": phone_masked,
                    "status": saved_row["status"],
                },
            },
        )
        return {
            "ok": True,
            "phone_number_id": str(saved_row["phone_number_id"]),
            "phone_masked": str(saved_row["phone_masked"]),
            "status": str(saved_row["status"]),
        }

    def _decrypt_row(self, row: dict[str, Any]) -> AccountConfig | None:
        if row.get("status") != "active":
            return None
        iv_b64 = row.get("secrets_iv")
        ct_b64 = row.get("secrets_ciphertext")
        tag_b64 = row.get("secrets_auth_tag")
        if not iv_b64 or not ct_b64 or not tag_b64:
            return None

        phone_number_id = str(row["phone_number_id"])
        envelope = EncryptedEnvelope(
            iv_b64=str(iv_b64),
            ciphertext_b64=str(ct_b64),
            auth_tag_b64=str(tag_b64),
            key_version=int(row.get("key_version") or 1),
        )
        secrets = self.encryption.decrypt_json(envelope, aad=phone_number_id)
        access_token = str(secrets["access_token"])
        app_secret = str(secrets["app_secret"])
        verify_token = str(secrets["verify_token"])

        register_runtime_secret(access_token)
        register_runtime_secret(app_secret)
        register_runtime_secret(verify_token)

        return AccountConfig(
            id=int(row["id"]),
            phone=str(row["phone"]),
            phone_masked=str(row["phone_masked"]),
            phone_number_id=phone_number_id,
            waba_id=str(row["waba_id"]),
            status=str(row["status"]),
            access_token=access_token,
            app_secret=app_secret,
            verify_token=verify_token,
            key_version=int(row.get("key_version") or 1),
        )

    def get_active_account(self, phone_number_id: str) -> AccountConfig | None:
        """Retrieve and decrypt an active account by `phone_number_id` using short-TTL cache."""
        if not phone_number_id:
            return None
        now = self.clock()
        with self._lock:
            cached = self._by_phone_id_cache.get(phone_number_id)
            if cached is not None and cached[0] > now:
                return cached[1]

        row = self.repository.get_account_row_by_phone_id(phone_number_id)
        account: AccountConfig | None = None
        if row is not None:
            try:
                account = self._decrypt_row(row)
            except CryptoError:
                self.logger.error(
                    "Fallo al descifrar secretos de cuenta.",
                    extra={"event": "account_decrypt_error", "context": {"phone_number_id": phone_number_id}},
                )
                account = None

        with self._lock:
            self._by_phone_id_cache[phone_number_id] = (self.clock() + self.ttl_seconds, account)
        return account

    def list_active_accounts_decrypted(self) -> list[AccountConfig]:
        now = self.clock()
        with self._lock:
            if self._active_all_cache is not None and self._active_all_cache[0] > now:
                return list(self._active_all_cache[1])

        rows = self.repository.list_active_account_rows()
        accounts: list[AccountConfig] = []
        for row in rows:
            try:
                acc = self._decrypt_row(row)
                if acc is not None:
                    accounts.append(acc)
            except CryptoError:
                self.logger.error(
                    "Fallo al descifrar cuenta activa listada.",
                    extra={
                        "event": "account_decrypt_error",
                        "context": {"phone_number_id": row.get("phone_number_id")},
                    },
                )

        with self._lock:
            self._active_all_cache = (self.clock() + self.ttl_seconds, accounts)
        return list(accounts)

    def verify_webhook_token_any_account(
        self, mode: str | None, verify_token: str | None, challenge: str | None
    ) -> tuple[bool, str]:
        """Constant-time comparison of `hub.verify_token` against all active accounts without early exit."""
        if mode != "subscribe" or not verify_token or challenge is None:
            return False, "Forbidden"

        active_accounts = self.list_active_accounts_decrypted()
        if not active_accounts:
            return False, "Forbidden"

        matched = False
        for acc in active_accounts:
            is_eq = timing_safe_equal(verify_token, acc.verify_token)
            matched = matched or is_eq

        return (True, challenge) if matched else (False, "Forbidden")

    def list_accounts_public(self) -> list[dict[str, Any]]:
        return self.repository.list_accounts_public_rows()

    def deactivate_account(self, phone_number_id: str) -> dict[str, Any] | None:
        updated = self.repository.deactivate_account_row(phone_number_id)
        self.invalidate_cache()
        if updated:
            self.logger.info(
                "Cuenta desactivada y secretos borrados.",
                extra={"event": "account_deactivated", "context": {"phone_number_id": phone_number_id}},
            )
        return updated

    def bootstrap_legacy_env_if_needed(self) -> bool:
        """
        Import legacy single-account environment variables (`WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`,
        `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`) on first startup if `accounts` is empty.
        """
        if self.repository.count_accounts() > 0:
            return False

        if not (
            self.settings.whatsapp_phone_number_id
            and self.settings.whatsapp_token
            and self.settings.whatsapp_app_secret
            and self.settings.whatsapp_verify_token
        ):
            return False

        raw_phone = self.settings.whatsapp_phone or "+51900000000"
        if not raw_phone.startswith("+"):
            raw_phone = f"+{re.sub(r'\\D', '', raw_phone)}"
        waba_id = self.settings.whatsapp_waba_id or "100000000000"

        res = self.upsert_account(
            phone=raw_phone,
            phone_number_id=self.settings.whatsapp_phone_number_id,
            waba_id=waba_id,
            access_token=self.settings.whatsapp_token,
            app_secret=self.settings.whatsapp_app_secret,
            verify_token=self.settings.whatsapp_verify_token,
        )
        acct_row = self.repository.get_account_row_by_phone_id(res["phone_number_id"])
        if acct_row:
            self.repository.backfill_null_account_ids(int(acct_row["id"]))
        self.invalidate_cache()
        self.logger.info(
            "Cuenta inicial importada automáticamente desde variables de entorno heredadas.",
            extra={
                "event": "legacy_account_bootstrapped",
                "context": {"phone_number_id": res["phone_number_id"]},
            },
        )
        return True
