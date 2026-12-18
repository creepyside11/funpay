"""Render existing FunPay and Cardinal menus without sending UI messages to Telegram."""
from __future__ import annotations

import asyncio
import html
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message

from urllib.parse import urlsplit

import bot

# Only these entry points can be requested directly. Follow-up callbacks never
# leave the server and can only be selected from the most recent response.
TOOLS = {
    "autoreply", "delivery", "review_replies", "command_replies", "variables",
    "notification_targets", "statistics", "balance", "pending_orders",
    "order_lookup", "auto_raise", "fp_lot_create", "fp_lot_ai_settings",
}
PREFIXES = (
    "autoreply_", "delivery_", "review_", "command_", "notification_target_",
    "stats:", "order_view:", "order_reply:", "refund_", "fp_new_", "fp_lot_ai_set:",
    "ready_lots:", "ready_status:", "ready_stats:", "builtin_open:", "toggle:",
)


def guest_callback(perms, key):
    # No owner tools or global bot settings in a delegated flow.
    if "publish_lots" in perms and (key == "fp_lot_create" or key.startswith("fp_new_")):
        return True
    if "orders" in perms and key.startswith("order_view:"):
        return True
    return "refunds" in perms and key.startswith(("refund_ask:", "refund_cancel:", "refund_do:"))


class ControlError(Exception):
    pass


def plain(value: str) -> str:
    return html.unescape(re.sub(r"</?(?:b|i|u|s|a|code|pre|blockquote|tg-spoiler)(?: [^>]*)?>", "", value))


def plugin_public_link(value):
    """Expose only known public destinations, not credentials or arbitrary copy text."""
    if not isinstance(value, str) or not re.fullmatch(r"https://[a-z0-9.]+/[^\s]+", value):
        return None
    url = urlsplit(value)
    if url.query or url.fragment:
        return None
    if url.netloc == "funpay.com" and re.fullmatch(r"/orders/[A-Za-z0-9_-]{4,40}/?", url.path):
        return value
    if url.netloc == "funpay.bothost.tech" and re.fullmatch(r"/cs2/[A-Za-z0-9_-]{8,80}/?", url.path):
        return value
    return None


@dataclass
class Flow:
    runtime: Any
    context: FSMContext
    plugin: Any = None
    selected_plugin: Any = None
    draft: dict = field(default_factory=dict)
    buttons: list[str] = field(default_factory=list)
    token: str = ""
    prompt: bool = False
    expires: float = 0
    delegation: tuple[str, frozenset[str]] | None = None
    delivery_lots: list[Any] | None = None
    telegram_url: str | None = None
    telethon_url: str | None = None


def prompt_kind(flow: Flow, blocks: list[dict[str, Any]]) -> str | None:
    if not flow.prompt:
        return None
    if flow.draft.get("_stock_mode"):
        return "private-multiline"
    pending = flow.draft.get("_pending_input")
    if isinstance(pending, (tuple, list)):
        pending = pending[0] if pending else None
    key = str(pending or "").lower()
    if key == "private_channel_prefix":
        return "channel_prefix"
    if key in {"token", "key", "password", "secret"} or key.endswith(("_token", "_token_enc", "_api_key", "_password")):
        return "secret"
    text = "\n".join(block.get("text", "") for block in blocks)
    if re.search(r"(?:введите|отправьте|пришлите)[^\n]{0,90}(?:токен|api[\s‑–-]?(?:ключ|key)|пароль|secret)", text, re.I):
        return "secret"
    return "text"


class PanelBot(Bot):
    """In-memory transport for Message.answer(), callback.answer() and Cardinal."""
    def __init__(self, uid: int, flow: Flow):
        super().__init__("1:offline")
        self.uid = uid
        self.flow = flow
        self.miniapp_owner = not flow.delegation
        self.delegated_uid = uid if flow.delegation else None
        self.delegated_runtime = flow.runtime if flow.delegation else None
        self.blocks = []
        self.alerts = []

    async def __call__(self, method, request_timeout=None):
        name = method.__api_method__
        if name == "answerCallbackQuery":
            if method.text:
                self.alerts.append(plain(method.text))
            return True
        if name in {"deleteMessage", "deleteMessages"}:
            return True
        if name not in {"sendMessage", "editMessageText", "editMessageReplyMarkup"}:
            raise ControlError("Откройте это действие в Telegram.")
        if int(method.chat_id) != self.uid:
            raise ControlError("Чат недоступен.")
        rows = []
        markup = method.reply_markup
        for line in (markup.inline_keyboard if markup else []):
            row = []
            for button in line:
                key = button.callback_data
                selected = self.flow.selected_plugin
                if selected and not self.flow.delegation:
                    if key and key.startswith("plugin_telethon:"):
                        if key == f"plugin_telethon:{selected.uuid}" and self.flow.telethon_url:
                            row.append({"label": button.text, "telegram": self.flow.telethon_url})
                        continue
                    if url := plugin_public_link(button.url):
                        row.append({"label": button.text, "href": url})
                        continue
                    copied = getattr(button, "copy_text", None)
                    value = plugin_public_link(copied.text) if copied else None
                    if value and selected.uuid == bot.LIS_SKINS_PLUGIN_UUID and value.startswith("https://funpay.bothost.tech/cs2/"):
                        row.append({"label": button.text, "copy": value})
                        continue
                if not key or (self.flow.delegation and not guest_callback(self.flow.delegation[1], key)):
                    continue
                if self.flow.plugin is None and not (
                    key in TOOLS or key == "raise_now" or key.startswith(PREFIXES)
                ):
                    continue
                row.append({"label": button.text, "id": len(self.flow.buttons)})
                self.flow.buttons.append(key)
            if row:
                rows.append(row)
        text = plain(getattr(method, "text", "") or "")
        if name == "editMessageText" and self.blocks:
            self.blocks.pop()
        self.blocks.append({"text": text, "rows": rows})
        return self.message(text)

    def message(self, text: str) -> Message:
        return Message.model_validate({
            "message_id": 1, "date": int(time.time()), "text": text,
            "chat": {"id": self.uid, "type": "private"},
            "from": {"id": self.uid, "first_name": "Продавец", "is_bot": False},
        }, context={"bot": self})

    def callback(self, key: str) -> CallbackQuery:
        message = self.message("")
        return CallbackQuery(
            id="panel", from_user=message.from_user, message=message, data=key,
            chat_instance=str(self.uid)
        ).as_(self)


class Controls:
    def __init__(self, manager):
        self.manager = manager
        self.router = bot.build_miniapp_router(manager.db, manager, manager.secrets)
        self.flows: dict[int, Flow] = {}

    def catalog(self, uid):
        active = self.manager.plugins.runtimes.get(uid)
        installed = active.plugins if active else {}
        return [
            {"uuid": p.uuid, "name": p.name, "version": p.version,
             "description": p.description, "installed": p.uuid in installed,
             "enabled": bool(p.uuid in installed and p.enabled),
             "settings": bool(p.uuid in installed and p.settings_page)}
            for p in [*installed.values(), *(spec for spec in bot.READY_PLUGINS
                                              if spec.uuid not in installed)]
        ]

    async def telegram_links(self, plugin):
        """Generate first-party links to the existing owner-checked bot menus."""
        try:
            username = (await self.manager.bot.me()).username
        except Exception:
            return {}
        if not isinstance(username, str) or not re.fullmatch(r"[a-zA-Z0-9_]{5,32}", username):
            return {}
        if not re.fullmatch(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", plugin.uuid):
            return {}
        base = f"https://t.me/{username}?start=fplug_"
        return {"telegram": base + "info_" + plugin.uuid, **(
            {"telethon": base + "telethon_" + plugin.uuid} if plugin.telethon_enabled else {}
        )}

    async def manage(self, uid, runtime, body):
        uuid = body.get("uuid")
        if not isinstance(uuid, str):
            raise ControlError("Плагин не выбран.")
        manager = self.manager.plugins
        active = manager.runtimes.get(uid)
        if not active or active.adapter.runtime is not runtime:
            raise ControlError("Плагины ещё загружаются для выбранного аккаунта. Обновите список.")
        plugin = active.plugins.get(uuid)
        action = body.get("action")
        if action == "telegram" and plugin:
            result = await self.telegram_links(plugin)
            if not result:
                raise ControlError("Ссылка недоступна. Откройте плагин в меню бота.")
            return result
        if action == "install" and not plugin and uuid in bot.READY_PLUGIN_BY_UUID:
            spec = bot.READY_PLUGIN_BY_UUID[uuid]
            source = await asyncio.to_thread(bot.ready_plugin_source, spec)
            await manager.install(uid, spec.filename, source, runtime)
        elif action == "enable" and plugin and type(body.get("value")) is bool:
            if plugin.enabled != body["value"]:
                await manager.toggle(uid, uuid)
        elif action == "delete" and plugin and body.get("confirm") == uuid:
            await manager.delete(uid, uuid)
        else:
            raise ControlError("Обновите список плагинов.")
        self.flows.pop(uid, None)
        return {"plugins": self.catalog(uid)}

    @staticmethod
    def delivery_lots(runtime):
        profile = runtime.account.get_user(runtime.account.id)
        return [lot for lot in profile.get_lots()
                if lot.subcategory.type is bot.types.SubCategoryTypes.COMMON and lot.description]

    async def menu(self, uid, runtime, body, delegation=None):
        now = time.monotonic()
        for owner in list(self.flows):
            if self.flows[owner].expires < now:
                del self.flows[owner]
        tool = body.get("tool")
        active = None if delegation else self.manager.plugins.runtimes.get(uid)
        text = None
        key = None
        if tool is not None:
            if not isinstance(tool, str):
                raise ControlError("Неверный раздел.")
            flow = Flow(runtime, FSMContext(MemoryStorage(), StorageKey(1, uid, uid)), delegation=delegation)
            if delegation and tool not in ("order", "fp_lot_create"):
                raise ControlError("Это действие доступно только владельцу.")
            if tool == "plugin":
                uuid = body.get("uuid")
                plugin = active.plugins.get(uuid) if active and isinstance(uuid, str) else None
                if not active or active.adapter.runtime is not runtime:
                    raise ControlError("Плагины ещё загружаются для выбранного аккаунта. Обновите список.")
                if not plugin or not plugin.enabled or not plugin.settings_page:
                    raise ControlError("Сначала включите плагин.")
                links = await self.telegram_links(plugin)
                flow.telegram_url, flow.telethon_url = links.get("telegram"), links.get("telethon")
                flow.selected_plugin = plugin
                key = bot.plugin_settings_callback_data(plugin)
                if key.startswith("47:"):
                    flow.plugin = plugin
            elif tool == "order" and isinstance(body.get("id"), str) and re.fullmatch(
                r"[a-zA-Z0-9_-]{4,40}", body["id"]
            ):
                key = "order_view:" + body["id"]
            elif tool in TOOLS:
                key = tool
            else:
                raise ControlError("Неизвестный раздел.")
        else:
            flow = self.flows.get(uid)
            if (not flow or flow.runtime is not runtime or flow.token != body.get("step")
                    or flow.delegation != delegation):
                raise ControlError("Меню устарело. Откройте его заново.")
            selected = flow.selected_plugin
            if selected and (not active or active.adapter.runtime is not runtime or active.plugins.get(selected.uuid) is not selected
                             or not selected.enabled):
                raise ControlError("Плагин изменился.")
            index = body.get("button")
            if type(index) is int and 0 <= index < len(flow.buttons):
                key = flow.buttons[index]
            elif flow.prompt and isinstance(body.get("text"), str):
                state = await flow.context.get_state()
                limit = 500499 if state == bot.DeliveryRuleState.products.state else 12000
                if not 0 < len(body["text"].strip()) <= limit:
                    raise ControlError("Проверьте длину введённого текста.")
                text = body["text"].strip()
            else:
                raise ControlError("Выберите действие из меню или заполните поле.")
        if delegation and text is None and not guest_callback(delegation[1], key):
            raise ControlError("Нет права на это действие.")
        self.flows.pop(uid, None)
        flow.buttons.clear()
        state = await flow.context.get_state()
        delivery_input = state in (bot.DeliveryRuleState.products.state, bot.DeliveryRuleState.response.state)
        delivery_callback = key == "delivery" or bool(key and key.startswith("delivery_"))
        if not delegation and (delivery_callback or (text is not None and delivery_input)):
            try:
                flow.delivery_lots = await asyncio.to_thread(self.delivery_lots, runtime)
            except Exception:
                raise ControlError("FunPay не отдал список ваших обычных лотов. Попробуйте ещё раз.") from None
            lot_ids = {int(lot.id) for lot in flow.delivery_lots}
            if text is not None:
                saved = await flow.context.get_data()
                rule_id, lot_id = saved.get("delivery_rule_id"), saved.get("delivery_lot_id")
            elif key.startswith("delivery_pick:"):
                rule_id, lot_id = None, int(key.rsplit(":", 1)[1])
            elif re.match(r"^delivery_(?:rule|stock|edit|toggle|rule_restore|rule_disable|clear_ask|clear|delete_ask|delete):", key):
                rule_id, lot_id = int(key.rsplit(":", 1)[1]), None
            else:
                rule_id, lot_id = None, None
            if rule_id:
                rule = await self.manager.db.get_delivery_rule(uid, rule_id)
                if not rule:
                    raise ControlError("Правило автовыдачи больше не существует.")
                lot_id = int(rule["lot_id"])
            if lot_id is not None and lot_id not in lot_ids:
                raise ControlError("Лот больше не доступен в выбранном аккаунте.")
            if self.manager.get(uid) is not runtime:
                raise ControlError("Аккаунт изменился. Откройте настройки заново.")
        selected = flow.selected_plugin
        if selected and (self.manager.plugins.runtimes.get(uid) is not active
                         or self.manager.get(uid) is not runtime or not selected.enabled):
            raise ControlError("Аккаунт или плагин изменился. Откройте настройки заново.")
        panel = PanelBot(uid, flow)
        try:
            event = panel.message(text) if text is not None else panel.callback(key)
            if flow.plugin:
                handled = await asyncio.to_thread(
                    active.adapter.telegram.bot.dispatch_panel,
                    flow.plugin, panel, event, flow.draft, text is not None
                )
                if not handled:
                    raise ControlError("У плагина нет обработчика этого действия.")
                flow.prompt = bool(flow.draft.get("_pending_input") or flow.draft.get("_stock_mode"))
            else:
                await self.router.propagate_event(
                    "message" if text is not None else "callback_query", event,
                    state=flow.context, raw_state=await flow.context.get_state(), bot=panel
                )
                flow.prompt = bool(await flow.context.get_state())
        finally:
            await panel.session.close()
        flow.token = secrets.token_urlsafe(24)
        flow.expires = time.monotonic() + 900
        if len(self.flows) >= 128:
            self.flows.pop(next(iter(self.flows)))
        self.flows[uid] = flow
        input_kind = prompt_kind(flow, panel.blocks)
        state = await flow.context.get_state()
        input_value = None
        if flow.prompt and state == bot.FunPayLotCreateState.game_search.state:
            input_kind = "lot_search"
        elif not delegation and state == bot.DeliveryRuleState.products.state:
            input_kind = "private-multiline"
        elif not delegation and state == bot.DeliveryRuleState.response.state:
            input_kind = "delivery_template"
            draft = await flow.context.get_data()
            if draft.get("delivery_rule_id"):
                rule = await self.manager.db.get_delivery_rule(uid, draft["delivery_rule_id"])
                if rule and any(int(lot.id) == int(rule["lot_id"]) for lot in flow.delivery_lots or []):
                    input_value = rule["response"]
        elif not delegation and state == bot.AutoReplyState.review_text.state:
            input_kind = "review_template"
            draft = await flow.context.get_data()
            row = await self.manager.db.get_user(uid)
            input_value = row[f"review_reply_{draft['stars']}"] if row else None
        result = {"blocks": panel.blocks, "alerts": panel.alerts,
                  "step": flow.token, "prompt": flow.prompt, "input_kind": input_kind}
        if input_value is not None:
            result["input_value"] = input_value
        if flow.selected_plugin and not panel.blocks and not panel.alerts and not flow.prompt:
            result["plugin_no_result"] = True
        if flow.telegram_url:
            result["telegram"] = flow.telegram_url
        if flow.telethon_url:
            result["telethon"] = flow.telethon_url
        return result
