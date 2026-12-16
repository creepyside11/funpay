"""Exercise the Telegram lot wizard without contacting Telegram, FunPay or translators."""
import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import bot
from funpay_lot_forms import parse_lot_form


EDITOR = """
<form class="form-offer-editor">
  <input type="hidden" name="csrf_token" value="fresh">
  <input name="fields[summary][ru]" aria-label="Название">
  <textarea name="fields[desc][ru]"></textarea>
  <input name="price">
  <input name="amount" aria-label="Наличие">
  <textarea name="fields[payment_msg][ru]"></textarea>
  <div style="display: none">
    <input name="fields[summary][en]" maxlength="80" aria-label="Название">
    <textarea name="fields[desc][en]"></textarea>
    <input name="unrelated">
  </div>
</form>
"""


def test_inactive_language_tab_and_disabled_controls():
    form = parse_lot_form(EDITOR, for_creation=True)
    assert not form["params"]
    assert form["controls"]["fields[summary][en]"]["constraints"] == {"maxlength": "80"}
    assert "fields[desc][en]" in form["controls"]
    assert "fields[payment_msg][en]" in form["controls"]
    disabled = EDITOR.replace('name="fields[desc][en]"', 'disabled name="fields[desc][en]"')
    assert "fields[desc][en]" not in parse_lot_form(disabled, for_creation=True)["controls"]


@pytest.mark.parametrize(("base", "path", "response"), [
    ("https://api.anthropic.com/v1", "/messages", {"content": [{"text": "Title"}]}),
    ("https://example.org/v1", "/chat/completions", {"choices": [{"message": {"content": "Title"}}]}),
])
def test_configured_translation_request(monkeypatch, base, path, response):
    def send(request, timeout):
        assert request.full_url == base + path
        assert "Название" in json.loads(request.data)["messages"][-1]["content"]
        return io.BytesIO(json.dumps(response).encode())

    monkeypatch.setattr(bot.urllib.request, "urlopen", send)
    assert bot.call_custom_ai_translate(base, "test", "model", "Название") == "Title"


class Wizard:
    def __init__(self):
        self.state = FSMContext(MemoryStorage(), StorageKey(1, 42, 42))
        self.account = Mock()
        self.account.get_subcategory.return_value.name = "Game"
        self.account.method.return_value.content = EDITOR.encode()
        manager = Mock()
        manager.get.return_value.account = self.account
        db = AsyncMock()
        db.get_lot_ai_settings.return_value = {}
        router = bot.build_router(db, manager, Mock())
        self.handlers = {h.callback.__name__: h.callback
                         for observer in (router.message, router.callback_query)
                         for h in observer.handlers}
        self.sent = {}
        self.telegram = AsyncMock()

        async def answer(text, **kwargs):
            mid = 100 + len(self.sent) * 2  # non-contiguous IDs
            self.sent[mid] = text
            return SimpleNamespace(message_id=mid)

        self.message = SimpleNamespace(chat=SimpleNamespace(id=42), bot=self.telegram,
                                       answer=answer, from_user=SimpleNamespace(id=42))
        self.callback = SimpleNamespace(from_user=self.message.from_user, message=self.message,
                                        answer=AsyncMock(), data="fp_new_sub:7")

    async def click(self, handler):
        await self.handlers["funpay_lot_" + handler](self.callback, self.state)

    async def enter(self, text):
        self.message.text = text
        await self.handlers["funpay_lot_field_value_handler"](self.message, self.state)

    async def edit(self, name, value):
        await self.click("edit_fields")
        fields = (await self.state.get_data())["fp_params"]
        idx = next(i for i, f in enumerate(fields) if f["name"] == name)
        self.callback.data = f"fp_new_edit:{idx}"
        await self.click("edit_pick")
        await self.enter(value)

    async def fill(self):
        await self.click("sub_pick")
        for value in ("Название", "Описание", "10", "3", "Спасибо"):
            await self.enter(value)


def test_lot_preview_retry_and_save(monkeypatch):
    async def run():
        wizard = Wizard()
        translate = Mock(side_effect={"Название": "Title", "Описание": "Details " * 150,
                                      "Спасибо": "Thanks"}.get)
        monkeypatch.setattr(bot, "translate_to_en", translate)
        await wizard.fill()
        assert translate.call_count == 3
        first = next(mid for mid, text in wizard.sent.items() if "Предпросмотр лота" in text)
        assert any("Название (EN)</b>\nTitle" in text for text in wizard.sent.values())
        assert any("Наличие</b>\n3" in text for text in wizard.sent.values())
        await wizard.click("preview_back")
        wizard.account.save_lot.side_effect = RuntimeError("offline")
        await wizard.click("publish")
        wizard.telegram.delete_messages.assert_not_awaited()
        wizard.telegram.delete_message.assert_not_awaited()
        assert await wizard.state.get_state() == bot.FunPayLotCreateState.preview.state

        expected = [mid for mid in wizard.sent if mid >= first]
        wizard.account.save_lot.side_effect = None
        # The refreshed editor only renders RU, but LotFields still submits EN.
        wizard.account.method.return_value.content = (EDITOR.split("<div")[0] + "</form>").encode()
        await wizard.click("publish")
        fields = wizard.account.save_lot.call_args.args[0].renew_fields().fields
        assert fields["fields[summary][en]"] == "Title"
        assert fields["fields[desc][en]"] == "Details " * 150
        assert fields["fields[payment_msg][en]"] == "Thanks"
        assert fields["fields[summary][ru]"] == "Название"
        assert fields["csrf_token"] == "fresh"
        wizard.telegram.delete_messages.assert_awaited_once_with(chat_id=42, message_ids=expected)
        assert "Лот сохранён" in wizard.sent[max(wizard.sent)]
        assert await wizard.state.get_data() == {}

    asyncio.run(run())


def test_translation_failure_manual_edit_and_cleanup_fallback(monkeypatch):
    async def run():
        wizard = Wizard()
        def translate(text):
            if text == "Название":
                raise bot.TranslationError("offline")
            return "OK"

        monkeypatch.setattr(bot, "translate_to_en", translate)
        await wizard.fill()
        await wizard.click("publish")
        wizard.account.save_lot.assert_not_called()
        wizard.telegram.delete_messages.assert_not_awaited()
        await wizard.edit("fields[summary][en]", "Manual title")
        assert not (await wizard.state.get_data())["fp_translation_errors"]
        wizard.telegram.delete_messages.side_effect = bot.TelegramBadRequest(method=Mock(), message="batch unavailable")
        wizard.telegram.delete_message.side_effect = RuntimeError("already deleted")
        await wizard.click("publish")
        assert wizard.account.save_lot.call_args.args[0].title_en == "Manual title"
        assert wizard.telegram.delete_message.await_count > 1
        assert "Лот сохранён" in wizard.sent[max(wizard.sent)]

    asyncio.run(run())


def test_retranslate_only_changed_source_and_reject_lost_translation(monkeypatch):
    async def run():
        wizard = Wizard()
        translate = Mock(side_effect=lambda text: "Updated" if text == "Новое" else "Original")
        monkeypatch.setattr(bot, "translate_to_en", translate)
        await wizard.fill()
        await wizard.edit("fields[desc][en]", "Manual")
        translate.reset_mock()
        await wizard.edit("fields[summary][ru]", "Новое")
        translate.assert_called_once_with("Новое")
        chosen = (await wizard.state.get_data())["fp_chosen_params"]
        assert chosen["fields[summary][en]"] == "Updated"
        assert chosen["fields[desc][en]"] == "Manual"
        wizard.account.method.return_value.content = EDITOR.replace(
            'name="fields[desc][en]"', 'disabled name="fields[desc][en]"'
        ).encode()
        await wizard.click("publish")
        wizard.account.save_lot.assert_not_called()
        wizard.telegram.delete_messages.assert_not_awaited()

    asyncio.run(run())
