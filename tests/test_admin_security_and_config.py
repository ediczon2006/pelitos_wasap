"""Mandatory tests for `/admin/*` auth, lockout/rate limits, `/admin/config` validation, Graph probe, and zero secret leaks."""

from __future__ import annotations

import io
import json
import logging
from dataclasses import replace

import pytest

from app.api.admin import AdminRateLimiters
from app.config import ConfigurationError
from app.logging_config import GlobalSecretRedactorFilter, StructuredJsonFormatter
from app.main import create_app
from tests.conftest import AsgiTestClient, FakeHttpResponse


def test_server_refuses_to_start_when_admin_token_short_or_encryption_key_invalid(test_settings):
    short_token_cfg = replace(test_settings, admin_token="short_token_under_32")
    with pytest.raises(ConfigurationError, match="ADMIN_TOKEN"):
        create_app(settings=short_token_cfg)

    bad_key_cfg = replace(test_settings, encryption_key="dG9vX3Nob3J0")  # < 32 bytes
    with pytest.raises(ConfigurationError, match="ENCRYPTION_KEY"):
        create_app(settings=bad_key_cfg)


def test_admin_auth_401_then_429_with_retry_after_and_no_logged_token(test_bundle):
    settings = test_bundle["settings"]
    log_stream = io.StringIO()
    logger = logging.getLogger("whatsapp_bot")
    handler = logging.StreamHandler(log_stream)
    redactor = GlobalSecretRedactorFilter(settings.sensitive_values())
    handler.addFilter(redactor)
    handler.setFormatter(StructuredJsonFormatter(redactor=redactor))
    logger.addHandler(handler)

    client = test_bundle["client"]
    attacker_ip = "203.0.113.77"
    attempted_bad_secret = "WRONG_BEARER_SECRET_VALUE_999999999999999"

    try:
        # 1. Missing token -> 401
        r0 = client.get("/admin/accounts", headers={"X-Forwarded-For": "203.0.113.10"})
        assert r0.status_code == 401

        # 2. 5 failed attempts from attacker_ip -> 401 each
        for _ in range(5):
            r_fail = client.get(
                "/admin/accounts",
                headers={
                    "Authorization": f"Bearer {attempted_bad_secret}",
                    "X-Forwarded-For": attacker_ip,
                },
            )
            assert r_fail.status_code == 401

        # 3. 6th attempt from attacker_ip -> 429 with Retry-After!
        r_locked = client.get(
            "/admin/accounts",
            headers={
                "Authorization": f"Bearer {settings.admin_token}",
                "X-Forwarded-For": attacker_ip,
            },
        )
        assert r_locked.status_code == 429
        assert int(r_locked.headers["retry-after"]) > 0

        # 4. Valid token from clean IP -> 200
        r_ok = client.get(
            "/admin/accounts",
            headers={
                "Authorization": f"Bearer {settings.admin_token}",
                "X-Forwarded-For": "198.51.100.25",
            },
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["ok"] is True

        # 5. Verify failed attempt was logged (IP + path) WITHOUT logging the received token!
        logs_text = log_stream.getvalue()
        assert "admin_auth_failed" in logs_text
        assert "/admin/accounts" in logs_text
        assert attempted_bad_secret not in logs_text
        assert settings.admin_token not in logs_text
    finally:
        logger.removeHandler(handler)


def test_admin_general_rate_limit_30_per_minute(test_settings, test_bundle):
    now_ref = [1000.0]
    limiters = AdminRateLimiters(clock=lambda: now_ref[0])
    app = create_app(
        settings=test_settings,
        db=test_bundle["db"],
        encryption=test_bundle["encryption"],
        account_service=test_bundle["account_service"],
        whatsapp_client=test_bundle["wa_client"],
        ai_agent=test_bundle["ai_agent"],
        catalog_service=test_bundle["catalog_service"],
        orchestrator=test_bundle["orchestrator"],
        rate_limiters=limiters,
    )
    client = AsgiTestClient(app)
    headers = {
        "Authorization": f"Bearer {test_settings.admin_token}",
        "X-Forwarded-For": "198.51.100.88",
    }

    for _ in range(30):
        resp = client.get("/admin/accounts", headers=headers)
        assert resp.status_code == 200

    resp_31 = client.get("/admin/accounts", headers=headers)
    assert resp_31.status_code == 429
    assert "retry-after" in resp_31.headers


def test_admin_config_validation_graph_check_encryption_and_zero_secret_leakage(test_bundle):
    client = test_bundle["client"]
    settings = test_bundle["settings"]
    wa_session = test_bundle["wa_session"]
    db = test_bundle["db"]

    log_stream = io.StringIO()
    logger = logging.getLogger("whatsapp_bot")
    handler = logging.StreamHandler(log_stream)
    redactor = GlobalSecretRedactorFilter(settings.sensitive_values())
    handler.addFilter(redactor)
    handler.setFormatter(StructuredJsonFormatter(redactor=redactor))
    logger.addHandler(handler)

    auth_headers = {
        "Authorization": f"Bearer {settings.admin_token}",
        "Content-Type": "application/json",
        "X-Forwarded-For": "198.51.100.50",
    }

    secret_access = "EAAG_REAL_PROD_SECRET_ACCESS_TOKEN_777777"
    secret_app = "REAL_PROD_APP_SECRET_HEX_88888888"
    secret_verify = "REAL_PROD_VERIFY_TOKEN_9999999999"

    try:
        # 1. Field validation errors (400 per field, NEVER echoing secrets)
        bad_payload = {
            "phone": "927301122",  # Missing +51 E.164
            "phone_number_id": "abc123",  # Non-digits
            "waba_id": "waba_bad",  # Non-digits
            "access_token": "",
            "app_secret": "short",
            "verify_token": "too_short_123",
        }
        r_val = client.post(
            "/admin/config", raw_body=json.dumps(bad_payload).encode("utf-8"), headers=auth_headers
        )
        assert r_val.status_code == 400
        err_fields = set(r_val.json()["errors"].keys())
        assert err_fields == {
            "phone",
            "phone_number_id",
            "waba_id",
            "access_token",
            "app_secret",
            "verify_token",
        }
        assert "too_short_123" not in r_val.text

        # 2. Mocked Meta Graph API verification failure -> 400 generic error (no raw Meta leak)
        wa_session.queued_responses = [
            FakeHttpResponse(401, {"error": {"message": "SENSITIVE_META_DEBUG_TRACE_XYZ"}})
        ]
        valid_payload = {
            "phone": "+51948426656",
            "phone_number_id": "555666777888",
            "waba_id": "999000111222",
            "access_token": secret_access,
            "app_secret": secret_app,
            "verify_token": secret_verify,
        }
        r_graph_fail = client.post(
            "/admin/config",
            raw_body=json.dumps(valid_payload).encode("utf-8"),
            headers=auth_headers,
        )
        assert r_graph_fail.status_code == 400
        assert "SENSITIVE_META_DEBUG_TRACE_XYZ" not in r_graph_fail.text
        assert secret_access not in r_graph_fail.text

        # 3. Mocked Meta Graph API success -> encrypted save + masked response
        wa_session.queued_responses = [
            FakeHttpResponse(200, {"id": "555666777888", "display_phone_number": "+51 948 426 656"})
        ]
        r_save = client.post(
            "/admin/config",
            raw_body=json.dumps(valid_payload).encode("utf-8"),
            headers=auth_headers,
        )
        assert r_save.status_code == 200
        save_json = r_save.json()
        assert set(save_json.keys()) == {"ok", "phone_number_id", "phone_masked", "status"}
        assert save_json["ok"] is True
        assert save_json["phone_number_id"] == "555666777888"
        assert save_json["status"] == "active"
        assert "948" not in save_json["phone_masked"] or "****" in save_json["phone_masked"]

        # Verify DB row stores AES-256-GCM ciphertext, NOT plaintext!
        raw_db_row = db.fetch_one("SELECT * FROM accounts WHERE phone_number_id = ?", ("555666777888",))
        raw_db_dump = json.dumps(raw_db_row)
        assert secret_access not in raw_db_dump
        assert secret_app not in raw_db_dump
        assert secret_verify not in raw_db_dump

        # 4. GET /admin/accounts lists masked accounts without secrets
        r_list = client.get("/admin/accounts", headers=auth_headers)
        assert r_list.status_code == 200
        assert len(r_list.json()["accounts"]) == 2

        # 5. POST /admin/test-message sends test & enforces 5/min limit
        for i in range(5):
            r_test = client.post(
                "/admin/test-message",
                raw_body=json.dumps({"to": "51987654321", "phone_number_id": "555666777888"}).encode("utf-8"),
                headers=auth_headers,
            )
            assert r_test.status_code == 200, f"Failed on attempt {i + 1}: {r_test.text}"

        r_test_6 = client.post(
            "/admin/test-message",
            raw_body=json.dumps({"to": "51987654321", "phone_number_id": "555666777888"}).encode("utf-8"),
            headers=auth_headers,
        )
        assert r_test_6.status_code == 429

        # 6. DELETE /admin/accounts/:phone_number_id deactivates & wipes encrypted blobs
        r_del = client.delete("/admin/accounts/555666777888", headers=auth_headers)
        assert r_del.status_code == 200
        assert r_del.json()["status"] == "inactive"
        wiped_row = db.fetch_one("SELECT * FROM accounts WHERE phone_number_id = ?", ("555666777888",))
        assert wiped_row["secrets_ciphertext"] is None
        assert wiped_row["secrets_iv"] is None
        assert wiped_row["secrets_auth_tag"] is None

        # 7. Acceptance Criterion: Grep all responses & logs for literal secret values -> ZERO matches!
        combined_outputs = "\n".join(
            [r_val.text, r_graph_fail.text, r_save.text, r_list.text, r_del.text, log_stream.getvalue()]
        )
        for forbidden_secret in (secret_access, secret_app, secret_verify, settings.admin_token):
            assert forbidden_secret not in combined_outputs
    finally:
        logger.removeHandler(handler)
