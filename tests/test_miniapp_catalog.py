import asyncio
from unittest.mock import AsyncMock, Mock

from aiohttp import ClientSession
import pytest

import miniapp_catalog as catalog
from miniapp_server import start_dashboard
from test_miniapp import dashboard, signed


GAMES = """
<div class="promo-game-item"><div class="game-title" data-id="7"><a href="/lots/18/">Fixture RPG</a></div>
  <ul data-id="7">
    <li><a href="/lots/18/">Accounts</a></li><li><a href="/chips/21/">Gold</a></li>
    <li><a href="/lots/80/">Vouchers</a></li><li><a href="https://invalid.test/lots/19/">unrelated</a></li>
  </ul>
</div>
"""
FACETS = """
<div class="showcase-filters">
 <div class="lot-fields" data-fields='[{"id":"type","type":4,"conditions":[]},{"id":"elo","type":1,
  "conditions":[{"id":"type","list":["competitive"]}]}]'>
   <div class="lot-field" data-id="type">
    <div class="lot-field-radio-box"><input class="lot-field-input radio-box-value" name="f-type">
     <button value="">Все</button><button value="Competitive">Competitive</button><button value="Casual">Casual</button>
    </div>
   </div>
   <div class="lot-field hidden" data-id="elo">
    <label>CS Rating</label><input class="lot-field-input range-value" name="f-elo" type="hidden">
   </div>
 </div>
 <select class="showcase-filter-input" name="server"><option value="">Сервер</option>
   <option value="1">Один</option><option value="2">Два</option><option value="3" data-url="/lots/80/">Ваучеры</option>
 </select>
 <input class="showcase-filter-input" name="online" type="checkbox">
 <input class="showcase-filter-input" name="auto" type="checkbox">
 <input class="showcase-filter-text showcase-filter-input" name="desc" data-target=".tc-desc-text">
</div>
"""


def offer(id_, name, price_, amount=1, server="1", elo="100", online="1", auto="1", promo=False):
    return f"""
    <a class="tc-item {"offer-promo" if promo else ""}" href="/lots/offer?id={id_}" data-server="{server}"
       data-f-type="competitive" data-f-elo="{elo}" data-online="{online}" data-auto="{auto}">
      <div class="tc-desc-text">{name}</div><div class="media-user-name">Fictitious Vendor</div>
      <span class="rating-mini-count">42</span><div class="tc-amount">{amount}</div>
      <div class="tc-price" data-s="91.23678"><div>{price_} <span class="unit">₽</span></div></div>
    </a>"""


ROWS = (offer(101,"Arcade!", "91.24",promo=True) + offer(101,"Arcade!", "91.24")
        + offer(102,"Arcade++", "105.50",elo="250",server="*")
        + offer(103,"Other item", "127",elo="500",online="0",auto="0")
        + "".join(offer(i,"Synthetic", "47",elo="25",server="2") for i in range(110,150)))
SECTION = "<h1>Accounts</h1>"+FACETS+'<div class="showcase-table" data-section-type="lot">'+ROWS+"</div>"
DETAIL = """
<h1>Оформление заказа</h1><a class="js-back-link" href="/lots/18/">Accounts</a>
<div class="param-item"><h5>Краткое описание</h5><div>Arcade</div></div>
<div class="param-item"><h5>Подробное описание</h5><div>First line.<br>Second line.</div></div>
<div class="param-item"><h5>Наличие</h5><div>2 шт.</div></div>
<div class="param-item"><h5>Картинки</h5><div>
 <a class="attachments-thumb" href="https://sfunpay.com/s/offer/ab/cd/image.png"></a>
 <a class="attachments-thumb" href="https://evil.test/s/offer/image.png"></a>
 <a class="attachments-thumb" href="https://sfunpay.com/s/offer/image.png?token=leak"></a></div></div>
<form action="/orders/new"><input name="csrf_token" value="sensitive-not-a-listing-field"></form>
"""


def test_native_filters_range_dependency_wildcard_price_and_search_match():
    d = catalog.parse_section(SECTION, "lot-18")
    assert len(d["rows"]) == 43
    result = catalog._pick(d, {"q":"Ar ca de!", "min":"91,24", "max":"105,50","online":True,
                              "sort":"price_down","filters":{"server":"1","f-type":"competitive","f-elo":{"min":"150","max":"260"}}})
    assert result["total"] == 1
    assert result["listings"][0]["id"] == "102"
    assert result["listings"][0]["price"] == "105.50"
    assert result["currencies"] == ["RUB"]
    assert result["fields"][1]["kind"] == "range"
    assert result["fields"][1]["name"] == "CS Rating"
    assert result["fields"][2]["options"][2]["section"] == "lot-80"
    assert all(k not in result["listings"][0] for k in ("values","index"))
    for fields in ({"f-elo":{"min":"150"}}, {"server":"3"}, {"f-elo":"100"}, {"f-type":"typo"}):
        with pytest.raises(catalog.Invalid):
            catalog._pick(d, {"filters":fields})
    with pytest.raises(catalog.Invalid):
        catalog._pick(d, {"min":"12","max":"4"})
    with pytest.raises(catalog.Changed):
        catalog._pick(d, {"offset":30,"revision":"old"})
    second = catalog._pick(d, {"offset":30,"revision":d["revision"]})
    assert len(second["listings"])==13 and second["next"] is None


def test_currency_offer_requires_own_node_and_uses_displayed_fraction_not_data_s():
    html = '''<h1>Gold</h1><div class="showcase-table" data-section-type="chip">
    <a class="tc-item" href="/chips/offer?id=77-7-21-605-0" data-server="605"><div class=tc-server>Realm</div>
    <div class=tc-price data-s="0"><div>0.0069 <span class=unit>€</span></div></div></a>
    <a class="tc-item" href="/chips/offer?id=77-7-22-605-0"><div class=tc-server>Wrong node</div></a></div>'''
    d = catalog.parse_section(html, "chip-21")
    assert len(d["rows"]) == 1 and d["rows"][0]["price"] == "0.0069"
    assert catalog._pick(d, {"max":"0.0069"})["total"] == 1
    assert catalog._pick(d, {"max":"0.0068"})["total"] == 0


def test_listing_only_exposes_public_presentation_and_sanitized_images():
    result = catalog.parse_detail(DETAIL,"lot-18",{"title":"Default"})
    assert result == {"title":"Arcade","description":"First line.\nSecond line.",
                      "attributes":[{"name":"Наличие","value":"2 шт."}],
                      "images":["https://sfunpay.com/s/offer/ab/cd/image.png"]}
    with pytest.raises(catalog.Gone):
        catalog.parse_detail(DETAIL,"lot-99",{"title":"Wrong section"})
    assert catalog.section_key("https://funpay.com.evil.test/lots/18/") is None
    assert catalog.section_key("https://funpay.com/lots/18/?redirect=1") is None
    with pytest.raises(catalog.Unavailable):
        catalog.parse_section("<title>Oops</title>", "lot-18")


def test_showcase_uses_fixed_read_only_routes_coalesces_and_blocks_cross_section():
    async def run():
        get = AsyncMock(side_effect=lambda path:{"/":GAMES,"/lots/18/":SECTION,"/lots/offer?id=101":DETAIL}[path])
        service = catalog.Showcase(fetch=get)
        try:
            await asyncio.gather(service.query({"operation":"list","section":"lot-18"}),
                                 service.query({"operation":"list","section":"lot-18","auto":True}))
            detail = await service.query({"operation":"detail","section":"lot-18","id":"101"})
            assert detail["listing"]["url"] == "https://funpay.com/lots/offer?id=101"
            for body, exc in [
                ({"operation":"detail","section":"lot-18","id":"https://evil.test/"},catalog.Invalid),
                ({"operation":"detail","section":"lot-18","id":"555"},catalog.Gone),
                ({"operation":"list","section":"lot-19"},catalog.Gone),
                ({"operation":"purchase","section":"lot-18"},catalog.Invalid)]:
                with pytest.raises(exc):
                    await service.query(body)
            assert [x.args[0] for x in get.await_args_list]==["/","/lots/18/","/lots/offer?id=101"]
        finally:
            await service.close()
    asyncio.run(run())


def test_showcase_http_requires_telegram_but_no_shop_and_never_uses_shop(monkeypatch):
    async def run():
        dash, rt = dashboard()
        dash.manager.get = Mock(side_effect=AssertionError("catalog used a private shop"))
        fake = AsyncMock(side_effect=lambda path: {"/":GAMES,"/lots/18/":SECTION}[path])
        monkeypatch.setattr(catalog,"fetch_page",fake)
        runner = await start_dashboard("test", dash.db, dash.manager, 0)
        url = f"http://127.0.0.1:{runner.addresses[0][1]}/miniapp/api/showcase"
        try:
            async with ClientSession() as session:
                async with session.post(url,json={"operation":"games"}) as response:
                    assert response.status == 401
                fake.assert_not_awaited()
                auth={"Authorization":"tma "+signed(dash.secret,uid=999)}
                async with session.post(url,json={"operation":"games"},headers=auth) as response:
                    assert response.status==200
                    assert (await response.json())["games"]==[{"id":"7","name":"Fixture RPG","count":3}]
                async with session.post(url,json={"operation":"list","section":"lot-18","min":"90","max":"95"},headers=auth) as response:
                    assert (await response.json())["total"]==1
                async with session.post(url,json={"operation":"send","chat":"1"},headers=auth) as response:
                    assert response.status==400
            dash.manager.get.assert_not_called()
            rt.account.send_message.assert_not_called()
        finally:
            await runner.cleanup()
    asyncio.run(run())
