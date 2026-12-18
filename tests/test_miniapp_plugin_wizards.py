"""Independent, bounded nonsecret forms; no actions are replayed on resume."""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from bot import AUTO_SMM_PLUGIN_UUID, STATUS_PLUGIN_UUID
from miniapp_controls import ControlError, Flow, Controls
from test_miniapp import dashboard


def test_resume_real_plugin_field_without_replaying_or_persisting_secret(tmp_path):
    async def run():
        dash, rt = dashboard()
        manager, controls = dash.manager.plugins, dash.controls
        manager.root = tmp_path
        await manager.load_runtime(13, rt)
        for uuid in [STATUS_PLUGIN_UUID, AUTO_SMM_PLUGIN_UUID]:
            await controls.manage(13, rt, {"action":"install", "uuid":uuid})
        menu = controls.menu

        status = await menu(13, rt, {"tool":"plugin", "uuid":STATUS_PLUGIN_UUID})
        public = await menu(13, rt, {"step":status["step"], "button":0})
        assert public["prompt"] and public["input_kind"] == "text"
        # Open and interact with a different installed plugin in the same shop.
        smm = await menu(13, rt, {"tool":"plugin", "uuid":AUTO_SMM_PLUGIN_UUID})
        api_key = next(b["id"] for r in smm["blocks"][0]["rows"] for b in r if "API-токен" in b["label"])
        secret = await menu(13, rt, {"step":smm["step"], "button":api_key})
        assert secret["input_kind"] == "secret"
        flags = {p["uuid"]: p["can_resume"] for p in controls.catalog(13)}
        assert flags[STATUS_PLUGIN_UUID] and not flags[AUTO_SMM_PLUGIN_UUID]
        with pytest.raises(ControlError, match="истёк"):
            await menu(13, rt, {"tool":"plugin", "uuid":AUTO_SMM_PLUGIN_UUID, "resume":True})
        with pytest.raises(ControlError):
            await menu(14, rt, {"tool":"plugin", "uuid":STATUS_PLUGIN_UUID, "resume":True})
        with pytest.raises(ControlError):
            await menu(13, object(), {"tool":"plugin", "uuid":STATUS_PLUGIN_UUID, "resume":True})
        restored = await menu(13, rt, {"tool":"plugin", "uuid":STATUS_PLUGIN_UUID, "resume":True})
        assert restored == public
        assert "test-input" not in str(restored)
        dash.db.set_plugin_setting.assert_not_awaited()
        await menu(13, rt, {"step":restored["step"], "text":"test-input"})
        dash.db.set_plugin_setting.assert_awaited_once_with(13, STATUS_PLUGIN_UUID, "status_text", "test-input")
        # A previous secret form is abandoned, rather than paused, on work in another plugin.
        with pytest.raises(ControlError):
            await menu(13, rt, {"step":secret["step"], "text":"test-secret-value"})
        with pytest.raises(ControlError):
            await menu(13, rt, {"step":restored["step"], "text":"test-input"})
        dash.manager.bot.send_message.assert_not_called()
        # Disabled module no longer has a form to resume even if re-enabled.
        start = await menu(13, rt, {"tool":"plugin", "uuid":STATUS_PLUGIN_UUID})
        await menu(13, rt, {"step":start["step"], "button":0})
        for enabled in [False, True]:
            await controls.manage(13, rt, {"action":"enable","uuid":STATUS_PLUGIN_UUID,"value":enabled})
        with pytest.raises(ControlError):
            await menu(13, rt, {"tool":"plugin", "uuid":STATUS_PLUGIN_UUID, "resume":True})
    asyncio.run(run())


def test_registry_bounds_prune_private_prompts_and_isolate_owners():
    ctl = Controls.__new__(Controls)
    ctl.flows = {}
    rt = Mock()
    def remember(uid, key, *, private=False):
        flow = Flow(rt,None,selected_plugin=SimpleNamespace(uuid=key) if key else None,
                    private_prompt=private, expires=10**14)
        ctl.keep(uid, flow)
        return flow
    for i in range(5):
        remember(13, str(i))
    assert set(ctl.flows) == {(13,str(i)) for i in range(1,5)}
    remember(13, None)
    remember(14, "1")
    remember(13, "sensitive", private=True)
    remember(13, "other")
    assert (13,"sensitive") not in ctl.flows
    ctl.invalidate(13, "other")
    assert (13,"other") not in ctl.flows and (13,None) in ctl.flows
    ctl.invalidate(13)
    assert list(ctl.flows)==[(14,"1")]
    for uid in range(1000,1140):
        remember(uid, "plugin")
    assert len(ctl.flows)==128


def test_virtual_keyboard_edits_keep_the_right_message_and_invalidate_removed_buttons():
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    from miniapp_controls import PanelBot

    def keyboard(key):
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Кнопка "+key, callback_data=key)]])

    async def run():
        flow = Flow(None, None, plugin=object())
        panel = PanelBot(13, flow)
        try:
            top = await panel.send_message(13, "Первое", reply_markup=keyboard("one"))
            second = await panel.send_message(13, "Второе", reply_markup=keyboard("two"))
            assert top.message_id != second.message_id
            await panel.edit_message_reply_markup(chat_id=13, message_id=top.message_id, reply_markup=keyboard("extra"))
            assert [b["text"] for b in panel.blocks] == ["Первое","Второе"]
            assert [flow.buttons[b["rows"][0][0]["id"]] for b in panel.blocks] == ["extra","two"]
            assert "one" not in flow.buttons
            await panel.edit_message_text("Обновлённое", chat_id=13, message_id=top.message_id, reply_markup=keyboard("three"))
            assert [b["text"] for b in panel.blocks] == ["Обновлённое","Второе"]
            assert "extra" not in flow.buttons
            await panel.delete_messages(13, [second.message_id])
            assert len(panel.blocks) == 1 and "two" not in flow.buttons
            idx = panel.blocks[0]["rows"][0][0]["id"]
            origin = panel.keep_origins()[idx]
        finally:
            await panel.session.close()
        follow = PanelBot(13, flow)
        try:
            follow.origin = origin
            event = follow.callback("three")
            assert event.message.message_id == top.message_id and event.message.text == "Обновлённое"
            await follow.edit_message_reply_markup(chat_id=13, message_id=event.message.message_id, reply_markup=keyboard("four"))
            assert follow.blocks[0]["text"] == "Обновлённое"
            with pytest.raises(ControlError):
                await follow.delete_message(99, event.message.message_id)
        finally:
            await follow.session.close()
    asyncio.run(run())
