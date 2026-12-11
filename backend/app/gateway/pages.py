"""Web pages read without being opened: several at once, each in a hidden tab of the phone's own Chrome.

A phone agent that needs what several pages say (the products of a listing, the threads a search found) opened
them one after another on screen: about ten seconds and a turn each, and the list it came from lost every time
(2026-12-11: eight Reddit threads, twenty turns). Here each page loads in a hidden tab, as look_up's Google
search does (web.py): in no tab strip, never on screen, with the user's cookies and sign-ins, gone when its
connection closes. The page on screen stays where it is.

How, measured on the user's phone (Chrome 156, 2026-12-11):
- A page is read when Chrome says it has loaded (`Page.loadEventFired`) and its network has gone quiet
  (`Page.lifecycleEvent` networkIdle, a few seconds at most): nothing is polled.
- It is read by the same page script as a page on screen (bridge/web.js `dump` with scope "page") and written as
  the same text (runtime/reading.py), so a page read here reads exactly as Page text does.
- A hidden tab has no size: its window is 0 by 0, the page script takes everything for hidden and half the text
  is lost (a Reddit thread: 2,252 characters of 6,528). So each tab is given a size
  (`Emulation.setDeviceMetricsOverride`): tall, which also loads what a page loads only as it scrolls into view,
  and a tablet's width, not a phone's. A page folds its sections away where the screen is narrow and nobody can
  tap here to unfold them: a Wikipedia article read 3,727 characters at 412 wide and 40,640 at 820, and seven
  other pages read the same or a little more.
- Each tab is a renderer inside the phone's memory and processor: eight loading at once took 12 s each, three
  took 3 s. So at most AT_ONCE load together and the rest wait their turn (eight pages: about 8 s in all).
- A link to a file would download it to the user's phone: downloads are denied in these tabs, and such a link
  says it is not a page.
- What a page keeps in a closed `<details>` is not drawn, so the page script does not read it, and nobody can
  tap here to open it: UNFOLD opens them before the page is read. (`hidden="until-found"` is read as it is.)

What it does not do: frames from other sites and closed shadow roots are not read (bridge/chrome.py does both
for the page on screen), and nothing can be tapped: a page that needs a choice made on it is opened.
"""

import asyncio
import contextlib
import json
import logging
import time
from urllib.parse import urlsplit

import websockets
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..bridge.chrome import DUMP, ChromePages
from ..runtime.reading import reading_text
from . import core, web

router = APIRouter()
log = logging.getLogger("gateway.pages")

MAX_PAGES = 8  # pages in one request
AT_ONCE = 4  # tabs loading together
BLANK = "about:blank"
VIEW = {"width": 820, "height": 4000, "deviceScaleFactor": 1, "mobile": True}
LOAD_SECONDS = 20  # for the page's load event; one that has not fired by then is read as far as it got
IDLE_SECONDS = 3  # after the load event, for the page's own requests to end
READ_SECONDS = 10  # for the page script's answer
PAGE_SECONDS = 45  # one page in all, its wait for a free tab not counted

# Opens what the page keeps folded: a tab nobody sees or taps has no other way to that text.
UNFOLD = "document.querySelectorAll('details:not([open])').forEach(d => { d.open = true; })"
# What the site answered for the page itself (200, 404...): 0 where Chrome does not say.
STATUS = "(performance.getEntriesByType('navigation')[0] || {}).responseStatus || 0"
NO_PAGE = (404, 410)

_script = ChromePages(None)  # only for the page script's text and the cookie-banner script: it holds no tab


class Watched(web.Browser):
    """A DevTools connection that keeps what Chrome says of its tab (its events) while it waits for answers."""

    def __init__(self, ws):
        super().__init__(ws)
        self.events = []

    async def call(self, method, params=None, session=None, timeout=5):
        self.ids += 1
        n = self.ids
        message = {"id": n, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        await self.ws.send(json.dumps(message))
        deadline = time.monotonic() + timeout
        while True:
            reply = json.loads(await asyncio.wait_for(self.ws.recv(), max(0.1, deadline - time.monotonic())))
            if reply.get("id") == n:
                if "error" in reply:
                    raise web.WebUnavailable(f"Chrome refused {method}: {reply['error'].get('message', '')[:120]}")
                return reply.get("result", {})
            if "method" in reply:
                self.events.append(reply)

    async def event(self, wanted, seconds, after=0):
        """The place in `events` of the first one from `after` on that `wanted` accepts, waiting up to `seconds`
        for it to arrive; None when it does not."""
        deadline, seen = time.monotonic() + seconds, after
        while True:
            for i in range(seen, len(self.events)):
                if wanted(self.events[i]):
                    return i
            seen = len(self.events)
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            try:
                reply = json.loads(await asyncio.wait_for(self.ws.recv(), left))
            except TimeoutError:
                return None
            if "method" in reply:
                self.events.append(reply)


def readable(url):
    """Whether `url` is a web address a tab can load."""
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def named(method, **params):
    """A test for one DevTools event: its method, and the parameters it must carry."""
    return lambda e: e.get("method") == method and all(e.get("params", {}).get(k) == v for k, v in params.items())


async def read_one(slot, path, url):
    """One page: {"url", "title", "text"} with "at" when it ended on another address, "loading" when its load
    event never came, "truncated" when the page script stopped before its end and "status" when the site
    answered with an error (404) and showed a page all the same; or {"url", "error"}, with "empty" when the
    address loaded and there was nothing to read at it: asking again would show the same."""
    async with websockets.connect(f"ws://127.0.0.1:{web.ports[slot]}{path}", max_size=64 * 1024 * 1024,
                                  open_timeout=5, ping_interval=None) as ws:
        chrome = Watched(ws)
        target = await web.hidden_tab(slot, chrome, BLANK)
        try:
            session = (await chrome.call("Target.attachToTarget", {"targetId": target, "flatten": True}))["sessionId"]
            await chrome.call("Page.enable", session=session)
            await chrome.call("Page.setLifecycleEventsEnabled", {"enabled": True}, session=session)
            await chrome.call("Emulation.setDeviceMetricsOverride", VIEW, session=session)
            with contextlib.suppress(web.WebUnavailable):  # a link to a file must not download it to the phone
                await chrome.call("Page.setDownloadBehavior", {"behavior": "deny"}, session=session)
            if consent := _script.consent_source():  # cookie banners are refused, as in the tab on screen
                with contextlib.suppress(web.WebUnavailable):
                    await chrome.call("Page.addScriptToEvaluateOnNewDocument", {"source": consent}, session=session)
            began = len(chrome.events)
            went = await chrome.call("Page.navigate", {"url": url}, session=session, timeout=LOAD_SECONDS)
            if why := went.get("errorText"):
                if "ERR_ABORTED" in why:
                    return {"url": url, "error": "not a web page (a file to download, or the site ended the load)"}
                return {"url": url, "error": f"it did not load ({why.removeprefix('net::')})"}
            frame = went.get("frameId")
            loaded = await chrome.event(named("Page.loadEventFired"), LOAD_SECONDS, began)
            if loaded is not None:
                await chrome.event(named("Page.lifecycleEvent", name="networkIdle", frameId=frame), IDLE_SECONDS, loaded)
            with contextlib.suppress(web.WebUnavailable):
                await chrome.evaluate(session, UNFOLD)
            d = await chrome.evaluate(session, _script.script(DUMP.format(scope="page")), timeout=READ_SECONDS)
            status = 0
            with contextlib.suppress(web.WebUnavailable):
                status = int(await chrome.evaluate(session, STATUS) or 0)
        finally:
            with contextlib.suppress(Exception):
                await chrome.call("Target.closeTarget", {"targetId": target}, timeout=2)
    if not isinstance(d, dict) or "error" in d or str(d.get("url") or "").startswith("chrome-error:"):
        return {"url": url, "error": "it did not load" if isinstance(d, dict) and "error" not in d
                else "the page could not be read"}
    text = reading_text(d.get("nodes") or [], numbered=False)
    if not text.strip():
        if loaded is None:
            return {"url": url, "error": "the page showed no text (it was still loading)"}
        return {"url": url, "empty": True, "error": f"the site says there is no such page ({status})" if status in NO_PAGE
                else "the page showed no text"}
    page = {"url": url, "title": str(d.get("title") or ""), "text": text}
    if status >= 400:
        page["status"] = status
    if (at := str(d.get("url") or "")) and at != url:
        page["at"] = at
    if loaded is None:
        page["loading"] = True
    if d.get("truncated"):
        page["truncated"] = True
    return page


async def read_all(slot, urls):
    """Each of `urls` read, AT_ONCE at a time, in the order given. Only a Chrome that cannot be reached at all
    raises (WebUnavailable): a page that fails says so in its own place."""
    path = await web.reach(slot)
    keeper = asyncio.create_task(web.keep_unfrozen(slot))
    free = asyncio.Semaphore(AT_ONCE)

    async def one(url):
        async with free:
            began = time.monotonic()
            try:
                page = await asyncio.wait_for(read_one(slot, path, url), PAGE_SECONDS)
            except TimeoutError:
                page = {"url": url, "error": "it did not load in time"}
            except (web.WebUnavailable, *web.DROPPED) as exc:
                page = {"url": url, "error": str(exc)[:160] or f"Chrome did not answer ({type(exc).__name__})"}
            log.info("page on %s in %.1f s: %s %s", slot, time.monotonic() - began, url[:120],
                     page.get("error") or f"{len(page['text'])} characters")
            return page

    try:
        return await asyncio.gather(*(one(url) for url in urls))
    finally:
        keeper.cancel()


class PagesRequest(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=MAX_PAGES)


@router.post("/devices/{slot}/web/pages")
async def pages(slot: str, body: PagesRequest):
    """Each address read as a web page in a hidden tab of the phone's Chrome, several at once:
    {"pages": [{"url", "title", "text", ...} or {"url", "error"}]}, in the order asked. 503 when Chrome cannot be
    reached. Read-only: no lease, nothing on screen."""
    core.require_slot(slot)
    urls = list(dict.fromkeys(u.strip() for u in body.urls if u.strip()))
    if not urls or not all(readable(u) for u in urls):
        raise HTTPException(422, "Give web addresses that start with https:// or http://.")
    try:
        read = await read_all(slot, urls)
    except (web.WebUnavailable, *web.DROPPED) as exc:
        detail = str(exc) if isinstance(exc, web.WebUnavailable) else f"Chrome did not answer ({type(exc).__name__})"
        log.warning("Pages could not be read on %s: %s", slot, detail)
        raise HTTPException(503, f"The pages could not be read: {detail}.") from None
    return {"pages": core.scrub(read, core.redactions.get(slot, set()))}
