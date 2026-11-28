"""Shared pytest fixtures, mock HTTP session, and ASGI 3.0 test client."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import anyio
import pytest

from app.config import BASE_DIR, Settings
from app.crypto import EncryptionManager
from app.db.database import DatabaseManager
from app.db.repository import ConversationRepository
from app.main import create_app
from app.services.account_service import AccountService
from app.services.ai_agent import AIAgentService
from app.services.catalog_service import CatalogService
from app.services.conversation_orchestrator import ConversationOrchestrator
from app.services.knowledge_base import KnowledgeBaseService
from app.services.whatsapp_client import WhatsAppClient

TEST_ADMIN_TOKEN = "adm_pelitos_test_token_32chars_minimum_987654"
TEST_ENCRYPTION_KEY_B64 = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")


@dataclass
class AsgiResponse:
    status_code: int
    headers: dict[str, str]
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8")

    def json(self) -> Any:
        return json.loads(self.text)


class AsgiTestClient:
    """Invokes any ASGI 3.0 app directly with configurable scheme, client IP, and headers."""

    def __init__(self, app: Any) -> None:
        self.app = app

    def request(
        self,
        method: str,
        path: str,
        query_params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        raw_body: bytes = b"",
        scheme: str = "https",
        client_ip: str = "127.0.0.1",
    ) -> AsgiResponse:
        query_string = urlencode(query_params or {}).encode("ascii")
        hdrs = dict(headers or {})
        if not any(k.lower() == "host" for k in hdrs):
            hdrs["Host"] = "bot.tudominio.pe"

        raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in hdrs.items()]

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": scheme,
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": query_string,
            "headers": raw_headers,
            "client": (client_ip, 54321),
            "server": ("bot.tudominio.pe", 443 if scheme == "https" else 80),
        }

        status_code = 500
        resp_headers: dict[str, str] = {}
        chunks: list[bytes] = []
        body_sent = False

        async def receive() -> dict[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            nonlocal status_code, resp_headers
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                resp_headers = {
                    k.decode("latin-1").lower(): v.decode("latin-1") for k, v in message.get("headers", [])
                }
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        async def _invoke() -> None:
            await self.app(scope, receive, send)

        anyio.run(_invoke)
        return AsgiResponse(status_code=status_code, headers=resp_headers, body=b"".join(chunks))

    def get(
        self,
        path: str,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        scheme: str = "https",
        client_ip: str = "127.0.0.1",
    ) -> AsgiResponse:
        return self.request(
            "GET", path, query_params=params, headers=headers, scheme=scheme, client_ip=client_ip
        )

    def post(
        self,
        path: str,
        raw_body: bytes = b"",
        headers: dict[str, str] | None = None,
        scheme: str = "https",
        client_ip: str = "127.0.0.1",
    ) -> AsgiResponse:
        return self.request(
            "POST", path, headers=headers, raw_body=raw_body, scheme=scheme, client_ip=client_ip
        )

    def delete(
        self,
        path: str,
        headers: dict[str, str] | None = None,
        scheme: str = "https",
        client_ip: str = "127.0.0.1",
    ) -> AsgiResponse:
        return self.request("DELETE", path, headers=headers, scheme=scheme, client_ip=client_ip)


class FakeHttpResponse:
    def __init__(
        self, status_code: int, json_data: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data or {}
        self.headers = headers or {}
        self.content = json.dumps(self._json_data).encode("utf-8") if json_data is not None else b""
        self.text = self.content.decode("utf-8")

    def json(self) -> dict[str, Any]:
        return self._json_data


class FakeSession:
    """Captures outbound HTTP GET, POST (JSON & multipart), and DELETE calls."""

    def __init__(self, queued_responses: list[Any] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.queued_responses = list(queued_responses or [])
        self._counter = 0

    def get(self, url: str, headers: dict[str, str], timeout: float = 10.0) -> FakeHttpResponse:
        self.calls.append(
            {
                "method": "GET",
                "url": url,
                "headers": headers,
                "json": {},
                "timeout": timeout,
            }
        )
        if self.queued_responses:
            nxt = self.queued_responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        phone_id = url.rstrip("/").split("/")[-1]
        return FakeHttpResponse(200, {"id": phone_id, "display_phone_number": "+51 927 301 122"})

    def post(
        self,
        url: str,
        headers: dict[str, str],
        json: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        timeout: float = 15.0,
    ) -> FakeHttpResponse:
        uploaded_filename = None
        if files and "file" in files:
            file_tuple = files["file"]
            uploaded_filename = file_tuple[0]
            file_tuple[1].read()

        self.calls.append(
            {
                "method": "POST",
                "url": url,
                "headers": headers,
                "json": json or {},
                "data": data or {},
                "uploaded_filename": uploaded_filename,
                "timeout": timeout,
            }
        )
        if self.queued_responses:
            nxt = self.queued_responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

        self._counter += 1
        if url.endswith("/media"):
            return FakeHttpResponse(200, {"id": f"MEDIA_ID_{self._counter}"})
        return FakeHttpResponse(
            200,
            {"messaging_product": "whatsapp", "messages": [{"id": f"wamid.OUTBOUND_{self._counter}"}]},
        )

    def delete(self, url: str, headers: dict[str, str], timeout: float = 15.0) -> FakeHttpResponse:
        self.calls.append(
            {
                "method": "DELETE",
                "url": url,
                "headers": headers,
                "json": {},
                "timeout": timeout,
            }
        )
        if self.queued_responses:
            nxt = self.queued_responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return FakeHttpResponse(200, {"success": True})


@pytest.fixture()
def sample_catalogs_dir(tmp_path: Path) -> Path:
    cat_dir = tmp_path / "catalogos"
    cat_dir.mkdir(parents=True, exist_ok=True)

    (cat_dir / "servicios_medicos.pdf").write_bytes(b"%PDF-1.4 Pelitos Servicios Medicos v1")
    (cat_dir / "petshop.pdf").write_bytes(b"%PDF-1.4 Pelitos Petshop v1")
    (cat_dir / "estetica.pdf").write_bytes(b"%PDF-1.4 Pelitos Estetica v1")
    (cat_dir / "qr_generales.docx").write_bytes(b"PK\x03\x04 Pelitos Documento QR v1")

    manifest = {
        "catalogs": [
            {
                "id": "servicios_medicos",
                "visible_name": "Catálogo de Servicios Médicos",
                "keywords": ["servicios medicos", "medico", "consulta", "vacunas", "veterinaria"],
                "filename": "servicios_medicos.pdf",
                "caption": "¡Aquí tienes nuestro Catálogo de Servicios Médicos de Pelitos!",
            },
            {
                "id": "petshop",
                "visible_name": "Catálogo Petshop",
                "keywords": ["petshop", "pet shop", "alimento", "comida", "juguetes", "tienda"],
                "filename": "petshop.pdf",
                "caption": "¡Te compartimos el Catálogo Petshop de Pelitos!",
            },
            {
                "id": "estetica",
                "visible_name": "Catálogo Estética",
                "keywords": ["estetica", "spa", "bano", "corte", "peluqueria", "grooming"],
                "filename": "estetica.pdf",
                "caption": "¡Aquí tienes nuestro Catálogo de Estética y Spa Pelitos!",
            },
            {
                "id": "qr_generales",
                "visible_name": "Documento QR y catálogos generales",
                "keywords": ["qr", "codigo qr", "general", "generales", "todos"],
                "filename": "qr_generales.docx",
                "caption": "¡Te enviamos nuestro Documento QR y catálogos generales de Pelitos!",
            },
        ]
    }
    (cat_dir / "catalogs.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return cat_dir


@pytest.fixture()
def sample_kb_file(tmp_path: Path) -> Path:
    kb = tmp_path / "business.md"
    kb.write_text(
        """# Base de Conocimiento del Negocio

## Nombre del negocio
Pelitos Veterinaria & Spa

## Rubro y servicios o productos
- Consulta médica veterinaria general
- Baño medicado y estética canina/felina
- Farmacia veterinaria y alimento premium

## Horario de atención
Lunes a sábado de 8:30 a. m. a 7:30 p. m.

## Ubicación y zona de cobertura
Jr. Dos de Mayo 1234, Huánuco.

## Precios, rangos de precios o reglas para cotizar
- Consulta médica general: S/ 40.00
- Baños y estética: se cotizan según peso, raza y estado del pelaje.

## Formas de pago
Yape, Plin, transferencia bancaria, tarjetas y efectivo.

## Políticas de garantía, devolución y cancelación
Reprogramación de citas sin costo con al menos 4 horas de anticipación.

## Preguntas frecuentes
¿Atienden gatos? Sí, contamos con atención felina amigable.

## Datos de contacto y reglas de escalamiento
Derivar a recepción humana para emergencias médicas, reclamos o cotizaciones quirúrgicas.

## Restricciones: temas que el bot no debe responder
No recetar dosis médicas ni diagnosticar enfermedades por chat.
""",
        encoding="utf-8",
    )
    return kb


@pytest.fixture()
def test_settings(sample_kb_file: Path, sample_catalogs_dir: Path) -> Settings:
    return Settings(
        admin_token=TEST_ADMIN_TOKEN,
        encryption_key=TEST_ENCRYPTION_KEY_B64,
        encryption_key_version=1,
        public_base_url="https://bot.tudominio.pe",
        trust_proxy=True,
        app_env="production",
        whatsapp_api_version="v21.0",
        database_url="sqlite:///:memory:",
        catalogs_dir=sample_catalogs_dir,
        openai_api_key="",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        openai_timeout_seconds=10.0,
        confidence_threshold=0.65,
        business_timezone="America/Lima",
        business_hours_schedule="mon-sat:08:00-20:00",
        confirmation_template_name="confirmacion_solicitud",
        followup_template_name="seguimiento_atencion",
        template_language_code="es_PE",
        knowledge_base_path=sample_kb_file,
        system_prompt_path=BASE_DIR / "prompts" / "system_prompt.md",
        log_level="INFO",
        max_http_retries=3,
        retry_base_delay_seconds=0.01,
        whatsapp_phone="+51927301122",
        whatsapp_token="EAAGtestSecretToken1234567890",
        whatsapp_phone_number_id="109876543210",
        whatsapp_waba_id="209876543210",
        whatsapp_verify_token="verify_secret_peru_2026",
        whatsapp_app_secret="app_secret_hmac_key_2026",
    )


@pytest.fixture()
def test_bundle(test_settings: Settings):
    db = DatabaseManager("sqlite:///:memory:")
    db.initialize_schema()
    repo = ConversationRepository(db)
    enc = EncryptionManager(
        primary_key_b64=test_settings.encryption_key,
        primary_version=test_settings.encryption_key_version,
    )
    acct_service = AccountService(settings=test_settings, repository=repo, encryption=enc)
    acct_service.bootstrap_legacy_env_if_needed()

    wa_session = FakeSession()
    llm_session = FakeSession()
    kb = KnowledgeBaseService(
        kb_path=test_settings.knowledge_base_path,
        timezone_name=test_settings.business_timezone,
        hours_schedule=test_settings.business_hours_schedule,
    )
    wa_client = WhatsAppClient(settings=test_settings, session=wa_session, sleep_fn=lambda _: None)
    catalog_service = CatalogService(
        settings=test_settings,
        repository=repo,
        whatsapp_client=wa_client,
    )
    ai_agent = AIAgentService(
        settings=test_settings, kb_service=kb, session=llm_session, sleep_fn=lambda _: None
    )
    orchestrator = ConversationOrchestrator(
        settings=test_settings,
        repository=repo,
        whatsapp_client=wa_client,
        ai_agent=ai_agent,
        kb_service=kb,
        catalog_service=catalog_service,
    )
    app = create_app(
        settings=test_settings,
        db=db,
        encryption=enc,
        account_service=acct_service,
        whatsapp_client=wa_client,
        ai_agent=ai_agent,
        catalog_service=catalog_service,
        orchestrator=orchestrator,
    )
    client = AsgiTestClient(app)
    default_account = acct_service.get_active_account("109876543210")
    yield {
        "settings": test_settings,
        "db": db,
        "repo": repo,
        "encryption": enc,
        "account_service": acct_service,
        "default_account": default_account,
        "wa_session": wa_session,
        "llm_session": llm_session,
        "wa_client": wa_client,
        "catalog_service": catalog_service,
        "ai_agent": ai_agent,
        "orchestrator": orchestrator,
        "client": client,
    }
    db.close()
