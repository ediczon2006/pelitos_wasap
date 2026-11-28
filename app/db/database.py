"""Dual-driver relational database manager with non-destructive multi-account migrations."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent.parent / "migrations"


class DatabaseManager:
    """Provides a unified relational SQL interface over PostgreSQL (psycopg) and SQLite."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url.strip()
        self._lock = threading.RLock()
        self._shared_sqlite_conn: sqlite3.Connection | None = None

        if self.database_url.startswith(("postgresql://", "postgres://")):
            self.dialect = "postgres"
            self._sqlite_path = ""
        elif self.database_url.startswith("sqlite:///"):
            self.dialect = "sqlite"
            raw_path = self.database_url[len("sqlite:///") :]
            self._sqlite_path = raw_path or ":memory:"
            if self._sqlite_path != ":memory:":
                Path(self._sqlite_path).parent.mkdir(parents=True, exist_ok=True)
            else:
                conn = sqlite3.connect(":memory:", check_same_thread=False)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON;")
                self._shared_sqlite_conn = conn
        else:
            raise ValueError("DATABASE_URL no soportada. Usa postgresql://... o sqlite:///...")

    def _adapt_sql(self, sql: str) -> str:
        if self.dialect == "postgres":
            return sql.replace("?", "%s")
        return sql

    @contextmanager
    def connection(self) -> Iterator[Any]:
        if self.dialect == "sqlite":
            with self._lock:
                if self._shared_sqlite_conn is not None:
                    try:
                        yield self._shared_sqlite_conn
                        self._shared_sqlite_conn.commit()
                    except Exception:
                        self._shared_sqlite_conn.rollback()
                        raise
                else:
                    conn = sqlite3.connect(self._sqlite_path, timeout=15.0)
                    conn.row_factory = sqlite3.Row
                    conn.execute("PRAGMA journal_mode = WAL;")
                    conn.execute("PRAGMA foreign_keys = ON;")
                    try:
                        yield conn
                        conn.commit()
                    except Exception:
                        conn.rollback()
                        raise
                    finally:
                        conn.close()
        else:
            import psycopg
            from psycopg.rows import dict_row

            conn = psycopg.connect(self.database_url, row_factory=dict_row)
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def initialize_schema(self) -> None:
        """Apply idempotent initial schema and non-destructive multi-account migration (002)."""
        if self.dialect == "postgres":
            ddl_001 = (MIGRATIONS_DIR / "001_initial_schema.postgres.sql").read_text(encoding="utf-8")
            ddl_002 = (MIGRATIONS_DIR / "002_multi_account.postgres.sql").read_text(encoding="utf-8")
            with self.connection() as conn, conn.cursor() as cur:
                cur.execute(ddl_001)
                cur.execute(ddl_002)
            return

        ddl_001 = (MIGRATIONS_DIR / "001_initial_schema.sqlite.sql").read_text(encoding="utf-8")
        with self.connection() as conn:
            conn.executescript(ddl_001)
            self._migrate_sqlite_multi_account(conn)

    @staticmethod
    def _sqlite_has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return any(str(r["name"]) == column for r in rows)

    def _migrate_sqlite_multi_account(self, conn: sqlite3.Connection) -> None:
        """Upgrade existing SQLite tables to multi-account schema without losing existing rows."""
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT NOT NULL,
                phone_masked TEXT NOT NULL,
                phone_number_id TEXT NOT NULL UNIQUE,
                waba_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'inactive')),
                secrets_iv TEXT,
                secrets_ciphertext TEXT,
                secrets_auth_tag TEXT,
                key_version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_accounts_status ON accounts(status);
            """
        )

        # Rebuild `users` if legacy `wa_id UNIQUE` single-account table exists without `account_id`
        if not self._sqlite_has_column(conn, "users", "account_id"):
            conn.execute("PRAGMA foreign_keys = OFF;")
            try:
                conn.executescript(
                    """
                    CREATE TABLE users_v2 (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        account_id INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
                        wa_id TEXT NOT NULL,
                        masked_phone TEXT NOT NULL,
                        profile_name TEXT,
                        customer_name TEXT,
                        need_summary TEXT,
                        contact_preference TEXT,
                        quote_request TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    INSERT INTO users_v2 (
                        id, account_id, wa_id, masked_phone, profile_name, customer_name,
                        need_summary, contact_preference, quote_request, created_at, updated_at
                    )
                    SELECT
                        id, NULL, wa_id, masked_phone, profile_name, customer_name,
                        need_summary, contact_preference, quote_request, created_at, updated_at
                    FROM users;
                    DROP TABLE users;
                    ALTER TABLE users_v2 RENAME TO users;
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_users_account_wa_id
                        ON users(COALESCE(account_id, 0), wa_id);
                    """
                )
            finally:
                conn.execute("PRAGMA foreign_keys = ON;")

        # Rebuild `catalog_items` if legacy PK was `catalog_id` alone without `account_id`
        if not self._sqlite_has_column(conn, "catalog_items", "account_id"):
            conn.execute("PRAGMA foreign_keys = OFF;")
            try:
                conn.executescript(
                    """
                    CREATE TABLE catalog_items_v2 (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        account_id INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
                        catalog_id TEXT NOT NULL,
                        visible_name TEXT NOT NULL,
                        filename TEXT NOT NULL,
                        caption TEXT NOT NULL,
                        keywords TEXT NOT NULL DEFAULT '[]',
                        sha256_hash TEXT NOT NULL,
                        file_size_bytes INTEGER NOT NULL,
                        mime_type TEXT NOT NULL,
                        media_id TEXT,
                        media_uploaded_at TEXT,
                        updated_at TEXT NOT NULL
                    );
                    INSERT INTO catalog_items_v2 (
                        account_id, catalog_id, visible_name, filename, caption, keywords,
                        sha256_hash, file_size_bytes, mime_type, media_id, media_uploaded_at, updated_at
                    )
                    SELECT
                        NULL, catalog_id, visible_name, filename, caption, keywords,
                        sha256_hash, file_size_bytes, mime_type, media_id, media_uploaded_at, updated_at
                    FROM catalog_items;
                    DROP TABLE catalog_items;
                    ALTER TABLE catalog_items_v2 RENAME TO catalog_items;
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_catalog_items_account_cat
                        ON catalog_items(COALESCE(account_id, 0), catalog_id);
                    """
                )
            finally:
                conn.execute("PRAGMA foreign_keys = ON;")

        for table in ("conversations", "messages", "intents", "escalations"):
            if not self._sqlite_has_column(conn, table, "account_id"):
                conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN account_id INTEGER REFERENCES accounts(id) ON DELETE CASCADE"
                )

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conversations_account_user ON conversations(account_id, user_id, status)"
        )

    def fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        adapted = self._adapt_sql(sql)
        with self.connection() as conn:
            cur = conn.execute(adapted, params)
            row = cur.fetchone()
            return dict(row) if row is not None else None

    def fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        adapted = self._adapt_sql(sql)
        with self.connection() as conn:
            cur = conn.execute(adapted, params)
            rows = cur.fetchall()
            return [dict(r) for r in rows]

    def execute_write(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        returning_id: bool = False,
    ) -> tuple[int, int | None]:
        """Execute an INSERT/UPDATE/DELETE and return (rowcount, inserted_id)."""
        adapted = self._adapt_sql(sql)
        with self.connection() as conn:
            if self.dialect == "postgres" and returning_id:
                adapted_ret = f"{adapted.rstrip(';')} RETURNING id"
                cur = conn.execute(adapted_ret, params)
                row = cur.fetchone()
                inserted_id = int(row["id"]) if row else None
                return cur.rowcount, inserted_id

            cur = conn.execute(adapted, params)
            inserted_id = int(cur.lastrowid) if returning_id and cur.lastrowid else None
            return cur.rowcount, inserted_id

    def close(self) -> None:
        with self._lock:
            if self._shared_sqlite_conn is not None:
                self._shared_sqlite_conn.close()
                self._shared_sqlite_conn = None
