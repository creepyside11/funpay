from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import logging
import os
import re
import threading
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.cookies import CookieError, SimpleCookie
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import asyncpg
import certifi
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType, ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter, TelegramServerError

from FunPayAPI.common import chat_times, chat_targets
import funpay_chat_notifications as chat_outbox
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    CallbackQuery,
    ErrorEvent,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)
from cryptography.fernet import Fernet, InvalidToken
from telethon.errors import (
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    SessionPasswordNeededError,
)

from FunPayAPI import Account, Runner, events, types
from FunPayAPI import exceptions as fp_exceptions
from ai_plugin_builder import (
    DEFAULT_API_BASE_URL as AI_BUILDER_DEFAULT_API_BASE_URL,
    AIPluginBuilderError,
    AnthropicPluginBuilder,
    generated_filename,
    inspect_generated_source,
    validate_api_base_url as validate_ai_builder_api_base_url,
    validate_model_id as validate_ai_builder_model_id,
    validate_plugin_request,
)
from playerok_plugin_system import (
    PLAYEROK_READY_PLUGIN_BY_UUID,
    PLAYEROK_READY_PLUGINS,
    PlayerokPluginData,
    PlayerokPluginManager,
    PlayerokPluginValidationError,
    playerok_ready_plugin_source,
    playerok_setting_label,
)
from funpay_lot_forms import (
    LOT_TEXT_PAIRS, FormError, parse_lot_form, validate_field, choose_value, build_lot_payload, validated_publication,
)
from lot_translation import TranslationError, translate_to_en
from decimal import Decimal, InvalidOperation
from plugin_system import PluginData, PluginManager, PluginValidationError
from telethon_plugin import PluginTelethonService, TelethonConfigurationError

PLAYEROK_IMPORT_ERROR: ImportError | None = None
try:
    from playerokapi.account import Account as PlayerokAccount
    from playerokapi.enums import ItemDealDirections as PlayerokItemDealDirections
    from playerokapi.enums import ItemDealStatuses as PlayerokItemDealStatuses
    from playerokapi.enums import ItemStatuses as PlayerokItemStatuses
except ImportError as exc:  # Оставляем FunPay доступным при неполной локальной сборке.
    PLAYEROK_IMPORT_ERROR = exc
    PlayerokAccount = None
    PlayerokItemDealDirections = None
    PlayerokItemDealStatuses = None
    PlayerokItemStatuses = None

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("funpay_bot")

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
PLUGIN_DOCUMENTATION_PATH = Path(__file__).with_name("PLUGIN_DEVELOPMENT.md")
PLAYEROK_PLUGIN_DOCUMENTATION_PATH = Path(__file__).with_name(
    "PLAYEROK_PLUGIN_DEVELOPMENT.md"
)

AUTO_LOTS_PLUGIN_UUID = "77b095e0-13a1-4e12-9c52-3a7b83a89b11"
ADVANCED_STATS_PLUGIN_UUID = "c55a4072-eab8-4d87-8f17-b111e4b8bb22"
STATUS_PLUGIN_UUID = "b19339bb-8f13-49cb-a4c1-0d3a55e1cc33"
PRIVATE_CHANNEL_DELIVERY_PLUGIN_UUID = "34829fb2-dd95-48e4-8be3-adccdf5d9cee"
TELEGRAM_CHANNEL_BOOST_PLUGIN_UUID = "3f4874b9-0797-4d4a-aba6-c69aa63b2e08"
LIS_SKINS_PLUGIN_UUID = "afc83ac9-668d-43e3-88ca-6c375864fcc6"
AUTO_SMM_PLUGIN_UUID = "6a76248a-f44d-4fc3-98d5-d40c0a2663b7"
AI_ASSISTANT_PLUGIN_UUID = "1d8870db-4d2c-4e8a-9d5f-884cbfa13fe1"
EMERALD_PROMO_PLUGIN_UUID = "9ee0d7d1-2cef-45c5-b1ac-67c4c1f3ef8a"
AI_MARKET_RADAR_PLUGIN_UUID = "7736a016-3e1e-4d97-8750-821c652fed76"
SPOTIFY_ACCOUNT_SHOP_PLUGIN_UUID = "9d378672-7534-41b2-ab16-87057c697f37"
PLUGIN_SETTINGS_CALLBACK_PREFIX = "47"
PLUGIN_TELETHON_DISCONNECT_ASK_PREFIX = "pt_disc_ask:"
PLUGIN_TELETHON_DISCONNECT_DO_PREFIX = "pt_disc_do:"
PLUGIN_CATALOG_PAGE_SIZE = 6
PLUGIN_CATALOG_DESCRIPTION_MIN = 40
PLUGIN_CATALOG_DESCRIPTION_MAX = 2000
AI_BUILDER_TOKEN_MASK = "••••••••"
PLAYEROK_POLL_SECONDS = 20
PLAYEROK_AUTO_PUBLISH_SECONDS = 300
PLUGIN_STOP_TIMEOUT = 10
PLUGIN_LOAD_TIMEOUT = 20


@dataclass(frozen=True, slots=True)
class ReadyPluginSpec:
    uuid: str
    filename: str
    name: str
    version: str
    description: str
    details: str
    source_file: str | None = None
    builtin_settings: bool = True


READY_PLUGINS = (
    ReadyPluginSpec(
        AUTO_LOTS_PLUGIN_UUID,
        "AutoLotsPlugin.py",
        "AutoLotsPlugin",
        "1.0.0",
        "Массовое управление лотами",
        "Показывает активные и выключенные лоты, массово активирует или "
        "деактивирует обычные и валютные предложения. Обычные лоты можно массово удалить; "
        "валютные предложения при удалении безопасно деактивируются.",
    ),
    ReadyPluginSpec(
        ADVANCED_STATS_PLUGIN_UUID,
        "AdvancedProfileStats.py",
        "Advanced Profile Stats",
        "1.0.0",
        "Расширенная статистика профиля",
        "Считает продажи, закрытые и возвращённые заказы, уникальных покупателей, "
        "выручку и популярные лоты за выбранный период. Дополнительно показывает общий "
        "баланс, доступную к выводу сумму и средства на удержании.",
    ),
    ReadyPluginSpec(
        STATUS_PLUGIN_UUID,
        "StatusPlugin.py",
        "Status Plugin",
        "1.0.0",
        "Статус продавца в чатах FunPay",
        "Позволяет задать собственный текст статуса. Покупатель отправляет в личном чате "
        "FunPay команду #status и мгновенно получает настроенный ответ.",
    ),
    ReadyPluginSpec(
        PRIVATE_CHANNEL_DELIVERY_PLUGIN_UUID, "PrivateChannelDelivery.py", "Private Channel Delivery", "0.1.0",
        "Передача приватного Telegram-канала после оплаты",
        "Создаёт частный канал для привязанного лота, сверяет заявку покупателя, передаёт владельца "
        "через Telegram 2FA и просит подтвердить заказ только после проверки передачи.",
        source_file="PrivateChannelDelivery.py", builtin_settings=False,
    ),
    ReadyPluginSpec(
        TELEGRAM_CHANNEL_BOOST_PLUGIN_UUID,
        "TelegramChannelBoost.py",
        "Telegram Channel Boost",
        "1.2.1",
        "Склад Telegram-каналов для нескольких лотов и аккаунтов",
        "Распределяет подготовку между несколькими Telethon-аккаунтами и поддерживает отдельный "
        "резерв публичных каналов для каждого привязанного лота. "
        "раз в пять минут проверяет реальное число подписчиков и запрашивает refill при просадке. "
        "После покупки мгновенно резервирует готовый канал, подтверждает username покупателя "
        "и безопасно передаёт ему владельца.",
        source_file="TelegramChannelBoost.py",
        builtin_settings=False,
    ),
    ReadyPluginSpec(
        LIS_SKINS_PLUGIN_UUID, "LisSkins.py", "CS2 · LIS-SKINS", "1.0.0",
        "Витрина CS2, персональные лоты и обмен Steam",
        "Подключите API LIS-SKINS, укажите курс, наценку и лоты CS2. "
        "Покупатель выбирает номер скина, получает цену с комиссией и оплачивает на FunPay. "
        "Плагин отправляет скин по ссылке обмена Steam и удаляет неоплаченные лоты по таймеру.",
        source_file="LisSkins.py", builtin_settings=False,
    ),
    ReadyPluginSpec(
        AUTO_SMM_PLUGIN_UUID,
        "AutoSmm.py",
        "AutoSmm",
        "1.5.1",
        "Массовая публикация с ИИ и автоматические SMM-заказы",
        "ИИ оформляет лоты по образцу и выбирает раздел услуг. Цена за штуку учитывает наценку. "
        "Позволяет привязать несколько лотов FunPay к разным услугам совместимого SMM API. "
        "Для каждой привязки задаются ID услуги и количество на одну купленную единицу; "
        "плагин подтверждает ссылку, создаёт заказ, отслеживает статус и по настройке лота "
        "позволяет покупателю запросить рефилл командой #рефилл.",
        source_file="AutoSmm.py",
        builtin_settings=False,
    ),
    ReadyPluginSpec(
        AI_ASSISTANT_PLUGIN_UUID,
        "AIAssistant.py",
        "AI Assistant",
        "1.0.1",
        "AI-помощник покупателям для выбранных лотов",
        "Подключается к Anthropic-совместимому Messages API через официальный Python SDK. "
        "Для каждого лота хранит отдельный системный промпт и отвечает покупателю, когда "
        "тот смотрит привязанный товар или уже оформил по нему заказ.",
        source_file="AIAssistant.py",
        builtin_settings=False,
    ),
    ReadyPluginSpec(
        EMERALD_PROMO_PLUGIN_UUID,
        "EmeraldPromo.py",
        "Emerald Promo",
        "1.1.0",
        "Продажа и бесплатная выдача промокодов EmeraldAI",
        "Подключается к Emerald Seller API, выдаёт один промокод на весь оплаченный заказ "
        "с учётом количества товара, поддерживает несколько лотов, одноразовую команду #free "
        "с проверкой возраста FunPay-аккаунта и настраиваемый бонус за отзыв ровно на 5 звёзд.",
        source_file="EmeraldPromo.py",
        builtin_settings=False,
    ),
    ReadyPluginSpec(
        AI_MARKET_RADAR_PLUGIN_UUID,
        "AIMarketRadar.py",
        "AI Market Radar",
        "1.0.0",
        "AI-мониторинг и радар выгодных лотов FunPay для перепродажи",
        "Принимает произвольный запрос на естественном языке, разбирает категорию, ключевые "
        "слова, ценовые рамки и автовыдачу с помощью ИИ. В фоновом режиме парсит сайт FunPay "
        "и мгновенно присылает уведомления со ссылкой на покупку при появлении нужных лотов.",
        source_file="AIMarketRadar.py",
        builtin_settings=False,
    ),
    ReadyPluginSpec(
        SPOTIFY_ACCOUNT_SHOP_PLUGIN_UUID,
        "SpotifyAccountShop.py",
        "Spotify Account Shop",
        "1.0.5",
        "Склад Spotify-аккаунтов с автовыдачей по привязанным лотам",
        "Принимает товар в формате почта:пароль или почта:пароль:ключ активации, "
        "хранит позиции со сроком подписки и привязкой одного или нескольких лотов. "
        "При оплате лота атомарно выдаёт аккаунт со склада, а через заданное время "
        "(по умолчанию час) пишет покупателю и просит подтвердить заказ и оставить "
        "отзыв. Умеет возвращать аккаунт на склад при возврате средств.",
        source_file="SpotifyAccountShop.py",
        builtin_settings=False,
    ),
)
READY_PLUGIN_BY_UUID = {plugin.uuid: plugin for plugin in READY_PLUGINS}


def ready_plugin_source(plugin: ReadyPluginSpec) -> str:
    """Возвращает валидный однофайловый модуль формата FunPayCardinal."""
    if plugin.source_file:
        return (
            Path(__file__).with_name("ready_plugins") / plugin.source_file
        ).read_text(encoding="utf-8")
    return (
        f"NAME = {plugin.name!r}\n"
        f"VERSION = {plugin.version!r}\n"
        f"DESCRIPTION = {plugin.description!r}\n"
        "CREDITS = 'FunPay aiogram bot'\n"
        "SETTINGS_PAGE = True\n"
        f"UUID = {plugin.uuid!r}\n"
        "BIND_TO_DELETE = None\n"
    )


def plugin_settings_callback_data(plugin: PluginData) -> str | None:
    """Возвращает постоянный callback страницы настроек установленного плагина."""
    if not plugin.settings_page:
        return None
    ready_plugin = READY_PLUGIN_BY_UUID.get(plugin.uuid)
    if ready_plugin and ready_plugin.builtin_settings:
        return f"builtin_open:{plugin.uuid}"
    return f"{PLUGIN_SETTINGS_CALLBACK_PREFIX}:{plugin.uuid}:0"


def validate_emerald_seller_token(value: str) -> str:
    token = value.strip()
    if not 16 <= len(token) <= 1024:
        raise ValueError("длина Seller API-токена должна быть от 16 до 1024 символов")
    if not token.startswith("sk-em-seller-"):
        raise ValueError("Seller API-токен должен начинаться с sk-em-seller-")
    return token


async def save_emerald_seller_token(
    db: Any, secrets: SecretBox, telegram_id: int, value: str
) -> None:
    token = validate_emerald_seller_token(value)
    result = await db.execute(
        """UPDATE emerald_promo_settings
              SET api_token_enc=$2, updated_at=NOW()
            WHERE telegram_id=$1""",
        telegram_id,
        secrets.encrypt(token),
    )
    if str(result).strip().upper() == "UPDATE 0":
        raise RuntimeError(
            "настройки Emerald Promo не инициализированы; выключите и снова включите плагин"
        )


def validate_emerald_api_base_url(value: str) -> str:
    url = value.strip().rstrip("/")
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username:
        raise ValueError("нужен HTTPS URL без логина и пароля")
    if parsed.query or parsed.fragment:
        raise ValueError("Base URL не должен содержать query или fragment")
    if url == "https://emeraldai.sbs/seller/v1":
        return "https://www.emeraldai.sbs/seller/v1"
    return url


def validate_emerald_token_amount(value: str) -> int:
    raw = value.replace(" ", "").strip()
    if not raw.isdigit():
        raise ValueError("нужно отправить целое количество токенов")
    amount = int(raw)
    if not 10_000 <= amount <= 1_000_000_000:
        raise ValueError("количество должно быть от 10 000 до 1 000 000 000")
    return amount


async def save_emerald_setting(
    db: Any, telegram_id: int, column: str, value: Any
) -> None:
    if column not in {
        "api_base_url", "free_token_amount", "min_account_age_days"
    }:
        raise ValueError("неизвестная настройка Emerald Promo")
    result = await db.execute(
        f"""UPDATE emerald_promo_settings
               SET {column}=$2, updated_at=NOW()
             WHERE telegram_id=$1""",
        telegram_id, value,
    )
    if str(result).strip().upper() == "UPDATE 0":
        raise RuntimeError("настройки Emerald Promo не инициализированы")


async def upsert_emerald_lot_rule(
    db: Any, telegram_id: int, lot_id: str, lot_title: str, amount: int
) -> None:
    await db.execute(
        """INSERT INTO emerald_promo_lot_rules
               (telegram_id, lot_id, lot_title, tokens_per_unit)
            VALUES ($1,$2,$3,$4)
            ON CONFLICT (telegram_id, lot_id) DO UPDATE SET
                lot_title=EXCLUDED.lot_title,
                tokens_per_unit=EXCLUDED.tokens_per_unit,
                enabled=TRUE, updated_at=NOW()""",
        telegram_id, lot_id, lot_title, amount,
    )


async def update_emerald_lot_rule(
    db: Any, telegram_id: int, rule_id: int, column: str, amount: int
) -> None:
    if column not in {"tokens_per_unit", "review_bonus_tokens"}:
        raise ValueError("неизвестное поле привязки Emerald Promo")
    result = await db.execute(
        f"""UPDATE emerald_promo_lot_rules
               SET {column}=$3, updated_at=NOW()
             WHERE telegram_id=$1 AND id=$2""",
        telegram_id, rule_id, amount,
    )
    if str(result).strip().upper() == "UPDATE 0":
        raise RuntimeError("привязка лота не найдена")


def validate_catalog_description(value: str) -> str:
    description = value.strip()
    if not PLUGIN_CATALOG_DESCRIPTION_MIN <= len(description) <= PLUGIN_CATALOG_DESCRIPTION_MAX:
        raise ValueError(
            f"Описание должно содержать от {PLUGIN_CATALOG_DESCRIPTION_MIN} "
            f"до {PLUGIN_CATALOG_DESCRIPTION_MAX} символов."
        )
    return description


def telegram_publisher_name(user: Any) -> str:
    if getattr(user, "username", None):
        return f"@{user.username}"
    return clipped(getattr(user, "full_name", "Пользователь Telegram"), 100)


@dataclass(slots=True)
class Config:
    bot_token: str
    database_url: str
    app_secret: str

    @classmethod
    def from_env(cls) -> Config:
        token = os.getenv("BOT_TOKEN", "").strip()
        database_url = os.getenv("DATABASE_URL", "").strip()
        if not token:
            raise RuntimeError("Не задана переменная окружения BOT_TOKEN")
        if not database_url:
            raise RuntimeError("Не задана переменная окружения DATABASE_URL")
        if database_url.startswith("postgres://"):
            database_url = "postgresql://" + database_url.removeprefix("postgres://")
        return cls(token, database_url, os.getenv("APP_SECRET", token))


class SecretBox:
    """Шифрует чувствительные поля перед сохранением в PostgreSQL."""

    def __init__(self, secret: str):
        key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
        self._fernet = Fernet(key)

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, value: str) -> str:
        return self._fernet.decrypt(value.encode()).decode()


class Database:
    def __init__(self, url: str):
        self.url = url
        self.pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        self.pool = await asyncpg.create_pool(self.url, min_size=1, max_size=10, command_timeout=30)
        await self.execute(
            """
            CREATE TABLE IF NOT EXISTS funpay_users (
                telegram_id BIGINT PRIMARY KEY,
                proxy_enc TEXT,
                golden_key_enc TEXT,
                funpay_id BIGINT,
                funpay_username TEXT,
                account_active BOOLEAN NOT NULL DEFAULT FALSE,
                active_marketplace TEXT NOT NULL DEFAULT 'funpay',
                active_funpay_account_id BIGINT,
                active_playerok_account_id BIGINT,
                playerok_proxy_enc TEXT,
                playerok_cookie_enc TEXT,
                playerok_id TEXT,
                playerok_username TEXT,
                playerok_active BOOLEAN NOT NULL DEFAULT FALSE,
                playerok_notify_messages BOOLEAN NOT NULL DEFAULT TRUE,
                playerok_notify_deals BOOLEAN NOT NULL DEFAULT TRUE,
                playerok_notify_reviews BOOLEAN NOT NULL DEFAULT TRUE,
                playerok_notify_system BOOLEAN NOT NULL DEFAULT TRUE,
                playerok_auto_publish_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                playerok_autoreply_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                playerok_autoreply_text TEXT NOT NULL DEFAULT 'Здравствуйте! Спасибо за сообщение. Скоро отвечу.',
                playerok_autoreply_cooldown_minutes INTEGER NOT NULL DEFAULT 30,
                playerok_autoreply_delay_seconds INTEGER NOT NULL DEFAULT 0,
                playerok_autoreply_work_start SMALLINT NOT NULL DEFAULT 0,
                playerok_autoreply_work_end SMALLINT NOT NULL DEFAULT 24,
                playerok_auto_delivery_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                playerok_auto_confirm_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                playerok_notify_delivery BOOLEAN NOT NULL DEFAULT TRUE,
                notify_messages BOOLEAN NOT NULL DEFAULT TRUE,
                notify_new_orders BOOLEAN NOT NULL DEFAULT TRUE,
                notify_order_status BOOLEAN NOT NULL DEFAULT TRUE,
                notify_reviews BOOLEAN NOT NULL DEFAULT TRUE,
                notify_lots_raise BOOLEAN NOT NULL DEFAULT TRUE,
                notify_system BOOLEAN NOT NULL DEFAULT TRUE,
                auto_raise_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                keep_online_enabled BOOLEAN NOT NULL DEFAULT TRUE,
                autoreply_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                autoreply_text TEXT NOT NULL DEFAULT 'Здравствуйте! Спасибо за сообщение. Скоро отвечу.',
                autoreply_cooldown_minutes INTEGER NOT NULL DEFAULT 30,
                autoreply_delay_seconds INTEGER NOT NULL DEFAULT 0,
                autoreply_new_chats_only BOOLEAN NOT NULL DEFAULT FALSE,
                autoreply_work_start SMALLINT NOT NULL DEFAULT 0,
                autoreply_work_end SMALLINT NOT NULL DEFAULT 24,
                review_reply_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                review_reply_1 TEXT NOT NULL DEFAULT 'Спасибо за обратную связь. Мы разберёмся в ситуации.',
                review_reply_2 TEXT NOT NULL DEFAULT 'Спасибо за отзыв. Нам жаль, что заказ вас разочаровал.',
                review_reply_3 TEXT NOT NULL DEFAULT 'Спасибо за отзыв! Учтём ваши замечания.',
                review_reply_4 TEXT NOT NULL DEFAULT 'Спасибо за хорошую оценку и ваш заказ!',
                review_reply_5 TEXT NOT NULL DEFAULT 'Спасибо за отличную оценку! Будем рады видеть вас снова.',
                auto_delivery_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                multi_delivery_enabled BOOLEAN NOT NULL DEFAULT TRUE,
                delivery_auto_restore BOOLEAN NOT NULL DEFAULT TRUE,
                delivery_auto_disable BOOLEAN NOT NULL DEFAULT TRUE,
                notify_delivery BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS notify_reviews BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS active_marketplace TEXT NOT NULL DEFAULT 'funpay';
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS active_funpay_account_id BIGINT;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS active_playerok_account_id BIGINT;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_proxy_enc TEXT;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_cookie_enc TEXT;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_id TEXT;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_username TEXT;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_active BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_notify_messages BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_notify_deals BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_notify_reviews BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_notify_system BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_auto_publish_enabled BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_autoreply_enabled BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_autoreply_text TEXT NOT NULL DEFAULT 'Здравствуйте! Спасибо за сообщение. Скоро отвечу.';
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_autoreply_cooldown_minutes INTEGER NOT NULL DEFAULT 30;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_autoreply_delay_seconds INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_autoreply_work_start SMALLINT NOT NULL DEFAULT 0;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_autoreply_work_end SMALLINT NOT NULL DEFAULT 24;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_auto_delivery_enabled BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_auto_confirm_enabled BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS playerok_notify_delivery BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS auto_delivery_enabled BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS multi_delivery_enabled BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS delivery_auto_restore BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS delivery_auto_disable BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS notify_delivery BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS notify_lots_raise BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS notify_system BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS auto_raise_enabled BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS keep_online_enabled BOOLEAN NOT NULL DEFAULT TRUE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS autoreply_cooldown_minutes INTEGER NOT NULL DEFAULT 30;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS autoreply_delay_seconds INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS autoreply_new_chats_only BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS autoreply_work_start SMALLINT NOT NULL DEFAULT 0;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS autoreply_work_end SMALLINT NOT NULL DEFAULT 24;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS review_reply_enabled BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS review_reply_1 TEXT NOT NULL DEFAULT 'Спасибо за обратную связь. Мы разберёмся в ситуации.';
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS review_reply_2 TEXT NOT NULL DEFAULT 'Спасибо за отзыв. Нам жаль, что заказ вас разочаровал.';
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS review_reply_3 TEXT NOT NULL DEFAULT 'Спасибо за отзыв! Учтём ваши замечания.';
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS review_reply_4 TEXT NOT NULL DEFAULT 'Спасибо за хорошую оценку и ваш заказ!';
            ALTER TABLE funpay_users ADD COLUMN IF NOT EXISTS review_reply_5 TEXT NOT NULL DEFAULT 'Спасибо за отличную оценку! Будем рады видеть вас снова.';

            CREATE TABLE IF NOT EXISTS marketplace_accounts (
                id BIGSERIAL PRIMARY KEY,
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                marketplace TEXT NOT NULL CHECK (marketplace IN ('funpay', 'playerok')),
                label TEXT NOT NULL,
                external_id TEXT NOT NULL,
                username TEXT,
                proxy_enc TEXT NOT NULL,
                credential_enc TEXT NOT NULL,
                auth_method TEXT NOT NULL DEFAULT 'cookie',
                enabled BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (telegram_id, marketplace, external_id)
            );

            CREATE INDEX IF NOT EXISTS marketplace_accounts_user_idx
                ON marketplace_accounts (telegram_id, marketplace, enabled, created_at);

            CREATE TABLE IF NOT EXISTS funpay_autoreply_log (
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                chat_id TEXT NOT NULL,
                last_sent TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (telegram_id, chat_id)
            );

            CREATE TABLE IF NOT EXISTS funpay_plugins (
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                uuid TEXT NOT NULL,
                filename TEXT NOT NULL,
                name TEXT NOT NULL,
                version TEXT NOT NULL,
                description TEXT NOT NULL,
                credits TEXT NOT NULL,
                settings_page BOOLEAN NOT NULL DEFAULT FALSE,
                source TEXT NOT NULL,
                enabled BOOLEAN NOT NULL DEFAULT TRUE,
                ai_generated BOOLEAN NOT NULL DEFAULT FALSE,
                ai_prompt TEXT,
                ai_summary TEXT,
                ai_revision INTEGER NOT NULL DEFAULT 0,
                ai_updated_at TIMESTAMPTZ,
                uploaded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (telegram_id, uuid)
            );

            ALTER TABLE funpay_plugins
                ADD COLUMN IF NOT EXISTS ai_generated BOOLEAN NOT NULL DEFAULT FALSE;
            ALTER TABLE funpay_plugins ADD COLUMN IF NOT EXISTS ai_prompt TEXT;
            ALTER TABLE funpay_plugins ADD COLUMN IF NOT EXISTS ai_summary TEXT;
            ALTER TABLE funpay_plugins
                ADD COLUMN IF NOT EXISTS ai_revision INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE funpay_plugins ADD COLUMN IF NOT EXISTS ai_updated_at TIMESTAMPTZ;

            CREATE TABLE IF NOT EXISTS funpay_plugin_settings (
                telegram_id BIGINT NOT NULL,
                plugin_uuid TEXT NOT NULL,
                setting_key TEXT NOT NULL,
                setting_value TEXT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (telegram_id, plugin_uuid, setting_key),
                FOREIGN KEY (telegram_id, plugin_uuid)
                    REFERENCES funpay_plugins(telegram_id, uuid) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS funpay_plugin_telethon_sessions (
                id BIGSERIAL,
                telegram_id BIGINT NOT NULL,
                plugin_uuid TEXT NOT NULL,
                phone_enc TEXT NOT NULL,
                session_enc TEXT NOT NULL,
                password_enc TEXT,
                telegram_user_id BIGINT NOT NULL,
                telegram_username TEXT,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (id),
                FOREIGN KEY (telegram_id, plugin_uuid)
                    REFERENCES funpay_plugins(telegram_id, uuid) ON DELETE CASCADE
            );

            ALTER TABLE funpay_plugin_telethon_sessions
                ADD COLUMN IF NOT EXISTS password_enc TEXT;
            ALTER TABLE funpay_plugin_telethon_sessions
                ADD COLUMN IF NOT EXISTS id BIGSERIAL;
            DO $$
            BEGIN
                IF EXISTS (
                    SELECT 1 FROM pg_constraint
                     WHERE conname='funpay_plugin_telethon_sessions_pkey'
                       AND conrelid='funpay_plugin_telethon_sessions'::regclass
                       AND cardinality(conkey)=2
                ) THEN
                    ALTER TABLE funpay_plugin_telethon_sessions
                        DROP CONSTRAINT funpay_plugin_telethon_sessions_pkey;
                END IF;
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint
                     WHERE conname='funpay_plugin_telethon_sessions_pkey'
                       AND conrelid='funpay_plugin_telethon_sessions'::regclass
                ) THEN
                    ALTER TABLE funpay_plugin_telethon_sessions
                        ADD CONSTRAINT funpay_plugin_telethon_sessions_pkey PRIMARY KEY (id);
                END IF;
            END $$;
            CREATE UNIQUE INDEX IF NOT EXISTS funpay_plugin_telethon_account_uidx
                ON funpay_plugin_telethon_sessions
                    (telegram_id, plugin_uuid, telegram_user_id);

            CREATE TABLE IF NOT EXISTS funpay_plugin_catalog (
                uuid TEXT PRIMARY KEY,
                owner_telegram_id BIGINT REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                publisher_name TEXT NOT NULL,
                filename TEXT NOT NULL,
                name TEXT NOT NULL,
                version TEXT NOT NULL,
                short_description TEXT NOT NULL,
                description TEXT NOT NULL,
                credits TEXT NOT NULL,
                source TEXT NOT NULL,
                is_official BOOLEAN NOT NULL DEFAULT FALSE,
                ai_generated BOOLEAN NOT NULL DEFAULT FALSE,
                install_count BIGINT NOT NULL DEFAULT 0,
                published_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            ALTER TABLE funpay_plugin_catalog
                ADD COLUMN IF NOT EXISTS ai_generated BOOLEAN NOT NULL DEFAULT FALSE;

            CREATE TABLE IF NOT EXISTS funpay_plugin_builder_settings (
                telegram_id BIGINT PRIMARY KEY
                    REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                api_base_url TEXT NOT NULL DEFAULT 'https://api.anthropic.com',
                api_token_enc TEXT,
                model_id TEXT,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS funpay_lot_ai_settings (
                telegram_id BIGINT PRIMARY KEY
                    REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                api_base_url TEXT NOT NULL DEFAULT '',
                api_token_enc TEXT,
                model_id TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS funpay_plugin_catalog_order_idx
                ON funpay_plugin_catalog (is_official DESC, install_count DESC, updated_at DESC);

            CREATE TABLE IF NOT EXISTS funpay_delivery_rules (
                id BIGSERIAL PRIMARY KEY,
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                lot_id BIGINT NOT NULL,
                lot_title TEXT NOT NULL,
                response TEXT NOT NULL,
                products TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
                enabled BOOLEAN NOT NULL DEFAULT TRUE,
                disable_auto_restore BOOLEAN NOT NULL DEFAULT FALSE,
                disable_auto_disable BOOLEAN NOT NULL DEFAULT FALSE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (telegram_id, lot_id)
            );

            CREATE TABLE IF NOT EXISTS funpay_delivery_log (
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                order_id TEXT NOT NULL,
                rule_id BIGINT REFERENCES funpay_delivery_rules(id) ON DELETE SET NULL,
                status TEXT NOT NULL,
                details TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (telegram_id, order_id)
            );

            CREATE TABLE IF NOT EXISTS funpay_command_replies (
                id BIGSERIAL PRIMARY KEY,
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                trigger TEXT NOT NULL,
                response TEXT NOT NULL,
                enabled BOOLEAN NOT NULL DEFAULT TRUE,
                notify BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (telegram_id, trigger)
            );

            CREATE TABLE IF NOT EXISTS funpay_notification_targets (
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                chat_id BIGINT NOT NULL,
                title TEXT NOT NULL,
                enabled BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (telegram_id, chat_id)
            );

            CREATE TABLE IF NOT EXISTS playerok_autoreply_log (
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                chat_id TEXT NOT NULL,
                last_sent TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (telegram_id, chat_id)
            );

            CREATE TABLE IF NOT EXISTS playerok_command_replies (
                id BIGSERIAL PRIMARY KEY,
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                trigger TEXT NOT NULL,
                response TEXT NOT NULL,
                enabled BOOLEAN NOT NULL DEFAULT TRUE,
                notify BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (telegram_id, trigger)
            );

            CREATE TABLE IF NOT EXISTS playerok_delivery_rules (
                id BIGSERIAL PRIMARY KEY,
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                item_id TEXT NOT NULL,
                item_title TEXT NOT NULL,
                response TEXT NOT NULL,
                products TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
                enabled BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (telegram_id, item_id)
            );

            CREATE TABLE IF NOT EXISTS playerok_delivery_log (
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                deal_id TEXT NOT NULL,
                rule_id BIGINT REFERENCES playerok_delivery_rules(id) ON DELETE SET NULL,
                status TEXT NOT NULL,
                details TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (telegram_id, deal_id)
            );

            CREATE TABLE IF NOT EXISTS playerok_promotion_requests (
                token TEXT PRIMARY KEY,
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                account_id BIGINT NOT NULL REFERENCES marketplace_accounts(id) ON DELETE CASCADE,
                item_id TEXT NOT NULL,
                item_title TEXT NOT NULL,
                priority_status_id TEXT NOT NULL,
                priority_name TEXT NOT NULL,
                expected_price INTEGER NOT NULL CHECK (expected_price > 0),
                period_days INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'processing', 'succeeded', 'failed')),
                error_text TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS playerok_promotion_requests_user_idx
                ON playerok_promotion_requests (telegram_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS playerok_plugins (
                telegram_id BIGINT NOT NULL REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                uuid TEXT NOT NULL,
                filename TEXT NOT NULL,
                name TEXT NOT NULL,
                version TEXT NOT NULL,
                description TEXT NOT NULL,
                credits TEXT NOT NULL,
                settings_page BOOLEAN NOT NULL DEFAULT FALSE,
                source TEXT NOT NULL,
                enabled BOOLEAN NOT NULL DEFAULT TRUE,
                uploaded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (telegram_id, uuid)
            );

            CREATE TABLE IF NOT EXISTS playerok_plugin_settings (
                telegram_id BIGINT NOT NULL,
                plugin_uuid TEXT NOT NULL,
                setting_key TEXT NOT NULL,
                setting_value TEXT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (telegram_id, plugin_uuid, setting_key),
                FOREIGN KEY (telegram_id, plugin_uuid)
                    REFERENCES playerok_plugins(telegram_id, uuid) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS playerok_plugin_catalog (
                uuid TEXT PRIMARY KEY,
                owner_telegram_id BIGINT REFERENCES funpay_users(telegram_id) ON DELETE CASCADE,
                publisher_name TEXT NOT NULL,
                filename TEXT NOT NULL,
                name TEXT NOT NULL,
                version TEXT NOT NULL,
                short_description TEXT NOT NULL,
                description TEXT NOT NULL,
                credits TEXT NOT NULL,
                source TEXT NOT NULL,
                is_official BOOLEAN NOT NULL DEFAULT FALSE,
                install_count BIGINT NOT NULL DEFAULT 0,
                published_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS playerok_plugin_catalog_order_idx
                ON playerok_plugin_catalog
                (is_official DESC, install_count DESC, updated_at DESC);
            """
        )
        from miniapp_sharing import DB_SCHEMA as sharing_schema
        await self.execute(sharing_schema)
        from miniapp_team_orders import DB_SCHEMA as team_orders_schema
        await self.execute(team_orders_schema)
        from miniapp_quick_replies import DB_SCHEMA as quick_reply_schema
        await self.execute(quick_reply_schema)
        from miniapp_plugin_pins import DB_SCHEMA as plugin_pin_schema
        await self.execute(plugin_pin_schema)
        from miniapp_agent import DB_SCHEMA as agent_schema
        await self.execute(agent_schema)
        await self.execute(chat_outbox.DB_SCHEMA)
        await self.execute(chat_times.DB_SCHEMA)
        # A persistent rollout boundary must exist before a runner can see
        # any paid purchases. Restarting must never move it or admit history.
        from ready_plugins.auto_smm_order import RELEASE_SCHEMA as autosmm_release_schema
        await self.execute(autosmm_release_schema)
        await self.migrate_legacy_marketplace_accounts()
        await self.seed_official_plugins()
        await self.seed_official_playerok_plugins()

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()

    async def execute(self, query: str, *args: Any) -> str:
        if not self.pool:
            raise RuntimeError("База данных не подключена")
        return await self.pool.execute(query, *args)

    async def fetchrow(self, query: str, *args: Any) -> asyncpg.Record | None:
        if not self.pool:
            raise RuntimeError("База данных не подключена")
        return await self.pool.fetchrow(query, *args)

    async def fetch(self, query: str, *args: Any) -> list[asyncpg.Record]:
        if not self.pool:
            raise RuntimeError("База данных не подключена")
        return await self.pool.fetch(query, *args)

    async def ensure_user(self, telegram_id: int) -> None:
        await self.execute(
            "INSERT INTO funpay_users (telegram_id) VALUES ($1) ON CONFLICT DO NOTHING",
            telegram_id,
        )

    async def get_user(self, telegram_id: int) -> asyncpg.Record | None:
        return await self.fetchrow("SELECT * FROM funpay_users WHERE telegram_id=$1", telegram_id)

    async def migrate_legacy_marketplace_accounts(self) -> None:
        """Однократно переносит старые одиночные подключения без раскрытия секретов."""
        await self.execute(
            """
            INSERT INTO marketplace_accounts
                (telegram_id, marketplace, label, external_id, username,
                 proxy_enc, credential_enc, auth_method)
            SELECT telegram_id, 'funpay', COALESCE(funpay_username, 'FunPay'),
                   funpay_id::TEXT, funpay_username, proxy_enc, golden_key_enc, 'golden_key'
              FROM funpay_users u
             WHERE account_active=TRUE AND proxy_enc IS NOT NULL
               AND golden_key_enc IS NOT NULL AND funpay_id IS NOT NULL
            ON CONFLICT (telegram_id, marketplace, external_id) DO NOTHING;

            INSERT INTO marketplace_accounts
                (telegram_id, marketplace, label, external_id, username,
                 proxy_enc, credential_enc, auth_method)
            SELECT telegram_id, 'playerok', COALESCE(playerok_username, 'Playerok'),
                   playerok_id, playerok_username, playerok_proxy_enc,
                   playerok_cookie_enc, 'cookie'
              FROM funpay_users u
             WHERE playerok_active=TRUE AND playerok_proxy_enc IS NOT NULL
               AND playerok_cookie_enc IS NOT NULL AND playerok_id IS NOT NULL
            ON CONFLICT (telegram_id, marketplace, external_id) DO NOTHING;

            UPDATE funpay_users u
               SET active_funpay_account_id = COALESCE(
                       active_funpay_account_id,
                       (SELECT a.id FROM marketplace_accounts a
                         WHERE a.telegram_id=u.telegram_id AND a.marketplace='funpay'
                         ORDER BY a.created_at, a.id LIMIT 1)
                   ),
                   active_playerok_account_id = COALESCE(
                       active_playerok_account_id,
                       (SELECT a.id FROM marketplace_accounts a
                         WHERE a.telegram_id=u.telegram_id AND a.marketplace='playerok'
                         ORDER BY a.created_at, a.id LIMIT 1)
                   );
            """
        )

    @staticmethod
    def _active_account_column(marketplace: str) -> str:
        if marketplace == "funpay":
            return "active_funpay_account_id"
        if marketplace == "playerok":
            return "active_playerok_account_id"
        raise ValueError("Неизвестная площадка")

    async def list_marketplace_accounts(
        self, telegram_id: int, marketplace: str
    ) -> list[asyncpg.Record]:
        self._active_account_column(marketplace)
        return await self.fetch(
            """
            SELECT * FROM marketplace_accounts
             WHERE telegram_id=$1 AND marketplace=$2 AND enabled=TRUE
             ORDER BY created_at, id
            """,
            telegram_id,
            marketplace,
        )

    async def get_marketplace_account(
        self, telegram_id: int, marketplace: str, account_id: int
    ) -> asyncpg.Record | None:
        self._active_account_column(marketplace)
        return await self.fetchrow(
            """
            SELECT * FROM marketplace_accounts
             WHERE telegram_id=$1 AND marketplace=$2 AND id=$3 AND enabled=TRUE
            """,
            telegram_id,
            marketplace,
            account_id,
        )

    async def get_active_marketplace_account(
        self, telegram_id: int, marketplace: str
    ) -> asyncpg.Record | None:
        column = self._active_account_column(marketplace)
        row = await self.fetchrow(
            f"""
            SELECT a.* FROM marketplace_accounts a
              JOIN funpay_users u ON u.telegram_id=a.telegram_id
             WHERE a.telegram_id=$1 AND a.marketplace=$2 AND a.enabled=TRUE
             ORDER BY (a.id=u.{column}) DESC, a.created_at, a.id
             LIMIT 1
            """,
            telegram_id,
            marketplace,
        )
        if row:
            await self.execute(
                f"UPDATE funpay_users SET {column}=$2 WHERE telegram_id=$1",
                telegram_id,
                row["id"],
            )
        return row

    async def add_marketplace_account(
        self,
        telegram_id: int,
        marketplace: str,
        proxy_enc: str,
        credential_enc: str,
        external_id: str,
        username: str | None,
        *,
        auth_method: str,
    ) -> asyncpg.Record:
        column = self._active_account_column(marketplace)
        await self.ensure_user(telegram_id)
        label = (username or f"{marketplace.title()} {external_id}").strip()[:120]
        row = await self.fetchrow(
            """
            INSERT INTO marketplace_accounts
                (telegram_id, marketplace, label, external_id, username,
                 proxy_enc, credential_enc, auth_method, enabled, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, TRUE, NOW())
            ON CONFLICT (telegram_id, marketplace, external_id) DO UPDATE
                SET label=EXCLUDED.label, username=EXCLUDED.username,
                    proxy_enc=EXCLUDED.proxy_enc,
                    credential_enc=EXCLUDED.credential_enc,
                    auth_method=EXCLUDED.auth_method, enabled=TRUE, updated_at=NOW()
            RETURNING *
            """,
            telegram_id,
            marketplace,
            label,
            str(external_id),
            username,
            proxy_enc,
            credential_enc,
            auth_method,
        )
        await self.execute(
            f"""
            UPDATE funpay_users
               SET {column}=$2, active_marketplace=$3,
                   account_active=CASE WHEN $3='funpay' THEN TRUE ELSE account_active END,
                   playerok_active=CASE WHEN $3='playerok' THEN TRUE ELSE playerok_active END,
                   updated_at=NOW()
             WHERE telegram_id=$1
            """,
            telegram_id,
            row["id"],
            marketplace,
        )
        return row

    async def set_active_account(
        self, telegram_id: int, marketplace: str, account_id: int
    ) -> asyncpg.Record:
        column = self._active_account_column(marketplace)
        row = await self.get_marketplace_account(telegram_id, marketplace, account_id)
        if not row:
            raise ValueError("Аккаунт не найден")
        await self.execute(
            f"""
            UPDATE funpay_users SET {column}=$2, active_marketplace=$3, updated_at=NOW()
             WHERE telegram_id=$1
            """,
            telegram_id,
            account_id,
            marketplace,
        )
        return row

    async def delete_marketplace_account(
        self, telegram_id: int, marketplace: str, account_id: int
    ) -> asyncpg.Record | None:
        column = self._active_account_column(marketplace)
        await self.execute(
            """
            DELETE FROM marketplace_accounts
             WHERE telegram_id=$1 AND marketplace=$2 AND id=$3
            """,
            telegram_id,
            marketplace,
            account_id,
        )
        replacement = await self.fetchrow(
            """
            SELECT * FROM marketplace_accounts
             WHERE telegram_id=$1 AND marketplace=$2 AND enabled=TRUE
             ORDER BY created_at, id LIMIT 1
            """,
            telegram_id,
            marketplace,
        )
        await self.execute(
            f"""
            UPDATE funpay_users
               SET {column}=$2,
                   account_active=CASE WHEN $3='funpay' THEN ($2::BIGINT IS NOT NULL) ELSE account_active END,
                   playerok_active=CASE WHEN $3='playerok' THEN ($2::BIGINT IS NOT NULL) ELSE playerok_active END,
                   updated_at=NOW()
             WHERE telegram_id=$1
            """,
            telegram_id,
            replacement["id"] if replacement else None,
            marketplace,
        )
        return replacement

    async def save_account(
        self,
        telegram_id: int,
        proxy_enc: str,
        golden_key_enc: str,
        account: Account,
    ) -> asyncpg.Record:
        return await self.add_marketplace_account(
            telegram_id,
            "funpay",
            proxy_enc,
            golden_key_enc,
            str(account.id),
            account.username,
            auth_method="golden_key",
        )

    async def disconnect_account(self, telegram_id: int) -> None:
        account = await self.get_active_marketplace_account(telegram_id, "funpay")
        if account:
            await self.delete_marketplace_account(telegram_id, "funpay", int(account["id"]))

    async def save_playerok_account(
        self,
        telegram_id: int,
        proxy_enc: str,
        cookie_enc: str,
        account: Any,
        auth_method: str = "cookie",
    ) -> asyncpg.Record:
        return await self.add_marketplace_account(
            telegram_id,
            "playerok",
            proxy_enc,
            cookie_enc,
            str(account.id),
            account.username,
            auth_method=auth_method,
        )

    async def disconnect_playerok_account(self, telegram_id: int) -> None:
        account = await self.get_active_marketplace_account(telegram_id, "playerok")
        if account:
            await self.delete_marketplace_account(telegram_id, "playerok", int(account["id"]))

    async def set_active_marketplace(self, telegram_id: int, marketplace: str) -> None:
        if marketplace not in {"funpay", "playerok"}:
            raise ValueError("Неизвестная площадка")
        await self.execute(
            "UPDATE funpay_users SET active_marketplace=$2, updated_at=NOW() WHERE telegram_id=$1",
            telegram_id,
            marketplace,
        )

    async def set_flag(self, telegram_id: int, column: str, value: bool) -> None:
        allowed = {
            "notify_messages",
            "notify_new_orders",
            "notify_order_status",
            "notify_reviews",
            "notify_lots_raise",
            "notify_system",
            "auto_raise_enabled",
            "keep_online_enabled",
            "autoreply_enabled",
            "autoreply_new_chats_only",
            "review_reply_enabled",
            "playerok_notify_messages",
            "playerok_notify_deals",
            "playerok_notify_reviews",
            "playerok_notify_system",
            "playerok_auto_publish_enabled",
            "playerok_autoreply_enabled",
            "playerok_auto_delivery_enabled",
            "playerok_auto_confirm_enabled",
            "playerok_notify_delivery",
            "auto_delivery_enabled",
            "multi_delivery_enabled",
            "delivery_auto_restore",
            "delivery_auto_disable",
            "notify_delivery",
        }
        if column not in allowed:
            raise ValueError("Недопустимая настройка")
        await self.execute(
            f"UPDATE funpay_users SET {column}=$2, updated_at=NOW() WHERE telegram_id=$1",
            telegram_id,
            value,
        )

    async def set_autoreply_text(self, telegram_id: int, text: str) -> None:
        await self.execute(
            "UPDATE funpay_users SET autoreply_text=$2, updated_at=NOW() WHERE telegram_id=$1",
            telegram_id,
            text,
        )

    async def set_playerok_autoreply_text(self, telegram_id: int, text: str) -> None:
        await self.execute(
            "UPDATE funpay_users SET playerok_autoreply_text=$2, updated_at=NOW() WHERE telegram_id=$1",
            telegram_id,
            text,
        )

    async def set_integer_setting(self, telegram_id: int, column: str, value: int) -> None:
        allowed = {
            "autoreply_cooldown_minutes": (0, 1440),
            "autoreply_delay_seconds": (0, 300),
            "autoreply_work_start": (0, 23),
            "autoreply_work_end": (1, 24),
            "playerok_autoreply_cooldown_minutes": (0, 1440),
            "playerok_autoreply_delay_seconds": (0, 300),
            "playerok_autoreply_work_start": (0, 23),
            "playerok_autoreply_work_end": (1, 24),
        }
        if column not in allowed or not allowed[column][0] <= value <= allowed[column][1]:
            raise ValueError("Недопустимое значение настройки")
        await self.execute(
            f"UPDATE funpay_users SET {column}=$2, updated_at=NOW() WHERE telegram_id=$1",
            telegram_id,
            value,
        )

    async def set_review_reply(self, telegram_id: int, stars: int, text: str) -> None:
        if stars not in range(1, 6):
            raise ValueError("Оценка должна быть от 1 до 5")
        await self.execute(
            f"UPDATE funpay_users SET review_reply_{stars}=$2, updated_at=NOW() WHERE telegram_id=$1",
            telegram_id,
            text,
        )

    async def claim_autoreply(
        self,
        telegram_id: int,
        chat_id: str,
        cooldown_minutes: int = 30,
        first_only: bool = False,
    ) -> bool:
        if first_only:
            row = await self.fetchrow(
                """
                INSERT INTO funpay_autoreply_log (telegram_id, chat_id, last_sent)
                VALUES ($1, $2, NOW())
                ON CONFLICT DO NOTHING
                RETURNING telegram_id
                """,
                telegram_id,
                chat_id,
            )
            return row is not None
        row = await self.fetchrow(
            """
            INSERT INTO funpay_autoreply_log (telegram_id, chat_id, last_sent)
            VALUES ($1, $2, NOW())
            ON CONFLICT (telegram_id, chat_id) DO UPDATE
               SET last_sent=NOW()
             WHERE funpay_autoreply_log.last_sent < NOW() - make_interval(mins => $3)
            RETURNING telegram_id
            """,
            telegram_id,
            chat_id,
            cooldown_minutes,
        )
        return row is not None

    async def claim_playerok_autoreply(
        self, telegram_id: int, chat_id: str, cooldown_minutes: int = 30
    ) -> bool:
        row = await self.fetchrow(
            """
            INSERT INTO playerok_autoreply_log (telegram_id, chat_id, last_sent)
            VALUES ($1, $2, NOW())
            ON CONFLICT (telegram_id, chat_id) DO UPDATE
               SET last_sent=NOW()
             WHERE playerok_autoreply_log.last_sent < NOW() - make_interval(mins => $3)
            RETURNING telegram_id
            """,
            telegram_id,
            chat_id,
            cooldown_minutes,
        )
        return row is not None

    async def list_plugins(self, telegram_id: int) -> list[asyncpg.Record]:
        return await self.fetch(
            "SELECT * FROM funpay_plugins WHERE telegram_id=$1 ORDER BY uploaded_at, name",
            telegram_id,
        )

    async def get_plugin(self, telegram_id: int, uuid: str) -> asyncpg.Record | None:
        return await self.fetchrow(
            "SELECT * FROM funpay_plugins WHERE telegram_id=$1 AND uuid=$2",
            telegram_id,
            uuid,
        )

    async def get_plugin_builder_settings(self, telegram_id: int) -> asyncpg.Record:
        await self.execute(
            """
            INSERT INTO funpay_plugin_builder_settings (telegram_id)
            VALUES ($1)
            ON CONFLICT (telegram_id) DO NOTHING
            """,
            telegram_id,
        )
        row = await self.fetchrow(
            "SELECT * FROM funpay_plugin_builder_settings WHERE telegram_id=$1",
            telegram_id,
        )
        if row is None:
            raise RuntimeError("не удалось загрузить настройки AI-конструктора")
        return row

    async def set_plugin_builder_setting(
        self, telegram_id: int, key: str, value: str | None
    ) -> None:
        if key not in {"api_base_url", "api_token_enc", "model_id"}:
            raise ValueError("неизвестная настройка AI-конструктора")
        await self.execute(
            """
            INSERT INTO funpay_plugin_builder_settings (telegram_id)
            VALUES ($1)
            ON CONFLICT (telegram_id) DO NOTHING
            """,
            telegram_id,
        )
        await self.execute(
            f"""
            UPDATE funpay_plugin_builder_settings
               SET {key}=$2, updated_at=NOW()
             WHERE telegram_id=$1
            """,
            telegram_id,
            value,
        )

    async def get_lot_ai_settings(self, telegram_id: int) -> dict:
        await self.execute(
            """
            INSERT INTO funpay_lot_ai_settings (telegram_id)
            VALUES ($1)
            ON CONFLICT (telegram_id) DO NOTHING
            """,
            telegram_id,
        )
        row = await self.fetchrow(
            "SELECT * FROM funpay_lot_ai_settings WHERE telegram_id=$1",
            telegram_id,
        )
        if row is None:
            return {"api_base_url": "", "api_token_enc": None, "model_id": ""}
        return dict(row)

    async def set_lot_ai_setting(
        self, telegram_id: int, key: str, value: str | None
    ) -> None:
        if key not in {"api_base_url", "api_token_enc", "model_id"}:
            raise ValueError("неизвестная настройка AI-перевода")
        await self.execute(
            """
            INSERT INTO funpay_lot_ai_settings (telegram_id)
            VALUES ($1)
            ON CONFLICT (telegram_id) DO NOTHING
            """,
            telegram_id,
        )
        await self.execute(
            f"""
            UPDATE funpay_lot_ai_settings
               SET {key}=$2, updated_at=NOW()
             WHERE telegram_id=$1
            """,
            telegram_id,
            value,
        )

    async def mark_plugin_ai_generated(
        self,
        telegram_id: int,
        uuid: str,
        prompt: str,
        summary: str,
    ) -> None:
        await self.execute(
            """
            UPDATE funpay_plugins
               SET ai_generated=TRUE, ai_prompt=$3, ai_summary=$4,
                   ai_revision=ai_revision+1, ai_updated_at=NOW()
             WHERE telegram_id=$1 AND uuid=$2
            """,
            telegram_id,
            uuid,
            prompt,
            summary,
        )

    async def seed_official_plugins(self) -> None:
        for plugin in READY_PLUGINS:
            source = ready_plugin_source(plugin)
            await self.execute(
                """
                INSERT INTO funpay_plugin_catalog
                    (uuid, owner_telegram_id, publisher_name, filename, name, version,
                     short_description, description, credits, source, is_official)
                VALUES ($1, NULL, 'Команда проекта', $2, $3, $4, $5, $6,
                        'FunPay aiogram bot', $7, TRUE)
                ON CONFLICT (uuid) DO UPDATE
                    SET publisher_name=EXCLUDED.publisher_name,
                        filename=EXCLUDED.filename, name=EXCLUDED.name,
                        version=EXCLUDED.version,
                        short_description=EXCLUDED.short_description,
                        description=EXCLUDED.description, credits=EXCLUDED.credits,
                        source=EXCLUDED.source, is_official=TRUE, updated_at=NOW()
                  WHERE funpay_plugin_catalog.is_official=TRUE
                """,
                plugin.uuid,
                plugin.filename,
                plugin.name,
                plugin.version,
                plugin.description,
                plugin.details,
                source,
            )
            await self.execute(
                """
                UPDATE funpay_plugins
                   SET filename=$2, name=$3, version=$4, description=$5,
                       credits='FunPay aiogram bot', settings_page=TRUE, source=$6
                 WHERE uuid=$1
                """,
                plugin.uuid,
                plugin.filename,
                plugin.name,
                plugin.version,
                plugin.description,
                source,
            )

    async def list_catalog_plugins(
        self, limit: int, offset: int
    ) -> tuple[list[asyncpg.Record], int]:
        rows = await self.fetch(
            """
            SELECT * FROM funpay_plugin_catalog
             ORDER BY is_official DESC, install_count DESC, updated_at DESC, name
             LIMIT $1 OFFSET $2
            """,
            limit,
            offset,
        )
        count_row = await self.fetchrow("SELECT COUNT(*) AS count FROM funpay_plugin_catalog")
        return rows, int(count_row["count"]) if count_row else 0

    async def get_catalog_plugin(self, uuid: str) -> asyncpg.Record | None:
        return await self.fetchrow(
            "SELECT * FROM funpay_plugin_catalog WHERE uuid=$1",
            uuid,
        )

    async def publish_catalog_plugin(
        self,
        telegram_id: int,
        uuid: str,
        publisher_name: str,
        description: str,
    ) -> bool:
        row = await self.fetchrow(
            """
            INSERT INTO funpay_plugin_catalog
                (uuid, owner_telegram_id, publisher_name, filename, name, version,
                 short_description, description, credits, source, is_official,
                 ai_generated, published_at, updated_at)
            SELECT uuid, telegram_id, $3, filename, name, version, description, $4,
                   credits, source, FALSE, ai_generated, NOW(), NOW()
              FROM funpay_plugins
             WHERE telegram_id=$1 AND uuid=$2
            ON CONFLICT (uuid) DO UPDATE
                SET publisher_name=EXCLUDED.publisher_name,
                    filename=EXCLUDED.filename, name=EXCLUDED.name,
                    version=EXCLUDED.version,
                    short_description=EXCLUDED.short_description,
                    description=EXCLUDED.description, credits=EXCLUDED.credits,
                    source=EXCLUDED.source, ai_generated=EXCLUDED.ai_generated,
                    updated_at=NOW()
              WHERE funpay_plugin_catalog.owner_telegram_id=$1
                AND funpay_plugin_catalog.is_official=FALSE
            RETURNING uuid
            """,
            telegram_id,
            uuid,
            publisher_name,
            description,
        )
        return row is not None

    async def unpublish_catalog_plugin(self, telegram_id: int, uuid: str) -> bool:
        result = await self.execute(
            """
            DELETE FROM funpay_plugin_catalog
             WHERE uuid=$1 AND owner_telegram_id=$2 AND is_official=FALSE
            """,
            uuid,
            telegram_id,
        )
        return result.endswith(" 1")

    async def increment_catalog_install(self, uuid: str) -> None:
        await self.execute(
            "UPDATE funpay_plugin_catalog SET install_count=install_count+1 WHERE uuid=$1",
            uuid,
        )

    async def upsert_plugin(self, telegram_id: int, plugin: PluginData, source: str) -> None:
        await self.execute(
            """
            INSERT INTO funpay_plugins
                (telegram_id, uuid, filename, name, version, description, credits,
                 settings_page, source, enabled, uploaded_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, TRUE, NOW())
            ON CONFLICT (telegram_id, uuid) DO UPDATE
                SET filename=EXCLUDED.filename, name=EXCLUDED.name, version=EXCLUDED.version,
                    description=EXCLUDED.description, credits=EXCLUDED.credits,
                    settings_page=EXCLUDED.settings_page, source=EXCLUDED.source,
                    enabled=TRUE, uploaded_at=NOW()
            """,
            telegram_id,
            plugin.uuid,
            plugin.filename,
            plugin.name,
            plugin.version,
            plugin.description,
            plugin.credits,
            plugin.settings_page,
            source,
        )

    async def set_plugin_enabled(self, telegram_id: int, uuid: str, enabled: bool) -> None:
        await self.execute(
            "UPDATE funpay_plugins SET enabled=$3 WHERE telegram_id=$1 AND uuid=$2",
            telegram_id,
            uuid,
            enabled,
        )

    async def delete_plugin(self, telegram_id: int, uuid: str) -> None:
        await self.execute(
            "DELETE FROM funpay_plugins WHERE telegram_id=$1 AND uuid=$2",
            telegram_id,
            uuid,
        )

    async def get_plugin_setting(
        self, telegram_id: int, uuid: str, key: str, default: str = ""
    ) -> str:
        row = await self.fetchrow(
            """
            SELECT setting_value FROM funpay_plugin_settings
             WHERE telegram_id=$1 AND plugin_uuid=$2 AND setting_key=$3
            """,
            telegram_id,
            uuid,
            key,
        )
        return str(row["setting_value"]) if row else default

    async def set_plugin_setting(
        self, telegram_id: int, uuid: str, key: str, value: str
    ) -> None:
        await self.execute(
            """
            INSERT INTO funpay_plugin_settings
                (telegram_id, plugin_uuid, setting_key, setting_value, updated_at)
            VALUES ($1, $2, $3, $4, NOW())
            ON CONFLICT (telegram_id, plugin_uuid, setting_key) DO UPDATE
                SET setting_value=EXCLUDED.setting_value, updated_at=NOW()
            """,
            telegram_id,
            uuid,
            key,
            value,
        )

    async def get_plugin_telethon_session(
        self, telegram_id: int, uuid: str, session_id: int | None = None
    ) -> asyncpg.Record | None:
        return await self.fetchrow(
            """
            SELECT * FROM funpay_plugin_telethon_sessions
             WHERE telegram_id=$1 AND plugin_uuid=$2
               AND ($3::BIGINT IS NULL OR id=$3)
             ORDER BY updated_at, id
             LIMIT 1
            """,
            telegram_id,
            uuid,
            session_id,
        )

    async def get_plugin_telethon_sessions(
        self, telegram_id: int, uuid: str
    ) -> list[asyncpg.Record]:
        return list(await self.fetch(
            """
            SELECT * FROM funpay_plugin_telethon_sessions
             WHERE telegram_id=$1 AND plugin_uuid=$2
             ORDER BY updated_at, id
            """,
            telegram_id,
            uuid,
        ))

    async def get_plugin_telethon_session_by_id(
        self, telegram_id: int, session_id: int
    ) -> asyncpg.Record | None:
        return await self.fetchrow(
            """SELECT * FROM funpay_plugin_telethon_sessions
                WHERE telegram_id=$1 AND id=$2""",
            telegram_id,
            session_id,
        )

    async def save_plugin_telethon_session(
        self,
        telegram_id: int,
        uuid: str,
        phone_enc: str,
        session_enc: str,
        password_enc: str | None,
        telegram_user_id: int,
        telegram_username: str | None,
    ) -> asyncpg.Record:
        return await self.fetchrow(
            """
            INSERT INTO funpay_plugin_telethon_sessions
                (telegram_id, plugin_uuid, phone_enc, session_enc, password_enc,
                 telegram_user_id, telegram_username, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, NOW())
            ON CONFLICT (telegram_id, plugin_uuid, telegram_user_id) DO UPDATE
                SET phone_enc=EXCLUDED.phone_enc,
                    session_enc=EXCLUDED.session_enc,
                    password_enc=EXCLUDED.password_enc,
                    telegram_user_id=EXCLUDED.telegram_user_id,
                    telegram_username=EXCLUDED.telegram_username,
                    updated_at=NOW()
            RETURNING *
            """,
            telegram_id,
            uuid,
            phone_enc,
            session_enc,
            password_enc,
            telegram_user_id,
            telegram_username,
        )

    async def delete_plugin_telethon_session(
        self, telegram_id: int, uuid: str, session_id: int | None = None
    ) -> None:
        await self.execute(
            """
            DELETE FROM funpay_plugin_telethon_sessions
             WHERE telegram_id=$1 AND plugin_uuid=$2
               AND ($3::BIGINT IS NULL OR id=$3)
            """,
            telegram_id,
            uuid,
            session_id,
        )

    async def seed_official_playerok_plugins(self) -> None:
        for plugin in PLAYEROK_READY_PLUGINS:
            await self.execute(
                """
                INSERT INTO playerok_plugin_catalog
                    (uuid, owner_telegram_id, publisher_name, filename, name, version,
                     short_description, description, credits, source, is_official)
                VALUES ($1, NULL, 'Команда проекта', $2, $3, $4, $5, $6,
                        'FunPay aiogram bot', $7, TRUE)
                ON CONFLICT (uuid) DO UPDATE
                    SET publisher_name=EXCLUDED.publisher_name,
                        filename=EXCLUDED.filename, name=EXCLUDED.name,
                        version=EXCLUDED.version,
                        short_description=EXCLUDED.short_description,
                        description=EXCLUDED.description, credits=EXCLUDED.credits,
                        source=EXCLUDED.source, is_official=TRUE, updated_at=NOW()
                  WHERE playerok_plugin_catalog.is_official=TRUE
                """,
                plugin.uuid,
                plugin.filename,
                plugin.name,
                plugin.version,
                plugin.description,
                plugin.details,
                playerok_ready_plugin_source(plugin),
            )

    async def list_playerok_plugins(self, telegram_id: int) -> list[asyncpg.Record]:
        return await self.fetch(
            "SELECT * FROM playerok_plugins WHERE telegram_id=$1 ORDER BY uploaded_at, name",
            telegram_id,
        )

    async def get_playerok_plugin(
        self, telegram_id: int, uuid: str
    ) -> asyncpg.Record | None:
        return await self.fetchrow(
            "SELECT * FROM playerok_plugins WHERE telegram_id=$1 AND uuid=$2",
            telegram_id,
            uuid,
        )

    async def list_playerok_catalog_plugins(
        self, limit: int, offset: int
    ) -> tuple[list[asyncpg.Record], int]:
        rows = await self.fetch(
            """
            SELECT * FROM playerok_plugin_catalog
             ORDER BY is_official DESC, install_count DESC, updated_at DESC, name
             LIMIT $1 OFFSET $2
            """,
            limit,
            offset,
        )
        count_row = await self.fetchrow(
            "SELECT COUNT(*) AS count FROM playerok_plugin_catalog"
        )
        return rows, int(count_row["count"]) if count_row else 0

    async def get_playerok_catalog_plugin(self, uuid: str) -> asyncpg.Record | None:
        return await self.fetchrow(
            "SELECT * FROM playerok_plugin_catalog WHERE uuid=$1", uuid
        )

    async def publish_playerok_catalog_plugin(
        self,
        telegram_id: int,
        uuid: str,
        publisher_name: str,
        description: str,
    ) -> bool:
        row = await self.fetchrow(
            """
            INSERT INTO playerok_plugin_catalog
                (uuid, owner_telegram_id, publisher_name, filename, name, version,
                 short_description, description, credits, source, is_official,
                 published_at, updated_at)
            SELECT uuid, telegram_id, $3, filename, name, version, description, $4,
                   credits, source, FALSE, NOW(), NOW()
              FROM playerok_plugins
             WHERE telegram_id=$1 AND uuid=$2
            ON CONFLICT (uuid) DO UPDATE
                SET publisher_name=EXCLUDED.publisher_name,
                    filename=EXCLUDED.filename, name=EXCLUDED.name,
                    version=EXCLUDED.version,
                    short_description=EXCLUDED.short_description,
                    description=EXCLUDED.description, credits=EXCLUDED.credits,
                    source=EXCLUDED.source, updated_at=NOW()
              WHERE playerok_plugin_catalog.owner_telegram_id=$1
                AND playerok_plugin_catalog.is_official=FALSE
            RETURNING uuid
            """,
            telegram_id,
            uuid,
            publisher_name,
            description,
        )
        return row is not None

    async def unpublish_playerok_catalog_plugin(
        self, telegram_id: int, uuid: str
    ) -> bool:
        result = await self.execute(
            """
            DELETE FROM playerok_plugin_catalog
             WHERE uuid=$1 AND owner_telegram_id=$2 AND is_official=FALSE
            """,
            uuid,
            telegram_id,
        )
        return result.endswith(" 1")

    async def increment_playerok_catalog_install(self, uuid: str) -> None:
        await self.execute(
            """
            UPDATE playerok_plugin_catalog
               SET install_count=install_count+1
             WHERE uuid=$1
            """,
            uuid,
        )

    async def upsert_playerok_plugin(
        self, telegram_id: int, plugin: PlayerokPluginData, source: str
    ) -> None:
        await self.execute(
            """
            INSERT INTO playerok_plugins
                (telegram_id, uuid, filename, name, version, description, credits,
                 settings_page, source, enabled, uploaded_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, TRUE, NOW())
            ON CONFLICT (telegram_id, uuid) DO UPDATE
                SET filename=EXCLUDED.filename, name=EXCLUDED.name,
                    version=EXCLUDED.version, description=EXCLUDED.description,
                    credits=EXCLUDED.credits, settings_page=EXCLUDED.settings_page,
                    source=EXCLUDED.source, enabled=TRUE, uploaded_at=NOW()
            """,
            telegram_id,
            plugin.uuid,
            plugin.filename,
            plugin.name,
            plugin.version,
            plugin.description,
            plugin.credits,
            plugin.settings_page,
            source,
        )

    async def set_playerok_plugin_enabled(
        self, telegram_id: int, uuid: str, enabled: bool
    ) -> None:
        await self.execute(
            "UPDATE playerok_plugins SET enabled=$3 WHERE telegram_id=$1 AND uuid=$2",
            telegram_id,
            uuid,
            enabled,
        )

    async def delete_playerok_plugin(self, telegram_id: int, uuid: str) -> None:
        await self.execute(
            "DELETE FROM playerok_plugins WHERE telegram_id=$1 AND uuid=$2",
            telegram_id,
            uuid,
        )

    async def list_playerok_plugin_settings(
        self, telegram_id: int, uuid: str
    ) -> dict[str, str]:
        rows = await self.fetch(
            """
            SELECT setting_key, setting_value FROM playerok_plugin_settings
             WHERE telegram_id=$1 AND plugin_uuid=$2
            """,
            telegram_id,
            uuid,
        )
        return {str(row["setting_key"]): str(row["setting_value"]) for row in rows}

    async def set_playerok_plugin_setting(
        self, telegram_id: int, uuid: str, key: str, value: str
    ) -> None:
        await self.execute(
            """
            INSERT INTO playerok_plugin_settings
                (telegram_id, plugin_uuid, setting_key, setting_value, updated_at)
            VALUES ($1, $2, $3, $4, NOW())
            ON CONFLICT (telegram_id, plugin_uuid, setting_key) DO UPDATE
                SET setting_value=EXCLUDED.setting_value, updated_at=NOW()
            """,
            telegram_id,
            uuid,
            key,
            value,
        )

    async def active_users(self) -> list[asyncpg.Record]:
        return await self.fetch(
            """
            SELECT * FROM marketplace_accounts
             WHERE marketplace='funpay' AND enabled=TRUE
               AND proxy_enc IS NOT NULL AND credential_enc IS NOT NULL
            """
        )

    async def active_playerok_users(self) -> list[asyncpg.Record]:
        return await self.fetch(
            """
            SELECT * FROM marketplace_accounts
             WHERE marketplace='playerok' AND enabled=TRUE
               AND proxy_enc IS NOT NULL AND credential_enc IS NOT NULL
            """
        )

    async def list_delivery_rules(self, telegram_id: int) -> list[asyncpg.Record]:
        return await self.fetch(
            "SELECT * FROM funpay_delivery_rules WHERE telegram_id=$1 ORDER BY lot_title",
            telegram_id,
        )

    async def get_delivery_rule(self, telegram_id: int, rule_id: int) -> asyncpg.Record | None:
        return await self.fetchrow(
            "SELECT * FROM funpay_delivery_rules WHERE telegram_id=$1 AND id=$2",
            telegram_id,
            rule_id,
        )

    async def find_delivery_rule(
        self, telegram_id: int, lot_title: str
    ) -> asyncpg.Record | None:
        return await self.fetchrow(
            """
            SELECT * FROM funpay_delivery_rules
             WHERE telegram_id=$1 AND position(lot_title in $2)>0
             ORDER BY length(lot_title) DESC LIMIT 1
            """,
            telegram_id,
            lot_title,
        )

    async def save_delivery_rule(
        self, telegram_id: int, lot_id: int, lot_title: str, response: str
    ) -> asyncpg.Record:
        return await self.fetchrow(
            """
            INSERT INTO funpay_delivery_rules (telegram_id, lot_id, lot_title, response)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (telegram_id, lot_id) DO UPDATE
                SET lot_title=EXCLUDED.lot_title, response=EXCLUDED.response, updated_at=NOW()
            RETURNING *
            """,
            telegram_id,
            lot_id,
            lot_title,
            response,
        )

    async def add_delivery_products(
        self, telegram_id: int, rule_id: int, products: list[str]
    ) -> None:
        await self.execute(
            """
            UPDATE funpay_delivery_rules
               SET products=products || $3::TEXT[], updated_at=NOW()
             WHERE telegram_id=$1 AND id=$2
            """,
            telegram_id,
            rule_id,
            products,
        )

    async def clear_delivery_products(self, telegram_id: int, rule_id: int) -> None:
        await self.execute(
            """
            UPDATE funpay_delivery_rules
               SET products=ARRAY[]::TEXT[], updated_at=NOW()
             WHERE telegram_id=$1 AND id=$2
            """,
            telegram_id,
            rule_id,
        )

    async def toggle_delivery_rule(self, telegram_id: int, rule_id: int) -> None:
        await self.execute(
            """
            UPDATE funpay_delivery_rules SET enabled=NOT enabled, updated_at=NOW()
             WHERE telegram_id=$1 AND id=$2
            """,
            telegram_id,
            rule_id,
        )

    async def toggle_delivery_rule_option(
        self, telegram_id: int, rule_id: int, column: str
    ) -> None:
        if column not in {"disable_auto_restore", "disable_auto_disable"}:
            raise ValueError("Неизвестная настройка правила автовыдачи")
        await self.execute(
            f"""
            UPDATE funpay_delivery_rules
               SET {column}=NOT {column}, updated_at=NOW()
             WHERE telegram_id=$1 AND id=$2
            """,
            telegram_id,
            rule_id,
        )

    async def delete_delivery_rule(self, telegram_id: int, rule_id: int) -> None:
        await self.execute(
            "DELETE FROM funpay_delivery_rules WHERE telegram_id=$1 AND id=$2",
            telegram_id,
            rule_id,
        )

    async def claim_delivery(
        self, telegram_id: int, order_id: str, lot_title: str, amount: int
    ) -> tuple[asyncpg.Record, list[str], int, str | None] | None:
        if not self.pool:
            raise RuntimeError("База данных не подключена")
        async with self.pool.acquire() as connection:  # noqa: SIM117 - transaction needs connection.
            async with connection.transaction():
                duplicate = await connection.fetchval(
                    "SELECT 1 FROM funpay_delivery_log WHERE telegram_id=$1 AND order_id=$2",
                    telegram_id,
                    order_id,
                )
                if duplicate:
                    return None
                rule = await connection.fetchrow(
                    """
                    SELECT * FROM funpay_delivery_rules
                     WHERE telegram_id=$1 AND enabled=TRUE
                       AND position(lot_title in $2)>0
                     ORDER BY length(lot_title) DESC
                     LIMIT 1 FOR UPDATE
                    """,
                    telegram_id,
                    lot_title,
                )
                if not rule:
                    return None
                stock = list(rule["products"] or [])
                needs_product = "$product" in rule["response"]
                if needs_product and len(stock) < amount:
                    error = f"Недостаточно товаров: нужно {amount}, доступно {len(stock)}"
                    await connection.execute(
                        """
                        INSERT INTO funpay_delivery_log
                            (telegram_id, order_id, rule_id, status, details)
                        VALUES ($1, $2, $3, 'failed', $4)
                        """,
                        telegram_id,
                        order_id,
                        rule["id"],
                        error,
                    )
                    return rule, [], len(stock), error
                products = stock[:amount] if needs_product else []
                remaining = stock[amount:] if needs_product else stock
                await connection.execute(
                    "UPDATE funpay_delivery_rules SET products=$3, updated_at=NOW() WHERE telegram_id=$1 AND id=$2",
                    telegram_id,
                    rule["id"],
                    remaining,
                )
                await connection.execute(
                    """
                    INSERT INTO funpay_delivery_log
                        (telegram_id, order_id, rule_id, status)
                    VALUES ($1, $2, $3, 'processing')
                    """,
                    telegram_id,
                    order_id,
                    rule["id"],
                )
                return rule, products, len(remaining), None

    async def finish_delivery(
        self, telegram_id: int, order_id: str, status: str, details: str = ""
    ) -> None:
        await self.execute(
            """
            UPDATE funpay_delivery_log SET status=$3, details=$4
             WHERE telegram_id=$1 AND order_id=$2
            """,
            telegram_id,
            order_id,
            status,
            details,
        )

    async def restore_delivery_products(
        self, telegram_id: int, rule_id: int, products: list[str]
    ) -> None:
        if products:
            await self.execute(
                """
                UPDATE funpay_delivery_rules
                   SET products=$3::TEXT[] || products, updated_at=NOW()
                 WHERE telegram_id=$1 AND id=$2
                """,
                telegram_id,
                rule_id,
                products,
            )

    async def list_command_replies(self, telegram_id: int) -> list[asyncpg.Record]:
        return await self.fetch(
            "SELECT * FROM funpay_command_replies WHERE telegram_id=$1 ORDER BY trigger",
            telegram_id,
        )

    async def get_command_reply(self, telegram_id: int, reply_id: int) -> asyncpg.Record | None:
        return await self.fetchrow(
            "SELECT * FROM funpay_command_replies WHERE telegram_id=$1 AND id=$2",
            telegram_id,
            reply_id,
        )

    async def find_command_reply(self, telegram_id: int, trigger: str) -> asyncpg.Record | None:
        return await self.fetchrow(
            """
            SELECT * FROM funpay_command_replies
             WHERE telegram_id=$1 AND trigger=$2 AND enabled=TRUE
            """,
            telegram_id,
            trigger.casefold().strip(),
        )

    async def save_command_reply(
        self, telegram_id: int, trigger: str, response: str
    ) -> asyncpg.Record:
        return await self.fetchrow(
            """
            INSERT INTO funpay_command_replies (telegram_id, trigger, response)
            VALUES ($1, $2, $3)
            ON CONFLICT (telegram_id, trigger) DO UPDATE
                SET response=EXCLUDED.response, enabled=TRUE, updated_at=NOW()
            RETURNING *
            """,
            telegram_id,
            trigger.casefold().strip(),
            response,
        )

    async def toggle_command_reply(self, telegram_id: int, reply_id: int) -> None:
        await self.execute(
            """
            UPDATE funpay_command_replies SET enabled=NOT enabled, updated_at=NOW()
             WHERE telegram_id=$1 AND id=$2
            """,
            telegram_id,
            reply_id,
        )

    async def toggle_command_notification(self, telegram_id: int, reply_id: int) -> None:
        await self.execute(
            """
            UPDATE funpay_command_replies SET notify=NOT notify, updated_at=NOW()
             WHERE telegram_id=$1 AND id=$2
            """,
            telegram_id,
            reply_id,
        )

    async def delete_command_reply(self, telegram_id: int, reply_id: int) -> None:
        await self.execute(
            "DELETE FROM funpay_command_replies WHERE telegram_id=$1 AND id=$2",
            telegram_id,
            reply_id,
        )

    async def list_notification_targets(self, telegram_id: int) -> list[asyncpg.Record]:
        return await self.fetch(
            "SELECT * FROM funpay_notification_targets WHERE telegram_id=$1 ORDER BY created_at",
            telegram_id,
        )

    async def save_notification_target(
        self, telegram_id: int, chat_id: int, title: str
    ) -> None:
        await self.execute(
            """
            INSERT INTO funpay_notification_targets (telegram_id, chat_id, title)
            VALUES ($1, $2, $3)
            ON CONFLICT (telegram_id, chat_id) DO UPDATE
                SET title=EXCLUDED.title, enabled=TRUE
            """,
            telegram_id,
            chat_id,
            title,
        )

    async def delete_notification_target(self, telegram_id: int, chat_id: int) -> None:
        await self.execute(
            "DELETE FROM funpay_notification_targets WHERE telegram_id=$1 AND chat_id=$2",
            telegram_id,
            chat_id,
        )

    async def list_playerok_command_replies(self, telegram_id: int) -> list[asyncpg.Record]:
        return await self.fetch(
            "SELECT * FROM playerok_command_replies WHERE telegram_id=$1 ORDER BY trigger",
            telegram_id,
        )

    async def get_playerok_command_reply(
        self, telegram_id: int, reply_id: int
    ) -> asyncpg.Record | None:
        return await self.fetchrow(
            "SELECT * FROM playerok_command_replies WHERE telegram_id=$1 AND id=$2",
            telegram_id,
            reply_id,
        )

    async def find_playerok_command_reply(
        self, telegram_id: int, trigger: str
    ) -> asyncpg.Record | None:
        return await self.fetchrow(
            """
            SELECT * FROM playerok_command_replies
             WHERE telegram_id=$1 AND trigger=$2 AND enabled=TRUE
            """,
            telegram_id,
            trigger.casefold().strip(),
        )

    async def save_playerok_command_reply(
        self, telegram_id: int, trigger: str, response: str
    ) -> asyncpg.Record:
        return await self.fetchrow(
            """
            INSERT INTO playerok_command_replies (telegram_id, trigger, response)
            VALUES ($1, $2, $3)
            ON CONFLICT (telegram_id, trigger) DO UPDATE
                SET response=EXCLUDED.response, enabled=TRUE, updated_at=NOW()
            RETURNING *
            """,
            telegram_id,
            trigger.casefold().strip(),
            response,
        )

    async def toggle_playerok_command_reply(self, telegram_id: int, reply_id: int) -> None:
        await self.execute(
            """
            UPDATE playerok_command_replies SET enabled=NOT enabled, updated_at=NOW()
             WHERE telegram_id=$1 AND id=$2
            """,
            telegram_id,
            reply_id,
        )

    async def delete_playerok_command_reply(self, telegram_id: int, reply_id: int) -> None:
        await self.execute(
            "DELETE FROM playerok_command_replies WHERE telegram_id=$1 AND id=$2",
            telegram_id,
            reply_id,
        )

    async def list_playerok_delivery_rules(self, telegram_id: int) -> list[asyncpg.Record]:
        return await self.fetch(
            "SELECT * FROM playerok_delivery_rules WHERE telegram_id=$1 ORDER BY item_title",
            telegram_id,
        )

    async def get_playerok_delivery_rule(
        self, telegram_id: int, rule_id: int
    ) -> asyncpg.Record | None:
        return await self.fetchrow(
            "SELECT * FROM playerok_delivery_rules WHERE telegram_id=$1 AND id=$2",
            telegram_id,
            rule_id,
        )

    async def save_playerok_delivery_rule(
        self, telegram_id: int, item_id: str, item_title: str, response: str
    ) -> asyncpg.Record:
        return await self.fetchrow(
            """
            INSERT INTO playerok_delivery_rules (telegram_id, item_id, item_title, response)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (telegram_id, item_id) DO UPDATE
                SET item_title=EXCLUDED.item_title, response=EXCLUDED.response,
                    enabled=TRUE, updated_at=NOW()
            RETURNING *
            """,
            telegram_id,
            item_id,
            item_title,
            response,
        )

    async def add_playerok_delivery_products(
        self, telegram_id: int, rule_id: int, products: list[str]
    ) -> None:
        await self.execute(
            """
            UPDATE playerok_delivery_rules
               SET products=products || $3::TEXT[], updated_at=NOW()
             WHERE telegram_id=$1 AND id=$2
            """,
            telegram_id,
            rule_id,
            products,
        )

    async def clear_playerok_delivery_products(self, telegram_id: int, rule_id: int) -> None:
        await self.execute(
            """
            UPDATE playerok_delivery_rules
               SET products=ARRAY[]::TEXT[], updated_at=NOW()
             WHERE telegram_id=$1 AND id=$2
            """,
            telegram_id,
            rule_id,
        )

    async def toggle_playerok_delivery_rule(self, telegram_id: int, rule_id: int) -> None:
        await self.execute(
            """
            UPDATE playerok_delivery_rules SET enabled=NOT enabled, updated_at=NOW()
             WHERE telegram_id=$1 AND id=$2
            """,
            telegram_id,
            rule_id,
        )

    async def delete_playerok_delivery_rule(self, telegram_id: int, rule_id: int) -> None:
        await self.execute(
            "DELETE FROM playerok_delivery_rules WHERE telegram_id=$1 AND id=$2",
            telegram_id,
            rule_id,
        )

    async def claim_playerok_delivery(
        self, telegram_id: int, deal_id: str, item_id: str
    ) -> tuple[asyncpg.Record, list[str], int, str | None] | None:
        if not self.pool:
            raise RuntimeError("База данных не подключена")
        async with self.pool.acquire() as connection:  # noqa: SIM117 - transaction needs connection.
            async with connection.transaction():
                if await connection.fetchval(
                    "SELECT 1 FROM playerok_delivery_log WHERE telegram_id=$1 AND deal_id=$2",
                    telegram_id,
                    deal_id,
                ):
                    return None
                rule = await connection.fetchrow(
                    """
                    SELECT * FROM playerok_delivery_rules
                     WHERE telegram_id=$1 AND item_id=$2 AND enabled=TRUE
                     LIMIT 1 FOR UPDATE
                    """,
                    telegram_id,
                    item_id,
                )
                if not rule:
                    return None
                stock = list(rule["products"] or [])
                needs_product = "$product" in rule["response"]
                if needs_product and not stock:
                    error = "Закончились товары для автовыдачи"
                    await connection.execute(
                        """
                        INSERT INTO playerok_delivery_log
                            (telegram_id, deal_id, rule_id, status, details)
                        VALUES ($1, $2, $3, 'failed', $4)
                        """,
                        telegram_id,
                        deal_id,
                        rule["id"],
                        error,
                    )
                    return rule, [], 0, error
                products = stock[:1] if needs_product else []
                remaining = stock[1:] if needs_product else stock
                await connection.execute(
                    "UPDATE playerok_delivery_rules SET products=$3, updated_at=NOW() WHERE telegram_id=$1 AND id=$2",
                    telegram_id,
                    rule["id"],
                    remaining,
                )
                await connection.execute(
                    """
                    INSERT INTO playerok_delivery_log (telegram_id, deal_id, rule_id, status)
                    VALUES ($1, $2, $3, 'processing')
                    """,
                    telegram_id,
                    deal_id,
                    rule["id"],
                )
                return rule, products, len(remaining), None

    async def finish_playerok_delivery(
        self, telegram_id: int, deal_id: str, status: str, details: str = ""
    ) -> None:
        await self.execute(
            """
            UPDATE playerok_delivery_log SET status=$3, details=$4
             WHERE telegram_id=$1 AND deal_id=$2
            """,
            telegram_id,
            deal_id,
            status,
            details,
        )

    async def create_playerok_promotion_request(
        self,
        telegram_id: int,
        account_id: int,
        item_id: str,
        item_title: str,
        priority_status_id: str,
        priority_name: str,
        expected_price: int,
        period_days: int,
    ) -> asyncpg.Record:
        token = os.urandom(8).hex()
        row = await self.fetchrow(
            """
            INSERT INTO playerok_promotion_requests
                (token, telegram_id, account_id, item_id, item_title,
                 priority_status_id, priority_name, expected_price, period_days)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            RETURNING *
            """,
            token,
            telegram_id,
            account_id,
            item_id,
            clipped(item_title, 500),
            priority_status_id,
            clipped(priority_name, 200),
            expected_price,
            period_days,
        )
        if not row:
            raise RuntimeError("Не удалось создать запрос продвижения")
        return row

    async def get_playerok_promotion_request(
        self, telegram_id: int, token: str
    ) -> asyncpg.Record | None:
        return await self.fetchrow(
            """
            SELECT * FROM playerok_promotion_requests
             WHERE telegram_id=$1 AND token=$2
            """,
            telegram_id,
            token,
        )

    async def claim_playerok_promotion_request(
        self, telegram_id: int, token: str
    ) -> asyncpg.Record | None:
        return await self.fetchrow(
            """
            UPDATE playerok_promotion_requests
               SET status='processing', updated_at=NOW()
             WHERE telegram_id=$1 AND token=$2 AND status='pending'
               AND created_at > NOW() - INTERVAL '15 minutes'
            RETURNING *
            """,
            telegram_id,
            token,
        )

    async def finish_playerok_promotion_request(
        self, telegram_id: int, token: str, status: str, error_text: str = ""
    ) -> None:
        if status not in {"succeeded", "failed"}:
            raise ValueError("Неизвестный статус продвижения")
        await self.execute(
            """
            UPDATE playerok_promotion_requests
               SET status=$3, error_text=$4, updated_at=NOW()
             WHERE telegram_id=$1 AND token=$2 AND status='processing'
            """,
            telegram_id,
            token,
            status,
            clipped(error_text, 1000),
        )

    async def restore_playerok_delivery_products(
        self, telegram_id: int, rule_id: int, products: list[str]
    ) -> None:
        if products:
            await self.execute(
                """
                UPDATE playerok_delivery_rules
                   SET products=$3::TEXT[] || products, updated_at=NOW()
                 WHERE telegram_id=$1 AND id=$2
                """,
                telegram_id,
                rule_id,
                products,
            )


def normalize_proxy(raw: str) -> str:
    value = raw.strip()
    if "://" not in value:
        value = "http://" + value
    parsed = urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https", "socks4", "socks5", "socks5h"}:
        raise ValueError("Поддерживаются http, https, socks4, socks5 и socks5h")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Некорректный порт прокси") from exc
    if not parsed.hostname or not port:
        raise ValueError("Нужен адрес вида user:password@host:port")
    return value


def proxy_dict(proxy: str) -> dict[str, str]:
    return {"http": proxy, "https": proxy}


def proxy_label(proxy: str) -> str:
    parsed = urlsplit(proxy)
    return f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"


def masked_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 5:
        return "скрыт"
    return f"+{digits[:2]}{'•' * max(3, len(digits) - 4)}{digits[-2:]}"


def funpay_connection_error_message(exc: BaseException) -> str:
    """Возвращает безопасную подсказку без вывода прокси-логина и пароля."""
    if getattr(exc, "status_code", None) == 407 or "407" in str(exc):
        return (
            "Прокси отклонил авторизацию (ошибка 407). Проверьте логин, пароль, "
            "тип прокси и разрешённый IP у провайдера."
        )
    return "FunPay не принял данные. Проверьте доступность прокси и актуальность golden_key."


def playerok_proxy_value(proxy: str) -> str:
    parsed = urlsplit(proxy)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("PlayerokAPI поддерживает IPv4 HTTP/HTTPS-прокси")
    credentials = ""
    if parsed.username:
        credentials = parsed.username
        if parsed.password:
            credentials += f":{parsed.password}"
        credentials += "@"
    return f"{credentials}{parsed.hostname}:{parsed.port}"


def create_playerok_account(cookie: str, proxy: str) -> Any:
    """Создаёт независимый аккаунт, обходя singleton в PlayerokAPI."""
    if PlayerokAccount is None:
        details = f": {PLAYEROK_IMPORT_ERROR}" if PLAYEROK_IMPORT_ERROR else ""
        raise RuntimeError(f"PlayerokAPI не загрузился в текущей сборке{details}")
    account = object.__new__(PlayerokAccount)
    kwargs: dict[str, Any] = {
        "user_agent": USER_AGENT,
        "proxy": playerok_proxy_value(proxy),
        "requests_timeout": 20,
    }
    if "=" in cookie:
        kwargs["cookies"] = cookie
    else:
        kwargs["token"] = cookie
    try:
        PlayerokAccount.__init__(account, **kwargs)
    except FileNotFoundError:
        # PlayerokAPI 1.1 не объявляет cacert.pem в package_data. К этому моменту
        # __init__ уже заполнил данные аккаунта, поэтому безопасно завершаем настройку клиентов.
        account._cert_path = certifi.where()
        account._tmp_cert_path = certifi.where()
        account._Account__tls_requests = None
        account._Account__curl_session = None
        account._Account__request_lock = threading.RLock()
        account._refresh_clients()
    return account


PLAYEROK_CHECK_EMAIL_QUERY = """mutation checkEmailAuthCode($input: CheckEmailAuthCodeInput!) {
  checkEmailAuthCode(input: $input) {
    id
    username
    email
    role
    __typename
  }
}"""


def _playerok_auth_headers(operation: str, cookie: str = "") -> dict[str, str]:
    headers = {
        "accept": "*/*",
        "content-type": "application/json",
        "origin": "https://playerok.com",
        "referer": "https://playerok.com/",
        "user-agent": USER_AGENT,
        "x-apollo-operation-name": operation,
        "x-gql-op": operation,
        "x-gql-path": "/",
    }
    if cookie:
        headers["cookie"] = cookie
    return headers


def _playerok_response_json(response: Any) -> dict[str, Any]:
    try:
        payload = response.json()
    except Exception as exc:
        raise RuntimeError(
            f"Playerok вернул не JSON (HTTP {getattr(response, 'status_code', '—')})"
        ) from exc
    if getattr(response, "status_code", 0) != 200:
        raise RuntimeError(f"Playerok вернул HTTP {response.status_code}")
    errors = payload.get("errors") or []
    if errors:
        message = errors[0].get("message", "Неизвестная ошибка Playerok")
        raise RuntimeError(str(message))
    return payload


def _playerok_session_cookies(session: Any, response: Any | None = None) -> str:
    cookies: dict[str, str] = {}
    responses = [response, *list(getattr(response, "history", None) or [])]
    sources = [getattr(session, "cookies", None)]
    sources.extend(getattr(item, "cookies", None) for item in responses if item)
    for source in sources:
        if source is None:
            continue
        try:
            cookies.update({str(key): str(value) for key, value in source.get_dict().items()})
        except AttributeError:
            try:
                cookies.update({str(key): str(value) for key, value in source.items()})
            except (AttributeError, TypeError, ValueError):
                continue
    for item in responses:
        headers = getattr(item, "headers", None)
        if headers is None:
            continue
        raw_values: list[str] = []
        get_list = getattr(headers, "get_list", None)
        if callable(get_list):
            try:
                raw_values.extend(str(value) for value in get_list("set-cookie"))
            except (KeyError, TypeError, ValueError):
                pass
        if not raw_values:
            try:
                raw = headers.get("set-cookie", "")
            except (AttributeError, KeyError, TypeError):
                raw = ""
            if raw:
                raw_values.append(str(raw))
        for raw in raw_values:
            parsed = SimpleCookie()
            try:
                parsed.load(raw)
            except (CookieError, TypeError, ValueError):
                continue
            cookies.update(
                {
                    str(key): str(morsel.value)
                    for key, morsel in parsed.items()
                    if morsel.value
                }
            )
        for header_name in (
            "x-auth-token",
            "x-access-token",
            "authorization",
        ):
            try:
                raw_token = str(headers.get(header_name, "") or "").strip()
            except (AttributeError, KeyError, TypeError):
                raw_token = ""
            if raw_token:
                cookies.setdefault("token", raw_token.removeprefix("Bearer ").strip())
    return "; ".join(f"{key}={value}" for key, value in cookies.items())


def request_playerok_email_code(email: str, proxy: str) -> str:
    """Отправляет одноразовый код и возвращает cookie незавершённой auth-сессии."""
    try:
        from curl_cffi import requests as curl_requests
    except ImportError as exc:
        raise RuntimeError("curl_cffi не установлен в текущей сборке") from exc
    session = curl_requests.Session(
        impersonate="chrome",
        proxy=proxy,
        timeout=25,
    )
    payload = {
        "operationName": "getEmailAuthCode",
        "query": (
            "mutation getEmailAuthCode($email: String!) {\n"
            "  getEmailAuthCode(input: {email: $email})\n}"
        ),
        "variables": {"email": email},
    }
    response = session.post(
        "https://playerok.com/graphql",
        json=payload,
        headers=_playerok_auth_headers("getEmailAuthCode"),
    )
    data = _playerok_response_json(response)
    if not data.get("data", {}).get("getEmailAuthCode"):
        raise RuntimeError("Playerok не подтвердил отправку кода")
    return _playerok_session_cookies(session, response)


def verify_playerok_email_code(
    email: str, code: str, proxy: str, session_cookie: str
) -> tuple[str, dict[str, Any]]:
    """Подтверждает код и возвращает полный cookie-заголовок и профиль viewer."""
    try:
        from curl_cffi import requests as curl_requests
    except ImportError as exc:
        raise RuntimeError("curl_cffi не установлен в текущей сборке") from exc
    session = curl_requests.Session(
        impersonate="chrome",
        proxy=proxy,
        timeout=25,
    )
    payload = {
        "operationName": "checkEmailAuthCode",
        "query": PLAYEROK_CHECK_EMAIL_QUERY,
        "variables": {"input": {"email": email, "code": code}},
    }
    response = session.post(
        "https://playerok.com/graphql",
        json=payload,
        headers=_playerok_auth_headers("checkEmailAuthCode", session_cookie),
    )
    data = _playerok_response_json(response)
    viewer = data.get("data", {}).get("checkEmailAuthCode")
    if not viewer:
        raise RuntimeError("Playerok не подтвердил код")
    cookie = _playerok_session_cookies(session, response)
    merged: dict[str, str] = {}
    for raw in (session_cookie, cookie):
        for part in raw.split(";"):
            if "=" in part:
                key, value = part.split("=", 1)
                merged[key.strip()] = value.strip()
    # Playerok постепенно переводит сессии с cookie `token` на `auid`.
    # Не требуем конкретное имя: сразу после этой функции обработчик
    # создаёт Account и вызывает get(), то есть проверяет сессию у самого Playerok.
    if not merged:
        raise RuntimeError(
            "Playerok подтвердил код, но не вернул cookie сесии"
        )
    return "; ".join(f"{key}={value}" for key, value in merged.items()), viewer


def clipped(value: Any, size: int = 700) -> str:
    text = str(value or "")
    return text if len(text) <= size else text[: size - 1] + "…"


def render_template(
    text: str,
    *,
    message: Any | None = None,
    order: Any | None = None,
    review: Any | None = None,
    account: Account | None = None,
    chat_id: int | str | None = None,
    chat_name: str | None = None,
) -> str:
    """Подставляет безопасные текстовые переменные в исходящие сообщения FunPay."""
    now = datetime.now(timezone.utc).astimezone()
    username = chat_name or ""
    message_text = ""
    if message is not None:
        username = message.author or message.chat_name or username
        chat_name = message.chat_name or chat_name
        chat_id = message.chat_id if chat_id is None else chat_id
        message_text = str(message)
    if order is not None:
        username = order.buyer_username or username
        chat_id = order.chat_id if chat_id is None else chat_id
    if review is None and order is not None:
        review = getattr(order, "review", None)
    order_title = ""
    if order is not None:
        order_title = getattr(order, "title", None) or getattr(order, "description", None) or ""
    variables = {
        "$full_date": now.strftime("%d.%m.%Y"),
        "$date": now.strftime("%d.%m.%Y"),
        "$full_time": now.strftime("%H:%M:%S"),
        "$time": now.strftime("%H:%M"),
        "$username": str(username or ""),
        "$chat_name": str(chat_name or username or ""),
        "$chat_id": str(chat_id or ""),
        "$message_text": message_text,
        "$account_name": str(account.username if account else ""),
        "$account_id": str(account.id if account else ""),
        "$order_id": str(order.id if order else ""),
        "$order_link": f"https://funpay.com/orders/{order.id}/" if order else "",
        "$order_title": str(order_title),
        "$stars": str(getattr(review, "stars", "") or ""),
        "$rating": str(getattr(review, "stars", "") or ""),
        "$review_text": str(getattr(review, "text", "") or ""),
        "$review_reply": str(getattr(review, "reply", "") or ""),
    }
    for variable in sorted(variables, key=len, reverse=True):
        text = text.replace(variable, variables[variable])
    return text


def render_playerok_template(
    text: str, account: Any, *, chat: Any | None = None, message: Any | None = None,
    deal: Any | None = None,
) -> str:
    """Подставляет общие переменные без привязки к объектам FunPay."""
    buyer = getattr(message, "user", None) or getattr(deal, "user", None)
    item = getattr(deal, "item", None)
    text = text.replace("$message_text", str(getattr(message, "text", "") or ""))
    text = text.replace("$order_link", "")
    return render_template(
        text,
        account=account,
        chat_id=getattr(chat, "id", None),
        chat_name=getattr(buyer, "username", None) or getattr(chat, "id", None),
        order=SimpleNamespace(
            id=str(getattr(deal, "id", "")),
            buyer_username=getattr(buyer, "username", None),
            chat_id=getattr(chat, "id", None),
            title=getattr(item, "name", None),
        ) if deal else None,
    )


def format_money(value: float) -> str:
    return f"{value:,.2f}".replace(",", " ").rstrip("0").rstrip(".")


def playerok_paid_priorities(values: list[Any]) -> list[Any]:
    """Оставляет платные тарифы Playerok и сортирует их по цене."""
    result = []
    for value in values:
        try:
            price = int(getattr(value, "price", 0) or 0)
        except (TypeError, ValueError):
            continue
        if price > 0 and getattr(value, "id", None):
            result.append(value)
    return sorted(result, key=lambda item: int(item.price))


def playerok_priority_label(value: Any) -> str:
    name = str(getattr(value, "name", None) or "Продвижение")
    period = int(getattr(value, "period", 0) or 0)
    price = int(getattr(value, "price", 0) or 0)
    duration = f" · {period} дн." if period else ""
    return f"{name}{duration} · {format_money(price)} ₽"


def within_work_hours(start: int, end: int, hour: int) -> bool:
    if start == 0 and end == 24:
        return True
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def extract_order_id(value: Any) -> str | None:
    match = re.search(r"#([A-Za-z0-9_-]{4,40})", str(value or ""))
    return match.group(1) if match else None


def normalize_review_reply(value: str) -> str:
    lines = value.strip().splitlines()[:10]
    return "\n".join(lines)[:999].strip()


@dataclass
class SalesStats:
    days: int | None
    total: int = 0
    closed: int = 0
    paid: int = 0
    refunded: int = 0
    buyers: set[int] = field(default_factory=set)
    revenue: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    refunded_sum: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    lot_counts: Counter[str] = field(default_factory=Counter)
    truncated: bool = False


def load_sales_stats(account: Account, days: int | None, max_pages: int = 200) -> SalesStats:
    """Собирает статистику продаж, проходя страницы заказов до начала периода."""
    moscow_now = datetime.now(timezone(timedelta(hours=3))).replace(tzinfo=None)
    since = moscow_now - timedelta(days=days) if days else None
    stats = SalesStats(days)
    cursor = None
    locale = None
    subcategories = None
    for _ in range(max_pages):
        cursor, orders, locale, subcategories = account.get_sales(
            start_from=cursor,
            locale=locale,
            subcategories=subcategories,
        )
        reached_period_start = False
        for order in orders:
            if since and order.date < since:
                reached_period_start = True
                continue
            stats.total += 1
            stats.buyers.add(order.buyer_id)
            currency = str(order.currency)
            if order.status is types.OrderStatuses.CLOSED:
                stats.closed += 1
                stats.revenue[currency] += order.price
                stats.lot_counts[clipped(order.description, 120)] += 1
            elif order.status is types.OrderStatuses.PAID:
                stats.paid += 1
            elif order.status in {
                types.OrderStatuses.REFUNDED,
                types.OrderStatuses.PARTIALLY_REFUNDED,
            }:
                stats.refunded += 1
                stats.refunded_sum[currency] += order.price
        if reached_period_start or not cursor:
            break
    else:
        stats.truncated = bool(cursor)
    return stats


def format_sales_stats(stats: SalesStats) -> str:
    period = "за всё время" if stats.days is None else f"за {stats.days} дн."
    revenue = ", ".join(
        f"{format_money(value)} {html.escape(currency)}"
        for currency, value in sorted(stats.revenue.items())
    ) or "0"
    refunds = ", ".join(
        f"{format_money(value)} {html.escape(currency)}"
        for currency, value in sorted(stats.refunded_sum.items())
    ) or "0"
    top = "\n".join(
        f"{index}. {html.escape(title)} — <b>{count}</b>"
        for index, (title, count) in enumerate(stats.lot_counts.most_common(3), 1)
    ) or "нет закрытых заказов"
    note = "\n\n⚠️ Достигнут лимит 200 страниц заказов." if stats.truncated else ""
    return (
        f"📊 <b>Статистика {period}</b>\n\n"
        f"Всего заказов: <b>{stats.total}</b>\n"
        f"Закрыто: <b>{stats.closed}</b>\n"
        f"Ожидают выполнения: <b>{stats.paid}</b>\n"
        f"Возвратов: <b>{stats.refunded}</b> на {refunds}\n"
        f"Уникальных покупателей: <b>{len(stats.buyers)}</b>\n"
        f"Выручка по закрытым: <b>{revenue}</b>\n\n"
        f"🏆 <b>Популярные лоты</b>\n{top}{note}"
    )


@dataclass
class LotBulkResult:
    common_total: int = 0
    currency_total: int = 0
    changed: int = 0
    errors: list[str] = field(default_factory=list)


def load_lot_inventory(account: Account) -> tuple[Any, list[Any], list[Any]]:
    profile = account.get_user(account.id)
    lots = profile.get_lots()
    common = [
        lot
        for lot in lots
        if lot.subcategory.type is types.SubCategoryTypes.COMMON
    ]
    currency = [
        lot
        for lot in lots
        if lot.subcategory.type is types.SubCategoryTypes.CURRENCY
    ]
    return profile, common, currency


def apply_bulk_lot_action(account: Account, action: str) -> LotBulkResult:
    """Массово меняет обычные и валютные предложения одного аккаунта."""
    if action not in {"activate", "deactivate", "delete"}:
        raise ValueError("Неизвестное действие с лотами")
    _, common, currency = load_lot_inventory(account)
    result = LotBulkResult(len(common), len(currency))
    for lot in common:
        try:
            if action == "delete":
                account.delete_lot(int(lot.id))
            else:
                fields = account.get_lot_fields(int(lot.id))
                fields.active = action == "activate"
                account.save_lot(fields.renew_fields())
            result.changed += 1
        except Exception as exc:  # noqa: BLE001 - API операций с лотами выбрасывает разные исключения.
            result.errors.append(f"{lot.id}: {clipped(exc, 120)}")

    subcategories = {lot.subcategory.id: lot.subcategory for lot in currency}.values()
    for subcategory in subcategories:
        try:
            fields = account.get_chip_fields(subcategory.id)
            for offer in fields.chip_offers.values():
                offer.active = action == "activate" if action != "delete" else False
            account.save_chip(fields.renew_fields())
            result.changed += len(fields.chip_offers)
        except Exception as exc:  # noqa: BLE001 - API валютных лотов выбрасывает разные исключения.
            result.errors.append(f"валюта {subcategory.id}: {clipped(exc, 120)}")
    return result


def order_status_label(status: types.OrderStatuses) -> str:
    return {
        types.OrderStatuses.PAID: "оплачен, ожидает выполнения",
        types.OrderStatuses.CLOSED: "закрыт",
        types.OrderStatuses.REFUNDED: "возврат",
        types.OrderStatuses.PARTIALLY_REFUNDED: "частичный возврат",
        types.OrderStatuses.UNPAID: "не оплачен",
    }.get(status, status.name.lower())


def format_order(order: types.Order) -> str:
    """Формирует карточку заказа без выдачи сохранённых секретов товара."""
    title = order.title or (order.subcategory.name if order.subcategory else "—")
    details = [
        "📦 <b>Заказ FunPay</b>",
        f"ID: <code>{html.escape(str(order.id))}</code>",
        f"Статус: <b>{html.escape(order_status_label(order.status))}</b>",
        f"Товар: {html.escape(clipped(title, 1000))}",
        f"Количество: <b>{order.amount}</b>",
        f"Сумма: <b>{format_money(order.sum)} {html.escape(str(order.currency))}</b>",
        f"Покупатель: {html.escape(order.buyer_username or '—')} (<code>{order.buyer_id}</code>)",
        f"Продавец: {html.escape(order.seller_username or '—')} (<code>{order.seller_id}</code>)",
    ]
    if order.server:
        details.append(f"Сервер: {html.escape(order.server.name or '—')}")
    if order.side:
        details.append(f"Сторона: {html.escape(order.side.name or '—')}")
    if order.player:
        details.append(f"Персонаж: {html.escape(order.player)}")
    details.append(f"Чат: <code>{html.escape(str(order.chat_id))}</code>")
    return "\n".join(details)


def format_chat_history(chat: Any, account_id: int) -> list[str]:
    """Формирует всю доступную историю чата в валидные Telegram HTML-блоки."""
    title = f"💬 <b>Чат с {html.escape(chat.name or '—')}</b> · <code>{chat.id}</code>"
    blocks: list[str] = []
    if chat.looking_link:
        blocks.append(
            f"👀 <b>Покупатель смотрит:</b> "
            f"<a href=\"{html.escape(chat.looking_link, quote=True)}\">"
            f"{html.escape(chat.looking_text or 'лот')}</a>"
        )
    for item in chat.messages:
        incoming = False
        if item.author_id == 0:
            icon, author = "⚙️", "FunPay"
        elif item.author_id == account_id or item.by_bot or item.by_vertex:
            icon, author = "🟢", item.author or "Вы"
        else:
            icon, author = "🔵", item.author or chat.name or "Покупатель"
            incoming = True
        body = item.text or (f'<a href="{html.escape(item.image_link, quote=True)}">Изображение</a>' if item.image_link else "[без текста]")
        if item.text:
            body = html.escape(clipped(body, 2600))
        message_block = (
            f"<pre>{body}</pre>"
            if incoming and item.text
            else f"<blockquote>{body}</blockquote>"
        )
        blocks.append(f"{icon} <b>{html.escape(author)}</b>\n{message_block}")
    if not blocks:
        blocks.append("Сообщений пока нет.")

    chunks: list[str] = []
    current = title
    for block in blocks:
        candidate = f"{current}\n\n{block}"
        if len(candidate) > 3800 and current != title:
            chunks.append(current)
            current = block
        else:
            current = candidate
    chunks.append(current)
    return chunks


def load_full_chat(account: Account, chat_id: int, max_messages: int = 2000) -> tuple[types.Chat, bool]:
    """Загружает доступную историю назад по страницам FunPay."""
    chat = account.get_chat(chat_id, True)
    messages = list(chat.messages)
    seen_ids = {item.id for item in messages if item.id is not None}
    truncated = False
    while seen_ids and len(messages) < max_messages:
        cursor = min(seen_ids)
        older = account.get_chat_history(chat_id, cursor, chat.name)
        new_items = [item for item in older if item.id is not None and item.id not in seen_ids]
        if not new_items:
            break
        messages.extend(new_items)
        seen_ids.update(item.id for item in new_items)
        if min(item.id for item in new_items) >= cursor:
            break
    if len(messages) >= max_messages:
        messages = sorted(messages, key=lambda item: item.id or 0)[-max_messages:]
        truncated = True
    else:
        messages.sort(key=lambda item: item.id or 0)
    chat.messages = messages
    return chat, truncated


def load_detailed_balance(account: Account) -> types.Balance:
    """Получает общий и доступный к выводу баланс во всех валютах."""
    profile = account.get_user(account.id)
    lots = profile.get_common_lots()
    if lots:
        try:
            return account.get_balance(lots[0].id)
        except Exception:
            logger.debug("Не удалось получить баланс через собственный лот", exc_info=True)
    subcategories = account.get_sorted_subcategories()[types.SubCategoryTypes.COMMON]
    for subcategory_id in subcategories:
        try:
            public_lots = account.get_subcategory_public_lots(types.SubCategoryTypes.COMMON, subcategory_id)
            if public_lots:
                return account.get_balance(public_lots[0].id)
        except Exception:
            logger.debug(
                "Не удалось получить баланс через подкатегорию %s",
                subcategory_id,
                exc_info=True,
            )
            continue
    raise RuntimeError("Не найден лот, через который FunPay отдаёт подробный баланс")


@dataclass
class AccountRuntime:
    telegram_id: int
    account: Account
    runner: Runner
    account_key: int = 0
    account_label: str = ""
    keep_online_enabled: bool = True
    auto_raise_enabled: bool = False
    stop_event: threading.Event = field(default_factory=threading.Event)
    tasks: list[asyncio.Task[Any]] = field(default_factory=list)
    background_tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    chat_notification_wake: asyncio.Event = field(default_factory=asyncio.Event)
    raise_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_raise_at: datetime | None = None
    next_raise_at: float = 0
    last_raise_summary: str = "ещё не запускалось"
    raise_schedule: dict[int, float] = field(default_factory=dict)


@dataclass
class PlayerokRuntime:
    telegram_id: int
    account: Any
    account_key: int = 0
    account_label: str = ""
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[Any] | None = None
    publish_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    message_ids: dict[str, str] = field(default_factory=dict)
    deal_statuses: dict[str, str] = field(default_factory=dict)
    review_ids: set[str] = field(default_factory=set)
    initialized: bool = False
    next_auto_publish_at: float = 0
    poll_failures: int = 0


class RuntimeManager:
    def __init__(self, bot: Bot, db: Database, secrets: SecretBox):
        self.bot = bot
        self.db = db
        self.secrets = secrets
        self.runtimes: dict[int, AccountRuntime] = {}
        # Set only after the configured HTTPS Mini App listener is running.
        self.dashboard_url: str | None = None
        self.playerok_runtimes: dict[int, PlayerokRuntime] = {}
        self.funpay_account_runtimes: dict[int, AccountRuntime] = {}
        self.playerok_account_runtimes: dict[int, PlayerokRuntime] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self.telethon = PluginTelethonService(db, secrets)
        self.plugins = PluginManager(db, bot, self.telethon)
        self.playerok_plugins = PlayerokPluginManager(db, bot)
        self.connection_tasks: dict[tuple[str, int], asyncio.Task[Any]] = {}

    async def _reload_funpay_plugins(
        self, telegram_id: int, runtime: AccountRuntime
    ) -> None:
        """Перезапускает плагины, не позволяя их хукам блокировать подключение аккаунта."""
        if telegram_id in self.plugins.runtimes:
            try:
                await asyncio.wait_for(
                    self.plugins.stop_runtime(telegram_id),
                    timeout=PLUGIN_STOP_TIMEOUT,
                )
            except TimeoutError:
                logger.warning(
                    "Остановка FunPay-плагинов пользователя %s превысила тайм-аут",
                    telegram_id,
                )
                self.plugins.runtimes.pop(telegram_id, None)
            except Exception:
                logger.exception(
                    "Не удалось остановить FunPay-плагины пользователя %s",
                    telegram_id,
                )
                self.plugins.runtimes.pop(telegram_id, None)
        try:
            await asyncio.wait_for(
                self.plugins.load_runtime(telegram_id, runtime),
                timeout=PLUGIN_LOAD_TIMEOUT,
            )
        except TimeoutError:
            logger.warning(
                "Запуск FunPay-плагинов пользователя %s превысил тайм-аут; "
                "основной runtime продолжит работу без них",
                telegram_id,
            )
            self.plugins.runtimes.pop(telegram_id, None)
        except Exception:
            logger.exception(
                "Не удалось запустить FunPay-плагины пользователя %s; "
                "основной runtime продолжит работу без них",
                telegram_id,
            )
            self.plugins.runtimes.pop(telegram_id, None)

    def start_account_in_background(
        self,
        telegram_id: int,
        marketplace: str,
        row: Any,
        *,
        notify: bool = False,
    ) -> asyncio.Task[Any]:
        """Запускает сохранённый аккаунт без блокировки Telegram polling и /start."""
        account_key = int(row["id"])
        key = (marketplace, account_key)
        current = self.connection_tasks.get(key)
        if current and not current.done():
            return current

        async def connect() -> None:
            settings = None
            try:
                settings = await self.db.get_user(telegram_id)
                if marketplace == "funpay":
                    runtime = await self.start(
                        telegram_id,
                        row=row,
                        make_active=bool(
                            settings
                            and int(settings["active_funpay_account_id"] or 0)
                            == account_key
                        ),
                    )
                    enabled = bool(settings and settings["notify_system"])
                    success_text = "🟢 FunPay Runner восстановлен после запуска бота."
                else:
                    runtime = await self.start_playerok(
                        telegram_id,
                        row=row,
                        make_active=bool(
                            settings
                            and int(settings["active_playerok_account_id"] or 0)
                            == account_key
                        ),
                    )
                    enabled = bool(settings and settings["playerok_notify_system"])
                    success_text = "🟢 Слежение за аккаунтом восстановлено после запуска бота."
                if notify and enabled:
                    await self.safe_notify(
                        telegram_id,
                        success_text,
                        marketplace=marketplace,
                        account_runtime=runtime,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception(
                    "Не удалось запустить %s-аккаунт пользователя %s",
                    marketplace,
                    telegram_id,
                )
                enabled = bool(
                    settings
                    and settings[
                        "notify_system"
                        if marketplace == "funpay"
                        else "playerok_notify_system"
                    ]
                )
                if notify and enabled:
                    if marketplace == "funpay":
                        error_text = funpay_connection_error_message(exc)
                    else:
                        error_text = "Playerok не принял cookie или прокси."
                    try:
                        await self.safe_notify(
                            telegram_id,
                            f"⚠️ {error_text} Обновите данные аккаунта.",
                            marketplace=marketplace,
                            account_name=row["label"],
                            account_external_id=row["external_id"],
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception(
                            "Не удалось сообщить об ошибке подключения %s пользователю %s",
                            marketplace,
                            telegram_id,
                        )

        task = asyncio.create_task(
            connect(), name=f"connect-{marketplace}-{account_key}"
        )
        self.connection_tasks[key] = task

        def discard(done: asyncio.Task[Any]) -> None:
            try:
                error = done.exception()
            except asyncio.CancelledError:
                error = None
            if error is not None:
                logger.error(
                    "Необработанная ошибка фонового подключения %s аккаунта %s",
                    marketplace,
                    account_key,
                    exc_info=(type(error), error, error.__traceback__),
                )
            if self.connection_tasks.get(key) is done:
                self.connection_tasks.pop(key, None)

        task.add_done_callback(discard)
        return task

    async def start_saved(self) -> None:
        self.loop = asyncio.get_running_loop()

        async def load_rows(marketplace: str) -> list[Any]:
            try:
                if marketplace == "funpay":
                    return list(await self.db.active_users())
                return list(await self.db.active_playerok_users())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Не удалось получить сохранённые %s-аккаунты; бот продолжит запуск",
                    marketplace,
                )
                return []

        funpay_rows, playerok_rows = await asyncio.gather(
            load_rows("funpay"), load_rows("playerok")
        )
        for marketplace, rows in (
            ("funpay", funpay_rows),
            ("playerok", playerok_rows),
        ):
            for row in rows:
                try:
                    self.start_account_in_background(
                        int(row["telegram_id"]), marketplace, row, notify=True
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "Не удалось запланировать восстановление %s-аккаунта; "
                        "остальные аккаунты продолжат запуск",
                        marketplace,
                    )

    async def start_playerok(
        self,
        telegram_id: int,
        row: asyncpg.Record | None = None,
        account: Any | None = None,
        *,
        make_active: bool = True,
    ) -> PlayerokRuntime:
        row = row or await self.db.get_active_marketplace_account(telegram_id, "playerok")
        if not row or not row["proxy_enc"] or not row["credential_enc"]:
            raise RuntimeError("Playerok не настроен")
        account_key = int(row["id"])
        if account_key in self.playerok_account_runtimes:
            await self.stop_playerok_account(account_key)
        if account is None:
            proxy = self.secrets.decrypt(row["proxy_enc"])
            cookie = self.secrets.decrypt(row["credential_enc"])
            account = create_playerok_account(cookie, proxy)
            await asyncio.wait_for(asyncio.to_thread(account.get), timeout=50)
        runtime = PlayerokRuntime(
            telegram_id=telegram_id,
            account=account,
            account_key=account_key,
            account_label=str(row["label"]),
        )
        self.playerok_account_runtimes[account_key] = runtime
        if make_active or telegram_id not in self.playerok_runtimes:
            if telegram_id in self.playerok_plugins.runtimes:
                await self.playerok_plugins.stop_runtime(telegram_id)
            self.playerok_runtimes[telegram_id] = runtime
            await self.playerok_plugins.load_runtime(telegram_id, runtime)
        runtime.task = asyncio.create_task(self._playerok_poll_loop(runtime))
        logger.info(
            "Playerok runtime запущен: telegram=%s account=%s playerok=%s",
            telegram_id,
            account_key,
            account.id,
        )
        return runtime

    async def publish_playerok_drafts(
        self,
        telegram_id: int,
        runtime_override: PlayerokRuntime | None = None,
    ) -> tuple[int, int, list[str]]:
        runtime = runtime_override or self.playerok_runtimes.get(telegram_id)
        if not runtime or PlayerokItemStatuses is None:
            raise RuntimeError("Playerok не подключён")
        async with runtime.publish_lock:
            page = await asyncio.to_thread(
                runtime.account.get_my_items,
                statuses=[PlayerokItemStatuses.DRAFT],
                count=24,
            )
            drafts = list(getattr(page, "items", []) or [])
            published = 0
            errors: list[str] = []
            for item in drafts:
                try:
                    statuses = await asyncio.to_thread(
                        runtime.account.get_item_priority_statuses,
                        item.id,
                        item.price,
                    )
                    free_status = next(
                        (status for status in statuses if int(status.price or 0) == 0),
                        None,
                    )
                    if not free_status:
                        raise RuntimeError("нет бесплатного статуса публикации")
                    await asyncio.to_thread(
                        runtime.account.publish_item,
                        item.id,
                        free_status.id,
                    )
                    published += 1
                except Exception as exc:
                    logger.exception("Playerok: не опубликован предмет %s", item.id)
                    errors.append(f"{clipped(getattr(item, 'name', item.id), 80)}: {clipped(exc, 120)}")
            return published, len(drafts), errors

    async def _process_playerok_message(
        self, runtime: PlayerokRuntime, row: asyncpg.Record, chat: Any, message: Any
    ) -> None:
        sender = getattr(message, "user", None)
        if str(getattr(sender, "id", "")) == str(runtime.account.id):
            return
        text = (getattr(message, "text", "") or "").strip()
        if not text:
            return
        command = text.casefold()
        command_rule = await self.db.find_playerok_command_reply(
            runtime.telegram_id, command
        )
        if command_rule:
            response = render_playerok_template(
                command_rule["response"], runtime.account, chat=chat, message=message
            )
            try:
                await asyncio.to_thread(runtime.account.send_message, str(chat.id), response)
            except Exception:
                logger.exception("Playerok: не отправлен ответ на команду %s", command)
            else:
                if command_rule["notify"]:
                    await self.safe_notify(
                        runtime.telegram_id,
                        "⌨️ <b>Сработала команда</b>\n\n"
                        f"Команда: <code>{html.escape(command)}</code>\n"
                        f"Покупатель: <b>{html.escape(clipped(getattr(sender, 'username', '—'), 120))}</b>\n"
                        f"Чат: <code>{html.escape(str(chat.id))}</code>",
                        marketplace="playerok",
                        account_runtime=runtime,
                    )
            return
        hour = datetime.now().astimezone().hour
        if not (
            row["playerok_autoreply_enabled"]
            and within_work_hours(
                row["playerok_autoreply_work_start"],
                row["playerok_autoreply_work_end"],
                hour,
            )
            and await self.db.claim_playerok_autoreply(
                runtime.telegram_id,
                str(chat.id),
                row["playerok_autoreply_cooldown_minutes"],
            )
        ):
            return
        delay = int(row["playerok_autoreply_delay_seconds"])
        if delay:
            await asyncio.sleep(delay)
        if (
            self.playerok_account_runtimes.get(runtime.account_key) is not runtime
            or runtime.stop_event.is_set()
        ):
            return
        response = render_playerok_template(
            row["playerok_autoreply_text"], runtime.account, chat=chat, message=message
        )
        try:
            await asyncio.to_thread(runtime.account.send_message, str(chat.id), response)
        except Exception:
            logger.exception("Playerok: автоответ не отправлен в чат %s", chat.id)

    async def _process_playerok_delivery(
        self, runtime: PlayerokRuntime, row: asyncpg.Record, deal: Any
    ) -> None:
        if not row["playerok_auto_delivery_enabled"]:
            return
        status = getattr(getattr(deal, "status", None), "name", "")
        if status not in {"PENDING", "PAID"}:
            return
        item = getattr(deal, "item", None)
        chat = getattr(deal, "chat", None)
        item_id = str(getattr(item, "id", "") or "")
        chat_id = str(getattr(chat, "id", chat) or "")
        if not item_id or not chat_id:
            logger.warning("Playerok: у сделки %s нет товара или чата", getattr(deal, "id", "—"))
            return
        claim = await self.db.claim_playerok_delivery(
            runtime.telegram_id, str(deal.id), item_id
        )
        if not claim:
            return
        rule, products, remaining, error = claim
        if error:
            if row["playerok_notify_delivery"]:
                await self.safe_notify(
                    runtime.telegram_id,
                    "❌ <b>Ошибка автовыдачи</b>\n\n"
                    f"Сделка: <code>{html.escape(str(deal.id))}</code>\n"
                    f"Объявление: <b>{html.escape(clipped(rule['item_title'], 700))}</b>\n"
                    f"Причина: <code>{html.escape(error)}</code>",
                    marketplace="playerok",
                    account_runtime=runtime,
                )
            return
        delivery_text = render_playerok_template(
            rule["response"], runtime.account, chat=chat, deal=deal
        ).replace("$product", "\n".join(products))
        try:
            await asyncio.to_thread(runtime.account.send_message, chat_id, delivery_text)
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI exposes heterogeneous transport errors.
            await self.db.restore_playerok_delivery_products(
                runtime.telegram_id, rule["id"], products
            )
            await self.db.finish_playerok_delivery(
                runtime.telegram_id, str(deal.id), "failed", clipped(exc, 600)
            )
            if row["playerok_notify_delivery"]:
                await self.safe_notify(
                    runtime.telegram_id,
                    "❌ <b>Автовыдача не отправлена</b>\n\n"
                    f"Сделка: <code>{html.escape(str(deal.id))}</code>\n"
                    f"Причина: <code>{html.escape(clipped(exc, 600))}</code>",
                    marketplace="playerok",
                    account_runtime=runtime,
                )
            return

        completion = "не запрашивалось"
        if row["playerok_auto_confirm_enabled"]:
            if PlayerokItemDealStatuses is None:
                completion = "не выполнено: библиотека не загрузила статусы"
            else:
                try:
                    await asyncio.to_thread(
                        runtime.account.update_deal,
                        str(deal.id),
                        PlayerokItemDealStatuses.SENT,
                    )
                    completion = "заказ отмечен выполненным"
                except Exception as exc:
                    completion = f"не удалось отметить выполненным: {clipped(exc, 240)}"
                    logger.exception("Playerok: не обновлён статус сделки %s", deal.id)
        await self.db.finish_playerok_delivery(
            runtime.telegram_id, str(deal.id), "sent", delivery_text
        )
        if row["playerok_notify_delivery"]:
            await self.safe_notify(
                runtime.telegram_id,
                "✅ <b>Автовыдача выполнена</b>\n\n"
                f"Сделка: <code>{html.escape(str(deal.id))}</code>\n"
                f"Объявление: <b>{html.escape(clipped(rule['item_title'], 700))}</b>\n"
                f"Остаток: <b>{remaining}</b>\n"
                f"Статус: <b>{html.escape(completion)}</b>\n\n"
                f"<pre>{html.escape(clipped(delivery_text, 1200))}</pre>",
                marketplace="playerok",
                account_runtime=runtime,
            )

    async def _playerok_snapshot(self, runtime: PlayerokRuntime) -> tuple[Any, Any, Any]:
        deals_call = {
            "count": 24,
            "direction": PlayerokItemDealDirections.OUT,
        }
        return await asyncio.gather(
            asyncio.to_thread(runtime.account.get_chats, count=24),
            asyncio.to_thread(runtime.account.get_deals, **deals_call),
            asyncio.to_thread(runtime.account.get_my_reviews, count=24),
        )

    async def _handle_playerok_snapshot(
        self, runtime: PlayerokRuntime, row: asyncpg.Record, snapshot: tuple[Any, Any, Any]
    ) -> None:
        chats_page, deals_page, reviews_page = snapshot
        chats = list(getattr(chats_page, "chats", []) or [])
        deals = list(getattr(deals_page, "deals", []) or [])
        reviews = list(getattr(reviews_page, "reviews", []) or [])
        message_ids = {
            str(chat.id): str(chat.last_message.id)
            for chat in chats
            if getattr(chat, "last_message", None)
        }
        deal_statuses = {
            str(deal.id): getattr(getattr(deal, "status", None), "name", "UNKNOWN")
            for deal in deals
        }
        review_ids = {str(review.id) for review in reviews}
        if not runtime.initialized:
            runtime.message_ids = message_ids
            runtime.deal_statuses = deal_statuses
            runtime.review_ids = review_ids
            runtime.initialized = True
            return

        for chat in chats:
            message = getattr(chat, "last_message", None)
            if message and runtime.message_ids.get(str(chat.id)) != str(message.id):
                await self._process_playerok_message(runtime, row, chat, message)
                if self.get_playerok(runtime.telegram_id) is runtime:
                    await self.playerok_plugins.dispatch(
                        runtime.telegram_id, "BIND_TO_NEW_MESSAGE", chat, message
                    )

        if row["playerok_notify_messages"]:
            for chat in chats:
                message = getattr(chat, "last_message", None)
                if not message or runtime.message_ids.get(str(chat.id)) == str(message.id):
                    continue
                sender = getattr(message, "user", None)
                if str(getattr(sender, "id", "")) == str(runtime.account.id):
                    continue
                await self.safe_notify(
                    runtime.telegram_id,
                    "💬 <b>Новое сообщение</b>\n\n"
                    f"👤 От: <b>{html.escape(clipped(getattr(sender, 'username', '—'), 120))}</b>\n"
                    f"🆔 Чат: <code>{html.escape(str(chat.id))}</code>\n\n"
                    f"<pre>{html.escape(clipped(getattr(message, 'text', None) or '[изображение]', 1400))}</pre>",
                    marketplace="playerok",
                    account_runtime=runtime,
                    reply_markup=(
                        keyboard([[("↩️ Ответить", f"po_reply:{chat.id}"), ("💬 Чат", f"po_chat_full:{chat.id}:0")]])
                        if self.get_playerok(runtime.telegram_id) is runtime
                        else keyboard([[("🔄 Переключиться на аккаунт", f"account_select:playerok:{runtime.account_key}")]])
                    ),
                )

        for deal in deals:
            if runtime.deal_statuses.get(str(deal.id)) is None:
                await self._process_playerok_delivery(runtime, row, deal)
            if (
                runtime.deal_statuses.get(str(deal.id)) != deal_statuses[str(deal.id)]
                and self.get_playerok(runtime.telegram_id) is runtime
            ):
                await self.playerok_plugins.dispatch(
                    runtime.telegram_id,
                    "BIND_TO_DEAL_CHANGED",
                    deal,
                    runtime.deal_statuses.get(str(deal.id)),
                )

        if row["playerok_notify_deals"]:
            for deal in deals:
                deal_id = str(deal.id)
                status = deal_statuses[deal_id]
                previous = runtime.deal_statuses.get(deal_id)
                if previous == status:
                    continue
                item = getattr(deal, "item", None)
                buyer = getattr(deal, "user", None)
                title = "Новая сделка" if previous is None else "Статус сделки изменён"
                await self.safe_notify(
                    runtime.telegram_id,
                    f"📦 <b>{title}</b>\n\n"
                    f"🆔 Сделка: <code>{html.escape(deal_id)}</code>\n"
                    f"📌 Статус: <b>{html.escape(status)}</b>\n"
                    f"👤 Покупатель: <b>{html.escape(clipped(getattr(buyer, 'username', '—'), 120))}</b>\n"
                    f"🏷 Объявление: <b>{html.escape(clipped(getattr(item, 'name', '—'), 700))}</b>\n"
                    f"💰 Цена: <b>{format_money(getattr(item, 'price', 0))} ₽</b>",
                    marketplace="playerok",
                    account_runtime=runtime,
                    reply_markup=(
                        keyboard([[("📦 Сделка", f"po_deal:{deal_id}")]])
                        if self.get_playerok(runtime.telegram_id) is runtime
                        else keyboard([[("🔄 Переключиться на аккаунт", f"account_select:playerok:{runtime.account_key}")]])
                    ),
                )

        if row["playerok_notify_reviews"]:
            for review in reviews:
                if str(review.id) in runtime.review_ids:
                    continue
                creator = getattr(review, "creator", None)
                deal = getattr(review, "deal", None)
                item = getattr(deal, "item", None)
                rating = int(getattr(review, "rating", 0) or 0)
                await self.safe_notify(
                    runtime.telegram_id,
                    "⭐ <b>Новый отзыв</b>\n\n"
                    f"👤 Автор: <b>{html.escape(clipped(getattr(creator, 'username', '—'), 120))}</b>\n"
                    f"🌟 Оценка: <b>{'⭐' * rating} ({rating}/5)</b>\n"
                    f"🏷 Объявление: <b>{html.escape(clipped(getattr(item, 'name', '—'), 500))}</b>\n\n"
                    f"<pre>{html.escape(clipped(getattr(review, 'text', None) or 'Без комментария', 1200))}</pre>",
                    marketplace="playerok",
                    account_runtime=runtime,
                    reply_markup=(
                        keyboard([[("📦 Сделка", f"po_deal:{getattr(deal, 'id', '')}")]])
                        if deal and self.get_playerok(runtime.telegram_id) is runtime
                        else keyboard([[("🔄 Переключиться на аккаунт", f"account_select:playerok:{runtime.account_key}")]])
                    ),
                )

        for review in reviews:
            if (
                str(review.id) not in runtime.review_ids
                and self.get_playerok(runtime.telegram_id) is runtime
            ):
                await self.playerok_plugins.dispatch(
                    runtime.telegram_id, "BIND_TO_NEW_REVIEW", review
                )

        runtime.message_ids = message_ids
        runtime.deal_statuses = deal_statuses
        runtime.review_ids = review_ids

    async def _playerok_poll_loop(self, runtime: PlayerokRuntime) -> None:
        while not runtime.stop_event.is_set():
            try:
                row = await self.db.get_user(runtime.telegram_id)
                if not row or not row["playerok_active"]:
                    return
                snapshot = await self._playerok_snapshot(runtime)
                await self._handle_playerok_snapshot(runtime, row, snapshot)
                if self.get_playerok(runtime.telegram_id) is runtime:
                    await self.playerok_plugins.dispatch(
                        runtime.telegram_id, "BIND_TO_TICK"
                    )
                now = asyncio.get_running_loop().time()
                if row["playerok_auto_publish_enabled"] and now >= runtime.next_auto_publish_at:
                    published, total, errors = await self.publish_playerok_drafts(
                        runtime.telegram_id, runtime_override=runtime
                    )
                    runtime.next_auto_publish_at = now + PLAYEROK_AUTO_PUBLISH_SECONDS
                    if published or errors:
                        await self.safe_notify(
                            runtime.telegram_id,
                            f"📢 Автопубликация черновиков: <b>{published}/{total}</b> опубликовано"
                            + (f"\nОшибок: <b>{len(errors)}</b>" if errors else ""),
                            marketplace="playerok",
                            account_runtime=runtime,
                        )
                runtime.poll_failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                runtime.poll_failures += 1
                logger.exception("Ошибка Playerok polling для %s", runtime.telegram_id)
                if runtime.poll_failures in {1, 15}:
                    try:
                        row = await self.db.get_user(runtime.telegram_id)
                        if row and row["playerok_notify_system"]:
                            await self.safe_notify(
                                runtime.telegram_id,
                                f"⚠️ Ошибка проверки Playerok: {html.escape(clipped(exc, 400))}",
                                marketplace="playerok",
                                account_runtime=runtime,
                            )
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception(
                            "Не удалось обработать ошибку Playerok polling для %s; "
                            "цикл продолжит работу",
                            runtime.telegram_id,
                        )
            try:
                await asyncio.wait_for(
                    runtime.stop_event.wait(), timeout=PLAYEROK_POLL_SECONDS
                )
            except TimeoutError:
                pass

    async def start(
        self,
        telegram_id: int,
        row: asyncpg.Record | None = None,
        account: Account | None = None,
        *,
        make_active: bool = True,
    ) -> AccountRuntime:
        self.loop = asyncio.get_running_loop()
        row = row or await self.db.get_active_marketplace_account(telegram_id, "funpay")
        if not row or not row["proxy_enc"] or not row["credential_enc"]:
            raise RuntimeError("Аккаунт не настроен")
        account_key = int(row["id"])
        if account_key in self.funpay_account_runtimes:
            await self.stop_funpay_account(account_key)
        if account is None:
            proxy = self.secrets.decrypt(row["proxy_enc"])
            golden_key = self.secrets.decrypt(row["credential_enc"])
            account = Account(
                golden_key,
                user_agent=USER_AGENT,
                requests_timeout=20,
                proxy=proxy_dict(proxy),
                locale="ru",
            )
            await asyncio.wait_for(asyncio.to_thread(account.get), timeout=45)
        settings = await self.db.get_user(telegram_id)
        runner = Runner(account)
        runtime = AccountRuntime(
            telegram_id,
            account,
            runner,
            account_key=account_key,
            account_label=str(row["label"]),
            keep_online_enabled=bool(settings and settings["keep_online_enabled"]),
            auto_raise_enabled=bool(settings and settings["auto_raise_enabled"]),
        )
        self.funpay_account_runtimes[account_key] = runtime
        if make_active or telegram_id not in self.runtimes:
            self.runtimes[telegram_id] = runtime
            await self._reload_funpay_plugins(telegram_id, runtime)
        runtime.tasks = [
            asyncio.create_task(asyncio.to_thread(runner.loop, runtime.stop_event)),
            asyncio.create_task(asyncio.to_thread(self._listen, runtime)),
            asyncio.create_task(self._auto_raise_loop(runtime)),
            asyncio.create_task(self._chat_notification_loop(runtime)),
        ]
        logger.info(
            "FunPay runtime запущен: telegram=%s account=%s funpay=%s",
            telegram_id,
            account_key,
            account.id,
        )
        return runtime

    def _listen(self, runtime: AccountRuntime) -> None:
        assert self.loop is not None
        try:
            for event in runtime.runner.listen(
                requests_delay=4.0,
                ignore_exceptions=True,
                stop_event=runtime.stop_event,
                refresh_interval=lambda: 2700 if runtime.keep_online_enabled else float("inf"),
            ):
                if runtime.stop_event.is_set():
                    break
                future = asyncio.run_coroutine_threadsafe(
                    self.handle_event(runtime, event), self.loop
                )
                try:
                    future.result(timeout=30)
                except Exception:
                    logger.exception("Ошибка обработки события FunPay")
        except Exception:
            logger.exception("Runner пользователя %s остановился", runtime.telegram_id)

    async def _auto_raise_loop(self, runtime: AccountRuntime) -> None:
        while not runtime.stop_event.is_set():
            try:
                row = await self.db.get_user(runtime.telegram_id)
                enabled = bool(row and row["auto_raise_enabled"])
                if enabled and asyncio.get_running_loop().time() >= runtime.next_raise_at:
                    await self.raise_lots_now(
                        runtime.telegram_id,
                        notify=True,
                        force=False,
                        runtime_override=runtime,
                    )
            except Exception:
                logger.exception("Ошибка цикла автоподнятия для %s", runtime.telegram_id)
            await asyncio.sleep(5)

    async def raise_lots_now(
        self,
        telegram_id: int,
        notify: bool = False,
        force: bool = True,
        runtime_override: AccountRuntime | None = None,
        plugin_hooks: bool = True,
        before_action=None,
    ) -> str:
        runtime = runtime_override or self.get(telegram_id)
        if not runtime:
            raise RuntimeError("FunPay Runner не запущен")
        async with runtime.raise_lock:
            profile = await asyncio.to_thread(runtime.account.get_user, runtime.account.id)
            categories: dict[int, Any] = {}
            for subcategory in profile.get_sorted_lots(2):
                if subcategory.type is types.SubCategoryTypes.COMMON:
                    categories[subcategory.category.id] = subcategory.category
            if not categories:
                raise RuntimeError("В профиле нет обычных лотов для поднятия")

            results: list[str] = []
            waits: list[int] = []
            now = asyncio.get_running_loop().time()
            plugin_runtime = (
                self.plugins.runtimes.get(telegram_id)
                if plugin_hooks and self.get(telegram_id) is runtime
                else None
            )
            for category_id, category in categories.items():
                category_name = category.name
                scheduled = runtime.raise_schedule.get(category_id, 0)
                if not force and scheduled > now:
                    waits.append(max(int(scheduled - now), 1))
                    continue
                if before_action is not None:
                    await before_action()
                try:
                    if plugin_runtime:
                        await self.plugins.dispatch(
                            telegram_id,
                            "BIND_TO_PRE_LOTS_RAISE",
                            plugin_runtime.adapter,
                            category,
                        )
                    options = {} if before_action is None else {"allow_replay":False}
                    wait = await asyncio.to_thread(runtime.account.raise_lots, category_id, **options)
                    wait = max(int(wait or 3600), 60)
                    waits.append(wait)
                    runtime.raise_schedule[category_id] = now + wait
                    results.append(f"✅ {category_name}")
                    if plugin_runtime:
                        await self.plugins.dispatch(
                            telegram_id,
                            "BIND_TO_POST_LOTS_RAISE",
                            plugin_runtime.adapter,
                            category,
                            f"Подождите {wait} сек.",
                        )
                except fp_exceptions.RaiseError as exc:
                    wait = int(exc.wait_time or 3600)
                    wait = max(wait, 60)
                    waits.append(wait)
                    runtime.raise_schedule[category_id] = now + wait
                    reason = clipped(exc.error_message or "ещё рано",160) if before_action is None else "отложено FunPay"
                    results.append(f"⏳ {category_name}: {reason}")
                except Exception as exc:
                    if before_action is None:
                        logger.exception("Не удалось поднять категорию %s", category_id)
                    else:
                        # The agent's write journal must not mark a partially
                        # applied / uncertain external change as successful.
                        raise RuntimeError("Результат поднятия лотов не подтверждён") from None
                    waits.append(300)
                    runtime.raise_schedule[category_id] = now + 300
                    reason = clipped(exc,160) if before_action is None else "результат не подтверждён"
                    results.append(f"❌ {category_name}: {reason}")
                await asyncio.sleep(1)

            wait_seconds = min(waits, default=3600)
            runtime.next_raise_at = asyncio.get_running_loop().time() + wait_seconds
            runtime.last_raise_at = datetime.now(timezone.utc).astimezone()
            runtime.last_raise_summary = "\n".join(results) if results else "Категории ожидают своего таймера FunPay"
            text = "🆙 <b>Поднятие лотов</b>\n" + html.escape(runtime.last_raise_summary)
            row = await self.db.get_user(telegram_id)
            if notify and row and row["notify_lots_raise"]:
                await self.safe_notify(
                    telegram_id, text, account_runtime=runtime
                )
            return text

    async def stop(self, telegram_id: int) -> None:
        runtime = self.runtimes.get(telegram_id)
        if not runtime:
            return
        await self.stop_funpay_account(runtime.account_key)

    async def stop_funpay_account(self, account_key: int) -> None:
        runtime = self.funpay_account_runtimes.pop(account_key, None)
        if not runtime:
            return
        if self.runtimes.get(runtime.telegram_id) is runtime:
            self.runtimes.pop(runtime.telegram_id, None)
            await self.plugins.stop_runtime(runtime.telegram_id)
        runtime.stop_event.set()
        runtime.chat_notification_wake.set()
        for task in runtime.background_tasks:
            task.cancel()
        try:
            await asyncio.wait_for(
                asyncio.gather(
                    *runtime.tasks,
                    *runtime.background_tasks,
                    return_exceptions=True,
                ),
                timeout=12,
            )
        except TimeoutError:
            logger.warning(
                "Не все задачи runtime %s завершились вовремя",
                runtime.telegram_id,
            )

    async def stop_playerok(self, telegram_id: int) -> None:
        runtime = self.playerok_runtimes.get(telegram_id)
        if not runtime:
            return
        await self.stop_playerok_account(runtime.account_key)

    async def stop_playerok_account(self, account_key: int) -> None:
        runtime = self.playerok_account_runtimes.pop(account_key, None)
        if not runtime:
            return
        if self.playerok_runtimes.get(runtime.telegram_id) is runtime:
            self.playerok_runtimes.pop(runtime.telegram_id, None)
            await self.playerok_plugins.stop_runtime(runtime.telegram_id)
        runtime.stop_event.set()
        if runtime.task:
            runtime.task.cancel()
            await asyncio.gather(runtime.task, return_exceptions=True)

    async def close(self) -> None:
        connection_tasks = list(self.connection_tasks.values())
        for task in connection_tasks:
            task.cancel()
        if connection_tasks:
            await asyncio.gather(*connection_tasks, return_exceptions=True)
        self.connection_tasks.clear()
        for account_key in list(self.funpay_account_runtimes):
            await self.stop_funpay_account(account_key)
        for account_key in list(self.playerok_account_runtimes):
            await self.stop_playerok_account(account_key)
        await self.telethon.close()

    async def activate_account(
        self, telegram_id: int, marketplace: str, account_id: int
    ) -> AccountRuntime | PlayerokRuntime:
        account_row = await self.db.set_active_account(
            telegram_id, marketplace, account_id
        )
        if marketplace == "funpay":
            runtime = self.funpay_account_runtimes.get(account_id)
            if not runtime:
                runtime = await self.start(
                    telegram_id, row=account_row, make_active=False
                )
            self.runtimes[telegram_id] = runtime
            await self._reload_funpay_plugins(telegram_id, runtime)
            return runtime
        runtime = self.playerok_account_runtimes.get(account_id)
        if not runtime:
            runtime = await self.start_playerok(
                telegram_id, row=account_row, make_active=False
            )
        if telegram_id in self.playerok_plugins.runtimes:
            await self.playerok_plugins.stop_runtime(telegram_id)
        self.playerok_runtimes[telegram_id] = runtime
        await self.playerok_plugins.load_runtime(telegram_id, runtime)
        return runtime

    def get(self, telegram_id: int) -> AccountRuntime | None:
        return self.runtimes.get(telegram_id)

    def get_playerok(self, telegram_id: int) -> PlayerokRuntime | None:
        return self.playerok_runtimes.get(telegram_id)

    def _notification_body(
        self,
        telegram_id: int,
        text: str,
        *,
        marketplace: str = "funpay",
        account_runtime: AccountRuntime | PlayerokRuntime | None = None,
        account_name: str | None = None,
        account_external_id: str | int | None = None,
    ) -> str:
        label = "🟣 <b>FunPay</b>" if marketplace == "funpay" else "🔵 <b>Playerok</b>"
        if account_runtime is None:
            account_runtime = (
                self.get(telegram_id)
                if marketplace == "funpay"
                else self.get_playerok(telegram_id)
            )
        if account_runtime is not None:
            account_name = account_runtime.account_label or getattr(
                account_runtime.account, "username", None
            )
            account_external_id = getattr(account_runtime.account, "id", None)
        account_line = ""
        if account_name or account_external_id:
            account_line = (
                "\n👤 Аккаунт: "
                f"<b>{html.escape(str(account_name or '—'))}</b>"
                f" · <code>{html.escape(str(account_external_id or '—'))}</code>"
            )
        return f"{label}{account_line}\n{text}"

    async def safe_notify(
        self,
        telegram_id: int,
        text: str,
        *,
        marketplace: str = "funpay",
        account_runtime: AccountRuntime | PlayerokRuntime | None = None,
        account_name: str | None = None,
        account_external_id: str | int | None = None,
        **kwargs: Any,
    ) -> None:
        body = self._notification_body(
            telegram_id, text, marketplace=marketplace, account_runtime=account_runtime,
            account_name=account_name, account_external_id=account_external_id,
        )
        try:
            await self.bot.send_message(telegram_id, body, **kwargs)
        except Exception:
            logger.exception("Не удалось отправить Telegram-уведомление пользователю %s", telegram_id)
        try:
            targets = await self.db.list_notification_targets(telegram_id)
        except Exception:
            logger.exception("Не удалось получить дополнительные чаты уведомлений")
            return
        for target in targets:
            if not target["enabled"] or int(target["chat_id"]) == telegram_id:
                continue
            try:
                # Кнопки уведомления предназначены владельцу аккаунта. В группе
                # они позволяли бы участнику вызвать callback от своего Telegram ID.
                target_kwargs = {
                    key: value for key, value in kwargs.items() if key != "reply_markup"
                }
                await self.bot.send_message(
                    int(target["chat_id"]), body, **target_kwargs
                )
            except Exception:
                logger.warning(
                    "Не отправлено уведомление в дополнительный чат %s",
                    target["chat_id"],
                    exc_info=True,
                )

    async def _send_autoreply(
        self, runtime: AccountRuntime, message: Any, row: asyncpg.Record
    ) -> None:
        delay = int(row["autoreply_delay_seconds"])
        if delay:
            await asyncio.sleep(delay)
        if (
            self.funpay_account_runtimes.get(runtime.account_key) is not runtime
            or runtime.stop_event.is_set()
        ):
            return
        try:
            await asyncio.to_thread(
                runtime.account.send_message,
                message.chat_id,
                render_template(
                    row["autoreply_text"],
                    message=message,
                    account=runtime.account,
                ),
                message.chat_name,
            )
        except Exception:
            logger.exception("Автоответ не отправлен в чат %s", message.chat_id)
            if row["notify_system"]:
                await self.safe_notify(
                    runtime.telegram_id,
                    f"⚠️ Не удалось отправить автоответ в чат <code>{message.chat_id}</code>.",
                    account_runtime=runtime,
                )

    async def _process_review(
        self, runtime: AccountRuntime, message: Any, row: asyncpg.Record
    ) -> None:
        order_id = extract_order_id(message)
        order = None
        if order_id:
            try:
                order = await asyncio.to_thread(runtime.account.get_order, order_id)
            except Exception:
                logger.exception("Не удалось получить заказ для отзыва %s", order_id)
        review = getattr(order, "review", None)
        title = (
            getattr(order, "title", None)
            or getattr(order, "description", None)
            or "не удалось определить"
        )
        stars = int(getattr(review, "stars", 0) or 0)
        comment = getattr(review, "text", None) or "без комментария"
        reply_text = None
        if (
            order
            and review
            and stars in range(1, 6)
            and order.seller_id == runtime.account.id
            and row["review_reply_enabled"]
        ):
            template = row[f"review_reply_{stars}"]
            reply_text = normalize_review_reply(
                render_template(
                    template,
                    order=order,
                    review=review,
                    account=runtime.account,
                )
            )
            if reply_text:
                try:
                    await asyncio.to_thread(
                        runtime.account.send_review, order.id, reply_text
                    )
                except Exception:
                    logger.exception("Не удалось ответить на отзыв заказа %s", order.id)
                    reply_text = None

        if row["notify_reviews"]:
            rating = f"{'⭐' * stars} ({stars}/5)" if stars else "удалён или не определён"
            review_event_title = {
                types.MessageTypes.NEW_FEEDBACK: "Новый отзыв",
                types.MessageTypes.FEEDBACK_CHANGED: "Отзыв изменён",
                types.MessageTypes.FEEDBACK_DELETED: "Отзыв удалён",
            }.get(message.type, "Событие отзыва")
            text = (
                f"⭐ <b>{review_event_title}</b>\n\n"
                f"📦 Заказ: <code>#{html.escape(order_id or '—')}</code>\n"
                f"🏷 Лот: <b>{html.escape(clipped(title, 900))}</b>\n"
                f"🌟 Оценка: <b>{rating}</b>\n\n"
                "💬 <b>Комментарий покупателя</b>\n"
                f"<pre>{html.escape(clipped(comment, 1500))}</pre>"
            )
            if reply_text:
                text += (
                    "\n🤖 <b>Автоответ отправлен</b>\n"
                    f"<pre>{html.escape(reply_text)}</pre>"
                )
            elif row["review_reply_enabled"]:
                text += "\n⚠️ Автоответ не отправлен: отзыв удалён, уже отвечен или данные заказа недоступны."
            active = self.get(runtime.telegram_id) is runtime
            buttons = []
            if order_id and active:
                buttons.append(
                    [("📦 Заказ", f"order_view:{order_id}"), ("✍️ Ответить", f"review_manual:{order_id}")]
                )
            if str(message.chat_id).isdigit() and active:
                if ref := chat_targets.target(runtime, message.chat_id):
                    buttons.append([("💬 Открыть чат", f"chat_full:{ref}:0")])
            if not active:
                buttons.append([(
                    "🔄 Переключиться на аккаунт",
                    f"account_select:funpay:{runtime.account_key}",
                )])
            await self.safe_notify(
                runtime.telegram_id,
                text,
                account_runtime=runtime,
                reply_markup=keyboard(buttons) if buttons else None,
            )

    async def _process_command_reply(
        self, runtime: AccountRuntime, message: Any
    ) -> bool:
        command = (message.text or "").casefold().strip()
        if not command:
            return False
        rule = await self.db.find_command_reply(runtime.telegram_id, command)
        if not rule:
            return False
        response = render_template(
            rule["response"],
            message=message,
            account=runtime.account,
        )
        try:
            await asyncio.to_thread(
                runtime.account.send_message,
                message.chat_id,
                response,
                message.chat_name,
            )
        except Exception:
            logger.exception("Не отправлен ответ на команду %s", command)
            return False
        if rule["notify"]:
            await self.safe_notify(
                runtime.telegram_id,
                "⌨️ <b>Сработала команда</b>\n\n"
                f"Команда: <code>{html.escape(command)}</code>\n"
                f"Покупатель: <b>{html.escape(message.author or message.chat_name or '—')}</b>\n"
                f"Чат: <code>{html.escape(str(message.chat_id))}</code>",
                account_runtime=runtime,
            )
        return True

    async def _set_delivery_lot_state(
        self, runtime: AccountRuntime, rule: asyncpg.Record, active: bool
    ) -> bool:
        try:
            fields = await asyncio.to_thread(runtime.account.get_lot_fields, rule["lot_id"])
            if bool(fields.active) == active:
                return False
            fields.active = active
            await asyncio.to_thread(runtime.account.save_lot, fields)
            return True
        except Exception:
            logger.exception("Не изменено состояние лота автовыдачи %s", rule["lot_id"])
            return False

    async def _process_delivery(
        self, runtime: AccountRuntime, event: Any, row: asyncpg.Record
    ) -> None:
        order = event.order
        rule = await self.db.find_delivery_rule(
            runtime.telegram_id, order.description or ""
        )
        if not rule:
            return
        event.delivery_rule_id = rule["id"]
        event.delivered = False
        event.delivery_text = None
        event.goods_delivered = 0
        event.goods_left = len(rule["products"] or [])
        event.error = 0
        event.error_text = None

        remaining = len(rule["products"] or [])
        if row["auto_delivery_enabled"] and rule["enabled"]:
            amount = max(int(order.amount or 1), 1) if row["multi_delivery_enabled"] else 1
            claim = await self.db.claim_delivery(
                runtime.telegram_id,
                order.id,
                order.description or "",
                amount,
            )
            if claim:
                claimed_rule, products, remaining, error = claim
                event.goods_left = remaining
                plugin_runtime = (
                    self.plugins.runtimes.get(runtime.telegram_id)
                    if self.get(runtime.telegram_id) is runtime
                    else None
                )
                if plugin_runtime:
                    await self.plugins.dispatch(
                        runtime.telegram_id,
                        "BIND_TO_PRE_DELIVERY",
                        plugin_runtime.adapter,
                        event,
                    )
                if error:
                    event.error = 1
                    event.error_text = error
                else:
                    delivery_text = render_template(
                        claimed_rule["response"],
                        order=order,
                        account=runtime.account,
                    ).replace("$product", "\n".join(products))
                    try:
                        result = await asyncio.to_thread(
                            runtime.account.send_message,
                            order.chat_id,
                            delivery_text,
                            order.buyer_username,
                        )
                        if not result:
                            raise RuntimeError("FunPay не подтвердил отправку сообщения")
                    except Exception as exc:  # noqa: BLE001 - FunPay may raise several request errors.
                        await self.db.restore_delivery_products(
                            runtime.telegram_id, claimed_rule["id"], products
                        )
                        await self.db.finish_delivery(
                            runtime.telegram_id, order.id, "failed", clipped(exc, 600)
                        )
                        remaining += len(products)
                        event.goods_left = remaining
                        event.error = 1
                        event.error_text = clipped(exc, 600)
                    else:
                        await self.db.finish_delivery(
                            runtime.telegram_id, order.id, "sent", delivery_text
                        )
                        event.delivered = True
                        event.delivery_text = delivery_text
                        event.goods_delivered = amount
                if plugin_runtime:
                    await self.plugins.dispatch(
                        runtime.telegram_id,
                        "BIND_TO_POST_DELIVERY",
                        plugin_runtime.adapter,
                        event,
                    )
                if row["notify_delivery"]:
                    if event.delivered:
                        await self.safe_notify(
                            runtime.telegram_id,
                            "✅ <b>Автовыдача выполнена</b>\n\n"
                            f"Заказ: <code>#{html.escape(order.id)}</code>\n"
                            f"Лот: <b>{html.escape(clipped(order.description, 700))}</b>\n"
                            f"Выдано: <b>{event.goods_delivered}</b> · осталось: <b>{remaining}</b>\n\n"
                            f"<pre>{html.escape(clipped(event.delivery_text, 1400))}</pre>",
                            account_runtime=runtime,
                        )
                    elif event.error:
                        await self.safe_notify(
                            runtime.telegram_id,
                            "❌ <b>Ошибка автовыдачи</b>\n\n"
                            f"Заказ: <code>#{html.escape(order.id)}</code>\n"
                            f"Лот: <b>{html.escape(clipped(order.description, 700))}</b>\n"
                            f"Причина: <code>{html.escape(clipped(event.error_text, 800))}</code>",
                            account_runtime=runtime,
                        )

        has_stock_source = "$product" in rule["response"]
        should_disable = (
            rule["enabled"]
            and row["delivery_auto_disable"]
            and not rule["disable_auto_disable"]
            and has_stock_source
            and remaining == 0
        )
        should_restore = (
            rule["enabled"]
            and row["delivery_auto_restore"]
            and not rule["disable_auto_restore"]
            and not should_disable
        )
        changed = False
        if should_disable:
            changed = await self._set_delivery_lot_state(runtime, rule, False)
        elif should_restore:
            changed = await self._set_delivery_lot_state(runtime, rule, True)
        if changed and row["notify_delivery"]:
            await self.safe_notify(
                runtime.telegram_id,
                ("🔴 Лот деактивирован: закончились товары.\n" if should_disable else "🟢 Лот автоматически восстановлен.\n")
                + f"<b>{html.escape(clipped(rule['lot_title'], 1000))}</b>",
                account_runtime=runtime,
            )

    def _chat_notification_buttons(self, runtime: AccountRuntime, chat_id: str, *, app_link: bool = True) -> InlineKeyboardMarkup:
        if self.get(runtime.telegram_id) is not runtime:
            return keyboard([[("🔄 Переключиться на аккаунт", f"account_select:funpay:{runtime.account_key}")]])
        ref = chat_targets.target(runtime, chat_id)
        rows = [[InlineKeyboardButton(text="🌐 FunPay", url=f"https://funpay.com/chat/?node={chat_id}")]]
        if ref:
            rows.insert(0, [
                InlineKeyboardButton(text="↩️ Ответить", callback_data=f"reply:{ref}"),
                InlineKeyboardButton(text="💬 Весь чат", callback_data=f"chat_full:{ref}:0"),
            ])
        if app_link and self.dashboard_url and ref:
            # A hint, not an access token. The cabinet independently authenticates
            # the owner, checks the active account and matches the current inbox.
            rows.insert(0, [InlineKeyboardButton(text="💬 Открыть в кабинете", web_app=WebAppInfo(
                url=f"{self.dashboard_url}?inbox_account={runtime.account_key}&inbox_shop={runtime.account.id}&inbox_chat={chat_id}",
            ))])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    async def _deliver_chat_notification(self, runtime: AccountRuntime) -> bool:
        item = await self.db.fetchrow(chat_outbox.CLAIM, runtime.account_key, runtime.telegram_id)
        if not item:
            return False
        destination = item["destination"]
        retry = None
        try:
            kwargs = {"reply_markup": self._chat_notification_buttons(runtime, item["chat_node"])} \
                if destination == runtime.telegram_id else {}
            text = self.secrets.decrypt(item["body"])
            try:
                await asyncio.wait_for(self.bot.send_message(destination, text, **kwargs), timeout=20)
            except TelegramBadRequest as exc:
                # Unsupported WebApp buttons must not swallow a buyer notification.
                # Retry only on an explicit rejected keyboard, never an ambiguous send.
                markup = kwargs.get("reply_markup")
                has_app_link = markup and any(b.web_app for row in markup.inline_keyboard for b in row)
                if not has_app_link or "button" not in str(exc).lower():
                    raise
                fallback = self._chat_notification_buttons(runtime, item["chat_node"], app_link=False)
                await asyncio.wait_for(self.bot.send_message(destination, text, reply_markup=fallback), timeout=20)
        except TelegramRetryAfter as exc:
            retry = min(max(int(exc.retry_after), 1) + 1, 24 * 3600)
        except (TelegramNetworkError, TelegramServerError, TimeoutError):
            retry = min(5 * 2 ** (item["attempts"] - 1), 300)
        except Exception as exc:
            logger.warning("Telegram не принял уведомление чата (%s)", type(exc).__name__)
        await self.db.execute(
            chat_outbox.FINISH, runtime.account_key, item["chat_node"], item["message_id"],
            destination, item["attempts"], retry,
        )
        return True

    async def _chat_notification_loop(self, runtime: AccountRuntime) -> None:
        prune_at = 0.0
        while not runtime.stop_event.is_set():
            runtime.chat_notification_wake.clear()
            try:
                now = asyncio.get_running_loop().time()
                if now >= prune_at:
                    await self.db.execute(chat_outbox.PRUNE, runtime.account_key)
                    prune_at = now + 3600
                await self.db.execute(chat_outbox.DISCARD_DISABLED, runtime.account_key, runtime.telegram_id)
                for _ in range(10):
                    if runtime.stop_event.is_set() or not await self._deliver_chat_notification(runtime):
                        break
            except Exception:
                logger.warning("Очередь уведомлений FunPay временно недоступна", exc_info=True)
            if runtime.stop_event.is_set():
                break
            try:
                await asyncio.wait_for(runtime.chat_notification_wake.wait(), timeout=5)
            except TimeoutError:
                pass

    async def handle_event(self, runtime: AccountRuntime, event: Any) -> None:
        row = await self.db.get_user(runtime.telegram_id)
        if not row or runtime.stop_event.is_set():
            return
        active = self.get(runtime.telegram_id) is runtime
        if active and not isinstance(event, events.NewMessageEvent):
            await self.plugins.dispatch_event(runtime.telegram_id, event)
        if isinstance(event, events.NewMessageEvent):
            message = event.message
            if stamp := chat_times.message_clock(getattr(message, "sent_at", None)):
                try:
                    await asyncio.wait_for(chat_times.save_clocks(self.db, runtime.account_key, [
                        (message.chat_id, message.id, stamp),
                    ]), timeout=1)
                except Exception as exc:
                    logger.debug("FunPay chat clock persistence unavailable (%s)", type(exc).__name__)
            review_types = {
                types.MessageTypes.NEW_FEEDBACK,
                types.MessageTypes.FEEDBACK_CHANGED,
                types.MessageTypes.FEEDBACK_DELETED,
                types.MessageTypes.NEW_FEEDBACK_ANSWER,
                types.MessageTypes.FEEDBACK_ANSWER_CHANGED,
                types.MessageTypes.FEEDBACK_ANSWER_DELETED,
            }
            if active and message.type in review_types:
                await self.plugins.dispatch_event(runtime.telegram_id, event)
            if message.type in review_types:
                if message.type in {
                    types.MessageTypes.NEW_FEEDBACK,
                    types.MessageTypes.FEEDBACK_CHANGED,
                    types.MessageTypes.FEEDBACK_DELETED,
                }:
                    await self._process_review(runtime, message, row)
                return
            incoming = (
                message.author_id not in {0, runtime.account.id}
                and not message.by_bot
                and not message.by_vertex
            )
            if not incoming:
                if active:
                    await self.plugins.dispatch_event(runtime.telegram_id, event)
                return
            chat_id = str(message.chat_id)
            chat_name = html.escape(message.chat_name or "Неизвестный пользователь")
            body = html.escape(clipped(message.text or "[изображение]", 1200))
            if row["notify_messages"]:
                text = (
                    "💬 <b>Новое сообщение</b>\n\n"
                    f"👤 От: <b>{chat_name}</b>\n"
                    f"🆔 Чат: <code>{html.escape(chat_id)}</code>\n\n"
                    f"<code>{body}</code>"
                )
                if runtime.account_key and type(message.id) is int and message.id > 0:
                    try:
                        await self.db.execute(
                            chat_outbox.ENQUEUE, runtime.account_key, runtime.telegram_id,
                            chat_id, message.id,
                            self.secrets.encrypt(self._notification_body(
                                runtime.telegram_id, text, account_runtime=runtime,
                            )),
                        )
                    except Exception as exc:
                        # Keep plugin hooks and auto-replies working. Do not send
                        # directly: an ambiguous write may already have committed.
                        logger.warning("Не удалось поставить уведомление чата в очередь (%s)", type(exc).__name__)
                    finally:
                        runtime.chat_notification_wake.set()
                else:
                    await self.safe_notify(
                        runtime.telegram_id, text, account_runtime=runtime,
                        reply_markup=self._chat_notification_buttons(runtime, chat_id),
                    )
            if active:
                await self.plugins.dispatch_event(runtime.telegram_id, event)
            if (
                (message.text or "").strip().casefold() == "#status"
                and active
                and self.plugins.is_enabled(runtime.telegram_id, STATUS_PLUGIN_UUID)
            ):
                status_text = await self.db.get_plugin_setting(
                    runtime.telegram_id,
                    STATUS_PLUGIN_UUID,
                    "status_text",
                    "🟢 Продавец на связи. Можете оформлять заказ.",
                )
                await asyncio.to_thread(
                    runtime.account.send_message,
                    message.chat_id,
                    render_template(
                        status_text,
                        message=message,
                        account=runtime.account,
                    ),
                    message.chat_name,
                )
                return
            if await self._process_command_reply(runtime, message):
                return
            hour = datetime.now().astimezone().hour
            if (
                row["autoreply_enabled"]
                and within_work_hours(
                    row["autoreply_work_start"], row["autoreply_work_end"], hour
                )
                and await self.db.claim_autoreply(
                    runtime.telegram_id,
                    chat_id,
                    row["autoreply_cooldown_minutes"],
                    row["autoreply_new_chats_only"],
                )
            ):
                task = asyncio.create_task(self._send_autoreply(runtime, message, row))
                runtime.background_tasks.add(task)
                task.add_done_callback(runtime.background_tasks.discard)
        elif isinstance(event, events.NewOrderEvent):
            order = event.order
            await self._process_delivery(runtime, event, row)
            if not row["notify_new_orders"]:
                return
            buttons = [[
                InlineKeyboardButton(text="📦 Подробности", callback_data=f"order_view:{order.id}"),
                InlineKeyboardButton(text="🌐 FunPay", url=f"https://funpay.com/orders/{order.id}/"),
            ]] if active else []
            if active and (ref := chat_targets.target(runtime, order.chat_id)):
                buttons.append([
                    InlineKeyboardButton(
                        text="↩️ Ответить", callback_data=f"order_reply:{order.id}"
                    ),
                    InlineKeyboardButton(text="💬 Чат", callback_data=f"chat_full:{ref}:0"),
                ])
            if active:
                buttons.append([InlineKeyboardButton(text="💸 Вернуть деньги", callback_data=f"refund_ask:{order.id}")])
            else:
                buttons.append([InlineKeyboardButton(
                    text="🔄 Переключиться на аккаунт",
                    callback_data=f"account_select:funpay:{runtime.account_key}",
                )])
            await self.safe_notify(
                runtime.telegram_id,
                "🛒 <b>Новый заказ</b>\n\n"
                f"🆔 Заказ: <code>#{html.escape(order.id)}</code>\n"
                f"👤 Покупатель: <b>{html.escape(order.buyer_username or '—')}</b>\n"
                f"💰 Сумма: <b>{format_money(order.price)} {html.escape(str(order.currency))}</b>\n\n"
                "🏷 <b>Лот</b>\n"
                f"<blockquote>{html.escape(clipped(order.description, 1400))}</blockquote>",
                account_runtime=runtime,
                reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
            )
        elif isinstance(event, events.OrderStatusChangedEvent) and row["notify_order_status"]:
            order = event.order
            await self.safe_notify(
                runtime.telegram_id,
                "📦 <b>Статус заказа изменён</b>\n\n"
                f"🆔 Заказ: <code>#{html.escape(order.id)}</code>\n"
                f"📌 Новый статус: <b>{html.escape(order_status_label(order.status))}</b>\n\n"
                "🏷 <b>Лот</b>\n"
                f"<blockquote>{html.escape(clipped(order.description or '—', 1200))}</blockquote>",
                account_runtime=runtime,
                reply_markup=(
                    InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text="📦 Подробности", callback_data=f"order_view:{order.id}"),
                        InlineKeyboardButton(text="🌐 FunPay", url=f"https://funpay.com/orders/{order.id}/"),
                    ]])
                    if active
                    else keyboard([[(
                        "🔄 Переключиться на аккаунт",
                        f"account_select:funpay:{runtime.account_key}",
                    )]])
                ),
            )


class ConnectState(StatesGroup):
    proxy = State()
    golden_key = State()


class PlayerokConnectState(StatesGroup):
    proxy = State()
    cookie = State()
    email = State()
    code = State()


class PlayerokChatState(StatesGroup):
    text = State()
    image = State()


class PlayerokAutoReplyState(StatesGroup):
    text = State()
    delay = State()
    cooldown = State()
    hours = State()


class PlayerokCommandState(StatesGroup):
    trigger = State()
    response = State()


class PlayerokDeliveryState(StatesGroup):
    response = State()
    products = State()


class PlayerokItemCreateState(StatesGroup):
    game_search = State()
    name = State()
    price = State()
    description = State()
    field_value = State()


class FunPayLotCreateState(StatesGroup):
    game_search = State()
    preview = State()
    publishing = State()
    param_pick = State()
    field_value = State()
    title_ru = State()
    desc_ru = State()
    price = State()
    amount = State()
    payment_msg = State()
    title_en_edit = State()
    desc_en_edit = State()
    ai_base_url = State()
    ai_token = State()
    ai_model = State()


class PlayerokPluginState(StatesGroup):
    file = State()
    setting_value = State()


class PlayerokCatalogPublishState(StatesGroup):
    description = State()


class AutoReplyState(StatesGroup):
    text = State()
    cooldown = State()
    delay = State()
    hours = State()
    review_text = State()


class DeliveryRuleState(StatesGroup):
    response = State()
    products = State()


class CommandReplyState(StatesGroup):
    trigger = State()
    response = State()


class NotificationTargetState(StatesGroup):
    chat_id = State()


class ReviewReplyState(StatesGroup):
    text = State()


class SendMessageState(StatesGroup):
    chat_id = State()
    text = State()


class UploadImageState(StatesGroup):
    chat_id = State()
    chat_file = State()
    lot_id = State()
    lot_file = State()


class OrderState(StatesGroup):
    order_id = State()


class PluginState(StatesGroup):
    file = State()


class AIPluginBuilderState(StatesGroup):
    request = State()
    edit_request = State()
    api_base_url = State()
    api_token = State()
    model_id = State()


class PluginTelethonState(StatesGroup):
    phone = State()
    code = State()
    password = State()


class EmeraldPromoState(StatesGroup):
    api_token = State()
    api_base_url = State()
    free_token_amount = State()
    min_account_age = State()
    new_lot_tokens = State()
    edit_lot_tokens = State()
    edit_review_tokens = State()


class CatalogPublishState(StatesGroup):
    description = State()


class StatusPluginState(StatesGroup):
    text = State()


def keyboard(
    rows: list[list[tuple[str, str] | tuple[str, str, str]]],
) -> InlineKeyboardMarkup:
    """Генерирует InlineKeyboardMarkup с поддержкой цветных кнопок Telegram Bot API 8.3+.

    Кнопка может передаваться кортежем из 2 элементов: (text, callback_data),
    или из 3 элементов: (text, callback_data, style), где style: 'primary', 'success', 'danger'.
    """
    inline_keyboard: list[list[InlineKeyboardButton]] = []
    for row in rows:
        btn_row: list[InlineKeyboardButton] = []
        for item in row:
            text = item[0]
            data = item[1]
            style = item[2] if len(item) > 2 else None
            btn_kwargs: dict[str, Any] = {"text": text, "callback_data": data}
            if style:
                try:
                    # Telegram Bot API 8.3 style parameter (primary, success, danger)
                    btn = InlineKeyboardButton(**btn_kwargs, style=style)
                except Exception:
                    btn = InlineKeyboardButton(**btn_kwargs)
            else:
                btn = InlineKeyboardButton(**btn_kwargs)
            btn_row.append(btn)
        inline_keyboard.append(btn_row)
    return InlineKeyboardMarkup(inline_keyboard=inline_keyboard)


def main_keyboard(
    marketplace: str = "funpay",
    account_label: str = "",
    account_count: int = 0,
) -> InlineKeyboardMarkup:
    switch = [
        (
            "🔄 Площадка: FunPay" if marketplace == "funpay" else "🔄 Площадка: Playerok",
            "marketplace_switch",
        )
    ]
    account_switch = [(
        f"👥 Аккаунт: {clipped(account_label or '—', 28)}"
        + (f" · {account_count}" if account_count else ""),
        f"account_switch:{marketplace}",
    )]
    if marketplace == "playerok":
        return keyboard([
            switch,
            account_switch,
            [("👤 Профиль", "po_profile"), ("💰 Баланс", "po_balance")],
            [("💬 Чаты", "po_chats"), ("📦 Сделки", "po_deals")],
            [("📢 Объявления", "po_items"), ("➕ Создать", "po_item_create")],
            [("🤖 Автоответчик", "po_autoreply"), ("📤 Автовыдача", "po_delivery")],
            [("🧩 Плагины", "po_plugins"), ("🔔 Уведомления", "po_notifications")],
            [("⚙️ Аккаунт Playerok", "po_account")],
        ])
    return keyboard([
        switch,
        account_switch,
        [("👤 Подробный профиль", "profile"), ("💰 Баланс", "balance")],
        [("➕ Выставить лот", "fp_lot_create", "primary")],
        [("📤 Автовыдача", "delivery", "success"), ("🤖 Автоответчик", "autoreply")],
        [("🔔 Уведомления", "notifications"), ("💬 Последние чаты", "chats")],
        [("📦 Незавершённые заказы", "pending_orders", "primary"), ("🆙 Автоподнятие", "auto_raise")],
        [("⌨️ Команды", "command_replies"), ("🧩 Плагины", "plugins")],
        [("⚙️ Аккаунт", "account")],
    ])


def conversation_actions_keyboard(runtime, chat_id: int | str) -> InlineKeyboardMarkup:
    ref = chat_targets.target(runtime, chat_id)
    if not ref:
        return keyboard([[("💬 Последние чаты", "chats")]])
    return keyboard([
        [
            ("✍️ Написать ещё", f"reply:{ref}"),
            ("💬 Перейти к диалогу", f"chat_full:{ref}:0"),
        ],
        [("📷 Отправить фото", f"image_chat:{ref}")],
    ])


def bool_icon(value: bool) -> str:
    return "✅" if value else "❌"


def call_custom_ai_translate(base_url: str, api_token: str, model_id: str, prompt: str) -> str:
    """Выполняет перевод через указанную в настройках модель ИИ."""
    url = (base_url or "").strip().rstrip("/")
    if not url:
        raise ValueError("Не указан Base URL")

    # 1. Anthropic API
    if "anthropic.com" in url:
        endpoint = url.removesuffix("/v1/messages").removesuffix("/v1") + "/v1/messages"
        headers = {
            "x-api-key": api_token,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": model_id or "claude-3-5-haiku-20241022",
            "max_tokens": 1500,
            "messages": [
                {
                    "role": "user",
                    "content": f"Translate this Russian text for a gaming marketplace lot into fluent English. Return ONLY the translation, without quotes or additional text:\n\n{prompt}",
                }
            ],
        }
        req = urllib.request.Request(endpoint, data=json.dumps(payload).encode("utf-8"), headers=headers)
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["content"][0]["text"].strip()

    # 2. OpenAI-совместимый API (Emerald, Groq, Together, OpenAI, OpenRouter, etc.)
    endpoint = f"{url}/chat/completions" if not url.endswith("/chat/completions") else url
    if not url.endswith("/chat/completions") and not url.endswith("/v1") and "/v1/" not in url:
        endpoint = f"{url}/v1/chat/completions"

    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model_id or "gpt-4o-mini",
        "messages": [
            {
                "role": "system",
                "content": "You are a professional translator for a gaming marketplace. Translate the user's text into clear, engaging English. Output ONLY the translated text, no quotes, no markdown wrappers, no commentary.",
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
    }
    req = urllib.request.Request(endpoint, data=json.dumps(payload).encode("utf-8"), headers=headers)
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"].strip()



def build_router(db: Database, manager: RuntimeManager, secrets: SecretBox) -> Router:
    router = Router()
    ai_builder_jobs: set[int] = set()
    funpay_publish_locks: dict[int, asyncio.Lock] = {}
    # Учетные данные принимаются только в личной переписке с ботом.
    router.message.filter(F.chat.type == ChatType.PRIVATE)
    router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)

    @router.errors()
    async def isolate_update_error(event: ErrorEvent) -> bool:
        """Не позволяет ошибке отдельного входа или callback остановить polling бота."""
        exc = event.exception
        logger.error(
            "Необработанная ошибка Telegram update",
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        callback = event.update.callback_query
        target = event.update.message or (callback.message if callback else None)
        if callback:
            try:
                await callback.answer()
            except Exception:
                pass
        if target and hasattr(target, "answer"):
            try:
                await target.answer(
                    "❌ Операция завершилась с ошибкой, но бот продолжает работать. "
                    "Проверьте данные и попробуйте ещё раз."
                )
            except Exception:
                logger.warning(
                    "Не удалось отправить пользователю сообщение об ошибке update",
                    exc_info=True,
                )
        return True

    async def show_main(target: Message, user_id: int, text: str = "Выберите действие:") -> None:
        row = await db.get_user(user_id)
        funpay_accounts = await db.list_marketplace_accounts(user_id, "funpay")
        playerok_accounts = await db.list_marketplace_accounts(user_id, "playerok")
        if not row or not (funpay_accounts or playerok_accounts):
            await target.answer(
                "Выберите площадку, которую хотите настроить первой:",
                reply_markup=keyboard([
                    [("🟣 Настроить FunPay", "connect_funpay")],
                    [("🔵 Настроить Playerok", "connect_playerok")],
                ]),
            )
            return
        marketplace = row["active_marketplace"]
        if marketplace == "playerok" and not playerok_accounts:
            marketplace = "funpay"
            await db.set_active_marketplace(user_id, marketplace)
        elif marketplace == "funpay" and not funpay_accounts:
            marketplace = "playerok"
            await db.set_active_marketplace(user_id, marketplace)
        accounts = playerok_accounts if marketplace == "playerok" else funpay_accounts
        active_account = await db.get_active_marketplace_account(user_id, marketplace)
        if marketplace == "playerok":
            online = "🟢" if manager.get_playerok(user_id) else "🔴"
            username = (active_account and active_account["label"]) or "Playerok"
            label = "🔵 Playerok"
        else:
            online = "🟢" if manager.get(user_id) else "🔴"
            username = (active_account and active_account["label"]) or "FunPay"
            label = "🟣 FunPay"
        await target.answer(
            f"{label} · {online} <b>{html.escape(username)}</b>\n{text}",
            reply_markup=main_keyboard(marketplace, username, len(accounts)),
        )

    async def require_runtime(target: Message, user_id: int) -> AccountRuntime | None:
        # Set only on the synthetic Mini App transport after server-side grant validation.
        panel = target.bot
        if getattr(panel, "delegated_uid", None) == user_id:
            return panel.delegated_runtime
        runtime = manager.get(user_id)
        if runtime:
            return runtime
        account = await db.get_active_marketplace_account(user_id, "funpay")
        if not account:
            await target.answer("Сначала подключите аккаунт FunPay через /start.")
            return None
        await target.answer("Подключение неактивно. Откройте «Аккаунт» → «Переподключить».")
        return None

    async def require_playerok_runtime(
        target: Message, user_id: int
    ) -> PlayerokRuntime | None:
        runtime = manager.get_playerok(user_id)
        if runtime:
            return runtime
        account = await db.get_active_marketplace_account(user_id, "playerok")
        if not account:
            await target.answer(
                "Сначала подключите Playerok.",
                reply_markup=keyboard([[("🔵 Подключить Playerok", "connect_playerok")]]),
            )
            return None
        await target.answer("Playerok неактивен. Откройте настройки аккаунта и переподключитесь.")
        return None

    async def reopen_chat(target):
        await target.answer(
            "Кнопка устарела или активный аккаунт изменился. "
            "Ничего не отправлено. Откройте диалог заново в нужном аккаунте.",
            reply_markup=keyboard([[("💬 Последние чаты", "chats")]]),
        )

    async def current_chat_draft(target, state, runtime, data):
        uid = target.from_user.id
        panel = target.bot
        current = panel.delegated_runtime if getattr(panel, "delegated_uid", None) == uid else manager.get(uid)
        if current is runtime and data.get("chat_scope") and data["chat_scope"] == chat_targets.scope(runtime):
            return True
        await state.clear()
        await reopen_chat(target)
        return False

    async def begin_connect(target: Message, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(ConnectState.proxy)
        await target.answer(
            "1/2. Отправьте прокси. Поддерживаемые форматы:\n"
            "<code>http://user:password@host:port</code>\n"
            "<code>socks5://user:password@host:port</code>\n\n"
            "Сообщение будет удалено после обработки. Для отмены: /cancel"
        )

    async def begin_playerok_connect(target: Message, state: FSMContext) -> None:
        await state.clear()
        await target.answer(
            "🔵 <b>Подключение Playerok</b>\n\n"
            "Выберите способ входа. Email-код удобнее, cookie оставлены "
            "как резервный способ при защите Playerok.",
            reply_markup=keyboard([
                [("📧 Email + код", "po_auth_email")],
                [("🍪 Cookie", "po_auth_cookie")],
                [("❌ Отмена", "menu")],
            ]),
        )

    @router.message(Command("start"))
    @router.message(CommandStart())
    async def start(message: Message, state: FSMContext) -> None:
        payload = (getattr(message, "text", None) or "").split(maxsplit=1)
        if len(payload) == 2 and (entry := re.fullmatch(
            r"fplug_(info|telethon)_([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})", payload[1]
        )):
            owner = message.from_user.id
            if message.chat.type != "private" or message.chat.id != owner:
                return
            await state.clear()
            if entry[1] == "telethon":
                await show_plugin_telethon(message, owner, entry[2])
            else:
                await show_plugin_info(message, owner, entry[2])
            return
        await state.clear()
        await db.ensure_user(message.from_user.id)
        active_accounts = await asyncio.gather(
            db.get_active_marketplace_account(message.from_user.id, "funpay"),
            db.get_active_marketplace_account(message.from_user.id, "playerok"),
        )
        await show_main(message, message.from_user.id)
        for marketplace, runtimes, active in (
            ("funpay", manager.funpay_account_runtimes, active_accounts[0]),
            ("playerok", manager.playerok_account_runtimes, active_accounts[1]),
        ):
            if active and int(active["id"]) not in runtimes:
                manager.start_account_in_background(
                    message.from_user.id, marketplace, active
                )

    @router.message(Command("cancel"))
    async def cancel(message: Message, state: FSMContext) -> None:
        await state.clear()
        await show_main(message, message.from_user.id, "Текущее действие отменено.")

    @router.callback_query(F.data.in_({"connect", "connect_funpay"}))
    async def connect_callback(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await begin_connect(callback.message, state)

    @router.callback_query(F.data == "connect_playerok")
    async def connect_playerok_callback(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await begin_playerok_connect(callback.message, state)

    @router.callback_query(F.data.in_({"po_auth_email", "po_auth_cookie"}))
    async def playerok_auth_method(callback: CallbackQuery, state: FSMContext) -> None:
        method = "email" if callback.data == "po_auth_email" else "cookie"
        await callback.answer()
        await state.clear()
        await state.update_data(playerok_auth_method=method)
        await state.set_state(PlayerokConnectState.proxy)
        await callback.message.answer(
            f"🔵 <b>Playerok · шаг 1/{'3' if method == 'email' else '2'}</b>\n\n"
            "Отправьте IPv4 HTTP/HTTPS-прокси:\n"
            "<code>http://user:password@host:port</code>\n\n"
            "Весь вход должен проходить с одного IP. Сообщение будет удалено. "
            "Для отмены: /cancel"
        )

    @router.message(ConnectState.proxy, F.text)
    async def accept_proxy(message: Message, state: FSMContext) -> None:
        try:
            proxy = normalize_proxy(message.text)
        except ValueError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}. Попробуйте ещё раз или /cancel.")
            return
        try:
            await message.delete()
        except TelegramBadRequest:
            pass
        await state.update_data(proxy=proxy)
        await state.set_state(ConnectState.golden_key)
        await message.answer(
            "2/2. Теперь отправьте <b>golden_key</b> из cookie FunPay. "
            "После проверки это сообщение тоже будет удалено."
        )

    @router.message(ConnectState.golden_key, F.text)
    async def accept_golden_key(message: Message, state: FSMContext) -> None:
        golden_key = message.text.strip()
        try:
            await message.delete()
        except TelegramBadRequest:
            pass
        if len(golden_key) < 16 or len(golden_key) > 512:
            await message.answer("❌ golden_key выглядит некорректно. Отправьте его повторно или /cancel.")
            return
        data = await state.get_data()
        proxy = data.get("proxy")
        if not proxy:
            await state.clear()
            await begin_connect(message, state)
            return
        wait_message = await message.answer("⏳ Проверяю прокси и авторизацию FunPay…")
        account = Account(
            golden_key,
            user_agent=USER_AGENT,
            requests_timeout=20,
            proxy=proxy_dict(proxy),
            locale="ru",
        )
        try:
            await asyncio.wait_for(asyncio.to_thread(account.get), timeout=45)
        except Exception as exc:  # noqa: BLE001 - FunPay/requests raises several unrelated network exceptions.
            logger.warning("Проверка аккаунта не пройдена: %s", type(exc).__name__)
            await wait_message.edit_text(
                f"❌ {funpay_connection_error_message(exc)}\n"
                "Отправьте golden_key повторно либо начните заново через /cancel и /start."
            )
            return
        try:
            account_row = await db.save_account(
                message.from_user.id,
                secrets.encrypt(proxy),
                secrets.encrypt(golden_key),
                account,
            )
        except Exception:
            logger.exception("FunPay-аккаунт проверен, но не сохранён")
            await state.clear()
            await wait_message.edit_text(
                "❌ Авторизация FunPay прошла, но сохранить аккаунт не удалось. "
                "Попробуйте подключить его ещё раз через /start."
            )
            return
        try:
            await manager.start(
                message.from_user.id, row=account_row, account=account
            )
        except Exception:
            logger.exception("Не удалось запустить runtime после успешной авторизации")
            await wait_message.edit_text("⚠️ Аккаунт сохранён, но слежение не запустилось. Попробуйте переподключить.")
            await state.clear()
            return
        await state.clear()
        await wait_message.edit_text(
            f"✅ Подключён FunPay-аккаунт <b>{html.escape(account.username or '—')}</b> "
            f"(<code>{account.id}</code>)."
        )
        await show_main(message, message.from_user.id)

    @router.message(PlayerokConnectState.proxy, F.text)
    async def accept_playerok_proxy(message: Message, state: FSMContext) -> None:
        try:
            proxy = normalize_proxy(message.text)
            playerok_proxy_value(proxy)
        except ValueError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}. Попробуйте ещё раз или /cancel.")
            return
        try:
            await message.delete()
        except TelegramBadRequest:
            pass
        await state.update_data(playerok_proxy=proxy)
        data = await state.get_data()
        if data.get("playerok_auth_method") == "email":
            await state.set_state(PlayerokConnectState.email)
            await message.answer(
                "🔵 <b>Playerok · шаг 2/3</b>\n\n"
                "Отправьте email, привязанный к Playerok. Бот запросит одноразовый код."
            )
        else:
            await state.set_state(PlayerokConnectState.cookie)
            await message.answer(
                "🔵 <b>Playerok · шаг 2/2</b>\n\n"
                "Отправьте полный заголовок cookie из браузера, например:\n"
                "<code>__ddg5_=...; token=...</code>\n\n"
                "Можно отправить только значение <code>token</code>, но при включённой защите Playerok "
                "понадобится полный набор cookie. Сообщение будет удалено."
            )

    @router.message(PlayerokConnectState.cookie, F.text)
    async def accept_playerok_cookie(message: Message, state: FSMContext) -> None:
        cookie = message.text.strip()
        try:
            await message.delete()
        except TelegramBadRequest:
            pass
        if not 16 <= len(cookie) <= 4096:
            await message.answer("❌ Cookie выглядит некорректно. Отправьте его снова или /cancel.")
            return
        data = await state.get_data()
        proxy = data.get("playerok_proxy")
        if not proxy:
            await begin_playerok_connect(message, state)
            return
        wait_message = await message.answer("⏳ Проверяю прокси и cookie Playerok…")
        try:
            account = create_playerok_account(cookie, proxy)
            await asyncio.wait_for(asyncio.to_thread(account.get), timeout=50)
        except Exception as exc:
            logger.warning("Проверка Playerok не пройдена", exc_info=True)
            await wait_message.edit_text(
                "❌ Playerok не принял данные. Проверьте, что cookie актуальны, прокси имеет тот же IP "
                f"и защита не запросила новую __ddg5_.\n\nОшибка: <code>{html.escape(clipped(exc, 500))}</code>"
            )
            return
        try:
            account_row = await db.save_playerok_account(
                message.from_user.id,
                secrets.encrypt(proxy),
                secrets.encrypt(cookie),
                account,
            )
            await manager.start_playerok(
                message.from_user.id, row=account_row, account=account
            )
        except Exception:
            logger.exception("Подключение Playerok не завершено")
            await wait_message.edit_text(
                "❌ Подключить Playerok не удалось, но бот продолжает работать. "
                "Проверьте данные и попробуйте ещё раз."
            )
            await state.clear()
            return
        await state.clear()
        await wait_message.edit_text(
            f"✅ Подключён Playerok-аккаунт <b>{html.escape(account.username or '—')}</b> "
            f"(<code>{html.escape(str(account.id))}</code>)."
        )
        await show_main(message, message.from_user.id)

    @router.message(PlayerokConnectState.email, F.text)
    async def accept_playerok_email(message: Message, state: FSMContext) -> None:
        email = message.text.strip().casefold()
        try:
            await message.delete()
        except TelegramBadRequest:
            pass
        if not re.fullmatch(r"[^\s@]{1,128}@[^\s@.]{1,128}\.[^\s@]{2,63}", email):
            await message.answer("❌ Email выглядит некорректно. Отправьте его снова или /cancel.")
            return
        data = await state.get_data()
        proxy = data.get("playerok_proxy")
        if not proxy:
            await begin_playerok_connect(message, state)
            return
        wait_message = await message.answer("⏳ Запрашиваю код у Playerok…")
        try:
            auth_cookie = await asyncio.wait_for(
                asyncio.to_thread(request_playerok_email_code, email, proxy),
                timeout=40,
            )
        except Exception as exc:
            logger.warning("Playerok не отправил email-код", exc_info=True)
            await wait_message.edit_text(
                "❌ Playerok не принял запрос кода. Проверьте email и прокси. "
                "Если Playerok запросил CAPTCHA, используйте вход по cookie.\n\n"
                f"Ошибка: <code>{html.escape(clipped(exc, 450))}</code>"
            )
            return
        await state.update_data(
            playerok_email=email,
            playerok_auth_cookie=auth_cookie,
        )
        await state.set_state(PlayerokConnectState.code)
        await wait_message.edit_text(
            "📨 <b>Playerok · шаг 3/3</b>\n\n"
            "Код отправлен на указанную почту. Пришлите его одним сообщением."
        )

    @router.message(PlayerokConnectState.code, F.text)
    async def accept_playerok_email_code(message: Message, state: FSMContext) -> None:
        code = re.sub(r"\s+", "", message.text)
        try:
            await message.delete()
        except TelegramBadRequest:
            pass
        if not re.fullmatch(r"[A-Za-z0-9]{4,12}", code):
            await message.answer("❌ Код выглядит некорректно. Отправьте его снова или /cancel.")
            return
        data = await state.get_data()
        proxy = data.get("playerok_proxy")
        email = data.get("playerok_email")
        auth_cookie = data.get("playerok_auth_cookie", "")
        if not proxy or not email:
            await begin_playerok_connect(message, state)
            return
        wait_message = await message.answer("⏳ Проверяю код и вхожу в Playerok…")
        try:
            cookie, _viewer = await asyncio.wait_for(
                asyncio.to_thread(
                    verify_playerok_email_code,
                    email,
                    code,
                    proxy,
                    auth_cookie,
                ),
                timeout=45,
            )
            account = create_playerok_account(cookie, proxy)
            await asyncio.wait_for(asyncio.to_thread(account.get), timeout=50)
        except Exception as exc:
            logger.warning("Playerok email-код не принят", exc_info=True)
            await wait_message.edit_text(
                "❌ Код не принят или Playerok не выдал сессию. Запросите новый код через /cancel и /start "
                "либо войдите по cookie.\n\n"
                f"Ошибка: <code>{html.escape(clipped(exc, 450))}</code>"
            )
            return
        try:
            account_row = await db.save_playerok_account(
                message.from_user.id,
                secrets.encrypt(proxy),
                secrets.encrypt(cookie),
                account,
                auth_method="email",
            )
            await manager.start_playerok(
                message.from_user.id, row=account_row, account=account
            )
        except Exception:
            logger.exception("Подключение Playerok по email не завершено")
            await wait_message.edit_text(
                "❌ Подключить Playerok не удалось, но бот продолжает работать. "
                "Проверьте данные и попробуйте ещё раз."
            )
            await state.clear()
            return
        await state.clear()
        await wait_message.edit_text(
            f"✅ По email подключён Playerok-аккаунт <b>{html.escape(account.username or '—')}</b> "
            f"(<code>{html.escape(str(account.id))}</code>)."
        )
        await show_main(message, message.from_user.id)

    @router.callback_query(F.data == "marketplace_switch")
    async def marketplace_switch(callback: CallbackQuery) -> None:
        row = await db.get_user(callback.from_user.id)
        if not row:
            await callback.answer("Сначала выберите площадку", show_alert=True)
            return
        destination = "playerok" if row["active_marketplace"] == "funpay" else "funpay"
        configured = bool(
            await db.list_marketplace_accounts(callback.from_user.id, destination)
        )
        if not configured:
            await callback.answer("Эта площадка ещё не настроена", show_alert=True)
            await callback.message.answer(
                f"Подключите {'Playerok' if destination == 'playerok' else 'FunPay'}, чтобы переключиться.",
                reply_markup=keyboard([[(
                    f"Настроить {'Playerok' if destination == 'playerok' else 'FunPay'}",
                    "connect_playerok" if destination == "playerok" else "connect_funpay",
                )]]),
            )
            return
        await db.set_active_marketplace(callback.from_user.id, destination)
        await callback.answer("Площадка переключена")
        await show_main(callback.message, callback.from_user.id)

    async def show_account_switcher(
        target: Message, user_id: int, marketplace: str
    ) -> None:
        accounts = await db.list_marketplace_accounts(user_id, marketplace)
        row = await db.get_user(user_id)
        active_id = int(
            (row[
                "active_funpay_account_id"
                if marketplace == "funpay"
                else "active_playerok_account_id"
            ] if row else 0)
            or 0
        )
        rows: list[list[tuple[str, str]]] = []
        for account_row in accounts:
            account_id = int(account_row["id"])
            marker = "✅" if account_id == active_id else "▫️"
            status = (
                account_id in manager.funpay_account_runtimes
                if marketplace == "funpay"
                else account_id in manager.playerok_account_runtimes
            )
            button_text = (
                f"{marker} {'🟢' if status else '🔴'} "
                f"{clipped(account_row['label'], 30)} · {account_row['external_id']}"
            )
            rows.append([(
                button_text,
                f"account_select:{marketplace}:{account_id}",
            )])
        rows.append([(
            "➕ Добавить аккаунт",
            "connect_funpay" if marketplace == "funpay" else "connect_playerok",
        )])
        rows.append([(
            "⬅️ В меню",
            "menu",
        )])
        await target.answer(
            f"👥 <b>Аккаунты {'FunPay' if marketplace == 'funpay' else 'Playerok'}</b>\n\n"
            "Нажмите на аккаунт, чтобы сделать его активным. "
            "Уведомления продолжат приходить со всех запущенных аккаунтов.",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data.startswith("account_switch:"))
    async def account_switch(callback: CallbackQuery) -> None:
        marketplace = callback.data.split(":", 1)[1]
        if marketplace not in {"funpay", "playerok"}:
            await callback.answer("Неизвестная площадка", show_alert=True)
            return
        await callback.answer()
        await show_account_switcher(
            callback.message, callback.from_user.id, marketplace
        )

    @router.callback_query(F.data.startswith("account_select:"))
    async def account_select(callback: CallbackQuery) -> None:
        try:
            _, marketplace, raw_account_id = callback.data.split(":", 2)
            account_id = int(raw_account_id)
        except (ValueError, TypeError):
            await callback.answer("Некорректный аккаунт", show_alert=True)
            return
        await callback.answer("Переключаю…")
        try:
            runtime = await manager.activate_account(
                callback.from_user.id, marketplace, account_id
            )
        except Exception as exc:
            logger.exception("Не удалось переключить аккаунт")
            await callback.message.answer(
                f"❌ Не удалось активировать аккаунт: "
                f"<code>{html.escape(clipped(exc, 450))}</code>"
            )
            return
        await callback.message.answer(
            f"✅ Активен <b>{html.escape(runtime.account_label)}</b>."
        )
        await show_main(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "po_profile")
    async def playerok_profile(callback: CallbackQuery) -> None:
        await callback.answer("Загружаю…")
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        try:
            account = await asyncio.to_thread(runtime.account.get)
            profile = account.profile
        except Exception as exc:
            logger.exception("Не удалось получить профиль Playerok")
            await callback.message.answer(f"❌ Playerok не отдал профиль: {html.escape(clipped(exc, 400))}")
            return
        stats = getattr(profile, "stats", None)
        item_stats = getattr(stats, "items", None)
        deal_stats = getattr(stats, "deals", None)
        outgoing = getattr(deal_stats, "outgoing", None)
        await callback.message.answer(
            "🔵 <b>Профиль Playerok</b>\n\n"
            f"👤 Пользователь: <b>{html.escape(account.username or '—')}</b>\n"
            f"🆔 ID: <code>{html.escape(str(account.id))}</code>\n"
            f"⭐ Рейтинг: <b>{getattr(profile, 'rating', '—')}</b> · отзывов: <b>{getattr(profile, 'reviews_count', 0)}</b>\n"
            f"📢 Объявлений: <b>{getattr(item_stats, 'total', 0)}</b> · завершено: <b>{getattr(item_stats, 'finished', 0)}</b>\n"
            f"📦 Продаж: <b>{getattr(outgoing, 'total', 0)}</b> · завершено: <b>{getattr(outgoing, 'finished', 0)}</b>\n"
            f"✅ Верификация: {bool_icon(bool(getattr(profile, 'is_verified', False)))}\n"
            f"📢 Можно публиковать: {bool_icon(bool(account.can_publish_items))}\n"
            f"🚫 Блокировка: {'❌ есть' if account.is_blocked else '✅ нет'}",
            reply_markup=keyboard([[("🔄 Обновить", "po_profile"), ("⬅️ Меню", "menu")]]),
        )

    @router.callback_query(F.data == "po_balance")
    async def playerok_balance(callback: CallbackQuery) -> None:
        await callback.answer("Проверяю баланс…")
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        try:
            account = await asyncio.to_thread(runtime.account.get)
            balance = account.profile.balance
        except Exception as exc:
            logger.exception("Не удалось получить баланс Playerok")
            await callback.message.answer(f"❌ Баланс недоступен: {html.escape(clipped(exc, 400))}")
            return
        await callback.message.answer(
            "🔵 <b>Баланс Playerok</b>\n\n"
            f"💰 Всего: <b>{format_money(balance.value)} ₽</b>\n"
            f"✅ Доступно: <b>{format_money(balance.available)} ₽</b>\n"
            f"🏦 Можно вывести: <b>{format_money(balance.withdrawable)} ₽</b>\n"
            f"🧊 Заморожено: <b>{format_money(balance.frozen)} ₽</b>\n"
            f"⏳ Ожидаемый доход: <b>{format_money(balance.pending_income)} ₽</b>",
            reply_markup=keyboard([[("🔄 Обновить", "po_balance"), ("⬅️ Меню", "menu")]]),
        )

    async def show_playerok_chat_carousel(target: Message, user_id: int, index: int) -> None:
        runtime = await require_playerok_runtime(target, user_id)
        if not runtime:
            return
        try:
            page = await asyncio.to_thread(runtime.account.get_chats, count=24)
            chats = list(getattr(page, "chats", []) or [])
        except Exception as exc:
            logger.exception("Не удалось получить чаты Playerok")
            await target.answer(f"❌ Чаты недоступны: {html.escape(clipped(exc, 400))}")
            return
        if not chats:
            await target.answer("Чатов Playerok пока нет.", reply_markup=keyboard([[("⬅️ Меню", "menu")]]))
            return
        index %= len(chats)
        chat = chats[index]
        message = getattr(chat, "last_message", None)
        sender = getattr(message, "user", None)
        author = getattr(sender, "username", None) or "—"
        text = (
            f"💬 <b>{html.escape(clipped(author, 160))}</b>\n"
            f"Чат: <code>{html.escape(str(chat.id))}</code> · непрочитано: <b>{getattr(chat, 'unread_messages_counter', 0)}</b>\n"
            f"Позиция: <b>{index + 1}/{len(chats)}</b>\n\n"
            f"<pre>{html.escape(clipped(getattr(message, 'text', None) or '[изображение / событие]', 1700))}</pre>"
        )
        markup = keyboard([
            [("⬅️", f"po_chat_view:{(index - 1) % len(chats)}"), (f"{index + 1}/{len(chats)}", "noop"), ("➡️", f"po_chat_view:{(index + 1) % len(chats)}")],
            [("📖 Открыть диалог", f"po_chat_full:{chat.id}:{index}")],
            [("↩️ Ответить", f"po_reply:{chat.id}"), ("📷 Фото", f"po_image:{chat.id}")],
            [("✓ Прочитать", f"po_chat_read:{chat.id}"), ("⬅️ Меню", "menu")],
        ])
        try:
            await target.edit_text(text, reply_markup=markup)
        except TelegramBadRequest:
            await target.answer(text, reply_markup=markup)

    @router.callback_query(F.data == "po_chats")
    async def playerok_chats(callback: CallbackQuery) -> None:
        await callback.answer("Загружаю…")
        await show_playerok_chat_carousel(callback.message, callback.from_user.id, 0)

    @router.callback_query(F.data.startswith("po_chat_view:"))
    async def playerok_chat_view(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_playerok_chat_carousel(
            callback.message, callback.from_user.id, int(callback.data.split(":", 1)[1])
        )

    @router.callback_query(F.data.startswith("po_chat_full:"))
    async def playerok_chat_full(callback: CallbackQuery) -> None:
        await callback.answer("Загружаю историю…")
        _, chat_id, raw_index = callback.data.split(":", 2)
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        try:
            messages: list[Any] = []
            cursor = None
            for _ in range(10):  # Защитный предел: до 240 сообщений.
                page = await asyncio.to_thread(
                    runtime.account.get_chat_messages, chat_id, count=24, after_cursor=cursor
                )
                batch = list(getattr(page, "messages", []) or [])
                messages.extend(batch)
                page_info = getattr(page, "page_info", None)
                cursor = getattr(page_info, "end_cursor", None)
                if not batch or not getattr(page_info, "has_next_page", False) or not cursor:
                    break
        except Exception as exc:
            logger.exception("Не удалось загрузить чат Playerok %s", chat_id)
            await callback.message.answer(f"❌ История недоступна: {html.escape(clipped(exc, 400))}")
            return
        lines = [f"💬 <b>Чат Playerok</b> · <code>{html.escape(chat_id)}</code>\n"]
        for item in reversed(messages):
            sender = getattr(item, "user", None)
            author = getattr(sender, "username", None) or "Система"
            own = str(getattr(sender, "id", "")) == str(runtime.account.id)
            prefix = "Вы" if own else author
            lines.append(
                f"<b>{html.escape(clipped(prefix, 100))}</b>\n"
                f"<pre>{html.escape(clipped(getattr(item, 'text', None) or '[изображение / событие]', 1200))}</pre>"
            )
        text = "\n".join(lines)
        for part in [text[i:i + 3500] for i in range(0, len(text), 3500)] or ["Сообщений нет."]:
            await callback.message.answer(part)
        await callback.message.answer(
            "Показано до 240 последних сообщений — это защитный предел для длинных диалогов.",
            reply_markup=keyboard([
                [("↩️ Ответить", f"po_reply:{chat_id}"), ("📷 Фото", f"po_image:{chat_id}")],
                [("⬅️ К чатам", f"po_chat_view:{raw_index}")],
            ]),
        )

    @router.callback_query(F.data.startswith("po_chat_read:"))
    async def playerok_chat_read(callback: CallbackQuery) -> None:
        chat_id = callback.data.split(":", 1)[1]
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        try:
            await asyncio.to_thread(runtime.account.mark_chat_as_read, chat_id)
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI exposes heterogeneous errors.
            await callback.answer(f"Не удалось: {clipped(exc, 120)}", show_alert=True)
            return
        await callback.answer("Чат отмечен прочитанным")

    @router.callback_query(F.data.startswith("po_reply:"))
    async def playerok_reply(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        if not await require_playerok_runtime(callback.message, callback.from_user.id):
            return
        await state.clear()
        await state.set_state(PlayerokChatState.text)
        await state.update_data(playerok_chat_id=callback.data.split(":", 1)[1])
        await callback.message.answer("Введите ответ до 4000 символов или /cancel.")

    @router.message(PlayerokChatState.text, F.text)
    async def playerok_reply_text(message: Message, state: FSMContext) -> None:
        text = message.text.strip()
        if not 1 <= len(text) <= 4000:
            await message.answer("Сообщение должно быть от 1 до 4000 символов.")
            return
        runtime = await require_playerok_runtime(message, message.from_user.id)
        if not runtime:
            await state.clear()
            return
        chat_id = str((await state.get_data()).get("playerok_chat_id") or "")
        if not chat_id:
            await state.clear()
            return
        try:
            await asyncio.to_thread(runtime.account.send_message, chat_id, text)
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI exposes heterogeneous errors.
            await message.answer(f"❌ Playerok не отправил сообщение: {html.escape(clipped(exc, 400))}")
            return
        await state.clear()
        await message.answer(
            "✅ Сообщение отправлено.",
            reply_markup=keyboard([[("✍️ Написать ещё", f"po_reply:{chat_id}"), ("💬 Открыть чат", f"po_chat_full:{chat_id}:0")]]),
        )

    @router.callback_query(F.data.startswith("po_image:"))
    async def playerok_image(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        if not await require_playerok_runtime(callback.message, callback.from_user.id):
            return
        await state.clear()
        await state.set_state(PlayerokChatState.image)
        await state.update_data(playerok_chat_id=callback.data.split(":", 1)[1])
        await callback.message.answer("Отправьте фото или изображение-файл до 20 МБ. Для отмены: /cancel")

    @router.message(PlayerokChatState.image)
    async def playerok_image_send(message: Message, state: FSMContext) -> None:
        runtime = await require_playerok_runtime(message, message.from_user.id)
        if not runtime:
            await state.clear()
            return
        image = await download_telegram_image(message)
        if image is None:
            return
        chat_id = str((await state.get_data()).get("playerok_chat_id") or "")
        try:
            await asyncio.to_thread(runtime.account.send_message, chat_id, None, [image])
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI exposes heterogeneous errors.
            await message.answer(f"❌ Не удалось отправить изображение: {html.escape(clipped(exc, 400))}")
            return
        await state.clear()
        await message.answer("✅ Изображение отправлено.", reply_markup=keyboard([[("💬 Чат", f"po_chat_full:{chat_id}:0")]]))

    async def show_playerok_deals(target: Message, user_id: int) -> None:
        runtime = await require_playerok_runtime(target, user_id)
        if not runtime:
            return
        try:
            page = await asyncio.to_thread(
                runtime.account.get_deals, direction=PlayerokItemDealDirections.OUT, count=24
            )
            deals = list(getattr(page, "deals", []) or [])
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI may fail at the request/parser layer.
            await target.answer(f"❌ Сделки недоступны: {html.escape(clipped(exc, 400))}")
            return
        rows = [[(
            f"{getattr(getattr(deal, 'status', None), 'name', '—')} · {clipped(getattr(getattr(deal, 'item', None), 'name', '—'), 26)}",
            f"po_deal:{deal.id}",
        )] for deal in deals]
        rows.append([("⬅️ Меню", "menu")])
        await target.answer(
            f"📦 <b>Продажи Playerok</b>\n\nПоказано: <b>{len(deals)}</b>.",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data == "po_deals")
    async def playerok_deals(callback: CallbackQuery) -> None:
        await callback.answer("Загружаю…")
        await show_playerok_deals(callback.message, callback.from_user.id)

    async def show_playerok_deal(target: Message, user_id: int, deal_id: str) -> None:
        runtime = await require_playerok_runtime(target, user_id)
        if not runtime:
            return
        try:
            deal = await asyncio.to_thread(runtime.account.get_deal, deal_id)
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI exposes heterogeneous errors.
            await target.answer(f"❌ Сделка недоступна: {html.escape(clipped(exc, 400))}")
            return
        item = getattr(deal, "item", None)
        buyer = getattr(deal, "user", None)
        chat = getattr(deal, "chat", None)
        status = getattr(getattr(deal, "status", None), "name", "—")
        rows = []
        if status in {"PENDING", "PAID"}:
            rows.append([("✅ Отметить выполненным", f"po_deal_sent_ask:{deal_id}")])
        if getattr(chat, "id", None):
            rows.append([("💬 Открыть чат", f"po_chat_full:{chat.id}:0")])
        rows.append([("⬅️ Сделки", "po_deals")])
        await target.answer(
            "📦 <b>Сделка Playerok</b>\n\n"
            f"ID: <code>{html.escape(str(deal.id))}</code>\n"
            f"Статус: <b>{html.escape(status)}</b>\n"
            f"Покупатель: <b>{html.escape(clipped(getattr(buyer, 'username', '—'), 160))}</b>\n"
            f"Объявление: <b>{html.escape(clipped(getattr(item, 'name', '—'), 700))}</b>\n"
            f"Цена: <b>{format_money(getattr(item, 'price', 0))} ₽</b>\n"
            f"Комментарий: <pre>{html.escape(clipped(getattr(deal, 'comment_from_buyer', None) or '—', 1200))}</pre>",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data.startswith("po_deal:"))
    async def playerok_deal(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_playerok_deal(callback.message, callback.from_user.id, callback.data.split(":", 1)[1])

    @router.callback_query(F.data.startswith("po_deal_sent_ask:"))
    async def playerok_deal_sent_ask(callback: CallbackQuery) -> None:
        deal_id = callback.data.split(":", 1)[1]
        await callback.answer()
        await callback.message.answer(
            "Отметить сделку выполненной? Это действие меняет статус сделки на Playerok.",
            reply_markup=keyboard([[("Да, выполнить", f"po_deal_sent:{deal_id}"), ("Отмена", f"po_deal:{deal_id}")]]),
        )

    @router.callback_query(F.data.startswith("po_deal_sent:"))
    async def playerok_deal_sent(callback: CallbackQuery) -> None:
        deal_id = callback.data.split(":", 1)[1]
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not runtime or PlayerokItemDealStatuses is None:
            return
        try:
            await asyncio.to_thread(runtime.account.update_deal, deal_id, PlayerokItemDealStatuses.SENT)
        except Exception as exc:  # noqa: BLE001 - Playerok may reject a status transition.
            await callback.answer(f"Не удалось: {clipped(exc, 120)}", show_alert=True)
            return
        await callback.answer("Сделка отмечена выполненной")
        await show_playerok_deal(callback.message, callback.from_user.id, deal_id)

    async def show_playerok_autoreply(target: Message, user_id: int) -> None:
        row = await db.get_user(user_id)
        await target.answer(
            "🤖 <b>Автоответчик Playerok</b>\n\n"
            f"Рабочее время: <b>{row['playerok_autoreply_work_start']:02d}:00–{row['playerok_autoreply_work_end']:02d}:00</b>\n"
            f"Задержка: <b>{row['playerok_autoreply_delay_seconds']} сек.</b> · повтор: <b>{row['playerok_autoreply_cooldown_minutes']} мин.</b>\n\n"
            f"Текст:\n<pre>{html.escape(clipped(row['playerok_autoreply_text'], 1200))}</pre>",
            reply_markup=keyboard([
                [(f"{bool_icon(row['playerok_autoreply_enabled'])} Включён", "po_toggle:playerok_autoreply_enabled")],
                [("✏️ Текст", "po_ar_text"), ("⌨️ Команды", "po_commands")],
                [("⏱ Задержка", "po_ar_delay"), ("🔁 Интервал", "po_ar_cooldown")],
                [("🕒 Рабочее время", "po_ar_hours")],
                [("⬅️ Меню", "menu")],
            ]),
        )

    @router.callback_query(F.data == "po_autoreply")
    async def playerok_autoreply(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_playerok_autoreply(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "po_ar_text")
    async def playerok_autoreply_text(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await state.set_state(PlayerokAutoReplyState.text)
        await callback.message.answer("Отправьте текст автоответа до 1500 символов или /cancel.")

    @router.message(PlayerokAutoReplyState.text, F.text)
    async def playerok_autoreply_text_save(message: Message, state: FSMContext) -> None:
        text = message.text.strip()
        if not 1 <= len(text) <= 1500:
            await message.answer("Текст должен быть от 1 до 1500 символов.")
            return
        await db.set_playerok_autoreply_text(message.from_user.id, text)
        await state.clear()
        await show_playerok_autoreply(message, message.from_user.id)

    @router.callback_query(F.data.in_({"po_ar_delay", "po_ar_cooldown"}))
    async def playerok_autoreply_number(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        is_delay = callback.data == "po_ar_delay"
        await state.set_state(PlayerokAutoReplyState.delay if is_delay else PlayerokAutoReplyState.cooldown)
        await callback.message.answer(
            "Введите задержку от 0 до 300 секунд." if is_delay else "Введите интервал от 0 до 1440 минут."
        )

    @router.message(PlayerokAutoReplyState.delay, F.text)
    async def playerok_autoreply_delay_save(message: Message, state: FSMContext) -> None:
        value = message.text.strip()
        if not value.isdigit() or not 0 <= int(value) <= 300:
            await message.answer("Введите целое число от 0 до 300.")
            return
        await db.set_integer_setting(message.from_user.id, "playerok_autoreply_delay_seconds", int(value))
        await state.clear()
        await show_playerok_autoreply(message, message.from_user.id)

    @router.message(PlayerokAutoReplyState.cooldown, F.text)
    async def playerok_autoreply_cooldown_save(message: Message, state: FSMContext) -> None:
        value = message.text.strip()
        if not value.isdigit() or not 0 <= int(value) <= 1440:
            await message.answer("Введите целое число от 0 до 1440.")
            return
        await db.set_integer_setting(message.from_user.id, "playerok_autoreply_cooldown_minutes", int(value))
        await state.clear()
        await show_playerok_autoreply(message, message.from_user.id)

    @router.callback_query(F.data == "po_ar_hours")
    async def playerok_autoreply_hours(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await state.set_state(PlayerokAutoReplyState.hours)
        await callback.message.answer("Введите рабочее время в формате <code>9-22</code> или <code>0-24</code>.")

    @router.message(PlayerokAutoReplyState.hours, F.text)
    async def playerok_autoreply_hours_save(message: Message, state: FSMContext) -> None:
        match = re.fullmatch(r"\s*(\d{1,2})\s*[-:]\s*(\d{1,2})\s*", message.text)
        if not match:
            await message.answer("Используйте формат 9-22 или 0-24.")
            return
        start, end = map(int, match.groups())
        if not 0 <= start <= 23 or not 1 <= end <= 24 or start == end:
            await message.answer("Начало: 0–23, окончание: 1–24; значения не должны совпадать.")
            return
        await db.set_integer_setting(message.from_user.id, "playerok_autoreply_work_start", start)
        await db.set_integer_setting(message.from_user.id, "playerok_autoreply_work_end", end)
        await state.clear()
        await show_playerok_autoreply(message, message.from_user.id)

    async def show_playerok_commands(target: Message, user_id: int) -> None:
        items = await db.list_playerok_command_replies(user_id)
        rows = [[(
            f"{'✅' if item['enabled'] else '❌'} {clipped(item['trigger'], 35)}",
            f"po_command:{item['id']}",
        )] for item in items[:50]]
        rows.extend([[("➕ Добавить", "po_command_add")], [("⬅️ Автоответчик", "po_autoreply")]])
        await target.answer(
            "⌨️ <b>Команды Playerok</b>\n\n"
            "Ответ отправляется, когда сообщение покупателя полностью совпадает с командой без учёта регистра.",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data == "po_commands")
    async def playerok_commands(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_playerok_commands(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "po_command_add")
    async def playerok_command_add(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await state.set_state(PlayerokCommandState.trigger)
        await callback.message.answer("Отправьте команду до 100 символов, например <code>#status</code>.")

    @router.message(PlayerokCommandState.trigger, F.text)
    async def playerok_command_trigger(message: Message, state: FSMContext) -> None:
        trigger = message.text.casefold().strip()
        if not 1 <= len(trigger) <= 100 or "\n" in trigger:
            await message.answer("Команда должна быть одной строкой от 1 до 100 символов.")
            return
        await state.update_data(playerok_command_trigger=trigger)
        await state.set_state(PlayerokCommandState.response)
        await message.answer("Теперь отправьте ответ до 3000 символов.")

    @router.message(PlayerokCommandState.response, F.text)
    async def playerok_command_response(message: Message, state: FSMContext) -> None:
        response = message.text.strip()
        trigger = (await state.get_data()).get("playerok_command_trigger")
        if not trigger or not 1 <= len(response) <= 3000:
            await message.answer("Ответ должен быть от 1 до 3000 символов.")
            return
        item = await db.save_playerok_command_reply(message.from_user.id, trigger, response)
        await state.clear()
        await show_playerok_command(message, message.from_user.id, int(item["id"]))

    async def show_playerok_command(target: Message, user_id: int, reply_id: int) -> None:
        item = await db.get_playerok_command_reply(user_id, reply_id)
        if not item:
            await target.answer("Команда не найдена.")
            return
        await target.answer(
            f"⌨️ <b>{html.escape(item['trigger'])}</b>\n\n"
            f"Состояние: {bool_icon(item['enabled'])}\n\n<pre>{html.escape(clipped(item['response'], 2200))}</pre>",
            reply_markup=keyboard([
                [("Выключить" if item["enabled"] else "Включить", f"po_command_toggle:{reply_id}")],
                [("🗑 Удалить", f"po_command_delete_ask:{reply_id}")],
                [("⬅️ Команды", "po_commands")],
            ]),
        )

    @router.callback_query(F.data.startswith("po_command:"))
    async def playerok_command(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_playerok_command(callback.message, callback.from_user.id, int(callback.data.split(":", 1)[1]))

    @router.callback_query(F.data.startswith("po_command_toggle:"))
    async def playerok_command_toggle(callback: CallbackQuery) -> None:
        reply_id = int(callback.data.split(":", 1)[1])
        await db.toggle_playerok_command_reply(callback.from_user.id, reply_id)
        await callback.answer("Сохранено")
        await show_playerok_command(callback.message, callback.from_user.id, reply_id)

    @router.callback_query(F.data.startswith("po_command_delete_ask:"))
    async def playerok_command_delete_ask(callback: CallbackQuery) -> None:
        reply_id = int(callback.data.split(":", 1)[1])
        await callback.answer()
        await callback.message.answer(
            "Удалить команду без возможности восстановления?",
            reply_markup=keyboard([[("Да, удалить", f"po_command_delete:{reply_id}"), ("Отмена", f"po_command:{reply_id}")]]),
        )

    @router.callback_query(F.data.startswith("po_command_delete:"))
    async def playerok_command_delete(callback: CallbackQuery) -> None:
        reply_id = int(callback.data.split(":", 1)[1])
        await db.delete_playerok_command_reply(callback.from_user.id, reply_id)
        await callback.answer("Команда удалена")
        await show_playerok_commands(callback.message, callback.from_user.id)

    async def show_playerok_delivery(target: Message, user_id: int) -> None:
        runtime = await require_playerok_runtime(target, user_id)
        if not runtime:
            return
        row = await db.get_user(user_id)
        rules = await db.list_playerok_delivery_rules(user_id)
        rows = [[(
            f"{'✅' if rule['enabled'] else '❌'} {clipped(rule['item_title'], 28)} · {len(rule['products'])}",
            f"po_delivery_rule:{rule['id']}",
        )] for rule in rules[:30]]
        rows.extend([
            [("➕ Добавить из объявлений", "po_delivery_add")],
            [(f"{bool_icon(row['playerok_auto_delivery_enabled'])} Автовыдача", "po_toggle:playerok_auto_delivery_enabled")],
            [(f"{bool_icon(row['playerok_auto_confirm_enabled'])} Отмечать выполненным", "po_toggle:playerok_auto_confirm_enabled")],
            [(f"{bool_icon(row['playerok_notify_delivery'])} Уведомлять", "po_toggle:playerok_notify_delivery")],
            [("⬅️ Меню", "menu")],
        ])
        await target.answer(
            "📤 <b>Автовыдача Playerok</b>\n\n"
            "Правило привязано к одному объявлению. В шаблоне используйте <code>$product</code>, "
            "чтобы выдать одну строку запаса. Включение «Отмечать выполненным» переводит сделку в "
            "<code>SENT</code> только после успешной выдачи.",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data == "po_delivery")
    async def playerok_delivery(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_playerok_delivery(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "po_delivery_add")
    async def playerok_delivery_add(callback: CallbackQuery) -> None:
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not runtime or PlayerokItemStatuses is None:
            return
        await callback.answer("Получаю объявления…")
        try:
            page = await asyncio.to_thread(
                runtime.account.get_my_items, statuses=list(PlayerokItemStatuses), count=24
            )
            items = list(getattr(page, "items", []) or [])
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI may fail at the request/parser layer.
            await callback.message.answer(f"❌ Не удалось загрузить объявления: {html.escape(clipped(exc, 400))}")
            return
        rows = [[(clipped(item.name, 38), f"po_delivery_pick:{item.id}")] for item in items]
        rows.append([("⬅️ Автовыдача", "po_delivery")])
        await callback.message.answer("Выберите объявление для автовыдачи:", reply_markup=keyboard(rows))

    @router.callback_query(F.data.startswith("po_delivery_pick:"))
    async def playerok_delivery_pick(callback: CallbackQuery, state: FSMContext) -> None:
        item_id = callback.data.split(":", 1)[1]
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        try:
            item = await asyncio.to_thread(runtime.account.get_item, id=item_id)
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI exposes heterogeneous errors.
            await callback.answer(f"Не удалось: {clipped(exc, 120)}", show_alert=True)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(PlayerokDeliveryState.response)
        await state.update_data(playerok_delivery_item_id=item_id, playerok_delivery_item_title=item.name)
        await callback.message.answer(
            f"Объявление: <b>{html.escape(clipped(item.name, 800))}</b>\n\n"
            "Отправьте шаблон выдачи до 3000 символов. Используйте <code>$product</code> для строк из запаса."
        )

    @router.message(PlayerokDeliveryState.response, F.text)
    async def playerok_delivery_response(message: Message, state: FSMContext) -> None:
        response = message.text.strip()
        data = await state.get_data()
        if not 1 <= len(response) <= 3000:
            await message.answer("Шаблон должен быть от 1 до 3000 символов.")
            return
        rule_id = data.get("playerok_delivery_rule_id")
        if rule_id:
            rule = await db.get_playerok_delivery_rule(message.from_user.id, int(rule_id))
            if not rule:
                await state.clear()
                await message.answer("Правило не найдено.")
                return
            saved = await db.save_playerok_delivery_rule(message.from_user.id, rule["item_id"], rule["item_title"], response)
        else:
            item_id = data.get("playerok_delivery_item_id")
            title = data.get("playerok_delivery_item_title")
            if not item_id or not title:
                await state.clear()
                await message.answer("Сессия настройки истекла.")
                return
            saved = await db.save_playerok_delivery_rule(message.from_user.id, item_id, title, response)
        await state.clear()
        await show_playerok_delivery_rule(message, message.from_user.id, int(saved["id"]))

    async def show_playerok_delivery_rule(target: Message, user_id: int, rule_id: int) -> None:
        rule = await db.get_playerok_delivery_rule(user_id, rule_id)
        if not rule:
            await target.answer("Правило не найдено.")
            return
        stock = list(rule["products"] or [])
        await target.answer(
            f"📦 <b>{html.escape(clipped(rule['item_title'], 900))}</b>\n\n"
            f"ID объявления: <code>{html.escape(rule['item_id'])}</code>\n"
            f"Состояние: {bool_icon(rule['enabled'])} · запас: <b>{len(stock)}</b>\n"
            f"Шаблон:\n<pre>{html.escape(clipped(rule['response'], 1600))}</pre>"
            + (f"\nПервые товары:\n<pre>{html.escape(chr(10).join(stock[:5]))}</pre>" if stock else ""),
            reply_markup=keyboard([
                [("➕ Добавить товары", f"po_delivery_stock:{rule_id}"), ("✏️ Шаблон", f"po_delivery_edit:{rule_id}")],
                [("🧹 Очистить запас", f"po_delivery_clear_ask:{rule_id}")],
                [("Выключить" if rule["enabled"] else "Включить", f"po_delivery_toggle:{rule_id}")],
                [("🗑 Удалить", f"po_delivery_delete_ask:{rule_id}")],
                [("⬅️ Автовыдача", "po_delivery")],
            ]),
        )

    @router.callback_query(F.data.startswith("po_delivery_rule:"))
    async def playerok_delivery_rule(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_playerok_delivery_rule(callback.message, callback.from_user.id, int(callback.data.split(":", 1)[1]))

    @router.callback_query(F.data.startswith("po_delivery_stock:"))
    async def playerok_delivery_stock(callback: CallbackQuery, state: FSMContext) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        if not await db.get_playerok_delivery_rule(callback.from_user.id, rule_id):
            await callback.answer("Правило не найдено", show_alert=True)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(PlayerokDeliveryState.products)
        await state.update_data(playerok_delivery_rule_id=rule_id)
        await callback.message.answer("Отправьте до 500 товаров: один ключ или товар на строку.")

    @router.message(PlayerokDeliveryState.products, F.text)
    async def playerok_delivery_stock_save(message: Message, state: FSMContext) -> None:
        products = [line.strip() for line in message.text.splitlines() if line.strip()]
        if not products or len(products) > 500 or any(len(product) > 1000 for product in products):
            await message.answer("Нужно от 1 до 500 непустых строк до 1000 символов каждая.")
            return
        rule_id = int((await state.get_data()).get("playerok_delivery_rule_id") or 0)
        await db.add_playerok_delivery_products(message.from_user.id, rule_id, products)
        await state.clear()
        await show_playerok_delivery_rule(message, message.from_user.id, rule_id)

    @router.callback_query(F.data.startswith("po_delivery_edit:"))
    async def playerok_delivery_edit(callback: CallbackQuery, state: FSMContext) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        rule = await db.get_playerok_delivery_rule(callback.from_user.id, rule_id)
        if not rule:
            await callback.answer("Правило не найдено", show_alert=True)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(PlayerokDeliveryState.response)
        await state.update_data(playerok_delivery_rule_id=rule_id)
        await callback.message.answer(f"Отправьте новый шаблон. Сейчас:\n<pre>{html.escape(clipped(rule['response'], 1600))}</pre>")

    @router.callback_query(F.data.startswith("po_delivery_toggle:"))
    async def playerok_delivery_toggle(callback: CallbackQuery) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        await db.toggle_playerok_delivery_rule(callback.from_user.id, rule_id)
        await callback.answer("Сохранено")
        await show_playerok_delivery_rule(callback.message, callback.from_user.id, rule_id)

    @router.callback_query(F.data.startswith("po_delivery_clear_ask:"))
    async def playerok_delivery_clear_ask(callback: CallbackQuery) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        await callback.answer()
        await callback.message.answer("Очистить весь запас?", reply_markup=keyboard([[("Да, очистить", f"po_delivery_clear:{rule_id}"), ("Отмена", f"po_delivery_rule:{rule_id}")]]))

    @router.callback_query(F.data.startswith("po_delivery_clear:"))
    async def playerok_delivery_clear(callback: CallbackQuery) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        await db.clear_playerok_delivery_products(callback.from_user.id, rule_id)
        await callback.answer("Запас очищен")
        await show_playerok_delivery_rule(callback.message, callback.from_user.id, rule_id)

    @router.callback_query(F.data.startswith("po_delivery_delete_ask:"))
    async def playerok_delivery_delete_ask(callback: CallbackQuery) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        await callback.answer()
        await callback.message.answer("Удалить правило и запас?", reply_markup=keyboard([[("Да, удалить", f"po_delivery_delete:{rule_id}"), ("Отмена", f"po_delivery_rule:{rule_id}")]]))

    @router.callback_query(F.data.startswith("po_delivery_delete:"))
    async def playerok_delivery_delete(callback: CallbackQuery) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        await db.delete_playerok_delivery_rule(callback.from_user.id, rule_id)
        await callback.answer("Правило удалено")
        await show_playerok_delivery(callback.message, callback.from_user.id)

    async def show_playerok_item_options(target: Message, state: FSMContext, runtime: PlayerokRuntime) -> None:
        data = await state.get_data()
        category = await asyncio.to_thread(runtime.account.get_game_category, id=data["playerok_category_id"])
        options = list(getattr(category, "options", []) or [])[:40]
        selected = set(data.get("playerok_option_ids", []))
        rows = [[(
            f"{'✅' if str(option.id) in selected else '⬜'} {clipped(getattr(option, 'label', option.value), 30)}",
            f"po_new_option:{option.id}",
        )] for option in options]
        rows.append([("Продолжить", "po_new_options_done")])
        await target.answer(
            "Выберите нужные опции категории. Если для объявления опции не требуются — сразу нажмите «Продолжить». "
            "Playerok проверит обязательные ограничения при создании черновика.",
            reply_markup=keyboard(rows),
        )

    async def ask_playerok_item_field(target: Message, state: FSMContext) -> None:
        data = await state.get_data()
        fields = data.get("playerok_item_fields", [])
        index = int(data.get("playerok_item_field_index", 0))
        if index >= len(fields):
            await target.answer(
                "🧾 <b>Проверьте черновик объявления</b>\n\n"
                f"Название: <b>{html.escape(data['playerok_item_name'])}</b>\n"
                f"Цена: <b>{data['playerok_item_price']} ₽</b>\n"
                f"Описание: <pre>{html.escape(clipped(data['playerok_item_description'], 1200))}</pre>\n"
                f"Опций: <b>{len(data.get('playerok_option_ids', []))}</b> · полей: <b>{len(fields)}</b>\n\n"
                "После подтверждения будет создан черновик. Публикация остаётся отдельным действием.",
                reply_markup=keyboard([[("✅ Создать черновик", "po_new_create"), ("Отмена", "po_items")]]),
            )
            return
        field = fields[index]
        await state.set_state(PlayerokItemCreateState.field_value)
        await target.answer(
            f"Поле <b>{html.escape(field['label'])}</b> ({index + 1}/{len(fields)}).\n"
            "Отправьте значение до 1000 символов. Для отмены: /cancel"
        )

    @router.callback_query(F.data == "po_item_create")
    async def playerok_item_create(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        if not await require_playerok_runtime(callback.message, callback.from_user.id):
            return
        await state.clear()
        await state.set_state(PlayerokItemCreateState.game_search)
        await callback.message.answer("Введите название игры или приложения Playerok для поиска.")

    @router.message(PlayerokItemCreateState.game_search, F.text)
    async def playerok_item_game_search(message: Message, state: FSMContext) -> None:
        query = message.text.strip()
        if not 2 <= len(query) <= 100:
            await message.answer("Введите от 2 до 100 символов названия.")
            return
        runtime = await require_playerok_runtime(message, message.from_user.id)
        if not runtime:
            await state.clear()
            return
        try:
            page = await asyncio.to_thread(runtime.account.get_games, name=query, count=24)
            games = list(getattr(page, "games", []) or [])
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI may fail at the request/parser layer.
            await message.answer(f"❌ Не удалось найти игру: {html.escape(clipped(exc, 400))}")
            return
        if not games:
            await message.answer("Ничего не найдено. Попробуйте другое название.")
            return
        await message.answer(
            "Выберите игру или приложение:",
            reply_markup=keyboard([[(clipped(game.name, 48), f"po_new_game:{game.id}")] for game in games]),
        )

    @router.callback_query(F.data.startswith("po_new_game:"))
    async def playerok_item_game_pick(callback: CallbackQuery, state: FSMContext) -> None:
        game_id = callback.data.split(":", 1)[1]
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        try:
            game = await asyncio.to_thread(runtime.account.get_game, id=game_id)
            categories = list(getattr(game, "categories", []) or [])
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI exposes heterogeneous errors.
            await callback.answer(f"Не удалось: {clipped(exc, 120)}", show_alert=True)
            return
        if not categories:
            await callback.answer("У игры нет доступных категорий", show_alert=True)
            return
        await callback.answer()
        await state.update_data(playerok_game_id=game_id)
        await callback.message.answer(
            "Выберите категорию:",
            reply_markup=keyboard([[(clipped(category.name, 48), f"po_new_category:{category.id}")] for category in categories[:40]]),
        )

    @router.callback_query(F.data.startswith("po_new_category:"))
    async def playerok_item_category_pick(callback: CallbackQuery, state: FSMContext) -> None:
        category_id = callback.data.split(":", 1)[1]
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        try:
            page = await asyncio.to_thread(runtime.account.get_game_category_obtaining_types, category_id)
            obtaining_types = list(getattr(page, "obtaining_types", []) or [])
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI exposes heterogeneous errors.
            await callback.answer(f"Не удалось: {clipped(exc, 120)}", show_alert=True)
            return
        if not obtaining_types:
            await callback.answer("Для категории нет способов получения", show_alert=True)
            return
        await callback.answer()
        await state.update_data(playerok_category_id=category_id)
        await callback.message.answer(
            "Выберите способ получения:",
            reply_markup=keyboard([[(clipped(item.name, 48), f"po_new_obtain:{item.id}")] for item in obtaining_types[:40]]),
        )

    @router.callback_query(F.data.startswith("po_new_obtain:"))
    async def playerok_item_obtaining_pick(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.update_data(playerok_obtaining_type_id=callback.data.split(":", 1)[1], playerok_option_ids=[])
        await state.set_state(PlayerokItemCreateState.name)
        await callback.message.answer("Введите название объявления: от 3 до 120 символов.")

    @router.message(PlayerokItemCreateState.name, F.text)
    async def playerok_item_name(message: Message, state: FSMContext) -> None:
        value = message.text.strip()
        if not 3 <= len(value) <= 120:
            await message.answer("Название должно быть от 3 до 120 символов.")
            return
        await state.update_data(playerok_item_name=value)
        await state.set_state(PlayerokItemCreateState.price)
        await message.answer("Введите цену в рублях: целое число от 1 до 10 000 000.")

    @router.message(PlayerokItemCreateState.price, F.text)
    async def playerok_item_price(message: Message, state: FSMContext) -> None:
        value = message.text.strip()
        if not value.isdigit() or not 1 <= int(value) <= 10_000_000:
            await message.answer("Введите целую цену от 1 до 10 000 000.")
            return
        await state.update_data(playerok_item_price=int(value))
        await state.set_state(PlayerokItemCreateState.description)
        await message.answer("Введите описание объявления: от 1 до 3000 символов.")

    @router.message(PlayerokItemCreateState.description, F.text)
    async def playerok_item_description(message: Message, state: FSMContext) -> None:
        value = message.text.strip()
        if not 1 <= len(value) <= 3000:
            await message.answer("Описание должно быть от 1 до 3000 символов.")
            return
        runtime = await require_playerok_runtime(message, message.from_user.id)
        if not runtime:
            await state.clear()
            return
        await state.update_data(playerok_item_description=value)
        try:
            await show_playerok_item_options(message, state, runtime)
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI may fail at the request/parser layer.
            await message.answer(f"❌ Не удалось загрузить опции: {html.escape(clipped(exc, 400))}")

    @router.callback_query(F.data.startswith("po_new_option:"))
    async def playerok_item_option_toggle(callback: CallbackQuery, state: FSMContext) -> None:
        option_id = callback.data.split(":", 1)[1]
        data = await state.get_data()
        selected = set(data.get("playerok_option_ids", []))
        if option_id in selected:
            selected.remove(option_id)
        else:
            selected.add(option_id)
        await state.update_data(playerok_option_ids=list(selected))
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        await callback.answer("Выбрано" if option_id in selected else "Снято")
        await show_playerok_item_options(callback.message, state, runtime)

    @router.callback_query(F.data == "po_new_options_done")
    async def playerok_item_options_done(callback: CallbackQuery, state: FSMContext) -> None:
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        data = await state.get_data()
        try:
            page = await asyncio.to_thread(
                runtime.account.get_game_category_data_fields,
                data["playerok_category_id"],
                data["playerok_obtaining_type_id"],
            )
            fields = [
                {"id": str(field.id), "label": str(field.label)}
                for field in list(getattr(page, "data_fields", []) or [])
                if getattr(field, "required", False)
                and getattr(getattr(field, "type", None), "name", "") == "ITEM_DATA"
            ]
        except Exception as exc:  # noqa: BLE001 - PlayerokAPI may fail at the request/parser layer.
            await callback.answer(f"Не удалось: {clipped(exc, 120)}", show_alert=True)
            return
        await callback.answer()
        await state.update_data(playerok_item_fields=fields, playerok_item_field_index=0, playerok_item_field_values={})
        await ask_playerok_item_field(callback.message, state)

    @router.message(PlayerokItemCreateState.field_value, F.text)
    async def playerok_item_field_value(message: Message, state: FSMContext) -> None:
        value = message.text.strip()
        if not 1 <= len(value) <= 1000:
            await message.answer("Введите значение от 1 до 1000 символов.")
            return
        data = await state.get_data()
        index = int(data.get("playerok_item_field_index", 0))
        fields = data.get("playerok_item_fields", [])
        if index >= len(fields):
            await state.clear()
            return
        values = dict(data.get("playerok_item_field_values", {}))
        values[fields[index]["id"]] = value
        await state.update_data(playerok_item_field_values=values, playerok_item_field_index=index + 1)
        await ask_playerok_item_field(message, state)

    @router.callback_query(F.data == "po_new_create")
    async def playerok_item_create_confirm(callback: CallbackQuery, state: FSMContext) -> None:
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        data = await state.get_data()
        required = {"playerok_category_id", "playerok_obtaining_type_id", "playerok_item_name", "playerok_item_price", "playerok_item_description"}
        if not required <= set(data):
            await callback.answer("Сессия создания истекла", show_alert=True)
            await state.clear()
            return
        await callback.answer("Создаю черновик…")
        try:
            category = await asyncio.to_thread(runtime.account.get_game_category, id=data["playerok_category_id"])
            fields_page = await asyncio.to_thread(
                runtime.account.get_game_category_data_fields,
                data["playerok_category_id"],
                data["playerok_obtaining_type_id"],
            )
            values = data.get("playerok_item_field_values", {})
            fields = []
            for field in list(getattr(fields_page, "data_fields", []) or []):
                if str(field.id) in values:
                    field.value = values[str(field.id)]
                    fields.append(field)
            selected = set(data.get("playerok_option_ids", []))
            options = [option for option in list(getattr(category, "options", []) or []) if str(option.id) in selected]
            item = await asyncio.to_thread(
                runtime.account.create_item,
                data["playerok_category_id"],
                data["playerok_obtaining_type_id"],
                data["playerok_item_name"],
                data["playerok_item_price"],
                data["playerok_item_description"],
                options,
                fields,
            )
        except Exception as exc:
            logger.exception("Playerok: не создан черновик")
            await callback.message.answer(
                "❌ Playerok не создал черновик. Обычно не хватает обязательной опции или поля категории.\n\n"
                f"<code>{html.escape(clipped(exc, 700))}</code>"
            )
            return
        await state.clear()
        await callback.message.answer(
            f"✅ Создан черновик <b>{html.escape(clipped(getattr(item, 'name', data['playerok_item_name']), 700))}</b>\n"
            f"ID: <code>{html.escape(str(item.id))}</code>",
            reply_markup=keyboard([[("📢 Объявления", "po_items"), ("➕ Создать ещё", "po_item_create")]]),
        )

    # ------------------ Выставление лотов FunPay с автопереводом ------------------

    async def translate_text_for_lot(user_id: int, text: str) -> str:
        cleaned = str(text or "").strip()
        if not cleaned:
            return ""
        if not re.search(r"[а-яёА-ЯЁ]", cleaned):
            return cleaned

        # Проверяем пользовательские настройки ИИ-переводчика
        try:
            ai_set = await db.get_lot_ai_settings(user_id)
            base_url = (ai_set.get("api_base_url") or "").strip()
            token_enc = ai_set.get("api_token_enc")
            model_id = (ai_set.get("model_id") or "").strip()

            if base_url and token_enc:
                token = secrets.decrypt(token_enc)
                if token:
                    res = await asyncio.to_thread(
                        call_custom_ai_translate,
                        base_url,
                        token,
                        model_id,
                        cleaned,
                    )
                    if res and res.strip() and not re.search(r"[а-яёА-ЯЁ]", res):
                        return res.strip()
        except Exception as exc:
            logger.warning("Ошибка перевода через кастомную модель ИИ: %s", exc)

        # Fallback на системный быстрый перевод
        return await asyncio.to_thread(translate_to_en, cleaned)

    async def show_funpay_lot_ai_settings(target: Message, user_id: int) -> None:
        settings = await db.get_lot_ai_settings(user_id)
        base_url = settings.get("api_base_url") or "не задан (по умолчанию Google Translate)"
        has_token = bool(settings.get("api_token_enc"))
        model_id = settings.get("model_id") or "авто (gpt-4o-mini / haiku)"

        text = (
            "🤖 <b>Настройки ИИ-переводчика для лотов FunPay</b>\n\n"
            f"🌐 <b>Base URL:</b> <code>{html.escape(str(base_url))}</code>\n"
            f"🔑 <b>API-токен:</b> <code>{'••••••••' if has_token else 'не задан'}</code>\n"
            f"🧠 <b>ID модели:</b> <code>{html.escape(str(model_id))}</code>\n\n"
            "<i>Поддерживаются как OpenAI-совместимые API (Emerald, Groq, Together, OpenRouter), так и официальный Anthropic. "
            "Если параметры не заданы, используется автоматический Google Translate.</i>"
        )
        markup = keyboard([
            [("🌐 Изменить Base URL", "fp_lot_ai_set:base")],
            [("🔑 Изменить API-токен", "fp_lot_ai_set:token")],
            [("🧠 Изменить ID модели", "fp_lot_ai_set:model")],
            [("➕ Выставить лот", "fp_lot_create"), ("⬅️ Меню", "menu")],
        ])
        await target.answer(text, reply_markup=markup)

    @router.callback_query(F.data == "fp_lot_ai_settings")
    async def funpay_lot_ai_settings_menu(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await show_funpay_lot_ai_settings(callback.message, callback.from_user.id)

    @router.callback_query(F.data.startswith("fp_lot_ai_set:"))
    async def funpay_lot_ai_setting_pick(callback: CallbackQuery, state: FSMContext) -> None:
        key = callback.data.split(":", 1)[1]
        await callback.answer()
        if key == "base":
            await state.set_state(FunPayLotCreateState.ai_base_url)
            await callback.message.answer(
                "🌐 <b>Введите Base URL API:</b>\n\n"
                "Например:\n"
                "• <code>https://api.openai.com/v1</code>\n"
                "• <code>https://api.anthropic.com</code>\n"
                "• <code>https://emeraldai.beer/v1</code>"
            )
        elif key == "token":
            await state.set_state(FunPayLotCreateState.ai_token)
            await callback.message.answer(
                "🔑 <b>Введите API-токен:</b>\n"
                "<i>(Токен будет сохранён в зашифрованном виде)</i>"
            )
        elif key == "model":
            await state.set_state(FunPayLotCreateState.ai_model)
            await callback.message.answer(
                "🧠 <b>Введите ID модели:</b>\n\n"
                "Например: <code>gpt-4o-mini</code>, <code>claude-3-5-haiku-20241022</code>, <code>meta-llama/llama-3.3-70b-instruct</code>"
            )

    @router.message(FunPayLotCreateState.ai_base_url, F.text)
    async def funpay_lot_ai_base_url_save(message: Message, state: FSMContext) -> None:
        val = message.text.strip()
        await db.set_lot_ai_setting(message.from_user.id, "api_base_url", val)
        await state.clear()
        await message.answer("✅ Base URL успешно сохранён!")
        await show_funpay_lot_ai_settings(message, message.from_user.id)

    @router.message(FunPayLotCreateState.ai_token, F.text)
    async def funpay_lot_ai_token_save(message: Message, state: FSMContext) -> None:
        val = message.text.strip()
        enc = secrets.encrypt(val)
        await db.set_lot_ai_setting(message.from_user.id, "api_token_enc", enc)
        await state.clear()
        try:
            await message.delete()
        except Exception:
            pass
        await message.answer("✅ API-токен успешно зашифрован и сохранён!")
        await show_funpay_lot_ai_settings(message, message.from_user.id)

    @router.message(FunPayLotCreateState.ai_model, F.text)
    async def funpay_lot_ai_model_save(message: Message, state: FSMContext) -> None:
        val = message.text.strip()
        await db.set_lot_ai_setting(message.from_user.id, "model_id", val)
        await state.clear()
        await message.answer("✅ ID модели успешно сохранён!")
        await show_funpay_lot_ai_settings(message, message.from_user.id)

    def funpay_payload_inputs(form: dict, chosen: dict) -> dict:
        """Оставляем только поля формы: скрытые дефолты добавит build_lot_payload."""
        editable = {item["name"] for item in form.get("params", [])}
        editable.update(name for name, field in form["controls"].items() if field["kind"] != "hidden")
        return {name: value for name, value in (chosen or {}).items() if name in editable}

    def lot_fields_queue(form: dict) -> list[dict]:
        """Use only controls actually present in the seller's editor."""
        fields = list(form["params"])
        controls = form["controls"]
        order = [
            "fields[summary][ru]", "fields[desc][ru]", "price", "amount",
            "fields[payment_msg][ru]", "auto_delivery", "secrets",
            "deactivate_after_sale", "active", "fields[images]",
        ]
        for name in order:
            if name in controls and controls[name]["kind"] != "hidden":
                fields.append(dict(controls[name]))
        return fields

    async def ask_next_funpay_param(target: Message, state: FSMContext, page: int = 0) -> None:
        data = await state.get_data()
        fields = data.get("fp_params", [])
        idx = int(data.get("fp_param_index", 0))
        if idx >= len(fields):
            if data.get("fp_edit_return"):
                await state.update_data(fp_edit_return=False)
                await show_funpay_lot_preview(target, state)
            else:
                await prepare_funpay_translation(target, state)
            return
        field = fields[idx]
        name = field["name"]
        if name == "secrets" and not data.get("fp_chosen_params", {}).get("auto_delivery"):
            await state.update_data(fp_param_index=idx + 1)
            await ask_next_funpay_param(target, state)
            return
        label = html.escape(lot_field_label(field))
        rows = []
        value = data.get("fp_chosen_params", {}).get(name, field.get("selected"))
        options = field.get("options", [])
        if options:
            await state.set_state(FunPayLotCreateState.param_pick)
            page = max(0, min(page, (len(options)-1)//12))
            multiple = field.get("multiple", False)
            for oi in range(page*12, min((page+1)*12, len(options))):
                opt = options[oi]
                selected = opt["value"] in (value or []) if multiple else opt["value"] == value
                caption = ("✓ " if selected else "") + opt["label"]
                rows.append([(clipped(caption, 60), f"fp_new_pval:{idx}:{oi}")])
            nav = []
            if page: nav.append(("◀️", f"fp_new_ppage:{idx}:{page-1}"))
            if (page+1)*12 < len(options): nav.append(("▶️", f"fp_new_ppage:{idx}:{page+1}"))
            if nav: rows.append(nav)
            if multiple: rows.append([("Готово", f"fp_new_pdone:{idx}")])
            hint = "Выберите несколько вариантов и нажмите «Готово»." if multiple else "Выберите один из вариантов FunPay кнопкой ниже."
        elif name == "fields[images]":
            await state.set_state(FunPayLotCreateState.field_value)
            hint = "Пришлите фото. Можно добавить несколько изображений, затем нажмите «Готово»."
            rows.append([("Готово", f"fp_new_pdone:{idx}")])
        else:
            await state.set_state(FunPayLotCreateState.field_value)
            hint = "Введите значение текстом." if field.get("kind") != "number" else "Введите число."
            if field.get("help"): hint += "\n" + html.escape(str(field["help"]))
            constraints = field.get("constraints", {})
            if constraints: hint += "\n" + html.escape(" · ".join(f"{k}: {v}" for k,v in constraints.items()))
            if name == "secrets": hint = "Товары для автовыдачи: один товар на строку. Эти данные не показываются в предпросмотре."
        if value not in (None, "", []):
            rows.append([("Оставить текущее", f"fp_new_pkeep:{idx}")])
        if not field.get("required"):
            rows.append([("Пропустить / очистить", f"fp_new_pskip:{idx}")])
        if idx: rows.append([("⬅️ Предыдущее поле", f"fp_new_pback:{idx}")])
        rows.append([("❌ Отмена", "menu")])
        await target.answer(
            f"<b>Поле {idx+1} из {len(fields)}: {label}</b>\n"
            + ("Обязательное. " if field.get("required") else "Необязательное. ") + hint,
            reply_markup=keyboard(rows),
        )

    async def save_funpay_field(target: Message, state: FSMContext, field: dict, value: Any) -> None:
        data = await state.get_data()
        try:
            if field["name"] == "fields[images]":
                normalized = str(value or "")
            else:
                normalized = validate_field(field, value)
        except FormError as exc:
            await target.answer(html.escape(str(exc)))
            return
        chosen = dict(data.get("fp_chosen_params", {}))
        chosen[field["name"]] = normalized if normalized is not None else ""
        errors = dict(data.get("fp_translation_errors", {}))
        errors.pop(field["name"], None)
        await state.update_data(fp_chosen_params=chosen, fp_param_index=int(data["fp_param_index"])+1,
                                fp_translation_errors=errors)
        if data.get("fp_edit_one"):
            await state.update_data(fp_edit_one=False, fp_edit_return=False)
            if field["name"] in LOT_TEXT_PAIRS:
                await prepare_funpay_translation(target, state)
            else:
                await show_funpay_lot_preview(target, state)
            return
        await ask_next_funpay_param(target, state)

    async def prepare_funpay_translation(target: Message, state: FSMContext, force: bool = False) -> None:
        data = await state.get_data()
        chosen = dict(data.get("fp_chosen_params", {}))
        controls = data.get("fp_form", {}).get("controls", {})
        errors = {}
        sources = dict(data.get("fp_translation_sources", {}))
        for ru, en in LOT_TEXT_PAIRS.items():
            if en not in controls or controls.get(ru, {}).get("kind") not in {"text", "textarea"}:
                continue
            source = str(chosen.get(ru) or "")
            unchanged = sources.get(ru) == source
            if not force and unchanged and chosen.get(en):
                continue
            try:
                translated = await translate_text_for_lot(target.chat.id, source)
                chosen[en] = validate_field(controls[en], translated)
            except (TranslationError, ValueError) as exc:
                if not unchanged:
                    chosen[en] = ""
                errors[en] = f"{controls[en]['label']} (EN): {exc}"
            sources[ru] = source
        await state.update_data(fp_chosen_params=chosen, fp_translation_sources=sources, fp_translation_errors=errors)
        await show_funpay_lot_preview(target, state)

    def lot_field_label(field: dict) -> str:
        name = field["name"]
        if name in LOT_TEXT_PAIRS:
            return f"{field['label']} (RU)"
        if name in LOT_TEXT_PAIRS.values():
            return f"{field['label']} (EN)"
        return field["label"]

    async def send_lot_preview(target: Message, state: FSMContext, text: str, **kwargs) -> None:
        sent = await target.answer(text, **kwargs)
        data = await state.get_data()
        ids = data.get("fp_preview_ids", [])
        if sent.message_id not in ids:
            await state.update_data(fp_preview_ids=[*ids, sent.message_id])

    async def delete_lot_previews(target: Message, ids: list[int]) -> None:
        # Only messages sent by this draft, including older previews after edits.
        for start in range(0, len(ids), 100):
            batch = ids[start:start + 100]
            try:
                await target.bot.delete_messages(chat_id=target.chat.id, message_ids=batch)
            except TelegramBadRequest:
                for message_id in batch:
                    try:
                        await target.bot.delete_message(chat_id=target.chat.id, message_id=message_id)
                    except Exception:
                        logger.debug("Не удалось удалить сообщение предпросмотра %s", message_id)
            except Exception:
                logger.warning("Не удалось удалить предпросмотр лота", exc_info=True)

    async def show_funpay_lot_preview(target: Message, state: FSMContext) -> None:
        await state.set_state(FunPayLotCreateState.preview)
        data = await state.get_data()
        chosen = data.get("fp_chosen_params", {})
        form = data.get("fp_form", {})
        await send_lot_preview(target, state,
            f"<b>Предпросмотр лота · {html.escape(data.get('fp_subcat_name', ''))}</b>\n"
            "Проверьте поля и обе языковые версии перед публикацией."
        )
        fields = list(form.get("params", [])) + list(form.get("controls", {}).values())
        seen = set()
        for field in fields:
            name = field["name"]
            if name in seen: continue
            seen.add(name)
            value = chosen.get(name, form.get("defaults", {}).get(name, ""))
            if name == "secrets": value = f"Товаров: {len(str(value or '').splitlines())}"
            if isinstance(value, list): values = value
            else: values = [value]
            labels = {opt['value']: opt['label'] for opt in field.get('options', [])}
            text = ", ".join(str(labels.get(v, v)) for v in values if v is not None) or "—"
            # Escape after splitting: each Telegram message stays under 4096 chars.
            for chunk in (text[i:i+900] for i in range(0, len(text), 900)):
                await send_lot_preview(target, state, f"<b>{html.escape(lot_field_label(field))}</b>\n{html.escape(chunk)}")
        errors = data.get("fp_translation_errors", {})
        if errors:
            await send_lot_preview(target, state, "⚠️ Перевод требует проверки:\n" + html.escape("\n".join(errors.values())[:900]))
        rows = [[("✏️ Изменить поле", "fp_new_fields"), ("🌐 Повторить перевод", "fp_new_translate")],
                [("🚀 Опубликовать лот", "fp_new_publish")], [("❌ Отмена", "menu")]]
        await send_lot_preview(target, state, "Публикация отправит лот на FunPay.", reply_markup=keyboard(rows))

    LOT_CATALOG_PAGE_SIZE = 12

    def lot_menu_page(items, page, label, action, callback_prefix):
        total = max(1, (len(items) + LOT_CATALOG_PAGE_SIZE - 1) // LOT_CATALOG_PAGE_SIZE)
        page = min(max(0, page), total - 1)
        offset = page * LOT_CATALOG_PAGE_SIZE
        rows = [[(clipped(label(item), 52), action(item))]
                for item in items[offset:offset + LOT_CATALOG_PAGE_SIZE]]
        nav = []
        if page > 0:
            nav.append(("← Назад", f"{callback_prefix}:{page - 1}"))
        if page + 1 < total:
            nav.append(("Дальше →", f"{callback_prefix}:{page + 1}"))
        if nav:
            rows.append(nav)
        return rows, f"{page + 1} / {total}"

    def lot_common_sections(account, category):
        sections = category.get_subcategories() or [
            section for section in getattr(account, "subcategories", [])
            if getattr(section.category, "id", None) == category.id
        ]
        return [section for section in sections if section.type is types.SubCategoryTypes.COMMON]

    async def show_lot_games(callback, state, page=0, edit=False):
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        await state.set_state(FunPayLotCreateState.game_search)
        account = runtime.account
        games = sorted((category for category in account.categories if lot_common_sections(account, category)),
                       key=lambda category: (category.name.casefold(), category.id))
        rows, position = lot_menu_page(games, page, lambda item: item.name,
                                      lambda item: f"fp_new_cat:{item.id}", "fp_new_games")
        rows.append([("❌ Отмена", "menu")])
        message = (f"➕ <b>Создание лота · категории · {position}</b>\n\n"
                   "Выберите игру или сервис из списка. Можно листать страницы или искать по названию.")
        if not games:
            message = "Каталог пока не загрузился. Введите название игры или сервиса для поиска."
        send = callback.message.edit_text if edit else callback.message.answer
        await send(message, reply_markup=keyboard(rows))

    @router.callback_query(F.data.startswith("fp_new_games:"))
    async def funpay_lot_games_page(callback: CallbackQuery, state: FSMContext) -> None:
        match = re.fullmatch(r"fp_new_games:(\d{1,6})", callback.data)
        if not match:
            return await callback.answer("Неверная страница.", show_alert=True)
        await callback.answer()
        await show_lot_games(callback, state, int(match[1]), edit=True)

    @router.callback_query(F.data == "fp_lot_create")
    async def funpay_lot_create_start(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await show_lot_games(callback, state)

    @router.message(FunPayLotCreateState.game_search, F.text)
    async def funpay_lot_game_search(message: Message, state: FSMContext) -> None:
        query = message.text.strip().casefold()
        if len(query) < 2:
            await message.answer("Введите минимум 2 символа для поиска.")
            return
        runtime = await require_runtime(message, message.from_user.id)
        if not runtime:
            await state.clear()
            return

        # 1. Сначала ищем по локальному кэшу категорий аккаунта
        categories = getattr(runtime.account, "categories", []) or []
        matches = [cat for cat in categories if query in str(getattr(cat, "name", "")).casefold()]

        # 2. Если в локальном кэше мало или нет, парсим живой каталог FunPay с главной страницы
        live_cats = []
        try:
            from ready_plugins.AIMarketRadar import _load_categories_sync
            parsed_live = await asyncio.to_thread(_load_categories_sync)
            for c in parsed_live:
                if query in c["name"].casefold() or query in c["game"].casefold() or query in c["sub"].casefold():
                    live_cats.append(c)
        except Exception as exc:
            logger.warning("Не удалось спарсить живой каталог FunPay: %s", exc)

        if not matches and not live_cats:
            await message.answer("❌ Категория не найдена на FunPay. Попробуйте написать по-другому (например, часть названия игры):")
            return

        rows = []
        seen_ids = set()

        # Добавляем разделы из живого парсинга главной страницы FunPay
        for lc in live_cats[:20]:
            cid = lc["id"]
            if cid not in seen_ids:
                seen_ids.add(cid)
                rows.append([(clipped(lc["name"], 42), f"fp_new_sub:{cid}")])

        # Добавляем категории аккаунта
        for cat in matches[:15]:
            if getattr(cat, "id", None) not in seen_ids:
                seen_ids.add(cat.id)
                rows.append([(clipped(f"🎮 {cat.name}", 42), f"fp_new_cat:{cat.id}")])

        rows.append([("Все категории", "fp_new_games:0"), ("❌ Отмена", "menu")])

        await message.answer(
            f"🔍 <b>Найдено разделов на FunPay по запросу «{html.escape(query)}»:</b>\n"
            "Выберите подходящий раздел для выставления лота:",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data.startswith("fp_new_cat:"))
    async def funpay_lot_cat_pick(callback: CallbackQuery, state: FSMContext) -> None:
        await show_lot_sections(callback, state, callback.data.removeprefix("fp_new_cat:"), 0)

    @router.callback_query(F.data.startswith("fp_new_sections:"))
    async def funpay_lot_sections_page(callback: CallbackQuery, state: FSMContext) -> None:
        match = re.fullmatch(r"fp_new_sections:(\d{1,18}):(\d{1,6})", callback.data)
        if not match:
            return await callback.answer("Неверная страница.", show_alert=True)
        await show_lot_sections(callback, state, match[1], int(match[2]))

    async def show_lot_sections(callback, state, category_id, page):
        if not re.fullmatch(r"\d{1,18}", category_id):
            return await callback.answer("Неверная категория.", show_alert=True)
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        cat_id = int(category_id)
        category = runtime.account.get_category(cat_id)
        sections = lot_common_sections(runtime.account, category) if category else []
        if not sections:
            return await callback.answer("Нет доступных разделов для лотов.", show_alert=True)
        await callback.answer()
        await state.update_data(fp_cat_id=cat_id, fp_cat_name=str(category.name))
        await state.set_state(FunPayLotCreateState.game_search)
        rows, position = lot_menu_page(sections, page, lambda item: item.name,
                                      lambda item: f"fp_new_sub:{item.id}", f"fp_new_sections:{cat_id}")
        rows.append([("Все категории", "fp_new_games:0"), ("❌ Отмена", "menu")])
        await callback.message.edit_text(
            f"📁 <b>{html.escape(str(category.name))} · {position}</b>\n\nВыберите раздел для лота:",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data.startswith("fp_new_sub:"))
    async def funpay_lot_sub_pick(callback: CallbackQuery, state: FSMContext) -> None:
        sub_id_raw = callback.data.split(":", 1)[1]
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        sub_id = int(sub_id_raw)
        subcat = runtime.account.get_subcategory(types.SubCategoryTypes.COMMON, sub_id)
        sub_name = str(subcat.name if subcat else f"Раздел {sub_id}")
        await callback.answer("Загружаю форму раздела…")

        loading_msg = await callback.message.answer(
            f"⏳ <i>Загружаю форму для раздела «{html.escape(sub_name)}»…</i>"
        )

        # Новая форма: сначала пустой редактор подкатегории, затем вариант с offer=0.
        form = None
        last_error: Exception | None = None
        for query in (f"node={sub_id}", f"offer=0&node={sub_id}"):
            try:
                response = await asyncio.to_thread(
                    runtime.account.method, "get", f"lots/offerEdit?{query}", {}, {}, raise_not_200=True,
                )
                form = parse_lot_form(response.content.decode("utf-8", errors="replace"), for_creation=True)
                if form.get("unsupported"):
                    raise FormError("unsupported")
                break
            except Exception as exc:
                last_error, form = exc, None
        try:
            if form is None:
                raise last_error or FormError("редактор лота недоступен")
            if form.get("unsupported"):
                labels = ", ".join(item["label"] for item in form["unsupported"])
                raise FormError(f"Форма содержит неподдерживаемые поля: {labels}. Откройте редактор FunPay для этой категории.")
        except Exception as exc:
            logger.warning("Не удалось загрузить форму лота: %s", exc)
            await callback.message.answer(
                "Не удалось загрузить полную форму FunPay. Черновик не изменён.\n" + html.escape(str(exc)[:700]),
                reply_markup=keyboard([[("Повторить", f"fp_new_sub:{sub_id}"), ("Отмена", "menu")]]),
            )
            return
        finally:
            try: await loading_msg.delete()
            except Exception: pass
        fields = lot_fields_queue(form)
        defaults = dict(form["defaults"])
        # English is derived after the Russian fields have been completed.
        await state.update_data(
            fp_subcat_id=sub_id, fp_subcat_name=sub_name,
            fp_form=form, fp_params=fields, fp_param_index=0,
            fp_chosen_params=defaults, fp_translation_errors={}, fp_translation_sources={},
            fp_edit_return=False, fp_nonce=os.urandom(4).hex(),
        )
        await ask_next_funpay_param(callback.message, state)

    @router.callback_query(F.data.startswith("fp_new_ppage:"))
    async def funpay_lot_param_page(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        data = await state.get_data()
        try:
            _, idx, page = callback.data.split(":")
            if int(idx) != data.get("fp_param_index"): return
            await ask_next_funpay_param(callback.message, state, int(page))
        except (ValueError, KeyError): return

    @router.callback_query(F.data.startswith("fp_new_pval:"))
    async def funpay_lot_param_picked(callback: CallbackQuery, state: FSMContext) -> None:
        data = await state.get_data()
        try:
            _, idx_raw, oi = callback.data.split(":")
            idx = int(idx_raw)
            if idx != data.get("fp_param_index") or await state.get_state() != FunPayLotCreateState.param_pick.state:
                raise ValueError("Кнопка устарела")
            field = data["fp_params"][idx]
            value = choose_value(field, int(oi))
        except (ValueError, KeyError, IndexError) as exc:
            await callback.answer(str(exc)[:180], show_alert=True)
            return
        await callback.answer()
        if field.get("multiple"):
            chosen = dict(data.get("fp_chosen_params", {}))
            selected = list(chosen.get(field["name"]) or [])
            if value in selected: selected.remove(value)
            else: selected.append(value)
            chosen[field["name"]] = selected
            await state.update_data(fp_chosen_params=chosen)
            await ask_next_funpay_param(callback.message, state, int(oi)//12)
        else:
            await save_funpay_field(callback.message, state, field, value)

    @router.callback_query(F.data.startswith("fp_new_pkeep:") | F.data.startswith("fp_new_pskip:") | F.data.startswith("fp_new_pdone:") | F.data.startswith("fp_new_pback:"))
    async def funpay_lot_param_action(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        data = await state.get_data()
        try:
            action, idx_raw = callback.data.split(":")
            idx = int(idx_raw)
            if idx != data.get("fp_param_index"): return
            field = data["fp_params"][idx]
        except (ValueError, KeyError, IndexError): return
        if action == "fp_new_pback":
            await state.update_data(fp_param_index=max(0, idx-1))
            await ask_next_funpay_param(callback.message, state)
            return
        value = data.get("fp_chosen_params", {}).get(field["name"], field.get("selected"))
        if action == "fp_new_pskip":
            if field.get("required"): return
            value = [] if field.get("multiple") else ""
        await save_funpay_field(callback.message, state, field, value)

    @router.message(FunPayLotCreateState.param_pick)
    async def funpay_lot_choice_text(message: Message, state: FSMContext) -> None:
        await message.answer("Для этого поля FunPay принимает только готовые варианты. Выберите значение кнопкой.")

    @router.message(FunPayLotCreateState.field_value, F.photo)
    async def funpay_lot_image(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        field = data["fp_params"][data["fp_param_index"]]
        if field["name"] != "fields[images]":
            await message.answer("Для этого поля нужен текст.")
            return
        runtime = await require_runtime(message, message.from_user.id)
        if not runtime: return
        chosen = dict(data.get("fp_chosen_params", {}))
        ids = [v for v in str(chosen.get("fields[images]") or "").split(",") if v]
        if len(ids) >= 10:
            await message.answer("Уже добавлено 10 изображений. Нажмите «Готово».")
            return
        image = BytesIO()
        try:
            await message.bot.download(message.photo[-1], destination=image)
            image.seek(0)
            image_id = await asyncio.to_thread(runtime.account.upload_image, image, "offer")
        except Exception as exc:
            await message.answer("Фото не загружено: " + html.escape(str(exc)[:400]))
            return
        ids.append(str(image_id))
        chosen["fields[images]"] = ",".join(ids)
        await state.update_data(fp_chosen_params=chosen)
        await message.answer(f"Фото добавлено. Всего: {len(ids)}. Пришлите следующее или нажмите «Готово».")

    @router.message(FunPayLotCreateState.field_value, F.text)
    async def funpay_lot_field_value_handler(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        idx = int(data.get("fp_param_index", 0))
        fields = data.get("fp_params", [])
        if idx >= len(fields): return
        field = fields[idx]
        if field["name"] == "fields[images]":
            await message.answer("Пришлите фото или нажмите «Готово».")
            return
        await save_funpay_field(message, state, field, message.text.strip())

    @router.callback_query(F.data == "fp_new_fields")
    async def funpay_lot_edit_fields(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        data = await state.get_data()
        form = data.get("fp_form", {})
        fields = lot_fields_queue(form)
        fields += [dict(meta) for name, meta in form.get("controls", {}).items() if name.endswith("[en]")]
        await state.update_data(fp_params=fields)
        rows = [[(clipped(lot_field_label(f), 60), f"fp_new_edit:{i}")] for i,f in enumerate(fields)]
        rows.append([("Назад к предпросмотру", "fp_new_preview")])
        await send_lot_preview(callback.message, state, "Выберите поле для изменения:", reply_markup=keyboard(rows))

    @router.callback_query(F.data.startswith("fp_new_edit:"))
    async def funpay_lot_edit_pick(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        data = await state.get_data()
        try: idx = int(callback.data.split(":")[1]); field = data["fp_params"][idx]
        except (ValueError, KeyError, IndexError): return
        await state.update_data(fp_param_index=idx, fp_edit_return=True, fp_edit_one=True)
        await ask_next_funpay_param(callback.message, state)

    @router.callback_query(F.data == "fp_new_preview")
    async def funpay_lot_preview_back(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await show_funpay_lot_preview(callback.message, state)

    @router.callback_query(F.data == "fp_new_translate")
    async def funpay_lot_translate_retry(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer("Перевожу…")
        await prepare_funpay_translation(callback.message, state, force=True)

    @router.callback_query(F.data == "fp_new_publish")
    async def funpay_lot_publish(callback: CallbackQuery, state: FSMContext) -> None:
        # One lock per seller, including repeated taps on an old preview.
        lock = funpay_publish_locks.setdefault(callback.from_user.id, asyncio.Lock())
        if lock.locked():
            await callback.answer("Публикация уже выполняется", show_alert=True)
            return
        async with lock:
            if await state.get_state() != FunPayLotCreateState.preview.state:
                await callback.answer("Откройте актуальный предпросмотр", show_alert=True)
                return
            runtime = await require_runtime(callback.message, callback.from_user.id)
            if not runtime: return
            data = await state.get_data()
            subcat_id = data.get("fp_subcat_id")
            form = data.get("fp_form")
            if not subcat_id or not form:
                await callback.answer("Сессия создания устарела", show_alert=True)
                return
            try:
                payload = validated_publication(form, funpay_payload_inputs(form, data.get("fp_chosen_params", {})))
            except (FormError, InvalidOperation, ValueError) as exc:
                await callback.answer("Проверьте поля лота", show_alert=True)
                await send_lot_preview(callback.message, state, html.escape(str(exc)))
                return
            await callback.answer("Публикую лот…")
            await state.set_state(FunPayLotCreateState.publishing)
            try:
                # Refresh CSRF/hidden values, but don't silently replace a changed category form.
                response = await asyncio.to_thread(
                    runtime.account.method, "get", f"lots/offerEdit?node={int(subcat_id)}", {}, {}, raise_not_200=True,
                )
                fresh = parse_lot_form(response.content.decode("utf-8", errors="replace"), for_creation=True)
                if fresh.get("unsupported"):
                    raise FormError("Форма FunPay изменилась. Откройте создание лота заново.")
                chosen = data.get("fp_chosen_params", {})
                payload = validated_publication(fresh, funpay_payload_inputs(fresh, chosen))
                for ru, en in LOT_TEXT_PAIRS.items():
                    if (chosen.get(en) and payload.get(en) != chosen[en]) or (
                        payload.get(ru) and en in fresh["controls"] and not payload.get(en)
                    ):
                        raise FormError("Изменились языковые поля FunPay. Откройте создание лота заново.")
                payload["node_id"] = str(subcat_id)
                payload["offer_id"] = "0"
                lot_fields = types.LotFields(0, payload)
                await asyncio.to_thread(runtime.account.save_lot, lot_fields)
            except Exception as exc:
                logger.exception("Ошибка публикации лота на FunPay")
                await state.set_state(FunPayLotCreateState.preview)
                await send_lot_preview(callback.message, state,
                    "Не удалось подтвердить публикацию. Черновик сохранён.\n"
                    + html.escape(str(exc)[:900])
                    + "\nЕсли запрос прервался, проверьте «Мои лоты» перед повторной отправкой.",
                    reply_markup=keyboard([[("К предпросмотру", "fp_new_preview")]]),
                )
                return
            await state.clear()
            await delete_lot_previews(callback.message, data.get("fp_preview_ids", []))
            await callback.message.answer(
                "✅ Лот сохранён на FunPay. Русские и английские поля отправлены вместе с выбранными параметрами.",
                reply_markup=keyboard([[("Выставить ещё", "fp_lot_create"), ("Меню", "menu")]]),
            )

    # -----------------------------------------------------------------------------

    async def show_playerok_items(target: Message, user_id: int) -> None:
        runtime = await require_playerok_runtime(target, user_id)
        if not runtime or PlayerokItemStatuses is None:
            return
        row = await db.get_user(user_id)
        try:
            page = await asyncio.to_thread(
                runtime.account.get_my_items,
                statuses=list(PlayerokItemStatuses),
                count=24,
            )
        except Exception as exc:
            logger.exception("Не удалось получить объявления Playerok")
            await target.answer(f"❌ Объявления недоступны: {html.escape(clipped(exc, 400))}")
            return
        items = list(getattr(page, "items", []) or [])
        statuses = Counter(
            getattr(getattr(item, "status", None), "name", "UNKNOWN") for item in items
        )
        preview = "\n".join(
            f"• <b>{html.escape(clipped(item.name, 55))}</b> — {format_money(item.price)} ₽ "
            f"(<code>{html.escape(getattr(item.status, 'name', '—'))}</code>)"
            for item in items[:10]
        ) or "Объявлений пока нет."
        await target.answer(
            "📢 <b>Объявления Playerok</b>\n\n"
            f"Найдено на первой странице: <b>{len(items)}</b> из <b>{getattr(page, 'total_count', len(items))}</b>\n"
            f"Черновиков: <b>{statuses.get('DRAFT', 0)}</b> · активных: <b>{statuses.get('APPROVED', 0)}</b>\n\n"
            f"{preview}\n\n"
            "Автовыставление каждые 5 минут публикует до 24 черновиков с бесплатным приоритетом. "
            "Создавать универсальные объявления автоматически нельзя: обязательные поля различаются по категориям.",
            reply_markup=keyboard([
                [("🚀 Платное продвижение", "po_promotion")],
                [(f"{bool_icon(row['playerok_auto_publish_enabled'])} Автовыставление", "po_auto_publish_toggle")],
                [("📤 Выставить черновики сейчас", "po_publish_drafts")],
                [("🔄 Обновить", "po_items"), ("⬅️ Меню", "menu")],
            ]),
        )

    @router.callback_query(F.data == "po_items")
    async def playerok_items(callback: CallbackQuery) -> None:
        await callback.answer("Загружаю…")
        await show_playerok_items(callback.message, callback.from_user.id)

    async def load_playerok_promotion_data(
        runtime: PlayerokRuntime, item_id: str
    ) -> tuple[Any, list[Any]]:
        if PlayerokItemStatuses is None:
            raise RuntimeError("PlayerokAPI не загрузил статусы объявлений")
        page = await asyncio.to_thread(
            runtime.account.get_my_items,
            statuses=[PlayerokItemStatuses.APPROVED],
            count=24,
        )
        item = next(
            (
                candidate
                for candidate in list(getattr(page, "items", []) or [])
                if str(candidate.id) == item_id
            ),
            None,
        )
        if not item:
            raise RuntimeError(
                "активное объявление не найдено на первой странице"
            )
        priorities = await asyncio.to_thread(
            runtime.account.get_item_priority_statuses,
            str(item.id),
            int(item.price),
        )
        return item, playerok_paid_priorities(list(priorities or []))

    async def show_playerok_promotion(target: Message, user_id: int) -> None:
        runtime = await require_playerok_runtime(target, user_id)
        if not runtime or PlayerokItemStatuses is None:
            return
        try:
            page = await asyncio.to_thread(
                runtime.account.get_my_items,
                statuses=[PlayerokItemStatuses.APPROVED],
                count=24,
            )
        except Exception as exc:
            logger.exception("Playerok: не загружены объявления для продвижения")
            await target.answer(
                f"❌ Продвижение недоступно: {html.escape(clipped(exc, 500))}"
            )
            return
        items = list(getattr(page, "items", []) or [])
        rows = [
            [(
                f"📢 {clipped(item.name, 31)} · {format_money(item.price)} ₽",
                f"po_promo_item:{item.id}",
            )]
            for item in items
        ]
        rows.append([(
            "⬅️ Объявления",
            "po_items",
        )])
        await target.answer(
            "🚀 <b>Платное продвижение Playerok</b>\n\n"
            "Выберите активное объявление. Деньги не спишутся до отдельного подтверждения.\n\n"
            f"Найдено: <b>{len(items)}</b> из <b>{getattr(page, 'total_count', len(items))}</b>.",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data == "po_promotion")
    async def playerok_promotion(callback: CallbackQuery) -> None:
        await callback.answer("Загружаю…")
        await show_playerok_promotion(callback.message, callback.from_user.id)

    @router.callback_query(F.data.startswith("po_promo_item:"))
    async def playerok_promotion_item(callback: CallbackQuery) -> None:
        item_id = callback.data.split(":", 1)[1]
        runtime = await require_playerok_runtime(
            callback.message, callback.from_user.id
        )
        if not runtime:
            return
        await callback.answer("Загружаю тарифы…")
        try:
            item, priorities = await load_playerok_promotion_data(runtime, item_id)
        except Exception as exc:
            logger.exception("Playerok: не загружены тарифы продвижения")
            await callback.message.answer(
                f"❌ Не удалось загрузить тарифы: {html.escape(clipped(exc, 500))}"
            )
            return
        if not priorities:
            await callback.message.answer(
                "Для этого объявления Playerok не вернул платных тарифов.",
                reply_markup=keyboard([[("⬅️ К объявлениям", "po_promotion")]]),
            )
            return
        rows = [
            [(
                f"💳 {clipped(playerok_priority_label(priority), 52)}",
                f"po_promo_ask:{item.id}:{index}",
            )]
            for index, priority in enumerate(priorities)
        ]
        rows.append([(
            "⬅️ Другое объявление",
            "po_promotion",
        )])
        current_priority = getattr(
            getattr(item, "priority", None), "name", "DEFAULT"
        )
        await callback.message.answer(
            f"📢 <b>{html.escape(clipped(item.name, 900))}</b>\n"
            f"Цена товара: <b>{format_money(item.price)} ₽</b>\n"
            f"Текущий приоритет: <code>{html.escape(str(current_priority))}</code>\n\n"
            "Выберите тариф:",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data.startswith("po_promo_ask:"))
    async def playerok_promotion_ask(callback: CallbackQuery) -> None:
        try:
            _, item_id, raw_index = callback.data.split(":", 2)
            index = int(raw_index)
        except (TypeError, ValueError):
            await callback.answer("Некорректный тариф", show_alert=True)
            return
        runtime = await require_playerok_runtime(
            callback.message, callback.from_user.id
        )
        if not runtime:
            return
        await callback.answer("Проверяю…")
        try:
            item, priorities = await load_playerok_promotion_data(runtime, item_id)
            priority = priorities[index]
            account = await asyncio.to_thread(runtime.account.get)
            balance = account.profile.balance
            available_value = getattr(balance, "available", None)
            if available_value is None:
                available_value = getattr(balance, "value", 0)
            available = float(available_value or 0)
        except Exception as exc:
            logger.exception("Playerok: не подготовлено подтверждение продвижения")
            await callback.message.answer(
                f"❌ Не удалось проверить тариф: {html.escape(clipped(exc, 500))}"
            )
            return
        price = int(priority.price)
        if available < price:
            await callback.message.answer(
                "❌ <b>Недостаточно средств</b>\n\n"
                f"Тариф: <b>{html.escape(playerok_priority_label(priority))}</b>\n"
                f"Доступно: <b>{format_money(available)} ₽</b>",
                reply_markup=keyboard([[("⬅️ К тарифам", f"po_promo_item:{item_id}")]]),
            )
            return
        request = await db.create_playerok_promotion_request(
            callback.from_user.id,
            runtime.account_key,
            str(item.id),
            str(item.name),
            str(priority.id),
            str(priority.name),
            price,
            int(getattr(priority, "period", 0) or 0),
        )
        await callback.message.answer(
            "⚠️ <b>Подтвердите платное продвижение</b>\n\n"
            f"Аккаунт: <b>{html.escape(runtime.account_label)}</b>\n"
            f"Объявление: <b>{html.escape(clipped(item.name, 700))}</b>\n"
            f"Тариф: <b>{html.escape(playerok_priority_label(priority))}</b>\n"
            f"Баланс: <b>{format_money(available)} ₽</b>\n\n"
            f"После нажатия Playerok спишет <b>{format_money(price)} ₽</b> с баланса. "
            "Подтверждение действует 15 минут.",
            reply_markup=keyboard([
                [("💳 Оплатить и продвинуть", f"po_promo_do:{request['token']}")],
                [("❌ Отмена", f"po_promo_item:{item_id}")],
            ]),
        )

    @router.callback_query(F.data.startswith("po_promo_do:"))
    async def playerok_promotion_do(callback: CallbackQuery) -> None:
        token = callback.data.split(":", 1)[1]
        request = await db.get_playerok_promotion_request(
            callback.from_user.id, token
        )
        if not request:
            await callback.answer("Запрос не найден", show_alert=True)
            return
        runtime = await require_playerok_runtime(
            callback.message, callback.from_user.id
        )
        if not runtime:
            return
        if runtime.account_key != int(request["account_id"]):
            await callback.answer("Выберан другой аккаунт", show_alert=True)
            await callback.message.answer(
                "Переключитесь на аккаунт, для которого создано подтверждение.",
                reply_markup=keyboard([[(
                    "🔄 Переключить аккаунт",
                    f"account_select:playerok:{request['account_id']}",
                )]]),
            )
            return
        claimed = await db.claim_playerok_promotion_request(
            callback.from_user.id, token
        )
        if not claimed:
            await callback.answer(
                "Уже обработано или истекло",
                show_alert=True,
            )
            return
        await callback.answer("Оплачиваю…")
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            pass
        try:
            item, priorities = await load_playerok_promotion_data(
                runtime, str(claimed["item_id"])
            )
            priority = next(
                (
                    candidate
                    for candidate in priorities
                    if str(candidate.id) == str(claimed["priority_status_id"])
                ),
                None,
            )
            if not priority:
                raise RuntimeError("тариф больше недоступен")
            if int(priority.price) != int(claimed["expected_price"]):
                raise RuntimeError(
                    "стоимость тарифа изменилась; создайте новое подтверждение"
                )
            account = await asyncio.to_thread(runtime.account.get)
            balance = account.profile.balance
            available_value = getattr(balance, "available", None)
            if available_value is None:
                available_value = getattr(balance, "value", 0)
            available = float(available_value or 0)
            if available < int(claimed["expected_price"]):
                raise RuntimeError("на балансе больше недостаточно средств")
            result = await asyncio.to_thread(
                runtime.account.increase_item_priority_status,
                str(item.id),
                str(priority.id),
            )
        except Exception as exc:
            logger.exception("Playerok: платное продвижение не выполнено")
            await db.finish_playerok_promotion_request(
                callback.from_user.id, token, "failed", str(exc)
            )
            await callback.message.answer(
                "❌ <b>Продвижение не выполнено</b>\n\n"
                f"<code>{html.escape(clipped(exc, 700))}</code>",
                reply_markup=keyboard([[("🔄 Выбрать тариф заново", f"po_promo_item:{claimed['item_id']}")]]),
            )
            return
        await db.finish_playerok_promotion_request(
            callback.from_user.id, token, "succeeded"
        )
        expiration = getattr(result, "status_expiration_date", None)
        await callback.message.answer(
            "✅ <b>Объявление продвинуто</b>\n\n"
            f"📢 {html.escape(clipped(claimed['item_title'], 800))}\n"
            f"🚀 Тариф: <b>{html.escape(claimed['priority_name'])}</b>\n"
            f"💳 Списано: <b>{format_money(claimed['expected_price'])} ₽</b>"
            + (f"\n📅 До: <code>{html.escape(str(expiration))}</code>" if expiration else ""),
            reply_markup=keyboard([
                [("🚀 Продвинуть другое", "po_promotion")],
                [("⬅️ Объявления", "po_items")],
            ]),
        )

    @router.callback_query(F.data == "po_auto_publish_toggle")
    async def playerok_auto_publish_toggle(callback: CallbackQuery) -> None:
        row = await db.get_user(callback.from_user.id)
        if not row or not row["playerok_active"]:
            await callback.answer("Playerok не подключён", show_alert=True)
            return
        enabled = not row["playerok_auto_publish_enabled"]
        await db.set_flag(callback.from_user.id, "playerok_auto_publish_enabled", enabled)
        runtime = manager.get_playerok(callback.from_user.id)
        if runtime and enabled:
            runtime.next_auto_publish_at = 0
        await callback.answer("Автовыставление включено" if enabled else "Автовыставление выключено")
        await show_playerok_items(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "po_publish_drafts")
    async def playerok_publish_drafts(callback: CallbackQuery) -> None:
        await callback.answer("Публикую…")
        try:
            published, total, errors = await manager.publish_playerok_drafts(callback.from_user.id)
        except Exception as exc:  # noqa: BLE001 - API raises heterogeneous network errors.
            await callback.message.answer(f"❌ Публикация не выполнена: {html.escape(clipped(exc, 500))}")
            return
        error_text = "\n".join(f"• {html.escape(error)}" for error in errors[:8])
        await callback.message.answer(
            f"✅ Опубликовано черновиков: <b>{published}/{total}</b>"
            + (f"\n\nОшибки:\n{error_text}" if errors else ""),
            reply_markup=keyboard([[('⬅️ Объявления', 'po_items')]]),
        )

    async def show_playerok_notifications(target: Message, user_id: int) -> None:
        row = await db.get_user(user_id)
        await target.answer(
            "🔵 <b>Уведомления Playerok</b>\n\n"
            "Проверка выполняется каждые 20 секунд; все сообщения помечаются площадкой.",
            reply_markup=keyboard([
                [(f"{bool_icon(row['playerok_notify_messages'])} Сообщения", "po_toggle:playerok_notify_messages")],
                [(f"{bool_icon(row['playerok_notify_deals'])} Сделки и статусы", "po_toggle:playerok_notify_deals")],
                [(f"{bool_icon(row['playerok_notify_reviews'])} Отзывы", "po_toggle:playerok_notify_reviews")],
                [(f"{bool_icon(row['playerok_notify_delivery'])} Автовыдача", "po_toggle:playerok_notify_delivery")],
                [(f"{bool_icon(row['playerok_notify_system'])} Ошибки подключения", "po_toggle:playerok_notify_system")],
                [("⬅️ Меню", "menu")],
            ]),
        )

    @router.callback_query(F.data == "po_notifications")
    async def playerok_notifications(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_playerok_notifications(callback.message, callback.from_user.id)

    @router.callback_query(F.data.startswith("po_toggle:"))
    async def playerok_toggle(callback: CallbackQuery) -> None:
        column = callback.data.split(":", 1)[1]
        allowed = {
            "playerok_notify_messages",
            "playerok_notify_deals",
            "playerok_notify_reviews",
            "playerok_notify_system",
            "playerok_notify_delivery",
            "playerok_autoreply_enabled",
            "playerok_auto_delivery_enabled",
            "playerok_auto_confirm_enabled",
        }
        row = await db.get_user(callback.from_user.id)
        if not row or column not in allowed:
            await callback.answer("Неизвестная настройка", show_alert=True)
            return
        await db.set_flag(callback.from_user.id, column, not row[column])
        await callback.answer("Сохранено")
        if column == "playerok_autoreply_enabled":
            await show_playerok_autoreply(callback.message, callback.from_user.id)
        elif column in {"playerok_auto_delivery_enabled", "playerok_auto_confirm_enabled"}:
            await show_playerok_delivery(callback.message, callback.from_user.id)
        else:
            await show_playerok_notifications(callback.message, callback.from_user.id)

    async def show_playerok_account(target: Message, user_id: int) -> None:
        row = await db.get_user(user_id)
        account_row = await db.get_active_marketplace_account(user_id, "playerok")
        accounts = await db.list_marketplace_accounts(user_id, "playerok")
        if not row or not account_row:
            await target.answer(
                "Playerok не подключён.",
                reply_markup=keyboard([[("🔵 Подключить", "connect_playerok")]]),
            )
            return
        try:
            proxy = proxy_label(secrets.decrypt(account_row["proxy_enc"]))
        except (InvalidToken, ValueError, TypeError):
            proxy = "не удалось расшифровать"
        status = "🟢 работает" if manager.get_playerok(user_id) else "🔴 остановлен"
        await target.answer(
            "⚙️ <b>Аккаунт Playerok</b>\n\n"
            f"Пользователь: <b>{html.escape(account_row['username'] or '—')}</b>\n"
            f"ID: <code>{html.escape(str(account_row['external_id'] or '—'))}</code>\n"
            f"Вход: <b>{'email + код' if account_row['auth_method'] == 'email' else 'cookie'}</b>\n"
            f"Всего аккаунтов: <b>{len(accounts)}</b>\n"
            f"Прокси: <code>{html.escape(proxy)}</code>\n"
            f"Слежение: {status}",
            reply_markup=keyboard([
                [("👥 Переключить аккаунт", "account_switch:playerok")],
                [("➕ Добавить", "connect_playerok"), ("🔄 Переподключить", "po_reconnect")],
                [("🔐 Изменить вход", "connect_playerok")],
                [("🗑 Отключить Playerok", "po_disconnect_ask")],
                [("⬅️ Меню", "menu")],
            ]),
        )

    @router.callback_query(F.data == "po_account")
    async def playerok_account(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_playerok_account(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "po_reconnect")
    async def playerok_reconnect(callback: CallbackQuery) -> None:
        await callback.answer("Переподключаю…")
        try:
            account_row = await db.get_active_marketplace_account(
                callback.from_user.id, "playerok"
            )
            if not account_row:
                raise RuntimeError("аккаунт не найден")
            await manager.start_playerok(callback.from_user.id, row=account_row)
        except Exception as exc:
            logger.exception("Переподключение Playerok не удалось")
            await callback.message.answer(f"❌ Не удалось: {html.escape(clipped(exc, 500))}")
            return
        await show_playerok_account(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "po_disconnect_ask")
    async def playerok_disconnect_ask(callback: CallbackQuery) -> None:
        await callback.answer()
        await callback.message.answer(
            "Удалить сохранённые cookie и прокси Playerok и остановить уведомления?",
            reply_markup=keyboard([[("Да, отключить", "po_disconnect"), ("Нет", "po_account")]]),
        )

    @router.callback_query(F.data == "po_disconnect")
    async def playerok_disconnect(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        account_row = await db.get_active_marketplace_account(
            callback.from_user.id, "playerok"
        )
        if account_row:
            account_id = int(account_row["id"])
            await manager.stop_playerok_account(account_id)
            replacement = await db.delete_marketplace_account(
                callback.from_user.id, "playerok", account_id
            )
            if replacement:
                await manager.activate_account(
                    callback.from_user.id, "playerok", int(replacement["id"])
                )
        await state.clear()
        await callback.message.answer("Текущий Playerok-аккаунт и его учётные данные удалены.")
        await show_main(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "menu")
    async def menu_callback(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_main(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "profile")
    async def profile(callback: CallbackQuery) -> None:
        await callback.answer("Загружаю…")
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        try:
            await asyncio.to_thread(runtime.account.get, True)
            profile_obj = await asyncio.to_thread(runtime.account.get_user, runtime.account.id)
            lots = profile_obj.get_lots()
        except Exception:
            logger.exception("Не удалось получить профиль")
            await callback.message.answer("❌ Не удалось загрузить профиль FunPay.")
            return
        common_lots = [lot for lot in lots if lot.subcategory.type is types.SubCategoryTypes.COMMON]
        currency_lots = [lot for lot in lots if lot.subcategory.type is types.SubCategoryTypes.CURRENCY]
        auto_delivery = sum(bool(lot.auto) for lot in lots)
        subcategories = {lot.subcategory.id for lot in lots}
        categories = {lot.subcategory.category.id for lot in lots}
        buttons = [
            [InlineKeyboardButton(text="📊 Статистика", callback_data="statistics")],
            [
                InlineKeyboardButton(text="🔄 Обновить", callback_data="profile"),
                InlineKeyboardButton(
                    text="🌐 Профиль FunPay",
                    url=f"https://funpay.com/users/{profile_obj.id}/",
                ),
            ],
            [InlineKeyboardButton(text="⬅️ Меню", callback_data="menu")],
        ]
        if profile_obj.profile_photo:
            buttons.insert(
                2,
                [
                    InlineKeyboardButton(
                        text="🖼 Аватар профиля", url=profile_obj.profile_photo
                    )
                ],
            )
        await callback.message.answer(
            "👤 <b>Подробный профиль</b>\n"
            f"Ник: <b>{html.escape(profile_obj.username)}</b>\n"
            f"ID: <code>{profile_obj.id}</code>\n"
            f"Онлайн: {bool_icon(profile_obj.online)}\n"
            f"Заблокирован: {'да' if profile_obj.banned else 'нет'}\n"
            f"Активных продаж: <b>{runtime.account.active_sales}</b>\n"
            f"Активных покупок: <b>{runtime.account.active_purchases}</b>\n"
            f"Опубликовано лотов: <b>{len(lots)}</b>\n"
            f"　Обычных: <b>{len(common_lots)}</b>\n"
            f"　Валютных: <b>{len(currency_lots)}</b>\n"
            f"　С автовыдачей FunPay: <b>{auto_delivery}</b>\n"
            f"Разделов: <b>{len(subcategories)}</b> · игр: <b>{len(categories)}</b>\n"
            f"Runner: {'🟢 работает' if manager.get(callback.from_user.id) else '🔴 остановлен'}",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        )

    @router.callback_query(F.data == "statistics")
    async def statistics(callback: CallbackQuery) -> None:
        await callback.answer()
        await callback.message.answer(
            "📊 <b>Период статистики продаж</b>\n"
            "Выручка считается только по закрытым заказам.",
            reply_markup=keyboard([
                [("24 часа", "stats:1"), ("7 дней", "stats:7"), ("30 дней", "stats:30")],
                [("90 дней", "stats:90"), ("Год", "stats:365"), ("Всё время", "stats:all")],
                [("⬅️ Профиль", "profile")],
            ]),
        )

    @router.callback_query(F.data.startswith("stats:"))
    async def statistics_period(callback: CallbackQuery) -> None:
        await callback.answer("Собираю заказы…")
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        raw_period = callback.data.split(":", 1)[1]
        days = None if raw_period == "all" else int(raw_period)
        try:
            stats = await asyncio.to_thread(load_sales_stats, runtime.account, days)
        except Exception:
            logger.exception("Не удалось собрать статистику продаж")
            await callback.message.answer("❌ FunPay не отдал статистику продаж.")
            return
        await callback.message.answer(
            format_sales_stats(stats),
            reply_markup=keyboard([
                [("📅 Другой период", "statistics"), ("⬅️ Профиль", "profile")],
            ]),
        )

    @router.callback_query(F.data == "balance")
    async def balance(callback: CallbackQuery) -> None:
        await callback.answer("Проверяю…")
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        try:
            await asyncio.to_thread(runtime.account.get, True)
            detailed = await asyncio.to_thread(load_detailed_balance, runtime.account)
        except Exception:
            logger.exception("Не удалось обновить баланс")
            await callback.message.answer("❌ Не удалось проверить баланс FunPay.")
            return
        await callback.message.answer(
            "💰 <b>Баланс FunPay</b>\n\n"
            f"🇷🇺 Всего: <b>{format_money(detailed.total_rub)} ₽</b>\n"
            f"　Можно вывести: <b>{format_money(detailed.available_rub)} ₽</b>\n"
            f"　Ожидает разблокировки: {format_money(detailed.total_rub - detailed.available_rub)} ₽\n\n"
            f"🇺🇸 Всего: <b>{format_money(detailed.total_usd)} $</b>\n"
            f"　Можно вывести: <b>{format_money(detailed.available_usd)} $</b>\n"
            f"　Ожидает разблокировки: {format_money(detailed.total_usd - detailed.available_usd)} $\n\n"
            f"🇪🇺 Всего: <b>{format_money(detailed.total_eur)} €</b>\n"
            f"　Можно вывести: <b>{format_money(detailed.available_eur)} €</b>\n"
            f"　Ожидает разблокировки: {format_money(detailed.total_eur - detailed.available_eur)} €\n\n"
            f"Активных продаж: {runtime.account.active_sales}\n"
            f"Активных покупок: {runtime.account.active_purchases}",
            reply_markup=keyboard([[("🔄 Обновить", "balance"), ("⬅️ Меню", "menu")]]),
        )

    async def show_notifications(target: Message, user_id: int) -> None:
        row = await db.get_user(user_id)
        await target.answer(
            "🔔 <b>Настройки уведомлений</b>",
            reply_markup=keyboard([
                [(f"{bool_icon(row['notify_messages'])} Сообщения", "toggle:notify_messages")],
                [(f"{bool_icon(row['notify_new_orders'])} Новые заказы", "toggle:notify_new_orders")],
                [(f"{bool_icon(row['notify_order_status'])} Статусы заказов", "toggle:notify_order_status")],
                [(f"{bool_icon(row['notify_reviews'])} Отзывы", "toggle:notify_reviews")],
                [(f"{bool_icon(row['notify_lots_raise'])} Поднятие лотов", "toggle:notify_lots_raise")],
                [(f"{bool_icon(row['notify_delivery'])} Автовыдача", "toggle:notify_delivery")],
                [("📡 Дополнительные чаты", "notification_targets")],
                [(f"{bool_icon(row['notify_system'])} Запуск и ошибки", "toggle:notify_system")],
                [("⬅️ Меню", "menu")],
            ]),
        )

    @router.callback_query(F.data == "notifications")
    async def notifications(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_notifications(callback.message, callback.from_user.id)

    @router.callback_query(F.data.startswith("toggle:"))
    async def toggle(callback: CallbackQuery) -> None:
        column = callback.data.split(":", 1)[1]
        row = await db.get_user(callback.from_user.id)
        allowed_columns = {
            "notify_messages",
            "notify_new_orders",
            "notify_order_status",
            "notify_reviews",
            "notify_lots_raise",
            "notify_system",
            "auto_raise_enabled",
            "keep_online_enabled",
            "autoreply_enabled",
            "autoreply_new_chats_only",
            "review_reply_enabled",
            "auto_delivery_enabled",
            "multi_delivery_enabled",
            "delivery_auto_restore",
            "delivery_auto_disable",
            "notify_delivery",
        }
        if not row or column not in allowed_columns:
            await callback.answer("Неизвестная настройка", show_alert=True)
            return
        await db.set_flag(callback.from_user.id, column, not row[column])
        await callback.answer("Сохранено")
        if column == "keep_online_enabled":
            for runtime in manager.funpay_account_runtimes.copy().values():
                if runtime.telegram_id == callback.from_user.id:
                    runtime.keep_online_enabled = not row[column]
            await show_account(callback.message, callback.from_user.id)
        elif column == "auto_raise_enabled":
            runtime = manager.get(callback.from_user.id)
            if runtime:
                runtime.auto_raise_enabled = not row[column]
            await show_auto_raise(callback.message, callback.from_user.id)
        elif column in {"autoreply_enabled", "autoreply_new_chats_only"}:
            await show_autoreply(callback.message, callback.from_user.id)
        elif column == "review_reply_enabled":
            await show_review_replies(callback.message, callback.from_user.id)
        elif column in {
            "auto_delivery_enabled",
            "multi_delivery_enabled",
            "delivery_auto_restore",
            "delivery_auto_disable",
            "notify_delivery",
        }:
            await show_delivery(callback.message, callback.from_user.id)
        else:
            await show_notifications(callback.message, callback.from_user.id)

    async def show_notification_targets(target: Message, user_id: int) -> None:
        targets = await db.list_notification_targets(user_id)
        rows = [
            [(
                f"🗑 {clipped(item['title'], 28)} · {item['chat_id']}",
                f"notification_target_delete:{item['chat_id']}",
            )]
            for item in targets
        ]
        rows.extend([
            [("➕ Добавить чат", "notification_target_add")],
            [("⬅️ Уведомления", "notifications")],
        ])
        await target.answer(
            "📡 <b>Дополнительные чаты уведомлений</b>\n\n"
            "Бот отправляет копии всех помеченных FunPay/Playerok-уведомлений владельцу и в эти чаты. "
            "Перед добавлением включите бота в группу или канал и выдайте право отправлять сообщения.",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data == "notification_targets")
    async def notification_targets(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_notification_targets(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "notification_target_add")
    async def notification_target_add(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await state.set_state(NotificationTargetState.chat_id)
        await callback.message.answer(
            "Отправьте числовой ID группы или канала, например <code>-1001234567890</code>. "
            "Бот должен уже состоять в этом чате. Для отмены: /cancel"
        )

    @router.message(NotificationTargetState.chat_id, F.text)
    async def notification_target_save(message: Message, state: FSMContext) -> None:
        try:
            chat_id = int(message.text.strip())
        except ValueError:
            await message.answer("❌ Нужен числовой ID чата.")
            return
        try:
            chat = await manager.bot.get_chat(chat_id)
            member = await manager.bot.get_chat_member(chat_id, message.from_user.id)
            member_status = getattr(member.status, "value", str(member.status))
            if member_status not in {"administrator", "creator"}:
                await message.answer(
                    "❌ Добавлять группу или канал может только его создатель или администратор."
                )
                return
            title = getattr(chat, "title", None) or getattr(chat, "full_name", None) or str(chat_id)
            await manager.bot.send_message(
                chat_id,
                "✅ Этот чат подключён для уведомлений FunPay/Playerok.",
            )
        except Exception as exc:  # noqa: BLE001 - Telegram returns several API exception types.
            await message.answer(
                f"❌ Бот не может писать в этот чат: {html.escape(clipped(exc, 400))}"
            )
            return
        await db.save_notification_target(message.from_user.id, chat_id, clipped(title, 120))
        await state.clear()
        await message.answer("✅ Дополнительный чат сохранён.")
        await show_notification_targets(message, message.from_user.id)

    @router.callback_query(F.data.startswith("notification_target_delete:"))
    async def notification_target_delete_ask(callback: CallbackQuery) -> None:
        chat_id = int(callback.data.split(":", 1)[1])
        await callback.answer()
        await callback.message.answer(
            f"Удалить дополнительный чат <code>{chat_id}</code>?",
            reply_markup=keyboard([
                [("Да, удалить", f"notification_target_delete_do:{chat_id}")],
                [("Отмена", "notification_targets")],
            ]),
        )

    @router.callback_query(F.data.startswith("notification_target_delete_do:"))
    async def notification_target_delete(callback: CallbackQuery) -> None:
        chat_id = int(callback.data.split(":", 1)[1])
        await db.delete_notification_target(callback.from_user.id, chat_id)
        await callback.answer("Чат удалён")
        await show_notification_targets(callback.message, callback.from_user.id)

    async def show_delivery(target: Message, user_id: int, page: int = 0) -> None:
        if not await require_runtime(target, user_id):
            return
        row = await db.get_user(user_id)
        rules = await db.list_delivery_rules(user_id)
        panel = target.bot
        miniapp = getattr(panel, "miniapp_owner", False) is True
        if miniapp and panel.flow.delivery_lots is not None:
            owned = {int(lot.id) for lot in panel.flow.delivery_lots}
            rules = [rule for rule in rules if int(rule["lot_id"]) in owned]
        page_size = 30
        page = min(page, max((len(rules) - 1) // page_size, 0))
        rows = [
            [(
                f"{'✅' if rule['enabled'] else '❌'} {clipped(rule['lot_title'], 28)} · {len(rule['products'])}",
                f"delivery_rule:{rule['id']}",
            )]
            for rule in rules[page * page_size:(page + 1) * page_size]
        ]
        if miniapp and (page or (page + 1) * page_size < len(rules)):
            rows.append(
                ([("← Назад", f"delivery_rules:{page - 1}")] if page else [])
                + ([("Дальше →", f"delivery_rules:{page + 1}")] if (page + 1) * page_size < len(rules) else [])
            )
        rows.extend([
            [("➕ Добавить из лотов", "delivery_add")],
            [(f"{'🟢' if row['auto_delivery_enabled'] else '🔴'} Автовыдача", "toggle:auto_delivery_enabled")],
            [(f"{'🟢' if row['multi_delivery_enabled'] else '🔴'} Выдавать кол-во заказа ($product)", "toggle:multi_delivery_enabled")],
            [(f"{'🟢' if row['delivery_auto_restore'] else '🔴'} Автовосстановление лотов", "toggle:delivery_auto_restore")],
            [(f"{'🟢' if row['delivery_auto_disable'] else '🔴'} Деактивировать без остатка", "toggle:delivery_auto_disable")],
            [(f"{'🟢' if row['notify_delivery'] else '🔴'} Уведомления о выдаче", "toggle:notify_delivery")],
            [("⬅️ Меню", "menu")],
        ])
        await target.answer(
            "📤 <b>Автовыдача Cardinal</b>\n\n"
            f"Правил: <b>{len(rules)}</b>. Число справа — остаток товара на складе.\n"
            + ("Здесь показаны правила выбранного аккаунта. Общие переключатели действуют для всех ваших аккаунтов.\n\n" if miniapp else "")
            +
            "• Без <code>$product</code> в шаблоне выдача работает как <b>вечный/многоразовый автоответ</b>.\n"
            "• При наличии <code>$product</code> выдаются уникальные строки из склада (по 1 строке на единицу товара).\n\n"
            "<b>Доступные переменные шаблона:</b>\n"
            "<code>$product</code> — выданный товар (ключ/аккаунт)\n"
            "<code>$order_id</code> — номер заказа FunPay\n"
            "<code>$order_title</code> — название купленного лота\n"
            "<code>$username</code> — никнейм покупателя\n"
            "<code>$chat_id</code> — ID чата\n"
            "<code>$date</code>, <code>$time</code> — дата и время выдачи",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data == "delivery")
    async def delivery(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_delivery(callback.message, callback.from_user.id)

    @router.callback_query(F.data.regexp(r"^delivery_rules:[0-9]{1,6}$"))
    async def delivery_rules_page(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_delivery(callback.message, callback.from_user.id, int(callback.data.split(":", 1)[1]))

    @router.callback_query(F.data.regexp(r"^delivery_add(?::[0-9]{1,6})?$"))
    async def delivery_add(callback: CallbackQuery) -> None:
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            await callback.answer()
            return
        await callback.answer("Получаю лоты…")
        try:
            panel = callback.bot
            miniapp = getattr(panel, "miniapp_owner", False) is True
            if miniapp and panel.flow.delivery_lots is not None:
                lots = panel.flow.delivery_lots
            else:
                profile = await asyncio.to_thread(runtime.account.get_user, runtime.account.id)
                lots = [lot for lot in await asyncio.to_thread(profile.get_lots)
                        if lot.subcategory.type is types.SubCategoryTypes.COMMON and lot.description]
        except Exception:
            logger.exception("Не загружены лоты для автовыдачи")
            await callback.message.answer("❌ FunPay не отдал список обычных лотов.")
            return
        page_size = 40
        page = int(callback.data.split(":", 1)[1]) if miniapp and ":" in callback.data else 0
        page = min(page, max((len(lots) - 1) // page_size, 0))
        rows = [
            [(f"{clipped(lot.description, 54)} · #{lot.id}" if miniapp else clipped(lot.description, 35),
              f"delivery_pick:{lot.id}")]
            for lot in lots[page * page_size:(page + 1) * page_size]
        ]
        if miniapp and (page or (page + 1) * page_size < len(lots)):
            rows.append(
                ([("← Назад", f"delivery_add:{page - 1}")] if page else [])
                + ([("Дальше →", f"delivery_add:{page + 1}")] if (page + 1) * page_size < len(lots) else [])
            )
        rows.append([("⬅️ Автовыдача", "delivery")])
        await callback.message.answer(
            f"Выберите обычный лот из этого аккаунта · всего {len(lots)}" if miniapp
            else "Выберите лот. Показаны первые 40 обычных лотов:",
            reply_markup=keyboard(rows),
        )

    async def resolve_funpay_lot(runtime: AccountRuntime, lot_id: int) -> Any | None:
        profile = await asyncio.to_thread(runtime.account.get_user, runtime.account.id)
        return next((lot for lot in profile.get_lots() if int(lot.id) == lot_id), None)

    @router.callback_query(F.data.startswith("delivery_pick:"))
    async def delivery_pick(callback: CallbackQuery, state: FSMContext) -> None:
        lot_id = int(callback.data.split(":", 1)[1])
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            await callback.answer()
            return
        try:
            panel = callback.bot
            if getattr(panel, "miniapp_owner", False) is True and panel.flow.delivery_lots is not None:
                lot = next((item for item in panel.flow.delivery_lots if int(item.id) == lot_id), None)
            else:
                lot = await resolve_funpay_lot(runtime, lot_id)
        except Exception:  # noqa: BLE001 - stale lots can fail in several FunPay API layers.
            lot = None
        if not lot or not lot.description or lot.subcategory.type is not types.SubCategoryTypes.COMMON:
            await callback.answer("Лот больше не найден", show_alert=True)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(DeliveryRuleState.response)
        await state.update_data(delivery_lot_id=lot_id, delivery_lot_title=lot.description)
        await callback.message.answer(
            f"Лот: <b>{html.escape(clipped(lot.description, 1000))}</b>\n\n"
            "Отправьте текст выдачи до 3000 символов. Добавьте <code>$product</code> в место, "
            "куда должны подставляться строки из запаса. Для отмены: /cancel"
        )

    @router.message(DeliveryRuleState.response, F.text)
    async def delivery_response_save(message: Message, state: FSMContext) -> None:
        response = message.text.strip()
        if not 1 <= len(response) <= 3000:
            await message.answer("Текст должен содержать от 1 до 3000 символов.")
            return
        data = await state.get_data()
        existing_rule_id = data.get("delivery_rule_id")
        if existing_rule_id:
            existing = await db.get_delivery_rule(
                message.from_user.id, int(existing_rule_id)
            )
            if not existing:
                await state.clear()
                await message.answer("Правило больше не найдено.")
                return
            rule = await db.save_delivery_rule(
                message.from_user.id,
                existing["lot_id"],
                existing["lot_title"],
                response,
            )
            await state.clear()
            await message.answer("✅ Шаблон выдачи обновлён.")
            await show_delivery_rule(message, message.from_user.id, int(rule["id"]))
            return
        lot_id = data.get("delivery_lot_id")
        lot_title = data.get("delivery_lot_title")
        if not lot_id or not lot_title:
            await state.clear()
            await message.answer("Сессия настройки истекла.")
            return
        rule = await db.save_delivery_rule(message.from_user.id, lot_id, lot_title, response)
        await state.clear()
        await message.answer("✅ Правило автовыдачи сохранено.")
        await show_delivery_rule(message, message.from_user.id, int(rule["id"]))

    async def show_delivery_rule(target: Message, user_id: int, rule_id: int) -> None:
        rule = await db.get_delivery_rule(user_id, rule_id)
        if not rule:
            await target.answer("Правило не найдено.")
            return
        stock = list(rule["products"] or [])
        miniapp = getattr(target.bot, "miniapp_owner", False) is True
        preview = "" if miniapp else "\n".join(f"• {html.escape(clipped(item, 100))}" for item in stock[:5])
        await target.answer(
            f"📦 <b>{html.escape(clipped(rule['lot_title'], 1000))}</b>\n\n"
            f"Лот ID: <code>{rule['lot_id']}</code>\n"
            f"Состояние: {bool_icon(rule['enabled'])}\n"
            f"Запас: <b>{len(stock)}</b>\n"
            f"Шаблон:\n<pre>{html.escape(clipped(rule['response'], 1500))}</pre>"
            + (f"\nПервые товары:\n{preview}" if preview else ""),
            reply_markup=keyboard([
                [("➕ Добавить товары", f"delivery_stock:{rule_id}", "primary")],
                [("✏️ Изменить шаблон", f"delivery_edit:{rule_id}")],
                [("🧹 Очистить запас", f"delivery_clear_ask:{rule_id}", "danger")],
                [("Выключить" if rule["enabled"] else "Включить", f"delivery_toggle:{rule_id}", "danger" if rule["enabled"] else "success")],
                [(
                    f"{bool_icon(not rule['disable_auto_restore'])} Восстанавливать этот лот",
                    f"delivery_rule_restore:{rule_id}",
                )],
                [(
                    f"{bool_icon(not rule['disable_auto_disable'])} Выключать без товара",
                    f"delivery_rule_disable:{rule_id}",
                )],
                [("🗑 Удалить", f"delivery_delete_ask:{rule_id}", "danger")],
                [("⬅️ Автовыдача", "delivery")],
            ]),
        )

    @router.callback_query(F.data.startswith("delivery_rule:"))
    async def delivery_rule(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_delivery_rule(
            callback.message, callback.from_user.id, int(callback.data.split(":", 1)[1])
        )

    @router.callback_query(F.data.startswith("delivery_stock:"))
    async def delivery_stock(callback: CallbackQuery, state: FSMContext) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        rule = await db.get_delivery_rule(callback.from_user.id, rule_id)
        if not rule:
            await callback.answer("Правило не найдено", show_alert=True)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(DeliveryRuleState.products)
        await state.update_data(delivery_rule_id=rule_id)
        miniapp = getattr(callback.bot, "miniapp_owner", False) is True
        await callback.message.answer(
            (f"Склад лота #{rule['lot_id']}: {html.escape(clipped(rule['lot_title'], 170))}\n\n" if miniapp else "")
            + "Отправьте товары текстом: один товар или ключ на строку. До 500 строк за раз. "
            + ("Строки будут скрыты после сохранения." if miniapp
               else "Последовательность сохраняется. Для отмены: /cancel")
        )

    @router.callback_query(F.data.startswith("delivery_edit:"))
    async def delivery_edit(callback: CallbackQuery, state: FSMContext) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        rule = await db.get_delivery_rule(callback.from_user.id, rule_id)
        if not rule:
            await callback.answer("Правило не найдено", show_alert=True)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(DeliveryRuleState.response)
        await state.update_data(delivery_rule_id=rule_id)
        await callback.message.answer(
            "Отправьте новый шаблон выдачи до 3000 символов. "
            "Для штучного товара используйте <code>$product</code>. Для отмены: /cancel\n\n"
            f"Сейчас:\n<pre>{html.escape(clipped(rule['response'], 1800))}</pre>"
        )

    @router.message(DeliveryRuleState.products, F.text)
    async def delivery_stock_save(message: Message, state: FSMContext) -> None:
        products = [line.strip() for line in message.text.splitlines() if line.strip()]
        if not products or len(products) > 500 or any(len(item) > 1000 for item in products):
            await message.answer("Нужно от 1 до 500 непустых строк, каждая не длиннее 1000 символов.")
            return
        data = await state.get_data()
        rule_id = int(data.get("delivery_rule_id") or 0)
        if not await db.get_delivery_rule(message.from_user.id, rule_id):
            await state.clear()
            await message.answer("Правило больше не найдено. Товары не добавлены.")
            return
        await db.add_delivery_products(message.from_user.id, rule_id, products)
        await state.clear()
        await message.answer(f"✅ Добавлено товаров: <b>{len(products)}</b>.")
        await show_delivery_rule(message, message.from_user.id, rule_id)

    @router.callback_query(F.data.startswith("delivery_toggle:"))
    async def delivery_toggle(callback: CallbackQuery) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        await db.toggle_delivery_rule(callback.from_user.id, rule_id)
        await callback.answer("Сохранено")
        await show_delivery_rule(callback.message, callback.from_user.id, rule_id)

    @router.callback_query(F.data.startswith("delivery_rule_restore:"))
    async def delivery_rule_restore(callback: CallbackQuery) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        await db.toggle_delivery_rule_option(
            callback.from_user.id, rule_id, "disable_auto_restore"
        )
        await callback.answer("Сохранено")
        await show_delivery_rule(callback.message, callback.from_user.id, rule_id)

    @router.callback_query(F.data.startswith("delivery_rule_disable:"))
    async def delivery_rule_disable(callback: CallbackQuery) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        await db.toggle_delivery_rule_option(
            callback.from_user.id, rule_id, "disable_auto_disable"
        )
        await callback.answer("Сохранено")
        await show_delivery_rule(callback.message, callback.from_user.id, rule_id)

    @router.callback_query(F.data.startswith("delivery_clear_ask:"))
    async def delivery_clear_ask(callback: CallbackQuery) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        await callback.answer()
        await callback.message.answer(
            "Удалить весь запас товаров без возможности восстановления?",
            reply_markup=keyboard([
                [("Да, очистить", f"delivery_clear:{rule_id}")],
                [("Отмена", f"delivery_rule:{rule_id}")],
            ]),
        )

    @router.callback_query(F.data.startswith("delivery_clear:"))
    async def delivery_clear(callback: CallbackQuery) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        await db.clear_delivery_products(callback.from_user.id, rule_id)
        await callback.answer("Запас очищен")
        await show_delivery_rule(callback.message, callback.from_user.id, rule_id)

    @router.callback_query(F.data.startswith("delivery_delete_ask:"))
    async def delivery_delete_ask(callback: CallbackQuery) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        await callback.answer()
        await callback.message.answer(
            "Удалить правило и весь его запас?",
            reply_markup=keyboard([
                [("Да, удалить", f"delivery_delete:{rule_id}")],
                [("Отмена", f"delivery_rule:{rule_id}")],
            ]),
        )

    @router.callback_query(F.data.startswith("delivery_delete:"))
    async def delivery_delete(callback: CallbackQuery) -> None:
        rule_id = int(callback.data.split(":", 1)[1])
        await db.delete_delivery_rule(callback.from_user.id, rule_id)
        await callback.answer("Правило удалено")
        await show_delivery(callback.message, callback.from_user.id)

    async def show_command_replies(target: Message, user_id: int) -> None:
        if not await require_runtime(target, user_id):
            return
        replies = await db.list_command_replies(user_id)
        rows = [
            [(
                f"{'✅' if item['enabled'] else '❌'} {clipped(item['trigger'], 35)}",
                f"command_reply:{item['id']}",
            )]
            for item in replies[:50]
        ]
        rows.extend([
            [("➕ Добавить команду", "command_reply_add")],
            [("⬅️ Меню", "menu")],
        ])
        await target.answer(
            "⌨️ <b>Ответы на команды Cardinal</b>\n\n"
            "Команда сравнивается со всем сообщением без учёта регистра и пробелов по краям. "
            "Она имеет приоритет над обычным автоответчиком.",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data == "command_replies")
    async def command_replies(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_command_replies(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "command_reply_add")
    async def command_reply_add(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await state.set_state(CommandReplyState.trigger)
        await callback.message.answer(
            "Отправьте команду покупателя, например <code>!наличие</code> или <code>#help</code>. "
            "До 100 символов, одной строкой. Для отмены: /cancel"
        )

    @router.message(CommandReplyState.trigger, F.text)
    async def command_reply_trigger(message: Message, state: FSMContext) -> None:
        trigger = message.text.casefold().strip()
        if not 1 <= len(trigger) <= 100 or "\n" in trigger:
            await message.answer("Команда должна быть одной строкой от 1 до 100 символов.")
            return
        await state.update_data(command_trigger=trigger)
        await state.set_state(CommandReplyState.response)
        await message.answer(
            "Теперь отправьте ответ до 3000 символов. Можно использовать переменные автоответчика."
        )

    @router.message(CommandReplyState.response, F.text)
    async def command_reply_response(message: Message, state: FSMContext) -> None:
        response = message.text.strip()
        if not 1 <= len(response) <= 3000:
            await message.answer("Ответ должен содержать от 1 до 3000 символов.")
            return
        data = await state.get_data()
        trigger = data.get("command_trigger")
        if not trigger:
            await state.clear()
            await message.answer("Сессия настройки истекла.")
            return
        item = await db.save_command_reply(message.from_user.id, trigger, response)
        await state.clear()
        await message.answer("✅ Команда сохранена.")
        await show_command_reply(message, message.from_user.id, int(item["id"]))

    async def show_command_reply(target: Message, user_id: int, reply_id: int) -> None:
        item = await db.get_command_reply(user_id, reply_id)
        if not item:
            await target.answer("Команда не найдена.")
            return
        await target.answer(
            "⌨️ <b>Команда</b>\n\n"
            f"Триггер: <code>{html.escape(item['trigger'])}</code>\n"
            f"Состояние: {bool_icon(item['enabled'])}\n"
            f"Уведомление о срабатывании: {bool_icon(item['notify'])}\n\n"
            f"Ответ:\n<pre>{html.escape(clipped(item['response'], 2000))}</pre>",
            reply_markup=keyboard([
                [("Выключить" if item["enabled"] else "Включить", f"command_toggle:{reply_id}")],
                [("✏️ Изменить ответ", f"command_edit:{reply_id}")],
                [("🔔 Переключить уведомление", f"command_notify:{reply_id}")],
                [("🗑 Удалить", f"command_delete_ask:{reply_id}")],
                [("⬅️ Команды", "command_replies")],
            ]),
        )

    @router.callback_query(F.data.startswith("command_reply:"))
    async def command_reply(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_command_reply(
            callback.message, callback.from_user.id, int(callback.data.split(":", 1)[1])
        )

    @router.callback_query(F.data.startswith("command_toggle:"))
    async def command_toggle(callback: CallbackQuery) -> None:
        reply_id = int(callback.data.split(":", 1)[1])
        await db.toggle_command_reply(callback.from_user.id, reply_id)
        await callback.answer("Сохранено")
        await show_command_reply(callback.message, callback.from_user.id, reply_id)

    @router.callback_query(F.data.startswith("command_edit:"))
    async def command_edit(callback: CallbackQuery, state: FSMContext) -> None:
        reply_id = int(callback.data.split(":", 1)[1])
        item = await db.get_command_reply(callback.from_user.id, reply_id)
        if not item:
            await callback.answer("Команда не найдена", show_alert=True)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(CommandReplyState.response)
        await state.update_data(command_trigger=item["trigger"])
        await callback.message.answer(
            "Отправьте новый ответ до 3000 символов. Для отмены: /cancel\n\n"
            f"Сейчас:\n<pre>{html.escape(clipped(item['response'], 1800))}</pre>"
        )

    @router.callback_query(F.data.startswith("command_notify:"))
    async def command_notify(callback: CallbackQuery) -> None:
        reply_id = int(callback.data.split(":", 1)[1])
        await db.toggle_command_notification(callback.from_user.id, reply_id)
        await callback.answer("Сохранено")
        await show_command_reply(callback.message, callback.from_user.id, reply_id)

    @router.callback_query(F.data.startswith("command_delete_ask:"))
    async def command_delete_ask(callback: CallbackQuery) -> None:
        reply_id = int(callback.data.split(":", 1)[1])
        await callback.answer()
        await callback.message.answer(
            "Удалить эту команду без возможности восстановления?",
            reply_markup=keyboard([
                [("Да, удалить", f"command_delete:{reply_id}")],
                [("Отмена", f"command_reply:{reply_id}")],
            ]),
        )

    @router.callback_query(F.data.startswith("command_delete:"))
    async def command_delete(callback: CallbackQuery) -> None:
        reply_id = int(callback.data.split(":", 1)[1])
        await db.delete_command_reply(callback.from_user.id, reply_id)
        await callback.answer("Команда удалена")
        await show_command_replies(callback.message, callback.from_user.id)

    async def show_autoreply(target: Message, user_id: int) -> None:
        row = await db.get_user(user_id)
        await target.answer(
            "🤖 <b>Автоответчик</b>\n"
            f"Рабочее время: <b>{row['autoreply_work_start']:02d}:00–{row['autoreply_work_end']:02d}:00</b> "
            "по времени сервера\n"
            f"Задержка перед ответом: <b>{row['autoreply_delay_seconds']} сек.</b>\n"
            f"Повтор в одном чате: <b>{row['autoreply_cooldown_minutes']} мин.</b>\n"
            f"Только первый контакт: {bool_icon(row['autoreply_new_chats_only'])}\n\n"
            f"Текст: <i>{html.escape(clipped(row['autoreply_text'], 1000))}</i>",
            reply_markup=keyboard([
                [(f"{bool_icon(row['autoreply_enabled'])} Включён", "toggle:autoreply_enabled")],
                [("✏️ Изменить текст", "autoreply_text")],
                [("⏱ Задержка", "autoreply_delay"), ("🔁 Интервал", "autoreply_cooldown")],
                [("🕒 Рабочее время", "autoreply_hours")],
                [(f"{bool_icon(row['autoreply_new_chats_only'])} Только новым", "toggle:autoreply_new_chats_only")],
                [("⭐ Ответы на отзывы", "review_replies")],
                [("👁 Предпросмотр", "autoreply_preview")],
                [("🧩 Доступные переменные", "variables")],
                [("⬅️ Меню", "menu")],
            ]),
        )

    @router.callback_query(F.data == "autoreply")
    async def autoreply(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_autoreply(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "autoreply_text")
    async def autoreply_text(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await state.set_state(AutoReplyState.text)
        await callback.message.answer("Отправьте новый текст автоответа (до 1500 символов) или /cancel.")

    @router.callback_query(F.data == "autoreply_cooldown")
    async def autoreply_cooldown(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await state.set_state(AutoReplyState.cooldown)
        await callback.message.answer(
            "Введите интервал повторного автоответа от 0 до 1440 минут. 0 — отвечать на каждое сообщение."
        )

    @router.message(AutoReplyState.cooldown, F.text)
    async def save_autoreply_cooldown(message: Message, state: FSMContext) -> None:
        if not message.text.strip().isdigit() or not 0 <= int(message.text) <= 1440:
            await message.answer("Введите целое число от 0 до 1440.")
            return
        await db.set_integer_setting(
            message.from_user.id, "autoreply_cooldown_minutes", int(message.text)
        )
        await state.clear()
        await show_autoreply(message, message.from_user.id)

    @router.callback_query(F.data == "autoreply_delay")
    async def autoreply_delay(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await state.set_state(AutoReplyState.delay)
        await callback.message.answer("Введите задержку от 0 до 300 секунд перед автоответом.")

    @router.message(AutoReplyState.delay, F.text)
    async def save_autoreply_delay(message: Message, state: FSMContext) -> None:
        if not message.text.strip().isdigit() or not 0 <= int(message.text) <= 300:
            await message.answer("Введите целое число от 0 до 300.")
            return
        await db.set_integer_setting(
            message.from_user.id, "autoreply_delay_seconds", int(message.text)
        )
        await state.clear()
        await show_autoreply(message, message.from_user.id)

    @router.callback_query(F.data == "autoreply_hours")
    async def autoreply_hours(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await state.set_state(AutoReplyState.hours)
        await callback.message.answer(
            "Введите рабочее время в формате <code>9-22</code>. Для круглосуточной работы: <code>0-24</code>."
        )

    @router.message(AutoReplyState.hours, F.text)
    async def save_autoreply_hours(message: Message, state: FSMContext) -> None:
        match = re.fullmatch(r"\s*(\d{1,2})\s*[-:]\s*(\d{1,2})\s*", message.text)
        if not match:
            await message.answer("Используйте формат 9-22 или 0-24.")
            return
        start, end = map(int, match.groups())
        if not 0 <= start <= 23 or not 1 <= end <= 24 or start == end:
            await message.answer("Начало: 0–23, окончание: 1–24; значения не должны совпадать.")
            return
        await db.set_integer_setting(message.from_user.id, "autoreply_work_start", start)
        await db.set_integer_setting(message.from_user.id, "autoreply_work_end", end)
        await state.clear()
        await show_autoreply(message, message.from_user.id)

    @router.callback_query(F.data == "autoreply_preview")
    async def autoreply_preview(callback: CallbackQuery) -> None:
        await callback.answer()
        row = await db.get_user(callback.from_user.id)
        runtime = manager.get(callback.from_user.id)

        class PreviewMessage:
            author = "Покупатель"
            chat_name = "Покупатель"
            chat_id = 123456

            def __str__(self) -> str:
                return "Здравствуйте, товар в наличии?"

        sample = PreviewMessage()
        rendered = render_template(
            row["autoreply_text"], message=sample, account=runtime.account if runtime else None
        )
        await callback.message.answer(
            f"👁 <b>Предпросмотр</b>\n<blockquote>{html.escape(rendered)}</blockquote>"
        )

    @router.callback_query(F.data == "variables")
    async def variables(callback: CallbackQuery) -> None:
        await callback.answer()
        await callback.message.answer(
            "🧩 <b>Переменные исходящих сообщений</b>\n\n"
            "<code>$username</code> — имя собеседника\n"
            "<code>$message_text</code> — входящее сообщение\n"
            "<code>$chat_id</code>, <code>$chat_name</code> — чат\n"
            "<code>$date</code>, <code>$time</code>, <code>$full_time</code> — дата и время\n"
            "<code>$account_name</code>, <code>$account_id</code> — ваш аккаунт\n"
            "<code>$order_id</code>, <code>$order_link</code>, <code>$order_title</code> — заказ.\n\n"
            "Для отзывов: <code>$stars</code>, <code>$rating</code>, "
            "<code>$review_text</code>, <code>$review_reply</code>.\n\n"
            "Переменные работают в автоответчике, ручных сообщениях и ответах на отзывы.",
            reply_markup=keyboard([[("⬅️ Автоответчик", "autoreply")]]),
        )

    @router.message(AutoReplyState.text, F.text)
    async def save_autoreply_text(message: Message, state: FSMContext) -> None:
        value = message.text.strip()
        if not value or len(value) > 1500:
            await message.answer("Текст должен содержать от 1 до 1500 символов.")
            return
        await db.set_autoreply_text(message.from_user.id, value)
        await state.clear()
        await message.answer("✅ Текст автоответа сохранён.")
        await show_autoreply(message, message.from_user.id)

    async def show_review_replies(target: Message, user_id: int) -> None:
        row = await db.get_user(user_id)
        previews = "\n".join(
            f"{'⭐' * stars}: <code>{html.escape(clipped(row[f'review_reply_{stars}'], 150))}</code>"
            for stars in range(1, 6)
        )
        await target.answer(
            "⭐ <b>Автоответы на отзывы</b>\n"
            "Для каждой оценки используется отдельный шаблон. При изменении отзыва ответ обновляется.\n\n"
            f"{previews}",
            reply_markup=keyboard([
                [(f"{bool_icon(row['review_reply_enabled'])} Автоответы", "toggle:review_reply_enabled")],
                [("⭐ 1", "review_template:1"), ("⭐⭐ 2", "review_template:2")],
                [("⭐⭐⭐ 3", "review_template:3"), ("⭐⭐⭐⭐ 4", "review_template:4")],
                [("⭐⭐⭐⭐⭐ 5", "review_template:5")],
                [("🧪 Проверить шаблон", "review_preview_menu")],
                [("🧩 Переменные", "variables"), ("⬅️ Назад", "autoreply")],
            ]),
        )

    @router.callback_query(F.data == "review_replies")
    async def review_replies(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_review_replies(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "review_preview_menu")
    async def review_preview_menu(callback: CallbackQuery) -> None:
        await callback.answer()
        await callback.message.answer(
            "🧪 <b>Проверка автоответа на отзыв</b>\n\n"
            "Выберите оценку. Бот подставит тестовые данные, но ничего не отправит на FunPay.",
            reply_markup=keyboard([
                [("⭐ 1", "review_preview:1"), ("⭐⭐ 2", "review_preview:2")],
                [("⭐⭐⭐ 3", "review_preview:3"), ("⭐⭐⭐⭐ 4", "review_preview:4")],
                [("⭐⭐⭐⭐⭐ 5", "review_preview:5")],
                [("⬅️ Автоответы", "review_replies")],
            ]),
        )

    @router.callback_query(F.data.startswith("review_preview:"))
    async def review_preview(callback: CallbackQuery) -> None:
        stars = int(callback.data.split(":", 1)[1])
        row = await db.get_user(callback.from_user.id)
        runtime = manager.get(callback.from_user.id)
        await callback.answer()
        if not row or stars not in range(1, 6):
            await callback.message.answer("Шаблон не найден.")
            return

        class PreviewReview:
            text = "Всё получил, спасибо!"
            reply = ""

            def __init__(self, value: int):
                self.stars = value

        class PreviewOrder:
            id = "TEST1234"
            buyer_username = "Покупатель"
            chat_id = 123456
            title = "Тестовый лот"

            def __init__(self, review: PreviewReview):
                self.review = review

        review = PreviewReview(stars)
        order = PreviewOrder(review)
        rendered = normalize_review_reply(
            render_template(
                row[f"review_reply_{stars}"],
                order=order,
                review=review,
                account=runtime.account if runtime else None,
            )
        )
        await callback.message.answer(
            f"🧪 <b>Предпросмотр для {'⭐' * stars}</b>\n\n"
            f"<pre>{html.escape(rendered or '[пустой ответ]')}</pre>",
            reply_markup=keyboard([
                [("✏️ Изменить", f"review_template:{stars}")],
                [("⬅️ Выбрать оценку", "review_preview_menu")],
            ]),
        )

    @router.callback_query(F.data.startswith("review_template:"))
    async def review_template(callback: CallbackQuery, state: FSMContext) -> None:
        stars = int(callback.data.split(":", 1)[1])
        await callback.answer()
        await state.clear()
        await state.update_data(stars=stars)
        await state.set_state(AutoReplyState.review_text)
        await callback.message.answer(
            f"Отправьте шаблон ответа для оценки {'⭐' * stars}. До 999 символов и 10 строк."
        )

    @router.message(AutoReplyState.review_text, F.text)
    async def save_review_template(message: Message, state: FSMContext) -> None:
        if (getattr(message.bot, "miniapp_owner", False) is True
                and (len(message.text) > 999 or len(message.text.splitlines()) > 10)):
            await message.answer("Шаблон должен содержать не больше 999 символов и 10 строк.")
            return
        value = normalize_review_reply(message.text)
        if not value:
            await message.answer("Шаблон не может быть пустым.")
            return
        data = await state.get_data()
        await db.set_review_reply(message.from_user.id, data["stars"], value)
        await state.clear()
        await show_review_replies(message, message.from_user.id)

    async def show_auto_raise(target: Message, user_id: int) -> None:
        row = await db.get_user(user_id)
        runtime = manager.get(user_id)
        if not row:
            return
        last = runtime.last_raise_at.strftime("%d.%m %H:%M:%S") if runtime and runtime.last_raise_at else "ещё не было"
        summary = html.escape(runtime.last_raise_summary) if runtime else "Runner остановлен"
        await target.answer(
            "🆙 <b>Автоподнятие лотов</b>\n"
            f"Состояние: {bool_icon(row['auto_raise_enabled'])}\n"
            f"Последний запуск: <code>{last}</code>\n"
            f"Результат: <code>{summary}</code>\n\n"
            "Категории определяются автоматически по активным лотам профиля. "
            "Следующая попытка назначается по таймеру FunPay.",
            reply_markup=keyboard([
                [(f"{bool_icon(row['auto_raise_enabled'])} Автоподнятие", "toggle:auto_raise_enabled")],
                [("🆙 Поднять сейчас", "raise_now")],
                [("⬅️ Меню", "menu")],
            ]),
        )

    @router.callback_query(F.data == "auto_raise")
    async def auto_raise(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_auto_raise(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "raise_now")
    async def raise_now(callback: CallbackQuery) -> None:
        await callback.answer("Поднимаю лоты…")
        try:
            result = await manager.raise_lots_now(callback.from_user.id)
        except Exception as exc:
            logger.exception("Ручное поднятие лотов не удалось")
            await callback.message.answer(f"❌ Не удалось поднять лоты: {html.escape(clipped(exc, 500))}")
            return
        await callback.message.answer(result, reply_markup=keyboard([[("⬅️ Автоподнятие", "auto_raise")]]))

    async def show_playerok_plugins(target: Message, user_id: int) -> None:
        plugin_runtime = manager.playerok_plugins.runtimes.get(user_id)
        plugins = list(plugin_runtime.plugins.values()) if plugin_runtime else []
        await target.answer(
            "🧩 <b>Плагины Playerok</b>\n"
            f"Установлено: <b>{len(plugins)}</b>\n\n"
            "Каталог содержит официальные расширения и публикации пользователей. "
            "Настройки каждого установленного плагина доступны постоянно в его карточке.",
            reply_markup=keyboard([
                [("🧭 Каталог плагинов", "po_plugin_catalog:0")],
                [(f"🧩 Мои плагины ({len(plugins)})", "po_my_plugins")],
                [("➕ Загрузить плагин", "po_plugin_upload_warning")],
                [("📚 Документация", "po_plugin_docs")],
                [("⬅️ Меню", "menu")],
            ]),
        )

    @router.callback_query(F.data == "po_plugins")
    async def playerok_plugins(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_playerok_plugins(callback.message, callback.from_user.id)

    async def show_playerok_my_plugins(target: Message, user_id: int) -> None:
        plugin_runtime = manager.playerok_plugins.runtimes.get(user_id)
        plugins = list(plugin_runtime.plugins.values()) if plugin_runtime else []
        rows = [
            [(
                f"{'✅' if plugin.enabled else '❌'} {clipped(plugin.name, 27)} v{clipped(plugin.version, 9)}",
                f"po_pi:{plugin.uuid}",
            )]
            for plugin in plugins
        ]
        rows.append([("⬅️ Плагины", "po_plugins")])
        await target.answer(
            "🧩 <b>Мои плагины Playerok</b>\n\n"
            + ("Выберите плагин." if plugins else "Пока ничего не установлено."),
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data == "po_my_plugins")
    async def playerok_my_plugins(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_playerok_my_plugins(callback.message, callback.from_user.id)

    async def show_playerok_plugin_catalog(
        target: Message, user_id: int, page: int = 0
    ) -> None:
        page = max(0, page)
        offset = page * PLUGIN_CATALOG_PAGE_SIZE
        catalog, total = await db.list_playerok_catalog_plugins(
            PLUGIN_CATALOG_PAGE_SIZE, offset
        )
        if not catalog and page:
            page = max(0, (total - 1) // PLUGIN_CATALOG_PAGE_SIZE)
            offset = page * PLUGIN_CATALOG_PAGE_SIZE
            catalog, total = await db.list_playerok_catalog_plugins(
                PLUGIN_CATALOG_PAGE_SIZE, offset
            )
        plugin_runtime = manager.playerok_plugins.runtimes.get(user_id)
        installed = set(plugin_runtime.plugins) if plugin_runtime else set()
        rows = [
            [(
                (
                    f"{'✅' if item['uuid'] in installed else ('🛡' if item['is_official'] else '🧩')} "
                    f"{clipped(item['name'], 27)} v{clipped(item['version'], 8)}"
                ),
                f"po_pc_view:{item['uuid']}:{page}",
            )]
            for item in catalog
        ]
        navigation = []
        if page:
            navigation.append(("◀️", f"po_plugin_catalog:{page - 1}"))
        if offset + len(catalog) < total:
            navigation.append(("▶️", f"po_plugin_catalog:{page + 1}"))
        if navigation:
            rows.append(navigation)
        rows.append([("⬅️ Плагины", "po_plugins")])
        await target.answer(
            "🧭 <b>Каталог плагинов Playerok</b>\n\n"
            f"Публикаций: <b>{total}</b> · страница <b>{page + 1}</b>.\n"
            "🛡 — официальный · 🧩 — сообщество · ✅ — установлен.\n\n"
            "⚠️ Публикации сообщества не модерируются: перед установкой скачайте и проверьте исходник.",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data.startswith("po_plugin_catalog:"))
    async def playerok_plugin_catalog(callback: CallbackQuery) -> None:
        await callback.answer()
        try:
            page = int(callback.data.rsplit(":", 1)[1])
        except ValueError:
            page = 0
        await show_playerok_plugin_catalog(callback.message, callback.from_user.id, page)

    @router.callback_query(F.data.startswith("po_pc_view:"))
    async def playerok_catalog_details(callback: CallbackQuery) -> None:
        _, uuid, raw_page = callback.data.split(":", 2)
        item = await db.get_playerok_catalog_plugin(uuid)
        if not item:
            await callback.answer("Публикация не найдена", show_alert=True)
            return
        await callback.answer()
        plugin_runtime = manager.playerok_plugins.runtimes.get(callback.from_user.id)
        installed = bool(plugin_runtime and uuid in plugin_runtime.plugins)
        rows = [[(
            "🧩 Открыть установленный" if installed else "⬇️ Установить",
            f"po_pi:{uuid}" if installed else f"po_pc_ask:{uuid}",
        )]]
        rows.append([("📥 Скачать исходник", f"po_pc_source:{uuid}")])
        rows.append([("⬅️ Каталог", f"po_plugin_catalog:{raw_page}")])
        badge = "🛡 <b>Официальный плагин</b>" if item["is_official"] else "🧩 Плагин сообщества"
        await callback.message.answer(
            f"{badge}\n\n"
            f"<b>{html.escape(item['name'])}</b> v{html.escape(item['version'])}\n"
            f"<i>{html.escape(item['short_description'])}</i>\n\n"
            f"{html.escape(item['description'])}\n\n"
            f"Автор: <b>{html.escape(item['publisher_name'])}</b>\n"
            f"Установок: <b>{item['install_count']}</b>\n"
            f"UUID: <code>{uuid}</code>",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data.startswith("po_pc_source:"))
    async def playerok_catalog_source(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        item = await db.get_playerok_catalog_plugin(uuid)
        if not item:
            await callback.answer("Исходник недоступен", show_alert=True)
            return
        await callback.answer("Отправляю файл…")
        await callback.message.answer_document(
            BufferedInputFile(item["source"].encode("utf-8"), filename=item["filename"]),
            caption=f"Исходник Playerok-плагина <b>{html.escape(item['name'])}</b>. Проверьте его перед установкой.",
        )

    @router.callback_query(F.data.startswith("po_pc_ask:"))
    async def playerok_catalog_install_ask(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        item = await db.get_playerok_catalog_plugin(uuid)
        if not item:
            await callback.answer("Плагин недоступен", show_alert=True)
            return
        await callback.answer()
        await callback.message.answer(
            f"Установить <b>{html.escape(item['name'])}</b>?\n\n"
            "Плагин выполняется внутри процесса бота и получит доступ к Playerok-аккаунту, "
            "сети и возможностям Python-процесса. Каталог не гарантирует безопасность кода.",
            reply_markup=keyboard([
                [("📥 Скачать и проверить", f"po_pc_source:{uuid}")],
                [("Я доверяю — установить", f"po_pc_install:{uuid}")],
                [("Отмена", f"po_pc_view:{uuid}:0")],
            ]),
        )

    @router.callback_query(F.data.startswith("po_pc_install:"))
    async def playerok_catalog_install(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        item = await db.get_playerok_catalog_plugin(uuid)
        runtime = await require_playerok_runtime(callback.message, callback.from_user.id)
        if not item or not runtime:
            return
        if manager.playerok_plugins.is_enabled(callback.from_user.id, uuid) or (
            manager.playerok_plugins.runtimes.get(callback.from_user.id)
            and uuid in manager.playerok_plugins.runtimes[callback.from_user.id].plugins
        ):
            await callback.answer("Плагин уже установлен", show_alert=True)
            return
        await callback.answer("Устанавливаю…")
        try:
            plugin = await manager.playerok_plugins.install(
                callback.from_user.id, item["filename"], item["source"], runtime
            )
        except Exception as exc:
            logger.exception("Не установлен Playerok-плагин из каталога")
            await callback.message.answer(f"❌ Установка не выполнена: {html.escape(clipped(exc, 600))}")
            return
        await db.increment_playerok_catalog_install(uuid)
        await callback.message.answer(
            f"✅ Playerok-плагин <b>{html.escape(plugin.name)}</b> установлен.",
            reply_markup=keyboard([[('⚙️ Открыть плагин', f"po_pi:{uuid}")]]),
        )

    @router.callback_query(F.data == "po_plugin_docs")
    async def playerok_plugin_docs(callback: CallbackQuery) -> None:
        await callback.answer()
        await callback.message.answer(
            "📚 <b>Playerok Plugin SDK</b>\n\n"
            "Плагины — одиночные UTF-8 файлы Python до 512 КБ. Они получают события сообщений, "
            "сделок, отзывов и периодический тик, а настройки строятся автоматически из SETTINGS.",
            reply_markup=keyboard([
                [("🚀 Быстрый старт", "po_docs:start"), ("🧱 Структура", "po_docs:structure")],
                [("⚡ Хуки", "po_docs:hooks"), ("⚙️ Настройки", "po_docs:settings")],
                [("🧭 Каталог", "po_docs:catalog")],
                [("📥 Скачать полную документацию", "po_docs_download")],
                [("🛡 Безопасность", "po_docs:safety")],
                [("⬅️ Плагины", "po_plugins")],
            ]),
        )

    @router.callback_query(F.data == "po_docs_download")
    async def playerok_plugin_docs_download(callback: CallbackQuery) -> None:
        if not PLAYEROK_PLUGIN_DOCUMENTATION_PATH.is_file():
            await callback.answer("Файл документации отсутствует", show_alert=True)
            return
        await callback.answer("Отправляю документацию…")
        await callback.message.answer_document(
            FSInputFile(PLAYEROK_PLUGIN_DOCUMENTATION_PATH),
            caption="Полная документация Playerok Plugin SDK. Её можно передать нейросети вместе с заданием на плагин.",
        )

    @router.callback_query(F.data.startswith("po_docs:"))
    async def playerok_plugin_docs_page(callback: CallbackQuery) -> None:
        await callback.answer()
        page = callback.data.split(":", 1)[1]
        pages = {
            "start": (
                "🚀 <b>Быстрый старт</b>\n\n"
                "1. Возьмите шаблон из скачиваемой документации.\n"
                "2. Создайте новый UUID4 и заполните метаданные.\n"
                "3. Объявите SETTINGS, ACTIONS и все списки BIND_TO_*.\n"
                "4. Загрузите .py через «Плагины → Загрузить плагин».\n"
                "5. Проверьте настройки и события на тестовом аккаунте."
            ),
            "structure": (
                "🧱 <b>Структура</b>\n\n"
                "Обязательны NAME, VERSION, DESCRIPTION, CREDITS, UUID, SETTINGS_PAGE, SETTINGS, "
                "ACTIONS, BIND_TO_DELETE и все списки хуков. Обработчик получает ctx; "
                "аккаунт доступен как <code>ctx.account</code>, настройки — <code>ctx.get_setting()</code>."
            ),
            "hooks": (
                "⚡ <b>Хуки</b>\n\n"
                "<code>BIND_TO_START</code>, <code>BIND_TO_STOP</code>, <code>BIND_TO_TICK</code>, "
                "<code>BIND_TO_NEW_MESSAGE</code>, <code>BIND_TO_DEAL_CHANGED</code>, "
                "<code>BIND_TO_NEW_REVIEW</code>, <code>BIND_TO_SETTING_CHANGED</code>.\n\n"
                "Допускаются def и async def. Синхронные функции выполняются вне event loop."
            ),
            "settings": (
                "⚙️ <b>Настройки</b>\n\n"
                "SETTINGS поддерживает типы bool, int, str и choice. Бот автоматически создаёт "
                "постоянную кнопку «Настройки», проверяет значения и сохраняет их в PostgreSQL. "
                "ACTIONS добавляет кнопки ручных действий на ту же страницу."
            ),
            "catalog": (
                "🧭 <b>Публикация</b>\n\n"
                "Установите и проверьте свой плагин, откройте его карточку, нажмите «Опубликовать» "
                "и добавьте описание назначения, настройки, зависимостей и ограничений. "
                "Чужой или официальный UUID перезаписать нельзя."
            ),
            "safety": (
                "🛡 <b>Безопасность</b>\n\n"
                "Плагин — исполняемый Python-код с доступом к Playerok-сессии и окружению процесса. "
                "Проверяйте исходник, не сохраняйте cookie и прокси в коде или логах. "
                "Официального стабильного Playerok API нет, поэтому обрабатывайте ошибки сети и изменения схемы."
            ),
        }
        text = pages.get(page)
        if not text:
            await callback.message.answer("Раздел документации не найден.")
            return
        await callback.message.answer(text, reply_markup=keyboard([[('⬅️ Документация', 'po_plugin_docs')]]))

    @router.callback_query(F.data == "po_plugin_upload_warning")
    async def playerok_plugin_upload_warning(callback: CallbackQuery) -> None:
        await callback.answer()
        await callback.message.answer(
            "⚠️ <b>Внимание</b>\n"
            "Playerok-плагин выполняется с правами процесса бота и получает доступ к аккаунту. "
            "Продолжайте только если доверяете автору и проверили исходный код.",
            reply_markup=keyboard([
                [("Я понимаю риск", "po_plugin_upload_confirm")],
                [("Отмена", "po_plugins")],
            ]),
        )

    @router.callback_query(F.data == "po_plugin_upload_confirm")
    async def playerok_plugin_upload_confirm(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        if not await require_playerok_runtime(callback.message, callback.from_user.id):
            return
        await state.clear()
        await state.set_state(PlayerokPluginState.file)
        await callback.message.answer("Отправьте одиночный UTF-8 файл Playerok-плагина .py до 512 КБ. Для отмены: /cancel")

    @router.message(PlayerokPluginState.file)
    async def playerok_plugin_upload_file(message: Message, state: FSMContext) -> None:
        document = message.document
        if not document or not (document.file_name or "").lower().endswith(".py"):
            await message.answer("❌ Отправьте документ с расширением .py.")
            return
        if document.file_size and document.file_size > 512 * 1024:
            await message.answer("❌ Размер плагина не должен превышать 512 КБ.")
            return
        runtime = await require_playerok_runtime(message, message.from_user.id)
        if not runtime:
            await state.clear()
            return
        buffer = BytesIO()
        await message.bot.download(document, destination=buffer)
        try:
            source = buffer.getvalue().decode("utf-8-sig")
            plugin = await manager.playerok_plugins.install(
                message.from_user.id, document.file_name, source, runtime
            )
        except UnicodeDecodeError:
            await message.answer("❌ Файл должен быть текстовым UTF-8 Python-модулем.")
            return
        except PlayerokPluginValidationError as exc:
            await message.answer(f"❌ Плагин отклонён: {html.escape(str(exc))}")
            return
        except Exception as exc:
            logger.exception("Не удалось установить Playerok-плагин")
            await message.answer(f"❌ Ошибка установки: {html.escape(clipped(exc, 600))}")
            return
        await state.clear()
        await message.answer(f"✅ Playerok-плагин <b>{html.escape(plugin.name)}</b> установлен.")
        await show_playerok_my_plugins(message, message.from_user.id)

    async def show_playerok_plugin_info(target: Message, user_id: int, uuid: str) -> None:
        runtime = manager.playerok_plugins.runtimes.get(user_id)
        plugin = runtime.plugins.get(uuid) if runtime else None
        if not plugin:
            await target.answer("Плагин не найден.")
            return
        publication = await db.get_playerok_catalog_plugin(uuid)
        rows = []
        if plugin.settings_page:
            rows.append([("⚙️ Настройки", f"po_ps:{uuid}")])
        publication_status = "Не опубликован"
        if publication:
            if publication["is_official"]:
                publication_status = "🛡 официальная публикация"
                rows.append([("🧭 Открыть в каталоге", f"po_pc_view:{uuid}:0")])
            elif publication["owner_telegram_id"] == user_id:
                publication_status = "✅ опубликован вами"
                rows.append([("📝 Обновить публикацию", f"po_pub_start:{uuid}")])
                rows.append([("Убрать из каталога", f"po_unpub_ask:{uuid}")])
            else:
                publication_status = "Опубликован другим пользователем"
                rows.append([("🧭 Открыть в каталоге", f"po_pc_view:{uuid}:0")])
        elif uuid not in PLAYEROK_READY_PLUGIN_BY_UUID:
            rows.append([("🌐 Опубликовать в каталоге", f"po_pub_start:{uuid}")])
        rows.extend([
            [("Выключить" if plugin.enabled else "Включить", f"po_pt:{uuid}")],
            [("🗑 Удалить", f"po_pd_ask:{uuid}")],
            [("⬅️ Мои плагины", "po_my_plugins")],
        ])
        hooks_count = sum(len(value) for value in plugin.hooks.values())
        await target.answer(
            f"🧩 <b>{html.escape(plugin.name)}</b> v{html.escape(plugin.version)}\n"
            f"{html.escape(plugin.description)}\n\n"
            f"Автор: {html.escape(plugin.credits)}\n"
            f"UUID: <code>{plugin.uuid}</code>\n"
            f"Хуков: <b>{hooks_count}</b> · действий: <b>{len(plugin.actions)}</b>\n"
            f"Настройки: {bool_icon(plugin.settings_page)}\n"
            f"Каталог: {html.escape(publication_status)}\n"
            f"Состояние: {bool_icon(plugin.enabled)}",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data.startswith("po_pi:"))
    async def playerok_plugin_info(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await show_playerok_plugin_info(callback.message, callback.from_user.id, callback.data.split(":", 1)[1])

    async def show_playerok_plugin_settings(target: Message, user_id: int, uuid: str) -> None:
        runtime = manager.playerok_plugins.runtimes.get(user_id)
        plugin = runtime.plugins.get(uuid) if runtime else None
        if not plugin or not plugin.settings_page:
            await target.answer("Страница настроек не найдена.")
            return
        values = runtime.settings.get(uuid, {})
        rows = []
        for index, (key, spec) in enumerate(plugin.settings_schema.items()):
            value = values.get(key, spec["default"])
            rows.append([(
                f"{spec['label']}: {clipped(playerok_setting_label(spec, value), 22)}",
                f"po_pset:{uuid}:{index}",
            )])
        for index, action in enumerate(plugin.actions.values()):
            rows.append([(action["label"], f"po_pact:{uuid}:{index}")])
        rows.append([("⬅️ К плагину", f"po_pi:{uuid}")])
        await target.answer(
            f"⚙️ <b>Настройки: {html.escape(plugin.name)}</b>\n\n"
            "Нажмите настройку для изменения. Значения сохраняются в PostgreSQL и восстанавливаются после перезапуска.",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data.startswith("po_ps:"))
    async def playerok_plugin_settings(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_playerok_plugin_settings(callback.message, callback.from_user.id, callback.data.split(":", 1)[1])

    @router.callback_query(F.data.startswith("po_pset:"))
    async def playerok_plugin_setting_change(callback: CallbackQuery, state: FSMContext) -> None:
        _, uuid, raw_index = callback.data.split(":", 2)
        runtime = manager.playerok_plugins.runtimes.get(callback.from_user.id)
        plugin = runtime.plugins.get(uuid) if runtime else None
        if not plugin or not plugin.enabled:
            await callback.answer("Сначала включите плагин", show_alert=True)
            return
        items = list(plugin.settings_schema.items())
        try:
            key, spec = items[int(raw_index)]
        except (ValueError, IndexError):
            await callback.answer("Настройка не найдена", show_alert=True)
            return
        current = runtime.settings.get(uuid, {}).get(key, spec["default"])
        if spec["type"] == "bool":
            await manager.playerok_plugins.set_setting(callback.from_user.id, uuid, key, not bool(current))
            await callback.answer("Сохранено")
            await show_playerok_plugin_settings(callback.message, callback.from_user.id, uuid)
            return
        if spec["type"] == "choice":
            choices = list(spec["choices"])
            index = choices.index(str(current)) if str(current) in choices else -1
            await manager.playerok_plugins.set_setting(callback.from_user.id, uuid, key, choices[(index + 1) % len(choices)])
            await callback.answer("Выбран следующий вариант")
            await show_playerok_plugin_settings(callback.message, callback.from_user.id, uuid)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(PlayerokPluginState.setting_value)
        await state.update_data(po_plugin_uuid=uuid, po_plugin_setting=key)
        constraints = (
            f"от {spec.get('min', '−∞')} до {spec.get('max', '+∞')}"
            if spec["type"] == "int"
            else f"от {spec.get('min_length', 0)} до {spec.get('max_length', 2000)} символов"
        )
        await callback.message.answer(
            f"Введите новое значение «<b>{html.escape(spec['label'])}</b>» ({constraints}). Для отмены: /cancel"
        )

    @router.message(PlayerokPluginState.setting_value, F.text)
    async def playerok_plugin_setting_save(message: Message, state: FSMContext) -> None:
        data = await state.get_data()
        uuid = data.get("po_plugin_uuid")
        key = data.get("po_plugin_setting")
        if not uuid or not key:
            await state.clear()
            return
        try:
            await manager.playerok_plugins.set_setting(message.from_user.id, uuid, key, message.text)
        except (KeyError, ValueError) as exc:
            await message.answer(f"❌ Значение не сохранено: {html.escape(str(exc))}")
            return
        await state.clear()
        await message.answer("✅ Настройка сохранена.")
        await show_playerok_plugin_settings(message, message.from_user.id, uuid)

    @router.callback_query(F.data.startswith("po_pact:"))
    async def playerok_plugin_action(callback: CallbackQuery) -> None:
        _, uuid, raw_index = callback.data.split(":", 2)
        runtime = manager.playerok_plugins.runtimes.get(callback.from_user.id)
        plugin = runtime.plugins.get(uuid) if runtime else None
        if not plugin or not plugin.enabled:
            await callback.answer("Сначала включите плагин", show_alert=True)
            return
        actions = list(plugin.actions)
        try:
            action_id = actions[int(raw_index)]
        except (ValueError, IndexError):
            await callback.answer("Действие не найдено", show_alert=True)
            return
        await callback.answer("Выполняю…")
        try:
            result = await manager.playerok_plugins.run_action(callback.from_user.id, uuid, action_id)
        except Exception as exc:
            logger.exception("Ошибка действия Playerok-плагина %s", uuid)
            await callback.message.answer(f"❌ Действие завершилось ошибкой: <code>{html.escape(clipped(exc, 700))}</code>")
            return
        if result is not None:
            await callback.message.answer(clipped(str(result), 3900))
        await show_playerok_plugin_settings(callback.message, callback.from_user.id, uuid)

    @router.callback_query(F.data.startswith("po_pt:"))
    async def playerok_plugin_toggle(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        try:
            enabled = await manager.playerok_plugins.toggle(callback.from_user.id, uuid)
        except KeyError:
            await callback.answer("Плагин не найден", show_alert=True)
            return
        await callback.answer("Плагин включён" if enabled else "Плагин выключен")
        await show_playerok_plugin_info(callback.message, callback.from_user.id, uuid)

    @router.callback_query(F.data.startswith("po_pd_ask:"))
    async def playerok_plugin_delete_ask(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        await callback.answer()
        await callback.message.answer(
            "Удалить Playerok-плагин, его исходник и настройки?",
            reply_markup=keyboard([[("Да, удалить", f"po_pd_do:{uuid}"), ("Отмена", f"po_pi:{uuid}")]]),
        )

    @router.callback_query(F.data.startswith("po_pd_do:"))
    async def playerok_plugin_delete(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        await callback.answer("Удаляю…")
        await manager.playerok_plugins.delete(callback.from_user.id, uuid)
        await callback.message.answer("✅ Playerok-плагин удалён.")
        await show_playerok_my_plugins(callback.message, callback.from_user.id)

    @router.callback_query(F.data.startswith("po_pub_start:"))
    async def playerok_catalog_publish_start(callback: CallbackQuery, state: FSMContext) -> None:
        uuid = callback.data.split(":", 1)[1]
        plugin = await db.get_playerok_plugin(callback.from_user.id, uuid)
        publication = await db.get_playerok_catalog_plugin(uuid)
        if not plugin:
            await callback.answer("Установленный плагин не найден", show_alert=True)
            return
        if publication and (publication["is_official"] or publication["owner_telegram_id"] != callback.from_user.id):
            await callback.answer("Этот UUID уже опубликован другим автором", show_alert=True)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(PlayerokCatalogPublishState.description)
        await state.update_data(po_catalog_uuid=uuid)
        await callback.message.answer(
            f"Отправьте описание Playerok-плагина: назначение, настройка, команды/действия, "
            f"зависимости и ограничения. От {PLUGIN_CATALOG_DESCRIPTION_MIN} до {PLUGIN_CATALOG_DESCRIPTION_MAX} символов.\n\nДля отмены: /cancel"
        )

    @router.message(PlayerokCatalogPublishState.description, F.text)
    async def playerok_catalog_publish_description(message: Message, state: FSMContext) -> None:
        try:
            description = validate_catalog_description(message.text or "")
        except ValueError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        uuid = (await state.get_data()).get("po_catalog_uuid")
        plugin = await db.get_playerok_plugin(message.from_user.id, uuid) if uuid else None
        if not plugin:
            await state.clear()
            await message.answer("❌ Плагин больше не установлен.")
            return
        await state.update_data(po_catalog_description=description)
        await message.answer(
            "🔎 <b>Предпросмотр публикации Playerok</b>\n\n"
            f"<b>{html.escape(plugin['name'])}</b> v{html.escape(plugin['version'])}\n"
            f"<i>{html.escape(plugin['description'])}</i>\n\n"
            f"{html.escape(description)}\n\n"
            f"Публичный автор: <b>{html.escape(telegram_publisher_name(message.from_user))}</b>",
            reply_markup=keyboard([[("✅ Опубликовать", f"po_pub_do:{uuid}"), ("Отмена", f"po_pi:{uuid}")]]),
        )

    @router.callback_query(F.data.startswith("po_pub_do:"))
    async def playerok_catalog_publish_do(callback: CallbackQuery, state: FSMContext) -> None:
        uuid = callback.data.split(":", 1)[1]
        data = await state.get_data()
        if data.get("po_catalog_uuid") != uuid or not data.get("po_catalog_description"):
            await callback.answer("Сессия публикации истекла", show_alert=True)
            return
        published = await db.publish_playerok_catalog_plugin(
            callback.from_user.id,
            uuid,
            telegram_publisher_name(callback.from_user),
            data["po_catalog_description"],
        )
        await state.clear()
        await callback.answer("Опубликовано" if published else "Публикация не выполнена", show_alert=not published)
        if published:
            await callback.message.answer("✅ Playerok-плагин опубликован в общем каталоге.", reply_markup=keyboard([[('🧭 Открыть', f"po_pc_view:{uuid}:0")]]))

    @router.callback_query(F.data.startswith("po_unpub_ask:"))
    async def playerok_catalog_unpublish_ask(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        item = await db.get_playerok_catalog_plugin(uuid)
        if not item or item["owner_telegram_id"] != callback.from_user.id or item["is_official"]:
            await callback.answer("Удалить эту публикацию нельзя", show_alert=True)
            return
        await callback.answer()
        await callback.message.answer(
            f"Убрать <b>{html.escape(item['name'])}</b> из каталога Playerok? Установленные копии останутся.",
            reply_markup=keyboard([[("Да, убрать", f"po_unpub_do:{uuid}"), ("Отмена", f"po_pi:{uuid}")]]),
        )

    @router.callback_query(F.data.startswith("po_unpub_do:"))
    async def playerok_catalog_unpublish_do(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        removed = await db.unpublish_playerok_catalog_plugin(callback.from_user.id, uuid)
        await callback.answer("Публикация удалена" if removed else "Публикация не найдена")
        await show_playerok_plugin_info(callback.message, callback.from_user.id, uuid)

    async def show_ai_plugin_builder(target: Message, user_id: int) -> None:
        settings = await db.get_plugin_builder_settings(user_id)
        configured = bool(settings["api_token_enc"] and settings["model_id"])
        running = user_id in ai_builder_jobs
        await target.answer(
            "✨ <b>AI-конструктор плагинов</b>\n\n"
            "Опишите нужный FunPay-плагин обычным текстом. Бот передаст модели полную "
            "документацию, создаст исходник, затем отдельным этапом проверит синтаксис и "
            "соответствие контракту. Успешный результат автоматически появится в «Мои плагины».\n\n"
            "⚠️ Сгенерированный Python-код выполняется с правами процесса бота. Конструктор "
            "блокирует несколько особо опасных конструкций, но перед публикацией всё равно "
            "рекомендуется проверить исходник.\n\n"
            f"Настройки API: {'✅ готовы' if configured else '❌ не заполнены'}\n"
            f"Задача: {'🤖 выполняется' if running else 'свободен'}",
            reply_markup=keyboard([
                [("✨ Перейти к созданию", "ai_builder_create")],
                [("⚙️ Настройки", "ai_builder_settings")],
                [("⬅️ Плагины", "plugins")],
            ]),
        )

    async def show_ai_plugin_builder_settings(target: Message, user_id: int) -> None:
        settings = await db.get_plugin_builder_settings(user_id)
        await target.answer(
            "⚙️ <b>Настройки AI-конструктора</b>\n\n"
            f"Base URL: <code>{html.escape(str(settings['api_base_url']))}</code>\n"
            f"API-токен: <code>{AI_BUILDER_TOKEN_MASK if settings['api_token_enc'] else 'не задан'}</code>\n"
            f"ID модели: <code>{html.escape(str(settings['model_id'] or 'не задан'))}</code>\n\n"
            "Используется официальный Anthropic SDK. Для совместимого прокси укажите его HTTPS Base URL.",
            reply_markup=keyboard([
                [("🌐 Изменить Base URL", "ai_builder_set:base")],
                [("🔑 Изменить API-токен", "ai_builder_set:token")],
                [("🧠 Изменить ID модели", "ai_builder_set:model")],
                [("⬅️ Конструктор", "ai_builder")],
            ]),
        )

    async def ai_generation_timer(
        status_message: Message,
        phase: dict[str, str],
        stop_event: asyncio.Event,
    ) -> None:
        started = asyncio.get_running_loop().time()
        while not stop_event.is_set():
            elapsed = int(asyncio.get_running_loop().time() - started)
            try:
                await status_message.edit_text(
                    "🤖 <b>Думаю…</b>\n"
                    f"⏱ Прошло: <b>{elapsed} сек.</b>\n"
                    f"{phase['label']}"
                )
            except TelegramBadRequest as exc:
                if "message is not modified" not in str(exc).casefold():
                    logger.warning("Не обновлён таймер AI-конструктора: %s", exc)
            except Exception:
                logger.warning("Не обновлён таймер AI-конструктора", exc_info=True)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=1)
            except TimeoutError:
                pass

    async def run_ai_plugin_generation(
        message: Message,
        request: str,
        *,
        edit_uuid: str | None = None,
    ) -> None:
        user_id = message.from_user.id
        if user_id in ai_builder_jobs:
            await message.answer("⏳ Предыдущий плагин ещё создаётся. Дождитесь результата.")
            return
        runtime = await require_runtime(message, user_id)
        if not runtime:
            return
        settings = await db.get_plugin_builder_settings(user_id)
        if not settings["api_token_enc"] or not settings["model_id"]:
            await message.answer(
                "❌ Сначала задайте API-токен и ID модели.",
                reply_markup=keyboard([[('⚙️ Открыть настройки', 'ai_builder_settings')]]),
            )
            return
        try:
            api_token = secrets.decrypt(settings["api_token_enc"])
        except (InvalidToken, ValueError) as exc:
            logger.warning("Не расшифрован токен AI-конструктора для %s", user_id)
            await message.answer(
                "❌ Сохранённый API-токен не удалось прочитать. Введите его заново в настройках."
            )
            return

        existing = await db.get_plugin(user_id, edit_uuid) if edit_uuid else None
        if edit_uuid and (not existing or not existing["ai_generated"]):
            await message.answer("❌ Редактировать через ИИ можно только созданный им плагин.")
            return
        publication = await db.get_catalog_plugin(edit_uuid) if edit_uuid else None
        ai_builder_jobs.add(user_id)
        phase = {"label": "1/2 · Создание исходника"}
        stop_event = asyncio.Event()
        status_message = await message.answer(
            "🤖 <b>Думаю…</b>\n⏱ Прошло: <b>0 сек.</b>\n1/2 · Создание исходника"
        )
        timer_task = asyncio.create_task(
            ai_generation_timer(status_message, phase, stop_event)
        )
        try:
            documentation = await asyncio.to_thread(
                PLUGIN_DOCUMENTATION_PATH.read_text, encoding="utf-8"
            )
            builder = AnthropicPluginBuilder(
                api_token,
                str(settings["api_base_url"] or AI_BUILDER_DEFAULT_API_BASE_URL),
                str(settings["model_id"]),
            )
            if existing:
                draft = await builder.edit_draft(
                    request,
                    documentation,
                    str(existing["source"]),
                    str(existing["uuid"]),
                )
            else:
                draft = await builder.create_draft(request, documentation)

            phase["label"] = "2/2 · Проверка синтаксиса и документации"
            expected_uuid = str(existing["uuid"]) if existing else None
            reviewed = await builder.review_draft(
                request,
                documentation,
                draft,
                expected_uuid=expected_uuid,
            )
            metadata = inspect_generated_source(
                reviewed.source, expected_uuid=expected_uuid
            )
            filename = (
                str(existing["filename"])
                if existing
                else generated_filename(str(metadata["NAME"]), str(metadata["UUID"]))
            )
            plugin = await manager.plugins.install(
                user_id,
                filename,
                reviewed.source,
                runtime,
            )
            await db.mark_plugin_ai_generated(
                user_id,
                plugin.uuid,
                request,
                reviewed.summary,
            )
            catalog_updated = False
            if (
                publication
                and publication["owner_telegram_id"] == user_id
                and not publication["is_official"]
            ):
                catalog_updated = await db.publish_catalog_plugin(
                    user_id,
                    plugin.uuid,
                    str(publication["publisher_name"]),
                    str(publication["description"]),
                )
        except (AIPluginBuilderError, PluginValidationError, ValueError) as exc:
            logger.warning("AI-конструктор отклонил результат для %s: %s", user_id, exc)
            await status_message.edit_text(
                "❌ <b>Плагин не создан</b>\n\n"
                f"{html.escape(clipped(exc, 1200))}\n\n"
                "Исправьте описание или настройки модели и попробуйте ещё раз.",
                reply_markup=keyboard([[('⬅️ AI-конструктор', 'ai_builder')]]),
            )
            return
        except Exception as exc:
            logger.exception("Ошибка AI-конструктора для %s", user_id)
            await status_message.edit_text(
                "❌ <b>Создание завершилось ошибкой</b>\n\n"
                f"{html.escape(clipped(exc, 1200))}",
                reply_markup=keyboard([[('⬅️ AI-конструктор', 'ai_builder')]]),
            )
            return
        finally:
            stop_event.set()
            await timer_task
            ai_builder_jobs.discard(user_id)

        action = "обновлён" if existing else "создан и установлен"
        catalog_note = "\n🌐 Опубликованная версия также обновлена." if catalog_updated else ""
        await status_message.edit_text(
            f"✅ <b>Плагин {action}</b>\n\n"
            f"🤖 <b>СГЕНЕРИРОВАНО ИИ</b>\n"
            f"<b>{html.escape(plugin.name)}</b> v{html.escape(plugin.version)}\n\n"
            f"{html.escape(clipped(reviewed.summary, 2200))}"
            f"{catalog_note}",
            reply_markup=keyboard([
                [("🧩 Открыть плагин", f"plugin_info:{plugin.uuid}")],
                [("✨ Редактировать через ИИ", f"ai_builder_edit:{plugin.uuid}")],
                [("⬅️ Мои плагины", "my_plugins")],
            ]),
        )

    async def show_plugins(target: Message, user_id: int) -> None:
        runtime = await require_runtime(target, user_id)
        if not runtime:
            return
        plugin_runtime = manager.plugins.runtimes.get(user_id)
        plugins = list(plugin_runtime.plugins.values()) if plugin_runtime else []
        rows = [
            [("🧭 Каталог плагинов", "plugin_catalog:0")],
            [(f"🧩 Мои плагины ({len(plugins)})", "my_plugins")],
            [("✨ Создать плагин", "ai_builder")],
            [("➕ Загрузить плагин", "plugin_upload_warning")],
            [("📚 Документация", "plugin_docs")],
            [("⬅️ Меню", "menu")],
        ]
        await target.answer(
            "🧩 <b>Плагины FunPayCardinal</b>\n"
            f"Установлено: <b>{len(plugins)}</b>\n\n"
            "Откройте общий каталог, создайте расширение через ИИ или загрузите "
            "собственный однофайловый .py-плагин.",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data == "plugins")
    async def plugins(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_plugins(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "ai_builder")
    async def ai_builder_menu(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await show_ai_plugin_builder(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "ai_builder_settings")
    async def ai_builder_settings(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await show_ai_plugin_builder_settings(callback.message, callback.from_user.id)

    @router.callback_query(F.data.startswith("ai_builder_set:"))
    async def ai_builder_setting_start(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        field = callback.data.split(":", 1)[1]
        prompts = {
            "base": (
                AIPluginBuilderState.api_base_url,
                "Отправьте HTTPS Base URL Anthropic API или совместимого сервиса.\n"
                f"Официальный адрес: <code>{AI_BUILDER_DEFAULT_API_BASE_URL}</code>",
            ),
            "token": (
                AIPluginBuilderState.api_token,
                "Отправьте API-токен одним сообщением. Сообщение будет удалено, а токен сохранён зашифрованным.",
            ),
            "model": (
                AIPluginBuilderState.model_id,
                "Отправьте точный ID модели, доступной у вашего API-провайдера.",
            ),
        }
        prompt = prompts.get(field)
        if not prompt:
            await callback.answer("Неизвестная настройка", show_alert=True)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(prompt[0])
        await callback.message.answer(f"{prompt[1]}\n\nДля отмены: /cancel")

    @router.message(AIPluginBuilderState.api_base_url, F.text)
    async def ai_builder_base_url_value(message: Message, state: FSMContext) -> None:
        try:
            value = validate_ai_builder_api_base_url(message.text or "")
        except ValueError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        await db.set_plugin_builder_setting(message.from_user.id, "api_base_url", value)
        await state.clear()
        await message.answer("✅ Base URL сохранён.")
        await show_ai_plugin_builder_settings(message, message.from_user.id)

    @router.message(AIPluginBuilderState.api_token, F.text)
    async def ai_builder_api_token_value(message: Message, state: FSMContext) -> None:
        token = (message.text or "").strip()
        try:
            await message.delete()
        except Exception:
            logger.warning("Не удалось удалить сообщение с API-токеном", exc_info=True)
        if not 8 <= len(token) <= 1000:
            await message.answer("❌ API-токен должен содержать от 8 до 1000 символов.")
            return
        await db.set_plugin_builder_setting(
            message.from_user.id, "api_token_enc", secrets.encrypt(token)
        )
        await state.clear()
        await message.answer("✅ API-токен сохранён в зашифрованном виде.")
        await show_ai_plugin_builder_settings(message, message.from_user.id)

    @router.message(AIPluginBuilderState.model_id, F.text)
    async def ai_builder_model_value(message: Message, state: FSMContext) -> None:
        try:
            value = validate_ai_builder_model_id(message.text or "")
        except ValueError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        await db.set_plugin_builder_setting(message.from_user.id, "model_id", value)
        await state.clear()
        await message.answer("✅ ID модели сохранён.")
        await show_ai_plugin_builder_settings(message, message.from_user.id)

    @router.callback_query(F.data == "ai_builder_create")
    async def ai_builder_create(callback: CallbackQuery, state: FSMContext) -> None:
        if callback.from_user.id in ai_builder_jobs:
            await callback.answer("Предыдущая задача ещё выполняется", show_alert=True)
            return
        settings = await db.get_plugin_builder_settings(callback.from_user.id)
        if not settings["api_token_enc"] or not settings["model_id"]:
            await callback.answer("Сначала заполните настройки API", show_alert=True)
            await show_ai_plugin_builder_settings(callback.message, callback.from_user.id)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(AIPluginBuilderState.request)
        await callback.message.answer(
            "✨ <b>Новый AI-плагин</b>\n\n"
            "Подробно опишите, что он должен делать: события FunPay, команды, настройки, внешние API, "
            "сообщения покупателю и поведение при ошибках. После отправки начнутся два этапа создания.\n\n"
            "Для отмены: /cancel"
        )

    @router.message(AIPluginBuilderState.request, F.text)
    async def ai_builder_create_request(message: Message, state: FSMContext) -> None:
        try:
            request = validate_plugin_request(message.text or "")
        except ValueError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        await state.clear()
        await run_ai_plugin_generation(message, request)

    @router.callback_query(F.data.startswith("ai_builder_edit:"))
    async def ai_builder_edit(callback: CallbackQuery, state: FSMContext) -> None:
        uuid = callback.data.split(":", 1)[1]
        row = await db.get_plugin(callback.from_user.id, uuid)
        if not row or not row["ai_generated"]:
            await callback.answer("Это не AI-плагин", show_alert=True)
            return
        if callback.from_user.id in ai_builder_jobs:
            await callback.answer("Предыдущая задача ещё выполняется", show_alert=True)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(AIPluginBuilderState.edit_request)
        await state.update_data(ai_builder_edit_uuid=uuid)
        await callback.message.answer(
            f"✨ <b>Редактирование {html.escape(row['name'])}</b>\n\n"
            "Опишите, что исправить или добавить. Модель получит текущий исходник и документацию, "
            "сохранит UUID, увеличит версию и после проверки заменит установленный плагин. "
            "Редактировать можно неограниченное число раз.\n\n"
            "Для отмены: /cancel"
        )

    @router.message(AIPluginBuilderState.edit_request, F.text)
    async def ai_builder_edit_request(message: Message, state: FSMContext) -> None:
        try:
            request = validate_plugin_request(message.text or "")
        except ValueError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        uuid = (await state.get_data()).get("ai_builder_edit_uuid")
        await state.clear()
        if not uuid:
            await message.answer("❌ Сессия редактирования истекла.")
            return
        await run_ai_plugin_generation(message, request, edit_uuid=str(uuid))

    async def show_my_plugins(target: Message, user_id: int) -> None:
        if not await require_runtime(target, user_id):
            return
        plugin_runtime = manager.plugins.runtimes.get(user_id)
        plugins = list(plugin_runtime.plugins.values()) if plugin_runtime else []
        stored_plugins = {
            str(row["uuid"]): row for row in await db.list_plugins(user_id)
        }
        rows = [
            [(
                f"{'✅' if plugin.enabled else '❌'} "
                f"{'🤖 ' if stored_plugins.get(plugin.uuid) and stored_plugins[plugin.uuid]['ai_generated'] else ''}"
                f"{clipped(plugin.name, 25)} v{clipped(plugin.version, 10)}",
                f"plugin_info:{plugin.uuid}",
            )]
            for plugin in plugins
        ]
        rows.append([("⬅️ Плагины", "plugins")])
        text = (
            "🧩 <b>Мои плагины</b>\n\n"
            "Нажмите на плагин, чтобы открыть настройки, выключить или удалить его.\n"
            "🤖 — создан AI-конструктором."
            if plugins
            else "🧩 <b>Мои плагины</b>\n\nПока ничего не установлено."
        )
        await target.answer(text, reply_markup=keyboard(rows))

    @router.callback_query(F.data == "my_plugins")
    async def my_plugins(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_my_plugins(callback.message, callback.from_user.id)

    async def show_plugin_catalog(target: Message, user_id: int, page: int = 0) -> None:
        if not await require_runtime(target, user_id):
            return
        page = max(0, page)
        catalog, total = await db.list_catalog_plugins(
            PLUGIN_CATALOG_PAGE_SIZE,
            page * PLUGIN_CATALOG_PAGE_SIZE,
        )
        total_pages = max(1, (total + PLUGIN_CATALOG_PAGE_SIZE - 1) // PLUGIN_CATALOG_PAGE_SIZE)
        if page >= total_pages:
            page = total_pages - 1
            catalog, total = await db.list_catalog_plugins(
                PLUGIN_CATALOG_PAGE_SIZE,
                page * PLUGIN_CATALOG_PAGE_SIZE,
            )
        plugin_runtime = manager.plugins.runtimes.get(user_id)
        installed = set(plugin_runtime.plugins) if plugin_runtime else set()
        rows = [
            [(
                (
                    f"{'✅' if plugin['uuid'] in installed else ('🛡' if plugin['is_official'] else ('🤖' if plugin['ai_generated'] else '🧩'))} "
                    f"{clipped(plugin['name'], 27)} v{clipped(plugin['version'], 8)}"
                ),
                f"catalog_view:{plugin['uuid']}:{page}",
            )]
            for plugin in catalog
        ]
        navigation = []
        if page > 0:
            navigation.append(("◀️", f"plugin_catalog:{page - 1}"))
        if page + 1 < total_pages:
            navigation.append(("▶️", f"plugin_catalog:{page + 1}"))
        if navigation:
            rows.append(navigation)
        rows.append([("⬅️ Плагины", "plugins")])
        await target.answer(
            "🧭 <b>Каталог плагинов</b>\n\n"
            f"Опубликовано: <b>{total}</b> · страница <b>{page + 1}/{total_pages}</b>\n"
            "🛡 — официальный · 🧩 — от сообщества · 🤖 — сгенерирован ИИ · ✅ — уже установлен.\n\n"
            "Чтобы опубликовать свой плагин, откройте его в разделе «Мои плагины». "
            "⚠️ Каталог не модерируется: изучайте описание и скачивайте исходник перед установкой.",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data.startswith("plugin_catalog:"))
    async def plugin_catalog(callback: CallbackQuery) -> None:
        await callback.answer()
        try:
            page = int(callback.data.rsplit(":", 1)[1])
        except ValueError:
            page = 0
        await show_plugin_catalog(callback.message, callback.from_user.id, page)

    @router.callback_query(F.data == "ready_plugins")
    async def legacy_ready_plugins(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_plugin_catalog(callback.message, callback.from_user.id)

    @router.callback_query(F.data.startswith("catalog_view:"))
    async def catalog_plugin_details(callback: CallbackQuery) -> None:
        await callback.answer()
        _, uuid, raw_page = callback.data.split(":", 2)
        item = await db.get_catalog_plugin(uuid)
        if not item:
            await callback.message.answer("Публикация удалена из каталога.")
            return
        try:
            page = max(0, int(raw_page))
        except ValueError:
            page = 0
        installed = bool(
            manager.plugins.runtimes.get(callback.from_user.id)
            and uuid in manager.plugins.runtimes[callback.from_user.id].plugins
        )
        rows = []
        if installed:
            rows.append([("🧩 Открыть установленный", f"plugin_info:{uuid}")])
        else:
            rows.append([("⬇️ Установить", f"catalog_install_ask:{uuid}")])
        rows.append([("📥 Скачать исходник", f"catalog_source:{uuid}")])
        rows.append([("⬅️ Каталог", f"plugin_catalog:{page}")])
        badge = (
            "🛡 <b>Официальный плагин</b>"
            if item["is_official"]
            else (
                "🤖 <b>СГЕНЕРИРОВАНО ИИ</b>\n🧩 Плагин сообщества"
                if item["ai_generated"]
                else "🧩 Плагин сообщества"
            )
        )
        await callback.message.answer(
            f"{badge}\n"
            f"<b>{html.escape(clipped(item['name'], 100))}</b> "
            f"v{html.escape(clipped(item['version'], 30))}\n"
            f"<i>{html.escape(clipped(item['short_description'], 500))}</i>\n\n"
            f"{html.escape(item['description'])}\n\n"
            f"Опубликовал: <b>{html.escape(clipped(item['publisher_name'], 100))}</b>\n"
            f"Автор в файле: {html.escape(clipped(item['credits'], 200))}\n"
            f"Установок из каталога: <b>{item['install_count']}</b>\n"
            f"UUID: <code>{item['uuid']}</code>\n"
            f"Состояние: {'✅ установлен' if installed else 'не установлен'}",
            reply_markup=keyboard(rows),
        )

    @router.callback_query(F.data.startswith("catalog_source:"))
    async def catalog_plugin_source(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        item = await db.get_catalog_plugin(uuid)
        if not item:
            await callback.answer("Публикация удалена", show_alert=True)
            return
        await callback.answer("Готовлю исходник…")
        await callback.message.answer_document(
            BufferedInputFile(item["source"].encode("utf-8"), filename=item["filename"]),
            caption=(
                f"📄 Исходник <b>{html.escape(item['name'])}</b> v{html.escape(item['version'])}.\n"
                + ("🤖 <b>СГЕНЕРИРОВАНО ИИ</b>\n" if item["ai_generated"] else "")
                + "Проверьте код перед установкой: плагины выполняются с правами процесса бота."
            ),
        )

    @router.callback_query(F.data.startswith("catalog_install_ask:"))
    async def catalog_plugin_install_ask(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        item = await db.get_catalog_plugin(uuid)
        if not item:
            await callback.answer("Публикация удалена", show_alert=True)
            return
        await callback.answer()
        await callback.message.answer(
            f"⚠️ <b>Установить {html.escape(item['name'])}?</b>\n\n"
            "Плагин получит доступ к FunPay-аккаунту, golden_key, сети, переменным окружения "
            "и возможностям процесса бота. После отдельной авторизации Telethon-плагин сможет "
            "полностью управлять подключённым Telegram-аккаунтом. Каталог не гарантирует безопасность кода.",
            reply_markup=keyboard([
                [("📥 Скачать и проверить", f"catalog_source:{uuid}")],
                [("Я доверяю — установить", f"catalog_install_do:{uuid}")],
                [("Отмена", f"catalog_view:{uuid}:0")],
            ]),
        )

    @router.callback_query(F.data.startswith("catalog_install_do:"))
    async def catalog_plugin_install(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        item = await db.get_catalog_plugin(uuid)
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not item or not runtime:
            await callback.answer("Плагин недоступен", show_alert=True)
            return
        if manager.plugins.runtimes.get(callback.from_user.id) and uuid in manager.plugins.runtimes[
            callback.from_user.id
        ].plugins:
            await callback.answer("Плагин уже установлен", show_alert=True)
            return
        await callback.answer("Устанавливаю…")
        try:
            installed_plugin = await manager.plugins.install(
                callback.from_user.id,
                item["filename"],
                item["source"],
                runtime,
            )
            if item["ai_generated"]:
                await db.mark_plugin_ai_generated(
                    callback.from_user.id,
                    installed_plugin.uuid,
                    "Установлен из общего каталога",
                    f"Копия AI-плагина автора {item['publisher_name']}",
                )
        except Exception as exc:
            logger.exception("Не удалось установить плагин из каталога %s", uuid)
            await callback.message.answer(
                f"❌ Установка не выполнена: {html.escape(clipped(exc, 600))}"
            )
            return
        await db.increment_catalog_install(uuid)
        await callback.message.answer(
            f"✅ <b>{html.escape(item['name'])}</b> установлен из каталога.",
            reply_markup=keyboard([
                [("🧩 Открыть плагин", f"plugin_info:{uuid}")],
                [("⬅️ Каталог", "plugin_catalog:0")],
            ]),
        )

    @router.callback_query(F.data == "plugin_docs")
    async def plugin_docs(callback: CallbackQuery) -> None:
        await callback.answer()
        await callback.message.answer(
            "📚 <b>Документация по плагинам</b>\n\n"
            "Здесь описаны установка, полный контракт файла, события, Telegram-интерфейс и ограничения. "
            "Начните с раздела «Быстрый старт», если создаёте первый плагин.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [
                    InlineKeyboardButton(text="🚀 Быстрый старт", callback_data="plugin_docs:start"),
                    InlineKeyboardButton(text="🧱 Структура", callback_data="plugin_docs:structure"),
                ],
                [InlineKeyboardButton(text="✨ AI-конструктор", callback_data="plugin_docs:builder")],
                [
                    InlineKeyboardButton(text="⚡ Хуки", callback_data="plugin_docs:hooks"),
                    InlineKeyboardButton(text="🤖 Telegram API", callback_data="plugin_docs:telegram"),
                ],
                [InlineKeyboardButton(text="📱 Telethon user-account", callback_data="plugin_docs:telethon")],
                [InlineKeyboardButton(text="🧭 Публикация в каталоге", callback_data="plugin_docs:catalog")],
                [InlineKeyboardButton(text="📥 Скачать полную документацию", callback_data="plugin_docs_download")],
                [InlineKeyboardButton(text="🛡 Совместимость и безопасность", callback_data="plugin_docs:safety")],
                [InlineKeyboardButton(text="🌐 Исходный FunPayCardinal", url="https://github.com/sidor0912/FunPayCardinal")],
                [InlineKeyboardButton(text="⬅️ Плагины", callback_data="plugins")],
            ]),
            disable_web_page_preview=True,
        )

    @router.callback_query(F.data == "plugin_docs_download")
    async def plugin_docs_download(callback: CallbackQuery) -> None:
        await callback.answer("Готовлю файл…")
        if not PLUGIN_DOCUMENTATION_PATH.is_file():
            await callback.message.answer(
                "❌ Файл документации отсутствует в текущей сборке."
            )
            return
        await callback.message.answer_document(
            document=FSInputFile(
                PLUGIN_DOCUMENTATION_PATH,
                filename="PLUGIN_DEVELOPMENT.md",
            ),
            caption=(
                "📚 Полный контракт плагинов <code>aiogram-compat-1</code>. "
                "Файл можно передать нейросети вместе с описанием нужного плагина."
            ),
        )

    @router.callback_query(F.data.startswith("plugin_docs:"))
    async def plugin_docs_page(callback: CallbackQuery) -> None:
        await callback.answer()
        page = callback.data.split(":", 1)[1]
        code_example = html.escape(
            """from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup

NAME = "My Plugin"
VERSION = "1.0.0"
DESCRIPTION = "Описание"
CREDITS = "Автор"
SETTINGS_PAGE = False
TELETHON = False
UUID = "создайте UUID версии 4"
BIND_TO_DELETE = None

def on_message(cardinal, event):
    message = event.message
    if str(message).strip() == "#hello":
        cardinal.account.send_message(
            message.chat_id, "Привет!", message.chat_name
        )

BIND_TO_NEW_MESSAGE = [on_message]
"""
        )
        pages = {
            "start": (
                "🚀 <b>Быстрый старт</b>\n\n"
                "1. Создайте один UTF-8 файл с расширением <code>.py</code>.\n"
                "2. Добавьте обязательные метаданные и UUID4.\n"
                "3. Создайте функции-обработчики и поместите их в нужные списки BIND_TO_*.\n"
                "4. Откройте «Плагины → Загрузить плагин», подтвердите риск и отправьте файл документом.\n"
                "5. После проверки плагин появится в «Мои плагины». Его можно выключить без удаления.\n\n"
                "При перезапуске исходник восстанавливается из PostgreSQL автоматически. Максимальный размер — 512 КБ."
            ),
            "structure": (
                "🧱 <b>Минимальная структура плагина</b>\n\n"
                f"<pre>{code_example}</pre>\n"
                "<b>Обязательные поля:</b> NAME, VERSION, DESCRIPTION и CREDITS — строки; "
                "SETTINGS_PAGE — bool, создающий постоянную кнопку настроек; UUID — канонический UUID4; "
                "BIND_TO_DELETE — функция или None. "
                "Неиспользуемые BIND_TO_* можно не объявлять: загрузчик считает их пустыми списками."
            ),
            "builder": (
                "✨ <b>AI-конструктор плагинов</b>\n\n"
                "1. Откройте «Плагины → Создать плагин → Настройки» и задайте HTTPS Base URL, "
                "API-токен и ID модели Anthropic.\n"
                "2. Нажмите «Перейти к созданию» и подробно опишите поведение плагина.\n"
                "3. На первом этапе модель получает запрос и полный PLUGIN_DEVELOPMENT.md; на втором "
                "проверяет черновик по документации и исправляет синтаксис.\n"
                "4. После локальной проверки плагин устанавливается автоматически.\n\n"
                "В карточке AI-плагина есть неограниченное редактирование новым запросом. UUID сохраняется, "
                "версия увеличивается. В каталоге и исходнике всегда показывается «СГЕНЕРИРОВАНО ИИ». "
                "API-токен хранится зашифрованным. Проверяйте код: AI-пометка не гарантирует безопасность."
            ),
            "hooks": (
                "⚡ <b>Поддерживаемые хуки</b>\n\n"
                "<b>Жизненный цикл:</b> PRE_INIT, POST_INIT, PRE_START, POST_START, PRE_STOP, POST_STOP.\n"
                "<b>Сообщения:</b> INIT_MESSAGE, MESSAGES_LIST_CHANGED, LAST_CHAT_MESSAGE_CHANGED, NEW_MESSAGE.\n"
                "<b>Заказы:</b> INIT_ORDER, NEW_ORDER, ORDERS_LIST_CHANGED, ORDER_STATUS_CHANGED.\n"
                "<b>Операции:</b> PRE_DELIVERY, POST_DELIVERY, PRE_LOTS_RAISE, POST_LOTS_RAISE.\n\n"
                "<b>Telethon:</b> TELETHON_READY, TELETHON_DISCONNECTED.\n\n"
                "Перед каждым названием добавляется <code>BIND_TO_</code>. Событийный обработчик получает "
                "<code>(cardinal, event)</code>; обработчики жизненного цикла — объект cardinal; обработчик удаления — "
                "<code>(cardinal, callback)</code>. Ошибка одного обработчика записывается в лог и не останавливает остальные плагины."
            ),
            "telegram": (
                "🤖 <b>Telegram API плагина</b>\n\n"
                "Через <code>cardinal.telegram.bot</code> доступны: send_message, edit_message_text, "
                "edit_message_reply_markup, answer_callback_query, delete_message, message_handler, "
                "callback_query_handler и методы register_*_handler.\n\n"
                "Поддержаны обычные фильтры <code>commands</code>, <code>content_types</code> и <code>func</code>, "
                "а также InlineKeyboardButton/InlineKeyboardMarkup из <code>telebot.types</code>. "
                "Telegram-обработчики автоматически перестают выполняться при выключении или удалении плагина.\n\n"
                "При SETTINGS_PAGE=True карточка плагина показывает кнопку «Настройки» с callback "
                "<code>47:UUID:0</code>. Зарегистрируйте для неё callback-handler; префикс также доступен "
                "как <code>CBT.PLUGIN_SETTINGS</code> через <code>from tg_bot import CBT</code>.\n\n"
                "FunPay доступен через <code>cardinal.account</code>, Runner — через <code>cardinal.runner</code>."
            ),
            "telethon": (
                "📱 <b>Telethon user-account</b>\n\n"
                "Добавьте <code>TELETHON = True</code>. В карточке плагина появится встроенная "
                "настройка: номер → код Telegram → пароль 2FA, если он включён. Плагин не должен "
                "сам собирать эти значения. Код не сохраняется; номер, StringSession и 2FA "
                "шифруются через APP_SECRET отдельно для пользователя и UUID плагина.\n\n"
                "После входа хук <code>BIND_TO_TELETHON_READY</code> получает "
                "<code>(cardinal, client)</code>, где client — настоящий "
                "<code>telethon.TelegramClient</code>. Из синхронного хука вызывайте async API так: "
                "<code>cardinal.telethon.run(client.send_message('me', 'test'))</code>.\n\n"
                "Администратор должен задать TELETHON_API_ID и TELETHON_API_HASH от my.telegram.org. "
                "Полные примеры событий и lifecycle есть в скачиваемом PLUGIN_DEVELOPMENT.md."
            ),
            "safety": (
                "🛡 <b>Совместимость и безопасность</b>\n\n"
                "Поддерживается однофайловый контракт, 18 хуков FunPayCardinal, два Telethon-хука, "
                "импорты <code>cardinal</code>, <code>FunPayAPI</code>, официальный <code>telethon</code>, "
                "<code>tg_bot.CBT</code> и базовый слой <code>telebot.types</code>. "
                "Плагин, который импортирует дополнительные "
                "пакеты или внутренние модули конкретной сборки Cardinal, потребует добавить их в Docker-образ.\n\n"
                "⚠️ Python-плагин выполняется внутри процесса бота. Он может прочитать BOT_TOKEN, DATABASE_URL, "
                "golden_key, обращаться к сети и управлять аккаунтом. Проверяйте исходный код, UUID и автора. "
                "Выключение останавливает хуки, но для полного удаления недоверенного кода используйте кнопку «Удалить»."
            ),
            "catalog": (
                "🧭 <b>Публикация в каталоге</b>\n\n"
                "1. Сначала установите и проверьте собственный .py-плагин.\n"
                "2. Откройте «Мои плагины → плагин → Опубликовать в каталоге».\n"
                "3. Напишите подробное описание длиной 40–2000 символов: назначение, команды, "
                "настройка, зависимости, разрешения и ограничения.\n"
                "4. Проверьте карточку и подтвердите публикацию.\n\n"
                "При обновлении бот заново копирует метаданные и исходник текущей установленной версии. "
                "Чужой или официальный UUID перезаписать нельзя. Публикацию можно убрать; уже установленные "
                "копии у других пользователей сохранятся. Каталог сообщества не модерируется, поэтому "
                "перед установкой скачивайте и проверяйте исходный файл. Созданные встроенным "
                "конструктором расширения всегда публикуются с пометкой «СГЕНЕРИРОВАНО ИИ»."
            ),
        }
        text = pages.get(page)
        if not text:
            await callback.message.answer("Раздел документации не найден.")
            return
        await callback.message.answer(
            text,
            reply_markup=keyboard([[("⬅️ Документация", "plugin_docs")]]),
            disable_web_page_preview=True,
        )

    @router.callback_query(F.data == "plugin_upload_warning")
    async def plugin_upload_warning(callback: CallbackQuery) -> None:
        await callback.answer()
        await callback.message.answer(
            "⚠️ <b>Внимание</b>\n"
            "Плагин выполняется с теми же правами, что и бот. Он может прочитать переменные окружения, "
            "получить доступ к FunPay-аккаунту и базе данных. После отдельной авторизации Telethon-плагин "
            "сможет полностью управлять подключённым Telegram-аккаунтом. Продолжайте только если доверяете автору.",
            reply_markup=keyboard([
                [("Я понимаю риск", "plugin_upload_confirm")],
                [("Отмена", "plugins")],
            ]),
        )

    @router.callback_query(F.data == "plugin_upload_confirm")
    async def plugin_upload_confirm(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        if not await require_runtime(callback.message, callback.from_user.id):
            return
        await state.clear()
        await state.set_state(PluginState.file)
        await callback.message.answer(
            "Отправьте одиночный файл плагина <code>.py</code> до 512 КБ. Для отмены: /cancel"
        )

    @router.message(PluginState.file)
    async def plugin_upload_file(message: Message, state: FSMContext) -> None:
        document = message.document
        if not document or not (document.file_name or "").lower().endswith(".py"):
            await message.answer("❌ Отправьте документ с расширением .py.")
            return
        if document.file_size and document.file_size > 512 * 1024:
            await message.answer("❌ Размер плагина не должен превышать 512 КБ.")
            return
        runtime = await require_runtime(message, message.from_user.id)
        if not runtime:
            await state.clear()
            return
        buffer = BytesIO()
        await message.bot.download(document, destination=buffer)
        try:
            source = buffer.getvalue().decode("utf-8-sig")
        except UnicodeDecodeError:
            await message.answer("❌ Файл должен быть текстовым UTF-8 Python-модулем.")
            return
        try:
            plugin = await manager.plugins.install(
                message.from_user.id,
                document.file_name,
                source,
                runtime,
            )
        except PluginValidationError as exc:
            await message.answer(f"❌ Плагин отклонён: {html.escape(str(exc))}")
            return
        except Exception as exc:
            logger.exception("Не удалось установить плагин")
            await message.answer(
                f"❌ Ошибка установки: {html.escape(clipped(exc, 600))}"
            )
            return
        await state.clear()
        await message.answer(
            f"✅ Плагин <b>{html.escape(plugin.name)}</b> v{html.escape(plugin.version)} установлен."
        )
        await show_plugins(message, message.from_user.id)

    @router.callback_query(F.data.startswith("plugin_info:"))
    async def plugin_info(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await show_plugin_info(callback.message, callback.from_user.id, callback.data.split(":", 1)[1])

    async def show_plugin_info(target: Message, user_id: int, uuid: str) -> None:
        plugin_runtime = manager.plugins.runtimes.get(user_id)
        plugin = plugin_runtime.plugins.get(uuid) if plugin_runtime else None
        if not plugin:
            await target.answer("Плагин не найден.")
            return
        stored_plugin = await db.get_plugin(user_id, uuid)
        ai_generated = bool(stored_plugin and stored_plugin["ai_generated"])
        hooks_count = sum(len(value) for value in plugin.hooks.values())
        publication = await db.get_catalog_plugin(uuid)
        rows = []
        settings_callback = plugin_settings_callback_data(plugin)
        if settings_callback:
            rows.append([("⚙️ Настройки", settings_callback)])
        if ai_generated:
            rows.append([("✨ Редактировать через ИИ", f"ai_builder_edit:{uuid}")])
        telethon_status = "не используется"
        if plugin.telethon_enabled:
            telethon_row = await db.get_plugin_telethon_session(
                user_id, uuid
            )
            telethon_status = "подключён" if telethon_row else "не авторизован"
            rows.append([("📱 Telegram / Telethon", f"plugin_telethon:{uuid}")])
        publication_status = "Не опубликован"
        if publication:
            if publication["is_official"]:
                publication_status = "🛡 официальная публикация"
                rows.append([("🧭 Открыть в каталоге", f"catalog_view:{uuid}:0")])
            elif publication["owner_telegram_id"] == user_id:
                publication_status = "✅ опубликован вами"
                rows.append([("📝 Обновить публикацию", f"catalog_publish_start:{uuid}")])
                rows.append([("Убрать из каталога", f"catalog_unpublish_ask:{uuid}")])
            else:
                publication_status = "Опубликован другим пользователем"
                rows.append([("🧭 Открыть в каталоге", f"catalog_view:{uuid}:0")])
        elif uuid not in READY_PLUGIN_BY_UUID:
            rows.append([("🌐 Опубликовать в каталоге", f"catalog_publish_start:{uuid}")])
        rows.extend([
            [("Выключить" if plugin.enabled else "Включить", f"plugin_toggle:{uuid}")],
            [("🗑 Удалить", f"plugin_delete_ask:{uuid}")],
            [("⬅️ Мои плагины", "my_plugins")],
        ])
        await target.answer(
            ("🤖 <b>СГЕНЕРИРОВАНО ИИ</b>\n" if ai_generated else "")
            + f"🧩 <b>{html.escape(plugin.name)}</b> v{html.escape(plugin.version)}\n"
            f"{html.escape(plugin.description)}\n\n"
            f"Автор: {html.escape(plugin.credits)}\n"
            f"UUID: <code>{plugin.uuid}</code>\n"
            f"Хуков: <b>{hooks_count}</b>\n"
            f"Страница настроек Cardinal: {bool_icon(plugin.settings_page)}\n"
            f"Telethon: <b>{html.escape(telethon_status)}</b>\n"
            f"Каталог: {html.escape(publication_status)}\n"
            f"Состояние: {bool_icon(plugin.enabled)}",
            reply_markup=keyboard(rows),
        )

    def get_telethon_plugin(user_id: int, uuid: str) -> PluginData | None:
        plugin_runtime = manager.plugins.runtimes.get(user_id)
        plugin = plugin_runtime.plugins.get(uuid) if plugin_runtime else None
        return plugin if plugin and plugin.telethon_enabled else None

    async def show_plugin_telethon(target: Message, user_id: int, uuid: str) -> None:
        plugin = get_telethon_plugin(user_id, uuid)
        if not plugin:
            await target.answer("Telethon для этого плагина не объявлен.")
            return
        sessions = await db.get_plugin_telethon_sessions(user_id, uuid)
        if sessions:
            text_lines = [
                f"📱 <b>Telethon · {html.escape(plugin.name)}</b>",
                "",
                f"Подключено аккаунтов: <b>{len(sessions)}</b>",
            ]
            rows = []
            for index, row in enumerate(sessions, start=1):
                try:
                    phone = masked_phone(secrets.decrypt(row["phone_enc"]))
                except (InvalidToken, ValueError, TypeError):
                    phone = "скрыт"
                username = (
                    f"@{row['telegram_username']}"
                    if row["telegram_username"]
                    else f"ID {row['telegram_user_id']}"
                )
                client = manager.telethon.get_client_by_session(
                    user_id, uuid, int(row["id"])
                )
                status = "🟢" if client and client.is_connected() else "🟡"
                password_status = "2FA сохранён" if row["password_enc"] else "без 2FA"
                text_lines.extend([
                    "",
                    f"{status} <b>{index}. {html.escape(username)}</b>",
                    f"Телефон: <code>{html.escape(phone)}</code> · {password_status}",
                ])
                rows.append([(
                    f"🚪 Отключить {username}",
                    f"{PLUGIN_TELETHON_DISCONNECT_ASK_PREFIX}{row['id']}",
                )])
            text_lines.extend([
                "",
                "Все сессии и пароли 2FA хранятся зашифрованно; коды входа не сохраняются.",
            ])
            text = "\n".join(text_lines)
            rows.insert(0, [("➕ Добавить Telegram-аккаунт", f"plugin_telethon_start:{uuid}")])
            rows.append([("⬅️ К плагину", f"plugin_info:{uuid}")])
        else:
            configured = manager.telethon.configured
            text = (
                f"📱 <b>Telethon · {html.escape(plugin.name)}</b>\n\n"
                "Telegram-аккаунт не авторизован. Мастер запросит номер телефона, "
                "код входа и, если включено, пароль 2FA.\n\n"
                "Код и пароль удаляются из чата. После входа сессия и пароль 2FA "
                "сохраняются только в зашифрованном виде."
            )
            if not configured:
                text += (
                    "\n\n⚠️ Администратор ещё не задал переменные "
                    "<code>TELETHON_API_ID</code> и <code>TELETHON_API_HASH</code>."
                )
            rows = []
            if configured and plugin.enabled:
                rows.append([("📲 Начать авторизацию", f"plugin_telethon_start:{uuid}")])
            elif configured:
                text += "\n\nЧтобы начать авторизацию, сначала включите плагин."
            rows.append([("⬅️ К плагину", f"plugin_info:{uuid}")])
        await target.answer(text, reply_markup=keyboard(rows))

    async def delete_sensitive_message(message: Message) -> None:
        try:
            await message.delete()
        except TelegramBadRequest:
            pass

    async def finish_telethon_auth(
        message: Message,
        state: FSMContext,
        uuid: str,
        phone: str,
        client: Any,
        password: str | None = None,
    ) -> None:
        try:
            me = await manager.telethon.activate(
                message.from_user.id, uuid, phone, client, password=password
            )
        except Exception:
            await client.disconnect()
            logger.exception("Не удалось сохранить авторизованную Telethon-сессию")
            await state.clear()
            await message.answer("❌ Вход выполнен, но сохранить Telethon-сессию не удалось.")
            return
        await state.clear()
        identity = f"@{me.username}" if getattr(me, "username", None) else f"ID {me.id}"
        await message.answer(
            f"✅ Telegram-аккаунт <b>{html.escape(identity)}</b> подключён к плагину."
        )
        plugin_runtime = manager.plugins.runtimes.get(message.from_user.id)
        plugin = get_telethon_plugin(message.from_user.id, uuid)
        if plugin_runtime and plugin and plugin.enabled:
            await manager.plugins.dispatch(
                message.from_user.id,
                "BIND_TO_TELETHON_READY",
                plugin_runtime.adapter,
                client,
                only=uuid,
            )
        else:
            await manager.telethon.stop_plugin(message.from_user.id, uuid)
        await show_plugin_telethon(message, message.from_user.id, uuid)

    @router.callback_query(F.data.startswith("plugin_telethon:"))
    async def plugin_telethon(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.clear()
        await show_plugin_telethon(
            callback.message, callback.from_user.id, callback.data.split(":", 1)[1]
        )

    @router.callback_query(F.data.startswith("plugin_telethon_start:"))
    async def plugin_telethon_start(callback: CallbackQuery, state: FSMContext) -> None:
        uuid = callback.data.split(":", 1)[1]
        plugin = get_telethon_plugin(callback.from_user.id, uuid)
        if not plugin:
            await callback.answer("Telethon-плагин не найден", show_alert=True)
            return
        if not plugin.enabled:
            await callback.answer("Сначала включите плагин", show_alert=True)
            return
        try:
            manager.telethon.require_configured()
        except TelethonConfigurationError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        await callback.answer()
        await state.clear()
        await state.update_data(telethon_plugin_uuid=uuid)
        await state.set_state(PluginTelethonState.phone)
        await callback.message.answer(
            "📱 <b>Шаг 1/3 · Номер телефона</b>\n\n"
            "Отправьте номер Telegram в международном формате, например "
            "<code>+79991234567</code>. Сообщение будет удалено. Для отмены: /cancel"
        )

    @router.message(PluginTelethonState.phone, F.text)
    async def plugin_telethon_phone(message: Message, state: FSMContext) -> None:
        phone = re.sub(r"[\s()\-]", "", message.text.strip())
        await delete_sensitive_message(message)
        if not re.fullmatch(r"\+\d{7,15}", phone):
            await message.answer("❌ Нужен номер вида <code>+79991234567</code>.")
            return
        data = await state.get_data()
        uuid = str(data.get("telethon_plugin_uuid") or "")
        if not get_telethon_plugin(message.from_user.id, uuid):
            await state.clear()
            await message.answer("❌ Плагин больше не доступен.")
            return
        wait_message = await message.answer("⏳ Отправляю код входа через Telegram…")
        client = None
        try:
            client = manager.telethon.create_client()
            await asyncio.wait_for(client.connect(), timeout=30)
            sent = await asyncio.wait_for(client.send_code_request(phone), timeout=45)
            pending_session = client.session.save()
        except PhoneNumberInvalidError:
            await wait_message.edit_text("❌ Telegram не принял этот номер. Отправьте другой номер.")
            return
        except FloodWaitError as exc:
            await wait_message.edit_text(
                f"❌ Telegram ограничил повторные попытки. Подождите {exc.seconds} сек."
            )
            return
        except Exception:
            logger.exception("Не удалось запросить Telethon-код")
            await wait_message.edit_text("❌ Не удалось отправить код входа. Попробуйте позже.")
            return
        finally:
            if client:
                await client.disconnect()
        await state.update_data(
            telethon_phone_enc=secrets.encrypt(phone),
            telethon_pending_session_enc=secrets.encrypt(pending_session),
            telethon_phone_code_hash=sent.phone_code_hash,
        )
        await state.set_state(PluginTelethonState.code)
        await wait_message.edit_text(
            "📩 <b>Шаг 2/3 · Код входа</b>\n\n"
            "Отправьте код, полученный от Telegram. Можно писать с пробелами. "
            "Сообщение будет удалено."
        )

    @router.message(PluginTelethonState.code, F.text)
    async def plugin_telethon_code(message: Message, state: FSMContext) -> None:
        code = re.sub(r"\D", "", message.text)
        await delete_sensitive_message(message)
        if not 4 <= len(code) <= 8:
            await message.answer("❌ Код выглядит некорректно. Отправьте его ещё раз.")
            return
        data = await state.get_data()
        uuid = str(data.get("telethon_plugin_uuid") or "")
        try:
            phone = secrets.decrypt(data["telethon_phone_enc"])
            pending_session = secrets.decrypt(data["telethon_pending_session_enc"])
            phone_code_hash = str(data["telethon_phone_code_hash"])
        except (KeyError, InvalidToken, TypeError):
            await state.clear()
            await message.answer("❌ Сессия авторизации истекла. Начните заново.")
            return
        try:
            client = manager.telethon.create_client(pending_session)
        except TelethonConfigurationError as exc:
            await state.clear()
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        try:
            await asyncio.wait_for(client.connect(), timeout=30)
            await asyncio.wait_for(
                client.sign_in(
                    phone=phone,
                    code=code,
                    phone_code_hash=phone_code_hash,
                ),
                timeout=45,
            )
        except SessionPasswordNeededError:
            await state.update_data(
                telethon_pending_session_enc=secrets.encrypt(client.session.save())
            )
            await client.disconnect()
            await state.set_state(PluginTelethonState.password)
            await message.answer(
                "🔐 <b>Шаг 3/3 · Пароль 2FA</b>\n\n"
                "На аккаунте включена двухэтапная аутентификация. Отправьте пароль 2FA. "
                "Сообщение будет удалено, а пароль сохранится зашифрованно для автоматических "
                "операций плагина."
            )
            return
        except PhoneCodeInvalidError:
            await client.disconnect()
            await message.answer("❌ Неверный код. Отправьте код ещё раз.")
            return
        except PhoneCodeExpiredError:
            await client.disconnect()
            await state.clear()
            await message.answer("❌ Код истёк. Откройте настройки плагина и начните заново.")
            return
        except Exception:
            await client.disconnect()
            logger.exception("Telethon-вход по коду не выполнен")
            await state.clear()
            await message.answer("❌ Войти по коду не удалось. Начните авторизацию заново.")
            return
        await finish_telethon_auth(message, state, uuid, phone, client)

    @router.message(PluginTelethonState.password, F.text)
    async def plugin_telethon_password(message: Message, state: FSMContext) -> None:
        password = message.text
        await delete_sensitive_message(message)
        data = await state.get_data()
        uuid = str(data.get("telethon_plugin_uuid") or "")
        try:
            phone = secrets.decrypt(data["telethon_phone_enc"])
            pending_session = secrets.decrypt(data["telethon_pending_session_enc"])
        except (KeyError, InvalidToken, TypeError):
            await state.clear()
            await message.answer("❌ Сессия авторизации истекла. Начните заново.")
            return
        try:
            client = manager.telethon.create_client(pending_session)
        except TelethonConfigurationError as exc:
            await state.clear()
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        try:
            await asyncio.wait_for(client.connect(), timeout=30)
            await asyncio.wait_for(client.sign_in(password=password), timeout=45)
        except PasswordHashInvalidError:
            await client.disconnect()
            await message.answer("❌ Неверный пароль 2FA. Попробуйте ещё раз или /cancel.")
            return
        except Exception:
            await client.disconnect()
            logger.exception("Telethon-вход с 2FA не выполнен")
            await state.clear()
            await message.answer("❌ Вход с 2FA не выполнен. Начните авторизацию заново.")
            return
        await finish_telethon_auth(
            message, state, uuid, phone, client, password=password
        )

    @router.callback_query(
        F.data.startswith(PLUGIN_TELETHON_DISCONNECT_ASK_PREFIX)
    )
    async def plugin_telethon_disconnect_ask(callback: CallbackQuery) -> None:
        session_id = int(callback.data.split(":", 1)[1])
        row = await db.get_plugin_telethon_session_by_id(
            callback.from_user.id, session_id
        )
        if not row:
            await callback.answer("Сессия уже удалена", show_alert=True)
            return
        uuid = str(row["plugin_uuid"])
        await callback.answer()
        await callback.message.answer(
            "Удалить зашифрованную Telethon-сессию этого плагина? "
            "Для повторной работы понадобится новый код входа.",
            reply_markup=keyboard([
                [(
                    "Да, отключить",
                    f"{PLUGIN_TELETHON_DISCONNECT_DO_PREFIX}{session_id}",
                )],
                [("Отмена", f"plugin_telethon:{uuid}")],
            ]),
        )

    @router.callback_query(
        F.data.startswith(PLUGIN_TELETHON_DISCONNECT_DO_PREFIX)
    )
    async def plugin_telethon_disconnect_do(callback: CallbackQuery) -> None:
        session_id = int(callback.data.split(":", 1)[1])
        row = await db.get_plugin_telethon_session_by_id(
            callback.from_user.id, session_id
        )
        if not row:
            await callback.answer("Сессия уже удалена", show_alert=True)
            return
        uuid = str(row["plugin_uuid"])
        plugin_runtime = manager.plugins.runtimes.get(callback.from_user.id)
        client = manager.telethon.get_client_by_session(
            callback.from_user.id, uuid, session_id
        )
        if plugin_runtime and client:
            await manager.plugins.dispatch(
                callback.from_user.id,
                "BIND_TO_TELETHON_DISCONNECTED",
                plugin_runtime.adapter,
                client,
                only=uuid,
            )
        await manager.telethon.stop_plugin(
            callback.from_user.id, uuid, delete_session=True,
            session_id=session_id,
        )
        await callback.answer("Telethon отключён")
        await show_plugin_telethon(callback.message, callback.from_user.id, uuid)

    @router.callback_query(F.data.startswith("catalog_publish_start:"))
    async def catalog_publish_start(callback: CallbackQuery, state: FSMContext) -> None:
        uuid = callback.data.split(":", 1)[1]
        plugin = await db.get_plugin(callback.from_user.id, uuid)
        publication = await db.get_catalog_plugin(uuid)
        if not plugin:
            await callback.answer("Установленный плагин не найден", show_alert=True)
            return
        if publication and (
            publication["is_official"]
            or publication["owner_telegram_id"] != callback.from_user.id
        ):
            await callback.answer("Этот UUID уже опубликован другим автором", show_alert=True)
            return
        await callback.answer()
        await state.clear()
        await state.set_state(CatalogPublishState.description)
        await state.update_data(catalog_uuid=uuid)
        current = (
            f"\n\nТекущее описание:\n<i>{html.escape(publication['description'])}</i>"
            if publication
            else ""
        )
        await callback.message.answer(
            "🌐 <b>Публикация плагина</b>\n\n"
            "Отправьте подробное описание: что делает плагин, как его настроить, какие команды "
            "он добавляет и какие разрешения или зависимости ему нужны. "
            f"От {PLUGIN_CATALOG_DESCRIPTION_MIN} до {PLUGIN_CATALOG_DESCRIPTION_MAX} символов."
            f"{current}\n\nДля отмены: /cancel"
        )

    @router.message(CatalogPublishState.description)
    async def catalog_publish_description(message: Message, state: FSMContext) -> None:
        try:
            description = validate_catalog_description(message.text or "")
        except ValueError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        data = await state.get_data()
        uuid = data.get("catalog_uuid")
        plugin = await db.get_plugin(message.from_user.id, uuid) if uuid else None
        if not plugin:
            await state.clear()
            await message.answer("❌ Плагин больше не установлен.")
            return
        await state.update_data(catalog_description=description)
        ai_badge = "🤖 <b>СГЕНЕРИРОВАНО ИИ</b>\n" if plugin["ai_generated"] else ""
        await message.answer(
            "🔎 <b>Предпросмотр публикации</b>\n\n"
            f"{ai_badge}"
            f"<b>{html.escape(clipped(plugin['name'], 100))}</b> "
            f"v{html.escape(clipped(plugin['version'], 30))}\n"
            f"<i>{html.escape(clipped(plugin['description'], 500))}</i>\n\n"
            f"{html.escape(description)}\n\n"
            f"Публичный автор: <b>{html.escape(telegram_publisher_name(message.from_user))}</b>\n"
            "После публикации любой пользователь бота сможет посмотреть и скачать исходник.",
            reply_markup=keyboard([
                [("✅ Опубликовать", f"catalog_publish_do:{uuid}")],
                [("Отмена", f"plugin_info:{uuid}")],
            ]),
        )

    @router.callback_query(F.data.startswith("catalog_publish_do:"))
    async def catalog_publish_do(callback: CallbackQuery, state: FSMContext) -> None:
        uuid = callback.data.split(":", 1)[1]
        data = await state.get_data()
        if data.get("catalog_uuid") != uuid or not data.get("catalog_description"):
            await callback.answer("Сессия публикации истекла", show_alert=True)
            return
        published = await db.publish_catalog_plugin(
            callback.from_user.id,
            uuid,
            telegram_publisher_name(callback.from_user),
            data["catalog_description"],
        )
        await state.clear()
        if not published:
            await callback.answer("Публикация не выполнена", show_alert=True)
            await callback.message.answer(
                "UUID уже занят либо установленный плагин был удалён."
            )
            return
        await callback.answer("Опубликовано")
        published_plugin = await db.get_plugin(callback.from_user.id, uuid)
        await callback.message.answer(
            "✅ Плагин опубликован в общем каталоге. Описание и исходник теперь видны другим пользователям."
            + (
                "\n🤖 В карточке каталога добавлена обязательная пометка «СГЕНЕРИРОВАНО ИИ»."
                if published_plugin and published_plugin["ai_generated"]
                else ""
            ),
            reply_markup=keyboard([[('🧭 Открыть публикацию', f"catalog_view:{uuid}:0")]]),
        )

    @router.callback_query(F.data.startswith("catalog_unpublish_ask:"))
    async def catalog_unpublish_ask(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        item = await db.get_catalog_plugin(uuid)
        if not item or item["owner_telegram_id"] != callback.from_user.id or item["is_official"]:
            await callback.answer("Вы не можете удалить эту публикацию", show_alert=True)
            return
        await callback.answer()
        await callback.message.answer(
            f"Убрать <b>{html.escape(item['name'])}</b> из общего каталога? "
            "Уже установленные копии у других пользователей останутся.",
            reply_markup=keyboard([
                [("Да, убрать", f"catalog_unpublish_do:{uuid}")],
                [("Отмена", f"plugin_info:{uuid}")],
            ]),
        )

    @router.callback_query(F.data.startswith("catalog_unpublish_do:"))
    async def catalog_unpublish_do(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        removed = await db.unpublish_catalog_plugin(callback.from_user.id, uuid)
        await callback.answer("Публикация удалена" if removed else "Публикация не найдена")
        await callback.message.answer(
            (
                "✅ Плагин убран из каталога. Ваша установленная копия не изменена."
                if removed
                else "Публикация уже отсутствует или принадлежит другому пользователю."
            ),
            reply_markup=keyboard([[('⬅️ К плагину', f"plugin_info:{uuid}")]]),
        )

    @router.callback_query(F.data.startswith("plugin_toggle:"))
    async def plugin_toggle(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        try:
            enabled = await manager.plugins.toggle(callback.from_user.id, uuid)
        except KeyError:
            await callback.answer("Плагин не найден", show_alert=True)
            return
        await callback.answer("Плагин включён" if enabled else "Плагин выключен")
        await show_my_plugins(callback.message, callback.from_user.id)

    @router.callback_query(
        F.data.startswith(f"{PLUGIN_SETTINGS_CALLBACK_PREFIX}:")
    )
    async def external_plugin_settings(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        parts = callback.data.split(":", 2)
        uuid = parts[1] if len(parts) == 3 else ""
        plugin_runtime = manager.plugins.runtimes.get(callback.from_user.id)
        plugin = plugin_runtime.plugins.get(uuid) if plugin_runtime else None
        if not plugin or not plugin.settings_page:
            await callback.answer("Страница настроек не найдена", show_alert=True)
            return
        if not plugin.enabled:
            await callback.answer(
                "Сначала включите плагин, затем откройте настройки.",
                show_alert=True,
            )
            return
        # Настройки Cardinal-плагинов используют собственные мастера ввода.
        # Старое aiogram-состояние не должно перехватывать их сообщения.
        await state.clear()
        try:
            handled = await manager.plugins.dispatch_telegram_callback(
                callback.from_user.id, callback
            )
        except Exception:
            logger.exception("Ошибка страницы настроек плагина %s", uuid)
            await callback.answer(
                "Плагин завершил страницу настроек с ошибкой. Проверьте журнал.",
                show_alert=True,
            )
            return
        if not handled:
            await callback.answer(
                "Автор указал SETTINGS_PAGE=True, но не зарегистрировал обработчик настроек.",
                show_alert=True,
            )

    def active_emerald_plugin(telegram_id: int) -> PluginData | None:
        plugin_runtime = manager.plugins.runtimes.get(telegram_id)
        plugin = (
            plugin_runtime.plugins.get(EMERALD_PROMO_PLUGIN_UUID)
            if plugin_runtime else None
        )
        return plugin if plugin and plugin.enabled else None

    async def start_emerald_input(
        callback: CallbackQuery,
        state: FSMContext,
        next_state: State,
        prompt: str,
        **data: Any,
    ) -> bool:
        plugin = active_emerald_plugin(callback.from_user.id)
        if not plugin:
            await callback.answer(
                "Сначала включите Emerald Promo.", show_alert=True
            )
            return False
        # Cardinal-обработчик оставляем как совместимый fallback, но ввод в
        # основном боте ведём через FSM: так состояние не теряется между
        # callback и следующим сообщением пользователя.
        setattr(plugin.module, "_pending_input", None)
        await state.clear()
        if data:
            await state.update_data(**data)
        await state.set_state(next_state)
        await callback.answer()
        await callback.message.answer(prompt)
        return True

    def emerald_settings_keyboard() -> InlineKeyboardMarkup:
        return keyboard([[
            (
                "⚙️ Открыть настройки",
                f"{PLUGIN_SETTINGS_CALLBACK_PREFIX}:"
                f"{EMERALD_PROMO_PLUGIN_UUID}:0",
            )
        ]])

    @router.callback_query(F.data == "emp:set:token")
    async def emerald_api_token_start(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        await start_emerald_input(
            callback,
            state,
            EmeraldPromoState.api_token,
            "Отправьте Seller API-токен вида <code>sk-em-seller-...</code>. "
            "Сообщение будет удалено, токен сохранится зашифрованным.",
        )

    @router.callback_query(F.data == "emp:set:base")
    async def emerald_api_base_url_start(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        await start_emerald_input(
            callback,
            state,
            EmeraldPromoState.api_base_url,
            "Отправьте HTTPS Base URL Emerald Seller API.\n"
            "По умолчанию: <code>https://www.emeraldai.sbs/seller/v1</code>",
        )

    @router.callback_query(F.data == "emp:set:free")
    async def emerald_free_amount_start(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        await start_emerald_input(
            callback,
            state,
            EmeraldPromoState.free_token_amount,
            "Отправьте номинал промокода #free: от 10 000 до "
            "1 000 000 000 токенов.",
        )

    @router.callback_query(F.data == "emp:set:age")
    async def emerald_min_account_age_start(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        await start_emerald_input(
            callback,
            state,
            EmeraldPromoState.min_account_age,
            "Отправьте минимальный возраст FunPay-аккаунта в днях: "
            "целое число от 0 до 3650.",
        )

    @router.callback_query(F.data.startswith("emp:lot:"))
    async def emerald_new_lot_tokens_start(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        plugin = active_emerald_plugin(callback.from_user.id)
        if not plugin:
            await callback.answer(
                "Сначала включите Emerald Promo.", show_alert=True
            )
            return
        lot_key = callback.data.rsplit(":", 1)[-1]
        selected = getattr(plugin.module, "_lot_cache", {}).get(lot_key)
        if not selected:
            await callback.answer(
                "Список лотов устарел. Откройте выбор лота ещё раз.",
                show_alert=True,
            )
            return
        lot_id, lot_title = str(selected[0]), str(selected[1])
        await start_emerald_input(
            callback,
            state,
            EmeraldPromoState.new_lot_tokens,
            "🛒 <b>Выбранный лот</b>\n\n"
            f"{html.escape(lot_title)}\n\n"
            "Теперь отправьте количество токенов за одну купленную "
            "единицу (минимум 10 000).",
            lot_id=lot_id,
            lot_title=lot_title,
        )

    @router.callback_query(F.data.startswith("emp:rt:"))
    async def emerald_edit_lot_tokens_start(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        try:
            rule_id = int(callback.data.rsplit(":", 1)[-1])
        except (TypeError, ValueError):
            await callback.answer("Некорректная привязка лота.", show_alert=True)
            return
        await start_emerald_input(
            callback,
            state,
            EmeraldPromoState.edit_lot_tokens,
            "Отправьте новый номинал за одну единицу: от 10 000 до "
            "1 000 000 000 токенов.",
            rule_id=rule_id,
        )

    @router.callback_query(F.data.startswith("emp:rbt:"))
    async def emerald_edit_review_tokens_start(
        callback: CallbackQuery, state: FSMContext
    ) -> None:
        try:
            rule_id = int(callback.data.rsplit(":", 1)[-1])
        except (TypeError, ValueError):
            await callback.answer("Некорректная привязка лота.", show_alert=True)
            return
        await start_emerald_input(
            callback,
            state,
            EmeraldPromoState.edit_review_tokens,
            "Отправьте новый бонус за отзыв 5★: от 10 000 до "
            "1 000 000 000 токенов.",
            rule_id=rule_id,
        )

    @router.message(EmeraldPromoState.api_token, F.text)
    async def emerald_api_token_save(
        message: Message, state: FSMContext
    ) -> None:
        value = message.text or ""
        try:
            await message.delete()
        except Exception:
            logger.warning("Не удалось удалить сообщение с Emerald Seller API-токеном")
        try:
            await save_emerald_seller_token(
                db, secrets, message.from_user.id, value
            )
        except ValueError as exc:
            await message.answer(
                f"❌ {html.escape(str(exc))}. Отправьте токен ещё раз или /cancel."
            )
            return
        except Exception as exc:
            logger.exception("Не удалось сохранить Emerald Seller API-токен")
            await state.clear()
            await message.answer(
                "❌ Токен не сохранён: "
                f"<code>{html.escape(clipped(exc, 500))}</code>",
                reply_markup=keyboard([[
                    ("⬅️ К плагину", f"plugin_info:{EMERALD_PROMO_PLUGIN_UUID}")
                ]]),
            )
            return
        await state.clear()
        await message.answer(
            "✅ Emerald Seller API-токен сохранён и зашифрован.",
            reply_markup=emerald_settings_keyboard(),
        )

    @router.message(EmeraldPromoState.api_base_url, F.text)
    async def emerald_api_base_url_save(
        message: Message, state: FSMContext
    ) -> None:
        try:
            value = validate_emerald_api_base_url(message.text or "")
        except ValueError as exc:
            await message.answer(
                f"❌ {html.escape(str(exc))}. Отправьте URL ещё раз или /cancel."
            )
            return
        try:
            await save_emerald_setting(
                db, message.from_user.id, "api_base_url", value
            )
        except Exception as exc:
            logger.exception("Не удалось сохранить Emerald API Base URL")
            await state.clear()
            await message.answer(
                "❌ Base URL не сохранён: "
                f"<code>{html.escape(clipped(exc, 500))}</code>",
                reply_markup=emerald_settings_keyboard(),
            )
            return
        await state.clear()
        await message.answer(
            f"✅ Base URL сохранён: <code>{html.escape(value)}</code>",
            reply_markup=emerald_settings_keyboard(),
        )

    async def save_emerald_amount_message(
        message: Message,
        state: FSMContext,
        *,
        setting_column: str | None = None,
        rule_column: str | None = None,
        success_text: str,
    ) -> None:
        try:
            amount = validate_emerald_token_amount(message.text or "")
        except ValueError as exc:
            await message.answer(
                f"❌ {html.escape(str(exc))}. Отправьте число ещё раз или /cancel."
            )
            return
        try:
            if setting_column:
                await save_emerald_setting(
                    db, message.from_user.id, setting_column, amount
                )
            elif rule_column:
                data = await state.get_data()
                rule_id = int(data["rule_id"])
                await update_emerald_lot_rule(
                    db, message.from_user.id, rule_id, rule_column, amount
                )
            else:
                raise RuntimeError("не указан тип настройки")
        except Exception as exc:
            logger.exception("Не удалось сохранить числовую настройку Emerald Promo")
            await state.clear()
            await message.answer(
                "❌ Настройка не сохранена: "
                f"<code>{html.escape(clipped(exc, 500))}</code>",
                reply_markup=emerald_settings_keyboard(),
            )
            return
        await state.clear()
        await message.answer(
            f"✅ {success_text}: <b>{amount:,}</b> токенов.".replace(",", " "),
            reply_markup=emerald_settings_keyboard(),
        )

    @router.message(EmeraldPromoState.free_token_amount, F.text)
    async def emerald_free_amount_save(
        message: Message, state: FSMContext
    ) -> None:
        await save_emerald_amount_message(
            message,
            state,
            setting_column="free_token_amount",
            success_text="Номинал #free сохранён",
        )

    @router.message(EmeraldPromoState.min_account_age, F.text)
    async def emerald_min_account_age_save(
        message: Message, state: FSMContext
    ) -> None:
        value = (message.text or "").strip()
        if not value.isdigit() or not 0 <= int(value) <= 3650:
            await message.answer(
                "❌ Возраст должен быть целым числом от 0 до 3650 дней. "
                "Отправьте число ещё раз или /cancel."
            )
            return
        try:
            await save_emerald_setting(
                db, message.from_user.id, "min_account_age_days", int(value)
            )
        except Exception as exc:
            logger.exception("Не удалось сохранить возраст Emerald Promo")
            await state.clear()
            await message.answer(
                "❌ Возраст аккаунта не сохранён: "
                f"<code>{html.escape(clipped(exc, 500))}</code>",
                reply_markup=emerald_settings_keyboard(),
            )
            return
        await state.clear()
        await message.answer(
            f"✅ Минимальный возраст сохранён: <b>{int(value)}</b> дн.",
            reply_markup=emerald_settings_keyboard(),
        )

    @router.message(EmeraldPromoState.new_lot_tokens, F.text)
    async def emerald_new_lot_tokens_save(
        message: Message, state: FSMContext
    ) -> None:
        try:
            amount = validate_emerald_token_amount(message.text or "")
        except ValueError as exc:
            await message.answer(
                f"❌ {html.escape(str(exc))}. Отправьте число ещё раз или /cancel."
            )
            return
        data = await state.get_data()
        lot_id = str(data.get("lot_id") or "")
        lot_title = str(data.get("lot_title") or "")
        if not lot_id or not lot_title:
            await state.clear()
            await message.answer(
                "❌ Выбор лота устарел. Откройте список лотов и выберите его заново.",
                reply_markup=emerald_settings_keyboard(),
            )
            return
        try:
            await upsert_emerald_lot_rule(
                db, message.from_user.id, lot_id, lot_title, amount
            )
        except Exception as exc:
            logger.exception("Не удалось привязать лот Emerald Promo")
            await state.clear()
            await message.answer(
                "❌ Лот не привязан: "
                f"<code>{html.escape(clipped(exc, 500))}</code>",
                reply_markup=emerald_settings_keyboard(),
            )
            return
        await state.clear()
        await message.answer(
            "✅ Лот привязан.\n\n"
            f"<b>{html.escape(lot_title)}</b>\n"
            f"Номинал за единицу: <b>{amount:,}</b> токенов.".replace(",", " "),
            reply_markup=emerald_settings_keyboard(),
        )

    @router.message(EmeraldPromoState.edit_lot_tokens, F.text)
    async def emerald_edit_lot_tokens_save(
        message: Message, state: FSMContext
    ) -> None:
        await save_emerald_amount_message(
            message,
            state,
            rule_column="tokens_per_unit",
            success_text="Номинал лота сохранён",
        )

    @router.message(EmeraldPromoState.edit_review_tokens, F.text)
    async def emerald_edit_review_tokens_save(
        message: Message, state: FSMContext
    ) -> None:
        await save_emerald_amount_message(
            message,
            state,
            rule_column="review_bonus_tokens",
            success_text="Бонус за отзыв сохранён",
        )

    @router.callback_query(F.data.startswith("plugin_delete_ask:"))
    async def plugin_delete_ask(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        await callback.answer()
        await callback.message.answer(
            "Удалить плагин, его исходник и сохранённую запись?",
            reply_markup=keyboard([
                [("Да, удалить", f"plugin_delete_do:{uuid}")],
                [("Отмена", f"plugin_info:{uuid}")],
            ]),
        )

    @router.callback_query(F.data.startswith("plugin_delete_do:"))
    async def plugin_delete_do(callback: CallbackQuery) -> None:
        uuid = callback.data.split(":", 1)[1]
        await callback.answer("Удаляю…")
        try:
            await manager.plugins.delete(callback.from_user.id, uuid, callback)
        except Exception as exc:
            logger.exception("Ошибка обработчика удаления плагина")
            await callback.message.answer(
                f"❌ Плагин не удалён: {html.escape(clipped(exc, 500))}"
            )
            return
        await callback.message.answer("✅ Плагин удалён.")
        await show_my_plugins(callback.message, callback.from_user.id)

    async def require_builtin_plugin(
        target: Message, user_id: int, uuid: str
    ) -> AccountRuntime | None:
        runtime = await require_runtime(target, user_id)
        if not runtime:
            return None
        if not manager.plugins.is_enabled(user_id, uuid):
            await target.answer(
                "Плагин не установлен или выключен.",
                reply_markup=keyboard([[("🧭 Каталог плагинов", "plugin_catalog:0")]]),
            )
            return None
        return runtime

    async def show_auto_lots_plugin(target: Message, user_id: int) -> None:
        runtime = await require_builtin_plugin(target, user_id, AUTO_LOTS_PLUGIN_UUID)
        if not runtime:
            return
        try:
            _, common, currency = await asyncio.to_thread(
                load_lot_inventory, runtime.account
            )
        except Exception:
            logger.exception("Не удалось получить лоты для AutoLotsPlugin")
            await target.answer("❌ FunPay не отдал список лотов.")
            return
        all_lots = common + currency
        active = sum(bool(lot.active) for lot in all_lots)
        await target.answer(
            "🗂 <b>AutoLotsPlugin</b>\n\n"
            f"Всего предложений: <b>{len(all_lots)}</b>\n"
            f"Активно: <b>{active}</b> · выключено: <b>{len(all_lots) - active}</b>\n"
            f"Обычных лотов: <b>{len(common)}</b> · валютных: <b>{len(currency)}</b>\n\n"
            "Активация и деактивация применяются к обоим типам. При массовом удалении "
            "обычные лоты удаляются, а валютные предложения деактивируются, поскольку FunPay "
            "хранит их группами.",
            reply_markup=keyboard([
                [("✅ Активировать все", "ready_lots:activate")],
                [("⛔ Деактивировать все", "ready_lots:deactivate")],
                [("🗑 Удалить все", "ready_lots:delete_ask")],
                [("🔄 Обновить", f"builtin_open:{AUTO_LOTS_PLUGIN_UUID}")],
                [("⬅️ Мои плагины", "my_plugins")],
            ]),
        )

    async def show_status_plugin(target: Message, user_id: int) -> None:
        if not await require_builtin_plugin(target, user_id, STATUS_PLUGIN_UUID):
            return
        status_text = await db.get_plugin_setting(
            user_id,
            STATUS_PLUGIN_UUID,
            "status_text",
            "🟢 Продавец на связи. Можете оформлять заказ.",
        )
        await target.answer(
            "📡 <b>Status Plugin</b>\n\n"
            "Покупатель должен отправить в личном чате FunPay команду <code>#status</code>. "
            "Бот ответит следующим текстом:\n\n"
            f"<blockquote>{html.escape(status_text)}</blockquote>\n"
            "В тексте работают переменные автоответчика: $username, $chat_name, $account_name, $date и $time.",
            reply_markup=keyboard([
                [("✏️ Изменить статус", "ready_status:edit")],
                [("⬅️ Мои плагины", "my_plugins")],
            ]),
        )

    async def show_advanced_stats_plugin(target: Message, user_id: int) -> None:
        if not await require_builtin_plugin(
            target, user_id, ADVANCED_STATS_PLUGIN_UUID
        ):
            return
        await target.answer(
            "📈 <b>Advanced Profile Stats</b>\n\n"
            "Выберите период. Плагин посчитает продажи и выручку, затем добавит актуальный "
            "баланс, доступную к выводу сумму и средства на удержании.",
            reply_markup=keyboard([
                [("24 часа", "ready_stats:1"), ("7 дней", "ready_stats:7")],
                [("30 дней", "ready_stats:30"), ("90 дней", "ready_stats:90")],
                [("Год", "ready_stats:365"), ("Всё время", "ready_stats:all")],
                [("⬅️ Мои плагины", "my_plugins")],
            ]),
        )

    @router.callback_query(F.data.startswith("builtin_open:"))
    async def builtin_plugin_open(callback: CallbackQuery) -> None:
        await callback.answer()
        uuid = callback.data.split(":", 1)[1]
        if uuid == AUTO_LOTS_PLUGIN_UUID:
            await show_auto_lots_plugin(callback.message, callback.from_user.id)
        elif uuid == ADVANCED_STATS_PLUGIN_UUID:
            await show_advanced_stats_plugin(callback.message, callback.from_user.id)
        elif uuid == STATUS_PLUGIN_UUID:
            await show_status_plugin(callback.message, callback.from_user.id)
        else:
            await callback.message.answer("Для этого плагина нет встроенной страницы настроек.")

    @router.callback_query(F.data.startswith("ready_lots:"))
    async def ready_lots_action(callback: CallbackQuery) -> None:
        action = callback.data.split(":", 1)[1]
        runtime = await require_builtin_plugin(
            callback.message, callback.from_user.id, AUTO_LOTS_PLUGIN_UUID
        )
        if not runtime:
            await callback.answer()
            return
        if action == "delete_ask":
            await callback.answer()
            await callback.message.answer(
                "⚠️ <b>Удалить все обычные лоты?</b>\n\n"
                "Операция необратима. Валютные предложения будут деактивированы. "
                "Продолжить?",
                reply_markup=keyboard([
                    [("Да, удалить все", "ready_lots:delete")],
                    [("Отмена", f"builtin_open:{AUTO_LOTS_PLUGIN_UUID}")],
                ]),
            )
            return
        if action not in {"activate", "deactivate", "delete"}:
            await callback.answer("Неизвестное действие", show_alert=True)
            return
        await callback.answer("Выполняю…")
        progress = await callback.message.answer(
            "⏳ Обрабатываю лоты последовательно. Это может занять несколько минут."
        )
        try:
            result = await asyncio.to_thread(
                apply_bulk_lot_action, runtime.account, action
            )
        except Exception as exc:
            logger.exception("Ошибка массового управления лотами")
            await progress.edit_text(
                f"❌ Операция не выполнена: {html.escape(clipped(exc, 600))}"
            )
            return
        action_label = {
            "activate": "активировано",
            "deactivate": "деактивировано",
            "delete": "удалено/деактивировано",
        }[action]
        errors = "\n".join(
            f"• {html.escape(error)}" for error in result.errors[:10]
        )
        error_text = (
            f"\n\nОшибок: <b>{len(result.errors)}</b>\n{errors}"
            if result.errors
            else ""
        )
        await progress.edit_text(
            f"✅ Завершено: {action_label} <b>{result.changed}</b> предложений.\n"
            f"Найдено обычных: {result.common_total}, валютных: {result.currency_total}"
            f"{error_text}",
            reply_markup=keyboard([
                [("🔄 Обновить список", f"builtin_open:{AUTO_LOTS_PLUGIN_UUID}")]
            ]),
        )

    @router.callback_query(F.data.startswith("ready_stats:"))
    async def ready_stats_period(callback: CallbackQuery) -> None:
        runtime = await require_builtin_plugin(
            callback.message, callback.from_user.id, ADVANCED_STATS_PLUGIN_UUID
        )
        if not runtime:
            await callback.answer()
            return
        raw_period = callback.data.split(":", 1)[1]
        days = None if raw_period == "all" else int(raw_period)
        await callback.answer("Собираю статистику…")
        try:
            stats = await asyncio.to_thread(load_sales_stats, runtime.account, days)
        except Exception:
            logger.exception("Advanced Profile Stats не получил продажи")
            await callback.message.answer("❌ FunPay не отдал историю продаж.")
            return
        try:
            balance = await asyncio.to_thread(load_detailed_balance, runtime.account)
            balance_text = (
                "\n\n💳 <b>Средства</b>\n"
                f"Можно вывести: <b>{format_money(balance.available_rub)} ₽ · "
                f"{format_money(balance.available_usd)} $ · {format_money(balance.available_eur)} €</b>\n"
                f"На удержании: {format_money(balance.total_rub - balance.available_rub)} ₽ · "
                f"{format_money(balance.total_usd - balance.available_usd)} $ · "
                f"{format_money(balance.total_eur - balance.available_eur)} €\n"
                f"Всего: {format_money(balance.total_rub)} ₽ · {format_money(balance.total_usd)} $ · "
                f"{format_money(balance.total_eur)} €"
            )
        except Exception:
            logger.exception("Advanced Profile Stats не получил баланс")
            balance_text = "\n\n⚠️ Не удалось загрузить подробный баланс."
        await callback.message.answer(
            format_sales_stats(stats) + balance_text,
            reply_markup=keyboard([
                [("📅 Другой период", f"builtin_open:{ADVANCED_STATS_PLUGIN_UUID}")]
            ]),
        )

    @router.callback_query(F.data == "ready_status:edit")
    async def ready_status_edit(callback: CallbackQuery, state: FSMContext) -> None:
        if not await require_builtin_plugin(
            callback.message, callback.from_user.id, STATUS_PLUGIN_UUID
        ):
            await callback.answer()
            return
        await callback.answer()
        await state.clear()
        await state.set_state(StatusPluginState.text)
        await callback.message.answer(
            "Отправьте новый текст статуса: от 1 до 600 символов. "
            "Разрешены переменные автоответчика. Для отмены: /cancel"
        )

    @router.message(StatusPluginState.text, F.text)
    async def ready_status_save(message: Message, state: FSMContext) -> None:
        if not manager.plugins.is_enabled(message.from_user.id, STATUS_PLUGIN_UUID):
            await state.clear()
            await message.answer("Status Plugin выключен или удалён.")
            return
        value = message.text.strip()
        if not 1 <= len(value) <= 600:
            await message.answer("Текст должен содержать от 1 до 600 символов.")
            return
        await db.set_plugin_setting(
            message.from_user.id, STATUS_PLUGIN_UUID, "status_text", value
        )
        await state.clear()
        await message.answer("✅ Статус сохранён.")
        await show_status_plugin(message, message.from_user.id)

    async def show_chat_carousel(target: Message, user_id: int, index: int) -> None:
        runtime = await require_runtime(target, user_id)
        if not runtime:
            return
        try:
            chats_map = await asyncio.to_thread(runtime.account.get_chats, True)
        except Exception:
            logger.exception("Не удалось получить чаты")
            await target.answer("❌ Не удалось получить список чатов.")
            return
        chats_list = list(chats_map.values())
        if not chats_list:
            await target.answer("Чатов пока нет.", reply_markup=keyboard([[("⬅️ Меню", "menu")]]))
            return
        index %= len(chats_list)
        chat = chats_list[index]
        previous_index = (index - 1) % len(chats_list)
        next_index = (index + 1) % len(chats_list)
        unread = "🟠 есть непрочитанные" if chat.unread else "⚪ прочитан"
        ref = chat_targets.target(runtime, chat.id)
        text = (
            f"💬 <b>{html.escape(chat.name or '—')}</b>\n"
            f"Чат: <code>{chat.id}</code> · {unread}\n"
            f"Позиция: <b>{index + 1}/{len(chats_list)}</b>\n\n"
            f"<pre>{html.escape(clipped(chat.last_message_text or '[изображение]', 1800))}</pre>"
        )
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="⬅️", callback_data=f"chat_view:{previous_index}"),
                InlineKeyboardButton(text=f"{index + 1}/{len(chats_list)}", callback_data="noop"),
                InlineKeyboardButton(text="➡️", callback_data=f"chat_view:{next_index}"),
            ],
            *([[InlineKeyboardButton(text="📖 История диалога", callback_data=f"chat_full:{ref}:{index}")],
               [InlineKeyboardButton(text="↩️ Ответить", callback_data=f"reply:{ref}"),
                InlineKeyboardButton(text="📷 Фото", callback_data=f"image_chat:{ref}")]] if ref else []),
            [
                InlineKeyboardButton(text="🌐 FunPay", url=f"https://funpay.com/chat/?node={chat.id}"),
                InlineKeyboardButton(text="⬅️ Меню", callback_data="menu"),
            ],
        ])
        try:
            await target.edit_text(text, reply_markup=markup)
        except TelegramBadRequest:
            await target.answer(text, reply_markup=markup)

    @router.callback_query(F.data == "chats")
    async def chats(callback: CallbackQuery) -> None:
        await callback.answer("Загружаю…")
        await show_chat_carousel(callback.message, callback.from_user.id, 0)

    @router.callback_query(F.data.startswith("chat_view:"))
    async def chat_view(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_chat_carousel(callback.message, callback.from_user.id, int(callback.data.split(":")[1]))

    @router.callback_query(F.data.startswith("chat_full:"))
    async def chat_full(callback: CallbackQuery) -> None:
        await callback.answer("Загружаю историю…")
        parts = callback.data.split(":")
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        if (len(parts) != 3 or not re.fullmatch(r"[0-9]{1,9}", parts[2])
                or not (chat_id := chat_targets.resolve(runtime, parts[1]))):
            await reopen_chat(callback.message)
            return
        _, ref, raw_index = parts
        try:
            chat, truncated = await asyncio.to_thread(
                load_full_chat, runtime.account, chat_id
            )
            chunks = format_chat_history(chat, runtime.account.id)
        except Exception:
            logger.exception("Не удалось получить полную историю чата %s", chat_id)
            await callback.message.answer("❌ FunPay не отдал историю этого чата.")
            return
        if truncated:
            await callback.message.answer(
                "ℹ️ Показаны последние 2000 сообщений: это защитный лимит для очень длинных чатов."
            )
        for index, chunk in enumerate(chunks):
            markup = None
            if index == len(chunks) - 1:
                markup = keyboard([
                    [("↩️ Ответить", f"reply:{ref}"), ("📷 Фото", f"image_chat:{ref}")],
                    [("↩️ К карточке чата", f"chat_view:{raw_index}")],
                ])
            await callback.message.answer(chunk, reply_markup=markup, disable_web_page_preview=True)

    @router.callback_query(F.data.startswith("reply:"))
    async def reply_from_notification(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        chat_id = chat_targets.resolve(runtime, callback.data.split(":", 1)[1])
        if not chat_id:
            await reopen_chat(callback.message)
            return
        await state.clear()
        await state.set_state(SendMessageState.text)
        await state.update_data(chat_id=chat_id, chat_scope=chat_targets.scope(runtime))
        await callback.message.answer(
            "Введите ответ покупателю. Можно использовать переменные из раздела автоответчика или /cancel."
        )

    @router.callback_query(F.data == "send_message")
    async def send_message_begin(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        await state.clear()
        await state.update_data(chat_scope=chat_targets.scope(runtime))
        await state.set_state(SendMessageState.chat_id)
        await callback.message.answer("Введите числовой ID чата из раздела «Последние чаты» или /cancel.")

    @router.message(SendMessageState.chat_id, F.text)
    async def send_message_chat(message: Message, state: FSMContext) -> None:
        value = message.text.strip()
        if not value.isdigit():
            await message.answer("ID чата должен состоять из цифр.")
            return
        await state.update_data(chat_id=int(value))
        await state.set_state(SendMessageState.text)
        await message.answer("Теперь отправьте текст сообщения (до 4000 символов).")

    @router.message(SendMessageState.text, F.text)
    async def send_message_text(message: Message, state: FSMContext) -> None:
        value = message.text.strip()
        if not value or len(value) > 4000:
            await message.answer("Текст должен содержать от 1 до 4000 символов.")
            return
        runtime = await require_runtime(message, message.from_user.id)
        if not runtime:
            await state.clear()
            return
        data = await state.get_data()
        if not await current_chat_draft(message, state, runtime, data):
            return
        chat = runtime.account.get_chat_by_id(data["chat_id"])
        order = None
        if data.get("order_id"):
            try:
                order = await asyncio.to_thread(runtime.account.get_order, data["order_id"])
            except Exception:
                logger.warning(
                    "Не удалось загрузить заказ %s для переменных сообщения",
                    data["order_id"],
                    exc_info=True,
                )
        rendered = render_template(
            value,
            account=runtime.account,
            chat_id=data["chat_id"],
            chat_name=chat.name if chat else None,
            order=order,
        )
        if not await current_chat_draft(message, state, runtime, data):
            return
        try:
            await asyncio.to_thread(
                runtime.account.send_message,
                data["chat_id"],
                rendered,
                chat.name if chat else None,
            )
        except Exception as exc:
            logger.exception("Ручное сообщение не отправлено")
            await message.answer(f"❌ FunPay не отправил сообщение: {html.escape(clipped(exc, 300))}")
            return
        chat_id = data["chat_id"]
        await state.clear()
        await message.answer(
            "✅ Сообщение отправлено. Можно продолжить переписку или открыть весь диалог.",
            reply_markup=conversation_actions_keyboard(runtime, chat_id),
        )

    async def ask_for_image(target: Message, state: FSMContext, state_value: State, destination: str) -> None:
        await state.set_state(state_value)
        await target.answer(
            f"Отправьте изображение для {destination} как фото или графический файл до 20 МБ. Для отмены: /cancel"
        )

    async def download_telegram_image(message: Message) -> bytes | None:
        file_obj = message.photo[-1] if message.photo else message.document
        if not file_obj:
            await message.answer("❌ Отправьте фото или файл изображения.")
            return None
        if message.document and not (message.document.mime_type or "").startswith("image/"):
            await message.answer("❌ Документ должен быть изображением PNG, JPG, WEBP или GIF.")
            return None
        if file_obj.file_size and file_obj.file_size >= 20 * 1024 * 1024:
            await message.answer("❌ Размер изображения должен быть меньше 20 МБ.")
            return None
        buffer = BytesIO()
        await message.bot.download(file_obj, destination=buffer)
        return buffer.getvalue()

    @router.callback_query(F.data == "images")
    async def images_menu(callback: CallbackQuery) -> None:
        await callback.answer()
        await callback.message.answer(
            "🖼 <b>Изображения FunPay</b>\n\n"
            "Фото можно сразу отправить покупателю либо загрузить и прикрепить к существующему лоту.",
            reply_markup=keyboard([
                [("💬 Отправить в чат", "image_chat_begin")],
                [("🛒 Добавить в лот", "image_lot_begin")],
                [("⬅️ Меню", "menu")],
            ]),
        )

    @router.callback_query(F.data == "image_chat_begin")
    async def image_chat_begin(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        await state.clear()
        await state.update_data(chat_scope=chat_targets.scope(runtime))
        await state.set_state(UploadImageState.chat_id)
        await callback.message.answer("Введите числовой ID чата, куда отправить изображение.")

    @router.message(UploadImageState.chat_id, F.text)
    async def image_chat_id(message: Message, state: FSMContext) -> None:
        if not message.text.strip().isdigit():
            await message.answer("ID чата должен состоять из цифр.")
            return
        await state.update_data(chat_id=int(message.text.strip()))
        await ask_for_image(message, state, UploadImageState.chat_file, "чата")

    @router.callback_query(F.data.startswith("image_chat:"))
    async def image_chat_direct(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        chat_id = chat_targets.resolve(runtime, callback.data.split(":", 1)[1])
        if not chat_id:
            await reopen_chat(callback.message)
            return
        await state.clear()
        await state.update_data(chat_id=chat_id, chat_scope=chat_targets.scope(runtime))
        await ask_for_image(callback.message, state, UploadImageState.chat_file, "чата")

    @router.message(UploadImageState.chat_file)
    async def image_chat_file(message: Message, state: FSMContext) -> None:
        runtime = await require_runtime(message, message.from_user.id)
        if not runtime:
            await state.clear()
            return
        data = await state.get_data()
        if not await current_chat_draft(message, state, runtime, data):
            return
        image_data = await download_telegram_image(message)
        if image_data is None:
            return
        if not await current_chat_draft(message, state, runtime, data):
            return
        try:
            await asyncio.to_thread(runtime.account.send_image, data["chat_id"], image_data)
        except Exception as exc:
            logger.exception("Не удалось отправить изображение в чат")
            await message.answer(f"❌ FunPay не принял изображение: {html.escape(clipped(exc, 400))}")
            return
        chat_id = data["chat_id"]
        await state.clear()
        await message.answer(
            "✅ Изображение отправлено в чат FunPay.",
            reply_markup=conversation_actions_keyboard(runtime, chat_id),
        )

    @router.callback_query(F.data == "image_lot_begin")
    async def image_lot_begin(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        await state.set_state(UploadImageState.lot_id)
        await callback.message.answer("Введите ID существующего лота, к которому добавить изображение.")

    @router.message(UploadImageState.lot_id, F.text)
    async def image_lot_id(message: Message, state: FSMContext) -> None:
        if not message.text.strip().isdigit():
            await message.answer("ID лота должен состоять из цифр.")
            return
        await state.update_data(lot_id=int(message.text.strip()))
        await ask_for_image(message, state, UploadImageState.lot_file, "лота")

    @router.message(UploadImageState.lot_file)
    async def image_lot_file(message: Message, state: FSMContext) -> None:
        runtime = await require_runtime(message, message.from_user.id)
        if not runtime:
            await state.clear()
            return
        image_data = await download_telegram_image(message)
        if image_data is None:
            return
        data = await state.get_data()
        try:
            image_id = await asyncio.to_thread(runtime.account.upload_image, image_data, "offer")
            lot_fields = await asyncio.to_thread(runtime.account.get_lot_fields, data["lot_id"])
            if image_id not in lot_fields.images:
                lot_fields.images.append(image_id)
            await asyncio.to_thread(runtime.account.save_lot, lot_fields.renew_fields())
        except Exception as exc:
            logger.exception("Не удалось добавить изображение к лоту")
            await message.answer(f"❌ Не удалось обновить лот: {html.escape(clipped(exc, 400))}")
            return
        await state.clear()
        await message.answer(
            f"✅ Изображение <code>{image_id}</code> добавлено к лоту <code>{data['lot_id']}</code>.",
            reply_markup=main_keyboard(),
        )

    @router.callback_query(F.data == "noop")
    async def noop(callback: CallbackQuery) -> None:
        await callback.answer()

    async def show_order(target: Message, user_id: int, order_id: str) -> None:
        runtime = await require_runtime(target, user_id)
        if not runtime:
            return
        try:
            order = await asyncio.to_thread(runtime.account.get_order, order_id)
            if runtime.account.id not in {order.seller_id, order.buyer_id}:
                raise RuntimeError("заказ не принадлежит подключённому аккаунту")
        except Exception as exc:
            logger.exception("Не удалось получить заказ %s", order_id)
            await target.answer(
                f"❌ Не удалось загрузить заказ: {html.escape(clipped(exc, 400))}",
                reply_markup=keyboard([[("⬅️ Меню", "menu")]]),
            )
            return

        buttons: list[list[InlineKeyboardButton]] = []
        if ref := chat_targets.target(runtime, order.chat_id):
            buttons.append([
                InlineKeyboardButton(
                    text="↩️ Ответить", callback_data=f"order_reply:{order.id}"
                ),
                InlineKeyboardButton(text="💬 Весь чат", callback_data=f"chat_full:{ref}:0"),
            ])
        if order.seller_id == runtime.account.id and order.status is types.OrderStatuses.PAID:
            buttons.append([
                InlineKeyboardButton(text="💸 Вернуть деньги", callback_data=f"refund_ask:{order.id}")
            ])
        buttons.append([
            InlineKeyboardButton(text="🌐 Открыть на FunPay", url=f"https://funpay.com/orders/{order.id}/")
        ])
        buttons.append([InlineKeyboardButton(text="⬅️ Меню", callback_data="menu")])
        await target.answer(
            format_order(order),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
            disable_web_page_preview=True,
        )

    @router.callback_query(F.data == "pending_orders")
    async def pending_orders(callback: CallbackQuery) -> None:
        await callback.answer("Загружаю заказы…")
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return

        loading_msg = await callback.message.answer("⏳ <i>Получаю список незавершённых заказов с FunPay…</i>")
        try:
            # Получаем заказы в статусе 'paid' (оплаченные и ожидающие выполнения)
            _, sales, _, _ = await asyncio.to_thread(
                runtime.account.get_sales,
                include_paid=True,
                include_closed=False,
                include_refunded=False,
                state="paid",
            )
        except Exception as exc:
            logger.warning("Не удалось загрузить незавершённые заказы: %s", exc, exc_info=True)
            try:
                await loading_msg.delete()
            except Exception:
                pass
            await callback.message.answer(
                f"❌ Ошибка загрузки заказов: {html.escape(clipped(exc, 300))}",
                reply_markup=keyboard([[("⬅️ Меню", "menu")]]),
            )
            return

        try:
            await loading_msg.delete()
        except Exception:
            pass

        if not sales:
            await callback.message.answer(
                "🟢 <b>У вас нет незавершённых заказов!</b>\nВсе заказы выполнены либо закрыты.",
                reply_markup=keyboard([
                    [("🔍 Найти заказ по ID", "order_lookup")],
                    [("⬅️ Меню", "menu")],
                ]),
            )
            return

        buttons = []
        for order in sales[:25]:
            label = f"📦 #{order.id} · {clipped(order.description, 20)} · {format_money(order.price)} ₽"
            buttons.append([(label, f"order_view:{order.id}")])

        buttons.append([("🔍 Найти заказ по ID", "order_lookup")])
        buttons.append([("🔄 Обновить", "pending_orders"), ("⬅️ Меню", "menu")])

        await callback.message.answer(
            f"📦 <b>Незавершённые заказы ({len(sales)}):</b>\n"
            "Выберите заказ из списка ниже для просмотра деталей, ответа покупателю или возврата средств:",
            reply_markup=keyboard(buttons),
        )

    @router.callback_query(F.data == "order_lookup")
    async def order_lookup(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        if not await require_runtime(callback.message, callback.from_user.id):
            return
        await state.set_state(OrderState.order_id)
        await callback.message.answer("Введите ID заказа без символа #. Для отмены: /cancel")

    @router.message(OrderState.order_id, F.text)
    async def order_lookup_id(message: Message, state: FSMContext) -> None:
        order_id = message.text.strip().removeprefix("#")
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,40}", order_id):
            await message.answer("ID заказа выглядит некорректно. Введите его ещё раз или нажмите /cancel.")
            return
        await state.clear()
        await show_order(message, message.from_user.id, order_id)

    @router.callback_query(F.data.startswith("order_view:"))
    async def order_view(callback: CallbackQuery) -> None:
        await callback.answer("Загружаю заказ…")
        order_id = callback.data.split(":", 1)[1]
        await show_order(callback.message, callback.from_user.id, order_id)

    @router.callback_query(F.data.startswith("order_reply:"))
    async def order_reply(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer("Загружаю заказ…")
        order_id = callback.data.split(":", 1)[1]
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        try:
            order = await asyncio.to_thread(runtime.account.get_order, order_id)
            if runtime.account.id not in {order.seller_id, order.buyer_id}:
                raise RuntimeError("заказ не принадлежит подключённому аккаунту")
            if not str(order.chat_id).isdigit():
                raise RuntimeError("у заказа нет личного чата")
        except Exception as exc:
            logger.warning("Не удалось открыть ответ по заказу %s", order_id, exc_info=True)
            await callback.message.answer(
                f"❌ Нельзя открыть ответ по заказу: {html.escape(clipped(exc, 400))}"
            )
            return
        await state.clear()
        await state.set_state(SendMessageState.text)
        await state.update_data(chat_id=int(order.chat_id), order_id=order.id, chat_scope=chat_targets.scope(runtime))
        await callback.message.answer(
            "Введите ответ покупателю. Переменные заказа и чата будут подставлены автоматически."
        )

    @router.callback_query(F.data.startswith("review_manual:"))
    async def review_manual(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        order_id = callback.data.split(":", 1)[1]
        if not await require_runtime(callback.message, callback.from_user.id):
            return
        await state.clear()
        await state.update_data(order_id=order_id)
        await state.set_state(ReviewReplyState.text)
        await callback.message.answer(
            "Введите ответ на отзыв до 999 символов. Можно использовать переменные. Для отмены: /cancel"
        )

    @router.message(ReviewReplyState.text, F.text)
    async def review_manual_text(message: Message, state: FSMContext) -> None:
        runtime = await require_runtime(message, message.from_user.id)
        if not runtime:
            await state.clear()
            return
        data = await state.get_data()
        try:
            order = await asyncio.to_thread(runtime.account.get_order, data["order_id"])
            if order.seller_id != runtime.account.id or not order.review:
                raise RuntimeError("у заказа нет доступного отзыва покупателя")
            text = normalize_review_reply(
                render_template(
                    message.text,
                    order=order,
                    review=order.review,
                    account=runtime.account,
                )
            )
            if not text:
                raise RuntimeError("ответ не может быть пустым")
            await asyncio.to_thread(runtime.account.send_review, order.id, text)
        except Exception as exc:
            logger.exception("Не удалось отправить ручной ответ на отзыв")
            await message.answer(
                f"❌ Ответ не отправлен: {html.escape(clipped(exc, 500))}"
            )
            return
        order_id = data["order_id"]
        await state.clear()
        await message.answer(
            "✅ Ответ на отзыв отправлен.",
            reply_markup=keyboard([
                [("📦 Открыть заказ", f"order_view:{order_id}")],
                [("⭐ Настройки автоответов", "review_replies")],
            ]),
        )

    @router.callback_query(F.data.startswith("refund_ask:"))
    async def refund_ask(callback: CallbackQuery) -> None:
        order_id = callback.data.split(":", 1)[1]
        await callback.answer()
        await callback.message.answer(
            f"⚠️ Вернуть покупателю всю сумму заказа <code>{html.escape(order_id)}</code>?\n"
            "Действие выполняется на FunPay и необратимо.",
            reply_markup=keyboard([
                [("Да, вернуть деньги", f"refund_do:{order_id}")],
                [("Отмена", f"refund_cancel:{order_id}")],
            ]),
        )

    @router.callback_query(F.data.startswith("refund_cancel:"))
    async def refund_cancel(callback: CallbackQuery) -> None:
        await callback.answer("Возврат отменён")
        await callback.message.edit_text("Возврат отменён.")

    @router.callback_query(F.data.startswith("refund_do:"))
    async def refund_do(callback: CallbackQuery) -> None:
        order_id = callback.data.split(":", 1)[1]
        await callback.answer("Проверяю заказ…")
        runtime = await require_runtime(callback.message, callback.from_user.id)
        if not runtime:
            return
        try:
            order = await asyncio.to_thread(runtime.account.get_order, order_id)
            if order.seller_id != runtime.account.id:
                raise RuntimeError("заказ не принадлежит подключённому продавцу")
            if order.status is not types.OrderStatuses.PAID:
                raise RuntimeError(f"возврат недоступен для статуса {order.status.name}")
            await asyncio.to_thread(runtime.account.refund, order_id)
        except Exception as exc:
            logger.exception("Возврат заказа %s не выполнен", order_id)
            await callback.message.edit_text(
                f"❌ Возврат заказа <code>{html.escape(order_id)}</code> не выполнен: "
                f"{html.escape(clipped(exc, 500))}"
            )
            return
        await callback.message.edit_text(
            f"✅ Деньги по заказу <code>{html.escape(order_id)}</code> возвращены покупателю.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="🌐 Открыть заказ", url=f"https://funpay.com/orders/{order_id}/")
            ]]),
        )

    async def show_account(target: Message, user_id: int) -> None:
        row = await db.get_user(user_id)
        account_row = await db.get_active_marketplace_account(user_id, "funpay")
        accounts = await db.list_marketplace_accounts(user_id, "funpay")
        if not row or not account_row:
            await target.answer("Аккаунт не подключён.", reply_markup=keyboard([[("🔗 Подключить", "connect")]]))
            return
        try:
            proxy = proxy_label(secrets.decrypt(account_row["proxy_enc"]))
        except (InvalidToken, ValueError, TypeError):
            proxy = "не удалось расшифровать"
        status = "🟢 работает" if manager.get(user_id) else "🔴 остановлен"
        await target.answer(
            "⚙️ <b>Аккаунт</b>\n"
            f"FunPay: <b>{html.escape(account_row['username'] or '—')}</b> "
            f"(<code>{account_row['external_id']}</code>)\n"
            f"Всего аккаунтов: <b>{len(accounts)}</b>\n"
            f"Прокси: <code>{html.escape(proxy)}</code>\n"
            f"Runner: {status}\n"
            f"Вечный онлайн / обновление сессии: {bool_icon(row['keep_online_enabled'])}",
            reply_markup=keyboard([
                [(f"{bool_icon(row['keep_online_enabled'])} Поддерживать сессию", "toggle:keep_online_enabled")],
                [("👥 Переключить аккаунт", "account_switch:funpay")],
                [("➕ Добавить", "connect"), ("🔄 Переподключить", "reconnect")],
                [("🔑 Изменить данные", "connect")],
                [("🗑 Отключить аккаунт", "disconnect_confirm")],
                [("⬅️ Меню", "menu")],
            ]),
        )

    @router.callback_query(F.data == "account")
    async def account(callback: CallbackQuery) -> None:
        await callback.answer()
        await show_account(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "reconnect")
    async def reconnect(callback: CallbackQuery) -> None:
        await callback.answer("Переподключаю…")
        try:
            account_row = await db.get_active_marketplace_account(
                callback.from_user.id, "funpay"
            )
            if not account_row:
                raise RuntimeError("аккаунт не найден")
            await manager.start(callback.from_user.id, row=account_row)
        except Exception as exc:
            logger.exception("Переподключение не удалось")
            await callback.message.answer(
                f"❌ Переподключиться не удалось. {funpay_connection_error_message(exc)}"
            )
            return
        await callback.message.answer("✅ Подключение восстановлено.")
        await show_main(callback.message, callback.from_user.id)

    @router.callback_query(F.data == "disconnect_confirm")
    async def disconnect_confirm(callback: CallbackQuery) -> None:
        await callback.answer()
        await callback.message.answer(
            "Удалить сохранённые прокси и golden_key и остановить автоматизацию?",
            reply_markup=keyboard([[("Да, отключить", "disconnect"), ("Нет", "account")]]),
        )

    @router.callback_query(F.data == "disconnect")
    async def disconnect(callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        account_row = await db.get_active_marketplace_account(
            callback.from_user.id, "funpay"
        )
        if account_row:
            account_id = int(account_row["id"])
            await manager.stop_funpay_account(account_id)
            replacement = await db.delete_marketplace_account(
                callback.from_user.id, "funpay", account_id
            )
            if replacement:
                await manager.activate_account(
                    callback.from_user.id, "funpay", int(replacement["id"])
                )
        await state.clear()
        await callback.message.answer(
            "Текущий FunPay-аккаунт, его прокси и golden_key удалены.",
        )
        await show_main(callback.message, callback.from_user.id)

    @router.message()
    async def fallback(message: Message) -> None:
        try:
            if await manager.plugins.dispatch_telegram_message(
                message.from_user.id, message
            ):
                return
        except Exception:
            logger.exception("Ошибка Telegram-хэндлера плагина")
        await show_main(message, message.from_user.id)

    @router.callback_query()
    async def plugin_callback_fallback(callback: CallbackQuery) -> None:
        try:
            if await manager.plugins.dispatch_telegram_callback(
                callback.from_user.id, callback
            ):
                return
        except Exception:
            logger.exception("Ошибка callback-хэндлера плагина")
        await callback.answer("Действие устарело или не поддерживается", show_alert=True)

    return router


# Keep the UI handlers separate from the polling startup hooks in run_bot.
build_miniapp_router = build_router


async def main() -> None:
    config = Config.from_env()
    db = Database(config.database_url)
    await db.connect()
    bot = Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    secrets = SecretBox(config.app_secret)
    manager = RuntimeManager(bot, db, secrets)
    dispatcher = Dispatcher()
    dispatcher.include_router(build_router(db, manager, secrets))
    await bot.set_my_commands([
        BotCommand(command="start", description="Открыть меню"),
        BotCommand(command="cancel", description="Отменить текущее действие"),
    ])
    try:
        await bot.delete_webhook(drop_pending_updates=True)
    except Exception:
        logger.warning("Не удалось сбросить webhook перед запуском polling", exc_info=True)
    try:
        try:
            await manager.start_saved()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "Восстановление сохранённых аккаунтов завершилось с ошибкой; "
                "Telegram polling всё равно будет запущен"
            )
        await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
    finally:
        await manager.close()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
