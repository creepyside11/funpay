# FunPay Telegram Bot Plugin SDK

Версия контракта: `aiogram-compat-1`

Целевой проект: `creepyside11/funpay`

Формат: одиночный Python-модуль, совместимый с основной моделью плагинов FunPayCardinal.

Этот файл предназначен одновременно для разработчика и для нейросети, которая генерирует плагин.
Он описывает **реально реализованный** интерфейс текущего репозитория. Не используйте методы и
внутренние модули оригинального FunPayCardinal, если они явно не перечислены здесь.

## 1. Короткая инструкция для нейросети

При генерации плагина соблюдайте все правила:

1. Создавайте ровно один UTF-8 файл с расширением `.py`, размером до 512 КБ.
2. Используйте только Python standard library, `FunPayAPI`, `cardinal`, официальный пакет
   `telethon` и перечисленные ниже классы `telebot.types`, если пользователь отдельно не подтвердил
   добавление другой внешней зависимости.
3. Создайте новый канонический UUID версии 4 в нижнем регистре. Не копируйте UUID из примеров.
4. Объявите все обязательные метаданные на уровне модуля.
5. Обработчики должны быть обычными синхронными функциями `def`, не `async def`.
6. Не запускайте сеть, бесконечные циклы и фоновые потоки во время импорта файла.
7. Для событий используйте только атрибуты, перечисленные в этом документе, либо проверяйте
   неизвестный атрибут через `getattr`.
8. Экранируйте пользовательские строки перед вставкой в Telegram HTML через `html.escape`.
9. Не отвечайте на собственные FunPay-сообщения: проверяйте `author_id`, `by_bot` и `by_vertex`.
10. Не регистрируйте одинаковый Telegram-обработчик несколько раз.
11. Держите `callback_data` короче 64 байт.
12. Не храните токены, golden_key, прокси и пароли в исходнике или логах.
13. `BIND_TO_PRE_DELIVERY` и `BIND_TO_POST_DELIVERY` вызываются вокруг встроенной автовыдачи.
    Не отправляйте товар повторно из POST-хука: проверяйте `event.delivered` и `event.error`.
14. `SETTINGS_PAGE=True` создаёт постоянную кнопку «⚙️ Настройки» рядом с выключением и удалением
    плагина. Плагин обязан зарегистрировать обработчик callback `47:<UUID>:<offset>`.
15. Для Telegram user-account через Telethon объявите `TELETHON=True`. Не запрашивайте номер,
    код или 2FA самостоятельно: встроенный мастер плагина делает это по шагам.
16. После генерации проверьте раздел «Финальный чек-лист».

## 2. Установка и жизненный цикл

Пользователь открывает:

`Плагины → Загрузить плагин → Я понимаю риск`

и отправляет файл как Telegram-документ. Загрузчик:

1. проверяет `.py`, UTF-8, размер и маркер `noplug` в первой строке;
2. импортирует модуль;
3. проверяет метаданные, UUID4 и списки хуков;
4. сохраняет исходник и метаданные в PostgreSQL;
5. вызывает хуки инициализации и запуска;
6. восстанавливает модуль из PostgreSQL после перезапуска процесса.

Плагин можно выключить без удаления. У выключенного плагина не выполняются хуки событий и
зарегистрированные Telegram-обработчики. При удалении вызывается `BIND_TO_DELETE`, удаляются
обработчики, исходник runtime и связанные настройки.

Плагин выполняется с правами процесса бота и имеет доступ к его окружению и FunPay-аккаунту.

### 2.1. Публикация в общем каталоге

После локальной установки пользователь может открыть:

`Плагины → Мои плагины → <название> → Опубликовать в каталоге`

Бот запрашивает отдельное подробное описание длиной 40–2000 символов. Оно должно объяснять:

- назначение и основной сценарий использования;
- добавляемые команды и кнопки;
- порядок настройки;
- требуемые разрешения, внешние сервисы и зависимости;
- важные ограничения и потенциально опасные действия.

В каталог копируются текущие метаданные и полный исходник установленного файла. Публикация общая
для всех пользователей одного экземпляра бота. Любой пользователь может открыть карточку, прочитать
описание, скачать `.py` и после отдельного подтверждения установить его себе. Автор публикации
определяется по Telegram ID; отображаемое имя — username или полное имя на момент публикации.

Один UUID может принадлежать только одной публикации. Автор может обновить свою карточку: при
подтверждении бот заново копирует актуальную версию, метаданные и исходник установленного плагина.
Чужую или официальную публикацию перезаписать нельзя. При снятии публикации она исчезает из каталога,
но уже установленные у других пользователей копии не удаляются.

Каталог сообщества не является песочницей и не гарантирует безопасность. Перед установкой бот даёт
скачать исходник и предупреждает, что код сможет обращаться к FunPay, golden_key, сети, базе и
переменным окружения. Не включайте в описание или исходник секреты, персональные данные и токены.

## 3. Обязательные поля модуля

| Поле | Точный тип | Требование |
|---|---|---|
| `NAME` | строка | Отображаемое название. |
| `VERSION` | строка | Версия, рекомендуется SemVer: `1.0.0`. |
| `DESCRIPTION` | строка | Краткое назначение. |
| `CREDITS` | строка | Автор или источник. |
| `SETTINGS_PAGE` | bool | Добавлять ли постоянную кнопку «⚙️ Настройки» в карточку плагина. |
| `UUID` | строка | Канонический UUID4 в нижнем регистре. |
| `BIND_TO_DELETE` | callable или `None` | Обработчик удаления `(cardinal, callback)`. |

Опциональное поле `TELETHON` имеет тип `bool`. При `TELETHON=True` карточка плагина получает
встроенную страницу «Telegram / Telethon». Поле не заменяет `SETTINGS_PAGE` и не требует от плагина
создавать собственную форму входа.

Загрузчик преобразует текстовые метаданные через `str`, но нейросеть всё равно должна создавать
их строками. UUID должен пройти обе проверки:

```python
from uuid import UUID

assert UUID(UUID_TEXT, version=4)
assert str(UUID(UUID_TEXT, version=4)) == UUID_TEXT
```

Первая строка не должна содержать отдельное слово `noplug`.

## 4. Полный список хуков

Каждый `BIND_TO_*` — список или tuple вызываемых объектов. Необъявленное имя считается пустым
списком. Любое другое значение отклоняет плагин.

### 4.1 Жизненный цикл

| Имя | Сигнатура функции | Когда вызывается |
|---|---|---|
| `BIND_TO_PRE_INIT` | `(cardinal)` | после импорта, перед завершением инициализации |
| `BIND_TO_POST_INIT` | `(cardinal)` | после PRE_INIT |
| `BIND_TO_PRE_START` | `(cardinal)` | перед началом обычной работы runtime |
| `BIND_TO_POST_START` | `(cardinal)` | после PRE_START |
| `BIND_TO_PRE_STOP` | `(cardinal)` | перед остановкой runtime |
| `BIND_TO_POST_STOP` | `(cardinal)` | после PRE_STOP |
| `BIND_TO_TELETHON_READY` | `(cardinal, client)` | сохранённая сессия запущена или вход только что завершён |
| `BIND_TO_TELETHON_DISCONNECTED` | `(cardinal, client)` | перед выключением или ручным удалением сессии |

При первой загрузке нового плагина четыре стартовых хука вызываются только для него. При
восстановлении runtime они вызываются для всех включённых плагинов.

### 4.2 События FunPay

Все функции получают `(cardinal, event)`.

| Имя | Класс события | Основные данные |
|---|---|---|
| `BIND_TO_INIT_MESSAGE` | `events.InitialChatEvent` | `event.chat` |
| `BIND_TO_MESSAGES_LIST_CHANGED` | `events.ChatsListChangedEvent` | базовые поля события |
| `BIND_TO_LAST_CHAT_MESSAGE_CHANGED` | `events.LastChatMessageChangedEvent` | `event.chat` |
| `BIND_TO_NEW_MESSAGE` | `events.NewMessageEvent` | `event.message`, `event.stack` |
| `BIND_TO_INIT_ORDER` | `events.InitialOrderEvent` | `event.order` |
| `BIND_TO_NEW_ORDER` | `events.NewOrderEvent` | `event.order` |
| `BIND_TO_ORDERS_LIST_CHANGED` | `events.OrdersListChangedEvent` | `event.purchases`, `event.sales` |
| `BIND_TO_ORDER_STATUS_CHANGED` | `events.OrderStatusChangedEvent` | `event.order` |

Каждое событие также имеет `runner_tag`, `type` и `time`.

### 4.3 Операционные хуки

| Имя | Состояние в этом проекте |
|---|---|
| `BIND_TO_PRE_LOTS_RAISE` | вызывается перед поднятием категории; аргументы `(cardinal, category)` |
| `BIND_TO_POST_LOTS_RAISE` | вызывается после поднятия; аргументы `(cardinal, category, result_text)` |
| `BIND_TO_PRE_DELIVERY` | перед отправкой шаблона автовыдачи; аргументы `(cardinal, event)` |
| `BIND_TO_POST_DELIVERY` | после отправки или ошибки автовыдачи; аргументы `(cardinal, event)` |

Для delivery-хуков используется тот же `events.NewOrderEvent`, дополненный полями:

| Поле | Тип | Значение |
|---|---|---|
| `event.order` | `OrderShortcut` | новый заказ FunPay |
| `event.delivery_rule_id` | `int` | ID правила в PostgreSQL |
| `event.delivered` | `bool` | подтверждена ли отправка товара в чат |
| `event.delivery_text` | `str \| None` | итоговый отправленный текст, включая подставленный товар |
| `event.goods_delivered` | `int` | число выданных единиц |
| `event.goods_left` | `int` | остаток строк товара после попытки |
| `event.error` | `int` | `0` при нормальной обработке, `1` при ошибке |
| `event.error_text` | `str \| None` | причина ошибки или нехватки товара |

PRE-хук вызывается после атомарного резервирования строк товара, но до отправки сообщения. POST-хук
вызывается и при успехе, и при нехватке товара, и при ошибке отправки. Если отправка не удалась,
зарезервированные строки возвращаются в начало запаса до POST-хука. Не изменяйте перечисленные поля
для управления встроенной логикой: они предназначены для наблюдения и интеграций.

### 4.4 Удаление

`BIND_TO_DELETE` — одна функция или `None`, а не список:

```python
def on_delete(cardinal, callback):
    # callback может быть Telegram CallbackQuery или None.
    # Очистите только данные своего плагина.
    return None


BIND_TO_DELETE = on_delete
```

Ошибка обработчика записывается в лог, но удаление записи плагина всё равно продолжается.

## 5. Объект cardinal

Обработчик получает экземпляр совместимого `CardinalAdapter`.

### 5.1 Гарантированные атрибуты

| Атрибут | Значение |
|---|---|
| `cardinal.account` | активный `FunPayAPI.Account` пользователя |
| `cardinal.runner` | активный `FunPayAPI.Runner` |
| `cardinal.telegram` | Telegram-мост текущего пользователя |
| `cardinal.plugins` | dict `{uuid: PluginData}` текущего runtime |
| `cardinal.profile` | профиль после `update_lots_and_categories()`, иначе может быть `None` |
| `cardinal.curr_profile` | то же совместимое поле |
| `cardinal.tg_profile` | то же совместимое поле |
| `cardinal.lots_ids` | список ID после обновления профиля |
| `cardinal.MAIN_CFG` | совместимый `ConfigParser` с базовыми секциями |
| `cardinal.autoraise_enabled` | bool |
| `cardinal.old_mode_enabled` | всегда `False` |

### 5.2 Гарантированные методы

```python
cardinal.send_message(chat_id, message_text, chat_name=None)
```

Синхронно отправляет сообщение через FunPay и возвращает список с объектом отправленного сообщения.

```python
cardinal.get_order_from_object(obj, order_id=None)
```

Получает полный заказ. Если `order_id` не передан, пытается взять ID из `OrderShortcut` или найти
`#ORDER_ID` в строковом представлении объекта.

```python
cardinal.add_telegram_commands(uuid, commands)
```

Сохраняет описания команд внутри `PluginData`. Общий список BotFather не меняется, потому что один
aiogram-бот обслуживает несколько FunPay-аккаунтов.

```python
cardinal.run_handlers(handlers, args)
cardinal.update_lots_and_categories()
cardinal.update_session()
```

`update_lots_and_categories()` обновляет поля профиля и `lots_ids`. `update_session()` обновляет
FunPay-сессию. Оба метода синхронные.

Также доступны импорты:

```python
from cardinal import Cardinal, get_cardinal
```

`get_cardinal()` возвращает адаптер текущего потока или `None`. Внутри обычного хука используйте
переданный аргумент `cardinal`; это понятнее и надёжнее.

## 6. Telegram API совместимости

Плагин работает не с настоящим `TeleBot`, а с синхронным фасадом над aiogram. Вызовы из хуков
переносятся в основной event loop и ждут результата до 30 секунд.

### 6.1 Отправка и изменение сообщений

```python
bot = cardinal.telegram.bot

bot.send_message(chat_id, text, reply_markup=None, **aiogram_compatible_kwargs)
bot.edit_message_text(text, chat_id, message_id, reply_markup=None, **kwargs)
bot.edit_message_reply_markup(chat_id, message_id, reply_markup=None, **kwargs)
bot.answer_callback_query(callback_query_id, text=None, **kwargs)
bot.delete_message(chat_id, message_id)
```

`cardinal.telegram.send_notification(text, reply_markup=None, **kwargs)` отправляет сообщение
владельцу текущего FunPay-аккаунта.

### 6.2 Регистрация обработчиков

```python
bot.register_message_handler(callback, commands=["command"], content_types=["text"], func=None)
bot.register_callback_query_handler(callback, func=lambda call: call.data == "my_action")

@bot.message_handler(commands=["command"])
def command_handler(message):
    ...

@bot.callback_query_handler(func=lambda call: call.data.startswith("my_plugin:"))
def callback_handler(call):
    ...
```

Поддержаны только фильтры:

- `commands`: список имён без `/`;
- `content_types`: `text`, `document`, `photo`;
- `func`: синхронный predicate.

Обработчик получает совместимую оболочку `telebot.types.Message` или
`telebot.types.CallbackQuery`. Обработчики проверяются по порядку регистрации, и первый совпавший
останавливает дальнейший plugin-fallback.

Методы `cardinal.telegram.msg_handler()` и `cardinal.telegram.cbq_handler()` являются короткими
формами регистрации. `cardinal.telegram.add_command_to_menu()` и `set_state()` сейчас являются
совместимыми заглушками и ничего не меняют.

### 6.3 Реализованные telebot.types

```python
from telebot.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    CallbackQuery,
)
```

`InlineKeyboardButton` поддерживает `text`, `url`, `callback_data`.

`InlineKeyboardMarkup(row_width=3)` поддерживает:

```python
markup.add(button1, button2, row_width=2)
markup.row(button1, button2)
```

Не используйте ReplyKeyboardMarkup, ForceReply, InputMedia, WebApp и специфические классы
pyTelegramBotAPI: их нет в локальном слое совместимости.

### 6.4 Официальный Telethon и Telegram user-account

В образ включён официальный пакет `Telethon==1.44.0`. Администратор экземпляра один раз создаёт
Telegram API application на `my.telegram.org` и задаёт секреты окружения:

```text
TELETHON_API_ID=12345678
TELETHON_API_HASH=0123456789abcdef0123456789abcdef
```

Плагин только объявляет:

```python
TELETHON = True
```

После установки пользователь открывает:

`Плагины → Мои плагины → <плагин> → Telegram / Telethon`

Встроенный мастер выполняет вход строго по шагам:

`номер → код Telegram → пароль 2FA (если включён)`

1. номер телефона в международном формате;
2. одноразовый код Telegram;
3. пароль 2FA, если Telegram запросил его.

Плагин не должен самостоятельно запрашивать номер, код или пароль 2FA. Сообщения с этими
значениями бот удаляет по возможности; одноразовый код не сохраняется. После входа номер,
Telethon `StringSession` и пароль 2FA шифруются тем же `APP_SECRET`, который защищает golden_key.
Можно последовательно добавить несколько Telegram-аккаунтов одному плагину; повторный вход в тот же
аккаунт обновляет его сессию. Записи изолированы по владельцу бота, UUID плагина и Telegram user ID. Зашифрованный пароль
может использоваться доверенной автоматизацией плагина без повторного запроса, например для
передачи владельца канала. При удалении плагина или ручном отключении сессия и пароль удаляются
каскадно.

Пользователь не создаёт, не копирует и не вводит `StringSession`: это внутренний формат хранения,
который бот генерирует только после успешных шагов с номером, кодом и 2FA.

`BIND_TO_TELETHON_READY` получает настоящий `telethon.TelegramClient`. Хуки SDK синхронные и
выполняются в worker thread, поэтому async-операции передаются в основной event loop методом
`cardinal.telethon.run(...)`:

```python
from telethon import events

TELETHON = True


async def on_telegram_message(event):
    # Это обычный async event Telethon; обработчик вызывается самим Telethon.
    print(event.raw_text)


def telethon_ready(cardinal, client):
    async def setup():
        client.add_event_handler(
            on_telegram_message,
            events.NewMessage(incoming=True),
        )
        me = await client.get_me()
        await client.send_message("me", f"Плагин запущен для {me.id}")
        dialogs = await client.get_dialogs(limit=10)
        return len(dialogs)

    count = cardinal.telethon.run(setup(), timeout=60)
    cardinal.telegram.send_notification(
        f"Telethon готов, загружено диалогов: {count}"
    )


def telethon_disconnected(cardinal, client):
    # При необходимости удалите зарегистрированные event handlers до disconnect.
    return None


BIND_TO_TELETHON_READY = [telethon_ready]
BIND_TO_TELETHON_DISCONNECTED = [telethon_disconnected]
```

Также можно получить активный клиент позже:

```python
client = cardinal.telethon.get_client(UUID)
if client:
    result = cardinal.telethon.run(client.send_message("me", "Проверка"))
```

Для плагина с несколькими аккаунтами используйте `cardinal.telethon.get_clients(UUID)`. Метод
возвращает список всех подключённых клиентов; `get_client(UUID)` сохранён для обратной совместимости
и возвращает первый из них. Долгоживущие объекты, созданные конкретным аккаунтом (например, каналы),
должны хранить ID соответствующей сессии и всегда обслуживаться тем же клиентом.

Не вызывайте `client.run_until_disconnected()`: lifecycle соединения управляется основным ботом.
Не вызывайте `client.disconnect()` самостоятельно. При повторном `BIND_TO_TELETHON_READY` не
регистрируйте один и тот же event handler дважды. Любые массовые рассылки, вступления в группы,
удаления сообщений и другие действия выполняются от имени реального Telegram-аккаунта; плагин
обязан соблюдать лимиты Telegram, обрабатывать `FloodWaitError` и явно описывать такие действия
пользователю до установки.

## 7. Полезные объекты FunPayAPI

### 7.1 Message

Для `event.message` безопасно использовать:

- `id`, `text`, `chat_id`, `chat_name`;
- `author`, `author_id`, `interlocutor_id`;
- `type` (`FunPayAPI.types.MessageTypes`);
- `image_link`, `image_name`;
- `by_bot`, `by_vertex`;
- `initiator_username`, `initiator_id`, `i_am_seller`, `i_am_buyer`.

Проверка входящего сообщения:

```python
def is_incoming(account, message):
    return (
        message.author_id not in {0, account.id}
        and not message.by_bot
        and not message.by_vertex
    )
```

### 7.2 OrderShortcut и Order

В событиях обычно приходит `OrderShortcut`. Для полной карточки:

```python
order = cardinal.account.get_order(event.order.id)
```

Часто используемые поля: `id`, `description`, `price`, `currency`, `buyer_username`, `buyer_id`,
`chat_id`, `status`, `date`. У полного заказа дополнительно доступны `seller_id`, `buyer_id`,
`title`, `review` и другие подробности.

### 7.3 Review

`order.review` равен `None` либо содержит:

- `stars`: `1..5` или `None`;
- `text`: комментарий;
- `reply`: существующий ответ продавца;
- `hidden`, `anonymous`;
- `order_id`, `author`, `author_id`;
- `by_bot`, `reply_by_bot`.

Ответ продавца:

```python
cardinal.account.send_review(order.id, "Спасибо за отзыв!")
```

Текст ограничивайте 999 символами и 10 строками, как делает основной бот.

## 8. Рецепт: автоответ на отзыв

Этот пример отвечает только на новый или изменённый отзыв покупателя, только для заказа текущего
продавца и не отвечает повторно, если ответ уже существует.

```python
import re

from FunPayAPI import types

NAME = "Review Auto Reply"
VERSION = "1.0.0"
DESCRIPTION = "Безопасный автоответ на отзывы"
CREDITS = "Your name"
SETTINGS_PAGE = False
TELETHON = False
UUID = "СОЗДАЙТЕ-НОВЫЙ-КАНОНИЧЕСКИЙ-UUID4"
BIND_TO_DELETE = None


def extract_order_id(message):
    match = re.search(r"#([A-Za-z0-9_-]{4,40})", str(message or ""))
    return match.group(1) if match else None


def on_review(cardinal, event):
    message = event.message
    if message.type not in {
        types.MessageTypes.NEW_FEEDBACK,
        types.MessageTypes.FEEDBACK_CHANGED,
    }:
        return

    order_id = extract_order_id(message)
    if not order_id:
        return
    order = cardinal.account.get_order(order_id)
    review = getattr(order, "review", None)
    if not review or order.seller_id != cardinal.account.id:
        return
    if review.reply:
        return

    stars = int(review.stars or 0)
    templates = {
        1: "Спасибо за обратную связь. Напишите нам в чат — разберёмся.",
        2: "Спасибо за отзыв. Помогите нам уточнить, что пошло не так.",
        3: "Спасибо! Учтём ваши замечания.",
        4: "Спасибо за хорошую оценку и заказ!",
        5: "Спасибо за отличную оценку! Будем рады видеть вас снова.",
    }
    text = templates.get(stars)
    if text:
        cardinal.account.send_review(order.id, text[:999])


BIND_TO_NEW_MESSAGE = [on_review]
```

Основной бот уже имеет встроенный автоответ на отзывы с пятью отдельными шаблонами и переменными.
Не устанавливайте одновременно второй плагин с таким же поведением, иначе возможна гонка двух
ответов.

## 9. Рецепт: команда в FunPay-чате

```python
def on_message(cardinal, event):
    message = event.message
    if not is_incoming(cardinal.account, message):
        return
    if (message.text or "").strip().casefold() != "#help":
        return
    cardinal.account.send_message(
        message.chat_id,
        "Доступные команды: #help, #status",
        message.chat_name,
    )


BIND_TO_NEW_MESSAGE = [on_message]
```

Не используйте `time.sleep()` в обработчике: он задержит обработку событий этого плагина. Для
долгих операций лучше сделать собственный управляемый worker с остановкой в `BIND_TO_PRE_STOP`.

## 10. Рецепт: постоянная страница настроек

Если `SETTINGS_PAGE=True`, карточка установленного плагина в «Моих плагинах» всегда содержит
кнопку «⚙️ Настройки». Бот отправляет стандартный callback:

```text
47:<UUID>:<offset>
```

При первом открытии `offset` равен `0`. Значение `47` доступно как `CBT.PLUGIN_SETTINGS`.
Регистрируйте обработчик один раз из `BIND_TO_PRE_INIT`:

```python
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup
from tg_bot import CBT

SETTINGS_PAGE = True


def register_telegram(cardinal):
    bot = cardinal.telegram.bot

    def show(call):
        bot.answer_callback_query(call.id)
        offset = int(call.data.rsplit(":", 1)[1])
        markup = InlineKeyboardMarkup(row_width=1)
        markup.add(
            InlineKeyboardButton(
                "Обновить",
                callback_data=f"{CBT.PLUGIN_SETTINGS}:{UUID}:{offset}",
            )
        )
        bot.send_message(
            call.message.chat.id,
            "⚙️ Настройки плагина",
            reply_markup=markup,
        )

    bot.register_callback_query_handler(
        show,
        func=lambda call: call.data.startswith(
            f"{CBT.PLUGIN_SETTINGS}:{UUID}:"
        ),
    )


BIND_TO_PRE_INIT = [register_telegram]
```

Можно использовать собственные callback_data для кнопок внутри страницы, но первая кнопка входа
всегда имеет формат Cardinal `47:<UUID>:0`. При `SETTINGS_PAGE=False` кнопка не показывается.
У выключенного плагина кнопка остаётся в карточке, но бот попросит сначала включить плагин, потому
что обработчики выключенного модуля не выполняются.

## 11. Полный безопасный каркас

```python
from __future__ import annotations

import html
import logging

from FunPayAPI import types

logger = logging.getLogger("fpc_plugin.my_plugin")

NAME = "My Plugin"
VERSION = "1.0.0"
DESCRIPTION = "Краткое описание"
CREDITS = "Author"
SETTINGS_PAGE = False
TELETHON = False
UUID = "СОЗДАЙТЕ-НОВЫЙ-КАНОНИЧЕСКИЙ-UUID4"


def pre_init(cardinal):
    # Регистрируйте Telegram handlers здесь, не при каждом событии.
    return None


def new_message(cardinal, event):
    message = event.message
    if message.author_id in {0, cardinal.account.id}:
        return
    if message.by_bot or message.by_vertex:
        return
    text = (message.text or "").strip()
    if text.casefold() != "#example":
        return
    cardinal.account.send_message(
        message.chat_id,
        "Получено: " + text,
        message.chat_name,
    )


def new_order(cardinal, event):
    order = event.order
    cardinal.telegram.send_notification(
        "🛒 Новый заказ <code>#" + html.escape(str(order.id)) + "</code>"
    )


def on_delete(cardinal, callback):
    logger.info("Plugin %s deleted", UUID)


BIND_TO_PRE_INIT = [pre_init]
BIND_TO_POST_INIT = []
BIND_TO_PRE_START = []
BIND_TO_POST_START = []
BIND_TO_PRE_STOP = []
BIND_TO_POST_STOP = []
BIND_TO_INIT_MESSAGE = []
BIND_TO_MESSAGES_LIST_CHANGED = []
BIND_TO_LAST_CHAT_MESSAGE_CHANGED = []
BIND_TO_NEW_MESSAGE = [new_message]
BIND_TO_INIT_ORDER = []
BIND_TO_NEW_ORDER = [new_order]
BIND_TO_ORDERS_LIST_CHANGED = []
BIND_TO_ORDER_STATUS_CHANGED = []
BIND_TO_PRE_DELIVERY = []
BIND_TO_POST_DELIVERY = []
BIND_TO_PRE_LOTS_RAISE = []
BIND_TO_POST_LOTS_RAISE = []
BIND_TO_TELETHON_READY = []
BIND_TO_TELETHON_DISCONNECTED = []
BIND_TO_DELETE = on_delete
```

## 12. Ошибки, которых следует избегать

- Неверный UUID: не UUID4, верхний регистр или фигурные скобки.
- `BIND_TO_DELETE = []`: это поле должно быть функцией или `None`.
- `BIND_TO_NEW_MESSAGE = on_message`: должен быть список `[on_message]`.
- `async def` в списке хуков: загрузчик вызовет её как обычную функцию и coroutine не выполнится.
- Telegram-вызов из потока, созданного самим плагином после остановки runtime.
- Прямое использование глобального Telegram chat ID другого пользователя.
- Ответ на системное или собственное сообщение без проверок.
- Повторная регистрация Telegram handlers на каждом `NEW_MESSAGE`.
- Блокирующий бесконечный цикл в PRE_START.
- Импорт `telebot.TeleBot`: локальный shim предоставляет только `telebot.types`.
- `SETTINGS_PAGE=True` без обработчика `47:<UUID>:<offset>`: кнопка появится, но открыть страницу не сможет.
- Самодельный сбор номера, кода входа или 2FA вместо `TELETHON=True` и встроенного мастера.
- Вызов async-метода Telethon без `cardinal.telethon.run(...)` из синхронного хука.
- Самостоятельный `client.disconnect()` или `client.run_until_disconnected()`.
- Повторная выдача товара из delivery POST-хука без проверки `event.delivered` и `event.error`.
- Хранение состояния только в глобальной переменной без учёта перезапуска процесса.
- Вставка пользовательского текста в Telegram HTML без `html.escape`.

## 13. Финальный чек-лист

Перед выдачей файла нейросеть должна проверить:

- [ ] один `.py` файл, UTF-8, меньше 512 КБ;
- [ ] первая строка не содержит `noplug`;
- [ ] уникальные NAME и канонический UUID4;
- [ ] все семь обязательных полей объявлены;
- [ ] каждый `BIND_TO_*` — list/tuple функций;
- [ ] `BIND_TO_DELETE` — функция или `None`;
- [ ] нет `async def` в хуках;
- [ ] нет сетевой работы на уровне импорта;
- [ ] используются только документированные adapter/Telegram методы;
- [ ] входящие сообщения отделены от собственных и системных;
- [ ] пользовательские данные экранируются для Telegram HTML;
- [ ] callback_data уникальны и короче 64 байт;
- [ ] при `SETTINGS_PAGE=True` зарегистрирован обработчик `47:<UUID>:<offset>`;
- [ ] при работе с user-account объявлен `TELETHON=True`, а вход делается встроенным мастером;
- [ ] Telethon async-операции из хуков передаются через `cardinal.telethon.run(...)`;
- [ ] автоответ на отзыв не дублирует уже существующий `review.reply`;
- [ ] исключения внешнего API обрабатываются там, где возможна безопасная деградация;
- [ ] внешние зависимости перечислены отдельно и добавлены в Docker-образ;
- [ ] плагин можно выключить и удалить без оставшегося фонового процесса.

## 14. Готовый запрос для другой нейросети

Скопируйте этот файл вместе с запросом:

> Создай один production-ready `.py` плагин для контракта `aiogram-compat-1`, строго соблюдая
> `PLUGIN_DEVELOPMENT.md`. Не выдумывай методы. Сначала перечисли выбранные хуки и объясни, почему
> они реально вызываются. Затем выдай полный файл. Создай новый UUID4. Не используй внешние
> зависимости. Добавь проверки от собственных сообщений, повторной отправки и отсутствующих
> атрибутов. В конце самостоятельно пройди финальный чек-лист из документа.

Даже при соблюдении контракта FunPay остаётся внешним неофициальным API: изменения HTML сайта или
ограничения конкретного аккаунта невозможно полностью исключить статической проверкой.

### Private Channel Delivery (тестовая версия)

Плагин устанавливается из каталога, **на паузе по умолчанию**. Подключите отдельный принадлежащий вам Telegram-аккаунт через штатный экран Telethon этого плагина (не пересылайте пароль покупателям или в сторонние чаты). Сессия и пароль двухэтапной проверки сохраняются в существующем шифрованном хранилище; хост может расшифровать их для выполнения операции. Плагин передаёт Telegram вычисленное доказательство SRP, а не пароль в сообщении.

Выберите сессию и один или несколько своих обычных лотов без встроенной автовыдачи. Убедитесь, что для категории правила разрешают этот товар, такой способ исполнения, ссылку и идентификацию получателя. Если FunPay не возвращает точного ID предложения, плагин распознаёт только уникальную метку из настройки привязки **в начале названия лота**. Сходство названий не используется.

После оплаты создаётся приватный канал без публикаций. Ссылка открывает заявку на вступление; покупатель привязывает Telegram-имя командой `#канал НОМЕР @username` из своего чата заказа. Плагин одобряет только совпавшего числового Telegram-пользователя с этой ссылкой. Передача владельца проверяется отдельным запросом; только потом покупателя просят проверить права и подтвердить заказ. Если происходит неопределённый сбой, плагин не создаёт второй канал. Заказы с несколькими единицами, просроченные заявки и неоднозначные состояния оставляются для ручной проверки. Переключение сессии ставит автоматизацию на паузу.

Первое живое испытание следует делать на выделенных тестовых Telegram-аккаунтах, без заказов клиентов: проверяйте запрет посторонней заявки, успешную передачу и отсутствие сообщения о выполнении при неверном пароле или ограничении Telegram. Никаких обходов ожидания для новой сессии/2FA не предусмотрено. Тесты репозитория не проверяют фактические ответы Telegram или правила категории FunPay.
