"""Tests for Pelitos catalog detection (typo tolerance & interactive list), sync/cleanup, hash/expiry re-upload, and document sending."""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from app.models.domain import InboundMessage
from tests.conftest import FakeHttpResponse


def test_typo_tolerant_catalog_detection_and_interactive_ids(test_bundle):
    cat_service = test_bundle["catalog_service"]

    # 1. Misspelled requests resolve to the right catalog
    m_estetica = cat_service.match_catalog_request("Hola pasame el katalogo de estetika y bano porfa")
    assert m_estetica.is_catalog_request is True
    assert m_estetica.matched_catalog is not None
    assert m_estetica.matched_catalog.id == "estetica"

    m_medicos = cat_service.match_catalog_request("tienen catlogo de servicos medikos o bakunas?")
    assert m_medicos.is_catalog_request is True
    assert m_medicos.matched_catalog is not None
    assert m_medicos.matched_catalog.id == "servicios_medicos"

    m_petshop = cat_service.match_catalog_request("mandame el catalgo de pechop y comida")
    assert m_petshop.is_catalog_request is True
    assert m_petshop.matched_catalog is not None
    assert m_petshop.matched_catalog.id == "petshop"

    m_qr = cat_service.match_catalog_request("me envias el documento qr y catalogos generales")
    assert m_qr.is_catalog_request is True
    assert m_qr.matched_catalog is not None
    assert m_qr.matched_catalog.id == "qr_generales"

    # 2. Ambiguous catalog request returns None for matched_catalog + all 4 options
    m_ambiguous = cat_service.match_catalog_request("Hola, me pasas tu katalogo?")
    assert m_ambiguous.is_catalog_request is True
    assert m_ambiguous.matched_catalog is None
    assert len(m_ambiguous.candidates) == 4

    # 3. Interactive list selection resolves cleanly
    m_interactive = cat_service.match_catalog_request("Catálogo Petshop", interactive_id="catalog:petshop")
    assert m_interactive.is_catalog_request is True
    assert m_interactive.matched_catalog is not None
    assert m_interactive.matched_catalog.id == "petshop"


def test_ambiguous_catalog_sends_4_option_list_then_document_and_followup(test_bundle):
    orchestrator = test_bundle["orchestrator"]
    wa_session = test_bundle["wa_session"]
    monday_morning = datetime(2026, 11, 23, 10, 30, tzinfo=ZoneInfo("America/Lima"))

    # Turn 1: Customer asks generically for a catalog -> bot sends 4-option interactive list
    res_list = orchestrator.handle_inbound_message(
        InboundMessage(
            wa_message_id="wamid.CAT_TURN_1",
            wa_id="51977665544",
            phone_number_id="109876543210",
            profile_name="Valeria",
            message_type="text",
            text="Hola! Me podrías enviar el catálogo por favor?",
        ),
        now=monday_morning,
    )
    assert res_list["catalog_action"] == "list_sent"

    list_calls = [
        c
        for c in wa_session.calls
        if c["json"].get("type") == "interactive" and c["json"]["interactive"].get("type") == "list"
    ]
    assert len(list_calls) == 1
    rows = list_calls[0]["json"]["interactive"]["action"]["sections"][0]["rows"]
    assert len(rows) == 4
    assert {r["id"] for r in rows} == {
        "catalog:servicios_medicos",
        "catalog:petshop",
        "catalog:estetica",
        "catalog:qr_generales",
    }

    # Turn 2: Customer picks Estética from the list -> bot uploads & sends document + follow-up question
    res_doc = orchestrator.handle_inbound_message(
        InboundMessage(
            wa_message_id="wamid.CAT_TURN_2",
            wa_id="51977665544",
            phone_number_id="109876543210",
            profile_name="Valeria",
            message_type="interactive",
            text="Catálogo Estética",
            interactive_id="catalog:estetica",
        ),
        now=monday_morning,
    )
    assert res_doc["catalog_action"] == "document_sent"
    assert res_doc["catalog_id"] == "estetica"

    doc_calls = [c for c in wa_session.calls if c["json"].get("type") == "document"]
    assert len(doc_calls) == 1
    assert doc_calls[0]["json"]["document"]["filename"] == "estetica.pdf"
    assert "Estética" in doc_calls[0]["json"]["document"]["caption"]

    # Verify follow-up asks about cita, cotización, or hablar con un asesor
    reply_lower = res_doc["reply_text"].lower()
    assert "cita" in reply_lower
    assert "cotización" in reply_lower
    assert "asesor" in reply_lower


def test_admin_sync_catalogs_purges_old_data_deletes_orphans_and_reports_changes(test_bundle):
    client = test_bundle["client"]
    settings = test_bundle["settings"]
    wa_session = test_bundle["wa_session"]
    cat_dir = settings.catalogs_dir

    # Unauthorized request must fail with 401
    unauth = client.post("/admin/sync-catalogs", headers={"Authorization": "Bearer wrong_token"})
    assert unauth.status_code == 401

    # 1. First sync: all 4 catalogs are reported as 'added'
    sync1 = client.post(
        "/admin/sync-catalogs",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )
    assert sync1.status_code == 200
    report1 = sync1.json()
    assert len(report1["added"]) == 4
    assert report1["changed"] == []
    assert report1["deleted"] == []

    # 2. Mutate folder:
    # - Modify estetica.pdf (hash change -> 'changed')
    # - Leave petshop.pdf & servicios_medicos.pdf untouched ('reuploaded')
    # - Remove qr_generales from catalogs.json ('deleted') and leave its file on disk + an extra orphan file ('orphan_files_removed')
    # - Add a new catalog 'campana_navidad' (.docx) ('added')
    (cat_dir / "estetica.pdf").write_bytes(b"%PDF-1.4 Pelitos Estetica VERSION 2 ACTUALIZADA")
    (cat_dir / "archivo_viejo_huerfano.pdf").write_bytes(b"%PDF-1.4 Huerfano")
    (cat_dir / "campana_navidad.docx").write_bytes(b"PK\x03\x04 Campana Navidad Pelitos")

    manifest_path = cat_dir / "catalogs.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["catalogs"] = [c for c in manifest["catalogs"] if c["id"] != "qr_generales"]
    manifest["catalogs"].append(
        {
            "id": "campana_navidad",
            "visible_name": "Catálogo Campaña Navidad",
            "keywords": ["navidad", "campana"],
            "filename": "campana_navidad.docx",
            "caption": "¡Catálogo navideño Pelitos!",
        }
    )
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # Run second sync
    sync2 = client.post(
        "/admin/sync-catalogs",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )
    assert sync2.status_code == 200
    report2 = sync2.json()

    assert report2["purged_previous_records"] == 4
    assert [x["id"] for x in report2["added"]] == ["campana_navidad"]
    assert [x["id"] for x in report2["changed"]] == ["estetica"]
    assert sorted(x["id"] for x in report2["reuploaded"]) == ["petshop", "servicios_medicos"]
    assert report2["deleted"] == ["qr_generales"]
    assert sorted(report2["orphan_files_removed"]) == ["archivo_viejo_huerfano.pdf", "qr_generales.docx"]
    assert not (cat_dir / "archivo_viejo_huerfano.pdf").exists()

    # Verify old Meta media_ids were revoked via DELETE
    delete_calls = [c for c in wa_session.calls if c["method"] == "DELETE"]
    assert len(delete_calls) == 4


def test_runtime_hash_change_and_expired_media_id_reupload_automatically(test_bundle):
    cat_service = test_bundle["catalog_service"]
    wa_session = test_bundle["wa_session"]
    cat_dir = test_bundle["settings"].catalogs_dir

    medicos_cat = next(c for c in cat_service.load_catalog_definitions() if c.id == "servicios_medicos")

    # 1st send: uploads file once -> MEDIA_ID_1
    cat_service.send_catalog_document(to="51987654321", catalog=medicos_cat)
    uploads_after_1 = [c for c in wa_session.calls if c["url"].endswith("/media")]
    assert len(uploads_after_1) == 1

    # 2nd send with identical file: uses cached media_id -> still 1 upload!
    cat_service.send_catalog_document(to="51987654321", catalog=medicos_cat)
    uploads_after_2 = [c for c in wa_session.calls if c["url"].endswith("/media")]
    assert len(uploads_after_2) == 1

    # 3rd send after file bytes change on disk -> SHA-256 mismatch triggers automatic re-upload!
    (cat_dir / "servicios_medicos.pdf").write_bytes(b"%PDF-1.4 Servicios Medicos Actualizado Nuevo Precio")
    cat_service.send_catalog_document(to="51987654321", catalog=medicos_cat)
    uploads_after_3 = [c for c in wa_session.calls if c["url"].endswith("/media")]
    assert len(uploads_after_3) == 2

    # 4th send when Meta rejects cached media_id as expired (HTTP 400): re-uploads and retries document send!
    wa_session.queued_responses = [
        FakeHttpResponse(400, {"error": {"message": "Media ID has expired"}}),
        FakeHttpResponse(200, {"id": "MEDIA_ID_FRESH_RECOVERED"}),
        FakeHttpResponse(200, {"messages": [{"id": "wamid.DOC_RECOVERED"}]}),
    ]
    recovered = cat_service.send_catalog_document(to="51987654321", catalog=medicos_cat)
    assert recovered["media_id"] == "MEDIA_ID_FRESH_RECOVERED"
    assert recovered["messages"][0]["id"] == "wamid.DOC_RECOVERED"


def test_missing_catalog_file_apologizes_and_offers_human_advisor(test_bundle):
    orchestrator = test_bundle["orchestrator"]
    cat_dir = test_bundle["settings"].catalogs_dir
    monday_morning = datetime(2026, 11, 23, 14, 0, tzinfo=ZoneInfo("America/Lima"))

    # Remove physical file to simulate missing catalog
    (cat_dir / "petshop.pdf").unlink()

    res = orchestrator.handle_inbound_message(
        InboundMessage(
            wa_message_id="wamid.MISSING_CAT_01",
            wa_id="51922334455",
            phone_number_id="109876543210",
            profile_name="Jorge",
            message_type="text",
            text="Pásame el catálogo petshop por favor",
        ),
        now=monday_morning,
    )

    assert res["catalog_action"] == "delivery_failed_apology"
    assert "disculpa" in res["reply_text"].lower()
    assert "asesor" in res["reply_text"].lower()


def test_dashboard_panel_and_admin_catalogs_endpoints(test_bundle):
    client = test_bundle["client"]
    settings = test_bundle["settings"]

    # 1. GET /panel serves CSP-compliant public/index.html
    panel_resp = client.get("/panel")
    assert panel_resp.status_code == 200
    assert "Pelitos Veterinaria" in panel_resp.text

    # 2. Protected /admin/catalogs returns the 4 Pelitos catalogs
    cats_resp = client.get(
        "/admin/catalogs",
        headers={"Authorization": f"Bearer {settings.admin_token}"},
    )
    assert cats_resp.status_code == 200
    assert len(cats_resp.json()["catalogs"]) == 4
