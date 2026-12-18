"""Compact shop-bound chat references for Telegram buttons (max 64 UTF-8 bytes).

These are routing hints, not authorization tokens. The Telegram callback user
selects a runtime on the server; a hint is accepted only for that same shop.
"""
import re

MAX_ID = 2**63 - 1
DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"
DECIMAL = re.compile(r"[1-9][0-9]{0,18}")
REFERENCE = re.compile(r"[1-9a-z][0-9a-z]{0,12}(?:\.[1-9a-z][0-9a-z]{0,12}){2}")


def compact(value):
    s = str(value)
    if not DECIMAL.fullmatch(s) or (n := int(s)) > MAX_ID:
        return None
    digits = ""
    while n:
        n, i = divmod(n, 36)
        digits = DIGITS[i] + digits
    return digits


def scope(runtime):
    key, peer = compact(runtime.account_key), compact(runtime.account.id)
    return f"{key}.{peer}" if key and peer else None


def target(runtime, chat_id):
    bound, chat = scope(runtime), compact(chat_id)
    return f"{bound}.{chat}" if bound and chat else ""


def resolve(runtime, reference):
    if not isinstance(reference, str) or not REFERENCE.fullmatch(reference):
        return None
    bound, _, tail = reference.rpartition(".")
    chat_id = int(tail, 36)
    return chat_id if bound == scope(runtime) and 0 < chat_id <= MAX_ID else None
