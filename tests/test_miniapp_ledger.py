import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock

from aiohttp.test_utils import make_mocked_request

import miniapp_team_orders as team
from test_miniapp import dashboard, signed


def request(dash, uid, body):
    req = make_mocked_request("POST", "/", headers={"Authorization":"tma "+signed(dash.secret, uid)},
                              match_info={"action":"team-orders"})
    req.json = AsyncMock(return_value=body)
    return req


def test_owner_ledger_pages_across_all_assignments_and_never_asks_funpay_for_sales():
    async def run():
        dash, rt = dashboard()
        stamp = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
        member = {"guest_id":71, "guest_name":"Fallback", "alias":"Артём"}
        rows = [dict(order_id=f"ORD{i:03d}", assignee_id=71, paid_at=None, alias="Артём",
                     updated_at=stamp, version=4) for i in range(90,64,-1)]
        dash.db.fetch.side_effect = lambda q,*args: [member] if q==team.OWNER_MEMBERS else rows
        dash.db.fetchrow.return_value = {"assigned":30,"marked":4}
        body = {"account":str(rt.account_key),"operation":"ledger","member":"71","state":"unpaid"}
        res = await dash.api(request(dash,13,body))
        assert res.status==200
        page = json.loads(res.text)
        assert page["totals"]=={"all":30,"paid":4,"unpaid":26} and len(page["records"])==25
        assert page["members"]==[{"id":"71","name":"Артём"},{"id":"13","name":"Я"}]
        assert page["records"][0]["assignee_name"]=="Артём"
        assert page["next"]=={"at":stamp.isoformat(),"id":"ORD066"}
        assert dash.db.fetch.await_args.args == (team.LEDGER_ROWS,rt.account_key,13,71,False,None,None,26)
        rows[:]=rows[-1:]
        next_page=await dash.api(request(dash,13,{**body,"cursor":page["next"]}))
        assert json.loads(next_page.text)["next"] is None
        assert dash.db.fetch.await_args.args == (team.LEDGER_ROWS,rt.account_key,13,71,False,stamp,"ORD066",26)
        reads=dash.db.fetch.await_count
        for changes in [{"member":71},{"member":"-1"},{"state":"anything"},{"cursor":{"at":"2026-01-01","id":"ORD066"}},
                        {"cursor":{"at":"not-a-date","id":"ORD066"}},{"cursor":{"at":stamp.isoformat(),"id":"../x"}},
                        {"cursor":{"at":stamp.isoformat(),"id":"ORD066","sql":"bad"}}]:
            assert (await dash.api(request(dash,13,{**body,**changes}))).status==400
        assert (await dash.api(request(dash,50,body))).status==409
        assert dash.db.fetch.await_count==reads
        rt.account.get_order.assert_not_called(); rt.account.get_sales.assert_not_called()
        dash.db.execute.assert_not_awaited()
    asyncio.run(run())


def test_guest_even_with_orders_cannot_open_an_owner_ledger(monkeypatch):
    async def run():
        dash, rt=dashboard()
        grant={"account_id":rt.account_key,"owner_id":13,"id":"a"*24,"label":"fixture","permissions":["orders"]}
        monkeypatch.setattr("miniapp_server.sharing.grant",AsyncMock(return_value=grant))
        res=await dash.shared_api(request(dash,71,{"operation":"ledger","guest":"a"*24}))
        assert res.status==403
        dash.db.fetch.assert_not_awaited()
    asyncio.run(run())
