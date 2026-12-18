"""Read-only public FunPay showcase. Never use a seller session or send forms."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections import OrderedDict
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
from urllib.request import getproxies, proxy_bypass

import aiohttp
from bs4 import BeautifulSoup


ORIGIN = "https://funpay.com"
NODE = r"[1-9][0-9]{0,8}"
SECTION = re.compile(rf"(lot|chip)-({NODE})\Z")
LIST_PATH = re.compile(rf"/(lots|chips)/({NODE})/?\Z")
LOT = re.compile(r"[1-9][0-9]{0,17}\Z")
CHIP = re.compile(rf"{NODE}-{NODE}-{NODE}-[0-9]{{1,9}}-[0-9]{{1,9}}\Z")
FACET_KEY = re.compile(r"[a-z0-9_-]{1,48}\Z")
CURRENCIES = {"₽": "RUB", "руб.": "RUB", "rub": "RUB", "$": "USD", "usd": "USD", "€": "EUR", "eur": "EUR", "₴": "UAH", "uah": "UAH"}
PAGE = 30
MAX_HTML = 20 * 1024**2


class Invalid(ValueError):
    pass


class Unavailable(RuntimeError):
    pass


class Gone(LookupError):
    pass


class Changed(LookupError):
    pass


def _text(node, size=300):
    return node.get_text(" ", strip=True)[:size] if node else ""


def _val(raw):
    return " ".join(str(raw or "").casefold().split())


def _query(raw):
    # Native FunPay description search ignores punctuation and spacing.
    return re.sub("[^0-9a-zа-яё]+", "", _val(raw))


def _url(raw):
    try:
        split = urlsplit(raw or "")
    except ValueError:
        return None
    if split.netloc and (split.netloc != "funpay.com" or split.scheme != "https"):
        return None
    if split.scheme not in ("", "https") or split.fragment:
        return None
    return split


def section_key(raw):
    u = _url(raw)
    if u and not u.query and (m := LIST_PATH.fullmatch(u.path)):
        return ("lot-" if m[1] == "lots" else "chip-") + m[2]
    return None


def _offer_id_valid(kind, ident, node):
    return bool(LOT.fullmatch(ident) if kind == "lot" else
                CHIP.fullmatch(ident) and ident.split("-")[2] == node)


def _offer_id(raw, kind, node):
    u = _url(raw)
    if not u or u.path.rstrip("/") != ("/lots/offer" if kind == "lot" else "/chips/offer"):
        return None
    try:
        params = parse_qs(u.query, max_num_fields=4)
    except ValueError:
        return None
    options = params.get("id", ())
    return options[0] if len(options) == 1 and _offer_id_valid(kind, options[0], node) else None


def parse_games(html):
    result = []
    seen = set()
    soup = BeautifulSoup(html, "lxml")
    for game in soup.select(".promo-game-item"):
        title = game.select_one(".game-title[data-id]")
        if not title or not re.fullmatch(NODE, ident := title.get("data-id", "")) or ident in seen:
            continue
        sections = {}
        for a in game.select("ul[data-id] a[href]"):
            if (key := section_key(a["href"])) and (label := _text(a, 100)):
                sections.setdefault(key, {"id": key, "name": label})
        if sections and (name := _text(title, 130)):
            seen.add(ident)
            result.append({"id": ident, "name": name, "sections": list(sections.values())})
    if not result:
        raise Unavailable("Не удалось прочитать список игр FunPay.")
    return result


def _field_filters(soup):
    block = soup.select_one(".showcase-filters")
    if not block:
        return [], set()
    form = block.select_one(".lot-fields")
    fields = []
    configs = {}
    if form:
        try:
            attrs = json.loads(form.get("data-fields") or "[]")
            configs = {str(item["id"]): item for item in attrs if isinstance(item, dict) and "id" in item}
        except (ValueError, TypeError, RecursionError):
            pass
    claimed = set()
    for control in block.select("select.showcase-filter-input, .lot-field .lot-field-input"):
        key = control.get("name", "")
        if not FACET_KEY.fullmatch(key) or key in claimed or key in {"online", "auto", "desc"}:
            continue
        field = control.find_parent(class_="lot-field")
        is_range = "range-value" in control.get("class", ()) and field is not None
        # Native categorical controls are selects or buttons backed by an
        # input. An unknown custom widget should not be rendered as fake data.
        options = control.select("option") if control.name == "select" else (
            field.select(".lot-field-radio-box button[value]") if field else []
        )
        opts = []
        default = ""
        seen = set()
        for option in options:
            if option.has_attr("disabled"):
                continue
            value, label = _val(option.get("value")), _text(option, 100)
            if not value:
                default = label
                continue
            if not label or value in seen or len(value) > 160:
                continue
            divert = section_key(option.get("data-url"))
            opts.append({"value": value, "name": label, **({"section": divert} if divert else {})})
            seen.add(value)
        if not opts and not is_range:
            continue
        label = field.select_one("label") if field else control.find_parent("label")
        name = (_text(label, 90) if label else "") or (
            default if default.casefold() not in ("все", "all") else ""
        ) or {"f-type": "Тип", "f-type2":"Режим", "server": "Сервер", "side": "Сторона", "f-method":"Способ получения"}.get(key, "Параметр предложения")
        conditions = []
        config = configs.get(str(field.get("data-id"))) if field else None
        for rule in config.get("conditions", []) if config and isinstance(config.get("conditions"), list) else []:
            if isinstance(rule, dict) and FACET_KEY.fullmatch(str(rule.get("id"))) and isinstance(rule.get("list"), list):
                conditions.append({"key": "f-" + str(rule["id"]), "values": [_val(x) for x in rule["list"] if isinstance(x, (str, int))]})
        fields.append({"key": key, "name": name, "options": opts, "conditions": conditions,
                       "kind": "range" if is_range else "select"})
        claimed.add(key)
    return fields, {k for k in ("online", "auto", "desc") if block.select_one(f".showcase-filter-input[name={k}]")}


def _decimal(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}(?:[.,][0-9]{1,12})?", value):
        return None
    return Decimal(value.replace(",", "."))


def _range(low, high):
    floor = _decimal(low) if low not in (None, "") else None
    ceiling = _decimal(high) if high not in (None, "") else None
    if ((low not in (None, "") and floor is None) or (high not in (None, "") and ceiling is None)
            or (floor is not None and ceiling is not None and floor > ceiling)):
        raise Invalid("Укажите корректные границы диапазона.")
    return floor, ceiling


def _price(row):
    price = row.select_one(".tc-price")
    unit = price.select_one(".unit") if price else None
    if not unit:
        return None, None
    currency = CURRENCIES.get(_text(unit, 15).casefold())
    # data-s is raw sort precision for ordinary lots but frequently 0 for
    # currency offers. The range based on the displayed price is predictable.
    parent = unit.parent
    value = _text(parent, 90).removesuffix(_text(unit, 15)).strip()
    number = _decimal("".join(value.split()))
    return (format(number, "f"), currency) if number is not None and currency else (None, None)


def parse_section(html, key):
    kind, node = SECTION.fullmatch(key).groups()
    soup = BeautifulSoup(html, "lxml")
    title = _text(soup.select_one("h1"), 180)
    table = soup.select_one(".showcase-table")
    if not title or (not table and not soup.select_one(".showcase-empty:not(.hidden)")) or (
            table and table.get("data-section-type") not in (kind, None, "")):
        raise Unavailable("Не удалось прочитать витрину FunPay.")
    fields, flags = _field_filters(soup)
    rows = {}
    source_rows = table.select(":scope > a.tc-item[href]") if table else []
    for a in source_rows:
        ident = _offer_id(a["href"], kind, node)
        if not ident:
            continue
        raw = _text(a.select_one(".tc-desc-text"), 350)
        seller = _text(a.select_one(".media-user-name"), 100)
        server = _text(a.select_one(".tc-server, .tc-server-inside"), 100)
        side = _text(a.select_one(".tc-side, .tc-side-inside"), 80)
        row_title = raw or server or side or seller
        if not row_title:
            continue
        price, currency = _price(a)
        stock = "".join(_text(a.select_one(".tc-amount"), 40).split())
        reviews = "".join(_text(a.select_one(".rating-mini-count"), 30).split())
        row = {
            "id": ident, "title": row_title, "seller": seller, "server": server, "side": side,
            "price": price, "currency": currency, "amount": int(stock) if re.fullmatch(r"[0-9]{1,14}", stock) else None,
            "reviews": int(reviews) if re.fullmatch(r"[0-9]{1,10}", reviews) else None,
            "online": a.get("data-online") == "1", "auto": a.get("data-auto") == "1",
            "values": {f["key"]: _val(a.get("data-" + f["key"])) for f in fields},
            "index": _query(raw),
        }
        # A promoted row may be repeated in the regular list. Preserve the
        # site's ordering, but prefer the regular row's full attributes.
        if ident not in rows or "offer-promo" not in a.get("class", []):
            rows[ident] = row
    if source_rows and not rows:
        raise Unavailable("Объявления FunPay не удалось прочитать.")
    revision = hashlib.sha256(json.dumps(list(rows.values()), ensure_ascii=True).encode()).hexdigest()[:20]
    return {"title": title, "fields": fields, "flags": sorted(flags), "rows": list(rows.values()),
            "revision": revision, "at": datetime.now(timezone.utc).isoformat()}


def _public_image(raw):
    try:
        u = urlsplit(raw or "")
    except ValueError:
        return None
    if (u.scheme == "https" and u.netloc == "sfunpay.com" and not u.query and not u.fragment
            and re.fullmatch(r"/s/(?:[a-zA-Z0-9_-]+/){1,6}[a-zA-Z0-9_-]+\.(?:png|jpe?g|webp|gif)", u.path, re.I)):
        return u.geturl()
    return None


def parse_detail(html, section, row):
    soup = BeautifulSoup(html, "lxml")
    back = soup.select_one("a.js-back-link[href]")
    if not back:
        head = _text(soup.select_one("h1"), 180).casefold()
        if any(phrase in head for phrase in ("не найден", "недоступ", "not found", "unavailable")):
            raise Gone("Объявление больше недоступно.")
        raise Unavailable("Не удалось прочитать объявление FunPay.")
    if section_key(back["href"]) != section:
        raise Gone("Объявление перемещено или больше недоступно в этой категории.")
    title, description, attributes, images = row["title"], "", [], []
    omitted = ("с вашего баланса", "скидка", "останется оплатить", "рейтинг", "your balance", "discount", "amount due", "seller rating")
    for part in soup.select(".param-item"):
        label = _text(part.find("h5"), 100)
        body = part.find("div", recursive=False)
        if not label or not body:
            continue
        name = label.casefold()
        if name in ("краткое описание", "short description", "короткий опис"):
            title = _text(body, 350) or title
        elif name in ("подробное описание", "detailed description", "докладний опис"):
            for br in body.find_all("br"):
                sibling = br.next_sibling
                br.replace_with("" if isinstance(sibling, str) and sibling.startswith(("\r", "\n")) else "\n")
            description = body.get_text().strip()[:12_000]
        elif name in ("картинки", "изображения", "images", "зображення"):
            images.extend(u for a in body.select("a.attachments-thumb[href]") if (u := _public_image(a["href"])))
        elif not name.startswith(omitted) and len(attributes) < 16 and (value := _text(body, 350)):
            attributes.append({"name": label, "value": value})
    return {"title": title, "description": description, "attributes": attributes, "images": list(dict.fromkeys(images))[:12]}


def _pick(document, request):
    raw = request.get("filters", {})
    if not isinstance(raw, dict) or len(raw) > 30:
        raise Invalid("Проверьте выбранные фильтры.")
    facets = {f["key"]: f for f in document["fields"]}
    selected = {}
    ranges = {}
    for key, value in raw.items():
        if key not in facets:
            raise Invalid("Фильтры FunPay изменились. Откройте категорию заново.")
        if facets[key]["kind"] == "range":
            if not isinstance(value, dict) or set(value) - {"min", "max"}:
                raise Invalid("Проверьте границы фильтра.")
            low, high = _range(value.get("min"), value.get("max"))
            if low is not None or high is not None:
                ranges[key] = (low, high)
            continue
        if not isinstance(value, str) or len(value) > 160:
            raise Invalid("Проверьте выбранное значение фильтра.")
        if value and not any(opt["value"] == value and "section" not in opt for opt in facets[key]["options"]):
            raise Invalid("Этот вариант фильтра больше недоступен.")
        if value:
            selected[key] = value
    for key in {*selected, *ranges}:
        if not all(selected.get(c["key"], "") in c["values"] for c in facets[key]["conditions"]):
            raise Invalid("Сначала выберите родительский параметр фильтра.")
    term = request.get("q", "")
    sort = request.get("sort", "native")
    flags = [k for k in ("auto", "online") if request.get(k) is True and k in document["flags"]]
    offset = request.get("offset", 0)
    if (not isinstance(term, str) or len(term) > 120 or sort not in ("native", "price_up", "price_down", "stock")
            or type(offset) is not int or not 0 <= offset <= 30000 or offset % PAGE):
        raise Invalid("Проверьте параметры поиска.")
    if offset and request.get("revision") != document["revision"]:
        raise Changed("Витрина обновилась. Начните список с первой страницы.")
    term = _query(term) if "desc" in document["flags"] else ""
    floor, ceiling = _range(request.get("min"), request.get("max"))
    currencies = sorted({row["currency"] for row in document["rows"] if row["currency"]})
    unit = request.get("currency")
    if unit and unit not in currencies:
        raise Invalid("Неверная валюта фильтра.")
    if len(currencies) > 1 and not unit and (
        floor is not None or ceiling is not None or sort.startswith("price_")
    ):
        raise Invalid("Выберите валюту, чтобы сравнить цены.")
    filtered = []
    for row in document["rows"]:
        if (term and term not in row["index"]) or any(not row[k] for k in flags):
            continue
        if any(row["values"].get(k) not in (v, "*") for k, v in selected.items()) or (unit and row["currency"] != unit):
            continue
        if any((lo is not None and (_decimal(row["values"].get(k)) or 0) < lo)
               or (hi is not None and (_decimal(row["values"].get(k)) or 0) > hi)
               for k, (lo, hi) in ranges.items()):
            continue
        value = _decimal(row["price"])
        if (floor is not None and (value is None or value < floor)) or (
            ceiling is not None and (value is None or value > ceiling)
        ):
            continue
        filtered.append((row, value))
    if sort.startswith("price_"):
        filtered.sort(key=lambda t: (t[1] is None, (t[1] or 0) * (-1 if sort == "price_down" else 1)))
    elif sort == "stock":
        filtered.sort(key=lambda t: (t[0]["amount"] is None, -(t[0]["amount"] or 0)))
    public = [{k: v for k, v in row.items() if k not in ("values", "index")} for row, _ in filtered[offset:offset+PAGE]]
    return {**{k: v for k, v in document.items() if k != "rows"}, "listings": public, "currencies": currencies,
            "total": len(filtered), "next": offset + PAGE if offset + PAGE < len(filtered) else None}


async def fetch_page(route):
    # route is generated solely from validated numeric identifiers. Do not
    # accept arbitrary input URLs, follow redirects, or persist anonymous cookies.
    # Honor the deployment's HTTPS egress proxy, without reading .netrc or
    # loading authentication for a FunPay user.
    proxy = None if proxy_bypass("funpay.com") else getproxies().get("https")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=23),
                                    cookie_jar=aiohttp.DummyCookieJar(), trust_env=False) as session:
        async with session.get(ORIGIN + route, allow_redirects=False, proxy=proxy,
                               headers={"Accept-Language": "ru", "Accept": "text/html"}) as response:
            if response.status in (404, 410):
                raise Gone("Страница на FunPay больше недоступна.")
            if response.status != 200 or response.content_type != "text/html":
                raise Unavailable("FunPay не отдал публичную витрину. Попробуйте позже.")
            html = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                html.extend(chunk)
                if len(html) > MAX_HTML:
                    raise Unavailable("Витрина слишком большая для просмотра здесь. Откройте её на FunPay.")
            return html.decode("utf-8", "replace")


class Showcase:
    def __init__(self, fetch=None):
        self.fetch = fetch or fetch_page
        self.directory = OrderedDict()
        self.sections = OrderedDict()
        self.details = OrderedDict()
        self.inflight = {}
        self.limit = asyncio.Semaphore(3)
        self.parser = asyncio.Semaphore(1)

    async def close(self):
        pending = list(self.inflight.values())
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    async def cached(self, cache, key, route, parse, seconds, count, *args):
        if key in cache and cache[key][0] > time.monotonic():
            cache.move_to_end(key)
            return cache[key][1]
        if route not in self.inflight:
            if len(self.inflight) >= 10:
                raise Unavailable("Каталог занят. Попробуйте ещё раз через несколько секунд.")
            async def load():
                async with self.limit:
                    html = await self.fetch(route)
                    async with self.parser:
                        result = await asyncio.to_thread(parse, html, *args)
                cache[key] = (time.monotonic() + seconds, result)
                cache.move_to_end(key)
                while len(cache) > count:
                    cache.popitem(last=False)
                return result
            task = asyncio.create_task(load())
            self.inflight[route] = task
            def cleanup(done):
                self.inflight.pop(route, None)
                if not done.cancelled():
                    done.exception()
            task.add_done_callback(cleanup)
        return await asyncio.shield(self.inflight[route])

    async def query(self, request):
        action = request.get("operation")
        if action not in ("games", "list", "detail"):
            raise Invalid("Неизвестный раздел каталога.")
        games = await self.cached(self.directory, "/", "/", parse_games, 900, 1)
        if action == "games":
            # Keep the directory small for mobile. Load the selected game's
            # real sections in a separate, cached response.
            if (ident := request.get("game")) is not None:
                chosen = next((game for game in games if game["id"] == ident), None)
                if not chosen:
                    raise Gone("Игра больше не найдена в каталоге FunPay.")
                return {"game": chosen}
            return {"games": [{"id": g["id"], "name": g["name"], "count": len(g["sections"])} for g in games]}
        key = request.get("section")
        m = SECTION.fullmatch(key) if isinstance(key, str) else None
        if not m or not any(any(s["id"] == key for s in g["sections"]) for g in games):
            raise Gone("Категория не найдена в каталоге FunPay.")
        kind, node = m.groups()
        path = ("/lots/" if kind == "lot" else "/chips/") + node + "/"
        document = await self.cached(self.sections, key, path, parse_section, 120, 6, key)
        if action == "list":
            result = _pick(document, request)
            result["url"] = ORIGIN + path
            return result
        ident = request.get("id")
        if not isinstance(ident, str) or not _offer_id_valid(kind, ident, node):
            raise Invalid("Некорректный номер объявления.")
        row = next((r for r in document["rows"] if r["id"] == ident), None)
        if not row:
            raise Gone("Объявление исчезло из текущей витрины. Обновите список.")
        route = ("/lots/offer?id=" if kind == "lot" else "/chips/offer?id=") + ident
        details = await self.cached(self.details, (key, ident), route, parse_detail, 90, 60, key, row)
        return {"listing": {**{k: v for k, v in row.items() if k not in ("values", "index")},
                            **details, "url": ORIGIN + route}}
