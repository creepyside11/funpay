"""Native, scoped owner actions for agents; no Telegram event synthesis."""
from __future__ import annotations

import asyncio
from decimal import Decimal
import hmac
import math
import re
import secrets
import time

from FunPayAPI.common.enums import OrderStatuses, SubCategoryTypes
from FunPayAPI.types import LotFields
from FunPayAPI.common.order_evidence import offer_values
from funpay_lot_forms import FormError, parse_lot_form, validated_publication
from miniapp_agent import Invalid, canonical, digest


ORDER_ID = re.compile(r"[A-Za-z0-9_-]{4,40}\Z")
SECTION = re.compile(r"[1-9][0-9]{0,8}\Z")
CONFIRMATION = re.compile(r"([0-9]{10})\.([0-9a-f]{24})\.([0-9a-f]{64})\Z")
_PROTECTED = re.compile(r"csrf|token|password|credential|golden_key|cookie|session|api[_-]?key|proxy", re.I)


def issue(secret, principal, action, values):
    head = f"{int(time.time()) + 120}.{secrets.token_hex(12)}"
    signature = hmac.digest(secret, canonical([principal.ident, principal.verifier, action, head, values]).encode(), "sha256")
    return head + "." + signature.hex()


def verify(secret, principal, action, values, token):
    m = CONFIRMATION.fullmatch(token) if isinstance(token, str) else None
    if not m or not 0 <= int(m[1])-int(time.time()) <= 120:
        raise Invalid("Подтверждение устарело. Откройте свежий предпросмотр.")
    head = f"{m[1]}.{m[2]}"
    expected = hmac.digest(secret, canonical([principal.ident, principal.verifier, action, head, values]).encode(), "sha256")
    if not hmac.compare_digest(expected.hex(), m[3]):
        raise Invalid("Данные изменились. Откройте новый предпросмотр.")


def public_fields(form):
    result = []
    for spec in (*form.get("params", ()), *form["controls"].values()):
        name, kind = spec["name"], spec["kind"]
        if kind == "hidden" or name == "fields[images]" or _PROTECTED.search(name):
            continue
        out = {key:spec[key] for key in ("name","kind","label","required","multiple","constraints","options")
               if key in spec}
        if name != "secrets" and "selected" in spec:
            out["selected"] = spec["selected"]
        result.append(out)
    return result


def get_form(account, section):
    if not isinstance(section,str) or not SECTION.fullmatch(section):
        raise Invalid("Укажите ID обычного раздела FunPay.")
    if account.get_subcategory(SubCategoryTypes.COMMON,int(section)) is None:
        raise Invalid("Категория не найдена в каталоге FunPay.")
    response = account.method("get", f"lots/offerEdit?node={section}", {}, {}, raise_not_200=True)
    form = parse_lot_form(response.content.decode("utf-8",errors="replace"),for_creation=True)
    if form.get("unsupported"):
        raise Invalid("Этот раздел FunPay требует отдельного редактора.")
    return form


def get_payload(form, section, fields):
    if not isinstance(fields,dict) or not fields or set(fields) - {p["name"] for p in public_fields(form)}:
        raise Invalid("Заполните только редактируемые поля формы.")
    if any(not isinstance(value,(str,int,bool,list,type(None))) for value in fields.values()):
        raise Invalid("Проверьте значения полей.")
    if "price" not in fields:
        raise Invalid("Укажите цену явно.")
    try:
        payload = validated_publication(form, fields)
    except FormError:
        raise Invalid("Поля не прошли проверку формы FunPay. Обновите редактор.") from None
    payload["offer_id"] = "0"
    payload["node_id"] = section
    if Decimal(payload["price"])>1_000_000_000:
        raise Invalid("Цена превышает предел редактирования в кабинете.")
    return payload


def lot_preview(payload):
    keys = ("fields[summary][ru]","fields[summary][en]","fields[desc][ru]","fields[desc][en]",
            "price","amount","active","auto_delivery","node_id")
    return {key:payload[key] for key in keys if key in payload}


def sold_order(account, ident, *, paid=False, include_review=False):
    if not isinstance(ident,str) or not ORDER_ID.fullmatch(ident):
        raise Invalid("Неверный номер заказа.")
    order = account.get_order(ident, include_review=include_review)
    if order.id != ident or str(order.seller_id) != str(account.id):
        raise Invalid("Заказ не найден в выбранном магазине.")
    if paid and order.status is not OrderStatuses.PAID:
        raise Invalid("Возврат возможен только для оплаченного заказа.")
    return order


def order_summary(order):
    amount = getattr(order,"sum",None)
    return {"id":order.id,"status":order.status.name.lower(),"buyer":order.buyer_username,
            "title":order.short_description, "quantity":order.amount,
            "price":float(amount) if isinstance(amount,(int,float)) and math.isfinite(amount) else None,
            "currency":order.currency.name}


async def prepare(secret, principal, action, runtime, body):
    """Return display data, or (confirmation, async writer) for a commit."""
    account = runtime.account
    op = body.get("operation")
    if action == "order":
        if set(body) != {"order"}:
            raise Invalid("Укажите номер заказа.")
        return {"order": order_summary(await asyncio.to_thread(sold_order,account,body["order"]))}
    if action == "refund":
        if op not in ("prepare","commit") or set(body) != (
            {"operation","order","confirmation"} if op == "commit" else {"operation","order"}
        ):
            raise Invalid("Сначала запросите предпросмотр возврата.")
        ident = body["order"]
        order = await asyncio.to_thread(sold_order,account,ident,paid=True)
        summary = order_summary(order)
        if summary["price"] is None:
            raise Invalid("Не удалось проверить сумму возврата.")
        if op == "prepare":
            return {"order":summary,"warning":"Возврат всей суммы необратим.",
                    "confirmation":issue(secret,principal,action,summary)}
        token = body["confirmation"]
        verify(secret,principal,action,summary,token)

        async def refund():
            await asyncio.to_thread(account.refund,ident,allow_replay=False)
            return {"ok":True,"order":ident}
        return token,refund
    if action != "lot-create" or op not in ("form","prepare","publish"):
        raise Invalid("Неизвестное действие.")
    required = {"operation","section"}
    if op != "form":
        required.add("fields")
    if op == "publish":
        required.add("confirmation")
    if set(body) != required:
        raise Invalid("Проверьте параметры публикации.")
    section = body["section"]
    form = await asyncio.to_thread(get_form,account,section)
    if op == "form":
        return {"section":section,"fields":public_fields(form)}
    fields = body["fields"]
    payload = get_payload(form,section,fields)
    # Hidden inputs such as CSRF refresh naturally; bind the reviewed public
    # schema and answers, plus resolved nonsecret values such as price/active.
    proof = [section,fields,lot_preview(payload),digest(canonical(public_fields(form)))]
    if op == "prepare":
        return {"preview":lot_preview(payload),"confirmation":issue(secret,principal,action,proof)}
    token = body["confirmation"]
    verify(secret,principal,action,proof,token)

    async def publish():
        result = await asyncio.to_thread(account.save_lot,LotFields(0,payload),allow_replay=False)
        if not isinstance(result,dict) or result.get("success") is False:
            raise RuntimeError("Publication outcome unverified")
        identifiers = offer_values(result,result.get("data"))
        return {"ok":True,"lot":next(iter(identifiers)) if len(identifiers)==1 else None}
    return token,publish
