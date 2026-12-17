"""Read-biased Telegram operations for delivering one private broadcast channel."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone

from telethon import TelegramClient, errors
from telethon.password import compute_check
from telethon.tl import types
from telethon.tl.functions.account import GetPasswordRequest, GetPasswordSettingsRequest
from telethon.tl.functions.channels import CreateChannelRequest, EditAdminRequest, GetFullChannelRequest, GetParticipantRequest
from telethon.tl.functions.contacts import ResolveUsernameRequest
from telethon.tl.functions.messages import (
    EditChatCreatorRequest,
    ExportChatInviteRequest,
    GetChatInviteImportersRequest,
    GetExportedChatInviteRequest,
    GetExportedChatInvitesRequest,
    HideChatJoinRequestRequest,
)

_INVITE_TITLE = "FunPay order · join request"
_TRANSFER_RANK = "FunPay transfer"
_INVITE_LINK = re.compile(r"https://t[.]me/(?:[+]|joinchat/)[A-Za-z0-9_-]{8,128}")
_USERNAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}")
_MUTATION_UNKNOWN = (OSError, TimeoutError, errors.ServerError, errors.TimedOutError, errors.TimedoutError)
_PARTICIPANT_MISSING = (errors.UserNotParticipantError, errors.ChannelParicipantMissingError)
_INVITE_MISSING = (errors.InviteHashEmptyError, errors.InviteHashExpiredError, errors.InviteHashInvalidError)


class GatewayError(RuntimeError):
    """The operation cannot be verified or would violate a delivery invariant."""


class BuyerUnavailable(GatewayError):
    """The exact username does not resolve to a regular Telegram user."""


class AmbiguousOperation(GatewayError):
    """A mutation may have succeeded. Persist the state and reconcile before retrying."""


def _positive_id(value):
    return type(value) is int and 0 < value < 2**63


def _access_hash(value):
    return type(value) is int and -(2**63) <= value < 2**63 and value != 0


def _channel_refs(channel_id, access_hash):
    if not _positive_id(channel_id) or not _access_hash(access_hash):
        raise GatewayError("Неверные данные Telegram-канала.")
    return types.InputChannel(channel_id, access_hash), types.InputPeerChannel(channel_id, access_hash)


def _user_refs(user_id, user_hash):
    if not _positive_id(user_id) or not _access_hash(user_hash):
        raise BuyerUnavailable("Неверные данные Telegram-покупателя.")
    return types.InputUser(user_id, user_hash), types.InputPeerUser(user_id, user_hash)


def _utc(value):
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _private_channel_identity(entity, title):
    if (isinstance(entity, types.Channel) and entity.creator and entity.broadcast and not entity.megagroup
            and not entity.username and not any(u.active for u in (entity.usernames or ()))
            and entity.title == title and _positive_id(entity.id) and _access_hash(entity.access_hash)):
        return entity.id, entity.access_hash
    return None


def _creation_details(title, marker):
    if not isinstance(title, str) or not 1 <= len(title) <= 128 or title != title.strip() or "\n" in title:
        raise GatewayError("Недопустимое название Telegram-канала.")
    if not isinstance(marker, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", marker):
        raise GatewayError("Недопустимый ключ восстановления Telegram-канала.")
    return f"FunPay delivery: {marker}"


def _is_order_invite(invite, *, active=False):
    if not isinstance(invite, types.ChatInviteExported):
        return False
    if (invite.title != _INVITE_TITLE or not invite.request_needed or invite.permanent
            or not _INVITE_LINK.fullmatch(invite.link or "") or _utc(invite.expire_date) is None):
        return False
    return not active or (not invite.revoked and _utc(invite.expire_date) > datetime.now(timezone.utc))


class TelegramChannelGateway:
    """Operate only on the explicit channel, invite, and frozen buyer identity."""

    def __init__(self, client):
        self.client = client

    async def _read(self, request):
        return await self.client(request, flood_sleep_threshold=0)

    async def _mutate(self, request):
        if isinstance(self.client, TelegramClient):
            # Telethon 1.44's public __call__ retries server errors automatically.
            # These requests already contain exact input references. Submit once to
            # the pinned client's MTProto sender and let our caller reconcile.
            return await self.client._sender.send(request)
        return await self.client(request, flood_sleep_threshold=0)

    async def create_private(self, title, marker) -> tuple[int, int]:
        about = _creation_details(title, marker)
        try:
            result = await self._mutate(CreateChannelRequest(
                title=title, about=about, broadcast=True, megagroup=False,
            ))
        except _MUTATION_UNKNOWN as exc:
            raise AmbiguousOperation("Telegram не подтвердил создание канала. Сначала проверьте, не создан ли он.") from exc
        matches = [ident for entity in getattr(result, "chats", ())
                   if (ident := _private_channel_identity(entity, title))]
        if len(matches) != 1:
            raise AmbiguousOperation("Созданный Telegram-канал не удалось однозначно определить.")
        return matches[0]

    async def find_created(self, title, marker) -> tuple[int, int] | None:
        about = _creation_details(title, marker)
        matches = set()
        candidates = 0
        async for dialog in self.client.iter_dialogs(limit=200):
            entity = getattr(dialog, "entity", None)
            if not (ident := _private_channel_identity(entity, title)):
                continue
            candidates += 1
            if candidates > 15:
                raise GatewayError("Слишком много одноимённых Telegram-каналов для безопасного восстановления.")
            full = await self._read(GetFullChannelRequest(types.InputChannel(*ident)))
            if getattr(full.full_chat, "about", None) == about:
                matches.add(ident)
        if len(matches) > 1:
            raise GatewayError("Нашлось несколько каналов с ключом заказа. Нужна ручная проверка.")
        return next(iter(matches), None)

    async def make_invite(self, channel_id, access_hash) -> str:
        _, peer = _channel_refs(channel_id, access_hash)
        # Reuse an existing request-only invite following a timeout, without
        # broadening entry permissions or regenerating a working buyer link.
        result = await self._read(GetExportedChatInvitesRequest(peer, types.InputUserSelf(), limit=50))
        valid = [invite for invite in result.invites if _is_order_invite(invite, active=True)]
        if len(valid) > 1:
            raise GatewayError("Нашлось несколько действующих ссылок заказа. Нужна ручная проверка.")
        if valid:
            return valid[0].link
        if result.count > len(result.invites):
            raise GatewayError("Список ссылок неполный: нельзя безопасно создать ещё одну.")
        try:
            invite = await self._mutate(ExportChatInviteRequest(
                peer, expire_date=datetime.now(timezone.utc) + timedelta(days=1),
                request_needed=True, title=_INVITE_TITLE,
            ))
        except _MUTATION_UNKNOWN as exc:
            raise AmbiguousOperation("Telegram не подтвердил создание ссылки. Сначала проверьте существующие ссылки.") from exc
        if not _is_order_invite(invite, active=True):
            raise AmbiguousOperation("Telegram не подтвердил закрытую ссылку с заявкой на вход.")
        return invite.link

    async def resolve_buyer(self, username) -> tuple[int, int]:
        if not isinstance(username, str):
            raise BuyerUnavailable("Укажите точный username обычного аккаунта Telegram.")
        target = username.strip().removeprefix("@")
        if not _USERNAME.fullmatch(target):
            raise BuyerUnavailable("Укажите точный username обычного аккаунта Telegram.")
        try:
            result = await self._read(ResolveUsernameRequest(target))
        except (errors.UsernameInvalidError, errors.UsernameNotOccupiedError) as exc:
            raise BuyerUnavailable("Этот username Telegram не найден.") from exc
        peer = result.peer
        if isinstance(peer, types.PeerUser):
            for user in result.users:
                if (not isinstance(user, types.User) or user.id != peer.user_id or user.bot
                        or user.deleted or user.is_self or user.min or not _access_hash(user.access_hash)):
                    continue
                names = [user.username, *(u.username for u in (user.usernames or ()) if u.active)]
                if any(name and name.casefold() == target.casefold() for name in names):
                    return user.id, user.access_hash
        raise BuyerUnavailable("Этот username не принадлежит обычному аккаунту Telegram.")

    async def _participant(self, channel, user_peer):
        try:
            answer = await self._read(GetParticipantRequest(channel, user_peer))
            return answer.participant
        except _PARTICIPANT_MISSING:
            return None

    async def _linked_importer(self, peer, invite, buyer_id, *, requested):
        offset_date, offset_user = None, types.InputUserEmpty()
        for _ in range(5):
            result = await self._read(GetChatInviteImportersRequest(
                peer, offset_date, offset_user, 100, requested=requested, link=invite,
            ))
            if any(row.user_id == buyer_id and bool(row.requested) == requested for row in result.importers):
                return True
            if len(result.importers) < 100:
                return False
            last = result.importers[-1]
            user = next((u for u in result.users if isinstance(u, types.User)
                         and u.id == last.user_id and _access_hash(u.access_hash)), None)
            if user is None or not last.date or (last.date == offset_date and user.id == getattr(offset_user, "user_id", None)):
                break
            offset_date, offset_user = last.date, types.InputUser(user.id, user.access_hash)
        raise GatewayError("Telegram не вернул полный список заявок по ссылке. Нужна ручная проверка.")

    @staticmethod
    def _matches_member(participant, user_id):
        return (isinstance(participant, (types.ChannelParticipant, types.ChannelParticipantSelf,
                                         types.ChannelParticipantAdmin, types.ChannelParticipantCreator))
                and participant.user_id == user_id)

    async def verify_or_admit_buyer(self, channel_id, access_hash, invite, user_id, user_hash) -> bool:
        channel, peer = _channel_refs(channel_id, access_hash)
        user, user_peer = _user_refs(user_id, user_hash)
        if not isinstance(invite, str) or not _INVITE_LINK.fullmatch(invite):
            raise GatewayError("Неверная закрытая ссылка Telegram.")
        try:
            exported = (await self._read(GetExportedChatInviteRequest(peer, invite))).invite
            if not _is_order_invite(exported) or exported.link != invite:
                raise GatewayError("Ссылка не относится к закрытой заявке на вход.")
            participant = await self._participant(channel, user_peer)
            if self._matches_member(participant, user_id):
                # Existing membership alone does not bind this user to this link.
                return await self._linked_importer(peer, invite, user_id, requested=False)
            if not _is_order_invite(exported, active=True):
                return False
            if not await self._linked_importer(peer, invite, user_id, requested=True):
                return False
            try:
                await self._mutate(HideChatJoinRequestRequest(peer, user, approved=True))
            except (errors.HideRequesterMissingError, errors.UserAlreadyParticipantError):
                return (self._matches_member(await self._participant(channel, user_peer), user_id)
                        and await self._linked_importer(peer, invite, user_id, requested=False))
            except _MUTATION_UNKNOWN as exc:
                if (self._matches_member(await self._participant(channel, user_peer), user_id)
                        and await self._linked_importer(peer, invite, user_id, requested=False)):
                    return True
                raise AmbiguousOperation("Telegram не подтвердил приём заявки. Проверьте её перед повтором.") from exc
            return self._matches_member(await self._participant(channel, user_peer), user_id)
        except _INVITE_MISSING:
            return False

    async def _password_check(self, password, *, validate=False):
        if not isinstance(password, str) or not password:
            raise GatewayError("У владельца должен быть настроенный пароль двухэтапной проверки Telegram.")
        state = await self._read(GetPasswordRequest())
        if not state.has_password:
            raise GatewayError("Для передачи включите двухэтапную проверку Telegram и дождитесь снятия ограничений.")
        check = await asyncio.to_thread(compute_check, state, password)
        if validate:
            await self._read(GetPasswordSettingsRequest(check))
        return check

    async def _cleanup_admin(self, channel, user, user_peer, self_id):
        own = await self._participant(channel, types.InputPeerSelf())
        target = await self._participant(channel, user_peer)
        if (isinstance(own, types.ChannelParticipantCreator) and own.user_id == self_id
                and isinstance(target, types.ChannelParticipantAdmin) and target.user_id == user.user_id
                and target.promoted_by == self_id and target.rank == _TRANSFER_RANK
                and target.can_edit):
            await self._mutate(EditAdminRequest(channel, user, types.ChatAdminRights(), rank=""))

    async def transfer_owner(self, channel_id, access_hash, user_id, user_hash, password) -> bool:
        channel, peer = _channel_refs(channel_id, access_hash)
        user, user_peer = _user_refs(user_id, user_hash)
        target = await self._participant(channel, user_peer)
        if isinstance(target, types.ChannelParticipantCreator) and target.user_id == user_id:
            return True
        if not self._matches_member(target, user_id):
            return False
        owner = await self._participant(channel, types.InputPeerSelf())
        if not isinstance(owner, types.ChannelParticipantCreator) or owner.user_id == user_id:
            raise GatewayError("Подключённая Telegram-сессия не владеет этим каналом.")
        temporary = (isinstance(target, types.ChannelParticipantAdmin)
                     and target.promoted_by == owner.user_id and target.rank == _TRANSFER_RANK)
        try:
            # Check the password before granting even a minimal admin role.
            await self._password_check(password, validate=True)
            if not isinstance(target, types.ChannelParticipantAdmin):
                await self._mutate(EditAdminRequest(channel, user, types.ChatAdminRights(other=True), rank=_TRANSFER_RANK))
                temporary = True
            # The SRP check is one-use and must not be re-used after validation.
            check = await self._password_check(password)
            await self._mutate(EditChatCreatorRequest(peer, user, check))
        except errors.FloodError:
            # Never issue more requests against this account to work around a flood wait.
            raise
        except _MUTATION_UNKNOWN as exc:
            try:
                current = await self._participant(channel, user_peer)
            except Exception:
                current = None
            if isinstance(current, types.ChannelParticipantCreator) and current.user_id == user_id:
                return True
            raise AmbiguousOperation("Telegram не подтвердил передачу. Сначала проверьте владельца канала.") from exc
        except (GatewayError, errors.BadRequestError, errors.ForbiddenError):
            if temporary:
                try:
                    await self._cleanup_admin(channel, user, user_peer, owner.user_id)
                except (errors.RPCError, OSError, TimeoutError):
                    pass
            raise
        try:
            current = await self._participant(channel, user_peer)
        except (errors.RPCError, OSError, TimeoutError) as exc:
            raise AmbiguousOperation("Запрос выполнен, но нового владельца Telegram не удалось подтвердить.") from exc
        if isinstance(current, types.ChannelParticipantCreator) and current.user_id == user_id:
            return True
        raise AmbiguousOperation("Запрос выполнен, но Telegram пока не подтвердил смену владельца.")
