from __future__ import annotations

import asyncio
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import Mock

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from miniapp_controls import Flow, PanelBot
from plugin_system import TelegramBridge
from ready_plugins.private_channel_settings import ChannelSettings


UUID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


class Plugin:
    uuid = UUID

    def __init__(self, facade):
        self.cardinal = NS(runtime=NS(telegram_id=42), telegram=NS(bot=facade))
        self.settings = {"session_id": None, "prefix": "Test", "armed": False,
                         "password_ready": True, "connected": True}
        self.sessions = [{"id": 12, "phone": "+12345678901", "label": "PRIVATE", "password": "SECRET"}]
        self.lot_state = [
            {"id": 100, "title": "ordinary 1", "enabled": False, "marker": "[pc-abcdef09]"},
            {"id": 101, "title": "ordinary 2", "enabled": False},
        ]
        self.calls = []
        self.sync = asyncio.run

    async def config(self):
        return dict(self.settings)

    async def list_sessions(self):
        return self.sessions

    async def lots(self):
        return self.lot_state

    async def job_counts(self):
        return {"done": 2, "SENSITIVE_INTERNAL_DATA": 3}

    async def set_lot(self, number, enabled):
        self.calls.append(("lot", number, enabled))
        next(lot for lot in self.lot_state if lot["id"] == number)["enabled"] = enabled

    async def set_session(self, number):
        self.calls.append(("session", number))
        self.settings["session_id"] = number

    async def set_prefix(self, prefix):
        self.calls.append(("prefix", prefix))
        self.settings["prefix"] = prefix

    async def set_armed(self, enabled):
        self.calls.append(("armed", enabled))
        self.settings["armed"] = enabled


def request(data, *, sender=42, chat=42, chat_type="private"):
    return NS(data=data, from_user=NS(id=sender), id="callback",
              message=NS(chat=NS(id=chat, type=chat_type)))


def button_data(facade, label):
    markup = facade.send_message.call_args.kwargs["reply_markup"]
    return next(b.callback_data for row in markup.keyboard for b in row if label in b.text)


def test_settings_hide_session_secrets_and_reject_outsiders_and_unverified_ids():
    facade = Mock()
    facade._local = NS()
    plugin = Plugin(facade)
    settings = ChannelSettings(plugin, {})
    settings.bind()
    settings.bind()
    facade.register_callback_query_handler.assert_called_once()
    settings.handle_callback(request(settings.entry, sender=40))
    settings.handle_callback(request(settings.entry, chat_type="group"))
    facade.send_message.assert_not_called()

    settings.handle_callback(request(settings.prefix + "s:0"))
    assert button_data(facade, "8901") == settings.prefix + "use:12"
    assert button_data(facade, "Подключить") == f"plugin_telethon:{UUID}"
    assert "PRIVATE" not in repr(facade.send_message.call_args)
    assert "SECRET" not in repr(facade.send_message.call_args)
    assert "+12345678901" not in repr(facade.send_message.call_args)
    settings.handle_callback(request(settings.prefix + "use:999"))
    settings.handle_callback(request(settings.prefix + "on:999"))
    assert not plugin.calls
    settings.handle_callback(request(settings.prefix + "use:12"))
    settings.handle_callback(request(settings.prefix + "on:100"))
    settings.handle_callback(request(settings.prefix + "on:101"))
    assert plugin.calls == [("session", 12), ("lot", 100, True), ("lot", 101, True)]
    assert "[pc-abcdef09]" in facade.send_message.call_args.args[1]
    settings.handle_callback(request(settings.prefix + "status"))
    text = facade.send_message.call_args.args[1]
    assert "Завершено: <b>2</b>" in text and "SENSITIVE_INTERNAL_DATA" not in text


def test_activation_requires_attestation_and_rechecks_lot_and_session_at_confirmation():
    facade = Mock()
    facade._local = NS()
    plugin = Plugin(facade)
    settings = ChannelSettings(plugin, {})
    settings.handle_callback(request(settings.prefix + "arm"))
    assert "Сначала выберите" in facade.answer_callback_query.call_args.kwargs["text"]
    plugin.settings["session_id"] = 12
    plugin.lot_state[0]["enabled"] = True
    settings.handle_callback(request(settings.prefix + "arm"))
    assert "FunPay разрешают такой товар" in facade.send_message.call_args.args[1]
    old = button_data(facade, "Подтверждаю")
    plugin.lot_state[1]["enabled"] = True
    settings.handle_callback(request(old))
    assert not plugin.settings["armed"] and "изменились" in facade.answer_callback_query.call_args.kwargs["text"]
    settings.handle_callback(request(settings.prefix + "arm"))
    confirm = button_data(facade, "Подтверждаю")
    assert len(confirm.encode()) <= 64
    settings.handle_callback(request(confirm))
    settings.handle_callback(request(confirm))
    assert plugin.calls == [("armed", True)] and plugin.settings["armed"]
    settings.handle_callback(request(settings.prefix + "pause"))
    assert plugin.calls[-1] == ("armed", False) and not plugin.settings["armed"]


def test_cardinal_panel_and_telegram_have_separate_settings_drafts():
    async def run():
        loop = asyncio.get_running_loop()
        bridge = TelegramBridge(Mock(), 42, loop, lambda _: True)
        facade = bridge.bot
        plugin = Plugin(facade)
        plugin.sync = lambda coro: asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=3)
        module = ModuleType("test_channel_plugin")
        settings = ChannelSettings(plugin, vars(module))
        facade.current_plugin_uuid = UUID
        settings.bind()
        facade.current_plugin_uuid = None
        flow = Flow(plugin.cardinal.runtime, FSMContext(MemoryStorage(), StorageKey(1, 42, 42)))
        flow.plugin = NS(uuid=UUID, module=module)
        flow.selected_plugin = flow.plugin
        flow.telethon_url = f"https://t.me/FunFixtureBot?start=fplug_telethon_{UUID}"
        panel = PanelBot(42, flow)
        try:
            assert await asyncio.to_thread(facade.dispatch_panel, flow.plugin, panel,
                                           panel.callback(settings.prefix + "s:0"), flow.draft, False)
            assert all(not key.startswith("plugin_telethon:") for key in flow.buttons)
            assert any(item.get("telegram") == flow.telethon_url
                       for row in panel.blocks[-1]["rows"] for item in row)
            panel.blocks.clear()
            assert await asyncio.to_thread(facade.dispatch_panel, flow.plugin, panel,
                                           panel.callback(settings.prefix + "prefix"), flow.draft, False)
            assert module._pending_input is None
            assert flow.draft["_pending_input"] == ("private_channel_prefix", None)
            assert await asyncio.to_thread(facade.dispatch_panel, flow.plugin, panel,
                                           panel.message("<A&B>"), flow.draft, True)
            assert plugin.calls == [("prefix", "<A&B>")]
            assert flow.draft["_pending_input"] is None
        finally:
            await panel.session.close()
    asyncio.run(run())
