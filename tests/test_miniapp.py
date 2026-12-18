import asyncio
import hmac
import json
import time
from types import SimpleNamespace as NS
from urllib.parse import urlencode
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from bot import AUTO_SMM_PLUGIN_UUID, STATUS_PLUGIN_UUID, RuntimeManager, SecretBox
from miniapp_controls import ControlError
from miniapp_server import Dashboard, SETTINGS, telegram_identity


def signed(secret, uid=13, age=0):
    fields = {"user": json.dumps({"id": uid}), "auth_date": str(int(time.time()) - age)}
    text = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    return urlencode(dict(fields, hash=hmac.digest(secret, text.encode(), "sha256").hex()))


def test_signature_and_expiry():
    secret = b"example"
    valid = signed(secret)
    assert telegram_identity(valid, secret)["id"] == 13
    for invalid in [valid + "&user=a", signed(secret, age=3700), signed(b"other"), ""]:
        with pytest.raises(ValueError):
            telegram_identity(invalid, secret)


def dashboard():
    row = dict.fromkeys(SETTINGS, False)
    row.update(autoreply_work_start=0, autoreply_work_end=24, autoreply_delay_seconds=1,
               autoreply_cooldown_minutes=10, autoreply_text="Hello")
    db = AsyncMock()
    db.get_user.return_value = row
    db.list_plugins.return_value = []
    db.list_marketplace_accounts.return_value = [{"label": "Shop", "id": 9}]
    db.fetch.return_value = []
    db.fetchrow.return_value = {"api_base_url": "https://example.org", "api_token_enc": None}
    db.get_plugin_setting.return_value = "Доступен"
    db.set_flag.side_effect = lambda uid, key, value: row.update({key: value})
    db.set_autoreply_text.side_effect = lambda uid, value: row.update(autoreply_text=value)
    manager = RuntimeManager(Mock(), db, SecretBox("test"))
    account = Mock(id=8, username="Shop", total_balance=40, currency=NS(name="RUB"), active_sales=1)
    account.get_sales.return_value = (None, [], None, None)
    account.get_user.return_value.get_lots.return_value = []
    chat = NS(id=91, name="Alice", last_message_text="Hello", unread=True, node_msg_id=7)
    account.get_chats.return_value = {91: chat}
    account.get_chat_by_id.side_effect = lambda x: chat if x == 91 else None
    account.get_chat_history.return_value = [
        NS(id=7, author_id=1, author="Alice", text="<test>", image_link=None)
    ]
    account.send_message.return_value = NS(id=8, author_id=8, author="Shop", text="ok", image_link=None)
    runtime = NS(telegram_id=13, account_key=9, account=account, runner=None)
    manager.runtimes[13] = runtime
    manager.funpay_account_runtimes[9] = runtime
    return Dashboard("test", db, manager), runtime


def test_api_is_scoped_to_user_account_and_known_chats():
    async def run():
        dash, runtime = dashboard()

        async def post(action, uid=13, account="9", **body):
            request = make_mocked_request("POST", "/", headers={"Authorization": "tma " + signed(dash.secret, uid)},
                                          match_info={"action": action})
            request.json = AsyncMock(return_value=dict(body, account=account))
            return await dash.api(request)

        assert (await post("chats", uid=12)).status == 409
        assert (await post("send", chat="91", text="ok", account="8")).status == 409
        assert (await post("send", chat="92", text="ok")).status == 400
        assert (await post("send", chat="91", text=" ")).status == 400
        runtime.account.send_message.assert_not_called()
        assert (await post("chats")).status == 200
        assert json.loads((await post("history", chat="91")).text)["messages"][0]["text"] == "<test>"
        assert (await post("send", chat="91", text="ok")).status == 200
        runtime.account.send_message.assert_called_once_with(91, "ok", "Alice")
        assert (await post("settings", name="golden_key_enc", value=True)).status == 400
        assert (await post("settings", name="keep_online_enabled", value="yes")).status == 400
        assert (await post("settings", name="keep_online_enabled", value=True)).status == 200
        assert runtime.keep_online_enabled
        dash.db.set_flag.assert_awaited_once_with(13, "keep_online_enabled", True)
    asyncio.run(run())


def test_menu_fsm_persists_text_and_rejects_replayed_steps():
    async def run():
        dash, rt = dashboard()
        menu = dash.controls.menu
        start = await menu(13, rt, {"tool": "autoreply"})
        click = {"step": start["step"], "button": 1}
        for uid, runtime, payload in [(14, rt, click), (13, object(), click),
                                     (13, rt, dict(click, button=300)), (13, rt, {"tool": "refund_do:X"})]:
            with pytest.raises(ControlError):
                await menu(uid, runtime, payload)
        prompt = await menu(13, rt, click)
        assert prompt["prompt"]
        value = {"step": prompt["step"], "text": "Добрый день!"}
        result = await menu(13, rt, value)
        assert not result["prompt"]
        assert "Добрый день!" in result["blocks"][-1]["text"]
        with pytest.raises(ControlError):
            await menu(13, rt, value)
        dash.db.set_autoreply_text.assert_awaited_once_with(13, "Добрый день!")
    asyncio.run(run())


def test_installed_plugin_settings_use_real_handlers_and_isolated_drafts(tmp_path):
    async def run():
        dash, rt = dashboard()
        manager = dash.manager.plugins
        manager.root = tmp_path
        active = await manager.load_runtime(13, rt)
        menu = dash.controls.menu
        for uuid in (STATUS_PLUGIN_UUID, AUTO_SMM_PLUGIN_UUID):
            await dash.controls.manage(13, rt, {"action": "install", "uuid": uuid})
            plugin = active.plugins[uuid]
            assert plugin.enabled
            module = plugin.module
            module._pending_input = ("base", None)
            start = await menu(13, rt, {"tool": "plugin", "uuid": uuid})
            assert start["blocks"][0]["rows"]
            button = 0
            if uuid == AUTO_SMM_PLUGIN_UUID:
                button = next(b["id"] for row in start["blocks"][0]["rows"] for b in row
                              if "API-токен" in b["label"])
            prompt = await menu(13, rt, {"step": start["step"], "button": button})
            assert prompt["prompt"]
            assert prompt["input_kind"] == ("secret" if uuid == AUTO_SMM_PLUGIN_UUID else "text")
            result = await menu(13, rt, {"step": prompt["step"], "text": "test-secret-value"})
            assert module._pending_input == ("base", None)
            if uuid == STATUS_PLUGIN_UUID:
                assert result["input_kind"] is None
                dash.db.set_plugin_setting.assert_awaited_once_with(13, uuid, "status_text", "test-secret-value")
            else:
                assert "test-secret-value" not in str(result)
                updates = [args for args, _ in dash.db.execute.call_args_list if "UPDATE autosmm_settings" in args[0]]
                assert len(updates) == 1
                assert dash.manager.secrets.decrypt(updates[0][2]) == "test-secret-value"
            await dash.controls.manage(13, rt, {"action": "enable", "uuid": uuid, "value": False})
            with pytest.raises(ControlError):
                await menu(13, rt, {"tool": "plugin", "uuid": uuid})
        dash.manager.bot.send_message.assert_not_called()
    asyncio.run(run())


def test_lot_changes_are_scoped_and_do_not_disclose_stock():
    from FunPayAPI.types import LotFields
    from miniapp_server import edit_lot
    account = Mock()
    lot = NS(id=5, subcategory=NS(type=NS(name="COMMON")))
    account.get_user.return_value.get_lots.return_value = [lot]
    fields = LotFields(5, {"active": "on", "price": "120", "auto_delivery": "on",
                           "secrets": "secret", "fields[summary][ru]": "Test"})
    account.get_lot_fields.return_value = fields
    result = edit_lot(account, 5, {})
    assert "secret" not in str(result) and "amount" not in result["values"]
    args = {"original": result["values"], "currency": result["currency"]}
    for changes in ({"amount": 1}, {"secrets": "x"}, {"price": -1}, {"active": "no"}):
        with pytest.raises(ControlError):
            edit_lot(account, 5, dict(args, changes=changes))
    with pytest.raises(ControlError):
        edit_lot(account, 6, {})
    account.save_lot.assert_not_called()
    edit_lot(account, 5, dict(args, changes={"price": 125.5, "active": False}))
    assert not fields.active and fields.price == 125.5 and fields.secrets == ["secret"]
    with pytest.raises(ControlError):
        edit_lot(account, 5, dict(args, changes={"price": 100}))
    account.save_lot.assert_called_once_with(fields)


def test_enabled_after_restart_registers_plugin_menu_once(tmp_path):
    async def run():
        dash, rt = dashboard()
        manager = dash.manager.plugins
        manager.root = tmp_path
        from bot import READY_PLUGIN_BY_UUID, ready_plugin_source
        spec = READY_PLUGIN_BY_UUID[AUTO_SMM_PLUGIN_UUID]
        dash.db.list_plugins.return_value = [{
            "filename": spec.filename, "uuid": spec.uuid,
            "source": ready_plugin_source(spec), "enabled": False
        }]
        active = await manager.load_runtime(13, rt)
        facade = active.adapter.telegram.bot
        assert not facade.callback_handlers
        for expected in [True, False, True]:
            assert await manager.toggle(13, spec.uuid) is expected
            assert len(facade.callback_handlers) == 1
        result = await dash.controls.menu(13, rt, {"tool": "plugin", "uuid": spec.uuid})
        assert "AutoSmm" in result["blocks"][0]["text"]
    asyncio.run(run())


def test_market_loads_partial_sales_independently():
    from FunPayAPI.account import Account
    from miniapp_server import load_market_data
    page = """<html><body><div class="user-link-name">Seller</div><h1>Мои продажи</h1>
    <select name="game"><option value="1">Old category</option></select>
    <a class="tc-item"><div class="tc-order">#AB123456</div>
      <div class="order-desc"><div>Услуга</div><div class="text-muted">Категория</div></div>
      <div class="tc-price">1 250,50<span>₽</span></div>
      <div class="media-user-name"><span data-href="/users/123">Buyer</span></div>
      <div class="tc-date-time">Сегодня, 14:25</div>
    </a><a class="tc-item">broken</a>
    <input type="hidden" name="continue" value="ABC123"></body></html>"""
    account = Account.__new__(Account)
    account._Account__initiated = True
    account._Account__default_locale = "ru"
    account._Account__locale = "ru"
    account.id = 42
    account.csrf_token = "test"
    account.method = Mock(return_value=NS(content=page.encode()))
    account.get_user = Mock(side_effect=TimeoutError)
    result = load_market_data(NS(account=account), "orders")
    account.get_user.assert_not_called()
    assert result["orders_skipped"] == 1
    assert result["orders"][0]["price"] == 1250.5
    assert result["orders"][0]["date"].endswith("14:25:00+03:00")
    assert result["next_cursor"] == "ABC123"


def test_chat_time_and_image():
    from bs4 import BeautifulSoup
    from FunPayAPI.account import _message_time
    from miniapp_server import message_data
    stamp = _message_time({}, BeautifulSoup('<span class="chat-msg-date">вчера, 9:17</span>', "lxml"))
    msg = NS(id=91, author_id=1, author="Anna", image_link="/file/chat/123.jpg", text=None, sent_at=stamp)
    assert message_data(msg, 1)["time"] == "09:17"
    assert message_data(msg, 1)["image"] == "https://funpay.com/file/chat/123.jpg"
    msg.sent_at = "2026-01-01T10:35:12Z"
    msg.image_link = None
    msg.text = "https://funpaycdn.com/photo.jpg"
    result = message_data(msg, 1)
    assert result["time"] == "13:35" and result["image"] == msg.text and not result["text"]
    msg.text = "https://funpay.com.example.org/test.jpg"
    assert message_data(msg, 1)["image"] is None
    msg.sent_at = None
    assert message_data(msg, 1)["time"] is None


def test_order_cache_retries_after_failure_and_keeps_lots_separate():
    async def run():
        dash, rt = dashboard()
        rt.account.get_sales.side_effect = [TimeoutError, (None, [], "ru", {})]
        assert (await dash.market_data(rt, "orders"))["orders"] is None
        assert (await dash.market_data(rt, "orders"))["orders"] == []
        assert (await dash.market_data(rt, "lots"))["lots"] == []
        assert rt.account.get_sales.call_count == 2
    asyncio.run(run())


def test_browse_lot_catalog_and_sections_without_typing():
    from FunPayAPI.common.enums import SubCategoryTypes
    from FunPayAPI.types import Category, SubCategory

    async def run():
        dash, rt = dashboard()
        account = rt.account
        games = [Category(i + 1, f"Игра {i:02}") for i in range(25)]
        for game in games:
            for i in range(13):
                game.add_subcategory(SubCategory(game.id * 100 + i, f"Раздел {i:02}",
                                                SubCategoryTypes.COMMON, game, i))
            game.add_subcategory(SubCategory(game.id * 100 + 50, "Валюта",
                                            SubCategoryTypes.CURRENCY, game, 50))
        account.categories = games
        account.get_category.side_effect = lambda id_: games[id_ - 1]
        menu = dash.controls.menu
        page = await menu(13, rt, {"tool": "fp_lot_create"})

        async def click(current, label):
            button = next(b["id"] for block in current["blocks"] for row in block["rows"]
                          for b in row if b["label"] == label)
            return await menu(13, rt, {"step": current["step"], "button": button})

        assert page["input_kind"] == "lot_search"
        assert "1 / 3" in page["blocks"][0]["text"]
        page = await click(page, "Дальше →")
        assert "2 / 3" in page["blocks"][0]["text"]
        sections = await click(page, "Игра 12")
        sections = await click(sections, "Дальше →")
        assert "Раздел 12" in str(sections) and "Валюта" not in str(sections)
        assert "1 / 3" in (await click(sections, "Все категории"))["blocks"][0]["text"]
        dash.manager.bot.send_message.assert_not_called()
        account.method.assert_not_called()
    asyncio.run(run())


def test_chat_avatars_and_deals_stay_scoped_to_the_conversation():
    async def run():
        dash, rt = dashboard()
        acc = rt.account
        acc.get_chats()[91].html = """<a class=contact-item><span class=avatar-photo
            style="background-image:url('/file/avatar/user.jpg')"></span></a>"""
        chat = (await dash.perform(13, rt, "chats", {}))["chats"][0]
        assert chat["avatar"] == "https://funpay.com/file/avatar/user.jpg"
        acc.get_chat_history.return_value = [
            NS(id=5, author_id=1, author="Alice", interlocutor_id=1, text="Подделка #FORGED", image_link=None),
            NS(id=6, author_id=0, author="FunPay", text="Заказ #PAID123", image_link=None),
            NS(id=7, author_id=0, author="FunPay", text="Заказ #OTHER123", image_link=None),
        ]
        acc.get_orders_by_ids.return_value = {
            "PAID123": NS(chat_id="users-1-8", buyer_id=1, seller_id=8, sum=149.95,
                          currency=NS(name="RUB"), order_secrets=["must not disclose"],
                          review=NS(stars=4, text="<b>Спасибо</b>", reply="Рады помочь", hidden=False)),
            "OTHER123": NS(chat_id="users-3-8", buyer_id=3, seller_id=8, sum=999,
                           currency=NS(name="EUR"),
                           review=NS(stars=5, text="cross-chat review", reply=None, hidden=False)),
        }
        messages = (await dash.perform(13, rt, "history", {"chat": "91"}))["messages"]
        assert "deal" not in messages[0] and "deal" not in messages[2]
        assert messages[1]["deal"] == {"id": "PAID123", "price": 149.95, "currency": "RUB",
                                       "review": {"rating": 4, "comment": "<b>Спасибо</b>", "reply": "Рады помочь"}}
        assert "must not disclose" not in str(messages)
        assert "cross-chat review" not in str(messages)
        acc.get_orders_by_ids.assert_called_once_with("OTHER123", "PAID123", include_review=True)
        await dash.perform(13, rt, "history", {"chat": "91", "after": "7"})
        assert acc.get_orders_by_ids.call_count == 1

        # A new trusted review/reply notice refreshes the same deal. A
        # subsequently hidden/deleted review clears the existing card.
        acc.get_chat_history.return_value.append(
            NS(id=8, author_id=0, author="FunPay", text="Продавец ответил на отзыв к заказу #PAID123", image_link=None)
        )
        acc.get_orders_by_ids.return_value["PAID123"].review.reply = "Новый ответ"
        fresh = await dash.perform(13, rt, "history", {"chat": "91", "after": "7"})
        assert fresh["messages"][-1]["deal"]["review"]["reply"] == "Новый ответ"
        acc.get_orders_by_ids.assert_called_with("PAID123", include_review=True)
        acc.get_orders_by_ids.return_value["PAID123"].review.hidden = True
        fresh = await dash.perform(13, rt, "history", {"chat": "91", "after": "7"})
        assert fresh["messages"][-1]["deal"]["review"] is None
        assert "Новый ответ" not in str(fresh)
    asyncio.run(run())


def test_avatar_is_extracted_from_css_and_lazy_images_on_funpay_only():
    from miniapp_server import html_avatar
    assert html_avatar('<img class="avatar" data-src="//s.funpaycdn.com/u.png">') == "https://s.funpaycdn.com/u.png"
    assert html_avatar('<div class="avatar-photo" style="background:url(https://evil.example/x.png)"></div>') is None
    assert html_avatar('<img src="/file/chat/123.png">') is None


def test_lot_editor_without_optional_fee_table_can_edit_name_and_description():
    from FunPayAPI.account import Account
    from FunPayAPI.common.enums import Currency
    from miniapp_server import edit_lot

    html = """<form class="form-offer-editor">
      <input name="fields[summary][ru]" value="Старое название">
      <textarea name="fields[desc][ru]">Старое описание</textarea>
      <input name="price" value="140"><input name="node_id" value="27">
      <input type=checkbox name=active checked><input type=checkbox name=auto_delivery value=on>
      <input value="ignore unnamed"><textarea>ignore unnamed</textarea>
    </form>"""
    account = Account.__new__(Account)
    account._Account__initiated = True
    account.id = 42
    account.currency = Currency.RUB
    account.csrf_token = "test"
    account.get_subcategory = Mock(return_value=None)
    account.method = Mock(return_value=NS(content=html.encode()))
    account.get_user = Mock(return_value=NS(get_lots=lambda: [NS(id=5, subcategory=NS(type=NS(name="COMMON")))]))
    account.save_lot = Mock()
    first = edit_lot(account, 5, {})
    assert first["values"]["title_ru"] == "Старое название"
    assert first["values"]["description_ru"] == "Старое описание"
    assert first["values"]["title_en"] == ""
    edit_lot(account, 5, {"original": first["values"], "currency": first["currency"],
                         "changes": {"title_ru": "Новое название", "description_ru": "Новое описание"}})
    fields = account.save_lot.call_args.args[0].renew_fields().fields
    assert fields["fields[summary][ru]"] == "Новое название"
    assert fields["fields[desc][ru]"] == "Новое описание"
    assert fields["auto_delivery"] == ""


def test_public_avatar_fallback_runs_only_for_a_known_chat_peer_and_is_cached(monkeypatch):
    import miniapp_server
    monkeypatch.setattr(miniapp_server, "public_profile_avatar",
                        Mock(return_value="https://sfunpay.com/s/avatar/xy/person.jpg"))

    async def run():
        dash, rt = dashboard()
        account = rt.account
        account.get_chats()[91].html = '<div class="avatar-photo" style="background:url(/img/layout/avatar.png)"></div>'
        original = "https://funpay.com/img/layout/avatar.png"
        assert (await dash.perform(13, rt, "chats", {}))["chats"][0]["avatar"] == original
        with pytest.raises(ControlError):
            await dash.perform(13, rt, "history", {"chat": "92", "peer": "123"})
        assert (await dash.perform(13, rt, "history", {"chat": "91", "peer": "123"}))["avatar"] == original
        miniapp_server.public_profile_avatar.assert_not_called()
        account.get_chat_history.return_value[0].interlocutor_id = 1
        data = await dash.perform(13, rt, "history", {"chat": "91", "peer": "123"})
        assert data["avatar"] == "https://sfunpay.com/s/avatar/xy/person.jpg"
        assert (await dash.perform(13, rt, "chats", {}))["chats"][0]["avatar"] == data["avatar"]
        await dash.perform(13, rt, "history", {"chat": "91"})
        miniapp_server.public_profile_avatar.assert_called_once_with(1)
    asyncio.run(run())


def test_shared_api_permissions_session_and_account_isolation(monkeypatch):
    from miniapp_server import sharing
    from FunPayAPI.common.enums import Currency

    async def run():
        dash, owner = dashboard()
        guest_id = 70
        ident = "a" * 24
        access = dict(id=ident, account_id=9, owner_id=13, label="Shared shop",
                      permissions=["orders", "chats", "lots"])
        is_active = True

        async def grant(db, uid, key):
            return access.copy() if is_active and (uid, key) == (guest_id, ident) else None

        monkeypatch.setattr(sharing, "grant", grant)

        async def post(action, *, uid=guest_id, share=ident, query="", **body):
            req = make_mocked_request("POST", "/miniapp/api/shared/" + action + query,
                                      headers={"Authorization": "tma " + signed(dash.secret, uid)},
                                      match_info={"action": action})
            req.json = AsyncMock(return_value=dict(body, guest=share, account="88"))
            return await dash.shared_api(req)

        assert (await post("snapshot", uid=71)).status == 403
        assert (await post("snapshot", share="b" * 24)).status == 403
        snap = json.loads((await post("snapshot", query="?fast=1")).text)
        assert snap["account"]["key"] == ident and snap["account"]["balance"] is None
        assert snap["account"]["active_sales"] == 1 and snap["settings"] == {}
        assert "accounts" not in snap
        assert (await post("chats")).status == 200
        owner.account.get_chat_history.return_value.append(
            NS(id=7, author_id=0, author="FunPay", text="Заказ #TEST1", image_link=None)
        )
        owner.account.get_orders_by_ids.return_value = {
            "TEST1": NS(chat_id=91, seller_id=8, buyer_id=5, sum=20, currency=Currency.RUB,
                        review=NS(stars=5, text="buyer comment", reply="seller reply", hidden=False))
        }
        history = await post("history", chat="91")
        assert history.status == 200
        assert json.loads(history.text)["messages"][-1]["deal"]["review"]["reply"] == "seller reply"
        access["permissions"].remove("orders")
        history = await post("history", chat="91")
        assert history.status == 200
        assert "review" not in history.text and "seller reply" not in history.text
        owner.account.get_orders_by_ids.assert_called_once()
        access["permissions"].append("orders")
        for action in ("send", "image", "lot", "raise", "settings", "access", "switch", "plugins"):
            assert (await post(action, chat="91", lot="3", confirm=True)).status == 403
        owner.account.send_message.assert_not_called()
        assert (await post("menu", tool="autoreply")).status == 400
        assert (await post("menu", tool="fp_lot_create")).status == 400

        order = NS(id="TEST1", buyer_id=5, seller_id=8, buyer_username="Buyer",
                   seller_username="Seller", status=__import__("FunPayAPI").types.OrderStatuses.PAID,
                   title="Demo", amount=1, sum=20, currency=Currency.RUB, chat_id=91,
                   server=None, side=None, player=None)
        owner.account.get_order.return_value = order
        result = json.loads((await post("menu", tool="order", id="TEST1")).text)
        assert "Сумма: 20" in str(result) and "Вернуть деньги" not in str(result)
        assert "Ответить" not in str(result)

        access["permissions"] += ["balance", "refunds", "reply"]
        snap = json.loads((await post("snapshot", query="?fast=1")).text)
        assert snap["account"]["balance"] == 40
        result = json.loads((await post("menu", tool="order", id="TEST1")).text)
        button = next(b["id"] for block in result["blocks"] for row in block["rows"]
                      for b in row if "Вернуть деньги" in b["label"])
        confirm = json.loads((await post("menu", step=result["step"], button=button)).text)
        button = next(b["id"] for block in confirm["blocks"] for row in block["rows"]
                      for b in row if "Да, вернуть деньги" in b["label"])
        assert (await post("menu", step=confirm["step"], button=button)).status == 200
        owner.account.refund.assert_called_once_with("TEST1")
        assert (await post("send", chat="91", text="test")).status == 200
        owner.account.send_message.assert_called_once_with(91, "test", "Alice")

        is_active = False
        assert (await post("snapshot")).status == 403
        assert (await post("menu", step=confirm["step"], button=button)).status == 403
        owner.account.refund.assert_called_once()
    asyncio.run(run())


def test_owner_issues_scoped_invite_without_storing_plaintext(monkeypatch):
    from datetime import datetime, timezone
    from miniapp_server import sharing

    async def run():
        dash, rt = dashboard()
        dash.manager.bot.me = AsyncMock(return_value=NS(username="Example_test_bot"))
        dash.db.fetchrow.return_value = {"invite_until": datetime.now(timezone.utc)}
        dash.db.fetch.return_value = []
        response = await dash.perform(13, rt, "access", {"operation": "create", "permissions": ["reply"], "target": "70"})
        link = response["link"]
        assert link.startswith("https://t.me/Example_test_bot?start=fpview_")
        token = link.split("fpview_")[1]
        assert sharing.INVITE.fullmatch(token)
        assert len("fpview_" + token) <= 64
        sql, account_id, owner_id, ident, encoded, perms, target_id = dash.db.fetchrow.call_args.args
        assert account_id == 9 and owner_id == 13 and "a.telegram_id=$2" in sql
        assert encoded == sharing.hash_token(token) and token not in str(dash.db.mock_calls)
        assert perms == ["chats", "reply"] and target_id == 70
        with pytest.raises(ControlError):
            await dash.perform(13, rt, "access", {"operation": "create", "permissions": ["plugins"]})
        await sharing.redeem(dash.db, 70, token, "  Анна  \u202e ")
        sql, guest, hashed, name = dash.db.fetchrow.call_args.args
        assert guest == 70 and hashed == encoded and "token_hash=NULL" in sql and "g.guest_id IS NULL" in sql
        assert name == "Анна" and "guest_name=$3" in sql
        await sharing.update_guest_name(dash.db, 70, 9, "a" * 24, " Аня   ")
        sql, *args = dash.db.execute.call_args.args
        assert args == [70, 9, "a" * 24, "Аня"]
        assert "checked.account_id=a.id" in sql and "checked.guest_id=$1" in sql and "checked.id=$3" in sql
    asyncio.run(run())


def test_miniapp_delivery_paginates_binds_stock_to_lot_and_does_not_disclose_it():
    from FunPayAPI.common.enums import SubCategoryTypes

    async def run():
        dash, rt = dashboard()
        subtype = NS(type=SubCategoryTypes.COMMON)
        lots = [NS(id=i, description=f"Лот {i}", subcategory=subtype) for i in range(1, 44)]
        rt.account.get_user.return_value.get_lots.side_effect = lambda: list(lots)
        existing = dict(id=19, lot_id=43, lot_title="Лот 43", response="Ваш товар: $product",
                        enabled=False, products=["EXISTING-STOCK-SECRET"],
                        disable_auto_restore=False, disable_auto_disable=False)
        foreign = dict(existing, id=91, lot_id=900, lot_title="Другой аккаунт")
        dash.db.list_delivery_rules.return_value = [existing, foreign]
        dash.db.get_delivery_rule.side_effect = lambda uid, key: {19: existing, 91: foreign}.get(key) if uid == 13 else None

        def add(uid, key, items):
            assert (uid, key) == (13, 19)
            existing["products"].extend(items)

        dash.db.add_delivery_products.side_effect = add
        dash.db.save_delivery_rule.return_value = existing

        async def post(payload, ok=True):
            req = make_mocked_request("POST", "/miniapp/api/menu",
                                      headers={"Authorization": "tma " + signed(dash.secret)},
                                      match_info={"action": "menu"})
            req.json = AsyncMock(return_value=dict(account="9", **payload))
            response = await dash.api(req)
            assert response.status == (200 if ok else 400), response.text
            assert "STOCK-SECRET" not in response.text
            return json.loads(response.text)

        async def click(menu, label):
            item = next(item for block in menu["blocks"] for row in block["rows"]
                        for item in row if label in item["label"])
            return await post({"step": menu["step"], "button": item["id"]})

        menu = await post({"tool": "delivery"})
        assert "Другой аккаунт" not in str(menu)
        picker = await click(menu, "Добавить из лотов")
        picker = await click(picker, "Дальше")
        selection = await click(picker, "#43")
        assert selection["input_kind"] == "delivery_template" and "Лот 43" in str(selection)
        rule = await post({"step": selection["step"], "text": "Ваш товар: $product"})
        dash.db.save_delivery_rule.assert_awaited_once_with(13, 43, "Лот 43", "Ваш товар: $product")
        edit = await click(rule, "Изменить шаблон")
        assert edit["input_value"] == "Ваш товар: $product"
        rule = await post({"step": edit["step"], "text": "Ваш товар: $product"})
        stock = await click(rule, "Добавить товары")
        assert stock["input_kind"] == "private-multiline" and "#43" in str(stock) and "input_value" not in stock
        result = await post({"step": stock["step"], "text": "NEW-STOCK-SECRET\nДругой"})
        dash.db.add_delivery_products.assert_awaited_once_with(13, 19, ["NEW-STOCK-SECRET", "Другой"])
        stock = await click(result, "Добавить товары")
        lots.pop()
        await post({"step": stock["step"], "text": "STALE-STOCK-SECRET"}, ok=False)
        dash.db.add_delivery_products.assert_awaited_once()
    asyncio.run(run())


def test_miniapp_review_settings_edit_all_ratings_and_preview_without_sending():
    async def run():
        dash, rt = dashboard()
        data = await dash.db.get_user(13)
        for star in range(1, 6):
            data[f"review_reply_{star}"] = f"Шаблон {star}"

        def save(uid, star, template):
            assert uid == 13
            data[f"review_reply_{star}"] = template

        dash.db.set_review_reply.side_effect = save

        async def click(menu, label):
            item = next(item for block in menu["blocks"] for row in block["rows"]
                        for item in row if item["label"] == label)
            return await dash.controls.menu(13, rt, {"step": menu["step"], "button": item["id"]})

        current = await dash.controls.menu(13, rt, {"tool": "review_replies"})
        for star in range(1, 6):
            prompt = await click(current, f"{'⭐' * star} {star}")
            assert prompt["input_kind"] == "review_template" and prompt["input_value"] == f"Шаблон {star}"
            if star == 1:
                prompt = await dash.controls.menu(13, rt, {"step": prompt["step"], "text": "x" * 1000})
                assert prompt["prompt"] and dash.db.set_review_reply.await_count == 0
            current = await dash.controls.menu(13, rt, {"step": prompt["step"], "text": f"Ответ {star}: $stars"})
        assert dash.db.set_review_reply.await_count == 5
        preview_selector = await click(current, "🧪 Проверить шаблон")
        preview = await click(preview_selector, "⭐⭐⭐⭐⭐ 5")
        assert "Ответ 5: 5" in str(preview)
        rt.account.send_review.assert_not_called()
        with pytest.raises(ControlError, match="владельцу"):
            await dash.controls.menu(70, rt, {"tool": "review_replies"}, ("a" * 24, frozenset({"orders", "chats"})))
    asyncio.run(run())


def test_quick_replies_owner_only_and_scoped_to_active_account():
    async def run():
        dash, rt = dashboard()
        ident = "a" * 24
        dash.db.fetch.return_value = [{"id": ident, "title": "Номер заказа", "body": "Пришлите номер заказа."}]
        dash.db.fetchrow.return_value = {"id": ident}

        async def post(uid=13, account="9", **fields):
            req = make_mocked_request("POST", "/miniapp/api/quick-replies",
                                      headers={"Authorization": "tma " + signed(dash.secret, uid)},
                                      match_info={"action": "quick-replies"})
            req.json = AsyncMock(return_value={**fields, "account": account})
            return await dash.api(req)

        assert (await post(uid=70, operation="list")).status == 409
        assert (await post(account="8", operation="list")).status == 409
        assert (await post(operation="save", title="x", text=" ")).status == 400
        assert (await post(operation="save", title="x", text="y" * 1201)).status == 400
        assert (await post(operation="delete", id="not-a-template")).status == 400
        dash.db.fetchrow.assert_not_awaited()
        result = await post(operation="save", title=" Номер  заказа ", text=" Пришлите номер заказа. ")
        assert result.status == 200 and json.loads(result.text)["templates"][0]["id"] == ident
        sql, account_id, owner_id, template_id, title, text, limit = dash.db.fetchrow.call_args.args
        assert (account_id, owner_id, title, text, limit) == (9, 13, "Номер заказа", "Пришлите номер заказа.", 24)
        assert len(template_id) == 24 and "a.telegram_id=$2" in sql
        assert (await post(operation="save", id=ident, title="Новый", text="Текст")).status == 200
        assert (await post(operation="delete", id=ident)).status == 200
        assert dash.db.fetchrow.call_args.args[1:] == (9, 13, ident)
        rt.account.send_message.assert_not_called()

    asyncio.run(run())


def test_confirmation_queue_filters_paging_and_exact_48h_boundary():
    from datetime import datetime, timedelta, timezone
    from FunPayAPI.common.enums import Currency, OrderStatuses
    from miniapp_server import load_confirmation_orders, waiting_for_confirmation

    now = datetime.now(timezone.utc)
    assert not waiting_for_confirmation(now-timedelta(hours=48), now=now)
    assert waiting_for_confirmation(now-timedelta(hours=48, seconds=1), now=now)
    assert not waiting_for_confirmation(now+timedelta(days=8), now=now)

    def order(ident, status, age):
        return NS(id=ident, status=status, date=now-timedelta(hours=age), description="Лот", buyer_username="buyer",
                  subcategory_name="Раздел", price=100, currency=Currency.RUB)

    _, rt = dashboard()
    rt.account.get_sales.return_value = ("NEXT", [
        order("FP123A", OrderStatuses.PAID, 49), order("FP123B", OrderStatuses.PAID, 24),
        order("FP123C", OrderStatuses.CLOSED, 99), order("FP123D", OrderStatuses.REFUNDED, 99),
    ], None, {})
    result = load_confirmation_orders(rt, "PREV")
    assert [row["id"] for row in result["confirmations"]] == ["FP123A"]
    assert result["next_cursor"] == "NEXT" and "orders" not in result
    assert rt.account.get_sales.call_args.kwargs["state"] == "paid"
    assert rt.account.get_sales.call_args.kwargs["start_from"] == "PREV"


def test_confirmation_draft_rechecks_owner_status_and_age_without_sending():
    from datetime import datetime, timedelta, timezone
    from FunPayAPI.common.enums import OrderStatuses
    from miniapp_server import confirmation_details

    dash, rt = dashboard()
    account = rt.account
    ident = "TEST123"
    sale = NS(id=ident, status=OrderStatuses.PAID, date=datetime.now(timezone.utc)-timedelta(days=3))
    full = NS(id=ident, seller_id=account.id, status=OrderStatuses.PAID)
    account.get_sales.return_value = (None, [sale], None, {})
    account.get_order.return_value = full
    result = confirmation_details(account, ident)
    assert result == {"id":ident, "url":f"https://funpay.com/orders/{ident}/",
                      "support":"https://support.funpay.com/tickets/new"}
    for seller, status in [(account.id, OrderStatuses.CLOSED), (111, OrderStatuses.PAID)]:
        full.seller_id, full.status = seller, status
        with pytest.raises(ControlError):
            confirmation_details(account, ident)
    sale.date = datetime.now(timezone.utc)-timedelta(hours=1)
    account.get_order.reset_mock()
    with pytest.raises(ControlError):
        confirmation_details(account, ident)
    account.get_order.assert_not_called()
    account.send_message.assert_not_called()

    async def verify():
        async def submit(body, owner=13):
            request = make_mocked_request("POST", "/", headers={"Authorization":"tma "+signed(dash.secret, owner)},
                                          match_info={"action":"confirmation"})
            request.json = AsyncMock(return_value=dict(body,account="9"))
            return await dash.api(request)
        assert (await submit({"operation":"submit","order":ident})).status == 400
        assert (await submit({"operation":"check","order":"/orders/Test#x"})).status == 400
        assert (await submit({"operation":"list"},owner=77)).status == 409
    asyncio.run(verify())


def test_plugin_menu_renders_only_safe_links_and_nonsecret_copy_actions():
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, CopyTextButton
    from bot import LIS_SKINS_PLUGIN_UUID
    from miniapp_controls import Flow, PanelBot

    async def run():
        dash, rt = dashboard()
        flow = Flow(rt, FSMContext(MemoryStorage(), StorageKey(1, 13, 13)))
        flow.plugin = flow.selected_plugin = NS(uuid=LIS_SKINS_PLUGIN_UUID)
        panel = PanelBot(13, flow)
        url = "https://funpay.bothost.tech/cs2/public-slug"
        try:
            await panel.send_message(13, "Shop", reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Shop", url=url),
                 InlineKeyboardButton(text="Copy", copy_text=CopyTextButton(text=url))],
                [InlineKeyboardButton(text="History", url="https://funpay.com/orders/DEMO1234/"),
                 InlineKeyboardButton(text="Close", callback_data="lis:home")],
                [InlineKeyboardButton(text="Not allowed", url="https://funpay.com/orders/DEMO1234/?debug=private"),
                 InlineKeyboardButton(text="Not copyable", copy_text=CopyTextButton(text="SESSION_SECRET")),
                 InlineKeyboardButton(text="Not allowed either", url="https://funpay.com.evil.example/orders/DEMO1234/")],
            ]))
            assert panel.blocks == [{"text": "Shop", "rows": [
                [{"label": "Shop", "href": url}, {"label": "Copy", "copy": url}],
                [{"label": "History", "href": "https://funpay.com/orders/DEMO1234/"}, {"label": "Close", "id": 0}],
            ]}]
            assert flow.buttons == ["lis:home"]
        finally:
            await panel.session.close()
    asyncio.run(run())


def test_plugin_telegram_entry_uses_only_installed_owner_plugin_and_current_runtime(tmp_path):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage
    from miniapp_controls import Flow, PanelBot

    async def run():
        dash, rt = dashboard()
        dash.manager.bot.me = AsyncMock(return_value=NS(username="FunFixtureBot"))
        dash.manager.plugins.root = tmp_path
        active = await dash.manager.plugins.load_runtime(13, rt)
        active.plugins[STATUS_PLUGIN_UUID] = NS(uuid=STATUS_PLUGIN_UUID, name="FixturePlugin", enabled=True,
                                               telethon_enabled=False, settings_page=True, hooks={},
                                               credits="Owner", version="1", description="Fixture")
        dash.db.get_plugin.return_value = None
        dash.db.get_catalog_plugin.return_value = None

        async def route(path, uid=13, **body):
            req = make_mocked_request("POST", "/miniapp/api/" + path,
                                      headers={"Authorization": "tma " + signed(dash.secret, uid)},
                                      match_info={"action": path})
            req.json = AsyncMock(return_value=dict(account="9", **body))
            return await dash.api(req)

        link = "https://t.me/FunFixtureBot?start=fplug_info_" + STATUS_PLUGIN_UUID
        response = await route("plugin", uuid=STATUS_PLUGIN_UUID, **{"action": "telegram"})
        assert response.status == 200 and json.loads(response.text) == {"telegram": link}
        assert (await route("plugin", uid=70, uuid=STATUS_PLUGIN_UUID, **{"action": "telegram"})).status == 409
        assert (await route("plugin", uuid="not-installed", **{"action": "telegram"})).status == 400
        panel = PanelBot(13, Flow(rt, FSMContext(MemoryStorage(), StorageKey(1, 13, 13))))
        try:
            msg = panel.message("/start " + link.split("start=", 1)[1])
            await dash.controls.router.propagate_event("message", msg, state=panel.flow.context, bot=panel)
            assert "FixturePlugin" in panel.blocks[0]["text"]
        finally:
            await panel.session.close()
        active.adapter.runtime = NS()
        assert (await route("plugin", uuid=STATUS_PLUGIN_UUID, **{"action": "telegram"})).status == 400
    asyncio.run(run())


def test_profile_api_scopes_buyer_to_chat_and_own_profile_to_owner(monkeypatch):
    import miniapp_profiles

    async def run():
        dash, owner = dashboard()
        guest_id = 70
        ident = "a" * 24
        access = dict(id=ident, account_id=9, owner_id=13, label="Shared shop", permissions=["chats"])
        async def grant(db, uid, key):
            return access.copy() if (uid, key) == (guest_id, ident) else None
        monkeypatch.setattr("miniapp_server.sharing.grant", grant)

        buyer = '<div class="chat-header"><div class="media-user-name"><a href="/users/98/">Buyer</a></div></div>'
        owner.account.get_chat.return_value = NS(html=buyer)
        read = Mock(side_effect=lambda user_id, cursor: {"reviews": [], "next_cursor": None} if cursor else
                    {"profile": {"id": str(user_id), "next_cursor": "safe-cursor"}})
        monkeypatch.setattr(miniapp_profiles, "read_profile", read)

        async def post(*, guest=False, signed_in=True, account="9", **body):
            req = make_mocked_request("POST", "/miniapp/api/" + ("shared/" if guest else "") + "profile",
                                      headers={"Authorization": "tma " + signed(dash.secret, guest_id if guest else 13)}
                                      if signed_in else {},
                                      match_info={"action": "profile"})
            req.json = AsyncMock(return_value=dict(body, guest=ident, account=account))
            return await (dash.shared_api(req) if guest else dash.api(req))

        with pytest.raises(web.HTTPUnauthorized):
            await post(signed_in=False)
        assert (await post(account="88")).status == 409
        assert (await post(guest=True)).status == 403
        assert (await post(chat="777")).status == 400
        read.assert_not_called()
        p = json.loads((await post(chat="91", profile="999")).text)["profile"]
        assert p["id"] == "98" and p["next_cursor"].startswith("safe-cursor.")
        read.assert_called_once_with(98, None)
        assert (await post(cursor=p["next_cursor"])).status == 400
        assert (await post(chat="91", cursor=p["next_cursor"])).status == 200
        assert read.call_args.args == (98, "safe-cursor")
        assert (await post(guest=True, chat="91")).status == 200
        access["permissions"] = []
        assert (await post(guest=True, chat="91")).status == 403
        me = json.loads((await post(profile="999")).text)["profile"]
        assert me["id"] == "8"
    asyncio.run(run())


def test_inbox_clocks_use_matching_bookmark_persisted_and_batched_history():
    from FunPayAPI.common.chat_times import SELECT_CLOCKS, SAVE_CLOCKS, RecentChatClocks

    async def run():
        dash, rt = dashboard()
        account = rt.account
        account.chat_clocks = RecentChatClocks()
        chats = account.get_chats()
        for cid in range(92, 97):
            chats[cid] = NS(id=cid, name=str(cid), last_message_text="hello", unread=cid == 96, node_msg_id=cid*10)
        chats[92].last_message_time = "09:17"
        account.chat_clocks.remember(93, 930, "вчера, 8:09")
        account.chat_clocks.remember(94, 939, "23:59")
        dash.db.fetch.return_value = [{"chat_id": 91, "message_id": 7, "clock": "12:45"},
                                      {"chat_id": 94, "message_id": 939, "clock": "15:31"}]
        account.get_chats_histories.return_value = {
            94: [NS(chat_id=94, id=940, author_id=8, sent_at="2026-07-01T10:29:00Z")],
            95: [NS(chat_id=95, id=949, author_id=2, sent_at="12:02")],
        }
        rows = (await dash.perform(13, rt, "chats", {}))["chats"]
        assert {chat["id"]: chat["time"] for chat in rows} == {
            "91": "12:45", "92": "09:17", "93": "08:09", "94": "13:29", "95": None, "96": None,
        }
        account.get_chats_histories.assert_called_once_with({95:"95", 94:"94"})
        dash.db.fetch.assert_awaited_once_with(SELECT_CLOCKS, 9, [96, 95, 94, 91])
        dash.db.execute.assert_awaited_once_with(SAVE_CLOCKS, 9, [94], [940], ["13:29"])
        account.get_chat_history.assert_not_called()
        await dash.perform(13, rt, "chats", {})
        assert account.get_chats_histories.call_count == 1
    asyncio.run(run())


def test_chat_times_ignore_plain_dates_and_cache_no_older_than_latest():
    from bs4 import BeautifulSoup
    from FunPayAPI.common.chat_times import RecentChatClocks, bookmark_clock, message_clock
    assert message_clock("2026-07-01") is None
    assert message_clock("вчера, 9:17") == "09:17"
    assert bookmark_clock(BeautifulSoup('<a data-last-message-time="2026-07-01T04:30:45Z"></a>', "lxml").a) == "07:30"
    assert bookmark_clock(BeautifulSoup('<a><div class="contact-item-message"><time datetime="13:31">13:31</time></div></a>', "lxml").a) is None
    clocks = RecentChatClocks()
    clocks.remember(91, 30, "00:35")
    clocks.remember(91, 29, "22:01")
    assert clocks.get(91, 29) is None
    assert clocks.get(91, 30) == "00:35"
    assert clocks.get(92, 30) is None


def test_inbox_clock_display_not_limited_to_backfill_window():
    from FunPayAPI.common.chat_times import RecentChatClocks

    async def run():
        dash, rt = dashboard()
        account = rt.account
        account.chat_clocks = RecentChatClocks()
        chats = account.get_chats()
        for cid in range(1000, 1052):
            chats[cid] = NS(id=cid, name=str(cid), last_message_text="hello", unread=False, node_msg_id=cid*10)
        account.chat_clocks.remember(91, 7, "04:16")
        account.get_chats_histories.return_value = {}
        rows = (await dash.perform(13, rt, "chats", {}))["chats"]
        assert rows[-1]["time"] == "04:16"
        batch = account.get_chats_histories.call_args.args[0]
        assert len(batch) == 6 and list(batch) == list(range(1051, 1045, -1))
    asyncio.run(run())
