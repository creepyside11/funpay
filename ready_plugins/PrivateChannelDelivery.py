"""Private Telegram channel delivery for explicitly bound, paid marketplace orders."""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps

from bs4 import BeautifulSoup
from telethon.errors import FloodWaitError, RPCError

from ready_plugins.private_channel_settings import ChannelSettings
from ready_plugins.private_channel_telegram import AmbiguousOperation, BuyerUnavailable, TelegramChannelGateway

NAME = "Private Channel Delivery"
VERSION = "0.1.0"
DESCRIPTION = "Частный Telegram-канал без накрутки, с проверкой покупателя и передачей владельца."
CREDITS = "FunPay aiogram bot"
UUID = "34829fb2-dd95-48e4-8be3-adccdf5d9cee"
SETTINGS_PAGE = True
TELETHON = True

LOGGER = logging.getLogger("fpc_plugin.private_channel_delivery")
ORDER_ID = re.compile(r"[A-Za-z0-9_-]{4,40}")
CLAIM_TEXT = re.compile(r"#канал[ \t]+([A-Za-z0-9_-]{4,40})[ \t]+@([A-Za-z][A-Za-z0-9_]{4,31})", re.I)
LOT_MARK = re.compile(r"^\[(pc-[a-f0-9]{10})\](?:\s|$)")
LIVE = ("queued", "creating", "channel", "notifying_invite", "invited", "checking", "handed", "notifying")
SCHEMA = """
CREATE TABLE IF NOT EXISTS fp_private_channel_config (
    owner BIGINT NOT NULL, account BIGINT NOT NULL REFERENCES marketplace_accounts(id) ON DELETE CASCADE,
    session_id BIGINT, prefix TEXT NOT NULL DEFAULT 'Приватный канал',
    armed BOOLEAN NOT NULL DEFAULT FALSE, PRIMARY KEY(owner,account)
);
CREATE TABLE IF NOT EXISTS fp_private_channel_lots (
    owner BIGINT NOT NULL, account BIGINT NOT NULL REFERENCES marketplace_accounts(id) ON DELETE CASCADE,
    lot_id BIGINT NOT NULL, marker TEXT NOT NULL UNIQUE,
    PRIMARY KEY(owner,account,lot_id)
);
CREATE TABLE IF NOT EXISTS fp_private_channel_orders (
    owner BIGINT NOT NULL, account BIGINT NOT NULL REFERENCES marketplace_accounts(id) ON DELETE CASCADE,
    order_uid TEXT NOT NULL, buyer BIGINT NOT NULL, chat TEXT NOT NULL, lot_id BIGINT NOT NULL,
    session_id BIGINT NOT NULL, title TEXT NOT NULL, marker TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT 'queued', channel_id BIGINT, channel_hash BIGINT, invite_enc TEXT,
    tg_user BIGINT, tg_hash BIGINT, username TEXT, last_error TEXT,
    next_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), lease TIMESTAMPTZ, identify_after TIMESTAMPTZ,
    join_until TIMESTAMPTZ NOT NULL DEFAULT NOW() + INTERVAL '2 days',
    PRIMARY KEY(owner,account,order_uid)
);
ALTER TABLE fp_private_channel_orders ADD COLUMN IF NOT EXISTS identify_after TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS fp_private_channel_queue_idx ON fp_private_channel_orders(owner,account,stage,next_at);
"""
# Cardinal uses these module slots to isolate Telegram input from Mini App input.
_pending_input = None
_draft_rule = {}
_plugin = None


def positive(value):
    value = str(value or "")
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,17}", value) else None


def status_name(order):
    return getattr(getattr(order, "status", None), "name", "")


def find_offer_id(order):
    if getattr(order,"lot_id_ambiguous",False) is True:
        return None,True
    result = set()
    for name in ("lot_id", "offer_id"):
        if value := positive(getattr(order, name, None)):
            result.add(value)
    markup = getattr(order, "html", "")
    if isinstance(markup, str) and markup:
        soup = BeautifulSoup(markup, "lxml")
        for a in soup.select('a[href^="/lots/offer?"], a[href^="https://funpay.com/lots/offer?"], [data-offer-id]'):
            link = a.get("href") or ""
            match = re.fullmatch(r"(?:https://funpay\.com)?/lots/offer\?id=([1-9][0-9]{0,17})", link)
            if value := positive(a.get("data-offer-id") or (match[1] if match else None)):
                result.add(value)
    return (next(iter(result)) if len(result) == 1 else None), len(result) > 1


def order_chat(seller, buyer):
    return "users-" + "-".join(map(str, sorted((seller, buyer))))


def chat_matches(actual, seller, buyer, expected):
    return str(actual) in {str(expected), order_chat(seller, buyer)}


def config_change(fn):
    @wraps(fn)
    async def guarded(self,*args,**kwargs):
        async with self.config_lock:
            return await fn(self,*args,**kwargs)
    return guarded


class PrivateChannelPlugin:
    uuid = UUID

    def __init__(self, cardinal):
        self.cardinal = cardinal
        self.runtime = cardinal.runtime
        self.owner = int(self.runtime.telegram_id)
        self.account = int(self.runtime.account_key)
        self.db = cardinal.plugin_manager.db
        self.fp = cardinal.account
        self.service = cardinal.plugin_manager.telethon_service
        self.manager = cardinal.plugin_manager
        self.worker = None
        self.tasks = set()
        self.config_lock = asyncio.Lock()
        self.stopped = False

    def sync(self, awaitable):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is self.cardinal.telegram.loop:
            awaitable.close()
            raise RuntimeError("Настройки выполняются в рабочем потоке.")
        return asyncio.run_coroutine_threadsafe(awaitable, self.cardinal.telegram.loop).result(timeout=25)

    def launch(self, awaitable):
        future = asyncio.run_coroutine_threadsafe(awaitable, self.cardinal.telegram.loop)
        self.tasks.add(future)
        def done(task):
            self.tasks.discard(task)
            if not task.cancelled():
                error = task.exception()
                if error:
                    LOGGER.warning("Private channel task failed: %s", type(error).__name__)
        future.add_done_callback(done)
        return future

    async def initialize(self):
        await self.db.execute(SCHEMA)
        await self.db.execute("""
            INSERT INTO fp_private_channel_config(owner,account) VALUES($1,$2) ON CONFLICT DO NOTHING
        """, self.owner, self.account)

    async def raw_config(self):
        return await self.db.fetchrow("""
            SELECT session_id,prefix,armed FROM fp_private_channel_config WHERE owner=$1 AND account=$2
        """, self.owner, self.account)

    def client(self, session_id):
        return self.service.get_client_by_session(self.owner, UUID, int(session_id)) if self.service and session_id else None

    async def config(self):
        row = dict(await self.raw_config() or {})
        session_id = row.get("session_id")
        session = await self.db.get_plugin_telethon_session(self.owner, UUID, session_id) if session_id else None
        row["password_ready"] = bool(session and session["password_enc"])
        row["connected"] = bool(self.client(session_id))
        return row

    async def list_sessions(self):
        sessions = await self.db.get_plugin_telethon_sessions(self.owner, UUID)
        return [{"id":int(s["id"]), "label":"Telegram #" + str(s["id"]),
                 "connected":bool(self.client(s["id"])),
                 "password_ready":bool(s.get("password_enc"))} for s in sessions]

    async def lots(self):
        rows = await self.db.fetch("SELECT lot_id,marker FROM fp_private_channel_lots WHERE owner=$1 AND account=$2",
                                   self.owner,self.account)
        bound = {int(row["lot_id"]):row["marker"] for row in rows}
        profile = await asyncio.to_thread(self.fp.get_user, self.fp.id)
        return [{"id":int(lot.id), "title":lot.title or "Лот #" + str(lot.id), "enabled":int(lot.id) in bound,
                 "marker":f"[{bound[int(lot.id)]}]" if int(lot.id) in bound else None}
                for lot in profile.get_lots()
                if positive(lot.id) and getattr(lot.subcategory.type,"name",None) == "COMMON" and not lot.auto]

    @config_change
    async def set_lot(self, lot_id, enabled):
        lot_id = positive(lot_id)
        if not lot_id:
            raise ValueError("Неверный номер лота.")
        if enabled:
            if not any(row["id"] == lot_id for row in await self.lots()):
                raise ValueError("Лот недоступен. Используй свой обычный лот без встроенной автовыдачи FunPay.")
            await self.db.execute("""
                WITH inserted AS (
                  INSERT INTO fp_private_channel_lots(owner,account,lot_id,marker) VALUES($1,$2,$3,$4)
                  ON CONFLICT(owner,account,lot_id) DO NOTHING RETURNING lot_id
                )
                UPDATE fp_private_channel_config SET armed=FALSE
                 WHERE owner=$1 AND account=$2 AND EXISTS(SELECT 1 FROM inserted)
            """, self.owner,self.account,lot_id,"pc-"+secrets.token_hex(5))
        else:
            await self.db.execute("""
                WITH removed AS (DELETE FROM fp_private_channel_lots WHERE owner=$1 AND account=$2 AND lot_id=$3 RETURNING lot_id)
                UPDATE fp_private_channel_config SET armed=FALSE
                 WHERE owner=$1 AND account=$2 AND NOT EXISTS
                   (SELECT 1 FROM fp_private_channel_lots WHERE owner=$1 AND account=$2 AND lot_id<>$3)
            """,self.owner,self.account,lot_id)

    @config_change
    async def set_session(self, session_id):
        session_id = positive(session_id)
        if not session_id or not await self.db.get_plugin_telethon_session(self.owner,UUID,session_id):
            raise ValueError("Эта Telethon-сессия не найдена у владельца плагина.")
        await self.db.execute("UPDATE fp_private_channel_config SET session_id=$3,armed=FALSE WHERE owner=$1 AND account=$2",
                              self.owner,self.account,session_id)

    @config_change
    async def set_prefix(self, prefix):
        prefix = " ".join(str(prefix or "").split())
        if not 1 <= len(prefix) <= 64 or not prefix.isprintable():
            raise ValueError("Префикс должен быть от 1 до 64 символов.")
        await self.db.execute("UPDATE fp_private_channel_config SET prefix=$3 WHERE owner=$1 AND account=$2",
                              self.owner,self.account,prefix)

    @config_change
    async def set_armed(self, enabled):
        if enabled:
            config = await self.config()
            if not config.get("connected") or not config.get("password_ready"):
                raise ValueError("Сначала подключи Telethon-сессию и сохрани 2FA через штатное подключение.")
            if not any(row["enabled"] for row in await self.lots()):
                raise ValueError("Привяжи хотя бы один обычный лот без встроенной автовыдачи.")
        await self.db.execute("UPDATE fp_private_channel_config SET armed=$3 WHERE owner=$1 AND account=$2",
                              self.owner,self.account,bool(enabled))

    async def job_counts(self):
        rows = await self.db.fetch("""
            SELECT stage,count(*) AS n FROM fp_private_channel_orders WHERE owner=$1 AND account=$2 GROUP BY stage
        """,self.owner,self.account)
        return {r["stage"]:int(r["n"]) for r in rows}

    async def recent_jobs(self):
        return await self.db.fetch("""
            SELECT order_uid,stage,last_error FROM fp_private_channel_orders
             WHERE owner=$1 AND account=$2 ORDER BY join_until DESC,order_uid DESC LIMIT 10
        """,self.owner,self.account)

    async def find_lot(self, shortcut, full):
        lot1, ambiguous1 = find_offer_id(shortcut)
        lot2, ambiguous2 = find_offer_id(full)
        if ambiguous1 or ambiguous2 or (lot1 and lot2 and lot1 != lot2):
            return None
        if lot_id := lot1 or lot2:
            return await self.db.fetchrow("""
                SELECT lot_id FROM fp_private_channel_lots WHERE owner=$1 AND account=$2 AND lot_id=$3
            """,self.owner,self.account,lot_id)
        # Match only a unique operator-added tag at the start of the order summary.
        markers = {match[1] for summary in [getattr(shortcut,"description",None),getattr(full,"title",None)]
                   if (match := LOT_MARK.match(str(summary or "").strip()))}
        if len(markers) != 1:
            return None
        return await self.db.fetchrow("""
            SELECT lot_id FROM fp_private_channel_lots WHERE owner=$1 AND account=$2 AND marker=$3
        """,self.owner,self.account,next(iter(markers)))

    async def enqueue(self, shortcut):
        order_id = str(getattr(shortcut,"id",""))
        if self.stopped or not ORDER_ID.fullmatch(order_id) or status_name(shortcut) != "PAID":
            return
        config = await self.raw_config()
        if not config or not config["armed"]:
            return
        bound = await self.db.fetchrow(
            "SELECT 1 FROM fp_private_channel_lots WHERE owner=$1 AND account=$2 LIMIT 1",self.owner,self.account)
        if not bound:
            return
        buyer = positive(getattr(shortcut,"buyer_id",None))
        if not buyer or buyer == int(self.fp.id):
            return
        full = await asyncio.to_thread(self.fp.get_order,order_id,include_review=False)
        buyer_chat = str(full.chat_id)
        if not (str(full.id) == order_id and status_name(full) == "PAID" and int(full.seller_id) == int(self.fp.id)
                and positive(full.buyer_id) == buyer
                and (positive(buyer_chat) or buyer_chat == order_chat(int(self.fp.id),buyer))):
            return
        rule = await self.find_lot(shortcut,full)
        if not rule:
            return
        marker = secrets.token_hex(8)
        stage = "queued" if getattr(full,"amount",None) in (None,1) and getattr(shortcut,"amount",None) in (None,1) else "review"
        await self.db.execute("""
            INSERT INTO fp_private_channel_orders(owner,account,order_uid,buyer,chat,lot_id,session_id,title,marker,stage)
            SELECT $1,$2,$3,$4,$5,$6,$7,$8,$9,$10 FROM fp_private_channel_config c
             WHERE c.owner=$1 AND c.account=$2 AND c.armed AND c.session_id=$7
              AND EXISTS(SELECT 1 FROM fp_private_channel_lots l WHERE l.owner=$1 AND l.account=$2 AND l.lot_id=$6)
            ON CONFLICT(owner,account,order_uid) DO NOTHING
        """,self.owner,self.account,order_id,buyer,buyer_chat,rule["lot_id"],config["session_id"],
             f"{config['prefix']} · {marker[:6]}",marker,stage)

    async def identify(self, msg):
        order_cmd = CLAIM_TEXT.fullmatch(str(getattr(msg,"text","") or "").strip())
        sender = positive(getattr(msg,"author_id",None))
        if (self.stopped or not order_cmd or not sender or sender == int(self.fp.id)
                or getattr(msg,"by_bot",False) or getattr(msg,"by_vertex",False)):
            return
        order_id, username = order_cmd.groups()
        job = await self.db.fetchrow("""
            SELECT * FROM fp_private_channel_orders WHERE owner=$1 AND account=$2 AND order_uid=$3 AND buyer=$4
             AND stage IN ('invited','checking') AND tg_user IS NULL
        """, self.owner,self.account,order_id,sender)
        if not job or not chat_matches(msg.chat_id,int(self.fp.id),sender,job["chat"]):
            # Saved runner binding only: no fallback to names or data in messages.
            run = getattr(self.runtime,"runner",None)
            node = positive(getattr(msg,"chat_id",None))
            if not job or not node or getattr(run,"users_ids",{}).get(node) != sender:
                return
        config = await self.raw_config()
        gateway = await self.gateway(job,config)
        if not gateway:
            return
        allowed = await self.db.fetchrow("""
            UPDATE fp_private_channel_orders SET identify_after=NOW()+INTERVAL '12 seconds'
             WHERE owner=$1 AND account=$2 AND order_uid=$3 AND buyer=$4
               AND tg_user IS NULL AND (identify_after IS NULL OR identify_after<=NOW())
            RETURNING order_uid
        """, self.owner,self.account,job["order_uid"],sender)
        if not allowed:
            return
        try:
            user_id,user_hash = await gateway.resolve_buyer(username)
        except BuyerUnavailable:
            return
        await self.db.execute("""
            UPDATE fp_private_channel_orders SET tg_user=$4,tg_hash=$5,username=$6,next_at=NOW()
             WHERE owner=$1 AND account=$2 AND order_uid=$3 AND tg_user IS NULL
               AND stage IN ('invited','checking')
        """,self.owner,self.account,job["order_uid"],user_id,user_hash,username)

    def enabled(self):
        registered=getattr(self.cardinal,"plugins",{}).get(UUID)
        return not self.stopped and bool(registered and registered.enabled)

    async def gateway(self, job, config):
        if (not self.enabled() or not config or not config["armed"]
                or config["session_id"] != job["session_id"]):
            return None
        client=self.client(job["session_id"])
        return TelegramChannelGateway(client) if client else None

    async def order_still_paid(self, job):
        full = await asyncio.to_thread(self.fp.get_order,job["order_uid"],include_review=False)
        return (str(full.id) == job["order_uid"] and status_name(full) == "PAID"
                and int(full.seller_id) == int(self.fp.id) and positive(full.buyer_id) == job["buyer"]
                and chat_matches(full.chat_id,int(self.fp.id),job["buyer"],job["chat"]))

    async def update(self, job, stage, *, seconds=0, **updates):
        allowed={"channel_id","channel_hash","invite_enc","last_error","join_until","tg_hash","username"}
        if not updates.keys() <= allowed:
            raise ValueError("invalid state fields")
        pairs=[*updates.items()]
        assignments="".join(f", {name}=${i}" for i,(name,_) in enumerate(pairs,8))
        return await self.db.fetchrow("""
            UPDATE fp_private_channel_orders SET stage=$4, next_at=NOW()+make_interval(secs=>$5),
                   lease=CASE WHEN $6 THEN lease ELSE NULL END""" + assignments + """
             WHERE owner=$1 AND account=$2 AND order_uid=$3 AND lease=$7
            RETURNING *
        """,self.owner,self.account,job["order_uid"],stage,float(seconds),seconds==0,job["lease"],
            *(v for _,v in pairs))

    async def claim(self):
        return await self.db.fetchrow("""
            WITH candidate AS (
              SELECT owner,account,order_uid FROM fp_private_channel_orders
               WHERE owner=$1 AND account=$2 AND stage=ANY($3::text[]) AND next_at<=NOW()
                 AND (lease IS NULL OR lease<NOW()) ORDER BY next_at,order_uid
               LIMIT 1 FOR UPDATE SKIP LOCKED
            )
            UPDATE fp_private_channel_orders j SET lease=NOW()+INTERVAL '3 minutes'
              FROM candidate c WHERE (j.owner,j.account,j.order_uid)=(c.owner,c.account,c.order_uid)
            RETURNING j.*
        """,self.owner,self.account,list(LIVE))

    async def step(self, job):
        stage=job["stage"]
        config=await self.raw_config()
        gateway=await self.gateway(job,config)
        if not gateway:
            return await self.update(job,stage,seconds=90,last_error="paused_or_session_unavailable")
        if stage in ("queued","creating","channel","invited","checking") and datetime.now(timezone.utc)>job["join_until"]:
            return await self.update(job,"review",seconds=1,last_error="invite_expired")
        if stage=="invited" and not job["tg_user"]:
            return await self.update(job,stage,seconds=35)
        if stage in ("queued","creating","channel","invited","checking") and not await self.order_still_paid(job):
            return await self.update(job,"cancelled",seconds=1,last_error="order_not_paid")
        if stage == "queued":
            session = await self.db.get_plugin_telethon_session(self.owner,UUID,job["session_id"])
            if not session or not session.get("password_enc"):
                return await self.update(job,stage,seconds=120,last_error="password_required")
            current=await self.update(job,"creating")
            if not current:
                return
            try:
                new_channel=await gateway.create_private(job["title"],job["marker"])
            except AmbiguousOperation:
                return await self.update(current,"creating",seconds=30,last_error="verify_channel")
            return await self.update(current,"channel",seconds=1,channel_id=new_channel[0],channel_hash=new_channel[1])
        if stage == "creating":
            found=await gateway.find_created(job["title"],job["marker"])
            if not found:
                return await self.update(job,"review",seconds=1,last_error="creation_unconfirmed")
            return await self.update(job,"channel",seconds=1,channel_id=found[0],channel_hash=found[1])
        if stage == "channel":
            invite=await gateway.make_invite(job["channel_id"],job["channel_hash"])
            encrypted=self.service.secrets.encrypt(invite)
            current=await self.update(job,"notifying_invite",invite_enc=encrypted,
                                      join_until=datetime.now(timezone.utc)+timedelta(days=1))
            if not current:
                return
            await asyncio.to_thread(self.fp.send_message,order_chat(int(self.fp.id),job["buyer"]),
                f"Приватный канал для заказа #{job['order_uid']} готов. Запросите вступление: {invite}\n"
                f"В этом чате укажите Telegram-получателя: #канал {job['order_uid']} @username. "
                "До завершения передачи заказ подтверждать не нужно.")
            return await self.update(current,"invited",seconds=12)
        if stage == "notifying_invite":
            return await self.update(job,"review",seconds=1,last_error="invite_notice_unconfirmed")
        if stage == "invited":
            invite=self.service.secrets.decrypt(job["invite_enc"])
            if not await gateway.verify_or_admit_buyer(job["channel_id"],job["channel_hash"],invite,job["tg_user"],job["tg_hash"]):
                return await self.update(job,stage,seconds=25)
            return await self.update(job,"checking",seconds=1)
        if stage == "checking":
            password=await self.service.get_2fa_password(self.owner,UUID,job["session_id"])
            if not password:
                return await self.update(job,stage,seconds=120,last_error="password_required")
            if not await gateway.transfer_owner(job["channel_id"],job["channel_hash"],job["tg_user"],job["tg_hash"],password):
                return await self.update(job,stage,seconds=90,last_error="transfer_not_verified")
            return await self.update(job,"handed",seconds=1,last_error=None,invite_enc=None,tg_hash=None,username=None)
        if stage == "handed":
            # Never repeat a possibly delivered order-confirmation message after a crash.
            current=await self.update(job,"notifying")
            if not current:
                return
            await asyncio.to_thread(self.fp.send_message,order_chat(int(self.fp.id),job["buyer"]),
                f"Права владельца по заказу #{job['order_uid']} переданы. "
                "Проверьте, что в настройках канала вы указаны владельцем, и подтвердите заказ на FunPay.")
            return await self.update(current,"done",seconds=1)
        if stage == "notifying":
            return await self.update(job,"review",seconds=1,last_error="ownership_transferred_notice_unconfirmed")

    async def worker_loop(self):
        while not self.stopped:
            if not self.enabled():
                await asyncio.sleep(4)
                continue
            try:
                job=await self.claim()
                if not job:
                    await asyncio.sleep(4)
                    continue
                try:
                    await asyncio.wait_for(self.step(job), timeout=120)
                except FloodWaitError as exc:
                    # Do not retry Telegram until its stated wait passes.
                    fresh = await self.current(job)
                    if fresh:
                        stage = "queued" if job["stage"]=="queued" and fresh["stage"]=="creating" else fresh["stage"]
                        wait = max(15,int(exc.seconds)+2)
                        await self.update(fresh,stage,seconds=wait,last_error="telegram_rate_limit")
                        await self.db.execute("""
                            UPDATE fp_private_channel_orders
                               SET next_at=GREATEST(next_at,NOW()+make_interval(secs=>$4))
                             WHERE owner=$1 AND account=$2 AND session_id=$3 AND stage=ANY($5::text[])
                        """, self.owner,self.account,job["session_id"],float(wait),list(LIVE))
                except RPCError as exc:
                    fresh=await self.current(job)
                    if fresh:
                        # Time-based restrictions remain enforced by Telegram; no bypass.
                        reason=type(exc).__name__
                        if any(code in reason for code in ("Fresh",)):
                            await self.update(fresh,fresh["stage"],seconds=max(120,int(getattr(exc,"seconds",0))+2),last_error=reason)
                        else:
                            await self.update(fresh,"review",seconds=1,last_error=reason)
                except Exception as exc:
                    fresh=await self.current(job)
                    if fresh:
                        stage=fresh["stage"]
                        if stage in ("queued","creating","channel","invited","checking"):
                            await self.update(fresh,stage,seconds=75,last_error=type(exc).__name__)
                        else:
                            await self.update(fresh,"review",seconds=1,last_error=type(exc).__name__)
                    LOGGER.warning("Private channel operation failed: %s",type(exc).__name__)
            except Exception as exc:
                LOGGER.warning("Private channel queue temporarily unavailable: %s",type(exc).__name__)
                await asyncio.sleep(12)

    async def current(self, job):
        return await self.db.fetchrow("""
            SELECT * FROM fp_private_channel_orders WHERE owner=$1 AND account=$2 AND order_uid=$3 AND lease=$4
        """,self.owner,self.account,job["order_uid"],job["lease"])

    def start(self):
        self.worker=self.launch(self.worker_loop())

    def stop(self):
        self.stopped=True
        for future in tuple(self.tasks):
            future.cancel()


def initialize(cardinal):
    global _plugin
    _plugin=PrivateChannelPlugin(cardinal)
    _plugin.sync(_plugin.initialize())
    ChannelSettings(_plugin,globals()).bind()


def started(cardinal):
    if _plugin and not _plugin.worker:
        _plugin.start()


def stopped(cardinal):
    if _plugin:
        _plugin.stop()


def order_paid(cardinal,event):
    if _plugin and not _plugin.stopped:
        _plugin.launch(_plugin.enqueue(event.order))


def message_received(cardinal,event):
    if _plugin and not _plugin.stopped:
        _plugin.launch(_plugin.identify(event.message))


def deleted(cardinal, callback=None):
    if _plugin:
        _plugin.stop()
        # Retain passive deduplication history; do not delete channels or data in Telegram.
        _plugin.sync(_plugin.set_armed(False))


BIND_TO_PRE_INIT=[initialize]
BIND_TO_POST_INIT=[started]
BIND_TO_PRE_STOP=[stopped]
BIND_TO_NEW_ORDER=[order_paid]
BIND_TO_NEW_MESSAGE=[message_received]
BIND_TO_DELETE=deleted
