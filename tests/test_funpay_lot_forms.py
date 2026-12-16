"""Synthetic editor fixtures; no network, bot import, or account runtime."""
import json
import unittest

from funpay_lot_forms import (
    FormError, STANDARD_NAMES, build_lot_payload, choose_value,
    parse_lot_form, validate_field,
)


def editor(body):
    return '<form class="form-offer-editor" method="post">' + body + '</form>'


def fields(form):
    return {p["name"]: p for p in form["params"]}


class ParseEditorTests(unittest.TestCase):
    def test_rejects_missing_editor_login_errors_and_catalogue(self):
        for html in ('', '<form><input name="fields[x]"></form>',
                     '<div class="lot-fields"><select name="f-server"></select></div>',
                     '<form action="/account/login"><input type="password"></form>',
                     '<p class="lead">Access denied</p>',
                     editor('<input type="password">'),
                     editor('<div class="alert-danger">Access denied</div>')):
            with self.subTest(html=html), self.assertRaises(FormError):
                parse_lot_form(html)

    def test_only_actual_form_exact_names_and_serializable_schema(self):
        result = parse_lot_form('<select name="f-public"><option>Wrong</option></select>' + editor(
            '<label for="x">Region</label><input id="x" name="f-editor" value="EU">'
            '<input name="unwrapped" value="literal">'))
        params = fields(result)
        self.assertEqual(list(params), ["f-editor", "unwrapped"])
        self.assertEqual(params["f-editor"]["label"], "Region")
        self.assertEqual(result["defaults"], {"f-editor": "EU", "unwrapped": "literal"})
        self.assertEqual(set(result), {"params", "defaults", "has_amount", "controls", "unsupported"})
        for param in result["params"]:
            self.assertTrue({"name", "label", "kind", "options", "selected", "required", "constraints"} <= param.keys())
        json.dumps(result)

    def test_all_standard_fields_are_controls_not_params(self):
        body = ''.join(f'<input name="{name}" value="">' for name in sorted(STANDARD_NAMES))
        form = parse_lot_form(editor(body))
        self.assertEqual(form["params"], [])
        self.assertEqual(set(form["controls"]), STANDARD_NAMES)
        self.assertTrue(form["has_amount"])
        self.assertEqual(set(form["defaults"]), STANDARD_NAMES)
        self.assertFalse(parse_lot_form(editor('<input name="amount" disabled>'))["has_amount"])

    def test_text_controls_labels_constraints_help_and_dependencies(self):
        form = parse_lot_form(editor("""
          <div class="form-group" data-depends-on="fields[server]">
            <label class="control-label" for="login">Account login</label>
            <input id="login" name="fields[login]" required minlength="2" maxlength="10"
              data-parent-value="EU" aria-describedby="help" value="old">
            <span id="help" class="help-block">Use the selected server</span>
          </div>
          <textarea name="fields[note]">a &amp; b
line</textarea>
          <input name="fields[level]" type="number" min="0" max="9" step="0.5" value="1">
          <input name="fields[email]" type="email"><input name="fields[url]" type="url">
          <input name="fields[tel]" type="tel"><input name="fields[search]" type="search">
        """))
        params = fields(form)
        login = params["fields[login]"]
        self.assertEqual(login["label"], "Account login")
        self.assertTrue(login["required"])
        self.assertEqual(login["constraints"], {"minlength": "2", "maxlength": "10"})
        self.assertEqual(login["help"], "Use the selected server")
        self.assertEqual(login["dependencies"], {"data-depends-on": "fields[server]", "data-parent-value": "EU"})
        self.assertEqual(form["defaults"]["fields[note]"], "a & b\nline")
        self.assertEqual({p["kind"] for p in params.values()}, {"text", "textarea", "number", "email", "url", "tel", "search"})

    def test_disabled_hidden_ancestors_and_successful_defaults(self):
        form = parse_lot_form(editor("""
          <input type="hidden" name="csrf_token" value="token">
          <input type="hidden" name="off" disabled value="no">
          <div class="hidden"><input name="ignore"><input type="hidden" name="keep" value="yes"></div>
          <div style="display: none !important"><textarea name="css">no</textarea></div>
          <div aria-hidden="true"><input name="aria"></div>
          <fieldset disabled><input name="field"><legend><input name="legend" value="ok"></legend></fieldset>
          <input name="disabled" disabled><input name="empty"><input name="read" readonly value="fixed">
          <input name="checked" type="checkbox" checked value="0">
          <input name="unchecked" type="checkbox"><input name="r" type="radio" value="a">
          <input type="submit" name="save" value="Save"><button name="action" value="go">Save</button>
        """))
        self.assertEqual(form["defaults"], {"csrf_token": "token", "keep": "yes", "legend": "ok", "empty": "", "read": "fixed", "checked": "0"})
        self.assertEqual(set(fields(form)), {"legend", "empty", "read", "checked", "unchecked", "r"})
        self.assertTrue(fields(form)["read"]["readonly"])
        self.assertIsNone(fields(form)["unchecked"]["selected"])

    def test_select_options_disabled_placeholder_and_zero(self):
        form = parse_lot_form(editor("""
          <select name="fields[server]" required>
            <option value="" selected>Pick a server</option><option value="0">Zero</option>
            <option value="bad" disabled>Bad</option>
            <optgroup disabled><option value="blocked">Blocked</option></optgroup>
            <option value="eu">Europe</option>
          </select>
          <select name="optional"><option value="">No preference</option><option value="0">Zero</option></select>
          <select name="text"><option selected>Plain text</option></select>
        """))
        params = fields(form)
        server = params["fields[server]"]
        self.assertEqual(server["options"], [{"value": "0", "label": "Zero"}, {"value": "eu", "label": "Europe"}])
        self.assertEqual(server["selected"], "")
        self.assertEqual(form["defaults"]["fields[server]"], "")
        with self.assertRaises(FormError):
            validate_field(server, "")
        self.assertEqual(validate_field(server, 0), "0")
        self.assertEqual(validate_field(params["optional"], ""), "")
        self.assertEqual(params["text"]["selected"], "Plain text")

    def test_multiselect_radio_and_checkbox_groups(self):
        form = parse_lot_form(editor("""
          <select name="features[]" multiple required>
            <option value="0" selected>Zero</option><option value="" selected>Empty</option>
            <option value="bad" disabled selected>Bad</option><option value="x">Extra</option>
          </select>
          <fieldset><legend>Platform</legend>
            <label><input type="radio" name="platform" value="pc">PC</label>
            <label><input type="radio" name="platform" value="0" checked required>Other</label>
          </fieldset>
          <fieldset><legend>Bonuses</legend>
            <label><input type="checkbox" name="bonuses[]" value="a" checked>A</label>
            <label><input type="checkbox" name="bonuses[]" value="b" checked>B</label>
          </fieldset>
          <label><input type="checkbox" name="agree" checked>Agree</label>
        """))
        params = fields(form)
        self.assertEqual(params["features[]"]["kind"], "multiple-select")
        self.assertEqual(params["features[]"]["selected"], ["0", ""])
        self.assertEqual(form["defaults"]["features[]"], ["0", ""])
        self.assertEqual(params["platform"]["label"], "Platform")
        self.assertEqual(params["platform"]["selected"], "0")
        self.assertTrue(params["platform"]["required"])
        self.assertEqual(params["bonuses[]"]["selected"], ["a", "b"])
        self.assertEqual(form["defaults"]["agree"], "on")
        self.assertEqual(params["agree"]["options"], [{"value": "on", "label": "Agree"}, {"value": "", "label": "Off"}])
        self.assertEqual(validate_field(params["agree"], ""), "")

    def test_button_boxes_use_hidden_names_and_keep_empty_values(self):
        form = parse_lot_form(editor("""
          <input type="hidden" name="csrf_token" value="secret">
          <div class="form-group" data-id="must-not-be-submit-name">
            <label class="control-label">Delivery</label>
            <input type="hidden" name="delivery_exact" value="0" required>
            <div class="lot-field-radio-box">
              <button type="button" value="0" class="active">Zero</button>
              <button type="button" data-value="">Empty</button>
              <button type="button" value="x" disabled>Blocked</button>
            </div>
          </div>
          <div class="form-group hidden"><input type="hidden" name="hidden-choice" value="x">
            <div class="btn-group"><button value="x">X</button></div></div>
        """))
        self.assertEqual(list(fields(form)), ["delivery_exact"])
        choice = form["params"][0]
        self.assertEqual(choice["kind"], "radio")
        self.assertEqual(choice["options"], [{"value": "0", "label": "Zero"}, {"value": "", "label": "Empty"}])
        self.assertEqual(choice["selected"], "0")
        self.assertEqual(form["defaults"]["csrf_token"], "secret")
        self.assertEqual(form["defaults"]["hidden-choice"], "x")
        self.assertEqual(validate_field(choice, ""), "")

    def test_box_containing_own_hidden_input_and_multiple_boxes(self):
        form = parse_lot_form(editor("""
          <div class="form-group"><label>First</label>
            <div class="btn-group"><input type="hidden" name="one" value="1"><button value="1">One</button></div>
            <div class="btn-group"><input type="hidden" name="two" value="2"><button data-value="2">Two</button></div>
          </div>
        """))
        self.assertEqual(fields(form)["one"]["options"], [{"value": "1", "label": "One"}])
        self.assertEqual(fields(form)["two"]["options"], [{"value": "2", "label": "Two"}])

    def test_unsupported_visible_controls_and_standard_files(self):
        form = parse_lot_form(editor('<label for="date">Date</label><input id="date" name="date" type="date" value="2026-01-01">'
                                    '<input type="file" name="fields[images]"><input type="color" name="hidden-color" hidden>'))
        self.assertEqual(form["unsupported"], [{"label": "Date", "kind": "date"}])
        self.assertEqual(form["controls"]["fields[images]"]["kind"], "image")
        self.assertEqual(form["defaults"]["date"], "2026-01-01")
        self.assertNotIn("fields[images]", form["defaults"])


class ValidationTests(unittest.TestCase):
    def test_required_and_length_validation(self):
        param = dict(name="login", label="Login", kind="text", required=True,
                     constraints={"minlength": "2", "maxlength": "4"})
        for value in (None, "", "x", "12345", [], True):
            with self.subTest(value=value), self.assertRaises(FormError):
                validate_field(param, value)
        self.assertEqual(validate_field(param, "user"), "user")
        self.assertEqual(validate_field(dict(param, required=False), ""), "")

    def test_number_min_max_step_and_nonfinite(self):
        param = dict(name="level", kind="number", constraints={"min": "0.1", "max": "1.1", "step": "0.2"})
        for value in ("-0.1", "1.3", "0.2", "nan", "Infinity", "1,0", "text"):
            with self.subTest(value=value), self.assertRaises(FormError):
                validate_field(param, value)
        for value in ("0.1", "0.3", "1.1"):
            self.assertEqual(validate_field(param, value), value)
        self.assertEqual(validate_field(dict(kind="number", constraints={"step": "any"}), "0.123"), "0.123")
        with self.assertRaises(FormError):
            validate_field(dict(kind="number"), "1.5")
        self.assertEqual(validate_field(dict(kind="number", step_base="0.5"), "1.5"), "1.5")

    def test_choice_membership_multiple_and_callback_indices(self):
        param = dict(name="choice", kind="select", required=True,
                     options=[{"value": "0", "label": "Zero"}, {"value": "", "label": "Empty"}])
        self.assertEqual(choose_value(param, 0), "0")
        self.assertEqual(choose_value(param, "1"), "")
        for index in (-1, 2, "x", True, "1.0"):
            with self.subTest(index=index), self.assertRaises(FormError):
                choose_value(param, index)
        for value in ("unknown", None, ["0"]):
            with self.subTest(value=value), self.assertRaises(FormError):
                validate_field(param, value)
        self.assertEqual(validate_field(param, ""), "")
        multiple = dict(param, kind="multiple-select", multiple=True)
        self.assertEqual(validate_field(multiple, ["0", ""]), ["0", ""])
        for value in ([], (), ["x"], ["0", "0"], "0"):
            with self.subTest(value=value), self.assertRaises(FormError):
                validate_field(multiple, value)

    def test_email_and_url(self):
        self.assertEqual(validate_field({"kind": "email"}, "a@example.org"), "a@example.org")
        self.assertEqual(validate_field({"kind": "url"}, "https://example.org/x"), "https://example.org/x")
        for kind, value in (("email", "bad"), ("email", "a b@c"), ("url", "/relative")):
            with self.subTest(kind=kind), self.assertRaises(FormError):
                validate_field({"kind": kind}, value)

    def test_payload_validation_defaults_and_exact_names(self):
        form = parse_lot_form(editor("""
          <input type="hidden" name="csrf_token" value="secret">
          <input type="hidden" name="node_id" value="7">
          <input type="hidden" name="fields[images]" value="1,2">
          <select name="f-exact" required><option value="">Choose</option><option value="0">Zero</option></select>
          <input name="price" type="number" min="1" step="any">
          <input name="fields[summary][ru]" maxlength="5">
          <input type="checkbox" name="bonus" checked>
        """))
        payload = build_lot_payload(form, {"f-exact": "0", "price": "2.50", "fields[summary][ru]": "Title", "bonus": None})
        self.assertEqual(payload, {"csrf_token": "secret", "node_id": "7", "fields[images]": "1,2", "f-exact": "0", "price": "2.50", "fields[summary][ru]": "Title"})
        self.assertEqual(form["defaults"]["bonus"], "on")
        image_form = parse_lot_form(editor('<input type="hidden" name="fields[images]" value="1,2">'))
        self.assertEqual(build_lot_payload(image_form, {"fields[images]": [3, "4"]}), {"fields[images]": "3,4"})
        for chosen in ({}, {"f-exact": "no"}, {"f-exact": "0", "price": "0"},
                       {"f-exact": "0", "fields[images]": "bad"},
                       {"f-exact": "0", "csrf_token": "replace"}, {"f-exact": "0", "made_up": "x"}):
            with self.subTest(chosen=chosen), self.assertRaises(FormError):
                build_lot_payload(form, chosen)


if __name__ == "__main__":
    unittest.main()
