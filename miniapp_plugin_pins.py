"""Shortcuts in one seller cabinet. A pin cannot install or start a plugin."""
from __future__ import annotations

DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS funpay_dashboard_plugin_pins (
    account_id BIGINT NOT NULL REFERENCES marketplace_accounts(id) ON DELETE CASCADE,
    telegram_id BIGINT NOT NULL,
    plugin_uuid TEXT NOT NULL,
    PRIMARY KEY (account_id, plugin_uuid),
    FOREIGN KEY (telegram_id, plugin_uuid) REFERENCES funpay_plugins(telegram_id, uuid) ON DELETE CASCADE
);
"""

LIST = """
    SELECT pin.plugin_uuid FROM funpay_dashboard_plugin_pins pin
      JOIN marketplace_accounts a ON a.id=pin.account_id AND a.telegram_id=pin.telegram_id
     WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
"""
# The pinned item must be an installed plugin of the owner, not a catalog item.
# Both writes are idempotent so simultaneous clients can set an explicit state.
ELIGIBLE = """
    SELECT a.id, a.telegram_id, p.uuid FROM marketplace_accounts a
      JOIN funpay_plugins p ON p.telegram_id=a.telegram_id AND p.uuid=$3
     WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
     FOR SHARE OF a, p
"""
PIN = f"""
    WITH eligible AS MATERIALIZED ({ELIGIBLE}), written AS (
        INSERT INTO funpay_dashboard_plugin_pins(account_id, telegram_id, plugin_uuid)
        SELECT id, telegram_id, uuid FROM eligible ON CONFLICT DO NOTHING
    ) SELECT uuid FROM eligible
"""
UNPIN = f"""
    WITH eligible AS MATERIALIZED ({ELIGIBLE}), written AS (
        DELETE FROM funpay_dashboard_plugin_pins pin USING eligible e
        WHERE pin.account_id=e.id AND pin.telegram_id=e.telegram_id AND pin.plugin_uuid=e.uuid
    ) SELECT uuid FROM eligible
"""


async def list_pins(db, owner, account):
    return {row["plugin_uuid"] for row in await db.fetch(LIST, account, owner)}


async def set_pin(db, owner, account, uuid, value):
    if not isinstance(uuid, str) or not 1 <= len(uuid) <= 64 or type(value) is not bool:
        raise ValueError("Неверные параметры закрепления.")
    if not await db.fetchrow(PIN if value else UNPIN, account, owner, uuid):
        raise ValueError("Плагин или аккаунт больше недоступен. Обновите список.")
