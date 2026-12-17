"""Pages shown by Chrome itself (tabs and Custom Tabs). Chrome draws them in its own compositor
view, not an android.webkit.WebView, so the bridge inside Chrome sees one opaque "Web View" box
and Web.java cannot reach the page. Chrome's DevTools socket (@chrome_devtools_remote, open while
adb is enabled) can: this runs the bridge's own page script (web.js) in the visible tab with
Runtime.evaluate and grafts its answer under that box, in the same node format Web.java produces
for WebViews, so the phone agent reads and acts on Chrome pages exactly like WebView pages.

Handles of Chrome DOM elements are strings ("cdp:<epoch>:<id>"; "cdp:root" is the page itself),
so XposedDevice.call routes their commands here instead of to the bridge. A tap is a trusted touch
dispatched through DevTools (Input.dispatchTouchEvent); if the page saw no input event at all, a
script click is used instead, the same rule as Web.java.

A cross-origin frame (a payment gateway's checkout sheet, an embedded map) is blank to the page's own
script, but DevTools runs the same script inside the frame's own execution context (Runtime.enable lists
one per frame of the tab), so its nodes hang under the frame's box as if the page had drawn them, with
handles "cdp:<epoch>:<id>:<frame>". A frame Chrome runs in another process is not among those contexts, and
Chrome does that more often than it seems: on Android it isolates every site the user has typed a password
into, among others, so on a shop the user is signed in to, the payment gateway's sheet is such a frame.
DevTools reaches it as a session of the tab's own connection (Target.setAutoAttach, `Tab.remote`), with its
own frame tree and contexts, and the same script runs there. Frames inside frames (a card field inside a
checkout sheet) are read the same way, each from the document that holds it, a few levels deep. A touch
needs none of this: sent to the page, Chrome passes it to whichever frame is under the point.

What a tap sets off, the page itself cannot tell: a link or a form that asks the server for the next page leaves
the old page on screen, answering no more questions, until that page arrives, and a button that sends a request
(add to cart) looks the same before and after until the answer comes. Chrome tells both. Its Page events say
when the tab has asked for another document and when that document arrives (`Tab.pending`): until then the tab is
read as "the next page has not arrived yet", never as a failed tap or an empty page. Its Network events, switched
on for a moment around each tap, say which requests the page sent in answer and whether they were answered
(`Tab.waiting`). Both reach the phone agent as the screen still loading (screen.loading), which waits a little
and then says what is outstanding, so the same tap is not sent twice.

What can be tapped is asked of Chrome too: the page script takes Chrome's own list of an element's listeners
(getEventListeners, there only for DevTools) and counts an element the page listens to for clicks as a control,
whatever its tag (web.js heardControl). A WebView read by Web.java has no such list and goes by markup.

Typing is real keys too (`type_text`): the field is focused (by script, and by a trusted tap when that leaves it
unfocused: a frame of another site cannot take the focus by script), the selection is put where the text goes
(over all of it to replace, the caret at an end to add), and the text is sent as key presses (Input.dispatchKeyEvent)
or, when long or keyless, as one Input.insertText, which Chrome hands to the focused frame. The page sees what a
keyboard makes, so an autocomplete opens, a mask formats and a phone field keeps the country code it holds. A script
write (web.js setValue) is the fallback when the keys changed nothing. Enter is a real key the same way.

Cookie banners: every tab this attaches to gets autoconsent.js (DuckDuckGo autoconsent, set to reject)
registered to run at the start of each new document, so on the pages that tab loads next the site's
consent popup is answered before it shows. The page already open when the tab is first attached gets
it once at the next look. The registration lasts as long as this connection to the tab.

Chrome reads its command line (--disable-fre) and opens the socket only when set up for it:
provision/adbui.py chrome_debug_setup does that at boot.
"""

import asyncio
import contextlib
import itertools
import json
import re
import time
from pathlib import Path

import httpx
import websockets

from .screen import WEBVIEW_HANDLE, devtools_handle  # noqa: F401  (handles read over DevTools)

WEB_JS = Path(__file__).resolve().parent / "web.js"
SCRIPT_VERSION = "15"  # Web.SCRIPT_VERSION: both install window.__relay under this version
NO_SCRIPT = "relay:no-script"  # what a call answers in a document that does not hold the script yet (Chrome.scripted)
CONSENT_JS = Path(__file__).resolve().parent / "autoconsent.js"  # a build of @duckduckgo/autoconsent, see NOTICE
REJECT_COOKIE_BANNERS = True
FRAME_DEPTH = 4  # frames inside frames that are read: a frame of the page, a frame inside that one, and so on
FRAMES_KEPT = 48  # frames whose handles still work: those of the last looks
CHROME = "com.android.chrome"
SOCKET = "chrome_devtools_remote"
EVAL_MS = 2500
LOAD_WAIT = 1.5  # seconds a look waits for a page that is still loading its document
ARRIVE_WAIT = 1.0  # seconds a look waits for a page the tab has asked for, before reading it as not yet arrived
REQUEST_WINDOW = 0.5  # seconds after a tap reached the page in which a request the page sends counts as the tap's
REQUEST_WATCH = 20.0  # seconds a tap's requests are followed; one unanswered for longer is the page's own business
PENDING_TRUST = 15.0  # seconds a tab waiting for its next page is taken to be still in front before the others are asked
# Seconds after an action within which its look waits for the requests it started (XHR/fetch to its own site) and for
# what it opened empty to fill (web.js filled); a request that outlives it just ends the wait (settle_after).
LOADS_MAX = 3.5
SETTLE_MAX = 1.5  # seconds the look after an action waits at most for the page to stop moving (settle_after)
AFTER_FRESH = 5.0  # seconds after an action within which its look still waits for the page to settle
TYPED_FIRST = 0.6  # seconds the look after typing waits for an autocomplete's first suggestions (later ones: next look)
NEW_TAB_WAIT = 2.0  # seconds a look waits for the tab a tap opened to come to the front
TOUCH_WAIT = 6.0  # seconds Chrome may take to answer a touch while the page is busy handling it
CONFIRM_MORE = 4.0  # seconds a busy page is given to answer once more whether an action it took was delivered (act slow)
TOUCH_UP_WAIT = 1.0  # seconds the finger's lifting is waited for: it is queued behind the touch, which was waited for
PICKER_WAIT = 3.0  # seconds a tap on a file input waits for Android's picker (or its permission dialog) to come up
ARIA_PRESSES = 200  # arrow keys sent at most to bring an ARIA slider to a number
BACK_HELD = 120.0  # seconds within which a second Back on a tab with no earlier page goes through (web_key)
PANE_FLAGS = {"up": "can_scroll_up", "down": "can_scroll_down", "left": "can_scroll_left", "right": "can_scroll_right"}
CHOOSE_OPEN_WAIT = 0.4  # seconds a custom list just opened by a tap is given to draw its options (choose)
CLOSED_MAX = 50  # closed shadow roots handed to the page script per read at most (adopt_closed)
UNSTARTED = 2.0  # seconds after which a page the tab asked for and never started loading is no longer awaited
REQUEST_KINDS = {"XHR", "Fetch"}  # what a script sends; a document is a navigation, a picture or a ping is neither
# The page script's dump, with Chrome's list of listeners handed in (there only when DevTools asks for it).
DUMP = "dump({{scope:{scope!r},listeners:typeof getEventListeners==='function'?getEventListeners:null}})"
MAX_TABS = 5  # tabs kept open; older ones are closed whenever Chrome is on screen (nothing else closes them)
# Bridge commands that act on one DOM element (Server.WEB_COMMANDS).
READS = {"web_page", "capture", "where", "text", "link"}  # commands that change nothing on the page
WEB_COMMANDS = {"click", "long_click", "set_text", "insert_text", "select", "scroll", "ime_action", "focus", "web_page"}
KEYS_MAX = 40  # characters typed key by key; longer text goes in as one insertText (each key is two round trips)
FRAME_LOAD_WAIT = 4.0  # seconds the look after an action waits for a document the action loads into a frame
PACE_PROBE = 3  # first keys that each wait for the page to handle them (paced_keys): a mask shows itself by then
KEYED_WAIT = 2.0  # seconds a key's handling is waited for (web.js keyed holds at most 0.35 s; more is a busy page)
# The US keyboard's keys for the characters a short text is typed with: (code, keyCode). A shifted character is
# its unshifted key with Shift; any other character has no key and the text goes in with insertText.
KEY_CODES = {" ": ("Space", 32), "-": ("Minus", 189), "=": ("Equal", 187), "[": ("BracketLeft", 219),
             "]": ("BracketRight", 221), "\\": ("Backslash", 220), ";": ("Semicolon", 186), "'": ("Quote", 222),
             ",": ("Comma", 188), ".": ("Period", 190), "/": ("Slash", 191), "`": ("Backquote", 192)}
SHIFTED = dict(zip("!@#$%^&*()_+{}|:\"<>?~", "1234567890-=[]\\;',./`"))
# Named keys for ChromePages.key: key -> (code, keyCode). Enter and Tab also carry their text, as a keyboard sends.
NAMED_KEYS = {"Backspace": ("Backspace", 8), "Tab": ("Tab", 9), "Enter": ("Enter", 13), "Escape": ("Escape", 27),
              "PageUp": ("PageUp", 33), "PageDown": ("PageDown", 34), "End": ("End", 35), "Home": ("Home", 36),
              "ArrowLeft": ("ArrowLeft", 37), "ArrowUp": ("ArrowUp", 38), "ArrowRight": ("ArrowRight", 39),
              "ArrowDown": ("ArrowDown", 40), "Delete": ("Delete", 46)}
KEY_TEXT = {"Enter": "\r", "Tab": "\t"}
MODIFIERS = {"alt": 1, "ctrl": 2, "meta": 4, "shift": 8}  # Input.dispatchKeyEvent's modifier bits
# A link Chrome was handed (ops op_open) is waited for until its page can be read, at most OPEN_WAIT seconds: long
# enough for most pages on a slow phone, short enough that a page which takes longer is the agent's to wait_for.
OPEN_WAIT = 10.0
# What a look or an action says when the page in front does not answer in time (its main thread busy building a heavy
# page): read as an empty page or a gateway error, it was reloaded, which starts the work over.
BUSY = "the page is busy and has not answered yet: wait_for it, do not reload"
# The look after a tap that navigated waits at most NAV_WAIT for the next page's content: longer, and the look reads
# it as "the next page has not arrived yet" (screen.loading), which the runtime's own loading wait goes on from.
NAV_WAIT = 5.0
EMPTY_GRACE = 2.0  # seconds a loaded page with no content is given to draw it by script (an app's empty #root)
SLICE = 0.5  # seconds one of those waits holds the tab's connection at most: a look beside it waits no longer
# Has the page's content come? One slice of at most `ms` (SLICE: the tab's connection is not held longer, so a look
# beside it is not blocked): "content" once the document is parsed and shows text or a visible picture, field or
# button; "blank" for a tab still on its first blank document; else "wait" with the document's state, and the caller
# asks again (page_ready, which also gives a loaded page that stays empty EMPTY_GRACE). Woken by the page's changes.
OPENED_JS = r"""function(ms){return new Promise(function(resolve){
var t0=Date.now(), done=false, timer=null, due=0, obs=null;
var text=function(){var b=document.body;return b?(b.innerText||'').replace(/\s+/g,' ').trim().length:0;};
var shown=function(){var all=document.querySelectorAll('img,svg,canvas,video,iframe,frame,input,button,select,textarea');
 for(var i=0;i<all.length&&i<300;i++){var r=all[i].getBoundingClientRect();
  if(r.width>8&&r.height>8&&r.bottom>0&&r.top<innerHeight)return true;}return false;};
var finish=function(why,n){if(done)return;done=true;if(timer!==null)clearTimeout(timer);if(obs)obs.disconnect();
 resolve({why:why,ready:document.readyState,chars:n===undefined?text():n,ms:Date.now()-t0,url:location.href,title:document.title});};
var later=function(d){var at=Date.now()+Math.max(0,d);if(timer!==null&&due<=at)return;if(timer!==null)clearTimeout(timer);
 due=at;timer=setTimeout(check,Math.max(0,d));};
var check=function(){timer=null;if(done)return;var now=Date.now();
 if(location.href==='about:blank')return finish('blank');
 var n=text();
 if(document.readyState!=='loading'&&(n>0||shown()))return finish('content',n);
 if(now-t0>=ms)return finish('wait',n);
 later(ms-(now-t0));};
obs=new MutationObserver(function(){later(100);});
obs.observe(document,{subtree:true,childList:true,characterData:true});
document.addEventListener('readystatechange',function(){later(0);});
check();});}"""
# Has the page stopped changing? One slice of at most `ms` (as OPENED_JS). A MutationObserver on the page, kept only
# while a wait runs (`w.until`: it disconnects at its first change after that), remembers per element the separate
# moments (at least 250 ms apart) its attributes or a few words of its text changed: from the third such moment on, the
# element keeps changing by itself (a carousel, a clock, a ticker) and its changes are no longer news. Nodes added or
# taken away (a list re-rendered, results arriving) are always news. Quiet: loaded, and `quietMs` with no news in view,
# counted from the start of the wait (`fresh`). "changed": news since this call (`onChange`: the caller reads again).
WATCH_JS = r"""function(ms, quietMs, onChange, fresh){
var w=window.__relayWatch, t0=Date.now();
if(!w)w=window.__relayWatch={hits:new WeakMap(),lastNew:t0,moving:[],obs:null,until:0};
if(fresh){w.lastNew=t0;w.wid=(w.wid||0)+1;}
var since=w.lastNew;
w.until=t0+ms+3000;
if(!w.obs){
 var inView=function(el){var r=el.getBoundingClientRect();
  return r.width>0&&r.height>0&&r.bottom>0&&r.right>0&&r.top<innerHeight&&r.left<innerWidth;};
 var swap=function(r){if(r.type!=='childList')return true;  // a few words put in place of others
  if(!r.addedNodes.length||!r.removedNodes.length)return false;
  var n=0;for(var j=0;j<r.addedNodes.length;j++){var a=r.addedNodes[j];
   if(a.nodeType===1&&a.childElementCount>0)return false;n+=(a.textContent||'').length;}
  return n<=40;};
 w.obs=new MutationObserver(function(records,observer){var now=Date.now(),news=false,done=new Set();
  if(now>w.until){observer.disconnect();w.obs=null;return;}
  for(var i=0;i<records.length&&done.size<200;i++){var t=records[i].target,el=t.nodeType===1?t:t.parentElement;
   if(!el||!el.isConnected)continue;
   if(!swap(records[i])){if(!news&&inView(el))news=true;continue;}
   if(done.has(el))continue;done.add(el);
   if(!inView(el))continue;
   var h=w.hits.get(el);
   if(!h){w.hits.set(el,{since:now,times:1,wid:w.wid,n:1});news=true;continue;}
   if(now-h.since>=250){h.times++;h.since=now;if(h.wid!==w.wid){h.wid=w.wid;h.n=0;}h.n++;}
   if(h.times<3)news=true;else if(w.moving.indexOf(el)<0){w.moving.push(el);if(w.moving.length>20)w.moving.shift();}}
  if(news){w.lastNew=now;if(w.wake)w.wake();}
 });
 w.obs.observe(document.documentElement,{subtree:true,childList:true,characterData:true,attributes:true});}
var describe=function(){var out=[];
 for(var i=w.moving.length-1;i>=0&&out.length<2;i--){var el=w.moving[i],h=w.hits.get(el);
  if(!el.isConnected||!h||h.wid!==w.wid||h.n<2)continue;  // told only of what kept moving during this wait
  var a=el;  // the part as a reader names it: the nearest of its boxes with a name, a role or a few words
  for(var up=0;up<4&&a.parentElement&&a.parentElement!==document.body&&!a.getAttribute('role')
      &&!a.getAttribute('aria-label')&&(a.innerText||'').trim().length<8;up++)a=a.parentElement;
  var kind=a.getAttribute('aria-roledescription')||a.getAttribute('role')||'';
  var name=(a.getAttribute('aria-label')||a.innerText||'').replace(/\s+/g,' ').trim().slice(0,40);
  var said=(kind?kind+' ':'')+(name?'"'+name+'"':a.tagName.toLowerCase()+(a.id?' id='+a.id:''));
  if(out.indexOf(said)<0)out.push(said);}
 return out;};
return new Promise(function(resolve){var timer=null;
 var finish=function(why){if(timer!==null)clearTimeout(timer);w.wake=null;
  resolve({why:why,quiet:why==='quiet',ready:document.readyState,ms:Date.now()-t0,moving:describe()});};
 var check=function(){timer=null;var now=Date.now();
  if(document.readyState==='complete'&&now-w.lastNew>=quietMs)return finish('quiet');
  if(onChange&&w.lastNew>since)return finish('changed');
  if(now-t0>=ms)return finish('timeout');
  timer=setTimeout(check,Math.max(20,Math.min(ms-(now-t0),document.readyState==='complete'?quietMs-(now-w.lastNew):ms)));};
 w.wake=function(){if(timer!==null)clearTimeout(timer);check();};
 if(document.readyState!=='complete')addEventListener('load',function(){if(w.wake)w.wake();},{once:true});
 check();});}"""


# The whole address of the link whose node shows `cut` (web.js writes a link's address cut to 100 characters) and
# which is drawn at {vx, vy, w, h} (CSS px of its document's viewport): see ChromePages.link. `shown` is web.js's own rule.
LINK_OF_JS = r"""function(b){
  function shown(a,doc,win){
    try{
      var u=new URL(a.href,doc.baseURI);
      if(u.protocol==='javascript:')return 'javascript:';
      var s=(u.origin!==win.location.origin?u.origin:'')+u.pathname+u.search;
      return s.length>100?s.slice(0,100)+'\u2026':s;
    }catch(e){return ''}
  }
  var found=[];
  function walk(root,doc,win){
    var all=root.querySelectorAll('*');
    for(var i=0;i<all.length;i++){
      var e=all[i],tag=e.localName;
      if((tag==='a'||tag==='area')&&typeof e.href==='string'&&e.href&&shown(e,doc,win)===b.cut)found.push(e);
      if(e.shadowRoot)walk(e.shadowRoot,doc,win);
      if(tag==='iframe'||tag==='frame'){
        try{var d=e.contentDocument;if(d&&d.defaultView)walk(d,d,d.defaultView)}catch(x){}
      }
    }
  }
  walk(document,document,window);
  if(!found.length)return {ok:false,error:'the link is no longer on the page'};
  var best=found[0],gap=Infinity,one=true;
  for(var i=0;i<found.length;i++){
    if(found[i].href!==found[0].href)one=false;
    var r=found[i].getBoundingClientRect();
    var g=Math.abs(r.left-b.vx)+Math.abs(r.top-b.vy)+Math.abs(r.width-b.w)+Math.abs(r.height-b.h);
    if(g<gap){gap=g;best=found[i]}
  }
  if(!one&&gap>4)return {ok:false,error:'several links begin with this address and none is where the element is'};
  return {ok:true,href:String(best.href)};
}"""


class Missed(Exception):
    """A touch not sent: the element moved after it was measured and cannot be hit now (web.js aim)."""


class ChromeError(RuntimeError):
    pass


class Moved(ChromeError):
    """The tab asked for another page while a question to the old one was waiting for its answer."""


class DialogOpen(ChromeError):
    """A dialog of the page (alert, confirm, prompt, beforeunload) is open: its script is stopped until a person
    answers it, so nothing put to the page is answered (Tab.dialog)."""


# What the page itself must answer: put while a dialog of the page is open, each would wait out its whole timeout.
PAGE_ASKS = {"Runtime.evaluate", "Runtime.callFunctionOn", "Input.dispatchTouchEvent", "Input.dispatchKeyEvent",
             "Input.insertText"}


def is_page_view(node):
    """Chrome's content view: the box the page is drawn into (class names are obfuscated; its
    accessibility description is not)."""
    return node.get("desc") == "Web View" and not node.get("c")


def site(url):
    """The site a URL belongs to, roughly its registrable domain: the last two labels of its host, three when the
    last two are a country's second level (co.uk, com.au). A store and its api. or checkout. host are one site;
    the analytics services a page also posts to are others."""
    host = url.split("//", 1)[-1].split("/", 1)[0].split("@")[-1].split(":")[0].lower()
    labels = host.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and len(labels[-2]) <= 3:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def short_url(url, limit=70, host=None):
    """A URL as the agent is told it: host and path, no scheme, no query; the path alone when it is on the same
    host as the page at `host`."""
    text = url.split("//", 1)[-1].split("?", 1)[0].split("#", 1)[0]
    if host and "/" in text and text.split("/", 1)[0] == host.split("//", 1)[-1].split("/", 1)[0]:
        text = "/" + text.split("/", 1)[1]
    return text if len(text) <= limit else text[:limit - 1] + "…"


class RemoteFrame:
    """A frame of the tab that Chrome runs in another process: DevTools attaches to it as a session of the
    tab's connection. `parent` is the session of the document that holds it (None: the tab's own page) and
    `under` that document's frame id, when Chrome says; `n` numbers it for handles."""

    def __init__(self, session, frame, url, parent, under, n):
        self.session, self.frame, self.url, self.parent, self.under, self.n = session, frame, url, parent, under, n
        self.contexts: dict[str, int] = {}  # frame id -> execution context, for the frames of its own process


class Tab:
    """One DevTools connection to one page target."""

    def __init__(self, target_id, ws):
        self.target_id, self.ws = target_id, ws
        self.ids = itertools.count(1)
        self.lock = asyncio.Lock()
        self.contexts: dict[str, int] = {}  # frame id -> its document's main execution context, once frames are watched
        self.remote: dict[str, RemoteFrame] = {}  # session id -> a frame in another process, once frames are watched
        self.remotes = itertools.count(1)
        self.watched = set()  # the sessions (None: the page itself) whose frames Chrome reports
        self.consent_ran = False  # the cookie-banner script has run in the document that was open at attach
        self.frame = None  # the id of the tab's main frame, once Chrome has named it
        # {"url", "since", "started"}: the tab has asked for another document that has not arrived yet. `started`
        # once Chrome is loading it: a link another app takes (tel:, a store link) is asked for and never loaded.
        self.pending = None
        self.frame_loads = {}  # frame id -> when a frame of the page (not the main one) started loading a document
        self.moves = 0  # times the main frame asked for, or got, another document: a tap compares before and after
        self.url = self.title = ""  # the page as it was last read
        self.network = False  # Network events are on (only while a tap's requests are followed)
        self.tap = None  # the last tap: {"at": device clock (s) when the page got it, or None, "since", "requests"}
        self.dialog = None  # {"type", "message"}: a dialog of the page is open (Page.javascriptDialogOpening)

    async def send(self, method, params=None, timeout=EVAL_MS / 1000, stop=None, session=None):
        """`stop` (a callable) ends the wait early with Moved once an event made it true: a page that has started
        to leave will not answer. `session` puts the command to a frame in another process (`Tab.remote`)."""
        async with self.lock:
            msg_id = next(self.ids)
            # Not sent: nothing would answer it. (Input is still sent: a finger or a key must come up again.)
            if self.dialog is not None and method.startswith("Runtime.") and method in PAGE_ASKS:
                raise DialogOpen(f"{method}: a dialog of the page is open")
            message = {"id": msg_id, "method": method, "params": params or {}}
            if session is not None:
                message["sessionId"] = session
            await self.ws.send(json.dumps(message))
            deadline = time.monotonic() + timeout
            while True:
                if self.dialog is not None and method in PAGE_ASKS:  # a dialog of the page is up: no answer comes
                    raise DialogOpen(f"{method}: a dialog of the page is open")
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"{method}: the page did not answer within {int(timeout * 1000)} ms")
                reply = json.loads(await asyncio.wait_for(self.ws.recv(), left))
                if reply.get("id") == msg_id:
                    if "error" in reply:
                        raise ChromeError(f"{method}: {reply['error'].get('message')}")
                    return reply.get("result", {})
                self.event(reply)  # other events and late replies are skipped
                if stop is not None and stop():
                    raise Moved(f"{method}: the tab went on to another page")

    async def listen(self, seconds=0.0, until=None):
        """Take in the events Chrome has sent since the last command (they wait on the socket until something
        reads it), then go on listening for up to `seconds` or until `until()` is true. Returns `until()`."""
        async with self.lock:
            deadline = time.monotonic() + seconds
            while until is None or not until():
                left = deadline - time.monotonic()
                try:
                    # Even with no time left, what has already arrived is read: 10 ms is enough to hand it over.
                    reply = json.loads(await asyncio.wait_for(self.ws.recv(), max(left, 0.01)))
                except TimeoutError:
                    if left <= 0:
                        break
                    continue
                self.event(reply)
        return bool(until()) if until is not None else False

    def event(self, reply):
        """What Chrome reports unasked: the frames it runs in another process coming and going (Target), which
        execution context belongs to which frame (Runtime), the main frame asking for and getting another
        document (Page), and the requests a tap set off (Network). An event of a frame in another process
        carries that frame's session."""
        method, params, session = reply.get("method"), reply.get("params") or {}, reply.get("sessionId")
        if method == "Target.attachedToTarget":
            info = params.get("targetInfo") or {}
            if info.get("type") == "iframe" and params.get("sessionId"):
                self.remote[params["sessionId"]] = RemoteFrame(
                    params["sessionId"], info.get("targetId"), info.get("url") or "", session,
                    info.get("parentFrameId"), next(self.remotes))
        elif method == "Target.detachedFromTarget":
            self.detached(params.get("sessionId"))
        elif method == "Target.targetInfoChanged":
            info = params.get("targetInfo") or {}
            for remote in self.remote.values():
                if remote.frame == info.get("targetId") and info.get("url"):
                    remote.url = info["url"]
        elif method in ("Runtime.executionContextCreated", "Runtime.executionContextDestroyed",
                        "Runtime.executionContextsCleared"):
            contexts = self.contexts_of(session)
            if contexts is None:  # of a frame that has gone since
                return
            if method == "Runtime.executionContextCreated":
                context = params.get("context") or {}
                aux = context.get("auxData") or {}
                if aux.get("isDefault") and aux.get("frameId"):
                    contexts[aux["frameId"]] = context["id"]
            elif method == "Runtime.executionContextDestroyed":
                for frame in [f for f, c in contexts.items() if c == params.get("executionContextId")]:
                    del contexts[frame]
            else:
                contexts.clear()
        elif session is not None:
            return  # the rest is about the tab's own page
        elif method in ("Page.frameRequestedNavigation", "Page.frameStartedNavigating", "Page.frameStartedLoading"):
            # A link, a form or a script asked for another document (requested: Chrome says so at once, long
            # before the server answers), or the tab started loading one for the address bar or Back (started).
            if not self.main(params.get("frameId")) and params.get("frameId") and method != "Page.frameRequestedNavigation":
                # A frame of the page loading a document (a checkout or sign-in drawn in a frame): the look after an
                # action waits for it (settle_after), or it showed the frame empty.
                self.frame_loads.setdefault(params["frameId"], time.monotonic())
            if not self.main(params.get("frameId")) or params.get("disposition", "currentTab") != "currentTab":
                return
            if params.get("navigationType") in ("sameDocument", "historySameDocument"):
                return
            if self.pending is None:
                self.pending = {"url": "", "since": time.monotonic(), "started": False}
                self.moves += 1
            if params.get("url") and not self.pending["url"]:
                self.pending["url"] = params["url"]
            if method != "Page.frameRequestedNavigation":
                self.pending["started"] = True
        elif method == "Page.frameNavigated":
            frame = params.get("frame") or {}
            if not frame.get("parentId"):  # the document arrived
                self.frame = frame.get("id") or self.frame
                self.pending = None
                self.moves += 1
        elif method == "Page.javascriptDialogOpening" and session is None:
            self.dialog = {"type": params.get("type") or "alert", "message": str(params.get("message") or "")}
        elif method == "Page.javascriptDialogClosed" and session is None:
            self.dialog = None
        elif method == "Page.frameStoppedLoading":
            self.frame_loads.pop(params.get("frameId"), None)
            if self.main(params.get("frameId")):  # also how a load ends that brought no document (a download, a 204)
                self.pending = None
                self.frame_loads.clear()
        elif method == "Page.frameDetached":
            self.frame_loads.pop(params.get("frameId"), None)
        elif method == "Network.requestWillBeSent":
            if self.tap is not None and params.get("type") in REQUEST_KINDS and len(self.tap["requests"]) < 50:
                request = params.get("request") or {}
                self.tap["requests"][params.get("requestId")] = {
                    "method": request.get("method") or "GET", "url": request.get("url") or "",
                    "at": params.get("wallTime") or 0, "answered": False}
        elif method in ("Network.responseReceived", "Network.loadingFinished", "Network.loadingFailed"):
            if self.tap is not None and (request := self.tap["requests"].get(params.get("requestId"))):
                request["answered"] = True

    def contexts_of(self, session):
        """Frame id -> execution context for the frames of one process: the page's own (`session` None) or a
        remote frame's. None when that frame is no longer attached."""
        if session is None:
            return self.contexts
        remote = self.remote.get(session)
        return remote.contexts if remote is not None else None

    def detached(self, session):
        """A frame in another process went away (closed, or gone on to another site), and with it the frames
        it held."""
        if self.remote.pop(session, None) is None:
            return
        self.watched.discard(session)
        for inner in [r.session for r in self.remote.values() if r.parent == session]:
            self.detached(inner)

    def main(self, frame_id):
        """Is `frame_id` the tab's main frame? Unknown until Chrome names it: then an event is taken as the main
        frame's only when it says so itself."""
        return frame_id is not None and frame_id == self.frame

    async def enable_page(self):
        """Once per connection: Chrome reports the tab's navigations, and runs new-document scripts."""
        await self.send("Page.enable")
        with contextlib.suppress(ChromeError, TimeoutError, KeyError):
            self.frame = (await self.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]

    async def watch_frames(self, session=None):
        """Once for the page, and once for each frame in another process that is looked into (`session`): Chrome
        then reports every context of its frames, and attaches to each frame under it that runs in yet
        another process. The existing ones are reported at once: their events come before the answer."""
        if session in self.watched:
            return
        await self.send("Runtime.enable", session=session)
        self.watched.add(session)
        attach = {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True}
        try:
            await self.send("Target.setAutoAttach", {**attach, "filter": [{"type": "iframe"}]}, session=session)
        except ChromeError:  # a Chrome that knows no filter: its workers attach too, and are not listened to
            with contextlib.suppress(ChromeError):
                await self.send("Target.setAutoAttach", attach, session=session)

    async def arrived(self, seconds):
        """Listen until the document the tab asked for has arrived, at most `seconds`. True when none is awaited
        (any more: one Chrome was asked for and did not start loading within UNSTARTED seconds went elsewhere)."""
        await self.listen(seconds, until=lambda: self.pending is None)
        if self.pending is not None and not self.pending["started"] and time.monotonic() - self.pending["since"] > UNSTARTED:
            self.pending = None
        return self.pending is None

    async def answers(self):
        """Does the page answer at all? One whose tab is waiting for the next document usually does not."""
        try:
            await self.evaluate("1", timeout=0.3)
            return True
        except (ChromeError, TimeoutError):
            return False

    async def follow_tap(self, keyed=False):
        """Before a tap: from here on, the requests the page sends are the tap's to answer for. `keyed`: an action
        the page says no moment of (typing, a choice): every request from here on is its own."""
        await self.listen()
        self.tap = {"at": None, "since": time.monotonic(), "requests": {}, "keyed": keyed}
        if not self.network:
            await self.send("Network.enable")
            self.network = True

    def waiting(self):
        """The requests the page sent in answer to the last tap, to its own site, that have no answer yet:
        [{"method", "url"}]. None before the page has said when the tap reached it (which requests are the
        tap's is not known), and none once the tap is no longer followed."""
        tap = self.tap
        if tap is None or tap["at"] is None and not tap.get("keyed") or time.monotonic() - tap["since"] > REQUEST_WATCH:
            return []
        home = site(self.url) if self.url else None
        return [{"method": r["method"], "url": r["url"]} for r in tap["requests"].values()
                if not r["answered"] and (tap["at"] is None or -0.1 <= r["at"] - tap["at"] <= REQUEST_WINDOW)
                and (home is None or site(r["url"]) == home)]

    async def unfollow(self):
        """Stop following the last tap once the page has had its time to send requests and none is outstanding
        (or it has been too long): every request of a page is not worth hearing about otherwise."""
        tap = self.tap
        if tap is not None:
            age = time.monotonic() - tap["since"]
            if age <= REQUEST_WATCH and (age < REQUEST_WINDOW + 0.5 or self.waiting()):
                return
        self.tap = None
        if self.network:
            self.network = False
            with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
                await self.send("Network.disable")

    async def evaluate(self, expression, timeout=EVAL_MS / 1000, await_promise=False, context=None, stop=None,
                       devtools=False, session=None):
        """`expression` in the page, or in a frame: the one whose execution context is `context`, among the
        frames of the page's process or, with `session`, of that remote frame's (there, no `context` is the
        remote frame's own document). With `devtools`, the names Chrome keeps for its own console
        (getEventListeners) are there for the expression to use."""
        params = {"expression": expression, "returnByValue": True, "awaitPromise": await_promise}
        if context is not None:
            params["contextId"] = context
        if devtools:
            params["includeCommandLineAPI"] = True
        result = await self.send("Runtime.evaluate", params, timeout, stop=stop, session=session)
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            raise ChromeError("js: " + str(details.get("exception", {}).get("description") or details.get("text"))[:300])
        return result.get("result", {}).get("value")

    async def close(self):
        with contextlib.suppress(Exception):
            await self.ws.close()


class Frame:
    """A frame read from the inside: how its document is reached (`session` of its process, None for the
    page's own; `context` in that process, None for a remote frame's own document), its frame `id`, and where
    it sits: its element's handle in the document that holds it (`owner`) and its content box's origin there,
    in that document's CSS px (`origin`, as of the last look)."""

    def __init__(self, session, context, frame_id, owner, origin):
        self.session, self.context, self.id, self.owner, self.origin = session, context, frame_id, owner, origin

    def __eq__(self, other):
        return isinstance(other, Frame) and vars(self) == vars(other)

    def __repr__(self):
        return f"Frame({self.session!r}, {self.context!r}, {self.id!r}, {self.owner!r}, {self.origin!r})"


class ChromePages:
    def __init__(self, adb, socket=SOCKET, prefix="cdp"):
        self.adb = adb
        # The DevTools socket read and what handles start with: Chrome's own, or an app's WebView (webframes.py).
        self.socket, self.prefix = socket, prefix
        self.port = None
        self.tabs: dict[str, Tab] = {}
        self.visible: Tab | None = None
        self.box = None  # the content view's screen box [l, t, r, b] from the last snapshot
        self.vv = None  # the page's visual viewport from the last dump
        self.busy = False  # the tab in front did not answer find_visible in time (BUSY)
        self.problems = []  # (kind, detail) since the last snapshot, for the host's diagnostics
        self.seen: dict[str, float] = {}  # tab id -> when it was last the visible one
        self.frames: dict[str, Frame] = {}  # the frames read at the last looks, by the key their handles end in
        # The last action on the page, for the look after it ({"at", "cmd"}): that look waits for the page to settle.
        self.after = None
        self.ime = None  # the keyboard was shown at the last look (devices.snapshot_display), None: not known
        self.back_refused = None  # (tab id, when) whose Back was held because it would close the tab (web_key)
        self.closed_seen = {}  # (tab id, epoch) -> closed shadow-root hosts counted when they were last handed in
        self._source = None
        self._consent = None

    def consent_source(self):
        if self._consent is None:
            self._consent = CONSENT_JS.read_text(encoding="utf-8") if REJECT_COOKIE_BANNERS and CONSENT_JS.exists() else ""
        return self._consent

    async def consent_now(self):
        """The cookie-banner script in the visible tab's current document, once per connection: documents loaded
        later run it on their own. Never fails a look."""
        tab = self.visible
        if tab is None or tab.consent_ran or not self.consent_source():
            return
        tab.consent_ran = True
        try:
            await tab.evaluate(self.consent_source() + ";0")
        except (ChromeError, TimeoutError, websockets.WebSocketException) as exc:
            self.problems.append(("cookie_script_failed", str(exc)))

    def script(self, call, whole=True):
        """The same expression Web.script builds: the page's API (installed on first use), then `call`. Not `whole`:
        without the script itself, for a document that holds it; one that does not answers NO_SCRIPT."""
        held = f"window.__relay&&window.__relay.v==='{SCRIPT_VERSION}'"
        if not whole:
            return f"(!({held})?{json.dumps(NO_SCRIPT)}:window.__relay.{call})"
        if self._source is None:
            self._source = WEB_JS.read_text(encoding="utf-8").rstrip().rstrip(";")
        return f"({held}?window.__relay:{self._source}).{call}"

    async def scripted(self, tab, expression, **how):
        """Evaluate `expression(script)` in `tab` (`how`: as Tab.evaluate), where `script(call)` writes a call of the
        page's API. The script is 160 KB of text, and a tap makes three or four calls: it goes only to a document
        that answers it does not hold it yet (a new page, a frame not read before), not along with every call."""
        value = await tab.evaluate(expression(lambda call: self.script(call, whole=False)), **how)
        if value == NO_SCRIPT:
            value = await tab.evaluate(expression(self.script), **how)
        return value

    async def close(self):
        for tab in self.tabs.values():
            await tab.close()
        self.tabs.clear()
        self.frames.clear()
        self.visible = None

    # --- finding the visible tab ------------------------------------------------------------

    async def targets(self):
        for attempt in range(2):
            if self.port is None:
                out = (await self.adb.run("forward", "tcp:0", f"localabstract:{self.socket}")).strip()
                if not out.isdigit():
                    raise ChromeError(f"adb forward returned {out!r}")
                self.port = int(out)
            try:
                async with httpx.AsyncClient(timeout=3) as client:
                    response = await client.get(f"http://127.0.0.1:{self.port}/json/list")
                return [t for t in response.json() if t.get("type") == "page"]
            except (httpx.HTTPError, ValueError) as exc:
                # Chrome restarted (new socket) or the forward went away: forward again once, without the old one.
                with contextlib.suppress(Exception):
                    await self.adb.run("forward", "--remove", f"tcp:{self.port}", timeout=5, check=False)
                self.port = None
                await self.close()
                if attempt:
                    raise ChromeError(f"Chrome's DevTools socket did not answer ({type(exc).__name__}); "
                                      "is Chrome set up for debugging (provision/adbui.py chrome_debug_setup)?") from None
        return []

    async def tab(self, target):
        tab = self.tabs.get(target["id"])
        if tab is None:
            url = f"ws://127.0.0.1:{self.port}/devtools/page/{target['id']}"
            try:
                ws = await websockets.connect(url, max_size=64 * 1024 * 1024, open_timeout=3, ping_interval=None)
            except (OSError, websockets.WebSocketException, TimeoutError) as exc:
                raise ChromeError(f"could not attach to tab {target.get('url', '')[:80]}: {exc}") from None
            tab = self.tabs[target["id"]] = Tab(target["id"], ws)
            try:  # the tab's navigations are reported, and new-document scripts run, only with the Page domain on
                await tab.enable_page()
                if self.consent_source():
                    await tab.send("Page.addScriptToEvaluateOnNewDocument", {"source": self.consent_source()})
            except (ChromeError, TimeoutError, websockets.WebSocketException) as exc:
                self.problems.append(("cookie_script_failed", str(exc)))
        return tab

    async def find_visible(self):
        """The tab on screen. DevTools lists every tab; only the one in front reports a visible document. The tab
        that was in front at the last look is asked first: still in front (the usual case), that is one round trip
        instead of the tab list and a question to each tab. A tab waiting for a page it has asked for may answer
        nothing (`Tab.pending`): it is not asked, and it stays the one in front unless another tab says it is."""
        was, busy = self.visible, False
        self.busy = False
        if was is not None:
            try:
                await was.listen()
                if was.dialog is not None:  # a dialog of its page is up: it is in front, and cannot be asked
                    return was
                if await self.in_front(was):
                    self.seen[was.target_id] = time.monotonic()
                    return was
                # It cannot say, and asking every other tab instead costs seconds (a tab in the background is
                # slow to answer): it was in front a moment ago, so it is taken to be still, and the others are
                # asked only now and then.
                if was.pending is not None and time.monotonic() - self.seen.get(was.target_id, 0) < PENDING_TRUST:
                    return was
            except TimeoutError:
                busy = True  # no answer in time: its page's main thread is busy (a heavy page still building)
            except (ChromeError, websockets.WebSocketException):
                pass
        targets = await self.targets()
        live = {t["id"] for t in targets}
        for gone in [i for i in self.tabs if i not in live]:
            await self.tabs.pop(gone).close()
        for target in targets:
            if busy and target["id"] == was.target_id:
                continue  # asked again it would time out again, and its connection be dropped
            try:
                tab = await self.tab(target)
                if await self.in_front(tab):
                    self.visible = tab
                    self.seen[target["id"]] = time.monotonic()
                    await self.trim(targets)
                    return tab
            except (ChromeError, TimeoutError, websockets.WebSocketException):
                with contextlib.suppress(KeyError):
                    await self.tabs.pop(target["id"]).close()
        if was is not None and was.pending is not None and self.tabs.get(was.target_id) is was:
            self.seen[was.target_id] = time.monotonic()
            return was
        if busy and self.tabs.get(was.target_id) is was:
            # No other tab is in front: the busy one still is. It stays the one asked first; this look says why
            # nothing of it can be read (BUSY), and an action on it says the same.
            self.busy = True
            return None
        self.visible = None
        return None

    async def in_front(self, tab):
        """Does `tab` say its page is the visible one? None when it cannot say: it is waiting for a page it asked
        for (the question is not put, or is dropped the moment Chrome says the tab is leaving)."""
        if tab.pending is not None:
            await tab.listen()  # the page may have arrived since
        if tab.pending is not None:
            return None
        try:
            return await tab.evaluate("document.visibilityState", timeout=1.5,
                                      stop=lambda: tab.pending is not None) == "visible"
        except Moved:
            return None

    async def trim(self, targets):
        """Close all but the MAX_TABS most recent tabs, the visible one always among them. DevTools lists
        tabs oldest first; one this process has seen in front ranks by when, so recency wins over position."""
        if len(targets) <= MAX_TABS:
            return
        visible = self.visible.target_id if self.visible else None
        ranked = sorted(enumerate(targets), key=lambda it: (it[1]["id"] == visible, self.seen.get(it[1]["id"], 0), it[0]))
        for _, target in ranked[:len(targets) - MAX_TABS]:
            try:
                async with httpx.AsyncClient(timeout=3) as client:
                    await client.get(f"http://127.0.0.1:{self.port}/json/close/{target['id']}")
            except httpx.HTTPError:
                continue
            self.seen.pop(target["id"], None)
            if tab := self.tabs.pop(target["id"], None):
                await tab.close()

    async def loaded(self, seconds=LOAD_WAIT):
        """A page still being parsed is read once its document is in (its own DOMContentLoaded), at most `seconds`:
        read sooner, it would show half a page. One that takes longer is read as it is, marked loading."""
        wait = (f"new Promise(r=>{{if(document.readyState!=='loading')return r(1);"
                f"document.addEventListener('DOMContentLoaded',()=>r(1),{{once:true}});setTimeout(()=>r(0),{int(seconds * 1000)})}})")
        with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
            await self.visible.evaluate(wait, timeout=seconds + 1, await_promise=True)

    async def tab_ids(self):
        """The ids of Chrome's tabs now, or None when Chrome cannot be asked (not running, no DevTools socket)."""
        try:
            return {t["id"] for t in await self.targets()}
        except (ChromeError, OSError):
            return None

    async def opened(self, url, before, seconds=OPEN_WAIT):
        """After a link was handed to Chrome (ops op_open): wait until its page can be read, at most `seconds`. First
        the tab in front that shows it (a new one, not in `before`, or one already on the link's site), then its
        document: committed (Chrome's Page events, `Tab.pending`), parsed, and showing content, or finished loading and
        still empty after EMPTY_GRACE (OPENED_JS). Returns the page's answer ({"why": content|empty|timeout, "ready",
        "chars", "url", "title"}), or None when no tab came to the front showing it."""
        deadline = time.monotonic() + seconds
        tab = None
        # DevTools lists a new tab a moment after it shows and reports new targets only on the browser's own
        # connection, which this does not keep: asked again every 0.25 s, as new_tab does.
        while tab is None and time.monotonic() < deadline:
            with contextlib.suppress(ChromeError, TimeoutError, OSError, websockets.WebSocketException):
                found = await self.find_visible()
                if found is not None and (before is None or found.target_id not in before
                                          or site(str(await found.evaluate("location.href", timeout=1))) == site(url)):
                    tab = found
            if tab is None:
                await asyncio.sleep(0.25)
        if tab is None:
            return None
        return await self.page_ready(tab, deadline - time.monotonic(), url)

    async def page_ready(self, tab, seconds, url=""):
        """Until the document `tab` is going to has arrived and shows content (OPENED_JS), at most `seconds`: for a
        link handed to Chrome (opened) and for the look after a tap that navigated (settle_after). Asked in slices of
        SLICE seconds, so the tab's connection is never held long. A tab that closes ends it."""
        deadline = time.monotonic() + seconds
        said, empty_since = None, None
        gone = (websockets.WebSocketException, OSError)
        while (left := deadline - time.monotonic()) > 0:
            try:
                if tab.pending is not None:
                    await tab.arrived(min(SLICE, left))
                    if tab.pending is not None:
                        continue
                said = await tab.evaluate(f"({OPENED_JS})({int(min(SLICE, left) * 1000)})", timeout=min(SLICE, left) + 1,
                                          await_promise=True, stop=lambda: tab.pending is not None)
            except Moved:  # it went on to another address (a redirect): wait for that one
                continue
            except gone:
                break
            except (ChromeError, TimeoutError):
                said = None  # its document went while being asked (the navigation committed): ask the next one
                try:
                    await tab.listen(min(0.25, left))
                except gone:
                    break
                continue
            if not isinstance(said, dict):
                continue
            if said.get("why") == "content":
                # A page made of frames (a frameset, iframes) shows little of its own: its frames' documents, still
                # loading, are waited for within what is left of the wait, or the look reads them empty.
                with contextlib.suppress(*gone, ChromeError, TimeoutError):
                    await tab.listen(max(deadline - time.monotonic(), 0), until=lambda: not tab.frame_loads)
                return said
            if said.get("why") == "blank":  # still the tab's first blank document: until Chrome says the link's is coming
                try:
                    await tab.listen(min(SLICE, max(deadline - time.monotonic(), 0)), until=lambda: tab.pending is not None)
                except gone:
                    break
                continue
            if said.get("ready") == "complete":  # loaded and empty: a script may still draw it, for EMPTY_GRACE
                empty_since = empty_since or time.monotonic()
                if time.monotonic() - empty_since >= EMPTY_GRACE:
                    return {**said, "why": "empty"}
            else:
                empty_since = None
        if not isinstance(said, dict) or said.get("why") == "blank":
            return {"why": "timeout", "ready": "loading", "chars": 0, "url": tab.url or url, "title": tab.title}
        return {**said, "why": "timeout"}

    async def quiet(self, seconds, quiet, on_change=False, fresh=False):
        """Has the page in front stopped changing (WATCH_JS)? Waits at most `seconds`, in slices of SLICE seconds (the
        tab's connection is not held longer): until it has finished loading and `quiet` seconds passed with no change
        in view but those of parts that keep changing by themselves, counted from the start of the wait (`fresh`: this
        call starts it), or, with `on_change`, until something new changes. Returns {"why", "quiet", "ready",
        "moving"}, or None when the page cannot be asked (the caller then goes by the screen)."""
        tab = self.visible
        if tab is None:
            return None
        deadline = time.monotonic() + seconds
        said = None
        try:
            while (left := deadline - time.monotonic()) > 0 or said is None:
                if tab.pending is not None:
                    await tab.arrived(min(SLICE, max(left, 0)))
                    if tab.pending is not None:
                        if left <= 0:
                            return {"why": "navigating", "quiet": False, "ready": "loading", "moving": []}
                        continue
                part = max(min(SLICE, left), 0.05)
                said = await tab.evaluate(f"({WATCH_JS})({int(part * 1000)},{int(quiet * 1000)},"
                                          f"{json.dumps(bool(on_change))},{json.dumps(bool(fresh))})",
                                          timeout=part + 1, await_promise=True, stop=lambda: tab.pending is not None)
                fresh = False
                if not isinstance(said, dict):
                    return None
                if said.get("why") in ("quiet", "changed"):
                    break
            if said.get("quiet") and tab.tap is not None:
                await tab.listen()
                if tab.waiting():  # still and waiting for the site's answer to the last tap: not done
                    said.update(quiet=False, why="waiting", ready="waiting for the site's answer to the last tap")
                    await tab.listen(min(0.4, seconds))
            return said
        except Moved:
            return {"why": "navigating", "quiet": False, "ready": "loading", "moving": []}
        except (ChromeError, TimeoutError, OSError, websockets.WebSocketException):
            return None

    async def call(self, expression_call, timeout=EVAL_MS / 1000, context=None, stop=None, devtools=False,
                   session=None, await_promise=False):
        if self.visible is None:
            raise ChromeError("no Chrome tab is visible")
        try:
            return await self.scripted(self.visible, lambda script: script(expression_call), timeout=timeout,
                                       await_promise=await_promise, context=context, stop=stop, devtools=devtools,
                                       session=session)
        except websockets.WebSocketException:
            await self.tabs.pop(self.visible.target_id, self.visible).close()
            self.visible = None
            raise ChromeError("the tab closed") from None

    # --- the snapshot -----------------------------------------------------------------------

    async def settle_after(self):
        """Before the look that follows an action on the page (devices.snapshot_display): until the page has stopped
        moving in answer to it (web.js settle: the keyboard resizing the view and the field scrolled into it, a smooth
        scroll, an autocomplete's new suggestions), at most SETTLE_MAX seconds. A new tab the action opened is
        waited for first (NEW_TAB_WAIT). Returns what the page said, or None; never fails a look."""
        after, self.after = self.after, None
        if after is None or time.monotonic() - after["at"] > AFTER_FRESH:
            return None
        if after.get("picker"):  # the page is under Android's picker: the window list is what changes (devices.py)
            return {"picker": True}
        if after.get("new_tab"):
            await self.new_tab()
        tab = self.visible
        if tab is None:
            return None
        # The action started a navigation: the look waits for the next page to show content (page_ready, at most
        # NAV_WAIT), not only for it to be committed, which read as an empty page under the new page's title.
        with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
            await tab.listen()
        if tab.dialog is not None:  # the action opened a dialog of the page: nothing moves under it until answered
            return None
        if tab.pending is not None or (after.get("tab") is tab and after.get("moves") not in (None, tab.moves)):
            with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
                await self.page_ready(tab, NAV_WAIT)
            return None
        # The action loads a document into a frame of the page (a checkout or a sign-in drawn in a frame): the look
        # waits for it to load, at most FRAME_LOAD_WAIT, or it read the frame empty. Frames that were loading before
        # the action (an ad's) are not waited for.
        if any(t >= after["at"] for t in tab.frame_loads.values()):
            with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
                await tab.listen(FRAME_LOAD_WAIT, until=lambda: not any(t >= after["at"] for t in tab.frame_loads.values()))
        cmd, expect = after["cmd"], None
        if cmd in ("click", "focus") and self.ime is not None:  # the keyboard comes, or goes, with the focus
            expect = "no-keyboard" if self.ime else "keyboard"
        # The first change is waited for longer only where one is coming: the keyboard with the focus (up to 1 s), an
        # autocomplete's suggestions after typing (TYPED_FIRST); anything else settles after 200 ms with no change.
        typed = cmd in ("set_text", "insert_text")
        spec = {"quiet": 200, "max": int(SETTLE_MAX * 1000), "first": 1000 if expect else int(TYPED_FIRST * 1000),
                "expect": expect, "typed": typed}
        # A page under something else (Chrome's menu, a dialog, another app) is not waited on: its timers are slowed
        # and nothing the action did is shown on it.
        def settle(script):
            return f"((document.hidden||!document.hasFocus())?{{ok:true,why:'away'}}:{script(f'settle({json.dumps(spec)})')})"

        try:
            said = await self.scripted(tab, settle, timeout=SETTLE_MAX + 1, await_promise=True,
                                       stop=lambda: tab.pending is not None)
            return await self.loads_after(tab, after["at"] + LOADS_MAX, said)
        except Moved:  # it started to navigate while settling
            with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
                await self.page_ready(tab, NAV_WAIT)
            return None
        except (ChromeError, TimeoutError, websockets.WebSocketException):
            return None

    async def loads_after(self, tab, deadline, said):
        """The page went quiet, but the action asked for content that has not come yet: its requests (XHR/fetch to
        the page's own site, started by it: Tab.waiting) are still out, or it opened a dialog or list with nothing in
        it (web.js emptyPopup, `empty`). Waited for until `deadline` (LOADS_MAX after the action), then the page is
        given one more quiet moment to draw the answer. Nothing is added when neither is the case."""
        if not isinstance(said, dict) or said.get("why") == "away":
            return said
        await tab.listen()
        if not (tab.waiting() or said.get("empty")) or time.monotonic() >= deadline:
            return said
        await tab.listen(max(deadline - time.monotonic(), 0), until=lambda: not tab.waiting() or tab.pending is not None)
        if tab.pending is not None:
            raise Moved("navigating")
        left = deadline - time.monotonic()
        if left > 0.05:
            # What the answer draws: an opened dialog or list filling (watched for changes), else 200 ms of quiet.
            spec = {"quiet": 200, "max": int(left * 1000), "first": 200}
            call = f"filled({int(left * 1000)})" if said.get("empty") else f"settle({json.dumps(spec)})"
            more = await self.scripted(tab, lambda script: script(call), timeout=left + 1, await_promise=True,
                                       stop=lambda: tab.pending is not None)
            if isinstance(more, dict):
                said = {**said, "loads": more.get("why"), "empty": False if more.get("why") == "filled" else said.get("empty")}
        return said

    async def new_tab(self):
        """A tap opened a new tab (the page went hidden under it): Chrome lists it a moment later, and its document
        is visible only once it is in front. Asked again every 0.25 s for NEW_TAB_WAIT seconds at most; DevTools
        reports new targets only on the browser's own connection, which this does not keep."""
        deadline = time.monotonic() + NEW_TAB_WAIT
        while time.monotonic() < deadline:
            with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
                was = self.visible
                if await self.find_visible() not in (None, was):
                    return
            await asyncio.sleep(0.25)

    async def attach(self, page_node):
        """Fill the visible tab's DOM into Chrome's content-view node, like Web.attach for a WebView.
        A failure leaves the node opaque and says why."""
        self.box = page_node.get("b")
        page_node["webview"] = True
        page_node["chrome"] = True
        page_node["h"] = f"{self.prefix}:root"
        try:
            if await self.find_visible() is None:
                if self.busy:
                    page_node["busy"] = True
                self.problems.append(("web_dump_failed", BUSY if self.busy else "no Chrome tab reports a visible page"))
                return
            tab = self.visible
            if tab.dialog is not None:  # Chrome's own window shows it (read from the screen); the page cannot be read
                page_node["js_dialog"] = tab.dialog
                return
            if tab.pending is not None and not await tab.arrived(ARRIVE_WAIT) and not await tab.answers():
                if self.awaited(page_node, tab):
                    return
            await self.consent_now()
            await self.loaded()
            d = await self.call(DUMP.format(scope="viewport"), devtools=True)
            if await self.adopt_closed(d):
                d = await self.call(DUMP.format(scope="viewport"), devtools=True)
        except (ChromeError, TimeoutError, websockets.WebSocketException) as exc:
            tab = self.visible
            if tab is not None and self.awaited(page_node, tab):  # it asked for another page while being read
                return
            if isinstance(exc, TimeoutError):  # it was found in front, then did not answer the read in time
                page_node["busy"] = True
            self.problems.append(("web_dump_failed", BUSY if isinstance(exc, TimeoutError) else str(exc)))
            return
        if not isinstance(d, dict) or "error" in d:
            self.problems.append(("web_dump_failed", (d or {}).get("error", "the page returned nothing") if isinstance(d, dict) else "the page returned nothing"))
            return
        self.vv = d["vv"]
        to_screen = self.mapper(d)
        page_node["c"] = [self.convert(n, to_screen, d["epoch"]) for n in d.get("nodes", [])]
        page_node["url"] = d.get("url", "")
        if d.get("title"):
            page_node["title"] = d["title"][:300]
        tab.url, tab.title = page_node["url"], page_node.get("title", "")
        if isinstance(d.get("pane"), dict):
            # Which ways the page scrolls is what scrollPage moves (web.js paneState: an open dialog's scroller, an
            # inner column), not Chrome's own flags for the document, which can lie behind a dialog at its other end.
            page_node["f"] = [f for f in page_node.get("f", []) if f not in PANE_FLAGS.values()] + \
                             [flag for way, flag in PANE_FLAGS.items() if d["pane"].get(way)]
        if d.get("ready") == "loading":
            page_node.setdefault("f", []).append("loading")
        page_node["page"] = {"scroll": d.get("scroll"), "ready": d.get("ready"), "nodes": d.get("count"),
                             "ms": d.get("ms"), "vv": d["vv"], "stats": d.get("stats"), "via": "devtools"}
        if d.get("heard"):
            page_node["page"]["heard"] = d["heard"]
        if tab.pending is not None:  # the old page still answers while the one the tab asked for is on its way
            self.awaited(page_node, tab, old_page=False)
        # What the last tap asked the site for and has no answer to yet: the page shows nothing of it until then.
        if tab.tap is not None or tab.network:
            with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
                await tab.listen()
                if waiting := tab.waiting():
                    page_node["waiting"] = [f"{r['method']} {short_url(r['url'], host=tab.url)}" for r in waiting[:3]]
                await tab.unfollow()
        for frame in await self.graft_frames(page_node["c"], to_screen, "viewport"):
            if frame is not None:
                self.problems.append(("web_blocked_frame", frame))
        if d.get("truncated"):
            self.problems.append(("web_truncated", d.get("url", "")))

    async def adopt_closed(self, d):
        """Closed shadow roots the page script cannot open (a custom element's checkout button): when the dump counts
        hosts of such roots (`closed`), DevTools finds them (DOM.getDocument, pierced) and hands each to the page script
        (web.js adopt), which reads them from then on. Once per page and count: the deep document read runs again only
        when more hosts appear. True when some were handed in (the caller dumps again). Main document only."""
        tab = self.visible
        if not isinstance(d, dict) or not d.get("closed") or tab is None:
            return False
        key = (tab.target_id, d.get("epoch"))
        if self.closed_seen.get(key, -1) >= d["closed"]:
            return False
        self.closed_seen = {key: d["closed"]}  # one page at a time: the last one read
        try:
            doc = await tab.send("DOM.getDocument", {"depth": -1, "pierce": True}, timeout=4)
            roots, stack = [], [doc.get("root") or {}]
            while stack:
                node = stack.pop()
                for root in node.get("shadowRoots") or []:
                    if root.get("shadowRootType") == "closed":
                        roots.append(root["backendNodeId"])
                    stack.append(root)
                stack.extend(node.get("children") or [])
                # A frame's own document belongs to its own context: left to the frame's read.
            adopted = 0
            for backend in roots[:CLOSED_MAX]:
                obj = (await tab.send("DOM.resolveNode", {"backendNodeId": backend})).get("object") or {}
                if obj.get("objectId"):
                    r = await tab.send("Runtime.callFunctionOn", {
                        "objectId": obj["objectId"], "returnByValue": True,
                        "functionDeclaration": "function(){return !!(window.__relay&&window.__relay.adopt&&window.__relay.adopt(this))}"})
                    adopted += bool((r.get("result") or {}).get("value"))
            return adopted > 0
        except (ChromeError, TimeoutError, KeyError):
            return False

    def awaited(self, page_node, tab, old_page=True):
        """The tab has asked for another page that has not arrived. The node says where the tab is going; with
        `old_page`, the page still drawn answers nothing, so the node carries its address and no content.
        False, and the node untouched, when the page has arrived after all: it comes while the caller waits (for
        the old page to answer, for a read to fail), and then there is a page to read, not one to wait for."""
        pending = tab.pending
        if pending is None:
            return False
        if old_page and tab.url:
            page_node["url"] = tab.url
        if old_page and tab.title:
            page_node["title"] = tab.title[:300]
        if "loading" not in page_node.setdefault("f", []):
            page_node["f"].append("loading")
        page_node["awaiting"] = {"url": short_url(pending["url"]) if pending["url"] else "",
                                 "seconds": round(time.monotonic() - pending["since"], 1)}
        return True

    # --- cross-origin frames ----------------------------------------------------------------

    async def frames_in(self, session=None, frame_id=None):
        """The frames under one document: the one read through `session` (None: the tab's own connection), in
        its frame `frame_id` (None: the top one there). First those of the same process, in document order,
        each with its execution context (None while it has none); then those Chrome runs in another process,
        each a session of its own. As [{"id", "url", "session", "context", "remote"}]."""
        tab = self.visible
        await tab.watch_frames(session)
        top = (await tab.send("Page.getFrameTree", session=session)).get("frameTree") or {}
        if frame_id is not None:
            top = next((t for t in subtrees(top) if t["frame"]["id"] == frame_id), {})
        below = list(subframes(top))
        ids = {f["id"] for f in below} | {(top.get("frame") or {}).get("id")}
        contexts = tab.contexts_of(session) or {}
        found = [{"id": f["id"], "url": f.get("url") or "", "session": session, "context": contexts.get(f["id"]),
                  "remote": False} for f in below]
        found += [{"id": r.frame, "url": r.url, "session": r.session, "context": None, "remote": True}
                  for r in tab.remote.values() if r.parent == session and (r.under is None or r.under in ids)]
        return found

    def frame_key(self, frame):
        """What a handle inside `frame` (one of frames_in) ends in: its context for a frame of the page's own
        process ("7"), "s<n>" for the n-th remote frame, "s<n>.<context>" for a frame of that one's process."""
        remote = self.visible.remote.get(frame["session"]) if frame["session"] is not None else None
        parts = ([f"s{remote.n}"] if remote is not None else []) + ([str(frame["context"])] if frame["context"] is not None else [])
        return ".".join(parts)

    async def graft_frames(self, nodes, to_screen, scope, texts=None, session=None, frame_id=None, depth=1):
        """Fill every blocked frame among `nodes` (converted; of the document read through `session` and
        `frame_id`, see frames_in) with the frame's own nodes, read by the script run inside the frame and
        placed by the frame's origin, and so on for the frames blocked inside those. Returns, per blocked
        frame, None when it was filled or its host when it stays blocked (a frame Chrome does not list, or
        one with no document yet). With `texts`, each frame's reading text (scope 'page') is appended to it
        as (host, text)."""
        blocked = [n for n in walk(nodes) if "blocked_frame" in n.get("f", ())]
        if not blocked:
            return []
        listed = []
        try:
            listed = await self.frames_in(session, frame_id)
        except (ChromeError, TimeoutError, websockets.WebSocketException) as exc:
            self.problems.append(("web_frame_tree_failed", str(exc)))
        left, used = [], set()
        for n in blocked:
            handle, src, origin = n.pop("h", None), n.pop("src", ""), n.pop("fo", None)
            host = (src.split("//", 1)[-1].split("/", 1)[0]) if src else n.get("desc") or "frame"
            frame = match_frame(src, listed, used)
            if frame is None or origin is None or handle is None or (frame["context"] is None and not frame["remote"]):
                left.append(host)
                continue
            used.add(frame["id"])
            where = {"context": frame["context"], "session": frame["session"]}
            try:
                d = await self.call(DUMP.format(scope=scope), devtools=True, **where)
                text = (await self.call("text(20000)", **where)) if texts is not None else None
            except (ChromeError, TimeoutError) as exc:
                self.problems.append(("web_frame_failed", f"{host}: {exc}"))
                left.append(host)
                continue
            if not isinstance(d, dict) or "error" in d:
                left.append(host)
                continue
            key = self.frame_key(frame)

            def inner(x, y, o=origin):  # the frame's CSS px, from the origin of its box in the document holding it
                return to_screen(o[0] + x, o[1] + y)

            n["c"] = [self.convert(c, inner, d["epoch"], key) for c in d.get("nodes", [])]
            n["f"] = [f for f in n["f"] if f != "blocked_frame"]
            n["frame"] = src
            # A frame whose own document scrolls (a form in a frame inside a dialog) is a scroll area of its own: its
            # handle names its document (web.js act, id 0).
            scroll, view = d.get("scroll") or {}, d.get("vv") or {}
            if scroll.get("h") and view.get("h"):
                more = [f for f, yes in (("can_scroll_down", scroll.get("y", 0) + view["h"] < scroll["h"] - 1),
                                         ("can_scroll_up", scroll.get("y", 0) > 0)) if yes]
                if more:
                    n["f"] += more
                    n["h"] = f"{self.prefix}:{d['epoch']}:0:{key}"
            self.frames.pop(key, None)  # the newest last: the oldest are the ones forgotten
            self.frames[key] = Frame(frame["session"], frame["context"], frame["id"], handle, origin)
            for old in list(self.frames)[:-FRAMES_KEPT]:
                del self.frames[old]
            if texts is not None and isinstance(text, dict) and text.get("text"):
                texts.append((host, text["text"]))
            left.append(None)
            if depth < FRAME_DEPTH:
                left += await self.graft_frames(n["c"], inner, scope, texts, frame["session"],
                                                None if frame["remote"] else frame["id"], depth + 1)
        return left

    def mapper(self, d):
        """CSS px (layout viewport) to screen px. The page fills the content view's width; its top
        sits below Chrome's toolbar, which overlaps the view's top edge, so the page is anchored at
        the view's bottom (the toolbar never covers it)."""
        left, top, right, bottom = self.box or [0, 0, 1080, 2400]
        vv = d["vv"]
        f = (right - left) / vv["w"] if vv.get("w") else 1
        page_top = bottom - vv["h"] * f

        def to_screen(x, y):
            return round(left + (x - vv["x"]) * f), round(page_top + (y - vv["y"]) * f)
        return to_screen

    def convert(self, j, to_screen, epoch, frame=None):
        """`frame`: the key of the frame the node was read in (frame_key), none for the page's own."""
        n = {k: v for k, v in j.items() if k not in ("i", "b", "c")}
        b = j["b"]
        n["b"] = [*to_screen(b[0], b[1]), *to_screen(b[2], b[3])]
        n["dom"] = n["virtual"] = True
        if "i" in j:
            n["h"] = f"{self.prefix}:{epoch}:{j['i']}" + (f":{frame}" if frame is not None else "")
        if "c" in j:
            n["c"] = [self.convert(c, to_screen, epoch, frame) for c in j["c"]]
        return n

    # --- acting -----------------------------------------------------------------------------

    def frame_of(self, h):
        """The frame `h` was read in (None: the page's own document), and whether it can still be asked: not
        once it is forgotten, or once Chrome has said its process is gone."""
        key = h.split(":")[3:]
        if not key:
            return None, True
        frame = self.frames.get(key[0])
        tab = self.visible
        return frame, frame is not None and (frame.session is None or tab is None or frame.session in tab.remote)

    async def act(self, h, action, args=None, stop=None, timeout=EVAL_MS / 1000, await_promise=False):
        _, epoch, web_id, *_ = h.split(":")
        frame, there = self.frame_of(h)
        if not there:
            return {"ok": False, "error": "stale handle: the frame has gone"}
        call = f"act({json.dumps(epoch)},{int(web_id)},{json.dumps(action)},{json.dumps(args or {})})"
        try:
            r = await self.call(call, timeout, context=frame.context if frame else None, stop=stop,
                                session=frame.session if frame else None, await_promise=await_promise)
        except (ChromeError, TimeoutError) as exc:
            error = str(exc) or "the page did not answer"
            # The frame navigated or went away (its context, or its whole process): its handles are stale.
            if "Cannot find context" in error or "Session with given id not found" in error:
                error = "stale handle: the frame has gone"
            # `slow`: the page is busy and has not answered yet (its main thread re-rendering), not refused.
            return {"ok": False, "error": error, **({"slow": True} if isinstance(exc, TimeoutError) else {})}
        return r if isinstance(r, dict) else {"ok": False, "error": "the page returned no answer (it navigated away?)"}

    async def frame_origin(self, h):
        """Where the frame holding `h` sits now, in the page's CSS px: each frame on the way up is asked of its
        element in the document that holds it, or taken where the last look saw it when that one no longer
        answers."""
        x = y = 0
        for _level in range(FRAME_DEPTH):
            frame = self.frame_of(h)[0]
            if frame is None:
                break
            r = await self.act(frame.owner, "rect")
            origin = r["fo"] if r.get("ok") and r.get("fo") else frame.origin
            x, y, h = x + origin[0], y + origin[1], frame.owner
        return (x, y)

    async def handle(self, cmd, h, args):
        """One command on an element of the page. What changes the page is remembered (`after`), so the look that
        follows waits for the page to settle (settle_after)."""
        tab = self.visible
        moves = tab.moves if tab is not None else None  # the tab's documents so far: one more is a navigation
        r = await self.command(cmd, h, args)
        # A command that failed, or a Back held, changed nothing to wait for. (A Back passed on to Android, "pass", is
        # still waited for: it goes back in the tab.)
        if cmd not in READS and isinstance(r, dict) and (r.get("ok") or r.get("pass")):
            self.after = {"at": time.monotonic(), "cmd": cmd, "new_tab": bool(isinstance(r, dict) and r.get("new_tab")),
                          "picker": bool(isinstance(r, dict) and r.get("picker")), "tab": tab, "moves": moves}
        return r

    async def command(self, cmd, h, args):
        if self.visible is None:
            await self.find_visible()
        if h == f"{self.prefix}:root":
            if cmd in ("scroll", "scroll_to"):
                # The step is sized at most from what the last look showed (vv: the visual viewport then).
                seen = (self.vv or {}).get("h") or 0
                try:
                    r = await self.call(f"scrollPage({json.dumps(args.get('dir') or args.get('pos') or 'down')},{json.dumps(seen)})")
                except TimeoutError:
                    return {"ok": False, "error": BUSY, "slow": True}
                except ChromeError:
                    if not self.busy:
                        raise
                    return {"ok": False, "error": BUSY, "slow": True}
                return r if isinstance(r, dict) else {"ok": False, "error": "the page returned no answer"}
            if cmd == "web_page":
                return await self.page()
            if cmd == "web_key":
                return await self.web_key(args.get("key"), custom=bool(args.get("custom")))
            return {"ok": False, "error": f"{cmd} is not supported on the page itself"}
        if cmd in ("click", "long_click"):
            return await self.click(h, long_press=cmd == "long_click")
        if cmd == "set_text":
            return await self.type_text(h, args.get("text", ""))
        if cmd == "insert_text":
            if args.get("at") not in ("start", "end"):
                return {"ok": False, "error": "at must be start or end"}
            if not args.get("text"):
                return {"ok": False, "error": "nothing to add"}
            return await self.type_text(h, args["text"], at=args["at"])
        if cmd == "select":
            return await self.choose(h, args.get("text", ""))
        if cmd in ("scroll", "scroll_to"):
            return await self.act(h, "scroll", {"dir": args.get("dir") or args.get("pos") or "down"})
        if cmd == "set_value":
            return await self.set_value(h, str(args.get("value", "")))
        if cmd == "where":
            return await self.act(h, "where")
        if cmd == "text":  # a field's whole value (a private one's never: web.js readBack); ops.op_read_text cuts it
            r = await self.act(h, "readback")
            return {"ok": True, "text": str(r.get("now") or "")} if r.get("ok") else r
        if cmd == "link":
            return await self.link(h, str(args.get("cut") or ""))
        if cmd == "ime_action":
            return await self.enter(h)
        if cmd == "focus":
            return await self.act(h, "focus")
        if cmd == "web_page":
            return await self.page()
        if cmd == "capture":
            return await self.capture(h, args.get("as", ""), bool(args.get("visible")))
        return {"ok": False, "error": f"{cmd} is not supported on web elements"}

    async def link(self, h, cut):
        """The whole address the link at `h` leads to ({"ok", "href"}), to load it elsewhere (gateway/pages.py).
        A link's node carries its address cut to 100 characters (`cut`, as web.js wrote it): enough to tell links
        apart on Screen, too little to load a shop's product page. The page script keeps its elements to itself,
        so the page is asked for its links that web.js would have written the same way, through open shadow
        roots and frames of its own site: the one address they all have, or of those the one drawn where the
        element is ("box"). So a link below the screen is found as well as one on it. Changes nothing on the page."""
        box = await self.act(h, "box")
        if not box.get("ok"):
            return box
        frame, tab = self.frame_of(h)[0], self.visible
        if tab is None:
            return {"ok": False, "error": "no Chrome tab is visible"}
        asked = {"cut": cut, **{k: box.get(k, 0) for k in ("vx", "vy", "w", "h")}}
        try:
            found = await tab.evaluate(f"({LINK_OF_JS})({json.dumps(asked)})",
                                       context=frame.context if frame else None, session=frame.session if frame else None)
        except (ChromeError, TimeoutError, websockets.WebSocketException) as exc:
            return {"ok": False, "error": str(exc) or "the page did not answer"}
        return found if isinstance(found, dict) else {"ok": False, "error": "the page returned no answer"}

    async def capture(self, h, as_="", visible=False):
        """A picture of one element, from Chrome itself: the page says where the element is now ("box", document
        CSS px) and DevTools renders exactly that clip, also when it is below the fold, so the bounds and the
        pixels are from the same instant. Answers {"jpeg": base64, "w", "h"} like the bridge's capture. An image's
        own file comes first (from Chrome's cache, or the page's data: URL), unless `as_` is "drawn"; with "source"
        nothing else will do. `visible`: the answer names the part of the file that shows on screen ("part",
        fractions of the image: left, top, right, bottom), for an <img> only."""
        if h.split(":")[3:]:  # an element of a frame read apart: DevTools clips in the main frame's coordinates only
            return {"ok": False, "error": "capture is not supported inside a frame"}
        box = await self.act(h, "box", {"visible": True} if visible else None)
        if not box.get("ok"):
            return box
        if box["w"] < 1 or box["h"] < 1:
            return {"ok": False, "error": "the element has no size"}
        src = box.get("src", "") if as_ != "drawn" and (box.get("img") or as_ != "source") else ""
        if visible and not box.get("part"):
            src = ""  # none of it shows
        own = {"ok": True, "w": box.get("nw") or 0, "h": box.get("nh") or 0, "source": "cache"}
        if visible:
            own["part"] = box["part"]
        if (data := re.match(r"data:image/[\w.+-]+;base64,", src)) is not None:
            return {**own, "jpeg": src[data.end():], "source": "page"}
        if src.startswith(("http://", "https://")):
            # The original, from the browser's own cache: no request, no CORS, full size. A miss falls through.
            try:
                await self.visible.send("Page.enable")  # getResourceContent answers only with the domain on
                tree = (await self.visible.send("Page.getFrameTree")).get("frameTree") or {}
                got = await self.visible.send("Page.getResourceContent", {"frameId": tree["frame"]["id"], "url": box["src"]}, timeout=8)
                if got.get("base64Encoded") and got.get("content"):
                    return {**own, "jpeg": got["content"]}
            except (ChromeError, TimeoutError, KeyError):
                pass
        if as_ == "source":
            return {"ok": False, "error": "no image file of its own in the browser's cache"}
        try:
            shot = await self.visible.send("Page.captureScreenshot", {
                "format": "jpeg", "quality": 88, "captureBeyondViewport": True,
                "clip": {"x": box["x"], "y": box["y"], "width": box["w"], "height": box["h"], "scale": box.get("dpr") or 1},
            }, timeout=8)
        except (ChromeError, TimeoutError) as exc:
            return {"ok": False, "error": str(exc)}
        scale = box.get("dpr") or 1
        return {"ok": True, "jpeg": shot.get("data", ""), "w": round(box["w"] * scale), "h": round(box["h"] * scale)}

    async def click(self, h, long_press=False):
        """A trusted touch where the element is what a finger would hit (see Web.click). What the touch set off
        is read from Chrome, not from the page: a tab that asks for another page after it has taken the tap, and
        the old page says no more (`opening`); a page that sends requests is followed until they are answered."""
        p = await self.act(h, "prepare")
        if not p.get("ok"):
            return p
        tab = self.visible
        via = "chrome_long_press" if long_press else "chrome_tap"
        with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
            await tab.follow_tap()
        before = tab.moves

        def moved():
            return tab.moves != before

        def opening():
            return {"ok": True, "via": via, "navigated": True,
                    "opening": short_url(tab.pending["url"]) if tab.pending and tab.pending["url"] else ""}
        tabs = await self.tab_ids() if p.get("blank") else None  # a link with a target: the tabs before it
        unknown = False  # the touch was sent and not answered: it may land yet, so it is never repeated by script
        try:
            await self.touch(h, p, long_press, aim=True)
        except Missed as exc:  # it moved under the finger's point and now cannot be hit: said, nothing touched
            return {"ok": False, "error": str(exc)}
        except (TimeoutError, websockets.WebSocketException) as exc:
            # Sent, and the page has not finished with it: it may well have landed (a date picked while the page
            # re-renders). A script click now could do it twice; what the page saw is asked below.
            unknown = True
            self.problems.append(("web_touch_slow", f"no answer to the touch ({type(exc).__name__})"))
        except DialogOpen:  # the touch opened a dialog of the page while it was being answered: it landed
            pass
        except ChromeError as exc:  # Chrome refused it: no touch happened
            return await self.js_click(h, f"the touch could not be sent: {exc}")
        await asyncio.sleep(0.1 if long_press else 0.14)
        with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
            await tab.listen()
        if moved():
            return opening()
        if tab.dialog is not None:  # it opened an alert, confirm or prompt: done; the page answers nothing until then
            return {"ok": True, "via": via, "js_dialog": tab.dialog}
        d = await self.act(h, "delivered", stop=moved)
        if tab.dialog is not None:
            return {"ok": True, "via": via, "js_dialog": tab.dialog}
        if d.get("slow") and not moved():  # busy with what the tap started: asked once more, when it next answers
            d = await self.act(h, "delivered", stop=moved, timeout=CONFIRM_MORE)
        if moved():
            return opening()
        if d.get("delivered"):
            if tab.tap is not None and d.get("at"):
                tab.tap["at"] = d["at"] / 1000
            r = {"ok": True, "via": via, "page_saw_click": d.get("click")}
            # A new tab comes to the front: the look waits for it. Only when one did (the page went hidden, or a link
            # with a target left a tab Chrome did not have): a page that handles such links itself opens none.
            if d.get("hidden") or p.get("blank") and tabs is not None and (await self.tab_ids() or tabs) - tabs:
                r["new_tab"] = True
            if p.get("file") and not long_press:
                r["picker"] = await self.left_page(tab, PICKER_WAIT)
            return r
        if not d.get("ok") and "stale" in str(d.get("error")):
            # The tap navigated: the old page (and its handles) are gone, which means it landed.
            return {"ok": True, "via": via, "navigated": True}
        if not d.get("ok") or unknown:
            # The page took the touch and has not answered since (busy with what the tap started, or leaving
            # without Chrome having said so yet), or Chrome never answered the touch, which may land yet. Tapping it
            # again by script could do the thing twice.
            # Neither done nor failed (`unconfirmed`): the look after it shows what it did.
            self.problems.append(("web_tap_unanswered", str(d.get("error") or "the touch was not answered")))
            return {"ok": True, "via": via, "unconfirmed": True}
        self.problems.append(("web_tap_dropped", "a DevTools touch produced no input event in the page"))
        if long_press:
            return {"ok": False, "error": "the long press did not reach the page"}
        return await self.js_click(h, "the touch did not reach the page")

    async def touch(self, h, p, long_press=False, aim=False):
        """A finger on element `h` at the point the page script's prepare (`p`) chose, wherever its frame is. With
        `aim`, the page checks that point again right before (web.js aim: the page may have moved since prepare, and
        the finger would land on another control); one it cannot aim at raises Missed, and nothing is touched."""
        if p.get("scrolled"):
            await asyncio.sleep(0.18)
        if aim:
            a = await self.act(h, "aim", {"x": p["x"], "y": p["y"], "vv": p["vv"]})
            if not a.get("ok"):
                raise Missed(a.get("error") or "the element could not be aimed at")
            p = {**p, "x": a["x"], "y": a["y"], "vv": a.get("vv") or p["vv"]}
        vv = p["vv"] if len(h.split(":")) < 4 else (self.vv or {"x": 0, "y": 0})  # a frame's point is offset into the page
        ox, oy = await self.frame_origin(h)
        x, y = ox + p["x"] - vv["x"], oy + p["y"] - vv["y"]  # DevTools wants CSS px in the visual viewport
        point = [{"x": x, "y": y}]
        # Chrome answers a touch once the page has handled it: a page busy re-rendering takes seconds, and the finger
        # must still come up (a touch left down is a long press, or a drag).
        # The finger's lifting is queued behind the touch: its answer is not waited for long (TOUCH_UP_WAIT).
        try:
            await self.visible.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": point}, timeout=TOUCH_WAIT)
            await asyncio.sleep(0.7 if long_press else 0.04)
        finally:  # a refused lifting is no reason to say the touch failed (a ChromeError means "not sent" to callers)
            with contextlib.suppress(ChromeError):
                await self.visible.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []}, timeout=TOUCH_UP_WAIT)

    async def web_key(self, key, custom=False):
        """Escape, or Back as a person expects it of a browser, on the visible page. Back first closes what the page
        has open (a dialog, a menu, a date picker) with the page's Escape key, when that closes it; else it is left to
        Android's Back, which goes back in the tab ({"pass": True}). A tab with no earlier page would be closed by it,
        leaving Chrome: that is held once and said, so the agent decides (a second Back goes through); a Custom Tab
        (`custom`) returns to the app that opened it, as expected, and is never held."""
        tab = self.visible or await self.find_visible()
        if tab is None:
            return {"pass": True} if key == "back" else {"ok": False, "error": "no Chrome page is in front"}
        kept, sent = "", False
        try:
            popup = await self.call("openPopup()")
            if key == "escape" or popup:
                sent = True
                await self.key("Escape")
                if popup:
                    # A popup that closes with an animation still reads as open a moment later: asked twice.
                    for wait in (0.25, 0.5):
                        await asyncio.sleep(wait)
                        if await self.call("openPopup()") != popup:
                            self.back_refused = None
                            return {"ok": True, "via": "chrome_escape" if key == "back" else "chrome_key",
                                    "said": f"closed {popup} with the page's Escape key"}
                    kept = f"{popup} did not close on the page's Escape key"
                if key == "escape":
                    return {"ok": True, "via": "chrome_key", **({"said": kept} if kept else {})}
            history = await tab.send("Page.getNavigationHistory")
        except (ChromeError, TimeoutError, websockets.WebSocketException):
            if sent:  # the Escape went out and the page did not answer: Android's Back now could do a second thing
                return {"ok": True, "via": "chrome_key", "unconfirmed": True}
            return {"pass": True} if key == "back" else {"ok": False, "error": "the page did not take the key"}
        if history.get("currentIndex", 0) > 0 or custom:
            self.back_refused = None
            return {"pass": True}
        # Held once per tab: the next Back on it within BACK_HELD seconds goes through (a page that changed its own
        # address meanwhile, with replaceState, is the same tab with the same no earlier page).
        held = self.back_refused
        if held and held[0] == tab.target_id and time.monotonic() - held[1] < BACK_HELD:
            self.back_refused = None
            return {"pass": True}
        self.back_refused = (tab.target_id, time.monotonic())
        return {"ok": False, "held": True,
                "error": (f"{kept}; " if kept else "") + "this page has no earlier page in its tab, so Back would close "
                         "the tab and leave Chrome. Press back again to do that; open_link opens another page"}

    async def left_page(self, tab, seconds):
        """Until something of Android's came over the page (a file input's picker, or the permission dialog before
        it): the page's window loses the focus or the page goes hidden. At most `seconds`; True when it did."""
        wait = ("new Promise(r=>{if(document.visibilityState==='hidden'||!document.hasFocus())return r(true);"
                "const f=()=>r(true);window.addEventListener('blur',f,{once:true});"
                f"document.addEventListener('visibilitychange',f,{{once:true}});setTimeout(()=>r(false),{int(seconds * 1000)})}})")
        try:
            return bool(await tab.evaluate(wait, timeout=seconds + 1, await_promise=True))
        except (ChromeError, TimeoutError, websockets.WebSocketException):
            return False

    async def set_value(self, h, value):
        """A slider to `value`: min, max, up, down, or a number (a percentage of its range with %). A range input is
        set by its value (web.js setRange); an ARIA slider by the keys a person would press on its focused thumb
        (Home, End, the arrows), which its script listens for. Answers {ok, via, from, to} like the bridge's."""
        s = await self.act(h, "slider")
        if not s.get("ok"):
            return {"ok": False, "error": "set_value works on sliders here: " + str(s.get("error"))}
        sl = s["slider"]
        if sl["kind"] == "range":
            target, why = slider_target(value, sl.get("now"), sl.get("min"), sl.get("max"), sl.get("step"))
            if why:
                return {"ok": False, "error": why}
            r = await self.act(h, "set_range", {"value": target})
            if not r.get("ok"):
                return r
            moved = slider_moved(sl.get("now"), r.get("now"), target, sl)
            now = sl.get("now")
            if moved.get("refused") and now is not None:
                # A handle of a two-handle slider, held by the other one: as near the value as the page takes it, at
                # the other handle or a step back from it.
                back = 1 if now > target else -1
                for v in sorted((o for o in sl.get("others") or () if min(now, target) <= o <= max(now, target)),
                                key=lambda o: abs(o - target)):
                    for near in (v, v + back * (sl.get("step") or 1)):
                        r2 = await self.act(h, "set_range", {"value": near})
                        if r2.get("ok") and r2.get("now") not in (None, now):
                            return {"ok": True, "via": "web_set_range", "from": moved["from"],
                                    "to": number(float(r2["now"])), "held": number(float(v))}
            return {"ok": True, "via": "web_set_range", **moved}
        return await self.aria_slider(h, value, sl)

    async def aria_slider(self, h, value, sl):
        word = value.strip().lower()
        before = sl.get("now")
        if word not in ("min", "max", "up", "down"):
            target, why = slider_target(value, before, sl.get("min"), sl.get("max"), None)
            if why:
                return {"ok": False, "error": why}
            if before is None:
                return {"ok": False, "error": "this slider does not say its value (aria-valuenow), so it cannot be set to a number: "
                                              "use min, max, up or down, or drag it"}
            if target == before:  # already there: a key would only move it off
                return {"ok": True, "via": "chrome_keys", **slider_moved(before, before, target, sl)}
        f = await self.act(h, "focus")
        if not f.get("ok"):
            return {"ok": False, "error": "the slider's thumb did not take the focus, so it takes no keys: drag it"}
        try:
            if word in ("min", "max", "up", "down"):
                await self.key({"min": "Home", "max": "End", "up": "ArrowRight", "down": "ArrowLeft"}[word])
            else:
                first, other = ("ArrowRight", "ArrowLeft") if target > before else ("ArrowLeft", "ArrowRight")
                await self.key(first)
                now = ((await self.act(h, "slider")).get("slider") or {}).get("now")
                if now is not None and now != before and now != target:
                    # One press moved it by `step`: the presses left, with the other arrow when that one went the
                    # wrong way (a slider laid out right to left, a vertical one) or past the number.
                    presses = (target - now) / (now - before)
                    for _ in range(min(ARIA_PRESSES, round(abs(presses)))):
                        await self.key(first if presses > 0 else other)
        except (ChromeError, TimeoutError, websockets.WebSocketException) as exc:
            return {"ok": False, "error": f"the keys could not be sent: {exc}"}
        after = ((await self.act(h, "slider")).get("slider") or {}).get("now")
        if after == before and word not in ("min", "max") and before is not None and before not in (sl.get("min"), sl.get("max")) \
                and before not in (sl.get("others") or ()):  # held by another handle: said as refused below
            return {"ok": False, "error": "the slider did not move on its keys: drag its knob instead"}
        if after is None:
            return {"ok": True, "via": "chrome_keys"}
        return {"ok": True, "via": "chrome_keys", **slider_moved(before, after, None if word in ("up", "down") else
                                                               (sl.get("min") if word == "min" else sl.get("max") if word == "max" else target), sl,
                                                               toward={"up": 1, "down": -1}.get(word))}

    async def choose(self, h, text):
        """An option by its name: a <select> is set by the page script; a custom list (a combobox, a button that
        opens a listbox: web.js chooseCustom) is chosen as a person does, by taps: the control when its list is
        closed, then the option the page names (`pick`), through the ordinary tap. At most two rounds; then what
        the page said is passed on."""
        with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
            await self.visible.follow_tap(keyed=True)  # a choice that fetches what the next control offers
        r = await self.act(h, "select", {"text": text})
        for _ in range(2):
            if r.get("open"):
                tapped = await self.click(h)
                if not tapped.get("ok"):
                    return tapped
                await asyncio.sleep(CHOOSE_OPEN_WAIT)  # the list draws itself (an animation, a fetch of options)
                r = await self.act(h, "select", {"text": text})
            elif r.get("pick") is not None:
                parts = h.split(":")
                tapped = await self.click(":".join([*parts[:2], str(r["pick"]), *parts[3:]]))
                if not tapped.get("ok"):
                    return {**tapped, "error": f"the option {r.get('name')!r} could not be tapped: {tapped.get('error')}"}
                return {"ok": True, "via": "chrome_tap", "now": r.get("name")}
            else:
                break
        return r

    async def js_click(self, h, why):
        r = await self.act(h, "click")
        if r.get("ok"):
            r["via"] = f"web_js_click ({why})"
        return r

    # --- typing -----------------------------------------------------------------------------

    async def key(self, name, modifiers=()):
        """One key pressed and let go, a trusted key event in the focused field of the focused frame: a named key
        (NAMED_KEYS: Enter, Escape, Backspace, Home, an arrow...) or one character ("a", "+"), with `modifiers`
        held ("ctrl", "shift", "alt", "meta"). Enter and Tab carry their text, as a keyboard sends them: a form's
        implicit submission goes by Enter's. A character with ctrl, alt or meta types nothing (a shortcut)."""
        bits = sum(MODIFIERS[m] for m in modifiers)
        if name in NAMED_KEYS:
            (code, key_code), text = NAMED_KEYS[name], KEY_TEXT.get(name)
        elif (found := key_of(name)) is not None:
            code, key_code, shift = found
            bits |= MODIFIERS["shift"] if shift else 0
            text = None if bits & 7 else name
        else:
            raise ValueError(f"no key for {name!r}")
        common = {"key": name, "code": code, "windowsVirtualKeyCode": key_code, "modifiers": bits}
        down = {"type": "keyDown" if text else "rawKeyDown", **common}
        if text:
            down.update(text=text, unmodifiedText=text)
        # A key whose press was sent but not answered must still come up (a key left down repeats, or holds Shift).
        # A ChromeError out of here means the press was refused, never sent: one on the release alone is let go.
        try:
            # Answered once the page has handled it: a page busy with the last key (a search it runs) takes seconds.
            await self.visible.send("Input.dispatchKeyEvent", down, timeout=TOUCH_WAIT)
        finally:
            with contextlib.suppress(ChromeError):
                await self.visible.send("Input.dispatchKeyEvent", {"type": "keyUp", **common})

    async def keys(self, text):
        """`text` as key presses, one character at a time (each has a key: typeable())."""
        for c in text:
            await self.key(c)

    async def keyed(self, h):
        """The field once the page has handled the last key (web.js keyed): {first, now, moved}, or None when the page
        did not answer within KEYED_WAIT (busy) or the field is a secret one."""
        r = await self.act(h, "keyed", {"wait": True}, timeout=KEYED_WAIT, await_promise=True)
        return r if r.get("ok") and isinstance(r.get("now"), dict) else None

    async def empty_field(self, h, snap):
        """A replace starts from an empty field: Backspace over the selection (fieldFor selected all of it), checked;
        once more after selecting all again. The field's state when empty (a mask's placeholder, no letters or digits
        left), else None."""
        for attempt in range(2):
            if attempt:
                await self.act(h, "field", {"at": "all"})
            await self.key("Backspace")
            r = await self.keyed(h)
            if r is None:
                return {"v": "", "s": 0, "e": 0}  # the page did not answer: the typing below reads it back as before
            snap = r["now"]
            if not alnum(snap["v"]):
                return snap
        return None

    async def paced_keys(self, h, f, text, at):
        """`text` as keys into an input that shows its caret (fieldFor `sel`). The first PACE_PROBE keys each wait for
        the page to handle them (keyed): a field that reformats as it is typed into (a phone, date or money mask that
        puts its value or caret back a frame later) gets every key that way, never sent before the page has put the
        caret back and never moving it; a plain field gets the rest at once, checked at the end, and retyped paced
        when the page reformatted it later and lost a character. A character the mask already shows at the caret
        (its own bracket, dash or slash) is not typed again. A replace empties the field first. Returns None, or the
        field's value when it could not be emptied."""
        snap = {"v": f.get("value") or "", "s": f["sel"][0], "e": f["sel"][1]}
        if not at and snap["v"]:
            snap = await self.empty_field(h, snap)
            if snap is None:
                r = await self.keyed(h)
                return r["now"]["v"] if r else ""
        reformats, retried, last, i = False, False, None, 0
        while i < len(text):
            c = text[i]
            if reformats and mask_shows(snap, c, last):
                i += 1
                continue
            if not reformats and i >= PACE_PROBE:
                rest = text[i:]
                await self.keys(rest)
                r = await self.keyed(h)
                if r is None or at or retried:
                    return None
                expect = snap
                for ch in rest:
                    expect = inserted(expect, ch)
                if r["now"]["v"] == expect["v"] or alnum(r["now"]["v"]) == alnum(text):
                    return None
                # Reformatted after the probe (a thousands separator at the fourth digit) and a key was lost: again,
                # every key paced.
                self.problems.append(("web_keys_repaced", "the field reformatted late"))
                retried, reformats, last, i = True, True, None, 0
                snap = await self.empty_field(h, r["now"])
                if snap is None:
                    return r["now"]["v"]
                continue
            await self.key(c)
            last = c
            r = await self.keyed(h)
            if r is None:  # a busy page: the rest as keys, as before
                await self.keys(text[i + 1:])
                return None
            if r.get("moved") or r["first"]["v"] != inserted(snap, c)["v"]:
                reformats = True
            snap = r["now"]
            i += 1
        return None

    async def focus_field(self, h, at, record=False, text=None):
        """Ready the field for keys (web.js fieldFor): focused, the selection at `at` ("all", "end", "start",
        "keep"). Focus by script that leaves the field unfocused (a frame of another site; a page that moves the
        focus back) is followed by a trusted tap on it, then the field is readied again. `record`: the page notes
        the keys it hears (True: anywhere in its document; "field": at the field only), for delivered or readback.
        `text`: what is to be typed, for a field drawn as date sections, which answers the keys for it (`seg`)."""
        args = {"at": at, "record": record, **({"text": text} if text is not None else {})}
        f = await self.act(h, "field", args)
        if f.get("slow"):  # a busy page: readying the field again does no harm, once it answers
            f = await self.act(h, "field", args, timeout=CONFIRM_MORE)
        if not f.get("ok") or f.get("whole") or f.get("focused"):
            return f
        p = await self.act(h, "prepare")
        if p.get("ok"):
            with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
                await self.touch(h, p)
                await asyncio.sleep(0.15)
        return await self.act(h, "field", args)

    async def type_text(self, h, text, at=None):
        """`text` into a field by real keys: over what it holds (`at` None; "" clears it), or added at its "start"
        or "end". Answers {ok, via, now} like set_text, `now` read back from the page (a password stays
        [redacted]); `added` when added. The text itself never goes into an error, a problem or `via`: it may be
        one of the user's private entries."""
        f = await self.focus_field(h, at or "all", record="field", text=text)
        if not f.get("ok"):
            return f
        if f.get("seg"):
            return await self.type_sections(h, f, text)
        if f.get("whole"):  # a date or time input, or a read-only field: written whole by script
            return await self.act(h, "set_text", {"text": text, **({"at": at} if at else {})})
        if not f.get("focused"):
            return await self.script_text(h, f, text, at, "the field did not take the focus")
        with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
            await self.visible.follow_tap(keyed=True)  # what the typing asks the site for (suggestions, a check)
        try:
            if f.get("caret") is False and at:  # no caret to place (email, number): all is selected, an arrow collapses it
                await self.key("ArrowRight" if at == "end" else "ArrowLeft")
            if f.get("sel") is not None and (text == "" or (len(text) <= KEYS_MAX and typeable(text))):
                # A field that shows its caret: emptied first for a replace, then keys at the pace the page takes them.
                stuck = await self.paced_keys(h, f, text, at)
                if stuck is not None:
                    return {"ok": False, "error": "the field could not be emptied: it still shows "
                                                  f"{stuck!r} after select-all and Backspace"}
                via = "chrome_keys"
            elif text == "":
                if f.get("len"):
                    await self.key("Backspace")
                via = "chrome_keys"
            elif len(text) <= KEYS_MAX and typeable(text):
                await self.keys(text)
                via = "chrome_keys"
            else:
                await self.visible.send("Input.insertText", {"text": text}, timeout=5)
                via = "chrome_insert_text"
        except (ChromeError, TimeoutError, websockets.WebSocketException) as exc:
            # Some keys may have landed, or may land yet (a send not answered is still queued in Chrome): what the
            # field holds decides. The script writes it only when the field still holds what it did, else a second
            # copy of the text would go in; a field that holds part of it is the model's to look at.
            self.problems.append(("web_keys_failed", type(exc).__name__))
            await asyncio.sleep(0.05)
            r = await self.act(h, "readback", {"n": len(text)})
            if r.get("slow"):
                r = await self.act(h, "readback", {"n": len(text)}, timeout=CONFIRM_MORE)
            if r.get("ok"):
                unchanged, meant_unchanged, done = typed_state(f, r, text, at)
                if done:
                    return {"ok": True, "via": "chrome_keys", "now": r.get("now"), **({"added": True} if at else {})}
                if unchanged and not meant_unchanged and not r.get("heard"):
                    return await self.script_text(h, f, text, at, "the keys could not be sent")
            # Not a failure the model should answer by typing again blind: some or all of the keys went in.
            return {"ok": True, "via": "chrome_keys", "partial": True, **({"added": True} if at else {})}
        await asyncio.sleep(0.05)  # what the page does on the last key (a mask, a list of suggestions) settles
        r = await self.act(h, "readback", {"n": len(text)})
        if r.get("slow"):  # every key was sent; the page is busy with them: read back once more when it answers
            r = await self.act(h, "readback", {"n": len(text)}, timeout=CONFIRM_MORE)
            if r.get("slow"):
                return {"ok": True, "via": via, "unconfirmed": True, **({"added": True} if at else {})}
        if not r.get("ok"):
            # The field is gone (the page replaced it as it was typed into): what was typed went in, as keys do.
            return {"ok": True, "via": via, **({"added": True} if at else {})}
        unchanged, meant_unchanged, _ = typed_state(f, r, text, at)
        # The field heard the keys and kept the focus: a value that reads the same is the page's (a mask) to keep.
        took = r.get("heard") and r.get("focused") is not False
        if unchanged and not meant_unchanged and not r.get("boxes") and not took:
            self.problems.append(("web_keys_ignored", "the field did not change on the keys"))
            # A page may move the focus on a key (a "+" that opens a country search): the keys went there.
            return await self.script_text(h, f, text, at, "the keys changed nothing" if r.get("focused") is not False
                                          else "the page moved the focus elsewhere as it was typed into")
        result = {"ok": True, "via": via + ((f", {r['filled']} of {r['boxes']} boxes filled" if r.get("filled") is not None
                                              else f", {r['boxes']} boxes") if r.get("boxes") else ""), "now": r.get("now")}
        if at:
            result["added"] = True
        return result

    async def type_sections(self, h, f, text):
        """A date field drawn as sections (MM/DD/YYYY, each part a section of its own; web.js fieldFor `seg`): the page
        script read the typed words as a date and gives the digits in the field's own order (`keys`), typed as a
        person does, the field moving to its next section by itself. No script write can fill such a field."""
        if not f.get("focused"):
            return {"ok": False, "error": "the date field did not take the focus: tap it, then type the date"}
        try:
            await self.keys(f.get("keys") or "")
        except (ChromeError, TimeoutError, websockets.WebSocketException):
            self.problems.append(("web_keys_failed", "date sections"))
            return {"ok": False, "error": "the page stopped answering while the date was typed: look at the field "
                                          "before typing again"}
        await asyncio.sleep(0.1)
        r = await self.act(h, "readback", {"n": len(f.get("keys") or "")})
        now = r.get("now") if r.get("ok") else None
        if now == f.get("expect"):
            return {"ok": True, "via": "chrome_keys", "now": now, **({"read_as": f["said"]} if f.get("said") else {})}
        return {"ok": False, "error": f"the date field shows {now!r} after the keys for {f.get('expect')!r}"
                                      if now is not None else "the date field could not be read back after the keys"}

    async def script_text(self, h, f, text, at, why):
        """The script write (web.js setValue) when keys could not do it, saying why in `via`. A password field's value
        is never read back into the result (`f`: what fieldFor said of the field; no value for a password)."""
        r = await self.act(h, "set_text", {"text": text, **({"at": at} if at else {})})
        if (f.get("secret") or f.get("value") is None) and r.get("now") is not None:
            r["now"] = "[redacted]"
        if r.get("ok"):
            r["via"] = f"{r.get('via', 'web_set_text')} ({why})"
            if at:
                r["added"] = True
        return r

    async def enter(self, h):
        """The keyboard's Enter in a field, a real key: the form's implicit submission and the page's own key
        listeners both happen as they do for a person. A navigation it starts is told like a tap's (`opening`).
        The script's Enter (web.js submit) when the key cannot be sent or never reached the page."""
        f = await self.focus_field(h, "keep", record=True)
        if not f.get("ok") or f.get("whole") or not f.get("focused"):
            why = f.get("error") if not f.get("ok") else "the field did not take the focus"
            return await self.js_submit(h, why)
        tab = self.visible
        with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
            await tab.follow_tap()
        before = tab.moves

        def moved():
            return tab.moves != before

        def opening():
            return {"ok": True, "via": "chrome_enter", "navigated": True,
                    "opening": short_url(tab.pending["url"]) if tab.pending and tab.pending["url"] else ""}
        unknown = False  # the key was sent and not answered: it may land yet, so it is never repeated by script
        try:
            await self.key("Enter")
        except DialogOpen:  # it opened a dialog of the page while being answered: it landed
            pass
        except ChromeError:  # refused, never sent
            if moved():
                return opening()
            return await self.js_submit(h, "the key could not be sent")
        except (TimeoutError, websockets.WebSocketException):
            unknown = True
            self.problems.append(("web_key_slow", "no answer to the Enter key"))
        await asyncio.sleep(0.15)
        with contextlib.suppress(ChromeError, TimeoutError, websockets.WebSocketException):
            await tab.listen()
        if moved():
            return opening()
        if tab.dialog is not None:  # the key opened a dialog of the page (a form's confirm): done
            return {"ok": True, "via": "chrome_enter", "js_dialog": tab.dialog}
        d = await self.act(h, "delivered", stop=moved)
        if d.get("slow") and not moved():
            d = await self.act(h, "delivered", stop=moved, timeout=CONFIRM_MORE)
        if moved():
            return opening()
        if d.get("delivered"):
            if tab.tap is not None and d.get("at"):
                tab.tap["at"] = d["at"] / 1000
            return {"ok": True, "via": "chrome_enter"}
        if not d.get("ok") and "stale" in str(d.get("error")):
            return {"ok": True, "via": "chrome_enter", "navigated": True}  # the page it was on is gone
        if not d.get("ok") or unknown:
            self.problems.append(("web_key_unanswered", str(d.get("error") or "the key was not answered")))
            return {"ok": True, "via": "chrome_enter", "unconfirmed": True}
        self.problems.append(("web_key_dropped", "a DevTools Enter produced no key event in the page"))
        return await self.js_submit(h, "the key did not reach the page")

    async def js_submit(self, h, why):
        r = await self.act(h, "submit")
        if r.get("ok"):
            r["via"] = f"{r.get('via', 'web_enter')} ({why})"
        return r

    async def page(self):
        """The whole page (Web.page): its text and every readable element, off-screen ones flagged."""
        tab = self.visible
        if tab is not None:
            try:
                if (tab.pending is not None and not await tab.arrived(ARRIVE_WAIT) and not await tab.answers()
                        and (pending := tab.pending) is not None):  # it can arrive while the old page is asked
                    return {"ok": False, "error": "the next page" + (f" ({short_url(pending['url'])})" if pending["url"] else "")
                                                  + " has not arrived yet: wait for it, then read it"}
            except websockets.WebSocketException:
                pass  # the tab closed: the read below says so
        try:
            d = await self.call(DUMP.format(scope="page"), timeout=4, devtools=True)
            if await self.adopt_closed(d):
                d = await self.call(DUMP.format(scope="page"), timeout=4, devtools=True)
            text = await self.call("text(20000)")
        except TimeoutError:
            return {"ok": False, "error": BUSY, "slow": True}
        except ChromeError as exc:
            return {"ok": False, "error": str(exc) or "the page did not answer"}
        if not isinstance(d, dict) or "error" in d:
            return {"ok": False, "error": "the page could not be read"}
        to_screen = self.mapper(d)
        nodes = [self.convert(n, to_screen, d["epoch"]) for n in d.get("nodes", [])]
        frame_texts = []
        await self.graft_frames(nodes, to_screen, "page", texts=frame_texts)
        reading = (text or {}).get("text", "") if isinstance(text, dict) else ""
        for host, frame_text in frame_texts:
            reading += f"\n\n[frame {host}]\n{frame_text}"
        return {"ok": True, "url": d.get("url"), "title": d.get("title"), "scroll": d.get("scroll"),
                "truncated": d.get("truncated"), "nodes": nodes, "text": reading}


def key_of(c):
    """(code, keyCode, shift) of the US-keyboard key that types `c`, or None when no key does."""
    if c.isascii() and c.isalpha():
        return f"Key{c.upper()}", ord(c.upper()), c.isupper()
    if c.isascii() and c.isdigit():
        return f"Digit{c}", ord(c), False
    if c in KEY_CODES:
        return (*KEY_CODES[c], False)
    if c in SHIFTED:
        base = key_of(SHIFTED[c])
        return base[0], base[1], True
    return None


def typeable(text):
    return all(key_of(c) is not None for c in text)


def alnum(s):
    """The letters and digits of a field's value, as a mask keeps them (its brackets, separators and blanks aside)."""
    return "".join(c for c in s if c.isalnum()).lower()


def inserted(snap, c):
    """A plain field's state after the key `c`: over its selection, the caret after it ({v, s, e} as web.js keyed)."""
    v, s, e = snap["v"], snap.get("s"), snap.get("e")
    if s is None:
        return {"v": v + c, "s": None, "e": None}
    return {"v": v[:s] + c + v[e if e is not None else s:], "s": s + 1, "e": s + 1}


def mask_shows(snap, c, last):
    """The field (one that reformats as typed into) already shows the separator `c` the mask put in by itself: at the
    caret ("(214" + ") ___") or just before it when the last key was not that character ("12/" after "12")."""
    if c.isalnum() or snap.get("s") is None:
        return False
    v, s = snap["v"], snap["s"]
    return (s < len(v) and v[s] == c) or (s > 0 and v[s - 1] == c and last != c)


def typed_state(f, r, text, at):
    """After keys into a field: (unchanged, meant_unchanged, done). `f` is what the field held before (web.js
    fieldFor; its value None for a password, whose length alone is known), `r` its read-back."""
    before = f.get("value")
    if before is None:
        want = len(text) + ((f.get("len") or 0) if at else 0)
        return r.get("len") == f.get("len"), text == "" and not f.get("len"), r.get("len") == want
    wanted = text if not at else text + before if at == "start" else before + text
    return r.get("len") == f.get("len") and r.get("now") == before, wanted == before, r.get("now") == wanted


def walk(nodes):
    for n in nodes:
        yield n
        yield from walk(n.get("c", []))


def subtrees(tree):
    """A frame tree and every tree under it, in document order."""
    if tree.get("frame"):
        yield tree
    for child in tree.get("childFrames") or []:
        yield from subtrees(child)


def subframes(tree):
    """The frames below the top one, in tree (document) order."""
    for child in tree.get("childFrames") or []:
        yield child["frame"]
        yield from subframes(child)


def match_frame(src, frames, used):
    """The listed frame a blocked frame element loads: by its URL, then by its host (a redirect changed the
    path), then the next unmatched one in document order."""
    free = [f for f in frames if f["id"] not in used]
    host = src.split("//", 1)[-1].split("/", 1)[0] if src else None
    for pick in (lambda f: src and f.get("url") == src,
                 lambda f: host and f.get("url", "").split("//", 1)[-1].split("/", 1)[0] == host,
                 lambda f: True):
        found = next((f for f in free if pick(f)), None)
        if found:
            return found
    return None


def number(v):
    return int(v) if isinstance(v, float) and v.is_integer() else v


def slider_target(value, now, lo, hi, step):
    """The value a slider is set to for `value` (min, max, up, down, a number, or N% of its range), clamped to its
    range and on its step: (target, None), or (None, why)."""
    word = str(value).strip().lower()
    step = step or (((hi - lo) / 100) if lo is not None and hi is not None else 1)
    if word in ("min", "max") and (lo if word == "min" else hi) is None:
        return None, f"this slider does not say its {'minimum' if word == 'min' else 'maximum'}"
    if word == "min":
        return number(float(lo)), None
    if word == "max":
        return number(float(hi)), None
    if word in ("up", "down"):
        if now is None:
            return None, "this slider does not say its value"
        target = now + (step if word == "up" else -step)
    else:
        try:
            if word.endswith("%"):
                if lo is None or hi is None:
                    return None, "this slider does not say its range, so a percentage means nothing: give a number"
                target = lo + float(word[:-1]) / 100 * (hi - lo)
            else:
                target = float(word.replace(",", ""))
        except ValueError:
            return None, "set_value takes min, max, up, down or a number on a slider"
    if lo is not None and step and step > 0:
        target = lo + round((target - lo) / step) * step
        target = round(target, 10)
    if lo is not None:
        target = max(lo, target)
    if hi is not None:
        target = min(hi, target)
    return number(float(target)), None


def slider_moved(before, after, wanted, sl, toward=None):
    """{from, to} for the result line, with at_limit when it could not move further (already at the end it was
    asked to go past), refused when it did not move though its range goes on that way (the page did not take the
    value: another handle in the way, a key it does not hear), and limited when it stopped short of what was asked.
    `toward`: +1 or -1 for up and down, which name no value."""
    out = {"from": number(float(before)) if before is not None else None, "to": number(float(after)) if after is not None else None}
    ends = {v for v in (sl.get("min"), sl.get("max")) if v is not None}
    if toward is None and wanted is not None and before is not None:
        toward = (wanted > before) - (wanted < before)
    if after == before and toward:
        if after == (sl.get("max") if toward > 0 else sl.get("min")):
            out["at_limit"] = True
        else:
            out["refused"] = True
            if sl.get("others"):
                out["others"] = [number(float(v)) for v in sl["others"]]
        return out
    if wanted is not None and after is not None and before is not None and after != wanted:
        # Stopped short at another handle of the same slider (a price range's minimum and maximum).
        lo, hi = min(before, wanted), max(before, wanted)
        held = [v for v in sl.get("others") or () if lo <= v <= hi and abs(v - after) <= (sl.get("step") or 1)]
        if held:
            out["held"] = number(float(held[0]))
            return out
    if wanted is not None and after is not None and abs(after - wanted) > 1e-9 and after in ends:
        out["limited"] = True
    return out
