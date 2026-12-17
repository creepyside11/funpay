import asyncio
import hmac
import json
import time
from types import SimpleNamespace as NS
from urllib.parse import urlencode
from unittest.mock import AsyncMock, Mock

import pytest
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
