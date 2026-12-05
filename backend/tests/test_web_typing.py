"""Typing on a Chrome page by real keys (bridge/chrome.py type_text, enter): the field focused and its selection
placed by the page script, the text sent as key presses or one insertText over DevTools, the value read back.
Before this a type was a script write of the whole value with no key events: a phone field holding "+1" lost it
and read the digits typed after as another country's code, an autocomplete never opened, and a field could not be
cleared or added to."""
import asyncio
import json
import time

from app.bridge import chrome
from app.bridge.chrome import ChromePages, key_of, typeable
from app.bridge.screen import Element, options, performed, render
from app.bridge.tools import resolve
from test_chrome_tabs import FakeTab

FIELD = "cdp:aa:5"


class TypingTab(FakeTab):
    """A page with one text field. `field` is what the page script's fieldFor answers (a list: one answer per
    call, the last repeated), `readback` what it reads afterwards; `keys` collects what the keys typed."""

    def __init__(self, field=None, readback=None, on_key=None):
        super().__init__("t1")
        self.frame = "F"
        self.fields = field or [{"ok": True, "secret": False, "focused": True, "len": 0, "value": "", "caret": True}]
        self.readback = readback
        self.on_key = on_key
        self.sent, self.asked, self.typed = [], [], ""

    async def send(self, method, params=None, timeout=None, stop=None, session=None):
        if method.startswith("Network."):  # following what the typing asks the site for (follow_tap): not input
            return {}
        self.sent.append((method, params))
        if method == "Input.dispatchKeyEvent" and params["type"] == "keyDown":
            self.typed += params.get("text", "")
            if self.on_key:
                self.on_key(self, params)
        if method == "Input.insertText":
            self.typed += params["text"]
        return {}

    async def evaluate(self, expression, timeout=None, await_promise=False, context=None, stop=None, devtools=False, session=None):
        call = expression.rsplit(".act(", 1)[1].rstrip(")")  # the call ends the expression, inside its brackets
        _, _, action, args = call.split(",", 3)
        action, args = json.loads(action), json.loads(args)
        self.asked.append((action, args))
        if action == "field":
            return self.fields.pop(0) if len(self.fields) > 1 else self.fields[0]
        if action == "readback":
            return self.readback or {"ok": True, "len": len(self.typed), "now": self.typed}
        if action == "prepare":
            return {"ok": True, "x": 100, "y": 20, "scrolled": False, "vv": {"x": 0, "y": 0, "w": 400, "h": 800}}
        if action == "aim":
            return {"ok": True, **args}
        if action == "set_text":
            return {"ok": True, "via": "web_set_text", "now": args["text"]}
        if action == "delivered":
            return {"ok": True, "delivered": True, "click": False, "at": 0}
        if action == "submit":
            return {"ok": True, "via": "web_enter (enter key events + form submit)"}
        return {"ok": False, "error": "unexpected"}

    def methods(self):
        return [m for m, _ in self.sent]


def pages_with(tab):
    pages = ChromePages(adb=None)
    pages.port = 1
    pages.visible = tab
    pages.seen[tab.target_id] = time.monotonic()
    return pages


def run(tab, cmd, **args):
    return asyncio.run(pages_with(tab).handle(cmd, FIELD, {"h": FIELD, **args}))


def field():
    return Element(n=4, h=FIELD, node={"dom": True}, window="Chrome", role="Field", label="Phone")


# --- typing ---------------------------------------------------------------------------------------------

def test_a_type_is_key_presses_over_all_the_field_holds():
    tab = TypingTab(field=[{"ok": True, "focused": True, "len": 3, "value": "abc", "caret": True}])
    r = run(tab, "set_text", text="Oat 2%")
    assert r == {"ok": True, "via": "chrome_keys", "now": "Oat 2%"}
    assert tab.asked[0] == ("field", {"at": "all", "record": "field", "text": "Oat 2%"})
    downs = [p for m, p in tab.sent if p["type"] == "keyDown"]
    assert [d["key"] for d in downs] == list("Oat 2%")
    assert downs[0] == {"type": "keyDown", "text": "O", "unmodifiedText": "O", "key": "O", "code": "KeyO",
                        "windowsVirtualKeyCode": 79, "modifiers": 8}
    assert downs[-1]["code"] == "Digit5" and downs[-1]["modifiers"] == 8  # % is Shift+5
    assert len([p for m, p in tab.sent if p["type"] == "keyUp"]) == 6


def test_append_puts_the_caret_at_the_end_and_keeps_what_the_field_holds():
    tab = TypingTab(field=[{"ok": True, "focused": True, "len": 2, "value": "+1", "caret": True}],
                    readback={"ok": True, "len": 13, "now": "+1 4155550132"})
    r = run(tab, "insert_text", text="4155550132", at="end")
    assert tab.asked[0] == ("field", {"at": "end", "record": "field", "text": "4155550132"})
    assert r == {"ok": True, "via": "chrome_keys", "now": "+1 4155550132", "added": True}
    said = performed({"cmd": "insert_text", "text": "4155550132", "at": "end"}, field(), r)
    assert said == "added at the end of [4] Phone via chrome_keys"


def test_a_field_with_no_caret_to_place_is_moved_to_its_end_by_an_arrow_key():
    tab = TypingTab(field=[{"ok": True, "focused": True, "len": 2, "value": "12", "caret": False}],
                    readback={"ok": True, "len": 3, "now": "125"})
    run(tab, "insert_text", text="5", at="end")
    assert tab.sent[0][1]["key"] == "ArrowRight" and tab.sent[0][1]["type"] == "rawKeyDown"


def test_an_empty_type_clears_the_field_with_backspace():
    tab = TypingTab(field=[{"ok": True, "focused": True, "len": 5, "value": "hello", "caret": True}],
                    readback={"ok": True, "len": 0, "now": ""})
    r = run(tab, "set_text", text="")
    assert [p["key"] for m, p in tab.sent] == ["Backspace", "Backspace"]  # down and up
    assert r == {"ok": True, "via": "chrome_keys", "now": ""}
    assert performed({"cmd": "set_text", "text": ""}, field(), r) == "cleared [4] Phone via chrome_keys"
    back = performed({"cmd": "set_text", "text": ""}, field(), {"ok": True, "via": "chrome_keys", "now": "+1"})
    assert back == "tried to clear [4] Phone via chrome_keys — the field still holds '+1': it put text back"


def test_long_or_keyless_text_goes_in_as_one_insert():
    for text in ("x" * (chrome.KEYS_MAX + 1), "line one\nline two", "café"):
        tab = TypingTab()
        r = run(tab, "set_text", text=text)
        assert tab.methods() == ["Input.insertText"] and r["via"] == "chrome_insert_text"


def test_a_field_script_focus_cannot_reach_gets_a_tap_first():
    unfocused = {"ok": True, "focused": False, "len": 0, "value": ""}
    tab = TypingTab(field=[unfocused, {**unfocused, "focused": True, "caret": True}])
    r = run(tab, "set_text", text="hi")
    assert [a for a, _ in tab.asked[:3]] == ["field", "prepare", "field"]
    assert tab.methods()[:2] == ["Input.dispatchTouchEvent", "Input.dispatchTouchEvent"]
    assert r["via"] == "chrome_keys"


def test_a_field_that_never_takes_the_focus_is_written_by_script():
    tab = TypingTab(field=[{"ok": True, "focused": False, "len": 0, "value": ""}])
    r = run(tab, "set_text", text="hi")
    assert r["via"] == "web_set_text (the field did not take the focus)"
    assert "Input.dispatchKeyEvent" not in tab.methods()


def test_keys_that_changed_nothing_fall_back_to_the_script_write():
    tab = TypingTab(readback={"ok": True, "len": 0, "now": ""})
    pages = pages_with(tab)
    r = asyncio.run(pages.handle("set_text", FIELD, {"text": "hi"}))
    assert r["via"] == "web_set_text (the keys changed nothing)" and tab.asked[-1] == ("set_text", {"text": "hi"})
    tab = TypingTab(readback={"ok": True, "len": 0, "now": ""})
    r = run(tab, "insert_text", text="hi", at="start")
    assert tab.asked[-1] == ("set_text", {"text": "hi", "at": "start"}) and r["added"]


def test_a_date_input_is_written_whole_by_the_page_script():
    tab = TypingTab(field=[{"ok": True, "whole": True}])
    run(tab, "set_text", text="Dec 25, 2026")
    assert tab.asked[-1] == ("set_text", {"text": "Dec 25, 2026"}) and not tab.sent
    said = performed({"cmd": "set_text", "text": "Dec 25, 2026"}, field(),
                     {"ok": True, "via": "web_set_date", "now": "2026-12-25", "read_as": "Fri 25 Dec 2026"})
    assert said == "typed into [4] Phone via web_set_date — set to Fri 25 Dec 2026 (2026-12-25)"


def test_a_code_typed_into_the_first_of_its_boxes_is_read_as_the_whole_row():
    tab = TypingTab(readback={"ok": True, "len": 1, "now": "482913", "boxes": 6})
    r = run(tab, "set_text", text="482913")
    assert r == {"ok": True, "via": "chrome_keys, 6 boxes", "now": "482913"}
    assert performed({"cmd": "set_text", "text": "482913"}, field(), r) == "typed into [4] Phone via chrome_keys, 6 boxes"


def test_a_private_value_never_shows_in_what_is_said():
    secret = "Hunter-22"

    class Failing(TypingTab):
        async def send(self, method, params=None, **kw):
            raise chrome.ChromeError(f"{method}: Internal error")

    tab = Failing(field=[{"ok": True, "secret": True, "focused": True, "len": 0, "caret": True}])
    pages = pages_with(tab)
    r = asyncio.run(pages.handle("set_text", FIELD, {"text": secret}))
    assert r["via"] == "web_set_text (the keys could not be sent)"
    assert secret not in json.dumps([r["via"], r.get("error"), pages.problems])


def test_add_needs_a_place_and_a_text():
    assert run(TypingTab(), "insert_text", text="x", at="middle")["ok"] is False
    assert run(TypingTab(), "insert_text", text="", at="end") == {"ok": False, "error": "nothing to add"}


# --- Enter ----------------------------------------------------------------------------------------------

def test_enter_is_a_real_key_on_the_focused_field():
    tab = TypingTab()
    r = run(tab, "ime_action")
    assert tab.asked[0] == ("field", {"at": "keep", "record": True})
    down = next(p for m, p in tab.sent if m == "Input.dispatchKeyEvent")
    assert down == {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "modifiers": 0,
                    "text": "\r", "unmodifiedText": "\r"}
    assert r == {"ok": True, "via": "chrome_enter"}


def test_any_key_with_modifiers():
    tab = TypingTab()
    pages = pages_with(tab)
    asyncio.run(pages.key("Escape"))
    asyncio.run(pages.key("a", modifiers=("ctrl",)))
    downs = [p for m, p in tab.sent if p["type"] != "keyUp"]
    assert downs[0] == {"type": "rawKeyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27, "modifiers": 0}
    assert downs[1] == {"type": "rawKeyDown", "key": "a", "code": "KeyA", "windowsVirtualKeyCode": 65, "modifiers": 2}


def test_enter_that_asks_for_another_page_is_told_like_a_tap():
    def search(tab, params):
        if params["key"] == "Enter":
            tab.event({"method": "Page.frameRequestedNavigation", "params": {
                "frameId": "F", "url": "https://shop.test/search?q=oat", "disposition": "currentTab"}})

    r = run(TypingTab(on_key=search), "ime_action")
    assert r == {"ok": True, "via": "chrome_enter", "navigated": True, "opening": "shop.test/search"}
    said = performed({"cmd": "ime_action"}, field(), r)
    assert said == "pressed the keyboard action in [4] Phone via chrome_enter, which asked for shop.test/search"


def test_enter_the_page_never_saw_is_sent_by_script():
    tab = TypingTab()
    original = tab.evaluate

    async def evaluate(expression, *a, **kw):
        if '"delivered"' in expression:
            return {"ok": True, "delivered": False, "click": False, "at": 0}
        return await original(expression, *a, **kw)

    tab.evaluate = evaluate
    r = run(tab, "ime_action")
    assert r["via"] == "web_enter (enter key events + form submit) (the key did not reach the page)"


# --- the tool surface -----------------------------------------------------------------------------------

def menu_with_a_field():
    from phone import field as raw_field
    from phone import snapshot
    return options(render(snapshot(raw_field(6, "+1"))), [])


def test_type_with_an_empty_value_clears():
    menu = menu_with_a_field()
    step, why = resolve({"name": "interact", "arguments": {"element": 1, "interaction": "type", "value": ""}}, menu)
    description, action = menu[step["keys"][0]]
    assert why is None and action["text"] == "" and description.startswith("Clear [1]")
    for call in ({"name": "interact", "arguments": {"element": 1, "interaction": "append", "value": ""}},
                 {"name": "type_and_submit", "arguments": {"element": 1, "text": ""}}):
        step, why = resolve(call, menu_with_a_field())
        assert step is None and "non-empty" in why


def test_keys_for_characters():
    assert key_of("a") == ("KeyA", 65, False) and key_of("Z") == ("KeyZ", 90, True)
    assert key_of("7") == ("Digit7", 55, False) and key_of("+") == ("Equal", 187, True)
    assert key_of("@") == ("Digit2", 50, True) and key_of(" ") == ("Space", 32, False)
    assert key_of("é") is None and key_of("\n") is None
    assert typeable("+1 (415) 555-0132") and not typeable("naïve")


# --- read-back that is only formatted -------------------------------------------------------------------

def test_a_value_the_field_only_formatted_is_not_called_changed():
    def said(text, now, at=None):
        cmd = "insert_text" if at else "set_text"
        return performed({"cmd": cmd, "text": text, **({"at": at} if at else {})}, field(),
                         {"ok": True, "via": "chrome_keys", "now": now, **({"added": True} if at else {})})
    assert said("6195550142", "(619) 555-0142").endswith("— the field shows it as '(619) 555-0142'")
    assert said("912345678", "912 345 678").endswith("shows it as '912 345 678'")
    assert said("4155550132", "+1 415-555-0132").endswith("shows it as '+1 415-555-0132'")
    assert said("4155550132", "+1 415 555 0132", at="end").endswith("shows it as '+1 415 555 0132'")
    assert said("hunter22", "[redacted]") == "typed into [4] Phone via chrome_keys"
    assert "not what was typed" in said("8 servings", "8")
    assert "not what was typed" in said("4155550132", "+993 415555013")
    assert "not what was typed" in said("4155550132", "41555")


def test_only_characters_the_field_added_are_forgiven():
    from app.bridge.screen import typed_differs, typed_shown
    formatted = [("6195550142", "(619) 555-0142"), ("4155550132", "+1 415-555-0132"), ("12252026", "12/25/2026"),
                 ("+14155550132", "415-555-0132"), ("4155550132", "+1 (415) 555-0132")]
    lost = [("1.5", "15"), ("-5", "5"), ("a.b@x.com", "ab@x.com"), ("12/25", "1225"), ("415-555-0132", "4155550132"),
            ("4155550132", "4155550123"), ("12252026", "12/25/2025")]
    for typed, now in formatted:
        assert typed_differs(typed, now) is None and typed_shown(typed, now) == now, (typed, now)
    for typed, now in lost:
        assert typed_differs(typed, now) == now and typed_shown(typed, now) is None, (typed, now)
    # Added at an end: the field's own text is left alone, the added part is held to the same rule.
    assert typed_differs("0132", "+1 415-555-01 32", at="end") is None
    assert typed_differs("1.5", "Qty 15", at="end") == "Qty 15"
    # A native field: a plain mismatch is said as it was before.
    assert typed_differs("hello", "hell") == "hell" and typed_differs("hello", " hello ") is None


def test_a_field_that_heard_the_keys_and_reads_the_same_is_not_written_again():
    # A mask that turns the same digits into the same text it already showed.
    tab = TypingTab(field=[{"ok": True, "focused": True, "len": 11, "value": "XXX-XX-6789", "caret": True}],
                    readback={"ok": True, "len": 11, "now": "XXX-XX-6789", "heard": True, "focused": True})
    r = run(tab, "set_text", text="123456789")
    assert r["via"] == "chrome_keys" and tab.asked[-1][0] == "readback"


def test_keys_the_page_took_elsewhere_are_said_so():
    tab = TypingTab(readback={"ok": True, "len": 0, "now": "", "focused": False})
    r = run(tab, "set_text", text="+14155550132")
    assert r["via"] == "web_set_text (the page moved the focus elsewhere as it was typed into)"


def test_keys_the_field_heard_before_the_page_moved_the_focus_are_written_by_script():
    tab = TypingTab(readback={"ok": True, "len": 0, "now": "", "focused": False, "heard": True})
    r = run(tab, "set_text", text="+14155550132")
    assert r["via"] == "web_set_text (the page moved the focus elsewhere as it was typed into)"
