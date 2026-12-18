"""Owner/guest API fixtures. No FunPay order or payment writes."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from aiohttp.test_utils import make_mocked_request

from miniapp_server import sharing
import miniapp_team_orders as team
from test_miniapp import dashboard, signed

MARKED_AT = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
GRANT = "a" * 24


def request(dashboard, uid, body):
    req = make_mocked_request("POST", "/miniapp/api/team-orders", headers={
        "Authorization": "tma " + signed(dashboard.secret, uid),
    }, match_info={"action": "team-orders"})
    req.json = AsyncMock(return_value=body)
    return req


def test_owner_endpoint_verifies_seller_then_versioned_write_and_timestamp():
    async def run():
        dash, rt = dashboard()
        sale = NS(id="TEST1", seller_id=rt.account.id, buyer_id=91)
        rt.account.get_order.return_value = sale
        row = dict(order_id="TEST1", assignee_id=77, paid_at=MARKED_AT, version=2)
        dash.db.fetchrow.return_value = row
        dash.db.fetch.return_value = [{"guest_id": 77, "guest_name": "Seller Team"}]
        payload = dict(account=str(rt.account_key), operation="set", assignee_id="77", order_id="test1", paid=True, version=1)
        res = await dash.api(request(dash, 13, payload))
        assert res.status == 200 and json.loads(res.text)["record"] == {
            "order_id": "TEST1", "assignee_id": "77", "assignee_name": "Seller Team",
            "paid": True, "paid_at": MARKED_AT.isoformat(), "version": 2,
        }
        rt.account.get_order.assert_called_once_with("TEST1", include_review=False)
        dash.db.fetchrow.assert_awaited_once_with(team.SAVE, rt.account_key, 13, "TEST1", 77, True, 1, str(rt.account.id))

        for changes in ({"assignee_id": 77}, {"version": False}, {"assignee_id": None}, {"order_id": "other/"}):
            result = await dash.api(request(dash, 13, {**payload, **changes}))
            assert result.status == 400
        sale.seller_id, sale.buyer_id = 99, rt.account.id
        assert (await dash.api(request(dash, 13, payload))).status == 400
        sale.seller_id, sale.id = rt.account.id, "WRONG"
        assert (await dash.api(request(dash, 13, payload))).status == 400
        dash.db.fetchrow.assert_awaited_once()

        sale.id = "TEST1"
        dash.db.fetchrow.return_value = None
        result = await dash.api(request(dash, 13, {**payload, "assignee_id": "88"}))
        assert result.status == 400 and "отметку о выплате" in json.loads(result.text)["error"]
        assert (await dash.api(request(dash, 70, payload))).status == 409
        rt.account.refund.assert_not_called()
        rt.account.send_message.assert_not_called()
    asyncio.run(run())


def test_owner_list_bounds_miniapp_pages_and_labels_self():
    async def run():
        dash, rt = dashboard()
        dash.db.fetch.side_effect = [
            [{"guest_id": 77, "guest_name": None}],
            [{"order_id": "TEST1", "assignee_id": 13, "paid_at": None, "version": 1}],
        ]
        res = await dash.api(request(dash, 13, dict(account=str(rt.account_key), operation="list",
                                                 order_ids=["test1", "TEST1"])))
        assert res.status == 200
        result = json.loads(res.text)
        assert result["self_id"] == "13"
        assert result["records"][0]["assignee_name"] == "Я"
        assert result["members"] == [{"id": "77", "name": "Участник · 77"}]
        assert dash.db.fetch.await_args_list[1].args == (team.OWNER_RECORDS, rt.account_key, 13, ["TEST1"], 250)
    asyncio.run(run())


def test_guest_team_order_permissions_and_privacy(monkeypatch):
    async def run():
        dash, rt = dashboard()
        guest = 71
        permissions = ["orders"]
        granted = True
        grant_calls = 0

        async def grant(db, uid, ident):
            nonlocal grant_calls
            grant_calls += 1
            if granted and uid == guest and ident == GRANT:
                return dict(id=GRANT, owner_id=13, account_id=rt.account_key, permissions=permissions[:])
            return None

        def scoped_rows(query, *args):
            assert query == team.GUEST_RECORDS
            assert args == (rt.account_key, 13, ["TEST1", "TEST2"], 250, GRANT, guest)
            # Intentional overly broad fixture; serialization must fail closed too.
            return [{"order_id": "TEST1", "assignee_id": guest, "paid_at": MARKED_AT, "version": 3},
                    {"order_id": "TEST2", "assignee_id": 888, "paid_at": None, "version": 4}]
        monkeypatch.setattr(sharing, "grant", grant)
        dash.db.fetch.side_effect = scoped_rows
        body = {"operation": "list", "guest": GRANT, "order_ids": ["TEST1", "TEST2"]}
        res = await dash.shared_api(request(dash, guest, body))
        assert res.status == 200
        result = json.loads(res.text)
        assert result["self_id"] == str(guest) and result["members"] == []
        assert [row["order_id"] for row in result["records"]] == ["TEST1"]
        assert "888" not in res.text and "TEST2" not in res.text and grant_calls >= 3
        assert (await dash.shared_api(request(dash, guest, {**body, "operation": "set"}))).status == 403
        # A teammate may have an assignment without permission to see orders.
        permissions[:] = ["chats"]
        assert (await dash.shared_api(request(dash, guest, body))).status == 403
        granted = False
        assert (await dash.shared_api(request(dash, guest, body))).status == 403
        dash.db.fetch.assert_awaited_once()
        rt.account.get_order.assert_not_called()
    asyncio.run(run())
