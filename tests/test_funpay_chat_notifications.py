import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import SendMessage

from FunPayAPI import types
from FunPayAPI.updater import events
from FunPayAPI.updater.runner import Runner
from bot import AccountRuntime, RuntimeManager, SecretBox
import funpay_chat_notifications as outbox


def runner_fixture(get_histories):
    account = NS(is_initiated=True, runner=None, id=1, bot_character="§", old_bot_character="¶",
                 get_chats_histories=get_histories, add_chats=Mock(), parse_chats_histories=Mock(return_value={}),
                 get_chat_by_id=lambda cid: NS(name="Buyer"))
    return Runner(account)


def bookmark(msg):
    # Already marked as read by the FunPay website; there is no unread marker.
    return {"type": "chat_bookmarks", "tag": "tag", "data": {"html": f"""
        <a class="contact-item" data-id="7" data-node-msg="{msg}" data-user-msg="{msg}">
        <div class="media-user-name">Buyer</div><div class="contact-item-message">text</div></a>
    """}}


def message(msg, author=2):
    return NS(id=msg, chat_id=7, chat_name="Buyer", text="<test>", author_id=author,
              tag="x", interlocutor_id=2, type=types.MessageTypes.NON_SYSTEM,
              by_bot=False, by_vertex=False)


def test_periodic_cold_history_detects_message_read_on_other_client_without_bookmark():
    lookup = Mock(return_value={7: [message(103), message(101), message(103), message(102)]})
    runner = runner_fixture(lookup)
    assert isinstance(runner.parse_updates([bookmark(101)])[0], events.InitialChatEvent)
    # No changed bookmark arrives; fresh history discovers both messages exactly once.
    assert [event.message.id for event in runner.scan_recent_history()] == [102, 103]
    lookup.assert_called_once_with({7: "Buyer"}, include_runner_context=False)
    assert runner.scan_recent_history() == []
    assert not any(isinstance(event, events.NewMessageEvent) for event in runner.parse_updates([bookmark(103)]))


def test_changed_bookmark_retries_stale_or_empty_history_without_new_tag():
    lookup = Mock(side_effect=[{7: []}, {7: [message(101), message(102)]}])
    runner = runner_fixture(lookup)
    runner.parse_updates([bookmark(101)])
    assert not any(isinstance(event, events.NewMessageEvent) for event in runner.parse_updates([bookmark(102)]))
    assert [event.message.id for event in runner.retry_pending_history()] == [102]
    assert runner.retry_pending_history() == []
    assert lookup.call_args_list[-1].kwargs == {"include_runner_context": False}


def test_incoming_notification_enqueued_even_if_plugin_fails_but_honors_opt_out():
    async def run():
        db = AsyncMock()
        db.get_user.return_value = {"notify_messages": True, "autoreply_enabled": False}
        manager = RuntimeManager(AsyncMock(), db, SecretBox("test"))
        rt = AccountRuntime(10, NS(id=1, username="Seller"), None, account_key=11)
        manager.runtimes[10] = rt
        manager._process_command_reply = AsyncMock(return_value=False)
        manager.plugins.dispatch_event = AsyncMock(side_effect=RuntimeError("broken plugin"))
        event = events.NewMessageEvent("tag", message(50), events.MessageEventsStack())
        with pytest.raises(RuntimeError, match="broken plugin"):
            await manager.handle_event(rt, event)
        manager.plugins.dispatch_event.side_effect = None
        query, account, owner, chat, mid, content = db.execute.await_args.args
        assert (query, account, owner, chat, mid) == (outbox.ENQUEUE, 11, 10, "7", 50)
        assert "&lt;test&gt;" in manager.secrets.decrypt(content)
        assert rt.chat_notification_wake.is_set()
        db.get_user.return_value["notify_messages"] = False
        await manager.handle_event(rt, event)
        await manager.handle_event(rt, events.NewMessageEvent("tag", message(51, 1), events.MessageEventsStack()))
        assert db.execute.await_count == 1
    asyncio.run(run())


def test_retry_reschedules_one_destination_and_does_not_send_group_buttons():
    async def run():
        db = AsyncMock()
        manager = RuntimeManager(AsyncMock(), db, SecretBox("test"))
        rt = AccountRuntime(10, NS(id=1, username="Seller"), None, account_key=11)
        manager.runtimes[10] = rt
        item = {"destination": 10, "body": manager.secrets.encrypt("hello"),
                "chat_node": "7", "message_id": 50, "attempts": 2}
        db.fetchrow.return_value = item
        manager.bot.send_message.side_effect = TelegramNetworkError(SendMessage(chat_id=10, text="hello"), "network down")
        await manager._deliver_chat_notification(rt)
        db.execute.assert_awaited_with(outbox.FINISH, 11, "7", 50, 10, 2, 10)
        assert manager.bot.send_message.await_args.kwargs["reply_markup"]
        manager.bot.send_message.side_effect = None
        db.fetchrow.return_value = dict(item, destination=-100, attempts=1)
        await manager._deliver_chat_notification(rt)
        manager.bot.send_message.assert_awaited_with(-100, "hello")
        db.execute.assert_awaited_with(outbox.FINISH, 11, "7", 50, -100, 1, None)
    asyncio.run(run())


def test_cabinet_shortcut_only_for_configured_active_account_and_numeric_chat():
    mgr = RuntimeManager(AsyncMock(), AsyncMock(), SecretBox("test"))
    rt = AccountRuntime(10, NS(id=5), None, account_key=11)
    mgr.runtimes[10] = rt

    def links():
        return [b.web_app.url for row in mgr._chat_notification_buttons(rt, "91").inline_keyboard
                for b in row if b.web_app]

    assert links() == []
    mgr.dashboard_url = "https://example.test/miniapp/"
    assert links() == ["https://example.test/miniapp/?inbox_account=11&inbox_shop=5&inbox_chat=91"]
    assert not any(b.web_app for row in mgr._chat_notification_buttons(rt, "users-5-7").inline_keyboard for b in row)
    mgr.runtimes.pop(10)
    assert links() == []


def test_rejected_new_keyboard_falls_back_without_losing_notification():
    async def run():
        db = AsyncMock()
        mgr = RuntimeManager(AsyncMock(), db, SecretBox("test"))
        rt = AccountRuntime(10, NS(id=5), None, account_key=11)
        mgr.runtimes[10] = rt
        mgr.dashboard_url = "https://example.test/miniapp/"
        db.fetchrow.return_value = {"destination": 10, "body": mgr.secrets.encrypt("hello"),
                                    "chat_node": "7", "message_id": 50, "attempts": 1}
        mgr.bot.send_message.side_effect = [
            TelegramBadRequest(SendMessage(chat_id=10, text="hello"), "BUTTON_TYPE_INVALID"), None]
        assert await mgr._deliver_chat_notification(rt)
        first, retry = mgr.bot.send_message.await_args_list
        assert first.args == retry.args == (10, "hello")
        for call, with_app in [(first, True), (retry, False)]:
            buttons = [b for row in call.kwargs["reply_markup"].inline_keyboard for b in row]
            assert any(b.web_app for b in buttons) is with_app
            assert any(b.callback_data == "reply:b.5.7" for b in buttons)
        db.execute.assert_awaited_once_with(outbox.FINISH, 11, "7", 50, 10, 1, None)

    asyncio.run(run())


def test_chat_history_normalizes_numeric_id_strings():
    from FunPayAPI.account import Account
    account = Account("unused")
    account.id, account.username = 1, "Seller"
    objects = [{
        "type": "chat_node", "tag": "tag", "data": {
            "node": {"id": "7", "name": "users-1-2", "silent": False},
            "messages": [
                {"id": "51", "author": "1", "html": '<div class="chat-msg-text">own</div>'},
                {"id": "52", "author": "2", "html": '<div class="chat-msg-text">buyer</div>'},
            ],
        }
    }]
    history = account.parse_chats_histories({7: "Buyer"}, objects)
    assert [(msg.id, msg.author_id, msg.chat_id) for msg in history[7]] == [(51, 1, 7), (52, 2, 7)]


def test_full_bookmark_refresh_finds_unseen_already_read_chat_without_replaying_old_chat():
    import threading

    lookup = Mock(return_value={8: [message(51), message(102)]})
    runner = runner_fixture(lookup)
    runner.account.last_429_err_time = 0
    runner.parse_updates([bookmark(101)])
    both = bookmark(102)
    both["data"]["html"] = (
        both["data"]["html"].replace('data-id="7"', 'data-id="8"')
        + bookmark(90)["data"]["html"].replace('data-id="7"', 'data-id="9"')
    )
    response = NS(json=lambda: {"objects": [both]})
    runner.account.abuse_runner = Mock(return_value=response)
    stop = threading.Event()
    incoming = []
    for event in runner.listen(stop_event=stop, requests_delay=0):
        if isinstance(event, events.NewMessageEvent):
            incoming.append(event.message.id)
            stop.set()
    assert incoming == [102]
    assert runner.account.abuse_runner.call_args.kwargs["last_msg_event_tag"] != "tag"
    assert lookup.call_args_list[0].args[0] == {8: "Buyer"}


def test_outbox_database_failure_does_not_skip_plugins_or_command_replies():
    async def run():
        db = AsyncMock()
        db.get_user.return_value = {"notify_messages": True, "autoreply_enabled": False}
        db.execute.side_effect = TimeoutError
        manager = RuntimeManager(AsyncMock(), db, SecretBox("test"))
        rt = AccountRuntime(10, NS(id=1, username="Seller"), None, account_key=11)
        manager.runtimes[10] = rt
        manager.plugins.dispatch_event = AsyncMock()
        manager._process_command_reply = AsyncMock(return_value=False)
        event = events.NewMessageEvent("tag", message(50), events.MessageEventsStack())
        await manager.handle_event(rt, event)
        manager.plugins.dispatch_event.assert_awaited_once_with(10, event)
        manager._process_command_reply.assert_awaited_once_with(rt, event.message)
        manager.bot.send_message.assert_not_called()
    asyncio.run(run())
