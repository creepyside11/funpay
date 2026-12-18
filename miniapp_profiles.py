"""Public FunPay storefront data for the Telegram dashboard.

The dashboard authorizes the profile target before calling this module. Public
requests never carry a linked account's session or follow external redirects.
"""
from __future__ import annotations

import re
import time
from urllib.parse import parse_qs, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from FunPayAPI.common.chat_media import extract_avatar, is_default_avatar

HOME = "https://funpay.com"
HOSTS = {"funpay.com", "www.funpay.com", "funpay.ru", "www.funpay.ru"}
CURSOR = re.compile(r"[A-Za-z0-9_+/=-]{1,160}")
STAR = re.compile(r"rating([1-5])")


def clean(node, limit=200):
    return node.get_text(" ", strip=True)[:limit] if node else ""


def profile_peer(html):
    """Use only the official peer link inside the upstream chat header."""
    soup = BeautifulSoup(html or "", "lxml")
    peers = set()
    for node in soup.select(".chat-header .media-user-name a[href]"):
        try:
            url = urlsplit(urljoin(HOME, node["href"]))
            match = re.fullmatch(r"/(?:(?:en|uk|ru)/)?users/([1-9][0-9]{0,18})/?", url.path)
            if (url.scheme == "https" and url.netloc in HOSTS and match
                    and int(match[1]) < 2**63):
                peers.add(int(match[1]))
        except ValueError:
            continue
    return next(iter(peers)) if len(peers) == 1 else None


def offer_url(value):
    try:
        parts = urlsplit(urljoin(HOME, value))
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc not in HOSTS:
        return None
    prefix = r"/(?:(?:en|uk|ru)/)?(lots|chips)"
    if match := re.fullmatch(prefix + r"/offer/?", parts.path):
        values = parse_qs(parts.query, max_num_fields=20).get("id", [])
        if len(values) == 1 and re.fullmatch(r"[1-9][0-9]{0,18}", values[0]):
            return f"{HOME}/{match[1]}/offer?id={values[0]}"
    elif match := re.fullmatch(prefix + r"/([1-9][0-9]{0,18})/?", parts.path):
        return f"{HOME}/{match[1]}/{match[2]}/"
    return None


def offer_rows(soup):
    rows = []
    for group in soup.select(".profile-data-container .offer"):
        heading = group.select_one(".offer-list-title-container h3")
        if not heading:
            continue
        category = clean(heading)
        for lot in group.select("a.tc-item[href]"):
            try:
                url = offer_url(lot["href"])
            except ValueError:
                continue
            if not url:
                continue
            title = clean(lot.select_one(".tc-desc-text") or lot.select_one(".tc-desc"), 600)
            rows.append({"title": title or category or "Предложение",
                         "category": category,
                         "price": clean(lot.select_one(".tc-price"), 60),
                         "amount": clean(lot.select_one(".tc-amount"), 60), "url": url})
    return rows[:500], len(rows)


def review_rows(soup):
    rows = []
    for item in soup.select(".dyn-table-body .review-container")[:100]:
        node = item.select_one(".review-item-rating .rating > div")
        rating = next((int(m[1]) for c in node.get("class", ()) if (m := STAR.fullmatch(c))), None) if node else None
        rows.append({
            "rating": rating, "date": clean(item.select_one(".review-item-date")),
            "details": clean(item.select_one(".review-item-detail")),
            "text": clean(item.select_one(".review-item-text"), 6000),
            "reply": clean(item.select_one(".review-item-reply-text, .review-reply-text, .review-compiled-reply .review-item-text, .review-item-answer"), 6000),
        })
    el = soup.select_one(".dyn-table-form input[name=continue]")
    cursor = el.get("value", "") if el else ""
    return {"reviews": rows, "next_cursor": cursor if cursor != "0" and CURSOR.fullmatch(cursor) else None}


def parse_profile(user_id, html):
    soup = BeautifulSoup(html, "lxml")
    header = soup.select_one(".profile-header")
    name = clean(header.select_one(".profile h1 .mr4") if header else None)
    if not name:
        raise ValueError("Not a public FunPay profile")
    avatar = extract_avatar(header)
    status = clean(header.select_one(".media-user-status"))
    registration = next((list(row.stripped_strings)[1:] for row in header.select(".param-item")
                         if clean(row.find("h5")) == "Дата регистрации"), [])
    rating_text = clean(header.select_one(".rating-value .big"))
    rating = float(rating_text.replace(",", ".")) if re.fullmatch(r"[0-5](?:[.,][0-9]+)?", rating_text) else None
    count_text = clean(header.select_one(".profile-header-col-rating a[href$='#reviews']"))
    count = re.search(r"[0-9](?:[0-9\s]*[0-9])?", count_text)
    reviews = review_rows(soup)
    lots, lot_count = offer_rows(soup)
    breakdown = {}
    for stars in range(1, 6):
        bar = header.select_one(f".rating-full-item{stars} .rating-progress > div")
        if bar and (width := re.search(r"width\s*:\s*(\d{1,3}(?:\.\d+)?)%", bar.get("style", ""))):
            breakdown[str(stars)] = min(100, float(width[1]))
    return {"id": str(user_id), "name": name, "status": status, "avatar": None if is_default_avatar(avatar) else avatar,
            "registration": ", ".join(registration)[:200], "rating": rating if rating is not None and rating <= 5 else None,
            "breakdown": breakdown,
            "review_count": int(re.sub(r"\s", "", count[0])) if count else
            (None if reviews["next_cursor"] else len(reviews["reviews"])),
            "badges": [clean(x, 60) for x in header.select(".user-badges .label")[:8]],
            "lots": lots, "lot_count": lot_count, **reviews}


def _public_html(method, path, *, data=None):
    until = time.monotonic() + 8
    with requests.request(method, HOME + path, data=data, timeout=(3, 4), stream=True,
                          headers={"X-Requested-With": "XMLHttpRequest"} if method == "POST" else None,
                          allow_redirects=False) as response:
        if response.status_code != 200:
            raise requests.RequestException("Public profile unavailable")
        chunks = bytearray()
        for block in response.iter_content(chunk_size=32 * 1024):
            if time.monotonic() > until or len(chunks) + len(block) > 4 * 1024**2:
                raise requests.RequestException("Public profile response too large or slow")
            chunks.extend(block)
        return chunks.decode("utf-8", errors="replace")


def read_profile(user_id, cursor=None):
    if type(user_id) is not int or not 0 < user_id < 2**63:
        raise ValueError("Invalid user ID")
    if cursor is None:
        return {"profile": parse_profile(user_id, _public_html("GET", f"/users/{user_id}/"))}
    if not isinstance(cursor, str) or not CURSOR.fullmatch(cursor) or cursor == "0":
        raise ValueError("Invalid continuation")
    html = _public_html("POST", "/users/reviews", data={"user_id": user_id, "continue": cursor, "filter": ""})
    result = review_rows(BeautifulSoup(html, "lxml"))
    if result["next_cursor"] == cursor:
        result["next_cursor"] = None
    return result
