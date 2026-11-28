"""Tests verifying all HTML pages, assets, catalogs, and links work over both HTTP and file://."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from urllib.parse import urljoin, urlparse

from app.config import BASE_DIR
from app.main import create_app
from tests.conftest import AsgiTestClient


def _extract_local_refs(html: str) -> list[str]:
    refs: list[str] = []
    for match in re.finditer(r'(?:href|src)\s*=\s*"([^"]+)"', html, re.IGNORECASE):
        url = match.group(1).strip()
        if not url or url.startswith(("#", "http://", "https://", "mailto:", "tel:", "data:")):
            continue
        refs.append(url)
    return refs


def _build_ci_safe_catalogs_dir(tmp_path: Path) -> tuple[Path, set[str]]:
    """Create a catalogos/ fixture directory from catalogos/catalogs.json so CI passes without binary PDFs."""
    manifest_path = BASE_DIR / "catalogos" / "catalogs.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    cat_dir = tmp_path / "catalogos_fixture"
    cat_dir.mkdir(parents=True, exist_ok=True)
    (cat_dir / "catalogs.json").write_text(manifest_path.read_text(encoding="utf-8"), encoding="utf-8")

    expected_pdfs: set[str] = set()
    for entry in manifest.get("catalogs", []):
        fname = entry.get("filename", "")
        if fname:
            expected_pdfs.add(fname)
            (cat_dir / fname).write_bytes(b"%PDF-1.4\n% Pelitos CI test fixture\n%%EOF\n")
    return cat_dir, expected_pdfs


def test_root_paginas_panel_and_catalogos_routes_serve_correctly(tmp_path, test_settings, test_bundle):
    cat_dir, _ = _build_ci_safe_catalogs_dir(tmp_path)
    real_cfg = replace(test_settings, catalogs_dir=cat_dir)
    app = create_app(
        settings=real_cfg,
        db=test_bundle["db"],
        encryption=test_bundle["encryption"],
        account_service=test_bundle["account_service"],
        whatsapp_client=test_bundle["wa_client"],
        ai_agent=test_bundle["ai_agent"],
        catalog_service=test_bundle["catalog_service"],
        orchestrator=test_bundle["orchestrator"],
    )
    client = AsgiTestClient(app)

    # 1. Root / and /index.html serve the main landing page with strict security headers
    for path in ("/", "/index.html"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert "text/html" in resp.headers.get("content-type", "")
        assert "Pelitos Veterinaria" in resp.text
        assert "default-src 'self'" in resp.headers.get("content-security-policy", "")

    # 2. Panel is reachable at /panel, /panel/, and /public/index.html
    for panel_path in ("/panel", "/panel/"):
        p_resp = client.get(panel_path, scheme="http", headers={"X-Forwarded-Proto": "https"})
        assert p_resp.status_code == 200
        assert '<script src="/panel/app.js"></script>' in p_resp.text
        assert 'href="/panel/styles.css"' in p_resp.text

    pub_panel = client.get("/public/index.html", scheme="http", headers={"X-Forwarded-Proto": "https"})
    assert pub_panel.status_code == 200
    assert '<script src="app.js"></script>' in pub_panel.text

    # 3. All HTML pages and assets in paginas/ load with 200
    for path in (
        "/paginas/about.html",
        "/paginas/servicios.html",
        "/paginas/casos.html",
        "/paginas/contacto.html",
        "/paginas/styles.css",
        "/paginas/home.css",
        "/paginas/home.js",
        "/paginas/paginas.js",
    ):
        resp = client.get(path)
        assert resp.status_code == 200, f"Expected 200 for {path}, got {resp.status_code}"

    # 4. PDF catalogs serve as application/pdf, while catalogs.json and traversal are blocked
    pdf_resp = client.get("/catalogos/Catalogo_Servicios_Medicos_Pelitos_2026_corregido.pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers.get("content-type") == "application/pdf"
    assert pdf_resp.body.startswith(b"%PDF")

    json_resp = client.get("/catalogos/catalogs.json")
    assert json_resp.status_code == 403

    trav_resp = client.get("/paginas/..%2F.env")
    assert trav_resp.status_code in {403, 404}


def test_all_local_links_resolve_both_on_http_and_local_filesystem(tmp_path, test_settings, test_bundle):
    cat_dir, manifest_pdfs = _build_ci_safe_catalogs_dir(tmp_path)
    real_cfg = replace(test_settings, catalogs_dir=cat_dir)
    app = create_app(
        settings=real_cfg,
        db=test_bundle["db"],
        encryption=test_bundle["encryption"],
        account_service=test_bundle["account_service"],
        whatsapp_client=test_bundle["wa_client"],
        ai_agent=test_bundle["ai_agent"],
        catalog_service=test_bundle["catalog_service"],
        orchestrator=test_bundle["orchestrator"],
    )
    client = AsgiTestClient(app)

    pages: list[tuple[str, Path]] = [
        ("/", BASE_DIR / "index.html"),
        ("/paginas/about.html", BASE_DIR / "paginas" / "about.html"),
        ("/paginas/servicios.html", BASE_DIR / "paginas" / "servicios.html"),
        ("/paginas/casos.html", BASE_DIR / "paginas" / "casos.html"),
        ("/paginas/contacto.html", BASE_DIR / "paginas" / "contacto.html"),
        ("/public/index.html", BASE_DIR / "public" / "index.html"),
    ]

    checked_http: set[str] = set()
    base_resolved = BASE_DIR.resolve()
    catalogos_root = (BASE_DIR / "catalogos").resolve()

    for base_route, file_path in pages:
        html = file_path.read_text(encoding="utf-8")

        # Strict CSP compliance: zero inline styles or event handlers in any HTML file
        assert "<style" not in html.lower(), f"Inline <style> found in {file_path.name}"
        assert re.search(r"\bstyle\s*=", html, re.IGNORECASE) is None, (
            f"Inline style= attribute found in {file_path.name}"
        )
        assert re.search(r"\bon\w+\s*=", html, re.IGNORECASE) is None, (
            f"Inline event handler found in {file_path.name}"
        )

        for ref in _extract_local_refs(html):
            # Must be relative (never leading '/') so file:// local preview never navigates to C:/...
            assert not ref.startswith("/"), (
                f"Root-relative link '{ref}' in {file_path} breaks file:// preview"
            )

            # 1. Verify local filesystem resolution stays inside project root and exists
            fs_target = (file_path.parent / urlparse(ref).path).resolve()
            assert base_resolved in fs_target.parents, (
                f"Link '{ref}' in {file_path} escapes project root: {fs_target}"
            )
            if fs_target.parent == catalogos_root and fs_target.suffix.lower() == ".pdf":
                # Binary PDFs are gitignored in CI; ensure filename matches catalogos/catalogs.json
                assert fs_target.name in manifest_pdfs, (
                    f"PDF link '{ref}' in {file_path} is not registered in catalogos/catalogs.json"
                )
            else:
                assert fs_target.exists() and fs_target.is_file(), (
                    f"Broken filesystem link '{ref}' in {file_path} -> {fs_target}"
                )

            # 2. Verify HTTP resolution through ASGI app returns 200 OK
            resolved = urlparse(urljoin(f"https://bot.tudominio.pe{base_route}", ref)).path
            if resolved in checked_http:
                continue
            checked_http.add(resolved)
            resp = client.get(resolved, scheme="http", headers={"X-Forwarded-Proto": "https"})
            assert resp.status_code == 200, (
                f"Broken HTTP link '{ref}' (resolved '{resolved}') in {file_path.name}: HTTP {resp.status_code}"
            )


def test_unified_page_infrastructure_and_main_screen_pelitos_app():
    index_html = (BASE_DIR / "index.html").read_text(encoding="utf-8")

    # Main screen includes the 4 interactive Pelitos App modules
    for module in ("asistente", "agendar", "catalogos", "canales"):
        assert f'data-app-tab="{module}"' in index_html
        assert f'data-app-panel="{module}"' in index_html

    # Every public page shares the unified capsule header, theme toggle, mobile drawer, toast region, and 3-column footer
    public_pages = [
        BASE_DIR / "index.html",
        BASE_DIR / "paginas" / "about.html",
        BASE_DIR / "paginas" / "servicios.html",
        BASE_DIR / "paginas" / "casos.html",
        BASE_DIR / "paginas" / "contacto.html",
    ]
    for page in public_pages:
        html = page.read_text(encoding="utf-8")
        for token in (
            'class="capsule-header"',
            'id="btnThemeToggle"',
            'id="btnMobileMenu"',
            'id="mobileDrawer"',
            'id="toastRegion"',
            'id="btnBackTop"',
            'class="site-footer"',
            "data-clinic-status",
        ):
            assert token in html, f"Missing unified infrastructure token {token} in {page.name}"

        # Zero external CDN dependencies
        for cdn in ("https://fonts.", "https://cdnjs.", "https://cdn."):
            assert cdn not in html
