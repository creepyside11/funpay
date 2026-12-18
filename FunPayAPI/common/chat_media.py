"""Find image attachments in FunPay chat HTML without treating avatars as media."""
import re
from urllib.parse import urljoin, urlsplit

_MEDIA_DOMAINS = ("funpay.com", "funpaycdn.com", "funpay.ru")
_MEDIA_MARKERS = (
    "a.chat-img-link, .chat-msg-image, .chat-img, .chat-image, "
    ".chat-attachment-image, .chat-msg-attachment img, .chat-msg-body picture"
)
_URL_ATTRS = ("data-full-src", "data-original", "data-src", "data-lazy-src", "data-url", "href", "src")
_STATIC_HOST = "sfunpay.com"
_CHAT_PATH = "/s/chat/"
_AVATAR_PATH = "/s/avatar/"
CHAT_IMAGE_SOURCE = f"https://{_STATIC_HOST}{_CHAT_PATH}"
AVATAR_IMAGE_SOURCE = f"https://{_STATIC_HOST}{_AVATAR_PATH}"
_MEDIA_FILE = r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+[.](?:png|jpe?g|gif|webp|avif)"
_CHAT_ATTACHMENT = re.compile(_CHAT_PATH + _MEDIA_FILE, re.I)
_CUSTOM_AVATAR = re.compile(_AVATAR_PATH + _MEDIA_FILE, re.I)
_IMAGE_URL = r"https://\S+\.(?:png|jpe?g|gif|webp|avif)(?:[?#]\S*)?"


def _safe_media_url(raw, static_path):
    if not isinstance(raw, str):
        return None
    raw = raw.strip()
    if not raw or raw.startswith("#") or any(c.isspace() or ord(c) < 32 or c == "\\" for c in raw):
        return None
    try:
        url = urljoin("https://funpay.com/", raw)
        loc = urlsplit(url)
        name = loc.hostname or ""
        if (loc.scheme != "https" or loc.username is not None or loc.password is not None
                or loc.port not in (None, 443) or not loc.path.strip("/")):
            return None
        if name == _STATIC_HOST:
            # The chat and avatar paths are separate on FunPay's media CDN.
            return url if static_path.fullmatch(loc.path) else None
        return url if any(name == d or name.endswith("." + d) for d in _MEDIA_DOMAINS) else None
    except ValueError:
        return None


def safe_chat_image(raw):
    return _safe_media_url(raw, _CHAT_ATTACHMENT)


def text_chat_image(text):
    value = text.strip() if isinstance(text, str) else ""
    return safe_chat_image(value) if re.fullmatch(_IMAGE_URL, value, re.I) else None


def extract_chat_image(parser):
    """Return ordered approved candidates, alt text and an attachment marker."""
    nodes = parser.select(_MEDIA_MARKERS)
    for child in parser.select(".chat-msg-body img, .chat-msg-text img"):
        classes = " ".join(child.get("class", ())).lower()
        src = str(child.get("src") or "").lower()
        if not any(x in classes or x in src for x in ("emoji", "emoticon", "avatar")):
            nodes.append(child)
    urls, name = [], None
    for node in nodes:
        img = node if node.name == "img" else node.find("img")
        anchor = node if node.name == "a" else (img and img.find_parent("a"))
        if img and not name:
            name = img.get("alt") or img.get("title")
        for item in (anchor, node, img):
            if item is None:
                continue
            for attr in _URL_ATTRS:
                url = safe_chat_image(item.get(attr))
                if url and url not in urls:
                    urls.append(url)
    return tuple(urls), name, bool(nodes)


# FunPay uses CSS background images in the contact and buyer lists, and may
# use an <img> (including a lazy-loaded one) on some pages.
_AVATAR_SELECTOR = ".avatar-photo, .media-user-avatar, .contact-item-avatar, .chat-avatar, .avatar, img.media-object"
_BACKGROUND_URL = re.compile(r"""url\(\s*(?:"([^"]+)"|'([^']+)'|([^)'"]+))\s*\)""", re.I)


def safe_avatar(raw):
    return _safe_media_url(raw, _CUSTOM_AVATAR)


def is_default_avatar(url):
    return not url or urlsplit(url).path == "/img/layout/avatar.png"


def extract_avatar(parser):
    default = None
    for node in parser.select(_AVATAR_SELECTOR):
        children = [node, *node.select(".avatar-photo, img, source")]
        for item in reversed(children):
            candidates = [item.get(attr) for attr in (
                "data-original", "data-src", "data-lazy-src", "data-background-image",
                "data-background", "data-bg", "src",
            )]
            for attr in ("data-srcset", "srcset"):
                candidates.extend(
                    chunk.strip().split()[0] for chunk in (item.get(attr) or "").split(",")
                    if chunk.strip()
                )
            for match in _BACKGROUND_URL.finditer(item.get("style") or ""):
                candidates.append(next(v for v in match.groups() if v is not None))
            for raw in candidates:
                if isinstance(raw, str) and (match := _BACKGROUND_URL.fullmatch(raw.strip())):
                    raw = next(v for v in match.groups() if v is not None)
                if url := safe_avatar(raw):
                    if not is_default_avatar(url):
                        return url
                    default = url
    return default
