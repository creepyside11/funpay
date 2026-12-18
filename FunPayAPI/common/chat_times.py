"""Last-message clocks from FunPay, keyed by the exact chat/message pair."""
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import re
from threading import Lock

MOSCOW = timezone(timedelta(hours=3))
CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
_CLOCK_PART = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")

DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS funpay_chat_clocks (
    account_id BIGINT NOT NULL REFERENCES marketplace_accounts(id) ON DELETE CASCADE,
    chat_id BIGINT NOT NULL CHECK (chat_id > 0),
    message_id BIGINT NOT NULL CHECK (message_id > 0),
    clock VARCHAR(5) NOT NULL,
    PRIMARY KEY (account_id, chat_id)
);
"""
SELECT_CLOCKS = """
SELECT chat_id, message_id, clock FROM funpay_chat_clocks
WHERE account_id=$1 AND chat_id=ANY($2::BIGINT[])
"""
SAVE_CLOCKS = """
INSERT INTO funpay_chat_clocks (account_id, chat_id, message_id, clock)
SELECT $1, chat_id, message_id, clock
FROM unnest($2::BIGINT[], $3::BIGINT[], $4::VARCHAR[]) AS seen(chat_id,message_id,clock)
ON CONFLICT (account_id, chat_id) DO UPDATE
SET message_id=EXCLUDED.message_id, clock=EXCLUDED.clock
WHERE funpay_chat_clocks.message_id <= EXCLUDED.message_id
"""


def message_clock(raw):
    value = str(raw or "").strip()
    if not value:
        return None
    if re.fullmatch(r"\d{10}|\d{13}", value):
        stamp = int(value) / (1000 if len(value) == 13 else 1)
        try:
            return datetime.fromtimestamp(stamp, MOSCOW).strftime("%H:%M")
        except (OverflowError, OSError, ValueError):
            return None
    if not (match := _CLOCK_PART.search(value)):
        return None  # Date-only values don't demonstrate midnight.
    try:
        date = datetime.fromisoformat(value)
        return (date.astimezone(MOSCOW) if date.tzinfo else date).strftime("%H:%M")
    except ValueError:
        return match[0].zfill(5)


def message_day(raw):
    """Moscow calendar date only when upstream actually provided a date."""
    value = str(raw or "").strip()
    try:
        if re.fullmatch(r"[0-9]{10}|[0-9]{13}", value):
            number = int(value) / (1000 if len(value) == 13 else 1)
            dated = datetime.fromtimestamp(number, MOSCOW)
        elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][0-9]{2}:[0-9]{2}.*)?", value):
            dated = datetime.fromisoformat(value)
            if dated.tzinfo:
                dated = dated.astimezone(MOSCOW)
        else:
            return None
        return dated.date().isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def bookmark_clock(bookmark):
    for attr in ("data-last-message-time", "data-last-message-timestamp"):
        if clock := message_clock(bookmark.get(attr)):
            return clock
    mark = bookmark.select_one(".contact-item-time, .contact-item-date, time[datetime]")
    if mark and not mark.find_parent(class_="contact-item-message"):
        return message_clock(mark.get("datetime") or mark.get("data-timestamp") or mark.get("title")
                             or mark.get_text(strip=True))
    return None


def numeric_id(raw):
    if type(raw) is int:
        return raw if 0 < raw < 2**63 else None
    if isinstance(raw, str) and len(raw) <= 19 and raw.isascii() and raw.isdecimal():
        return numeric_id(int(raw))
    return None


class RecentChatClocks:
    def __init__(self):
        self._data = OrderedDict()
        self._lock = Lock()

    def remember(self, chat_id, message_id, raw):
        chat_id, message_id, clock = numeric_id(chat_id), numeric_id(message_id), message_clock(raw)
        if chat_id and message_id and clock:
            with self._lock:
                old = self._data.get(chat_id)
                if old is None or old[0] <= message_id:
                    self._data[chat_id] = (message_id, clock)
                    self._data.move_to_end(chat_id)
                    if len(self._data) > 1024:
                        self._data.popitem(last=False)
            return clock
        return None

    def get(self, chat_id, message_id):
        chat_id, message_id = numeric_id(chat_id), numeric_id(message_id)
        with self._lock:
            found = self._data.get(chat_id)
        return found[1] if found and found[0] == message_id else None


async def save_clocks(db, account_id, entries):
    latest = {}
    for chat_id, msg_id, raw in entries:
        chat_id, msg_id, clock = numeric_id(chat_id), numeric_id(msg_id), message_clock(raw)
        if chat_id and msg_id and clock and (chat_id not in latest or latest[chat_id][0] <= msg_id):
            latest[chat_id] = (msg_id, clock)
    if numeric_id(account_id) and latest:
        await db.execute(SAVE_CLOCKS, account_id, list(latest),
                         [row[0] for row in latest.values()], [row[1] for row in latest.values()])
