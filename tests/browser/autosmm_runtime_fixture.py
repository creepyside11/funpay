"""Offline route: saved AutoSmm → real FunPay parsers/Runner → bot hooks → SQL.

The transport knows only the synthetic shop below. It cannot reach a real
FunPay account, Telegram, an AI endpoint or an SMM provider.
"""
import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import socket
import tempfile
from types import SimpleNamespace as N
from unittest.mock import AsyncMock, Mock, patch

from catalog_db_fixture import LocalPool, bot
from FunPayAPI import Account
from FunPayAPI.updater import events
from FunPayAPI.updater.runner import Runner
from miniapp_server import Dashboard
from ready_plugins.auto_smm_order import RELEASE_SCHEMA


OLD = "OLDVIEWS"
FRESH = "NEWVIEWS"
PUBLISHED = "BULKVW24"
SHOP = 8
OWNER = 13
BUYER = 27
CHAT = 907
LEGACY_TITLE = "★ Просмотры для видео — ранее опубликовано"
NEW_TITLE = "★ Просмотры для нового видео"


def sale_row(uid, timestamp, description):
    shown=timestamp.astimezone(timezone(timedelta(hours=3)))
    month=("января","февраля","марта","апреля","мая","июня","июля","августа","сентября","октября","ноября","декабря")[shown.month-1]
    return f"""
    <a class="tc-item info" href="/orders/{uid}/" data-created-at="{timestamp.isoformat()}">
      <div class="tc-order">#{uid}</div>
      <div class="order-desc"><div>{description}</div><div class="text-muted">Видео, Просмотры</div></div>
      <div class="tc-price">123.50 ₽</div>
      <div class="media-user-name"><span data-href="/users/{BUYER}/">viewer_name</span></div>
      <div class="tc-date-time">{shown.day} {month} {shown.year}, {shown:%H:%M:%S}</div>
    </a>"""


def detail(uid, lot, bought_at, units, title):
    return {
        "order_uid":uid,"status":"paid","section":{"type_id":"lot","local_id":18},
        "seller":{"user_id":SHOP,"name":"fixture_shop"},"buyer":{"user_id":BUYER,"name":"viewer_name"},
        "chat":{"node_id":CHAT},"currency":"RUB","amount":"123.50",
        "created_at":bought_at.isoformat(),"paid_at":bought_at.isoformat(),
        "type_data":{"offer":{"id":lot},"amount":str(units),"fields":{
            "summary":{"value":{"ru":title,"en":"Video Views"},"name":"Описание","field_type_id":"text"},
        }},
    }


async def wait_for(ready, description):
    try:
        async with asyncio.timeout(4):
            while not await ready():
                await asyncio.sleep(.025)
    except TimeoutError as exc:
        raise AssertionError(description) from exc


async def main():
    db = bot.Database("offline-fixture")
    pool=LocalPool()
    execute=db.execute

    async def preupgrade_schema(query,*args):
        if query!=RELEASE_SCHEMA:
            return await execute(query,*args)
        return "fixture startup before cutover existed"

    with patch("bot.asyncpg.create_pool",new=AsyncMock(return_value=pool)), \
         patch.object(db,"execute",preupgrade_schema), \
         patch.object(db,"seed_official_plugins",new=AsyncMock()), \
         patch.object(db,"seed_official_playerok_plugins",new=AsyncMock()):
        await db.connect()
    await db.execute("""
        INSERT INTO funpay_users(telegram_id,notify_messages,notify_new_orders,notify_order_status,autoreply_enabled)
        VALUES(13,FALSE,FALSE,FALSE,FALSE);
        INSERT INTO marketplace_accounts(id,telegram_id,marketplace,label,external_id,proxy_enc,credential_enc)
        VALUES(9,13,'funpay','Synthetic shop','8','fixture','fixture');
    """)
    await db.execute((Path(__file__).parent/"fixtures"/"autosmm-v14.sql").read_text())
    await db.execute("""
        INSERT INTO autosmm_settings(telegram_id,api_token_enc,ai_model)
        VALUES(13,'never-sent-test-key','fixture-existing-model');
        INSERT INTO autosmm_lot_rules(telegram_id,lot_id,lot_title,service_id,quantity_per_unit,created_at,
            min_units,max_units,marker)
        VALUES(13,'55',$$★ Просмотры для видео — ранее опубликовано$$,78,2,NOW()-INTERVAL '15 days',
            20,200,$${"ru":"★ Просмотры для видео — ранее опубликовано","en":"Video Views"}$$);
        INSERT INTO autosmm_jobs(telegram_id,order_id,chat_id,chat_name,buyer_id,rule_id,lot_title,service_id,
            quantity_per_unit,purchased_units,total_quantity,seller_id,prompt_state,prompt_next_at)
        SELECT 13,'OLDVIEWS','907','viewer_name',27,id,lot_title,78,2,43,86,8,'pending',NOW()-INTERVAL '1 hour'
        FROM autosmm_lot_rules WHERE lot_id='55';
    """)
    await db.execute("""
        INSERT INTO funpay_plugins(telegram_id,uuid,filename,name,version,description,credits,source,enabled)
        VALUES(13,$1,'AutoSmm.py','AutoSmm','1.4.0','fixture old module','fixture','test-only old placeholder',TRUE)
    """,bot.AUTO_SMM_PLUGIN_UUID)
    original_order=await db.fetchrow("SELECT * FROM autosmm_jobs WHERE order_id=$1",OLD)
    original_binding=await db.fetchrow("SELECT * FROM autosmm_lot_rules WHERE lot_id='55'")
    assert "cutover_paid_at" not in original_order and "seller_id" not in original_binding
    with patch("bot.asyncpg.create_pool",new=AsyncMock(return_value=pool)), \
         patch.object(db,"seed_official_playerok_plugins",new=AsyncMock()):
        await db.connect()  # Production seed replaces the already installed official module.
    await db.execute("UPDATE autosmm_fulfillment_release SET starts_at=NOW()-INTERVAL '3 minutes'")
    cutover=(await db.fetchrow("SELECT starts_at FROM autosmm_fulfillment_release"))["starts_at"]
    fresh_time=datetime.now(timezone.utc)-timedelta(seconds=5)
    previous=cutover-timedelta(days=2)
    records={OLD:detail(OLD,55,previous,43,LEGACY_TITLE), FRESH:detail(FRESH,55,fresh_time,17,LEGACY_TITLE)}
    looked_up, provider_adds, sent, published, network = [], [], [], [], []

    def offline(*_args,**_kwargs):
        network.append(True)
        raise AssertionError("all non-fixture network access is blocked")

    def request(method,url,*args,**kwargs):
        if method=="get" and url in {"https://funpay.com/orders/trade","https://funpay.com/orders/trade?state=paid"}:
            body="<html><body data-app-data='{\"locale\":\"ru\"}'><div class='user-link-name'>fixture_shop</div><h1>Мои продажи</h1>"
            body+="".join(sale_row(uid,datetime.fromisoformat(item["created_at"]),"★ Просмотры…")
                          for uid,item in records.items())
            if url.endswith("?state=paid"):
                # The tolerant sale parser must skip a malformed neighbor,
                # not discard the entire first page of paid transactions.
                body += '<a class="tc-item info"><div class="tc-order">#BADROW</div></a>'
            return N(content=(body+"</body></html>").encode())
        if method=="post" and url=="https://funpay.com/api/orders/get":
            uids=json.loads(kwargs["payload"])["order_uids"]
            looked_up.extend(uids)
            assert OLD not in uids, "historical purchase must not even be looked up by AutoSmm"
            return N(json=lambda:{"status":"SUCCESS","data":{uid:records[uid] for uid in uids}})
        if method=="get" and url=="lots/18/trade":
            return N(content=b'<html><body><div class="user-link-name">fixture_shop</div></body></html>')
        if method=="post" and url=="lots/offerSave":
            fields=args[1]
            assert kwargs["allow_replay"] is False
            assert fields["node_id"]=="18" and fields["fields[summary][ru]"]==NEW_TITLE
            assert str(fields["offer_id"])=="0"
            published.append(fields["fields[summary][ru]"])
            return N(json=lambda:{"data":{"offer":{"id":"65"}}})
        if method=="get" and url=="lots/offerEdit?offer=65":
            return N(content=(f'<form class="form-offer-editor"><input name="offer_id" value="65">'
                              f'<input name="node_id" value="18"><input name="fields[summary][ru]" value="{NEW_TITLE}">'
                              '<input name="fields[summary][en]" value="Video Views">'
                              '<input name="price" value="0.125"><input name="amount" value="1000"></form>').encode())
        if method=="post" and url=="runner/":
            assert kwargs["allow_replay"] is False
            message=json.loads(args[1]["request"])
            assert message["action"]=="chat_message" and message["data"]["node"]==CHAT
            content=message["data"]["content"]
            assert content.startswith(account.bot_character) and OLD not in content
            sent.append(content.removeprefix(account.bot_character))
            # A send response can include the buyer's concurrent answer as
            # its last message. It must not be added to Runner's bot IDs.
            return N(json=lambda:{"response":{"result":True},"objects":[{
                "type":"chat_node","tag":"synthetic-send","data":{
                    "node":{"id":CHAT,"name":f"users-{SHOP}-{BUYER}","silent":False},
                    "messages":[{"id":102,"author":BUYER,"html":'<div class="chat-msg-text">#да NEWVIEWS</div>'}],
                },
            }]})
        raise AssertionError(f"Unrecognized synthetic route: {method} {url}")

    def provider(settings,**payload):
        assert settings["api_token_enc"] == "never-sent-test-key"
        if payload["action"]=="status":
            return {"status":"In progress"}
        assert payload["action"]=="add"
        provider_adds.append(payload)
        return {"order":"fixture-"+str(len(provider_adds))}

    account=Account("not-a-real-credential",locale="ru")
    account.id,account.username,account._Account__initiated=SHOP,"fixture_shop",True
    account.method=request
    account.get_subcategory=lambda _kind,node: N(id=node)
    account.get_user=lambda _owner: N(get_lots=lambda:[])
    runner=Runner(account)
    runtime=bot.AccountRuntime(OWNER,account,runner,account_key=9,account_label="Synthetic shop")
    fake_bot=Mock(send_message=AsyncMock())
    manager=bot.RuntimeManager(fake_bot,db,bot.SecretBox("fixture only"))
    manager.runtimes[OWNER]=runtime
    manager.funpay_account_runtimes[9]=runtime

    async def buyer_message(msg_id,text):
        # Server chat-node metadata is genuinely parsed. The buyer id is
        # never taken from the text or from the numeric chat node alone.
        responses=[{"type":"chat_node","id":CHAT,"tag":"have-it","data":{
            "node":{"id":CHAT,"name":f"users-{SHOP}-{BUYER}","silent":False},"messages":[{
                "id":msg_id,"author":BUYER,"timestamp":int(datetime.now(timezone.utc).timestamp()*1000),
                "html":f'<div class="chat-msg-text">{text}</div>',
            }],
        }}]
        chat={CHAT:"viewer_name"}
        parsed=account.parse_chats_histories(chat,responses)
        delivered=runner.generate_new_message_events(chat,chats=parsed)[CHAT]
        for event in delivered:
            await manager.handle_event(runtime,event)
        return delivered

    async def sale_update():
        emitted=await asyncio.to_thread(runner.parse_updates,[{
            "type":"orders_counters","tag":"trade","data":{"buyer":0,"seller":len(records)},
        }])
        for event in emitted:
            await manager.handle_event(runtime,event)
        return emitted

    async def state(uid,status):
        row=await db.fetchrow("SELECT * FROM autosmm_jobs WHERE telegram_id=13 AND order_id=$1",uid)
        return row if row and row["status"]==status else None

    with tempfile.TemporaryDirectory(prefix="funpay-autosmm-runtime-") as work, \
         patch.object(socket.socket,"connect",offline),patch.object(socket.socket,"connect_ex",offline):
        manager.plugins.root=Path(work)
        await manager.plugins.load_runtime(OWNER,runtime)
        try:
            controls=Dashboard("fixture",db,manager).controls
            installed=manager.plugins.runtimes[OWNER].plugins[bot.AUTO_SMM_PLUGIN_UUID]
            assert installed.enabled
            module=installed.module
            module._smm_request=provider
            assert module.VERSION=="1.5.1"
            menu=await controls.menu(OWNER,runtime,{"tool":"plugin","uuid":bot.AUTO_SMM_PLUGIN_UUID})
            assert any("Массовое выставление" in item["label"]
                       for block in menu["blocks"] for row in block["rows"] for item in row)
            settings=await db.fetchrow("SELECT * FROM autosmm_settings WHERE telegram_id=13")
            assert (settings["api_token_enc"],settings["ai_model"])==("never-sent-test-key","fixture-existing-model")
            runner.last_messages_ids[CHAT]=100
            assert len(await buyer_message(101,"https://t.me/legacy-fresh"))==1

            async def waiting_for_initial_purchase():
                return bool(module._early_links)

            await wait_for(waiting_for_initial_purchase,"early link must arrive via actual buyer event")
            initial=await sale_update()
            assert [e.order.id for e in initial if isinstance(e,events.InitialOrderEvent)]==[OLD,FRESH]
            async def waiting_for_legacy_confirmation():
                return len(sent)==1 and await state(FRESH,"link_confirmation")

            await wait_for(waiting_for_legacy_confirmation,"a fresh startup sale uses the previous binding")
            assert len(sent)==1 and "#да NEWVIEWS" in sent[0] and "https://t.me/legacy-fresh" in sent[0]
            assert 102 not in runner.by_bot_ids.get(CHAT,[])
            legacy_rule=await db.fetchrow("SELECT * FROM autosmm_lot_rules WHERE lot_id='55'")
            archived=await db.fetchrow("SELECT * FROM autosmm_jobs WHERE order_id=$1",OLD)
            assert (legacy_rule["seller_id"],legacy_rule["node_id"],archived["cutover_paid_at"])==(None,None,None)
            assert original_binding=={key:legacy_rule[key] for key in original_binding}
            assert original_order=={key:archived[key] for key in original_order}
            assert OLD not in looked_up and not provider_adds
            # Simulate deployment overlap or repeated delivery with an actual
            # second plugin module. Its in-memory locks are independent; both
            # workers must meet at the durable PostgreSQL claim.
            replica=bot.RuntimeManager(fake_bot,db,bot.SecretBox("fixture only"))
            replica.runtimes[OWNER]=runtime
            replica.funpay_account_runtimes[9]=runtime
            replica.plugins.root=Path(work)/"replica"
            await replica.plugins.load_runtime(OWNER,runtime)
            mirror=replica.plugins.runtimes[OWNER].plugins[bot.AUTO_SMM_PLUGIN_UUID].module
            assert mirror is not module and mirror._submitting_job_ids is not module._submitting_job_ids
            mirror._smm_request=provider
            base_detail=module._order_details
            began, release = asyncio.Event(), asyncio.Event()
            participants=[]

            def suspend_until_claim(worker,delegate):
                async def pause(uid,*args,**kwargs):
                    if uid==FRESH and not release.is_set():
                        participants.append(worker)
                        if len(participants)==2:
                            began.set()
                        await release.wait()
                    return await delegate(uid,*args,**kwargs)
                return pause

            module._order_details=suspend_until_claim(module,base_detail)
            mirror._order_details=suspend_until_claim(mirror,mirror._order_details)
            try:
                approval,=await buyer_message(102,"#да NEWVIEWS")
                await replica.handle_event(runtime,approval)
                await asyncio.wait_for(began.wait(),timeout=3)
                assert set(participants)=={module,mirror} and not provider_adds
                assert module._submitting_job_ids and mirror._submitting_job_ids
                release.set()
                await wait_for(lambda:state(FRESH,"submitted"),"fresh sale must be delivered once")
                await buyer_message(103,"#да NEWVIEWS")
                assert not await buyer_message(103,"#да NEWVIEWS"), "Runner must deduplicate identical message ids"
            finally:
                release.set()
                module._order_details=base_detail
                await replica.plugins.stop_runtime(OWNER)
            assert provider_adds==[{"action":"add","service":78,"link":"https://t.me/legacy-fresh","quantity":34}]

            # Approved bulk-form output enters the real Account.save_lot,
            # FunPay reply parser and the validated own-listing editor.
            payload={"node_id":"18","offer_id":"0","amount":"1000","price":"0.125","active":"on",
                     "fields[summary][ru]":NEW_TITLE,"fields[summary][en]":"Video Views",
                     "fields[desc][ru]":"Отправьте ссылку","fields[desc][en]":"Send a link"}
            assert await module._publish_one({"service":79,"min":5},payload,None,set(),{},asyncio.Lock(),{},set())=="привязано"
            binding=await db.fetchrow("SELECT seller_id,node_id,service_id FROM autosmm_lot_rules WHERE lot_id='65'")
            assert binding=={"seller_id":SHOP,"node_id":18,"service_id":79}
            records[PUBLISHED]=detail(PUBLISHED,65,datetime.now(timezone.utc)-timedelta(seconds=1),250,NEW_TITLE)
            next_events=await sale_update()
            assert [e.order.id for e in next_events if isinstance(e,events.NewOrderEvent)]==[PUBLISHED]
            async def waiting_for_new_prompt():
                return any("Заказ #BULKVW24 принят" in m for m in sent) and await state(PUBLISHED,"awaiting_link")

            await wait_for(waiting_for_new_prompt,"a new bulk-created lot opens a live job")
            assert any("Заказ #BULKVW24 принят" in m for m in sent)
            await buyer_message(104,"https://t.me/bulk-fresh")
            await wait_for(lambda:state(PUBLISHED,"link_confirmation"),"new lot gets a link confirmation")
            await buyer_message(105,"#да BULKVW24")
            await wait_for(lambda:state(PUBLISHED,"submitted"),"new lot reaches simulated provider")
            assert provider_adds[-1]=={"action":"add","service":79,"link":"https://t.me/bulk-fresh","quantity":250}
            # No Runner notification: a fresh actual trade row and a scalar
            # "lot" in the API response identify the AutoSmm binding even
            # with a missing summary. A later real NewOrderEvent must not
            # duplicate the request. No provider order until buyer approves.
            uid = "MISSEDV2"
            records[uid] = detail(uid,65,datetime.now(timezone.utc)-timedelta(seconds=1),250,NEW_TITLE)
            records[uid]["type_data"].pop("offer")
            records[uid]["type_data"].update(lot="65", fields={})
            await module._poll_linked_sales(OrderedDict())
            late = await sale_update()
            assert [e.order.id for e in late if isinstance(e,events.NewOrderEvent)] == [uid]
            await module._poll_linked_sales(OrderedDict())
            assert (await state(uid,"awaiting_link"))["prompt_state"]=="sent"
            assert sum(f"Заказ #{uid} принят" in m for m in sent)==1
            assert len(provider_adds)==2 and len(published)==1 and OLD not in looked_up and not network
            assert await db.fetchrow("SELECT * FROM autosmm_jobs WHERE order_id=$1",OLD)==archived
        finally:
            await manager.plugins.stop_runtime(OWNER)
    print(json.dumps({"runtime":{"submissions":len(provider_adds),"sent":len(sent),"history":OLD in looked_up}}),flush=True)


if __name__=="__main__":
    asyncio.run(main())
