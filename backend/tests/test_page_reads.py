"""Pages read without being opened: the gateway's hidden tabs (gateway/pages.py) and the phone agent's read_pages."""

import asyncio
import contextlib
import json

import pytest
from app.errors import DeviceError
from app.gateway import pages
from app.runtime.phone import cut_at_line, describe_call, shares
from fakes import FakeDevices, click, log, phone, report
from fastapi import HTTPException
from phone import FakePhone, element, snapshot
from test_phone_agent import last_result, number, run, section, turn_no

# --- the gateway: one hidden tab a page ----------------------------------------------------------------------


class FakeTab:
    """Chrome's browser DevTools socket for one connection: a hidden tab that loads what `site` holds for an
    address ({"title", "nodes"}; `loads` False: its load event never comes; `answers`: seconds the site takes
    to answer, None for never) and answers the page script."""

    def __init__(self, site):
        self.site, self.inbox, self.sent, self.page, self.url = site, asyncio.Queue(), [], None, ""

    async def send(self, text):
        m = json.loads(text)
        self.sent.append(m)
        method, result, events = m["method"], {}, []
        if method == "Target.createTarget":
            result = {"targetId": "T1"}
        elif method == "Target.attachToTarget":
            result = {"sessionId": "S1"}
        elif method == "Page.navigate":
            self.url = m["params"]["url"]
            self.page = self.site.get(self.url)
            result = {"frameId": "F1"}
            if self.page is None:
                result["errorText"] = "net::ERR_NAME_NOT_RESOLVED"
            elif self.page.get("file"):
                result["errorText"] = "net::ERR_ABORTED"
            elif self.page.get("loads", True):
                events = [{"method": "Page.lifecycleEvent", "params": {"name": "networkIdle", "frameId": "F0"}},
                          {"method": "Page.loadEventFired", "params": {}},
                          {"method": "Page.lifecycleEvent", "params": {"name": "networkIdle", "frameId": "F1"}}]
        elif method == "Runtime.evaluate" and "responseStatus" in m["params"]["expression"]:
            result = {"result": {"value": (self.page or {}).get("status", 200)}}
        elif method == "Runtime.evaluate":
            page = self.page or {}
            result = {"result": {"value": {"url": page.get("at") or self.url, "title": page.get("title", ""),
                                           "nodes": page.get("nodes", []), "truncated": page.get("truncated", False)}}}
        def answer():
            self.inbox.put_nowait(json.dumps({"id": m["id"], "result": result}))
            for event in events:
                self.inbox.put_nowait(json.dumps(event))

        late = (self.page or {}).get("answers", 0) if method == "Page.navigate" else 0
        if late:
            asyncio.get_running_loop().call_later(late, answer)
        elif late is not None:
            answer()

    async def recv(self):
        return await self.inbox.get()

    def methods(self):
        return [m["method"] for m in self.sent]


@pytest.fixture
def chrome(monkeypatch):
    state = {"site": {}, "tabs": [], "open": 0, "most": 0}

    async def reach(slot):
        pages.web.ports[slot] = 1
        return "/devtools/browser/x"

    async def keep_unfrozen(slot):
        await asyncio.sleep(3600)

    @contextlib.asynccontextmanager
    async def connect(url, **_):
        tab = FakeTab(state["site"])
        state["tabs"].append(tab)
        state["open"] += 1
        state["most"] = max(state["most"], state["open"])
        try:
            yield tab
        finally:
            state["open"] -= 1

    monkeypatch.setattr(pages.web, "reach", reach)
    monkeypatch.setattr(pages.web, "keep_unfrozen", keep_unfrozen)
    monkeypatch.setattr(pages.websockets, "connect", connect)
    monkeypatch.setattr(pages, "LOAD_SECONDS", 0.05)
    monkeypatch.setattr(pages, "IDLE_SECONDS", 0.05)
    return state


def words(*lines):
    return [{"dom": True, "text": line} for line in lines]


async def test_each_page_is_read_in_a_hidden_tab_of_its_own_and_the_tab_is_closed(chrome):
    chrome["site"] = {
        "https://shop.example/mint": {"title": "Mint candy", "nodes": [
            {"dom": True, "wrole": "heading", "text": "Mint candy"}, *words("$4", "In stock")]},
        "https://shop.example/tea": {"title": "Green tea", "nodes": words("Green tea $7"), "at": "https://shop.example/p/tea"},
    }
    read = await pages.read_all("device-1", ["https://shop.example/mint", "https://shop.example/tea"])
    assert read == [
        {"url": "https://shop.example/mint", "title": "Mint candy", "text": "## Mint candy\n$4\nIn stock"},
        {"url": "https://shop.example/tea", "title": "Green tea", "text": "Green tea $7", "at": "https://shop.example/p/tea"},
    ]
    assert len(chrome["tabs"]) == 2
    for tab in chrome["tabs"]:
        made = tab.sent[0]
        assert made["method"] == "Target.createTarget" and made["params"] == {"url": "about:blank", "background": True, "hidden": True}
        methods = tab.methods()
        # Sized before it loads (a hidden tab has no size of its own), and no file is downloaded to the phone.
        assert methods.index("Emulation.setDeviceMetricsOverride") < methods.index("Page.navigate")
        assert methods.index("Page.setDownloadBehavior") < methods.index("Page.navigate")
        assert methods[-1] == "Target.closeTarget"


async def test_a_page_that_fails_says_why_and_the_others_are_still_read(chrome):
    chrome["site"] = {"https://a.example/": {"title": "A", "nodes": words("Alpha")},
                      "https://a.example/manual.pdf": {"file": True},
                      "https://a.example/empty": {"title": "", "nodes": []},
                      "https://a.example/no-such": {"title": "", "nodes": [], "status": 404},
                      "https://a.example/lost": {"title": "Not found", "nodes": words("Page not found"), "status": 404}}
    read = await pages.read_all("device-1", ["https://gone.example/", "https://a.example/", "https://a.example/manual.pdf",
                                             "https://a.example/empty", "https://a.example/no-such", "https://a.example/lost"])
    assert read[0] == {"url": "https://gone.example/", "error": "it did not load (ERR_NAME_NOT_RESOLVED)"}
    assert read[1]["text"] == "Alpha"
    assert read[2]["error"].startswith("not a web page")
    assert read[3] == {"url": "https://a.example/empty", "error": "the page showed no text", "empty": True}
    assert read[4] == {"url": "https://a.example/no-such", "error": "the site says there is no such page (404)", "empty": True}
    assert read[5] == {"url": "https://a.example/lost", "title": "Not found", "text": "Page not found", "status": 404}


async def test_a_page_whose_load_never_ends_is_read_as_far_as_it_got(chrome):
    chrome["site"] = {"https://slow.example/": {"title": "Slow", "nodes": words("The first part"), "loads": False}}
    [page] = await pages.read_all("device-1", ["https://slow.example/"])
    assert page == {"url": "https://slow.example/", "title": "Slow", "text": "The first part", "loading": True}


async def test_a_page_has_one_wait_for_the_sites_answer_and_its_load_together(chrome, monkeypatch):
    """Each had a wait of its own, so one slow site held a request of four for 20 to 33 s (2026-12-18)."""
    monkeypatch.setattr(pages, "LOAD_SECONDS", 0.5)
    chrome["site"] = {"https://a.example/": {"title": "A", "nodes": words("Alpha")},
                      "https://slow.example/": {"title": "Slow", "nodes": words("The first part"), "loads": False, "answers": 0.3},
                      "https://silent.example/": {"title": "", "nodes": [], "answers": None}}
    began = asyncio.get_running_loop().time()
    read = await pages.read_all("device-1", ["https://slow.example/", "https://a.example/", "https://silent.example/"])
    assert asyncio.get_running_loop().time() - began < 0.5 + 0.3  # not the answer's wait and then the load's
    assert read == [{"url": "https://slow.example/", "title": "Slow", "text": "The first part", "loading": True},
                    {"url": "https://a.example/", "title": "A", "text": "Alpha"},
                    {"url": "https://silent.example/", "error": "it did not load in time"}]


async def test_the_networks_quiet_is_waited_for_only_after_the_load_and_only_the_pages_own(chrome):
    """The blank page a tab starts on goes quiet too, before the page asked for has loaded: that is not the page's."""
    chrome["site"] = {"https://a.example/": {"title": "A", "nodes": words("Alpha")}}
    await pages.read_all("device-1", ["https://a.example/"])
    [tab] = chrome["tabs"]
    assert tab.inbox.empty()  # every event up to the page's own quiet was taken before it was read


async def test_only_a_few_tabs_load_at_once(chrome):
    urls = [f"https://a.example/{n}" for n in range(8)]
    chrome["site"] = {u: {"title": u[-1], "nodes": words(f"Page {u[-1]}")} for u in urls}
    read = await pages.read_all("device-1", urls)
    assert [p["text"] for p in read] == [f"Page {n}" for n in range(8)]  # in the order asked
    assert chrome["most"] <= pages.AT_ONCE and len(chrome["tabs"]) == 8


async def test_only_web_addresses_are_read(chrome, monkeypatch):
    monkeypatch.setattr(pages.core, "require_slot", lambda slot: None)
    for bad in ("intent://scan/#Intent;scheme=zxing;end", "file:///sdcard/a.html", "chrome://settings", "https://"):
        with pytest.raises(HTTPException) as refused:
            await pages.pages("device-1", pages.PagesRequest(urls=[bad]))
        assert refused.value.status_code == 422
    assert chrome["tabs"] == []


async def test_images_of_a_page_not_on_screen_read_as_their_words(chrome):
    chrome["site"] = {"https://a.example/": {"title": "A", "nodes": [
        {"dom": True, "cls": "web:img", "wrole": "img", "b": [0, 100, 400, 400], "desc": "The lake in summer"},
        {"dom": True, "cls": "web:img", "wrole": "img", "b": [0, 500, 300, 700], "file": "trail-map.png"},
        {"dom": True, "text": "Open from March to May."}]}}
    [page] = await pages.read_all("device-1", ["https://a.example/"])
    assert page["text"].splitlines() == ['(image "The lake in summer")', "Open from March to May."]


# --- the phone agent's read_pages --------------------------------------------------------------------------

LISTING = "https://shop.example/s?q=tea"
MINT = "https://shop.example/item/mint-candy-with-a-very-long-name?ref=listing&pos=1"


def link(h, text, href):
    return {"h": h, "dom": True, "virtual": True, "cls": "web:a", "wrole": "link", "text": text, "href": href,
            "f": ["click"], "b": [0, 300 + 80 * int(h[-1]), 900, 360 + 80 * int(h[-1])]}


def listing(*links):
    page = element(5, cls="android.webkit.WebView", webview=True, title="Results", url=LISTING,
                   page={"nodes": 40, "ready": "complete"}, flags=(), c=list(links))
    return snapshot(page, element(1, "Continue"), pkg="com.android.chrome")


def shop(store_phone=None):
    screen = listing(link("cdp:e:1", "Mint candy $4", "/item/mint-candy-with-a-very-long-na…"),
                     link("cdp:e:2", "Green tea $7", "/item/tea"), {"h": "cdp:e:3", "dom": True, "virtual": True, "text": "Sort"})
    phone_ = FakePhone(lambda done: screen)
    phone_.pages = {5: {"ok": True, "title": "Results", "url": LISTING, "nodes": [{"dom": True, "text": "2 results"}]}}
    phone_.links = {"cdp:e:1": {"ok": True, "href": MINT}}
    return phone_


def read(*links):
    return {"tool": "read_pages", "links": [str(x) for x in links]}


async def test_links_are_read_together_beside_the_turns_action_and_arrive_once(store):
    phone_ = shop()
    seen = {}

    def decide(text):
        n = turn_no(text)
        if n == 1:
            mint, tea = number(text, "Mint candy"), number(text, "Green tea")
            seen["mint"] = mint
            return phone(read(mint, f"[{tea}]", "https://blog.example/tea-guide"), click(number(text, "Continue")))
        seen[n] = text
        return phone(log("Mint $4 in stock; tea $7; the guide prefers loose leaf")) if n == 2 else phone(report())

    from fakes import FakeDevices
    devices = FakeDevices(phone_)
    devices.web_pages = {MINT: {"title": "Mint candy", "text": "## Mint candy\n$4\nIn stock"},
                         "https://shop.example/item/tea": {"title": "Green tea", "text": "Green tea $7"},
                         "https://blog.example/tea-guide": {"title": "A guide to tea", "text": "Loose leaf is best."}}
    end, s = await run(store, decide, devices=devices)
    assert end.status == "completed"
    # The whole address is asked of the page when Screen's is cut; one that was not cut is completed from the page's.
    assert devices.pages_read == [[MINT, "https://shop.example/item/tea", "https://blog.example/tea-guide"]]
    assert {"cmd": "click", "h": 1} in s.phone.calls  # the turn's tap ran too
    result = seen[2].split("Last result: ", 1)[1].split("\n\nTurn: ", 1)[0]
    assert last_result(seen[2]).startswith("read_pages(3 pages) -> read 3 pages (below): ")
    assert "tapped" in last_result(seen[2])
    assert f'=== [{seen["mint"]}] Mint candy | {MINT} ===\n## Mint candy\n$4\nIn stock' in result
    assert "=== A guide to tea | https://blog.example/tea-guide ===\nLoose leaf is best." in result
    assert "Loose leaf is best." not in seen[3]  # shown once: what matters is in the log by then
    assert "the guide prefers loose leaf" in seen[3]


async def test_a_turn_that_only_reads_is_a_turn_and_what_is_no_link_says_so(store):
    phone_ = shop()

    def decide(text):
        n = turn_no(text)
        if n == 1:
            return phone(read(number(text, "Continue"), 99, "tea"))
        if n == 2:
            said = last_result(text)
            assert said.startswith("read_pages -> FAILED: ") and "is not a link to a page" in said
            assert "there is no [99] on this Screen" in said and "neither a link's number" in said
            assert "ran nothing on the phone" not in (section(text, "Notices") or "")
            return phone(read(number(text, "Green tea")))
        assert last_result(text).startswith("read_pages(1 page) -> FAILED: NOT READ: ")  # the fake site has no such page
        return phone(report())

    end, s = await run(store, decide, phone=phone_)
    assert end.status == "completed" and len(s.devices.pages_read) == 1


async def test_a_web_page_with_links_offers_read_pages_under_interactions(store):
    one_link = listing(link("cdp:e:1", "Mint candy $4", "/item/mint"))
    screens = {0: shop().current(), 1: one_link}
    phone_ = FakePhone(lambda done: screens[min(done, 1)])
    phone_.pages = {5: {"ok": True, "title": "Results", "url": LISTING, "nodes": [{"dom": True, "text": "2 results"}]}}
    seen = {}

    def decide(text):
        seen[turn_no(text)] = section(text, "Interactions")
        return phone(click(number(text, "Continue"))) if turn_no(text) == 1 else phone(report())

    await run(store, decide, phone=phone_)
    assert "read_pages(links=[" in seen[1]  # two links to choose from
    assert "read_pages" not in seen[2]  # one link: nothing to read together


async def test_an_address_with_nothing_at_it_is_not_loaded_a_second_time(store):
    made_up, real = "https://shop.example/item/made-up", "https://shop.example/item/tea"
    devices = FakeDevices()
    devices.web_pages = {made_up: {"error": "the page showed no text", "empty": True}, real: {"title": "Green tea", "text": "Loose leaf"}}

    def decide(text):
        n = turn_no(text)
        if n == 1:
            return phone(read(made_up))
        if n == 2:
            assert "the page showed no text. Check the address: name a link by its number" in last_result(text)
            return phone(read(made_up, real))
        assert "NOT READ again" in last_result(text) and "read 1 page (below)" in last_result(text)
        return phone(report())

    _end, s = await run(store, decide, phone=shop(), devices=devices)
    assert s.devices.pages_read == [[made_up], [real]]


async def test_a_link_that_leads_to_no_web_page_is_not_read(store):
    screen = listing(link("cdp:e:1", "Write to us", "nullhelp@shop.example"))
    phone_ = FakePhone(lambda done: screen)
    phone_.pages = {5: {"ok": True, "title": "Results", "url": LISTING, "nodes": [{"dom": True, "text": "2 results"}]}}
    phone_.links = {"cdp:e:1": {"ok": True, "href": "mailto:help@shop.example"}}

    def decide(text):
        if turn_no(text) == 1:
            return phone(read(number(text, "Write to us")))
        assert "is not a link to a page" in last_result(text)
        return phone(report())

    end, s = await run(store, decide, phone=phone_)
    assert s.devices.pages_read == []
    asked = [c for c in phone_.calls if c["cmd"] == "link"]
    assert asked and asked[0]["cut"] == "nullhelp@shop.example"  # the page is asked by the address the element showed


async def test_a_cut_address_the_page_cannot_complete_is_opened_instead(store):
    phone_ = shop()
    phone_.links = {"cdp:e:1": {"ok": False, "error": "several links begin with this address and none is where the element is"}}

    def decide(text):
        if turn_no(text) == 1:
            return phone(read(number(text, "Mint candy")))
        assert "could not be read: tap it to open it instead" in last_result(text)
        return phone(report())

    end, s = await run(store, decide, phone=phone_)
    assert s.devices.pages_read == []


async def test_a_gateway_that_cannot_read_is_a_failed_result_not_the_sessions_end(store):
    from fakes import FakeDevices
    devices = FakeDevices(shop())
    devices.pages_error = DeviceError("The pages could not be read: Chrome could not be started on the phone.")

    def decide(text):
        if turn_no(text) == 1:
            return phone(read("https://a.example/"))
        assert "FAILED: The pages could not be read" in last_result(text)
        return phone(report(status="failed", summary="Chrome is down."))

    end, _ = await run(store, decide, devices=devices)
    assert end.status == "failed"


async def test_a_report_cannot_share_a_turn_with_a_read(store):
    def decide(text):
        if turn_no(text) == 1:
            return phone(read("https://a.example/"), report())
        assert "must be the only call of its turn" in last_result(text)
        return phone(report())

    end, s = await run(store, decide, phone=shop())
    assert end.status == "completed" and s.devices.pages_read == []


def test_the_pages_of_a_turn_share_its_room_and_a_long_one_is_cut_at_a_line():
    assert shares([100, 5000, 9000], 6000) == [100, 2950, 2950]  # the short one whole, the rest split
    assert shares([10, 20], 6000) == [10, 20]
    assert cut_at_line("one\ntwo\nthree", 9) == ("one\ntwo", 6)
    assert cut_at_line("short", 9) == ("short", 0)
    assert describe_call({"name": "read_pages", "arguments": {"links": ["3", "4"]}}) == "Reading 2 pages at once"


async def test_a_page_named_again_is_given_again_from_memory(store):
    """Its text is in the agent's state for one turn; the web is not asked again for what was read minutes ago."""
    from fakes import FakeDevices
    guide = "https://blog.example/tea-guide"
    devices = FakeDevices(shop())
    devices.web_pages = {guide: {"title": "A guide to tea", "text": "Loose leaf is best."}}
    seen = {}

    def decide(text):
        n = turn_no(text)
        seen[n] = text
        return phone(read(guide)) if n < 3 else phone(report())

    end, s = await run(store, decide, devices=devices)
    assert end.status == "completed" and devices.pages_read == [[guide]]
    assert "Loose leaf is best." in seen[2] and "Loose leaf is best." in seen[3]
