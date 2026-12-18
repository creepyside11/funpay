"""Synthetic server/latency regressions for the cabinet workbench."""
import asyncio
import json
import threading
from unittest.mock import AsyncMock, Mock

from aiohttp import ClientSession
from aiohttp.test_utils import make_mocked_request

from miniapp_server import start_dashboard
from test_miniapp import dashboard, signed


def test_chat_day_only_uses_known_date_and_respects_moscow_midnight():
    from FunPayAPI.common.chat_times import message_day
    assert message_day("2026-12-17T22:30:01Z") == "2026-12-18"
    assert message_day("2026-12-18 00:17:32") == "2026-12-18"
    assert message_day("2026-02-28") == "2026-02-28"
    assert message_day("1767225600") == message_day("1767225600000") == "2026-01-01"
    for unknown in [None, "", "19:48", "вчера, 8:09", "2026-02-30", "user input"]:
        assert message_day(unknown) is None


def test_history_enrichment_is_concurrent_and_optional(monkeypatch):
    async def run():
        dash, rt = dashboard()
        loop = asyncio.get_running_loop()
        avatar_started = threading.Event()
        sale_started = asyncio.Event()
        paired = []

        async def avatar(*_):
            avatar_started.set()
            await asyncio.wait_for(sale_started.wait(), timeout=2)
            paired.append("avatar")
            return "/fixture-a"

        def sale(*_):
            loop.call_soon_threadsafe(sale_started.set)
            if not avatar_started.wait(2):
                return {}
            paired.append("sale")
            return {7: {"id": "TEST42"}}

        monkeypatch.setattr(dash, "resolve_chat_avatar", avatar)
        monkeypatch.setattr("miniapp_server.chat_deals", sale)
        result = await dash.perform(13, rt, "history", {"chat": "91"})
        assert sorted(paired) == ["avatar", "sale"]
        assert result["avatar"] == "/fixture-a" and result["messages"][0]["deal"]["id"] == "TEST42"
        broken_sale = Mock(side_effect=RuntimeError("test"))
        monkeypatch.setattr("miniapp_server.chat_deals", broken_sale)
        monkeypatch.setattr(dash, "resolve_chat_avatar", AsyncMock(side_effect=RuntimeError("test")))
        result = await dash.perform(13, rt, "history", {"chat": "91"})
        broken_sale.assert_called_once()
        assert result["avatar"] is None and result["messages"][0]["text"] == "<test>"
        broken_sale.reset_mock()
        result = await dash.perform(70, rt, "history", {"chat": "91"}, show_deals=False)
        broken_sale.assert_not_called()
        assert "deal" not in result["messages"][0]
    asyncio.run(run())


def test_permissions_reduced_during_history_do_not_serve_previous_data(monkeypatch):
    async def run():
        dash, _ = dashboard()
        ident = "7" * 24
        prior = dict(id=ident, account_id=9, owner_id=13, label="Shop", permissions=["orders", "chats"])
        new = dict(prior, permissions=["chats"])
        monkeypatch.setattr("miniapp_server.sharing.grant", AsyncMock(side_effect=[prior, prior, new]))
        monkeypatch.setattr(dash, "perform", AsyncMock(return_value={"messages": [{"text": "PRIVATE_FIXTURE_AMOUNT"}]}))
        req = make_mocked_request("POST", "/miniapp/api/shared/history", match_info={"action": "history"},
                                  headers={"Authorization": "tma " + signed(dash.secret, 70)})
        req.json = AsyncMock(return_value=dict(guest=ident, chat="91"))
        response = await dash.shared_api(req)
        assert response.status == 403 and json.loads(response.text)["access_revoked"]
        assert "PRIVATE_FIXTURE_AMOUNT" not in response.text
    asyncio.run(run())


def test_real_aiohttp_surface_serves_new_assets_and_requires_telegram_auth():
    async def run():
        dash, rt = dashboard()
        runner = await start_dashboard("test", dash.db, dash.manager, 0)
        try:
            url = "http://127.0.0.1:" + str(runner.addresses[0][1])
            async with ClientSession() as session:
                async with session.get(url + "/miniapp/") as page:
                    assert page.status == 200 and "/miniapp/ledger.js" in await page.text()
                async with session.get(url + "/miniapp/ledger.js") as asset:
                    assert asset.status == 200 and "FunPayTeamLedger" in await asset.text()
                    assert asset.headers["X-Content-Type-Options"] == "nosniff"
                async with session.get(url + "/miniapp/chat-weave.svg") as artwork:
                    assert artwork.status == 200 and "<svg" in await artwork.text()
                for path, snippet in [("photos.js", "FunPayPhotos"), ("demo-purchase.svg", "<svg")]:
                    async with session.get(url + "/miniapp/" + path) as asset:
                        assert asset.status == 200 and snippet in await asset.text()
                async with session.post(url + "/miniapp/api/team-orders", json={"operation": "ledger"}) as denied:
                    assert denied.status == 401
                async with session.post(url + "/miniapp/api/snapshot?fast=1",
                                        headers={"Authorization": "tma " + signed(dash.secret)}) as snap:
                    actual = await snap.json()
                    assert snap.status == 200 and actual["account"]["key"] == str(rt.account_key)
                    assert actual["orders"] is None and actual["lots"] is None
            rt.account.get_sales.assert_not_called()
        finally:
            await runner.cleanup()
    asyncio.run(run())
