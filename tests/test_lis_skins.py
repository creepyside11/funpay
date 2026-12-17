import asyncio
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from aiohttp import ClientSession
import pytest

from ready_plugins import LisSkins as lis
from bot import LIS_SKINS_PLUGIN_UUID, SecretBox, RuntimeManager
from miniapp_server import start_dashboard


def shop():
    manager = RuntimeManager(AsyncMock(), Mock(), SecretBox("example"))
    c = Mock(runtime=NS(telegram_id=2), account=Mock(id=42), plugin_manager=manager.plugins)
    s = lis.Shop(c)
    manager.plugins.runtimes[2] = NS(adapter=c, plugins={lis.UUID: NS(enabled=True, module=NS(_shop=s))})
    s.cfg = dict(key=s.box.encrypt("abc"), markup="10", rate="95", ttl=30, lots=[10], node=7, cap="50", live=True)
    s.slug = "abc"
    s.items = {6: dict(name="AWP | Test (Minimal Wear)", image="https://test.steamstatic.com/x", item=12, cost="1.25")}
    s.updated = time.time()
    s.jobs = AsyncMock(return_value=[])
    s.db.fetchrow = AsyncMock(return_value={"ref": "ok"})
    s.say = AsyncMock()
    s.alert = AsyncMock()
    s.fp.calc.return_value = NS(account_currency=lis.Currency.RUB, methods=[],
                               min_price_currency=lis.Currency.RUB, min_price_with_commission=150)
    s.fp.get_lot_fields.return_value = lis.LotFields(10, {"node_id": "7", "price": "120", "fields[desc][ru]": "Test"},
                                                   NS(category=NS(name="Counter-Strike 2")), lis.Currency.RUB)
    return s, manager


def test_catalog_cursor_and_filter(monkeypatch):
    s, _ = shop()
    name = s.items[6]["name"]
    api = Mock(side_effect=[
        dict(data=[dict(id=11, name=name, price=4), dict(id=14, name=name, price=3, delivery_type=2)],
             meta=dict(next_cursor="cursor")),
        dict(data=[dict(id=12, name=name, price=3.5), dict(id=15, name=name, price=0)])])
    monkeypatch.setattr(lis, "api", api)
    result = lis.catalog("test", s.cfg, {"AWP | Test": "img"})
    assert result[name]["item"] == 12 and api.call_args.kwargs["cursor"] == "cursor"
    assert lis.price("1.25", s.cfg) == lis.D("130.63")
    assert lis.quote(s.fp, 7, "1.25", s.cfg)["total"] == "150.00"
    s.fp.calc.return_value.account_currency = lis.Currency.USD
    with pytest.raises(lis.Problem):
        lis.quote(s.fp, 7, "1.25", s.cfg)


def test_lot_and_template():
    s, _ = shop()
    fp = s.fp
    lis.attach(fp, 10, "https://example.com/")
    lis.attach(fp, 10, "https://example.com/")
    fp.save_lot.assert_called_once()
    assert fp.get_lot_fields.return_value.description_ru.startswith("Test")
    j = dict(s.items[6], template=10, ref="A515F644EBCF", number=6, node=7, net="130.63")
    lis.publish(fp, j)
    fields = fp.save_lot.call_args.args[0].renew_fields().fields
    assert fields["offer_id"] == "0" and fields["amount"] == 1 and fields["price"] == "130.63"
    assert fields["deactivate_after_sale"] == "on"
    assert j["ref"] in fields["fields[summary][ru]"] and j["name"] in fields["fields[desc][en]"]
    assert fields["secrets"] == "" and not fields.get("auto_delivery")


def test_confirm_paid_and_timeout(monkeypatch):
    async def run():
        s, _ = shop()
        s.check_item = AsyncMock(return_value=True)
        s.offer = AsyncMock()
        await s.message(9, 21, "#6")
        assert "150.00" in s.say.await_args.args[1]
        s.fp.save_lot.assert_not_called()
        await s.message(10, 21, "КУПИТЬ 6")
        s.fp.save_lot.assert_not_called()
        await s.message(9, 21, "КУПИТЬ 6")
        j = s.offer.await_args.args[0]
        assert j["expires"] - j["created"] == 1800
        j.update(state="listed", lot=15)
        order = NS(status=NS(name="PAID"), seller_id=42, buyer_id=9, amount=1, currency=lis.Currency.RUB,
                   sum=130.63, short_description="CS2-" + j["ref"], subcategory=NS(id=7))
        for key, wrong in dict(buyer_id=10, amount=2, seller_id=43, sum=129, short_description="fake",
                               status=NS(name="REFUNDED"), subcategory=NS(id=6)).items():
            assert not lis.valid_payment(NS(**{**vars(order), key: wrong}), j, 42)
        s.fp.get_order.return_value = order
        await s.paid(j, "ORD1")
        s.jobs.return_value = [j]
        assert j["state"] == "paid"
        buy = Mock(side_effect=TimeoutError)
        monkeypatch.setattr(lis, "api", buy)
        await s.message(9, 21, "https://steamcommunity.com/tradeoffer/new/?partner=31&token=abc_DE-8")
        buy.assert_not_called()
        await s.message(9, 21, "ОБМЕН 6")
        await s.message(9, 21, "ОБМЕН 6")
        assert j["state"] == "buying"
        buy.assert_called_once_with("abc", "market/buy", ids=[12], max_price=1.25,
                                    custom_id=j["ref"], partner="31", token="abc_DE-8")
        buy.side_effect = None
        buy.return_value = {"data": [{"custom_id": j["ref"], "status": "accepted"}]}
        await s.tick(j)
        assert j["state"] == "done" and buy.call_args.args[1] == "market/info"
    asyncio.run(run())


def test_expiry_only_own_unpaid(monkeypatch):
    async def run():
        s, _ = shop()
        j = dict(state="listed", lot=15, template=10, expires=0, ref="AA11BE22DE33", chat=21)
        s.fp.get_lot_fields.return_value = NS(active=True, amount=1, title_ru="CS2-"+j["ref"])
        check = Mock(return_value="ORD1")
        monkeypatch.setattr(lis, "sale_check", check)
        s.paid = AsyncMock()
        await s.tick(j)
        s.paid.assert_awaited_once()
        s.fp.delete_lot.assert_not_called()
        check.return_value = None
        await s.tick(j)
        s.fp.delete_lot.assert_called_once_with(15)
        assert j["state"] == "expired"
    asyncio.run(run())


@pytest.mark.parametrize("url", ["http://steamcommunity.com/tradeoffer/new/?partner=1&token=ABCDEFGH",
                                 "https://steamcommunity.com.example.org/tradeoffer/new/?partner=1&token=ABCDEFGH",
                                 "https://steamcommunity.com/tradeoffer/new/?partner=1&partner=2&token=ABCDEFGH"])
def test_bad_trade(url):
    with pytest.raises(ValueError):
        lis.trade(url)


def test_routes_and_private_data():
    async def run():
        s, manager = shop()
        assert lis.UUID == LIS_SKINS_PLUGIN_UUID
        runner = await start_dashboard("mock", manager.db, manager, 0)
        url = f"http://127.0.0.1:{runner.addresses[0][1]}/cs2"
        try:
            async with ClientSession() as client:
                for path in ("/", "/abc", "/cs2.js", "/cs2.css"):
                    r = await client.get(url + path)
                    assert r.status == 200 and "steamstatic" in r.headers["Content-Security-Policy"]
                    assert await r.text()
                assert (await (await client.get(url + "/data")).json())["demo"]
                r = await (await client.get(url + "/abc/data")).json()
                assert set(r["items"][0]) == {"name", "image", "number"}
                assert set(r) == {"items", "offline", "updated", "seller"}
                assert (await client.get(url + "/wrong/data")).status == 404
                s.cfg["live"] = False
                assert not (await (await client.get(url + "/abc/data")).json())["items"]
        finally:
            await runner.cleanup()
    asyncio.run(run())


def test_telegram_markup_and_status():
    async def run():
        s, _ = shop()
        await s.panel()
        call = s.bot.send_message.await_args
        assert s.cfg["key"] not in call.args[1] and "<pre>" in call.args[1]
        buttons = [b for row in call.kwargs["reply_markup"].inline_keyboard for b in row]
        assert any(b.copy_text and b.copy_text.text == lis.ROOT + s.slug for b in buttons)
        assert any(b.style == "danger" for b in buttons)
    asyncio.run(run())
    assert lis.status_of({"data": [{"custom_id": "wrong", "status": "accepted"}]}, "ok") == "buying"
    assert lis.status_of({"data": {"skins": [{"status": "wait_withdraw"}]}}, "ok") == "review"
