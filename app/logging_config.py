"""Global structured JSON logger with deep secret/PII redaction and sanitized recent-issue ring buffer."""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
from collections import deque
from datetime import UTC, datetime
from typing import Any

BEARER_RE = re.compile(r"(Bearer\s+)[^\s\"',;]+", re.IGNORECASE)
AUTH_HEADER_RE = re.compile(r"(Authorization\s*[:=]\s*)[^\r\n\"',}]+", re.IGNORECASE)
JSON_SECRET_KV_RE = re.compile(
    r'("(?:access_token|app_secret|verify_token|whatsapp_token|admin_token|encryption_key|openai_api_key|authorization)"\s*:\s*)"[^"]*"',
    re.IGNORECASE,
)
QUERY_SECRET_KV_RE = re.compile(
    r"((?:hub\.verify_token|verify_token|access_token|app_secret|admin_token)=)[^&\s\"']+",
    re.IGNORECASE,
)
OPENAI_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9\-_]{12,}\b")
META_TOKEN_RE = re.compile(r"\bEAA[A-Za-z0-9]{12,}\b")
DB_URL_CREDS_RE = re.compile(r"(postgres(?:ql)?://[^:\s]+:)([^@\s]+)(@)", re.IGNORECASE)
PHONE_DIGITS_RE = re.compile(r"(\+?\d{2,3})\d{3,6}(\d{3,4})\b")
CARD_DIGITS_RE = re.compile(r"\b(?:\d[ -]*?){13,19}\b")

SENSITIVE_KEYS = {
    "authorization",
    "token",
    "access_token",
    "app_secret",
    "verify_token",
    "whatsapp_token",
    "whatsapp_app_secret",
    "whatsapp_verify_token",
    "openai_api_key",
    "admin_api_key",
    "admin_token",
    "encryption_key",
    "old_encryption_key",
    "new_encryption_key",
    "secrets_ciphertext",
    "secrets_iv",
    "secrets_auth_tag",
    "password",
    "secret",
    "raw_body",
    "body_text",
    "text",
}


def mask_phone(phone: str | None) -> str:
    """Mask E.164 or local phone numbers (e.g. +51927301122 -> +519****1122)."""
    if not phone:
        return "unknown"
    has_plus = phone.strip().startswith("+")
    digits = re.sub(r"\D", "", phone)
    if len(digits) <= 4:
        return "****"
    prefix = "+" if has_plus else ""
    if len(digits) <= 7:
        return f"{prefix}{digits[:2]}***{digits[-2:]}"
    return f"{prefix}{digits[:3]}****{digits[-4:]}"


def redact_string(value: str, extra_secrets: list[str] | None = None) -> str:
    """Scrub Authorization headers, JSON/query secret fields, tokens, DB passwords, and full phones."""
    result = JSON_SECRET_KV_RE.sub(r'\1"[REDACTED]"', value)
    result = QUERY_SECRET_KV_RE.sub(r"\1[REDACTED]", result)
    result = BEARER_RE.sub(r"\1[REDACTED]", result)
    result = AUTH_HEADER_RE.sub(r"\1[REDACTED]", result)
    result = OPENAI_KEY_RE.sub("[REDACTED_OPENAI_KEY]", result)
    result = META_TOKEN_RE.sub("[REDACTED_META_TOKEN]", result)
    result = DB_URL_CREDS_RE.sub(r"\1[REDACTED]\3", result)
    result = CARD_DIGITS_RE.sub("[REDACTED_NUMBER]", result)
    result = PHONE_DIGITS_RE.sub(r"\1****\2", result)
    for secret in extra_secrets or []:
        if secret and secret in result:
            result = result.replace(secret, "[REDACTED]")
    return result


def sanitize_data(data: Any, extra_secrets: list[str] | None = None) -> Any:
    """Recursively sanitize dictionaries, headers, and lists before log output."""
    if isinstance(data, dict):
        cleaned: dict[str, Any] = {}
        for k, v in data.items():
            key_lower = str(k).lower().strip()
            if key_lower in SENSITIVE_KEYS:
                cleaned[k] = "[REDACTED]"
            elif key_lower in {"phone", "wa_id", "to", "from", "recipient_id"} and isinstance(v, str):
                cleaned[k] = mask_phone(v)
            else:
                cleaned[k] = sanitize_data(v, extra_secrets)
        return cleaned
    if isinstance(data, (list, tuple)):
        return [sanitize_data(item, extra_secrets) for item in data]
    if isinstance(data, str):
        return redact_string(data, extra_secrets)
    return data


class SecretRedactorRegistry:
    """Thread-safe registry for runtime secrets and sanitized recent error events."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._secrets: list[str] = []
        self._recent_issues: deque[dict[str, str]] = deque(maxlen=25)

    def add_secret(self, secret: str) -> None:
        if not secret or len(secret) < 6:
            return
        with self._lock:
            if secret not in self._secrets:
                self._secrets.append(secret)

    def get_secrets(self) -> list[str]:
        with self._lock:
            return list(self._secrets)

    def record_issue(self, level: str, event: str, message: str) -> None:
        with self._lock:
            secrets = list(self._secrets)
            self._recent_issues.appendleft(
                {
                    "timestamp": datetime.now(UTC).isoformat(),
                    "level": level,
                    "event": event,
                    "message": redact_string(message, secrets),
                }
            )

    def get_recent_issues(self) -> list[dict[str, str]]:
        with self._lock:
            return list(self._recent_issues)


REGISTRY = SecretRedactorRegistry()


class GlobalSecretRedactorFilter(logging.Filter):
    """Ensures any record args/messages across loggers have secrets scrubbed before output."""

    def __init__(self, extra_secrets: list[str] | None = None) -> None:
        super().__init__()
        self._local_secrets: list[str] = []
        for s in extra_secrets or []:
            self.add_secret(s)

    @property
    def extra_secrets(self) -> list[str]:
        merged = list(REGISTRY.get_secrets())
        for s in self._local_secrets:
            if s not in merged:
                merged.append(s)
        return merged

    def add_secret(self, secret: str) -> None:
        if secret and len(secret) >= 6:
            if secret not in self._local_secrets:
                self._local_secrets.append(secret)
            REGISTRY.add_secret(secret)

    def filter(self, record: logging.LogRecord) -> bool:
        secrets = self.extra_secrets
        if isinstance(record.msg, str):
            record.msg = redact_string(record.msg, secrets)
        if record.args:
            record.args = sanitize_data(record.args, secrets)
        if hasattr(record, "context") and isinstance(record.context, dict):
            record.context = sanitize_data(record.context, secrets)

        if record.levelno >= logging.WARNING:
            ev = str(getattr(record, "event", "warning"))
            REGISTRY.record_issue(record.levelname, ev, record.getMessage())
        return True


class StructuredJsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON with automatic secret & PII masking."""

    def __init__(
        self,
        redactor: GlobalSecretRedactorFilter | None = None,
        extra_secrets: list[str] | None = None,
    ) -> None:
        super().__init__()
        self.redactor = redactor
        self.extra_secrets = list(extra_secrets or [])

    def _secrets(self) -> list[str]:
        if self.redactor is not None:
            return self.redactor.extra_secrets
        merged = list(REGISTRY.get_secrets())
        for s in self.extra_secrets:
            if s not in merged:
                merged.append(s)
        return merged

    def format(self, record: logging.LogRecord) -> str:
        secrets = self._secrets()
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_string(record.getMessage(), secrets),
        }
        event = getattr(record, "event", None)
        if event:
            payload["event"] = event

        context = getattr(record, "context", None)
        if isinstance(context, dict):
            payload["context"] = sanitize_data(context, secrets)

        if record.exc_info:
            exc_text = self.formatException(record.exc_info)
            payload["exception"] = redact_string(exc_text, secrets)

        return json.dumps(payload, ensure_ascii=False)


def register_runtime_secret(secret: str) -> None:
    """Register newly added runtime account tokens/secrets so logs scrub them everywhere."""
    REGISTRY.add_secret(secret)


def get_recent_sanitized_issues() -> list[dict[str, str]]:
    """Return recent sanitized WARNING/ERROR events for the `/panel` Inicio health tab."""
    return REGISTRY.get_recent_issues()


def configure_logging(level: str = "INFO", extra_secrets: list[str] | None = None) -> logging.Logger:
    """Configure application-wide structured JSON logging with global redaction."""
    redactor = GlobalSecretRedactorFilter(extra_secrets=extra_secrets)

    logger = logging.getLogger("whatsapp_bot")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.handlers.clear()
    logger.filters.clear()
    logger.propagate = False

    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(redactor)
    handler.setFormatter(StructuredJsonFormatter(redactor=redactor))
    logger.addHandler(handler)
    return logger
