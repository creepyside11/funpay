"""Narrowly scoped, read-only identification of a purchased AutoSmm offer."""
from __future__ import annotations

import html
import re
import unicodedata
from urllib.parse import parse_qs, urlsplit
from datetime import datetime, timezone

from bs4 import BeautifulSoup


OFFER = re.compile(r"[1-9][0-9]{0,17}\Z")
ORDER = re.compile(r"[A-Za-z0-9_-]{4,40}\Z")
MARK = re.compile(r"\[smm-[0-9a-f]{10}\]")


def offer_id(value):
    value = str(value or "")
    return value if OFFER.fullmatch(value) else None


def chat_node(value):
    value = str(value or "")
    return value if re.fullmatch(r"[1-9][0-9]{0,18}|users-[1-9][0-9]{0,18}-[1-9][0-9]{0,18}", value) else None


def offer_identity(order):
    if getattr(order, "lot_id_ambiguous", False) is True:
        return None, True
    result = {v for name in ("lot_id", "offer_id") if (v := offer_id(getattr(order, name, None)))}
    markup = getattr(order, "html", "")
    if isinstance(markup, str) and markup:
        # The trusted sale widget can provide a structural offer reference.
        # Do not scan prose, buyer nicknames or order parameters for IDs.
        soup = BeautifulSoup(markup[:50_000], "lxml")
        for node in soup.select("[data-offer-id], [data-lot-id], a[href]"):
            result.update(v for key in ("data-offer-id", "data-lot-id")
                          if (v := offer_id(node.get(key))))
            try:
                url = urlsplit(node.get("href") or "")
            except ValueError:
                continue
            if url.path.rstrip("/") == "/lots/offer" and (
                    not url.netloc or (url.scheme == "https" and url.netloc == "funpay.com")):
                values = parse_qs(url.query).get("id", ())
                result.update(v for x in values if (v := offer_id(x)))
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


def purchase_notice(message, seller_id, now=None):
    """Optional corroborating purchase event, never user-authored text.

    Limit it to a fresh server message: an old chat loaded after deployment
    must not legitimately re-trigger fulfillment of historical orders.
    """
    buyer = positive_int(getattr(message, "initiator_id", None))
    when = getattr(message, "sent_at", None)
    if not isinstance(when, datetime):
        raw = str(when or "").strip()
        try:
            if re.fullmatch(r"[0-9]{10}|[0-9]{13}", raw):
                when = datetime.fromtimestamp(int(raw) / (1000 if len(raw)==13 else 1), timezone.utc)
            elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ].{5,30}", raw):
                when = datetime.fromisoformat(raw)
        except (ValueError, OverflowError, OSError):
            return None
    if not (getattr(message, "author_id", None) == 0
            and getattr(getattr(message,"type",None),"name","") == "ORDER_PURCHASED"
            and getattr(message, "i_am_seller", None) is True
            and buyer and buyer == positive_int(getattr(message,"interlocutor_id",None))
            and buyer != seller_id and isinstance(when, datetime) and when.tzinfo is not None):
        return None
    if not -30 <= ((now or datetime.now(timezone.utc))-when).total_seconds() <= 900:
        return None
    markup = getattr(message, "html", "")
    if not isinstance(markup, str):
        return None
    soup = BeautifulSoup(markup[:50_000], "lxml")
    orders = set()
    for link in soup.select('[role="alert"] a[href]'):
        href = link.get("href", "")
        if m := re.fullmatch(r"(?:https://funpay\.com)?/orders/([A-Za-z0-9_-]{4,40})/", href):
            orders.add(m[1])
    if len(orders) == 1:
        return {"id":next(iter(orders)), "buyer_id":buyer, "amount":None,
                "chat_name":getattr(message,"chat_name",None) or getattr(message,"initiator_username",None) or "Покупатель"}
    return None
