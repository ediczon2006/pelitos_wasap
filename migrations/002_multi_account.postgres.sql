-- ============================================================================
-- Migración 002: Soporte Multicuenta y Secretos AES-256-GCM (PostgreSQL 16+)
-- Preserva todos los datos existentes sin pérdida
-- ============================================================================

CREATE TABLE IF NOT EXISTS accounts (
    id BIGSERIAL PRIMARY KEY,
    phone VARCHAR(24) NOT NULL,
    phone_masked VARCHAR(24) NOT NULL,
    phone_number_id VARCHAR(32) NOT NULL UNIQUE,
    waba_id VARCHAR(32) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'inactive')),
    secrets_iv VARCHAR(64),
    secrets_ciphertext TEXT,
    secrets_auth_tag VARCHAR(64),
    key_version INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_accounts_status ON accounts(status);

ALTER TABLE users ADD COLUMN IF NOT EXISTS account_id BIGINT REFERENCES accounts(id) ON DELETE CASCADE;
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS account_id BIGINT REFERENCES accounts(id) ON DELETE CASCADE;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS account_id BIGINT REFERENCES accounts(id) ON DELETE CASCADE;
ALTER TABLE intents ADD COLUMN IF NOT EXISTS account_id BIGINT REFERENCES accounts(id) ON DELETE CASCADE;
ALTER TABLE escalations ADD COLUMN IF NOT EXISTS account_id BIGINT REFERENCES accounts(id) ON DELETE CASCADE;
ALTER TABLE catalog_items ADD COLUMN IF NOT EXISTS account_id BIGINT REFERENCES accounts(id) ON DELETE CASCADE;

-- Permitir que distintos números (cuentas) atiendan al mismo cliente con aislamiento total
ALTER TABLE users DROP CONSTRAINT IF EXISTS users_wa_id_key;
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_account_wa_id ON users(COALESCE(account_id, 0), wa_id);

-- Permitir que cada cuenta tenga su propio media_id por catálogo en Meta Media API
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.table_constraints
        WHERE table_name = 'catalog_items' AND constraint_type = 'PRIMARY KEY'
    ) THEN
        ALTER TABLE catalog_items DROP CONSTRAINT IF EXISTS catalog_items_pkey;
    END IF;
END $$;

CREATE UNIQUE INDEX IF NOT EXISTS idx_catalog_items_account_cat
    ON catalog_items(COALESCE(account_id, 0), catalog_id);

CREATE INDEX IF NOT EXISTS idx_conversations_account_user
    ON conversations(account_id, user_id, status);
