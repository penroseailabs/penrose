"""Four gaps found on real pages (bridge/web.js, chrome.py, screen.py): a dialog drawn inside shadow roots is found
through them (deepHit, pinnedOnScreen), a page step never passes what the last look showed (scrollPage's `seen`),
calendar days that are links carry their month (dayGrid, gridMonth), and a page too busy to answer is said to be
busy (BUSY) instead of reading as an empty page or a gateway error."""
import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.bridge import chrome
from app.bridge.chrome import BUSY
from app.bridge.screen import render, web_wait
from test_web_taps import PageTab, look, pages_with, snapshot

WEB_JS = (Path(__file__).resolve().parents[1] / "app" / "bridge" / "web.js").read_text(encoding="utf-8")


def function_source(name):
    """One top-level function of web.js, as written (two-space indent, closed by a line `  }`)."""
    m = re.search(r"\n  function " + name + r"\(.*?\n  }\n", WEB_JS, re.S)
    assert m, name
    return m.group(0)


def run_js(body):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    out = subprocess.run([node, "-e", body], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


# --- shadow roots ----------------------------------------------------------------------------------------

SHADOW_FAKES = """
function El(name, parent, shadowHit) { this.localName = name; this.parentElement = parent || null; this.parentNode = parent || null;
  this.nodeType = 1; this.shadowRoot = null; }
function Root(host) { this.host = host; this.nodeType = 11; this.parentNode = null; host.shadowRoot = this; }
var closedRoots = new WeakMap();
"""


def test_a_point_is_hit_tested_through_nested_shadow_roots_to_the_inner_control():
    js = SHADOW_FAKES + "\n".join(function_source(n) for n in ("composedContains", "shadowOf", "deepHit", "upOf")) + """
    var page = new El('main'), app = new El('x-app', page), r1 = new Root(app);
    var panel = new El('div', null); panel.parentNode = r1;           // the wizard's fixed panel, inside the app's root
    var field = new El('x-field', panel), r2 = new Root(field);
    var input = new El('input', null); input.parentNode = r2;
    var doc = { elementFromPoint: function () { return app; } };       // the document stops at the outermost host
    r1.elementFromPoint = function () { return field; };
    r2.elementFromPoint = function () { return input; };
    var hit = deepHit(doc, 10, 10);
    var up = []; for (var n = hit; n; n = upOf(n)) up.push(n.localName);
    // A root that answers with something outside its host (the page behind) is not followed.
    var stray = new El('x-other', page), r3 = new Root(stray); r3.elementFromPoint = function () { return page; };
    var doc2 = { elementFromPoint: function () { return stray; } };
    console.log(JSON.stringify({ hit: hit.localName, up: up, stray: deepHit(doc2, 1, 1).localName }));
    """
    said = run_js(js)
    assert said["hit"] == "input"
    assert said["up"] == ["input", "x-field", "div", "x-app", "main"]  # across each root's edge to its host
    assert said["stray"] == "x-other"


def test_the_dialog_and_screen_finders_ask_through_shadow_roots():
    # What asks "what is on screen here" goes through the roots: the fixed layers read under an off-screen parent,
    # the dialog Back closes and scrolling stays inside, the dialog's own scroller.
    for name in ("pinnedOnScreen", "atCentre", "innerScroller"):
        assert "deepHit(document" in function_source(name), name
    assert "document.elementFromPoint" not in function_source("pinnedOnScreen")
    assert "composedContains(el, C.pinned[pi])" in WEB_JS


# --- page steps ------------------------------------------------------------------------------------------

def scroll_step(view_h, seen):
    js = """
    var top = {}, vh = %d;
    function viewBox() { return { x: 0, y: 0, w: 400, h: vh, scale: 1 }; }
    function barsCover() { return 0; }
    function docScroller(d) { return d.se; }
    function canMove() { return true; }
    function movable() { return null; }
    function what() { return 'the page'; }
    function inter(a, b) { return a; }
    var win = top, se = { scrollTop: 0, scrollLeft: 0, scrollHeight: 5000, clientHeight: vh };
    var doc = { defaultView: win, se: se }; se.ownerDocument = doc;
    win.pageXOffset = 0; win.pageYOffset = 0;
    win.scrollTo = function (o) { se.scrollTop = o.top; };
    """ % view_h + function_source("scrollBy") + """
    var r = scrollBy(se, 'down', true, %s);
    console.log(JSON.stringify({ moved: r.moved }));
    """ % json.dumps(seen)
    return run_js(js)["moved"]


def test_a_page_step_is_sized_from_what_the_last_look_showed():
    assert scroll_step(740, 0) == 592  # no look to go by: 80 % of what shows
    # The keyboard was up at the last look (380 px showed) and closed since: the step stays within those 380 px.
    assert scroll_step(740, 380) == 304
    assert scroll_step(380, 380) == 304  # nothing changed: the same step
    assert scroll_step(380, 740) == 304  # the view shrank since: never a longer step than what shows now


def test_the_page_scroll_hands_the_last_looks_height_to_the_page():
    class Tab(PageTab):
        async def evaluate(self, expression, timeout=None, *a, **kw):
            if "scrollPage(" in expression:
                self.asked.append(expression[expression.rindex("scrollPage("):].split(")")[0])  # the call, after the script
                return {"ok": True, "via": "web_scroll", "said": "the page scrolled", "moved": 300}
            return await super().evaluate(expression, timeout, *a, **kw)

    tab = Tab()
    pages = pages_with(tab)
    pages.vv = {"x": 0, "y": 0, "w": 400, "h": 380, "scale": 1}
    r = asyncio.run(pages.command("scroll", "cdp:root", {"dir": "down"}))
    assert r["ok"] and tab.asked[-1] == 'scrollPage("down",380'


# --- calendar days that are links ---------------------------------------------------------------------------

DAY_FAKES = """
var MAX_TEXT = 300;
function Node(name, text, attrs) { this.localName = name; this.textContent = text || ''; this.attrs = attrs || {};
  this.previousElementSibling = null; this.parentElement = null; this.cells = []; }
Node.prototype.getAttribute = function (n) { return n in this.attrs ? this.attrs[n] : null; };
Node.prototype.querySelectorAll = function () { return this.cells; };
function langOf() { return 'en'; }
function table(texts) { var t = new Node('table'); t.cells = texts.map(function (s) { return new Node('td', s); }); return t; }
function days(n) { var a = []; for (var i = 1; i <= n; i++) a.push(String(i)); return a; }
function within(box, before) { var wrap = new Node('div'); box.parentElement = wrap; box.previousElementSibling = before; return box; }
"""


def day_js(body):
    src = "\n".join(function_source(n) for n in ("collapse", "attr", "monthOf", "dayGrid", "gridMonth"))
    names = re.search(r"\n  var MONTH_NAMES = .*?;\n", WEB_JS, re.S).group(0)
    return run_js(DAY_FAKES + names + src + body)


def test_link_days_in_a_table_take_the_month_written_in_the_pickers_header():
    said = day_js("""
    var weekdays = ['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa'];
    var cal = within(table(weekdays.concat(days(31), ['', ''])), new Node('div', 'Prev  December 2026  Next'));
    var short = within(table(weekdays.concat(days(30))), new Node('span', 'June'));
    console.log(JSON.stringify({ grid: dayGrid(cal), month: gridMonth(cal), june: gridMonth(short) }));
    """)
    assert said == {"grid": True, "month": "December 2026", "june": "June"}


def test_numbered_links_that_are_not_a_month_of_days_are_left_alone():
    said = day_js("""
    var pager = within(table(['1', '2', '3', '4', 'Next']), new Node('h2', 'December 2026 results'));
    var ranks = []; for (var i = 1; i <= 30; i++) ranks.push(String(i), 'Team ' + i, i * 3 + ' pts');
    var standings = within(table(ranks), new Node('div', 'Season of May 2026'));
    var prose = within(table(['Su'].concat(days(31))), new Node('p', 'You may pick any day you like'));
    console.log(JSON.stringify({ pager: dayGrid(pager), standings: dayGrid(standings), prose: gridMonth(prose) }));
    """)
    # Page numbers and a ranking table are no month; "may" in a sentence with no year is no month name either.
    assert said == {"pager": False, "standings": False, "prose": ""}


def test_link_days_say_their_month_on_screen_at_the_first_day():
    def day(i, **extra):
        return {"cls": "web:a", "wrole": "link", "b": [0, 100 * i, 80, 100 * i + 60], "h": f"cdp:e:{i}", "dom": True,
                "text": str(i), "f": ["click"], "grp": "December 2026", **extra}
    page = {"cls": "android.webkit.WebView", "b": [0, 0, 1080, 2400], "webview": True, "chrome": True,
            "h": "cdp:root", "url": "https://pickup.example/date", "title": "Pick a date", "f": [],
            "c": [day(1, gfirst=True), day(2), day(3)]}
    from phone import snapshot as phone_snapshot
    screen = render(phone_snapshot(page, pkg="com.android.chrome"))
    first = next(el for el in screen.elements.values() if el.label == "1")
    assert first.ctx == "December 2026"


# --- a busy page -------------------------------------------------------------------------------------------

def busy_pages():
    tab = PageTab(silent=True)  # it answers nothing: its main thread is busy
    pages = pages_with(tab)
    pages.tabs[tab.target_id] = tab

    async def targets():
        return [{"id": tab.target_id, "type": "page"}]
    pages.targets = targets
    return pages, tab


def test_a_page_too_busy_to_answer_is_said_to_be_busy_not_empty():
    pages, tab = busy_pages()
    page_node = look(pages)
    assert page_node.get("busy") and "c" not in page_node
    assert pages.visible is tab and tab.target_id in pages.tabs  # still the one asked first; its connection kept
    assert web_wait(page_node) == BUSY == "the page is busy and has not answered yet: wait_for it, do not reload"
    assert ("web_dump_failed", BUSY) in pages.problems


def test_a_scroll_on_a_busy_page_fails_in_words_not_with_a_gateway_error():
    pages, _ = busy_pages()
    look(pages)
    r = asyncio.run(pages.command("scroll", "cdp:root", {"dir": "down"}))
    assert r == {"ok": False, "error": BUSY, "slow": True}


def test_a_page_that_answers_again_is_read_as_before():
    pages, tab = busy_pages()
    look(pages)
    tab.silent = False
    page_node = look(pages)
    assert page_node["c"] and not page_node.get("busy") and not pages.busy
    assert web_wait(page_node) == ""


def test_the_busy_wording_is_one_sentence_in_both_places():
    assert chrome.BUSY == web_wait({"busy": True})
    assert snapshot  # the fixture module loads (its look helpers are shared)
