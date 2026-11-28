"""Multi-account inbound message orchestrator with tenant isolation, idempotency, catalog delivery, and escalations."""

from __future__ import annotations

import contextlib
import logging
from datetime import datetime
from typing import Any

from app.config import Settings
from app.db.repository import ConversationRepository
from app.logging_config import mask_phone
from app.models.domain import AccountConfig, InboundMessage, IntentCategory, StatusUpdate
from app.security import detect_prompt_injection, enforce_question_limit, sanitize_outbound_reply
from app.services.ai_agent import AIAgentService, detect_mandatory_escalation
from app.services.catalog_service import CatalogDeliveryError, CatalogService
from app.services.knowledge_base import KnowledgeBaseService
from app.services.retry import ExternalServiceError
from app.services.whatsapp_client import WhatsAppClient

RESUME_BOT_COMMANDS = {"menu", "menú", "volver al bot", "reiniciar"}


class ConversationOrchestrator:
    """Coordinates multi-account persistence, idempotency, catalog sending, AI decisioning, and Cloud API delivery."""

    def __init__(
        self,
        settings: Settings,
        repository: ConversationRepository,
        whatsapp_client: WhatsAppClient,
        ai_agent: AIAgentService,
        kb_service: KnowledgeBaseService,
        catalog_service: CatalogService | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.whatsapp_client = whatsapp_client
        self.ai_agent = ai_agent
        self.kb_service = kb_service
        self.logger = logger or logging.getLogger("whatsapp_bot")
        self.catalog_service = catalog_service or CatalogService(
            settings=settings,
            repository=repository,
            whatsapp_client=whatsapp_client,
            logger=self.logger,
        )

    def handle_status_update(self, status_update: StatusUpdate, account: AccountConfig | None = None) -> None:
        account_id = account.id if account else None
        self.repository.update_message_delivery_status(
            wa_message_id=status_update.wa_message_id,
            status=status_update.status,
            account_id=account_id,
        )

    def handle_inbound_message(
        self,
        inbound: InboundMessage,
        now: datetime | None = None,
        account: AccountConfig | None = None,
    ) -> dict[str, Any]:
        """Process a single inbound WhatsApp message isolated by `account` and idempotent by `wa_message_id`."""
        account_id = account.id if account else None
        client = self.whatsapp_client.for_account(account) if account else self.whatsapp_client
        effective_phone_id = (
            account.phone_number_id
            if account
            else (inbound.phone_number_id or self.settings.whatsapp_phone_number_id)
        )

        # 1. Resolve user and conversation isolated by `account_id`
        user = self.repository.get_or_create_user(
            wa_id=inbound.wa_id,
            profile_name=inbound.profile_name,
            account_id=account_id,
        )
        user_id = int(user["id"])
        conversation = self.repository.get_or_create_active_conversation(
            user_id=user_id,
            phone_number_id=effective_phone_id,
            account_id=account_id,
        )
        conversation_id = int(conversation["id"])

        # 2. Atomic idempotency check by wa_message_id
        is_new, message_db_id = self.repository.record_inbound_message_idempotent(
            conversation_id=conversation_id,
            user_id=user_id,
            wa_message_id=inbound.wa_message_id,
            message_type=inbound.message_type,
            body=inbound.text,
            media_metadata=inbound.media_metadata,
            account_id=account_id,
        )
        if not is_new or message_db_id is None:
            self.logger.info(
                "Webhook duplicado detectado e ignorado de forma idempotente.",
                extra={
                    "event": "duplicate_message_ignored",
                    "context": {
                        "phone_number_id": effective_phone_id,
                        "wa_message_id": inbound.wa_message_id,
                        "wa_id": mask_phone(inbound.wa_id),
                    },
                },
            )
            return {"status": "duplicate_ignored", "wa_message_id": inbound.wa_message_id}

        if client.has_credentials:
            with contextlib.suppress(ExternalServiceError):
                client.mark_message_as_read(inbound.wa_message_id)

        # 3. Handle conversations already escalated to a human agent
        normalized_cmd = (inbound.text or "").strip().lower()
        if conversation.get("status") == "escalated" and normalized_cmd not in RESUME_BOT_COMMANDS:
            ack_text = (
                "Hemos sumado este mensaje a tu solicitud. Un asesor humano ya tiene tu caso asignado "
                "y te responderá por este medio en breve. (Escribe «menú» si deseas volver al asistente automático)."
            )
            outbound_wa_id = self._dispatch_reply(
                client=client,
                to=inbound.wa_id,
                reply_text=ack_text,
                buttons=[],
            )
            if outbound_wa_id:
                self.repository.record_outbound_message(
                    conversation_id=conversation_id,
                    user_id=user_id,
                    wa_message_id=outbound_wa_id,
                    message_type="text",
                    body=ack_text,
                    account_id=account_id,
                )
            return {
                "status": "already_escalated_ack",
                "conversation_id": conversation_id,
                "wa_message_id": inbound.wa_message_id,
            }

        if conversation.get("status") == "escalated" and normalized_cmd in RESUME_BOT_COMMANDS:
            self.repository.resolve_escalation(conversation_id)

        # 4. Assemble conversation state, lead data, and business-hours context
        conv_state = self.repository.get_conversation_state(conversation_id)
        collected_fields: dict[str, Any] = dict(conv_state.get("collected_fields") or {})
        for key in ("customer_name", "need_summary", "contact_preference", "quote_request"):
            if user.get(key) and key not in collected_fields:
                mapped_key = "need" if key == "need_summary" else key
                collected_fields[mapped_key] = user[key]

        within_hours = self.kb_service.is_within_business_hours(now=now)
        already_notified_ooh = bool(conversation.get("out_of_hours_notified"))

        # 5. Intercept catalog requests
        must_esc, _, _, _ = detect_mandatory_escalation(inbound.text)
        if not must_esc and not detect_prompt_injection(inbound.text):
            catalog_match = self.catalog_service.match_catalog_request(
                user_text=inbound.text,
                interactive_id=inbound.interactive_id,
                awaiting_catalog_selection=(conv_state.get("flow_stage") == "selecting_catalog"),
            )
            if catalog_match.is_catalog_request:
                return self._handle_catalog_flow(
                    client=client,
                    account=account,
                    inbound=inbound,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    message_db_id=message_db_id,
                    conv_state=conv_state,
                    collected_fields=collected_fields,
                    catalog_match=catalog_match,
                    within_hours=within_hours,
                    already_notified_ooh=already_notified_ooh,
                    now=now,
                )

        history = self.repository.get_recent_messages(conversation_id=conversation_id, limit=10)
        prior_history = [m for m in history if m.get("id") != message_db_id]

        # 6. Run AI / guardrail decisioning
        decision = self.ai_agent.analyze_and_respond(
            user_text=inbound.text,
            message_type=inbound.message_type,
            media_metadata=inbound.media_metadata,
            conversation_history=prior_history,
            collected_fields=collected_fields,
            is_within_hours=within_hours,
        )

        if not within_hours and not already_notified_ooh and "horario" not in decision.reply_text.lower():
            decision.reply_text = (
                "Te comentamos que en este momento estamos fuera de nuestro horario de atención, "
                "pero dejamos registrada tu solicitud para responderte apenas abramos.\n\n"
                f"{decision.reply_text}"
            )
            already_notified_ooh = True

        active_secrets = list(self.settings.sensitive_values())
        if account:
            active_secrets.extend([account.access_token, account.app_secret, account.verify_token])

        max_questions = 1 if decision.is_ambiguous else 2
        safe_reply = sanitize_outbound_reply(decision.reply_text, secrets=active_secrets)
        safe_reply = enforce_question_limit(safe_reply, max_questions=max_questions)

        # 7. Persist extracted lead data, intent record, and updated state
        updated_user = self.repository.update_user_lead_data(user_id, decision.extracted_data)
        new_extracted = decision.extracted_data.non_empty_dict()
        merged_collected = {**collected_fields, **new_extracted}

        required_lead_fields = ["customer_name", "need", "contact_preference"]
        if decision.intent == IntentCategory.COTIZACION:
            required_lead_fields.append("quote_request")
        missing_fields = [f for f in required_lead_fields if not merged_collected.get(f)]

        self.repository.record_intent(
            conversation_id=conversation_id,
            message_id=message_db_id,
            category=decision.intent,
            confidence=decision.confidence,
            extracted_entities=new_extracted,
            is_ambiguous=decision.is_ambiguous,
            account_id=account_id,
        )

        new_stage = (
            "escalated"
            if decision.requires_escalation
            else ("quoting" if decision.intent == IntentCategory.COTIZACION else "discovery")
        )
        questions_count = safe_reply.count("?")
        self.repository.upsert_conversation_state(
            conversation_id=conversation_id,
            flow_stage=new_stage,
            collected_fields=merged_collected,
            missing_fields=missing_fields,
            questions_asked_last_turn=questions_count,
            turn_count=int(conv_state.get("turn_count", 0)) + 1,
        )

        # 8. Handle escalation if triggered
        escalation_id: int | None = None
        if decision.requires_escalation:
            escalation_id = self.repository.create_escalation(
                conversation_id=conversation_id,
                user_id=user_id,
                trigger_message_id=message_db_id,
                reason_code=decision.escalation_reason or "escalated_by_ai",
                reason_detail=f"Intención: {decision.intent.value}",
                priority=decision.escalation_priority,
                account_id=account_id,
            )
            self.logger.info(
                "Conversación derivada a agente humano.",
                extra={
                    "event": "conversation_escalated",
                    "context": {
                        "phone_number_id": effective_phone_id,
                        "conversation_id": conversation_id,
                        "escalation_id": escalation_id,
                        "reason": decision.escalation_reason,
                        "priority": decision.escalation_priority,
                        "wa_id": mask_phone(inbound.wa_id),
                    },
                },
            )
        else:
            next_status = "awaiting_info" if missing_fields and questions_count > 0 else "active"
            self.repository.update_conversation_status(
                conversation_id=conversation_id,
                status=next_status,
                current_intent=decision.intent.value,
                out_of_hours_notified=already_notified_ooh,
            )

        # 9. Send reply using the account's credentials
        buttons_to_send = [] if decision.requires_escalation else decision.suggested_buttons[:3]
        outbound_wa_id = self._dispatch_reply(
            client=client,
            to=inbound.wa_id,
            reply_text=safe_reply,
            buttons=buttons_to_send,
        )
        if outbound_wa_id:
            self.repository.record_outbound_message(
                conversation_id=conversation_id,
                user_id=user_id,
                wa_message_id=outbound_wa_id,
                message_type="interactive" if buttons_to_send else "text",
                body=safe_reply,
                account_id=account_id,
            )

        if escalation_id and self.settings.confirmation_template_name and client.has_credentials:
            customer_label = updated_user.get("customer_name") or inbound.profile_name or "Cliente"
            try:
                tpl_resp = client.send_template_message(
                    to=inbound.wa_id,
                    template_name=self.settings.confirmation_template_name,
                    language_code=self.settings.template_language_code,
                    body_parameters=[str(customer_label)],
                )
                self.repository.mark_escalation_confirmation_sent(escalation_id)
                tpl_msgs = tpl_resp.get("messages") or []
                if tpl_msgs and tpl_msgs[0].get("id"):
                    self.repository.record_outbound_message(
                        conversation_id=conversation_id,
                        user_id=user_id,
                        wa_message_id=tpl_msgs[0]["id"],
                        message_type="template",
                        body=f"[TEMPLATE:{self.settings.confirmation_template_name}]",
                        account_id=account_id,
                    )
            except ExternalServiceError as exc:
                self.logger.warning(
                    "No se pudo enviar plantilla opcional de confirmación.",
                    extra={"event": "template_send_failed", "context": {"status_code": exc.status_code}},
                )

        return {
            "status": "processed",
            "account_id": account_id,
            "conversation_id": conversation_id,
            "intent": decision.intent.value,
            "confidence": decision.confidence,
            "escalated": decision.requires_escalation,
            "reply_text": safe_reply,
        }

    def _handle_catalog_flow(
        self,
        client: WhatsAppClient,
        account: AccountConfig | None,
        inbound: InboundMessage,
        user_id: int,
        conversation_id: int,
        message_db_id: int,
        conv_state: dict[str, Any],
        collected_fields: dict[str, Any],
        catalog_match: Any,
        within_hours: bool,
        already_notified_ooh: bool,
        now: datetime | None,
    ) -> dict[str, Any]:
        account_id = account.id if account else None
        ooh_prefix = ""
        if not within_hours and not already_notified_ooh:
            ooh_prefix = (
                "Te comentamos que en este momento estamos fuera de nuestro horario de atención, "
                "pero igual te compartimos la información al instante.\n\n"
            )
            already_notified_ooh = True

        turn_count = int(conv_state.get("turn_count", 0)) + 1

        if catalog_match.matched_catalog is None:
            list_resp = self.catalog_service.send_catalog_selection_list(
                to=inbound.wa_id,
                prefix_notice=ooh_prefix,
                account=account,
            )
            msgs = list_resp.get("messages") or []
            wa_out_id = msgs[0].get("id") if msgs and isinstance(msgs[0], dict) else None
            list_summary = (
                f"{ooh_prefix}¡Con gusto! Selecciona cuál de nuestros 4 catálogos de Pelitos deseas recibir."
            )
            if wa_out_id:
                self.repository.record_outbound_message(
                    conversation_id=conversation_id,
                    user_id=user_id,
                    wa_message_id=str(wa_out_id),
                    message_type="interactive",
                    body=list_summary,
                    account_id=account_id,
                )

            self.repository.record_intent(
                conversation_id=conversation_id,
                message_id=message_db_id,
                category=IntentCategory.INFORMACION,
                confidence=0.95,
                extracted_entities={"catalog_request": "menu"},
                is_ambiguous=True,
                account_id=account_id,
            )
            self.repository.upsert_conversation_state(
                conversation_id=conversation_id,
                flow_stage="selecting_catalog",
                collected_fields=collected_fields,
                missing_fields=[],
                questions_asked_last_turn=1,
                turn_count=turn_count,
            )
            self.repository.update_conversation_status(
                conversation_id=conversation_id,
                status="awaiting_info",
                current_intent=IntentCategory.INFORMACION.value,
                out_of_hours_notified=already_notified_ooh,
            )
            return {
                "status": "processed",
                "account_id": account_id,
                "conversation_id": conversation_id,
                "intent": IntentCategory.INFORMACION.value,
                "catalog_action": "list_sent",
                "escalated": False,
                "reply_text": list_summary,
            }

        target_cat = catalog_match.matched_catalog
        try:
            doc_resp = self.catalog_service.send_catalog_document(
                to=inbound.wa_id,
                catalog=target_cat,
                now=now,
                account=account,
            )
            doc_msgs = doc_resp.get("messages") or []
            doc_wa_id = doc_msgs[0].get("id") if doc_msgs and isinstance(doc_msgs[0], dict) else None
            if doc_wa_id:
                self.repository.record_outbound_message(
                    conversation_id=conversation_id,
                    user_id=user_id,
                    wa_message_id=str(doc_wa_id),
                    message_type="document",
                    body=target_cat.caption,
                    media_metadata={
                        "catalog_id": target_cat.id,
                        "filename": target_cat.filename,
                        "media_id": doc_resp.get("media_id"),
                    },
                    account_id=account_id,
                )

            followup_text = (
                f"{ooh_prefix}¿Te gustaría agendar una cita, solicitar una cotización o hablar con un asesor?"
            )
            followup_buttons = [
                ("btn_cita", "Agendar cita"),
                ("btn_cotizar", "Cotizar"),
                ("btn_asesor", "Hablar con asesor"),
            ]
            followup_wa_id = self._dispatch_reply(
                client=client,
                to=inbound.wa_id,
                reply_text=followup_text,
                buttons=followup_buttons,
            )
            if followup_wa_id:
                self.repository.record_outbound_message(
                    conversation_id=conversation_id,
                    user_id=user_id,
                    wa_message_id=followup_wa_id,
                    message_type="interactive",
                    body=followup_text,
                    account_id=account_id,
                )

            self.repository.record_intent(
                conversation_id=conversation_id,
                message_id=message_db_id,
                category=IntentCategory.INFORMACION,
                confidence=0.98,
                extracted_entities={"catalog_id": target_cat.id},
                is_ambiguous=False,
                account_id=account_id,
            )
            self.repository.upsert_conversation_state(
                conversation_id=conversation_id,
                flow_stage="discovery",
                collected_fields={**collected_fields, "need": target_cat.visible_name},
                missing_fields=[],
                questions_asked_last_turn=1,
                turn_count=turn_count,
            )
            self.repository.update_conversation_status(
                conversation_id=conversation_id,
                status="active",
                current_intent=IntentCategory.INFORMACION.value,
                out_of_hours_notified=already_notified_ooh,
            )
            return {
                "status": "processed",
                "account_id": account_id,
                "conversation_id": conversation_id,
                "intent": IntentCategory.INFORMACION.value,
                "catalog_action": "document_sent",
                "catalog_id": target_cat.id,
                "escalated": False,
                "reply_text": followup_text,
            }

        except (CatalogDeliveryError, ExternalServiceError) as exc:
            self.logger.error(
                "No se pudo enviar el catálogo solicitado; ofreciendo derivar a asesor.",
                extra={
                    "event": "catalog_delivery_failed",
                    "context": {"catalog_id": target_cat.id, "error": str(exc)},
                },
            )
            apology_text = (
                f"{ooh_prefix}Mil disculpas, en este momento tuve un inconveniente técnico para adjuntar "
                f"el «{target_cat.visible_name}». ¿Deseas que te comunique con un asesor humano para que te lo envíe de inmediato?"
            )
            apology_wa_id = self._dispatch_reply(
                client=client,
                to=inbound.wa_id,
                reply_text=apology_text,
                buttons=[("btn_asesor", "Hablar con asesor"), ("btn_cotizar", "Cotizar")],
            )
            if apology_wa_id:
                self.repository.record_outbound_message(
                    conversation_id=conversation_id,
                    user_id=user_id,
                    wa_message_id=apology_wa_id,
                    message_type="interactive",
                    body=apology_text,
                    account_id=account_id,
                )

            self.repository.record_intent(
                conversation_id=conversation_id,
                message_id=message_db_id,
                category=IntentCategory.SOPORTE,
                confidence=0.95,
                extracted_entities={"failed_catalog_id": target_cat.id},
                is_ambiguous=False,
                account_id=account_id,
            )
            self.repository.upsert_conversation_state(
                conversation_id=conversation_id,
                flow_stage="discovery",
                collected_fields=collected_fields,
                missing_fields=[],
                questions_asked_last_turn=1,
                turn_count=turn_count,
            )
            self.repository.update_conversation_status(
                conversation_id=conversation_id,
                status="awaiting_info",
                current_intent=IntentCategory.SOPORTE.value,
                out_of_hours_notified=already_notified_ooh,
            )
            return {
                "status": "processed",
                "account_id": account_id,
                "conversation_id": conversation_id,
                "intent": IntentCategory.SOPORTE.value,
                "catalog_action": "delivery_failed_apology",
                "catalog_id": target_cat.id,
                "escalated": False,
                "reply_text": apology_text,
            }

    def _dispatch_reply(
        self,
        client: WhatsAppClient,
        to: str,
        reply_text: str,
        buttons: list[tuple[str, str] | str],
    ) -> str | None:
        if not client.has_credentials:
            self.logger.info(
                "Modo simulación local (sin token): respuesta generada sin llamada externa.",
                extra={"event": "outbound_simulated", "context": {"to": mask_phone(to)}},
            )
            return f"sim_{abs(hash((client.active_phone_number_id, to, reply_text)))}"

        if buttons:
            resp = client.send_interactive_buttons(
                to=to,
                body_text=reply_text,
                buttons=buttons,
            )
        else:
            resp = client.send_text_message(
                to=to,
                body=reply_text,
            )
        msgs = resp.get("messages") or []
        if msgs and isinstance(msgs[0], dict):
            return msgs[0].get("id")
        return None
