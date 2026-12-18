"""Google's results for the orchestrator's `look_up`, read in the phone's own Chrome.

Every query is also searched on Google, with the user's own Chrome (their cookies, consent choices, language and
location): the AI Overview when Google makes one, an answer card (a time, a score), and the top results. It
runs beside the home app's search (home.py) and takes under a second, less than Gmail's second or two.

How, measured on a test phone:
- Each look-up opens a hidden tab in Chrome (DevTools `Target.createTarget` with `hidden`): it is in no tab
  strip, never comes on screen, never becomes the tab the user sees when they open Chrome, and goes when this
  connection closes. A normal tab would not do: Android Chrome brings every new tab to the front, and a tab
  made current while Chrome is in the background cannot be put back over DevTools.
- The tab loads google.com/robots.txt (tiny, and on google.com), then fetches each results page from there and
  parses it without showing it (google_results.js): about 0.2 s to open and 0.5 s for the searches together.
  When Google answers with its JavaScript check instead (now and then, and after Chrome was stopped; a fetched page
  cannot pass it), those queries' results pages are loaded for real, each in a hidden tab of its own, where their
  script passes it, and read there (`loaded`): 3 s, or up to 7 when Google takes its time over the check. Chrome
  keeps the pass in its cookies for later searches. When Google refuses every query all the same, it is left alone for
  a while (`refuse`) and the look-up says so at once: nothing here answers a robot check.
  A card Google draws by script (the weather, a score) is only its title in a fetched page: that query's page
  is loaded in the tab and read as shown (about 1 s more, for that query only).
- Android's cached-app freezer stops Chrome's processes, so DevTools does not answer, and a phone in deep Doze
  (sleep.py, when that is on) cuts apps off the network. Each look-up first unfreezes them and gives Chrome a short
  network pass (`deviceidle tempwhitelist`), without waking the screen. Android freezes them
  again about ten seconds later on its own, so they are unfrozen again every few seconds for as long as the
  connection is used.
- Chrome is waited for, not given up on (`reach`). After a long sleep the phone's memory is back with this
  computer (memory.py) and Chrome answers nothing for seconds (2026-12-06: six seconds of silence, five seconds
  after a wake, failed a look-up's Google search); and a Chrome that Android stopped, or that runs without its
  browser, is started (`BROWSER_UP`), whatever is on the phone's screen staying in front.
- bridge/chrome.py reads only `page` targets, and a hidden tab is not one, so the phone agent never sees it.
"""

import asyncio
import contextlib
import json
import logging
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import httpx
import websockets
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import core

router = APIRouter()
log = logging.getLogger("gateway.web")

CHROME = "com.android.chrome"
SOCKET = "chrome_devtools_remote"
TAB_URL = "https://www.google.com/robots.txt"
NEW_TAB = "chrome://newtab/"
READER = (Path(__file__).resolve().parent / "google_results.js").read_text(encoding="utf-8").strip().rstrip(";")
RESULTS = 5  # results kept per query
NETWORK_PASS_MS = 30_000
LOAD_SECONDS = 6  # the first connection out of Doze can take a few seconds
READY_SECONDS = 25  # for Chrome to answer: frozen, or reading its memory back from this computer's disk
ANSWER_SECONDS = 2  # one ask of Chrome's DevTools socket
UNFREEZE_EVERY = 4  # seconds: Android freezes a cached Chrome again about ten seconds after it was unfrozen
AGAIN_WITHIN = 30  # seconds from its start in which a search that Chrome dropped is made again
SEARCH_SECONDS = 10
SHOW_SECONDS = 5  # a results page loaded in the hidden tab, for a card drawn by script
PAGES_SECONDS = 10  # results pages loaded for real: Google's JavaScript check can take 7 of them
PAGES_AT_ONCE = 3  # of those: each is a whole page, scripts and all
PAGE_SETTLES = 1.5  # seconds a page whose results are in may go on loading before it is read as it is
CARD_SECONDS = 2.5  # for a card drawn by script to appear once the results are in
REFUSED_REST = 120  # seconds Google is left alone once it refused every query of a look-up; doubled each time it still does
REFUSED_REST_MOST = 3600
SHOWN_CARDS = 2  # queries whose card is read from the page as shown, one after another

ports: dict[str, int] = {}  # slot -> the local port forwarded to Chrome's DevTools socket
forwarding = defaultdict(asyncio.Lock)  # per slot: Google and Play (play.py) are searched at the same time
refused: dict[str, tuple[float, float]] = {}  # slot -> (until when Google is left alone, for how many seconds)
opening = defaultdict(asyncio.Lock)  # per slot: one of the two opens Chrome's first tab, the other finds it open

# Chrome's browser up, as each wake leaves it (sleep.wake). Chrome started by a push message (Firebase, after the
# phone restarts) runs without its browser, and then has no DevTools socket: seen 2026-11-04, a look-up's Google
# search failed and its answer took a minute and a half in Chrome on screen instead. Opening Chrome's window
# starts the browser and the socket; what was in front is then put back in front (`am task focus`: the home
# screen, which sleep leaves there, or the app a task is in when a look-up finds Chrome stopped), Home when
# nothing was. One adb round trip; when the socket is listening already (nearly always), it only reads
# /proc/net/unix.
LISTENING = "grep -qE ' 00010000 0001 01 +[0-9]+ @" + SOCKET + "$' /proc/net/unix"
BROWSER_UP = (
    "up() { " + LISTENING + "; }; "
    "if up; then echo up; exit; fi; "
    "front=$(dumpsys activity activities 2>/dev/null | grep -m1 topResumedActivity | grep -oE ' t[0-9]+' | grep -oE '[0-9]+'); "
    f"am start -W -n {CHROME}/com.google.android.apps.chrome.Main >/dev/null 2>&1; "
    "n=0; while ! up && [ $n -lt 50 ]; do sleep 0.1; n=$((n+1)); done; "
    'if [ -n "$front" ]; then am task focus $front >/dev/null 2>&1; else input keyevent KEYCODE_HOME; fi; '
    "if up; then echo started; else echo failed; fi"
)


async def ensure_browser(slot):
    """Chrome's browser running with its DevTools socket, started if it is not: "up", "started" or "failed"."""
    try:
        said = (await core.adb(slot, "shell", BROWSER_UP, timeout=15)).decode(errors="replace").strip()
    except Exception as exc:  # the phone is starting or gone: the look-up reports it
        return f"failed: {exc}"
    if said != "up":
        log.info("Chrome's browser on %s was not running: %s", slot, said)
    return said

# Unfreeze Chrome's browser, its network service and its page processes, let it use the network through Doze,
# and say whether Chrome runs and whether its DevTools socket is listening. One adb round trip, about 0.2 s.
PREPARE = (
    f'for p in $(pidof {CHROME}) $(ps -A -o PID,NAME | grep {CHROME}: | awk "{{print \\$1}}"); do '
    "am unfreeze $p >/dev/null 2>&1; done; "
    f"cmd deviceidle tempwhitelist -d {NETWORK_PASS_MS} {CHROME} >/dev/null 2>&1; "
    f"echo pid=$(pidof {CHROME}); "
    "if " + LISTENING + "; then echo socket=up; else echo socket=none; fi"
)


class WebUnavailable(Exception):
    """Chrome could not be asked. `again`: the same search may well work when made again (a page that did not
    load on the first connection out of Doze), unlike a refusal."""

    def __init__(self, message, again=False):
        super().__init__(message)
        self.again = again


# Chrome's connection breaking or going silent under a search: the search is made again (`searched`).
DROPPED = (OSError, TimeoutError, websockets.WebSocketException, httpx.HTTPError)


class SearchRequest(BaseModel):
    queries: list[str] = Field(min_length=1, max_length=6)


def chrome_running(output):
    """Whether PREPARE found Chrome running."""
    return any(line.startswith("pid=") and line[4:].strip() for line in output.splitlines())


def browser_listening(output):
    """Whether PREPARE found Chrome's DevTools socket listening: a Chrome that a push message started runs
    without its browser, and has none."""
    return "socket=none" not in output.splitlines()


def found_lines(answer):
    """One line per thing Google showed, the overview first:
    `Overview Top French-door fridges keep…`, `Answer 3:26 pm Tuesday…`, `Result "Best Fridges of 2026" CNET · <url> · Oct 6, 2026 — …`."""
    lines = []
    if answer.get("overview"):
        lines.append(f"Overview {answer['overview']}")
    if answer.get("answer"):
        lines.append(f"Answer {answer['answer']}")
    for r in answer.get("results") or []:
        line = f'Result "{r.get("title", "")}" {r.get("source", "")} · {r.get("url", "")}'
        if snippet := r.get("snippet"):
            line += f" · {snippet}"
        lines.append(line)
    return "\n".join(lines)


class Browser:
    """One DevTools connection to Chrome's browser; commands to a tab go through its session."""

    def __init__(self, ws):
        self.ws = ws
        self.ids = 0

    async def call(self, method, params=None, session=None, timeout=5):
        self.ids += 1
        n = self.ids
        message = {"id": n, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        await self.ws.send(json.dumps(message))
        deadline = time.monotonic() + timeout
        while True:  # events in between are skipped
            reply = json.loads(await asyncio.wait_for(self.ws.recv(), max(0.1, deadline - time.monotonic())))
            if reply.get("id") == n:
                if "error" in reply:
                    raise WebUnavailable(f"Chrome refused {method}: {reply['error'].get('message', '')[:120]}")
                return reply.get("result", {})

    async def evaluate(self, session, expression, timeout=5):
        reply = await self.call("Runtime.evaluate", {"expression": expression, "awaitPromise": True,
                                                     "returnByValue": True}, session=session, timeout=timeout)
        if "exceptionDetails" in reply:
            raise WebUnavailable(f"the page script failed: {reply['exceptionDetails'].get('text', '')[:120]}")
        return reply.get("result", {}).get("value")


async def browser_path(slot):
    """The browser's DevTools websocket path, forwarding the socket first or again when Chrome restarted."""
    async with forwarding[slot]:
        for attempt in range(2):
            if slot not in ports:
                out = (await core.adb(slot, "forward", "tcp:0", f"localabstract:{SOCKET}", timeout=8)).decode().strip()
                if not out.isdigit():
                    raise WebUnavailable(f"adb forward returned {out[:80]!r}")
                ports[slot] = int(out)
            try:
                async with httpx.AsyncClient(timeout=ANSWER_SECONDS) as client:
                    version = (await client.get(f"http://127.0.0.1:{ports[slot]}/json/version")).json()
                return urlparse(version["webSocketDebuggerUrl"]).path
            except (httpx.HTTPError, ValueError, KeyError):
                port = ports.pop(slot)
                with contextlib.suppress(Exception):
                    await core.command_result("-s", core.slots[slot], "forward", "--remove", f"tcp:{port}", timeout=5)
                if attempt:
                    raise WebUnavailable("Chrome's DevTools socket did not answer") from None


async def reach(slot):
    """The browser's DevTools websocket path, once Chrome answers: unfrozen and through Doze, started when it is
    not running or runs without its browser, and asked again for up to READY_SECONDS while it stays silent (each
    ask unfreezes it again). WebUnavailable only when Chrome cannot be started or never answers in that time."""
    deadline, started = time.monotonic() + READY_SECONDS, False
    while True:
        said = (await core.adb(slot, "shell", PREPARE, timeout=10)).decode(errors="replace")
        if not (chrome_running(said) and browser_listening(said)):
            if started or (await ensure_browser(slot)).startswith("failed"):
                raise WebUnavailable("Chrome could not be started on the phone")
            started = True
            continue
        try:
            return await browser_path(slot)
        except WebUnavailable:
            if time.monotonic() > deadline:
                raise WebUnavailable(f"Chrome's DevTools socket did not answer in {READY_SECONDS} s") from None
            log.warning("Chrome on %s does not answer yet: asking again", slot)


async def keep_unfrozen(slot):
    """Unfreeze Chrome again every few seconds, for as long as a connection to it is used."""
    while True:
        await asyncio.sleep(UNFREEZE_EVERY)
        with contextlib.suppress(Exception):  # the phone went away: the search under way reports that
            await core.adb(slot, "shell", PREPARE, timeout=10)


@contextlib.asynccontextmanager
async def browser(slot):
    """A DevTools connection to the browser of the phone's Chrome, which answers for as long as it is used."""
    path = await reach(slot)
    keeper = asyncio.create_task(keep_unfrozen(slot))
    try:
        async with websockets.connect(f"ws://127.0.0.1:{ports[slot]}{path}", max_size=64 * 1024 * 1024,
                                      open_timeout=5, ping_interval=None) as ws:
            yield Browser(ws)
    finally:
        keeper.cancel()


async def searched(slot, what, search, seconds):
    """What `search()` returns, within `seconds`; made again when Chrome dropped it (its connection broke or went
    silent, a page did not load on the first connection out of Doze) less than AGAIN_WITHIN seconds after the
    first began. `what` names it in the log."""
    began = time.monotonic()

    async def patiently():
        while True:
            try:
                return await search()
            except (WebUnavailable, *DROPPED) as exc:
                if (isinstance(exc, WebUnavailable) and not exc.again) or time.monotonic() - began > AGAIN_WITHIN:
                    raise
                log.warning("%s on %s was dropped (%s): searching again", what, slot, str(exc)[:120] or type(exc).__name__)

    return await asyncio.wait_for(patiently(), seconds)


def no_tab(exc):
    """Chrome refused a hidden tab because it has no tab loaded."""
    return "Hidden target" in str(exc)


async def hidden_tab(slot, chrome, url):
    """A hidden tab on `url`, by its target id. Chrome makes one only while it has a tab loaded: with none (the
    user closed them all, or Chrome was started in the background and has loaded none yet) it refuses, "Hidden
    target can be created only when remote debugging is enabled". Then one new-tab page is opened in the
    background (0.2 s on the user's phone, measured 2026-11-20; Chrome stays where it is and nothing comes on
    screen) and the hidden tab is asked for again. The new-tab page stays, so later look-ups find a tab."""
    asked = {"url": url, "background": True, "hidden": True}
    try:
        return (await chrome.call("Target.createTarget", asked))["targetId"]
    except WebUnavailable as exc:
        if not no_tab(exc):
            raise
    async with opening[slot]:
        try:  # the other search may have opened the tab while this one waited
            return (await chrome.call("Target.createTarget", asked))["targetId"]
        except WebUnavailable as exc:
            if not no_tab(exc):
                raise
        log.info("Chrome on %s had no tab loaded: opening a new-tab page so it makes hidden tabs.", slot)
        await chrome.call("Target.createTarget", {"url": NEW_TAB, "background": True})
        return (await chrome.call("Target.createTarget", asked))["targetId"]


def results_page(query):
    return f"https://www.google.com/search?q={quote_plus(query)}"


async def loaded(slot, chrome, queries):
    """Each query's answer read from its results page loaded for real, a hidden tab each, all at the same time; None
    for one whose results did not come within PAGES_SECONDS."""
    answers, tabs, came = [None] * len(queries), [], {}
    try:
        for query in queries:
            target = await hidden_tab(slot, chrome, results_page(query))
            tabs.append([target, None])
            tabs[-1][1] = (await chrome.call("Target.attachToTarget", {"targetId": target, "flatten": True}))["sessionId"]
        deadline = time.monotonic() + PAGES_SECONDS
        while None in answers and time.monotonic() < deadline:
            for n, (_, session) in enumerate(tabs):
                if answers[n] is not None:
                    continue
                with contextlib.suppress(WebUnavailable, TimeoutError):  # between documents nothing answers
                    state = await chrome.evaluate(session, "document.querySelector('#rso') && document.readyState", timeout=1)
                    if not state or (state == "loading" and time.monotonic() - came.setdefault(n, time.monotonic()) < PAGE_SETTLES):
                        continue
                    [answer] = await chrome.evaluate(session, f"({READER})(null, {RESULTS}, true)", timeout=3) or [None]
                    if isinstance(answer, dict) and (answer.get("results") or state == "complete"):
                        answers[n] = answer
            await asyncio.sleep(0.1)
    finally:
        for target, _ in tabs:
            with contextlib.suppress(Exception):
                await chrome.call("Target.closeTarget", {"targetId": target}, timeout=2)
    return answers


async def show(chrome, session, query):
    """Load the query's results page in the hidden tab, scripts and all, until its results are there: that draws the
    cards Google draws by script (the weather). About 0.75 s."""
    await chrome.call("Page.navigate", {"url": results_page(query)}, session=session)
    deadline = time.monotonic() + SHOW_SECONDS
    while time.monotonic() < deadline:
        with contextlib.suppress(WebUnavailable, TimeoutError):  # between documents nothing answers
            if await chrome.evaluate(session, "!!document.querySelector('#rso')", timeout=1):
                return True
        await asyncio.sleep(0.1)
    return False


async def read_shown(chrome, session, query):
    """The query's answer read from its page as shown, once the card drawn by script is in (up to CARD_SECONDS)."""
    if not await show(chrome, session, query):
        return None
    answer, deadline = None, time.monotonic() + CARD_SECONDS
    while time.monotonic() < deadline:
        with contextlib.suppress(WebUnavailable, TimeoutError):
            [answer] = await chrome.evaluate(session, f"({READER})(null, {RESULTS}, true)", timeout=3) or [None]
            if isinstance(answer, dict) and answer.get("answer"):
                return answer
        await asyncio.sleep(0.2)
    return answer


async def refetched(chrome, session, reader, limit, queries, answers):
    """`answers` with the queries whose fetch failed outright (`failed`: Chrome was cut off the network or stopped
    under it, as when the phone comes out of a long sleep) fetched once more, a moment later."""
    answers = list(answers) + [None] * (len(queries) - len(answers))
    failed = [n for n, a in enumerate(answers) if a is None or (isinstance(a, dict) and a.get("failed"))]
    if failed:
        await asyncio.sleep(0.5)
        again = await chrome.evaluate(session, f"({reader})({json.dumps([queries[n] for n in failed])}, {limit})",
                                      timeout=SEARCH_SECONDS) or []
        for n, answer in zip(failed, again, strict=False):
            answers[n] = answer
    return answers


def refuse(slot):
    """Google refused every query of a look-up: the exception that says so. It is left alone for a while, longer each
    time. On 2026-12-17 it refused 29 searches in 25 minutes, and each look-up spent 10 to 20 seconds and more requests
    on finding that out again."""
    rest = min(refused[slot][1] * 2, REFUSED_REST_MOST) if slot in refused else REFUSED_REST
    refused[slot] = (time.monotonic() + rest, rest)
    return WebUnavailable(f"Google asks for proof that this is not a robot, so it is left alone for {rest // 60} minutes")


async def google(slot, queries):
    """[{"query", "found"} or {"query", "error"}] for each query, from Google in a hidden tab of the phone's Chrome.
    Raises WebUnavailable when Google refuses them all, and at once while it is left alone for that (`refuse`)."""
    if slot in refused and (left := refused[slot][0] - time.monotonic()) > 0:
        raise WebUnavailable("Google asks for proof that this is not a robot, so it is left alone for another "
                             f"{max(1, round(left / 60))} minutes")
    async with browser(slot) as chrome:
        target = await hidden_tab(slot, chrome, TAB_URL)
        try:
            session = (await chrome.call("Target.attachToTarget", {"targetId": target, "flatten": True}))["sessionId"]
            deadline = time.monotonic() + LOAD_SECONDS
            while await chrome.evaluate(session, "location.host+' '+document.readyState") != "www.google.com complete":
                if time.monotonic() > deadline:
                    raise WebUnavailable("google.com did not load", again=True)
                await asyncio.sleep(0.05)
            answers = await chrome.evaluate(session, f"({READER})({json.dumps(queries)}, {RESULTS})",
                                            timeout=SEARCH_SECONDS) or []
            answers = await refetched(chrome, session, READER, RESULTS, queries, answers)
            checked = [n for n, a in enumerate(answers) if isinstance(a, dict) and a.get("check")]
            for some in (checked[at:at + PAGES_AT_ONCE] for at in range(0, len(checked), PAGES_AT_ONCE)):
                pages = await loaded(slot, chrome, [queries[n] for n in some])
                for n, answer in zip(some, pages, strict=True):
                    answers[n] = answer or answers[n]
                if not any(pages):  # Google lets none through: the rest would wait as long for the same
                    break
            # A card Google draws by script (the weather) is only its title in a fetched page: read it as shown.
            for n in [n for n, a in enumerate(answers) if isinstance(a, dict) and a.get("drawn")][:SHOWN_CARDS]:
                if (shown := await read_shown(chrome, session, queries[n])) and not shown.get("error"):
                    answers[n] = shown
        finally:
            with contextlib.suppress(Exception):
                await chrome.call("Target.closeTarget", {"targetId": target}, timeout=2)
    if answers and all(isinstance(a, dict) and (a.get("check") or a.get("refused")) for a in answers):
        raise refuse(slot)
    refused.pop(slot, None)
    out = []
    for query, answer in zip(queries, answers):
        if isinstance(answer, dict) and answer.get("check"):
            out.append({"query": query, "error": "Google's JavaScript check did not pass"})
        elif not isinstance(answer, dict) or answer.get("error"):
            out.append({"query": query, "error": str((answer or {}).get("error") or "no answer")[:200]})
        else:
            out.append({"query": query, "found": found_lines(answer)})
    return out


@router.post("/devices/{slot}/web/search")
async def search(slot: str, body: SearchRequest):
    """Each query searched on Google in the phone's Chrome: {"results": [{"query", "found"} or {"query", "error"}]}.
    503 when Chrome cannot be reached. Read-only: no lease, nothing on screen."""
    core.require_slot(slot)
    queries = [q.strip()[:200] for q in body.queries if q.strip()]
    if not queries:
        raise HTTPException(422, "Give at least one query.")
    try:
        answers = await searched(slot, "Google's search", lambda: google(slot, queries), 60)
    except (WebUnavailable, *DROPPED) as exc:
        detail = str(exc) if isinstance(exc, WebUnavailable) else f"Chrome did not answer ({type(exc).__name__})"
        log.warning("Google could not be searched on %s: %s", slot, detail)
        raise HTTPException(503, f"Google could not be searched: {detail}.") from None
    return {"results": core.scrub(answers, core.redactions.get(slot, set()))}
