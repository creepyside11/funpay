"""Private, read-only FunPay dashboard inside Telegram."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from collections import OrderedDict
from datetime import timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlsplit

from aiohttp import web

if TYPE_CHECKING:
    from bot import AccountRuntime, Database, RuntimeManager

logger = logging.getLogger(__name__)
ASSETS = Path(__file__).with_name("miniapp")
MOSCOW = timezone(timedelta(hours=3))
CACHE_SECONDS = 20
MAX_REFRESHES = 6
MAX_CACHED_ACCOUNTS = 64
SETTINGS = (
    "auto_delivery_enabled",
    "autoreply_enabled",
    "auto_raise_enabled",
    "keep_online_enabled",
    "notify_new_orders",
    "notify_messages",
    "notify_delivery",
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


def load_market_data(runtime: AccountRuntime) -> dict[str, Any]:
    account = runtime.account
    data: dict[str, Any] = {"orders": None, "lots": None}
    try:
        cursor, orders, _, _ = account.get_sales()
        data["has_more_orders"] = bool(cursor)
        data["orders"] = [
            {
                "id": str(order.id),
                "title": order.description,
                "buyer": order.buyer_username,
                "category": order.subcategory_name,
                "status": order.status.name.lower(),
                "date": (
                    order.date if order.date.tzinfo else order.date.replace(tzinfo=MOSCOW)
                ).isoformat(),
                "price": order.price,
                "currency": order.currency.name,
            }
            for order in orders
        ]
    except Exception:
        logger.warning("Mini App could not load FunPay orders for account %s", runtime.account_key)

    try:
        profile = account.get_user(account.id)
        data["lots"] = [
            {
                "id": str(lot.id),
                "title": lot.title or lot.subcategory.name,
                "category": lot.subcategory.category.name,
                "section": lot.subcategory.name,
                "price": lot.price,
                "currency": lot.currency.name,
                "amount": lot.amount,
                "auto": lot.auto,
                "kind": lot.subcategory.type.name.lower(),
            }
            for lot in profile.get_lots()
        ]
    except Exception:
        logger.warning("Mini App could not load FunPay listings for account %s", runtime.account_key)
    return data


class Dashboard:
    def __init__(self, token: str, db: Database, manager: RuntimeManager):
        self.secret = hmac.digest(b"WebAppData", token.encode(), "sha256")
        self.db = db
        self.manager = manager
        self.market_cache: OrderedDict[
            int, tuple[AccountRuntime, float, asyncio.Task[dict[str, Any]]]
        ] = OrderedDict()

    async def market_data(self, runtime: AccountRuntime) -> dict[str, Any]:
        key = id(runtime)
        now = time.monotonic()
        entry = self.market_cache.get(key)
        if entry is None or (entry[2].done() and now - entry[1] >= CACHE_SECONDS):
            if sum(not task.done() for _, _, task in self.market_cache.values()) >= MAX_REFRESHES:
                return {"orders": None, "lots": None}
            task = asyncio.create_task(asyncio.to_thread(load_market_data, runtime))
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
            return {"orders": None, "lots": None}

    async def snapshot(self, request: web.Request) -> web.Response:
        scheme, _, init_data = request.headers.get("Authorization", "").partition(" ")
        try:
            if scheme.lower() != "tma":
                raise ValueError("Missing Telegram authorization")
            user = telegram_identity(init_data, self.secret)
        except (ValueError, OverflowError):
            return self.response({"error": "telegram_auth"}, status=401)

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

        market = await self.market_data(runtime)
        if self.manager.get(telegram_id) is not runtime:
            return self.response({"error": "account_changed"}, status=409)

        account = runtime.account
        payload.update(market)
        payload["state"] = "connected"
        payload["account"] = {
            "id": str(account.id),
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


async def start_dashboard(
    bot_token: str, db: Database, manager: RuntimeManager, port: int
) -> web.AppRunner:
    dashboard = Dashboard(bot_token, db, manager)

    @web.middleware
    async def security_headers(request: web.Request, handler: Any) -> web.StreamResponse:
        response = await handler(request)
        response.headers.update({
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                "default-src 'self'; script-src 'self' https://telegram.org; "
                "base-uri 'none'; object-src 'none'; "
                "frame-ancestors https://web.telegram.org https://*.telegram.org https://t.me"
            ),
        })
        return response

    async def index(request: web.Request) -> web.FileResponse:
        return web.FileResponse(ASSETS / "index.html", headers={"Cache-Control": "no-cache"})

    async def asset(request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        if name not in {"app.css", "app.js", "hero.webp", "accent.webp"}:
            raise web.HTTPNotFound()
        return web.FileResponse(ASSETS / name, headers={"Cache-Control": "no-cache"})

    async def health(request: web.Request) -> web.Response:
        return web.Response(text="ok")

    app = web.Application(middlewares=[security_headers], client_max_size=1024)
    app.router.add_get("/", index)
    app.router.add_get("/miniapp", index)
    app.router.add_get("/miniapp/", index)
    app.router.add_get("/miniapp/{name}", asset)
    app.router.add_get("/health", health)
    app.router.add_post("/miniapp/api/snapshot", dashboard.snapshot)

    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", port).start()
    except BaseException:
        await runner.cleanup()
        raise
    return runner
