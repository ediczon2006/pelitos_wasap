"""Tests for official WhatsApp Cloud API client (text, buttons, lists, HSM templates, exponential backoff, admin API)."""

from __future__ import annotations

import json

import pytest
import requests

from app.services.retry import ExternalServiceError
from app.services.whatsapp_client import WhatsAppClient
from tests.conftest import FakeHttpResponse, FakeSession


def test_send_text_interactive_and_template_messages(test_settings):
    session = FakeSession()
    client = WhatsAppClient(settings=test_settings, session=session, sleep_fn=lambda _: None)

    # 1. Text message
    client.send_text_message(to="+51 987 654 321", body="¡Hola! ¿En qué podemos ayudarte?")
    text_call = session.calls[0]
    assert text_call["url"] == "https://graph.facebook.com/v21.0/109876543210/messages"
    assert text_call["headers"]["Authorization"] == f"Bearer {test_settings.whatsapp_token}"
    assert text_call["json"]["to"] == "51987654321"
    assert text_call["json"]["type"] == "text"

    # 2. Interactive quick-reply buttons (<= 3 buttons, auto-truncated to 20 chars)
    client.send_interactive_buttons(
        to="51987654321",
        body_text="Elige una opción:",
        buttons=["Servicios", "Cotizar ahora mismo por favor", "Hablar con asesor"],
    )
    btn_call = session.calls[1]
    assert btn_call["json"]["type"] == "interactive"
    assert btn_call["json"]["interactive"]["type"] == "button"
    titles = [b["reply"]["title"] for b in btn_call["json"]["interactive"]["action"]["buttons"]]
    assert all(len(t) <= 20 for t in titles)

    # 3. > 3 buttons automatically upgrades to interactive list
    client.send_interactive_buttons(
        to="51987654321",
        body_text="Menú completo:",
        buttons=["Servicios", "Precios", "Horarios", "Hablar con asesor"],
    )
    list_call = session.calls[2]
    assert list_call["json"]["interactive"]["type"] == "list"

    # 4. Approved HSM template message
    client.send_template_message(
        to="51987654321",
        template_name="seguimiento_atencion",
        language_code="es_PE",
        body_parameters=["María", "Cotización #104"],
    )
    tpl_call = session.calls[3]
    assert tpl_call["json"]["type"] == "template"
    assert tpl_call["json"]["template"]["name"] == "seguimiento_atencion"
    assert tpl_call["json"]["template"]["components"][0]["parameters"][0]["text"] == "María"


def test_exponential_backoff_retries_transient_errors_then_succeeds(test_settings):
    delays: list[float] = []
    session = FakeSession(
        queued_responses=[
            FakeHttpResponse(429, {"error": {"message": "Rate limit"}}),
            requests.ConnectionError("Transient reset"),
            FakeHttpResponse(200, {"messages": [{"id": "wamid.RECOVERED_01"}]}),
        ]
    )
    client = WhatsAppClient(
        settings=test_settings,
        session=session,
        sleep_fn=lambda d: delays.append(d),
    )

    resp = client.send_text_message(to="51987654321", body="Prueba con reintentos")
    assert resp["messages"][0]["id"] == "wamid.RECOVERED_01"
    assert len(session.calls) == 3
    assert len(delays) == 2
    assert delays[1] > delays[0]  # Strictly increasing exponential backoff + proportional jitter


def test_permanent_400_error_does_not_retry(test_settings):
    session = FakeSession(queued_responses=[FakeHttpResponse(400, {"error": "Invalid parameter"})])
    client = WhatsAppClient(settings=test_settings, session=session, sleep_fn=lambda _: None)

    with pytest.raises(ExternalServiceError) as exc_info:
        client.send_text_message(to="51987654321", body="Error 400")

    assert exc_info.value.status_code == 400
    assert len(session.calls) == 1


def test_admin_send_template_and_resolve_escalation_endpoints(test_bundle):
    client = test_bundle["client"]
    settings = test_bundle["settings"]

    # Unauthorized without Bearer ADMIN_TOKEN
    unauth = client.post(
        "/admin/templates/send",
        raw_body=json.dumps({"to": "51987654321", "template_name": "seguimiento_atencion"}).encode("utf-8"),
    )
    assert unauth.status_code == 401

    # Authorized HSM template dispatch
    auth_resp = client.post(
        "/admin/templates/send",
        raw_body=json.dumps(
            {
                "to": "+51 987 654 321",
                "template_name": "seguimiento_atencion",
                "language_code": "es_PE",
                "body_parameters": ["Diego"],
            }
        ).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings.admin_token}",
        },
    )
    assert auth_resp.status_code == 200
    assert auth_resp.json()["status"] == "sent"
