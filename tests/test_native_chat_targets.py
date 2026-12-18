"""Check native Telegram inbox actions through the real aiogram router, offline."""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from bot import SendMessageState, UploadImageState
from FunPayAPI.common import chat_targets
from miniapp_controls import Flow, PanelBot
from test_miniapp import dashboard


def test_compact_references_bind_both_shop_ids_and_fit_telegram_limit():
    ids = chat_targets.MAX_ID
    runtime = SimpleNamespace(account_key=ids, account=SimpleNamespace(id=ids))
    ref = chat_targets.target(runtime, ids)
    assert len(f"chat_full:{ref}:999999999".encode()) <= 64
    assert chat_targets.resolve(runtime, ref) == ids
    for bad in ["91", None, ref + ":0", ref + "\n", "0.1.1", "x.x.zzzzzzzzzzzzz", "💬"]:
        assert chat_targets.resolve(runtime, bad) is None
    runtime.account.id -= 1
    assert chat_targets.resolve(runtime, ref) is None
    runtime.account.id += 1
    runtime.account_key -= 1
    assert chat_targets.resolve(runtime, ref) is None
    assert chat_targets.target(runtime, "users-8-91") == ""
    assert chat_targets.target(runtime, 2**63) == ""


def exercise(test):
    async def run():
        dash, rt = dashboard()
        storage = MemoryStorage()
        state = FSMContext(storage, StorageKey(1, 13, 13))
        panel = PanelBot(13, Flow(rt, state))

        async def route(value, kind="callback_query"):
            event = panel.callback(value) if kind == "callback_query" else panel.message(value)
            await dash.controls.router.propagate_event(kind, event, state=state,
                                                      raw_state=await state.get_state(), bot=panel)
            return panel.blocks[-1]["text"] if panel.blocks else ""

        try:
            await test(dash, rt, state, route)
        finally:
            await panel.session.close()
            await storage.close()
    asyncio.run(run())


def test_notification_cannot_send_text_after_active_shop_changes():
    async def check(dash, rt, state, route):
        ref = chat_targets.target(rt, 91)
        await route("reply:" + ref)
        assert await state.get_state() == SendMessageState.text.state
        other = SimpleNamespace(telegram_id=13, account_key=16, account=Mock(id=42))
        dash.manager.runtimes[13] = other
        assert "Ничего не отправлено" in await route("моё сообщение", "message")
        assert await state.get_state() is None
        rt.account.send_message.assert_not_called()
        other.account.get_chat_by_id.assert_not_called()
        other.account.send_message.assert_not_called()
        assert "Ничего не отправлено" in await route("reply:" + ref)
        assert "Ничего не отправлено" in await route("chat_full:" + ref + ":0")
        assert "Ничего не отправлено" in await route("reply:91")
        assert "Ничего не отправлено" in await route("image_chat:91")
        other.account.get_chat_history.assert_not_called()
        dash.manager.runtimes[13] = rt
        await route("reply:" + ref)
        assert "Сообщение отправлено" in await route("ответ", "message")
        rt.account.send_message.assert_called_once_with(91, "ответ", "Alice")
        assert await state.get_state() is None
    exercise(check)


def test_photo_checks_bound_seller_before_any_download():
    async def check(dash, rt, state, route):
        await route("image_chat:" + chat_targets.target(rt, 91))
        assert await state.get_state() == UploadImageState.chat_file.state
        # Same slot, but the seller behind its credentials has changed.
        rt.account.id = 99
        response = await route("synthetic input", "message")
        assert "Ничего не отправлено" in response
        assert await state.get_state() is None
        rt.account.send_image.assert_not_called()
    exercise(check)
