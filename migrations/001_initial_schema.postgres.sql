-- ============================================================================
-- Esquema Relacional de Producción (PostgreSQL 16+)
-- WhatsApp Business Cloud API + AI Bot
-- ============================================================================

CREATE TABLE IF NOT EXISTS users (
    id BIGSERIAL PRIMARY KEY,
    wa_id VARCHAR(32) NOT NULL UNIQUE,
    masked_phone VARCHAR(32) NOT NULL,
    profile_name VARCHAR(160),
    customer_name VARCHAR(160),
    need_summary TEXT,
    contact_preference VARCHAR(120),
    quote_request TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS conversations (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    phone_number_id VARCHAR(64) NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'awaiting_info', 'escalated', 'closed')),
    current_intent VARCHAR(40),
    out_of_hours_notified BOOLEAN NOT NULL DEFAULT FALSE,
    last_user_message_at TIMESTAMPTZ,
    last_bot_message_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_conversations_user_status
    ON conversations(user_id, status);

CREATE TABLE IF NOT EXISTS messages (
    id BIGSERIAL PRIMARY KEY,
    conversation_id BIGINT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wa_message_id VARCHAR(160) NOT NULL UNIQUE,
    direction VARCHAR(16) NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    message_type VARCHAR(32) NOT NULL,
    body TEXT,
    media_metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    delivery_status VARCHAR(32) NOT NULL DEFAULT 'received',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_messages_conversation_created
    ON messages(conversation_id, created_at DESC);

CREATE TABLE IF NOT EXISTS intents (
    id BIGSERIAL PRIMARY KEY,
    conversation_id BIGINT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    message_id BIGINT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    category VARCHAR(40) NOT NULL CHECK (
        category IN (
            'saludo',
            'información',
            'precios',
            'cotización',
            'soporte',
            'pedido',
            'horarios',
            'ubicación',
            'reclamo',
            'hablar con humano',
            'otro'
        )
    ),
    confidence DOUBLE PRECISION NOT NULL CHECK (confidence >= 0.0 AND confidence <= 1.0),
    extracted_entities JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_ambiguous BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_intents_conversation
    ON intents(conversation_id, created_at DESC);

CREATE TABLE IF NOT EXISTS conversation_states (
    conversation_id BIGINT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
    flow_stage VARCHAR(40) NOT NULL DEFAULT 'greeting',
    collected_fields JSONB NOT NULL DEFAULT '{}'::jsonb,
    missing_fields JSONB NOT NULL DEFAULT '[]'::jsonb,
    questions_asked_last_turn INTEGER NOT NULL DEFAULT 0,
    turn_count INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS escalations (
    id BIGSERIAL PRIMARY KEY,
    conversation_id BIGINT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    trigger_message_id BIGINT REFERENCES messages(id) ON DELETE SET NULL,
    reason_code VARCHAR(48) NOT NULL,
    reason_detail TEXT,
    priority VARCHAR(16) NOT NULL DEFAULT 'high'
        CHECK (priority IN ('normal', 'high', 'urgent')),
    status VARCHAR(24) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'assigned', 'resolved')),
    confirmation_sent BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_escalations_status_priority
    ON escalations(status, priority, created_at DESC);

CREATE TABLE IF NOT EXISTS catalog_items (
    catalog_id VARCHAR(64) PRIMARY KEY,
    visible_name VARCHAR(160) NOT NULL,
    filename VARCHAR(255) NOT NULL,
    caption TEXT NOT NULL,
    keywords JSONB NOT NULL DEFAULT '[]'::jsonb,
    sha256_hash VARCHAR(64) NOT NULL,
    file_size_bytes BIGINT NOT NULL,
    mime_type VARCHAR(120) NOT NULL,
    media_id VARCHAR(160),
    media_uploaded_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

