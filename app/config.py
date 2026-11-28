"""Typed portable configuration loader with first-boot secret vault and branding support."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from app.bootstrap_secrets import HEX_COLOR_RE, RuntimeVault
from app.crypto import CryptoError, decode_aes256_key

BASE_DIR = Path(__file__).resolve().parent.parent
MIN_ADMIN_TOKEN_LENGTH = 32
DEFAULT_BRAND_COLOR = "#6A2C91"


class ConfigurationError(RuntimeError):
    """Raised on startup when mandatory security variables are missing or invalid."""


def _resolve_portable_path(raw_value: str) -> Path:
    normalized = raw_value.strip().replace("\\", "/")
    candidate = Path(normalized)
    if candidate.is_absolute():
        return candidate
    return (BASE_DIR / candidate).resolve()


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _sanitize_brand_color(raw: str | None) -> str:
    if raw and HEX_COLOR_RE.match(raw.strip()):
        return raw.strip()
    return DEFAULT_BRAND_COLOR


def extract_origin(url: str) -> str:
    """Return strict scheme://netloc origin without trailing slash; reject wildcards."""
    if not url or "*" in url:
        raise ConfigurationError("PUBLIC_BASE_URL inválida: no puede estar vacía ni usar comodines '*'.")
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ConfigurationError(
            "PUBLIC_BASE_URL debe incluir esquema y dominio (ej. https://bot.tudominio.pe)."
        )
    return f"{parsed.scheme}://{parsed.netloc}"


def load_dotenv_file(dotenv_path: Path | None = None) -> None:
    """Load key=value pairs from .env without overriding existing environment variables."""
    target = dotenv_path or (BASE_DIR / ".env")
    if not target.exists():
        return

    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class Settings:
    admin_token: str = field(repr=False)
    encryption_key: str = field(repr=False)
    encryption_key_version: int
    public_base_url: str
    trust_proxy: bool
    app_env: str
    whatsapp_api_version: str
    database_url: str = field(repr=False)
    catalogs_dir: Path
    openai_api_key: str = field(repr=False)
    openai_base_url: str
    openai_model: str
    openai_timeout_seconds: float
    confidence_threshold: float
    business_timezone: str
    business_hours_schedule: str
    confirmation_template_name: str
    followup_template_name: str
    template_language_code: str
    knowledge_base_path: Path
    system_prompt_path: Path
    log_level: str
    max_http_retries: int
    retry_base_delay_seconds: float
    business_name: str = "Pelitos Veterinaria"
    brand_color: str = DEFAULT_BRAND_COLOR
    port: int = 8000
    data_dir: Path = BASE_DIR / "data"
    admin_claimed_at_boot: bool = True
    account_cache_ttl_seconds: float = 60.0
    whatsapp_phone: str = ""
    whatsapp_token: str = field(default="", repr=False)
    whatsapp_phone_number_id: str = ""
    whatsapp_waba_id: str = ""
    whatsapp_verify_token: str = field(default="", repr=False)
    whatsapp_app_secret: str = field(default="", repr=False)

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def allowed_origin(self) -> str:
        return extract_origin(self.public_base_url)

    @property
    def admin_api_key(self) -> str:
        return self.admin_token

    @property
    def webhook_base_url(self) -> str:
        return self.public_base_url

    def graph_messages_url_for(self, phone_number_id: str) -> str:
        return f"https://graph.facebook.com/{self.whatsapp_api_version}/{phone_number_id}/messages"

    def graph_media_upload_url_for(self, phone_number_id: str) -> str:
        return f"https://graph.facebook.com/{self.whatsapp_api_version}/{phone_number_id}/media"

    def graph_phone_info_url_for(self, phone_number_id: str) -> str:
        return f"https://graph.facebook.com/{self.whatsapp_api_version}/{phone_number_id}"

    def graph_media_item_url(self, media_id: str) -> str:
        return f"https://graph.facebook.com/{self.whatsapp_api_version}/{media_id}"

    @property
    def graph_messages_url(self) -> str:
        return self.graph_messages_url_for(self.whatsapp_phone_number_id)

    @property
    def graph_media_upload_url(self) -> str:
        return self.graph_media_upload_url_for(self.whatsapp_phone_number_id)

    def validate_startup_requirements(self) -> None:
        """Fail fast with clear actionable errors if mandatory security variables are weak or invalid."""
        if not self.admin_token or len(self.admin_token.strip()) < MIN_ADMIN_TOKEN_LENGTH:
            raise ConfigurationError(
                f"ERROR CRÍTICO DE SEGURIDAD: ADMIN_TOKEN falta o tiene menos de {MIN_ADMIN_TOKEN_LENGTH} caracteres. "
                'Genéralo con: python -c "import secrets; print(secrets.token_urlsafe(36))"'
            )
        try:
            decode_aes256_key(self.encryption_key, "ENCRYPTION_KEY")
        except CryptoError as exc:
            raise ConfigurationError(f"ERROR CRÍTICO DE SEGURIDAD: {exc}") from exc

        extract_origin(self.public_base_url)

    def sensitive_values(self) -> list[str]:
        candidates = [
            self.admin_token,
            self.encryption_key,
            self.whatsapp_token,
            self.whatsapp_app_secret,
            self.whatsapp_verify_token,
            self.openai_api_key,
        ]
        return [val for val in candidates if val and len(val) >= 6]

    @classmethod
    def from_env(cls, dotenv_path: Path | None = None) -> Settings:
        load_dotenv_file(dotenv_path)

        data_dir = _resolve_portable_path(os.getenv("DATA_DIR", "./data"))
        vault = RuntimeVault(data_dir)

        raw_admin = (os.getenv("ADMIN_TOKEN") or os.getenv("ADMIN_API_KEY") or "").strip()
        raw_enc = os.getenv("ENCRYPTION_KEY", "").strip()

        # If explicitly set to a short non-placeholder string, preserve it so validate_startup_requirements() rejects it!
        if (
            raw_admin
            and not raw_admin.startswith("REEMPLAZA_CON_")
            and raw_admin.upper() != "AUTO_GENERATE"
            and len(raw_admin) < MIN_ADMIN_TOKEN_LENGTH
        ):
            resolved_admin = raw_admin
            resolved_enc = raw_enc or "INVALID"
            admin_claimed = True
        else:
            resolved_admin, resolved_enc, admin_claimed = vault.resolve_startup_secrets(
                env_admin_token=raw_admin,
                env_encryption_key=raw_enc,
            )

        branding = vault.get_branding_overrides()
        api_version = (os.getenv("API_VERSION") or os.getenv("WHATSAPP_API_VERSION") or "v21.0").strip()
        port_raw = re.sub(r"\D", "", os.getenv("PORT", "8000")) or "8000"
        port = int(port_raw)
        public_base = (
            (os.getenv("PUBLIC_BASE_URL") or os.getenv("WEBHOOK_BASE_URL") or f"http://localhost:{port}")
            .strip()
            .rstrip("/")
        )
        app_env = (os.getenv("APP_ENV") or os.getenv("NODE_ENV") or "production").strip().lower()

        catalogs_raw = os.getenv("CATALOGS_DIR", "./catalogos")
        kb_raw = os.getenv("KNOWLEDGE_BASE_PATH", "./knowledge/business.md")
        sp_raw = os.getenv("SYSTEM_PROMPT_PATH", "./prompts/system_prompt.md")
        default_sqlite = f"sqlite:///{(data_dir / 'whatsapp_bot.db').as_posix()}"

        business_name = (
            branding.get("business_name")
            or os.getenv("BUSINESS_NAME", "Pelitos Veterinaria").strip()
            or "Pelitos Veterinaria"
        )
        brand_color = branding.get("brand_color") or _sanitize_brand_color(os.getenv("BRAND_COLOR"))
        hours_schedule = branding.get("hours_schedule") or os.getenv(
            "BUSINESS_HOURS_SCHEDULE",
            "mon-sat:08:30-19:30;sun:09:00-14:00",
        )

        return cls(
            admin_token=resolved_admin,
            encryption_key=resolved_enc,
            encryption_key_version=int(os.getenv("ENCRYPTION_KEY_VERSION", "1")),
            public_base_url=public_base,
            trust_proxy=_parse_bool(os.getenv("TRUST_PROXY"), default=False),
            app_env=app_env,
            whatsapp_api_version=api_version,
            database_url=os.getenv("DATABASE_URL", default_sqlite),
            catalogs_dir=_resolve_portable_path(catalogs_raw),
            openai_api_key=os.getenv("OPENAI_API_KEY", ""),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            openai_timeout_seconds=float(os.getenv("OPENAI_TIMEOUT_SECONDS", "15")),
            confidence_threshold=float(os.getenv("CONFIDENCE_THRESHOLD", "0.65")),
            business_timezone=os.getenv("BUSINESS_TIMEZONE", "America/Lima"),
            business_hours_schedule=hours_schedule,
            confirmation_template_name=os.getenv("CONFIRMATION_TEMPLATE_NAME", ""),
            followup_template_name=os.getenv("FOLLOWUP_TEMPLATE_NAME", ""),
            template_language_code=os.getenv("TEMPLATE_LANGUAGE_CODE", "es_PE"),
            knowledge_base_path=_resolve_portable_path(kb_raw),
            system_prompt_path=_resolve_portable_path(sp_raw),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            max_http_retries=int(os.getenv("MAX_HTTP_RETRIES", "3")),
            retry_base_delay_seconds=float(os.getenv("RETRY_BASE_DELAY_SECONDS", "0.5")),
            business_name=business_name,
            brand_color=brand_color,
            port=port,
            data_dir=data_dir,
            admin_claimed_at_boot=admin_claimed,
            account_cache_ttl_seconds=float(os.getenv("ACCOUNT_CACHE_TTL_SECONDS", "60")),
            whatsapp_phone=os.getenv("WHATSAPP_PHONE", "").strip(),
            whatsapp_token=os.getenv("WHATSAPP_TOKEN", "").strip(),
            whatsapp_phone_number_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID", "").strip(),
            whatsapp_waba_id=os.getenv("WHATSAPP_WABA_ID", "").strip(),
            whatsapp_verify_token=os.getenv("WHATSAPP_VERIFY_TOKEN", "").strip(),
            whatsapp_app_secret=os.getenv("WHATSAPP_APP_SECRET", "").strip(),
        )
