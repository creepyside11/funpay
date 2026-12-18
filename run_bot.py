from __future__ import annotations

import asyncio
import os
from typing import Any

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, Message, WebAppInfo

import bot
from miniapp_server import parse_public_url, start_dashboard
import miniapp_sharing as sharing


PLAYEROK_DISABLED_MESSAGE = "Playerok временно отключён"
_ORIGINAL_FUNPAY_SEND_MESSAGE = bot.Account.send_message


async def _database_fetchval(self: Any, query: str, *args: Any) -> Any:
    """Compatibility helper matching asyncpg's fetchval API for plugins."""
    row = await self.fetchrow(query, *args)
    return None if row is None else row[0]


async def _start_saved_without_playerok(self: Any) -> None:
    """Restore only FunPay accounts while Playerok is stubbed out."""
    self.loop = asyncio.get_running_loop()
    try:
        rows = list(await self.db.active_users())
    except asyncio.CancelledError:
        raise
    except Exception:
        bot.logger.exception(
            "Не удалось получить сохранённые FunPay-аккаунты; бот продолжит запуск"
        )
        rows = []

    for row in rows:
        try:
            self.start_account_in_background(
                int(row["telegram_id"]), "funpay", row, notify=True
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            bot.logger.exception(
                "Не удалось запланировать восстановление FunPay-аккаунта; "
                "остальные аккаунты продолжат запуск"
            )

    bot.logger.warning(
        "%s: сохранённые аккаунты Playerok не запускаются и сеть Playerok не вызывается",
        PLAYEROK_DISABLED_MESSAGE,
    )


async def _disabled_start_playerok(self: Any, *args: Any, **kwargs: Any) -> Any:
    raise RuntimeError(PLAYEROK_DISABLED_MESSAGE)


def _disabled_create_playerok_account(*args: Any, **kwargs: Any) -> Any:
    raise RuntimeError(PLAYEROK_DISABLED_MESSAGE)


def _send_message_with_private_node(
    self: Any, chat_id: Any, *args: Any, **kwargs: Any
) -> Any:
    """Resolve numeric private chat IDs to FunPay's canonical users-A-B node.

    Order delivery already uses the canonical users-A-B node. Incoming message
    events, including Emerald Promo #free, expose a numeric bookmark chat ID.
    Runner keeps the corresponding interlocutor ID in users_ids, so translate
    that numeric ID before sending to make both delivery paths identical.
    """
    runner = getattr(self, "runner", None)
    account_id = getattr(self, "id", None)
    if isinstance(chat_id, int) and runner is not None and account_id is not None:
        interlocutor_id = getattr(runner, "users_ids", {}).get(chat_id)
        if interlocutor_id is not None:
            first, second = sorted((int(account_id), int(interlocutor_id)))
            chat_id = f"users-{first}-{second}"
    return _ORIGINAL_FUNPAY_SEND_MESSAGE(self, chat_id, *args, **kwargs)


def _install_dashboard() -> None:
    configured_url = os.getenv("MINI_APP_URL", "").strip()
    if not configured_url and os.getenv("BOT_ID"):
        domain = os.getenv("DOMAIN", "").strip().rstrip("/")
        if domain:
            if "://" not in domain:
                domain = "https://" + domain
            configured_url = domain + "/miniapp/"
    if not configured_url:
        return

    try:
        url = parse_public_url(configured_url)
        port = int(os.getenv("PORT", "3000"))
        if not 1 <= port <= 65535:
            raise ValueError("PORT is out of range")
    except ValueError:
        bot.logger.exception("Некорректная конфигурация Mini App FunPay")
        return

    build_bot_router = bot.build_router

    def build_router(
        db: bot.Database, manager: bot.RuntimeManager, secrets: bot.SecretBox
    ) -> Router:
        router = Router(name="funpay-miniapp")
        dashboard = None

        @router.startup()
        async def open_dashboard() -> None:
            nonlocal dashboard
            try:
                dashboard = await start_dashboard(manager.bot.token, db, manager, port)
            except (OSError, ValueError):
                bot.logger.exception("Не удалось запустить Mini App FunPay")
                return

            manager.dashboard_url = url
            try:
                await manager.bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(text="Кабинет", web_app=WebAppInfo(url=url))
                )
            except Exception:
                bot.logger.warning("Не удалось добавить кнопку Mini App в Telegram", exc_info=True)
            bot.logger.info("Mini App FunPay слушает порт %s", port)

        @router.shutdown()
        async def close_dashboard() -> None:
            manager.dashboard_url = None
            if dashboard is not None:
                await dashboard.cleanup()

        def guest_button(row):
            return InlineKeyboardButton(text="Кабинет · " + str(row["label"])[:40],
                                         web_app=WebAppInfo(url=f'{url}?guest={row["id"]}'))

        @router.message(CommandStart(deep_link=True, magic=F.args.startswith("fpview_")),
                        F.chat.type == ChatType.PRIVATE)
        async def accept_guest_invitation(message: Message, command: CommandObject) -> None:
            if dashboard is None:
                await message.answer("Кабинет временно недоступен. Попробуйте позже.")
                return
            token = (command.args or "").removeprefix("fpview_")
            access = await sharing.redeem(db, message.from_user.id, token, message.from_user.first_name)
            if not access:
                await message.answer("Ссылка уже использована, истекла или отозвана. "
                                     "Свои приглашения можно открыть командой /shared.")
                return
            await message.answer("Доступ к аккаунту принят. Откройте кабинет. "
                                 "Позже его можно найти по команде /shared.",
                                 reply_markup=InlineKeyboardMarkup(inline_keyboard=[[guest_button(access)]]))

        @router.message(Command("shared"), F.chat.type == ChatType.PRIVATE)
        async def shared_cabinets(message: Message) -> None:
            if dashboard is None:
                await message.answer("Кабинет временно недоступен.")
                return
            rows = await sharing.incoming(db, message.from_user.id)
            if not rows:
                await message.answer("У вас нет действующих приглашений в кабинеты FunPay.")
                return
            await message.answer("Доступные кабинеты FunPay:",
                                 reply_markup=InlineKeyboardMarkup(inline_keyboard=[[guest_button(row)] for row in rows]))

        @router.message(Command("cabinet"), F.chat.type == ChatType.PRIVATE)
        async def cabinet(message: Message) -> None:
            if dashboard is None:
                await message.answer("Кабинет временно недоступен.")
                return
            keyboard = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Открыть кабинет", web_app=WebAppInfo(url=url)),
            ]])
            await message.answer("Кабинет продавца FunPay", reply_markup=keyboard)

        router.include_router(build_bot_router(db, manager, secrets))
        return router

    bot.build_router = build_router


def main() -> None:
    # Provide the asyncpg-style scalar query API expected by some plugins.
    bot.Database.fetchval = _database_fetchval

    # Temporary hard stub: do not restore, connect to, or validate Playerok.
    bot.RuntimeManager.start_saved = _start_saved_without_playerok
    bot.RuntimeManager.start_playerok = _disabled_start_playerok
    bot.create_playerok_account = _disabled_create_playerok_account

    # FunPay private replies from incoming message events must use the same
    # canonical node format as order delivery.
    bot.Account.send_message = _send_message_with_private_node

    _install_dashboard()
    asyncio.run(bot.main())


if __name__ == "__main__":
    main()
