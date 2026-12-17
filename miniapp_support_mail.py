"""Optional, explicitly approved requests to FunPay's published support inbox."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import smtplib
import ssl
import time
from dataclasses import dataclass
from email.message import EmailMessage

SUPPORT_INBOX = "a@funpay.com"
DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS funpay_confirmation_requests (
    account_id BIGINT NOT NULL REFERENCES marketplace_accounts(id) ON DELETE CASCADE,
    order_uid TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('sending','sent')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (account_id, order_uid)
);
"""
EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z0-9-]{2,}")
HOST = re.compile(r"[A-Za-z0-9.-]{1,253}")


@dataclass(frozen=True)
class Relay:
    host: str
    port: int
    username: str
    password: str
    sender: str


def relay():
    host = os.getenv("FUNPAY_SUPPORT_SMTP_HOST", "").strip()
    user = os.getenv("FUNPAY_SUPPORT_SMTP_USER", "").strip()
    password = os.getenv("FUNPAY_SUPPORT_SMTP_PASSWORD", "")
    sender = os.getenv("FUNPAY_SUPPORT_SMTP_FROM", user).strip()
    port = os.getenv("FUNPAY_SUPPORT_SMTP_PORT", "587").strip()
    if HOST.fullmatch(host) and user and password and EMAIL.fullmatch(sender) and port in {"465", "587"}:
        return Relay(host, int(port), user, password, sender)
    return None


def draft(seller, order, url, evidence):
    return {
        "subject": f"Покупатель не подтверждает заказ #{order}",
        "text": ("Здравствуйте! Прошу проверить выполнение заказа и помочь с подтверждением. "
                 "Заказ выполнен, но покупатель ещё не подтвердил его.\n\n"
                 f"Ник продавца на FunPay: {seller}\nЗаказ: #{order}\nСсылка: {url}\n\n"
                 f"Когда и как выполнен заказ:\n{evidence}\n\nСпасибо."),
    }


def preview_token(secret, owner, account, order, content, expires=None):
    expires = int(time.time()) + 900 if expires is None else expires
    payload = json.dumps([owner, account, order, content, expires], ensure_ascii=False, sort_keys=True)
    tag = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()
    return f"{expires}.{tag}"


def matches_preview(secret, owner, account, order, content, token):
    if not isinstance(token, str) or not re.fullmatch(r"[0-9]{1,12}\.[a-f0-9]{64}", token):
        return False
    expires = int(token.partition(".")[0])
    if not 0 <= expires - time.time() <= 900:
        return False
    return hmac.compare_digest(token, preview_token(secret, owner, account, order, content, expires))


class Rejected(Exception):
    """No email accepted by the relay; the reservation can safely be cleared."""


def deliver(settings, content):
    email = EmailMessage()
    email["From"] = settings.sender
    email["To"] = SUPPORT_INBOX
    email["Subject"] = content["subject"]
    email.set_content(content["text"])
    context = ssl.create_default_context()
    client = None
    sending = False
    try:
        if settings.port == 465:
            client = smtplib.SMTP_SSL(settings.host, settings.port, timeout=9, context=context)
        else:
            client = smtplib.SMTP(settings.host, settings.port, timeout=9)
            client.ehlo()
            client.starttls(context=context)
            client.ehlo()
        client.login(settings.username, settings.password)
        sending = True
        client.send_message(email, from_addr=settings.sender, to_addrs=[SUPPORT_INBOX])
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
        raise Rejected from exc
    except Exception as exc:
        if not sending:
            raise Rejected from exc
        # A dropped connection after DATA might still have delivered the mail.
        raise
    finally:
        if client:
            try:
                client.close()
            except OSError:
                pass


async def existing(db, account_id, owner, order):
    return await db.fetchrow("""
        SELECT r.status FROM funpay_confirmation_requests r
          JOIN marketplace_accounts a ON a.id=r.account_id
         WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled AND r.order_uid=$3
    """, account_id, owner, order)


async def claim(db, account_id, owner, order):
    return await db.fetchrow("""
        INSERT INTO funpay_confirmation_requests(account_id,order_uid,status)
        SELECT a.id, $3, 'sending' FROM marketplace_accounts a
         WHERE a.id=$1 AND a.telegram_id=$2 AND a.marketplace='funpay' AND a.enabled
        ON CONFLICT DO NOTHING
        RETURNING account_id
    """, account_id, owner, order)


async def finish(db, account_id, owner, order, *, sent):
    query = """
        UPDATE funpay_confirmation_requests r SET status='sent' FROM marketplace_accounts a
    """ if sent else "DELETE FROM funpay_confirmation_requests r USING marketplace_accounts a"
    await db.execute(query + """
        WHERE a.id=r.account_id AND a.id=$1 AND a.telegram_id=$2 AND r.order_uid=$3 AND r.status='sending'
    """, account_id, owner, order)
