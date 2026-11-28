"""Tests for Meta webhook challenge verification, HMAC-SHA256 validation, idempotency, and log redaction."""

from __future__ import annotations

import json
import logging

from app.logging_config import StructuredJsonFormatter, mask_phone
from app.security import compute_hub_signature


def _build_meta_text_webhook(
    wa_message_id: str = "wamid.HBgLNTE5ODc2NTQzMjEVAgASGCAx",
    from_phone: str = "51987654321",
    phone_number_id: str = "109876543210",
    body: str = "Hola",
) -> bytes:
    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA_ID_001",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "51927301122",
                                "phone_number_id": phone_number_id,
                            },
                            "contacts": [{"profile": {"name": "María López"}, "wa_id": from_phone}],
                            "messages": [
                                {
                                    "from": from_phone,
                                    "id": wa_message_id,
                                    "timestamp": "1764170000",
                                    "type": "text",
                                    "text": {"body": body},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def test_healthcheck_endpoint(test_bundle):
    resp = test_bundle["client"].get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["database"] == "connected"


def test_webhook_verification_challenge_success(test_bundle):
    client = test_bundle["client"]
    settings = test_bundle["settings"]

    resp = client.get(
        "/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": settings.whatsapp_verify_token,
            "hub.challenge": "987654321",
        },
    )
    assert resp.status_code == 200
    assert resp.text == "987654321"


def test_webhook_verification_invalid_token_rejected(test_bundle):
    client = test_bundle["client"]
    resp = client.get(
        "/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "token_incorrecto",
            "hub.challenge": "987654321",
        },
    )
    assert resp.status_code == 403


def test_webhook_post_rejects_missing_or_tampered_signature(test_bundle):
    client = test_bundle["client"]
    raw_body = _build_meta_text_webhook(body="Hola")

    # Missing header -> 403 generic Forbidden
    resp_missing = client.post("/webhook", raw_body=raw_body, headers={"Content-Type": "application/json"})
    assert resp_missing.status_code == 403

    # Tampered signature -> 403 generic Forbidden
    bad_sig = compute_hub_signature(raw_body, "wrong_secret")
    resp_bad = client.post(
        "/webhook",
        raw_body=raw_body,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": bad_sig},
    )
    assert resp_bad.status_code == 403
    assert len(test_bundle["wa_session"].calls) == 0


def test_webhook_idempotency_prevents_duplicate_replies(test_bundle):
    client = test_bundle["client"]
    settings = test_bundle["settings"]
    db = test_bundle["db"]
    wa_session = test_bundle["wa_session"]

    raw_body = _build_meta_text_webhook(
        wa_message_id="wamid.UNIQUE_TEST_001",
        body="Hola",
    )
    valid_sig = compute_hub_signature(raw_body, settings.whatsapp_app_secret)
    headers = {"Content-Type": "application/json", "X-Hub-Signature-256": valid_sig}

    # First delivery from Meta
    resp1 = client.post("/webhook", raw_body=raw_body, headers=headers)
    assert resp1.status_code == 200
    assert resp1.json()["status"] == "accepted"

    # Second retry delivery with exact same wamid
    resp2 = client.post("/webhook", raw_body=raw_body, headers=headers)
    assert resp2.status_code == 200

    inbound_rows = db.fetch_all("SELECT * FROM messages WHERE direction = 'inbound'")
    outbound_rows = db.fetch_all("SELECT * FROM messages WHERE direction = 'outbound'")
    assert len(inbound_rows) == 1
    assert len(outbound_rows) == 1

    # Outbound calls: 1 mark_as_read + 1 reply message (zero calls on duplicate second webhook)
    message_sends = [c for c in wa_session.calls if c["json"].get("type") in {"text", "interactive"}]
    assert len(message_sends) == 1


def test_webhook_ignores_status_events_without_bot_reply(test_bundle):
    client = test_bundle["client"]
    settings = test_bundle["settings"]
    wa_session = test_bundle["wa_session"]

    status_payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA_01",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": settings.whatsapp_phone_number_id},
                            "statuses": [
                                {
                                    "id": "wamid.OUTBOUND_1",
                                    "status": "delivered",
                                    "timestamp": "1764170010",
                                    "recipient_id": "51987654321",
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }
    raw = json.dumps(status_payload).encode("utf-8")
    sig = compute_hub_signature(raw, settings.whatsapp_app_secret)

    resp = client.post(
        "/webhook",
        raw_body=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
    )
    assert resp.status_code == 200
    assert len(wa_session.calls) == 0


def test_structured_logs_mask_phones_and_redact_tokens():
    assert mask_phone("51987654321") == "519****4321"

    formatter = StructuredJsonFormatter(extra_secrets=["myCustomSecret999"])
    record = logging.LogRecord(
        name="whatsapp_bot",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="Enviando con Bearer EAAGsecretToken1234567890 y sk-proj-abcdef1234567890 al 51987654321",
        args=(),
        exc_info=None,
    )
    record.event = "security_check"
    record.context = {
        "wa_id": "51987654321",
        "whatsapp_token": "EAAGsecretToken1234567890",
        "custom": "myCustomSecret999",
    }

    rendered = formatter.format(record)
    assert "EAAGsecretToken1234567890" not in rendered
    assert "sk-proj-abcdef1234567890" not in rendered
    assert "myCustomSecret999" not in rendered
    assert "51987654321" not in rendered
    assert "519****4321" in rendered


def test_webhook_supports_image_document_location_and_interactive_replies(test_bundle):
    client = test_bundle["client"]
    settings = test_bundle["settings"]
    db = test_bundle["db"]

    multimodal_messages = [
        {
            "from": "51987654321",
            "id": "wamid.IMG_01",
            "timestamp": "1764170100",
            "type": "image",
            "image": {"id": "MEDIA_IMG_1", "mime_type": "image/jpeg", "caption": "Foto del producto"},
        },
        {
            "from": "51987654321",
            "id": "wamid.DOC_01",
            "timestamp": "1764170101",
            "type": "document",
            "document": {"id": "MEDIA_DOC_1", "filename": "orden.pdf", "mime_type": "application/pdf"},
        },
        {
            "from": "51987654321",
            "id": "wamid.LOC_01",
            "timestamp": "1764170102",
            "type": "location",
            "location": {"latitude": -9.9306, "longitude": -76.2422, "address": "Plaza de Armas, Huánuco"},
        },
        {
            "from": "51987654321",
            "id": "wamid.INT_01",
            "timestamp": "1764170103",
            "type": "interactive",
            "interactive": {
                "type": "button_reply",
                "button_reply": {"id": "btn_2", "title": "Cotizar"},
            },
        },
    ]

    payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA_01",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": settings.whatsapp_phone_number_id},
                            "contacts": [{"profile": {"name": "Ana"}, "wa_id": "51987654321"}],
                            "messages": multimodal_messages,
                        },
                    }
                ],
            }
        ],
    }
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    sig = compute_hub_signature(raw, settings.whatsapp_app_secret)

    resp = client.post(
        "/webhook",
        raw_body=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig},
    )
    assert resp.status_code == 200
    assert resp.json()["queued_messages"] == 4

    stored_types = {
        row["message_type"]
        for row in db.fetch_all("SELECT message_type FROM messages WHERE direction = 'inbound'")
    }
    assert stored_types == {"image", "document", "location", "interactive"}
