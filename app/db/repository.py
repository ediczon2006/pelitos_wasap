"""Transactional multi-account repository for accounts, users, conversations, messages, intents, states, escalations, and catalogs."""

from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime
from typing import Any

from app.db.database import DatabaseManager
from app.logging_config import mask_phone
from app.models.domain import ExtractedLeadData, IntentCategory


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_json_field(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return default
    return default


class ConversationRepository:
    """Encapsulates relational persistence, multi-account tenant isolation, and idempotency."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def ping(self) -> bool:
        row = self.db.fetch_one("SELECT 1 AS ok")
        return bool(row and row.get("ok") == 1)

    def get_dashboard_metrics(self, since_utc_iso: str) -> dict[str, Any]:
        """Aggregate non-sensitive operational metrics for the `/panel` Inicio tab."""
        in_row = self.db.fetch_one(
            "SELECT COUNT(*) AS cnt FROM messages WHERE direction = 'inbound' AND created_at >= ?",
            (since_utc_iso,),
        )
        out_row = self.db.fetch_one(
            "SELECT COUNT(*) AS cnt FROM messages WHERE direction = 'outbound' AND created_at >= ?",
            (since_utc_iso,),
        )
        sync_row = self.db.fetch_one("SELECT MAX(updated_at) AS last_sync FROM catalog_items")
        esc_row = self.db.fetch_one("SELECT COUNT(*) AS cnt FROM escalations WHERE status = 'pending'")
        acc_row = self.db.fetch_one("SELECT COUNT(*) AS cnt FROM accounts WHERE status = 'active'")
        return {
            "inbound_today": int(in_row["cnt"]) if in_row else 0,
            "outbound_today": int(out_row["cnt"]) if out_row else 0,
            "last_catalog_sync_at": sync_row.get("last_sync") if sync_row else None,
            "pending_escalations": int(esc_row["cnt"]) if esc_row else 0,
            "active_accounts": int(acc_row["cnt"]) if acc_row else 0,
        }

    # -------------------------------------------------------------------------
    # Multi-Account Encrypted Config Persistence
    # -------------------------------------------------------------------------
    def count_accounts(self) -> int:
        row = self.db.fetch_one("SELECT COUNT(*) AS cnt FROM accounts")
        return int(row["cnt"]) if row else 0

    def upsert_account_row(
        self,
        phone: str,
        phone_masked: str,
        phone_number_id: str,
        waba_id: str,
        secrets_iv: str,
        secrets_ciphertext: str,
        secrets_auth_tag: str,
        key_version: int,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        self.db.execute_write(
            """
            INSERT INTO accounts (
                phone, phone_masked, phone_number_id, waba_id, status,
                secrets_iv, secrets_ciphertext, secrets_auth_tag, key_version,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
            ON CONFLICT(phone_number_id) DO UPDATE SET
                phone = excluded.phone,
                phone_masked = excluded.phone_masked,
                waba_id = excluded.waba_id,
                status = 'active',
                secrets_iv = excluded.secrets_iv,
                secrets_ciphertext = excluded.secrets_ciphertext,
                secrets_auth_tag = excluded.secrets_auth_tag,
                key_version = excluded.key_version,
                updated_at = excluded.updated_at
            """,
            (
                phone,
                phone_masked,
                phone_number_id,
                waba_id,
                secrets_iv,
                secrets_ciphertext,
                secrets_auth_tag,
                key_version,
                now,
                now,
            ),
        )
        row = self.db.fetch_one(
            """
            SELECT id, phone_number_id, waba_id, phone_masked, status, key_version, created_at, updated_at
            FROM accounts WHERE phone_number_id = ?
            """,
            (phone_number_id,),
        )
        if not row:
            raise RuntimeError("No se pudo guardar la cuenta.")
        return row

    def get_account_row_by_phone_id(self, phone_number_id: str) -> dict[str, Any] | None:
        return self.db.fetch_one(
            "SELECT * FROM accounts WHERE phone_number_id = ?",
            (phone_number_id,),
        )

    def list_active_account_rows(self) -> list[dict[str, Any]]:
        return self.db.fetch_all("SELECT * FROM accounts WHERE status = 'active' ORDER BY id ASC")

    def list_accounts_public_rows(self) -> list[dict[str, Any]]:
        """Return strictly non-sensitive columns for GET /admin/accounts."""
        return self.db.fetch_all(
            """
            SELECT id, phone_number_id, waba_id, phone_masked, status, key_version, created_at, updated_at
            FROM accounts
            ORDER BY id ASC
            """
        )

    def deactivate_account_row(self, phone_number_id: str) -> dict[str, Any] | None:
        existing = self.db.fetch_one(
            "SELECT id, phone_number_id FROM accounts WHERE phone_number_id = ?",
            (phone_number_id,),
        )
        if not existing:
            return None

        now = utc_now_iso()
        acct_id = int(existing["id"])
        self.db.execute_write(
            """
            UPDATE accounts
            SET status = 'inactive',
                secrets_iv = NULL,
                secrets_ciphertext = NULL,
                secrets_auth_tag = NULL,
                updated_at = ?
            WHERE id = ?
            """,
            (now, acct_id),
        )
        self.clear_all_catalog_items(account_id=acct_id)
        return self.db.fetch_one(
            """
            SELECT id, phone_number_id, waba_id, phone_masked, status, key_version, created_at, updated_at
            FROM accounts WHERE id = ?
            """,
            (acct_id,),
        )

    def backfill_null_account_ids(self, account_id: int) -> None:
        """Assign pre-migration legacy rows (`account_id IS NULL`) to the bootstrapped initial account."""
        for table in ("users", "conversations", "messages", "intents", "escalations", "catalog_items"):
            self.db.execute_write(
                f"UPDATE {table} SET account_id = ? WHERE account_id IS NULL",
                (account_id,),
            )

    # -------------------------------------------------------------------------
    # Users, Conversations, Messages, Intents, States, Escalations (Isolated by account_id)
    # -------------------------------------------------------------------------
    def get_or_create_user(
        self,
        wa_id: str,
        profile_name: str | None = None,
        account_id: int | None = None,
    ) -> dict[str, Any]:
        if account_id is not None:
            existing = self.db.fetch_one(
                "SELECT * FROM users WHERE account_id = ? AND wa_id = ?",
                (account_id, wa_id),
            )
        else:
            existing = self.db.fetch_one(
                "SELECT * FROM users WHERE account_id IS NULL AND wa_id = ?",
                (wa_id,),
            )

        now = utc_now_iso()
        if existing:
            if profile_name and profile_name != existing.get("profile_name"):
                self.db.execute_write(
                    "UPDATE users SET profile_name = ?, updated_at = ? WHERE id = ?",
                    (profile_name, now, existing["id"]),
                )
                existing["profile_name"] = profile_name
            return existing

        masked = mask_phone(wa_id)
        with contextlib.suppress(Exception):
            self.db.execute_write(
                """
                INSERT INTO users (account_id, wa_id, masked_phone, profile_name, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (account_id, wa_id, masked, profile_name, now, now),
            )

        if account_id is not None:
            created = self.db.fetch_one(
                "SELECT * FROM users WHERE account_id = ? AND wa_id = ?",
                (account_id, wa_id),
            )
        else:
            created = self.db.fetch_one(
                "SELECT * FROM users WHERE account_id IS NULL AND wa_id = ?",
                (wa_id,),
            )
        if not created:
            raise RuntimeError("No se pudo crear ni recuperar el usuario.")
        return created

    def update_user_lead_data(self, user_id: int, extracted: ExtractedLeadData) -> dict[str, Any]:
        updates = extracted.non_empty_dict()
        if not updates:
            row = self.db.fetch_one("SELECT * FROM users WHERE id = ?", (user_id,))
            return row or {}

        column_map = {
            "customer_name": "customer_name",
            "need": "need_summary",
            "contact_preference": "contact_preference",
            "quote_request": "quote_request",
        }
        set_clauses: list[str] = []
        params: list[Any] = []
        for field_name, value in updates.items():
            col = column_map[field_name]
            set_clauses.append(f"{col} = ?")
            params.append(value)

        set_clauses.append("updated_at = ?")
        params.append(utc_now_iso())
        params.append(user_id)

        sql = f"UPDATE users SET {', '.join(set_clauses)} WHERE id = ?"
        self.db.execute_write(sql, tuple(params))
        return self.db.fetch_one("SELECT * FROM users WHERE id = ?", (user_id,)) or {}

    def get_or_create_active_conversation(
        self,
        user_id: int,
        phone_number_id: str,
        account_id: int | None = None,
    ) -> dict[str, Any]:
        if account_id is not None:
            existing = self.db.fetch_one(
                """
                SELECT * FROM conversations
                WHERE account_id = ? AND user_id = ? AND status != 'closed'
                ORDER BY id DESC LIMIT 1
                """,
                (account_id, user_id),
            )
        else:
            existing = self.db.fetch_one(
                """
                SELECT * FROM conversations
                WHERE user_id = ? AND phone_number_id = ? AND status != 'closed'
                ORDER BY id DESC LIMIT 1
                """,
                (user_id, phone_number_id),
            )
        if existing:
            return existing

        now = utc_now_iso()
        _, conv_id = self.db.execute_write(
            """
            INSERT INTO conversations (
                account_id, user_id, phone_number_id, status, out_of_hours_notified, created_at, updated_at
            )
            VALUES (?, ?, ?, 'active', ?, ?, ?)
            """,
            (
                account_id,
                user_id,
                phone_number_id,
                False if self.db.dialect == "postgres" else 0,
                now,
                now,
            ),
            returning_id=True,
        )
        self.db.execute_write(
            """
            INSERT INTO conversation_states (
                conversation_id, flow_stage, collected_fields, missing_fields,
                questions_asked_last_turn, turn_count, updated_at
            )
            VALUES (?, 'greeting', ?, ?, 0, 0, ?)
            ON CONFLICT(conversation_id) DO NOTHING
            """,
            (conv_id, "{}", "[]", now),
        )
        created = self.db.fetch_one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
        if not created:
            raise RuntimeError("No se pudo crear la conversación activa.")
        return created

    def record_inbound_message_idempotent(
        self,
        conversation_id: int,
        user_id: int,
        wa_message_id: str,
        message_type: str,
        body: str,
        media_metadata: dict[str, Any] | None = None,
        account_id: int | None = None,
    ) -> tuple[bool, int | None]:
        """Atomically insert an inbound WhatsApp message; ignore duplicate `wa_message_id`."""
        now = utc_now_iso()
        meta_json = json.dumps(media_metadata or {}, ensure_ascii=False)
        rowcount, msg_id = self.db.execute_write(
            """
            INSERT INTO messages (
                account_id, conversation_id, user_id, wa_message_id, direction,
                message_type, body, media_metadata, delivery_status, created_at
            )
            VALUES (?, ?, ?, ?, 'inbound', ?, ?, ?, 'received', ?)
            ON CONFLICT(wa_message_id) DO NOTHING
            """,
            (account_id, conversation_id, user_id, wa_message_id, message_type, body, meta_json, now),
            returning_id=True,
        )
        if rowcount == 0 or msg_id is None:
            return False, None

        self.db.execute_write(
            "UPDATE conversations SET last_user_message_at = ?, updated_at = ? WHERE id = ?",
            (now, now, conversation_id),
        )
        return True, msg_id

    def record_outbound_message(
        self,
        conversation_id: int,
        user_id: int,
        wa_message_id: str,
        message_type: str,
        body: str,
        media_metadata: dict[str, Any] | None = None,
        account_id: int | None = None,
    ) -> int | None:
        now = utc_now_iso()
        meta_json = json.dumps(media_metadata or {}, ensure_ascii=False)
        _, msg_id = self.db.execute_write(
            """
            INSERT INTO messages (
                account_id, conversation_id, user_id, wa_message_id, direction,
                message_type, body, media_metadata, delivery_status, created_at
            )
            VALUES (?, ?, ?, ?, 'outbound', ?, ?, ?, 'sent', ?)
            ON CONFLICT(wa_message_id) DO NOTHING
            """,
            (account_id, conversation_id, user_id, wa_message_id, message_type, body, meta_json, now),
            returning_id=True,
        )
        self.db.execute_write(
            "UPDATE conversations SET last_bot_message_at = ?, updated_at = ? WHERE id = ?",
            (now, now, conversation_id),
        )
        return msg_id

    def update_message_delivery_status(
        self,
        wa_message_id: str,
        status: str,
        account_id: int | None = None,
    ) -> None:
        if account_id is not None:
            self.db.execute_write(
                "UPDATE messages SET delivery_status = ? WHERE wa_message_id = ? AND account_id = ?",
                (status, wa_message_id, account_id),
            )
        else:
            self.db.execute_write(
                "UPDATE messages SET delivery_status = ? WHERE wa_message_id = ?",
                (status, wa_message_id),
            )

    def get_recent_messages(self, conversation_id: int, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.db.fetch_all(
            """
            SELECT id, direction, message_type, body, created_at
            FROM messages
            WHERE conversation_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (conversation_id, limit),
        )
        rows.reverse()
        return rows

    def record_intent(
        self,
        conversation_id: int,
        message_id: int,
        category: IntentCategory,
        confidence: float,
        extracted_entities: dict[str, Any],
        is_ambiguous: bool,
        account_id: int | None = None,
    ) -> int | None:
        now = utc_now_iso()
        entities_json = json.dumps(extracted_entities, ensure_ascii=False)
        ambiguous_val = bool(is_ambiguous) if self.db.dialect == "postgres" else int(bool(is_ambiguous))
        _, intent_id = self.db.execute_write(
            """
            INSERT INTO intents (
                account_id, conversation_id, message_id, category, confidence,
                extracted_entities, is_ambiguous, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                conversation_id,
                message_id,
                category.value,
                max(0.0, min(1.0, float(confidence))),
                entities_json,
                ambiguous_val,
                now,
            ),
            returning_id=True,
        )
        return intent_id

    def get_conversation_state(self, conversation_id: int) -> dict[str, Any]:
        row = self.db.fetch_one(
            "SELECT * FROM conversation_states WHERE conversation_id = ?",
            (conversation_id,),
        )
        if not row:
            return {
                "conversation_id": conversation_id,
                "flow_stage": "greeting",
                "collected_fields": {},
                "missing_fields": [],
                "questions_asked_last_turn": 0,
                "turn_count": 0,
            }
        row["collected_fields"] = _parse_json_field(row.get("collected_fields"), {})
        row["missing_fields"] = _parse_json_field(row.get("missing_fields"), [])
        return row

    def upsert_conversation_state(
        self,
        conversation_id: int,
        flow_stage: str,
        collected_fields: dict[str, Any],
        missing_fields: list[str],
        questions_asked_last_turn: int,
        turn_count: int,
    ) -> None:
        now = utc_now_iso()
        collected_json = json.dumps(collected_fields, ensure_ascii=False)
        missing_json = json.dumps(missing_fields, ensure_ascii=False)
        self.db.execute_write(
            """
            INSERT INTO conversation_states (
                conversation_id, flow_stage, collected_fields, missing_fields,
                questions_asked_last_turn, turn_count, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(conversation_id) DO UPDATE SET
                flow_stage = excluded.flow_stage,
                collected_fields = excluded.collected_fields,
                missing_fields = excluded.missing_fields,
                questions_asked_last_turn = excluded.questions_asked_last_turn,
                turn_count = excluded.turn_count,
                updated_at = excluded.updated_at
            """,
            (
                conversation_id,
                flow_stage,
                collected_json,
                missing_json,
                questions_asked_last_turn,
                turn_count,
                now,
            ),
        )

    def update_conversation_status(
        self,
        conversation_id: int,
        status: str,
        current_intent: str | None = None,
        out_of_hours_notified: bool | None = None,
    ) -> None:
        now = utc_now_iso()
        clauses = ["status = ?", "updated_at = ?"]
        params: list[Any] = [status, now]
        if current_intent is not None:
            clauses.append("current_intent = ?")
            params.append(current_intent)
        if out_of_hours_notified is not None:
            val = (
                bool(out_of_hours_notified)
                if self.db.dialect == "postgres"
                else int(bool(out_of_hours_notified))
            )
            clauses.append("out_of_hours_notified = ?")
            params.append(val)
        params.append(conversation_id)
        self.db.execute_write(
            f"UPDATE conversations SET {', '.join(clauses)} WHERE id = ?",
            tuple(params),
        )

    def create_escalation(
        self,
        conversation_id: int,
        user_id: int,
        trigger_message_id: int | None,
        reason_code: str,
        reason_detail: str,
        priority: str = "high",
        account_id: int | None = None,
    ) -> int:
        now = utc_now_iso()
        safe_priority = priority if priority in {"normal", "high", "urgent"} else "high"
        false_val = False if self.db.dialect == "postgres" else 0
        _, esc_id = self.db.execute_write(
            """
            INSERT INTO escalations (
                account_id, conversation_id, user_id, trigger_message_id,
                reason_code, reason_detail, priority, status, confirmation_sent, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                account_id,
                conversation_id,
                user_id,
                trigger_message_id,
                reason_code,
                reason_detail,
                safe_priority,
                false_val,
                now,
            ),
            returning_id=True,
        )
        self.update_conversation_status(conversation_id, status="escalated")
        return int(esc_id or 0)

    def mark_escalation_confirmation_sent(self, escalation_id: int) -> None:
        true_val = True if self.db.dialect == "postgres" else 1
        self.db.execute_write(
            "UPDATE escalations SET confirmation_sent = ? WHERE id = ?",
            (true_val, escalation_id),
        )

    def resolve_escalation(self, conversation_id: int) -> bool:
        now = utc_now_iso()
        rowcount, _ = self.db.execute_write(
            """
            UPDATE escalations
            SET status = 'resolved', resolved_at = ?
            WHERE conversation_id = ? AND status != 'resolved'
            """,
            (now, conversation_id),
        )
        self.update_conversation_status(conversation_id, status="active")
        return rowcount > 0

    # -------------------------------------------------------------------------
    # Catalog items cache & hash persistence (Isolated per account_id)
    # -------------------------------------------------------------------------
    def list_catalog_items(self, account_id: int | None = None) -> list[dict[str, Any]]:
        if account_id is not None:
            rows = self.db.fetch_all(
                "SELECT * FROM catalog_items WHERE account_id = ? ORDER BY catalog_id ASC",
                (account_id,),
            )
        else:
            rows = self.db.fetch_all(
                "SELECT * FROM catalog_items WHERE account_id IS NULL ORDER BY catalog_id ASC"
            )
        for row in rows:
            row["keywords"] = _parse_json_field(row.get("keywords"), [])
        return rows

    def get_catalog_item(self, catalog_id: str, account_id: int | None = None) -> dict[str, Any] | None:
        if account_id is not None:
            row = self.db.fetch_one(
                "SELECT * FROM catalog_items WHERE account_id = ? AND catalog_id = ?",
                (account_id, catalog_id),
            )
        else:
            row = self.db.fetch_one(
                "SELECT * FROM catalog_items WHERE account_id IS NULL AND catalog_id = ?",
                (catalog_id,),
            )
        if row:
            row["keywords"] = _parse_json_field(row.get("keywords"), [])
        return row

    def clear_all_catalog_items(self, account_id: int | None = None) -> int:
        if account_id is not None:
            rowcount, _ = self.db.execute_write(
                "DELETE FROM catalog_items WHERE account_id = ?",
                (account_id,),
            )
        else:
            rowcount, _ = self.db.execute_write("DELETE FROM catalog_items WHERE account_id IS NULL")
        return rowcount

    def upsert_catalog_item(
        self,
        catalog_id: str,
        visible_name: str,
        filename: str,
        caption: str,
        keywords: list[str],
        sha256_hash: str,
        file_size_bytes: int,
        mime_type: str,
        media_id: str | None,
        media_uploaded_at: str | None,
        account_id: int | None = None,
    ) -> None:
        now = utc_now_iso()
        keywords_json = json.dumps(keywords, ensure_ascii=False)
        existing = self.get_catalog_item(catalog_id=catalog_id, account_id=account_id)
        if existing:
            if account_id is not None:
                self.db.execute_write(
                    """
                    UPDATE catalog_items SET
                        visible_name = ?, filename = ?, caption = ?, keywords = ?,
                        sha256_hash = ?, file_size_bytes = ?, mime_type = ?,
                        media_id = ?, media_uploaded_at = ?, updated_at = ?
                    WHERE account_id = ? AND catalog_id = ?
                    """,
                    (
                        visible_name,
                        filename,
                        caption,
                        keywords_json,
                        sha256_hash,
                        file_size_bytes,
                        mime_type,
                        media_id,
                        media_uploaded_at,
                        now,
                        account_id,
                        catalog_id,
                    ),
                )
            else:
                self.db.execute_write(
                    """
                    UPDATE catalog_items SET
                        visible_name = ?, filename = ?, caption = ?, keywords = ?,
                        sha256_hash = ?, file_size_bytes = ?, mime_type = ?,
                        media_id = ?, media_uploaded_at = ?, updated_at = ?
                    WHERE account_id IS NULL AND catalog_id = ?
                    """,
                    (
                        visible_name,
                        filename,
                        caption,
                        keywords_json,
                        sha256_hash,
                        file_size_bytes,
                        mime_type,
                        media_id,
                        media_uploaded_at,
                        now,
                        catalog_id,
                    ),
                )
        else:
            self.db.execute_write(
                """
                INSERT INTO catalog_items (
                    account_id, catalog_id, visible_name, filename, caption, keywords,
                    sha256_hash, file_size_bytes, mime_type, media_id, media_uploaded_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    catalog_id,
                    visible_name,
                    filename,
                    caption,
                    keywords_json,
                    sha256_hash,
                    file_size_bytes,
                    mime_type,
                    media_id,
                    media_uploaded_at,
                    now,
                ),
            )
