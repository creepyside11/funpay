"""Full purchase → reply → panel lifecycle on local PostgreSQL, no real sends."""
import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import json
import socket
from types import SimpleNamespace as N
from unittest.mock import AsyncMock, Mock, patch

from catalog_db_fixture import LocalPool, bot
from FunPayAPI.common.enums import MessageTypes, OrderStatuses
from FunPayAPI.common.exceptions import MessageNotDeliveredError
from FunPayAPI.updater import events
from ready_plugins import AutoSmm as smm


async def main():
    db = bot.Database("offline-fixture")
    with patch("bot.asyncpg.create_pool", new=AsyncMock(return_value=LocalPool())), \
         patch.object(db, "seed_official_plugins", new=AsyncMock()), \
         patch.object(db, "seed_official_playerok_plugins", new=AsyncMock()):
        await db.connect()
    await db.execute("INSERT INTO funpay_users(telegram_id) VALUES(13);")
    # Simulate the short delay between deploying the migration and first
    # genuine purchases, without redefining the clock of the application.
    await db.execute("UPDATE autosmm_fulfillment_release SET starts_at=NOW()-INTERVAL '3 minutes'")
    cutover=(await db.fetchrow(smm.identities.START_SQL))["starts_at"]
    submitted, messages, owner, monitors, opened = [], [], [], [], []
    stock, lookups, writes, own_fields = {}, [], [], {}
    delayed_visibility = set()
    denied = []
    def offline(*_):
        denied.append(True)
        raise AssertionError("only local synthetic fixtures may be used")

    def get_order(uid, **kwargs):
        assert kwargs=={"include_review":False}
        lookups.append(uid)
        if uid in delayed_visibility:
            delayed_visibility.remove(uid)
            return N(**(vars(stock[uid]) | {"status":OrderStatuses.UNPAID}))
        return stock[uid]

    def send(node, text, name, **options):
        assert options=={"allow_replay":False,"add_to_ignore_list":False}
        assert node in ("users-8-20","users-8-23","users-8-24","users-8-25","users-8-26","users-8-27","users-8-28","users-8-29",900,904)
        assert name
        if "OUTAGE" in text or ("VIEWS000" in text and "Ссылка для заказа" in text):
            response=N(status_code=200,request=N(url="https://funpay.com/runner/",headers={},body=None),text="fixture")
            raise MessageNotDeliveredError(response, "Нельзя отправлять сообщения слишком часто.", node)
        if "Заказ передан" in text:
            # Provider accepted, but a broken buyer notification must not mark
            # the purchase failed or allow a duplicate provider order.
            raise TimeoutError("synthetic transport outage")
        messages.append((node,text))

    def provider(settings, **payload):
        assert settings["api_token_enc"] == "fixture-only"
        assert payload["action"] == "add"
        submitted.append(payload)
        if payload["link"].endswith("network-error"):
            raise TimeoutError("response failed after test acceptance")
        return {"order":"FAKE-PROVIDER-901"}

    def save_lot(fields, *, allow_replay):
        assert not allow_replay
        assert (fields.lot_id,fields.title_ru,fields.price)==(0,"★ Просмотры видео ★",0.125)
        assert fields.fields["node_id"]=="18" and fields.amount==1000
        writes.append(fields.title_ru)
        return {"data":{"offer":{"id":"65"}}}

    account = N(id=8, get_order=get_order, send_message=send,save_lot=save_lot,
                get_my_subcategory_lots=lambda *_args,**_kwargs:[],
                get_lot_fields=lambda ident:own_fields[ident])
    cardinal = N(account=account, runtime=N(telegram_id=13), plugin_manager=N(db=db),
                 telegram=N(send_notification=lambda msg: owner.append(msg)))
    cardinal.plugin_manager.runtimes = {13:N(adapter=cardinal)}
    cardinal.plugin_manager.is_enabled = lambda owner,uid: owner==13 and uid==smm.UUID
    smm._cardinal = cardinal
    title = "◆ Очень длинный заголовок с пояснением и оформлением"
    marker = json.dumps({"ru":title,"en":"◆ Long Full Heading"})
    def detail(uid,buyer,lot=55,**changes):
        return N(**{"id":uid,"buyer_id":buyer,"seller_id":8,
                    "chat_id":f"users-8-{buyer}","lot_id":lot,"amount":40,
                    "status":OrderStatuses.PAID,"short_description":title, **changes})
    def widget(uid,buyer,**changes):
        return N(**{"id":uid,"buyer_id":buyer,"buyer_username":"Fixture buyer", "chat_id":f"users-8-{buyer}",
                    "amount":1,"description":"◆ Обрезан…","status":OrderStatuses.PAID,"html":"",
                    "created_at":datetime.now(timezone.utc),**changes})
    def launch(coro):
        if coro.cr_code.co_name == "_monitor_job":
            monitors.append(coro.cr_frame.f_locals["job_id"])
            coro.close()
        else:
            opened.append(coro)

    async def open_paid(uid,buyer,**mods):
        ev = events.NewOrderEvent("fixture",widget(uid,buyer,**mods))
        smm.new_order(cardinal,ev)
        smm.new_order(cardinal,ev)
        await asyncio.gather(*opened)
        opened.clear()

    def raw_reply(buyer,message,node=900):
        return {"chat_id":str(node),"buyer_id":buyer,"chat_name":"Fixture buyer",
                "order_chat_id":f"users-8-{buyer}","text":message,"sent_at":datetime.now(timezone.utc),
                "seller_hint":8}

    async def job(uid):
        return await db.fetchrow("SELECT * FROM autosmm_jobs WHERE telegram_id=13 AND order_id=$1",uid)

    with patch.object(socket.socket,"connect",offline),patch.object(socket.socket,"connect_ex",offline), \
         patch.object(smm,"_spawn",launch),patch.object(smm,"_smm_request",provider):
        await smm._ensure_schema()
        await db.execute(smm.identities.RELEASE_SCHEMA)
        assert (await db.fetchrow(smm.identities.START_SQL))["starts_at"]==cutover
        # A previously configured bulk-created binding has the old schema:
        # no seller_id/node_id, original exact offer ID and both titles.
        await db.execute("""
            INSERT INTO autosmm_lot_rules(telegram_id,lot_id,lot_title,service_id,quantity_per_unit,
                                         marker,min_units,max_units,created_at)
            VALUES(13,'55',$1,77,1,$2,20,200,NOW()-INTERVAL '20 days')
        """,title,marker)
        own_fields[55]=N(lot_id=55,fields={"offer_id":"55","node_id":"18"},title_ru=title,title_en="◆ Long Full Heading")
        # Every pre-upgrade stage must remain byte-for-byte unchanged, even if
        # the previous worker left a due retry, a target or a provider ID.
        await db.execute("""
            INSERT INTO autosmm_jobs(telegram_id,order_id,chat_id,chat_name,buyer_id,lot_title,service_id,
                quantity_per_unit,purchased_units,total_quantity,status,prompt_state,prompt_next_at,target_url,
                seller_id,smm_order_id,refill_enabled,created_at,updated_at)
            SELECT 13,'OLDJOB'||ordinality,'users-8-27','old',27,'old title',77,1,80,80,status,
                'pending',NOW()-INTERVAL '1 hour','https://t.me/legacy',8,
                CASE WHEN status IN ('completed','submitted') THEN 'legacy-id' ELSE NULL END,TRUE,
                NOW()-INTERVAL '5 days',NOW()-INTERVAL '1 hour'
            FROM unnest(ARRAY['awaiting_link','link_confirmation','submitting','submitted','completed']) WITH ORDINALITY AS s(status,ordinality)
        """)
        archived=await db.fetch("SELECT * FROM autosmm_jobs ORDER BY id")
        await smm._resume_jobs()
        await smm._drain_prompt_queue()
        await smm._process_order_status("OLDJOB1","REFUNDED")
        for row in archived:
            await smm._send_opening_prompt(row["id"])
            await smm._send_link_confirmation(row["id"])
            await smm._submit_job(row["id"])
            await smm._request_refill(row["id"])
        await smm._process_funpay_message(raw_reply(27,"#да OLDJOB2","users-8-27"))
        await smm._process_funpay_message(raw_reply(27,"#рефилл","users-8-27"))
        await open_paid("OLDPAID1",27,created_at=cutover-timedelta(days=1))
        assert await job("OLDPAID1") is None
        assert await db.fetch("SELECT * FROM autosmm_jobs ORDER BY id")==archived
        assert not (lookups or submitted or messages or owner or monitors)
        await db.execute("UPDATE autosmm_settings SET api_token_enc='fixture-only' WHERE telegram_id=13")

        # Distinguish the old working release from this fix. Repeated
        # initialization must not recover manually serviced purchases.
        await db.execute("UPDATE autosmm_fulfillment_release SET starts_at=starts_at-INTERVAL '1 day' WHERE release=$1",
                         smm.identities.RELEASE)
        old_paid = cutover-timedelta(minutes=2)
        stock["BEFORE02"] = detail("BEFORE02",23,paid_at=old_paid)
        await open_paid("BEFORE02",23,created_at=old_paid)
        assert "BEFORE02" not in lookups and await job("BEFORE02") is None
        # The trade widget title contains neither the marker nor the full title.
        stock["ORDEROK1"] = detail("ORDEROK1",20,short_description="Translated and reformatted")
        await open_paid("ORDEROK1",20)
        queued = await job("ORDEROK1")
        assert (queued["total_quantity"],queued["seller_id"],queued["prompt_state"]) == (40,8,"sent")
        legacy=await db.fetchrow("SELECT seller_id,node_id,lot_id FROM autosmm_lot_rules WHERE lot_id='55'")
        assert legacy=={"seller_id":None,"node_id":None,"lot_id":"55"}
        assert len(messages)==1 and messages[0][0]=="users-8-20" and "40" in messages[0][1]
        assert submitted==[]
        await smm._process_funpay_message(raw_reply(99,"https://t.me/forged"))
        assert (await job("ORDEROK1"))["status"]=="awaiting_link"
        await smm._process_funpay_message(raw_reply(20,"https://t.me/fixture"))
        assert messages[-1][0]==900 and "#да" in messages[-1][1]
        await smm._process_funpay_message(raw_reply(20,"#да"))
        assert not submitted
        assert messages.pop()[1].endswith("#да ORDEROK1")
        await asyncio.gather(*(smm._process_funpay_message(raw_reply(20,"#да ORDEROK1")) for _ in range(3)))
        accepted = await job("ORDEROK1")
        assert accepted["status"]=="submitted" and accepted["smm_order_id"]=="FAKE-PROVIDER-901"
        assert len(submitted)==1 and len(monitors)==1 and submitted[0]["quantity"]==40
        await open_paid("ORDEROK1",20)
        assert len(submitted)==1 and len(messages)==2

        # No usable widget clock, but the live event has an authoritative
        # full card with its own paid timestamp. Or neither source has time.
        stamp = datetime.now(timezone.utc)
        for uid, card_time, should_prompt in (("CARDTIME",stamp,True),
                                              ("UNKNDATE",None,False),
                                              ("OLDCARD9",old_paid,False)):
            stock[uid] = detail(uid,24,paid_at=card_time)
            await open_paid(uid,24,created_at=None)
            got = await job(uid)
            assert bool(got) == should_prompt
            assert sum(uid in text for _,text in messages) == int(should_prompt)
        smm.new_order(cardinal,events.InitialOrderEvent("fixture",widget("UNKNINIT",24,created_at=None)))
        assert not opened and "UNKNINIT" not in lookups

        # No ID or summary in the card. Only the exact sale-row title and
        # a unique seller inventory match can identify this legacy binding.
        inventory = account.get_my_subcategory_lots
        account.get_my_subcategory_lots=lambda *_a,**_k:[N(id=55,description=title)]
        stock["ROWSUM01"] = detail("ROWSUM01",24,lot=None,short_description=None,subcategory=N(id=18))
        await open_paid("ROWSUM01",24,description=title+", 40 шт.")
        assert (await job("ROWSUM01"))["prompt_state"]=="sent"
        account.get_my_subcategory_lots=lambda *_a,**_k:[N(id=55,description=title),N(id=105,description=title)]
        stock["ROWSUM02"] = detail("ROWSUM02",24,lot=None,short_description=None,subcategory=N(id=18))
        await open_paid("ROWSUM02",24,description=title+", 40 шт.")
        assert await job("ROWSUM02") is None
        account.get_my_subcategory_lots=inventory

        # Fresh event was never delivered by Runner. One bounded read of
        # the paid sales page uses the same durable claim as the later hook.
        for uid in ("MISSEDEV","POLLHELD"):
            stock[uid]=detail(uid,25,paid_at=stamp if uid=="MISSEDEV" else old_paid)
        def sales(**kw):
            assert kw==dict(state="paid",include_closed=False,include_refunded=False,delivery_skipped=[])
            return None,[widget("MISSEDEV",25),widget("POLLHELD",25,created_at=old_paid)],"ru",{}
        account.get_sales=sales
        seen=OrderedDict()
        await smm._poll_linked_sales(seen)
        await smm._poll_linked_sales(seen)
        await open_paid("MISSEDEV",25)
        assert (await job("MISSEDEV"))["prompt_state"]=="sent"
        assert sum("MISSEDEV" in text for _,text in messages)==1 and len(submitted)==1
        assert "POLLHELD" not in lookups and await job("POLLHELD") is None

        # A simultaneous live hook holding the UID has not claimed it yet.
        # Once the lock clears, the card may still be temporarily unavailable.
        # Third discovery recovers; a duplicate hook cannot send twice.
        busy, lost = "POLLBUSY","POLLFAIL"
        stamp = datetime.now(timezone.utc)
        cards = [widget(uid,25,created_at=stamp) for uid in (busy,lost)]
        account.get_sales=lambda **_: (None,cards,"ru",{})
        seen=OrderedDict()
        smm._opening_orders[busy]=25
        try:
            await smm._poll_linked_sales(seen,now=stamp)
        finally:
            smm._opening_orders.pop(busy,None)
        assert busy not in lookups and lookups.count(lost)==1
        await smm._poll_linked_sales(seen,now=stamp+timedelta(seconds=5))
        assert busy not in lookups and lookups.count(lost)==1
        await smm._poll_linked_sales(seen,now=stamp+timedelta(seconds=45))
        assert lookups.count(busy)==1 and lookups.count(lost)==2
        stock[busy]=detail(busy,25,paid_at=stamp)
        await smm._poll_linked_sales(seen,now=stamp+timedelta(seconds=90))
        await smm._poll_linked_sales(seen,now=stamp+timedelta(seconds=135))
        await open_paid(busy,25)
        assert sum(busy in text for _,text in messages)==1 and (await job(busy))["prompt_state"]=="sent"
        assert lookups.count(lost)==3 and await job(lost) is None and len(submitted)==1

        # The old adapter must not claim a new job if the owner switches
        # active shops while the read-only request for detail is in flight.
        account.get_sales=lambda **_: (None,[widget("SWITCH01",25,created_at=stamp)],"ru",{})
        def switch_during_read(uid,**kwargs):
            cardinal.plugin_manager.runtimes[13]=N(adapter=object())
            return detail(uid,25,paid_at=stamp)
        with patch.object(account,"get_order",switch_during_read):
            try:
                await smm._poll_linked_sales(OrderedDict(),now=stamp)
                assert await job("SWITCH01") is None
            finally:
                cardinal.plugin_manager.runtimes[13]=N(adapter=cardinal)

        # Bulk workflow with the normal prepared AI payload: FunPay accepts
        # the save and returns a nested exact ID before its inventory updates.
        own_fields[65]=N(lot_id=65,fields={"offer_id":"65","node_id":"18"},
                         title_ru="★ Просмотры видео ★",title_en="Video views")
        payload={"node_id":"18","offer_id":"0","amount":"1000","price":"0.125","active":"on",
                 "fields[summary][ru]":"★ Просмотры видео ★","fields[summary][en]":"Video views",
                 "fields[desc][ru]":"Укажите ссылку","fields[desc][en]":"Send a link"}
        state=await smm._publish_one({"service":78,"min":10},payload,None,set(),{},asyncio.Lock(),{},set())
        assert state=="привязано" and writes==["★ Просмотры видео ★"]
        row=await db.fetchrow("SELECT seller_id,node_id,service_id FROM autosmm_lot_rules WHERE lot_id='65'")
        assert row=={"seller_id":8,"node_id":18,"service_id":78}
        stock["VIEWS000"]=detail("VIEWS000",28,lot=65,amount=250,paid_at=datetime.now(timezone.utc)-timedelta(seconds=5))
        # The authenticated buyer link reached the runner before the paid
        # shortcut could open a job. Bind it only to this proven purchase.
        smm.new_message(cardinal,N(message=N(id=903,chat_id=904,chat_name="buyer",author_id=28,interlocutor_id=28,
                                             text="https://t.me/early-views",sent_at=datetime.now(timezone.utc).isoformat())))
        await asyncio.gather(*opened);opened.clear()
        assert await job("VIEWS000") is None
        event=events.InitialOrderEvent("fixture",widget("VIEWS000",28))
        smm.new_order(cardinal,event)
        await asyncio.gather(*opened);opened.clear()
        views=await job("VIEWS000")
        assert views["target_url"]=="https://t.me/early-views" and views["chat_id"]=="904"
        assert views["prompt_state"]=="confirmation_pending" and views["prompt_attempts"]==1
        before=len(messages)
        await db.execute("UPDATE autosmm_jobs SET prompt_next_at=NOW() WHERE id=$1",views["id"])
        original_send=account.send_message
        account.send_message=lambda node,text,name,**options: messages.append((node,text))
        await smm._drain_prompt_queue()
        account.send_message=original_send
        assert len(messages)==before+1 and messages[-1][0]==904 and "#да VIEWS000" in messages[-1][1]
        await smm._process_funpay_message(raw_reply(28,"#да VIEWS000",904))
        await smm._process_funpay_message(raw_reply(28,"#да VIEWS000",904))
        assert (await job("VIEWS000"))["status"]=="submitted"
        assert len(submitted)==2 and submitted[-1]["service"]==78 and submitted[-1]["quantity"]==250

        # An unauthenticated numeric/silent chat is not the private buyer
        # node, even when the visible author has purchased from this shop.
        smm.new_message(cardinal,N(message=N(id=1100,chat_id=908,chat_name="public page",author_id=29,
                                             interlocutor_id=None,text="https://t.me/not-private")))
        assert not opened
        paid_at=datetime.now(timezone.utc)-timedelta(seconds=5)
        stock["FASTDU01"]=detail("FASTDU01",29,paid_at=paid_at)
        stock["FASTDU02"]=detail("FASTDU02",29,paid_at=paid_at)
        await smm._process_funpay_message(raw_reply(29,"https://t.me/which-new-order","users-8-29"))
        detail_read=smm._order_details
        second, unblock=asyncio.Event(),asyncio.Event()

        async def hold_second(uid,*args,**kwargs):
            if uid=="FASTDU02":
                second.set()
                await unblock.wait()
            return await detail_read(uid,*args,**kwargs)

        with patch.object(smm,"_order_details",hold_second):
            for uid in ("FASTDU01","FASTDU02"):
                smm.new_order(cardinal,events.NewOrderEvent("fixture",widget(uid,29)))
            tasks=[asyncio.create_task(coro) for coro in opened]
            opened.clear()
            await asyncio.wait_for(second.wait(),timeout=3)
            await asyncio.wait_for(tasks[0],timeout=3)
            assert (await job("FASTDU01"))["target_url"] is None
            unblock.set()
            await tasks[1]
        assert (await job("FASTDU02"))["target_url"] is None
        await smm._process_funpay_message(raw_reply(29,"#ссылка FASTDU02 https://t.me/which-new-order","users-8-29"))
        assert (await job("FASTDU02"))["target_url"]=="https://t.me/which-new-order"
        assert (await job("FASTDU01"))["target_url"] is None and len(submitted)==2

        # The server may omit the listing ID. A full, unique translated
        # purchase summary resolves the binding; a partial title never does.
        stock["NOLOT001"] = detail("NOLOT001",23,lot=None,short_description="◆ Long Full Heading")
        await open_paid("NOLOT001",23)
        assert (await job("NOLOT001"))["service_id"]==77
        await smm._process_funpay_message(raw_reply(23,"https://t.me/network-error","users-8-23"))
        await smm._process_funpay_message(raw_reply(23,"#да NOLOT001","users-8-23"))
        assert (await job("NOLOT001"))["status"]=="submission_unknown"
        await smm._submit_job((await job("NOLOT001"))["id"])
        await smm._process_funpay_message(raw_reply(23,"#да NOLOT001","users-8-23"))
        assert len(submitted)==3,submitted

        stock["WRONGLOT"] = detail("WRONGLOT",24,lot=777)
        await open_paid("WRONGLOT",24)
        stock["AMBIGLOT"] = detail("AMBIGLOT",24,lot=55,lot_id_ambiguous=True)
        await open_paid("AMBIGLOT",24)
        stock["REFUND01"] = detail("REFUND01",24,status=OrderStatuses.REFUNDED)
        await open_paid("REFUND01",24)
        stock["BADCHAT1"] = detail("BADCHAT1",24,chat_id="users-8-123")
        await open_paid("BADCHAT1",24)
        for uid in ("WRONGLOT","AMBIGLOT","REFUND01","BADCHAT1"):
            assert await job(uid) is None
        stock["LAGPAID1"] = detail("LAGPAID1",24)
        delayed_visibility.add("LAGPAID1")
        await open_paid("LAGPAID1",24)
        assert lookups.count("LAGPAID1")==2 and (await job("LAGPAID1"))["prompt_state"]=="sent"
        stock["OUTOFBO1"] = detail("OUTOFBO1",24,amount=4)
        await open_paid("OUTOFBO1",24)
        outside = await job("OUTOFBO1")
        assert outside["status"]=="failed" and outside["prompt_state"]=="rejected"
        assert outside["prompt_next_at"] is None and outside["prompt_attempts"]==0
        assert messages[-1][0]=="users-8-24" and "количество вне" in messages[-1][1]

        # A fresh trusted system message can cover a missed trade-list event.
        stock["SYSTEM01"] = detail("SYSTEM01",26)
        msg = N(author_id=0,type=MessageTypes.ORDER_PURCHASED,initiator_id=26,interlocutor_id=26,i_am_seller=True,
                sent_at=datetime.now(timezone.utc).isoformat(),chat_name="Buyer",
                html='<div role="alert"><a href="https://funpay.com/orders/SYSTEM01/">#SYSTEM01</a></div>')
        smm.new_message(cardinal,N(message=msg))
        await asyncio.gather(*opened); opened.clear()
        assert (await job("SYSTEM01"))["prompt_state"]=="sent"
        msg.sent_at=(datetime.now(timezone.utc)-timedelta(days=1)).isoformat()
        smm.new_message(cardinal,N(message=msg))
        assert not opened

        stock["OUTAGE01"] = detail("OUTAGE01",25)
        await open_paid("OUTAGE01",25)
        waiting=await job("OUTAGE01")
        assert waiting["prompt_state"]=="pending" and waiting["prompt_attempts"]==1
        await db.execute("UPDATE autosmm_jobs SET prompt_next_at=NOW() WHERE id=$1",waiting["id"])
        cardinal.account.send_message=lambda node,message,name,**options: messages.append((node,message))
        await asyncio.gather(*(smm._send_opening_prompt(waiting["id"]) for _ in range(3)))
        assert (await job("OUTAGE01"))["prompt_attempts"]==2
        assert sum("OUTAGE01" in m for _,m in messages)==1

        # A previous build kept an accepted publication but never saw the
        # nested offer ID. Neither an old sale nor an ambiguous own inventory
        # is allowed to create the missing binding.
        await db.execute("""
            INSERT INTO autosmm_publications(telegram_id,service_id,node_id,marker,min_units,max_units,refill,accepted)
            VALUES(13,79,18,$1,20,500,FALSE,TRUE)
        """,json.dumps({"ru":"◇ Архивная публикация","en":"◇ Earlier scheduled offer"}))
        own_fields[66]=N(lot_id=66,fields={"offer_id":"66","node_id":"18"},
                         title_ru="◇ Архивная публикация",title_en="◇ Earlier scheduled offer")
        for uid in ("OLDBULK9","DUPNAME9","CATCHUP9"):
            stock[uid]=detail(uid,27,lot=66,subcategory=N(id=18),short_description="◇ Архивная публикация")
        await open_paid("OLDBULK9",27,created_at=cutover-timedelta(days=1))
        assert "OLDBULK9" not in lookups and await job("OLDBULK9") is None
        old_get_inventory=account.get_my_subcategory_lots
        account.get_my_subcategory_lots=lambda *_args,**_kwargs:[
            N(id="66",description="◇ Архивная публикация"),N(id="67",description="◇ Архивная публикация")]
        await open_paid("DUPNAME9",27)
        assert await job("DUPNAME9") is None
        assert await db.fetchrow("SELECT id FROM autosmm_lot_rules WHERE lot_id='66'") is None
        account.get_my_subcategory_lots=lambda *_args,**_kwargs:[N(id="66",description="◇ Архивная публикация")]
        await open_paid("CATCHUP9",27)
        account.get_my_subcategory_lots=old_get_inventory
        assert (await job("CATCHUP9"))["prompt_state"]=="sent"
        assert (await db.fetchrow("SELECT seller_id FROM autosmm_lot_rules WHERE lot_id='66'"))["seller_id"]==8
        assert await db.fetchrow("SELECT service_id FROM autosmm_publications WHERE service_id=79") is None
        assert writes==["★ Просмотры видео ★"], "reconciliation did not publish over an old listing"

        # Publication may bind in the gap between the initial rule snapshot
        # and the full order read. The pending record is absent by then.
        stock["BINDRACE"] = detail("BINDRACE",27,lot=67)
        plain_details=smm._order_details

        async def details_and_publish(uid,*args,**kwargs):
            if uid=="BINDRACE":
                await smm._upsert_rule("67","Lot bound while reading",80,1)
            return await plain_details(uid,*args,**kwargs)

        with patch.object(smm,"_order_details",details_and_publish):
            await open_paid("BINDRACE",27)
        assert (await job("BINDRACE"))["service_id"]==80

        # Two purchases in one buyer chat: the plain link asks which order
        # rather than changing the newest one without authorization.
        stock["DUPBUY01"] = detail("DUPBUY01",26)
        await open_paid("DUPBUY01",26)
        await smm._process_funpay_message(raw_reply(26,"https://t.me/which-one","users-8-26"))
        assert "несколько" in messages[-1][1]
        assert (await job("SYSTEM01"))["target_url"] is None
        assert (await job("DUPBUY01"))["target_url"] is None
        await smm._process_funpay_message(raw_reply(26,"#ссылка SYSTEM01 https://t.me/first","users-8-26"))
        assert (await job("SYSTEM01"))["target_url"]=="https://t.me/first"
        assert (await job("DUPBUY01"))["target_url"] is None
        await smm._process_funpay_message(raw_reply(23,"#да SYSTEM01","users-8-23"))

        # A confirmation that was already waiting on FunPay cannot authorize
        # a later link revision, even if the buyer changes back to the same URL.
        began, release = asyncio.Event(), asyncio.Event()

        async def hold_confirmation(uid,*args,**kwargs):
            if uid=="SYSTEM01":
                began.set()
                await release.wait()
            return await plain_details(uid,*args,**kwargs)

        rev_before=(await job("SYSTEM01"))["link_revision"]
        with patch.object(smm,"_order_details",hold_confirmation):
            stale=asyncio.create_task(smm._process_funpay_message(raw_reply(26,"#да SYSTEM01","users-8-26")))
            await asyncio.wait_for(began.wait(),timeout=3)
            await smm._process_funpay_message(raw_reply(26,"#изменить SYSTEM01","users-8-26"))
            await smm._process_funpay_message(raw_reply(26,"#ссылка SYSTEM01 https://t.me/first","users-8-26"))
            release.set()
            await stale
        changed=await job("SYSTEM01")
        assert changed["link_revision"]==rev_before+2 and changed["target_url"]=="https://t.me/first"
        assert changed["status"]=="link_confirmation" and len(submitted)==3
        await smm._process_funpay_message(raw_reply(26,"#да SYSTEM01","users-8-26"))
        assert (await job("SYSTEM01"))["status"]=="submitted" and len(submitted)==4
        assert await db.fetch("SELECT * FROM autosmm_jobs WHERE order_id LIKE 'OLDJOB%' ORDER BY id")==archived
        assert len(submitted)==4 and not denied
    print(json.dumps({"verified":{"deliveries":len(submitted),"messages":len(messages),"owner_notices":len(owner)}}),flush=True)


if __name__=="__main__":
    asyncio.run(main())
