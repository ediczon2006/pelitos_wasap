"""LLM classification, entity extraction, and grounded response engine with deterministic guardrails."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any

import jsonschema
import requests

from app.config import Settings
from app.models.domain import AIDecision, ExtractedLeadData, IntentCategory
from app.security import detect_prompt_injection
from app.services.knowledge_base import KnowledgeBaseService
from app.services.retry import ExternalServiceError, post_json_with_backoff

AI_DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["intent", "confidence", "reply_text", "requires_escalation"],
    "properties": {
        "intent": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "is_ambiguous": {"type": "boolean"},
        "reply_text": {"type": "string", "minLength": 1},
        "follow_up_questions_count": {"type": "integer", "minimum": 0},
        "requires_escalation": {"type": "boolean"},
        "escalation_reason": {"type": ["string", "null"]},
        "escalation_priority": {"type": "string"},
        "extracted_data": {
            "type": "object",
            "properties": {
                "customer_name": {"type": ["string", "null"]},
                "need": {"type": ["string", "null"]},
                "contact_preference": {"type": ["string", "null"]},
                "quote_request": {"type": ["string", "null"]},
            },
        },
        "suggested_buttons": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
}

HUMAN_REQUEST_RE = re.compile(
    r"\b(hablar\s+con\s+(?:un\s+)?humano|con\s+(?:un\s+)?asesor|agente|operador|persona\s+real|atenci[oó]n\s+humana)\b",
    re.IGNORECASE,
)
COMPLAINT_RE = re.compile(
    r"\b(reclamo|reclamaci[oó]n|libro\s+de\s+reclamaciones|queja|quejarme|estafa|denuncia|p[eé]simo|mal[ií]simo|indignad[oa]|harto|molest[oa])\b",
    re.IGNORECASE,
)
URGENT_RE = re.compile(
    r"\b(urgente|urgencia|emergencia|inmediato|auxilio|lo\s+antes\s+posible)\b",
    re.IGNORECASE,
)
GREETING_RE = re.compile(
    r"^\s*(hola|buenas|buenos\s+d[ií]as|buenas\s+tardes|buenas\s+noches|qué\s+tal|que\s+tal|ola|menu|men[uú]|inicio)\b[!.,\s]*$",
    re.IGNORECASE,
)


def detect_mandatory_escalation(text: str) -> tuple[bool, IntentCategory | None, str | None, str]:
    """
    Deterministic check for immediate human handoff triggers:
    'hablar con humano', 'agente', 'reclamo', 'urgente', complaints, or clear frustration.
    Returns (should_escalate, forced_intent, reason_code, priority).
    """
    if not text:
        return False, None, None, "normal"

    if COMPLAINT_RE.search(text):
        return True, IntentCategory.RECLAMO, "complaint", "urgent"
    if URGENT_RE.search(text):
        return True, IntentCategory.SOPORTE, "urgent", "urgent"
    if HUMAN_REQUEST_RE.search(text):
        return True, IntentCategory.HABLAR_CON_HUMANO, "user_requested", "high"
    return False, None, None, "normal"


class AIAgentService:
    """Orchestrates LLM structured inference, knowledge-base grounding, and safety fallbacks."""

    def __init__(
        self,
        settings: Settings,
        kb_service: KnowledgeBaseService,
        session: requests.Session | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        logger: logging.Logger | None = None,
    ) -> None:
        self.settings = settings
        self.kb_service = kb_service
        self.session = session or requests.Session()
        self.sleep_fn = sleep_fn
        self.logger = logger or logging.getLogger("whatsapp_bot")
        self._prompt_mtime: float = -1.0
        self._cached_system_prompt: str = ""

    def _load_system_prompt(self) -> str:
        path = self.settings.system_prompt_path
        if not path.exists():
            return "Eres un asistente comercial en español peruano. Responde solo en JSON."
        stat = path.stat()
        if stat.st_mtime != self._prompt_mtime:
            self._cached_system_prompt = path.read_text(encoding="utf-8").strip()
            self._prompt_mtime = stat.st_mtime
        return self._cached_system_prompt

    def analyze_and_respond(
        self,
        user_text: str,
        message_type: str,
        media_metadata: dict[str, Any],
        conversation_history: list[dict[str, Any]],
        collected_fields: dict[str, Any],
        is_within_hours: bool,
    ) -> AIDecision:
        """Classify intent, extract lead fields, and draft a safe Peruvian-Spanish response."""
        # 1. Prompt-injection shield (cannot be bypassed by user input)
        if detect_prompt_injection(user_text):
            self.logger.warning(
                "Intento de ingeniería de prompts bloqueado.",
                extra={"event": "prompt_injection_blocked"},
            )
            return AIDecision(
                intent=IntentCategory.OTRO,
                confidence=1.0,
                reply_text=(
                    "Solo puedo ayudarte con consultas sobre nuestros productos, servicios o cotizaciones. "
                    "¿En qué te puedo ayudar hoy o prefieres que te comunique con un asesor?"
                ),
                follow_up_questions_count=1,
                requires_escalation=False,
                suggested_buttons=["Ver servicios", "Cotizar", "Hablar con asesor"],
            )

        # 2. Deterministic immediate escalation rules (Rule #7)
        must_esc, esc_intent, esc_reason, esc_priority = detect_mandatory_escalation(user_text)
        if must_esc and esc_intent:
            hours_note = (
                " Ten en cuenta que en este momento estamos fuera de nuestro horario habitual, "
                "por lo que te responderán apenas iniciemos labores."
                if not is_within_hours
                else ""
            )
            if esc_intent == IntentCategory.RECLAMO:
                reply = (
                    "Lamento el inconveniente que nos comentas. He derivado tu caso con prioridad "
                    f"a un asesor humano para que te contacte directamente y te brinde solución.{hours_note}"
                )
            elif esc_reason == "urgent":
                reply = (
                    "Entiendo que es urgente. Estoy derivando tu mensaje ahora mismo a un asesor "
                    f"para que se comunique contigo a la brevedad.{hours_note}"
                )
            else:
                reply = (
                    "¡Claro que sí! En este momento derivo tu conversación a un asesor humano "
                    f"para que te atienda personalmente.{hours_note}"
                )
            return AIDecision(
                intent=esc_intent,
                confidence=0.99,
                reply_text=reply,
                requires_escalation=True,
                escalation_reason=esc_reason,
                escalation_priority=esc_priority,
            )

        # 3. Call LLM if API key is configured; otherwise deterministic local engine
        if self.settings.openai_api_key:
            try:
                decision = self._call_llm(
                    user_text=user_text,
                    message_type=message_type,
                    media_metadata=media_metadata,
                    conversation_history=conversation_history,
                    collected_fields=collected_fields,
                    is_within_hours=is_within_hours,
                )
                return self._apply_post_llm_guardrails(decision, is_within_hours)
            except (ExternalServiceError, json.JSONDecodeError, jsonschema.ValidationError, KeyError) as exc:
                self.logger.error(
                    "Fallo al consultar o validar respuesta del proveedor LLM; activando fallback seguro.",
                    extra={
                        "event": "llm_fallback_activated",
                        "context": {"error_type": type(exc).__name__},
                    },
                )

        fallback_decision = self._rule_based_fallback(
            user_text=user_text,
            message_type=message_type,
            media_metadata=media_metadata,
            collected_fields=collected_fields,
            is_within_hours=is_within_hours,
        )
        return self._apply_post_llm_guardrails(fallback_decision, is_within_hours)

    def _call_llm(
        self,
        user_text: str,
        message_type: str,
        media_metadata: dict[str, Any],
        conversation_history: list[dict[str, Any]],
        collected_fields: dict[str, Any],
        is_within_hours: bool,
    ) -> AIDecision:
        system_prompt = self._load_system_prompt()
        kb_markdown = self.kb_service.get_clean_markdown()
        empty_sections = self.kb_service.get_empty_sections()

        operational_context = {
            "is_within_business_hours": is_within_hours,
            "incoming_message_type": message_type,
            "media_metadata": media_metadata,
            "already_collected_customer_data": collected_fields,
            "empty_unconfigured_kb_sections": empty_sections,
        }

        system_block = (
            f"{system_prompt}\n\n"
            f"<BASE_DE_CONOCIMIENTO>\n{kb_markdown or '(Base de conocimiento aún sin datos completados)'}\n</BASE_DE_CONOCIMIENTO>\n\n"
            f"<CONTEXTO_OPERATIVO>\n{json.dumps(operational_context, ensure_ascii=False)}\n</CONTEXTO_OPERATIVO>"
        )

        messages_payload: list[dict[str, str]] = [{"role": "system", "content": system_block}]
        for item in conversation_history[-8:]:
            role = "assistant" if item.get("direction") == "outbound" else "user"
            body = str(item.get("body") or "")[:600]
            if body:
                messages_payload.append({"role": role, "content": body})

        delimited_user = (
            f'<MENSAJE_DEL_CLIENTE tipo="{message_type}">\n{user_text[:1500]}\n</MENSAJE_DEL_CLIENTE>'
        )
        messages_payload.append({"role": "user", "content": delimited_user})

        url = f"{self.settings.openai_base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.openai_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.settings.openai_model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": messages_payload,
        }

        raw_response = post_json_with_backoff(
            url=url,
            headers=headers,
            payload=payload,
            timeout_seconds=self.settings.openai_timeout_seconds,
            max_retries=self.settings.max_http_retries,
            base_delay_seconds=self.settings.retry_base_delay_seconds,
            session=self.session,
            sleep_fn=self.sleep_fn,
            logger=self.logger,
            service_name="llm_provider",
        )

        content = raw_response["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        jsonschema.validate(instance=parsed, schema=AI_DECISION_SCHEMA)

        ext = parsed.get("extracted_data") or {}
        extracted = ExtractedLeadData(
            customer_name=ext.get("customer_name"),
            need=ext.get("need"),
            contact_preference=ext.get("contact_preference"),
            quote_request=ext.get("quote_request"),
        )

        return AIDecision(
            intent=IntentCategory.from_raw(parsed.get("intent")),
            confidence=float(parsed.get("confidence", 0.5)),
            is_ambiguous=bool(parsed.get("is_ambiguous", False)),
            reply_text=str(parsed.get("reply_text", "")).strip(),
            follow_up_questions_count=int(parsed.get("follow_up_questions_count", 0)),
            requires_escalation=bool(parsed.get("requires_escalation", False)),
            escalation_reason=parsed.get("escalation_reason"),
            escalation_priority=str(parsed.get("escalation_priority") or "normal"),
            extracted_data=extracted,
            suggested_buttons=[str(b) for b in (parsed.get("suggested_buttons") or [])[:3]],
        )

    def _apply_post_llm_guardrails(self, decision: AIDecision, is_within_hours: bool) -> AIDecision:
        """Enforce confidence threshold and escalation consistency."""
        if decision.intent in {IntentCategory.RECLAMO, IntentCategory.HABLAR_CON_HUMANO}:
            decision.requires_escalation = True
            decision.escalation_reason = decision.escalation_reason or "intent_escalation"
            if decision.intent == IntentCategory.RECLAMO:
                decision.escalation_priority = "urgent"

        if decision.confidence < self.settings.confidence_threshold and not decision.requires_escalation:
            hours_suffix = (
                " En este momento estamos fuera de horario, pero puedes dejarnos tu consulta y te responderemos al abrir."
                if not is_within_hours
                else ""
            )
            decision.reply_text = (
                "No quiero darte un dato impreciso sobre esa consulta. "
                f"¿Deseas que te comunique con un asesor humano para ayudarte mejor?{hours_suffix}"
            )
            decision.suggested_buttons = ["Hablar con asesor", "Cotizar", "Ver opciones"]
            decision.escalation_reason = "low_confidence"

        return decision

    def _rule_based_fallback(
        self,
        user_text: str,
        message_type: str,
        media_metadata: dict[str, Any],
        collected_fields: dict[str, Any],
        is_within_hours: bool,
    ) -> AIDecision:
        """Deterministic classifier & grounded responder when running offline or during LLM outage."""
        text_lower = (user_text or "").strip().lower()
        business_name = self.kb_service.get_business_name()
        sections = self.kb_service.get_sections()
        extracted = self._heuristic_extract_lead(user_text)

        hours_prefix = (
            "Te comentamos que en este momento nos encontramos fuera de nuestro horario de atención, "
            "pero puedes dejarnos tus datos y solicitud para responderte a primera hora.\n\n"
            if not is_within_hours
            else ""
        )

        # Non-text media acknowledgements (audio, image, document, location)
        if message_type in {"audio", "image", "document", "location"}:
            media_labels = {
                "audio": "tu mensaje de audio",
                "image": "la imagen que nos enviaste",
                "document": f"el documento ({media_metadata.get('filename') or 'adjunto'})",
                "location": "tu ubicación compartida",
            }
            label = media_labels[message_type]
            caption_hint = f" sobre «{user_text}»" if user_text and not user_text.startswith("[") else ""
            missing_prompt = (
                "¿Podrías indicarme brevemente por escrito qué producto o servicio necesitas y tu nombre?"
                if not collected_fields.get("customer_name")
                else "¿Me confirmas qué producto, cantidad o detalle puntual deseas consultar sobre lo enviado?"
            )
            return AIDecision(
                intent=IntentCategory.UBICACION if message_type == "location" else IntentCategory.COTIZACION,
                confidence=0.88,
                reply_text=f"{hours_prefix}¡Gracias! Hemos recibido {label}{caption_hint}. {missing_prompt}",
                follow_up_questions_count=1,
                extracted_data=extracted,
                suggested_buttons=["Cotizar", "Hablar con asesor"],
            )

        # Greeting
        if GREETING_RE.match(text_lower):
            return AIDecision(
                intent=IntentCategory.SALUDO,
                confidence=0.98,
                reply_text=(
                    f"{hours_prefix}¡Hola! Bienvenido a {business_name}. Con gusto te ayudamos a cuidar de tu mascota.\n\n"
                    "Puedes consultar sobre:\n"
                    "• Catálogos (Servicios Médicos, Petshop, Estética y QR)\n"
                    "• Precios, citas y cotizaciones\n"
                    "• Horarios y ubicación\n\n"
                    "¿Qué necesitas en este momento?"
                ),
                follow_up_questions_count=1,
                extracted_data=extracted,
                suggested_buttons=["Ver catálogos", "Cotizar", "Hablar con asesor"],
            )

        # Ambiguous ultra-short message (e.g., "?", "info", "si", "alo")
        if len(text_lower) <= 3 or text_lower in {"?", "??", "alo", "aló", "ayuda"}:
            return AIDecision(
                intent=IntentCategory.OTRO,
                confidence=0.80,
                is_ambiguous=True,
                reply_text=f"{hours_prefix}¿Me podrías comentar brevemente qué producto, servicio o consulta necesitas?",
                follow_up_questions_count=1,
                extracted_data=extracted,
                suggested_buttons=["Servicios", "Cotizar", "Hablar con asesor"],
            )

        # Horarios
        if any(
            k in text_lower
            for k in ("horario", "hora atienden", "a qué hora", "a que hora", "abren", "cierran")
        ):
            info = sections.get("horario de atención", "").strip()
            if info:
                reply = f"{hours_prefix}Nuestro horario de atención es:\n{info}\n\n¿Te ayudo con alguna consulta adicional?"
            else:
                reply = (
                    f"{hours_prefix}Por el momento no tengo el detalle actualizado del horario cargado aquí. "
                    "¿Deseas que un asesor humano te confirme o dejarnos tu consulta?"
                )
            return AIDecision(
                intent=IntentCategory.HORARIOS,
                confidence=0.92,
                reply_text=reply,
                follow_up_questions_count=1,
                extracted_data=extracted,
                suggested_buttons=["Hablar con asesor", "Cotizar"],
            )

        # Ubicación
        if any(
            k in text_lower
            for k in ("ubicaci", "direcci", "dónde quedan", "donde quedan", "cobertura", "delivery", "local")
        ):
            info = sections.get("ubicación y zona de cobertura", "").strip()
            if info:
                reply = f"{hours_prefix}Aquí tienes nuestra ubicación y cobertura:\n{info}\n\n¿Deseas consultar algo más?"
            else:
                reply = (
                    f"{hours_prefix}Aún no tengo registrada la dirección exacta o cobertura para tu zona en este canal. "
                    "¿Te derivo con un asesor para confirmártelo?"
                )
            return AIDecision(
                intent=IntentCategory.UBICACION,
                confidence=0.92,
                reply_text=reply,
                follow_up_questions_count=1,
                extracted_data=extracted,
                suggested_buttons=["Hablar con asesor", "Ver servicios"],
            )

        # Cotización / Pedido / Precios
        if any(k in text_lower for k in ("cotiz", "presupuesto", "proforma")):
            intent = IntentCategory.COTIZACION
        elif any(k in text_lower for k in ("pedido", "comprar", "pedir", "ordenar", "reservar")):
            intent = IntentCategory.PEDIDO
        elif any(
            k in text_lower for k in ("precio", "cuánto cuesta", "cuanto cuesta", "costo", "tarifa", "valor")
        ):
            intent = IntentCategory.PRECIOS
        elif any(
            k in text_lower
            for k in ("soporte", "falla", "problema técnico", "garantía", "garantia", "ayuda con")
        ):
            intent = IntentCategory.SOPORTE
        elif any(
            k in text_lower
            for k in (
                "servicio",
                "producto",
                "qué ofrecen",
                "que ofrecen",
                "catálogo",
                "catalogo",
                "información",
                "informacion",
            )
        ):
            intent = IntentCategory.INFORMACION
        else:
            intent = IntentCategory.OTRO

        if intent in {IntentCategory.PRECIOS, IntentCategory.COTIZACION, IntentCategory.PEDIDO}:
            pricing_kb = sections.get("precios, rangos de precios o reglas para cotizar", "").strip()
            merged_lead = {**collected_fields, **extracted.non_empty_dict()}
            missing_qs: list[str] = []
            if not merged_lead.get("customer_name"):
                missing_qs.append("¿Cuál es tu nombre?")
            if not merged_lead.get("quote_request") and not merged_lead.get("need"):
                missing_qs.append("¿Qué producto o servicio específico deseas cotizar?")
            elif not merged_lead.get("contact_preference"):
                missing_qs.append("¿Prefieres que te contactemos por este WhatsApp o por llamada?")

            selected_qs = " ".join(missing_qs[:2])
            if pricing_kb:
                base_msg = f"{hours_prefix}Sobre precios y cotizaciones:\n{pricing_kb}"
            else:
                base_msg = (
                    f"{hours_prefix}No cuento con el precio exacto publicado por este medio para no darte un monto impreciso, "
                    "pero podemos prepararte la cotización exacta con un asesor."
                )
            reply = (
                f"{base_msg}\n\n{selected_qs}".strip()
                if selected_qs
                else f"{base_msg}\n\n¿Deseas que te comunique ahora con un asesor para cerrarlo?"
            )
            return AIDecision(
                intent=intent,
                confidence=0.90,
                reply_text=reply,
                follow_up_questions_count=min(2, len(missing_qs)) if selected_qs else 1,
                extracted_data=extracted,
                suggested_buttons=["Hablar con asesor"],
            )

        if intent == IntentCategory.INFORMACION:
            services_kb = sections.get("rubro y servicios o productos", "").strip()
            if services_kb:
                reply = f"{hours_prefix}Te comparto información de nuestros productos y servicios:\n{services_kb}\n\n¿Cuál te interesa para ayudarte mejor?"
            else:
                reply = (
                    f"{hours_prefix}Con gusto te orientamos. Cuéntame qué producto o servicio estás buscando "
                    "y cuál es tu nombre para derivarte o brindarte el detalle exacto."
                )
            return AIDecision(
                intent=IntentCategory.INFORMACION,
                confidence=0.88,
                reply_text=reply,
                follow_up_questions_count=1,
                extracted_data=extracted,
                suggested_buttons=["Cotizar", "Hablar con asesor"],
            )

        if intent == IntentCategory.SOPORTE:
            policies_kb = sections.get("políticas de garantía, devolución y cancelación", "").strip()
            prefix_info = f"{policies_kb}\n\n" if policies_kb else ""
            return AIDecision(
                intent=IntentCategory.SOPORTE,
                confidence=0.86,
                reply_text=(
                    f"{hours_prefix}{prefix_info}Con gusto revisamos tu solicitud de soporte. "
                    "¿Me indicas tu nombre y el detalle puntual del inconveniente para ayudarte o pasarte con un especialista?"
                ),
                follow_up_questions_count=1,
                extracted_data=extracted,
                suggested_buttons=["Hablar con asesor"],
            )

        return AIDecision(
            intent=IntentCategory.OTRO,
            confidence=0.60,
            reply_text=(
                f"{hours_prefix}Para darte información exacta y segura, ¿deseas que derive tu consulta "
                "a un asesor humano?"
            ),
            follow_up_questions_count=1,
            extracted_data=extracted,
            suggested_buttons=["Hablar con asesor", "Cotizar"],
        )

    @staticmethod
    def _heuristic_extract_lead(text: str) -> ExtractedLeadData:
        lead = ExtractedLeadData()
        if not text:
            return lead

        name_match = re.search(
            r"(?:mi\s+nombre\s+es|me\s+llamo|soy)\s+([A-ZÁÉÍÓÚÑa-záéíóúñ]+(?:\s+[A-ZÁÉÍÓÚÑa-záéíóúñ]+){0,2})",
            text,
            re.IGNORECASE,
        )
        if name_match:
            candidate = name_match.group(1).strip()
            stopwords = {"cliente", "de", "un", "una", "el", "la", "nuevo"}
            if candidate.lower() not in stopwords:
                lead.customer_name = candidate.title()

        if re.search(r"\b(por\s+llamada|ll[aá]mame|llamarme|tel[eé]fono)\b", text, re.IGNORECASE):
            lead.contact_preference = "llamada"
        elif re.search(r"\b(por\s+whatsapp|por\s+aqu[ií]|mensaje|escr[ií]beme)\b", text, re.IGNORECASE):
            lead.contact_preference = "whatsapp"
        elif re.search(r"\b(correo|email)\b", text, re.IGNORECASE):
            lead.contact_preference = "correo"

        if re.search(r"\b(cotizar|cotizaci[oó]n|presupuesto|proforma)\b", text, re.IGNORECASE):
            lead.quote_request = text.strip()[:300]
            lead.need = text.strip()[:300]
        elif len(text.strip()) > 12 and not GREETING_RE.match(text.strip()):
            lead.need = text.strip()[:300]

        return lead
