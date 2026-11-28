"""Multi-account catalog management, typo-tolerant detection, SHA-256 tracking, and per-account Meta Media sync."""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import Settings
from app.db.repository import ConversationRepository
from app.models.domain import AccountConfig
from app.services.retry import ExternalServiceError
from app.services.whatsapp_client import WhatsAppClient

MAX_CATALOG_SIZE_BYTES = 100 * 1024 * 1024  # 100 MB
MEDIA_EXPIRATION_SAFE_DAYS = 28

ALLOWED_DOCUMENT_EXTENSIONS: dict[str, str] = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}

PROTECTED_CATALOG_DIR_FILES = {"catalogs.json", "readme.md", ".gitkeep"}

CATALOG_REQUEST_STEMS = (
    "catalogo",
    "catalogos",
    "folleto",
    "folletos",
    "brochure",
    "revista",
    "portafolio",
)
EXACT_SHORT_TRIGGERS = {"pdf", "qr", "carta"}
GENERIC_CATALOG_WORDS = {
    "catalogo",
    "catalogos",
    "folleto",
    "brochure",
    "pdf",
    "de",
    "del",
    "el",
    "la",
    "los",
    "las",
    "pelitos",
}


class CatalogDeliveryError(RuntimeError):
    """Raised when a catalog file is missing, invalid, or cannot be uploaded/sent."""


@dataclass(frozen=True)
class CatalogDefinition:
    id: str
    visible_name: str
    keywords: list[str]
    filename: str
    caption: str

    @property
    def interactive_row_id(self) -> str:
        return f"catalog:{self.id}"

    @property
    def short_list_title(self) -> str:
        compact = self.visible_name
        replacements = [
            ("Catálogo de Servicios Médicos", "Servicios Médicos"),
            ("Catálogo Petshop", "Catálogo Petshop"),
            ("Catálogo Estética", "Catálogo Estética"),
            ("Documento QR y catálogos generales", "QR y Catálogos Grales."),
        ]
        for src, dst in replacements:
            if compact.lower() == src.lower():
                return dst[:24]
        if len(compact) <= 24:
            return compact
        cleaned = re.sub(r"^cat[aá]logo\s+(de\s+)?", "", compact, flags=re.IGNORECASE).strip()
        return cleaned[:24] if cleaned else compact[:24]


@dataclass
class CatalogMatchResult:
    is_catalog_request: bool
    matched_catalog: CatalogDefinition | None = None
    candidates: list[CatalogDefinition] = field(default_factory=list)


def normalize_for_matching(text: str) -> str:
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", text.lower())
    no_accents = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    alnum = re.sub(r"[^a-z0-9\s]", " ", no_accents)
    collapsed = re.sub(r"([a-z])\1{2,}", r"\1", alnum)
    return re.sub(r"\s+", " ", collapsed).strip()


def compute_file_sha256(file_path: Path) -> str:
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


class CatalogService:
    """Manages catalog definitions, typo-tolerant matching, per-account folder sync, and document sending."""

    def __init__(
        self,
        settings: Settings,
        repository: ConversationRepository,
        whatsapp_client: WhatsAppClient,
        logger: logging.Logger | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.whatsapp_client = whatsapp_client
        self.logger = logger or logging.getLogger("whatsapp_bot")

    @property
    def catalogs_dir(self) -> Path:
        return self.settings.catalogs_dir

    @property
    def manifest_path(self) -> Path:
        return self.catalogs_dir / "catalogs.json"

    def load_catalog_definitions(self) -> list[CatalogDefinition]:
        if not self.manifest_path.exists():
            return []

        raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        entries = raw.get("catalogs", []) if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            raise ValueError("El archivo catalogs.json debe contener una lista en 'catalogs'.")

        definitions: list[CatalogDefinition] = []
        seen_ids: set[str] = set()
        for item in entries:
            if not isinstance(item, dict):
                continue
            cat_id = str(item.get("id") or "").strip()
            visible_name = str(item.get("visible_name") or item.get("nombre_visible") or "").strip()
            raw_filename = str(
                item.get("filename") or item.get("nombre_archivo") or item.get("archivo") or ""
            ).strip()
            caption = str(item.get("caption") or f"Aquí tienes nuestro {visible_name}.").strip()
            raw_keywords = item.get("keywords") or item.get("palabras_clave") or []

            if not cat_id or not visible_name or not raw_filename:
                continue
            safe_filename = Path(raw_filename.replace("\\", "/")).name
            if safe_filename != raw_filename or cat_id in seen_ids:
                continue

            seen_ids.add(cat_id)
            keywords = [str(k).strip() for k in raw_keywords if str(k).strip()]
            definitions.append(
                CatalogDefinition(
                    id=cat_id,
                    visible_name=visible_name,
                    keywords=keywords,
                    filename=safe_filename,
                    caption=caption,
                )
            )
        return definitions

    def validate_catalog_file(self, filename: str) -> tuple[Path, str, int]:
        safe_name = Path(filename.replace("\\", "/")).name
        file_path = (self.catalogs_dir / safe_name).resolve()
        if file_path.parent != self.catalogs_dir.resolve():
            raise CatalogDeliveryError("Ruta de archivo inválida fuera de CATALOGS_DIR.")

        if not file_path.exists() or not file_path.is_file():
            raise CatalogDeliveryError(f"El archivo '{safe_name}' no existe en la carpeta de catálogos.")

        ext = file_path.suffix.lower()
        mime_type = ALLOWED_DOCUMENT_EXTENSIONS.get(ext)
        if not mime_type:
            raise CatalogDeliveryError(
                f"Formato '{ext}' no permitido para '{safe_name}'. Solo se aceptan PDF, DOC y DOCX."
            )

        size_bytes = file_path.stat().st_size
        if size_bytes <= 0:
            raise CatalogDeliveryError(f"El archivo '{safe_name}' está vacío.")
        if size_bytes > MAX_CATALOG_SIZE_BYTES:
            raise CatalogDeliveryError(
                f"El archivo '{safe_name}' supera el límite máximo de 100 MB ({size_bytes} bytes)."
            )

        return file_path, mime_type, size_bytes

    def match_catalog_request(
        self,
        user_text: str,
        interactive_id: str | None = None,
        awaiting_catalog_selection: bool = False,
    ) -> CatalogMatchResult:
        catalogs = self.load_catalog_definitions()
        if not catalogs:
            return CatalogMatchResult(is_catalog_request=False)

        if interactive_id:
            if interactive_id == "action:show_catalogs":
                return CatalogMatchResult(is_catalog_request=True, matched_catalog=None, candidates=catalogs)
            if interactive_id.startswith("catalog:"):
                chosen_id = interactive_id.split(":", 1)[1].strip()
                for cat in catalogs:
                    if cat.id == chosen_id:
                        return CatalogMatchResult(
                            is_catalog_request=True, matched_catalog=cat, candidates=catalogs
                        )

        norm_text = normalize_for_matching(user_text)
        if not norm_text:
            return CatalogMatchResult(is_catalog_request=False)

        tokens = norm_text.split()

        if awaiting_catalog_selection and norm_text in {"1", "2", "3", "4"}:
            idx = int(norm_text) - 1
            if 0 <= idx < len(catalogs):
                return CatalogMatchResult(
                    is_catalog_request=True, matched_catalog=catalogs[idx], candidates=catalogs
                )

        has_explicit_trigger = self._contains_catalog_trigger(tokens, norm_text)
        if not has_explicit_trigger and not awaiting_catalog_selection:
            return CatalogMatchResult(is_catalog_request=False)

        scores: list[tuple[float, CatalogDefinition]] = []
        meaningful_tokens = [t for t in tokens if t not in GENERIC_CATALOG_WORDS]

        for cat in catalogs:
            score = self._score_catalog(cat, norm_text, meaningful_tokens)
            if score > 0.0:
                scores.append((score, cat))

        scores.sort(key=lambda pair: pair[0], reverse=True)

        if not scores:
            if has_explicit_trigger:
                return CatalogMatchResult(is_catalog_request=True, matched_catalog=None, candidates=catalogs)
            return CatalogMatchResult(is_catalog_request=False)

        best_score, best_cat = scores[0]
        second_score = scores[1][0] if len(scores) > 1 else 0.0

        if best_score >= 0.76 and (best_score - second_score) >= 0.12:
            return CatalogMatchResult(is_catalog_request=True, matched_catalog=best_cat, candidates=catalogs)

        if has_explicit_trigger or awaiting_catalog_selection:
            return CatalogMatchResult(is_catalog_request=True, matched_catalog=None, candidates=catalogs)

        return CatalogMatchResult(is_catalog_request=False)

    def _contains_catalog_trigger(self, tokens: list[str], norm_text: str) -> bool:
        if (
            "lista de precios" in norm_text
            or "documento qr" in norm_text
            or "codigos qr" in norm_text
            or "codigo qr" in norm_text
        ):
            return True
        for tok in tokens:
            if tok in EXACT_SHORT_TRIGGERS:
                return True
            if len(tok) >= 5:
                for stem in CATALOG_REQUEST_STEMS:
                    if difflib.SequenceMatcher(None, tok, stem).ratio() >= 0.75:
                        return True
        return False

    @staticmethod
    def _score_catalog(cat: CatalogDefinition, norm_text: str, meaningful_tokens: list[str]) -> float:
        if not meaningful_tokens and "qr" not in norm_text:
            return 0.0

        candidate_terms = [*list(cat.keywords), cat.visible_name, cat.id.replace("_", " ")]
        best = 0.0
        for raw_term in candidate_terms:
            term = normalize_for_matching(raw_term)
            if not term or term in GENERIC_CATALOG_WORDS:
                continue

            term_tokens = [t for t in term.split() if t not in GENERIC_CATALOG_WORDS]
            if not term_tokens:
                continue
            clean_term = " ".join(term_tokens)

            if clean_term in norm_text and len(clean_term) >= 2:
                best = max(best, 1.0 if len(term_tokens) > 1 else 0.95)
                continue

            if len(term_tokens) == 1:
                target_word = term_tokens[0]
                for user_tok in meaningful_tokens:
                    if len(user_tok) < 3 and target_word != "qr":
                        continue
                    ratio = difflib.SequenceMatcher(None, user_tok, target_word).ratio()
                    if ratio >= 0.76:
                        best = max(best, ratio * 0.92)
            else:
                matched_ratios = []
                for tw in term_tokens:
                    top_tok = max(
                        (difflib.SequenceMatcher(None, ut, tw).ratio() for ut in meaningful_tokens),
                        default=0.0,
                    )
                    matched_ratios.append(top_tok)
                avg_ratio = sum(matched_ratios) / len(matched_ratios)
                if avg_ratio >= 0.76:
                    best = max(best, avg_ratio * 0.96)

        return best

    def _remove_orphan_files(self, expected_filenames: set[str]) -> list[str]:
        orphan_files_removed: list[str] = []
        if self.catalogs_dir.exists():
            for entry in sorted(self.catalogs_dir.iterdir(), key=lambda p: p.name):
                if not entry.is_file():
                    continue
                if entry.name.lower() in PROTECTED_CATALOG_DIR_FILES:
                    continue
                if entry.name not in expected_filenames:
                    entry.unlink(missing_ok=True)
                    orphan_files_removed.append(entry.name)
        return orphan_files_removed

    def _sync_single_scope(
        self,
        definitions: list[CatalogDefinition],
        account: AccountConfig | None,
    ) -> dict[str, Any]:
        """Sync all catalog files for one specific WhatsApp account (or local offline scope)."""
        account_id = account.id if account else None
        client = self.whatsapp_client.for_account(account) if account else self.whatsapp_client

        previous_rows = self.repository.list_catalog_items(account_id=account_id)
        previous_by_id = {str(r["catalog_id"]): r for r in previous_rows}
        current_ids = {d.id for d in definitions}

        if client.has_credentials:
            for prev in previous_rows:
                old_media_id = prev.get("media_id")
                if old_media_id and not str(old_media_id).startswith("local_media_"):
                    with contextlib.suppress(Exception):
                        client.delete_media(str(old_media_id))

        purged_records = self.repository.clear_all_catalog_items(account_id=account_id)

        added: list[dict[str, Any]] = []
        changed: list[dict[str, Any]] = []
        reuploaded: list[dict[str, Any]] = []
        deleted: list[str] = sorted(prev_id for prev_id in previous_by_id if prev_id not in current_ids)
        errors: list[dict[str, str]] = []
        now_iso = datetime.now(UTC).isoformat()

        for cat in definitions:
            try:
                file_path, mime_type, size_bytes = self.validate_catalog_file(cat.filename)
                sha256_hash = compute_file_sha256(file_path)

                if client.has_credentials:
                    media_id = client.upload_media(file_path=file_path, mime_type=mime_type)
                else:
                    media_id = f"local_media_{sha256_hash[:12]}"

                self.repository.upsert_catalog_item(
                    catalog_id=cat.id,
                    visible_name=cat.visible_name,
                    filename=cat.filename,
                    caption=cat.caption,
                    keywords=cat.keywords,
                    sha256_hash=sha256_hash,
                    file_size_bytes=size_bytes,
                    mime_type=mime_type,
                    media_id=media_id,
                    media_uploaded_at=now_iso,
                    account_id=account_id,
                )

                summary = {
                    "id": cat.id,
                    "visible_name": cat.visible_name,
                    "filename": cat.filename,
                    "size_bytes": size_bytes,
                    "sha256": sha256_hash[:16],
                    "media_id": media_id,
                }
                prev = previous_by_id.get(cat.id)
                if prev is None:
                    added.append(summary)
                elif prev.get("sha256_hash") != sha256_hash or prev.get("filename") != cat.filename:
                    changed.append(summary)
                else:
                    reuploaded.append(summary)

            except (CatalogDeliveryError, ExternalServiceError, OSError, RuntimeError) as exc:
                errors.append({"id": cat.id, "filename": cat.filename, "error": str(exc)})
                self.logger.error(
                    "Error sincronizando catálogo para cuenta.",
                    extra={
                        "event": "catalog_sync_item_error",
                        "context": {
                            "phone_number_id": account.phone_number_id if account else "local",
                            "catalog_id": cat.id,
                            "filename": cat.filename,
                        },
                    },
                )

        return {
            "phone_number_id": account.phone_number_id if account else "local",
            "purged_previous_records": purged_records,
            "added": added,
            "changed": changed,
            "reuploaded": reuploaded,
            "deleted": deleted,
            "errors": errors,
        }

    def sync_catalogs(
        self,
        accounts: list[AccountConfig] | None = None,
        remove_orphans: bool = True,
    ) -> dict[str, Any]:
        """
        Purge previous catalog cache & orphan files, re-read `CATALOGS_DIR`, and upload
        catalogs per WhatsApp account (since `media_id` is scoped per `phone_number_id`).
        """
        self.catalogs_dir.mkdir(parents=True, exist_ok=True)
        definitions = self.load_catalog_definitions()
        expected_filenames = {d.filename for d in definitions}
        orphan_files_removed = self._remove_orphan_files(expected_filenames) if remove_orphans else []

        target_accounts = list(accounts or [])
        if not target_accounts:
            single = self._sync_single_scope(definitions=definitions, account=None)
            return {
                "ok": len(single["errors"]) == 0,
                "status": "completed" if not single["errors"] else "completed_with_errors",
                "purged_previous_records": single["purged_previous_records"],
                "added": single["added"],
                "changed": single["changed"],
                "reuploaded": single["reuploaded"],
                "deleted": single["deleted"],
                "orphan_files_removed": orphan_files_removed,
                "errors": single["errors"],
                "accounts": [single],
            }

        account_reports = [
            self._sync_single_scope(definitions=definitions, account=acc) for acc in target_accounts
        ]
        first = account_reports[0]
        all_errors = [err for rep in account_reports for err in rep["errors"]]

        self.logger.info(
            "Sincronización multicuenta de catálogos finalizada.",
            extra={
                "event": "catalogs_synced",
                "context": {
                    "accounts_count": len(account_reports),
                    "orphans_removed_count": len(orphan_files_removed),
                    "errors_count": len(all_errors),
                },
            },
        )
        return {
            "ok": len(all_errors) == 0,
            "status": "completed" if not all_errors else "completed_with_errors",
            "purged_previous_records": sum(r["purged_previous_records"] for r in account_reports),
            "added": first["added"],
            "changed": first["changed"],
            "reuploaded": first["reuploaded"],
            "deleted": first["deleted"],
            "orphan_files_removed": orphan_files_removed,
            "errors": all_errors,
            "accounts": account_reports,
        }

    def send_catalog_document(
        self,
        to: str,
        catalog: CatalogDefinition,
        now: datetime | None = None,
        account: AccountConfig | None = None,
    ) -> dict[str, Any]:
        """Send catalog document using the specific account's `media_id` and `access_token`."""
        file_path, mime_type, size_bytes = self.validate_catalog_file(catalog.filename)
        current_hash = compute_file_sha256(file_path)
        ref_now = now or datetime.now(UTC)
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=UTC)

        account_id = account.id if account else None
        client = self.whatsapp_client.for_account(account) if account else self.whatsapp_client

        cached = self.repository.get_catalog_item(catalog.id, account_id=account_id)
        media_id = cached.get("media_id") if cached else None
        needs_upload = (
            not cached
            or not media_id
            or cached.get("sha256_hash") != current_hash
            or cached.get("filename") != catalog.filename
            or self._is_media_expired(cached.get("media_uploaded_at"), ref_now)
        )

        if not client.has_credentials:
            sim_media = f"local_media_{current_hash[:12]}"
            self.repository.upsert_catalog_item(
                catalog_id=catalog.id,
                visible_name=catalog.visible_name,
                filename=catalog.filename,
                caption=catalog.caption,
                keywords=catalog.keywords,
                sha256_hash=current_hash,
                file_size_bytes=size_bytes,
                mime_type=mime_type,
                media_id=sim_media,
                media_uploaded_at=ref_now.isoformat(),
                account_id=account_id,
            )
            return {
                "messages": [{"id": f"sim_doc_{catalog.id}"}],
                "media_id": sim_media,
            }

        if needs_upload:
            media_id = self._upload_and_persist(
                client, account_id, catalog, file_path, mime_type, size_bytes, current_hash, ref_now
            )

        try:
            resp = client.send_document_message(
                to=to,
                media_id=str(media_id),
                filename=catalog.filename,
                caption=catalog.caption,
            )
            resp["media_id"] = media_id
            return resp
        except ExternalServiceError as exc:
            if exc.status_code in {400, 404} and not needs_upload:
                fresh_media_id = self._upload_and_persist(
                    client, account_id, catalog, file_path, mime_type, size_bytes, current_hash, ref_now
                )
                resp = client.send_document_message(
                    to=to,
                    media_id=fresh_media_id,
                    filename=catalog.filename,
                    caption=catalog.caption,
                )
                resp["media_id"] = fresh_media_id
                return resp
            raise CatalogDeliveryError(f"No se pudo enviar el documento '{catalog.filename}'.") from exc

    def _upload_and_persist(
        self,
        client: WhatsAppClient,
        account_id: int | None,
        catalog: CatalogDefinition,
        file_path: Path,
        mime_type: str,
        size_bytes: int,
        sha256_hash: str,
        ref_now: datetime,
    ) -> str:
        try:
            fresh_id = client.upload_media(file_path=file_path, mime_type=mime_type)
        except (ExternalServiceError, RuntimeError) as exc:
            raise CatalogDeliveryError(f"Error al subir '{catalog.filename}' a Meta Media API.") from exc

        self.repository.upsert_catalog_item(
            catalog_id=catalog.id,
            visible_name=catalog.visible_name,
            filename=catalog.filename,
            caption=catalog.caption,
            keywords=catalog.keywords,
            sha256_hash=sha256_hash,
            file_size_bytes=size_bytes,
            mime_type=mime_type,
            media_id=fresh_id,
            media_uploaded_at=ref_now.isoformat(),
            account_id=account_id,
        )
        return fresh_id

    @staticmethod
    def _is_media_expired(uploaded_at_iso: str | None, ref_now: datetime) -> bool:
        if not uploaded_at_iso:
            return True
        try:
            uploaded_dt = datetime.fromisoformat(uploaded_at_iso)
            if uploaded_dt.tzinfo is None:
                uploaded_dt = uploaded_dt.replace(tzinfo=UTC)
            return (ref_now - uploaded_dt) >= timedelta(days=MEDIA_EXPIRATION_SAFE_DAYS)
        except ValueError:
            return True

    def send_catalog_selection_list(
        self,
        to: str,
        prefix_notice: str = "",
        account: AccountConfig | None = None,
    ) -> dict[str, Any]:
        catalogs = self.load_catalog_definitions()
        body_text = (
            f"{prefix_notice}"
            "¡Con gusto! Tenemos estos 4 catálogos oficiales de Pelitos disponibles para ti. "
            "Selecciona cuál deseas recibir:"
        )
        client = self.whatsapp_client.for_account(account) if account else self.whatsapp_client
        if not client.has_credentials:
            return {"messages": [{"id": "sim_catalog_list"}], "body_text": body_text}

        rows = [
            {
                "id": cat.interactive_row_id,
                "title": cat.short_list_title,
                "description": cat.visible_name[:72],
            }
            for cat in catalogs[:10]
        ]
        return client.send_interactive_list(
            to=to,
            body_text=body_text,
            button_label="Elegir catálogo",
            rows=rows,
            section_title="Catálogos Pelitos",
            header_text="Catálogos Pelitos 🐾",
        )
