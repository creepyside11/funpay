"""Full purchase → reply → panel lifecycle on local PostgreSQL, no real sends."""
import asyncio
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
    submitted, messages, owner, monitors, opened = [], [], [], [], []
    stock = {}
    denied = []
    def offline(*_):
        denied.append(True)
        raise AssertionError("only local synthetic fixtures may be used")

    def get_order(uid, **kwargs):
        assert kwargs=={"include_review":False}
        return stock[uid]

    def send(node, text, name):
        assert node in ("users-8-20","users-8-23","users-8-24","users-8-25","users-8-26",900)
        assert name
        if "OUTAGE" in text:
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

    account = N(id=8, get_order=get_order, send_message=send)
    cardinal = N(account=account, runtime=N(telegram_id=13), plugin_manager=N(db=db),
                 telegram=N(send_notification=lambda msg: owner.append(msg)))
    smm._cardinal = cardinal
    title = "◆ Очень длинный заголовок с пояснением и оформлением"
    marker = json.dumps({"ru":title,"en":"◆ Long Full Heading"})
    def detail(uid,buyer,lot=55,**changes):
        return N(**{"id":uid,"buyer_id":buyer,"seller_id":8,
                    "chat_id":f"users-8-{buyer}","lot_id":lot,"amount":40,
                    "status":OrderStatuses.PAID,"short_description":title, **changes})
    def widget(uid,buyer,**changes):
        return N(**{"id":uid,"buyer_id":buyer,"buyer_username":"Fixture buyer", "chat_id":f"users-8-{buyer}",
                    "amount":1,"description":"◆ Обрезан…","status":OrderStatuses.PAID,"html":"",**changes})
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
                "order_chat_id":f"users-8-{buyer}","text":message}

    async def job(uid):
        return await db.fetchrow("SELECT * FROM autosmm_jobs WHERE telegram_id=13 AND order_id=$1",uid)

    with patch.object(socket.socket,"connect",offline),patch.object(socket.socket,"connect_ex",offline), \
         patch.object(smm,"_spawn",launch),patch.object(smm,"_smm_request",provider):
        await smm._ensure_schema()
        # Official AutoSMM publication: resolve the exact offer and transfer
        # both localized titles into the saved binding using production SQL.
        publication = await db.fetchrow("""
            INSERT INTO autosmm_publications(telegram_id,service_id,node_id,marker,min_units,max_units,refill,accepted,offer_hint)
            VALUES(13,77,18,$1,20,200,FALSE,TRUE,55) RETURNING *
        """,marker)
        assert await smm._bind_publication(publication,[N(id=55,description=title)])
        await db.execute("UPDATE autosmm_settings SET api_token_enc='fixture-only' WHERE telegram_id=13")

        # The trade widget title contains neither the marker nor the full title.
        stock["ORDEROK1"] = detail("ORDEROK1",20,short_description="Translated and reformatted")
        await open_paid("ORDEROK1",20)
        queued = await job("ORDEROK1")
        assert (queued["total_quantity"],queued["seller_id"],queued["prompt_state"]) == (40,8,"sent")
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
        assert len(submitted)==2,submitted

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
        cardinal.account.send_message=lambda node, message, name: messages.append((node,message))
        await asyncio.gather(*(smm._send_opening_prompt(waiting["id"]) for _ in range(3)))
        assert (await job("OUTAGE01"))["prompt_attempts"]==2
        assert sum("OUTAGE01" in m for _,m in messages)==1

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
        assert len(submitted)==2 and not denied
    print(json.dumps({"verified":{"deliveries":len(submitted),"messages":len(messages),"owner_notices":len(owner)}}),flush=True)


if __name__=="__main__":
    asyncio.run(main())
