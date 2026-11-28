"""Multi-account Meta WhatsApp Cloud API Webhook controller (constant-time challenge, per-account HMAC, fast 200 ACK)."""

from __future__ import annotations

import json
import logging
from typing import Any

import anyio
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response

from app.logging_config import mask_phone
from app.models.domain import AccountConfig, InboundMessage, StatusUpdate
from app.security import verify_webhook_signature
from app.services.account_service import AccountService
from app.services.conversation_orchestrator import ConversationOrchestrator

IGNORED_MESSAGE_TYPES = {"reaction", "system", "ephemeral"}


def extract_phone_number_ids(payload: dict[str, Any]) -> list[str]:
    """Extract distinct `entry[].changes[].value.metadata.phone_number_id` values from webhook payload."""
    found: list[str] = []
    if payload.get("object") != "whatsapp_business_account":
        return found
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            metadata = value.get("metadata") or {}
            pid = str(metadata.get("phone_number_id") or "").strip()
            if pid and pid not in found:
                found.append(pid)
    return found


def parse_webhook_events(
    payload: dict[str, Any],
    expected_phone_number_id: str | None = None,
) -> tuple[list[InboundMessage], list[StatusUpdate]]:
    """Extract actionable inbound customer messages and delivery status updates."""
    inbound_messages: list[InboundMessage] = []
    status_updates: list[StatusUpdate] = []

    if payload.get("object") != "whatsapp_business_account":
        return inbound_messages, status_updates

    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue

            value = change.get("value") or {}
            metadata = value.get("metadata") or {}
            phone_number_id = str(metadata.get("phone_number_id") or "").strip()

            if expected_phone_number_id and phone_number_id and phone_number_id != expected_phone_number_id:
                continue

            contacts_map: dict[str, str] = {}
            for contact in value.get("contacts") or []:
                c_wa_id = str(contact.get("wa_id") or "")
                c_name = (contact.get("profile") or {}).get("name")
                if c_wa_id and c_name:
                    contacts_map[c_wa_id] = str(c_name)

            for status_obj in value.get("statuses") or []:
                st_id = status_obj.get("id")
                st_val = status_obj.get("status")
                if st_id and st_val:
                    status_updates.append(
                        StatusUpdate(
                            wa_message_id=str(st_id),
                            status=str(st_val),
                            phone_number_id=phone_number_id,
                            recipient_id=status_obj.get("recipient_id"),
                            timestamp=status_obj.get("timestamp"),
                        )
                    )

            for msg in value.get("messages") or []:
                msg_type = str(msg.get("type") or "unknown").lower()
                if msg_type in IGNORED_MESSAGE_TYPES:
                    continue

                wa_message_id = str(msg.get("id") or "").strip()
                sender_wa_id = str(msg.get("from") or "").strip()
                if not wa_message_id or not sender_wa_id:
                    continue

                text_body, media_meta, interactive_id = _extract_message_content(msg, msg_type)
                inbound_messages.append(
                    InboundMessage(
                        wa_message_id=wa_message_id,
                        wa_id=sender_wa_id,
                        phone_number_id=phone_number_id,
                        profile_name=contacts_map.get(sender_wa_id),
                        message_type=msg_type,
                        text=text_body,
                        timestamp=msg.get("timestamp"),
                        media_metadata=media_meta,
                        interactive_id=interactive_id,
                    )
                )

    return inbound_messages, status_updates


def _extract_message_content(
    msg: dict[str, Any],
    msg_type: str,
) -> tuple[str, dict[str, Any], str | None]:
    if msg_type == "text":
        body = str((msg.get("text") or {}).get("body") or "").strip()
        return body, {}, None

    if msg_type == "interactive":
        inter = msg.get("interactive") or {}
        inter_type = inter.get("type")
        if inter_type == "button_reply":
            reply = inter.get("button_reply") or {}
            return (
                str(reply.get("title") or "").strip(),
                {"interactive_type": "button_reply"},
                reply.get("id"),
            )
        if inter_type == "list_reply":
            reply = inter.get("list_reply") or {}
            title = str(reply.get("title") or "").strip()
            desc = str(reply.get("description") or "").strip()
            combined = f"{title} - {desc}" if desc else title
            return combined, {"interactive_type": "list_reply"}, reply.get("id")
        return "[Respuesta interactiva]", {"interactive_type": inter_type}, None

    if msg_type == "button":
        btn = msg.get("button") or {}
        return str(btn.get("text") or "").strip(), {"payload": btn.get("payload")}, btn.get("payload")

    if msg_type == "image":
        img = msg.get("image") or {}
        caption = str(img.get("caption") or "").strip()
        meta = {
            "media_id": img.get("id"),
            "mime_type": img.get("mime_type"),
            "sha256": img.get("sha256"),
        }
        return caption or "[Imagen recibida]", meta, None

    if msg_type == "audio":
        aud = msg.get("audio") or {}
        meta = {
            "media_id": aud.get("id"),
            "mime_type": aud.get("mime_type"),
            "voice": bool(aud.get("voice", False)),
        }
        return "[Audio recibido]", meta, None

    if msg_type == "document":
        doc = msg.get("document") or {}
        caption = str(doc.get("caption") or "").strip()
        meta = {
            "media_id": doc.get("id"),
            "filename": doc.get("filename"),
            "mime_type": doc.get("mime_type"),
        }
        return caption or f"[Documento recibido: {doc.get('filename') or 'archivo'}]", meta, None

    if msg_type == "location":
        loc = msg.get("location") or {}
        meta = {
            "latitude": loc.get("latitude"),
            "longitude": loc.get("longitude"),
            "name": loc.get("name"),
            "address": loc.get("address"),
        }
        loc_desc = loc.get("address") or loc.get("name") or f"{loc.get('latitude')}, {loc.get('longitude')}"
        return f"[Ubicación recibida: {loc_desc}]", meta, None

    return f"[Mensaje tipo {msg_type}]", {}, None


def build_webhook_handlers(
    account_service: AccountService,
    orchestrator: ConversationOrchestrator,
    logger: logging.Logger,
):
    """Create multi-account GET and POST /webhook ASGI route handlers."""

    async def verify_webhook(request: Request) -> Response:
        mode = request.query_params.get("hub.mode")
        token = request.query_params.get("hub.verify_token")
        challenge = request.query_params.get("hub.challenge")

        ok, output = await anyio.to_thread.run_sync(
            account_service.verify_webhook_token_any_account,
            mode,
            token,
            challenge,
        )
        if ok:
            logger.info("Webhook verificado exitosamente ante Meta.", extra={"event": "webhook_verified"})
            return PlainTextResponse(output, status_code=200)

        logger.warning(
            "Intento fallido de verificación de webhook.",
            extra={"event": "webhook_verification_failed", "context": {"mode": mode}},
        )
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    async def receive_webhook(request: Request) -> Response:
        raw_body = await request.body()
        signature_header = request.headers.get("X-Hub-Signature-256")
        if not signature_header:
            logger.warning(
                "Webhook rechazado: sin cabecera de firma.", extra={"event": "webhook_missing_signature"}
            )
            return JSONResponse({"error": "Forbidden"}, status_code=403)

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse({"error": "Invalid payload"}, status_code=400)

        if not isinstance(payload, dict):
            return JSONResponse({"error": "Invalid payload"}, status_code=400)

        phone_number_ids = extract_phone_number_ids(payload)
        if not phone_number_ids:
            logger.warning(
                "Webhook rechazado: phone_number_id ausente.", extra={"event": "webhook_unknown_account"}
            )
            return JSONResponse({"error": "Forbidden"}, status_code=403)

        # Resolve and validate X-Hub-Signature-256 against the specific account's app_secret
        verified_accounts: dict[str, AccountConfig] = {}
        for pid in phone_number_ids:
            account = await anyio.to_thread.run_sync(account_service.get_active_account, pid)
            if account is None:
                logger.warning(
                    "Webhook rechazado: phone_number_id no registrado o inactivo.",
                    extra={"event": "webhook_unknown_account", "context": {"phone_number_id": pid}},
                )
                return JSONResponse({"error": "Forbidden"}, status_code=403)

            if not verify_webhook_signature(
                raw_body=raw_body,
                signature_header=signature_header,
                app_secret=account.app_secret,
            ):
                logger.warning(
                    "Webhook rechazado: firma X-Hub-Signature-256 no coincide con la cuenta.",
                    extra={"event": "webhook_invalid_signature", "context": {"phone_number_id": pid}},
                )
                return JSONResponse({"error": "Forbidden"}, status_code=403)

            verified_accounts[pid] = account

        inbound_messages, status_updates = parse_webhook_events(payload=payload)
        if not inbound_messages and not status_updates:
            return JSONResponse({"status": "ignored"}, status_code=200)

        async def _process_events_async() -> None:
            for st in status_updates:
                acc = verified_accounts.get(st.phone_number_id)
                try:
                    await anyio.to_thread.run_sync(orchestrator.handle_status_update, st, acc)
                except Exception:
                    logger.exception(
                        "Error actualizando estado de entrega.", extra={"event": "status_update_error"}
                    )

            for msg in inbound_messages:
                acc = verified_accounts.get(msg.phone_number_id)
                if acc is None:
                    continue
                try:
                    await anyio.to_thread.run_sync(
                        orchestrator.handle_inbound_message,
                        msg,
                        None,
                        acc,
                    )
                except Exception:
                    logger.exception(
                        "Error procesando mensaje entrante en segundo plano.",
                        extra={
                            "event": "inbound_processing_error",
                            "context": {
                                "phone_number_id": msg.phone_number_id,
                                "wa_message_id": msg.wa_message_id,
                                "wa_id": mask_phone(msg.wa_id),
                            },
                        },
                    )

        return JSONResponse(
            {
                "status": "accepted",
                "queued_messages": len(inbound_messages),
                "queued_statuses": len(status_updates),
            },
            status_code=200,
            background=BackgroundTask(_process_events_async),
        )

    return verify_webhook, receive_webhook
