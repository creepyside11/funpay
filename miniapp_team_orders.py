"""Private seller bookkeeping. This module never executes or requests payments."""
from __future__ import annotations

import asyncio
import re
from datetime import datetime

from miniapp_sharing import member_name

DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS funpay_dashboard_team_orders (
    account_id BIGINT NOT NULL REFERENCES marketplace_accounts(id) ON DELETE CASCADE,
    order_id TEXT NOT NULL CHECK (order_id ~ '^[A-Z0-9_-]{4,40}$'),
    assignee_id BIGINT CHECK (assignee_id > 0),
    paid_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    version BIGINT NOT NULL DEFAULT 1 CHECK (version > 0),
    CHECK (paid_at IS NULL OR assignee_id IS NOT NULL),
    PRIMARY KEY (account_id, order_id)
);
CREATE INDEX IF NOT EXISTS dashboard_team_orders_recency
    ON funpay_dashboard_team_orders (account_id, updated_at DESC, order_id);
CREATE INDEX IF NOT EXISTS dashboard_team_orders_member
    ON funpay_dashboard_team_orders (account_id, assignee_id, updated_at DESC, order_id);
"""

ORDER_ID = re.compile(r"[A-Za-z0-9_-]{4,40}")
TELEGRAM_ID = re.compile(r"[1-9][0-9]{0,15}")
MAX_ORDER_IDS = 150
HISTORY_LIMIT = 250
LEDGER_PAGE = 25

OWNER_MEMBERS = """
    SELECT DISTINCT ON (g.guest_id) g.guest_id,
           NULLIF(btrim(g.guest_name), '') AS guest_name, n.alias
      FROM funpay_dashboard_grants g JOIN marketplace_accounts a ON a.id=g.account_id
      LEFT JOIN funpay_dashboard_guest_aliases n ON n.account_id=a.id AND n.guest_id=g.guest_id
     WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
       AND g.guest_id IS NOT NULL AND g.guest_id<>$2
     ORDER BY g.guest_id, (NULLIF(btrim(g.guest_name), '') IS NOT NULL) DESC, g.created_at DESC, g.id
"""

OWNER_RECORDS = """
    SELECT r.order_id, r.assignee_id, r.paid_at, r.version, n.alias
      FROM funpay_dashboard_team_orders r JOIN marketplace_accounts a ON a.id=r.account_id
      LEFT JOIN funpay_dashboard_guest_aliases n ON n.account_id=a.id AND n.guest_id=r.assignee_id
     WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
       AND ($3::text[] IS NULL OR r.order_id=ANY($3))
     ORDER BY r.updated_at DESC, r.order_id
     LIMIT $4
"""

GUEST_RECORDS = """
    SELECT r.order_id, r.assignee_id, r.paid_at, r.version
      FROM funpay_dashboard_team_orders r JOIN marketplace_accounts a ON a.id=r.account_id
      JOIN funpay_dashboard_grants g ON g.account_id=a.id AND g.id=$5 AND g.guest_id=$6
     WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
       AND 'orders'=ANY(g.permissions) AND r.assignee_id=$6
       AND ($3::text[] IS NULL OR r.order_id=ANY($3))
     ORDER BY r.updated_at DESC, r.order_id
     LIMIT $4
"""

# Only assigned orders belong in the payout ledger. Rows retained solely as
# version tombstones after unassignment must never look like pending payouts.
_LEDGER_SCOPE = """
    FROM funpay_dashboard_team_orders r JOIN marketplace_accounts a ON a.id=r.account_id
    WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
      AND r.assignee_id IS NOT NULL AND ($3::bigint IS NULL OR r.assignee_id=$3)
"""
LEDGER_TOTALS = "SELECT COUNT(*) AS assigned, COUNT(r.paid_at) AS marked " + _LEDGER_SCOPE
LEDGER_ROWS = """
    SELECT r.order_id, r.assignee_id, r.paid_at, r.version, r.updated_at,
           (SELECT n.alias FROM funpay_dashboard_guest_aliases n
             WHERE n.account_id=r.account_id AND n.guest_id=r.assignee_id) AS alias
""" + _LEDGER_SCOPE + """
      AND ($4::boolean IS NULL OR (r.paid_at IS NOT NULL)=$4)
      AND ($5::timestamptz IS NULL OR (r.updated_at, r.order_id) < ($5::timestamptz, $6::text))
    ORDER BY r.updated_at DESC, r.order_id DESC LIMIT $7
"""

# The eligibility and edit happen as one database operation. Lock the target
# account and, when assigning/marking, the accepted grant row during it.
# Retain a blank row after unassignment to avoid stale version-0 re-creation.
SAVE = """
    WITH owned AS MATERIALIZED (
        SELECT a.id FROM marketplace_accounts a
         WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
           AND a.external_id=$7
         FOR SHARE OF a
    ), member AS MATERIALIZED (
        SELECT g.guest_id FROM funpay_dashboard_grants g JOIN owned a ON a.id=g.account_id
         WHERE g.guest_id=$4 AND g.guest_id<>$2
         ORDER BY g.id LIMIT 1 FOR SHARE OF g
    ), updated AS (
        UPDATE funpay_dashboard_team_orders r
           SET assignee_id=$4, paid_at=CASE WHEN $5 THEN COALESCE(r.paid_at, NOW()) ELSE NULL END,
               version=r.version+1, updated_at=NOW()
          FROM owned a
         WHERE r.account_id=a.id AND r.order_id=$3 AND r.version=$6
           AND (r.paid_at IS NULL OR r.assignee_id IS NOT DISTINCT FROM $4)
           AND ($4::bigint IS NULL OR $4=$2 OR EXISTS(SELECT 1 FROM member)
                OR (r.assignee_id=$4 AND NOT $5))
         RETURNING order_id, assignee_id, paid_at, version
    ), inserted AS (
        INSERT INTO funpay_dashboard_team_orders(account_id,order_id,assignee_id,paid_at)
        SELECT a.id, $3, $4, CASE WHEN $5 THEN NOW() ELSE NULL END
          FROM owned a
         WHERE $6::bigint=0 AND ($4::bigint IS NULL OR $4=$2 OR EXISTS(SELECT 1 FROM member))
        ON CONFLICT (account_id, order_id) DO NOTHING
        RETURNING order_id, assignee_id, paid_at, version
    )
    SELECT * FROM updated UNION ALL SELECT * FROM inserted
"""


def order_id(raw):
    if not isinstance(raw, str) or not ORDER_ID.fullmatch(raw):
        raise ValueError("Неверный номер заказа.")
    return raw.upper()


def order_ids(payload):
    value = payload.get("order_ids")
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > MAX_ORDER_IDS:
        raise ValueError("Запросите не более 150 заказов за раз.")
    return list(dict.fromkeys(order_id(item) for item in value))


def display_name(ident, verified=None):
    verified = " ".join(verified.split())[:100] if isinstance(verified, str) else ""
    return verified or f"Участник · {ident}"


def output(row, names, *, include_alias=False):
    assignee_id = row["assignee_id"]
    marked = row["paid_at"]
    name = row.get("alias") if include_alias else None
    return {
        "order_id": row["order_id"],
        "assignee_id": str(assignee_id) if assignee_id is not None else None,
        "assignee_name": name or names.get(assignee_id) or member_name(assignee_id),
        "paid": marked is not None,
        "paid_at": marked.isoformat() if marked is not None else None,
        "version": row["version"],
    }


async def list_owned(db, owner, account, payload):
    wanted = order_ids(payload)
    members = await db.fetch(OWNER_MEMBERS, account, owner)
    names = {row["guest_id"]: member_name(row["guest_id"], row.get("alias"), row["guest_name"]) for row in members}
    rows = await db.fetch(OWNER_RECORDS, account, owner, wanted, HISTORY_LIMIT)
    return {
        "members": [{"id": str(ident), "name": label} for ident, label in names.items()],
        "records": [output(row, {**names, owner: "Я"}, include_alias=True) for row in rows],
        "self_id": str(owner),
    }


async def ledger_owned(db, owner, account, payload):
    """Whole-account counts + one bounded, seek-paginated page. No FunPay calls."""
    ident = payload.get("member")
    if ident is not None:
        if not isinstance(ident, str) or not TELEGRAM_ID.fullmatch(ident) or int(ident) >= 2**52:
            raise ValueError("Неверный участник.")
        ident = int(ident)
    state = payload.get("state", "all")
    if state not in ("all", "paid", "unpaid"):
        raise ValueError("Неверный фильтр выплат.")
    paid = {"all": None, "paid": True, "unpaid": False}[state]
    stamp = ref = None
    cursor = payload.get("cursor")
    if cursor is not None:
        if not isinstance(cursor, dict) or set(cursor) != {"at", "id"}:
            raise ValueError("Обновите страницу ведомости.")
        raw = cursor["at"]
        if not isinstance(raw, str) or len(raw) > 40:
            raise ValueError("Обновите страницу ведомости.")
        try:
            stamp = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError("Обновите страницу ведомости.") from exc
        if stamp.tzinfo is None:
            raise ValueError("Обновите страницу ведомости.")
        ref = order_id(cursor["id"])
    members = await db.fetch(OWNER_MEMBERS, account, owner)
    names = {row["guest_id"]: member_name(row["guest_id"], row.get("alias"), row["guest_name"])
             for row in members}
    names[owner] = "Я"
    totals = await db.fetchrow(LEDGER_TOTALS, account, owner, ident)
    rows = await db.fetch(LEDGER_ROWS, account, owner, ident, paid, stamp, ref, LEDGER_PAGE + 1)
    page = rows[:LEDGER_PAGE]
    assigned, marked = int(totals["assigned"]), int(totals["marked"])
    return {
        "members": [{"id": str(i), "name": label} for i, label in names.items()],
        "self_id": str(owner),
        "totals": {"all": assigned, "paid": marked, "unpaid": assigned - marked},
        "records": [{**output(row, names, include_alias=True), "updated_at": row["updated_at"].isoformat()}
                    for row in page],
        "next": {"at": page[-1]["updated_at"].isoformat(), "id": page[-1]["order_id"]}
                if len(rows) > LEDGER_PAGE else None,
    }


async def list_guest(db, owner, account, guest, grant, name, payload):
    if payload.get("operation") != "list":
        raise ValueError("Менять назначение и отметку выплаты может только владелец.")
    wanted = order_ids(payload)
    rows = await db.fetch(GUEST_RECORDS, account, owner, wanted, HISTORY_LIMIT, grant, guest)
    # The SQL already limits rows to the caller. Keep the serialization boundary
    # fail-closed in case a future query change broadens the row selection.
    return {"members": [],
            "records": [output(row, {guest: display_name(guest, name)}) for row in rows if row["assignee_id"] == guest],
            "self_id": str(guest)}


def verify_sale(account, ref):
    order = account.get_order(ref, include_review=False)
    return (order is not None and str(getattr(order, "id", "")).upper() == ref
            and str(getattr(order, "seller_id", "")) == str(account.id))


async def set_owned(db, owner, runtime, payload, is_current, *, before_write=None):
    ref = order_id(payload.get("order_id"))
    ident, paid, version = payload.get("assignee_id"), payload.get("paid"), payload.get("version")
    if ("assignee_id" not in payload or type(paid) is not bool
            or type(version) is not int or not 0 <= version < 2**53 - 1):
        raise ValueError("Неверное назначение. Обновите список заказов.")
    if ident is not None:
        if not isinstance(ident, str) or not TELEGRAM_ID.fullmatch(ident) or int(ident) >= 2**52:
            raise ValueError("Участник недоступен.")
        ident = int(ident)
    if paid and ident is None:
        raise ValueError("Отметку о выплате можно поставить только для назначенного участника.")
    try:
        valid = await asyncio.to_thread(verify_sale, runtime.account, ref)
    except Exception:
        valid = False
    if not valid:
        raise ValueError("Не удалось подтвердить, что это заказ выбранного продавца FunPay.")
    members = await db.fetch(OWNER_MEMBERS, runtime.account_key, owner) if ident not in (None, owner) else []
    names = {member["guest_id"]: member_name(member["guest_id"], member.get("alias"), member["guest_name"]) for member in members}
    if not is_current():
        raise ValueError("Аккаунт изменился. Обновите список заказов.")
    if before_write is not None:
        await before_write()
    row = await db.fetchrow(SAVE, runtime.account_key, owner, ref, ident, paid, version, str(runtime.account.id))
    if not row:
        raise ValueError("Назначение изменилось или участник недоступен. Обновите список. "
                         "Перед переназначением отдельно снимите отметку о выплате.")
    return {"record": output(row, {**names, owner: "Я"})}
