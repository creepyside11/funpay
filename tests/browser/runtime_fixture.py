"""Local-only backend for the Chromium-to-aiogram integration test (no user data)."""
import asyncio
import json
from pathlib import Path
import signal
import socket
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from bot import STATUS_PLUGIN_UUID
from miniapp_server import start_dashboard
from test_miniapp import dashboard, signed


async def run():
    dash, rt = dashboard()
    manager, db = dash.manager, dash.db
    originals = {}
    sent = []
    attempts = []
    real_connect = socket.socket.connect

    def local_only(sock, target):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and target[0] not in ("127.0.0.1", "::1"):
            attempts.append("external connection")
            raise RuntimeError("Only loopback is permitted in the synthetic integration fixture.")
        return real_connect(sock, target)

    def send(chat, text, name):
        assert (chat, name) == (91, "Alice")
        result = SimpleNamespace(id=8 + len(sent), chat_id=91, author_id=8, author="Shop",
                                 text=text, image_link=None, sent_at="2026-03-21T11:55:00Z")
        sent.append(result)
        return result

    def setting(uid, uuid, key, default=""):
        return originals.get((uid, uuid, key), default)
    db.get_plugin_setting.side_effect = setting
    db.set_plugin_setting.side_effect = lambda uid, uuid, key, value: originals.update({(uid,uuid,key):value})
    rt.account.send_message.side_effect = send
    manager.bot.me = AsyncMock(return_value=SimpleNamespace(username="FixtureFunPayBot"))
    stop = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    with tempfile.TemporaryDirectory(prefix="funpay-fixture-") as work:
        manager.plugins.root = Path(work)
        socket.socket.connect = local_only
        try:
            await manager.plugins.load_runtime(13, rt)
            await dash.controls.manage(13, rt, {"action":"install","uuid":STATUS_PLUGIN_UUID})
            runner = await start_dashboard("test", db, manager, 0)
            try:
                print(json.dumps({"url":"http://127.0.0.1:"+str(runner.addresses[0][1]), "auth":signed(dash.secret)}),
                      flush=True)
                await stop.wait()
                assert not attempts, "Unexpected external network attempt"
                manager.bot.send_message.assert_not_called()
            finally:
                await runner.cleanup()
                await manager.plugins.stop_runtime(13)
        finally:
            socket.socket.connect = real_connect


if __name__ == "__main__":
    asyncio.run(run())
