"""First-use 4-step Setup Wizard status and one-time initial admin key claim endpoints."""

from __future__ import annotations

import json
import logging
import re

import anyio
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app import __version__
from app.bootstrap_secrets import AuthTokenHolder, RuntimeVault
from app.config import MIN_ADMIN_TOKEN_LENGTH, Settings
from app.db.repository import ConversationRepository
from app.logging_config import register_runtime_secret
from app.middleware import SlidingWindowRateLimiter, get_client_ip
from app.services.catalog_service import CatalogService

NO_SPACE_RE = re.compile(r"^\S+$")


def build_setup_handlers(
    settings: Settings,
    vault: RuntimeVault,
    auth_holder: AuthTokenHolder,
    repository: ConversationRepository,
    catalog_service: CatalogService,
    logger: logging.Logger,
    setup_limiter: SlidingWindowRateLimiter | None = None,
):
    """Build endpoints for `/panel/meta` and one-time Step 1 `/panel/setup-admin`."""
    limiter = setup_limiter or SlidingWindowRateLimiter(max_events=5, window_seconds=900.0)

    async def get_panel_meta(_request: Request) -> Response:
        def _load():
            total_accounts = repository.count_accounts()
            active_accounts = len(repository.list_active_account_rows())
            catalogs = catalog_service.load_catalog_definitions()
            branding = vault.get_branding_overrides()
            can_claim = (
                total_accounts == 0 and (not settings.admin_claimed_at_boot) and vault.can_claim_admin()
            )
            needs_setup = active_accounts == 0 and (not vault.is_setup_completed())
            return {
                "ok": True,
                "version": __version__,
                "business_name": branding.get("business_name") or settings.business_name,
                "brand_color": branding.get("brand_color") or settings.brand_color,
                "timezone": settings.business_timezone,
                "webhook_url": f"{settings.public_base_url.rstrip('/')}/webhook",
                "setup": {
                    "needs_setup": needs_setup,
                    "can_claim_admin": can_claim,
                    "accounts_count": active_accounts,
                    "catalogs_count": len(catalogs),
                },
            }

        meta = await anyio.to_thread.run_sync(_load)
        return JSONResponse(meta, status_code=200)

    async def claim_initial_admin(request: Request) -> Response:
        client_ip = get_client_ip(request, settings.trust_proxy)
        allowed, retry_after = limiter.allow(client_ip)
        if not allowed:
            return JSONResponse(
                {"ok": False, "error": "Demasiados intentos. Espera unos minutos."},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )

        def _can_claim() -> bool:
            return (
                repository.count_accounts() == 0
                and (not settings.admin_claimed_at_boot)
                and vault.can_claim_admin()
            )

        if not await anyio.to_thread.run_sync(_can_claim):
            return JSONResponse(
                {
                    "ok": False,
                    "error": "La clave de administrador ya fue configurada previamente.",
                },
                status_code=403,
            )

        try:
            body = json.loads((await request.body()).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse({"ok": False, "error": "Formato JSON inválido."}, status_code=400)

        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "Se esperaba un objeto JSON."}, status_code=400)

        candidate = str(body.get("admin_token") or "").strip()
        if (
            len(candidate) < MIN_ADMIN_TOKEN_LENGTH
            or len(candidate) > 256
            or not NO_SPACE_RE.match(candidate)
        ):
            return JSONResponse(
                {
                    "ok": False,
                    "errors": {
                        "admin_token": f"Debe tener entre {MIN_ADMIN_TOKEN_LENGTH} y 256 caracteres sin espacios."
                    },
                },
                status_code=400,
            )

        def _persist_claim() -> None:
            vault.claim_admin_token(candidate)
            auth_holder.set(candidate)
            register_runtime_secret(candidate)

        try:
            await anyio.to_thread.run_sync(_persist_claim)
        except (PermissionError, ValueError) as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=403)

        logger.info(
            "Clave inicial de administrador configurada mediante el asistente de primer uso.",
            extra={"event": "setup_wizard_admin_claimed", "context": {"ip": client_ip}},
        )
        return JSONResponse({"ok": True, "status": "admin_configured"}, status_code=200)

    return get_panel_meta, claim_initial_admin
