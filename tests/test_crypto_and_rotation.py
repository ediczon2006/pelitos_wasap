"""Mandatory tests for AES-256-GCM encryption, IV uniqueness, auth tag integrity, key rotation, and non-destructive DB migration."""

from __future__ import annotations

import base64
import os
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from app.config import BASE_DIR
from app.crypto import CryptoError, EncryptedEnvelope, EncryptionManager
from app.db.database import DatabaseManager
from app.db.repository import ConversationRepository
from app.services.account_service import AccountService
from rotate_key import rotate_accounts_encryption_key


def _random_b64_key() -> str:
    return base64.b64encode(os.urandom(32)).decode("ascii")


def test_aes_256_gcm_roundtrip_distinct_iv_and_tamper_detection():
    key_a = _random_b64_key()
    key_b = _random_b64_key()
    mgr_a = EncryptionManager(primary_key_b64=key_a, primary_version=1)
    mgr_b = EncryptionManager(primary_key_b64=key_b, primary_version=1)

    secret_text = "EAAG_super_secret_system_user_token_99887766"
    env1 = mgr_a.encrypt_str(secret_text, aad="109876543210")
    env2 = mgr_a.encrypt_str(secret_text, aad="109876543210")

    # 1. decrypt(encrypt(x)) == x
    assert mgr_a.decrypt_str(env1, aad="109876543210") == secret_text
    assert mgr_a.decrypt_str(env2, aad="109876543210") == secret_text

    # 2. Fresh random 12-byte IV every time -> distinct IV and distinct ciphertext
    assert len(base64.b64decode(env1.iv_b64)) == 12
    assert len(base64.b64decode(env1.auth_tag_b64)) == 16
    assert env1.iv_b64 != env2.iv_b64
    assert env1.ciphertext_b64 != env2.ciphertext_b64

    # 3. Fails if 16-byte authentication tag is altered by 1 bit
    raw_tag = bytearray(base64.b64decode(env1.auth_tag_b64))
    raw_tag[0] ^= 0x01
    tampered_tag_env = EncryptedEnvelope(
        iv_b64=env1.iv_b64,
        ciphertext_b64=env1.ciphertext_b64,
        auth_tag_b64=base64.b64encode(bytes(raw_tag)).decode("ascii"),
        key_version=env1.key_version,
    )
    with pytest.raises(CryptoError):
        mgr_a.decrypt_str(tampered_tag_env, aad="109876543210")

    # 4. Fails if decrypted with wrong key or swapped AAD (phone_number_id)
    with pytest.raises(CryptoError):
        mgr_b.decrypt_str(env1, aad="109876543210")

    with pytest.raises(CryptoError):
        mgr_a.decrypt_str(env1, aad="999999999999")


def test_key_rotation_script_reencrypts_active_accounts_with_new_iv_and_version(
    tmp_path: Path, test_settings
):
    db_file = tmp_path / "rotation_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    old_key = _random_b64_key()
    new_key = _random_b64_key()

    cfg_v1 = replace(test_settings, database_url=db_url, encryption_key=old_key, encryption_key_version=1)
    db = DatabaseManager(db_url)
    db.initialize_schema()
    repo = ConversationRepository(db)
    acct_svc_v1 = AccountService(
        settings=cfg_v1,
        repository=repo,
        encryption=EncryptionManager(primary_key_b64=old_key, primary_version=1),
    )
    acct_svc_v1.upsert_account(
        phone="+51927301122",
        phone_number_id="111222333444",
        waba_id="999888777666",
        access_token="EAAG_token_original_v1",
        app_secret="app_secret_original_v1",
        verify_token="verify_token_original_v1_long",
    )
    before_row = repo.get_account_row_by_phone_id("111222333444")
    old_iv = before_row["secrets_iv"]
    db.close()

    # Execute rotate-key logic from v1 -> v2
    rotated = rotate_accounts_encryption_key(
        database_url=db_url,
        old_key_b64=old_key,
        new_key_b64=new_key,
        old_version=1,
        new_version=2,
    )
    assert rotated == 1

    # Verify new key decrypts cleanly, key_version == 2, IV changed, and old key can no longer decrypt
    db2 = DatabaseManager(db_url)
    repo2 = ConversationRepository(db2)
    after_row = repo2.get_account_row_by_phone_id("111222333444")
    assert after_row["key_version"] == 2
    assert after_row["secrets_iv"] != old_iv

    cfg_v2 = replace(test_settings, database_url=db_url, encryption_key=new_key, encryption_key_version=2)
    acct_svc_v2 = AccountService(
        settings=cfg_v2,
        repository=repo2,
        encryption=EncryptionManager(primary_key_b64=new_key, primary_version=2),
    )
    dec = acct_svc_v2.get_active_account("111222333444")
    assert dec is not None
    assert dec.access_token == "EAAG_token_original_v1"
    assert dec.verify_token == "verify_token_original_v1_long"

    # Old key manager fails to decrypt v2 row
    wrong_mgr = EncryptionManager(primary_key_b64=old_key, primary_version=2)
    with pytest.raises(CryptoError):
        wrong_mgr.decrypt_json(
            EncryptedEnvelope(
                iv_b64=after_row["secrets_iv"],
                ciphertext_b64=after_row["secrets_ciphertext"],
                auth_tag_b64=after_row["secrets_auth_tag"],
                key_version=2,
            ),
            aad="111222333444",
        )
    db2.close()


def test_non_destructive_migration_preserves_existing_single_account_data(tmp_path: Path, test_settings):
    legacy_db_path = tmp_path / "legacy_single_account.db"
    ddl_001 = (BASE_DIR / "migrations" / "001_initial_schema.sqlite.sql").read_text(encoding="utf-8")

    # Create pre-multi-account database with real customer & message rows
    raw_conn = sqlite3.connect(legacy_db_path)
    raw_conn.executescript(ddl_001)
    raw_conn.execute(
        "INSERT INTO users (wa_id, masked_phone, profile_name, customer_name, created_at, updated_at) "
        "VALUES ('51987654321', '519****4321', 'Rosa', 'Rosa Pérez', '2026-11-01T00:00:00Z', '2026-11-01T00:00:00Z')"
    )
    raw_conn.execute(
        "INSERT INTO conversations (user_id, phone_number_id, status, created_at, updated_at) "
        "VALUES (1, '109876543210', 'active', '2026-11-01T00:00:00Z', '2026-11-01T00:00:00Z')"
    )
    raw_conn.execute(
        "INSERT INTO messages (conversation_id, user_id, wa_message_id, direction, message_type, body, created_at) "
        "VALUES (1, 1, 'wamid.LEGACY_MSG_1', 'inbound', 'text', 'Hola Pelitos', '2026-11-01T00:00:00Z')"
    )
    raw_conn.commit()
    raw_conn.close()

    # Run new DatabaseManager + legacy env bootstrap
    db_url = f"sqlite:///{legacy_db_path.as_posix()}"
    cfg = replace(test_settings, database_url=db_url)
    db = DatabaseManager(db_url)
    db.initialize_schema()
    repo = ConversationRepository(db)
    acct_svc = AccountService(
        settings=cfg,
        repository=repo,
        encryption=EncryptionManager(cfg.encryption_key, 1),
    )
    bootstrapped = acct_svc.bootstrap_legacy_env_if_needed()
    assert bootstrapped is True

    # Verify zero data loss & automatic backfill of account_id = 1
    user_row = db.fetch_one("SELECT * FROM users WHERE wa_id = ?", ("51987654321",))
    msg_row = db.fetch_one("SELECT * FROM messages WHERE wa_message_id = ?", ("wamid.LEGACY_MSG_1",))
    assert user_row is not None and user_row["customer_name"] == "Rosa Pérez"
    assert user_row["account_id"] == 1
    assert msg_row is not None and msg_row["account_id"] == 1
    db.close()
