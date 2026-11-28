#!/usr/bin/env python3
"""
CLI multicuenta para sincronizar `CATALOGS_DIR` con la API de Medios de Meta por cada cuenta activa.

Uso:
    python sync.py
    python sync.py --json
"""

from __future__ import annotations

import argparse
import json
import sys

from app.config import Settings
from app.crypto import EncryptionManager
from app.db.database import DatabaseManager
from app.db.repository import ConversationRepository
from app.logging_config import configure_logging
from app.services.account_service import AccountService
from app.services.catalog_service import CatalogService
from app.services.whatsapp_client import WhatsAppClient


def _print_human_report(report: dict) -> None:
    print("\n============================================================")
    print("  REPORTE DE SINCRONIZACIÓN MULTICUENTA — PELITOS")
    print("============================================================")
    print(f"Estado general               : {report['status']}")
    print(f"Registros previos limpiados  : {report['purged_previous_records']}")
    print(f"Archivos huérfanos borrados  : {len(report['orphan_files_removed'])}")
    for fname in report["orphan_files_removed"]:
        print(f"  [x] {fname}")

    for acc_rep in report.get("accounts", []):
        print(f"\n--- Cuenta phone_number_id: {acc_rep['phone_number_id']} ---")
        print(f"  Agregados    : {len(acc_rep['added'])}")
        for item in acc_rep["added"]:
            print(f"    [+] {item['id']} -> {item['filename']} (media_id: {item['media_id']})")
        print(f"  Modificados  : {len(acc_rep['changed'])}")
        for item in acc_rep["changed"]:
            print(f"    [~] {item['id']} -> {item['filename']} (media_id: {item['media_id']})")
        print(f"  Resubidos    : {len(acc_rep['reuploaded'])}")
        for item in acc_rep["reuploaded"]:
            print(f"    [=] {item['id']} -> {item['filename']} (media_id: {item['media_id']})")
        print(f"  Eliminados   : {len(acc_rep['deleted'])}")
        for cid in acc_rep["deleted"]:
            print(f"    [-] {cid}")
        if acc_rep["errors"]:
            print(f"  Errores      : {len(acc_rep['errors'])}")
            for err in acc_rep["errors"]:
                print(f"    [!] {err['id']}: {err['error']}")
    print("============================================================\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Limpia caché anterior, elimina huérfanos y sube los catálogos por cada cuenta activa."
    )
    parser.add_argument("--json", action="store_true", help="Imprime el reporte solo en JSON.")
    parser.add_argument("--keep-orphans", action="store_true", help="Conserva archivos no referenciados.")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    settings.validate_startup_requirements()
    logger = configure_logging(
        level="WARNING" if args.json else settings.log_level,
        extra_secrets=settings.sensitive_values(),
    )

    encryption = EncryptionManager(
        primary_key_b64=settings.encryption_key,
        primary_version=settings.encryption_key_version,
    )
    db = DatabaseManager(settings.database_url)
    try:
        db.initialize_schema()
        repository = ConversationRepository(db)
        account_service = AccountService(
            settings=settings,
            repository=repository,
            encryption=encryption,
            logger=logger,
        )
        account_service.bootstrap_legacy_env_if_needed()
        active_accounts = account_service.list_active_accounts_decrypted()

        wa_client = WhatsAppClient(settings=settings, logger=logger)
        catalog_service = CatalogService(
            settings=settings,
            repository=repository,
            whatsapp_client=wa_client,
            logger=logger,
        )
        report = catalog_service.sync_catalogs(
            accounts=active_accounts,
            remove_orphans=not args.keep_orphans,
        )
    finally:
        db.close()

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_human_report(report)

    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
