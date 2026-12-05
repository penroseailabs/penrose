"""A frame of another site inside an app's own WebView (a bank's code page inside a shop's checkout): the bridge's
page script (Web.java) reads the main frame and reports the frame as blocked; webframes.py reads it over the app's
WebView DevTools socket and hangs its nodes in place. The tab is the real `chrome.Tab` on the fake DevTools socket
of test_chrome_frames; only adb is faked."""

import asyncio
import json

from app.bridge import chrome, webframes
from app.bridge.devices import XposedDevice
from app.bridge.webframes import WebViewFrames, pick_target

from test_chrome_frames import Socket, by_text, document, nodes_of, tree

PAGE = "https://shop.test/checkout/pay"
BANK = "https://acs.bank.test/otp?txn=1"
VV = {"x": 0, "y": 0, "w": 400, "h": 800, "scale": 1}
BOX = [0, 200, 800, 1800]  # the WebView on screen: 2 screen px per CSS px, its top 200 px down

CODE_PAGE = document("bk", BANK, [
    {"i": 4, "b": [0, 0, 360, 40], "wrole": "textbox", "hint": "OTP", "f": ["click", "edit"]},
    {"i": 6, "b": [0, 60, 360, 100], "wrole": "button", "text": "CONFIRM", "f": ["click"]}], "OTP")


def webview_node(frames):
    """A WebView node as Web.java fills it: screen px, bridge handles (ints), each blocked frame with its src and the
    origin of its content box in the page's CSS px."""
    kids = [{"b": [0, 200, 800, 280], "text": "Paying Shop: $5.04", "dom": True, "virtual": True}]
    for h, src, origin in frames:
        kids.append({"b": [40, 300, 760, 700], "cls": "web:frame", "wrole": "frame", "desc": "acs.bank.test",
                     "f": ["blocked_frame"], "src": src, "fo": origin, "h": h, "dom": True, "virtual": True})
    return {"h": 1, "b": BOX, "url": PAGE, "page": {"vv": VV, "ready": "complete"}, "c": kids}


class Adb:
    def __init__(self):
        self.shells = []

    async def shell(self, command, **_):
        self.shells.append(command)
        return ""

    async def run(self, *args, **_):
        return ""


def reader(socket, n=1):
    pages = WebViewFrames(Adb(), "com.shop.app", "4242", n)
    tab = chrome.Tab("w1", socket)
    tab.frame = "F0"

    async def targets():
        return [{"id": "w1", "type": "page", "url": PAGE, "description": json.dumps({"attached": True, "visible": True})}]

    async def tab_of(target):
        return tab
    pages.targets, pages.tab = targets, tab_of
    return pages


def bank_frame():
    return Socket(documents={(None, 11): CODE_PAGE},
                  trees={None: tree("F0", PAGE, tree("F1", BANK))},
                  contexts={None: {"F0": 10, "F1": 11}})


def test_a_blocked_frame_in_an_app_webview_is_read_over_its_devtools_socket():
    pages = reader(bank_frame())
    node = webview_node([(7, BANK, [20, 50])])
    asyncio.run(pages.fill(node))
    assert pages.problems == []
    assert not [n for n in nodes_of(node) if "blocked_frame" in n.get("f", ())]
    otp = next(n for n in nodes_of(node) if n.get("hint") == "OTP")
    assert otp["h"] == "wv1:bk:4:11"
    # Placed by Web.java's mapping: the frame's origin in the page, then 2 screen px per CSS px below the WebView's top.
    assert otp["b"] == [0 + 20 * 2, 200 + 50 * 2, (20 + 360) * 2, 200 + (50 + 40) * 2]
    assert by_text(node, "CONFIRM")["h"] == "wv1:bk:6:11"
    assert pages.socket == "webview_devtools_remote_4242"
    assert pages.frames["11"] == chrome.Frame(None, 11, "F1", 7, [20, 50])


def test_a_frame_devtools_cannot_read_keeps_the_bridge_handle_that_taps_it():
    pages = reader(Socket(documents={}, trees={None: tree("F0", PAGE)}))
    node = webview_node([(7, "https://ads.test/x", [20, 50])])
    asyncio.run(pages.fill(node))
    frame = next(n for n in nodes_of(node) if n.get("cls") == "web:frame")
    assert frame["h"] == 7 and "blocked_frame" in frame["f"] and frame["src"] == "https://ads.test/x"
    assert pages.problems == [("web_blocked_frame", "ads.test")]


def test_a_tap_in_the_frame_is_a_real_touch_where_the_field_is_on_screen():
    socket = bank_frame()
    pages = reader(socket)
    asyncio.run(pages.fill(webview_node([(7, BANK, [20, 50])])))
    r = asyncio.run(pages.click("wv1:bk:4:11"))
    assert r == {"ok": True, "via": "chrome_tap", "page_saw_click": True}
    # prepare answers (35, 15) inside the frame; DevTools does not know the frame's element here, so its origin is
    # where the look saw it: (20 + 35, 50 + 15) CSS px, 2 screen px each, below the WebView's top.
    assert pages.adb.shells == [f"input tap {(20 + 35) * 2} {200 + (50 + 15) * 2}"]
    assert not [m for _, m, _ in socket.commands if m == "Input.dispatchTouchEvent"]


def test_commands_on_a_webview_frame_handle_go_to_that_apps_reader():
    device = XposedDevice(serial="emulator-test")
    asked = []

    class Pages:
        def __init__(self, prefix, process):
            self.prefix, self.process = prefix, process

        async def handle(self, cmd, h, args):
            asked.append((self.prefix, cmd, h))
            return {"ok": True}
    device.webviews = {"com.a": Pages("wv1", "com.a"), "com.b": Pages("wv10", "com.b")}
    r = asyncio.run(device.call("click", h="wv10:bk:4:11"))
    assert r == {"ok": True, "_process": "com.b"}
    assert asked == [("wv10", "click", "wv10:bk:4:11")]
    gone = asyncio.run(device.call("click", h="wv3:bk:4:11"))
    assert gone["ok"] is False and "stale" in gone["error"]


def test_the_target_is_the_one_showing_the_webviews_page():
    targets = [{"id": "a", "url": "https://other.test/", "description": json.dumps({"attached": True, "visible": True})},
               {"id": "b", "url": PAGE + "#top", "description": json.dumps({"attached": True, "visible": False})},
               {"id": "c", "url": PAGE, "description": json.dumps({"attached": True, "visible": True})}]
    assert pick_target(targets, PAGE, BOX)["id"] == "c"
    assert pick_target(targets[:2], PAGE, BOX)["id"] == "b"
    assert pick_target(targets[:1], "https://gone.test/", BOX)["id"] == "a"  # the one visible page
    assert pick_target([], PAGE, BOX) is None


def test_only_filled_webview_pages_with_a_blocked_frame_are_read():
    assert webframes.page_node(webview_node([])) and not webframes.has_blocked(webview_node([]))
    assert webframes.has_blocked(webview_node([(7, BANK, [20, 50])]))
    assert not webframes.page_node({"desc": "Web View", "chrome": True, "page": {"vv": VV}, "c": []})
