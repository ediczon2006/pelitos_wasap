"""Official Meta WhatsApp Business Platform Cloud API client with multi-account support."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests

from app.config import Settings
from app.logging_config import mask_phone, register_runtime_secret
from app.models.domain import AccountConfig
from app.services.retry import ExternalServiceError, post_json_with_backoff, request_with_backoff


def normalize_wa_number(to: str) -> str:
    """Normalize phone number digits as expected by Meta Cloud API."""
    return re.sub(r"\D", "", to)


class WhatsAppClient:
    """
    Sends outbound messages, uploads/deletes media, and verifies phone_number_id tokens
    via official Meta Graph Cloud API. Supports multi-account binding via `for_account(...)`.
    """

    def __init__(
        self,
        settings: Settings,
        session: requests.Session | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        logger: logging.Logger | None = None,
        phone_number_id_override: str | None = None,
        access_token_override: str | None = None,
    ) -> None:
        self.settings = settings
        self.session = session or requests.Session()
        self.sleep_fn = sleep_fn
        self.logger = logger or logging.getLogger("whatsapp_bot")
        self._phone_number_id_override = phone_number_id_override
        self._access_token_override = access_token_override

    def for_account(self, account: AccountConfig) -> WhatsAppClient:
        """Return a client instance bound to a specific decrypted WhatsApp account."""
        register_runtime_secret(account.access_token)
        return WhatsAppClient(
            settings=self.settings,
            session=self.session,
            sleep_fn=self.sleep_fn,
            logger=self.logger,
            phone_number_id_override=account.phone_number_id,
            access_token_override=account.access_token,
        )

    @property
    def active_phone_number_id(self) -> str:
        return self._phone_number_id_override or self.settings.whatsapp_phone_number_id

    @property
    def active_access_token(self) -> str:
        return self._access_token_override or self.settings.whatsapp_token

    @property
    def has_credentials(self) -> bool:
        return bool(self.active_phone_number_id and self.active_access_token)

    def _headers(self, token_override: str | None = None) -> dict[str, str]:
        token = token_override or self.active_access_token
        register_runtime_secret(token)
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

    def verify_phone_credentials(self, phone_number_id: str, access_token: str) -> bool:
        """
        Probe Meta Graph API (`GET /{API_VERSION}/{phone_number_id}`) before saving an account.
        Never exposes Meta's raw response body or access token on failure.
        """
        register_runtime_secret(access_token)
        url = self.settings.graph_phone_info_url_for(phone_number_id)
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            resp = self.session.get(url, headers=headers, timeout=10.0)
        except requests.RequestException as exc:
            raise ExternalServiceError(
                "No se pudo conectar con Meta Graph API para validar el token."
            ) from exc

        if 200 <= resp.status_code < 300:
            try:
                data = resp.json()
            except ValueError as exc:
                raise ExternalServiceError("Respuesta inválida al verificar la cuenta.") from exc
            if isinstance(data, dict) and data.get("id"):
                return True
        raise ExternalServiceError(
            "Token inválido, sin permisos o phone_number_id incorrecto.",
            status_code=resp.status_code,
        )

    def _send_payload(self, payload: dict[str, Any], action_label: str) -> dict[str, Any]:
        recipient = str(payload.get("to", ""))
        url = self.settings.graph_messages_url_for(self.active_phone_number_id)
        result = post_json_with_backoff(
            url=url,
            headers=self._headers(),
            payload=payload,
            timeout_seconds=15.0,
            max_retries=self.settings.max_http_retries,
            base_delay_seconds=self.settings.retry_base_delay_seconds,
            session=self.session,
            sleep_fn=self.sleep_fn,
            logger=self.logger,
            service_name="whatsapp_cloud_api",
        )
        messages = result.get("messages") or []
        outbound_id = messages[0].get("id") if messages and isinstance(messages[0], dict) else None

        self.logger.info(
            "Mensaje enviado mediante WhatsApp Cloud API.",
            extra={
                "event": "whatsapp_message_sent",
                "context": {
                    "action": action_label,
                    "phone_number_id": self.active_phone_number_id,
                    "to": mask_phone(recipient),
                    "wa_message_id": outbound_id,
                },
            },
        )
        return result

    def send_text_message(
        self,
        to: str,
        body: str,
        preview_url: bool = False,
    ) -> dict[str, Any]:
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": normalize_wa_number(to),
            "type": "text",
            "text": {
                "preview_url": bool(preview_url),
                "body": body[:4096],
            },
        }
        return self._send_payload(payload, action_label="text")

    def send_interactive_buttons(
        self,
        to: str,
        body_text: str,
        buttons: list[tuple[str, str] | str],
        header_text: str | None = None,
        footer_text: str | None = None,
    ) -> dict[str, Any]:
        if not buttons:
            return self.send_text_message(to=to, body=body_text)

        if len(buttons) > 3:
            rows = []
            for idx, btn in enumerate(buttons[:10], start=1):
                btn_id, title = btn if isinstance(btn, tuple) else (f"opt_{idx}", str(btn))
                rows.append({"id": btn_id[:200], "title": title[:24]})
            return self.send_interactive_list(
                to=to,
                body_text=body_text,
                button_label="Ver opciones",
                rows=rows,
                header_text=header_text,
                footer_text=footer_text,
            )

        formatted_buttons = []
        for idx, btn in enumerate(buttons[:3], start=1):
            btn_id, title = btn if isinstance(btn, tuple) else (f"btn_{idx}", str(btn))
            formatted_buttons.append(
                {
                    "type": "reply",
                    "reply": {
                        "id": str(btn_id)[:256],
                        "title": str(title).strip()[:20],
                    },
                }
            )

        interactive: dict[str, Any] = {
            "type": "button",
            "body": {"text": body_text[:1024]},
            "action": {"buttons": formatted_buttons},
        }
        if header_text:
            interactive["header"] = {"type": "text", "text": header_text[:60]}
        if footer_text:
            interactive["footer"] = {"text": footer_text[:60]}

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": normalize_wa_number(to),
            "type": "interactive",
            "interactive": interactive,
        }
        return self._send_payload(payload, action_label="interactive_buttons")

    def send_interactive_list(
        self,
        to: str,
        body_text: str,
        button_label: str,
        rows: list[dict[str, str]],
        section_title: str = "Opciones principales",
        header_text: str | None = None,
        footer_text: str | None = None,
    ) -> dict[str, Any]:
        clean_rows = []
        for idx, row in enumerate(rows[:10], start=1):
            item: dict[str, str] = {
                "id": str(row.get("id", f"row_{idx}"))[:200],
                "title": str(row.get("title", f"Opción {idx}"))[:24],
            }
            if row.get("description"):
                item["description"] = str(row["description"])[:72]
            clean_rows.append(item)

        interactive: dict[str, Any] = {
            "type": "list",
            "body": {"text": body_text[:1024]},
            "action": {
                "button": button_label[:20],
                "sections": [
                    {
                        "title": section_title[:24],
                        "rows": clean_rows,
                    }
                ],
            },
        }
        if header_text:
            interactive["header"] = {"type": "text", "text": header_text[:60]}
        if footer_text:
            interactive["footer"] = {"text": footer_text[:60]}

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": normalize_wa_number(to),
            "type": "interactive",
            "interactive": interactive,
        }
        return self._send_payload(payload, action_label="interactive_list")

    def send_template_message(
        self,
        to: str,
        template_name: str,
        language_code: str = "es_PE",
        body_parameters: list[str] | None = None,
        components: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        final_components = list(components or [])
        if body_parameters and not final_components:
            final_components = [
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": str(param)[:1024]} for param in body_parameters],
                }
            ]

        template_obj: dict[str, Any] = {
            "name": template_name,
            "language": {"code": language_code},
        }
        if final_components:
            template_obj["components"] = final_components

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": normalize_wa_number(to),
            "type": "template",
            "template": template_obj,
        }
        return self._send_payload(payload, action_label=f"template:{template_name}")

    def upload_media(self, file_path: Path, mime_type: str) -> str:
        register_runtime_secret(self.active_access_token)
        auth_headers = {"Authorization": f"Bearer {self.active_access_token}"}
        url = self.settings.graph_media_upload_url_for(self.active_phone_number_id)

        def _open_files() -> dict[str, Any]:
            stream = file_path.open("rb")
            return {"file": (file_path.name, stream, mime_type)}

        result = request_with_backoff(
            method="POST",
            url=url,
            headers=auth_headers,
            data={"messaging_product": "whatsapp", "type": mime_type},
            files_factory=_open_files,
            timeout_seconds=90.0,
            max_retries=self.settings.max_http_retries,
            base_delay_seconds=self.settings.retry_base_delay_seconds,
            session=self.session,
            sleep_fn=self.sleep_fn,
            logger=self.logger,
            service_name="whatsapp_media_upload",
        )
        media_id = str(result.get("id") or "").strip()
        if not media_id:
            raise RuntimeError("Meta Media API no devolvió un media_id válido.")

        self.logger.info(
            "Archivo subido exitosamente a Meta Media API.",
            extra={
                "event": "whatsapp_media_uploaded",
                "context": {
                    "phone_number_id": self.active_phone_number_id,
                    "filename": file_path.name,
                    "media_id": media_id,
                },
            },
        )
        return media_id

    def delete_media(self, media_id: str) -> bool:
        register_runtime_secret(self.active_access_token)
        auth_headers = {"Authorization": f"Bearer {self.active_access_token}"}
        result = request_with_backoff(
            method="DELETE",
            url=self.settings.graph_media_item_url(media_id),
            headers=auth_headers,
            timeout_seconds=15.0,
            max_retries=1,
            base_delay_seconds=self.settings.retry_base_delay_seconds,
            session=self.session,
            sleep_fn=self.sleep_fn,
            logger=self.logger,
            service_name="whatsapp_media_delete",
        )
        return bool(result.get("success", True))

    def send_document_message(
        self,
        to: str,
        media_id: str,
        filename: str,
        caption: str | None = None,
    ) -> dict[str, Any]:
        doc_obj: dict[str, Any] = {
            "id": media_id,
            "filename": filename[:240],
        }
        if caption:
            doc_obj["caption"] = caption[:1024]

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": normalize_wa_number(to),
            "type": "document",
            "document": doc_obj,
        }
        return self._send_payload(payload, action_label=f"document:{filename}")

    def mark_message_as_read(self, wa_message_id: str) -> dict[str, Any]:
        payload = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": wa_message_id,
        }
        url = self.settings.graph_messages_url_for(self.active_phone_number_id)
        return post_json_with_backoff(
            url=url,
            headers=self._headers(),
            payload=payload,
            timeout_seconds=10.0,
            max_retries=1,
            base_delay_seconds=self.settings.retry_base_delay_seconds,
            session=self.session,
            sleep_fn=self.sleep_fn,
            logger=self.logger,
            service_name="whatsapp_mark_read",
        )
