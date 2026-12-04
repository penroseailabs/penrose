"""Web pages in Chrome: a link opens to a readable page (ops op_open, chrome.opened), says which app took it when one
did, and wait_for on a page goes by the page's own quiet (chrome.quiet), so a carousel or a clock does not keep a
wait running to its timeout."""

import pytest
from app.bridge import ops as ops_module
from app.bridge.chrome import CHROME
from app.bridge.ops import Ops
from phone import screen_of
from test_ops_lane import FakeAdb, OpsPhone


class FakeChrome:
    """ChromePages as ops sees it: what the page in front says, in turn."""

    def __init__(self, quiet=(), opened=None):
        self.visible = object()
        self.said = list(quiet)
        self.asked = []
        self.fresh = []  # whether each call started the wait (its quiet is counted from there)
        self.page = opened
        self.open_calls = []

    async def quiet(self, seconds, quiet, on_change=False, fresh=False):
        self.asked.append((round(seconds, 1), on_change))
        self.fresh.append(fresh)
        if not self.said:
            return {"why": "timeout", "quiet": False, "ready": "complete", "moving": []}
        return dict(self.said.pop(0) if len(self.said) > 1 else self.said[0])  # the last answer holds

    async def tab_ids(self):
        return {"old"}

    async def opened(self, url, before):
        self.open_calls.append((url, before))
        return self.page


def chrome_lane(screen, chrome, replies=None):
    phone = OpsPhone(screen, adb=FakeAdb(replies=replies or {}))
    phone.chrome = chrome
    return Ops(phone), phone


def page(*labels):
    return {**screen_of(*labels, pkg=CHROME), "web_page": True}


QUIET = {"why": "quiet", "quiet": True, "ready": "complete", "moving": ['"12:04:31"']}


async def test_a_plain_wait_on_a_page_ends_when_the_page_is_quiet_but_for_what_keeps_moving():
    chrome = FakeChrome([QUIET])
    ops, _ = chrome_lane(page("Top stories"), chrome)
    result = await ops.run({"op": "wait_for", "timeout": 5})
    assert result["ok"] and result["met"]
    assert result["summary"].startswith("the page has loaded and stopped changing after")
    assert '"12:04:31" keeps changing by itself' in result["summary"]
    assert chrome.asked and chrome.asked[0][1] is False  # no condition: the page's quiet is the whole answer


async def test_a_loaded_page_still_changing_at_the_end_is_not_a_failure():
    chrome = FakeChrome([{"why": "timeout", "quiet": False, "ready": "complete", "moving": []}])
    ops, _ = chrome_lane(page("Top stories"), chrome)
    result = await ops.run({"op": "wait_for", "timeout": 0.5})
    assert result["ok"] and "has loaded but was still changing" in result["summary"]
    assert "the screen was still changing" not in result["summary"]


async def test_a_page_still_loading_at_the_end_says_so():
    chrome = FakeChrome([{"why": "timeout", "quiet": False, "ready": "interactive", "moving": []}])
    ops, _ = chrome_lane(page("Top stories"), chrome)
    result = await ops.run({"op": "wait_for", "timeout": 0.5})
    assert not result["ok"] and "the page was still loading (interactive)" in result["summary"]


async def test_a_quiet_page_that_shows_loading_is_not_settled(monkeypatch):
    chrome = FakeChrome([QUIET] * 50)
    ops, _ = chrome_lane(page("Loading..."), chrome)
    result = await ops.run({"op": "wait_for", "timeout": 0.6})
    assert not result["ok"] and "it says it is loading" in result["summary"]
    # The word in a paragraph is not a spinner.
    ops, _ = chrome_lane(page("This page shows new text on each loading of it, and more words after that"), FakeChrome([QUIET]))
    assert (await ops.run({"op": "wait_for", "timeout": 5}))["met"]


async def test_a_wait_for_text_on_a_quiet_page_gives_up_at_once_and_asks_to_hear_of_changes():
    chrome = FakeChrome([{"why": "changed", "quiet": False, "ready": "complete", "moving": []}, QUIET])
    ops, phone = chrome_lane(page("Top stories"), chrome)
    started = ops_module.time.monotonic()
    result = await ops.run({"op": "wait_for", "text": "never shown", "timeout": 5})
    assert not result["ok"] and result["settled"] and "settled without it" in result["summary"]
    assert ops_module.time.monotonic() - started < 1
    assert all(on_change for _, on_change in chrome.asked) and all(s <= 1.0 for s, _ in chrome.asked)
    assert phone.reads == 2  # read again after the change
    assert chrome.fresh == [True, False]  # quiet counts from the start of the wait, not from the re-read


async def test_an_app_screen_is_not_asked_of_chrome():
    chrome = FakeChrome([QUIET])
    ops, _ = chrome_lane(screen_of("Order placed"), chrome)
    assert (await ops.run({"op": "wait_for", "text": "order placed", "timeout": 5}))["met"]
    assert chrome.asked == []


AM_CHROME = "Status: ok\nActivity: com.android.chrome/org.chromium.chrome.browser.ChromeTabbedActivity\nComplete"
FRONT_CHROME = "mCurrentFocus=Window{1 u0 com.android.chrome/x}\nmFocusedApp=ActivityRecord{2 u0 com.android.chrome/x t9}"


@pytest.mark.parametrize("said, words", [
    ({"why": "content", "title": "Example Domain", "chars": 120}, 'the page "Example Domain" has loaded'),
    ({"why": "empty", "title": "", "chars": 0}, "finished loading with nothing on it"),
    ({"why": "timeout", "ready": "interactive", "title": "Slow", "chars": 0}, "is still loading after 10 s (interactive)"),
])
async def test_a_link_opened_in_chrome_returns_once_its_page_can_be_read(said, words):
    chrome = FakeChrome(opened=said)
    ops, _ = chrome_lane(screen_of("x"), chrome, {"am start": AM_CHROME, "dumpsys window": FRONT_CHROME})
    result = await ops.run({"op": "open", "uri": "https://example.com/"})
    assert result["ok"] and words in result["summary"], result
    assert chrome.open_calls == [("https://example.com/", {"old"})]


async def test_a_link_an_app_takes_says_so_and_how_to_get_the_web_page():
    am = "Status: ok\nActivity: com.example.shop/.LinkActivity\nComplete"
    front = "mCurrentFocus=Window{1 u0 com.example.shop/x}\nmFocusedApp=ActivityRecord{2 u0 com.example.shop/x t9}"
    chrome = FakeChrome()
    ops, phone = chrome_lane(screen_of("x"), chrome, {"am start": am, "dumpsys window": front})
    result = await ops.run({"op": "open", "uri": "https://shop.example.com/item/1"})
    assert "in com.example.shop: that app takes this site's links" in result["summary"]
    assert 'package="com.android.chrome"' in result["summary"] and chrome.open_calls == []
    # An app that takes the link and does not stay (not set up): said too.
    ops, _ = chrome_lane(screen_of("x"), FakeChrome(), {"am start": am, "dumpsys window": FRONT_CHROME})
    assert "it did not show it" in (await ops.run({"op": "open", "uri": "https://shop.example.com/item/1"}))["summary"]


async def test_a_link_given_to_another_app_on_purpose_is_not_waited_on_in_chrome():
    am = "Status: ok\nActivity: com.example.shop/.LinkActivity\nComplete"
    chrome = FakeChrome()
    ops, _ = chrome_lane(screen_of("x"), chrome, {"am start": am})
    result = await ops.run({"op": "open", "uri": "https://shop.example.com/item/1", "package": "com.example.shop"})
    assert result["ok"] and result["summary"] == "opened https://shop.example.com/item/1"
    assert chrome.open_calls == []
