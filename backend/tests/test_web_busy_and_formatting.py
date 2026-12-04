"""A busy page and an action whose fate it has not confirmed yet (chrome.py click/enter/type_text): asked once more
when the page next answers (CONFIRM_MORE), never acted on twice, and worded as neither done nor failed (screen.py
UNCONFIRMED). Also: a field's thousands separators and currency sign are formatting, not a changed value."""
import asyncio

from app.bridge.screen import DONE_AFTER, UNCONFIRMED, performed, typed_differs, typed_shown
from test_web_taps import ADD, PageTab, pages_with as tap_pages
from test_web_typing import TypingTab, run


def test_a_tap_the_busy_page_confirms_on_the_second_ask_is_done():
    tab = PageTab()
    answers = [TimeoutError(), {"ok": True, "delivered": True, "click": True, "at": 1_000_000.0}]
    original = tab.evaluate

    async def evaluate(expression, timeout=None, *a, **kw):
        if '"delivered"' in expression:
            tab.asked.append(("delivered", timeout))
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return await original(expression, timeout, *a, **kw)
    tab.evaluate = evaluate
    r = asyncio.run(tap_pages(tab).click(ADD))
    assert r["ok"] and not r.get("unconfirmed") and r["page_saw_click"]
    asks = [t for a, t in [x for x in tab.asked if isinstance(x, tuple)]]
    assert asks[1] > asks[0]  # the second ask is given more time
    assert "click" not in tab.asked  # never clicked by script


def test_a_typed_text_read_back_late_is_reported_from_the_late_read():
    tab = TypingTab()
    reads = [TimeoutError()]
    original = tab.evaluate

    async def evaluate(expression, *a, **kw):
        if '"readback"' in expression and reads:
            raise reads.pop()
        return await original(expression, *a, **kw)
    tab.evaluate = evaluate
    assert run(tab, "set_text", text="90210") == {"ok": True, "via": "chrome_keys", "now": "90210"}


def test_a_typed_text_never_read_back_is_unconfirmed_not_failed_and_not_written_again():
    tab = TypingTab()
    original = tab.evaluate

    async def evaluate(expression, *a, **kw):
        if '"readback"' in expression:
            raise TimeoutError()
        return await original(expression, *a, **kw)
    tab.evaluate = evaluate
    r = run(tab, "set_text", text="90210")
    assert r == {"ok": True, "via": "chrome_keys", "unconfirmed": True}
    assert tab.typed == "90210" and not any(a == "set_text" for a, _ in tab.asked)


def test_a_field_the_busy_page_readies_late_is_still_typed_into():
    tab = TypingTab()
    fields = [TimeoutError()]
    original = tab.evaluate

    async def evaluate(expression, *a, **kw):
        if '"field"' in expression and fields:
            raise fields.pop()
        return await original(expression, *a, **kw)
    tab.evaluate = evaluate
    assert run(tab, "set_text", text="Austin")["now"] == "Austin"


def test_an_unconfirmed_action_is_worded_as_neither_done_nor_failed():
    target = type("T", (), {"node": {}, "label": "Filters", "role": "Button", "n": 7, "list_pos": ""})()
    said = performed({"cmd": "click"}, target, {"ok": True, "via": "chrome_tap", "unconfirmed": True})
    assert said == "tapped [7] Filters via chrome_tap" + UNCONFIRMED and "FAILED" not in said
    assert "FAILED" not in DONE_AFTER


# --- thousands separators and a currency sign ----------------------------------------------------------------

def test_a_thousands_separator_the_field_added_is_formatting():
    assert typed_differs("84000", "84,000") is None and typed_shown("84000", "84,000") == "84,000"
    assert typed_differs("1250000", "1,250,000") is None


def test_a_currency_sign_in_front_is_formatting():
    # Chosen: "$84,000" for "84000" is the same amount, shown; every typed digit is still there.
    assert typed_differs("84000", "$84,000") is None and typed_shown("84000", "$84,000") == "$84,000"


def test_a_lost_decimal_point_or_a_dropped_typed_comma_still_warns():
    assert typed_differs("1.5", "15") == "15"
    assert typed_differs("84,000", "84000") == "84000"
    assert typed_differs("15", "1,5") == "1,5"  # a decimal comma changes the number
    assert typed_differs("5", "$5.00") == "$5.00"  # added digits are not formatting


# --- a tap that closed what held it ---------------------------------------------------------------------------

class Look:
    def __init__(self, text):
        self.text = "header\n---\n" + text


def test_a_tap_that_closed_its_dialog_says_the_dialog_closed():
    from app.bridge.screen import closed_with
    target = type("T", (), {"n": 36})()
    before = Look('  [35] Link "Garden tools" {covered}\n  dialog "Share your location"\n    "Stores near you?"\n'
                  '    [36] Button "Block"\n    [37] Button "Allow"')
    after = Look('  [1] Link "Garden tools"')
    assert closed_with(before, after, target) == 'the dialog "Share your location" closed'


def test_a_banner_close_that_took_its_words_with_it_says_so_and_a_plain_gone_button_does_not():
    from app.bridge.screen import closed_with
    target = type("T", (), {"n": 5})()
    before = Look('  "We use cookies for the cart."\n  [5] Button "Close"')
    assert closed_with(before, Look('  heading "Garden store"'), target) == "it and the text around it are gone"
    assert closed_with(before, Look('  "We use cookies for the cart."'), target) == ""


def test_a_mask_that_swaps_the_typed_separators_for_its_own_is_only_formatting():
    from app.bridge.screen import typed_differs, typed_shown

    assert typed_differs("214-555-0142", "(214) 555-0142") is None
    assert typed_shown("214-555-0142", "(214) 555-0142") == "(214) 555-0142"
    assert typed_differs("12/20/2026", "12-20-2026") is None
    # a separator that was only dropped is still a difference
    assert typed_differs("1.5", "15") == "15"
    assert typed_differs("a.b@x.com", "ab@x.com") == "ab@x.com"
    assert typed_differs("214-555-0142", "(214) 550-1425") == "(214) 550-1425"


def test_keys_cut_short_by_a_busy_page_are_not_called_a_failure():
    from app.bridge.screen import PARTIAL, performed

    line = performed({"cmd": "set_text", "text": "Jordan"}, None, {"ok": True, "via": "chrome_keys", "partial": True})
    assert PARTIAL in line and "FAILED" not in line


# --- a dialog of the page (alert, confirm, prompt) ----------------------------------------------------------

class SilentSocket:
    """Chrome's socket for a page under an alert: what is sent is never answered; `events` come first."""

    def __init__(self, events=()):
        self.events, self.sent = list(events), []

    async def send(self, message):
        self.sent.append(message)

    async def recv(self):
        if self.events:
            import json
            return json.dumps(self.events.pop(0))
        await asyncio.sleep(10)


def test_a_question_to_a_page_whose_alert_opened_meanwhile_ends_at_once():
    import time
    from app.bridge import chrome
    opening = {"method": "Page.javascriptDialogOpening", "params": {"type": "alert", "message": "Saved"}}
    tab = chrome.Tab("t1", SilentSocket([opening]))
    started = time.monotonic()
    try:
        asyncio.run(tab.send("Runtime.evaluate", {"expression": "1"}, timeout=5))
        raise AssertionError("answered")
    except chrome.DialogOpen:
        pass
    assert time.monotonic() - started < 1 and tab.dialog == {"type": "alert", "message": "Saved"}
    asked = len(tab.ws.sent)
    try:  # nothing more is put to the page while it is up
        asyncio.run(tab.send("Runtime.evaluate", {"expression": "1"}, timeout=5))
    except chrome.DialogOpen:
        pass
    assert len(tab.ws.sent) == asked
    tab.event({"method": "Page.javascriptDialogClosed", "params": {"result": True}})
    assert tab.dialog is None


def test_a_tap_that_opens_an_alert_is_done_at_once_and_not_asked_about():
    def alert(tab):
        tab.dialog = {"type": "confirm", "message": "Remove the item from your cart?"}
    tab = PageTab(on_touch=alert)
    r = asyncio.run(tap_pages(tab).click(ADD))
    assert r["ok"] and r["js_dialog"]["type"] == "confirm"
    assert "delivered" not in tab.asked and "click" not in tab.asked
