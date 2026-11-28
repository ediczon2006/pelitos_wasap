"""Hardened multi-account ASGI application entrypoint for Pelitos WhatsApp Cloud API Bot."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from app import __version__
from app.api.admin import AdminRateLimiters, build_admin_handlers
from app.api.setup import build_setup_handlers
from app.api.webhook import build_webhook_handlers
from app.bootstrap_secrets import AuthTokenHolder, RuntimeVault
from app.config import BASE_DIR, Settings
from app.crypto import EncryptionManager
from app.db.database import DatabaseManager
from app.db.repository import ConversationRepository
from app.logging_config import configure_logging
from app.middleware import SecurityAndCorsMiddleware
from app.services.account_service import AccountService
from app.services.ai_agent import AIAgentService
from app.services.catalog_service import CatalogService
from app.services.conversation_orchestrator import ConversationOrchestrator
from app.services.knowledge_base import KnowledgeBaseService
from app.services.whatsapp_client import WhatsAppClient

PUBLIC_DIR = (BASE_DIR / "public").resolve()
PAGINAS_DIR = (BASE_DIR / "paginas").resolve()
ROOT_INDEX_PATH = (BASE_DIR / "index.html").resolve()

STATIC_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}
CATALOG_MIME_TYPES = {
    ".pdf": "application/pdf",
}


def create_app(
    settings: Settings | None = None,
    db: DatabaseManager | None = None,
    encryption: EncryptionManager | None = None,
    account_service: AccountService | None = None,
    whatsapp_client: WhatsAppClient | None = None,
    ai_agent: AIAgentService | None = None,
    catalog_service: CatalogService | None = None,
    orchestrator: ConversationOrchestrator | None = None,
    rate_limiters: AdminRateLimiters | None = None,
    vault: RuntimeVault | None = None,
    initialize_schema_immediately: bool | None = None,
) -> Starlette:
    """Build and validate the production Starlette ASGI application (fails fast on weak secrets)."""
    cfg = settings or Settings.from_env()
    cfg.validate_startup_requirements()

    runtime_vault = vault or RuntimeVault(cfg.data_dir)
    auth_holder = AuthTokenHolder(cfg.admin_token)

    logger = configure_logging(level=cfg.log_level, extra_secrets=cfg.sensitive_values())
    enc_manager = encryption or EncryptionManager(
        primary_key_b64=cfg.encryption_key,
        primary_version=cfg.encryption_key_version,
    )

    db_manager = db or DatabaseManager(cfg.database_url)
    repository = ConversationRepository(db_manager)
    acct_service = account_service or AccountService(
        settings=cfg,
        repository=repository,
        encryption=enc_manager,
        logger=logger,
    )

    should_init_now = (
        initialize_schema_immediately
        if initialize_schema_immediately is not None
        else (db_manager.dialect == "sqlite")
    )
    if should_init_now:
        db_manager.initialize_schema()
        acct_service.bootstrap_legacy_env_if_needed()

    kb_service = KnowledgeBaseService(
        kb_path=cfg.knowledge_base_path,
        timezone_name=cfg.business_timezone,
        hours_schedule=cfg.business_hours_schedule,
    )
    wa_client = whatsapp_client or WhatsAppClient(settings=cfg, logger=logger)
    cat_service = catalog_service or CatalogService(
        settings=cfg,
        repository=repository,
        whatsapp_client=wa_client,
        logger=logger,
    )
    agent = ai_agent or AIAgentService(settings=cfg, kb_service=kb_service, logger=logger)
    conv_orchestrator = orchestrator or ConversationOrchestrator(
        settings=cfg,
        repository=repository,
        whatsapp_client=wa_client,
        ai_agent=agent,
        kb_service=kb_service,
        catalog_service=cat_service,
        logger=logger,
    )

    verify_webhook, receive_webhook = build_webhook_handlers(
        account_service=acct_service,
        orchestrator=conv_orchestrator,
        logger=logger,
    )
    get_panel_meta, claim_initial_admin = build_setup_handlers(
        settings=cfg,
        vault=runtime_vault,
        auth_holder=auth_holder,
        repository=repository,
        catalog_service=cat_service,
        logger=logger,
    )
    admin_handlers = build_admin_handlers(
        settings=cfg,
        auth_holder=auth_holder,
        vault=runtime_vault,
        repository=repository,
        whatsapp_client=wa_client,
        account_service=acct_service,
        catalog_service=cat_service,
        ai_agent=agent,
        kb_service=kb_service,
        logger=logger,
        rate_limiters=rate_limiters,
    )

    async def serve_home(_request: Request) -> Response:
        if not ROOT_INDEX_PATH.exists():
            return RedirectResponse(url="/panel", status_code=307)
        html_content = await anyio.to_thread.run_sync(ROOT_INDEX_PATH.read_text, "utf-8")
        return HTMLResponse(html_content, status_code=200)

    async def serve_panel(_request: Request) -> Response:
        panel_path = PUBLIC_DIR / "index.html"
        if not panel_path.exists():
            return JSONResponse({"ok": False, "error": "Panel no encontrado."}, status_code=404)
        html_content = await anyio.to_thread.run_sync(panel_path.read_text, "utf-8")
        html_content = (
            html_content.replace('href="logo.png"', 'href="/public/logo.png"')
            .replace('src="logo.png"', 'src="/public/logo.png"')
            .replace('href="styles.css"', 'href="/panel/styles.css"')
            .replace('src="app.js"', 'src="/panel/app.js"')
            .replace('href="../index.html"', 'href="/"')
        )
        return HTMLResponse(html_content, status_code=200)

    async def _serve_safe_file(
        base_dir: Path,
        filename: str,
        allowed_mimes: dict[str, str],
    ) -> Response:
        safe_name = Path(filename.replace("\\", "/")).name
        if not safe_name or safe_name != filename:
            return JSONResponse({"ok": False, "error": "Recurso inválido."}, status_code=404)

        resolved_base = base_dir.resolve()
        target = (resolved_base / safe_name).resolve()
        if target.parent != resolved_base or not target.exists() or not target.is_file():
            return JSONResponse({"ok": False, "error": "Recurso no encontrado."}, status_code=404)

        mime = allowed_mimes.get(target.suffix.lower())
        if not mime:
            return JSONResponse({"ok": False, "error": "Tipo de recurso no permitido."}, status_code=403)

        raw = await anyio.to_thread.run_sync(target.read_bytes)
        headers: dict[str, str] = {}
        if target.suffix.lower() == ".pdf":
            headers["Content-Disposition"] = f'inline; filename="{safe_name}"'
        return Response(content=raw, media_type=mime, status_code=200, headers=headers)

    async def serve_panel_styles(_request: Request) -> Response:
        return await _serve_safe_file(PUBLIC_DIR, "styles.css", STATIC_MIME_TYPES)

    async def serve_panel_script(_request: Request) -> Response:
        return await _serve_safe_file(PUBLIC_DIR, "app.js", STATIC_MIME_TYPES)

    async def serve_panel_logo(_request: Request) -> Response:
        return await _serve_safe_file(PUBLIC_DIR, "logo.png", STATIC_MIME_TYPES)

    async def serve_public_asset(request: Request) -> Response:
        rel_name = str(request.path_params.get("asset_path") or "")
        return await _serve_safe_file(PUBLIC_DIR, rel_name, STATIC_MIME_TYPES)

    async def serve_paginas_asset(request: Request) -> Response:
        rel_name = str(request.path_params.get("asset_path") or "")
        return await _serve_safe_file(PAGINAS_DIR, rel_name, STATIC_MIME_TYPES)

    async def serve_catalog_pdf(request: Request) -> Response:
        rel_name = str(request.path_params.get("filename") or "")
        return await _serve_safe_file(cfg.catalogs_dir, rel_name, CATALOG_MIME_TYPES)

    async def healthcheck(_request: Request) -> Response:
        db_ok = await anyio.to_thread.run_sync(repository.ping)
        branding = await anyio.to_thread.run_sync(runtime_vault.get_branding_overrides)
        status_code = 200 if db_ok else 503
        return JSONResponse(
            {
                "status": "ok" if db_ok else "degraded",
                "version": __version__,
                "business_name": branding.get("business_name") or cfg.business_name,
                "database": "connected" if db_ok else "unreachable",
            },
            status_code=status_code,
        )

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        def _startup_db():
            db_manager.initialize_schema()
            acct_service.bootstrap_legacy_env_if_needed()

        await anyio.to_thread.run_sync(_startup_db)
        logger.info(
            "Servicio WhatsApp Cloud Bot multicuenta iniciado.",
            extra={
                "event": "app_startup",
                "context": {
                    "version": __version__,
                    "db_dialect": db_manager.dialect,
                    "api_version": cfg.whatsapp_api_version,
                    "app_env": cfg.app_env,
                },
            },
        )
        yield
        db_manager.close()

    routes = [
        Route("/", endpoint=serve_home, methods=["GET"]),
        Route("/index.html", endpoint=serve_home, methods=["GET"]),
        Route("/paginas/{asset_path:str}", endpoint=serve_paginas_asset, methods=["GET"]),
        Route("/catalogos/{filename:str}", endpoint=serve_catalog_pdf, methods=["GET"]),
        Route("/panel", endpoint=serve_panel, methods=["GET"]),
        Route("/panel/", endpoint=serve_panel, methods=["GET"]),
        Route("/panel/styles.css", endpoint=serve_panel_styles, methods=["GET"]),
        Route("/panel/app.js", endpoint=serve_panel_script, methods=["GET"]),
        Route("/panel/logo.png", endpoint=serve_panel_logo, methods=["GET"]),
        Route("/panel/meta", endpoint=get_panel_meta, methods=["GET"]),
        Route("/panel/setup-admin", endpoint=claim_initial_admin, methods=["POST"]),
        Route("/public/{asset_path:str}", endpoint=serve_public_asset, methods=["GET"]),
        Route("/health", endpoint=healthcheck, methods=["GET"]),
        Route("/webhook", endpoint=verify_webhook, methods=["GET"]),
        Route("/webhook", endpoint=receive_webhook, methods=["POST"]),
        # Hardened /admin/* endpoints
        Route("/admin/dashboard", endpoint=admin_handlers["dashboard"], methods=["GET"]),
        Route("/admin/config", endpoint=admin_handlers["upsert_config"], methods=["POST"]),
        Route("/admin/accounts", endpoint=admin_handlers["list_accounts"], methods=["GET"]),
        Route(
            "/admin/accounts/{phone_number_id:str}",
            endpoint=admin_handlers["delete_account"],
            methods=["DELETE"],
        ),
        Route("/admin/test-message", endpoint=admin_handlers["test_message"], methods=["POST"]),
        Route("/admin/sync-catalogs", endpoint=admin_handlers["sync_catalogs"], methods=["POST"]),
        Route("/admin/catalogs", endpoint=admin_handlers["list_catalogs"], methods=["GET"]),
        Route("/admin/catalogs/upload", endpoint=admin_handlers["upload_catalog"], methods=["POST"]),
        Route("/admin/simulate", endpoint=admin_handlers["simulate"], methods=["POST"]),
        Route("/admin/export-config", endpoint=admin_handlers["export_config"], methods=["GET"]),
        Route("/admin/import-config", endpoint=admin_handlers["import_config"], methods=["POST"]),
        Route("/admin/setup-complete", endpoint=admin_handlers["setup_complete"], methods=["POST"]),
        Route("/admin/templates/send", endpoint=admin_handlers["send_template"], methods=["POST"]),
        Route(
            "/admin/conversations/{conversation_id:int}/resolve",
            endpoint=admin_handlers["resolve_escalation"],
            methods=["POST"],
        ),
    ]

    middleware = [Middleware(SecurityAndCorsMiddleware, settings=cfg)]
    starlette_app = Starlette(debug=False, routes=routes, middleware=middleware, lifespan=lifespan)
    starlette_app.state.settings = cfg
    starlette_app.state.vault = runtime_vault
    starlette_app.state.auth_holder = auth_holder
    starlette_app.state.db = db_manager
    starlette_app.state.repository = repository
    starlette_app.state.encryption = enc_manager
    starlette_app.state.account_service = acct_service
    starlette_app.state.catalog_service = cat_service
    starlette_app.state.orchestrator = conv_orchestrator
    starlette_app.state.whatsapp_client = wa_client
    return starlette_app
