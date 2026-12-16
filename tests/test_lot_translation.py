"""Unit tests never access the network; the live smoke check is opt-in."""

import io
import json
import os
import re
import urllib.error
from urllib.parse import parse_qs, urlsplit

import pytest

import lot_translation as module
from lot_translation import LotTranslator, TranslationError


def google(text):
    return [[[text, None, None, None]], None, "ru"]


def mymemory(text, **extra):
    return {"responseStatus": 200, "responseData": {"translatedText": text}, **extra}


class Response(io.BytesIO):
    status = 200

    def __init__(self, payload):
        super().__init__(payload if isinstance(payload, bytes) else json.dumps(payload).encode())


class Network:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, request, timeout):
        url = urlsplit(request.full_url)
        source = parse_qs(url.query)["q"][0]
        self.calls.append((url.hostname, source, timeout))
        result = self.handler(url.hostname, source)
        if isinstance(result, Exception):
            raise result
        return Response(result)


def translating(source):
    return source.replace("Привет", "Hello").replace("товар", "product").replace("Конец", "End")


def test_google_primary_and_cache():
    network = Network(lambda host, source: google(translating(source)))
    translator = LotTranslator(opener=network)
    assert translator.translate_to_en("Привет") == "Hello"
    assert translator.translate_to_en("Привет") == "Hello"
    assert len(network.calls) == 1
    assert network.calls[0][0] == "translate.googleapis.com"
    assert 0 < network.calls[0][2] <= 6
    translator.clear_cache()
    assert translator.translate_to_en("Привет") == "Hello"
    assert len(network.calls) == 2


@pytest.mark.parametrize("text", ["", " \r\n\n", "  GPT-4o: 100% ✅\nhttps://example.com  "])
def test_non_russian_input_is_exact_and_offline(text):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected network call")
    assert LotTranslator(opener=forbidden).translate_to_en(text) == text


def test_preserves_layout_and_protected_values():
    source = ("  Привет 👩🏽‍💻 ✅ 🇬🇧 GPT-4o gpt-4.1 123 99.5% "
              "https://example.com/путь?q=1 {имя} {{user}} ${account} %(name)s %s $user  \r\n"
              "\r\n\tтовар\nКонец\r")
    network = Network(lambda host, text: google(translating(text)))
    output = LotTranslator(opener=network).translate_to_en(source)
    assert output == translating(source)
    assert len(network.calls) == 3
    for _, text, _ in network.calls:
        assert not re.search(r"[\r\n]", text)
        assert "https://" not in text
        assert "👩" not in text


def test_only_protected_russian_needs_no_network():
    network = Network(lambda *args: pytest.fail("unexpected network"))
    source = "https://example.com/русский {имя} {{название}}"
    assert LotTranslator(opener=network).translate_to_en(source) == source


def test_literal_sentinel_does_not_collide():
    network = Network(lambda host, text: google(translating(text)))
    source = "Привет ZXQPH0QXZ ZXQPHX1QXZ"
    assert LotTranslator(opener=network).translate_to_en(source) == translating(source)


def test_google_concatenates_all_response_segments():
    network = Network(lambda host, text: [[["Hello ", None], ["world", None]], None, "ru"])
    assert LotTranslator(opener=network).translate_to_en("Привет мир") == "Hello world"


@pytest.mark.parametrize("primary", [
    urllib.error.URLError("offline"), TimeoutError("timeout"), b"not json", {}, [],
    [None], [[[]]], [[[None]]], google(""), google("Привет"),
    google("Hello Привет"), google("MYMEMORY WARNING: quota"), google("Hello\nworld"),
])
def test_invalid_google_uses_mymemory(primary):
    network = Network(lambda host, text: primary if host.startswith("translate.") else mymemory("Hello"))
    assert LotTranslator(opener=network).translate_to_en("Привет") == "Hello"
    assert [call[0] for call in network.calls] == [
        "translate.googleapis.com", "api.mymemory.translated.net",
    ]


def test_mymemory_decodes_html_entities():
    network = Network(lambda host, text: {} if host.startswith("translate.") else mymemory("Hello &amp; welcome"))
    assert LotTranslator(opener=network).translate_to_en("Привет") == "Hello & welcome"


@pytest.mark.parametrize("fallback", [
    {}, {"responseStatus": 429, "responseData": {"translatedText": "Hello"}},
    mymemory("Hello", quotaFinished=True), mymemory("Привет"),
    mymemory("Hello Привет"), mymemory("MYMEMORY WARNING: quota"),
    mymemory("QUERY LENGTH LIMIT EXCEEDED"), mymemory(""), mymemory("123"),
    mymemory("&#1055;&#1088;&#1080;&#1074;&#1077;&#1090;"),
    {"responseStatus": 200, "responseData": []},
])
def test_failure_raises_never_returns_original_and_is_not_cached(fallback):
    network = Network(lambda host, text: {} if host.startswith("translate.") else fallback)
    translator = LotTranslator(opener=network)
    for _ in range(2):
        with pytest.raises(TranslationError):
            translator.translate_to_en("Привет")
    assert len(network.calls) == 4


@pytest.mark.parametrize("damage", ["drop", "duplicate"])
def test_protected_data_damage_causes_fallback(damage):
    def handler(host, source):
        translated = translating(source)
        if host.startswith("translate."):
            token = module._TOKEN.search(translated).group()
            return google(translated.replace(token, "" if damage == "drop" else token * 2))
        return mymemory(translated)
    network = Network(handler)
    assert LotTranslator(opener=network).translate_to_en("Привет GPT-4o ✅") == "Hello GPT-4o ✅"
    assert len(network.calls) == 2


def test_chunking_translates_entire_text_without_truncation():
    source = "товар " * 700 + "Конец"
    network = Network(lambda host, text: google(translating(text)))
    result = LotTranslator(opener=network).translate_to_en(source)
    assert result == translating(source)
    assert len(network.calls) > 2
    assert all(len(text.encode("utf-8")) <= 450 for _, text, _ in network.calls)
    assert result.endswith("End")


def test_chunking_long_unbroken_word_accounts_for_utf8():
    source = "я" * 1000
    network = Network(lambda host, text: google("a" * len(text)))
    assert LotTranslator(opener=network).translate_to_en(source) == "a" * 1000
    assert len(network.calls) == 5
    assert all(len(text.encode("utf-8")) <= 450 for _, text, _ in network.calls)


def test_fallback_chunking_and_layout_are_complete():
    source = "  " + "товар " * 240 + "\n\nКонец  "
    network = Network(lambda host, text: {} if host.startswith("translate.") else mymemory(translating(text)))
    assert LotTranslator(opener=network).translate_to_en(source) == translating(source)
    assert all(len(text.encode()) <= 450 for _, text, _ in network.calls)


def test_failed_later_chunk_does_not_cache_partial_output():
    fail = [True]
    def handler(host, source):
        if "Конец" in source and fail[0]:
            return {}
        return google(translating(source))
    network = Network(handler)
    translator = LotTranslator(opener=network)
    source = "товар " * 100 + "Конец"
    with pytest.raises(TranslationError):
        translator.translate_to_en(source)
    fail[0] = False
    assert translator.translate_to_en(source) == translating(source)


def test_network_request_budget_is_strict():
    network = Network(lambda host, text: {})
    with pytest.raises(TranslationError):
        LotTranslator(opener=network, max_requests=1).translate_to_en("Привет")
    assert len(network.calls) == 1


def test_time_budget_bounds_timeout_and_prevents_more_requests(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    def handler(host, source):
        now[0] += 3
        return {}
    network = Network(handler)
    with pytest.raises(TranslationError):
        LotTranslator(opener=network, timeout=6, total_timeout=2).translate_to_en("Привет")
    assert len(network.calls) == 1
    assert network.calls[0][2] == 2


def test_response_body_size_bound():
    network = Network(lambda host, source: b"x" * 262_145 if host.startswith("translate.") else mymemory("Hello"))
    assert LotTranslator(opener=network).translate_to_en("Привет") == "Hello"


def test_non_success_http_status_is_rejected():
    class BadStatus(Response):
        status = 503
    responses = iter([BadStatus(google("Hello")), Response(mymemory("Welcome"))])
    translator = LotTranslator(opener=lambda *args, **kwargs: next(responses))
    assert translator.translate_to_en("Привет") == "Welcome"


def test_success_cache_is_bounded_lru():
    network = Network(lambda host, text: google(translating(text)))
    translator = LotTranslator(opener=network, cache_size=1)
    for text in ["Привет", "товар", "Привет"]:
        translator.translate_to_en(text)
    assert len(network.calls) == 3


def test_cache_can_be_disabled():
    network = Network(lambda host, text: google(translating(text)))
    translator = LotTranslator(opener=network, cache_size=0)
    for _ in range(2):
        translator.translate_to_en("Привет")
    assert len(network.calls) == 2


def test_input_limit_rejects_instead_of_truncating():
    network = Network(lambda *args: pytest.fail("unexpected network"))
    with pytest.raises(TranslationError, match="size limit"):
        LotTranslator(opener=network, max_input_bytes=5).translate_to_en("Привет")


@pytest.mark.parametrize("kwargs", [
    {"timeout": 0}, {"timeout": float("nan")}, {"total_timeout": float("inf")},
    {"max_requests": 0}, {"max_requests": 1.5}, {"cache_size": -1},
    {"max_input_bytes": False},
])
def test_invalid_limits(kwargs):
    with pytest.raises(ValueError):
        LotTranslator(**kwargs)


def test_input_requires_string():
    with pytest.raises(TypeError):
        LotTranslator().translate_to_en(None)


def test_module_public_wrapper(monkeypatch):
    network = Network(lambda host, text: google(translating(text)))
    monkeypatch.setattr(module, "_default_translator", LotTranslator(opener=network))
    assert module.translate_to_en("Привет") == "Hello"


@pytest.mark.skipif(os.environ.get("LOT_TRANSLATION_LIVE") != "1", reason="opt-in read-only network check")
def test_live_translation_smoke():
    # Opt in: LOT_TRANSLATION_LIVE=1 python -m pytest -q tests/test_lot_translation.py -k live
    result = LotTranslator(timeout=5, total_timeout=12, max_requests=2).translate_to_en("Привет мир")
    assert result.strip()
    assert not re.search(r"[а-яёА-ЯЁ]", result)
