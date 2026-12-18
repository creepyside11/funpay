-- Deployed AutoSmm 1.4 table shapes, before this upgrade added its gate,
-- per-binding identity and link revision. Only fictional rows are seeded.
CREATE TABLE autosmm_settings (
    telegram_id BIGINT PRIMARY KEY REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
    api_base_url TEXT NOT NULL DEFAULT 'https://smmway.ru/api/v2',
    api_token_enc TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ai_url TEXT, ai_token_enc TEXT, ai_model TEXT, ai_sample TEXT, ai_markup TEXT, last_bulk_report TEXT
);
CREATE TABLE autosmm_lot_rules (
    id BIGSERIAL PRIMARY KEY,
    telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
    lot_id TEXT NOT NULL, lot_title TEXT NOT NULL, service_id BIGINT NOT NULL,
    quantity_per_unit INTEGER NOT NULL, enabled BOOLEAN NOT NULL DEFAULT TRUE,
    refill_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    min_units INTEGER, max_units INTEGER, marker TEXT,
    UNIQUE (telegram_id, lot_id)
);
CREATE TABLE autosmm_publications (
    telegram_id BIGINT REFERENCES autosmm_settings(telegram_id) ON DELETE CASCADE,
    service_id BIGINT NOT NULL, node_id BIGINT NOT NULL, marker TEXT NOT NULL,
    min_units INTEGER NOT NULL, max_units INTEGER NOT NULL, refill BOOLEAN NOT NULL,
    accepted BOOLEAN NOT NULL DEFAULT FALSE, offer_hint BIGINT,
    PRIMARY KEY (telegram_id, service_id)
);
CREATE TABLE autosmm_jobs (
    id BIGSERIAL PRIMARY KEY,
    telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
    order_id TEXT NOT NULL, chat_id TEXT NOT NULL, chat_name TEXT, buyer_id BIGINT,
    rule_id BIGINT REFERENCES autosmm_lot_rules(id) ON DELETE SET NULL, lot_title TEXT NOT NULL,
    service_id BIGINT NOT NULL, quantity_per_unit INTEGER NOT NULL, purchased_units INTEGER NOT NULL,
    total_quantity INTEGER NOT NULL, target_url TEXT, smm_order_id TEXT, smm_status TEXT,
    refill_enabled BOOLEAN NOT NULL DEFAULT FALSE, refill_id TEXT, refill_status TEXT,
    status TEXT NOT NULL DEFAULT 'awaiting_link', error_text TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    seller_id BIGINT, prompt_state TEXT, prompt_attempts INTEGER NOT NULL DEFAULT 0, prompt_next_at TIMESTAMPTZ,
    UNIQUE (telegram_id, order_id)
);
CREATE INDEX autosmm_jobs_status_idx ON autosmm_jobs (telegram_id, status, updated_at DESC);
