"""Small durable outbox for incoming FunPay chat alerts."""

DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS funpay_chat_notification_outbox (
    account_id BIGINT NOT NULL REFERENCES marketplace_accounts(id) ON DELETE CASCADE,
    chat_node TEXT NOT NULL,
    message_id BIGINT NOT NULL,
    destination BIGINT NOT NULL,
    body TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (account_id, chat_node, message_id, destination)
);
CREATE INDEX IF NOT EXISTS funpay_chat_notification_pending_idx
ON funpay_chat_notification_outbox (account_id, next_attempt) WHERE body IS NOT NULL;
"""

ENQUEUE = """
INSERT INTO funpay_chat_notification_outbox (account_id, chat_node, message_id, destination, body)
SELECT a.id, $3, $4, targets.chat_id, $5
FROM marketplace_accounts a
JOIN funpay_users u ON u.telegram_id = a.telegram_id
CROSS JOIN LATERAL (
    SELECT u.telegram_id AS chat_id
    UNION
    SELECT t.chat_id FROM funpay_notification_targets t
    WHERE t.telegram_id = u.telegram_id AND t.enabled
) targets
WHERE a.id = $1 AND a.telegram_id = $2 AND a.marketplace = 'funpay' AND u.notify_messages
ON CONFLICT DO NOTHING
"""

# The lease prevents two processes sending the same row concurrently. A process
# killed after Telegram accepts the send but before acknowledgement may resend it.
CLAIM = """
WITH next AS (
    SELECT o.account_id, o.chat_node, o.message_id, o.destination
    FROM funpay_chat_notification_outbox o
    JOIN marketplace_accounts a ON a.id = o.account_id
    JOIN funpay_users u ON u.telegram_id = a.telegram_id
    WHERE o.account_id = $1 AND a.telegram_id = $2 AND u.notify_messages
        AND o.body IS NOT NULL AND o.attempts < 8 AND o.next_attempt <= NOW()
        AND o.created_at > NOW() - INTERVAL '1 day'
        AND (o.destination = u.telegram_id OR EXISTS (
            SELECT 1 FROM funpay_notification_targets t
            WHERE t.telegram_id = u.telegram_id AND t.chat_id = o.destination AND t.enabled
        ))
    ORDER BY o.next_attempt, o.message_id
    LIMIT 1
    FOR UPDATE OF o SKIP LOCKED
)
UPDATE funpay_chat_notification_outbox o
SET attempts = attempts + 1, next_attempt = NOW() + INTERVAL '90 seconds'
FROM next WHERE (o.account_id, o.chat_node, o.message_id, o.destination)
              = (next.account_id, next.chat_node, next.message_id, next.destination)
RETURNING o.chat_node, o.message_id, o.destination, o.body, o.attempts
"""

FINISH = """
UPDATE funpay_chat_notification_outbox
SET body = CASE WHEN $6::INTEGER IS NULL OR attempts >= 8 THEN NULL ELSE body END,
    next_attempt = NOW() + COALESCE($6::INTEGER, 0) * INTERVAL '1 second'
WHERE account_id = $1 AND chat_node = $2 AND message_id = $3 AND destination = $4
      AND attempts = $5
"""

DISCARD_DISABLED = """
UPDATE funpay_chat_notification_outbox o SET body = NULL
FROM marketplace_accounts a JOIN funpay_users u ON u.telegram_id = a.telegram_id
WHERE o.account_id = a.id AND o.account_id = $1 AND a.telegram_id = $2 AND o.body IS NOT NULL
AND (NOT u.notify_messages OR
     (o.destination <> u.telegram_id AND NOT EXISTS (
         SELECT 1 FROM funpay_notification_targets t
         WHERE t.telegram_id = u.telegram_id AND t.chat_id = o.destination AND t.enabled
     )))
"""

PRUNE = """
DELETE FROM funpay_chat_notification_outbox WHERE account_id = $1
AND ((body IS NOT NULL AND created_at <= NOW() - INTERVAL '1 day')
     OR created_at <= NOW() - INTERVAL '7 days')
"""
