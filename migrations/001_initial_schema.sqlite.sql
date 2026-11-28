-- ============================================================================
-- Esquema Relacional Compatible con SQLite (Desarrollo Local y Tests)
-- WhatsApp Business Cloud API + AI Bot
-- ============================================================================

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wa_id TEXT NOT NULL UNIQUE,
    masked_phone TEXT NOT NULL,
    profile_name TEXT,
    customer_name TEXT,
    need_summary TEXT,
    contact_preference TEXT,
    quote_request TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    phone_number_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'awaiting_info', 'escalated', 'closed')),
    current_intent TEXT,
    out_of_hours_notified INTEGER NOT NULL DEFAULT 0,
    last_user_message_at TEXT,
    last_bot_message_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_conversations_user_status
    ON conversations(user_id, status);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    wa_message_id TEXT NOT NULL UNIQUE,
    direction TEXT NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    message_type TEXT NOT NULL,
    body TEXT,
    media_metadata TEXT NOT NULL DEFAULT '{}',
    delivery_status TEXT NOT NULL DEFAULT 'received',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_conversation_created
    ON messages(conversation_id, created_at DESC);

CREATE TABLE IF NOT EXISTS intents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    category TEXT NOT NULL CHECK (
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
    confidence REAL NOT NULL CHECK (confidence >= 0.0 AND confidence <= 1.0),
    extracted_entities TEXT NOT NULL DEFAULT '{}',
    is_ambiguous INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_intents_conversation
    ON intents(conversation_id, created_at DESC);

CREATE TABLE IF NOT EXISTS conversation_states (
    conversation_id INTEGER PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
    flow_stage TEXT NOT NULL DEFAULT 'greeting',
    collected_fields TEXT NOT NULL DEFAULT '{}',
    missing_fields TEXT NOT NULL DEFAULT '[]',
    questions_asked_last_turn INTEGER NOT NULL DEFAULT 0,
    turn_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS escalations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    trigger_message_id INTEGER REFERENCES messages(id) ON DELETE SET NULL,
    reason_code TEXT NOT NULL,
    reason_detail TEXT,
    priority TEXT NOT NULL DEFAULT 'high'
        CHECK (priority IN ('normal', 'high', 'urgent')),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'assigned', 'resolved')),
    confirmation_sent INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_escalations_status_priority
    ON escalations(status, priority, created_at DESC);

CREATE TABLE IF NOT EXISTS catalog_items (
    catalog_id TEXT PRIMARY KEY,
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

