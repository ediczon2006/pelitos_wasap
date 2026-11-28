"""Domain entities, multi-account configuration models, enums, and value objects."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class IntentCategory(StrEnum):
    SALUDO = "saludo"
    INFORMACION = "información"
    PRECIOS = "precios"
    COTIZACION = "cotización"
    SOPORTE = "soporte"
    PEDIDO = "pedido"
    HORARIOS = "horarios"
    UBICACION = "ubicación"
    RECLAMO = "reclamo"
    HABLAR_CON_HUMANO = "hablar con humano"
    OTRO = "otro"

    @classmethod
    def values(cls) -> list[str]:
        return [item.value for item in cls]

    @classmethod
    def from_raw(cls, raw: str | None) -> IntentCategory:
        if not raw:
            return cls.OTRO
        normalized = raw.strip().lower()
        aliases = {
            "informacion": cls.INFORMACION,
            "cotizacion": cls.COTIZACION,
            "ubicacion": cls.UBICACION,
            "humano": cls.HABLAR_CON_HUMANO,
            "agente": cls.HABLAR_CON_HUMANO,
        }
        if normalized in aliases:
            return aliases[normalized]
        for member in cls:
            if member.value == normalized:
                return member
        return cls.OTRO


@dataclass(frozen=True)
class AccountConfig:
    """Decrypted runtime representation of an active WhatsApp Business number."""

    id: int
    phone: str
    phone_masked: str
    phone_number_id: str
    waba_id: str
    status: str
    access_token: str = field(repr=False)
    app_secret: str = field(repr=False)
    verify_token: str = field(repr=False)
    key_version: int = 1


@dataclass(frozen=True)
class InboundMessage:
    wa_message_id: str
    wa_id: str
    phone_number_id: str
    profile_name: str | None
    message_type: str
    text: str
    timestamp: str | None = None
    media_metadata: dict[str, Any] = field(default_factory=dict)
    interactive_id: str | None = None


@dataclass(frozen=True)
class StatusUpdate:
    wa_message_id: str
    status: str
    phone_number_id: str = ""
    recipient_id: str | None = None
    timestamp: str | None = None


@dataclass
class ExtractedLeadData:
    customer_name: str | None = None
    need: str | None = None
    contact_preference: str | None = None
    quote_request: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "customer_name": self.customer_name,
            "need": self.need,
            "contact_preference": self.contact_preference,
            "quote_request": self.quote_request,
        }

    def non_empty_dict(self) -> dict[str, str]:
        return {k: v.strip() for k, v in self.to_dict().items() if isinstance(v, str) and v.strip()}


@dataclass
class AIDecision:
    intent: IntentCategory
    confidence: float
    reply_text: str
    is_ambiguous: bool = False
    follow_up_questions_count: int = 0
    requires_escalation: bool = False
    escalation_reason: str | None = None
    escalation_priority: str = "normal"
    extracted_data: ExtractedLeadData = field(default_factory=ExtractedLeadData)
    suggested_buttons: list[str] = field(default_factory=list)
