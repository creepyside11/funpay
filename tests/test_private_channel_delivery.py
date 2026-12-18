import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from FunPayAPI.common.enums import OrderStatuses
from ready_plugins import PrivateChannelDelivery as delivery
from ready_plugins.private_channel_telegram import AmbiguousOperation


def plugin():
    fp = Mock(id=8)
    db = Mock(execute=AsyncMock(),fetchrow=AsyncMock(),fetch=AsyncMock())
    service = Mock(get_2fa_password=AsyncMock(return_value="fake-2fa"))
    service.secrets.encrypt.side_effect=lambda value:"encrypted:"+value
    service.secrets.decrypt.side_effect=lambda value:value.removeprefix("encrypted:")
    card=NS(runtime=NS(telegram_id=80,account_key=4,runner=NS(users_ids={111:19})),
            account=fp,plugin_manager=NS(db=db,telethon_service=service))
    return delivery.PrivateChannelPlugin(card)


def test_lot_match_uses_an_exact_id_or_a_prefix_marker_only():
    async def run():
        p=plugin()
        p.db.fetchrow.return_value={"lot_id":51}
        assert (await p.find_lot(NS(lot_id=51),NS(title="Unrelated")))["lot_id"]==51
        assert p.db.fetchrow.call_args.args[1:] == (80,4,51)
        assert not await p.find_lot(NS(lot_id=51),NS(lot_id=99))
        assert not await p.find_lot(NS(description="Text [pc-1234567890]"),NS(title="Similar"))
        assert not await p.find_lot(NS(description="[pc-1234567890] Good"),NS(title="[pc-123456789a] Another"))
        assert await p.find_lot(NS(description="[pc-1234567890] Good"),NS(title=""))
        assert p.db.fetchrow.call_args.args[1:] == (80,4,"pc-1234567890")
        assert delivery.find_offer_id(NS(lot_id=51,html='<a href="/lots/offer?id=72">Лот</a>'))==(None, True)
    asyncio.run(run())


def test_enqueue_paid_bound_order_and_holds_multi_quantity():
    async def run():
        p=plugin()
        p.raw_config=AsyncMock(return_value={"armed":True,"session_id":7,"prefix":"Тестовый канал"})
        p.db.fetchrow.return_value={"lot_id":51}
        shortcut=NS(id="TEST001",buyer_id=19,chat_id="users-8-19",status=OrderStatuses.PAID,lot_id=51)
        real=NS(id=shortcut.id,seller_id=9,buyer_id=19,status=OrderStatuses.PAID,chat_id=111,amount=1)
        p.fp.get_order.return_value=real
        await p.enqueue(shortcut)
        p.db.execute.assert_not_awaited()
        real.seller_id=8
        real.status=OrderStatuses.REFUNDED
        await p.enqueue(shortcut)
        p.db.execute.assert_not_awaited()
        real.status=OrderStatuses.PAID
        await p.enqueue(shortcut)
        params=p.db.execute.call_args.args
        assert params[1:8]==(80,4,shortcut.id,19,"111",51,7)
        assert params[-1]=="queued"
        assert "ON CONFLICT" in params[0] and "c.session_id=$7" in params[0]
        real.amount=2
        await p.enqueue(shortcut)
        assert p.db.execute.call_args.args[-1]=="review"
        p.fp.send_message.assert_not_called()
    asyncio.run(run())


def test_join_identity_only_from_paid_order_buyer_and_their_chat():
    async def run():
        p=plugin()
        p.raw_config=AsyncMock(return_value={"armed":True})
        gateway=NS(resolve_buyer=AsyncMock(return_value=(1234,5678)))
        p.gateway=AsyncMock(return_value=gateway)
        p.db.fetchrow.return_value={"chat":"users-8-19","order_uid":"TEST001"}
        for msg in (
            NS(author_id=19,chat_id=999,text="#канал TEST001 @Recipient"),
            NS(author_id=8,chat_id="users-8-19",text="#канал TEST001 @Recipient"),
            NS(author_id=19,chat_id="users-8-19",text="@Recipient"),
            NS(author_id=19,chat_id="users-8-19",text="#канал TEST001 @Recipient",by_bot=True),
        ):
            await p.identify(msg)
        gateway.resolve_buyer.assert_not_awaited()
        await p.identify(NS(author_id=19,chat_id=111,text="#канал TEST001 @Recipient"))
        assert p.db.fetchrow.call_args.args[1:]==(80,4,"TEST001",19)
        assert p.db.execute.call_args.args[1:]==(80,4,"TEST001",1234,5678,"Recipient")
        assert "tg_user IS NULL" in p.db.execute.call_args.args[0]
    asyncio.run(run())


def test_worker_only_prompts_confirmation_after_verified_handoff():
    async def run():
        p=plugin()
        p.raw_config=AsyncMock(return_value={"armed":True,"session_id":7})
        p.order_still_paid=AsyncMock(return_value=True)
        p.db.get_plugin_telethon_session=AsyncMock(return_value={"password_enc":"encrypted-test"})
        gateway=NS(create_private=AsyncMock(return_value=(100,-200)),
                   make_invite=AsyncMock(return_value="https://t.me/+ABCDEFGHIJK"),
                   verify_or_admit_buyer=AsyncMock(return_value=False),transfer_owner=AsyncMock(return_value=False))
        p.gateway=AsyncMock(return_value=gateway)
        job={"owner":80,"account":4,"order_uid":"TEST001","buyer":19,"session_id":7,
             "stage":"queued","tg_user":None,"title":"Test","marker":"abcdef","join_until":datetime.now(timezone.utc)+timedelta(days=1)}
        async def change(row,stage,seconds=0,**updates):
            assert row is job
            job.update(updates,stage=stage)
            return job
        p.update=change

        await p.step(job)
        assert job["stage"]=="channel" and job["channel_id"]==100
        assert p.service.get_2fa_password.await_count==0
        await p.step(job)
        assert job["stage"]=="invited" and job["invite_enc"].startswith("encrypted:")
        assert p.fp.send_message.call_count==1 and "#канал TEST001" in p.fp.send_message.call_args.args[1]
        job.update(tg_user=1234,tg_hash=5678)
        await p.step(job)
        gateway.transfer_owner.assert_not_awaited()
        gateway.verify_or_admit_buyer.return_value=True
        await p.step(job)
        assert job["stage"]=="checking"
        await p.step(job)
        assert job["stage"]=="checking" and p.fp.send_message.call_count==1
        gateway.transfer_owner.return_value=True
        await p.step(job)
        assert job["stage"]=="handed" and p.fp.send_message.call_count==1
        gateway.transfer_owner.assert_awaited_with(100,-200,1234,5678,"fake-2fa")
        await p.step(job)
        assert job["stage"]=="done"
        assert p.fp.send_message.call_count==2 and "права" in p.fp.send_message.call_args.args[1].lower()
        assert "fake-2fa" not in repr(p.fp.send_message.call_args_list)
    asyncio.run(run())


def test_ambiguous_creation_is_never_repeated_and_refund_blocks_transfer():
    async def run():
        p=plugin()
        p.raw_config=AsyncMock(return_value={"armed":True,"session_id":7})
        p.order_still_paid=AsyncMock(return_value=True)
        p.db.get_plugin_telethon_session=AsyncMock(return_value={"password_enc":"encrypted-test"})
        gateway=NS(create_private=AsyncMock(side_effect=AmbiguousOperation),find_created=AsyncMock(return_value=None),
                   transfer_owner=AsyncMock())
        p.gateway=AsyncMock(return_value=gateway)
        job={"order_uid":"TEST001","buyer":19,"session_id":7,"stage":"queued","title":"Test",
             "marker":"abcdef","join_until":datetime.now(timezone.utc)+timedelta(days=1)}
        async def change(row,stage,seconds=0,**updates):
            job.update(updates,stage=stage)
            return job
        p.update=change
        await p.step(job)
        assert job["stage"]=="creating"
        await p.step(job)
        assert job["stage"]=="review" and job["last_error"]=="creation_unconfirmed"
        gateway.create_private.assert_awaited_once()
        p.order_still_paid.return_value=False
        job["stage"]="checking"
        await p.step(job)
        assert job["stage"]=="cancelled"
        gateway.transfer_owner.assert_not_awaited()
        p.fp.send_message.assert_not_called()
    asyncio.run(run())


def test_unarmed_channel_delivery_does_not_read_or_touch_real_orders():
    async def run():
        p = plugin()
        p.raw_config = AsyncMock(return_value={"armed": False, "session_id": 7})
        order = NS(id="TEST001", buyer_id=19, chat_id="users-8-19",
                   status=OrderStatuses.PAID, lot_id=51)
        await p.enqueue(order)
        p.fp.get_order.assert_not_called()
        p.fp.send_message.assert_not_called()
        p.db.execute.assert_not_awaited()
        assert await p.gateway({"session_id": 7}, {"armed": False, "session_id": 7}) is None
        p.service.get_client_by_session.assert_not_called()
    asyncio.run(run())
