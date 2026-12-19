"""Narrowly scoped, read-only identification of a purchased AutoSmm offer."""
from __future__ import annotations

import html
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from bs4 import BeautifulSoup
from FunPayAPI.common.order_evidence import offer_id, public_offer_url, trusted_time


ORDER = re.compile(r"[A-Za-z0-9_-]{4,40}\Z")
MARK = re.compile(r"\[smm-[0-9a-f]{10}\]")
RELEASE = "autosmm-fresh-orders-v1"
OPEN_RELEASE = "autosmm-linked-sales-v2"
RELEASE_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS autosmm_fulfillment_release (
    release TEXT PRIMARY KEY, starts_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
INSERT INTO autosmm_fulfillment_release(release) VALUES ('{RELEASE}'), ('{OPEN_RELEASE}')
ON CONFLICT (release) DO NOTHING;
"""
START_SQL = f"SELECT starts_at FROM autosmm_fulfillment_release WHERE release='{RELEASE}'"
OPEN_START_SQL = f"SELECT starts_at FROM autosmm_fulfillment_release WHERE release='{OPEN_RELEASE}'"
LIVE_SQL = f"cutover_paid_at > ({START_SQL})"


def chat_node(value):
    value = str(value or "")
    return value if re.fullmatch(r"[1-9][0-9]{0,18}|users-[1-9][0-9]{0,18}-[1-9][0-9]{0,18}", value) else None


def offer_identity(order):
    if getattr(order, "lot_id_ambiguous", False) is True:
        return None, True
    result = {v for name in ("lot_id", "offer_id", "lot", "offer") if (v := offer_id(getattr(order, name, None)))}
    markup = getattr(order, "html", "")
    if isinstance(markup, str) and markup:
        # The trusted sale widget can provide a structural offer reference.
        # Do not scan prose, buyer nicknames or order parameters for IDs.
        soup = BeautifulSoup(markup[:50_000], "lxml")
        for node in soup.select("a.tc-item[data-offer]"):
            if value := offer_id(node.get("data-offer")):
                result.add(value)
        for node in soup.select("[data-offer-id], [data-lot-id], a[href]"):
            result.update(v for key in ("data-offer-id", "data-lot-id")
                          if (v := offer_id(node.get(key))))
            if value := public_offer_url(node.get("href")):
                result.add(value)
    return (next(iter(result)) if len(result) == 1 else None), len(result) > 1


def normalized(value):
    value = unicodedata.normalize("NFKC", html.unescape(str(value or ""))).casefold()
    return " ".join("".join(c for c in value if c not in "\ufe0f\ufe0e\u200b\u200c\u200d\ufeff").split())


def title_key(value):
    # A full summary can differ in whitespace and emoji presentation. Do not
    # use fuzzy substring similarity on an unidentified order.
    return "".join(normalized(value).split())


def status(order):
    return getattr(getattr(order, "status", None), "name", "")


def positive_int(value):
    if isinstance(value, bool):
        return None
    try:
        n = int(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return n if 0 < n <= 2**53 and (str(n) == str(value) or n == value) else None


def verified_paid(order, event, seller_id):
    buyer_id = event["buyer_id"]
    if not (seller_id and buyer_id and buyer_id != seller_id
            and str(getattr(order, "id", "")) == str(event["id"])
            and status(order) == "PAID"
            and positive_int(getattr(order, "seller_id", None)) == seller_id
            and positive_int(getattr(order, "buyer_id", None)) == buyer_id):
        return None
    node = chat_node(getattr(order, "chat_id", None))
    if node and node.startswith("users-"):
        expected = "users-{}-{}".format(*sorted((seller_id, buyer_id)))
        return node if node == expected else None
    return node


def cutoff_proof(order, full, starts_at, *, now=None):
    """A discovered row or link is not proof of when it was purchased."""
    starts_at = trusted_time(starts_at)
    now = now or datetime.now(timezone.utc)
    if not starts_at:
        return None
    hint = trusted_time(order.get("event_at"))
    event_created = trusted_time(order.get("event_created_at"))
    trade_floor = trusted_time(order.get("trade_created_floor"))
    paid = trusted_time(getattr(full, "paid_at", None))
    created = trusted_time(getattr(full, "created_at", None))
    # An explicit older creation/payment wins over a fresh-looking event.
    # Do not backfill a previously existing order which merely resurfaced.
    if (any(t <= starts_at for t in (paid, created,event_created) if t)
            or (trade_floor and trade_floor + timedelta(minutes=1) <= starts_at)):
        return None
    when = paid or created or hint
    if when and starts_at < when <= now + timedelta(seconds=30):
        return when
    return None


def sale_event_time(widget):
    # A minute-only trade-list timestamp is a lower bound. If it overlaps
    # the cutover we only accept an independently timed system paid notice.
    return (trusted_time(getattr(widget, "paid_at", None))
            or trusted_time(getattr(widget, "created_at", None))
            or trusted_time(getattr(widget, "date", None), naive_moscow=True))


def message_event_time(value):
    """Use only dated clocks from the authenticated chat response."""
    if moment := trusted_time(value,naive_moscow=True):
        return moment
    raw = value.strip() if isinstance(value,str) else ""
    if not re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4} [0-9]{2}:[0-9]{2}(?::[0-9]{2})?",raw):
        return None
    try:
        layout = "%d.%m.%Y %H:%M:%S" if raw.count(":")==2 else "%d.%m.%Y %H:%M"
        return trusted_time(datetime.strptime(raw,layout),naive_moscow=True)
    except ValueError:
        return None


def purchase_notice(message, seller_id, now=None):
    """Optional corroborating purchase event, never user-authored text.

    Limit it to a fresh server message: an old chat loaded after deployment
    must not legitimately re-trigger fulfillment of historical orders.
    """
    buyer = positive_int(getattr(message, "interlocutor_id", None))
    initiator = positive_int(getattr(message, "initiator_id", None))
    when = message_event_time(getattr(message, "sent_at", None))
    if not (getattr(message, "author_id", None) == 0 and buyer and buyer != seller_id
            and (not initiator or initiator == buyer) and when
            and getattr(message, "i_am_seller", None) is not False):
        return None
    if not -30 <= ((now or datetime.now(timezone.utc))-when).total_seconds() <= 900:
        return None
    markup = getattr(message, "html", "")
    if not isinstance(markup, str):
        return None
    soup = BeautifulSoup(markup[:50_000], "lxml")
    orders = set()
    alert = soup.select_one('[role="alert"]')
    if not alert:
        return None
    # Upstream's typed event can be absent for punctuation/usernames its
    # regex does not accept. Trust only verified author=0 plus a localized
    # payment statement and structural links to this buyer and the order.
    typed = (getattr(getattr(message,"type",None),"name","") == "ORDER_PURCHASED"
             and getattr(message,"i_am_seller",None) is True and initiator==buyer)
    if not typed:
        words = normalized(alert.get_text(" ", strip=True))
        if not re.search(r"\b(?:оплатил[аи]? заказ|оплатив замовлення|paid for order)\b", words):
            return None
        if not any(re.fullmatch(rf"(?:https://funpay\.com)?/(?:(?:en|uk)/)?users/{buyer}/?", link.get("href",""))
                   for link in alert.select("a[href]")):
            return None
    for link in alert.select("a[href]"):
        if m := re.fullmatch(r"(?:https://funpay\.com)?/(?:(?:en|uk)/)?orders/([A-Za-z0-9_-]{4,40})/?", link.get("href","")):
            orders.add(m[1])
    if len(orders) == 1:
        return {"id":next(iter(orders)), "buyer_id":buyer, "amount":None, "event_at":when,
                "chat_id":chat_node(getattr(message,"chat_id",None)),
                "chat_name":getattr(message,"chat_name",None) or getattr(message,"initiator_username",None) or "Покупатель"}
    return None
