"""The gateway's reading of the user's own browsing for look_up: what they searched for and the pages they went to
on their other devices, as Chrome keeps it on the phone. Only what has a query's words, never penrose's own. Chrome
on the phone syncs first: left alone in the background, it has nothing newer than its last time on screen."""

import asyncio
import contextlib
import json
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from app.config import settings
from app.gateway import app_data, core, history, web

LAPTOP, TEST_PHONE = "laptop-sync-id-0123456789", "testphone-sync-id-012345"
NOON_20_NOV = datetime(2026, 11, 20, 12, tzinfo=timezone.utc).timestamp()


def at(days_ago, hours=0):
    """Chrome's time for `days_ago` days (and `hours`) before noon on 20 November 2026, UTC."""
    return int((NOON_20_NOV - days_ago * 86400 - hours * 3600 + history.CHROME_EPOCH) * 1_000_000)


class Chrome:
    """A History database as Chrome keeps it, and the gateway's read-only runner over it."""

    def __init__(self, tmp_path):
        self.copy = SimpleNamespace(path=lambda part: tmp_path / part, work_stamp=None)
        self.db = sqlite3.connect(tmp_path / "main.db")
        self.db.executescript("""
            CREATE TABLE urls(id INTEGER PRIMARY KEY, url TEXT, title TEXT);
            CREATE TABLE visits(id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER, originator_cache_guid TEXT);
            CREATE TABLE keyword_search_terms(keyword_id INTEGER, url_id INTEGER, term TEXT, normalized_term TEXT);""")
        self.reads = 0

    def visit(self, url, title, *times, device=LAPTOP, searched=None):
        page = self.db.execute("INSERT INTO urls(url, title) VALUES (?,?)", (url, title)).lastrowid
        self.db.executemany("INSERT INTO visits(url, visit_time, originator_cache_guid) VALUES (?,?,?)",
                            [(page, when, device) for when in times])
        if searched:
            self.db.execute("INSERT INTO keyword_search_terms VALUES (2,?,?,?)", (page, searched, searched.lower()))
        self.db.commit()

    async def query(self, slot, body):
        assert (body.package, body.folder, body.file) == ("com.android.chrome", "app_chrome/Default", "History")
        self.reads += 1
        results = await asyncio.to_thread(app_data.run_queries, self.copy, str(self.reads), body.queries)
        return {"ok": True, "file": "History", "stamp": str(self.reads), "utc_offset": "-0600", "results": results}


@pytest.fixture
def chrome(tmp_path, monkeypatch):
    chrome = Chrome(tmp_path)
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(app_data, "query", chrome.query)

    async def preferences(slot, script, timeout=25):
        return '"cache_guid":"this-phone-sync-id-01234"\n'

    monkeypatch.setattr(app_data, "sh", preferences)
    monkeypatch.setattr(history, "recorded", set())
    monkeypatch.setattr(history, "syncing", {})
    monkeypatch.setattr(history, "showed", {})
    monkeypatch.setattr(history, "unsynced", {})
    monkeypatch.setattr(history.watch, "ready", lambda slot: False)  # no phone to sync here: `syncs` below has one
    return chrome


async def found(queries):
    return {r["query"]: r["found"].splitlines() for r in await history.history("device-1", queries)}


async def test_a_query_gets_the_searches_and_the_sites_that_have_its_words(chrome):
    chrome.visit("https://www.google.com/search?q=noise+cancelling+headphones", "noise cancelling headphones - Google Search",
                 at(24), at(24, 1), at(30), searched="Noise Cancelling Headphones")
    chrome.visit("https://www.amazon.com/dp/B0SONY?ref=sr_1_3", "Sony WH-1000XM6 Headphones", at(6), at(6, 2), at(9), at(12))
    chrome.visit("https://www.amazon.com/dp/B0BOSE", "Bose QuietComfort Headphones", at(6))
    chrome.visit("https://www.crutchfield.com/c/headphones", "Headphones | Crutchfield", at(40))
    chrome.visit("https://www.amazon.com/dp/B0KETTLE", "Fellow Stagg Kettle", at(2))  # another thing: not its words
    lines = (await found(["headphones"]))["headphones"]
    assert lines == [
        "searched 27 Oct · x3 · noise cancelling headphones",  # as typed, when last (the phone's own time zone), how often
        # The site returned to on most days first; its pages by the days they were opened on, each with its last.
        # Each page with its address, to open it by.
        "amazon.com · 5 visits on 3 days: Sony WH-1000XM6 Headphones (14 Nov) https://www.amazon.com/dp/B0SONY?ref=sr_1_3; "
        "Bose QuietComfort Headphones (14 Nov) https://www.amazon.com/dp/B0BOSE",
        # a title's own "|" is not the line's
        "crutchfield.com · 1 visit on 1 day: Headphones - Crutchfield (11 Oct) https://www.crutchfield.com/c/headphones",
    ]
    assert (await found(["sony kettle"]))["sony kettle"] == []  # every word, on one page


async def test_penroses_own_browsing_is_left_out(chrome):
    chrome.visit("https://www.amazon.com/dp/B0A", "Sennheiser HD 560S headphones", at(3))
    chrome.visit("https://www.amazon.com/dp/B0B", "Sony WH-1000XM5 headphones", at(1), device="")  # browsed on this phone
    chrome.visit("https://www.amazon.com/dp/B0C", "Bose QC45 headphones", at(1), device=TEST_PHONE)
    chrome.visit("https://www.google.com/search?q=x", "site:amazon.com headphones under 200 - Google Search", at(1),
                 device=TEST_PHONE, searched="site:amazon.com headphones under 200")
    chrome.visit("https://www.amazon.com/dp/B0D", "Beats Studio headphones", at(1), device="this-phone-sync-id-01234")
    # Another penrose phone on the same account, known to this computer: added by hand, or by that phone itself.
    history.own_file().parent.mkdir(parents=True)
    history.own_file().write_text(json.dumps({TEST_PHONE: {"phone": "an old test phone", "added": 1}}))
    assert (await found(["headphones"]))["headphones"] == [
        "amazon.com · 1 visit on 1 day: Sennheiser HD 560S headphones (17 Nov) https://www.amazon.com/dp/B0A"]
    # This phone's own sync id is recorded the first time it is searched, for penrose's other phones to leave out.
    assert set(history.own_ids()) == {TEST_PHONE, "this-phone-sync-id-01234"}
    assert history.own_ids()["this-phone-sync-id-01234"]["phone"] == core.slots.get("device-1", "device-1")


async def test_pages_that_say_nothing_about_an_interest_are_left_out(chrome, monkeypatch):
    monkeypatch.setattr(settings, "companion_origin", "https://relay-companion.example.workers.dev")
    chrome.visit("https://accounts.google.com/v3/signin?x=1", "Sign in - Google Accounts camera", at(1))
    chrome.visit("https://www.bestbuy.com/login?next=/camera", "Sign In to Best Buy camera", at(1))
    chrome.visit("https://www.google.com/search?q=camera", "camera - Google Search", at(1))
    chrome.visit("http://192.168.1.1/cgi-bin/camera", "Router camera settings", at(1))
    chrome.visit("http://localhost:8000/camera", "camera dev page", at(1))
    chrome.visit("https://relay-companion.example.workers.dev/chat/1", "penrose camera chat", at(1))
    chrome.visit("https://www.bhphotovideo.com/c/product/1", "", at(1))  # a redirect: no title
    chrome.visit("https://example.com/list?sort=camera", "Wish list", at(1))  # the word is only in the address
    chrome.visit("https://www.bhphotovideo.com/c/product/2?utm=a", "(3) Fujifilm X100VI Camera", at(1))
    chrome.visit("https://www.bhphotovideo.com/c/product/2?utm=b", "Fujifilm X100VI Camera", at(2))  # the same page
    assert (await found(["camera"]))["camera"] == [
        "bhphotovideo.com · 2 visits on 2 days: Fujifilm X100VI Camera (19 Nov) https://www.bhphotovideo.com/c/product/2?utm=a"]
    assert (await found(["bhphotovideo"]))["bhphotovideo"][0].startswith("bhphotovideo.com · 2 visits")  # a site by its name


async def test_a_page_is_found_by_the_words_in_the_path_of_its_address(chrome):
    """A page behind a site's waiting screen is titled "Just a moment...": only its address says what it is."""
    story = "https://www.dailyharbor.example.com/news/harbor-bridge-reopens-after-two-years/"
    chrome.visit(story + "?__cf_chl_tk=" + "x" * 90, "Just a moment...", at(0))
    chrome.visit(story, "Just a moment...", at(0, 1))
    chrome.visit("https://www.dailyharbor.example.com/weather?near=harbor+bridge", "Weather today", at(0))  # a query string says nothing
    assert (await found(["harbor bridge"]))["harbor bridge"] == [
        # One page, under its address without the tracking.
        f"dailyharbor.example.com · 2 visits on 1 day: Just a moment... (20 Nov) {story}"]
    assert history.path_words("https://shop.example.com/dp/B0STAGG9/fellow-stagg-kettle?ref=sr_1_3") == "stagg fellow stagg kettle"
    # A long address is given without its query string; a short one whole (a video's id is in it).
    assert history.address(story + "?__cf_chl_tk=" + "x" * 90) == story
    assert history.address("https://www.youtube.com/watch?v=abc123") == "https://www.youtube.com/watch?v=abc123"


async def test_a_look_up_gets_thirty_lines_shared_by_its_queries_and_each_thing_once(chrome):
    for n in range(40):
        chrome.visit(f"https://www.google.com/search?q=keyboard+{n}", "Google Search", at(n), searched=f"keyboard switch {n}")
    for site in range(12):
        for page in range(4):
            chrome.visit(f"https://shop{site}.example.com/p/{page}", f"Keyboard {site}-{page}", *[at(d) for d in range(site + page + 1)])
    one = (await found(["keyboard"]))["keyboard"]
    assert len(one) == history.LINES == 30
    assert sum(line.startswith("searched") for line in one) == 10  # a third for the searches, the newest
    assert one[0] == "searched 20 Nov · keyboard switch 0"
    sites = [line for line in one if not line.startswith("searched")]
    # Every site's first line before any site's second: the most returned-to first, each with its three top pages.
    assert sites[0] == ("shop11.example.com · 54 visits on 15 days: Keyboard 11-3 (20 Nov) https://shop11.example.com/p/3; "
                        "Keyboard 11-2 (20 Nov) https://shop11.example.com/p/2; Keyboard 11-1 (20 Nov) https://shop11.example.com/p/1")
    assert [line.split(" ")[0] for line in sites[:12]] == [f"shop{n}.example.com" for n in range(11, -1, -1)]
    assert sites[12] == "shop11.example.com, more: Keyboard 11-0 (20 Nov) https://shop11.example.com/p/0"
    # Two queries share the thirty, and what the first listed is not listed again under the second.
    both = await found(["keyboard", "keyboard switch"])
    assert len(both["keyboard"]) == 15 and len(both["keyboard switch"]) == 15
    assert not set(both["keyboard"]) & set(both["keyboard switch"])
    assert all(line.startswith("searched") for line in both["keyboard switch"])  # no page is titled "switch"
    assert chrome.reads == 2  # one read of Chrome's database per look-up, whatever its queries


async def test_the_lines_a_query_does_not_use_go_to_one_that_has_more(chrome):
    for site in range(40):
        chrome.visit(f"https://shop{site}.example.com/p", f"Standing desk {site}", at(site))
    chrome.visit("https://www.ikea.com/p/1", "Desk lamp", at(1))
    both = await found(["lamp", "standing desk", "nothing of the kind"])
    assert both["lamp"] == ["ikea.com · 1 visit on 1 day: Desk lamp (19 Nov) https://www.ikea.com/p/1"]
    assert both["nothing of the kind"] == []
    assert len(both["standing desk"]) == 29  # its own ten, and the nineteen the other two left


async def test_one_product_a_store_titles_several_ways_is_one_page(chrome):
    chrome.visit("https://www.amazon.com/dp/B0A?th=1", "Amazon.com: Keychron Q1 Max Wireless Custom Mechanical Keyboard, QMK/VIA", at(1))
    chrome.visit("https://www.amazon.com/dp/B0A?th=2", "Amazon.com : Keychron Q1 Max Wireless Custom Mechanical Keyboard, QMK/VIA "
                 "Programmable, Hot-swappable Gateron Jupiter Switch", at(2))
    chrome.visit("https://www.amazon.com/s?k=keychron", "Amazon.com : keychron keyboard", at(2))
    assert (await found(["keychron"]))["keychron"] == [
        # The site's name is on the line already; a longer title is cut at a word and says so.
        "amazon.com · 3 visits on 2 days: Keychron Q1 Max Wireless Custom Mechanical Keyboard, QMK/VIA (19 Nov) "
        "https://www.amazon.com/dp/B0A?th=1; keychron keyboard (18 Nov) https://www.amazon.com/s?k=keychron"]
    assert history.shown("Keychron Q1 Max Wireless Custom Mechanical Keyboard, QMK/VIA Programmable, Hot-swappable") == (
        "Keychron Q1 Max Wireless Custom Mechanical Keyboard, QMK/VIA…")


async def test_a_history_chrome_cannot_answer_says_so_and_no_words_is_no_search(chrome):
    assert await history.history("device-1", ["?"]) == [{"query": "?", "found": ""}] and chrome.reads == 0
    chrome.db.execute("DROP TABLE keyword_search_terms")
    chrome.db.commit()
    [answer] = await history.history("device-1", ["camera"])
    assert answer["query"] == "camera" and "could not be read" in answer["error"]


def test_a_database_outside_the_databases_folder_and_one_with_a_journal(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    chrome = app_data.Copy("device-1", "com.android.chrome", "History", "app_chrome/Default")
    assert chrome.remote == "/data/data/com.android.chrome/app_chrome/Default/History"
    teams = app_data.Copy("device-1", "com.microsoft.teams", "SkypeTeams.db")
    assert teams.remote == "/data/data/com.microsoft.teams/databases/SkypeTeams.db" and chrome.dir != teams.dir
    assert chrome.dir.name != app_data.Copy("device-1", "com.android.chrome", "Web.db").dir.name  # their copies apart
    # Two databases of one app, read in the same turn, each keep their own copy.
    assert app_data.Copy("device-1", "com.whatsapp", "msgstore.db").dir != app_data.Copy("device-1", "com.whatsapp", "wa.db").dir
    assert app_data.SAFE_FOLDER.fullmatch("app_chrome/Default") and not app_data.SAFE_FOLDER.fullmatch("../shared_prefs")
    assert not app_data.SAFE_FOLDER.fullmatch("/data/system") and not app_data.SAFE_FOLDER.fullmatch("a/../../b")
    # The stamp of a database with a write-ahead log reads as before; a journal's is added to it.
    assert app_data.stamp_of("10|a", {"-wal": "5|b", "-journal": ""}) == "10|a#5|b"
    assert app_data.stamp_of("10|a", {"-wal": "", "-journal": "8|c"}) == "10|a##8|c"
    # The journal goes into the working copy beside the main file, as the WAL does.
    sqlite3.connect(chrome.path("main.db")).executescript("CREATE TABLE t(x); INSERT INTO t VALUES (1);")
    chrome.path("main.db-journal").write_bytes(b"\0" * 512)  # as Chrome leaves it between writes: an emptied header
    assert app_data.run_queries(chrome, "1", {"t": ["SELECT x FROM t", []]})["t"]["rows"] == [[1]]
    assert chrome.path("work.db").exists()


# --- Chrome's history brought up to date ---------------------------------------------------------------------------


class SyncPage:
    """Chrome's end of a hidden tab on chrome://sync-internals: its sync state, and what it says once asked to sync
    (`answers`: what SYNC_DONE reads at each look, the last one from then on)."""

    def __init__(self, state="Active", answers=(-1, 3)):
        self.state, self.answers = state, list(answers)
        self.sent, self.replies = [], []

    async def send(self, text):
        m = json.loads(text)
        self.sent.append(m)
        method, result = m["method"], {}
        expression = m.get("params", {}).get("expression")
        if method == "Target.createTarget":
            result = {"targetId": "T1"}
        elif method == "Target.attachToTarget":
            result = {"sessionId": "S1"}
        elif expression == history.SYNC_STATE:
            result = {"result": {"value": self.state}}
        elif expression == history.SYNC_WATCH:
            result = {"result": {"value": True}}
        elif expression == history.SYNC_DONE:
            result = {"result": {"value": self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]}}
        self.replies.append(json.dumps({"id": m["id"], "result": result}))

    async def recv(self):
        return self.replies.pop(0)

    def did(self, what):
        return sum(1 for m in self.sent if what in (m["method"], m.get("params", {}).get("expression")))


@pytest.fixture
def syncs(chrome, monkeypatch):
    """A phone that is up, whose Chrome syncs; `journal` is the size of its History journal at each look."""
    state = {"page": SyncPage(), "journal": ["0"], "opened": 0, "looks": 0}

    @contextlib.asynccontextmanager
    async def browser(slot):
        state["opened"] += 1
        yield web.Browser(state["page"])

    async def sh(slot, script, timeout=25):
        if "History-journal" in script:
            state["looks"] += 1
            return state["journal"].pop(0) if len(state["journal"]) > 1 else state["journal"][0]
        return '"cache_guid":"this-phone-sync-id-01234"\n'

    monkeypatch.setattr(web, "browser", browser)
    monkeypatch.setattr(app_data, "sh", sh)
    monkeypatch.setattr(history.watch, "ready", lambda slot: True)
    monkeypatch.setattr(history, "reading", {})
    monkeypatch.setattr(history, "APPLY_SECONDS", 0.5)
    return state


async def test_chrome_syncs_and_is_waited_for_until_it_has_written_what_came(syncs):
    """Google sent three updates: Chrome starts writing them (its journal fills) and has written them when it empties."""
    syncs["journal"] = ["0", "66176", "66176", "0"]
    assert await history.sync("device-1") == "synced"
    page = syncs["page"]
    made = next(m for m in page.sent if m["method"] == "Target.createTarget")["params"]
    assert made == {"url": "chrome://sync-internals/", "background": True, "hidden": True}  # never on screen
    assert page.did(history.SYNC_WATCH) == 1 and "trigger-refresh" in history.SYNC_WATCH
    assert syncs["looks"] == 4 and page.sent[-1]["method"] == "Target.closeTarget"


async def test_a_sync_that_brought_nothing_is_not_waited_for(syncs):
    syncs["page"] = SyncPage(answers=[0])
    assert await history.sync("device-1") == "synced" and syncs["looks"] == 1
    # Unless Chrome still holds what an earlier sync brought: Android froze it before it wrote.
    syncs["page"], syncs["journal"], syncs["looks"] = SyncPage(answers=[0]), ["66176", "66176", "0"], 0
    assert await history.sync("device-1") == "synced" and syncs["looks"] == 3


async def test_chromes_own_note_of_the_sync_is_not_waited_for(syncs, monkeypatch):
    """It is written with every sync, and on the same slow timer as visits."""
    monkeypatch.setattr(history, "APPLY_SECONDS", 0)
    syncs["journal"] = ["8720"]
    assert await history.sync("device-1") == "synced" and syncs["looks"] == 1


def test_a_visit_waiting_to_be_written_always_fills_the_journal_past_the_mark(tmp_path):
    """On Chrome's own tables for visits: SQLite keeps every page a write changes, each index's among them."""
    db = sqlite3.connect(tmp_path / "History", isolation_level=None)
    db.executescript("""PRAGMA journal_mode = TRUNCATE;
        CREATE TABLE visits(id INTEGER PRIMARY KEY AUTOINCREMENT, url INTEGER, visit_time INTEGER, from_visit INTEGER,
                            originator_visit_id INTEGER);
        CREATE INDEX visits_url_index ON visits (url);
        CREATE INDEX visits_from_index ON visits (from_visit);
        CREATE INDEX visits_time_index ON visits (visit_time);
        CREATE INDEX visits_originator_id_index ON visits (originator_visit_id);
        INSERT INTO visits(url, visit_time) VALUES (1, 1);""")
    db.execute("BEGIN IMMEDIATE")
    db.execute("INSERT INTO visits(url, visit_time) VALUES (2, 2)")
    assert (tmp_path / "History-journal").stat().st_size >= history.VISIT_JOURNAL
    db.execute("ROLLBACK")
    db.close()


async def test_a_chrome_whose_sync_is_off_is_not_asked_again_for_a_while(syncs):
    syncs["page"] = SyncPage(state="Disabled")
    assert await history.sync("device-1") == "off"
    assert not syncs["page"].did(history.SYNC_WATCH) and syncs["page"].sent[-1]["method"] == "Target.closeTarget"
    assert history.freshen("device-1") is None and syncs["opened"] == 1


async def test_a_look_up_reads_the_history_after_chrome_synced(chrome, syncs):
    """What the user opened on their own phone a minute ago is on this one only once its Chrome has synced."""
    order = []

    async def sync(slot):
        order.append("sync began")
        await asyncio.sleep(0.05)
        chrome.visit("https://www.rei.com/product/1", "Osprey Atmos AG 65 Backpack", at(0))  # arrives with the sync
        order.append("synced")
        return "synced"

    read = chrome.query

    async def query(slot, body):
        order.append("read")
        return await read(slot, body)

    history.sync, kept = sync, history.sync
    app_data.query, kept_query = query, app_data.query
    try:
        # The user starts typing, and asks before the sync is over: the look-up waits for it, then reads.
        history.showed_up("device-1")
        assert (await found(["osprey"]))["osprey"] == [
            "rei.com · 1 visit on 1 day: Osprey Atmos AG 65 Backpack (20 Nov) https://www.rei.com/product/1"]
        assert order[:3] == ["sync began", "synced", "read"]
        # The look-ups after it read what it brought; the user showing up starts none within the minute.
        await found(["osprey"])
        history.showed_up("device-1")
        await asyncio.sleep(0.05)
        assert order.count("sync began") == 1
        # What it brought stands for a while only, and not once the user has shown up again: they may have looked at
        # something since. Then the look-up has a new one made.
        for showed_up in (False, True):
            began, task = history.syncing["device-1"]
            history.syncing["device-1"] = (began - (history.PRESENCE_SECONDS if showed_up else history.KEPT_SECONDS) - 1, task)
            if showed_up:
                history.showed_up("device-1")
            order.clear()
            await found(["osprey"])
            assert order[:3] == ["sync began", "synced", "read"]
        assert history.showed_up in history.sleep.woken  # the wake of a sleeping phone starts one too
    finally:
        history.sync, app_data.query = kept, kept_query
        await behind()


async def test_a_slow_sync_does_not_hold_the_look_up_and_goes_on_behind_it(chrome, syncs, monkeypatch):
    monkeypatch.setattr(history, "FRESH_WAIT", 0.05)
    written = asyncio.Event()

    async def sync(slot):
        await written.wait()
        return "synced"

    monkeypatch.setattr(history, "sync", sync)
    history.showed_up("device-1")
    assert "osprey" in await asyncio.wait_for(found(["osprey"]), 2)
    _, task = history.syncing["device-1"]
    assert not task.done()
    written.set()
    assert await task is True


async def test_a_sync_that_failed_is_tried_again_by_the_next_look_up(chrome, syncs, monkeypatch):
    tried = []

    async def sync(slot):
        tried.append(slot)
        raise web.WebUnavailable("Google did not answer Chrome's sync")

    monkeypatch.setattr(history, "sync", sync)
    history.showed_up("device-1")
    await found(["osprey"])
    began, task = history.syncing["device-1"]
    history.syncing["device-1"] = (began - history.RECENT_SECONDS - 1, task)
    await found(["osprey"])
    assert len(tried) == 2


async def test_a_sync_that_fails_never_fails_the_look_up(chrome, syncs, monkeypatch):
    chrome.visit("https://www.rei.com/product/1", "Osprey Atmos AG 65 Backpack", at(3))
    monkeypatch.setattr(history, "SYNC_SECONDS", 0.2)
    syncs["page"] = SyncPage(answers=[-1])  # Google never answers Chrome
    with pytest.raises(web.WebUnavailable, match="did not answer Chrome's sync"):
        await history.sync("device-1")
    history.syncing.clear()
    assert len((await found(["osprey"]))["osprey"]) == 1  # what is there is read

    @contextlib.asynccontextmanager
    async def unreachable(slot):
        raise web.WebUnavailable("Chrome's DevTools socket did not answer in 25 s")
        yield

    monkeypatch.setattr(web, "browser", unreachable)
    history.syncing.clear()
    assert len((await found(["osprey"]))["osprey"]) == 1


# --- what a new request brings to mind (runtime/related.py) ---------------------------------------------------------


@pytest.fixture
def phone_up(chrome, monkeypatch):
    """One phone, up, with nothing read of it yet."""
    up = {"device-1": True}
    monkeypatch.setattr(core, "slots", {"device-1": "emulator-5600"})
    monkeypatch.setattr(history, "known", {})
    monkeypatch.setattr(history, "reading", {})
    monkeypatch.setattr(history.watch, "ready", lambda slot: up[slot])
    return up


async def brought(least=1.3, **weights):
    answer = await history.related(history.RelatedRequest(words=weights, least=least))
    return answer["lines"]


async def behind():
    """Let the read that an answer started finish."""
    for task in list(history.reading.values()):
        await task


async def test_a_new_request_gets_the_searches_and_pages_that_share_its_telling_words(chrome, phone_up):
    chrome.visit("https://www.google.com/search?q=kettle", "gooseneck kettle for pour over - Google Search", at(8),
                 searched="Gooseneck kettle for pour over")
    chrome.visit("https://www.amazon.com/dp/B0STAGG", "Fellow Stagg EKG Electric Gooseneck Kettle", at(6), at(7))
    chrome.visit("https://www.amazon.com/dp/B0BONA", "Bonavita Gooseneck Kettle 1L", at(7))
    chrome.visit("https://www.amazon.com/dp/B0TOAST", "Breville Smart Toaster", at(5))
    chrome.visit("https://www.nytimes.com/wirecutter/reviews/best-electric-kettle", "The Best Electric Kettle | Wirecutter", at(9))
    chrome.visit("https://www.amazon.com/dp/B0OWN", "Hario Gooseneck Kettle", at(1), device="this-phone-sync-id-01234")  # penrose's own
    for n in range(30):  # the rest of a history: other things
        chrome.visit(f"https://www.example.com/recipes/{n}", f"Weeknight recipe {n}", at(n))
    await history.read("device-1")
    # "Order the gooseneck kettles I looked at": by stem, wherever a word is, and nothing needs every word.
    lines = await brought(gooseneck=1.0, kettles=0.9, order=0.2, looked=0.3)
    assert lines == [
        "searched 12 Nov · gooseneck kettle for pour over",
        "amazon.com · 3 visits on 2 days: Fellow Stagg EKG Electric Gooseneck Kettle (14 Nov) https://www.amazon.com/dp/B0STAGG; "
        "Bonavita Gooseneck Kettle 1L (13 Nov) https://www.amazon.com/dp/B0BONA",
    ]
    # One shared word is not what a page is about; and a word the user's conversations are full of weighs little.
    assert await brought(kettles=0.9, order=0.2) == [] and await brought(gooseneck=0.3, kettles=0.3) == []
    # What the request must weigh rises with the request (related.least): two words of a long one are not enough.
    assert await brought(least=2.4, gooseneck=1.0, kettles=0.9, toaster=1.0) == []


async def test_a_new_request_never_waits_for_the_phone(chrome, phone_up, monkeypatch):
    chrome.visit("https://www.rei.com/product/1", "Osprey Atmos AG 65 Backpack", at(3))
    for n in range(20):
        chrome.visit(f"https://www.example.com/recipes/{n}", f"Weeknight recipe {n}", at(n))
    asked = {"osprey": 1.0, "backpack": 1.0}
    # Nothing was read yet: the answer is empty, at once, and the phone is read behind it.
    assert await brought(**asked) == [] and chrome.reads == 0 and "device-1" in history.reading
    assert await brought(**asked) == [] and len(history.reading) == 1  # one read at a time
    await behind()
    assert chrome.reads == 1 and not history.reading
    # From then on a request is answered from what was read, and each one has the phone read again for the next.
    chrome.visit("https://www.rei.com/product/2", "Osprey Aether 55 Backpack", at(0))
    assert await brought(**asked) == ["rei.com · 1 visit on 1 day: Osprey Atmos AG 65 Backpack (17 Nov) https://www.rei.com/product/1"]
    await behind()
    assert len(await brought(**asked)) == 1 and "Osprey Aether 55 Backpack" in (await brought(**asked))[0]
    await behind()
    # A phone that is off or starting is not asked: the request gets what was last read.
    phone_up["device-1"] = False
    reads = chrome.reads
    assert len(await brought(**asked)) == 1 and not history.reading and chrome.reads == reads

    # A read that fails (the phone went away under it) costs nothing: what was read stays.
    async def gone(slot, body):
        raise RuntimeError("device offline")

    phone_up["device-1"] = True
    monkeypatch.setattr(app_data, "query", gone)
    assert len(await brought(**asked)) == 1
    await behind()
    assert len(await brought(**asked)) == 1 and history.known["device-1"].stamp == str(reads)
    await behind()


async def test_the_history_is_read_when_the_phone_comes_up_and_kept_while_chrome_writes_nothing(chrome, phone_up, monkeypatch):
    chrome.visit("https://www.rei.com/product/1", "Osprey Atmos AG 65 Backpack", at(3))
    await history.came_up("device-1")
    await behind()
    first = history.known["device-1"]
    assert chrome.reads == 1 and first.kinds == ["page"]

    async def unchanged(slot, body):
        return {**await chrome.query(slot, body), "stamp": first.stamp}

    monkeypatch.setattr(app_data, "query", unchanged)
    await history.read("device-1")
    assert history.known["device-1"] is first  # the same history: not built again


async def test_the_worker_asks_the_gateway_itself_not_a_phone(chrome, phone_up, monkeypatch):
    """The request has no phone in its path: it wakes none, and waits for none that is starting."""
    import httpx
    from app import gateway
    from app.device.client import Devices

    woken = []

    async def wake(slot):
        woken.append(slot)

    monkeypatch.setattr(gateway.sleep, "wake", wake)
    chrome.visit("https://www.rei.com/product/1", "Osprey Atmos AG 65 Backpack", at(3))
    for n in range(20):
        chrome.visit(f"https://www.example.com/recipes/{n}", f"Weeknight recipe {n}", at(n))
    await history.read("device-1")
    phone_up["device-1"] = False
    devices = Devices()
    await devices.client.aclose()
    devices.client = httpx.AsyncClient(base_url="http://gateway", transport=httpx.ASGITransport(app=gateway.app))
    assert await devices.history_related({"osprey": 1.0, "backpack": 1.0}, 1.3, 0.4) == [
        "rei.com · 1 visit on 1 day: Osprey Atmos AG 65 Backpack (17 Nov) https://www.rei.com/product/1"]
    assert await devices.history_related({"osprey": 1.0}, 1.3, 0.4) == [] and not woken
    await devices.close()

