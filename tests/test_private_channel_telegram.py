import asyncio
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from telethon import TelegramClient, errors
from telethon.tl import types

from ready_plugins import private_channel_telegram as tg


NOW = datetime.now(timezone.utc)
INVITE = "https://t.me/+ABCDEFGHIJKL"


class MockClient:
    def __init__(self):
        self.by_request = defaultdict(deque)
        self.calls = []
        self.dialogs = []

    def queue(self, cls, *items):
        self.by_request[cls].extend(items)

    async def __call__(self, request, *, flood_sleep_threshold):
        assert flood_sleep_threshold == 0
        self.calls.append(request)
        bucket = self.by_request[type(request)]
        assert bucket, f"Unexpected request {type(request).__name__}"
        result = bucket.popleft()
        if isinstance(result, BaseException):
            raise result
        return result

    async def iter_dialogs(self, *, limit):
        assert limit == 200
        for entity in self.dialogs:
            yield NS(entity=entity)


def channel(id_=1, username=None):
    return types.Channel(id_, "Delivery", types.ChatPhotoEmpty(), NOW,
                         creator=True, broadcast=True, access_hash=-30, username=username)


def exported(*, link=INVITE, requested=True, hours=24):
    return types.ChatInviteExported(link, 10, NOW, title="FunPay order · join request",
                                    request_needed=requested, expire_date=NOW + timedelta(hours=hours))


def imports(*rows, requested):
    return NS(importers=[types.ChatInviteImporter(id_, NOW, requested=requested) for id_ in rows],
              users=[], count=len(rows))


def member(id_=2):
    return NS(participant=types.ChannelParticipant(id_, NOW))


def creator(id_):
    return NS(participant=types.ChannelParticipantCreator(id_, types.ChatAdminRights()))


def admin(*, promoted_by=10, rank="FunPay transfer"):
    return NS(participant=types.ChannelParticipantAdmin(2, promoted_by, NOW, types.ChatAdminRights(other=True),
                                                        can_edit=True, rank=rank))


def test_create_is_private_and_uncertain_create_is_not_replayed():
    async def run():
        client = MockClient()
        gateway = tg.TelegramChannelGateway(client)
        client.queue(tg.CreateChannelRequest, NS(chats=[channel()]), TimeoutError())
        assert await gateway.create_private("Delivery", "abc_123") == (1, -30)
        create = client.calls[0]
        assert create.broadcast and not create.megagroup and create.about == "FunPay delivery: abc_123"
        with pytest.raises(tg.AmbiguousOperation):
            await gateway.create_private("Delivery", "different")
        assert len(client.calls) == 2

        client.dialogs = [channel(2, "publicname"), channel(3), channel(1)]
        client.queue(tg.GetFullChannelRequest, NS(full_chat=NS(about="different")),
                     NS(full_chat=NS(about=create.about)))
        assert await gateway.find_created("Delivery", "abc_123") == (1, -30)
    asyncio.run(run())


def test_submit_mutation_only_once_with_real_telethon_class(monkeypatch):
    from unittest.mock import AsyncMock
    async def run():
        client = TelegramClient(None, 1, "dummy")
        sender = AsyncMock(side_effect=errors.ServerError(None, "TEMPORARY"))
        monkeypatch.setattr(client._sender, "send", sender)
        with pytest.raises(tg.AmbiguousOperation):
            await tg.TelegramChannelGateway(client).create_private("Delivery", "marker")
        sender.assert_awaited_once()
    asyncio.run(run())


def test_invite_requires_join_request_and_expiration_and_reuses_active_link():
    async def run():
        client, gateway = MockClient(), None
        gateway = tg.TelegramChannelGateway(client)
        client.queue(tg.GetExportedChatInvitesRequest, NS(invites=[], count=0),
                     NS(invites=[exported()], count=1))
        client.queue(tg.ExportChatInviteRequest, exported())
        assert await gateway.make_invite(1, -30) == INVITE
        assert await gateway.make_invite(1, -30) == INVITE
        creates = [call for call in client.calls if isinstance(call, tg.ExportChatInviteRequest)]
        assert len(creates) == 1 and creates[0].request_needed and not creates[0].usage_limit
        assert timedelta(hours=23) < creates[0].expire_date - NOW < timedelta(hours=25)
    asyncio.run(run())


def test_resolve_checks_exact_user_and_rejects_bots_channels_and_name_mismatch():
    async def run():
        client = MockClient()
        gateway = tg.TelegramChannelGateway(client)
        normal = types.User(2, access_hash=-20, username="BuyerName")
        bot = types.User(3, access_hash=-40, bot=True, username="BuyerName")
        client.queue(tg.ResolveUsernameRequest,
                     NS(peer=types.PeerUser(2), users=[normal]),
                     NS(peer=types.PeerUser(3), users=[bot]),
                     NS(peer=types.PeerChannel(2), users=[normal]),
                     NS(peer=types.PeerUser(2), users=[normal]))
        assert await gateway.resolve_buyer("@buyername") == (2, -20)
        assert client.calls[0].username == "buyername"
        for name in ("BuyerName", "BuyerName", "UnmatchedName"):
            with pytest.raises(tg.BuyerUnavailable):
                await gateway.resolve_buyer(name)
    asyncio.run(run())


def test_join_only_approves_exact_pending_buyer_on_verified_order_invite():
    async def run():
        client = MockClient()
        gateway = tg.TelegramChannelGateway(client)
        client.queue(tg.GetExportedChatInviteRequest, NS(invite=exported()), NS(invite=exported()))
        client.queue(tg.GetParticipantRequest, errors.UserNotParticipantError(None),
                     errors.UserNotParticipantError(None), member())
        client.queue(tg.GetChatInviteImportersRequest, imports(42, requested=True), imports(42, 2, requested=True))
        client.queue(tg.HideChatJoinRequestRequest, NS())
        assert not await gateway.verify_or_admit_buyer(1, -30, INVITE, 2, -20)
        assert await gateway.verify_or_admit_buyer(1, -30, INVITE, 2, -20)
        approvals = [call for call in client.calls if isinstance(call, tg.HideChatJoinRequestRequest)]
        assert len(approvals) == 1 and approvals[0].user_id.user_id == 2 and approvals[0].approved
        assert all(call.link == INVITE for call in client.calls if isinstance(call, tg.GetChatInviteImportersRequest))
    asyncio.run(run())


def test_join_requires_link_provenance_even_for_existing_member():
    async def run():
        client = MockClient()
        gateway = tg.TelegramChannelGateway(client)
        client.queue(tg.GetExportedChatInviteRequest, NS(invite=exported()), NS(invite=exported()))
        client.queue(tg.GetParticipantRequest, member(), member())
        client.queue(tg.GetChatInviteImportersRequest, imports(42, requested=False), imports(2, requested=False))
        assert not await gateway.verify_or_admit_buyer(1, -30, INVITE, 2, -20)
        assert await gateway.verify_or_admit_buyer(1, -30, INVITE, 2, -20)
        assert not any(isinstance(call, tg.HideChatJoinRequestRequest) for call in client.calls)
    asyncio.run(run())


def password_flow(client, monkeypatch):
    checks = deque(["check-one", "check-two"])
    def compute(state, password):
        assert password == "private password"
        return checks.popleft()
    monkeypatch.setattr(tg, "compute_check", compute)
    client.queue(tg.GetPasswordRequest, NS(has_password=True), NS(has_password=True))
    client.queue(tg.GetPasswordSettingsRequest, NS())


def test_transfer_verifies_owner_and_is_idempotent_after_ambiguous_success(monkeypatch):
    async def run():
        client = MockClient()
        gateway = tg.TelegramChannelGateway(client)
        password_flow(client, monkeypatch)
        client.queue(tg.GetParticipantRequest, member(), creator(10), creator(2), creator(2))
        client.queue(tg.EditAdminRequest, NS())
        client.queue(tg.EditChatCreatorRequest, TimeoutError())
        assert await gateway.transfer_owner(1, -30, 2, -20, "private password")
        assert await gateway.transfer_owner(1, -30, 2, -20, "")
        edits = [call for call in client.calls if isinstance(call, tg.EditChatCreatorRequest)]
        assert len(edits) == 1 and edits[0].password == "check-two"
        promote = next(call for call in client.calls if isinstance(call, tg.EditAdminRequest))
        assert promote.admin_rights.other and not promote.admin_rights.add_admins
    asyncio.run(run())


def test_known_session_age_failure_only_demotes_our_temp_admin(monkeypatch):
    async def run():
        client = MockClient()
        gateway = tg.TelegramChannelGateway(client)
        password_flow(client, monkeypatch)
        client.queue(tg.GetParticipantRequest, member(), creator(10), creator(10), admin())
        client.queue(tg.EditAdminRequest, NS(), NS())
        client.queue(tg.EditChatCreatorRequest, errors.SessionTooFreshError(None, 1800))
        with pytest.raises(errors.SessionTooFreshError) as failure:
            await gateway.transfer_owner(1, -30, 2, -20, "private password")
        assert failure.value.seconds == 1800
        edits = [call for call in client.calls if isinstance(call, tg.EditAdminRequest)]
        assert len(edits) == 2 and edits[-1].rank == "" and not edits[-1].admin_rights.other
    asyncio.run(run())


def test_transfer_honors_flood_wait_without_follow_up_requests(monkeypatch):
    async def run():
        client = MockClient()
        gateway = tg.TelegramChannelGateway(client)
        password_flow(client, monkeypatch)
        client.queue(tg.GetParticipantRequest, member(), creator(10))
        client.queue(tg.EditAdminRequest, NS())
        client.queue(tg.EditChatCreatorRequest, errors.FloodWaitError(None, 120))
        with pytest.raises(errors.FloodWaitError) as failure:
            await gateway.transfer_owner(1, -30, 2, -20, "private password")
        assert failure.value.seconds == 120
        assert isinstance(client.calls[-1], tg.EditChatCreatorRequest)
    asyncio.run(run())
