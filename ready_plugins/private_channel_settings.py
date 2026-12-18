"""Owner-only Cardinal/Mini App settings for the private-channel integration."""
from __future__ import annotations

import html
import re
import secrets
import sys
import time
from typing import Any

from telebot import types

DEFAULT_PREFIX = "Приватный канал"
PAGE_SIZE = 8
KNOWN_JOB_STATES = {
    "queued":"В очереди", "creating":"Создаётся", "channel":"Канал создан",
    "notifying_invite":"Отправляет приглашение", "invited":"Ожидает получателя или вступления", "checking":"Проверяет передачу",
    "handed":"Владелец передан", "notifying":"Уведомляет покупателя", "done":"Завершено",
    "review":"Требует ручной проверки", "cancelled":"Заказ закрыт или отменён",
}


class SettingsInputError(ValueError):
    """Fixed, safe guidance for a stale selection or missing prerequisite."""


class ChannelSettings:
    """The plugin supplies storage, ownership checks on writes and async services."""

    def __init__(self, plugin: Any, namespace: dict[str, Any] | None = None):
        self.plugin = plugin
        self.bot = plugin.cardinal.telegram.bot
        self.owner = int(plugin.cardinal.runtime.telegram_id)
        self.namespace = namespace if namespace is not None else vars(sys.modules[type(plugin).__module__])
        self.namespace.setdefault("_pending_input", None)
        self.namespace.setdefault("_draft_rule", {})
        self.entry = f"47:{plugin.uuid}:0"
        self.prefix = f"47:{plugin.uuid}:"
        self._bound = False

    def bind(self) -> None:
        if self._bound:
            return
        self.bot.register_callback_query_handler(
            self.handle_callback,
            func=lambda q: self._private(getattr(q, "message", None), getattr(q, "from_user", None))
            and str(getattr(q, "data", "") or "").startswith(self.prefix),
        )
        self.bot.register_message_handler(
            self.handle_text, content_types=["text"],
            func=lambda m: self._private(m, getattr(m, "from_user", None))
            and self.namespace.get("_pending_input") == ("private_channel_prefix", None),
        )
        self._bound = True

    def _private(self, message: Any, sender: Any) -> bool:
        chat = getattr(message, "chat", None)
        return (getattr(sender, "id", None) == self.owner
                and getattr(chat, "id", None) == self.owner
                and getattr(chat, "type", None) == "private")

    def _send(self, text: str, *rows: list[tuple[str, str]]) -> None:
        marker = types.InlineKeyboardMarkup()
        for row in rows:
            marker.row(*(types.InlineKeyboardButton(
                label, callback_data=command[1:] if command.startswith("!") else self.prefix + command)
                for label, command in row))
        self.bot.send_message(self.owner, text, parse_mode="HTML", reply_markup=marker)

    def _alert(self, callback: Any, text: str | None = None) -> None:
        self.bot.answer_callback_query(callback.id, text=text)

    def _call(self, operation: str, *args):
        return self.plugin.sync(getattr(self.plugin, operation)(*args))

    def _live_sessions(self):
        return self._call("list_sessions")

    @staticmethod
    def _id(value: Any) -> int:
        try:
            number = int(value)
            return number if number > 0 else 0
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _session_label(row, index: int) -> str:
        # Never render identifiers that might have been named after a password
        # and never render a full phone number or a Telethon session string.
        digits = "".join(re.findall(r"[0-9]", str(row.get("phone") or "")))
        return ("•••• " + digits[-4:]) if len(digits) >= 4 else f"Сессия {index + 1}"

    @staticmethod
    def _page(records: list, page: int):
        size = len(records)
        page = min(page, max(0, (size - 1) // PAGE_SIZE))
        return page, records[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]

    def _pages(self, page: int, length: int, tag: str) -> list[tuple[str, str]]:
        return ([("← Назад", f"{tag}:{page - 1}")] if page else []) + (
            [("Дальше →", f"{tag}:{page + 1}")] if (page + 1) * PAGE_SIZE < length else [])

    def show(self) -> None:
        config = self._call("config")
        armed = config.get("armed") is True
        selected = self._id(config.get("session_id"))
        try:
            sessions = self._live_sessions()
            session_known = selected and any(self._id(row.get("id")) == selected for row in sessions)
            session = "Выбрана" if session_known else "Не выбрана или недоступна"
        except Exception:
            session = "Не удалось проверить"
        try:
            lots = self._call("lots")
            bound = str(sum(row.get("enabled") is True for row in lots))
        except Exception:
            bound = "Не удалось проверить"
        title = html.escape(str(config.get("prefix") or DEFAULT_PREFIX)[:64])
        self._send(
            f"<b>Приватные каналы</b>\n\n"
            f"Состояние: <b>{'Включено' if armed else 'На паузе'}</b>\n"
            f"Telethon: {session} · {'в сети' if config.get('connected') else 'не подключена'}\n"
            f"2FA: {'настроена' if config.get('password_ready') else 'не подтверждена'}\n"
            f"Активных привязок лотов: {bound}\n"
            f"Префикс названия: <code>{title}</code>\n\n"
            "Редактировать может только владелец. Подключение Telegram и пароль 2FA "
            "настраиваются через защищённое меню Telethon этого плагина в боте. "
            "Не отправляйте пароль в этот экран или чат.",
            [("Сессия Telegram", "s:0"), ("Лоты FunPay", "l:0")],
            [("Префикс названия", "prefix"), ("Статус заданий", "status")],
            [("Поставить на паузу", "pause")] if armed else [("Условия и включение", "arm")],
            [("Обновить", "0")],
        )

    def _sessions(self, page: int) -> None:
        records = [row for row in self._live_sessions() if self._id(row.get("id"))]
        selected = self._id(self._call("config").get("session_id"))
        page, subset = self._page(records, page)
        rows = [[(("✓ " if self._id(row["id"]) == selected else "") +
                  self._session_label(row, page * PAGE_SIZE + index) +
                  (" · в сети" if row.get("connected") is True else " · не в сети") +
                  (" · 2FA ✓" if row.get("password_ready") is True else ""), f"use:{self._id(row['id'])}")]
                for index, row in enumerate(subset)]
        nav = self._pages(page, len(records), "s")
        if nav:
            rows.append(nav)
        # In a Mini App this callback becomes an owner-checked Telegram link.
        rows.append([("Подключить сессию в Telethon", f"!plugin_telethon:{self.plugin.uuid}")])
        rows.append([("К настройкам", "0")])
        self._send(
            "Выберите уже привязанную сессию этого плагина. " + (
                "Доступных сессий нет. Добавьте её в боте: Плагины → этот плагин → Telegram-аккаунты."
                if not records else "Телефон показан только последними цифрами."
            ), *rows,
        )

    def _lots(self, page: int) -> None:
        records = [row for row in self._call("lots") if self._id(row.get("id"))]
        page, subset = self._page(records, page)
        rows = [[(("✓ " if row.get("enabled") is True else "○ ") +
                  f"#{self._id(row['id'])} {str(row.get('title') or '')[:32]}",
                  f"{'off' if row.get('enabled') is True else 'on'}:{self._id(row['id'])}")]
                for row in subset]
        markers = [(self._id(row["id"]), marker) for row in subset
                   if (marker := str(row.get("marker") or "")) and re.fullmatch(r"\[pc-[a-zA-Z0-9]{6,32}\]", marker)]
        nav = self._pages(page, len(records), "l")
        if nav:
            rows.append(nav)
        rows.append([("К настройкам", "0")])
        description = ("Отметьте один или несколько лотов из выбранного аккаунта FunPay."
                       if records else "Нет доступных лотов для этого аккаунта FunPay.")
        if markers:
            description += ("\n\nЕсли в событиях заказа FunPay нет точного ID лота, "
                            "поставьте его метку в самое начало публичного названия. "
                            "Без точного ID или метки заказа плагин не определяет лот.\n"
                            + "\n".join(f"#{key} → <code>{marker}</code>" for key, marker in markers))
        self._send(description, *rows)

    def _status(self) -> None:
        counts = self._call("job_counts")
        lines = [f"{label}: <b>{value}</b>" for key, label in KNOWN_JOB_STATES.items()
                 if type(value := counts.get(key)) is int and value > 0]
        other = sum(value for key, value in counts.items()
                    if key not in KNOWN_JOB_STATES and type(value) is int and value > 0)
        if other:
            lines.append(f"Другие состояния: <b>{other}</b>")
        summary = "\n".join(lines) or "Заданий пока нет."
        if callable(getattr(self.plugin,"recent_jobs",None)):
            jobs=self._call("recent_jobs")
            entries=[]
            for row in jobs:
                ident=str(row.get("order_uid") or "")
                if not re.fullmatch(r"[a-zA-Z0-9_-]{4,40}",ident):
                    continue
                entries.append(f"#{ident} · {KNOWN_JOB_STATES.get(row.get('stage'),'Неизвестно')}")
            if entries:
                summary+="\n\n<b>Последние задания</b>\n"+"\n".join(entries)
        self._send("<b>Статус заданий</b>\n\n" + summary,
                   [("Обновить", "status"), ("К настройкам", "0")])

    def _ready(self) -> tuple[int, frozenset[int]]:
        config = self._call("config")
        selected = self._id(config.get("session_id"))
        if not selected or not any(self._id(row.get("id")) == selected for row in self._live_sessions()):
            raise SettingsInputError("Сначала выберите доступную сессию Telegram.")
        if config.get("connected") is False or config.get("password_ready") is False:
            raise SettingsInputError("Проверьте подключение выбранной сессии и настройку 2FA в боте.")
        lots = frozenset(self._id(lot.get("id")) for lot in self._call("lots") if lot.get("enabled") is True) - {0}
        if not lots:
            raise SettingsInputError("Сначала привяжите разрешённые лоты.")
        return selected, lots

    def _attest(self) -> None:
        ready = self._ready()
        token = secrets.token_urlsafe(7)
        self.namespace["_draft_rule"] = {"arm": token, "expires": time.monotonic() + 300, "ready": ready}
        self._send(
            "<b>Включить плагин?</b>\n\n"
            "Подтвердите, что для <b>каждого выбранного лота</b> правила текущей категории "
            "FunPay разрешают такой товар, автоматическую выдачу, ссылку на канал и подтверждение "
            "Telegram-получателя в чате заказа, а у вас есть право распоряжаться каналами. "
            "Если не уверены, оставьте плагин на паузе.",
            [("Подтверждаю и включаю", f"yes:{token}")], [("Отмена", "0")],
        )

    def handle_callback(self, callback: Any) -> None:
        if not self._private(getattr(callback, "message", None), getattr(callback, "from_user", None)):
            return
        raw = str(getattr(callback, "data", "") or "")
        if not raw.startswith(self.prefix):
            return
        command, _, value = raw.removeprefix(self.prefix).partition(":")
        self.namespace["_pending_input"] = None
        if command != "yes":
            self.namespace["_draft_rule"] = {}
        try:
            if command == "0":
                self.show()
            elif command in {"s", "l"} and re.fullmatch(r"[0-9]{1,6}", value):
                (self._sessions if command == "s" else self._lots)(int(value))
            elif command == "use" and (number := self._id(value)):
                if not any(self._id(row.get("id")) == number for row in self._live_sessions()):
                    raise SettingsInputError("Сессия больше не доступна. Откройте список заново.")
                if number != self._id(self._call("config").get("session_id")):
                    self._call("set_session", number)
                self.show()
            elif command in {"on", "off"} and (number := self._id(value)):
                if not any(self._id(row.get("id")) == number for row in self._call("lots")):
                    raise SettingsInputError("Лот больше не доступен в выбранном аккаунте.")
                self._call("set_lot", number, command == "on")
                self._lots(0)
            elif command == "prefix":
                self.namespace["_pending_input"] = ("private_channel_prefix", None)
                self._send("Введите префикс названия канала (1–64 символа, одна строка). "
                           "Не добавляйте пароль, номер телефона или другие личные данные.",
                           [("Отмена", "0")])
            elif command == "status":
                self._status()
            elif command == "pause":
                self.namespace["_draft_rule"] = {}
                self._call("set_armed", False)
                self.show()
            elif command == "arm":
                self._attest()
            elif command == "yes":
                draft = self.namespace.get("_draft_rule") or {}
                self.namespace["_draft_rule"] = {}
                token = draft.get("arm")
                if (not isinstance(token, str) or not secrets.compare_digest(token, value)
                        or draft.get("expires", 0) <= time.monotonic()):
                    raise SettingsInputError("Подтверждение устарело. Откройте условия заново.")
                if self._ready() != draft.get("ready"):
                    raise SettingsInputError("Сессия или лоты изменились. Подтвердите условия заново.")
                self._call("set_armed", True)
                self.show()
            else:
                raise SettingsInputError("Кнопка устарела. Откройте настройки заново.")
        except SettingsInputError as exc:
            self._alert(callback, str(exc))
            return
        except Exception:
            self._alert(callback, "Не удалось завершить действие. Обновите настройки и проверьте состояние.")
            return
        self._alert(callback)

    def handle_text(self, message: Any) -> None:
        if (not self._private(message, getattr(message, "from_user", None))
                or self.namespace.get("_pending_input") != ("private_channel_prefix", None)):
            return
        text = str(getattr(message, "text", "") or "").strip()
        if not 1 <= len(text) <= 64 or not text.isprintable():
            self._send("Префикс должен быть одной строкой длиной от 1 до 64 символов.",
                       [("Отмена", "0")])
            return
        try:
            self._call("set_prefix", text)
        except Exception:
            self._send("Не удалось сохранить. Проверьте префикс и попробуйте снова.",
                       [("Отмена", "0")])
            return
        self.namespace["_pending_input"] = None
        self.show()
