"""The user's own browsing, for the orchestrator's `look_up`: what they searched for and the pages they went to on
their other devices, as Chrome keeps it on this phone.

Chrome signed in with history sync on keeps about 90 days of the account's visits in its History database on every
device, each visit marked with the device it was made on. That database is read as root through app_data.py (a
copy, taken again when Chrome wrote to it).

Chrome on the phone is asked to sync first (`freshen`), because left alone it does not: in the background Android
freezes it, and it had nothing newer than its last time on screen (2026-12-06: an article the user opened on their
own phone two minutes before asking about it was not there; Chrome had been frozen for five hours). A hidden tab on
chrome://sync-internals (web.py's kind: never on screen) presses its "Trigger GetUpdates", which is what Chrome
does itself when it comes to the front. Measured on the user's phone: Google answers in about 1.5 s with how many
updates it sent; Chrome keeps what it received in an open transaction and writes it to the database 10 s after
(its own commit timer), which shows as the database's journal file emptying. Only visits are worth that wait
(`unwritten`): every sync also has Chrome note how far it has synced, and waiting for that note made each look-up
take 15 s for a read that takes 0.3 s (2026-12-16). So a sync starts whenever the phone wakes and whenever the user
shows up (typing, the window or phone app coming up), seconds before any look-up. The first look-up after that gives
it FRESH_WAIT more, then reads what is there while the sync goes on; the ones that follow read what it brought, for
KEPT_SECONDS. A sync that cannot be made (Chrome's sync is off, Chrome does not answer) is never a reason to fail.

What a look-up gets, for each query, is only what has every word of it: never the history itself.
- the searches the user typed (Chrome's keyword_search_terms), one line per search with when and how often;
- the pages they went to, one line per site with its visits, days and the pages they returned to most, each
  with the day it was last opened and its address. A page has a word when its title, its site or the path of its
  address has it: a page behind a site's waiting screen is titled "Just a moment...", and only its address
  says what it is.

Left out:
- penrose's own browsing. A visit made on this phone carries no device, and those are never read. A visit made on
  another penrose phone signed in to the same account (a test phone, an earlier phone) carries that phone's sync
  id: every phone records its own id in own-chrome-devices.json when it is first searched, and the ids in that
  file are left out on all of them. Without this penrose would read its own searching as the user's interests.
- penrose's own app and pages that say nothing about an interest: search result pages (their words are the
  searches above), sign-in and verification pages, addresses on this computer or the home network, pages with no
  title.

A new request is also given what it brings to mind of this (runtime/related.py, `related` below). That must not
wait for the phone, so it is answered from what was last read, kept in memory: the searches and pages as above,
with the stems of their words. The phone is read again behind the answer, for the next request, and when it comes
up; a phone that is off, starting or busy is simply not read, and the request gets what is there, or nothing.

Measured on a test phone: thousands of visits, most of them synced from the account's other devices; after the
above, a few thousand visits of some hundreds of pages and searches. A two-word match takes 4 ms; the copy takes a second when
Chrome wrote since the last one (6.6 MB).
"""

import asyncio
import contextlib
import json
import logging
import re
import sqlite3
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..config import settings
from ..store import rarity, stems_of
from . import app_data, core, sleep, watch, web

router = APIRouter()
log = logging.getLogger("gateway.history")

CHROME = "com.android.chrome"
FOLDER = "app_chrome/Default"
LINES = 30  # of one look-up, shared between its queries
TITLES = 3  # pages named on one line of a site
TITLE_CHARS = 70
ADDRESS_CHARS = 120  # a longer address is given without its query string
CHROME_EPOCH = 11644473600  # Chrome counts microseconds from 1601

# Visits made on other devices (this phone's own have no originator) whose page has every word, newest first; a
# search result page is not a page here. The words are matched again on the title and the site alone (below): an
# address's query string matches anything.
PAGES = """SELECT u.url, u.title, v.visit_time, v.originator_cache_guid FROM visits v JOIN urls u ON u.id = v.url
WHERE v.originator_cache_guid != '' AND NOT EXISTS (SELECT 1 FROM keyword_search_terms k WHERE k.url_id = u.id)
AND {every} ORDER BY v.visit_time DESC"""
SEARCHES = """SELECT k.normalized_term, v.visit_time, v.originator_cache_guid FROM keyword_search_terms k
JOIN visits v ON v.url = k.url_id WHERE v.originator_cache_guid != '' AND {every} ORDER BY v.visit_time DESC"""

SIGN_IN = re.compile(r"(^|\.)(accounts|login|signin|auth|sso|id|oauth|secure)\.|/(login|signin|sign-in|oauth|sso|auth|checkpoint|challenge)\b", re.I)
LOCAL = re.compile(r"localhost|[\d.]+|\[[\da-f:]+\]|.*\.(local|lan|home|internal)", re.I)
OWN_ID = re.compile(r'"cache_guid":"([^"]{8,64})"')

recorded = set()  # slots whose own sync id is in the file
RELATED_LINES = 5  # of what a new request brings to mind
RELATED_ITEMS = 8  # the searches and pages those lines are made from
known = {}  # slot -> Known: its history as last read, for `related`
reading = {}  # slot -> the read under way


class SearchRequest(BaseModel):
    queries: list[str] = Field(min_length=1, max_length=6)


def words(query):
    """The words of a search: all of them must be there (the rule the notification log is searched by)."""
    return list(dict.fromkeys(w.lower() for w in re.findall(r"[^\W_]+", query or "", re.UNICODE) if len(w) > 1))[:8]


def own_file():
    return settings.user_dir / "gateway" / "own-chrome-devices.json"


def own_ids():
    """The sync ids of penrose's own phones: {id: {"phone", "added"}}. An id may be added by hand for a phone this
    computer never ran."""
    try:
        return json.loads(own_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


async def own_devices(slot):
    """The ids to leave out, with this phone's own recorded the first time it is searched (Chrome keeps it in its
    Preferences, one per account that ever synced here)."""
    known = own_ids()
    if slot not in recorded:
        found = OWN_ID.findall(await app_data.sh(slot, f"grep -o '\"cache_guid\":\"[^\"]*\"' /data/data/{CHROME}/{FOLDER}/Preferences 2>/dev/null"))
        fresh = [guid for guid in dict.fromkeys(found) if guid not in known]
        if fresh:
            known.update({guid: {"phone": core.slots.get(slot, slot), "added": int(time.time())} for guid in fresh})
            own_file().parent.mkdir(parents=True, exist_ok=True)
            own_file().write_text(json.dumps(known, indent=1), encoding="utf-8")
        if found:
            recorded.add(slot)
    return set(known)


def path_words(url):
    """The words in the path of an address ("/news/best-electric-kettle-2026" -> "news best electric kettle"). Not
    its query string, which matches anything; and no numbers or ids."""
    return " ".join(re.findall(r"[^\W\d_]{3,}", unquote(urlsplit(url or "").path))).lower()


def address(url):
    """A page's address as a line gives it: whole, or without its query string when that makes it long."""
    if len(url) <= ADDRESS_CHARS:
        return url
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def page_of(url, title, found):
    """(site, title) of a visit that says something about what the user looked at and has every word (in its
    title, its site or the path of its address), else None."""
    parts = urlsplit(url or "")
    host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    name = re.sub(r"^\(\d+\+?\)\s*", "", " ".join((title or "").split()))  # "(3) Inbox": the counter is not the page
    name = re.sub(rf"^{re.escape(host)}\s*:\s*", "", name, flags=re.I)  # "Amazon.com: ...": the line names the site
    if parts.scheme not in ("http", "https") or not host or LOCAL.fullmatch(host):
        return None
    own = {urlsplit(origin).hostname for origin in (settings.public_origin, settings.companion_origin) if origin}
    if host in own or (host.endswith(".workers.dev") and host.startswith("relay-companion")):
        return None  # penrose's own window and phone app
    if host.startswith("google.") and parts.path.startswith(("/search", "/url")):
        return None
    if SIGN_IN.search(host + parts.path) or not name or name.lower() in (host, (url or "").lower()):
        return None
    text = f"{name} {host} {path_words(url)}".lower()
    return (host, name) if all(word in text for word in found) else None


def local_day(visit_time, zone):
    return datetime.fromtimestamp(visit_time / 1_000_000 - CHROME_EPOCH, zone)


def zone_of(offset):
    """The phone's time zone from `date +%z` ("+0530")."""
    match = re.fullmatch(r"([+-])(\d\d)(\d\d)", (offset or "").strip())
    minutes = (int(match[2]) * 60 + int(match[3])) * (-1 if match[1] == "-" else 1) if match else 0
    return timezone(timedelta(minutes=minutes))


def plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def shown(title):
    """A page's title as a line shows it: without the marks the line itself uses, and cut at a word, with an
    ellipsis, when it is longer than a line has room for."""
    title = title.replace("|", "-").replace(";", ",")
    if len(title) <= TITLE_CHARS:
        return title
    return title[:TITLE_CHARS].rsplit(" ", 1)[0].rstrip(" ,-:(") + "…"


def same_page(name):
    """What makes two titles one page: the words as they are shown (a store writes one product several ways, and
    what differs past the part a line shows makes no difference to its reader)."""
    return re.sub(r"[\W_]+", " ", name.lower()).strip()[:TITLE_CHARS - 10].strip()


def candidates(found, pages, searches, own, zone, seen):
    """What a query could list, best first, as ([(line, keys)] of searches, [(line, keys)] of sites): the searches
    the user typed that have its words, newest first, and the sites, the ones returned to on most days first. A
    site's line names its three most visited pages; a site with more gets further lines, every site's first line
    before any site's second. `keys` are what a line lists; `seen` holds what an earlier query of the same look-up
    listed, which is not listed again."""
    typed = {}
    for term, at, guid in searches:
        if guid in own or ("search", term) in seen:
            continue
        entry = typed.setdefault(term, {"last": at, "times": 0})
        entry["times"] += 1
    sites = defaultdict(dict)
    for url, title, at, guid in pages:
        page = None if guid in own else page_of(url, title, found)
        if not page or (page[0], same_page(page[1])) in seen:
            continue
        host, name = page
        entry = sites[host].setdefault(same_page(name), {"title": name, "visits": 0, "days": set(), "last": at, "url": url})
        entry["visits"] += 1
        if len(url) < len(entry["url"]):  # the same page under several addresses: the one without the tracking
            entry["url"] = url
        entry["days"].add(local_day(at, zone).date())

    def rank(pages):
        return (-len(set().union(*(p["days"] for p in pages))), -sum(p["visits"] for p in pages), -max(p["last"] for p in pages))

    chunks = []  # (round, the site's rank, line, keys)
    for order, (host, by_name) in enumerate(sorted(sites.items(), key=lambda site: rank(site[1].values()))):
        listed = sorted(by_name.values(), key=lambda p: (-len(p["days"]), -p["visits"], -p["last"]))
        for start in range(0, len(listed), TITLES):
            # Each page with the day it was last opened: a date on the site's line was read as every page's.
            titles = "; ".join(f"{shown(p['title'])} ({local_day(p['last'], zone):%d %b}) {address(p['url'])}"
                               for p in listed[start:start + TITLES])
            if start:
                line = f"{host}, more: {titles}"
            else:
                days = set().union(*(p["days"] for p in listed))
                line = f"{host} · {plural(sum(p['visits'] for p in listed), 'visit')} on {plural(len(days), 'day')}: {titles}"
            chunks.append((start // TITLES, order, line, [(host, same_page(p["title"])) for p in listed[start:start + TITLES]]))
    chunks.sort(key=lambda chunk: chunk[:2])
    return ([(f"searched {local_day(entry['last'], zone):%d %b}" + (f" · x{entry['times']}" if entry["times"] > 1 else "")
              + f" · {term}", [("search", term)]) for term, entry in typed.items()],
            [(line, keys) for _, _, line, keys in chunks])


def found_lines(found, pages, searches, own, zone, share, seen):
    """A query's lines, at most `share` (a third of them for the searches, the rest for the sites; what one does
    not use, the other may), and what it could list beyond them."""
    typed, sites = candidates(found, pages, searches, own, zone, seen)
    for_searches = min(len(typed), max(share // 3, share - len(sites)))
    for_sites = min(len(sites), share - for_searches)
    taken, more = typed[:for_searches] + sites[:for_sites], sites[for_sites:] + typed[for_searches:]
    for _, keys in taken:
        seen.update(keys)
    return [line for line, _ in taken], more


async def history(slot, queries):
    """[{"query", "found"} or {"query", "error"}] for each query: the lines of the user's own browsing that have
    its words ("" when none). One read of Chrome's database for all of them."""
    await fresh(slot)
    own = await own_devices(slot)
    specs, asked = {}, {}
    for index, query in enumerate(queries):
        if found := words(query):
            asked[index] = found
            likes = [f"%{word}%" for word in found]
            specs[f"pages{index}"] = [PAGES.format(every=" AND ".join("(u.title LIKE ? OR u.url LIKE ?)" for _ in found)),
                                      [like for like in likes for _ in (0, 1)]]
            specs[f"searches{index}"] = [SEARCHES.format(every=" AND ".join("k.normalized_term LIKE ?" for _ in found)), likes]
    if not specs:
        return [{"query": query, "found": ""} for query in queries]
    answer = await app_data.query(slot, app_data.Query(package=CHROME, file="History", folder=FOLDER, queries=specs))
    if not answer.get("ok"):
        raise HTTPException(404, "Chrome keeps no history on this phone.")
    zone, share, seen = zone_of(answer.get("utc_offset")), max(LINES // len(asked), 1), set()
    lines, more, errors = {}, {}, {}
    for index, found in asked.items():
        pages, searches = answer["results"][f"pages{index}"], answer["results"][f"searches{index}"]
        if problem := pages.get("error") or searches.get("error"):
            errors[index] = f"Chrome's history could not be read ({problem[:120]})"
        else:
            lines[index], more[index] = found_lines(found, pages["rows"], searches["rows"], own, zone, share, seen)
    # The lines a query did not use go to the ones that have more to list, in the order asked.
    spare = LINES - sum(len(found) for found in lines.values())
    for index, rest in more.items():
        for line, keys in rest:
            if spare <= 0:
                break
            if not seen.issuperset(keys):  # an earlier query's extra lines may have listed it meanwhile
                seen.update(keys)
                lines[index].append(line)
                spare -= 1
    return [{"query": query, "error": errors[index]} if index in errors else {"query": query, "found": "\n".join(lines.get(index, []))}
            for index, query in enumerate(queries)]


@router.post("/devices/{slot}/history/search")
async def search(slot: str, body: SearchRequest):
    """What the user searched for and the pages they went to on their other devices, for each query's words:
    {"results": [{"query", "found"} or {"query", "error"}]}. 404 when Chrome keeps no history here, 503 when it
    could not be copied. Read-only: no lease, nothing on screen, nothing synced."""
    core.require_slot(slot)
    queries = [q.strip()[:200] for q in body.queries if q.strip()]
    if not queries:
        raise HTTPException(422, "Give at least one query.")
    return {"results": core.scrub(await history(slot, queries), core.redactions.get(slot, set()))}


# --- Chrome's history brought up to date -------------------------------------------------------------------------

SYNC_PAGE = "chrome://sync-internals/"
PAGE_SECONDS = 3  # for the page to show Chrome's sync state
SYNC_SECONDS = 6  # for Google to answer the sync
APPLY_SECONDS = 1.5  # for Chrome to start writing what it received
COMMIT_SECONDS = 12  # for Chrome to finish writing it (its own timer: 10 s after the first change)
RECENT_SECONDS = 15  # a look-up takes a sync that began this recently
# The least Chrome's journal holds once a visit waits to be written. It keeps each database page as it was before the
# write, and a visit changes six at least (its table, that table's four indexes, sqlite_sequence): 25,136 bytes on a
# copy of the phone's database. The note of how far Chrome has synced changes two (8,720).
VISIT_JOURNAL = 5 * (4096 + 8)
KEPT_SECONDS = 120  # a look-up reads what a sync brought this long without another, unless the user showed up since
PRESENCE_SECONDS = 60  # the user showing up starts one only when none began in this time
# The longest a look-up waits for one: no longer than its Google search takes anyway. A visit that came is written ten
# seconds later or, in the background, not for minutes (2026-12-16: one stayed pending ten minutes, until Chrome had
# been on screen), so waiting for that held every look-up 15 to 20 s and mostly ended without it.
FRESH_WAIT = 3
NO_SYNC_SECONDS = 600  # a Chrome whose sync is off is not asked again for this long

syncing = {}  # slot -> (when it began, its task, whose result says whether Chrome synced)
showed = {}  # slot -> when the user last showed up
unsynced = {}  # slot -> until when not to ask: Chrome's sync is off there

# "Active" once the page shows that Chrome's sync runs; another state ("Disabled", "Paused"...) when it shows that
# it does not; "" while the page has not said.
SYNC_STATE = """(() => {
  if (document.readyState !== 'complete' || !document.getElementById('trigger-refresh')) return '';
  const m = /Transport State\\s*([^\\n]*)/.exec(document.body.innerText);
  return m ? m[1].trim() : '';
})()"""
# Note what Chrome tells the page from here on: each answer of Google's ("GetUpdates Response", "Received 21
# update(s).") and each new state ("Last Synced: Just now", which follows the answer).
SYNC_WATCH = """(() => {
  const seen = window.__relaySync = [];
  const own = cr.webUIListenerCallback;
  cr.webUIListenerCallback = function (name, ...rest) {
    try {
      if (name === 'onProtocolEvent') seen.push([String(rest[0].type), String(rest[0].details || ''), performance.now()]);
      if (name === 'onAboutInfoUpdated') seen.push(['state', '', performance.now()]);
    } catch (e) {}
    return own.apply(this, [name, ...rest]);
  };
  document.getElementById('trigger-refresh').click();
  return true;
})()"""
# -1 until Google has answered and Chrome has taken the answer in (its state follows, or 0.7 s passed); then how
# many updates came, of any kind (1 for an answer that does not say).
SYNC_DONE = """(() => {
  const seen = window.__relaySync || [];
  const answers = seen.filter(e => e[0] === 'GetUpdates Response');
  if (!answers.length) return -1;
  const last = answers[answers.length - 1][2];
  if (!seen.some(e => e[0] === 'state' && e[2] >= last) && performance.now() - last < 700) return -1;
  return answers.reduce((n, e) => { const m = /(\\d+)/.exec(e[1]); return n + (m ? +m[1] : 1); }, 0);
})()"""


async def unwritten(slot):
    """Whether Chrome holds visits it has not written to its database yet: its journal file is as large as one makes
    it (it is emptied at each commit; a Chrome that Android froze in between keeps it until it runs again)."""
    size = (await app_data.sh(slot, f"stat -c %s /data/data/{CHROME}/{FOLDER}/History-journal 2>/dev/null")).strip()
    return size.isdigit() and int(size) >= VISIT_JOURNAL


async def until(chrome, session, expression, seconds, pending):
    """The page's answer to `expression` once it is no longer `pending`; `pending` when `seconds` passed."""
    deadline = time.monotonic() + seconds
    while True:
        with contextlib.suppress(web.WebUnavailable, TimeoutError):  # between documents nothing answers
            if (value := await chrome.evaluate(session, expression, timeout=2)) != pending and value is not None:
                return value
        if time.monotonic() > deadline:
            return pending
        await asyncio.sleep(0.1)


async def sync(slot):
    """Have Chrome on the phone sync now and write its history: "synced", or "off" when its sync does not run.
    Chrome stays unfrozen until it has written (web.browser), or its commit timer would not run."""
    async with web.browser(slot) as chrome:
        target = await web.hidden_tab(slot, chrome, SYNC_PAGE)
        try:
            session = (await chrome.call("Target.attachToTarget", {"targetId": target, "flatten": True}))["sessionId"]
            state = await until(chrome, session, SYNC_STATE, PAGE_SECONDS, "")
            if state != "Active":
                if state:  # the page said so; one that said nothing is asked again next time
                    unsynced[slot] = time.monotonic() + NO_SYNC_SECONDS
                return "off"
            await chrome.evaluate(session, SYNC_WATCH)
            received = await until(chrome, session, SYNC_DONE, SYNC_SECONDS, -1)
            if received < 0:
                raise web.WebUnavailable("Google did not answer Chrome's sync")
            # What came may be history: Chrome starts writing it at once. And an earlier sync's may still wait.
            deadline = time.monotonic() + (APPLY_SECONDS if received else 0)
            while not (waiting := await unwritten(slot)) and time.monotonic() < deadline:
                await asyncio.sleep(0.2)
            deadline = time.monotonic() + COMMIT_SECONDS
            while waiting and time.monotonic() < deadline:
                await asyncio.sleep(0.3)
                waiting = await unwritten(slot)
            return "synced"
        finally:
            with contextlib.suppress(Exception):
                await chrome.call("Target.closeTarget", {"targetId": target}, timeout=2)


def freshen(slot, recent=RECENT_SECONDS):
    """Start bringing Chrome's history on the phone up to date, unless that is under way or began less than
    `recent` seconds ago; the task doing it (None when the phone is not up or Chrome's sync is off). Never
    raises, and neither does the task."""
    began, task = syncing.get(slot, (0, None))
    if task and (not task.done() or time.monotonic() - began < recent):
        return task
    if not watch.ready(slot) or time.monotonic() < unsynced.get(slot, 0):
        return None

    async def run():
        try:
            if await sync(slot) == "synced":
                read_behind(slot)  # what a new request brings to mind is made from the same history
                return True
        except Exception as exc:  # Chrome did not answer, the phone went away: what is there is read
            log.warning("%s: Chrome's history was not brought up to date: %s", slot, str(exc)[:200] or type(exc).__name__)
        return False

    task = asyncio.create_task(run())
    syncing[slot] = (time.monotonic(), task)
    return task


def kept(slot):
    """Whether what the last sync brought still stands: Chrome synced, less than KEPT_SECONDS ago, and the user has
    not shown up since (a sync that began up to PRESENCE_SECONDS before they did counts, as it does for showed_up)."""
    began, task = syncing.get(slot, (0, None))
    return (task is not None and task.done() and not task.cancelled() and task.result()
            and time.monotonic() - began < KEPT_SECONDS and began > showed.get(slot, 0) - PRESENCE_SECONDS)


async def fresh(slot):
    """Wait for Chrome's history on the phone to be brought up to date: not at all when the last sync still stands
    (`kept`), else for one that began in the last RECENT_SECONDS or is started now, FRESH_WAIT at most."""
    if kept(slot):
        return
    if task := freshen(slot):
        await asyncio.wait({task}, timeout=FRESH_WAIT)


def showed_up(slot):
    """The phone woke, or the user is about to ask for something: sync now, so the look-up that follows waits
    for nothing."""
    showed[slot] = time.monotonic()
    freshen(slot, PRESENCE_SECONDS)


sleep.on_wake(showed_up)


# --- what a new request brings to mind ------------------------------------------------------------------------


class RelatedRequest(BaseModel):
    words: dict[str, float] = Field(min_length=1, max_length=40)
    least: float = Field(gt=0)


class Known:
    """A phone's history as last read: each search the user typed and each page they went to on their other
    devices, with its visits and the stems of its words (a page's are its title's and its site's)."""

    def __init__(self, stamp, own, zone, pages, searches):
        self.stamp, self.own, self.zone = stamp, own, zone
        items = {}
        for url, title, at, guid in pages:
            if guid not in own and (page := page_of(url, title, [])):
                item = items.setdefault(("page", page[0], same_page(page[1])),
                                        {"text": f"{page[1]} {page[0]} {path_words(url)}", "visits": []})
                item["visits"].append((url, title, at, guid))
        for term, at, guid in searches:
            if guid not in own:
                items.setdefault(("search", term), {"text": term, "visits": []})["visits"].append((term, at, guid))
        self.kinds = [key[0] for key in items]
        self.visits = [item["visits"] for item in items.values()]
        self.having = defaultdict(list)  # stem -> the items that have it
        for index, stems in enumerate(stems_of([item["text"] for item in items.values()])):
            for stem in stems:
                self.having[stem].append(index)

    def brought(self, weights, least):
        """The lines for a request, as a look-up's are written. `weights`: {a word of the request: how much it
        tells among the user's conversations}. In a search or a page the word weighs that, or less when many of
        them have it (store.rarity); one is taken when its words weigh `least` together, the heaviest first."""
        score = defaultdict(float)
        for (_, common), stems in zip(weights.items(), stems_of(list(weights)), strict=True):
            got = set.intersection(*(set(self.having.get(stem, ())) for stem in stems)) if stems else set()
            for index in got:
                score[index] += min(rarity(len(got), len(self.kinds)), common)
        best = sorted((i for i in score if score[i] >= least), key=lambda i: (-score[i], i))[:RELATED_ITEMS]
        pages = sorted((visit for i in best if self.kinds[i] == "page" for visit in self.visits[i]), key=lambda v: -v[2])
        searches = sorted((visit for i in best if self.kinds[i] == "search" for visit in self.visits[i]), key=lambda v: -v[1])
        return found_lines([], pages, searches, set(), self.zone, RELATED_LINES, set())[0]


async def read(slot):
    """Read the phone's history into `known`. Nothing here is waited for by a request."""
    own = await own_devices(slot)
    answer = await app_data.query(slot, app_data.Query(package=CHROME, file="History", folder=FOLDER, queries={
        "pages": [PAGES.format(every="1"), []], "searches": [SEARCHES.format(every="1"), []]}))
    if not answer.get("ok") or any(part.get("error") for part in answer["results"].values()):
        return
    if (had := known.get(slot)) and (had.stamp, had.own) == (answer["stamp"], own):
        return  # Chrome wrote nothing since
    pages, searches = answer["results"]["pages"]["rows"], answer["results"]["searches"]["rows"]
    known[slot] = await asyncio.to_thread(Known, answer["stamp"], own, zone_of(answer.get("utc_offset")), pages, searches)


def read_behind(slot):
    """Start reading the phone's history again, unless a read is under way or the phone is not up."""
    if slot in reading or not watch.ready(slot):
        return

    async def run():
        try:
            await read(slot)
        except Exception as exc:  # the phone went away, Chrome is not set up: the next request tries again
            log.info("%s: Chrome's history was not read: %s", slot, str(exc)[:200])
        finally:
            reading.pop(slot, None)

    reading[slot] = asyncio.create_task(run())


async def came_up(slot):
    read_behind(slot)


watch.on_ready(came_up)


@router.post("/history/related")
async def related(body: RelatedRequest):
    """What a new request brings to mind of the user's own browsing: {"lines": [...]}, from the history as last
    read. Answered at once: the phone is not asked, and is read again behind the answer. Not a request on a
    phone (no slot in its path): it wakes none and waits for none."""
    lines = []
    for slot in core.slots:
        if not lines and (had := known.get(slot)):
            try:
                lines = core.scrub(had.brought(body.words, body.least), core.redactions.get(slot, set()))
            except sqlite3.OperationalError:  # no FTS5 to stem the words with
                lines = []
        read_behind(slot)
    return {"lines": lines}
