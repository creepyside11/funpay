"""Static FunPay offer-editor schema; no bot imports or catalogue inference.

Submit names are exact. Values are strings, or lists for repeated controls;
None means no successful value. Dependencies are metadata, never executed JS.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation
import re
from typing import Any, Mapping

from bs4 import BeautifulSoup, Tag


class FormError(ValueError):
    """The response is not an editor or an answer cannot be submitted."""


LOT_TEXT_PAIRS = {
    f"fields[{field}][ru]": f"fields[{field}][en]"
    for field in ("summary", "desc", "payment_msg")
}
_LOCALIZED_NAMES = set(LOT_TEXT_PAIRS) | set(LOT_TEXT_PAIRS.values())
STANDARD_NAMES = {
    "price", "amount", "active", "auto_delivery", "deactivate_after_sale",
    "secrets", "fields[images]",
    *_LOCALIZED_NAMES,
}
_TEXT_KINDS = {"text", "textarea", "number", "email", "url", "search", "tel"}
_PLACEHOLDER = re.compile(r"^(?:[-—–]+|выбер(?:ите|и)\b.*|select\b.*|choose\b.*|please\s+select\b.*)$", re.I)


def _hidden(node, form):
    for item in (node, *node.parents):
        if not isinstance(item, Tag):
            continue
        style = re.sub(r"\s+", "", item.get("style", "").lower())
        if (item.has_attr("hidden") or item.get("aria-hidden", "").lower() == "true"
                or {"hidden", "hide", "d-none"}.intersection(item.get("class", []))
                or re.search(r"(?:^|;)(?:display:none|visibility:hidden)(?:!important)?(?:;|$)", style)):
            return True
        if item is form:
            break
    return False


def _disabled(node, form):
    if node.has_attr("disabled"):
        return True
    for parent in node.parents:
        if parent is form:
            break
        if isinstance(parent, Tag) and parent.name == "fieldset" and parent.has_attr("disabled"):
            legend = parent.find("legend", recursive=False)
            if legend is None or not (node is legend or legend in node.parents):
                return True
    return False


def _group(node, form):
    return node.find_parent(class_="form-group") or node.find_parent("fieldset") or node.parent or form


def _label(node, form, name, group=None):
    if node.get("id"):
        label = form.find("label", attrs={"for": node["id"]})
        if label:
            return label.get_text(" ", strip=True)
    label = node.find_parent("label")
    if label and label in form.descendants:
        return label.get_text(" ", strip=True)
    group = group or _group(node, form)
    label = (group.find("label", class_="control-label") or group.find("legend") or group.find("label")) if group is not form else None
    return (label.get_text(" ", strip=True) if label else "") or node.get("aria-label") or node.get("placeholder") or name


def _metadata(node, form, kind, name, group=None):
    group = group or _group(node, form)
    constraints = {key: str(node[key]) for key in ("min", "max", "step", "minlength", "maxlength", "pattern") if node.has_attr(key)}
    result = dict(name=name, label=_label(node, form, name, group), kind=kind,
                  options=[], selected=None, required=node.has_attr("required") or node.get("aria-required") == "true",
                  constraints=constraints)
    if kind == "number" and node.has_attr("value") and node["value"]:
        result["step_base"] = str(node["value"])
    if node.has_attr("readonly"):
        result["readonly"] = True
    if node.has_attr("placeholder"):
        result["placeholder"] = str(node["placeholder"])
    help_nodes = list(group.select(".help-block, .form-text, .help-text, [data-help]")) if group is not form else []
    for ident in str(node.get("aria-describedby", "")).split():
        help_node = form.find(id=ident)
        if help_node:
            help_nodes.append(help_node)
    help_text = list(dict.fromkeys(n.get_text(" ", strip=True) for n in help_nodes if n.get_text(" ", strip=True)))
    if help_text:
        result["help"] = "\n".join(help_text)
    dependencies = {}
    for source in (group, node):
        for key, value in source.attrs.items():
            if key.startswith("data-"):
                dependencies[key] = value if isinstance(value, str) else str(value)
    if dependencies:
        result["dependencies"] = dependencies
    return result


def _append(defaults, name, value):
    if name not in defaults:
        defaults[name] = value
    else:
        old = defaults[name]
        defaults[name] = (old if isinstance(old, list) else [old]) + (value if isinstance(value, list) else [value])


def _option_value(option):
    return str(option["value"]) if option.has_attr("value") else option.get_text()


def _placeholder(option, select, first):
    # Empty values are legitimate unless explicitly marked or the HTML required
    # select placeholder rule applies to the first direct child option.
    if _option_value(option) != "":
        return False
    if option.has_attr("data-placeholder") or "placeholder" in option.get("class", []):
        return True
    if select.has_attr("required") and not select.has_attr("multiple") and first and option.parent is select:
        try:
            size = int(select.get("size", 1))
        except (TypeError, ValueError):
            size = 1
        if size <= 1:
            return True
    return select.has_attr("required") and first and bool(_PLACEHOLDER.fullmatch(option.get_text(" ", strip=True)))


def parse_lot_form(html: str, *, for_creation: bool = False) -> dict:
    """Parse only an actual form.form-offer-editor; otherwise raise FormError.

    Inactive language tabs still contain submittable text. Other hidden
    controls are ignored except hidden inputs, which remain in defaults.
    """
    if not isinstance(html, str) or not html.strip():
        raise FormError("Empty offer editor response")
    soup = BeautifulSoup(html, "html.parser")
    form = soup.select_one("form.form-offer-editor")
    if form is None:
        raise FormError("Offer editor form is missing (login, error or catalogue page)")
    if soup.select_one(".error-page, .page-error") or form.select_one(".alert-danger, .error-message"):
        raise FormError("Error page returned instead of an offer editor")
    if form.find("input", attrs={"type": re.compile("^password$", re.I)}):
        raise FormError("Login page returned instead of an offer editor")
    result = dict(params=[], defaults={}, has_amount=False, controls={}, unsupported=[])
    defaults = result["defaults"]
    nodes = [n for n in form.find_all(["input", "select", "textarea", "button"]) if n.find_parent("form") is form]
    consumed = set()

    def add(meta):
        if meta["name"] in STANDARD_NAMES:
            result["controls"][meta["name"]] = meta
            if meta["name"] == "amount":
                result["has_amount"] = True
        else:
            result["params"].append(meta)

    for node in nodes:
        if node.name != "input" or str(node.get("type", "text")).lower() != "hidden" or not node.get("name") or _disabled(node, form):
            continue
        _append(defaults, node["name"], str(node.get("value", "")))
        consumed.add(id(node))
        group = _group(node, form)
        boxes = list(group.select(".lot-field-radio-box, .btn-group, [role=radiogroup]")) if group is not form else []
        if any(c in node.parent.get("class", []) for c in ("lot-field-radio-box", "btn-group")):
            boxes.insert(0, node.parent)
        buttons = []
        for box in boxes:
            hidden = [n for n in box.find_all("input", attrs={"type": "hidden"}) if n.get("name")]
            if hidden and not any(n is node for n in hidden):
                continue
            if not hidden:
                group_hidden = [n for n in group.find_all("input", attrs={"type": "hidden"}) if n.get("name")]
                if len(group_hidden) != 1:
                    continue
            for button in box.find_all("button"):
                if id(button) not in {id(b) for b in buttons} and (button.has_attr("value") or button.has_attr("data-value")) and not _disabled(button, form) and not _hidden(button, form):
                    buttons.append(button)
        if buttons and not _hidden(group, form):
            meta = _metadata(node, form, "radio", node["name"], group)
            meta["options"] = [dict(value=str(b.get("value", b.get("data-value", ""))), label=b.get_text(" ", strip=True)) for b in buttons]
            meta["selected"] = str(node.get("value", ""))
            add(meta)
            consumed.update(id(b) for b in buttons)
        elif node["name"] in STANDARD_NAMES:
            hidden_kind = "image" if node["name"] == "fields[images]" else "hidden"
            if for_creation and node["name"] in LOT_TEXT_PAIRS.values():
                hidden_kind = "text"
            meta = _metadata(node, form, hidden_kind, node["name"])
            meta["selected"] = str(node.get("value", ""))
            add(meta)

    for node in nodes:
        name = node.get("name")
        kind = str(node.get("type", "text")).lower() if node.name == "input" else node.name
        localized = name in _LOCALIZED_NAMES and kind in {"text", "textarea"}
        if id(node) in consumed or _disabled(node, form) or (not localized and _hidden(node, form)):
            continue
        if node.name == "button" or kind in {"submit", "reset", "button", "image"}:
            continue
        if not name:
            result["unsupported"].append(dict(label=_label(node, form, "Unnamed control"), kind=kind))
            continue
        meta = _metadata(node, form, kind, name)
        if kind in {"radio", "checkbox"}:
            peers = [n for n in nodes if id(n) not in consumed and n.name == "input" and n.get("name") == name and str(n.get("type", "text")).lower() == kind and not _disabled(n, form) and not _hidden(n, form)]
            consumed.update(id(n) for n in peers)
            meta["multiple"] = kind == "checkbox" and (len(peers) > 1 or name.endswith("[]"))
            if len(peers) > 1:
                group = _group(node, form)
                label = group.find("label", class_="control-label") or group.find("legend")
                if label:
                    meta["label"] = label.get_text(" ", strip=True)
            meta["required"] = any(n.has_attr("required") or n.get("aria-required") == "true" for n in peers)
            selected = []
            for peer in peers:
                value = str(peer.get("value", "on"))
                meta["options"].append(dict(value=value, label=_label(peer, form, value)))
                if peer.has_attr("checked"):
                    selected.append(value)
                    _append(defaults, name, value)
            meta["selected"] = selected if meta["multiple"] else (selected[-1] if selected else None)
            if kind == "checkbox" and not meta["multiple"]:
                # An unchecked checkbox has no successful pair, but the wizard
                # needs an explicit, valid way to request the unchecked state.
                meta["options"].append({"value": "", "label": "Off"})
            if meta["multiple"] and selected:
                defaults[name] = selected
            add(meta)
        elif kind == "select":
            multiple = node.has_attr("multiple")
            meta["kind"] = "multiple-select" if multiple else "select"
            meta["multiple"] = multiple
            all_options = node.find_all("option")
            enabled = [o for o in all_options if not o.has_attr("disabled") and not o.find_parent("optgroup", disabled=True) and not _hidden(o, form)]
            allowed = [o for o in enabled if not _placeholder(o, node, bool(all_options and o is all_options[0]))]
            meta["options"] = [dict(value=_option_value(o), label=o.get_text(" ", strip=True)) for o in allowed]
            selected = [o for o in all_options if o.has_attr("selected")]
            if not multiple:
                selected = selected[-1:] or enabled[:1]
            selected = [_option_value(o) for o in selected if o in enabled]
            meta["selected"] = selected if multiple else (selected[0] if selected else None)
            if selected:
                _append(defaults, name, selected if multiple else selected[0])
            add(meta)
        elif kind in _TEXT_KINDS:
            value = node.get_text() if kind == "textarea" else str(node.get("value", ""))
            meta["selected"] = value
            _append(defaults, name, value)
            add(meta)
        else:
            if name == "fields[images]":
                # The editor may expose the image IDs as a hidden CSV field or
                # as a file upload. Both are standard controls, never params.
                meta["kind"] = "image"
                if node.name == "input" and kind != "file":
                    meta["selected"] = str(node.get("value", ""))
                    _append(defaults, name, meta["selected"])
                add(meta)
            else:
                if node.name == "input" and kind != "file":
                    meta["selected"] = str(node.get("value", ""))
                    _append(defaults, name, meta["selected"])
                result["unsupported"].append(dict(label=meta["label"], kind=kind))
    if for_creation:
        # LotFields.renew_fields always sends the EN counterparts, even when
        # the editor renders only the active language. Never enable disabled fields.
        declared = {node.get("name") for node in nodes}
        controls = result["controls"]
        for ru, en in LOT_TEXT_PAIRS.items():
            if ru in controls and controls[ru]["kind"] in {"text", "textarea"} and en not in declared:
                source = controls[ru]
                controls[en] = dict(name=en, label=source["label"], kind=source["kind"],
                                    constraints=source["constraints"].copy(), options=[],
                                    selected="", required=False)
    return result


def _string(value):
    if isinstance(value, (str, int, float, Decimal)) and not isinstance(value, bool):
        return str(value)
    raise FormError("Expected a text value")


def validate_field(param: Mapping[str, Any], value: Any) -> str | list[str] | None:
    """Normalize an answer, or raise FormError describing its invalid value."""
    label = param.get("label") or param.get("name") or "Field"
    kind = param.get("kind", "text")
    multiple = bool(param.get("multiple")) or kind == "multiple-select"
    required = bool(param.get("required"))

    def fail(reason):
        raise FormError(f"{label}: {reason}")

    if value is None or (multiple and isinstance(value, (list, tuple)) and not value):
        if required:
            fail("a value is required")
        return [] if multiple else None
    if multiple:
        if not isinstance(value, (list, tuple)):
            fail("expected a list of choices")
        values = [_string(v) for v in value]
    else:
        if isinstance(value, (list, tuple)):
            fail("expected one value")
        values = [_string(value)]
    if kind in {"select", "radio", "checkbox", "multiple-select"}:
        if kind == "checkbox" and not multiple and value == "" and required:
            fail("a value is required")
        allowed = {str(o["value"]) for o in param.get("options", [])}
        if any(v not in allowed for v in values):
            fail("choose an available option")
        if len(values) != len(set(values)):
            fail("duplicate choices are not allowed")
        return values if multiple else values[0]
    value = values[0]
    if not value:
        if required:
            fail("a value is required")
        return value
    constraints = param.get("constraints", {})
    for key, compare, reason in (("minlength", lambda n, b: n < b, "too short"), ("maxlength", lambda n, b: n > b, "too long")):
        if key in constraints:
            try:
                bound = int(constraints[key])
            except (ValueError, TypeError):
                continue
            if compare(len(value), bound):
                fail(reason)
    if kind == "number":
        try:
            number = Decimal(value)
            if not number.is_finite():
                fail("expected a finite number")
            for key in ("min", "max"):
                if key in constraints:
                    bound = Decimal(str(constraints[key]))
                    if bound.is_finite() and ((key == "min" and number < bound) or (key == "max" and number > bound)):
                        fail(f"must be {'at least' if key == 'min' else 'at most'} {bound}")
            step = str(constraints.get("step", "1"))
            if step != "any":
                step_number = Decimal(step)
                if step_number.is_finite() and step_number > 0:
                    base = Decimal(str(constraints.get("min", param.get("step_base", "0"))))
                    if (number - base) % step_number != 0:
                        fail(f"must follow step {step}")
        except InvalidOperation:
            fail("expected a valid number")
    if kind == "email" and not re.fullmatch(r"[^\s@]+@[^\s@]+", value):
        fail("expected an email address")
    if kind == "url" and not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:\S+$", value):
        fail("expected an absolute URL")
    return value


def choose_value(param: Mapping[str, Any], index: int | str) -> str:
    """Resolve a zero-based option index, suitable for short Telegram callbacks."""
    if isinstance(index, bool) or not re.fullmatch(r"\d+", str(index)):
        raise FormError("Invalid option index")
    index = int(index)
    options = param.get("options", [])
    if index >= len(options):
        raise FormError("Option index is out of range")
    return str(options[index]["value"])


def build_lot_payload(form: Mapping[str, Any], chosen: Mapping[str, Any]) -> dict:
    """Merge defaults and validated answers using exact names for LotFields.

    Category fields (including defaults) always validate; standard controls
    validate when supplied. Hidden/unknown names cannot be overridden here.
    Lists retain HTTP repeated-name encoding. No FunPayAPI import is needed.
    """
    payload = deepcopy(form.get("defaults", {}))
    params = {p["name"]: p for p in form.get("params", [])}
    controls = form.get("controls", {})
    for name in chosen:
        if name not in params and (name not in controls or controls[name].get("kind") == "hidden"):
            raise FormError(f"Unknown or hidden field: {name}")
    editable = {**params, **{name: controls[name] for name in chosen if name in controls}}
    for name, param in editable.items():
        raw_value = chosen[name] if name in chosen else param.get("selected")
        if param is None:
            raise FormError(f"Unknown or hidden field: {name}")
        if name == "fields[images]":
            # Upload callers may provide IDs as a CSV string or a sequence.
            if raw_value is None:
                payload.pop(name, None)
                continue
            if isinstance(raw_value, (list, tuple)):
                raw_value = ",".join(str(item) for item in raw_value)
            raw_value = _string(raw_value)
            if raw_value and not re.fullmatch(r"\d+(?:,\d+)*", raw_value):
                raise FormError("fields[images]: expected comma-separated numeric IDs")
            value = raw_value
        else:
            value = validate_field(param, raw_value)
        payload.pop(name, None)
        if value is not None and value != []:
            payload[name] = value
    return payload


def validated_publication(form: Mapping[str, Any], chosen: Mapping[str, Any]) -> dict:
    """Same validation for Telegram and a native Mini App publication."""
    payload = build_lot_payload(form, chosen)
    for ru, en in LOT_TEXT_PAIRS.items():
        if en in form["controls"] and payload.get(ru) and not payload.get(en):
            raise FormError("Не заполнена английская версия: " + form["controls"][en]["label"] + ".")
    try:
        price = Decimal(str(payload.get("price", "0")).replace(",", "."))
        if not price.is_finite() or price <= 0:
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        raise FormError("Цена должна быть положительным числом.") from None
    if payload.get("auto_delivery") and not str(payload.get("secrets") or "").strip():
        raise FormError("Для автовыдачи добавьте товары или выключите её.")
    payload["price"] = str(price)
    return payload
