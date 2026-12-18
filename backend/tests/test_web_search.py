"""The gateway's Google search for look_up: a hidden tab in the phone's Chrome, never on screen."""

import asyncio
import contextlib
import json

import pytest
from app.gateway import web


def test_prepare_says_whether_chrome_runs():
    assert web.chrome_running("pid=9211\n") is True
    assert web.chrome_running("pid=\n") is False
    # A Chrome that a push message started runs without its browser: no DevTools socket to ask.
    assert web.browser_listening("pid=9211\nsocket=up\n") is True
    assert web.browser_listening("pid=9211\nsocket=none\n") is False


def test_found_lines_put_the_overview_and_answer_before_the_results():
    answer = {
        "overview": "Rayleigh scattering makes the sky blue.",
        "answer": None,
        "results": [
            {"title": "Why Is the Sky Blue?", "source": "NASA Space Place", "url": "https://spaceplace.nasa.gov/blue-sky/",
             "snippet": "Blue light is scattered more."},
            {"title": "Sky", "source": "Wikipedia", "url": "https://en.wikipedia.org/wiki/Sky", "snippet": ""},
        ],
    }
    assert web.found_lines(answer) == (
        "Overview Rayleigh scattering makes the sky blue.\n"
        'Result "Why Is the Sky Blue?" NASA Space Place · https://spaceplace.nasa.gov/blue-sky/ · Blue light is scattered more.\n'
        'Result "Sky" Wikipedia · https://en.wikipedia.org/wiki/Sky'
    )
    assert web.found_lines({"overview": None, "answer": "3:26 pm Tuesday", "results": []}) == "Answer 3:26 pm Tuesday"


class FakeChrome:
    """Chrome's browser DevTools socket: a hidden tab that loads google.com on the second look."""

    def __init__(self, answers, fail_reader=False):
        self.answers, self.fail_reader = answers, fail_reader
        self.navigated = []
        self.sent, self.replies, self.looks = [], [], 0

    async def send(self, text):
        m = json.loads(text)
        self.sent.append(m)
        method, result = m["method"], {}
        if method == "Target.createTarget":
            result = {"targetId": "T1"}
        elif method == "Target.attachToTarget":
            result = {"sessionId": "S1"}
        elif method == "Runtime.evaluate" and m["params"]["expression"].startswith("location.host"):
            self.looks += 1
            result = {"result": {"value": "www.google.com complete" if self.looks > 1 else " complete"}}
        elif method == "Page.navigate":
            self.navigated.append(m["params"]["url"])
        elif method == "Runtime.evaluate" and "#rso" in m["params"]["expression"] and "=>" not in m["params"]["expression"]:
            result = {"result": {"value": True}}
        elif method == "Runtime.evaluate" and m["params"]["expression"].endswith(", true)"):  # the page as shown
            value = [{"overview": None, "answer": "Now 21° Cloudy · 60% rain at 2 pm", "results": [], "drawn": False}]
            result = {"result": {"value": value}}
        elif method == "Runtime.evaluate":
            result = ({"exceptionDetails": {"text": "Uncaught TypeError"}} if self.fail_reader
                      else {"result": {"value": self.answers}})
        self.replies.append(json.dumps({"id": m["id"], "result": result}))

    async def recv(self):
        return self.replies.pop(0)

    def methods(self):
        return [m["method"] for m in self.sent]


@pytest.fixture
def chrome(monkeypatch):
    state = {"prepare": ["pid=9211\nsocket=up\n"], "start": "started", "silent": 0, "chrome": None, "commands": []}

    async def adb(slot, *args, timeout=25, include_stderr=False):
        state["commands"].append(args)
        if args[1] == web.BROWSER_UP:
            return state["start"].encode()
        said = state["prepare"]  # one answer per ask, the last one from then on
        return (said.pop(0) if len(said) > 1 else said[0]).encode()

    async def browser_path(slot):
        if state["silent"]:
            state["silent"] -= 1
            raise web.WebUnavailable("Chrome's DevTools socket did not answer")
        web.ports[slot] = 1
        return "/devtools/browser/x"

    @contextlib.asynccontextmanager
    async def connect(url, **_):
        yield state["chrome"]

    monkeypatch.setattr(web.core, "adb", adb)
    monkeypatch.setattr(web, "browser_path", browser_path)
    monkeypatch.setattr(web.websockets, "connect", connect)
    monkeypatch.setattr(web, "refused", {})
    return state


async def test_each_look_up_opens_a_hidden_tab_and_closes_it(chrome):
    chrome["chrome"] = fake = FakeChrome([
        {"overview": "Rayleigh scattering.", "answer": None, "results": []},
        {"error": "Google asked to prove this is not a robot"},
    ])
    answers = await web.google("device-1", ["sky blue", "fridge"])
    assert answers == [{"query": "sky blue", "found": "Overview Rayleigh scattering."},
                       {"query": "fridge", "error": "Google asked to prove this is not a robot"}]
    create = next(m for m in fake.sent if m["method"] == "Target.createTarget")
    assert create["params"]["hidden"] is True and create["params"]["background"] is True
    assert fake.methods()[-1] == "Target.closeTarget"
    # Chrome is unfrozen and let through Doze before DevTools is asked anything
    assert "am unfreeze" in chrome["commands"][0][1] and "tempwhitelist" in chrome["commands"][0][1]


class Checks(FakeChrome):
    """Google's JavaScript check for every fetched page; a results page loaded in a tab of its own has its results on
    the second look."""

    def __init__(self, answers, never=()):
        super().__init__(answers)
        self.tabs, self.seen, self.reads, self.never = {}, {}, {}, never

    async def send(self, text):
        m = json.loads(text)
        session, asked = m.get("sessionId", ""), m["params"].get("expression", "")
        if m["method"] == "Target.createTarget" and "/search?" in m["params"]["url"]:
            target = f"page{len(self.tabs)}"
            self.tabs[target] = m["params"]
            result = {"targetId": target}
        elif m["method"] == "Target.attachToTarget" and m["params"]["targetId"] in self.tabs:
            result = {"sessionId": m["params"]["targetId"]}
        elif session in self.tabs and asked.endswith("document.readyState"):
            self.seen[session] = self.seen.get(session, 0) + 1
            there = self.seen[session] > 1 and not any(word in self.tabs[session]["url"] for word in self.never)
            result = {"result": {"value": "interactive" if there else None}}
        elif session in self.tabs:
            words = self.tabs[session]["url"].split("q=")[1]
            # Its overview is there before its results are: read on the first look, only half of it would be.
            page = {"overview": f"About {words}.", "answer": None, "results": []}
            self.reads[session] = self.reads.get(session, 0) + 1
            if self.reads[session] > 1:
                page["results"] = [{"title": words, "source": "Example", "url": f"https://example.com/{words}", "snippet": ""}]
            result = {"result": {"value": [page]}}
        else:
            return await super().send(text)
        self.sent.append(m)
        self.replies.append(json.dumps({"id": m["id"], "result": result}))


async def test_google_s_javascript_check_is_passed_by_loading_those_results_pages(chrome):
    chrome["chrome"] = fake = Checks([{"overview": None, "answer": "3:26 pm", "results": []}, {"check": True}, {"check": True}])
    assert await web.google("device-1", ["time in new york", "dishwasher not draining", "sky blue"]) == [
        {"query": "time in new york", "found": "Answer 3:26 pm"},
        {"query": "dishwasher not draining", "found": "Overview About dishwasher+not+draining.\n"
         'Result "dishwasher+not+draining" Example · https://example.com/dishwasher+not+draining'},
        {"query": "sky blue", "found": 'Overview About sky+blue.\nResult "sky+blue" Example · https://example.com/sky+blue'}]
    # Only the checked ones, hidden as ever, each in a tab that is closed again; and nothing is fetched twice.
    assert [tab["url"] for tab in fake.tabs.values()] == [
        "https://www.google.com/search?q=dishwasher+not+draining", "https://www.google.com/search?q=sky+blue"]
    assert all(tab["hidden"] and tab["background"] for tab in fake.tabs.values()) and not fake.navigated
    closed = [m["params"]["targetId"] for m in fake.sent if m["method"] == "Target.closeTarget"]
    assert sorted(closed) == ["T1", "page0", "page1"]
    assert sum('["' in m["params"].get("expression", "") for m in fake.sent if m["method"] == "Runtime.evaluate") == 1


async def test_a_results_page_that_never_comes_costs_only_its_own_query(chrome, monkeypatch):
    monkeypatch.setattr(web, "PAGES_SECONDS", 0.3)
    chrome["chrome"] = fake = Checks([{"check": True}] * 4, never=("fridge",))
    answers = await web.google("device-1", ["sky blue", "fridge", "oven", "kettle"])
    assert [a.get("found", a.get("error")).splitlines()[0] for a in answers] == [
        "Overview About sky+blue.", "Google's JavaScript check did not pass", "Overview About oven.", "Overview About kettle."]
    # Three pages at a time: the fourth is opened once those are closed.
    order = [m["params"].get("targetId", "open") for m in fake.sent
             if m["method"] == "Target.closeTarget" or (m["method"] == "Target.createTarget" and "/search?" in m["params"]["url"])]
    assert order == ["open", "open", "open", "page0", "page1", "page2", "open", "page3", "T1"]


async def test_google_that_refuses_every_query_is_left_alone_longer_each_time(chrome, monkeypatch):
    monkeypatch.setattr(web, "PAGES_SECONDS", 0.2)
    clock = [1000.0]
    now = web.time.monotonic
    monkeypatch.setattr(web.time, "monotonic", lambda: now() + clock[0])
    queries = ["sky blue", "fridge", "oven", "kettle"]
    chrome["chrome"] = fake = Checks([{"check": True}] * 4, never=("sky", "fridge", "oven", "kettle"))
    with pytest.raises(web.WebUnavailable, match="left alone for 2 minutes") as refused:
        await web.google("device-1", queries)
    assert not refused.value.again  # not made again at once
    # The fourth page was not waited for: none of the first three came.
    assert sum("/search?" in m["params"].get("url", "") for m in fake.sent) == 3
    sent = len(fake.sent)
    with pytest.raises(web.WebUnavailable, match="another 2 minutes"):
        await web.google("device-1", ["iron"])
    assert len(fake.sent) == sent  # nothing was asked of Chrome
    clock[0] += 121
    chrome["chrome"] = FakeChrome([{"error": "Google asked to prove this is not a robot", "refused": True}])
    with pytest.raises(web.WebUnavailable, match="left alone for 4 minutes"):
        await web.google("device-1", ["iron"])
    clock[0] += 241
    chrome["chrome"] = FakeChrome([{"overview": "Rayleigh.", "answer": None, "results": []}])
    assert await web.google("device-1", ["sky blue"]) == [{"query": "sky blue", "found": "Overview Rayleigh."}]
    assert not web.refused


async def test_the_hidden_tab_is_closed_when_the_reader_fails(chrome):
    chrome["chrome"] = fake = FakeChrome([], fail_reader=True)
    with pytest.raises(web.WebUnavailable, match="page script failed"):
        await web.google("device-1", ["sky blue"])
    assert fake.methods()[-1] == "Target.closeTarget"


def asked(chrome, script):
    return sum(1 for args in chrome["commands"] if args[1] == script)


async def test_a_chrome_that_is_not_running_is_started_and_then_searched(chrome):
    """Android stopped Chrome, or a push message started it without its browser: it is started, not given up on."""
    for stopped in ("pid=\nsocket=none\n", "pid=9211\nsocket=none\n"):
        chrome["commands"].clear()
        chrome["prepare"] = [stopped, "pid=9300\nsocket=up\n"]
        chrome["chrome"] = FakeChrome([{"overview": "Rayleigh.", "answer": None, "results": []}])
        assert await web.google("device-1", ["sky blue"]) == [{"query": "sky blue", "found": "Overview Rayleigh."}]
        assert [args[1] for args in chrome["commands"]] == [web.PREPARE, web.BROWSER_UP, web.PREPARE]
    # What was in front of the phone is put back in front, whatever it was: a task may be in another app.
    assert "am task focus $front" in web.BROWSER_UP and "topResumedActivity" in web.BROWSER_UP


async def test_a_chrome_that_cannot_be_started_is_reported(chrome):
    chrome["prepare"] = ["pid=\nsocket=none\n"]
    chrome["start"] = "failed"
    with pytest.raises(web.WebUnavailable, match="could not be started"):
        await web.google("device-1", ["sky blue"])
    chrome["start"] = "started"  # it said it started and still does not run: once, not for ever
    with pytest.raises(web.WebUnavailable, match="could not be started"):
        await web.google("device-1", ["sky blue"])
    assert asked(chrome, web.BROWSER_UP) == 2


async def test_a_chrome_that_does_not_answer_yet_is_unfrozen_and_asked_again(chrome, monkeypatch):
    """After a long sleep Chrome is frozen and its memory is on this computer's disk: silent for seconds, then there."""
    chrome["silent"] = 3
    chrome["chrome"] = FakeChrome([{"overview": "Rayleigh.", "answer": None, "results": []}])
    assert await web.google("device-1", ["sky blue"]) == [{"query": "sky blue", "found": "Overview Rayleigh."}]
    assert asked(chrome, web.PREPARE) == 4 and not asked(chrome, web.BROWSER_UP)  # unfrozen before each ask
    # Only so long: a Chrome that never answers is reported, with how long it was waited for.
    monkeypatch.setattr(web, "READY_SECONDS", 0)
    chrome["silent"] = 99
    with pytest.raises(web.WebUnavailable, match="did not answer in 0 s"):
        await web.google("device-1", ["sky blue"])


async def test_chrome_is_kept_unfrozen_for_as_long_as_its_connection_is_used(chrome, monkeypatch):
    monkeypatch.setattr(web, "UNFREEZE_EVERY", 0.01)
    async with web.browser("device-1"):
        await asyncio.sleep(0.08)
        during = asked(chrome, web.PREPARE)
    assert during >= 3  # Android freezes a cached Chrome again ten seconds after each unfreeze
    await asyncio.sleep(0.05)
    assert asked(chrome, web.PREPARE) <= during + 1  # and no longer once the connection is closed


async def test_a_query_whose_fetch_failed_outright_is_fetched_once_more(chrome):
    """Chrome was cut off the network under one fetch (the phone coming out of a long sleep): that query again."""
    class CutOff(FakeChrome):
        async def send(self, text):
            await super().send(text)
            if "=>" in json.loads(text).get("params", {}).get("expression", ""):
                self.answers = [{"overview": "Clogged filter.", "answer": None, "results": []}]  # from then on

    chrome["chrome"] = fake = CutOff([{"overview": "Rayleigh.", "answer": None, "results": []},
                                     {"error": "Failed to fetch", "failed": True}])
    assert await web.google("device-1", ["sky blue", "dishwasher not draining"]) == [
        {"query": "sky blue", "found": "Overview Rayleigh."},
        {"query": "dishwasher not draining", "found": "Overview Clogged filter."}]
    reads = [m["params"]["expression"] for m in fake.sent if m["method"] == "Runtime.evaluate" and "=>" in m["params"]["expression"]]
    assert len(reads) == 2 and '["dishwasher not draining"]' in reads[1]  # only the one that failed
    # What Google itself answered (a robot check, an error page) is an answer: not fetched again.
    chrome["chrome"] = fake = FakeChrome([{"error": "Google asked to prove this is not a robot"}])
    assert (await web.google("device-1", ["fridge"]))[0]["error"].startswith("Google asked")
    assert sum("=>" in m["params"].get("expression", "") for m in fake.sent if m["method"] == "Runtime.evaluate") == 1


async def test_a_search_that_chrome_dropped_is_made_again(monkeypatch):
    tries = []

    def search(*failures):
        left = list(failures)

        async def run():
            tries.append(1)
            if left:
                raise left.pop(0)
            return ["answers"]
        return run

    # Its connection broke, it went silent, a page did not load on the first connection out of Doze: again.
    dropped = (TimeoutError(), ConnectionResetError(), web.WebUnavailable("google.com did not load", again=True))
    assert await web.searched("device-1", "Google's search", search(*dropped), 5) == ["answers"] and len(tries) == 4
    # A refusal is an answer: not asked again.
    tries.clear()
    with pytest.raises(web.WebUnavailable, match="Not allowed"):
        await web.searched("device-1", "Google's search", search(web.WebUnavailable("Chrome refused: Not allowed")), 5)
    assert len(tries) == 1
    # Nor one that was dropped long after it began: the look-up has waited enough.
    tries.clear()
    monkeypatch.setattr(web, "AGAIN_WITHIN", -1)
    with pytest.raises(TimeoutError):
        await web.searched("device-1", "Google's search", search(TimeoutError()), 5)
    assert len(tries) == 1


async def test_a_card_google_draws_by_script_is_read_from_the_page_as_shown(chrome):
    chrome["chrome"] = fake = FakeChrome([
        {"overview": None, "answer": None, "results": [], "drawn": True},
        {"overview": "Rayleigh.", "answer": None, "results": [], "drawn": False},
    ])
    answers = await web.google("device-1", ["will it rain tomorrow", "sky blue"])
    assert fake.navigated == ["https://www.google.com/search?q=will+it+rain+tomorrow"]  # only the drawn card's query
    assert answers == [{"query": "will it rain tomorrow", "found": "Answer Now 21° Cloudy · 60% rain at 2 pm"},
                       {"query": "sky blue", "found": "Overview Rayleigh."}]


async def test_a_chrome_with_no_tab_loaded_gets_a_new_tab_page_and_is_asked_again(chrome):
    """Chrome refuses a hidden tab while it has no tab loaded: one plain tab, in the background, and it makes them."""
    class NoTab(FakeChrome):
        plain = 0

        async def send(self, text):
            m = json.loads(text)
            if m["method"] == "Target.createTarget" and not m["params"].get("hidden"):
                self.plain += 1
            if m["method"] == "Target.createTarget" and m["params"].get("hidden") and not self.plain:
                self.sent.append(m)
                self.replies.append(json.dumps({"id": m["id"], "error": {
                    "code": -32000, "message": "Hidden target can be created only when remote debugging is enabled"}}))
                return
            await super().send(text)

    chrome["chrome"] = fake = NoTab([{"overview": "Rayleigh scattering.", "answer": None, "results": []}])
    assert await web.google("device-1", ["sky blue"]) == [{"query": "sky blue", "found": "Overview Rayleigh scattering."}]
    made = [m["params"] for m in fake.sent if m["method"] == "Target.createTarget"]
    assert [p.get("hidden", False) for p in made] == [True, True, False, True]
    assert made[2] == {"url": web.NEW_TAB, "background": True} and fake.plain == 1


async def test_another_refusal_of_the_hidden_tab_is_reported_as_it_is(chrome):
    class Refuses(FakeChrome):
        async def send(self, text):
            m = json.loads(text)
            self.sent.append(m)
            self.replies.append(json.dumps({"id": m["id"], "error": {"code": -32000, "message": "Not allowed"}}))

    chrome["chrome"] = fake = Refuses([])
    with pytest.raises(web.WebUnavailable, match="Not allowed"):
        await web.google("device-1", ["sky blue"])
    assert len(fake.sent) == 1
