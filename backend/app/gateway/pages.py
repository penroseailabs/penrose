"""A page penrose wrote, looked at on the phone.

Reading and using the web's own pages is the Web app's (android/apps/web), which runs on the phone.
"""

import asyncio
import contextlib
import logging
import time

import websockets
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import core, web

router = APIRouter()
log = logging.getLogger("gateway.pages")

BLANK = "about:blank"




# --- a page penrose wrote, looked at on the phone ----------------------------------------------------------------
# The orchestrator writes a page (write_file) without ever seeing it: a four-column table that is three words wide on
# a phone, a picture that does not show, a footer in 9 px type. Its reader opens it on a phone, so it is drawn here,
# in a hidden tab of the phone's own Chrome at a phone's size, and measured: what sticks out past the screen's edge,
# the pictures that did not show, type too small to read, links to a part of the page that is not there, how many
# screens long it is. No phone agent, no screen, about two seconds. The page is put in the tab as it is
# (`Page.setDocumentContent`): Chrome on the phone refuses file:// addresses, and nothing is kept on the phone.
PHONE_VIEW = {"width": 412, "height": 915, "deviceScaleFactor": 1, "mobile": True}
CHECK_SECONDS = 20
SMALL_TYPE = 11  # px: below this, a phone's reader zooms
WRAPPED_LINES = 3  # a table cell wrapped to this many lines is a column too narrow; a third of them, a squeezed table
LONG_SCREENS = 4  # a page longer than this wants jump links to its parts

LOOK = """(async () => {
  await Promise.all(Array.from(document.images).map(i => i.decode().catch(() => 0)));
  const vw = innerWidth, said = s => (s || '').replace(/\\s+/g, ' ').trim().slice(0, 50);
  const name = el => el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') +
    (typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\\s+/).join('.') : '');
  const scrolls = el => { for (let p = el.parentElement; p; p = p.parentElement) {
    const o = getComputedStyle(p).overflowX; if ((o === 'auto' || o === 'scroll') && p.getBoundingClientRect().right <= vw + 1) return true; }
    return false; };
  const wide = [];
  for (const el of document.body.querySelectorAll('*')) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.right <= vw + 1 || scrolls(el) || wide.some(w => w.el.contains(el))) continue;
    wide.push({el, text: name(el) + ' ' + Math.round(r.width) + ' px wide' + (said(el.innerText) ? ' ("' + said(el.innerText) + '")' : '')});
  }
  const cramped = [];
  const lines = cell => { const r = document.createRange(); r.selectNodeContents(cell);
    return new Set(Array.from(r.getClientRects()).filter(x => x.width > 1).map(x => Math.round(x.top))).size; };
  for (const t of document.querySelectorAll('table')) {
    if (scrolls(t)) continue;
    const cols = Math.max(0, ...Array.from(t.rows).map(r => r.cells.length));
    const cells = Array.from(t.querySelectorAll('td')).filter(c => c.innerText.trim());
    const wrapped = cells.filter(c => lines(c) >= WRAPPED).length;
    if (cols > 2 && cells.length && wrapped / cells.length >= 0.3) cramped.push(name(t) + ': ' + cols + ' columns, ' +
      wrapped + ' of ' + cells.length + ' cells wrapped to ' + WRAPPED + '+ lines' +
      (t.rows[0] ? ' ("' + said(t.rows[0].innerText) + '")' : ''));
  }
  const small = new Map();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const el = n.parentElement; if (!n.textContent.trim() || !el || !el.getClientRects().length) continue;
    const size = parseFloat(getComputedStyle(el).fontSize);
    if (size < SMALL && !small.has(el)) small.set(el, Math.round(size * 10) / 10 + ' px: "' + said(el.innerText) + '"');
  }
  const pictures = Array.from(document.images);
  const missing = pictures.filter(i => !i.complete || !i.naturalWidth).map(i => (i.alt || i.src.slice(0, 60)));
  const web = pictures.filter(i => /^https?:/.test(i.getAttribute('src') || '')).map(i => i.getAttribute('src').slice(0, 80));
  const jumps = Array.from(document.querySelectorAll('a[href^="#"]')).map(a => a.getAttribute('href').slice(1)).filter(Boolean);
  const nowhere = jumps.filter(id => !document.getElementById(decodeURIComponent(id)) && !document.getElementsByName(id).length);
  return {viewport: !!document.querySelector('meta[name="viewport"]'), width: vw, screens: Math.round(document.documentElement.scrollHeight / innerHeight * 10) / 10,
    wide: wide.slice(0, 6).map(w => w.text), wide_count: wide.length, cramped: cramped.slice(0, 4), small: Array.from(small.values()).slice(0, 4),
    small_count: small.size, pictures: pictures.length, missing, web: web.slice(0, 4), jumps: jumps.length,
    nowhere: Array.from(new Set(nowhere)).slice(0, 6), links: document.querySelectorAll('a[href^="http"]').length};
})()""".replace("SMALL", str(SMALL_TYPE)).replace("WRAPPED", str(WRAPPED_LINES))


async def look_at(slot, html):
    """The page `html` drawn in a hidden tab of the phone's Chrome at PHONE_VIEW, measured by LOOK."""
    path = await web.reach(slot)
    keeper = asyncio.create_task(web.keep_unfrozen(slot))
    try:
        async with websockets.connect(f"ws://127.0.0.1:{web.ports[slot]}{path}", max_size=64 * 1024 * 1024,
                                      open_timeout=5, ping_interval=None) as ws:
            chrome = web.Browser(ws)
            target = await web.hidden_tab(slot, chrome, BLANK)
            try:
                session = (await chrome.call("Target.attachToTarget", {"targetId": target, "flatten": True}))["sessionId"]
                await chrome.call("Page.enable", session=session)
                await chrome.call("Emulation.setDeviceMetricsOverride", PHONE_VIEW, session=session)
                with contextlib.suppress(web.WebUnavailable):  # nothing a page holds may download to the phone
                    await chrome.call("Page.setDownloadBehavior", {"behavior": "deny"}, session=session)
                frame = (await chrome.call("Page.getFrameTree", session=session))["frameTree"]["frame"]["id"]
                await chrome.call("Page.setDocumentContent", {"frameId": frame, "html": html}, session=session, timeout=10)
                return await chrome.evaluate(session, LOOK, timeout=10)
            finally:
                with contextlib.suppress(Exception):
                    await chrome.call("Target.closeTarget", {"targetId": target}, timeout=2)
    finally:
        keeper.cancel()


def findings(look):
    """What LOOK measured, as {"problems": [...], "notes": [...], "seen": "..."}: problems are what the reader
    of the page on a phone would trip on; notes are what would make it better."""
    problems, notes = [], []
    if look.get("viewport") is False:
        problems.append('it has no <meta name="viewport" content="width=device-width, initial-scale=1">, so a phone '
                        "draws it as a computer screen, shrunk to a third")
    if look.get("wide"):
        problems.append(f"{look['wide_count']} part(s) stick out past the right edge of a {look['width']} px phone "
                        f"screen: {'; '.join(look['wide'])}. Make it fit: a table of more than three columns as cards, "
                        "or in a box that scrolls on its own (overflow-x: auto); long words and addresses wrap "
                        "(overflow-wrap: anywhere); widths in % or max-width, not px")
    if look.get("cramped"):
        problems.append(f"{len(look['cramped'])} table(s) are squeezed into the phone's width: {'; '.join(look['cramped'])}. "
                        "On a phone write each row as a card (a heading and label: value lines), or keep fewer columns")
    if look.get("missing"):
        problems.append(f"{len(look['missing'])} picture(s) did not show: {'; '.join(look['missing'][:4])}")
    if look.get("small"):
        problems.append(f"{look['small_count']} piece(s) of text are smaller than {SMALL_TYPE} px, too small to read "
                        f"on a phone: {'; '.join(look['small'])}")
    if look.get("nowhere"):
        problems.append("links to parts of the page that are not there: "
                        + ", ".join(f"#{n}" for n in look["nowhere"]) + " (give those parts that id)")
    if look.get("web"):
        notes.append(f"{len(look['web'])} picture(s) load from the web and show only online: {'; '.join(look['web'])}")
    if look.get("screens", 0) > LONG_SCREENS and not look.get("jumps"):
        notes.append(f"it is {look['screens']} screens long with no jump links to its parts")
    seen = (f"on a phone ({look.get('width')} px wide) it is {look.get('screens')} screens long, with "
            f"{look.get('pictures', 0)} picture(s) and {look.get('links', 0)} link(s) to the web")
    return {"problems": problems, "notes": notes, "seen": seen}


class CheckRequest(BaseModel):
    html: str = Field(min_length=1, max_length=4_000_000)


@router.post("/devices/{slot}/web/check-page")
async def check_page(slot: str, body: CheckRequest):
    """A page penrose wrote, drawn in a hidden tab of the phone's Chrome at a phone's size and measured:
    {"problems", "notes", "seen"} (`findings`). 503 when Chrome cannot be reached. Nothing on screen, nothing kept."""
    core.require_slot(slot)
    began = time.monotonic()
    try:
        look = await asyncio.wait_for(look_at(slot, body.html), CHECK_SECONDS)
    except TimeoutError:
        raise HTTPException(503, "The page was not drawn in time.") from None
    except (web.WebUnavailable, *web.DROPPED) as exc:
        detail = str(exc) if isinstance(exc, web.WebUnavailable) else f"Chrome did not answer ({type(exc).__name__})"
        raise HTTPException(503, f"The page could not be drawn: {detail}.") from None
    if not isinstance(look, dict):
        raise HTTPException(503, "The page could not be measured.")
    found = findings(look)
    log.info("page checked on %s in %.1f s: %s; %d problem(s)", slot, time.monotonic() - began, found["seen"],
             len(found["problems"]))
    return found

