import asyncio

import pytest

from ready_plugins import AutoSmm as plugin


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://smmway.ru/api/v2/", "https://smmway.ru/api/v2"),
        ("https://panel.example/api", "https://panel.example/api"),
    ],
)
def test_api_url_accepts_only_clean_https(value, expected):
    assert plugin._validate_api_url(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "http://smmway.ru/api/v2",
        "https://user:pass@smmway.ru/api/v2",
        "https://smmway.ru/api/v2?key=secret",
        "not-a-url",
    ],
)
def test_api_url_rejects_unsafe_values(value):
    with pytest.raises(ValueError):
        plugin._validate_api_url(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://t.me/example", "https://t.me/example"),
        ("http://example.com/post/1", "http://example.com/post/1"),
    ],
)
def test_target_url_validation(value, expected):
    assert plugin._validate_target_url(value) == expected


@pytest.mark.parametrize("value", ["t.me/example", "ftp://example.com", "https:///missing",
                                   "https://t.me/a\n#да ORDER001", "https://t.me/a https://t.me/b",
                                   "https://t.me/a\u2028example"])
def test_target_url_rejects_incomplete_links(value):
    with pytest.raises(ValueError):
        plugin._validate_target_url(value)


def test_quantity_is_multiplied_by_purchased_units():
    assert plugin._calculate_total_quantity(100, 3) == 300
    assert plugin._calculate_total_quantity(25, None) == 25


def test_completion_message_explains_refill_only_when_enabled():
    without_refill = plugin._completion_message(
        {"target_url": "https://t.me/example", "refill_enabled": False}
    )
    with_refill = plugin._completion_message(
        {"target_url": "https://t.me/example", "refill_enabled": True}
    )

    assert "#рефилл" not in without_refill
    assert "#рефилл" in with_refill
    assert "восстановление" in with_refill


def test_longest_enabled_lot_title_wins():
    rules = [
        {"lot_title": "Telegram", "enabled": True},
        {"lot_title": "Telegram Premium", "enabled": True},
        {"lot_title": "Premium", "enabled": False},
    ]
    assert plugin._match_rule("Telegram Premium x3", rules) is rules[1]


def test_smm_request_uses_standard_post_contract(monkeypatch):
    captured = {}

    class Response:
        @staticmethod
        def raise_for_status():
            return None

        @staticmethod
        def json():
            return {"order": 321}

    def fake_post(url, **kwargs):
        captured.update(url=url, **kwargs)
        return Response()

    monkeypatch.setattr(plugin, "_api_token", lambda _settings: "secret-token")
    monkeypatch.setattr(plugin.requests, "post", fake_post)

    result = plugin._smm_request(
        {"api_base_url": "https://smmway.ru/api/v2"},
        action="add",
        service=77,
        link="https://t.me/example",
        quantity=300,
    )

    assert result == {"order": 321}
    assert captured == {
        "url": "https://smmway.ru/api/v2",
        "data": {
            "key": "secret-token",
            "action": "add",
            "service": 77,
            "link": "https://t.me/example",
            "quantity": 300,
        },
        "timeout": 30,
        "allow_redirects": False,
    }


def test_refill_command_requests_original_smm_order_once(monkeypatch):
    calls = []
    messages = []
    updates = []
    job = {
        "id": 15,
        "status": "completed",
        "refill_enabled": True,
        "refill_id": None,
        "smm_order_id": "SMM-500",
        "order_id": "FP-100",
        "chat_id": "123",
        "chat_name": "Buyer",
    }

    async def get_job(_job_id):
        return job

    async def get_settings():
        return {"api_base_url": "https://smmway.ru/api/v2"}

    def smm_request(_settings, **payload):
        calls.append(payload)
        return {"refill": 777}

    async def update_job(job_id, **values):
        updates.append((job_id, values))
        job.update(values)

    async def funpay_send(_job, text):
        messages.append(text)

    monkeypatch.setattr(plugin, "_job", get_job)
    monkeypatch.setattr(plugin, "_settings", get_settings)
    monkeypatch.setattr(plugin, "_smm_request", smm_request)
    monkeypatch.setattr(plugin, "_update_job", update_job)
    monkeypatch.setattr(plugin, "_funpay_send", funpay_send)
    monkeypatch.setattr(plugin, "_notify_owner", lambda _text: _async_value(None))

    asyncio.run(plugin._request_refill(15))

    assert calls == [{"action": "refill", "order": "SMM-500"}]
    assert updates == [
        (15, {"refill_id": "777", "refill_status": "Requested"})
    ]
    assert "Рефилл запрошен" in messages[-1]

    asyncio.run(plugin._request_refill(15))
    assert len(calls) == 1
    assert "уже был запрошен" in messages[-1]


def test_refill_command_uses_completed_job_instead_of_link_job(monkeypatch):
    requested = []

    async def refill_job(*_args):
        return {"id": 44}

    async def request(job_id):
        requested.append(job_id)

    async def unexpected(*_args):
        raise AssertionError("обычный поиск ссылки не должен запускаться для #рефилл")

    monkeypatch.setattr(plugin, "_active_refill_job", refill_job)
    monkeypatch.setattr(plugin, "_request_refill", request)
    monkeypatch.setattr(plugin, "_active_buyer_job", unexpected)

    asyncio.run(
        plugin._process_funpay_message(
            {
                "chat_id": "987654",
                "buyer_id": 100,
                "chat_name": "BuyerName",
                "order_chat_id": "users-100-200",
                "text": "#РЕФИЛЛ",
            }
        )
    )

    assert requested == [44]


def test_buyer_link_is_confirmed_before_submission(monkeypatch):
    updates = []
    messages = []
    submissions = []
    job = {
        "id": 9,
        "status": "awaiting_link",
        "chat_id": "users-10-20",
        "chat_name": "Buyer",
    }

    async def active_job(*_args):
        return job

    async def send_confirmation(job_id):
        messages.append((job_id,job["target_url"]))

    async def submit(job_id, revision):
        submissions.append(job_id)

    async def set_link(active, status, target_url):
        values = {"target_url": target_url, "status": status}
        updates.append((active["id"], values))
        active.update(values)
        return True

    monkeypatch.setattr(plugin, "_active_buyer_job", active_job)
    monkeypatch.setattr(plugin, "_set_buyer_link", set_link)
    monkeypatch.setattr(plugin, "_send_link_confirmation", send_confirmation)
    monkeypatch.setattr(plugin, "_submit_job", submit)

    payload = {
        "chat_id": "123",
        "buyer_id": 10,
        "chat_name": "Buyer",
        "order_chat_id": "users-10-20",
        "text": "https://t.me/example",
    }
    asyncio.run(plugin._process_funpay_message(payload))

    assert updates == [
        (9, {"target_url": "https://t.me/example", "status": "link_confirmation"})
    ]
    assert submissions == []
    assert messages == [(9,"https://t.me/example")]

    payload["text"] = "#да"
    asyncio.run(plugin._process_funpay_message(payload))
    assert submissions == [9]


def test_link_message_matches_order_when_funpay_chat_ids_differ(monkeypatch):
    sent = []
    database_calls = []
    original_job = {
        "id": 12,
        "chat_id": "users-100-200",
        "status": "awaiting_link",
        "link_revision": 0,
    }
    rebound_job = {
        "id": 12,
        "chat_id": "987654",
        "status": "awaiting_link",
        "link_revision": 0,
    }

    class FakeDatabase:
        async def fetchrow(self, query, *args):
            database_calls.append((query, args))
            if "status IN" in query:
                return original_job
            return rebound_job

        async def execute(self, query, *args):
            database_calls.append((query, args))

    async def send_confirmation(job_id):
        # The real prompt content and retries are checked with PostgreSQL.
        sent.append(job_id)

    fake_database = FakeDatabase()
    monkeypatch.setattr(plugin, "_db", lambda: fake_database)
    monkeypatch.setattr(plugin, "_telegram_id", lambda: 7)
    from types import SimpleNamespace
    monkeypatch.setattr(plugin, "_cardinal", SimpleNamespace(account=SimpleNamespace(id=200)))
    monkeypatch.setattr(plugin, "_send_link_confirmation", send_confirmation)

    asyncio.run(
        plugin._process_funpay_message(
            {
                "chat_id": "987654",
                "buyer_id": 100,
                "chat_name": "BuyerName",
                "order_chat_id": "users-100-200",
                "text": "https://t.me/example",
            }
        )
    )

    lookup_args = database_calls[0][1]
    assert lookup_args == (7, "987654", 100, 200, "users-100-200", None)
    assert any(
        "SET chat_id=$3" in query and "seller_id=$4" in query and args == (7,12,"987654",200)
        for query, args in database_calls
    )
    assert sent == [12]


async def _async_value(value):
    return value


def test_referrals_retry_wrong_default_with_lot_context(monkeypatch):
    field = dict(name="fields[type]", kind="select", label="Тип услуги", value="1",
                 options=[dict(label="Подписчики", value="1"), dict(label="Рефералы", value="2")])
    assert plugin._type_field(field)
    item = dict(name="Telegram рефералы", description="Подписка обязательна")
    lot = {"fields[summary][ru]": "Рефералы", "fields[desc][ru]": "Старт по ссылке"}
    calls = []

    async def request(label, func, cfg, task, data):
        assert data["service"] == item and data["description"] == lot["fields[desc][ru]"]
        assert "value" not in data["fields"]["p1"]
        calls.append(data.get("correction"))
        return {"params": {"p1": str(len(calls))}}

    monkeypatch.setattr(plugin, "_prepare_request", request)
    result = asyncio.run(plugin._classify({}, item, "Telegram", {"p1": field}, lot))
    assert result == {"fields[type]": "2"}
    assert len(calls) == 2 and calls[1]


def test_stock_rejection_respects_form_and_minimum():
    form = {"controls": {"amount": {"constraints": {"max": "9999", "min": "10", "step": "10"}}}}
    item = {"min": 50, "max": 1000000}
    assert plugin._stock(item, form) == 9990
    assert plugin._stock(item, form, 9990) == 990
    with pytest.raises(ValueError):
        plugin._stock(item, form, 50)


@pytest.mark.parametrize("content", [
    '\ufeffВот результат: ```JSON\n{"params":{"p1":"рефералы"}}\n```',
    '<think>{"skip":true}</think>{"params":{"p1":"рефералы",},}',
    [{"type": "text", "text": '{"params":'}, {"type": "text", "text": '{"p1":"рефералы"}}'}],
    {"params": {"p1": "рефералы"}},
    r'"{\"params\":{\"p1\":\"рефералы\"}}"',
])
def test_ai_content_variations(content):
    assert plugin._ai_object(content) == {"params": {"p1": "рефералы"}}


def test_ai_preserves_punctuation_inside_description():
    assert plugin._ai_object('{"desc":"a,}b,]c",}') == {"desc": "a,}b,]c"}


@pytest.mark.parametrize("content", ["", None, "thinking", '{"ru":{"desc":{}}', '{"a":1} {"b":2}'])
def test_ai_rejects_incomplete_or_ambiguous(content):
    with pytest.raises(plugin._AIResponseError):
        plugin._ai_object(content)


def _response(body, code=200):
    response = plugin.requests.Response()
    response.status_code = code
    response._content = body.encode()
    return response


def test_ai_stream():
    chunks = ['{"params":', '{"p1":"рефералы"}}']
    body = "".join("data: " + plugin.json.dumps({"choices": [{"delta": {"content": c}}]})
                   + "\n\n" for c in chunks) + "data: [DONE]\n"
    assert plugin._ai_response(_response(body)) == {"params": {"p1": "рефералы"}}


def test_ai_fallback_and_retry(monkeypatch):
    cfg = dict(ai_model="test", ai_url="https://example.test", ai_token_enc="test")
    monkeypatch.setattr(plugin, "_secret_box", lambda: type("Box", (), {"decrypt": str}))
    calls = []
    replies = iter([_response("unsupported", 400), _response('{"choices":[{"finish_reason":"length"}]}'),
                    _response(r'{"choices":[{"message":{"content":"{\"params\":{\"p1\":\"2\"}}"}}]}')])

    def post(url, json, **kwargs):
        calls.append(json.copy())
        return next(replies)

    monkeypatch.setattr(plugin.requests, "post", post)
    result = asyncio.run(plugin._prepare_request("ИИ, тип услуги", plugin._ask, cfg, "test", {}))
    assert result == {"params": {"p1": "2"}}
    assert ["response_format" in call for call in calls] == [True, False, False]
    assert "Предыдущий ответ" in calls[-1]["messages"][0]["content"]


def test_ai_persistent_invalid_response(monkeypatch):
    calls = []

    def invalid(**kwargs):
        calls.append(kwargs)
        return plugin._ai_response(_response("<html>private data</html>"))

    with pytest.raises(plugin._AIResponseError, match="ИИ, текст лота: API вернул HTML") as err:
        asyncio.run(plugin._prepare_request("ИИ, текст лота", invalid))
    assert "private data" not in str(err.value)
    assert len(calls) == 2


@pytest.mark.parametrize("initial, repairs", [
    ({"params": {"p1": "1"}}, ["ru", "en"]),
    ({"en": {"title": "Referrals", "desc": "Per unit"}}, ["ru"]),
    ({"title": "Рефералы", "description": "За штуку"}, ["en"]),
    ({"output_template": {"ru": {"title": ["Рефералы"], "desc": ["За штуку"]},
                          "en": {"title": "Referrals", "desc": "Per unit"}}}, []),
    ({"title_ru": "Рефералы", "description_ru": "За штуку",
      "title_en": "Referrals", "description_en": "Per unit"}, []),
    ({"title": {"ru": "Рефералы", "en": "Referrals"},
      "desc": {"ru": "За штуку", "en": "Per unit"}}, []),
])
def test_prepare_3815_complete_payload(monkeypatch, initial, repairs):
    from types import SimpleNamespace
    form = """<form class="form-offer-editor">
        <input name="fields[summary][ru]"><textarea name="fields[desc][ru]"></textarea>
        <input name="amount" type="number"><input name="price">
        <select name="fields[type]"><option value="1">Подписчики</option>
        <option value="2">Рефералы</option></select>
        <input name="fields[info]" required></form>"""
    cfg = dict(ai_sample="◆ Подписчики ◆\n【🔵】 За единицу")
    item = dict(service=3815, network="Telegram", name="Рефералы Telegram",
                min=10, max=2000, price="0.05")
    monkeypatch.setattr(plugin, "_nodes", lambda n: {"9": "Услуги Telegram"})
    account = SimpleNamespace(method=lambda *a, **kw: _response(form))
    monkeypatch.setattr(plugin, "_cardinal", SimpleNamespace(account=account))
    calls = []

    def ask(cfg, task, data):
        if "output_template" in data:
            assert "fields" not in data
            return initial
        if "fragments" in data:
            en = "английском" in task
            calls.append("en" if en else "ru")
            title, desc = ("Referrals", "Per unit") if en else ("Рефералы", "За штуку")
            return {k: title if k.startswith("title") else desc for k in data["fragments"]}
        if "title" in data:
            assert "Рефералы" in data["title"]
            return {"params": {"p1": "2"}}
        return {"params": {"p2": "Telegram"}}

    monkeypatch.setattr(plugin, "_ask", ask)
    payload = asyncio.run(plugin._prepare(cfg, item, asyncio.Lock()))
    assert calls == repairs
    assert payload["fields[summary][ru]"] == "◆ Рефералы ◆"
    assert payload["fields[summary][en]"] == "◆ Referrals ◆"
    assert payload["fields[desc][ru]"] == "【🔵】 За штуку\nМин. заказ — 10 шт."
    assert payload["fields[desc][en]"] == "【🔵】 Per unit\nMinimum order — 10 units."
    assert payload["fields[type]"] == "2"
    assert payload["fields[info]"] == "Telegram"
    assert payload["amount"] == "2000"


@pytest.mark.parametrize("mode", ["arrays", "formatted", "renumbered", "lines"])
def test_realistic_multislot_preview(monkeypatch, mode):
    from types import SimpleNamespace
    title = "█▆▄▂▁ ◆ TELEGRAM 🟦 | ПОДПИСЧИКИ 🔵 | [ БЕЗ ГАРАНТИИ ] 🟦 | АВТОНАКРУТКА 24/7 ◆ ▁▂▄▆█"
    desc = ("【🟦】 ◈ Информация об услуге\n\n「▸」 Макс. заказ: 100 000 шт.\n"
            "「◇」 Мин. заказ: 10 шт.\n「☆」 Гарантия: без гарантии")
    form = """<form class="form-offer-editor"><input name="fields[summary][ru]">
    <textarea name="fields[desc][ru]"></textarea><input name="amount"><input name="price">
    <select name="fields[type]"><option value="1">Подписчики</option>
    <option value="2">Рефералы</option></select></form>"""
    cfg = dict(ai_sample=title+"\n"+desc, ai_model="test", ai_url="https://example.test", ai_token_enc="test")
    item = dict(service=3815, network="Telegram", name="Рефералы Telegram",
                min=25, max=2000, price="0.05")
    monkeypatch.setattr(plugin, "_nodes", lambda n: {"9": "Услуги Telegram"})
    account = SimpleNamespace(method=lambda *a, **kw: _response(form))
    monkeypatch.setattr(plugin, "_cardinal", SimpleNamespace(account=account))
    monkeypatch.setattr(plugin, "_secret_box", lambda: type("Box", (), {"decrypt": str}))
    replies = {"ru": {"title": ["Telegram", "Рефералы", "Без гарантии", "Авто 24/7"],
                      "desc": ["Рефералы за штуку", "Макс", "Мин", "Гарантия отсутствует"]},
               "en": {"title": ["Telegram", "Referrals", "No warranty", "Auto 24/7"],
                      "desc": ["Referrals per unit", "Max", "Min", "No warranty"]}}
    calls = []

    def post(url, json, **kwargs):
        assert url == "https://example.test/chat/completions"
        user = json["messages"][1]["content"]
        calls.append(user)
        if "response_format" not in json:
            assert mode == "lines"
            lang = "en" if "английском" in json["messages"][0]["content"] else "ru"
            names = [line.split(":")[0] for line in user.splitlines()[1:] if line.strip()]
            values = replies[lang]["title"] + replies[lang]["desc"]
            content = "\n".join(f"{key}: {value}" for key, value in zip(names, values, strict=True))
        else:
            data = plugin.json.loads(user)
            if "output_template" not in data:
                assert "РЕФЕРАЛЫ" in data["title"]
                result = {"params": {"p1": "2"}}
            elif mode == "formatted":
                result = {lang: {"title": " | ".join(v["title"]), "description": "\n".join(v["desc"])}
                          for lang, v in replies.items()}
            elif mode == "renumbered":
                result = {lang: {k: {str(i): v for i, v in enumerate(values)} for k, values in group.items()}
                          for lang, group in replies.items()}
            else:
                result = replies if mode == "arrays" else {"ru": {"title": "", "desc": ""}}
            content = plugin.json.dumps(result)
        return _response(plugin.json.dumps({"choices": [{"message": {"content": content}}]}))

    monkeypatch.setattr(plugin.requests, "post", post)
    messages = []
    monkeypatch.setattr(plugin, "_bot", lambda: SimpleNamespace(send_message=lambda chat, text: messages.append(text)))
    monkeypatch.setattr(plugin, "_progress", "")
    lock = plugin.Lock()
    lock.acquire()
    monkeypatch.setattr(plugin, "_bulk_lock", lock)
    asyncio.run(plugin._check_one(1, cfg, item))
    assert not lock.locked()
    text = "".join(messages)
    assert "◆ TELEGRAM 🟦 | РЕФЕРАЛЫ 🔵" in text
    assert "◆ TELEGRAM 🟦 | REFERRALS 🔵" in text
    assert "Макс. заказ: 2 000 шт." in text and "Minimum order: 25 units" in text
    assert len(calls) == (4 if mode == "lines" else 2)


@pytest.mark.parametrize("options, expected", [
    (["Подписчики", "Рефералы", "Прочее"], "Рефералы"),
    (["Подписчики", "Другие услуги"], "Другие услуги"),
    (["Подписчики", "Просмотры"], None),
])
def test_type_after_ai_skip(monkeypatch, options, expected):
    calls = []

    async def skipped(*args):
        calls.append(True)
        return {"skip": True}

    monkeypatch.setattr(plugin, "_prepare_request", skipped)
    field = dict(name="fields[type]", label="Тип услуги",
                 options=[dict(label=k, value=k) for k in options])
    lot = {"fields[summary][ru]": "Рефералы", "fields[desc][ru]": "Старт по ссылке"}
    request = plugin._classify({}, {"name": "Telegram рефералы"}, "Telegram", {"p1": field}, lot)
    if expected:
        assert asyncio.run(request) == {"fields[type]": expected}
    else:
        with pytest.raises(plugin._NoServiceType):
            asyncio.run(request)
    assert len(calls) == 2


@pytest.mark.parametrize("response, confirmed", [({"offer_id": 55}, True), (None, False)])
def test_accepted_before_binding_and_recovery_without_repost(monkeypatch, response, confirmed):
    from types import SimpleNamespace
    from unittest.mock import Mock, AsyncMock
    titles = dict(ru="◆ Telegram 🟦 Рефералы", en="◆ Telegram 🟦 Referrals")
    payload = {"node_id": "9", "amount": "500", **{f"fields[summary][{k}]": v for k, v in titles.items()}}
    item = dict(service=3815, min=5)
    record = dict(marker=plugin.json.dumps(titles), node_id=9, service_id=3815)
    db = SimpleNamespace(fetchrow=AsyncMock(side_effect=[record, {"marker": "ok"}]), execute=AsyncMock())
    monkeypatch.setattr(plugin, "_db", lambda: db)
    monkeypatch.setattr(plugin, "_telegram_id", lambda: 1)
    save = Mock(return_value=response)
    monkeypatch.setattr(plugin, "_save_offer", save)
    lot = SimpleNamespace(id=55, description="Telegram Рефер…")
    inventory = AsyncMock(side_effect=[[], [], [lot]])
    monkeypatch.setattr(plugin, "_inventory", inventory)
    fields = SimpleNamespace(title_ru=titles["ru"], title_en="")
    account = SimpleNamespace(get_lot_fields=Mock(return_value=fields))
    monkeypatch.setattr(plugin, "_cardinal", SimpleNamespace(account=account))
    accepted, unresolved = set(), {}
    args = (set(), {}, asyncio.Lock(), unresolved, accepted)
    assert asyncio.run(plugin._publish_one(item, payload, None, *args)) == "на сверке"
    assert accepted == ({3815} if confirmed else set())
    pending, detail = unresolved[3815]
    assert ("FunPay принял" in detail) == confirmed
    assert asyncio.run(plugin._publish_one(item, None, pending, *args)) == "привязано"
    save.assert_called_once()
    assert db.fetchrow.call_args.args[4] == "55"


def test_no_binding_by_id_or_prefix_alone(monkeypatch):
    from types import SimpleNamespace
    titles = dict(ru="Telegram Рефералы 1", en="Telegram Referrals 1")
    record = dict(marker=plugin.json.dumps(titles), offer_hint=55, node_id=9, service_id=3815)
    lot = SimpleNamespace(id=55, description="Telegram Рефералы…")
    account = SimpleNamespace(get_lot_fields=lambda _: SimpleNamespace(title_ru="Telegram Рефералы 2", title_en=""))
    monkeypatch.setattr(plugin, "_cardinal", SimpleNamespace(account=account))
    assert not asyncio.run(plugin._bind_publication(record, [lot], check_details=True, new_ids={"55"}))


@pytest.mark.parametrize("name", ["Рефералы @pawsog_bot (PAWS)", "Рефералы для ботов указанных в описании S1"])
@pytest.mark.parametrize("more, expected", [
    ([], "Реклама"),
    (["Другое"], "Другое"),
    (["Запуски ботов", "Другое"], "Запуски ботов"),
    (["Рефералы", "Запуски ботов", "Другое"], "Рефералы"),
])
@pytest.mark.parametrize("reply", [{"skip": True}, {"params": {"p1": "Подписчики"}},
                                    {"params": {"p1": "Реклама"}}])
def test_bot_referral_priority(monkeypatch, name, more, expected, reply):
    labels = ["Реакции", "Просмотры", "Подписчики", "Репосты", "Комментарии",
              "Голоса", "Реклама", "Дизайн", "Буст"] + more
    field = dict(name="fields[type]", label="Тип услуги",
                 options=[dict(label=k, value=str(i)) for i, k in enumerate(labels)])
    lot = {"fields[summary][ru]": name, "fields[desc][ru]": "Рефералы"}
    monkeypatch.setattr(plugin, "_ask", lambda *args: reply)
    result = asyncio.run(plugin._classify({}, {"name": name}, "Telegram", {"p1": field}, lot))
    assert result["fields[type]"] == str(labels.index(expected))


def test_ads_are_not_default_for_unrelated_referrals():
    field = {"options": [{"label": "Реклама", "value": "ads"}]}
    with pytest.raises(plugin._NoServiceType):
        plugin._fallback_type(field, {"name": "Рефералы сайта"}, True)


@pytest.mark.parametrize("service, warranty, slogan", [
    ("Рефералы @pawsog_bot (PAWS)", "Без гарантии", "Автонакрутка 24/7"),
    ("Рефералы для ботов указанных в описании S1", "Без гарантии", "Автонакрутка 24/7"),
    ("Referrals for bots listed in the description S1", "No guarantee", "Automatic delivery 24/7"),
    ("Рефералы @pawsog_bot " + "дополнительные условия " * 7, "Без гарантии", "24/7"),
])
def test_fit_real_titles(service, warranty, slogan):
    layout = plugin._template("█▆▄▂▁ ◆ TELEGRAM 🟦 | ПОДПИСЧИКИ 🔵 | [ БЕЗ ГАРАНТИИ ] 🟦 | АВТОНАКРУТКА 24/7 ◆ ▁▂▄▆█")
    values = dict(zip(layout[1], ["Telegram", service, warranty, slogan], strict=True))
    original = plugin._render(layout, values)
    assert plugin._title_length(original) > 100
    result = plugin._fit_title(original, layout, values, 100, "Telegram")
    assert plugin._title_length(result) <= 100
    assert service.split()[0].upper() in result
    if "@" in service:
        assert "@PAWSOG_BOT" in result
    if "S1" in service:
        assert "S1" in result
    assert result.count("[") == result.count("]")


def test_short_title_stays_exactly_as_rendered():
    layout = plugin._template("◆ TELEGRAM 🟦 | ПОДПИСЧИКИ ◆")
    rendered = plugin._render(layout, layout[1])
    assert plugin._fit_title(rendered, layout, layout[1], 100, "Telegram") == rendered
