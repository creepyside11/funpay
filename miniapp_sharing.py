"""One-account invitations. Only hashes of unredeemed links are stored."""
from __future__ import annotations

import hashlib
import re
import secrets
import unicodedata

PERMISSIONS = {
    "balance": "Видеть баланс",
    "orders": "Заказы и статистика продаж",
    "refunds": "Возвращать деньги по заказам",
    "lots": "Смотреть лоты",
    "edit_lots": "Редактировать лоты",
    "publish_lots": "Создавать и публиковать лоты",
    "raise_lots": "Поднимать лоты",
    "chats": "Читать переписки и фото",
    "reply": "Отправлять сообщения и фото",
}
REQUIRES = {"refunds": "orders", "edit_lots": "lots", "publish_lots": "lots",
            "raise_lots": "lots", "reply": "chats"}
GRANT = re.compile(r"[a-f0-9]{24}")
INVITE = re.compile(r"[A-Za-z0-9_-]{43}")
DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS funpay_dashboard_grants (
    id TEXT PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES marketplace_accounts(id) ON DELETE CASCADE,
    token_hash BYTEA UNIQUE,
    permissions TEXT[] NOT NULL,
    guest_id BIGINT,
    guest_name TEXT,
    target_id BIGINT,
    invite_until TIMESTAMPTZ NOT NULL DEFAULT (NOW() + INTERVAL '24 hours'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE funpay_dashboard_grants ADD COLUMN IF NOT EXISTS target_id BIGINT;
ALTER TABLE funpay_dashboard_grants ADD COLUMN IF NOT EXISTS guest_name TEXT;
CREATE INDEX IF NOT EXISTS dashboard_grants_account_idx ON funpay_dashboard_grants(account_id);
CREATE INDEX IF NOT EXISTS dashboard_grants_guest_idx ON funpay_dashboard_grants(guest_id);
"""


def normalized_permissions(raw):
    if (not isinstance(raw, list) or not 1 <= len(raw) <= len(PERMISSIONS)
            or any(not isinstance(item, str) or item not in PERMISSIONS for item in raw)):
        raise ValueError("Отметьте хотя бы одно право доступа.")
    allowed = set(raw)
    allowed.update(REQUIRES[item] for item in raw if item in REQUIRES)
    return [name for name in PERMISSIONS if name in allowed]


def new_invite():
    secret = secrets.token_urlsafe(32)
    return secrets.token_hex(12), secret, hash_token(secret)


def hash_token(token):
    return hashlib.sha256(token.encode("ascii")).digest()


async def list_owned(db, owner_id, account_id):
    return await db.fetch("""
        SELECT g.id, g.guest_id, g.target_id, g.permissions, g.invite_until
          FROM funpay_dashboard_grants g JOIN marketplace_accounts a ON a.id=g.account_id
         WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
           AND (g.guest_id IS NOT NULL OR g.invite_until > NOW())
         ORDER BY g.created_at DESC
    """, account_id, owner_id)


async def issue(db, owner_id, account_id, permissions, target_id=None):
    ident, token, digest = new_invite()
    # Remove expired, unclaimed links; cap live invitations per account.
    await db.execute("""
        DELETE FROM funpay_dashboard_grants g USING marketplace_accounts a
         WHERE a.id=g.account_id AND a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay'
           AND g.guest_id IS NULL AND g.invite_until <= NOW()
    """, account_id, owner_id)
    row = await db.fetchrow("""
        INSERT INTO funpay_dashboard_grants (id,account_id,token_hash,permissions,target_id)
        SELECT $3, a.id, $4, $5, $6 FROM marketplace_accounts a
         WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
           AND (SELECT COUNT(*) FROM funpay_dashboard_grants WHERE account_id=a.id) < 30
        RETURNING invite_until
    """, account_id, owner_id, ident, digest, permissions, target_id)
    return (token, row["invite_until"]) if row else None


def verified_guest_name(value):
    if not isinstance(value, str):
        return None
    safe = "".join(char for char in value[:160]
                   if not unicodedata.category(char).startswith("C") or char == "\u200d")
    return " ".join(safe.split())[:72] or None


async def redeem(db, guest_id, token, guest_name=None):
    if not INVITE.fullmatch(token):
        return None
    # UPDATE locks and rechecks the target row: only one Telegram user can claim it.
    return await db.fetchrow("""
        UPDATE funpay_dashboard_grants g SET guest_id=$1, token_hash=NULL, guest_name=$3
          FROM marketplace_accounts a
         WHERE g.token_hash=$2 AND g.guest_id IS NULL AND g.invite_until > NOW()
           AND (g.target_id IS NULL OR g.target_id=$1)
           AND a.id=g.account_id AND a.enabled AND a.marketplace='funpay' AND a.telegram_id<>$1
         RETURNING g.id, a.label
    """, guest_id, hash_token(token), verified_guest_name(guest_name))


async def update_guest_name(db, guest_id, account_id, grant_id, value):
    name = verified_guest_name(value)
    if not name or not isinstance(grant_id, str) or not GRANT.fullmatch(grant_id):
        return
    await db.execute("""
        UPDATE funpay_dashboard_grants g SET guest_name=$4
          FROM marketplace_accounts a
         WHERE a.id=g.account_id AND a.id=$2 AND a.marketplace='funpay' AND a.enabled
           AND g.guest_id=$1 AND g.guest_name IS DISTINCT FROM $4
           AND EXISTS (SELECT 1 FROM funpay_dashboard_grants checked
                        WHERE checked.account_id=a.id AND checked.guest_id=$1 AND checked.id=$3)
    """, guest_id, account_id, grant_id, name)

async def incoming(db, guest_id):
    return await db.fetch("""
        SELECT g.id, a.label FROM funpay_dashboard_grants g
          JOIN marketplace_accounts a ON a.id=g.account_id
         WHERE g.guest_id=$1 AND a.enabled AND a.marketplace='funpay'
         ORDER BY g.created_at DESC LIMIT 25
    """, guest_id)


async def grant(db, guest_id, ident):
    if not isinstance(ident, str) or not GRANT.fullmatch(ident):
        return None
    return await db.fetchrow("""
        SELECT g.id, a.id AS account_id, a.telegram_id AS owner_id, a.label, g.permissions
          FROM funpay_dashboard_grants g JOIN marketplace_accounts a ON a.id=g.account_id
         WHERE g.id=$1 AND g.guest_id=$2 AND a.enabled AND a.marketplace='funpay'
    """, ident, guest_id)


async def revoke(db, owner_id, account_id, ident):
    if not isinstance(ident, str) or not GRANT.fullmatch(ident):
        return False
    return bool(await db.fetchrow("""
        DELETE FROM funpay_dashboard_grants g USING marketplace_accounts a
         WHERE a.id=g.account_id AND a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND g.id=$3
        RETURNING g.id
    """, account_id, owner_id, ident))
