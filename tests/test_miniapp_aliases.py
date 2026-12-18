from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import make_mocked_request

from miniapp_server import sharing
import miniapp_team_orders as team
from test_miniapp import dashboard, signed

ACCEPTED = "a" * 24
DUPLICATE = "b" * 24
PENDING = "c" * 24
FOREIGN = "f" * 24


def request(dashboard, uid, action, body):
    req = make_mocked_request("POST", "/miniapp/api/" + action, headers={
        "Authorization": "tma " + signed(dashboard.secret, uid),
    }, match_info={"action": action})
    req.json = AsyncMock(return_value=body)
    return req


@pytest.mark.parametrize("value", [None, [], "a" * 65, "name\nline", "a\x00b", "ab\u202ecd", "line\u2028next"])
def test_validate_alias(value):
    with pytest.raises(ValueError):
        sharing.normalize_alias(value)


def test_alias_unicode_and_explicit_clear():
    label = "あ Алиса Сafe\u0301 🐾"
    assert sharing.normalize_alias("   " + label + "  ") == label
    assert sharing.normalize_alias(" ") is None


def test_access_alias_uses_accepted_grant_and_only_owner_can_rename():
    async def run():
        dash, rt = dashboard()
        account = rt.account_key
        alias = {}
        deadline = datetime.now(timezone.utc)

        def rename(query, key, owner, ident, value):
            assert query == sharing.RENAME and key == account and owner == 13
            if ident not in (ACCEPTED, DUPLICATE):
                return None
            if value is None:
                alias.pop(70, None)
            else:
                alias[70] = value
            return {"guest_id": 70}

        def list_access(query, key, owner):
            assert key == account and owner == 13
            return [
                {"id": ident, "guest_id": 70, "guest_name": "Алиса из Telegram",
                 "alias": alias.get(70), "permissions": ["orders"], "invite_until": deadline}
                for ident in (ACCEPTED, DUPLICATE)
            ] + [{"id": PENDING, "guest_id": None, "guest_name": None,
                  "alias": None, "permissions": ["orders"], "invite_until": deadline}]

        dash.db.fetchrow.side_effect = rename
        dash.db.fetch.side_effect = list_access

        async def submit(uid, **fields):
            return await dash.api(request(dash, uid, "access", {"account": str(account), **fields}))

        operation = {"operation": "rename", "id": ACCEPTED, "name": "  Дежурная ✨  "}
        res = await submit(13, **operation)
        assert res.status == 200
        data = json.loads(res.text)["access"]
        assert [row["name"] for row in data] == ["Дежурная ✨", "Дежурная ✨", None]
        assert [row["alias"] for row in data] == ["Дежурная ✨", "Дежурная ✨", None]
        for ident in (PENDING, FOREIGN):
            res = await submit(13, **{**operation, "id": ident})
            assert res.status == 400
            assert alias == {70: "Дежурная ✨"}
        assert (await submit(70, **operation)).status == 409
        res = await submit(13, **{**operation, "id": DUPLICATE, "name": ""})
        data = json.loads(res.text)["access"]
        assert [row["name"] for row in data] == ["Алиса из Telegram", "Алиса из Telegram", None]
        assert [row["alias"] for row in data] == [None, None, None]
    asyncio.run(run())


def test_team_labels_include_historical_aliases_for_owner_but_never_guest():
    async def run():
        dash, rt = dashboard()
        history = {"order_id": "TEST1", "assignee_id": 70, "paid_at": None, "version": 1,
                   "alias": "Приватная пометка владельца"}
        assigned = {"order_id": "TEST2", "assignee_id": 80, "paid_at": None, "version": 1, "alias": None}
        dash.db.fetch.side_effect = [
            [{"guest_id": 80, "guest_name": "Old", "alias": "Команда"}], [history, assigned], [history]
        ]
        rows = await team.list_owned(dash.db, 13, rt.account_key, {})
        assert rows["members"] == [{"id": "80", "name": "Команда"}]
        assert [row["assignee_name"] for row in rows["records"]] == ["Приватная пометка владельца", "Команда"]
        result = await team.list_guest(dash.db, 13, rt.account_key, 70, ACCEPTED, "Алиса",
                                       {"operation": "list"})
        assert result["records"][0]["assignee_name"] == "Алиса"
        assert "Приватная" not in repr(result)
    asyncio.run(run())
