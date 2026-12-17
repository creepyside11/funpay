"""Owner-only canned replies for one FunPay account. No message sending here."""
from __future__ import annotations

import re
import secrets

DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS funpay_quick_replies (
    id TEXT PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES marketplace_accounts(id) ON DELETE CASCADE,
    title TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 42),
    body TEXT NOT NULL CHECK (char_length(body) BETWEEN 1 AND 1200),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS funpay_quick_replies_account_idx ON funpay_quick_replies(account_id);
"""
MAX_TEMPLATES = 24


async def perform(db, owner_id, account_id, payload):
    operation = payload.get("operation")
    ident = payload.get("id")
    if ident is not None and (not isinstance(ident, str) or not re.fullmatch(r"[a-f0-9]{24}", ident)):
        raise ValueError("Шаблон не найден.")
    if operation == "save":
        title, body = payload.get("title"), payload.get("text")
        if not isinstance(title, str) or not isinstance(body, str):
            raise ValueError("Введите название и текст шаблона.")
        title, body = " ".join(title.split()), body.strip()
        if not 1 <= len(title) <= 42 or not 1 <= len(body) <= 1200 or "\x00" in body + title:
            raise ValueError("Название до 42 символов, текст до 1200 символов.")
        if ident:
            saved = await db.fetchrow("""
                UPDATE funpay_quick_replies r SET title=$4, body=$5
                  FROM marketplace_accounts a
                 WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
                   AND r.account_id=a.id AND r.id=$3
                RETURNING r.id
            """, account_id, owner_id, ident, title, body)
        else:
            saved = await db.fetchrow("""
                INSERT INTO funpay_quick_replies (id,account_id,title,body)
                SELECT $3, a.id, $4, $5 FROM marketplace_accounts a
                 WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
                   AND (SELECT COUNT(*) FROM funpay_quick_replies WHERE account_id=a.id) < $6
                RETURNING id
            """, account_id, owner_id, secrets.token_hex(12), title, body, MAX_TEMPLATES)
        if not saved:
            raise ValueError("Шаблон недоступен или достигнут лимит в 24 шаблона.")
    elif operation == "delete":
        removed = ident and await db.fetchrow("""
            DELETE FROM funpay_quick_replies r USING marketplace_accounts a
             WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
               AND r.account_id=a.id AND r.id=$3
            RETURNING r.id
        """, account_id, owner_id, ident)
        if not removed:
            raise ValueError("Шаблон уже удалён или недоступен.")
    elif operation != "list":
        raise ValueError("Неизвестное действие.")
    rows = await db.fetch("""
        SELECT r.id, r.title, r.body FROM funpay_quick_replies r
          JOIN marketplace_accounts a ON a.id=r.account_id
         WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
         ORDER BY r.created_at DESC, r.id
         LIMIT 24
    """, account_id, owner_id)
    return {"templates": [{"id": row["id"], "title": row["title"], "text": row["body"]} for row in rows]}
