"""Free Russian-to-English translation for lot titles and descriptions.

Google's public web endpoint is unofficial with no SLA: it can change, block
requests, or rate-limit callers. MyMemory is a best-effort free fallback with
its own quota. No API key or third-party Python dependency is required. Text is
sent to these external services; do not send secrets.

``translate_to_en(text)`` uses a process-local bounded cache. Instantiate
``LotTranslator`` for explicit limits or an injected urllib-compatible opener.
Failures raise ``TranslationError``; callers must retain the original as
untranslated or report the error. The API is synchronous; async callers should
use ``asyncio.to_thread``.
"""

from collections import OrderedDict
import html
import json
import math
import re
import threading
import time
import urllib.parse
import urllib.request

__all__ = ["LotTranslator", "TranslationError", "translate_to_en"]

_CYRILLIC = re.compile(r"[\u0400-\u052f]")
_NEWLINE = re.compile(r"(\r\n|[\n\r\x85\u2028\u2029])")
_TOKEN = re.compile(r"ZXQPHX*\d+QXZ")
# Keep data opaque to providers, including Cyrillic URL/placeholder contents.
_PROTECTED = re.compile(
    r"ZXQPHX*\d+QXZ|https?://[^\s<>]+|www\.[^\s<>]+"
    r"|\$?\{\{[^{}\r\n]*\}\}|\$?\{[^{}\r\n]*\}"
    r"|%\([^)\r\n]+\)[a-zA-Z]|%[sdif]|\$[A-Za-z_][A-Za-z_0-9]*"
    r"|\b(?=[A-Za-z0-9_.+\-]*[A-Za-z])(?=[A-Za-z0-9_.+\-]*\d)"
    r"[A-Za-z0-9]+(?:[_.+\-][A-Za-z0-9]+)*\b"
    # Keycaps (1️⃣/#️⃣/*️⃣) and ZWJ emoji are kept as opaque spans.
    r"|(?:[0-9#*]\ufe0f?\u20e3)"
    r"|[\U0001f000-\U0001faff\u2600-\u27bf]"
    r"[\ufe0e\ufe0f\U0001f3fb-\U0001f3ff]*"
    r"(?:\u200d[\U0001f000-\U0001faff\u2600-\u27bf]"
    r"[\ufe0e\ufe0f\U0001f3fb-\U0001f3ff]*)*"
)
_BAD_RESPONSE = re.compile(
    r"(?:MYMEMORY WARNING|QUERY LENGTH LIMIT|QUOTA EXCEEDED|"
    r"TOO MANY REQUESTS|INVALID LANGUAGE PAIR|PLEASE SELECT TWO DISTINCT)",
    re.IGNORECASE,
)


class TranslationError(RuntimeError):
    """The full input could not be translated and validated within the limits."""


class LotTranslator:
    """Bounded synchronous translator, safe for shared use by worker threads.

    Chunks are at most 450 UTF-8 bytes (MyMemory's query limit is 500 bytes).
    At most two requests per translatable chunk are attempted, within both
    ``max_requests`` and ``total_timeout``. Response bodies are at most 256 KiB.
    ``timeout`` bounds socket operations; the total deadline is checked while
    reading and between operations. OS DNS resolution may exceed socket timeouts.
    No retries or background jobs are created. Oversized inputs raise instead of
    truncating. Only successful full translations are cached, with LRU eviction.
    """

    def __init__(
        self, *, timeout=6.0, total_timeout=30.0, max_requests=512,
        cache_size=128, max_input_bytes=100_000, opener=None,
    ):
        if not all(math.isfinite(v) and v > 0 for v in (timeout, total_timeout)):
            raise ValueError("timeouts must be finite and positive")
        for name, value, minimum in (
            ("max_requests", max_requests, 1), ("cache_size", cache_size, 0),
            ("max_input_bytes", max_input_bytes, 1),
        ):
            if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
                raise ValueError(f"{name} must be an integer >= {minimum}")
        self.timeout = timeout
        self.total_timeout = total_timeout
        self.max_requests = max_requests
        self.cache_size = cache_size
        self.max_input_bytes = max_input_bytes
        # Keep the default lookup lazy so tests/applications can replace
        # urllib.request.urlopen without rebuilding the shared translator.
        self._opener = opener
        self._cache = OrderedDict()
        self._lock = threading.Lock()

    def clear_cache(self):
        """Discard successful translations cached on this instance."""
        with self._lock:
            self._cache.clear()

    def translate_to_en(self, text: str) -> str:
        """Translate all text, preserving newlines, outer spaces and opaque data.

        Empty or already non-Cyrillic input is returned byte-for-byte unchanged.
        Cyrillic outside protected spans in a response is treated as failure,
        even when an HTTP request itself succeeded.
        """
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        if len(text.encode("utf-8")) > self.max_input_bytes:
            raise TranslationError("Input exceeds the configured translation size limit")
        if not _CYRILLIC.search(text):
            return text
        with self._lock:
            if text in self._cache:
                self._cache.move_to_end(text)
                return self._cache[text]
        budget = [self.max_requests, time.monotonic() + self.total_timeout]
        prefix = "ZXQPH"
        while prefix in text:
            prefix += "X"
        result = []
        for part in _NEWLINE.split(text):
            if not part or _NEWLINE.fullmatch(part):
                result.append(part)
                continue
            protected = {}

            def protect(match):
                token = f"{prefix}{len(protected)}QXZ"
                protected[token] = match.group()
                return token

            masked = _PROTECTED.sub(protect, part)
            if not _CYRILLIC.search(masked):
                result.append(part)
                continue
            translated = "".join(self._translate_chunk(c, budget) for c in _chunks(masked))
            for token, original in protected.items():
                if translated.count(token) != 1:
                    raise TranslationError("Translation lost or duplicated protected data")
                translated = translated.replace(token, original)
            result.append(translated)
        output = "".join(result)
        if self.cache_size:
            with self._lock:
                self._cache[text] = output
                self._cache.move_to_end(text)
                while len(self._cache) > self.cache_size:
                    self._cache.popitem(last=False)
        return output

    def _translate_chunk(self, chunk, budget):
        if not _CYRILLIC.search(chunk):
            return chunk
        leading = chunk[:len(chunk) - len(chunk.lstrip())]
        trailing = chunk[len(chunk.rstrip()):]
        source = chunk.strip()
        expected = _TOKEN.findall(source)
        for provider in ("google", "mymemory"):
            try:
                data = self._request(provider, source, budget)
                translated = _extract(provider, data)
                if (not translated.strip() or _CYRILLIC.search(translated)
                        or _BAD_RESPONSE.search(translated)
                        or _NEWLINE.search(translated)
                        or translated.strip() == source
                        or not re.search(r"[A-Za-z]", _TOKEN.sub("", translated))
                        or sorted(_TOKEN.findall(translated)) != sorted(expected)):
                    raise ValueError("Invalid or untranslated provider response")
                return leading + translated.strip() + trailing
            except (OSError, ValueError, TypeError, KeyError, IndexError, TranslationError):
                # Do not include input, provider bodies, or URLs in errors/logs.
                continue
        raise TranslationError("Free translation failed; services unavailable or response invalid")

    def _request(self, provider, source, budget):
        remaining = budget[1] - time.monotonic()
        if budget[0] <= 0 or remaining <= 0:
            raise TranslationError("Translation request or time budget exhausted")
        budget[0] -= 1
        if provider == "google":
            base = "https://translate.googleapis.com/translate_a/single"
            params = {"client": "gtx", "sl": "ru", "tl": "en", "dt": "t", "q": source}
        else:
            base = "https://api.mymemory.translated.net/get"
            params = {"q": source, "langpair": "ru|en"}
        request = urllib.request.Request(
            base + "?" + urllib.parse.urlencode(params),
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
        )
        opener = self._opener or urllib.request.urlopen
        with opener(request, timeout=min(self.timeout, remaining)) as response:
            if getattr(response, "status", 200) != 200:
                raise ValueError("Unexpected HTTP status")
            body = bytearray()
            reader = getattr(response, "read1", response.read)
            while len(body) <= 262_144:
                remaining = budget[1] - time.monotonic()
                if remaining <= 0:
                    raise TranslationError("Translation time budget exhausted")
                # urllib has no public per-read deadline API. Reset the socket
                # timeout where available to honor the remaining budget.
                raw = getattr(getattr(response, "fp", None), "raw", None)
                sock = getattr(raw, "_sock", None)
                if sock is not None:
                    sock.settimeout(min(self.timeout, remaining))
                block = reader(min(8192, 262_145 - len(body)))
                if not block:
                    break
                body.extend(block)
            if len(body) > 262_144:
                raise ValueError("Translation response too large")
        return json.loads(body.decode("utf-8"))


def _extract(provider, data):
    if provider == "google":
        if not isinstance(data, list) or not data or not isinstance(data[0], list) or not data[0]:
            raise ValueError("Malformed Google response")
        pieces = []
        for segment in data[0]:
            if (not isinstance(segment, list) or not segment
                    or not isinstance(segment[0], str)):
                raise ValueError("Malformed Google segment")
            pieces.append(segment[0])
        return "".join(pieces)
    if not isinstance(data, dict) or str(data.get("responseStatus")) != "200":
        raise ValueError("MyMemory rejected the request")
    if data.get("quotaFinished"):
        raise ValueError("MyMemory quota exhausted")
    response = data.get("responseData")
    if not isinstance(response, dict) or not isinstance(response.get("translatedText"), str):
        raise ValueError("Malformed MyMemory response")
    return html.unescape(response["translatedText"])


def _chunks(text, limit=450):
    """Split every character, keeping sentinel tokens atomic and space boundaries."""
    units = re.findall(r"ZXQPHX*\d+QXZ|.", text)
    start = 0
    while start < len(units):
        end = start
        size = 0
        last_space = None
        while end < len(units) and size + len(units[end].encode("utf-8")) <= limit:
            size += len(units[end].encode("utf-8"))
            end += 1
            if units[end - 1].isspace():
                last_space = end
        if end == start:
            # A future opaque-token pattern may exceed the provider limit. Never
            # loop forever; preserving the full unit is safer than truncating it.
            end += 1
        elif end < len(units) and last_space is not None:
            end = last_space
        yield "".join(units[start:end])
        start = end


_default_translator = LotTranslator()


def translate_to_en(text: str) -> str:
    """Translate with the shared bounded cache; raise TranslationError on failure."""
    return _default_translator.translate_to_en(text)
