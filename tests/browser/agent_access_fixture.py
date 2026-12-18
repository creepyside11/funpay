"""Loopback-only signed Mini App and agent API on a PostgreSQL test driver."""
import asyncio
from datetime import datetime, timezone
import json
import signal
import socket
from threading import Event
import time
from types import SimpleNamespace as N
from unittest.mock import AsyncMock, Mock, patch

from catalog_db_fixture import LocalPool, bot
from FunPayAPI.common.enums import OrderStatuses, SubCategoryTypes
from FunPayAPI.types import LotFields
from miniapp_server import start_dashboard
from test_miniapp import signed


FORM = """
<form class="form-offer-editor">
  <input type="hidden" name="offer_id" value="0">
  <input type="hidden" name="node_id" value="18">
  <input type="hidden" name="csrf_token" value="fixture-hidden-csrf">
  <textarea name="fields[summary][ru]" required></textarea>
  <textarea name="fields[summary][en]" required></textarea>
  <textarea name="fields[desc][ru]"></textarea>
  <textarea name="fields[desc][en]"></textarea>
  <input type="number" name="price" value="1" min="0.01" step="0.01" required>
</form>
"""


def make_shop(uid,key,seller,operations):
    name = f"Demo Shop {key}"
    order_id = f"SALE{key:04d}"
    category=N(name="Fixture category",category=N(id=181,name="Fixture game"),type=SubCategoryTypes.COMMON)
    lot=N(id=501, title=f"Bound lot {key}",description="Demo",subcategory=category,price=10,
          currency=N(name="RUB"),amount=2,auto=False)
    chat=N(id=91,name=f"Peer {key}",node_msg_id=7,last_message_text=f"Private chat only in {key}",unread=True,html="")
    field_values = {"fields[summary][ru]":lot.title,"price":"10","amount":"2","active":"on","node_id":"18"}
    order_status = OrderStatuses.PAID

    def message(id_,text,author=seller):
        return N(id=id_,text=text,author_id=author,author=name,image_link=None,sent_at=None)

    def read_history(node,before,chat_name):
        assert (node,chat_name)==(91,chat.name)
        if before==99:
            time.sleep(.65)  # let a different HTTP request revoke an in-flight read
        return [message(7,f"History from {key}",1)]

    def send(node,text,chat_name,*,allow_replay=True,add_to_ignore_list=True):
        assert (node,chat_name)==(91,chat.name)
        if text=="Simulate a committed upstream response loss":
            operations.append(("uncertain-send",key,None,allow_replay))
            raise TimeoutError("The vendor processed the mutation but its response was lost")
        operations.append(("send", key, text,allow_replay))
        return message(20+len(operations),text)

    def editor(ident):
        assert ident==501
        return LotFields(501,field_values.copy(),currency=N(name="RUB"))

    def save(fields,*,allow_replay=True):
        assert not allow_replay
        if fields.lot_id==0:
            operations.append(("publish",key,fields.title_ru,allow_replay))
            return {"data":{"offer":{"id":"888"}}}
        assert fields.lot_id==501
        operations.append(("edit",key,fields.price,allow_replay))
        field_values["price"]=str(fields.price)
        return {}

    def get_order(ident,include_review=False):
        return N(id=ident,seller_id=seller if ident==order_id else seller+777,buyer_username=f"Buyer {key}",
                 short_description="Synthetic purchase",amount=1,sum=10.0,currency=N(name="RUB"),status=order_status,
                 chat_id=91,review=N(hidden=False,text="Synthetic review",stars=5,reply=None) if include_review else None)

    def get_sales(**_):
        return None, [N(id=order_id,description=f"Sale only in {key}",buyer_username=f"Buyer {key}",
                       subcategory_name="Fixture category",html="",date=datetime.now(timezone.utc),price=10.0,
                       currency=N(name="RUB"),status=order_status)], None, None

    def review(ident,text,*,allow_replay=True):
        assert text==f"Спасибо, Buyer {key}! 5" and ident==order_id
        operations.append(("review",key,ident,allow_replay))

    def upload(contents,*,type_,allow_replay=True):
        assert contents.read().startswith(bytes.fromhex("89504e470d0a1a0a")) and type_=="chat"
        operations.append(("upload",key,None,allow_replay))
        return 17

    def send_image(node,media,chat_name,*,allow_replay=True):
        assert (node,media,chat_name)==(91,17,chat.name)
        operations.append(("image",key,None,allow_replay))
        return message(31,"")

    def raise_lots(category_id,*,allow_replay=True):
        assert category_id==181
        operations.append(("raise",key,None,allow_replay))
        return 3600

    def refund(ident,*,allow_replay=True):
        nonlocal order_status
        assert not allow_replay and ident==order_id and order_status is OrderStatuses.PAID
        operations.append(("refund",key,ident,allow_replay))
        order_status=OrderStatuses.REFUNDED

    def method(verb,path,*args,**kwargs):
        assert (verb,path)==("get","lots/offerEdit?node=18")
        return N(content=FORM.encode())

    account=N(id=seller,username=name,total_balance=50,currency=N(name="RUB"),active_sales=1,
              get_user=lambda ident:N(get_lots=lambda:[lot],get_sorted_lots=lambda _:[category]),get_chats=lambda _: {91:chat},
              get_chat_by_id=lambda node:chat if node==91 else None,get_chat_history=read_history,
              send_message=send,get_lot_fields=editor,save_lot=save,get_order=get_order,refund=refund,
              send_review=review,get_sales=get_sales,upload_image=upload,send_image=send_image,raise_lots=raise_lots,
              get_subcategory=lambda kind,section:category if section==18 else None,method=method)
    return N(telegram_id=uid,account_key=key,account=account,account_label=name,stop_event=Event(),
             raise_lock=asyncio.Lock(),raise_schedule={})


async def main():
    db=bot.Database("offline-agent-fixture")
    with (
        patch("bot.asyncpg.create_pool",new=AsyncMock(return_value=LocalPool())),
        patch.object(db,"seed_official_plugins",new=AsyncMock()),
        patch.object(db,"seed_official_playerok_plugins",new=AsyncMock()),
    ):
        await db.connect()
    await db.execute("""
       INSERT INTO funpay_users(telegram_id) VALUES(13),(14);
       INSERT INTO marketplace_accounts(id,telegram_id,marketplace,label,external_id,proxy_enc,credential_enc) VALUES
          (9,13,'funpay','Demo Shop 9','20','never-sent-proxy','never-sent-credential'),
          (11,13,'funpay','Demo Shop 11','21','never-sent-proxy','never-sent-credential'),
          (12,14,'funpay','Foreign shop','22','never-sent-proxy','never-sent-credential');
    """)
    operations=[]
    manager=bot.RuntimeManager(Mock(),db,bot.SecretBox("fixture only"))
    for uid,key,seller in [(13,9,20),(13,11,21),(14,12,22)]:
        runtime=make_shop(uid,key,seller,operations)
        manager.funpay_account_runtimes[key]=runtime
        manager.runtimes.setdefault(uid,runtime)
    stop=asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM,stop.set)
    unauthorized=[]
    def denied(*_args):
        unauthorized.append(True)
        raise AssertionError("Only the synthetic upstream is permitted")
    with patch.object(socket.socket,"connect",denied),patch.object(socket.socket,"connect_ex",denied):
        runner=await start_dashboard("local-agent-test",db,manager,0)
        try:
            from hmac import digest
            secret=digest(b"WebAppData",b"local-agent-test","sha256")
            print(json.dumps({"server":runner.addresses[0][1],"owner":signed(secret,13),"foreign":signed(secret,14)}),flush=True)
            await stop.wait()
        finally:
            await runner.cleanup()
        assert not unauthorized
        print(json.dumps({"effects":[[kind,key,flag] for kind,key,value,flag in operations]}),flush=True)


if __name__=="__main__":
    asyncio.run(main())
