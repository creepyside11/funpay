"""Private FunPay dashboard inside Telegram."""

from __future__ import annotations

import asyncio
import base64
import io
import hmac
import json
import logging
import math
import re
import time
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlsplit
from weakref import WeakValueDictionary

from aiohttp import web
from bs4 import BeautifulSoup
import requests
from FunPayAPI.common.enums import OrderStatuses
from FunPayAPI.common import chat_times
from FunPayAPI.common.chat_media import (AVATAR_IMAGE_SOURCE, CHAT_IMAGE_SOURCE, extract_avatar,
                                         is_default_avatar, safe_chat_image, text_chat_image)
from miniapp_controls import Controls, ControlError
import miniapp_sharing as sharing
import miniapp_quick_replies as quick_replies
import miniapp_profiles as profiles
import miniapp_team_orders as team_orders
import miniapp_plugin_pins as plugin_pins
import miniapp_catalog as catalog
import miniapp_agent as agents
import miniapp_agent_actions as agent_actions

if TYPE_CHECKING:
    from bot import AccountRuntime, Database, RuntimeManager

logger = logging.getLogger(__name__)
ASSETS = Path(__file__).with_name("miniapp")
MOSCOW = timezone(timedelta(hours=3))
CACHE_SECONDS = 20
CONFIRMATION_AGE = timedelta(hours=48)
SUPPORT_TICKET = "https://support.funpay.com/tickets/new"
MAX_REFRESHES = 6
MAX_CACHED_ACCOUNTS = 64
SETTINGS = (
    "auto_delivery_enabled",
    "autoreply_enabled",
    "auto_raise_enabled",
    "keep_online_enabled",
    "notify_new_orders",
    "notify_messages",
    "notify_delivery", "notify_order_status", "notify_reviews", "notify_lots_raise",
    "notify_system", "autoreply_new_chats_only", "review_reply_enabled",
    "multi_delivery_enabled", "delivery_auto_restore", "delivery_auto_disable",
)


def telegram_identity(init_data: str, secret: bytes) -> dict[str, Any]:
    """Accept only a fresh user identity signed by Telegram for this bot."""
    if not init_data or len(init_data) > 8192:
        raise ValueError("Missing or oversized Telegram init data")
    pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True, max_num_fields=40)
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate Telegram field")
    supplied_hash = fields.pop("hash", "")
    check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    expected_hash = hmac.new(secret, check_string.encode(), "sha256").hexdigest()
    if not supplied_hash.isascii() or not hmac.compare_digest(supplied_hash, expected_hash):
        raise ValueError("Invalid Telegram signature")
    age = time.time() - int(fields.get("auth_date", "0"))
    if not -60 <= age <= 3600:
        raise ValueError("Expired Telegram session")
    user = json.loads(fields.get("user", "null"))
    if not isinstance(user, dict) or type(user.get("id")) is not int or not 0 < user["id"] < 2**52:
        raise ValueError("Missing Telegram user")
    return user


def parse_public_url(value: str) -> str:
    url = urlsplit(value)
    if (
        url.scheme != "https" or not url.hostname or url.username is not None
        or url.query or url.fragment or url.path.rstrip("/") != "/miniapp"
    ):
        raise ValueError("MINI_APP_URL must be an HTTPS address ending in /miniapp/")
    return value.rstrip("/") + "/"


def load_market_data(runtime: AccountRuntime, part="both") -> dict[str, Any]:
    if part == "confirmations":
        return load_confirmation_orders(runtime)
    account = runtime.account
    data = load_orders(runtime) if part != "lots" else {}
    if part == "orders":
        return data
    data["lots"] = None
    try:
        profile = account.get_user(account.id)
        data["lots"] = [
            {
                "id": str(lot.id),
                "title": lot.title or lot.subcategory.name,
                "category": lot.subcategory.category.name,
                "section": lot.subcategory.name,
                "price": float(lot.price) if lot.price is not None else None,
                "currency": lot.currency.name,
                "amount": lot.amount,
                "auto": lot.auto,
                "kind": lot.subcategory.type.name.lower(),
            }
            for lot in profile.get_lots()
        ]
    except Exception as exc:
        logger.warning("Mini App listings failed (%s)", type(exc).__name__)
    return data


def load_orders(runtime, cursor=None, *, paid_only=False):
    data = {"orders": None}
    skipped = []
    try:
        options = {"state": "paid", "include_closed": False, "include_refunded": False} if paid_only else {}
        cursor, orders, _, _ = runtime.account.get_sales(start_from=cursor, locale="ru", dashboard_skipped=skipped,
                                                        **options)
        data["orders_skipped"] = len(skipped)
        data["next_cursor"] = str(cursor) if cursor else None
        data["has_more_orders"] = bool(cursor)
        data["orders"] = [
            {
                "id": str(order.id),
                "title": order.description,
                "buyer": order.buyer_username,
                "buyer_avatar": html_avatar(getattr(order, "html", "")),
                "category": order.subcategory_name,
                "status": order.status.name.lower(),
                "date": (
                    order.date if order.date.tzinfo else order.date.replace(tzinfo=MOSCOW)
                ).isoformat(),
                "price": float(order.price) if math.isfinite(order.price) else None,
                "currency": order.currency.name,
            }
            for order in orders
        ]
        if skipped and not data["orders"]:
            data["orders"] = None
    except Exception as exc:
        logger.warning("Mini App sales failed (%s)", type(exc).__name__)
    return data


def waiting_for_confirmation(date, *, now=None):
    if not isinstance(date, datetime):
        return False
    if date.tzinfo is None:
        date = date.replace(tzinfo=MOSCOW)
    return (now or datetime.now(timezone.utc)) - date > CONFIRMATION_AGE


def load_confirmation_orders(runtime, cursor=None):
    result = load_orders(runtime, cursor, paid_only=True)
    orders = result.pop("orders")
    result["confirmations"] = None if orders is None else [
        order for order in orders
        if order["status"] == "paid" and waiting_for_confirmation(datetime.fromisoformat(order["date"]))
    ]
    return result


def confirmation_details(account, uid):
    """Read-only recheck. An old purchase date is not proof of delivery."""
    _, rows, _, _ = account.get_sales(id=uid, state="paid", include_closed=False,
                                     include_refunded=False, locale="ru", dashboard_skipped=[])
    match = next((row for row in rows if row.id == uid and row.status is OrderStatuses.PAID), None)
    if not match or not waiting_for_confirmation(match.date):
        raise ControlError("Этот заказ не найден среди оплаченных заказов старше 48 часов.")
    order = account.get_order(uid, include_review=False)
    if order.seller_id != account.id or order.id != uid or order.status is not OrderStatuses.PAID:
        raise ControlError("Статус изменился или заказ не принадлежит этому аккаунту.")
    return {"id": uid, "url": f"https://funpay.com/orders/{uid}/", "support": SUPPORT_TICKET}



def positive_id(raw: Any) -> int:
    if isinstance(raw, str) and raw.isascii() and raw.isdigit() and len(raw) <= 19 and 0 < int(raw) < 2**63:
        return int(raw)
    raise ControlError("Неверный номер.")


message_time = chat_times.message_clock

def public_profile_avatar(peer):
    """Fetch only the public peer profile, without account cookies or redirects."""
    if type(peer) is not int or not 0 < peer < 2**63:
        return None
    try:
        with requests.get(f"https://funpay.com/users/{peer}/", timeout=(2, 3),
                          allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                return None
            # The profile header is near the start; never download the whole listing.
            head = next(response.iter_content(chunk_size=64 * 1024), b"")
            return extract_avatar(BeautifulSoup(head, "lxml"))
    except requests.RequestException:
        return None


def known_chat_peer(account, messages):
    candidates = {peer for message in messages
                  if type(peer := getattr(message, "interlocutor_id", None)) is int
                  and 0 < peer < 2**63 and peer != account.id}
    return next(iter(candidates)) if len(candidates) == 1 else None


def html_avatar(html):
    return extract_avatar(BeautifulSoup(html, "lxml")) if html else None


_ORDER_HASH = re.compile(r"#([a-zA-Z0-9_-]{4,40})(?![a-zA-Z0-9_-])")
_ORDER_PATH = re.compile(r"/orders/([a-zA-Z0-9_-]{4,40})/?$")


def chat_order_id(message):
    if message.author_id != 0:
        return None
    html = getattr(message, "html", "")
    if html:
        for link in BeautifulSoup(html, "lxml").select('[role="alert"] a[href]'):
            href = safe_chat_image(link["href"])
            if href and urlsplit(href).hostname in ("funpay.com", "www.funpay.com"):
                if match := _ORDER_PATH.fullmatch(urlsplit(href).path):
                    return match[1]
    match = _ORDER_HASH.search(message.text or "")
    return match[1] if match else None


def chat_review(review, bot_character=None):
    """Allowlist the visible, plain-text review fields; never emit hidden reviews."""
    if review is None or getattr(review, "hidden", True):
        return None

    def plain_text(value):
        if not isinstance(value, str):
            return ""
        if isinstance(bot_character, str) and bot_character:
            value = value.removesuffix(bot_character)
        return value.strip()

    stars = review.stars
    rating = stars if type(stars) is int and 1 <= stars <= 5 else None
    comment, reply = plain_text(review.text), plain_text(review.reply)
    return {"rating": rating, "comment": comment, "reply": reply} if rating or comment or reply else None


def chat_deals(account, chat_id, messages, after=None):
    """Enrich only trusted FunPay notices in this conversation, in one bounded request."""
    references = {}
    for message in sorted(messages, key=lambda msg: msg.id, reverse=True):
        if after is not None and message.id <= after:
            break
        if key := chat_order_id(message):
            references[message.id] = key
    wanted = list(dict.fromkeys(references.values()))[:10]
    if not wanted:
        return {}
    try:
        # Keep the existing chat usable if order details are unavailable.
        orders = account.get_orders_by_ids(*wanted, include_review=True)
    except Exception as exc:
        logger.info("Mini App chat order enrichment unavailable (%s)", type(exc).__name__)
        return {}
    owner = str(account.id)
    peers = {str(peer) for m in messages if (peer := getattr(m, "interlocutor_id", None))
             and str(peer) != owner}
    if not peers:
        # Some history responses only provide message authors. A single
        # non-system author can identify the other participant, not a crowd.
        peers = {str(m.author_id) for m in messages if str(m.author_id) not in ("0", owner)}
    result = {}
    for message_id, key in references.items():
        order = orders.get(key)
        if not order:
            continue
        members = {str(order.buyer_id), str(order.seller_id)}
        expected = "users-" + "-".join(sorted(members, key=int))
        same_chat = (str(order.chat_id) == str(chat_id)
                     or (str(order.chat_id) == expected and len(peers) == 1 and members - {owner} == peers))
        if owner in members and same_chat and math.isfinite(order.sum):
            review = chat_review(getattr(order, "review", None), getattr(account, "bot_character", None))
            result[message_id] = {"id": key, "price": order.sum, "currency": order.currency.name, "review": review}
    return result


def message_data(message, account_id):
    text = message.text or ""
    original = getattr(message, "image_link", None)
    inline_image = text_chat_image(text)
    candidates = (*(getattr(message, "image_urls", ()) or ()), original, inline_image)
    images = list(dict.fromkeys(url for value in candidates if (url := safe_chat_image(value))))
    image = images[0] if images else None
    return {"id": str(message.id), "author": message.author or "FunPay",
            "mine": message.author_id == account_id,
            "text": "" if inline_image == image and image else text,
            "image": image, "image_alternates": images[1:],
            "has_image": bool(images or original or getattr(message, "has_image", False)),
            "time": message_time(getattr(message, "sent_at", None)),
            "day": chat_times.message_day(getattr(message, "sent_at", None))}


def edit_lot(account, lot_id, body, *, before_write=None):
    """Update only editable fields on a fresh copy. Never serialize delivery secrets."""
    lots = account.get_user(account.id).get_lots()
    if not any(lot.id == lot_id and lot.subcategory.type.name == "COMMON" for lot in lots):
        raise ControlError("Обычный лот не найден в вашем профиле.")
    fields = account.get_lot_fields(lot_id)
    values = {"price": fields.price, "active": fields.active}
    if not fields.auto_delivery and fields.amount is not None:
        values["amount"] = fields.amount
    # LotFields already normalizes missing localized controls to empty strings,
    # and renew_fields writes the canonical summary/description keys on save.
    for field in ("title_ru", "description_ru", "title_en", "description_en"):
        values[field] = getattr(fields, field) or ""
    if "changes" not in body:
        return {"values": values, "currency": fields.currency.name}
    changes = body["changes"]
    if not isinstance(changes, dict) or not changes or changes.keys() - values.keys():
        raise ControlError("Проверьте поля лота.")
    if body.get("original") != values or body.get("currency") != fields.currency.name:
        raise ControlError("Лот изменился. Откройте карточку заново.")
    for key, value in changes.items():
        if key == "price":
            if type(value) not in (int, float) or not 0 < value <= 1_000_000_000:
                raise ControlError("Укажите положительную цену.")
        elif key == "active":
            if type(value) is not bool:
                raise ControlError("Неверное состояние лота.")
        elif key == "amount":
            if type(value) is not int or not 0 <= value <= 2_147_483_647:
                raise ControlError("Укажите целое количество.")
        elif not isinstance(value, str) or len(value) > 12000:
            raise ControlError("Проверьте текст объявления.")
        setattr(fields, key, value)
    if before_write is None:
        account.save_lot(fields)
    else:
        before_write()
        account.save_lot(fields,allow_replay=False)
    return {"ok": True}


class Dashboard:
    def __init__(self, token: str, db: Database, manager: RuntimeManager):
        self.secret = hmac.digest(b"WebAppData", token.encode(), "sha256")
        self.db = db
        self.manager = manager
        self.controls = Controls(manager)
        self.avatar_cache = OrderedDict()
        self.avatar_requests = deque()
        self.avatar_inflight = 0
        self.inbox_clock_attempts = OrderedDict()
        self.inbox_clock_tasks = {}
        self.profile_inflight = 0
        self.profile_cache = OrderedDict()
        self.profile_peers = OrderedDict()
        self.locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
        self.market_cache: OrderedDict[
            tuple[int, str], tuple[AccountRuntime, float, asyncio.Task[dict[str, Any]]]
        ] = OrderedDict()

    def _chat_avatar_key(self, runtime, chat):
        return runtime.telegram_id, runtime.account_key, runtime.account.id, chat.id

    def _cached_chat_avatar(self, runtime, chat):
        key = self._chat_avatar_key(runtime, chat)
        entry = self.avatar_cache.get(key)
        if entry and entry[0] > time.monotonic():
            self.avatar_cache.move_to_end(key)
            return entry
        self.avatar_cache.pop(key, None)
        return None

    def chat_avatar(self, runtime, chat):
        avatar = html_avatar(getattr(chat, "html", ""))
        cached = self._cached_chat_avatar(runtime, chat)
        return (cached[1] or avatar) if cached and is_default_avatar(avatar) else avatar

    async def resolve_chat_avatar(self, runtime, chat, messages):
        cached = self._cached_chat_avatar(runtime, chat)
        current = self.chat_avatar(runtime, chat)
        if not is_default_avatar(current) or cached:
            return current
        peer = known_chat_peer(runtime.account, messages)
        if peer is None:
            return current
        now = time.monotonic()
        while self.avatar_requests and now - self.avatar_requests[0] >= 60:
            self.avatar_requests.popleft()
        if len(self.avatar_requests) >= 8 or self.avatar_inflight >= 2:
            return current
        self.avatar_requests.append(now)
        self.avatar_inflight += 1
        try:
            profile = await asyncio.to_thread(public_profile_avatar, peer)
        finally:
            self.avatar_inflight -= 1
        key = self._chat_avatar_key(runtime, chat)
        self.avatar_cache[key] = (time.monotonic() + (900 if profile else 120), profile)
        self.avatar_cache.move_to_end(key)
        if len(self.avatar_cache) > 512:
            self.avatar_cache.popitem(last=False)
        return profile or current

    async def market_data(self, runtime: AccountRuntime, part: str) -> dict[str, Any]:
        key = (id(runtime), part)
        now = time.monotonic()
        entry = self.market_cache.get(key)
        expired = entry and entry[2].done() and (
            now - entry[1] >= CACHE_SECONDS or entry[2].cancelled() or entry[2].exception()
            or entry[2].result().get(part) is None
        )
        if entry is None or expired:
            if sum(not task.done() for _, _, task in self.market_cache.values()) >= MAX_REFRESHES:
                return {part: None}
            task = asyncio.create_task(asyncio.to_thread(load_market_data, runtime, part))
            self.market_cache[key] = (runtime, now, task)
        else:
            task = entry[2]
        self.market_cache.move_to_end(key)
        while len(self.market_cache) > MAX_CACHED_ACCOUNTS:
            first = next(key for key, (_, _, task) in self.market_cache.items() if task.done())
            del self.market_cache[first]

        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=12)
        except TimeoutError:
            return {part: None}

    def identity(self, request: web.Request) -> dict[str, Any]:
        scheme, _, init_data = request.headers.get("Authorization", "").partition(" ")
        try:
            if scheme.lower() == "tma":
                return telegram_identity(init_data, self.secret)
        except (ValueError, OverflowError, RecursionError):
            pass
        raise web.HTTPUnauthorized(text='{"error":"telegram_auth"}', content_type="application/json")

    async def api(self, request: web.Request) -> web.Response:
        uid = self.identity(request)["id"]
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, RecursionError):
            return self.response({"error": "Неверные данные."}, 400)
        action = request.match_info["action"]
        lock = self.locks.setdefault(uid, asyncio.Lock())
        if lock.locked() and action in {"chats", "history"}:
            return self.response({"error": "Дождитесь окончания операции."}, 429)
        try:
            async with lock:
                runtime = self.manager.get(uid)
                if (not runtime or body.get("account") != str(runtime.account_key)
                        or runtime.telegram_id != uid):
                    return self.response({"error": "account_changed"}, 409)
                result = await self.perform(uid, runtime, action, body)
                if action != "switch" and self.manager.get(uid) is not runtime:
                    return self.response({"error": "account_changed"}, 409)
                return self.response(result)
        except ControlError as exc:
            return self.response({"error": str(exc)}, 400)
        except Exception as exc:
            # Never log message bodies, tokens, or upstream URLs.
            logger.warning("Mini App %s failed (%s)", action, type(exc).__name__)
            return self.response({"error": "Операция не подтверждена. Обновите данные перед повтором."}, 502)

    @staticmethod
    def revoked() -> web.Response:
        return Dashboard.response({"error": "Доступ к кабинету отозван или не был выдан вам.",
                                   "access_revoked": True}, 403)

    async def shared_api(self, request: web.Request) -> web.Response:
        user = self.identity(request)
        uid = user["id"]
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, RecursionError):
            return self.response({"error": "Неверные данные."}, 400)
        ident = body.get("guest")
        action = request.match_info["action"]
        try:
            access = await sharing.grant(self.db, uid, ident)
            if not access:
                return self.revoked()
            owner, key = int(access["owner_id"]), int(access["account_id"])
            # Serialize delegated changes with owner operations and revocation.
            lock = self.locks.setdefault(owner, asyncio.Lock())
            if lock.locked() and action in {"chats", "history"}:
                return self.response({"error": "Дождитесь окончания операции."}, 429)
            async with lock:
                current = await sharing.grant(self.db, uid, ident)
                if not current or dict(current) != dict(access):
                    return self.revoked()
                permissions = frozenset(access["permissions"])
                runtime = self.manager.funpay_account_runtimes.get(key)
                if runtime and runtime.telegram_id != owner:
                    return self.revoked()
                if action == "snapshot":
                    if "fast" in request.query and "orders" in permissions:
                        try:
                            await asyncio.wait_for(
                                sharing.update_guest_name(self.db, uid, key, ident, user.get("first_name")),
                                timeout=1,
                            )
                        except Exception as exc:
                            logger.debug("Mini App guest display name not saved (%s)", type(exc).__name__)
                    part = request.query.get("part")
                    part = part if part in ("orders", "lots") else None
                    if part is not None and part not in permissions:
                        return self.response({"error": "Нет права на просмотр."}, 403)
                    result = {"user": {"name": str(user.get("first_name") or "")[:120]},
                              "state": "connected" if runtime else "disconnected",
                              "permissions": sorted(permissions), "settings": {},
                              "orders": [] if "orders" not in permissions else None,
                              "lots": [] if "lots" not in permissions else None,
                              "account": {"id": None, "name": access["label"], "key": ident,
                                          "balance": None, "currency": None, "active_sales": None}}
                    if runtime:
                        account = runtime.account
                        result["account"]["id"] = str(account.id)
                        if "balance" in permissions:
                            result["account"].update(balance=account.total_balance,
                                                     currency=getattr(account.currency, "name", None))
                        if "orders" in permissions:
                            result["account"]["active_sales"] = account.active_sales
                        if "fast" not in request.query:
                            for field in ("orders", "lots"):
                                if field in permissions and part in (None, field):
                                    result.update(await self.market_data(runtime, field))
                else:
                    required = {"orders": "orders", "team-orders": "orders", "lot": "edit_lots", "chats": "chats", "profile": "chats",
                                "history": "chats", "send": "reply", "image": "reply", "raise": "raise_lots"}
                    if action != "menu" and required.get(action) not in permissions:
                        return self.response({"error": "Нет права на это действие."}, 403)
                    if not runtime:
                        return self.response({"error": "Аккаунт пока не подключён к FunPay."}, 503)
                    if action == "profile" and body.get("chat") is None:
                        return self.response({"error": "Профиль продавца доступен владельцу."}, 403)
                    if action == "menu":
                        if not permissions.intersection({"orders", "publish_lots"}):
                            return self.response({"error": "Нет права на это действие."}, 403)
                        # No caller-provided identity, account ID, or raw menu callbacks.
                        result = await self.controls.menu(uid, runtime, body, (ident, permissions))
                        self.market_cache.pop((id(runtime), "lots"), None)
                    elif action == "team-orders":
                        if body.get("operation") != "list":
                            return self.response({"error": "Менять назначение и отметку выплаты может только владелец."}, 403)
                        try:
                            result = await team_orders.list_guest(
                                self.db, owner, key, uid, ident, user.get("first_name"), body
                            )
                        except ValueError as exc:
                            raise ControlError(str(exc)) from exc
                    elif action == "raise":
                        if body.get("confirm") is not True:
                            raise ControlError("Подтвердите поднятие лотов.")
                        from miniapp_controls import plain
                        result = {"message": plain(await self.manager.raise_lots_now(
                            owner, notify=False, runtime_override=runtime))}
                    else:
                        result = await self.perform(uid, runtime, action, body,
                                                    show_deals="orders" in permissions)
                latest = await sharing.grant(self.db, uid, ident)
                # The read can await marketplace I/O. If the owner changed this
                # grant meanwhile, don't return data decorated for the old role.
                if (not latest or latest["owner_id"] != access["owner_id"]
                        or latest["account_id"] != access["account_id"]
                        or frozenset(latest["permissions"]) != permissions):
                    return self.revoked()
                if self.manager.funpay_account_runtimes.get(key) is not runtime:
                    return self.response({"error": "Аккаунт переподключается. Обновите кабинет."}, 503)
                return self.response(result)
        except ControlError as exc:
            return self.response({"error": str(exc)}, 400)
        except Exception as exc:
            logger.warning("Mini App shared %s failed (%s)", action, type(exc).__name__)
            return self.response({"error": "Операция не подтверждена. Обновите данные перед повтором."}, 502)

    async def manage_access(self, uid, runtime, body):
        key = runtime.account_key
        operation = body.get("operation")
        link = None
        if operation == "create":
            try:
                permissions = sharing.normalized_permissions(body.get("permissions"))
            except ValueError as exc:
                raise ControlError(str(exc)) from exc
            username = (await self.manager.bot.me()).username
            if not username or not re.fullmatch(r"[a-zA-Z0-9_]{5,32}", username):
                raise ControlError("Не удалось определить адрес Telegram-бота.")
            target_id = positive_id(body["target"]) if body.get("target") else None
            if target_id == uid:
                raise ControlError("Нельзя пригласить самого себя.")
            issued = await sharing.issue(self.db, uid, key, permissions, target_id)
            if not issued:
                raise ControlError("Лимит доступов или аккаунт недоступен. Отзовите ненужные приглашения.")
            token, _ = issued
            link = f"https://t.me/{username}?start=fpview_{token}"
        elif operation == "rename":
            if runtime.telegram_id != uid:
                raise ControlError("Менять имена участников может только владелец.")
            try:
                await sharing.rename(self.db, uid, key, body.get("id"), body.get("name"))
            except ValueError as exc:
                raise ControlError(str(exc)) from exc
        elif operation == "revoke":
            if not await sharing.revoke(self.db, uid, key, body.get("id")):
                raise ControlError("Доступ уже отозван или недоступен.")
        elif operation != "list":
            raise ControlError("Неизвестное действие.")
        rows = await sharing.list_owned(self.db, uid, key)
        return {"permissions": sharing.PERMISSIONS, "requires": sharing.REQUIRES, "link": link,
                "access": [{"id": row["id"], "guest": str(row["guest_id"]) if row["guest_id"] else None,
                            "name": sharing.member_name(row["guest_id"], row.get("alias"), row.get("guest_name")),
                            "alias": row.get("alias") if row["guest_id"] else None,
                            "target": str(row["target_id"]) if row.get("target_id") else None,
                            "expires": row["invite_until"].isoformat(), "permissions": row["permissions"]}
                           for row in rows]}

    async def public_profile(self, runtime, body):
        account = runtime.account
        chat = body.get("chat")
        cursor = body.get("cursor")
        raw_cursor = None
        if cursor is not None:
            if not isinstance(cursor, str) or len(cursor) > 225:
                raise ControlError("Неверная страница отзывов.")
            raw_cursor, sep, signature = cursor.partition(".")
            if not sep or not profiles.CURSOR.fullmatch(raw_cursor) or raw_cursor == "0" or not signature.isascii():
                raise ControlError("Неверная страница отзывов.")
        if self.profile_inflight >= 4:
            raise ControlError("Слишком много запросов. Попробуйте чуть позже.")
        self.profile_inflight += 1
        try:
            if chat is None:
                peer = account.id
            else:
                chat_id = positive_id(chat)
                shortcut = account.get_chat_by_id(chat_id)
                if not shortcut:
                    raise ControlError("Обновите список чатов и выберите диалог.")
                key = self._chat_avatar_key(runtime, shortcut)
                cached = self.profile_peers.get(key)
                peer = cached[1] if cached and cached[0] > time.monotonic() else None
                if peer is None:
                    try:
                        identity = await asyncio.to_thread(account.get_chat, chat_id, False, "ru")
                        peer = profiles.profile_peer(identity.html)
                    except Exception:
                        peer = None
                    if peer is None or peer == account.id:
                        raise ControlError("У этого диалога нет доступного профиля FunPay.")
                    self.cache_profile_peer(runtime, shortcut, peer)
            scope = f"profile:{runtime.telegram_id}:{runtime.account_key}:{account.id}:{peer}:"
            if raw_cursor is not None:
                expected = hmac.new(self.secret, (scope + raw_cursor).encode(), "sha256").hexdigest()
                if not hmac.compare_digest(expected, signature):
                    raise ControlError("Неверная страница отзывов.")
            key = (runtime.telegram_id, runtime.account_key, account.id, peer, raw_cursor)
            cached = self.profile_cache.get(key)
            if cached and cached[0] > time.monotonic():
                self.profile_cache.move_to_end(key)
                return cached[1]
            try:
                result = await asyncio.to_thread(profiles.read_profile, peer, raw_cursor)
            except (ValueError, requests.RequestException) as exc:
                raise ControlError("Профиль FunPay сейчас недоступен. Попробуйте позже.") from exc
            page = result.get("profile", result)
            if continuation := page.get("next_cursor"):
                token = hmac.new(self.secret, (scope + continuation).encode(), "sha256").hexdigest()
                page["next_cursor"] = f"{continuation}.{token}"
            self.profile_cache[key] = (time.monotonic() + 45, result)
            self.profile_cache.move_to_end(key)
            if len(self.profile_cache) > 64:
                self.profile_cache.popitem(last=False)
            return result
        finally:
            self.profile_inflight -= 1

    def cache_profile_peer(self, runtime, chat, peer):
        if peer is not None:
            key = self._chat_avatar_key(runtime, chat)
            self.profile_peers[key] = (time.monotonic() + 180, peer)
            self.profile_peers.move_to_end(key)
            if len(self.profile_peers) > 256:
                self.profile_peers.popitem(last=False)

    async def record_chat_clocks(self, runtime, entries):
        try:
            await asyncio.wait_for(chat_times.save_clocks(self.db, runtime.account_key, entries), timeout=1)
        except Exception as exc:
            logger.info("Mini App chat clock persistence unavailable (%s)", type(exc).__name__)

    async def chat_extras(self, runtime, chat, messages, after, show_deals):
        # Avatar resolution may fetch a public profile without account cookies;
        # deal enrichment uses the authorized account. They are independent.
        # Failure in either decoration must not hide a buyer's actual message.
        async def avatar():
            try:
                return await self.resolve_chat_avatar(runtime, chat, messages)
            except Exception as exc:
                logger.info("Mini App chat avatar unavailable (%s)", type(exc).__name__)
                return None

        async def deals():
            if not show_deals:
                return {}
            try:
                return await asyncio.to_thread(chat_deals, runtime.account, chat.id, messages, after)
            except Exception as exc:
                logger.info("Mini App chat amounts unavailable (%s)", type(exc).__name__)
                return {}

        return await asyncio.gather(avatar(), deals())

    async def backfill_inbox_clocks(self, runtime, chats):
        try:
            histories = await asyncio.to_thread(runtime.account.get_chats_histories, {
                chat.id: chat.name for chat in chats
            })
            if not isinstance(histories, dict):
                return {}
            result = {}
            rows = []
            for chat in chats:
                for message in histories.get(chat.id, ()):
                    if message.id == chat.node_msg_id and chat_times.numeric_id(message.chat_id) == chat.id:
                        if clock := message_time(getattr(message, "sent_at", None)):
                            result[chat.id] = clock
                            rows.append((chat.id, message.id, clock))
                        break
            if rows:
                await self.record_chat_clocks(runtime, rows)
            return result
        except Exception as exc:
            logger.info("Mini App inbox clock backfill unavailable (%s)", type(exc).__name__)
            return {}

    async def inbox_clocks(self, runtime, chats):
        known = {}
        cache = getattr(runtime.account, "chat_clocks", None)
        for chat in chats:
            clock = getattr(chat, "last_message_time", None)
            if clock is None and cache is not None:
                clock = cache.get(chat.id, chat.node_msg_id)
            if isinstance(clock, str) and chat_times.CLOCK.fullmatch(clock):
                known[chat.id] = clock
        missing = {chat.id: chat for chat in chats if chat.id not in known}
        if missing:
            try:
                stored = await asyncio.wait_for(self.db.fetch(
                    chat_times.SELECT_CLOCKS, runtime.account_key, list(missing)
                ), timeout=1)
                for row in stored:
                    if row["chat_id"] in missing and missing[row["chat_id"]].node_msg_id == row["message_id"]:
                        known[row["chat_id"]] = row["clock"]
                        del missing[row["chat_id"]]
            except Exception as exc:
                logger.info("Mini App inbox persisted clocks unavailable (%s)", type(exc).__name__)
        key = (runtime.telegram_id, runtime.account_key, runtime.account.id)
        now = time.monotonic()
        # Do not request private history for unread chats just to show a clock.
        # Opening a runner node may affect the upstream read marker.
        candidates = [chat for chat in chats[:50] if chat.id in missing and not chat.unread and chat.node_msg_id > 0
                      and self.inbox_clock_attempts.get((key, chat.id, chat.node_msg_id), 0) <= now][:6]
        if candidates and key not in self.inbox_clock_tasks and len(self.inbox_clock_tasks) < 3:
            for chat in candidates:
                self.inbox_clock_attempts[(key, chat.id, chat.node_msg_id)] = now + 300
            while len(self.inbox_clock_attempts) > 2048:
                self.inbox_clock_attempts.popitem(last=False)
            task = asyncio.create_task(self.backfill_inbox_clocks(runtime, candidates))
            self.inbox_clock_tasks[key] = task
            task.add_done_callback(lambda done: self.inbox_clock_tasks.pop(key, None))
            try:
                known.update(await asyncio.wait_for(asyncio.shield(task), timeout=2))
            except TimeoutError:
                pass  # The Account cache and database will be available on the next refresh.
        return known

    async def perform(self, uid, runtime, action, body, *, show_deals=True, agent_guard=None):
        if action == "profile":
            return await self.public_profile(runtime, body)
        if action == "team-orders":
            if runtime.telegram_id != uid:
                raise ControlError("Назначения доступны владельцу аккаунта.")
            try:
                if body.get("operation") == "list":
                    return await team_orders.list_owned(self.db, uid, runtime.account_key, body)
                if body.get("operation") == "ledger":
                    return await team_orders.ledger_owned(self.db, uid, runtime.account_key, body)
                if body.get("operation") == "set":
                    return await team_orders.set_owned(
                        self.db, uid, runtime, body, (lambda: self.manager.get(uid) is runtime)
                        if agent_guard is None else (lambda: self.manager.funpay_account_runtimes.get(runtime.account_key) is runtime),
                        **({"before_write": agent_guard} if agent_guard is not None else {}),
                    )
                raise ValueError("Неизвестное действие команды.")
            except ValueError as exc:
                raise ControlError(str(exc)) from exc
        if action == "quick-replies":
            if runtime.telegram_id != uid:
                raise ControlError("Шаблоны доступны владельцу аккаунта.")
            try:
                if agent_guard is not None and body.get("operation") in ("save", "delete"):
                    await agent_guard()
                return await quick_replies.perform(self.db, uid, runtime.account_key, body)
            except ValueError as exc:
                raise ControlError(str(exc)) from exc
        if action == "access":
            return await self.manage_access(uid, runtime, body)
        if action == "switch":
            target = positive_id(body.get("target"))
            if not await self.db.get_marketplace_account(uid, "funpay", target):
                raise ControlError("Аккаунт недоступен.")
            await self.manager.activate_account(uid, "funpay", target)
            self.controls.invalidate(uid)
            return {"ok": True}
        if action == "settings":
            name, value = body.get("name"), body.get("value")
            if name is not None:
                if name not in SETTINGS or type(value) is not bool:
                    raise ControlError("Недопустимая настройка.")
                await self.db.set_flag(uid, name, value)
                if name in ("keep_online_enabled", "auto_raise_enabled"):
                    for current in self.manager.funpay_account_runtimes.copy().values():
                        if current.telegram_id == uid:
                            setattr(current, name, value)
            row = await self.db.get_user(uid)
            return {"settings": {key: bool(row[key]) for key in SETTINGS}}
        if action in ("plugins", "plugin"):
            active = self.manager.plugins.runtimes.get(uid)
            if runtime.telegram_id != uid or not active or active.adapter.runtime is not runtime:
                raise ControlError("Плагины ещё не готовы для этого аккаунта. Обновите список.")
            if action == "plugin" and body.get("action") == "pin":
                uuid, value = body.get("uuid"), body.get("value")
                if not isinstance(uuid, str) or uuid not in active.plugins:
                    raise ControlError("Закреплять можно только установленные плагины.")
                try:
                    if agent_guard is not None:
                        await agent_guard()
                    await plugin_pins.set_pin(self.db, uid, runtime.account_key, uuid, value)
                except ValueError as exc:
                    raise ControlError(str(exc)) from exc
                return {"uuid": uuid, "pinned": value}
            result = ({"plugins": self.controls.catalog(uid)} if action == "plugins"
                      else await self.controls.manage(uid, runtime, body))
            if "plugins" in result:
                try:
                    pinned = await plugin_pins.list_pins(self.db, uid, runtime.account_key)
                except Exception as exc:
                    # The normal catalog and settings remain usable if shortcuts
                    # are temporarily unavailable. Do not present a false zero.
                    logger.info("Mini App plugin shortcuts unavailable (%s)", type(exc).__name__)
                    result["pins_available"] = False
                else:
                    result["pins_available"] = True
                    for plugin in result["plugins"]:
                        plugin["pinned"] = plugin["installed"] and plugin["uuid"] in pinned
            return result
        if action == "menu":
            result = await self.controls.menu(uid, runtime, body)
            if "tool" not in body:
                for part in ("orders", "lots", "confirmations"):
                    self.market_cache.pop((id(runtime), part), None)
            return result
        account = runtime.account
        if action == "lot":
            if agent_guard is None:
                result = await asyncio.to_thread(edit_lot, account, positive_id(body.get("lot")), body)
            else:
                loop = asyncio.get_running_loop()
                def before_write():
                    asyncio.run_coroutine_threadsafe(agent_guard(), loop).result(timeout=5)
                result = await asyncio.to_thread(edit_lot, account, positive_id(body.get("lot")), body,
                                                 before_write=before_write)
            if result.get("ok"):
                self.market_cache.pop((id(runtime), "lots"), None)
            return result
        if action == "orders":
            cursor = body.get("cursor")
            if not isinstance(cursor, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", cursor):
                raise ControlError("Неверная страница заказов.")
            return await asyncio.to_thread(load_orders, runtime, cursor)
        if action == "confirmation":
            if runtime.telegram_id != uid:
                raise ControlError("Обращения готовит только владелец аккаунта.")
            if body.get("operation") == "list":
                cursor = body.get("cursor")
                if cursor is None:
                    return await self.market_data(runtime, "confirmations")
                if not isinstance(cursor, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", cursor):
                    raise ControlError("Неверная страница заказов.")
                return await asyncio.to_thread(load_confirmation_orders, runtime, cursor)
            if body.get("operation") == "check":
                order = body.get("order")
                if not isinstance(order, str) or not re.fullmatch(r"[A-Za-z0-9_-]{4,40}", order):
                    raise ControlError("Неверный номер заказа.")
                return await asyncio.to_thread(confirmation_details, account, order)
            raise ControlError("Неизвестная операция.")
        if action == "chats":
            current = await asyncio.to_thread(account.get_chats, True)
            chats = sorted(current.copy().values(), key=lambda c: c.node_msg_id, reverse=True)
            clocks = await self.inbox_clocks(runtime, chats)
            return {"chats": [
                {"id": str(chat.id), "name": chat.name or str(chat.id),
                 "text": chat.last_message_text or "Изображение", "unread": chat.unread,
                 "avatar": self.chat_avatar(runtime, chat), "time": clocks.get(chat.id),
                 "last_message_id": str(chat.node_msg_id)}
                for chat in chats
            ]}
        if action in ("history", "send", "image"):
            chat_id = positive_id(body.get("chat"))
            chat = account.get_chat_by_id(chat_id)
            if not chat:
                raise ControlError("Обновите список чатов и выберите диалог.")
            if action == "history":
                before = positive_id(body["before"]) if body.get("before") else None
                messages = await asyncio.to_thread(account.get_chat_history, chat_id, before, chat.name)
                messages = sorted((m for m in messages if before is None or m.id < before), key=lambda m: m.id)
                after = positive_id(body["after"]) if body.get("after") else None
                self.cache_profile_peer(runtime, chat, known_chat_peer(account, messages))
                avatar, deals = await self.chat_extras(runtime, chat, messages, after, show_deals)
                return {"avatar": avatar, "messages": [
                    {**message_data(m, account.id), **({"deal": deals[m.id]} if m.id in deals else {})}
                    for m in messages
                ]}
            if action == "send":
                text = body.get("text")
                if not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000:
                    raise ControlError("Введите от 1 до 4000 символов.")
                options = {}
                if agent_guard is not None:
                    await agent_guard()
                    options = {"allow_replay":False,"add_to_ignore_list":False}
                sent = await asyncio.to_thread(account.send_message, chat_id, text.strip(), chat.name, **options)
            else:
                try:
                    image = base64.b64decode(body.get("image", ""), validate=True)
                except (TypeError, ValueError):
                    image = b""
                if not image.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or len(image) > 4 * 1024**2:
                    raise ControlError("Выберите PNG или JPEG до 4 МБ.")
                options = {}
                if agent_guard is not None:
                    await agent_guard()
                    options = {"allow_replay":False}
                    media = await asyncio.to_thread(account.upload_image,io.BytesIO(image),type_="chat",allow_replay=False)
                    await agent_guard()
                else:
                    media = io.BytesIO(image)
                sent = await asyncio.to_thread(account.send_image, chat_id, media, chat.name, **options)
            result = message_data(sent, account.id)
            if action == "image":
                result["has_image"] = True
            result["time"] = result["time"] or datetime.now(MOSCOW).strftime("%H:%M")
            clock = message_time(getattr(sent, "sent_at", None))
            result["inbox_time"] = clock
            if clock:
                await self.record_chat_clocks(runtime, [(chat_id, sent.id, clock)])
            return {"sent": result}
        raise ControlError("Неизвестная операция.")

    async def snapshot(self, request: web.Request) -> web.Response:
        user = self.identity(request)
        telegram_id = user["id"]
        runtime = self.manager.get(telegram_id)
        row = await self.db.get_user(telegram_id)
        payload: dict[str, Any] = {
            "user": {"name": str(user.get("first_name") or "")[:120]},
            "account": None,
            "state": "unlinked",
            "orders": [],
            "lots": [],
            "settings": {key: bool(row[key]) for key in SETTINGS} if row else {},
        }
        if runtime is None:
            if await self.db.get_active_marketplace_account(telegram_id, "funpay"):
                payload["state"] = "disconnected"
            return self.response(payload)

        payload["accounts"] = [
            {"key": str(item["id"]), "name": item["label"]}
            for item in await self.db.list_marketplace_accounts(telegram_id, "funpay")
        ]
        part = request.query.get("part")
        if "fast" in request.query:
            market = {"orders": None, "lots": None}
        elif part in ("orders", "lots"):
            market = await self.market_data(runtime, part)
        else:
            market = {**await self.market_data(runtime, "orders"), **await self.market_data(runtime, "lots")}
        if self.manager.get(telegram_id) is not runtime:
            return self.response({"error": "account_changed"}, status=409)

        account = runtime.account
        payload.update(market)
        payload["state"] = "connected"
        payload["account"] = {
            "id": str(account.id),
            "key": str(runtime.account_key),
            "name": account.username or runtime.account_label,
            "balance": account.total_balance,
            "currency": getattr(account.currency, "name", None),
            "active_sales": account.active_sales,
        }
        return self.response(payload)

    @staticmethod
    def response(data: dict[str, Any], status: int = 200) -> web.Response:
        return web.json_response(
            data, status=status, headers={"Cache-Control": "no-store"}
        )


AGENT_ROUTES = frozenset({
    "snapshot","showcase","orders","chats","history","send","image","profile","lot","lot-create",
    "order","refund","raise","settings","confirmation","team-orders","quick-replies","plugins","plugin","access",
    "statistics","review-reply",
})


class AgentRevoked(RuntimeError):
    pass


class AgentAPI:
    def __init__(self, dashboard, showcase):
        self.dashboard = dashboard
        self.showcase = showcase
        self.store = agents.Store(dashboard.db)
        self.limits = agents.Limits()
        self.prune_at = 0
        try:
            self.boundary = agents.Boundary.configured()
        except ValueError:
            self.boundary = None
            logger.warning("Mini App Agent API disabled: invalid HTTPS ingress configuration")

    def reply(self, body, status=200):
        response = self.dashboard.response(body,status)
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response

    async def management(self, request):
        try:
            uid = self.dashboard.identity(request)["id"]
        except web.HTTPUnauthorized:
            return self.reply({"error":"telegram_auth"},401)
        if self.boundary is None:
            return self.reply({"available":False})
        if (not self.boundary.secure(request) or request.query_string
                or request.headers.getall("Origin",[]) not in ([],[self.boundary.origin])):
            return self.reply({"error":"Для управления кодами нужен защищённый кабинет."},403)
        try:
            body = await self.document(request,8192)
            if body.get("operation") == "accounts":
                rows = await self.dashboard.db.fetch("""
                    SELECT id,label FROM marketplace_accounts WHERE telegram_id=$1
                      AND marketplace='funpay' AND enabled ORDER BY created_at,id
                """,uid)
                return self.reply({"available":True,"endpoint":self.boundary.origin+"/agent/v1/",
                                   "accounts":[{"id":str(row["id"]),"name":row["label"]} for row in rows]})
            selected = positive_id(body.get("subject"))
            shop = await self.dashboard.db.fetchrow("""
                SELECT telegram_id,external_id FROM marketplace_accounts WHERE telegram_id=$1
                  AND id=$2 AND marketplace='funpay' AND enabled
            """,uid,selected)
            if not shop or shop["telegram_id"] != uid:
                return self.reply({"error":"Аккаунт недоступен."},403)
            result = await self.store.change(uid,selected,shop["external_id"],body)
            return self.reply({"available":True,**result})
        except (ControlError,agents.Invalid) as exc:
            return self.reply({"error":str(exc)},400)
        except Exception as exc:
            logger.warning("Agent credential management unavailable (%s)",type(exc).__name__)
            return self.reply({"error":"Операция не подтверждена. Проверьте список кодов."},502)

    @staticmethod
    async def document(request, limit):
        if request.content_type != "application/json" or (request.content_length or 0) > limit:
            raise agents.Invalid("Ожидается небольшой JSON-объект.")
        raw = bytearray()
        async for chunk in request.content.iter_chunked(8192):
            raw.extend(chunk)
            if len(raw) > limit:
                raise agents.Invalid("JSON превышает допустимый размер.")
        def pairs(values):
            result = dict(values)
            if len(result) != len(values):
                raise agents.Invalid("Ключи JSON не должны повторяться.")
            return result
        try:
            body = json.loads(raw,object_pairs_hook=pairs)
            if not isinstance(body,dict) or agents.CODE_IN_TEXT.search(agents.canonical(body)):
                raise ValueError
        except (ValueError,TypeError,RecursionError):
            raise agents.Invalid("Проверьте JSON. Не помещайте код агента в данные запроса.") from None
        return body

    def runtime(self, principal):
        runtime = self.dashboard.manager.funpay_account_runtimes.get(principal.account_id)
        if (not runtime or runtime.telegram_id != principal.owner_id or runtime.account_key != principal.account_id
                or str(runtime.account.id) != principal.seller_id or runtime.stop_event.is_set()):
            return None
        return runtime

    async def guard(self, principal, runtime):
        if self.runtime(principal) is not runtime or not await self.store.current(principal):
            raise AgentRevoked

    @staticmethod
    def redact(value):
        if isinstance(value,str):
            return agents.CODE_IN_TEXT.sub("[код скрыт]",value)
        if isinstance(value,list):
            return [AgentAPI.redact(item) for item in value]
        if isinstance(value,dict):
            return {AgentAPI.redact(key):AgentAPI.redact(item) for key,item in value.items()}
        return value

    @staticmethod
    def forbidden(action,body):
        if (action=="settings" and body) or (action=="access" and body!={"operation":"list"}):
            return True
        if action=="plugin" and body.get("action")!="pin":
            # Installation, toggling and arbitrary plugin callbacks can
            # affect the entire bot/other shops or reach Telegram directly.
            return True
        if action=="quick-replies" and body.get("operation") not in ("list","save","delete"):
            return True
        return bool({"account","guest","owner_id","seller_id","target","subject"} & set(body))

    async def dispatch(self, principal, runtime, action, body):
        dash = self.dashboard
        uid = principal.owner_id
        if action=="snapshot":
            part = body.get("part","summary")
            if set(body)-{"part"} or part not in ("summary","orders","lots","both"):
                raise agents.Invalid("Выберите сводку, заказы или лоты.")
            account = runtime.account
            result = {"account":{"id":principal.seller_id,"name":account.username or runtime.account_label,
                                 "balance":account.total_balance,"currency":getattr(account.currency,"name",None),
                                 "active_sales":account.active_sales},"state":"connected"}
            for name in ("orders","lots"):
                if part in (name,"both"):
                    result.update(await dash.market_data(runtime,name))
            return result
        if action=="showcase":
            return await self.showcase.query(body)
        if action=="statistics":
            days = body.get("days",7)
            if set(body)-{"days"} or type(days) is not int or days not in (0,1,7,30,90,365):
                raise agents.Invalid("Выберите период: 1, 7, 30, 90, 365 дней или 0 (всё время).")
            page = await dash.market_data(runtime,"orders")
            if not isinstance(page.get("orders"),list):
                raise ControlError("Данные о продажах временно недоступны.")
            since = datetime.now(timezone.utc)-timedelta(days=days) if days else datetime.min.replace(tzinfo=timezone.utc)
            chosen = [o for o in page["orders"] if datetime.fromisoformat(o["date"])>=since]
            closed = [o for o in chosen if o["status"]=="closed"]
            revenue = {}
            for sale in closed:
                revenue[sale["currency"]] = revenue.get(sale["currency"],0)+(sale["price"] or 0)
            return {"days":days,"orders":len(chosen),"closed":len(closed),
                    "paid":sum(o["status"]=="paid" for o in chosen),
                    "refunds":sum("refund" in o["status"] for o in chosen),
                    "buyers":len({o["buyer"] for o in chosen if o["buyer"]}),"revenue":revenue,
                    "partial":bool(page.get("orders_skipped") or (page.get("next_cursor") and len(chosen)==len(page["orders"])))}
        if action in ("order","lot-create","refund"):
            return await agent_actions.prepare(dash.secret,principal,action,runtime,body)
        if action=="review-reply":
            if set(body)!={"order","text"} or not isinstance(body["text"],str) or not 1<=len(body["text"].strip())<=999:
                raise agents.Invalid("Введите ответ на отзыв до 999 символов.")
            account = runtime.account
            order = await asyncio.to_thread(agent_actions.sold_order,account,body["order"],include_review=True)
            if not getattr(order,"review",None) or getattr(order.review,"hidden",True):
                raise agents.Invalid("Доступный отзыв покупателя не найден в выбранном магазине.")
            from bot import normalize_review_reply, render_template
            text = normalize_review_reply(render_template(body["text"],order=order,review=order.review,account=account))
            if not text:
                raise agents.Invalid("Ответ не может быть пустым.")
            await self.guard(principal,runtime)
            await asyncio.to_thread(account.send_review,order.id,text,allow_replay=False)
            return {"ok":True,"order":order.id}
        if action=="raise":
            if body != {"confirm":True}:
                raise agents.Invalid("Подтвердите поднятие лотов.")
            from miniapp_controls import plain
            return {"message":plain(await dash.manager.raise_lots_now(
                uid,notify=False,runtime_override=runtime,plugin_hooks=False,
                before_action=lambda:self.guard(principal,runtime)))}
        return await dash.perform(uid,runtime,action,body,agent_guard=lambda:self.guard(principal,runtime))

    async def invoke(self, request):
        boundary = self.boundary
        error = lambda message,status: self.reply({"error":message},status)
        if (boundary is None or not boundary.secure(request) or request.query_string or "Origin" in request.headers
                or "Cookie" in request.headers or "Sec-Fetch-Site" in request.headers):
            return error("Требуется отдельный защищённый API-клиент.",403)
        if not self.limits.entry(boundary.peer(request),not request.secure):
            response = error("Слишком много запросов. Повторите через минуту.",429)
            response.headers["Retry-After"] = "60"
            return response
        action = request.match_info.get("action","")
        key_hash = None
        started = None
        label = "unknown"
        try:
            auth = request.headers.getall("Authorization",[])
            principal = await self.store.authenticate(auth[0]) if len(auth)==1 else None
            if principal is None:
                return error("Код недействителен.",401)
            if not self.limits.approved(principal.ident):
                response = error("Слишком много запросов. Повторите через минуту.",429)
                response.headers["Retry-After"] = "60"
                return response
            now = time.monotonic()
            if now >= self.prune_at:
                self.prune_at = now + 3600
                try:
                    await self.store.trim_audit()
                except Exception:
                    logger.info("Agent audit retention temporarily unavailable")
            if action not in AGENT_ROUTES:
                await self.store.log(principal,"denied","denied")
                return error("Действие недоступно через машинный API.",403)
            body = await self.document(request,6*1024**2 if action=="image" else 65536)
            label = action
            if self.forbidden(action,body):
                await self.store.log(principal,action,"denied")
                return error("Это действие требует входа владельца через Telegram.",403)
            runtime = self.runtime(principal)
            if runtime is None:
                return error("Привязанный аккаунт сейчас отключён.",503)
            lock = self.dashboard.locks.setdefault(principal.owner_id,asyncio.Lock())
            if lock.locked():
                return error("Аккаунт выполняет другую операцию. Повторите позже.",429)
            async with lock:
                await self.guard(principal,runtime)
                native_commit = ((action=="lot-create" and body.get("operation")=="publish")
                                 or (action=="refund" and body.get("operation")=="commit"))
                write = (native_commit or action in ("send","image","raise","plugin","review-reply")
                         or (action=="lot" and "changes" in body)
                         or (action=="team-orders" and body.get("operation")=="set")
                         or (action=="quick-replies" and body.get("operation")!="list"))
                token, handler = None, None
                if write:
                    if native_commit:
                        label = action + ".commit"
                    keys = request.headers.getall("Idempotency-Key",[])
                    if len(keys)!=1:
                        raise agents.Invalid("Для записи укажите один Idempotency-Key.")
                    key_hash,payload_hash = self.store.write_hashes(label,keys[0],body)
                    prior = await self.store.previous(principal,key_hash,payload_hash)
                    if prior:
                        await self.guard(principal,runtime)
                        if prior=="done":
                            return self.reply({"ok":True,"replayed":True})
                        return error("Операция уже запрашивалась. Проверьте результат перед повтором.",409)
                    if native_commit:
                        token,handler = await self.dispatch(principal,runtime,action,body)
                    state,key_hash = await self.store.reserve(principal,label,keys[0],body,token)
                    if state=="revoked":
                        raise AgentRevoked
                    if state=="done":
                        await self.guard(principal,runtime)
                        return self.reply({"ok":True,"replayed":True})
                    if state!="reserved":
                        return error("Операция уже запрашивалась. Проверьте результат перед повтором.",409)
                    started = principal
                await self.guard(principal,runtime)
                result = await handler() if handler else await self.dispatch(principal,runtime,action,body)
                if started:
                    await self.store.finish(principal,label,key_hash,"done")
                    started = None
                elif not await self.store.log(principal,label,"done"):
                    raise AgentRevoked
                await self.guard(principal,runtime)
            return self.reply(self.redact(result))
        except AgentRevoked:
            if started:
                await self.note_unknown(started,label,key_hash)
            return error("Код отозван или привязка аккаунта изменилась.",401)
        except (agents.Invalid,ControlError,catalog.Invalid,agent_actions.FormError) as exc:
            if started:
                await self.note_unknown(started,label,key_hash)
            return error(self.redact(str(exc)),400)
        except catalog.Gone:
            return error("Предложение недоступно.",404)
        except catalog.Changed:
            return self.reply({"error":"Витрина изменилась. Откройте её заново.","changed":True},409)
        except Exception as exc:
            if started:
                await self.note_unknown(started,label,key_hash)
            logger.warning("Agent operation failed (%s, %s)",label,type(exc).__name__)
            return error("Результат не подтверждён. Проверьте его перед повтором.",502)

    async def note_unknown(self, principal, label, key_hash):
        try:
            await self.store.finish(principal,label,key_hash,"unknown")
        except Exception:
            logger.warning("Agent operation journal temporarily unavailable")


async def start_dashboard(
    bot_token: str, db: Database, manager: RuntimeManager, port: int
) -> web.AppRunner:
    dashboard = Dashboard(bot_token, db, manager)
    showcase = catalog.Showcase()
    machine = AgentAPI(dashboard,showcase)
    catalog_limits = OrderedDict()

    @web.middleware
    async def security_headers(request: web.Request, handler: Any) -> web.StreamResponse:
        response = await handler(request)
        response.headers.update({
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                "default-src 'self'; script-src 'self' https://telegram.org; "
                "img-src 'self' data: https://funpay.com https://*.funpay.com https://funpaycdn.com "
                f"https://*.funpaycdn.com https://funpay.ru https://*.funpay.ru {AVATAR_IMAGE_SOURCE} {CHAT_IMAGE_SOURCE} https://sfunpay.com/s/; "
                "base-uri 'none'; object-src 'none'; "
                "frame-ancestors https://web.telegram.org https://*.telegram.org https://t.me"
            ),
        })
        if request.path.startswith("/cs2"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' https://*.steamstatic.com "
                "https://*.steamcontent.com https://*.lis-skins.com https://lis-skins.com; "
                "object-src 'none'; base-uri 'none'; form-action 'none'"
            )
        return response

    async def index(request: web.Request) -> web.FileResponse:
        return web.FileResponse(ASSETS / "index.html", headers={"Cache-Control": "no-cache"})

    async def asset(request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        if name not in {"app.css", "app.js", "catalog.js", "catalog.css", "refined-controls.css", "desk-layout.css", "agents.css", "agents.js", "profiles.css", "profiles.js", "photos.js", "demo-purchase.svg", "ledger.js", "brand.svg", "chat-weave.svg", "cabinet.css", "cabinet-hero.webp", "cabinet-tools.webp", "cabinet-overview-bg.webp", "cabinet-chats-bg.webp"}:
            raise web.HTTPNotFound()
        return web.FileResponse(ASSETS / name, headers={"Cache-Control": "no-cache"})

    async def health(request: web.Request) -> web.Response:
        return web.Response(text="ok")

    app = web.Application(middlewares=[security_headers], client_max_size=6 * 1024**2)

    async def close_catalog(_app):
        await showcase.close()

    app.on_cleanup.append(close_catalog)

    async def public_catalog(request):
        # A fresh Telegram identity limits the public proxy to visitors of the
        # bot. This handler never resolves/uses any connected shop, cookie or
        # guest grant, and performs no sale, order or other upstream mutation.
        uid = dashboard.identity(request)["id"]
        now = time.monotonic()
        calls = catalog_limits.setdefault(uid, deque(maxlen=50))
        catalog_limits.move_to_end(uid)
        if len(catalog_limits) > 1024:
            catalog_limits.popitem(last=False)
        while calls and calls[0] <= now - 60:
            calls.popleft()
        if len(calls) >= 50:
            return dashboard.response({"error":"Слишком много запросов. Повторите через минуту."}, 429)
        calls.append(now)
        try:
            if request.content_length is not None and request.content_length > 8192:
                raise ValueError
            raw = bytearray()
            async for chunk in request.content.iter_chunked(4096):
                raw.extend(chunk)
                if len(raw) > 8192:
                    raise ValueError
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, RecursionError, asyncio.IncompleteReadError):
            return dashboard.response({"error":"Проверьте параметры каталога."}, 400)
        try:
            return dashboard.response(await showcase.query(body))
        except catalog.Invalid as exc:
            return dashboard.response({"error":str(exc)}, 400)
        except catalog.Changed as exc:
            return dashboard.response({"error":str(exc),"changed":True}, 409)
        except catalog.Gone as exc:
            return dashboard.response({"error":str(exc)}, 404)
        except catalog.Unavailable as exc:
            return dashboard.response({"error":str(exc)}, 502)
        except Exception as exc:
            logger.warning("Mini App showcase unavailable (%s)", type(exc).__name__)
            return dashboard.response({"error":"Публичный каталог FunPay временно недоступен. Попробуйте позже."}, 502)

    async def skins(request):
        from bot import LIS_SKINS_PLUGIN_UUID
        slug = request.match_info.get("slug")
        if not slug:
            demo = json.loads((ASSETS / "cs2-demo.json").read_text(encoding="utf-8"))
            return dashboard.response({"demo": True, "items": demo})
        for runtime in manager.plugins.runtimes.values():
            plugin = runtime.plugins.get(LIS_SKINS_PLUGIN_UUID)
            if plugin and plugin.enabled:
                shop = getattr(plugin.module, "_shop", None)
                if shop and shop.slug == slug:
                    return dashboard.response(shop.public())
        return dashboard.response({"items": [], "offline": True}, 404)

    async def storefront(request):
        name = request.match_info.get("file", "cs2.html")
        return web.FileResponse(ASSETS / name, headers={
            "Cache-Control": "no-cache", "X-Robots-Tag": "noindex",
        })

    app.router.add_get("/cs2", storefront)
    app.router.add_get("/cs2/", storefront)
    app.router.add_get(r"/cs2/{file:cs2[.](css|js)}", storefront)
    app.router.add_get("/cs2/data", skins)
    app.router.add_get("/cs2/{slug}/data", skins)
    app.router.add_get("/cs2/{slug}", storefront)
    app.router.add_get("/cs2/{slug}/", storefront)
    app.router.add_get("/", index)
    app.router.add_get("/miniapp", index)
    app.router.add_get("/miniapp/", index)
    app.router.add_get("/miniapp/{name}", asset)
    app.router.add_get("/health", health)
    app.router.add_post("/miniapp/api/snapshot", dashboard.snapshot)
    app.router.add_post("/miniapp/api/showcase", public_catalog)
    app.router.add_post("/miniapp/api/agents", machine.management)
    app.router.add_post("/agent/v1/{action:[a-z-]{1,32}}", machine.invoke)

    app.router.add_post("/miniapp/api/{action:orders|chats|history|send|image|plugin|plugins|menu|settings|switch|lot|access|quick-replies|confirmation|profile|team-orders}", dashboard.api)
    app.router.add_post("/miniapp/api/shared/{action:snapshot|orders|chats|history|send|image|menu|lot|raise|profile|team-orders}", dashboard.shared_api)

    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", port).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner
