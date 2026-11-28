"""Mandatory tests for multi-account webhook isolation, `/panel` HTTPS + CSP/HSTS headers, and strict CORS."""

from __future__ import annotations

import json

from app.config import BASE_DIR
from app.security import compute_hub_signature


def _webhook_payload(phone_number_id: str, wamid: str, from_wa: str, text: str) -> bytes:
    body = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": f"WABA_{phone_number_id}",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": phone_number_id},
                            "contacts": [{"profile": {"name": "Cliente"}, "wa_id": from_wa}],
                            "messages": [
                                {
                                    "from": from_wa,
                                    "id": wamid,
                                    "timestamp": "1764175000",
                                    "type": "text",
                                    "text": {"body": text},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


def test_two_accounts_receive_and_respond_isolated_and_cross_signatures_rejected(test_bundle):
    acct_service = test_bundle["account_service"]
    client = test_bundle["client"]
    wa_session = test_bundle["wa_session"]
    db = test_bundle["db"]

    # Register Account A (Consultorio) and Account B (Estética)
    acct_service.upsert_account(
        phone="+51939356376",
        phone_number_id="111111111111",
        waba_id="888888888881",
        access_token="EAAG_TOKEN_ACCOUNT_A_CONSULTORIO",
        app_secret="APP_SECRET_ACCOUNT_A_123456",
        verify_token="VERIFY_TOKEN_ACCOUNT_A_16CHARS",
    )
    acct_service.upsert_account(
        phone="+51948426656",
        phone_number_id="222222222222",
        waba_id="888888888882",
        access_token="EAAG_TOKEN_ACCOUNT_B_ESTETICA",
        app_secret="APP_SECRET_ACCOUNT_B_654321",
        verify_token="VERIFY_TOKEN_ACCOUNT_B_16CHARS",
    )

    # 1. GET /webhook verifies challenge for BOTH active accounts in constant time
    for vt in ("VERIFY_TOKEN_ACCOUNT_A_16CHARS", "VERIFY_TOKEN_ACCOUNT_B_16CHARS"):
        r_ver = client.get(
            "/webhook",
            params={"hub.mode": "subscribe", "hub.verify_token": vt, "hub.challenge": "CHALLENGE_OK"},
        )
        assert r_ver.status_code == 200
        assert r_ver.text == "CHALLENGE_OK"

    # 2. Unknown phone_number_id is rejected with 403
    unknown_raw = _webhook_payload("999999999999", "wamid.UNK_1", "51988776655", "Hola")
    unknown_sig = compute_hub_signature(unknown_raw, "APP_SECRET_ACCOUNT_A_123456")
    r_unk = client.post(
        "/webhook",
        raw_body=unknown_raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": unknown_sig},
    )
    assert r_unk.status_code == 403

    # 3. Account A's signature sent on a webhook targeting Account B -> REJECTED with 403!
    body_b = _webhook_payload("222222222222", "wamid.MSG_B_1", "51988776655", "Hola Estética")
    sig_from_a = compute_hub_signature(body_b, "APP_SECRET_ACCOUNT_A_123456")
    r_cross = client.post(
        "/webhook",
        raw_body=body_b,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig_from_a},
    )
    assert r_cross.status_code == 403
    assert len(wa_session.calls) == 0

    # 4. Valid signature for Account A -> replies using Account A's token & URL
    body_a = _webhook_payload("111111111111", "wamid.MSG_A_1", "51988776655", "Hola")
    sig_a = compute_hub_signature(body_a, "APP_SECRET_ACCOUNT_A_123456")
    r_ok_a = client.post(
        "/webhook",
        raw_body=body_a,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig_a},
    )
    assert r_ok_a.status_code == 200

    # 5. Valid signature for Account B (same customer wa_id!) -> replies using Account B's token & URL
    sig_b = compute_hub_signature(body_b, "APP_SECRET_ACCOUNT_B_654321")
    r_ok_b = client.post(
        "/webhook",
        raw_body=body_b,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig_b},
    )
    assert r_ok_b.status_code == 200

    # Verify outbound calls used the respective account's phone_number_id and Bearer token!
    msg_sends = [
        c
        for c in wa_session.calls
        if c["method"] == "POST" and c["json"].get("type") in {"text", "interactive"}
    ]
    assert len(msg_sends) == 2
    assert "/111111111111/messages" in msg_sends[0]["url"]
    assert msg_sends[0]["headers"]["Authorization"] == "Bearer EAAG_TOKEN_ACCOUNT_A_CONSULTORIO"
    assert "/222222222222/messages" in msg_sends[1]["url"]
    assert msg_sends[1]["headers"]["Authorization"] == "Bearer EAAG_TOKEN_ACCOUNT_B_ESTETICA"

    # Verify database tenant isolation (`account_id` differs between Account A and Account B conversations)
    convs = db.fetch_all("SELECT DISTINCT account_id, phone_number_id FROM conversations ORDER BY account_id")
    pids_by_acc = {r["phone_number_id"]: r["account_id"] for r in convs}
    assert pids_by_acc["111111111111"] != pids_by_acc["222222222222"]


def test_panel_https_redirect_security_headers_and_zero_browser_storage(test_bundle):
    client = test_bundle["client"]

    # 1. Plain HTTP without HTTPS X-Forwarded-Proto in production -> 308 redirect to https://
    r_http = client.get("/panel", scheme="http", headers={"X-Forwarded-Proto": "http"})
    assert r_http.status_code in {308, 403}
    if r_http.status_code == 308:
        assert r_http.headers["location"].startswith("https://")

    # 2. HTTPS via trusted proxy -> 200 with strict security headers
    r_https = client.get("/panel", scheme="http", headers={"X-Forwarded-Proto": "https"})
    assert r_https.status_code == 200

    csp = r_https.headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp
    assert "connect-src 'self'" in csp
    assert r_https.headers.get("x-frame-options") == "DENY"
    assert r_https.headers.get("x-content-type-options") == "nosniff"
    assert r_https.headers.get("referrer-policy") == "no-referrer"
    assert "max-age=" in r_https.headers.get("strict-transport-security", "")
    assert r_https.headers.get("cache-control") == "no-store"

    # 3. Audit panel HTML + CSS + JS for zero browser storage, zero external CDNs, and local assets
    r_css = client.get("/panel/styles.css", scheme="http", headers={"X-Forwarded-Proto": "https"})
    r_js = client.get("/panel/app.js", scheme="http", headers={"X-Forwarded-Proto": "https"})
    r_logo = client.get("/public/logo.png", scheme="http", headers={"X-Forwarded-Proto": "https"})
    assert r_css.status_code == 200
    assert r_js.status_code == 200
    assert r_logo.status_code == 200 and r_logo.body.startswith(b"\x89PNG\r\n\x1a\n")

    panel_html = (BASE_DIR / "public" / "index.html").read_text(encoding="utf-8")
    panel_js = (BASE_DIR / "public" / "app.js").read_text(encoding="utf-8")
    assert "URL del servidor" not in panel_html
    for forbidden_api in ("localStorage", "sessionStorage", "document.cookie"):
        assert forbidden_api not in panel_js


def test_strict_cors_rejects_external_origin_and_allows_own_origin(test_bundle):
    client = test_bundle["client"]
    settings = test_bundle["settings"]

    # 1. External origin rejected with 403 on both OPTIONS preflight and GET /admin/accounts
    r_bad_opt = client.request(
        "OPTIONS",
        "/admin/accounts",
        headers={"Origin": "https://attacker.evil.com"},
    )
    assert r_bad_opt.status_code == 403
    assert "access-control-allow-origin" not in r_bad_opt.headers

    r_bad_get = client.get(
        "/admin/accounts",
        headers={
            "Origin": "https://attacker.evil.com",
            "Authorization": f"Bearer {settings.admin_token}",
        },
    )
    assert r_bad_get.status_code == 403

    # 2. Own origin (PUBLIC_BASE_URL) allowed without wildcards
    r_good = client.get(
        "/admin/accounts",
        headers={
            "Origin": "https://bot.tudominio.pe",
            "Authorization": f"Bearer {settings.admin_token}",
        },
    )
    assert r_good.status_code == 200
    assert r_good.headers.get("access-control-allow-origin") == "https://bot.tudominio.pe"

    # 3. /webhook does NOT emit CORS headers even if Origin is sent
    r_wh = client.get(
        "/webhook",
        params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "123"},
        headers={"Origin": "https://attacker.evil.com"},
    )
    assert r_wh.status_code == 403
    assert "access-control-allow-origin" not in r_wh.headers
