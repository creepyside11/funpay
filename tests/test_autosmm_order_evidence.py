import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as N
from unittest.mock import Mock

import pytest

from FunPayAPI import Account
from FunPayAPI.common.enums import MessageTypes, OrderStatuses
from FunPayAPI.common.order_evidence import public_offer_url, trusted_time
from ready_plugins import auto_smm_order as evidence


START = datetime(2026,12,18,14,30,18,tzinfo=timezone.utc)


def test_sale_minute_has_no_assumed_seconds_and_old_creation_overrides_new_notice():
    assert evidence.sale_event_time(N(date=datetime(2026,12,18,17,30))) == START.replace(second=0)
    for event_at in (None, START-timedelta(seconds=1),START):
        assert evidence.cutoff_proof({"event_at":event_at},None,START,now=START) is None
    hinted=START+timedelta(seconds=10)
    assert evidence.cutoff_proof({"event_at":hinted},None,START,now=hinted)==hinted
    assert evidence.cutoff_proof({"event_at":hinted},N(created_at=START-timedelta(days=1)),
                                 START,now=hinted) is None
    assert evidence.cutoff_proof({"event_at":hinted,"event_created_at":START},None,START,now=hinted) is None
    floor = START.replace(second=0)
    assert evidence.cutoff_proof({"event_at":hinted,"trade_created_floor":floor},None,START,now=hinted)==hinted
    assert evidence.cutoff_proof({"event_at":hinted,"trade_created_floor":floor-timedelta(minutes=1)},
                                 None,START,now=hinted) is None
    assert trusted_time("12:30") is None
    assert trusted_time("2026-12-18T17:30:18+03:00")==START
    assert trusted_time(str(int(START.timestamp())*1000))==START


def test_offer_reference_is_structural_and_limited_to_official_paths():
    assert public_offer_url("/lots/offer?id=55") == public_offer_url("https://funpay.com/en/lots/offer?id=55") == "55"
    for raw in (
        "https://funpay.com.invalid/lots/offer?id=55",
        "https://funpay.com@invalid.test/lots/offer?id=55",
        "http://funpay.com/lots/offer?id=55",
        "https:/lots/offer?id=55",
        "//funpay.com/lots/offer?id=55",
        "https://funpay.com/lots/offer?id=55&id=60",
        "/lots/offer?id=55&id=",
        "/orders/TEST2026/?id=55",
    ):
        assert public_offer_url(raw) is None


def test_dated_message_clocks_do_not_infer_a_day_from_clock_only_text():
    assert evidence.message_event_time("18.12.2026 17:30:18")==START
    assert evidence.message_event_time("2026-12-18T17:30:18")==START
    assert evidence.message_event_time("18.12.2026 17:30")==START.replace(second=0)
    for raw in ("17:30:18","сегодня 17:30:18","2026-12-18","31.02.2026 17:30","right now"):
        assert evidence.message_event_time(raw) is None


def test_runner_purchase_alert_checks_server_origin_structure_and_bound_buyer():
    stamp=START+timedelta(seconds=3)
    html="""<div role="alert">Покупатель <a href="/users/27/">buyer_name</a>
    оплатил заказ <a href="/orders/TEST2026/">#TEST2026</a>.</div>"""
    attrs=dict(author_id=0,type=MessageTypes.NON_SYSTEM,interlocutor_id=27,sent_at=stamp.isoformat(),
               html=html,chat_id=88)
    accepted=evidence.purchase_notice(N(**attrs),8,now=stamp)
    assert accepted["id"]=="TEST2026" and accepted["event_at"]==stamp
    for mods in (
        {"author_id":27},{"interlocutor_id":61},{"i_am_seller":False},
        {"sent_at":(stamp-timedelta(days=1)).isoformat()},{"sent_at":"17:30"},
        {"html":html.replace("оплатил","закрыл")},
        {"html":html.replace("/orders/","https://invalid.test/orders/")},
    ):
        assert evidence.purchase_notice(N(**dict(attrs,**mods)),8,now=stamp) is None


@pytest.mark.parametrize(("events_delta","created_delta","paid_delta","expected"),[
    (10,None,None,10),
    (10,2,7,7),
    (10,-1,7,None),
    (10,0,7,None),
    (10,2,0,None),
    (-1,None,None,None),
    (0,None,None,None),
    (31,None,None,None),
    (10,None,31,None),
])
def test_boundary_resolves_on_trusted_source_and_never_uses_future_or_older_time(events_delta,created_delta,paid_delta,expected):
    offset = lambda seconds: None if seconds is None else START+timedelta(seconds=seconds)
    full=N(created_at=offset(created_delta),paid_at=offset(paid_delta))
    assert evidence.cutoff_proof({"event_at":offset(events_delta)},full,START,now=START)==offset(expected)


@pytest.mark.parametrize(("changes","expected"),[
    ({},"users-8-27"),({"chat_id":875},"875"),
    ({"chat_id":"users-8-291"},None),({"chat_id":"support-13"},None),
    ({"buyer_id":28},None),({"seller_id":9},None),({"id":"SOMEONEELSE"},None),
    ({"status":OrderStatuses.CLOSED},None),({"status":OrderStatuses.REFUNDED},None),
])
def test_authoritative_card_requires_same_owners_and_private_chat(changes,expected):
    attrs={"id":"VIEWS001","buyer_id":27,"seller_id":8,"status":OrderStatuses.PAID,"chat_id":"users-8-27"}
    assert evidence.verified_paid(N(**(attrs|changes)),{"id":"VIEWS001","buyer_id":27},8)==expected


@pytest.mark.parametrize(("display","precision"),[
    ("17:30:21",datetime(2026,12,18,14,30,21,tzinfo=timezone.utc)),
    ("17:30",None),
])
def test_actual_trade_list_parser_keeps_seconds_if_funpay_shows_them(display,precision):
    account=Account("fixture-key",locale="ru")
    account.id,account._Account__initiated=8,True
    html=f"""
    <body data-app-data='{{"locale":"ru"}}'>
      <div class="user-link-name">fixture_shop</div><h1>Мои продажи</h1>
      <a class="tc-item info" href="/orders/VIEWS001/" data-offer-id="55">
        <div class="tc-order">#VIEWS001</div><div class="order-desc"><div>Лот с числом 500</div></div>
        <div class="tc-price">123 ₽</div>
        <div class="media-user-name"><span data-href="/users/27/">buyer_name</span></div>
        <div class="tc-date-time">18 декабря 2026, {display}</div>
      </a>
    </body>"""
    account.method=Mock(return_value=N(content=html.encode()))
    shortcut,=account.get_sales()[1]
    assert shortcut.created_at==precision
    stamp=evidence.sale_event_time(shortcut)
    assert evidence.cutoff_proof({"event_at":stamp},None,START,now=stamp)==precision
    assert evidence.offer_identity(shortcut)==("55",False)


def test_real_api_parser_keeps_nested_offer_quantity_clock_and_localized_summary():
    account=Account("fixture-key",locale="ru")
    account.get_subcategory=Mock(return_value=N(id=18))
    payload={
       "order_uid":"VIEWS001","section":{"type_id":"lot","local_id":18},
       "buyer":{"user_id":27,"name":"fixture_buy"},
       "seller":{"user_id":8,"name":"fixture_shop"},"currency":"RUB","amount":"237.50","status":"paid",
       "chat":{"node_id":875},"paid_at":"2026-12-18T14:31:03Z",
       "created_at":"2026-12-18T14:31:00Z",
       "type_data":{"offer":{"id":"55"},"amount":"500","fields":{
         "summary":{"value":{"ru":"Просмотры","en":"Views"},"name":"Название","field_type_id":"text"},
       }},
    }
    account.method=Mock(return_value=N(json=lambda:{"status":"SUCCESS","data":{"VIEWS001":payload}}))
    order=account.get_order("VIEWS001",include_review=False)
    assert (order.lot_id,order.amount,order.chat_id,order.short_description)==(55,500,875,"Просмотры")
    assert order.get_field_value("summary","en")=="Views"
    assert evidence.verified_paid(order,{"id":"VIEWS001","buyer_id":27},8)=="875"
    assert evidence.cutoff_proof({"event_at":START+timedelta(seconds=4)},order,START,
                                 now=order.paid_at)==order.paid_at
    assert json.loads(account.method.call_args.kwargs["payload"])["order_uids"]==["VIEWS001"]
    payload["offer_id"]=99
    assert evidence.offer_identity(account.get_order("VIEWS001",include_review=False))==(None,True)


def test_direct_lot_alias_and_trade_anchor_are_authoritative_not_free_text():
    assert evidence.offer_identity(N(lot="55")) == ("55", False)
    assert evidence.offer_identity(N(lot="55",offer_id=777)) == (None, True)
    assert evidence.offer_identity(N(html='<a class="tc-item" data-offer="55"></a>')) == ("55", False)
    assert evidence.offer_identity(N(html='<i data-offer="55"></i>')) == (None, False)
    from FunPayAPI.common.order_evidence import offer_values
    assert offer_values({"lot":"55"}) == {"55"}
    assert offer_values({"offer":"55"},{"lot_id":777}) == {"55","777"}
