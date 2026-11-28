"""Tests for Fase 2 & Fase 3: Clean first-boot auto-secrets, 4-step Setup Wizard, /health version, drag-drop upload, export/import, and CSP/offline compliance."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from unittest.mock import patch

from app import __version__
from app.config import BASE_DIR, Settings
from app.main import create_app
from tests.conftest import AsgiTestClient


def test_clean_boot_from_env_example_autogenerates_secrets_and_completes_setup_wizard(tmp_path: Path):
    # Copy real .env.example into isolated clean directory and point DATA_DIR / DB / CATALOGS to tmp_path
    clean_env = tmp_path / ".env"
    example_text = (BASE_DIR / ".env.example").read_text(encoding="utf-8")
    data_dir = tmp_path / "data"
    cat_dir = tmp_path / "catalogos"
    cat_dir.mkdir(parents=True, exist_ok=True)
    (cat_dir / "catalogs.json").write_text('{"catalogs": []}\n', encoding="utf-8")

    custom_env = (
        example_text.replace("APP_ENV=production", "APP_ENV=development")
        .replace("PUBLIC_BASE_URL=https://bot.tudominio.pe", "PUBLIC_BASE_URL=http://localhost:8000")
        .replace(
            "DATABASE_URL=postgresql://whatsapp:whatsapp_secret@db:5432/whatsapp_bot",
            f"sqlite:///{(data_dir / 'clean_boot.db').as_posix()}",
        )
        .replace("DATA_DIR=./data", f"DATA_DIR={data_dir.as_posix()}")
        .replace("CATALOGS_DIR=./catalogos", f"CATALOGS_DIR={cat_dir.as_posix()}")
    )
    clean_env.write_text(custom_env, encoding="utf-8")

    # Clear process env overrides so Settings.from_env reads exclusively from clean_env
    clean_environ = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "ADMIN_TOKEN",
            "ADMIN_API_KEY",
            "ENCRYPTION_KEY",
            "APP_ENV",
            "NODE_ENV",
            "PUBLIC_BASE_URL",
            "DATABASE_URL",
            "DATA_DIR",
            "CATALOGS_DIR",
        }
    }
    with patch.dict(os.environ, clean_environ, clear=True):
        cfg = Settings.from_env(dotenv_path=clean_env)

    # Secrets were auto-generated in volume `data/.runtime_secrets.json`, NOT written into `.env`!
    assert len(cfg.admin_token) >= 32
    assert (data_dir / ".runtime_secrets.json").exists()
    assert "AUTO_GENERATE" in clean_env.read_text(encoding="utf-8")

    app = create_app(settings=cfg)
    client = AsgiTestClient(app)

    try:
        # 1. GET /health exposes version and business_name
        h_resp = client.get("/health", scheme="http")
        assert h_resp.status_code == 200
        assert h_resp.json()["version"] == __version__
        assert h_resp.json()["business_name"] == "Pelitos Veterinaria"

        # 2. GET /panel/meta signals first-use Setup Wizard active & Step 1 claimable
        meta_resp = client.get("/panel/meta", scheme="http")
        assert meta_resp.status_code == 200
        meta = meta_resp.json()
        assert meta["setup"]["needs_setup"] is True
        assert meta["setup"]["can_claim_admin"] is True

        # 3. Step 1: User sets their own 40-char admin key via POST /panel/setup-admin
        chosen_admin_key = "clave_administrador_clinica_pelitos_2026_segura"
        claim_resp = client.post(
            "/panel/setup-admin",
            raw_body=json.dumps({"admin_token": chosen_admin_key}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            scheme="http",
        )
        assert claim_resp.status_code == 200

        # 4. Second attempt to overwrite admin key without auth is strictly rejected with 403!
        hijack_resp = client.post(
            "/panel/setup-admin",
            raw_body=json.dumps({"admin_token": "otra_clave_atacante_de_mas_de_32_caracteres_xyz"}).encode(
                "utf-8"
            ),
            headers={"Content-Type": "application/json"},
            scheme="http",
        )
        assert hijack_resp.status_code == 403

        # 5. Chosen admin key immediately authenticates /admin/dashboard and /admin/setup-complete
        dash_resp = client.get(
            "/admin/dashboard",
            headers={"Authorization": f"Bearer {chosen_admin_key}"},
            scheme="http",
        )
        assert dash_resp.status_code == 200
        assert dash_resp.json()["webhook_health"] == "warning"  # 0 accounts connected yet

        fin_resp = client.post(
            "/admin/setup-complete",
            headers={"Authorization": f"Bearer {chosen_admin_key}"},
            scheme="http",
        )
        assert fin_resp.status_code == 200

        meta_after = client.get("/panel/meta", scheme="http").json()
        assert meta_after["setup"]["needs_setup"] is False
    finally:
        app.state.db.close()


def test_drag_and_drop_upload_and_secret_free_export_import(test_bundle):
    client = test_bundle["client"]
    settings = test_bundle["settings"]
    auth_hdr = {"Authorization": f"Bearer {settings.admin_token}"}

    # 1. Multipart drag-and-drop upload to POST /admin/catalogs/upload
    boundary = "----PelitosBoundary987654"
    pdf_bytes = b"%PDF-1.4 Catalogo Nuevo Pelitos Vacunacion 2026"
    multipart_body = (
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="catalog_id"\r\n\r\n'
            "servicios_medicos\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="caption"\r\n\r\n'
            "¡Nuevo catálogo médico actualizado!\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="Medico_Actualizado.pdf"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        ).encode()
        + pdf_bytes
        + f"\r\n--{boundary}--\r\n".encode()
    )

    up_resp = client.post(
        "/admin/catalogs/upload",
        raw_body=multipart_body,
        headers={
            **auth_hdr,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
    )
    assert up_resp.status_code == 200
    assert up_resp.json()["filename"] == "Medico_Actualizado.pdf"
    assert (settings.catalogs_dir / "Medico_Actualizado.pdf").exists()

    # 2. Export configuration and verify ZERO secrets are included
    exp_resp = client.get("/admin/export-config", headers=auth_hdr)
    assert exp_resp.status_code == 200
    exported_text = exp_resp.text
    for secret_val in (
        settings.admin_token,
        settings.encryption_key,
        settings.whatsapp_token,
        settings.whatsapp_app_secret,
        settings.whatsapp_verify_token,
    ):
        assert secret_val not in exported_text

    bundle = exp_resp.json()
    assert bundle["schema_version"] == 1
    assert any(c["filename"] == "Medico_Actualizado.pdf" for c in bundle["catalogs_manifest"])

    # 3. Clone/import modified branding for another branch
    bundle["branding"]["business_name"] = "Pelitos Sede Central"
    bundle["branding"]["brand_color"] = "#532073"
    imp_resp = client.post(
        "/admin/import-config",
        raw_body=json.dumps(bundle).encode("utf-8"),
        headers={**auth_hdr, "Content-Type": "application/json"},
    )
    assert imp_resp.status_code == 200
    assert client.get("/health").json()["business_name"] == "Pelitos Sede Central"


def test_panel_has_zero_inline_css_js_and_zero_external_cdn_links():
    html = (BASE_DIR / "public" / "index.html").read_text(encoding="utf-8")
    css = (BASE_DIR / "public" / "styles.css").read_text(encoding="utf-8")
    js = (BASE_DIR / "public" / "app.js").read_text(encoding="utf-8")

    # Zero inline <style>, style="...", or inline event attributes
    assert "<style" not in html.lower()
    assert re.search(r"\bstyle\s*=", html, re.IGNORECASE) is None
    assert re.search(r"\bon\w+\s*=", html, re.IGNORECASE) is None

    # Only external script allowed is local app.js (rewritten to /panel/app.js when served at /panel)
    scripts = re.findall(r"<script[^>]*>", html, re.IGNORECASE)
    assert scripts == ['<script src="app.js">']

    # Zero external http(s) CDN URLs in HTML, CSS, or JS
    for content in (html, css, js):
        assert "https://fonts." not in content
        assert "https://cdnjs." not in content
        assert "https://cdn." not in content
