"""Actions on a Chrome page whose fate is not known, and the parts of the web work that must leave apps as they were.

A key, an Enter or a touch that DevTools sent and did not answer in time may still land: it is never followed by a
script write, submit or click that could do the same thing a second time. What the page shows decides, or the result
says the page has not confirmed it (neither done nor failed). Back goes to the page only when the page is what is in front."""
import asyncio
import json

from app.bridge import chrome
from app.bridge.screen import Element, changes, options, page_in_front, performed, render
from app.bridge.tools import interactions_text
from phone import element, snapshot
from test_web_typing import FIELD, TypingTab, pages_with, run


class SlowTab(TypingTab):
    """A busy page: the DevTools sends named in `slow` (method, event type) time out after being sent; `refuse`
    raise a ChromeError (Chrome refused them, nothing sent). `land` keys typed before the n-th key times out."""

    def __init__(self, slow=(), refuse=(), fail_at=None, **kw):
        super().__init__(**kw)
        self.slow, self.refuse, self.fail_at, self.downs = set(slow), set(refuse), fail_at, 0

    async def send(self, method, params=None, timeout=None, stop=None, session=None):
        kind = (method, (params or {}).get("type"))
        if method == "Input.dispatchKeyEvent" and params["type"] == "keyDown":
            self.downs += 1
            if self.fail_at is not None and self.downs == self.fail_at:
                self.sent.append((method, params))
                raise TimeoutError("no answer")
        if kind in self.refuse:
            raise chrome.ChromeError("refused")
        await super().send(method, params, timeout, stop, session)
        if kind in self.slow:
            raise TimeoutError("no answer")
        return {}


def not_delivered(tab):
    original = tab.evaluate

    async def evaluate(expression, *a, **kw):
        if '"delivered"' in expression:
            return {"ok": True, "delivered": False, "click": False, "at": 0}
        return await original(expression, *a, **kw)
    tab.evaluate = evaluate
    return tab


def acted(tab):
    return [a for a, _ in tab.asked]


# --- 10: a touch not answered is never clicked again by script -------------------------------------------------

def test_a_touch_chrome_did_not_answer_is_not_clicked_again_by_script():
    tab = not_delivered(SlowTab(slow={("Input.dispatchTouchEvent", "touchStart")}))
    r = run(tab, "click")
    assert r == {"ok": True, "via": "chrome_tap", "unconfirmed": True}
    assert "click" not in acted(tab)  # no js_click
    assert [p["type"] for m, p in tab.sent if m == "Input.dispatchTouchEvent"] == ["touchStart", "touchEnd"]


def test_a_touch_chrome_refused_is_clicked_by_script():
    tab = SlowTab(refuse={("Input.dispatchTouchEvent", "touchStart")})
    original = tab.evaluate

    async def evaluate(expression, *a, **kw):
        if '"click"' in expression:
            return {"ok": True, "via": "web_click"}
        return await original(expression, *a, **kw)
    tab.evaluate = evaluate
    r = run(tab, "click")
    assert r["ok"] and r["via"].startswith("web_js_click (the touch could not be sent")


def test_the_lifting_of_a_touch_is_not_waited_for_long():
    waits = []

    class Timed(TypingTab):
        async def send(self, method, params=None, timeout=None, stop=None, session=None):
            waits.append(((params or {}).get("type"), timeout))
            return await super().send(method, params, timeout, stop, session)
    run(Timed(), "click")
    assert ("touchStart", chrome.TOUCH_WAIT) in waits and ("touchEnd", chrome.TOUCH_UP_WAIT) in waits


# --- 1: an Enter not answered is never submitted again by script -----------------------------------------------

def test_an_enter_chrome_did_not_answer_is_not_submitted_again_by_script():
    tab = not_delivered(SlowTab(slow={("Input.dispatchKeyEvent", "keyDown")}))
    r = run(tab, "ime_action")
    assert r == {"ok": True, "via": "chrome_enter", "unconfirmed": True}
    assert "submit" not in acted(tab)
    assert [p["type"] for m, p in tab.sent if m == "Input.dispatchKeyEvent"] == ["keyDown", "keyUp"]


def test_an_enter_chrome_refused_is_submitted_by_script():
    tab = SlowTab(refuse={("Input.dispatchKeyEvent", "keyDown")})
    r = run(tab, "ime_action")
    assert r["via"] == "web_enter (enter key events + form submit) (the key could not be sent)"


def test_an_enter_that_landed_late_is_said_to_have_landed():
    tab = SlowTab(slow={("Input.dispatchKeyEvent", "keyDown")})  # delivered: the page heard it
    assert run(tab, "ime_action") == {"ok": True, "via": "chrome_enter"}


# --- 2: keys cut off partway ------------------------------------------------------------------------------------

def test_keys_cut_off_partway_are_not_written_again_by_script():
    tab = SlowTab(fail_at=3, field=[{"ok": True, "focused": True, "len": 2, "value": "ab", "caret": True}],
                  readback={"ok": True, "len": 4, "now": "abhe"})
    r = run(tab, "insert_text", text="hello", at="end")
    assert r["ok"] and r["partial"] and r["via"] == "chrome_keys"  # said as "all or part of it went in", not FAILED
    assert "set_text" not in acted(tab)
    downs = [p for m, p in tab.sent if p.get("type") == "keyDown"]
    ups = [p for m, p in tab.sent if p.get("type") == "keyUp"]
    assert len(downs) == 3 and len(ups) == 3  # every key that went down came up


def test_keys_that_never_landed_are_written_by_script():
    tab = SlowTab(fail_at=1, field=[{"ok": True, "focused": True, "len": 2, "value": "ab", "caret": True}],
                  readback={"ok": True, "len": 2, "now": "ab"})
    r = run(tab, "insert_text", text="hello", at="end")
    assert r["via"] == "web_set_text (the keys could not be sent)" and r["added"]


def test_keys_that_all_landed_before_the_timeout_are_a_success():
    tab = SlowTab(fail_at=5, readback={"ok": True, "len": 5, "now": "hello"})
    assert run(tab, "set_text", text="hello") == {"ok": True, "via": "chrome_keys", "now": "hello"}


def test_a_password_written_by_script_is_not_read_back_into_the_result():
    tab = TypingTab(field=[{"ok": True, "secret": True, "focused": False, "len": 0}])
    r = run(tab, "set_text", text="Hunter-22")
    assert r["now"] == "[redacted]"


# --- 5: Back ----------------------------------------------------------------------------------------------------

def chrome_window(focused=True, **extra):
    return {"kind": "activity", "package": "com.android.chrome", "wm_type": "BASE_APPLICATION", "focused": focused,
            "nodes": [{"h": 1, "chrome": True, "c": []}], **extra}


def screen_with(*windows, ime=False):
    return render({"pkg": "com.android.chrome", "activity": "org.chromium.chrome.browser.ChromeTabbedActivity",
                   "windows": list(windows), "ime_visible": ime})


def test_back_goes_to_the_page_only_when_the_page_is_in_front():
    assert page_in_front(screen_with(chrome_window()))
    assert not page_in_front(screen_with(chrome_window(), ime=True))  # Back hides the keyboard
    dialog = {"kind": "dialog", "package": "com.android.chrome", "wm_type": "APPLICATION", "focused": True, "nodes": []}
    assert not page_in_front(screen_with(chrome_window(focused=False), dialog))  # Chrome's own prompt or menu
    other = {"kind": "unreadable", "package": "com.android.permissioncontroller", "wm_type": "APPLICATION",
             "focused": True, "nodes": []}
    assert not page_in_front(screen_with(chrome_window(focused=False), other))
    settings = {"kind": "activity", "package": "com.android.chrome", "wm_type": "BASE_APPLICATION", "focused": True,
                "nodes": [{"h": 2, "text": "Settings"}]}
    assert not page_in_front(screen_with(chrome_window(focused=False), settings))  # Chrome's settings, no page
    toast = {"kind": "toast", "wm_type": "TOAST", "focused": False, "nodes": []}
    assert page_in_front(screen_with(chrome_window(), toast))


class PageTab(TypingTab):
    """A page for web_key: `popups` is what openPopup answers, one per call (the last repeated); history index."""

    def __init__(self, popups=("",), index=0, **kw):
        super().__init__(**kw)
        self.popups, self.index = list(popups), index

    async def send(self, method, params=None, timeout=None, stop=None, session=None):
        if method == "Page.getNavigationHistory":
            return {"currentIndex": self.index, "entries": []}
        return await super().send(method, params, timeout, stop, session)

    async def evaluate(self, expression, *a, **kw):
        if ".openPopup()" in expression:
            return self.popups.pop(0) if len(self.popups) > 1 else self.popups[0]
        return await super().evaluate(expression, *a, **kw)


def back(pages):
    return asyncio.run(pages.handle("web_key", "cdp:root", {"key": "back"}))


def test_back_closes_a_popup_that_closes_slowly_and_says_so():
    tab = PageTab(popups=['the dialog "Sign up"', 'the dialog "Sign up"', ""])
    r = back(pages_with(tab))
    assert r == {"ok": True, "via": "chrome_escape", "said": 'closed the dialog "Sign up" with the page\'s Escape key'}


def test_back_with_no_earlier_page_is_held_once_and_then_goes_through():
    pages = pages_with(PageTab())
    r = back(pages)
    assert r["ok"] is False and r["held"] and "no earlier page" in r["error"]
    assert pages.after is None  # nothing to wait for after a held Back
    pages.visible.url = "https://shop.test/other"  # the page changed its own address (replaceState)
    assert back(pages) == {"pass": True}
    assert back(pages_with(PageTab(index=2))) == {"pass": True}


def test_an_escape_the_page_did_not_answer_is_not_followed_by_androids_back():
    tab = PageTab(popups=["the menu of Button \"Sort\""])
    tab.slow = True
    original = tab.send

    async def send(method, params=None, **kw):
        await original(method, params, **kw)
        if method == "Input.dispatchKeyEvent" and params["type"] in ("keyDown", "rawKeyDown"):
            raise TimeoutError("no answer")
        return {}
    tab.send = send
    r = back(pages_with(tab))
    assert r == {"ok": True, "via": "chrome_key", "unconfirmed": True}


# --- 14: an ARIA slider ------------------------------------------------------------------------------------------

class SliderTab(TypingTab):
    def __init__(self, now, step=1, lo=0, hi=100):
        super().__init__()
        self.now, self.step, self.lo, self.hi = now, step, lo, hi

    async def send(self, method, params=None, timeout=None, stop=None, session=None):
        if method == "Input.dispatchKeyEvent" and params["type"] == "rawKeyDown":
            d = {"ArrowRight": self.step, "ArrowLeft": -self.step}.get(params["key"], 0)
            self.now = max(self.lo, min(self.hi, self.now + d))
        return await super().send(method, params, timeout, stop, session)

    async def evaluate(self, expression, *a, **kw):
        call = expression.rsplit(".act(", 1)[1].rstrip(")")  # the call ends the expression, inside its brackets
        action = json.loads(call.split(",", 3)[2])
        if action == "slider":
            return {"ok": True, "slider": {"kind": "aria", "now": self.now, "min": self.lo, "max": self.hi}}
        if action == "focus":
            return {"ok": True}
        return await super().evaluate(expression, *a, **kw)


def set_slider(tab, value):
    return asyncio.run(pages_with(tab).handle("set_value", FIELD, {"value": value}))


def test_a_slider_already_at_the_number_gets_no_key():
    tab = SliderTab(40)
    r = set_slider(tab, "40")
    assert r["ok"] and r["to"] == 40 and not tab.sent


def test_a_slider_laid_out_the_other_way_is_still_brought_to_the_number():
    tab = SliderTab(40, step=-5)  # ArrowRight lowers it (right to left)
    r = set_slider(tab, "60")
    assert r["ok"] and tab.now == 60 and r["to"] == 60


# --- 8, 9, 17, 18: apps and in-app WebViews as before ------------------------------------------------------------

def select(h, n):
    return element(h, "Country", cls="android.widget.Spinner", flags=("click", "select"), dom=True,
                   choices=[f"Country {i}" for i in range(n)])


def test_a_webview_select_lists_25_choices_and_takes_no_free_name():
    screen = render(snapshot(select(9, 30)))
    menu = options(screen, [])
    picks = [k for k in menu if k.startswith("pick_")]
    assert len(picks) == 25 and all(k.count("_") == 2 for k in picks)
    assert "any other" not in interactions_text(menu) and "25 in all" in interactions_text(menu)  # as before: what it lists
    assert "any by name" not in screen.text


def test_a_chrome_select_lists_12_and_takes_any_other_by_name():
    screen = render(snapshot(select("cdp:aa:9", 30)))
    menu = options(screen, [])
    assert len([k for k in menu if k.startswith("pick_")]) == 13
    assert "any other by its name" in interactions_text(menu)
    small = options(render(snapshot(select("cdp:aa:9", 12))), [])
    assert len([k for k in small if k.startswith("pick_")]) == 12 and "any other" not in interactions_text(small)


async def test_an_app_element_redrawn_twice_over_is_found_again_by_its_first_match():
    from app.device.driver import Driver
    from phone import FakePhone
    from test_driver import tap

    class Redrawn(FakePhone):
        async def call(self, cmd, process=None, timeout=10, **args):
            if cmd == "click" and args["h"] == 1:
                self.calls.append({"cmd": cmd, **args})
                return {"ok": False, "error": "stale handle"}
            return await super().call(cmd, process, timeout, **args)

    before = snapshot(element(1, "Add", id="add"))
    after_redraw = snapshot(element(7, "Add", id="add"), element(8, "Add", id="add"))
    phone = Redrawn(lambda done: before if phone.reads <= 1 else after_redraw)
    driver = Driver(phone)
    await driver.observe()
    await tap(driver)
    assert [c["h"] for c in phone.calls] == [1, 7]


def test_a_progress_of_zero_reads_as_zero():
    before = render(snapshot(element(3, "Upload", progress=0)))
    after = render(snapshot(element(3, "Upload", progress=50)))
    assert "progress 0 -> 50" in changes(before, after, before.elements[1])


def test_a_cut_app_text_still_shows_it_was_cut():
    long = " ".join(["word"] * 80)
    screen = render(snapshot(element(2, long, cls="android.widget.TextView", flags=())))
    line = next(line for line in screen.text.splitlines() if "word" in line)
    assert "…" in line and "read_page" not in line


def test_the_tapped_element_is_named_by_its_label_not_its_id():
    el = Element(n=14, h=7, node={"id": "negative_button"}, window="Dialog", role="Button", label="Block")
    assert performed({"cmd": "click"}, el, {"ok": True, "via": "performClick"}) == "tapped [14] Block via performClick"


# --- a date field drawn as sections (MM/DD/YYYY) ----------------------------------------------------------------

def test_a_date_drawn_as_sections_gets_its_digits_in_its_own_order():
    seg = {"ok": True, "seg": "MM/DD/YYYY", "value": "", "len": 10, "focused": True, "caret": True,
           "keys": "12252026", "expect": "12/25/2026", "said": "Fri 25 Dec 2026"}
    tab = TypingTab(field=[seg], readback={"ok": True, "len": 10, "now": "12/25/2026", "focused": False})
    r = run(tab, "set_text", text="December 25 2026")
    assert tab.typed == "12252026" and r == {"ok": True, "via": "chrome_keys", "now": "12/25/2026", "read_as": "Fri 25 Dec 2026"}
    assert "set_text" not in acted(tab)
    said = performed({"cmd": "set_text", "text": "December 25 2026"}, Element(n=4, h=FIELD, node={"dom": True}, window="Chrome",
                                                                              role="Field", label="Date"), r)
    assert said == "typed into [4] Date via chrome_keys — set to Fri 25 Dec 2026 (12/25/2026)"
    tab = TypingTab(field=[seg], readback={"ok": True, "len": 10, "now": "12/DD/YYYY"})
    r = run(tab, "set_text", text="December 25 2026")
    assert r["ok"] is False and "'12/DD/YYYY'" in r["error"] and "set_text" not in acted(tab)


# --- result lines ---------------------------------------------------------------------------------------------

def page(url, *nodes, title="Shop"):
    return snapshot(element(1, None, cls="android.webkit.WebView", flags=(), webview=True, chrome=True,
                            url=url, title=title, c=list(nodes)))


def web_button(h, text, **extra):
    return element(h, text, dom=True, wrole="button", **extra)


def test_a_tap_that_moved_the_page_on_leads_with_that_and_not_with_the_element_gone():
    before = render(page("https://shop.example/step1", web_button("cdp:aa:5", "Continue")))
    after = render(page("https://shop.example/step1", element("cdp:aa:9", "Step 2 of 3: Delivery", dom=True, flags=())))
    target = next(e for e in before.elements.values() if e.label == "Continue")
    said = changes(before, after, target, kept="shown")
    assert said.startswith("page text now:") and "element" not in said


def test_a_tab_that_went_to_another_site_says_so():
    before = render(page("https://www.trains.example/search", web_button("cdp:aa:5", "Search")))
    after = render(page("https://partner.example/offer", web_button("cdp:bb:5", "Book"), title="Offer"))
    assert changes(before, after).startswith("the tab left trains.example for partner.example; page now")


def test_a_key_on_a_web_page_says_nothing_of_selections_elsewhere():
    tab = lambda h, t, sel: web_button(h, t, flags=("click", "selected") if sel else ("click",))  # noqa: E731
    before = render(page("https://air.example/", tab("cdp:aa:1", "Economy", True), tab("cdp:aa:2", "Flights", False)))
    after = render(page("https://air.example/", tab("cdp:aa:1", "Economy", False), tab("cdp:aa:2", "Flights", True)))
    assert "selected now" not in changes(before, after)


def test_a_type_into_the_second_of_three_look_alike_fields_is_said_of_that_field():
    f = lambda h, v: element(h, v, dom=True, wrole="textbox", flags=("edit", "click"), cls="android.widget.EditText")  # noqa: E731
    before = render(page("https://air.example/", f("cdp:aa:1", "Tom"), f("cdp:aa:2", None), f("cdp:aa:3", None)))
    after = render(page("https://air.example/", f("cdp:aa:1", "Tom"), f("cdp:aa:2", "ABC123"), f("cdp:aa:3", None)))
    target = next(e for e in before.elements.values() if e.h == "cdp:aa:2")
    assert "'Tom'" not in changes(before, after, target)


def test_chromes_bar_above_the_keyboard_is_left_out_when_it_offers_nothing():
    bar = lambda *kids: element(30, "Alternative filling options available above the keyboard", flags=("click",),  # noqa: E731
                                cls="android.widget.LinearLayout", id="keyboard_accessory", c=list(kids))
    sheets = [element(31 + i, None, cls="android.widget.ImageButton", desc=d)
              for i, d in enumerate(("Show saved passwords and password options", "Show saved addresses"))]
    assert "Alternative filling" not in render(snapshot(bar(*sheets))).text
    offered = render(snapshot(bar(element(40, "sam@example.com", cls="android.widget.Button"), *sheets))).text
    assert "sam@example.com" in offered


# --- the follow-up: aim, choose on a custom list, the page's own scroller, long labels -------------------------

def test_a_control_that_moved_before_the_tap_is_not_touched_and_not_clicked_by_script():
    tab = TypingTab()
    original = tab.evaluate

    async def evaluate(expression, *a, **kw):
        if '"aim"' in expression:
            tab.asked.append(("aim", {}))
            return {"ok": False, "error": "it moved before the tap, and now: a banner covers it"}
        return await original(expression, *a, **kw)
    tab.evaluate = evaluate
    r = run(tab, "click")
    assert r == {"ok": False, "error": "it moved before the tap, and now: a banner covers it"}
    assert "Input.dispatchTouchEvent" not in tab.methods() and "click" not in acted(tab)


def test_a_custom_list_is_opened_by_a_tap_then_its_option_is_tapped():
    answers = [{"ok": False, "open": True, "error": "its list is closed"},
               {"ok": False, "pick": 42, "name": "Business", "error": "tap it"}]
    tab = TypingTab()
    original = tab.evaluate

    async def evaluate(expression, *a, **kw):
        if '"select"' in expression:
            tab.asked.append(("select", {}))
            return answers.pop(0)
        return await original(expression, *a, **kw)
    tab.evaluate = evaluate
    chrome.CHOOSE_OPEN_WAIT, wait = 0, chrome.CHOOSE_OPEN_WAIT
    try:
        r = run(tab, "select", text="Business")
    finally:
        chrome.CHOOSE_OPEN_WAIT = wait
    assert r == {"ok": True, "via": "chrome_tap", "now": "Business"}
    assert [p["type"] for m, p in tab.sent if m == "Input.dispatchTouchEvent"] == ["touchStart", "touchEnd"] * 2
    assert acted(tab).count("select") == 2


def test_a_custom_list_with_no_such_option_says_so_without_tapping():
    tab = TypingTab()
    original = tab.evaluate

    async def evaluate(expression, *a, **kw):
        if '"select"' in expression:
            return {"ok": False, "error": "no option matches 'Lounge'", "near": ["Economy", "Business"]}
        return await original(expression, *a, **kw)
    tab.evaluate = evaluate
    r = run(tab, "select", text="Lounge")
    assert r["ok"] is False and "no option matches" in r["error"] and "Input.dispatchTouchEvent" not in tab.methods()


def test_a_button_that_opens_a_listbox_is_offered_choose():
    screen = render(page("https://air.example/", web_button("cdp:aa:7", "Economy", state="opens listbox")))
    menu = options(screen, [])
    n = next(e.n for e in screen.elements.values() if e.label == "Economy")
    assert menu[f"pick_{n}"][1] == {"cmd": "select", "n": n, "text": None}


def test_a_read_only_page_field_is_tapped_not_typed_into():
    ro = element("cdp:aa:4", None, dom=True, wrole="textbox", flags=("edit", "click", "readonly"),
                 cls="android.widget.EditText", hint="Depart")
    screen = render(page("https://air.example/", ro))
    n = next(e.n for e in screen.elements.values() if e.h == "cdp:aa:4")
    menu = options(screen, [])
    assert f"tap_{n}" in menu and f"type_{n}" not in menu


def test_a_swipe_on_a_web_page_says_nothing_of_selections_elsewhere():
    tab = lambda h, t, sel: web_button(h, t, flags=("click", "selected") if sel else ("click",))  # noqa: E731
    before = render(page("https://air.example/", tab("cdp:aa:1", "Best", True), tab("cdp:aa:2", "Flights", False)))
    after = render(page("https://air.example/", tab("cdp:aa:1", "Best", False), tab("cdp:aa:2", "Flights", True)))
    web_view = Element(n=1, h=1, node={"webview": True, "chrome": True}, window="Chrome", role="List", label="Web View")
    assert "selected now" not in changes(before, after, None)
    assert "selected now" not in changes(before, after, web_view)  # a scroll of the Web View itself


def test_the_pages_scroll_ways_are_those_of_what_a_scroll_moves():
    from test_web_taps import PAGE, PageTab, look, pages_with as tap_pages

    class Dialog(PageTab):
        async def evaluate(self, expression, *a, **kw):
            if ".dump(" in expression:
                return {**PAGE, "pane": {"up": True, "down": False, "left": False, "right": False}}
            return await super().evaluate(expression, *a, **kw)
    pages = tap_pages(Dialog())
    page_node = {"b": [0, 0, 1080, 2400], "f": ["can_scroll_down"]}
    asyncio.run(pages.attach(page_node))
    assert "can_scroll_up" in page_node["f"] and "can_scroll_down" not in page_node["f"]
    assert look  # the plain look keeps Chrome's own flags when the page says nothing of its scroller


def test_a_long_page_control_label_is_cut_at_its_end_and_says_so():
    long = "Nonstop 7:05 AM to 10:12 AM, Sky Air, 3 hr 7 min, Main cabin from $129, " * 4
    screen = render(page("https://air.example/", web_button("cdp:aa:3", long.strip())))
    line = next(line for line in screen.text.splitlines() if "Nonstop" in line)
    assert "Nonstop 7:05 AM" in line and "… (cut)" in line


def test_a_control_below_the_page_is_marked_offscreen():
    screen = render(page("https://air.example/", web_button("cdp:aa:3", "Pay", flags=("click", "offscreen"))))
    assert "{offscreen}" in next(line for line in screen.text.splitlines() if '"Pay"' in line)
