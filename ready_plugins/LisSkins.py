"""CS2 storefront. All mutable shop state runs on the bot event loop."""
import asyncio
from contextvars import ContextVar
import html
import json
import logging
import re
import secrets
import time
from decimal import Decimal as D, ROUND_CEILING
from urllib.parse import parse_qs, urlsplit

import requests
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CopyTextButton
from FunPayAPI.common.enums import Currency, SubCategoryTypes
from FunPayAPI.types import LotFields

NAME = "CS2 · LIS-SKINS"
VERSION = "1.0.0"
DESCRIPTION = "Витрина CS2, персональные лоты и обмен Steam"
CREDITS = "FunPay aiogram bot"
UUID = "afc83ac9-668d-43e3-88ca-6c375864fcc6"
SETTINGS_PAGE = True
TELETHON = False
ROOT = "https://funpay.bothost.tech/cs2/"
MARK = re.compile(r"\bCS2-([0-9A-F]{12})\b", re.I)
SCHEMA = """
CREATE TABLE IF NOT EXISTS lis_shops(
 owner bigint REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
 seller bigint, slug text UNIQUE NOT NULL, config text NOT NULL,
 PRIMARY KEY(owner,seller));
CREATE TABLE IF NOT EXISTS lis_numbers(
 slug text REFERENCES lis_shops(slug) ON DELETE CASCADE,
 name text, num int, PRIMARY KEY(slug,name), UNIQUE(slug,num));
CREATE TABLE IF NOT EXISTS lis_jobs(
 ref text PRIMARY KEY, slug text REFERENCES lis_shops(slug) ON DELETE CASCADE,
 buyer bigint, item bigint, state text, data text, paid_id text UNIQUE,
 updated timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS lis_active_buyer ON lis_jobs(slug,buyer)
 WHERE state IN ('creating','listed','paid','buying','trade');
CREATE UNIQUE INDEX IF NOT EXISTS lis_active_item ON lis_jobs(slug,item)
 WHERE state IN ('creating','listed','paid','buying','trade');
"""
_panel_bot = ContextVar("lis_panel", default=None)
_shop = None
_pending_input = None
log = logging.getLogger("lis")


class Problem(Exception):
    """Only explicit, non-sensitive text can be shown to Telegram."""


def trade(value):
    url = urlsplit(value)
    if (url.scheme != "https" or url.netloc != "steamcommunity.com"
            or url.path.rstrip("/") != "/tradeoffer/new" or url.fragment):
        raise ValueError
    fields = parse_qs(url.query, strict_parsing=True, keep_blank_values=True)
    if set(fields) != {"partner", "token"} or any(len(v) != 1 for v in fields.values()):
        raise ValueError
    partner, token = fields["partner"][0], fields["token"][0]
    if not (re.fullmatch("[1-9][0-9]{0,9}", partner) and int(partner) < 2**32
            and re.fullmatch("[A-Za-z0-9_-]{8}", token)):
        raise ValueError
    return dict(partner=partner, token=token)


def api(key, endpoint, **params):
    buy = endpoint == "market/buy"
    response = requests.request(
        "POST" if buy else "GET", "https://api.lis-skins.com/v1/" + endpoint,
        headers={"Authorization": "Bearer " + key, "Accept": "application/json"},
        timeout=(5, 15), allow_redirects=False,
        **({"json": params} if buy else {"params": params}))
    if not 200 <= response.status_code < 300:
        raise Problem(f"LIS-SKINS · HTTP {response.status_code}")
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("error") or payload.get("success") is False:
        raise Problem("LIS-SKINS отклонил запрос")
    return payload


def inventory(key, limit, name=None):
    query = {"game": "csgo", "only_unlocked": 1, "sort_by": "lowest_price" if name else "newest"}
    if name:
        query["names[]"] = name
    seen = set()
    for _ in range(6 if name else 12):
        page = api(key, "market/search", **query)
        rows = page.get("data")
        if not isinstance(rows, list):
            raise Problem("Неизвестный формат каталога LIS-SKINS")
        for row in rows:
            try:
                title = (row.get("name") or row.get("market_hash_name") or "").strip()
                price = D(str(row["price"]))
                ident = int(row["id"])
                if (not title or len(title) > 160 or ident <= 0 or not price.is_finite()
                        or not 0 < price <= D(limit) or (name and title != name)
                        or str(row.get("delivery_type") or 1) != "1"
                        or row.get("currency", "USD") != "USD"):
                    continue
                yield dict(name=title, cost=str(price), item=ident,
                           image=row.get("image_url") or row.get("image") or "")
            except (ArithmeticError, KeyError, TypeError, ValueError, AttributeError):
                continue
        cursor = (page.get("meta") or {}).get("next_cursor")
        if not cursor or cursor in seen or not rows:
            break
        seen.add(cursor)
        query["cursor"] = cursor


def base_name(name):
    name = re.sub(r"(StatTrak™|Souvenir) ", "", name)
    return re.sub(r" \((Factory New|Minimal Wear|Field-Tested|Well-Worn|Battle-Scarred)\)$", "", name)


def pictures():
    # ByMykel/CSGO-API maps English names to Steam's official item artwork.
    r = requests.get("https://raw.githubusercontent.com/ByMykel/CSGO-API/main/public/api/en/skins.json",
                     timeout=(5, 20))
    r.raise_for_status()
    return {x["name"]: x["image"] for x in r.json() if x.get("image")}


def catalog(key, cfg, images):
    items = {}
    for row in inventory(key, cfg["cap"]):
        name = row["name"]
        image = row["image"]
        if not isinstance(image, str) or not re.fullmatch(
                r"https://(?:[\w.-]+\.)?(?:steamstatic|steamcontent|lis-skins)\.com/[^ \n]+", image):
            image = images.get(base_name(name))
        if not image or (" | " not in name and not name.startswith("★")):
            continue
        if name not in items or D(row["cost"]) < D(items[name]["cost"]):
            items[name] = dict(row, image=image)
    if not items:
        raise Problem("Нет скинов с фото в пределах лимита. Проверьте курс, лимит и доступ к API.")
    return items


def price(cost, cfg):
    return (D(cost) * D(cfg["rate"]) * (1 + D(cfg["markup"]) / 100)).quantize(
        D("0.01"), rounding=ROUND_CEILING)


def quote(fp, node, cost, cfg):
    net = price(cost, cfg)
    calc = fp.calc(SubCategoryTypes.COMMON, node, price=float(net))
    if calc.account_currency != Currency.RUB:
        raise Problem("Выберите рубли в аккаунте FunPay.")
    total = min((D(str(m.price)) for m in calc.methods if m.currency == Currency.RUB), default=None)
    if calc.min_price_currency == Currency.RUB and calc.min_price_with_commission:
        total = D(str(calc.min_price_with_commission))
    if total is None or total < net:
        raise Problem("FunPay не вернул цену покупателя в рублях.")
    return dict(net=str(net), total=f"{total:.2f}", node=node)


def template(fp, lot):
    fields = fp.get_lot_fields(lot)
    if (fields.currency != Currency.RUB or fields.secrets or fields.auto_delivery
            or MARK.search(fields.title_ru) or fields.lot_id != lot
            or not fields.subcategory or not re.search(r"counter[ -]?strike|cs[ :]*2|cs:?[ ]?go",
                                                        fields.subcategory.category.name, re.I)):
        raise Problem("Нужен обычный лот CS2 в рублях без автовыдачи FunPay.")
    return fields


def publish(fp, j):
    form = template(fp, j["template"])
    if int(form.fields["node_id"]) != j["node"]:
        raise Problem("Изменился раздел шаблона.")
    fields = {k: v for k, v in form.fields.items() if k.startswith("fields[")
              and not k.startswith(("fields[images]", "fields[payment_msg]", "fields[desc]", "fields[summary]"))}
    title = f"CS2-{j['ref']} · {j['name']}"[:100]
    fields.update(offer_id="0", node_id=str(j["node"]), price=j["net"], amount="1",
                  active="on", deactivate_after_sale="on")
    for lang, desc in (("ru", "Персональный заказ. После оплаты пришлите ссылку обмена Steam в чат."),
                       ("en", "Personal order. Send your Steam trade URL in chat after payment.")):
        fields[f"fields[summary][{lang}]"] = title
        fields[f"fields[desc][{lang}]"] = f"{j['name']} · #{j['number']}\n{desc}"
    offer = LotFields(0, fields)
    offer.price = D(j["net"])
    fp.save_lot(offer)


def find_offer(fp, j):
    found = [int(x.id) for x in fp.get_my_subcategory_lots(j["node"])
             if f"CS2-{j['ref']}" in (x.description or "") and int(x.id) != j["template"]]
    if len(found) > 1:
        raise Problem("Несколько лотов с одним номером. Проверьте вручную.")
    return found[0] if found else None


def valid_payment(order, j, seller):
    return (order.status.name == "PAID" and int(order.buyer_id) == j["buyer"]
            and int(order.seller_id) == seller and (order.amount if order.amount is not None else 1) == 1
            and order.currency == Currency.RUB and D(str(order.sum)) >= D(j["net"])
            and f"CS2-{j['ref']}" in (order.short_description or "")
            and order.subcategory and order.subcategory.id == j["node"])


def sale_check(fp, j):
    cursor = None
    for _ in range(10):
        skipped = []
        cursor, rows, *_ = fp.get_sales(start_from=cursor, locale="ru", dashboard_skipped=skipped)
        if skipped:
            raise Problem("Не все строки продаж удалось сверить.")
        for row in rows:
            if f"CS2-{j['ref']}" in (row.description or ""):
                return row.id
        if not cursor or (rows and rows[-1].date.timestamp() < j["created"] - 86400):
            return None
    raise Problem("Не удалось полностью проверить продажи.")


def status_of(result, ref):
    data = result.get("data", result)
    if isinstance(data, dict):
        data = data.get("purchases", [data])
    if isinstance(data, dict):
        data = list(data.values())
    for row in data or ():
        if not isinstance(row, dict) or str(row.get("custom_id", ref)) != ref:
            continue
        children = row.get("skins") or row.get("items")
        if isinstance(children, list) and len(children) == 1 and isinstance(children[0], dict):
            row = {**row, **children[0]}
        status = str(row.get("status", "")).lower()
        if status in {"success", "accepted", "received", "delivered", "completed"}:
            return "done"
        if status in {"canceled", "cancelled", "failed", "error", "refunded", "wait_withdraw", "expired"}:
            return "review"
        if status or row.get("purchase_id") or row.get("id"):
            return "trade"
    return "buying"

ACTIVE = ("creating", "listed", "paid", "buying", "trade")
LABELS = dict(creating="Сверка", listed="К оплате", paid="Оплачен", buying="Проверка",
              trade="Обмен", done="Выдан", review="Вручную", expired="Истёк", refunded="Возврат")


class Shop:
    def __init__(self, c):
        self.c, self.fp = c, c.account
        self.uid, self.seller = int(c.runtime.telegram_id), int(c.account.id)
        self.db = c.plugin_manager.db
        self.box = c.plugin_manager.telethon_service.secrets
        self.bot = c.plugin_manager.bot
        self.slug = ""
        self.cfg = {}
        self.items, self.images, self.quotes, self.links = {}, {}, {}, {}
        self.lock, self.refresh_lock = asyncio.Lock(), asyncio.Lock()
        self.updated = 0
        self.error = ""
        self.tasks = set()
        self.stopped = False
        self.reserved = set()

    def attached(self):
        rt = self.c.plugin_manager.runtimes.get(self.uid)
        return not self.stopped and rt and rt.adapter is self.c

    def enabled(self):
        return self.attached() and self.c.plugin_manager.is_enabled(self.uid, UUID)

    async def init(self):
        await self.db.execute(SCHEMA)
        defaults = dict(key="", markup="10", rate="", cap="50", ttl=30, lots=[], live=False)
        row = await self.db.fetchrow("""
            INSERT INTO lis_shops(owner,seller,slug,config) VALUES($1,$2,$3,$4)
            ON CONFLICT(owner,seller) DO UPDATE SET seller=EXCLUDED.seller RETURNING slug,config""",
            self.uid, self.seller, secrets.token_hex(8), json.dumps(defaults))
        self.slug, self.cfg = row["slug"], {**defaults, **json.loads(row["config"])}

    async def update(self, **changes):
        config = {**self.cfg, **changes}
        await self.db.execute("UPDATE lis_shops SET config=$2 WHERE slug=$1", self.slug, json.dumps(config))
        self.cfg = config
        self.quotes.clear()
        if "key" in changes:
            self.updated = 0
            self.items.clear()

    def key(self):
        return self.box.decrypt(self.cfg["key"])

    def public(self):
        offline = not self.cfg.get("live") or time.time() - self.updated > 600
        items = [] if offline else [dict(number=n, name=x["name"], image=x["image"])
                                    for n, x in self.items.items() if x["item"] not in self.reserved]
        return dict(items=items, offline=offline, updated=int(self.updated), seller=self.seller)

    async def refresh(self):
        async with self.refresh_lock:
            cfg = self.cfg
            if not self.images:
                try:
                    self.images = await asyncio.to_thread(pictures)
                except Exception:
                    self.images = {}
            rows = await asyncio.to_thread(catalog, self.key(), cfg, self.images)
            if cfg is not self.cfg:
                return
            async with self.db.pool.acquire() as con, con.transaction():
                await con.fetchrow("SELECT slug FROM lis_shops WHERE slug=$1 FOR UPDATE", self.slug)
                await con.execute("""
                    INSERT INTO lis_numbers(slug,name,num)
                    SELECT $1, n, COALESCE((SELECT max(num) FROM lis_numbers WHERE slug=$1),0)
                      + row_number() OVER (ORDER BY n)
                    FROM unnest($2::text[]) AS names(n)
                    WHERE NOT EXISTS(SELECT 1 FROM lis_numbers WHERE slug=$1 AND name=n)
                """, self.slug, list(rows))
                numbers = await con.fetch("SELECT num,name FROM lis_numbers WHERE slug=$1 AND name=ANY($2::text[]) ORDER BY num",
                                          self.slug, list(rows))
            if cfg is self.cfg:
                self.items = {r["num"]: rows[r["name"]] for r in numbers}
                self.updated, self.error = time.time(), ""

    async def alert(self, message):
        try:
            await self.bot.send_message(self.uid, "<b>CS2 · LIS-SKINS</b>\n" + html.escape(message),
                                        parse_mode="HTML")
        except Exception:
            log.warning("CS2 notification unavailable")

    async def say(self, chat, text):
        await asyncio.to_thread(self.c.send_message, int(chat) if str(chat).isdigit() else chat, text)

    async def jobs(self):
        rows = await self.db.fetch("SELECT data FROM lis_jobs WHERE slug=$1 AND state=ANY($2::text[])",
                                   self.slug, list(ACTIVE))
        return [json.loads(row["data"]) for row in rows]

    async def change(self, job, state, **values):
        # A stale task cannot issue a second buy, even across a process restart.
        next_job = dict(job, state=state, **values)
        row = await self.db.fetchrow("""
            UPDATE lis_jobs SET state=$3,data=$4,paid_id=$5,updated=now()
            WHERE ref=$1 AND state=$2 AND slug=$6 RETURNING ref""",
            job["ref"], job["state"], state, json.dumps(next_job), next_job.get("order"), self.slug)
        if not row:
            raise Problem("Статус изменился, обновите таблицу.")
        job.update(next_job)

    async def manual(self, j, reason):
        await self.change(j, "review")
        await self.alert(f"Проверить CS2-{j['ref']} · {j.get('order','—')} · {j['name']}\n{reason}")
        await self.say(j["chat"], "Нужна проверка продавца. Он получил уведомление. Повторно платить не нужно.")

    async def check_item(self, j):
        def available():
            return any(x["item"] == j["item"] and D(x["cost"]) <= D(j["cost"])
                       for x in inventory(self.key(), self.cfg["cap"], j["name"]))
        return await asyncio.to_thread(available)

    async def offer(self, j):
        lot = await asyncio.to_thread(find_offer, self.fp, j)
        if not lot:
            if time.time() > j["created"] + 180:
                await self.manual(j, "Не нашёл лот после сохранения. Проверьте раздел перед повтором.")
            return
        await self.change(j, "listed", lot=lot, expires=int(time.time()) + j["ttl"] * 60)
        left = int((j["expires"] - time.time() + 59) // 60)
        if left > 0:
            await self.say(j["chat"], f"Ваш лот #{j['number']} · до {left} мин. на оплату\n"
                           f"https://funpay.com/lots/offer?id={lot}\nНаличие у поставщика может измениться.")

    async def reserve(self, j):
        if not await self.check_item(j):
            self.items.pop(j["number"], None)
            return await self.say(j["chat"], "Предложение изменилось. Выберите скин заново.")
        now = int(time.time())
        j.update(ref=secrets.token_hex(6).upper(), state="creating", created=now, ttl=self.cfg["ttl"],
                 expires=now + 60 * self.cfg["ttl"])
        created = await self.db.fetchrow("""
            INSERT INTO lis_jobs(ref,slug,buyer,item,state,data) VALUES($1,$2,$3,$4,'creating',$5)
            ON CONFLICT DO NOTHING RETURNING ref""", j["ref"], self.slug, j["buyer"], j["item"], json.dumps(j))
        if not created:
            return await self.say(j["chat"], "Скин или покупатель уже участвует в другом заказе.")
        self.reserved.add(j["item"])
        try:
            await asyncio.to_thread(publish, self.fp, j)
        except Exception as exc:
            await self.alert(f"CS2-{j['ref']} · {type(exc).__name__}. Проверяю публикацию без повторной отправки.")
        await self.offer(j)

    async def paid(self, j, order_id):
        if j["state"] not in ("creating", "listed", "expired"):
            if j.get("order") != order_id:
                await self.alert(f"Проверьте дополнительную оплату {order_id} для CS2-{j['ref']}")
            return
        order = await asyncio.to_thread(self.fp.get_order, order_id)
        if order.status.name == "REFUNDED":
            return await self.change(j, "refunded", order=order_id)
        if j["state"] == "expired" or not valid_payment(order, j, self.seller):
            await self.change(j, "review", order=order_id)
            return await self.alert(f"Оплата {order_id} не совпала с заявкой CS2-{j['ref']}. Проверьте вручную.")
        await self.change(j, "paid", order=order_id, paid_at=int(time.time()))
        await self.say(j["chat"], f"Заказ {order_id} оплачен. Пришлите вашу ссылку обмена Steam одним сообщением.\n"
                       "Найти её можно здесь https://steamcommunity.com/my/tradeoffers/privacy#trade_offer_access_url\n"
                       "Пароль и коды Steam не нужны.")

    async def order_event(self, ref, oid, status):
        async with self.lock:
            row = await self.db.fetchrow("SELECT data FROM lis_jobs WHERE slug=$1 AND ref=$2", self.slug, ref)
            if row:
                j = json.loads(row["data"])
                if status == "PAID":
                    await self.paid(j, oid)
                elif status in ("REFUNDED", "PARTIALLY_REFUNDED") and j.get("order") == oid and j["state"] in ACTIVE:
                    if j["state"] in ("buying", "trade"):
                        await self.alert(f"Возврат {oid} после запроса обмена. Проверьте LIS-SKINS.")
                    await self.change(j, "refunded")

    async def deliver(self, j, address):
        if not await self.check_item(j):
            return await self.manual(j, "Скин пропал или подорожал. Нужна проверка или возврат на FunPay.")
        order = await asyncio.to_thread(self.fp.get_order, j["order"])
        if not self.enabled() or not valid_payment(order, j, self.seller):
            return await self.manual(j, "Статус или сумма заказа изменились.")
        await self.change(j, "buying", submitted=int(time.time()))
        self.items.pop(j["number"], None)
        try:
            result = await asyncio.to_thread(api, self.key(), "market/buy", ids=[j["item"]],
                                             max_price=float(j["cost"]), custom_id=j["ref"], **address)
        except Exception:
            await self.alert(f"{j['order']} · нет подтверждения закупки. Проверяю custom_id {j['ref']}.")
            return await self.say(j["chat"], "Проверяю статус обмена. Повторная оплата не нужна.")
        await self.progress(j, status_of(result, j["ref"]))

    async def progress(self, j, state):
        timeout = 900 if state == "buying" else 86400
        if state == "review" or (state != "done" and time.time() - j["submitted"] > timeout):
            return await self.manual(j, "Проверьте статус выдачи в LIS-SKINS по custom_id. Не повторяйте закупку.")
        if state == "buying" or j["state"] == state:
            return
        await self.change(j, state)
        await self.say(j["chat"], "Обмен завершён. Проверьте инвентарь Steam." if state == "done" else
                       "Запрос передан в LIS-SKINS. Проверьте входящие обмены Steam. Не отдавайте свои вещи.")
        if state == "done":
            await self.alert(f"Выдан #{j['number']} · {j['name']} · заказ {j['order']}")

    async def tick(self, j):
        if j["state"] == "creating":
            return await self.offer(j)
        if j["state"] == "listed" and time.time() >= j["expires"]:
            oid = await asyncio.to_thread(sale_check, self.fp, j)
            if oid:
                return await self.paid(j, oid)
            fields = await asyncio.to_thread(self.fp.get_lot_fields, j["lot"])
            if (not fields.active or fields.amount != 1 or j["lot"] == j["template"]
                    or f"CS2-{j['ref']}" not in fields.title_ru):
                return await self.manual(j, "Состояние лота изменилось. Автоудаление отменено.")
            await asyncio.to_thread(self.fp.delete_lot, j["lot"])
            await self.change(j, "expired")
            await self.say(j["chat"], "Время оплаты истекло. Лот удалён. Можно выбрать скин заново.")
        elif j["state"] == "paid" and time.time() - j["paid_at"] > 86400:
            await self.manual(j, "Сутки без подтверждения адреса обмена. Проверьте заказ.")
        elif j["state"] in ("buying", "trade"):
            state = "buying"
            try:
                result = await asyncio.to_thread(api, self.key(), "market/info", **{"custom_ids[]": [j["ref"]]})
                state = status_of(result, j["ref"])
            except Exception:
                if time.time() - j["submitted"] < 900:
                    return
            await self.progress(j, state)

    async def monitor(self):
        errors = set()
        while self.attached():
            if self.enabled():
                self.links = {k: v for k, v in self.links.items() if time.time() - v[0] < 600}
                try:
                    jobs = await self.jobs()
                    self.reserved = {j["item"] for j in jobs}
                    for j in jobs:
                        try:
                            async with self.lock:
                                row = await self.db.fetchrow("SELECT state FROM lis_jobs WHERE ref=$1", j["ref"])
                                if row["state"] == j["state"]:
                                    await self.tick(j)
                        except Exception as exc:
                            if j["ref"] not in errors:
                                errors.add(j["ref"])
                                await self.alert(f"Проверить CS2-{j['ref']} · {type(exc).__name__}")
                except Exception:
                    log.warning("CS2 queue temporarily unavailable")
            await asyncio.sleep(25)

    async def feed(self):
        while self.attached():
            if self.enabled() and self.cfg.get("live") and time.time() - self.updated > 150:
                try:
                    await self.refresh()
                except Exception as exc:
                    self.error = str(exc) if isinstance(exc, Problem) else type(exc).__name__
            await asyncio.sleep(45)

    async def message(self, buyer, chat, text):
        async with self.lock:
            if not self.enabled():
                return
            current = next((j for j in await self.jobs() if j["buyer"] == buyer), None)
            if current:
                if str(chat) != current["chat"]:
                    return
                if current["state"] == "paid":
                    ref = current["ref"]
                    if text.startswith("https://steamcommunity.com/"):
                        try:
                            addr = trade(text)
                        except ValueError:
                            return await self.say(chat, "Проверьте ссылку обмена Steam. Нужны partner и token.")
                        self.links[ref] = (time.time(), addr)
                        steam = 76561197960265728 + int(addr["partner"])
                        return await self.say(chat, f"Проверьте получателя https://steamcommunity.com/profiles/{steam}\n"
                                              f"Для отправки напишите ОБМЕН {current['number']}. "
                                              "Чтобы изменить получателя, пришлите другую ссылку.")
                    if text.upper() == f"ОБМЕН {current['number']}":
                        stamp, addr = self.links.pop(ref, (0, None))
                        if time.time() - stamp < 600:
                            return await self.deliver(current, addr)
                    return await self.say(chat, "Пришлите ссылку обмена Steam заново.")
                if current["state"] == "listed" and time.time() < current["expires"]:
                    return await self.say(chat, f"У вас есть лот https://funpay.com/lots/offer?id={current['lot']}")
                return await self.say(chat, "Заказ уже в обработке.")
            if not self.cfg["live"] or not text.upper().startswith(("#", "КУПИТЬ ")):
                return
            now = time.time()
            self.quotes = {k: v for k, v in self.quotes.items() if now - v["stamp"] < 300}
            if text.upper().startswith("КУПИТЬ "):
                j = self.quotes.pop(buyer, None)
                if not j or j["chat"] != str(chat) or text.upper() != f"КУПИТЬ {j['number']}":
                    return await self.say(chat, "Сначала запросите актуальную цену по номеру, например #6.")
                if len(await self.jobs()) >= 30:
                    return await self.say(chat, "Все места заняты. Попробуйте позже.")
                return await self.reserve(j)
            if not text.startswith("#"):
                return
            n = int(text[1:])
            if time.time() - self.updated > 600 or n not in self.items or self.items[n]["item"] in self.reserved:
                return await self.say(chat, f"Этот номер недоступен. Каталог {ROOT}{self.slug}")
            if now - self.quotes.get(buyer, {}).get("stamp", 0) < 3:
                return
            row = self.items[n]
            pricing = await asyncio.to_thread(quote, self.fp, self.cfg["node"], row["cost"], self.cfg)
            self.quotes[buyer] = dict(row, **pricing, number=n, buyer=buyer, chat=str(chat),
                                      stamp=now, template=self.cfg["lots"][0])
            await self.say(chat, f"#{n} · {row['name']}\nОт {pricing['total']} ₽ с комиссией FunPay. "
                           "Итог зависит от способа оплаты.\n"
                           f"Для создания лота напишите КУПИТЬ {n} в течение 5 минут. "
                           f"На оплату будет {self.cfg['ttl']} мин. Для получения нужна ссылка обмена Steam.")

    async def panel(self, msg=None, notice="", history=False):
        cfg = self.cfg
        url = ROOT + self.slug
        state = "Открыта" if cfg["live"] else "Пауза"
        lines = [f"<b>CS2   /   LIS-SKINS</b>     ·     {state}",
                 f"Витрина · {len(self.items)} позиций", ""]
        rows = []
        if history:
            recent = await self.db.fetch("SELECT data FROM lis_jobs WHERE slug=$1 ORDER BY updated DESC LIMIT 12", self.slug)
            table = ["Скин     Цена ₽     Статус"]
            for row in recent:
                j = json.loads(row["data"])
                table.append(f"#{j['number']:<7} {j['total']:>9}  {LABELS[j['state']]}")
                if j.get("order"):
                    rows.append([InlineKeyboardButton(text=f"{j['order']} · {j['name'][:29]}",
                                 url=f"https://funpay.com/orders/{j['order']}/")])
            lines.append("<pre>" + "\n".join(table) + "</pre>" if recent else "Пока нет заказов.")
            rows.append([button("Назад", "home")])
        else:
            lines += ["<pre>Параметр         Значение",
                      f"Ключ API         {'подключён' if cfg['key'] else '—'}",
                      f"Курс USD         {cfg['rate'] or '—'} ₽",
                      f"Наценка          {cfg['markup']} %",
                      f"Лимит за скин    {cfg['cap']} $",
                      f"Оплата           {cfg['ttl']} мин</pre>",
                      "Лоты · " + (", ".join(map(str, cfg["lots"])) or "не выбраны"),
                      "Первый лот задаёт раздел и параметры для персональных заказов.",
                      f"<code>{url}</code>"]
            if self.error:
                lines.append(html.escape(self.error))
            rows = [[button("Ключ LIS-SKINS", "key"), button("Лоты CS2", "lots")],
                    [button("Курс $", "rate"), button("Наценка", "markup"), button("Лимит", "cap")],
                    [button("Таймер", "ttl"), button("Проверить API", "check")],
                    [InlineKeyboardButton(text="Витрина", url=url),
                     InlineKeyboardButton(text="Копировать URL", copy_text=CopyTextButton(text=url))],
                    [button("Добавить URL в описания", "preview")],
                    [button("Заказы", "jobs"), button("Обновить", "refresh")],
                    [button("Приостановить" if cfg["live"] else "Открыть витрину", "switch",
                            "danger" if cfg["live"] else "success")]]
        if notice:
            lines += ["", html.escape(notice)]
        await self.screen(msg, "\n".join(lines), rows)

    async def screen(self, msg, text, rows):
        target = _panel_bot.get() or self.bot
        extra = dict(reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")
        if msg:
            try:
                return await target.edit_message_text(text, chat_id=self.uid, message_id=msg, **extra)
            except Exception as exc:
                if "not modified" in str(exc):
                    return
        await target.send_message(self.uid, text, **extra)

    async def action(self, action, msg):
        global _pending_input
        _pending_input = None
        cfg = self.cfg
        if action in QUESTIONS:
            _pending_input = (action, time.time())
            return await self.screen(msg, QUESTIONS[action], [[button("Отмена", "home")]])
        if action == "preview":
            if not cfg["lots"]:
                raise Problem("Сначала выберите лоты.")
            return await self.screen(msg, "Добавить ссылку и инструкцию на русском и английском в лоты "
                                     + ", ".join(map(str, cfg["lots"])) + "?\n\n" + ROOT + self.slug,
                                     [[button("Добавить", "attach", "primary"), button("Отмена", "home")]])
        notice = ""
        if action == "attach":
            async with self.lock:
                for lot in self.cfg["lots"]:
                    await asyncio.to_thread(attach, self.fp, lot, ROOT + self.slug)
                notice = "Описания обновлены."
        elif action in ("check", "refresh", "switch"):
            if action == "switch" and cfg["live"]:
                await self.update(live=False)
                notice = "Новые заявки приостановлены. Открытые заказы обслуживаются."
            else:
                if not cfg["key"]:
                    raise Problem("Сначала добавьте API-ключ.")
                balance = await asyncio.to_thread(api, self.key(), "user/balance")
                data = balance.get("data", balance)
                amount = data.get("balance") if isinstance(data, dict) else data
                notice = "Подключено" + (f" · {amount} USD" if re.fullmatch(r"\d+(\.\d+)?", str(amount)) else "")
                if action != "check":
                    if not cfg["lots"] or not cfg["rate"]:
                        raise Problem("Укажите курс и ID лотов.")
                    await self.refresh()
                    if cfg is not self.cfg:
                        raise Problem("Настройки изменились, повторите проверку.")
                    first = next(iter(self.items.values()))
                    example = await asyncio.to_thread(quote, self.fp, cfg["node"], first["cost"], cfg)
                    notice += f"\n{first['name']} · {first['cost']} $ → от {example['total']} ₽"
                    if action == "switch" and self.cfg is cfg:
                        await self.update(live=True)
        await self.panel(msg, notice, action == "jobs")

    async def save(self, field, value, msg):
        if field == "key":
            try:
                await (_panel_bot.get() or self.bot).delete_message(self.uid, msg)
            except Exception:
                await self.alert("Удалите сообщение с ключом вручную.")
        async with self.lock:
            if field == "key":
                if await self.jobs():
                    raise Problem("Дождитесь завершения активных заказов перед сменой ключа.")
                if not 10 <= len(value) <= 1024 or any(c.isspace() for c in value):
                    raise Problem("Проверьте API-ключ.")
                await asyncio.to_thread(api, value, "user/balance")
                await self.update(key=self.box.encrypt(value), live=False)
            elif field == "lots":
                if not re.fullmatch(r"[1-9]\d{0,14}(?:[, \n]+[1-9]\d{0,14}){0,9}", value):
                    raise Problem("Введите от 1 до 10 ID через пробел.")
                lots = list(dict.fromkeys(map(int, re.split("[, \n]+", value))))
                forms = [await asyncio.to_thread(template, self.fp, lot) for lot in lots]
                await self.update(lots=lots, node=int(forms[0].fields["node_id"]), live=False)
            else:
                if not re.fullmatch(r"\d{1,5}(?:[.,]\d{1,4})?", value):
                    raise Problem("Введите число.")
                num = D(value.replace(",", "."))
                low, high = {"rate": (1, 10000), "markup": (0, 1000), "ttl": (1, 1440), "cap": (D("0.01"), 10000)}[field]
                if not low <= num <= high or (field == "ttl" and num != int(num)):
                    raise Problem(f"Допустимый диапазон {low}–{high}. Время укажите целым числом.")
                await self.update(**{field: int(num) if field == "ttl" else str(num)})
                if field == "cap":
                    self.updated = 0
        await self.panel(notice="Сохранено.")

    def start(self, coro, chat=None):
        async def run():
            try:
                await coro
            except Exception as exc:
                reason = str(exc) if isinstance(exc, Problem) else type(exc).__name__
                if chat is None:
                    await self.panel(notice=reason)
                else:
                    await self.alert(f"Проверить обработку заявки · {reason}")
                    if chat:
                        await self.say(chat, "Не удалось выполнить запрос. Продавец уведомлён.")
        task = asyncio.create_task(run())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)


QUESTIONS = {
    "key": "Пришлите API-ключ из своего профиля LIS-SKINS в этот личный чат. Бот попробует удалить сообщение. Пароль Steam не нужен.",
    "lots": "Введите ID своих лотов CS2 через пробел. Первый — шаблон с универсальными параметрами раздела без автовыдачи. Описания изменятся только по кнопке добавления URL.",
    "rate": "Сколько рублей закладывать за 1 USD закупки с учётом пополнения? Курс обновляется вручную.",
    "cap": "Максимальная закупка за один скин в USD.",
    "markup": "Введите наценку в процентах, например 10.",
    "ttl": "Срок оплаты нового лота в минутах, от 1 до 1440.",
}


def attach(fp, lot, url):
    form = template(fp, lot)
    changed = False
    for lang, line in (("ru", "Каталог CS2 · отправьте номер скина в чат, например #6"),
                       ("en", "CS2 catalog · send the skin number in chat, e.g. #6")):
        field = "description_" + lang
        desc = getattr(form, field)
        if url not in desc:
            setattr(form, field, (desc + "\n\n" + line + "\n" + url).strip())
            changed = True
    if changed:
        fp.save_lot(form)


def button(text, action, style=None):
    return InlineKeyboardButton(text=text, callback_data="lis:" + action, style=style)


def run_menu(coro):
    bridge = _shop.c.telegram
    target = bridge.bot._bot
    async def render():
        _panel_bot.set(target)
        try:
            await coro
        except Exception as exc:
            await _shop.panel(notice=str(exc) if isinstance(exc, Problem) else type(exc).__name__)
    asyncio.run_coroutine_threadsafe(render(), bridge.loop).result(300)


def callback(call):
    if call.from_user.id == call.message.chat.id == _shop.uid:
        try:
            _shop.c.telegram.bot.answer_callback_query(call.id)
        except Exception:
            pass
        run_menu(_shop.action(call.data[4:], call.message.message_id))


def _on_setting_message(message):
    global _pending_input
    if not _pending_input or message.chat.id != _shop.uid or message.from_user.id != _shop.uid:
        return
    field, stamp = _pending_input
    _pending_input = None
    if time.time() - stamp < 600:
        run_menu(_shop.save(field, (message.text or "").strip(), message.message_id))


def pre_init(c):
    global _shop
    _shop = Shop(c)
    asyncio.run_coroutine_threadsafe(_shop.init(), c.telegram.loop).result(15)
    c.telegram.bot.register_callback_query_handler(callback, func=lambda q: q.data == f"47:{UUID}:0" or (q.data or "").startswith("lis:"))
    c.telegram.bot.register_message_handler(_on_setting_message, content_types=["text"], func=lambda m: bool(_pending_input))


def post_start(c):
    for worker in (_shop.monitor, _shop.feed):
        c.telegram.loop.call_soon_threadsafe(_shop.start, worker(), False)


def pre_stop(c, *args):
    if _shop:
        _shop.stopped = True
        for task in list(_shop.tasks):
            c.telegram.loop.call_soon_threadsafe(task.cancel)


def message(c, event):
    m = event.message
    text = (m.text or "").strip()
    if (not m.author_id or m.author_id == c.account.id or getattr(m, "by_bot", False)
            or getattr(m, "by_vertex", False) or (m.interlocutor_id and m.author_id != m.interlocutor_id)):
        return
    if re.fullmatch(r"#[0-9]{1,9}|(?:КУПИТЬ|ОБМЕН) [0-9]{1,9}|https://steamcommunity\.com/tradeoffer/new\S*", text, re.I):
        c.telegram.loop.call_soon_threadsafe(_shop.start, _shop.message(int(m.author_id), m.chat_id, text), m.chat_id)


def order(c, event):
    o = event.order
    ref = MARK.search(o.description or "")
    if ref:
        c.telegram.loop.call_soon_threadsafe(_shop.start, _shop.order_event(ref[1].upper(), str(o.id), o.status.name), False)


BIND_TO_PRE_INIT = [pre_init]
BIND_TO_POST_START = [post_start]
BIND_TO_PRE_STOP = [pre_stop]
BIND_TO_NEW_MESSAGE = [message]
BIND_TO_INIT_ORDER = BIND_TO_NEW_ORDER = BIND_TO_ORDER_STATUS_CHANGED = [order]
BIND_TO_DELETE = pre_stop
