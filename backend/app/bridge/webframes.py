"""Cross-origin frames inside an app's own WebView (a bank's OTP page inside a shop's checkout, a payment
gateway's card form). The bridge reads a WebView's page with its page script (Web.java), which runs in the main
frame only: a frame of another site is blank to it and comes as one opaque "blocked_frame" node. The bridge also
turns on the app's WebView DevTools socket (@webview_devtools_remote_<pid>, Web.debuggable), and DevTools reaches
every frame of the page: this reads those frames exactly as chrome.py reads a Chrome tab's (ChromePages.graft_frames:
the same page script run in each frame's own execution context) and hangs their nodes under the frame's node, placed
by Web.java's own mapping from the page's CSS px to the screen.

Their handles are "wv<n>:<epoch>:<id>:<frame>" (n: one reader per app process), so XposedDevice.call routes their
commands here; they act like a Chrome page's elements (typing as real keys, set_value, choosing by name), with one
difference: a tap is a real Android touch at the element's point on the screen, not a DevTools touch, so the app's
WebView gets it as from a finger, takes the focus and brings up the keyboard. A privately typed value (the runtime's
type_text through the keyboard) then lands in the field.

The main frame stays Web.java's: only frames it could not read are read here.
"""

import asyncio
import contextlib
import json

import websockets

from .chrome import FRAME_DEPTH, ChromeError, ChromePages, Missed, devtools_handle, walk

SOCKET = "webview_devtools_remote_{pid}"
# Seconds after its last read or command that the DevTools session leaves the app's page. An app's own WebView is not
# Chrome, built to be debugged for hours: Amazon's checkout WebView crashed (SIGSEGV) 50 s into a wait with the session
# still attached (2026-12-04, cause not proven). Nothing is attached while a task waits for the user; the next look
# attaches again, and handles from before then are stale (a fresh look gives new ones).
IDLE_DETACH_SECONDS = 20
OWNER_RECT = ("function(){var r=this.getBoundingClientRect();"
              "return [Math.round(r.left+this.clientLeft),Math.round(r.top+this.clientTop)]}")


def page_node(node):
    """A WebView node Web.java has filled (it carries the page's viewport), whatever app it is in."""
    return isinstance(node.get("page"), dict) and node["page"].get("vv") is not None and "c" in node and not node.get("chrome")


def has_blocked(node):
    return any("blocked_frame" in (n.get("f") or ()) for n in walk(node.get("c") or []))


def pick_target(targets, url, box):
    """The DevTools page target that is this WebView: the one showing its URL (fragment aside), visible ones and one
    at the node's place on the screen first. None when no target shows that URL and more than one is visible."""
    def info(t):
        with contextlib.suppress(ValueError, TypeError):
            d = json.loads(t.get("description") or "{}")
            if isinstance(d, dict):
                return d
        return {}

    def bare(u):
        return (u or "").split("#", 1)[0]

    scored = []
    for t in targets:
        d = info(t)
        if d.get("attached") is False:
            continue
        same_url = bool(url) and bare(t.get("url")) == bare(url)
        placed = box is not None and d.get("screenX") is not None and \
            abs(d.get("screenX", 0) - box[0]) <= 2 and abs(d.get("screenY", 0) - box[1]) <= 2
        scored.append((same_url, d.get("visible") is not False, placed, t))
    matching = [s for s in scored if s[0]]
    if matching:
        return max(matching, key=lambda s: (s[1], s[2]))[3]
    visible = [s for s in scored if s[1]]
    return visible[0][3] if len(visible) == 1 else None


class WebViewFrames(ChromePages):
    """The frames of one app process's WebViews, read over that process's DevTools socket."""

    def __init__(self, adb, process, pid, n):
        super().__init__(adb, socket=SOCKET.format(pid=pid), prefix=f"wv{n}")
        self.process, self.pid = process, pid
        self.left = self.top = 0
        self.fx = self.fy = 1.0
        self._idle = None  # the timer that detaches the session (used)

    def used(self):
        """A read or a command just used the session: it detaches IDLE_DETACH_SECONDS after the last one."""
        if self._idle is not None:
            self._idle.cancel()
        loop = asyncio.get_running_loop()
        self._idle = loop.call_later(IDLE_DETACH_SECONDS, lambda: loop.create_task(self.detach()))

    async def detach(self):
        self._idle = None
        with contextlib.suppress(Exception):
            await self.close()  # every tab's websocket closed, frames forgotten

    async def handle(self, cmd, h, args):
        try:
            return await super().handle(cmd, h, args)
        finally:
            self.used()

    def consent_source(self):
        return ""  # an app's page: its cookie banners are the app's

    async def find_visible(self):
        return self.visible  # chosen by fill(), by the WebView node's URL and place

    async def new_tab(self):
        return  # an app's WebView opens no tabs to wait for

    async def fill(self, node):
        """Read the blocked frames under WebView `node` (as Web.java filled it) and hang their nodes in place. A frame
        that cannot be read is left as it was, with its own handle, so a tap on it still works."""
        self.used()
        page = node.get("page") or {}
        vv, b = page.get("vv") or {}, node.get("b")
        if not (b and vv.get("w") and vv.get("h")):
            return
        try:
            target = pick_target(await self.targets(), node.get("url", ""), b)
            if target is None:
                self.problems.append(("web_frame_tree_failed", f"{self.process}: no DevTools page shows {node.get('url', '')[:80]}"))
                return
            tab = await self.tab(target)
        except (ChromeError, TimeoutError, OSError, websockets.WebSocketException) as exc:
            self.problems.append(("web_frame_tree_failed", f"{self.process}: {exc}"))
            return
        self.visible, self.box, self.vv = tab, b, vv
        self.left, self.top = b[0], b[1]
        self.fx, self.fy = (b[2] - b[0]) / vv["w"], (b[3] - b[1]) / vv["h"]

        def to_screen(x, y, vx=vv.get("x", 0), vy=vv.get("y", 0)):  # Web.java Mapper
            return round(self.left + (x - vx) * self.fx), round(self.top + (y - vy) * self.fy)

        blocked = [n for n in walk(node["c"]) if "blocked_frame" in (n.get("f") or ())]
        kept = [(n, {k: n[k] for k in ("h", "src", "fo") if k in n}) for n in blocked]
        try:
            left = await self.graft_frames(node["c"], to_screen, "viewport")
        except (ChromeError, TimeoutError, websockets.WebSocketException) as exc:
            self.problems.append(("web_frame_failed", f"{self.process}: {exc}"))
            left = []
        for n, own in kept:
            if "blocked_frame" in (n.get("f") or ()):  # not read: the bridge's own handle taps it as before
                n.update(own)
        self.problems += [("web_blocked_frame", host) for host in left if host is not None]

    async def frame_origin(self, h):
        """Where the frame holding `h` sits now, in the page's CSS px. A frame inside a frame is asked of its element,
        as chrome.py does; a frame of the main document, whose element Web.java read (not DevTools), is asked of
        DevTools by its frame id (DOM.getFrameOwner), or taken where the last look saw it."""
        x = y = 0
        for _level in range(FRAME_DEPTH):
            frame = self.frame_of(h)[0]
            if frame is None:
                break
            if devtools_handle(frame.owner):
                r = await self.act(frame.owner, "rect")
                origin = r["fo"] if r.get("ok") and r.get("fo") else frame.origin
                x, y, h = x + origin[0], y + origin[1], frame.owner
                continue
            origin = await self.owner_origin(frame) or frame.origin
            return (x + origin[0], y + origin[1])
        return (x, y)

    async def owner_origin(self, frame):
        tab = self.visible
        if tab is None or frame.session is not None:
            return None
        try:
            await tab.send("DOM.getDocument", {"depth": 0})
            owner = await tab.send("DOM.getFrameOwner", {"frameId": frame.id})
            obj = (await tab.send("DOM.resolveNode", {"backendNodeId": owner["backendNodeId"]})).get("object") or {}
            r = await tab.send("Runtime.callFunctionOn", {"objectId": obj["objectId"], "returnByValue": True,
                                                          "functionDeclaration": OWNER_RECT})
        except (ChromeError, TimeoutError, KeyError, websockets.WebSocketException):
            return None
        value = (r.get("result") or {}).get("value")
        return value if isinstance(value, list) and len(value) == 2 else None

    async def touch(self, h, p, long_press=False, aim=False):
        """A real touch on the screen where element `h` is (see chrome.py touch for `p` and `aim`): the WebView gets it
        as a finger's, so a field takes the focus and the keyboard comes up for it."""
        if p.get("scrolled"):
            await asyncio.sleep(0.18)
        if aim:
            a = await self.act(h, "aim", {"x": p["x"], "y": p["y"], "vv": p["vv"]})
            if not a.get("ok"):
                raise Missed(a.get("error") or "the element could not be aimed at")
            p = {**p, "x": a["x"], "y": a["y"]}
        vv = self.vv or {}
        ox, oy = await self.frame_origin(h)
        x = round(self.left + (ox + p["x"] - vv.get("x", 0)) * self.fx)
        y = round(self.top + (oy + p["y"] - vv.get("y", 0)) * self.fy)
        command = f"input swipe {x} {y} {x} {y} 700" if long_press else f"input tap {x} {y}"
        try:
            await self.adb.shell(command)
        except Exception as exc:  # the adb call failed: no touch happened
            raise ChromeError(f"the touch could not be sent: {exc}") from None
