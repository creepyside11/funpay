import asyncio
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from aiohttp.test_utils import make_mocked_request

from bot import STATUS_PLUGIN_UUID
import miniapp_plugin_pins as pins
from test_miniapp import dashboard, signed


def test_pin_lists_are_personal_to_the_active_account_and_never_execute_a_plugin(tmp_path):
    async def run():
        dash, rt = dashboard()
        manager = dash.manager.plugins
        manager.root = tmp_path
        active = await manager.load_runtime(13, rt)
        plugin = NS(uuid=STATUS_PLUGIN_UUID, name="Fixture", version="1", description="Fixture",
                    settings_page=True, enabled=False)
        active.plugins[plugin.uuid] = plugin

        async def route(action, uid=13, account="9", **body):
            req = make_mocked_request("POST", "/", headers={"Authorization":"tma "+signed(dash.secret, uid)},
                                      match_info={"action":action})
            req.json = AsyncMock(return_value=dict(account=account, **body))
            return await dash.api(req)

        dash.db.fetch.return_value = [{"plugin_uuid":plugin.uuid}, {"plugin_uuid":"not-installed"}]
        dash.db.fetchrow.return_value = {"uuid":plugin.uuid}
        result = json.loads((await route("plugins")).text)
        assert result["pins_available"] is True
        assert [p["uuid"] for p in result["plugins"] if p["pinned"]] == [plugin.uuid]
        dash.db.fetch.assert_awaited_with(pins.LIST, 9, 13)
        payload = {"action":"pin", "uuid":plugin.uuid, "value":True}
        async def write(body, uid=13, account="9"):
            req = make_mocked_request("POST", "/", headers={"Authorization":"tma "+signed(dash.secret, uid)},
                                      match_info={"action":"plugin"})
            req.json = AsyncMock(return_value=dict(account=account, **body))
            return await dash.api(req)
        assert json.loads((await write(payload)).text) == {"uuid":plugin.uuid, "pinned":True}
        dash.db.fetchrow.assert_awaited_with(pins.PIN, 9, 13, plugin.uuid)
        assert json.loads((await write(dict(payload, value=False))).text)["pinned"] is False
        dash.db.fetchrow.assert_awaited_with(pins.UNPIN, 9, 13, plugin.uuid)
        before = dash.db.fetchrow.await_count
        for changes in ({"uuid":"not-installed"}, {"value":1}, {"value":"true"}):
            assert (await write({**payload, **changes})).status == 400
        assert (await write(payload, account="11")).status == 409
        assert (await write(payload, uid=66)).status == 409
        assert dash.db.fetchrow.await_count == before and not plugin.enabled
        dash.db.set_plugin_enabled.assert_not_awaited()
        dash.manager.bot.send_message.assert_not_called()
        dash.db.fetch.side_effect = RuntimeError("offline")
        degraded = json.loads((await route("plugins")).text)
        assert degraded["pins_available"] is False
        assert any(p["uuid"] == plugin.uuid for p in degraded["plugins"])
        active.adapter.runtime = NS()
        assert (await route("plugins")).status == 400
        assert (await write(payload)).status == 400
    asyncio.run(run())
