"""Typing into a field that reformats as it is typed into (bridge/chrome.py paced_keys; web.js keyed). A phone mask
that puts its caret back a frame after each key took the next key at the stale caret: "2145550142" became
"(215) 550-1424". Keys now wait for the page to handle each one while the field reformats, a mask's own separators are
not typed twice, and a replace empties the field first. Plain fields keep their speed: only the first keys wait."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.bridge import chrome
from app.bridge.chrome import alnum, inserted, mask_shows
from test_web_typing import TypingTab, run

WEB_JS = Path(chrome.__file__).with_name("web.js")


class MaskTab(TypingTab):
    """A page whose field runs `fmt` over its digits on every key. Like the mask libraries on Android, the new value
    is set at once with the caret at its end, and the caret is put after the last digit typed only in the next frame
    (a `keyed` wait); a key sent before that frame lands at the end."""

    def __init__(self, fmt, value="", empties=True, late=False):
        super().__init__(field=[{"ok": True, "secret": False, "focused": True, "len": len(value), "value": value,
                                 "caret": True, "sel": [0, len(value)]}])
        self.fmt, self.v, self.s, self.e, self.pending, self.empties, self.late = fmt, value, 0, len(value), None, empties, late
        self.keyed_calls = 0

    def draw(self):
        if self.pending is not None:
            self.s = self.e = self.pending
            self.pending = None

    def press(self, c):
        raw = self.v[:self.s] + c + self.v[self.e:] if c != "\b" else (
            self.v[:self.s] + self.v[self.e:] if self.s != self.e else self.v[:max(self.s - 1, 0)] + self.v[self.s:])
        if c == "\b" and not self.empties:
            raw = self.v
        before = len(re.sub(r"\D", "", raw[:self.s + (1 if c != "\b" else 0)]))
        out = self.fmt(re.sub(r"\D", "", raw))
        # The caret the last key's frame was to put back lands now, after this key: a key sent too soon.
        stale, self.pending = self.pending, None
        self.v, self.s = out, len(out)
        self.e = self.s
        pos, n = 0, 0
        while pos < len(out) and n < before:
            n += out[pos].isdigit()
            pos += 1
        if stale is not None:
            self.s = self.e = min(stale, len(out))
        if out != raw or pos != len(out):  # the field reformatted: its caret is put back a frame later
            self.pending = pos

    async def send(self, method, params=None, timeout=None, stop=None, session=None):
        if method == "Input.dispatchKeyEvent" and params["type"] in ("keyDown", "rawKeyDown"):
            self.press("\b" if params["key"] == "Backspace" else params.get("text", ""))
        return await super().send(method, params, timeout, stop, session)

    async def evaluate(self, expression, timeout=None, await_promise=False, context=None, stop=None, devtools=False, session=None):
        call = expression.rsplit(".act(", 1)[1].rstrip(")")  # the call ends the expression, inside its brackets
        action = json.loads(call.split(",", 3)[2])
        if action == "keyed":
            assert await_promise
            self.keyed_calls += 1
            first = {"v": self.v, "s": self.s, "e": self.e}
            moved = self.pending is not None and self.pending != self.s
            self.draw()
            return {"ok": True, "first": first, "now": {"v": self.v, "s": self.s, "e": self.e}, "moved": moved}
        if action == "readback":
            self.draw()
            return {"ok": True, "len": len(self.v), "now": self.v, "heard": True, "focused": True}
        if action == "field":
            self.s, self.e = 0, len(self.v)
            return {"ok": True, "secret": False, "focused": True, "len": len(self.v), "value": self.v, "caret": True,
                    "sel": [0, len(self.v)]}
        return await super().evaluate(expression, timeout, await_promise, context, stop, devtools, session)


def phone(d):
    d = d[:10]
    if not d:
        return ""
    if len(d) < 4:
        return "(" + d
    if len(d) < 7:
        return f"({d[:3]}) {d[3:]}"
    return f"({d[:3]}) {d[3:6]}-{d[6:]}"


def date(d):
    d = d[:8]
    return d[:2] + ("/" + d[2:4] if len(d) > 2 else "") + ("/" + d[4:] if len(d) > 4 else "")


def money(d):
    return "$" + f"{int(d):,}" if d else ""


def plain_digits(d):
    return d


@pytest.mark.parametrize("text", ["2145550142", "(214) 555-0142", "214-555-0142"])
def test_a_phone_mask_gets_every_digit_in_its_place(text):
    tab = MaskTab(phone)
    r = run(tab, "set_text", text=text)
    assert r["ok"] and tab.v == "(214) 555-0142"
    assert r["now"] == "(214) 555-0142"


def test_keys_sent_without_waiting_scramble_the_same_mask():
    # The defect itself: the mask's caret is put back a frame late, so a key sent at once lands at the end.
    tab = MaskTab(phone)
    for c in "2145550142":
        tab.press(c)  # no frame in between
    assert tab.v != "(214) 555-0142"


@pytest.mark.parametrize("fmt,text,want", [(date, "12/20/2026", "12/20/2026"), (date, "12202026", "12/20/2026"),
                                           (money, "1234567", "$1,234,567")])
def test_date_and_money_masks(fmt, text, want):
    tab = MaskTab(fmt)
    r = run(tab, "set_text", text=text)
    assert r["ok"] and tab.v == want


def test_a_replace_empties_the_field_first():
    tab = MaskTab(phone, value="(972) 555-0199")
    run(tab, "set_text", text="2145550142")
    downs = [p["key"] for m, p in tab.sent if m == "Input.dispatchKeyEvent" and p["type"] != "keyUp"]
    assert downs[0] == "Backspace" and tab.v == "(214) 555-0142"


def test_a_field_that_will_not_empty_says_what_it_shows():
    tab = MaskTab(phone, value="(972) 555-0199", empties=False)
    r = run(tab, "set_text", text="2145550142")
    assert not r["ok"] and "(972) 555-0199" in r["error"] and "could not be emptied" in r["error"]


def test_clearing_a_masked_field():
    tab = MaskTab(date, value="12/20/2026")
    r = run(tab, "set_text", text="")
    assert r["ok"] and tab.v == ""


def test_a_plain_field_waits_only_on_its_first_keys():
    tab = MaskTab(plain_digits)
    r = run(tab, "set_text", text="5550100123456789")
    assert r["ok"] and tab.v == "5550100123456789"
    assert tab.keyed_calls == chrome.PACE_PROBE + 1  # the probe, and one look after the rest


def test_a_field_that_reformats_after_the_probe_is_typed_again_paced():
    # Thousands separators appear at the fourth digit, after the probe: the fast keys lose their place; typed again.
    tab = MaskTab(lambda d: f"{int(d):,}" if d else "")
    r = run(tab, "set_text", text="1234567")
    assert r["ok"] and tab.v == "1,234,567"


def test_helpers():
    assert alnum("(214) 555-01_2") == "214555012"
    assert inserted({"v": "abc", "s": 1, "e": 2}, "X") == {"v": "aXc", "s": 2, "e": 2}
    assert mask_shows({"v": "(214) ___-____", "s": 4, "e": 4}, ")", "4")
    assert mask_shows({"v": "12/", "s": 3, "e": 3}, "/", "2")
    assert not mask_shows({"v": "12/", "s": 3, "e": 3}, "/", "/")
    assert not mask_shows({"v": "$1,234", "s": 6, "e": 6}, ".", "4")
    assert not mask_shows({"v": "(214", "s": 4, "e": 4}, "5", "4")


# --- which fields are secret (web.js isSecret) ---------------------------------------------------------------

def secret_js():
    src = WEB_JS.read_text(encoding="utf-8")
    hint = re.search(r"  var SECRET_HINT = .*?;", src).group(0)
    fn = re.search(r"  function isSecret\(el, type\) \{.*?\n  \}\n", src, re.S).group(0)
    words = re.search(r"  function nameWords\(s\) \{.*?\n  \}\n", src, re.S).group(0)
    return hint + "\nvar secrets = new WeakSet();\n" + fn + words


CASES = [  # (attributes, style text-security, type, secret?)
    ({"autocomplete": "new-password", "role": "combobox", "aria-autocomplete": "list", "enterkeyhint": "search"}, "none", "text", False),
    ({"autocomplete": "new-password"}, "none", "text", True),
    ({"autocomplete": "current-password"}, "none", "text", True),
    ({"id": "c11n_1pwdk3"}, "none", "text", False),
    ({"name": "newPwd2"}, "none", "text", True),
    ({"name": "userPassword"}, "none", "text", True),
    ({"name": "q", "id": "search-password-help"}, "none", "search", False),
    ({}, "disc", "text", True),
    ({}, "none", "password", True),
    ({"name": "address"}, "none", "text", False),
]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_secret_fields_and_search_boxes():
    script = secret_js() + """
function attr(el, n) { return el.attrs[n] || ''; }
var out = CASES.map(function (c) {
  var el = { attrs: c[0], id: c[0].id || '', ownerDocument: { defaultView: { getComputedStyle: function () {
    return { webkitTextSecurity: c[1], getPropertyValue: function () { return c[1]; } }; } } } };
  return isSecret(el, c[2]);
});
console.log(JSON.stringify(out));
""".replace("CASES", json.dumps([[a, s, t] for a, s, t, _ in CASES]))
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [want for *_, want in CASES]


# --- a frame the action loads (settle_after waits for it) ---------------------------------------------------

def test_a_frame_loading_after_an_action_is_tracked_until_it_stops():
    from test_chrome_tabs import FakeTab
    tab = FakeTab("t1")
    tab.frame = "MAIN"
    tab.event({"method": "Page.frameStartedLoading", "params": {"frameId": "CHECKOUT"}})
    assert "CHECKOUT" in tab.frame_loads and tab.pending is None  # the page itself is not navigating
    tab.event({"method": "Page.frameStoppedLoading", "params": {"frameId": "CHECKOUT"}})
    assert tab.frame_loads == {}
    tab.event({"method": "Page.frameStartedLoading", "params": {"frameId": "AD"}})
    tab.event({"method": "Page.frameDetached", "params": {"frameId": "AD"}})
    assert tab.frame_loads == {}


# --- sliders: a handle the page did not move is not "at the limit" ------------------------------------------

def test_slider_results():
    from app.bridge.chrome import slider_moved
    sl = {"min": 42, "max": 240, "step": 1, "others": [60]}
    assert slider_moved(240, 240, 60, sl) == {"from": 240, "to": 240, "refused": True, "others": [60]}
    assert slider_moved(240, 240, 300, sl)["at_limit"]
    assert slider_moved(240, 60, 50, sl) == {"from": 240, "to": 60, "held": 60}
    assert slider_moved(240, 120, 120, sl) == {"from": 240, "to": 120}
    stepper = {"min": 0, "max": 10}
    assert slider_moved(0, 0, None, stepper, toward=1) == {"from": 0, "to": 0, "refused": True}
    assert slider_moved(0, 0, None, stepper, toward=-1)["at_limit"]
    assert slider_moved(100, 0, -5, {"min": 0, "max": 100})["limited"]


def test_slider_wording():
    from app.bridge.screen import Element, performed
    el = Element(n=2, h="cdp:aa:2", node={"dom": True}, window="Chrome", role="Slider", label="Maximum")
    said = performed({"cmd": "set_value", "value": "60"}, el,
                     {"ok": True, "via": "web_set_range", "from": 240, "to": 240, "refused": True, "others": [60]})
    assert "the slider stayed at 240: the page did not take 60 (the other handle is at 60)" in said
    assert "limit" not in said


class RangeTab(TypingTab):
    """A range input whose page refuses any value past `block` (the other handle) and keeps its old one."""

    def __init__(self, now, block):
        super().__init__()
        self.now, self.block = now, block

    async def evaluate(self, expression, timeout=None, await_promise=False, context=None, stop=None, devtools=False, session=None):
        call = expression.rsplit(".act(", 1)[1].rstrip(")")  # the call ends the expression, inside its brackets
        _, _, action, args = call.split(",", 3)
        action, args = json.loads(action), json.loads(args)
        if action == "slider":
            return {"ok": True, "slider": {"kind": "range", "min": 42, "max": 240, "step": 1, "now": self.now,
                                           "others": [self.block]}}
        if action == "set_range":
            if args["value"] >= self.block:
                self.now = args["value"]
            return {"ok": True, "now": self.now}
        return await super().evaluate(expression, timeout, await_promise, context, stop, devtools, session)


def test_a_handle_the_page_refuses_goes_as_near_as_the_page_takes():
    tab = RangeTab(240, 60)
    r = run(tab, "set_value", value="50")
    assert r["ok"] and r["to"] == 60 and r["held"] == 60
