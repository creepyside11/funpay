"""Account-bound agent credentials. No cookies, Telegram sessions, or key recovery."""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass, field
import hashlib
import ipaddress
import json
import os
import re
import secrets
import time
from urllib.parse import urlsplit


DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS funpay_agent_keys (
    id TEXT PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES marketplace_accounts(id) ON DELETE CASCADE,
    owner_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
    seller_id TEXT NOT NULL,
    name TEXT NOT NULL,
    digest CHAR(64) NOT NULL,
    slot SMALLINT NOT NULL CHECK (slot BETWEEN 1 AND 10),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    rotated_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS funpay_agent_key_slots
    ON funpay_agent_keys (account_id, seller_id, slot) WHERE revoked_at IS NULL;
CREATE TABLE IF NOT EXISTS funpay_agent_audit (
    id BIGSERIAL PRIMARY KEY,
    credential_id TEXT NOT NULL REFERENCES funpay_agent_keys(id) ON DELETE CASCADE,
    action TEXT NOT NULL,
    state TEXT NOT NULL,
    at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS funpay_agent_audit_recent ON funpay_agent_audit (credential_id, id DESC);
CREATE INDEX IF NOT EXISTS funpay_agent_audit_expiry ON funpay_agent_audit (at);
CREATE TABLE IF NOT EXISTS funpay_agent_writes (
    credential_id TEXT NOT NULL REFERENCES funpay_agent_keys(id) ON DELETE CASCADE,
    key_hash CHAR(64) NOT NULL,
    payload_hash CHAR(64) NOT NULL,
    confirmation_hash CHAR(64),
    state TEXT NOT NULL DEFAULT 'started',
    at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (credential_id, key_hash),
    UNIQUE (credential_id, confirmation_hash)
);
"""

PUBLIC_ID = re.compile(r"[0-9a-f]{32}\Z")
CODE = re.compile(r"fpag1_([0-9a-f]{32})\.([A-Za-z0-9_-]{43})\Z")
CODE_IN_TEXT = re.compile(r"fpag1_[0-9a-f]{32}\.[A-Za-z0-9_-]{43}")
IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9_-]{16,96}\Z")
SHOP_JOIN = """JOIN marketplace_accounts m ON m.id=k.account_id AND m.telegram_id=k.owner_id
              AND m.marketplace='funpay' AND m.enabled AND m.external_id=k.seller_id"""
LIVE = """SELECT k.id FROM funpay_agent_keys k """ + SHOP_JOIN + """
         WHERE k.id=$1 AND k.digest=$2 AND k.revoked_at IS NULL"""
OWNED = "k.owner_id=$1 AND k.account_id=$2 AND k.seller_id=$3"


class Invalid(ValueError):
    pass


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class Principal:
    ident: str
    owner_id: int
    account_id: int
    seller_id: str
    # One-way verifier; never store the raw code in this context or repr.
    verifier: str = field(repr=False)


@dataclass(frozen=True)
class Boundary:
    origin: str
    host: str
    proxies: tuple

    @classmethod
    def configured(cls):
        raw = os.getenv("FUNPAY_AGENT_ORIGIN", "").strip()
        if not raw:
            return None
        url = urlsplit(raw)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.path not in ("", "/") or url.query or url.fragment or not url.netloc.isascii()
                or not re.fullmatch(r"[a-zA-Z0-9.\-:\[\]]+", url.netloc)):
            raise Invalid("Спецдоступ требует точный HTTPS origin.")
        if url.port is not None and not 1 <= url.port <= 65535:
            raise Invalid("Неверный HTTPS порт.")
        proxies = tuple(ipaddress.ip_network(part.strip(), strict=True)
                        for part in os.getenv("FUNPAY_AGENT_PROXY_CIDRS", "").split(",") if part.strip())
        if len(proxies) > 16 or any(network.num_addresses > 256 for network in proxies):
            raise Invalid("Укажите только адреса доверенного обратного прокси.")
        return cls("https://" + url.netloc.lower(), url.netloc.lower(), proxies)

    def peer(self, request):
        peer = request.transport.get_extra_info("peername") if request.transport else None
        try:
            return ipaddress.ip_address(peer[0]) if isinstance(peer, tuple) and peer else None
        except ValueError:
            return None

    def secure(self, request):
        if request.headers.getall("Host", []) != [request.host] or request.host.lower() != self.host:
            return False
        if request.secure:
            return True
        peer = self.peer(request)
        return (peer is not None and any(peer in net for net in self.proxies)
                and request.headers.getall("X-Forwarded-Proto", []) == ["https"])


class Limits:
    def __init__(self):
        self.peers = OrderedDict()
        self.keys = OrderedDict()
        self.global_calls = deque(maxlen=400)

    @staticmethod
    def take(queue, now):
        while queue and queue[0] <= now - 60:
            queue.popleft()
        if len(queue) == queue.maxlen:
            return False
        queue.append(now)
        return True

    def scoped(self, table, key, limit, now):
        queue = table.setdefault(key, deque(maxlen=limit))
        table.move_to_end(key)
        if len(table) > 2048:
            table.popitem(last=False)
        return self.take(queue, now)

    def entry(self, peer, behind_proxy):
        now = time.monotonic()
        # Do not trust caller-supplied X-Forwarded-For for throttling.
        return self.take(self.global_calls, now) and self.scoped(self.peers, peer, 160 if behind_proxy else 60, now)

    def approved(self, key):
        return self.scoped(self.keys, key, 40, time.monotonic())


class Store:
    def __init__(self, db):
        self.db = db

    async def authenticate(self, header):
        if not isinstance(header, str):
            return None
        scheme, _, value = header.partition(" ")
        match = CODE.fullmatch(value) if scheme.lower() == "bearer" else None
        if not match:
            return None
        verifier = digest(value)
        row = await self.db.fetchrow(
            "SELECT k.id,k.owner_id,k.account_id,k.seller_id FROM funpay_agent_keys k " + SHOP_JOIN
            + " WHERE k.id=$1 AND k.digest=$2 AND k.revoked_at IS NULL", match[1], verifier)
        return Principal(row["id"], row["owner_id"], row["account_id"], row["seller_id"], verifier) if row else None

    async def current(self, principal):
        return bool(await self.db.fetchrow(LIVE, principal.ident, principal.verifier))

    async def log(self, principal, action, state):
        return bool(await self.db.fetchrow(
            f"""INSERT INTO funpay_agent_audit(credential_id,action,state)
                SELECT id,$3,$4 FROM ({LIVE}) AS live RETURNING id""",
            principal.ident, principal.verifier, action, state))

    async def reserve(self, principal, action, key, content, confirmation=None):
        key_hash, payload_hash = self.write_hashes(action,key,content)
        confirmation_hash = digest(confirmation) if confirmation else None
        row = await self.db.fetchrow(
            f"""
            WITH live AS MATERIALIZED ({LIVE} FOR UPDATE OF k,m),
            accepted AS (
              INSERT INTO funpay_agent_writes(credential_id,key_hash,payload_hash,confirmation_hash)
              SELECT id,$3,$4,$5 FROM live ON CONFLICT DO NOTHING RETURNING credential_id
            ), logged AS (
              INSERT INTO funpay_agent_audit(credential_id,action,state)
              SELECT credential_id,$6,'started' FROM accepted
            )
            SELECT EXISTS(SELECT 1 FROM live) AS allowed,
                   EXISTS(SELECT 1 FROM accepted) AS reserved
            """, principal.ident, principal.verifier, key_hash, payload_hash, confirmation_hash, action)
        if not row["allowed"]:
            return "revoked", key_hash
        if row["reserved"]:
            return "reserved", key_hash
        return (await self.previous(principal, key_hash, payload_hash)) or "duplicate", key_hash

    @staticmethod
    def write_hashes(action,key,content):
        if not isinstance(key, str) or not IDEMPOTENCY_KEY.fullmatch(key):
            raise Invalid("Для записи укажите корректный Idempotency-Key.")
        return digest(key),digest(canonical([action,content]))

    async def previous(self, principal, key_hash, payload_hash):
        previous = await self.db.fetchrow(
            """SELECT state,payload_hash FROM funpay_agent_writes WHERE credential_id=$1 AND key_hash=$2""",
            principal.ident, key_hash)
        if previous and previous["payload_hash"] == payload_hash and previous["state"] == "done":
            return "done"
        return "duplicate" if previous else None

    async def trim_audit(self):
        await self.db.execute("""
            DELETE FROM funpay_agent_audit WHERE id IN (
                SELECT id FROM funpay_agent_audit WHERE at < NOW()-INTERVAL '30 days' ORDER BY at LIMIT 50000
            )
        """)

    async def finish(self, principal, action, key_hash, state):
        # Record the operation outcome even if revocation raced with an
        # already-dispatched write. Never reauthorize it or store its body.
        await self.db.execute("""
            WITH settled AS (
              UPDATE funpay_agent_writes SET state=$3 WHERE credential_id=$1 AND key_hash=$2
                AND state='started' RETURNING credential_id
            )
            INSERT INTO funpay_agent_audit(credential_id,action,state)
            SELECT credential_id,$4,$3 FROM settled
        """, principal.ident, key_hash, state, action)

    async def list(self, owner, account, seller):
        keys = await self.db.fetch(
            f"""SELECT k.id,k.name,k.created_at,k.rotated_at
                FROM funpay_agent_keys k {SHOP_JOIN}
                WHERE {OWNED} AND k.revoked_at IS NULL ORDER BY k.created_at DESC LIMIT 10""",
            owner, account, seller)
        activity = await self.db.fetch(
            f"""SELECT k.name,a.action,a.state,a.at FROM funpay_agent_audit a
                JOIN funpay_agent_keys k ON k.id=a.credential_id {SHOP_JOIN}
                WHERE {OWNED} ORDER BY a.id DESC LIMIT 20""", owner, account, seller)
        return {
            "codes": [{**dict(row), "created_at":row["created_at"].isoformat(),
                       "rotated_at":row["rotated_at"].isoformat() if row["rotated_at"] else None} for row in keys],
            "activity": [{**dict(row), "at":row["at"].isoformat()} for row in activity],
        }

    async def change(self, owner, account, seller, body):
        op = body.get("operation")
        if op == "list":
            return await self.list(owner, account, seller)
        ident, name = body.get("id"), body.get("name")
        if op == "create":
            if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 64
                    or CODE_IN_TEXT.search(name) or any(ord(char) < 32 or ord(char) == 127 for char in name)):
                raise Invalid("Укажите имя агента от 1 до 64 символов без кодов и переносов.")
            if body.get("confirm_full_access") is not True:
                raise Invalid("Подтвердите полный доступ к этому аккаунту FunPay.")
            ident = secrets.token_hex(16)
        elif op not in ("rotate", "revoke") or not isinstance(ident, str) or not PUBLIC_ID.fullmatch(ident):
            raise Invalid("Неизвестный доступ агента.")
        elif body.get("confirm") != ident:
            raise Invalid("Подтвердите действие с этим кодом.")
        code = f"fpag1_{ident}.{secrets.token_urlsafe(32)}" if op != "revoke" else None
        if op == "create":
            statement = """
            INSERT INTO funpay_agent_keys(id,account_id,owner_id,seller_id,name,digest,slot)
            SELECT $4,m.id,m.telegram_id,m.external_id,$5,$6,s.slot
            FROM marketplace_accounts m CROSS JOIN generate_series(1,10) AS s(slot)
            WHERE m.telegram_id=$1 AND m.id=$2 AND m.external_id=$3 AND m.marketplace='funpay' AND m.enabled
              AND NOT EXISTS (SELECT 1 FROM funpay_agent_keys k WHERE k.account_id=m.id
                   AND k.seller_id=m.external_id AND k.slot=s.slot AND k.revoked_at IS NULL)
            ORDER BY s.slot LIMIT 1 ON CONFLICT DO NOTHING RETURNING id
            """
            args = (owner, account, seller, ident, name.strip(), digest(code))
        else:
            change = "digest=$5,rotated_at=NOW()" if op == "rotate" else "revoked_at=NOW()"
            statement = f"""UPDATE funpay_agent_keys k SET {change} FROM marketplace_accounts m
                WHERE {OWNED} AND k.id=$4 AND k.revoked_at IS NULL
                AND m.id=k.account_id AND m.telegram_id=k.owner_id AND m.external_id=k.seller_id
                AND m.marketplace='funpay' AND m.enabled RETURNING k.id"""
            args = (owner, account, seller, ident, digest(code)) if code else (owner, account, seller, ident)
        index = len(args) + 1
        updated = await self.db.fetchrow(
            f"""WITH changed AS ({statement})
                INSERT INTO funpay_agent_audit(credential_id,action,state)
                SELECT id,${index},'done' FROM changed RETURNING credential_id""",
            *args, "credential." + op)
        if not updated:
            raise Invalid("Доступ недоступен. Проверьте аккаунт и действующие коды.")
        # The management response is the only time the secret is returned.
        # If delivery was lost, rotate or revoke the visible credential.
        return {"ok": True, **({"code": code, "id": ident} if code else {})}
