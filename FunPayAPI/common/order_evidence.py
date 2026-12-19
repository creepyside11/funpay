"""Normalized timestamps and offer references supplied by FunPay itself."""
from datetime import datetime, timedelta, timezone
import re
from urllib.parse import parse_qs, urlsplit


MOSCOW = timezone(timedelta(hours=3))
OFFER = re.compile(r"[1-9][0-9]{0,17}\Z")


def trusted_time(value, *, naive_moscow=False):
    """Reject date-only or ambiguous strings. UI sale dates are in Moscow."""
    try:
        if not isinstance(value, datetime):
            raw = str(value or "").strip()
            if re.fullmatch(r"[0-9]{10}|[0-9]{13}", raw):
                value = datetime.fromtimestamp(int(raw) / (1000 if len(raw)==13 else 1), timezone.utc)
            elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ].{5,36}", raw):
                value = datetime.fromisoformat(raw)
            else:
                return None
        if value.tzinfo is None:
            if not naive_moscow:
                return None
            value = value.replace(tzinfo=MOSCOW)
        return value.astimezone(timezone.utc)
    except (ValueError, OverflowError, TypeError, OSError):
        return None


def offer_id(value):
    value = str(value or "")
    return value if OFFER.fullmatch(value) else None


def public_offer_url(raw):
    try:
        u = urlsplit(raw or "")
        if ((u.scheme,u.netloc) not in {("",""),("https","funpay.com")}
                or not re.fullmatch(r"/(?:(?:en|uk)/)?lots/offer/?", u.path)):
            return None
        ids = parse_qs(u.query, keep_blank_values=True, max_num_fields=12).get("id", ())
        return offer_id(ids[0]) if len(ids) == 1 else None
    except (TypeError, ValueError):
        return None


def offer_values(*blocks):
    result = set()
    for data in blocks:
        if not isinstance(data, dict):
            continue
        result.update(v for key in ("offer_id", "lot_id") if (v := offer_id(data.get(key))))
        for key in ("offer", "lot"):
            obj = data.get(key)
            if v := offer_id(obj):
                result.add(v)
            elif isinstance(obj, dict):
                result.update(v for field in ("id", "offer_id", "lot_id")
                              if (v := offer_id(obj.get(field))))
                if isinstance(obj.get("url"), str) and (v := public_offer_url(obj["url"])):
                    result.add(v)
    return result
