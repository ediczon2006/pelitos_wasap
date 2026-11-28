#!/usr/bin/env python3
"""
Script de rotación de clave maestra AES-256-GCM (`rotate-key`).

Descifra todas las cuentas activas usando OLD_ENCRYPTION_KEY y las vuelve a cifrar
con NEW_ENCRYPTION_KEY, generando un nuevo IV aleatorio de 12 bytes por cuenta e
incrementando `key_version` de forma atómica sin exponer secretos.

Uso:
    OLD_ENCRYPTION_KEY="<base64_anterior>" NEW_ENCRYPTION_KEY="<base64_nueva>" NEW_KEY_VERSION=2 python rotate_key.py
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime

from app.config import load_dotenv_file
from app.crypto import CryptoError, EncryptedEnvelope, EncryptionManager
from app.db.database import DatabaseManager


def rotate_accounts_encryption_key(
    database_url: str,
    old_key_b64: str,
    new_key_b64: str,
    old_version: int = 1,
    new_version: int | None = None,
) -> int:
    target_version = new_version if new_version is not None else (old_version + 1)
    if target_version <= old_version:
        raise CryptoError("NEW_KEY_VERSION debe ser mayor que la versión anterior.")

    old_crypto = EncryptionManager(primary_key_b64=old_key_b64, primary_version=old_version)
    new_crypto = EncryptionManager(primary_key_b64=new_key_b64, primary_version=target_version)

    db = DatabaseManager(database_url)
    try:
        db.initialize_schema()
        rows = db.fetch_all(
            """
            SELECT id, phone_number_id, secrets_iv, secrets_ciphertext, secrets_auth_tag, key_version
            FROM accounts
            WHERE status = 'active' AND secrets_ciphertext IS NOT NULL
            """
        )

        now_iso = datetime.now(UTC).isoformat()
        reencrypted: list[tuple[str, str, str, int, str, int]] = []

        for row in rows:
            acct_id = int(row["id"])
            phone_number_id = str(row["phone_number_id"])
            env_in = EncryptedEnvelope(
                iv_b64=str(row["secrets_iv"]),
                ciphertext_b64=str(row["secrets_ciphertext"]),
                auth_tag_b64=str(row["secrets_auth_tag"]),
                key_version=int(row["key_version"]),
            )
            decrypted_secrets = old_crypto.decrypt_json(env_in, aad=phone_number_id)
            env_out = new_crypto.encrypt_json(decrypted_secrets, aad=phone_number_id)
            reencrypted.append(
                (
                    env_out.iv_b64,
                    env_out.ciphertext_b64,
                    env_out.auth_tag_b64,
                    env_out.key_version,
                    now_iso,
                    acct_id,
                )
            )

        # Atomic batch update in a single transaction
        update_sql = db._adapt_sql(
            """
            UPDATE accounts
            SET secrets_iv = ?, secrets_ciphertext = ?, secrets_auth_tag = ?,
                key_version = ?, updated_at = ?
            WHERE id = ?
            """
        )
        with db.connection() as conn:
            for params in reencrypted:
                conn.execute(update_sql, params)

        return len(reencrypted)
    finally:
        db.close()


def main(argv: list[str] | None = None) -> int:
    load_dotenv_file()
    parser = argparse.ArgumentParser(description="Rota la clave AES-256-GCM de las cuentas de WhatsApp.")
    parser.add_argument(
        "--old-key", default=os.getenv("OLD_ENCRYPTION_KEY") or os.getenv("ENCRYPTION_KEY", "")
    )
    parser.add_argument("--new-key", default=os.getenv("NEW_ENCRYPTION_KEY", ""))
    parser.add_argument("--old-version", type=int, default=int(os.getenv("ENCRYPTION_KEY_VERSION", "1")))
    parser.add_argument("--new-version", type=int, default=None)
    parser.add_argument(
        "--database-url", default=os.getenv("DATABASE_URL", "sqlite:///./data/whatsapp_bot.db")
    )
    args = parser.parse_args(argv)

    if not args.old_key or not args.new_key:
        print(
            "Error: Debes proporcionar --old-key (o OLD_ENCRYPTION_KEY) y --new-key (o NEW_ENCRYPTION_KEY).",
            file=sys.stderr,
        )
        return 1

    try:
        rotated_count = rotate_accounts_encryption_key(
            database_url=args.database_url,
            old_key_b64=args.old_key,
            new_key_b64=args.new_key,
            old_version=args.old_version,
            new_version=args.new_version,
        )
    except CryptoError as exc:
        print(f"Error de rotación de clave: {exc}", file=sys.stderr)
        return 1

    target_v = args.new_version if args.new_version is not None else (args.old_version + 1)
    print(
        f"Rotación completada con éxito: {rotated_count} cuenta(s) activa(s) recifrada(s) a key_version={target_v}. "
        "Actualiza ENCRYPTION_KEY y ENCRYPTION_KEY_VERSION en tu entorno y reinicia el servicio."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
