"""Protected `/admin/*` endpoints for accounts, catalogs, drag-drop upload, metrics, simulation, and secret-free export/import."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import anyio
import jsonschema
from starlette.datastructures import UploadFile
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app import __version__
from app.bootstrap_secrets import HEX_COLOR_RE, AuthTokenHolder, RuntimeVault
from app.config import Settings
from app.crypto import timing_safe_equal
from app.db.repository import ConversationRepository
from app.logging_config import get_recent_sanitized_issues, mask_phone
from app.middleware import SlidingWindowRateLimiter, get_client_ip
from app.services.account_service import AccountService, validate_account_payload
from app.services.ai_agent import AIAgentService
from app.services.catalog_service import (
    ALLOWED_DOCUMENT_EXTENSIONS,
    MAX_CATALOG_SIZE_BYTES,
    CatalogService,
    compute_file_sha256,
)
from app.services.knowledge_base import KnowledgeBaseService
from app.services.retry import ExternalServiceError
from app.services.whatsapp_client import WhatsAppClient

E164_DIGITS_ONLY_RE = re.compile(r"^[1-9]\d{7,14}$")
DIGITS_ID_RE = re.compile(r"^\d{5,32}$")
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]")

IMPORT_CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["schema_version", "branding", "catalogs_manifest"],
    "properties": {
        "schema_version": {"type": "integer", "enum": [1]},
        "branding": {
            "type": "object",
            "properties": {
                "business_name": {"type": "string", "minLength": 1, "maxLength": 80},
                "brand_color": {"type": "string"},
                "hours_schedule": {"type": "string", "maxLength": 120},
            },
        },
        "knowledge_base_markdown": {"type": "string", "maxLength": 100000},
        "system_prompt_markdown": {"type": "string", "maxLength": 50000},
        "catalogs_manifest": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "visible_name", "filename", "caption"],
                "properties": {
                    "id": {"type": "string", "minLength": 1, "maxLength": 64},
                    "visible_name": {"type": "string", "minLength": 1, "maxLength": 160},
                    "filename": {"type": "string", "minLength": 1, "maxLength": 240},
                    "caption": {"type": "string", "maxLength": 1024},
                    "keywords": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}


class AdminRateLimiters:
    """Per-IP rate limiters required for `/admin/*` endpoints."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.failed_auth = SlidingWindowRateLimiter(max_events=5, window_seconds=900.0, clock=clock)
        self.general_admin = SlidingWindowRateLimiter(max_events=30, window_seconds=60.0, clock=clock)
        self.test_message = SlidingWindowRateLimiter(max_events=5, window_seconds=60.0, clock=clock)


def _extract_bearer_token(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization", "")
    if not auth_header or not auth_header.lower().startswith("bearer "):
        return None
    token = auth_header[7:].strip()
    return token if token else None


def build_admin_handlers(
    settings: Settings,
    auth_holder: AuthTokenHolder,
    vault: RuntimeVault,
    repository: ConversationRepository,
    whatsapp_client: WhatsAppClient,
    account_service: AccountService,
    catalog_service: CatalogService,
    ai_agent: AIAgentService,
    kb_service: KnowledgeBaseService,
    logger: logging.Logger,
    rate_limiters: AdminRateLimiters | None = None,
):
    """Build hardened `/admin/*` route handlers."""
    limiters = rate_limiters or AdminRateLimiters()

    def _guard_admin_request(request: Request) -> Response | None:
        client_ip = get_client_ip(request, settings.trust_proxy)

        not_locked, lock_retry = limiters.failed_auth.check(client_ip)
        if not not_locked:
            return JSONResponse(
                {"ok": False, "error": "Demasiados intentos fallidos. Intenta más tarde."},
                status_code=429,
                headers={"Retry-After": str(lock_retry)},
            )

        allowed_general, gen_retry = limiters.general_admin.allow(client_ip)
        if not allowed_general:
            return JSONResponse(
                {"ok": False, "error": "Límite de peticiones excedido."},
                status_code=429,
                headers={"Retry-After": str(gen_retry)},
            )

        provided_token = _extract_bearer_token(request)
        if not provided_token or not timing_safe_equal(provided_token, auth_holder.get()):
            limiters.failed_auth.record_event(client_ip)
            logger.warning(
                "Intento de autenticación fallido en endpoint administrativo.",
                extra={
                    "event": "admin_auth_failed",
                    "context": {
                        "ip": client_ip,
                        "path": request.url.path,
                        "method": request.method,
                    },
                },
            )
            return JSONResponse({"ok": False, "error": "No autorizado."}, status_code=401)

        return None

    async def dashboard_stats_endpoint(request: Request) -> Response:
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        def _collect():
            tz = ZoneInfo(settings.business_timezone)
            now_local = datetime.now(tz)
            start_of_day_utc = now_local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
            db_ok = repository.ping()
            metrics = repository.get_dashboard_metrics(start_of_day_utc.isoformat())
            issues = get_recent_sanitized_issues()[:8]
            branding = vault.get_branding_overrides()

            if not db_ok:
                webhook_health = "error"
            elif metrics["active_accounts"] == 0:
                webhook_health = "warning"
            else:
                webhook_health = "healthy"

            return {
                "ok": True,
                "version": __version__,
                "business_name": branding.get("business_name") or settings.business_name,
                "brand_color": branding.get("brand_color") or settings.brand_color,
                "bot_active": metrics["active_accounts"] > 0 and db_ok,
                "webhook_health": webhook_health,
                "webhook_url": f"{settings.public_base_url.rstrip('/')}/webhook",
                "metrics": metrics,
                "recent_errors": issues,
            }

        data = await anyio.to_thread.run_sync(_collect)
        return JSONResponse(data, status_code=200)

    async def upsert_config_endpoint(request: Request) -> Response:
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        try:
            raw_text = (await request.body()).decode("utf-8")
            body = json.loads(raw_text) if raw_text.strip() else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse({"ok": False, "error": "Cuerpo JSON inválido."}, status_code=400)

        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "Se esperaba un objeto JSON."}, status_code=400)

        cleaned, field_errors = validate_account_payload(body)
        if field_errors:
            return JSONResponse({"ok": False, "errors": field_errors}, status_code=400)

        try:
            await anyio.to_thread.run_sync(
                whatsapp_client.verify_phone_credentials,
                cleaned["phone_number_id"],
                cleaned["access_token"],
            )
        except ExternalServiceError:
            logger.warning(
                "Rechazada configuración de cuenta: verificación en Meta Graph API falló.",
                extra={
                    "event": "admin_config_graph_verify_failed",
                    "context": {"phone_number_id": cleaned["phone_number_id"]},
                },
            )
            return JSONResponse(
                {
                    "ok": False,
                    "error": "No se pudo verificar la cuenta en Meta Graph API: token inválido, sin permisos o ID incorrecto.",
                },
                status_code=400,
            )

        saved = await anyio.to_thread.run_sync(
            account_service.upsert_account,
            cleaned["phone"],
            cleaned["phone_number_id"],
            cleaned["waba_id"],
            cleaned["access_token"],
            cleaned["app_secret"],
            cleaned["verify_token"],
        )
        return JSONResponse(saved, status_code=200)

    async def list_accounts_endpoint(request: Request) -> Response:
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        accounts = await anyio.to_thread.run_sync(account_service.list_accounts_public)
        return JSONResponse({"ok": True, "accounts": accounts}, status_code=200)

    async def delete_account_endpoint(request: Request) -> Response:
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        phone_number_id = str(request.path_params.get("phone_number_id") or "").strip()
        if not DIGITS_ID_RE.match(phone_number_id):
            return JSONResponse({"ok": False, "error": "phone_number_id inválido."}, status_code=400)

        updated = await anyio.to_thread.run_sync(account_service.deactivate_account, phone_number_id)
        if updated is None:
            return JSONResponse({"ok": False, "error": "Cuenta no encontrada."}, status_code=404)

        return JSONResponse(
            {
                "ok": True,
                "phone_number_id": updated["phone_number_id"],
                "phone_masked": updated["phone_masked"],
                "status": updated["status"],
            },
            status_code=200,
        )

    async def send_test_message_endpoint(request: Request) -> Response:
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        client_ip = get_client_ip(request, settings.trust_proxy)
        allowed_test, retry_after = limiters.test_message.allow(client_ip)
        if not allowed_test:
            return JSONResponse(
                {"ok": False, "error": "Límite de mensajes de prueba excedido (máx. 5 por minuto)."},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )

        try:
            raw_text = (await request.body()).decode("utf-8")
            body = json.loads(raw_text) if raw_text.strip() else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse({"ok": False, "error": "Cuerpo JSON inválido."}, status_code=400)

        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "Se esperaba un objeto JSON."}, status_code=400)

        to = str(body.get("to") or "").strip()
        if not E164_DIGITS_ONLY_RE.match(to):
            return JSONResponse(
                {
                    "ok": False,
                    "errors": {
                        "to": "Debe estar en formato E.164 de solo dígitos sin '+' ni espacios (ej. 51927301122)."
                    },
                },
                status_code=400,
            )

        requested_pid = str(body.get("phone_number_id") or "").strip()
        if requested_pid and not DIGITS_ID_RE.match(requested_pid):
            return JSONResponse(
                {"ok": False, "errors": {"phone_number_id": "Debe contener solo dígitos."}},
                status_code=400,
            )

        def _resolve_and_send():
            if requested_pid:
                target_acc = account_service.get_active_account(requested_pid)
                if target_acc is None:
                    return None, "La cuenta indicada no existe o está inactiva."
            else:
                active_list = account_service.list_active_accounts_decrypted()
                if not active_list:
                    return None, "No hay ninguna cuenta activa configurada."
                if len(active_list) > 1:
                    return None, "Hay varias cuentas activas; especifica phone_number_id."
                target_acc = active_list[0]

            bound_client = whatsapp_client.for_account(target_acc)
            branding = vault.get_branding_overrides()
            b_name = branding.get("business_name") or settings.business_name
            bound_client.send_text_message(
                to=to,
                body=f"🐾 Mensaje de prueba oficial — {b_name} conectado correctamente a WhatsApp Cloud API.",
            )
            return target_acc, None

        try:
            acc, err_msg = await anyio.to_thread.run_sync(_resolve_and_send)
        except ExternalServiceError:
            return JSONResponse(
                {"ok": False, "error": "No se pudo enviar el mensaje de prueba mediante Meta Cloud API."},
                status_code=502,
            )

        if err_msg or acc is None:
            return JSONResponse({"ok": False, "error": err_msg}, status_code=400)

        return JSONResponse(
            {
                "ok": True,
                "phone_number_id": acc.phone_number_id,
                "to_masked": mask_phone(to),
                "status": "sent",
            },
            status_code=200,
        )

    async def sync_catalogs_endpoint(request: Request) -> Response:
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        raw_bytes = await request.body()
        requested_pid = ""
        if raw_bytes.strip():
            try:
                parsed = json.loads(raw_bytes.decode("utf-8"))
                if isinstance(parsed, dict):
                    requested_pid = str(parsed.get("phone_number_id") or "").strip()
            except (UnicodeDecodeError, json.JSONDecodeError):
                return JSONResponse({"ok": False, "error": "Cuerpo JSON inválido."}, status_code=400)

        def _run_sync():
            if requested_pid:
                acc = account_service.get_active_account(requested_pid)
                if acc is None:
                    return None
                return catalog_service.sync_catalogs(accounts=[acc], remove_orphans=True)
            active_accounts = account_service.list_active_accounts_decrypted()
            return catalog_service.sync_catalogs(accounts=active_accounts, remove_orphans=True)

        report = await anyio.to_thread.run_sync(_run_sync)
        if report is None:
            return JSONResponse(
                {"ok": False, "error": "La cuenta especificada no existe o está inactiva."},
                status_code=400,
            )
        return JSONResponse(report, status_code=200)

    async def list_catalogs_admin_endpoint(request: Request) -> Response:
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        def _gather():
            defs = catalog_service.load_catalog_definitions()
            active_accs = account_service.list_active_accounts_decrypted()
            primary_acc_id = active_accs[0].id if active_accs else None
            synced_rows = {
                str(r["catalog_id"]): r for r in repository.list_catalog_items(account_id=primary_acc_id)
            }
            items = []
            for cat in defs:
                file_path = catalog_service.catalogs_dir / cat.filename
                exists = file_path.exists() and file_path.is_file()
                stat = file_path.stat() if exists else None
                size_bytes = stat.st_size if stat else 0
                mod_iso = datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat() if stat else None
                synced_row = synced_rows.get(cat.id)
                is_synced = False
                if exists and synced_row and synced_row.get("media_id"):
                    current_sha = compute_file_sha256(file_path)
                    is_synced = synced_row.get("sha256_hash") == current_sha

                items.append(
                    {
                        "id": cat.id,
                        "visible_name": cat.visible_name,
                        "filename": cat.filename,
                        "caption": cat.caption,
                        "keywords": cat.keywords,
                        "file_exists": exists,
                        "size_mb": round(size_bytes / (1024 * 1024), 2) if exists else 0.0,
                        "modified_at": mod_iso,
                        "upload_status": "synced" if is_synced else ("pending" if exists else "missing"),
                    }
                )
            return items

        catalogs = await anyio.to_thread.run_sync(_gather)
        return JSONResponse({"ok": True, "catalogs": catalogs}, status_code=200)

    async def upload_catalog_file_endpoint(request: Request) -> Response:
        """Accept drag-and-drop PDF/DOC/DOCX upload into `CATALOGS_DIR` and update `catalogs.json`."""
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        try:
            form = await request.form()
        except Exception:
            return JSONResponse({"ok": False, "error": "Formulario multipart inválido."}, status_code=400)

        upload = form.get("file")
        if not isinstance(upload, UploadFile) or not upload.filename:
            return JSONResponse(
                {"ok": False, "error": "Debes adjuntar un archivo PDF, DOC o DOCX."}, status_code=400
            )

        raw_name = Path(upload.filename.replace("\\", "/")).name
        safe_filename = SAFE_FILENAME_RE.sub("_", raw_name)
        ext = Path(safe_filename).suffix.lower()
        if ext not in ALLOWED_DOCUMENT_EXTENSIONS:
            return JSONResponse(
                {"ok": False, "error": "Formato no permitido. Usa únicamente archivos PDF, DOC o DOCX."},
                status_code=400,
            )

        content = await upload.read()
        if not content:
            return JSONResponse({"ok": False, "error": "El archivo subido está vacío."}, status_code=400)
        if len(content) > MAX_CATALOG_SIZE_BYTES:
            return JSONResponse(
                {"ok": False, "error": "El archivo supera el tamaño máximo permitido de 100 MB."},
                status_code=400,
            )

        requested_id = SAFE_FILENAME_RE.sub("_", str(form.get("catalog_id") or "").strip()).strip("_").lower()
        visible_name = str(form.get("visible_name") or "").strip()
        caption = str(form.get("caption") or "").strip()
        keywords_raw = str(form.get("keywords") or "").strip()

        def _save_file_and_manifest() -> dict[str, Any]:
            catalog_service.catalogs_dir.mkdir(parents=True, exist_ok=True)
            dest = (catalog_service.catalogs_dir / safe_filename).resolve()
            if dest.parent != catalog_service.catalogs_dir.resolve():
                raise ValueError("Nombre de archivo inválido.")
            dest.write_bytes(content)

            manifest_path = catalog_service.manifest_path
            if manifest_path.exists():
                manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
                entries = (
                    manifest_data.get("catalogs", []) if isinstance(manifest_data, dict) else manifest_data
                )
            else:
                entries = []

            cat_id = (
                requested_id or SAFE_FILENAME_RE.sub("_", Path(safe_filename).stem).lower()[:48] or "catalogo"
            )
            keywords_list = [k.strip() for k in keywords_raw.split(",") if k.strip()]

            matched_entry = None
            for item in entries:
                if isinstance(item, dict) and (
                    item.get("id") == cat_id or item.get("filename") == safe_filename
                ):
                    matched_entry = item
                    break

            if matched_entry is not None:
                matched_entry["filename"] = safe_filename
                if visible_name:
                    matched_entry["visible_name"] = visible_name
                if caption:
                    matched_entry["caption"] = caption
                if keywords_list:
                    matched_entry["keywords"] = keywords_list
                cat_id = str(matched_entry["id"])
            else:
                label = visible_name or Path(safe_filename).stem.replace("_", " ").title()
                entries.append(
                    {
                        "id": cat_id,
                        "visible_name": label,
                        "keywords": keywords_list or [cat_id.replace("_", " ")],
                        "filename": safe_filename,
                        "caption": caption or f"¡Aquí tienes nuestro {label}!",
                    }
                )

            manifest_path.write_text(
                json.dumps({"catalogs": entries}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return {
                "ok": True,
                "catalog_id": cat_id,
                "filename": safe_filename,
                "size_mb": round(len(content) / (1024 * 1024), 2),
            }

        saved_meta = await anyio.to_thread.run_sync(_save_file_and_manifest)
        return JSONResponse(saved_meta, status_code=200)

    async def simulate_bot_endpoint(request: Request) -> Response:
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        try:
            body = json.loads((await request.body()).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse({"ok": False, "error": "JSON inválido."}, status_code=400)

        text = str(body.get("text") or "").strip() if isinstance(body, dict) else ""
        if not text:
            return JSONResponse({"ok": False, "error": "Escribe un mensaje para probar."}, status_code=400)

        def _simulate():
            within_hours = kb_service.is_within_business_hours()
            cat_match = catalog_service.match_catalog_request(user_text=text)
            if cat_match.is_catalog_request:
                if cat_match.matched_catalog is None:
                    return {
                        "ok": True,
                        "mode": "catalog_list",
                        "intent": "información",
                        "confidence": 0.95,
                        "reply_text": "¡Con gusto! Selecciona cuál de nuestros catálogos oficiales deseas recibir:",
                        "options": [c.visible_name for c in cat_match.candidates],
                    }
                cat = cat_match.matched_catalog
                return {
                    "ok": True,
                    "mode": "catalog_document",
                    "intent": "información",
                    "confidence": 0.98,
                    "document_name": cat.visible_name,
                    "filename": cat.filename,
                    "caption": cat.caption,
                    "reply_text": "¿Te gustaría agendar una cita, solicitar una cotización o hablar con un asesor?",
                    "options": ["Agendar cita", "Cotizar", "Hablar con asesor"],
                }

            decision = ai_agent.analyze_and_respond(
                user_text=text,
                message_type="text",
                media_metadata={},
                conversation_history=[],
                collected_fields={},
                is_within_hours=within_hours,
            )
            return {
                "ok": True,
                "mode": "ai_reply",
                "intent": decision.intent.value,
                "confidence": decision.confidence,
                "escalated": decision.requires_escalation,
                "reply_text": decision.reply_text,
                "options": decision.suggested_buttons,
            }

        res = await anyio.to_thread.run_sync(_simulate)
        return JSONResponse(res, status_code=200)

    async def export_config_endpoint(request: Request) -> Response:
        """Export portable business configuration WITHOUT any secrets or tokens."""
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        def _build_export() -> dict[str, Any]:
            branding = vault.get_branding_overrides()
            kb_md = (
                settings.knowledge_base_path.read_text(encoding="utf-8")
                if settings.knowledge_base_path.exists()
                else ""
            )
            sp_md = (
                settings.system_prompt_path.read_text(encoding="utf-8")
                if settings.system_prompt_path.exists()
                else ""
            )
            defs = catalog_service.load_catalog_definitions()
            return {
                "schema_version": 1,
                "app_version": __version__,
                "exported_at": datetime.now(UTC).isoformat(),
                "branding": {
                    "business_name": branding.get("business_name") or settings.business_name,
                    "brand_color": branding.get("brand_color") or settings.brand_color,
                    "hours_schedule": branding.get("hours_schedule") or settings.business_hours_schedule,
                    "timezone": settings.business_timezone,
                },
                "templates": {
                    "confirmation_template_name": settings.confirmation_template_name,
                    "followup_template_name": settings.followup_template_name,
                    "language_code": settings.template_language_code,
                },
                "knowledge_base_markdown": kb_md,
                "system_prompt_markdown": sp_md,
                "catalogs_manifest": [
                    {
                        "id": d.id,
                        "visible_name": d.visible_name,
                        "filename": d.filename,
                        "caption": d.caption,
                        "keywords": d.keywords,
                    }
                    for d in defs
                ],
            }

        bundle = await anyio.to_thread.run_sync(_build_export)
        return JSONResponse(bundle, status_code=200)

    async def import_config_endpoint(request: Request) -> Response:
        """Import a secret-free configuration bundle to clone the bot for another clinic/business."""
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        try:
            body = json.loads((await request.body()).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse({"ok": False, "error": "Archivo JSON inválido."}, status_code=400)

        try:
            jsonschema.validate(instance=body, schema=IMPORT_CONFIG_SCHEMA)
        except jsonschema.ValidationError:
            return JSONResponse(
                {"ok": False, "error": "El archivo de configuración no cumple el formato esperado."},
                status_code=400,
            )

        branding_in = body.get("branding") or {}
        color_in = branding_in.get("brand_color")
        if color_in and not HEX_COLOR_RE.match(str(color_in).strip()):
            return JSONResponse(
                {"ok": False, "error": "brand_color debe ser un color hexadecimal válido (ej. #6A2C91)."},
                status_code=400,
            )

        manifest_in = body.get("catalogs_manifest") or []
        sanitized_manifest = []
        for entry in manifest_in:
            raw_fname = str(entry["filename"]).replace("\\", "/")
            if Path(raw_fname).name != raw_fname:
                return JSONResponse(
                    {"ok": False, "error": "Nombre de archivo de catálogo inválido."},
                    status_code=400,
                )
            sanitized_manifest.append(
                {
                    "id": SAFE_FILENAME_RE.sub("_", str(entry["id"])).lower(),
                    "visible_name": str(entry["visible_name"]).strip(),
                    "filename": raw_fname,
                    "caption": str(entry["caption"]).strip(),
                    "keywords": [str(k).strip() for k in (entry.get("keywords") or []) if str(k).strip()],
                }
            )

        def _apply_import() -> dict[str, str]:
            saved_branding = vault.save_branding_overrides(
                business_name=branding_in.get("business_name"),
                brand_color=color_in,
                hours_schedule=branding_in.get("hours_schedule"),
            )
            if (
                isinstance(body.get("knowledge_base_markdown"), str)
                and body["knowledge_base_markdown"].strip()
            ):
                settings.knowledge_base_path.parent.mkdir(parents=True, exist_ok=True)
                settings.knowledge_base_path.write_text(body["knowledge_base_markdown"], encoding="utf-8")
            if isinstance(body.get("system_prompt_markdown"), str) and body["system_prompt_markdown"].strip():
                settings.system_prompt_path.parent.mkdir(parents=True, exist_ok=True)
                settings.system_prompt_path.write_text(body["system_prompt_markdown"], encoding="utf-8")

            catalog_service.catalogs_dir.mkdir(parents=True, exist_ok=True)
            catalog_service.manifest_path.write_text(
                json.dumps({"catalogs": sanitized_manifest}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return saved_branding

        updated_branding = await anyio.to_thread.run_sync(_apply_import)
        return JSONResponse(
            {
                "ok": True,
                "status": "imported",
                "branding": updated_branding,
                "catalogs_count": len(sanitized_manifest),
            },
            status_code=200,
        )

    async def complete_setup_wizard_endpoint(request: Request) -> Response:
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        await anyio.to_thread.run_sync(vault.mark_setup_completed)
        return JSONResponse({"ok": True, "setup_completed": True}, status_code=200)

    async def send_approved_template_endpoint(request: Request) -> Response:
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        try:
            body = json.loads((await request.body()).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse({"ok": False, "error": "JSON inválido."}, status_code=400)

        to = str(body.get("to") or "").strip()
        clean_digits = re.sub(r"\D", "", to)
        template_name = str(body.get("template_name") or "").strip()
        language_code = str(body.get("language_code") or settings.template_language_code).strip()
        requested_pid = str(body.get("phone_number_id") or "").strip()
        body_parameters = body.get("body_parameters")
        components = body.get("components")

        if not clean_digits or not template_name:
            return JSONResponse(
                {"ok": False, "error": "Los campos 'to' y 'template_name' son obligatorios."},
                status_code=422,
            )

        def _send_and_record():
            target_acc = None
            if requested_pid:
                target_acc = account_service.get_active_account(requested_pid)
                if target_acc is None:
                    return None, "Cuenta no encontrada o inactiva."
            else:
                active_list = account_service.list_active_accounts_decrypted()
                if len(active_list) == 1:
                    target_acc = active_list[0]
                elif len(active_list) > 1:
                    return None, "Hay varias cuentas activas; especifica phone_number_id."

            bound_client = whatsapp_client.for_account(target_acc) if target_acc else whatsapp_client
            if not bound_client.has_credentials:
                return None, "No hay credenciales activas configuradas."

            api_resp = bound_client.send_template_message(
                to=clean_digits,
                template_name=template_name,
                language_code=language_code,
                body_parameters=body_parameters if isinstance(body_parameters, list) else None,
                components=components if isinstance(components, list) else None,
            )
            acc_id = target_acc.id if target_acc else None
            pid = target_acc.phone_number_id if target_acc else bound_client.active_phone_number_id
            user = repository.get_or_create_user(wa_id=clean_digits, account_id=acc_id)
            conv = repository.get_or_create_active_conversation(
                user_id=int(user["id"]),
                phone_number_id=pid or "default",
                account_id=acc_id,
            )
            msgs = api_resp.get("messages") or []
            wa_msg_id = msgs[0].get("id") if msgs and isinstance(msgs[0], dict) else f"tpl_{template_name}"
            repository.record_outbound_message(
                conversation_id=int(conv["id"]),
                user_id=int(user["id"]),
                wa_message_id=str(wa_msg_id),
                message_type="template",
                body=f"[TEMPLATE:{template_name}]",
                media_metadata={"language_code": language_code},
                account_id=acc_id,
            )
            return api_resp, None

        try:
            _result, err_msg = await anyio.to_thread.run_sync(_send_and_record)
        except ExternalServiceError:
            return JSONResponse(
                {"ok": False, "error": "No se pudo enviar la plantilla en WhatsApp Cloud API."},
                status_code=502,
            )

        if err_msg:
            return JSONResponse({"ok": False, "error": err_msg}, status_code=400)

        return JSONResponse({"ok": True, "status": "sent"}, status_code=200)

    async def resolve_conversation_escalation(request: Request) -> Response:
        denied = _guard_admin_request(request)
        if denied is not None:
            return denied

        conversation_id = int(request.path_params["conversation_id"])
        resolved = await anyio.to_thread.run_sync(repository.resolve_escalation, conversation_id)
        return JSONResponse(
            {
                "ok": True,
                "status": "resolved",
                "conversation_id": conversation_id,
                "updated_escalations": resolved,
            },
            status_code=200,
        )

    return {
        "dashboard": dashboard_stats_endpoint,
        "upsert_config": upsert_config_endpoint,
        "list_accounts": list_accounts_endpoint,
        "delete_account": delete_account_endpoint,
        "test_message": send_test_message_endpoint,
        "sync_catalogs": sync_catalogs_endpoint,
        "list_catalogs": list_catalogs_admin_endpoint,
        "upload_catalog": upload_catalog_file_endpoint,
        "simulate": simulate_bot_endpoint,
        "export_config": export_config_endpoint,
        "import_config": import_config_endpoint,
        "setup_complete": complete_setup_wizard_endpoint,
        "send_template": send_approved_template_endpoint,
        "resolve_escalation": resolve_conversation_escalation,
    }
