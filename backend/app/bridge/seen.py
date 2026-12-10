"""Words printed inside pictures, in apps and on web pages.

A shop's tile, a banner, an offer card, a pin: the app or the site draws the words ("Min. 50% Off", a brand's name)
into a picture, so the view tree holds a tappable element with nothing to say, or an image whose alt text or
description (when there is one) does not say what it shows. Here the pixels of every picture on screen, and of every
tappable element without words, are read by a text recogniser, and what it reads is put on the node as `seen`, which
the Screen prints as seen="...". Words the app or page already says at that place are left out.

A picture is read from its own image where the app or page hands it over (an image view's bitmap, a page's image
file from Chrome's cache or its data: URL), cut to the part that shows: only what is printed in the picture, never
the page's words laid over it nor half a word cut by its edge (a sign-in page's illustration sat under the page's
form, 2026-12-10). The screen's pixels are the fallback, for a picture with no image of its own (a Compose image, a
canvas, a page's image the cache no longer holds) and for a wordless tappable element.

How a look stays quick (measured 2026-12-10 on one shop's home screen, 720 x 1600, 11 wordless tiles):
  - the picture comes from the emulator's own gRPC service: about 14 ms (adb's screencap took 500);
  - only those elements' pixels are read, packed onto one picture, never the whole screen (about 240 ms
    for all 11 on a GPU and 450 on the CPU, where the whole screen took 330 and 900);
  - what a tile said is remembered by its pixels, so a tile seen before costs nothing; a picture's own image is
    asked for once for what it shows on screen, and read beside the screen's tiles;
  - a look waits at most MAX_WAIT for the reading; what is not read by then is there on the next look;
  - a GPU is used where ONNX Runtime offers one (DirectML on Windows; macOS and Linux read on the CPU).

The recogniser is RapidOCR (PaddleOCR's models on ONNX Runtime): one package for Windows, macOS and Linux. Without
it installed, or on a phone started without the emulator's gRPC service, nothing is read and the Screen is as it
was. What is read is a hint: the recogniser can drop a space, a currency sign or a digit, and is confident when
wrong.
"""

import asyncio
import base64
import difflib
import hashlib
import importlib.util
import io
import logging
import re
import time
from dataclasses import dataclass, field

try:
    # With the service, on its main thread, before anything else runs: a first import on the reader's thread
    # holds numpy's import lock while its DLLs load, and a look that imported it on the event loop then waited
    # on that lock with the whole gateway (2026-12-10, when the DLL load itself hung).
    import numpy as np
except ImportError:  # picture words are off (Reader.installed)
    np = None
try:
    from PIL import Image
except ImportError:  # pictures are read off the screen only
    Image = None
try:
    import resvg_py  # SVG drawings (a logo, an illustration), drawn to pixels to be read like any picture
except ImportError:
    resvg_py = None

from ..config import settings as app_settings
from .screen import (
    TAP_FLAGS,
    clean,
    container,
    hidden_behind,
    own_text,
    role,
    subtree_texts,
    walk_nodes,
)

log = logging.getLogger(__name__)

MAX_WAIT = 0.3  # seconds a look waits for the reading, the picture included: a new screen's tiles on a GPU fit
MIN_SCORE = 0.7  # the recogniser's own score below which a line is dropped (a photo's texture read as a letter)
FRAME_WIDTH = 720  # the picture is asked for no wider: a wider phone's text is as large on it as a 720 px phone's
MIN_SIDE = 32  # display px: smaller than this holds no words worth the reading (an icon)
MAX_SHARE = 0.6  # of the display: larger is a screen's background, not a tile
MAX_LINES = 6  # lines kept for one element
MAX_SEEN = 120  # characters kept for one element
CACHE_TILES = 2000  # tiles remembered, oldest forgotten first
CANVAS_HEIGHT = 1920  # px: the tiles of one reading; the engine shrinks a taller picture
GAP = 8  # px of white between packed tiles, so two tiles' words are never joined into one line
STALE = 5.0  # seconds: a reading asked for longer ago is of a screen the agent has left
RESTLESS = 2  # looks in a row a tile's pixels changed after which it is no longer waited for (a video, a spinner)
KNOWN_PAD = 12  # display px around a text node within which a read line is that node's own words
FAILURES = 3  # readings that may fail before the reader is turned off for this run of the service
OWN_SIDE = 1280  # px: a picture's own image is read no larger on its longer side
OWN_ASKS = 3  # pictures' own images asked for at once
OWN_WAIT = 4.0  # seconds an app or the browser has to hand a picture's own image over
MISSING = object()


def squeezed(text):
    """Letters and digits only, lower case: how two readings of the same words are compared."""
    return re.sub(r"[\W_]+", "", text.lower())


def area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def inside(a, b):
    return b[0] <= a[0] and b[1] <= a[1] and b[2] >= a[2] and b[3] >= a[3]


def meet(a, b):
    """The part two boxes share, or None."""
    box = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    return box if box[0] < box[2] and box[1] < box[3] else None


def overlap(a, b):
    """Whether two boxes share at least half of the smaller one."""
    shared = meet(a, b)
    return bool(shared) and area(shared) >= 0.5 * min(area(a), area(b))


def box_of(node):
    b = node.get("b")
    return tuple(b) if isinstance(b, (list, tuple)) and len(b) == 4 else None


def display_size(windows):
    """The display's (width, height) in the pixels the nodes' bounds are in, from the windows' frames."""
    frames = [w["frame"] for w in windows if w.get("frame")]
    return (max(f[2] for f in frames), max(f[3] for f in frames)) if frames else None


def free_of_bars(size, bars):
    """The part of the display no system bar is drawn over ((left, top, right, bottom)): the status bar's clock and
    the navigation bar's buttons sit on top of an app that draws edge to edge, and would be read as a tile's words.
    `bars`: the bars' frames, each along one edge of the display."""
    left, top, right, bottom = 0, 0, *size
    for x1, y1, x2, y2 in bars:
        if x2 - x1 >= size[0] * 0.9:  # across the display: at its top or its bottom
            if y1 <= 0 and y2 < size[1] / 2:
                top = max(top, y2)
            elif y2 >= size[1] and y1 > size[1] / 2:
                bottom = min(bottom, y1)
        elif y2 - y1 >= size[1] * 0.9:  # down a side (the navigation bar of a phone held sideways)
            if x1 <= 0 and x2 < size[0] / 2:
                left = max(left, x2)
            elif x2 >= size[0] and x1 > size[0] / 2:
                right = min(right, x1)
    return left, top, right, bottom


def wordless_tile(node):
    """A tappable element with no words in it or said of it, in an app or on a web page: what a picture's words would
    name (a banner drawn as a background, a tile). Not a list or scroll area (its children are the tiles), not a
    field."""
    flags = set(node.get("f", []))
    return (bool(flags & (TAP_FLAGS | {"long"})) and not flags & {"edit", "select", "adjust", "covered", "password"}
            and not container(node) and not any(node.get(k) for k in ("webview", "hint", "inline"))
            and not subtree_texts(node))


def picture(node):
    """A picture: an app's image, a web page's image or canvas. It is read whatever words come with it (a page's alt
    text, a description, a file or drawable name): those seldom say what is printed in it. Its words that the app or
    page says at that place are dropped when they are given out (said_already)."""
    return (not set(node.get("f", [])) & {"covered", "password"}
            and (node.get("wrole") in ("img", "canvas") or (not node.get("dom") and role(node) == "Image")))


@dataclass
class Tile:
    box: tuple  # (left, top, right, bottom) in display px: the outermost wordless element, as far as it shows
    # (node, box, drawn): it and the wordless elements inside it; `drawn` counts up in the order the screen is drawn
    holders: list = field(default_factory=list)


def wordless(windows, size, bars=()):
    """The elements of a display snapshot's windows (bottom first) whose pictures are read, as Tiles: the wordless
    tappable ones and every picture. An element is cut to the display without its system bars (`bars`, their frames)
    and to the lists and scroll areas it sits in (what is scrolled out of them shows something else), and left out
    where a window above covers it. A wordless element as large as most of the display is a screen's background; a
    picture is read at any size (a photo opened full screen, a page's banner)."""
    found = []
    screen = free_of_bars(size, bars)
    for index, w in enumerate(windows):
        if w.get("kind") in ("unreadable", "keyboard") or hidden_behind(windows, index):
            continue
        above = [tuple(o["frame"]) for o in windows[index + 1:] if o.get("frame")]

        def walk(node, view):
            # What is inside a covered element is covered too (a page's pins under its sign-up wall): its pixels
            # show what lies on top, whose words are not its own.
            if "covered" in node.get("f", ()):
                return
            box = box_of(node)
            if box and container(node):
                view = meet(view, box) or view
            image = bool(box) and picture(node)
            if box and (image or wordless_tile(node)) and (shown := meet(box, view)):
                wide, tall = shown[2] - shown[0], shown[3] - shown[1]
                if (wide >= MIN_SIDE and tall >= MIN_SIDE and (image or wide * tall <= MAX_SHARE * size[0] * size[1])
                        and not any(meet(shown, frame) for frame in above)):
                    found.append((node, shown))
            for child in node.get("c", []):
                walk(child, view)

        for node in w.get("nodes", []):
            walk(node, screen)
    tiles = []
    for drawn, (node, box) in sorted(enumerate(found), key=lambda item: -area(item[1][1])):
        outer = next((t for t in tiles if inside(box, t.box)), None)
        if outer is None:
            tiles.append(outer := Tile(box))
        outer.holders.append((node, box, drawn))
    return tiles


def said(windows):
    """Every node with words of its own and where it is drawn, as (squeezed words, box): a line read at that place
    that says the same is the app's own text, already on the Screen."""
    known = []
    for w in windows:
        for node in walk_nodes(w.get("nodes", [])):
            if (box := box_of(node)) and (words := squeezed(" ".join(own_text(node)))):
                known.append((words, box))
    return known


def said_already(text, x, y, known):
    words = squeezed(text)
    return any(box[0] - KNOWN_PAD <= x <= box[2] + KNOWN_PAD and box[1] - KNOWN_PAD <= y <= box[3] + KNOWN_PAD
               and (words in theirs or theirs in words) for theirs, box in known)


def said_over(text, place, known):
    """Whether the app or page says `text` anywhere over `place` (a picture's box): a line read in the picture's own
    image has no place on screen finer than that. Never by a word of a few letters inside the line ("RP")."""
    words = squeezed(text)
    return any(meet(place, box) and (words in theirs or (len(theirs) >= 4 and theirs in words)) for theirs, box in known)


def alike(a, b):
    """Whether two readings are the same words, one perhaps cut short or misread in a letter or two ("Min.60% O1",
    "Min. 60% Off"): most of the shorter one's letters and digits are found in the longer, in order."""
    a, b = sorted((squeezed(a), squeezed(b)), key=len)
    if len(a) < 2:
        return False
    if a in b:
        return True
    same = sum(block.size for block in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks())
    return same >= 0.75 * len(a)


def in_reading_order(lines):
    return sorted(lines, key=lambda line: (round(line[2] / 16), line[1]))


def assign(tiles, lines, known, own=None):
    """Give the lines read on the tiles ((text, x, y), the line's middle in display px) to their elements, in
    reading order: each line to the wordless element drawn last among those that hold its middle. That is the
    innermost of nested ones (a card's own button), and the one on top where two overlap: a tile scrolled under a
    bar that stays in place shows the bar's pictures, not its own. A line the app says itself at that place is
    dropped, and so is one of a single character (a photo's stray mark).

    `own`: the pictures read from their own images ({id(node): (node, box, lines)}, the lines in the image's own
    px). Each takes its own lines and none of the screen's: a line read on the screen over it is words laid on it
    by the app or page (dropped, or the enclosing wordless tile's), or its own again (dropped)."""
    own = own or {}
    everyone = [holder for tile in tiles for holder in tile.holders if id(holder[0]) not in own]
    given = {}

    def give(node, text):
        words = given.setdefault(id(node), (node, []))[1]
        if text not in words and len(words) < MAX_LINES:
            words.append(text)

    for node, place, found in own.values():
        for text, *_ in in_reading_order(found):
            text = clean(text).replace('"', "'")
            if len(squeezed(text)) >= 2 and not said_over(text, place, known):
                give(node, text)
    for text, x, y in in_reading_order(lines):
        text = clean(text).replace('"', "'")
        if len(squeezed(text)) < 2 or said_already(text, x, y, known):
            continue
        under = [found for _, b, found in own.values() if b[0] <= x <= b[2] and b[1] <= y <= b[3]]
        if any(alike(text, theirs) for found in under for theirs, *_ in found):
            continue
        holders = [h for h in everyone if h[1][0] <= x <= h[1][2] and h[1][1] <= y <= h[1][3]]
        if not holders:
            continue
        give(max(holders, key=lambda holder: holder[2])[0], text)
    for node, words in given.values():
        seen = " · ".join(words)
        node["seen"] = seen if len(seen) <= MAX_SEEN else seen[:MAX_SEEN].rsplit(" ", 1)[0] + "…"


def pack(pieces, width):
    """Tiles' pixels side by side in rows on white pictures no wider than `width` and no taller than CANVAS_HEIGHT:
    (picture, [(key, x, y, wide, tall)]) for each. `pieces` are (key, pixels) with pixels a height x width x 3
    array."""
    width = max([width, *(px.shape[1] for _, px in pieces)])
    pages, rows, row, used, tall, total = [], [], [], 0, 0, 0

    def end_row():
        nonlocal row, used, tall, total
        if row:
            rows.append((row, tall))
            total += tall + GAP
        row, used, tall = [], 0, 0

    def end_page():
        nonlocal rows, total
        end_row()
        if rows:
            pages.append(rows)
        rows, total = [], 0

    for key, px in sorted(pieces, key=lambda piece: -piece[1].shape[0]):
        if row and used + px.shape[1] > width:
            end_row()
        if rows and total + px.shape[0] > CANVAS_HEIGHT:
            end_page()
        row.append((key, px))
        used += px.shape[1] + GAP
        tall = max(tall, px.shape[0])
    end_page()
    for rows in pages:
        wide = max(sum(px.shape[1] + GAP for _, px in row) for row, _ in rows)
        high = sum(tall + GAP for _, tall in rows)
        # Never a thin strip: the engine takes a picture eight times wider than tall for a single line of text.
        canvas = np.full((max(high, 128, wide // 6), max(wide, 128), 3), 255, np.uint8)
        placed, y = [], 0
        for row, tall in rows:
            x = 0
            for key, px in row:
                canvas[y:y + px.shape[0], x:x + px.shape[1]] = px
                placed.append((key, x, y, px.shape[1], px.shape[0]))
                x += px.shape[1] + GAP
            y += tall + GAP
        yield canvas, placed


class Reader:
    """The recogniser and what it has read, for every phone of this service. It is loaded on first use, on its own
    thread, and every reading runs on that thread: one at a time, never on the event loop."""

    def __init__(self):
        self.engine = None
        self.usable = None  # None: not yet looked for; False: not installed, or it kept failing
        self.failures = 0
        self.cache = {}  # a tile's key -> its lines ((text, x, y) from the tile's corner, in picture px)
        self._thread = None
        self._warming = False

    def installed(self):
        if self.usable is None:
            self.usable = all(importlib.util.find_spec(name) for name in ("rapidocr", "onnxruntime", "numpy"))
            if not self.usable:
                log.info("Picture words are off: rapidocr and onnxruntime are not installed")
        return self.usable

    @property
    def thread(self):
        if self._thread is None:
            from concurrent.futures import ThreadPoolExecutor
            self._thread = ThreadPoolExecutor(1, thread_name_prefix="picture-words")
        return self._thread

    def load(self):
        import onnxruntime
        from rapidocr import RapidOCR

        def make(gpu):
            # Det.limit_side_len 32: the engine enlarges any picture whose short side is under its shipped 736 px,
            # which made a small tile cost as much as a screen. Its models load at the first run, which is also
            # several times slower than the next: both are paid here, on a blank picture.
            engine = RapidOCR(params={"Det.limit_side_len": 32, "Global.text_score": MIN_SCORE,
                                      "Global.log_level": "error", "EngineConfig.onnxruntime.use_dml": gpu})
            engine(np.full((160, 320, 3), 255, np.uint8), use_cls=False)
            return engine

        gpu = "DmlExecutionProvider" in onnxruntime.get_available_providers()
        began = time.monotonic()
        try:
            self.engine = make(gpu)
        except Exception:  # noqa: BLE001 - a GPU the provider cannot use: the CPU reads the same
            if not gpu:
                raise
            log.warning("Picture words: the GPU could not be used, reading on the CPU", exc_info=True)
            gpu = False
            self.engine = make(False)
        log.info("Picture words: recogniser loaded in %.0f ms on the %s", (time.monotonic() - began) * 1000,
                 "GPU" if gpu else "CPU")

    def warm(self):
        """Load the recogniser now, on its thread, so that the first screen with tiles does not wait for it (about
        1.5 s with a GPU)."""
        if self.engine is None and not self._warming:
            self._warming = True
            self.thread.submit(self.read, [], time.monotonic(), 0)

    def read(self, pieces, asked, width):
        """Read the tiles not yet known ((key, pixels) each) and remember what each says. On the reader's thread."""
        try:
            if time.monotonic() - asked > STALE:
                return
            if self.engine is None:
                self.load()

            todo = list({key: (key, px) for key, px in pieces if key not in self.cache}.values())
            if not todo:
                return
            for canvas, placed in pack(todo, width):
                # The emulator's pixels are RGB; the engine expects OpenCV's order.
                result = self.engine(np.ascontiguousarray(canvas[:, :, ::-1]), use_cls=False)
                lines = {key: [] for key, *_ in placed}
                for points, text in zip(result.boxes if result.boxes is not None else [], result.txts or [], strict=False):
                    x = float(sum(p[0] for p in points)) / len(points)
                    y = float(sum(p[1] for p in points)) / len(points)
                    for key, left, top, wide, tall in placed:
                        if left <= x < left + wide and top <= y < top + tall:
                            lines[key].append((text, x - left, y - top))
                            break
                for key, found in lines.items():
                    self.cache[key] = tuple(found)
            while len(self.cache) > CACHE_TILES:
                self.cache.pop(next(iter(self.cache)), None)
            self.failures = 0
        except Exception:  # noqa: BLE001 - reading pictures must never break a look
            self.failures += 1
            log.warning("Picture words: a reading failed", exc_info=True)
            if self.engine is None or self.failures >= FAILURES:
                self.usable = False
                log.warning("Picture words are off until the service restarts")


reader = Reader()


def cut(pixels, wide, tall, boxes, scale):
    """Each box's pixels out of a picture of the screen (RGB bytes, wide x tall), with a key that names them:
    [(key, pixels)] in the boxes' order. `scale`: picture px per display px."""
    picture = np.frombuffer(pixels, np.uint8).reshape(tall, wide, 3)
    pieces = []
    for box in boxes:
        left, top, right, bottom = (round(v * scale) for v in box)
        px = picture[max(0, top):min(tall, bottom), max(0, left):min(wide, right)]
        key = hashlib.blake2b(px.tobytes(), digest_size=12).digest() + bytes(f"{px.shape[1]}x{px.shape[0]}", "ascii")
        pieces.append((key, px))
    return pieces


# A link out of an SVG drawing (an image it pulls in, another file): the file is the page's, and a link to a file on
# this computer would be drawn into what is read. Only its own data: and #fragment links are kept.
SVG_LINK = re.compile(rb"""\s(?:xlink:)?href\s*=\s*(?:"(?!data:|#)[^"]*"|'(?!data:|#)[^']*')""", re.I)
SVG_SIDE = 960  # px: a small drawing (a logo of 120 x 24) is drawn larger, to this on its longer side


def drawn_svg(raw):
    """An SVG drawing as PNG bytes on white, at least SVG_SIDE on its longer side, or None without the drawing
    library or when it cannot be drawn."""
    if resvg_py is None:
        return None
    svg = SVG_LINK.sub(b"", raw).decode("utf-8", "replace")
    try:
        png = resvg_py.svg_to_bytes(svg_string=svg, background="#ffffff")
        side = max(Image.open(io.BytesIO(png)).size)
        if 0 < side < SVG_SIDE:
            png = resvg_py.svg_to_bytes(svg_string=svg, background="#ffffff", zoom=min(8.0, SVG_SIDE / side))
    except (ValueError, OSError):  # not a drawing it can make, or no picture came of it
        return None
    return png


def decode(data, part=None):
    """A picture's own image (base64 of a JPEG, PNG, WebP... as the app or page handed it over) as RGB pixels, cut to
    `part` (fractions of it: left, top, right, bottom) and no larger than OWN_SIDE; transparency on white. An SVG
    drawing is drawn first (drawn_svg). None when it is not an image this can open, or too small to hold words."""
    raw = base64.b64decode(data)
    if b"<svg" in raw[:1024].lower() and (raw := drawn_svg(raw)) is None:
        return None
    image = Image.open(io.BytesIO(raw))
    image.draft("RGB", (OWN_SIDE, OWN_SIDE))  # a large JPEG is decoded at a fraction of its size
    if image.mode in ("RGBA", "LA", "P", "PA"):
        image = image.convert("RGBA")
        flat = Image.new("RGB", image.size, (255, 255, 255))
        flat.paste(image, mask=image.getchannel("A"))
        image = flat
    else:
        image = image.convert("RGB")
    if part:
        w, h = image.size
        left, top, right, bottom = (min(1.0, max(0.0, float(v))) for v in part)
        image = image.crop((round(left * w), round(top * h), round(right * w), round(bottom * h)))
    if min(image.size) < MIN_SIDE / 2:
        return None
    if max(image.size) > OWN_SIDE:
        image.thumbnail((OWN_SIDE, OWN_SIDE), Image.LANCZOS)
    return np.asarray(image, np.uint8)


def asks_own(node):
    """Whether a picture's own image can be asked for: it has a handle the bridge or Chrome answers by (an element
    read through accessibility takes taps only)."""
    h = node.get("h")
    return h is not None and not str(h).startswith("ua:")


def processes(windows):
    """Each node's process, by id(node)."""
    found = {}
    for w in windows:
        for node in walk_nodes(w.get("nodes", [])):
            found[id(node)] = w.get("process")
    return found


class PictureWords:
    """One phone's wordless elements given the words their pictures show (the module's notes say how).

    `fetch`: async (process, node) -> the bridge's or Chrome's answer to capture as "source", visible (a picture's
    own image, as much of it as shows), or None to read every picture off the screen."""

    def __init__(self, serial, fetch=None):
        self.serial = serial
        self.fetch = fetch if Image is not None else None
        self._channel = None
        self._shot = None
        # Each tile of the last look, by its element and place: (its pixels' key, the looks in a row they changed,
        # the key of what was last read there).
        self._places = {}
        self._own_places = {}  # the same for each picture read from its own image, with the lines last read in it
        self._asking = asyncio.Semaphore(OWN_ASKS)
        self._pending = {}  # a picture's pixels' key -> the task reading its own image
        self._new_areas = []  # for each of the last RESTLESS looks, the boxes whose pixels were new on it

    async def own_words(self, process, node, key):
        """Ask for a picture's own image and read it, remembered under ("own", key) with its pixels on screen: the
        lines read in it, or None when it has none to hand over (it is then read off the screen)."""
        try:
            async with self._asking:
                answer = await asyncio.wait_for(self.fetch(process, node), OWN_WAIT)
            if answer and answer.get("ok") and answer.get("source") and answer.get("jpeg"):
                px = await asyncio.to_thread(decode, answer["jpeg"], answer.get("part"))
                if px is not None:
                    await asyncio.get_running_loop().run_in_executor(
                        reader.thread, reader.read, [(("own", key), px)], time.monotonic(), FRAME_WIDTH)
                    return  # read, or the reading failed and it is asked for again on a later look
        except Exception:  # noqa: BLE001 - the app went away, the page changed, an image this cannot open
            log.debug("Picture words: a picture's own image could not be read", exc_info=True)
        reader.cache[("own", key)] = None

    def own_pictures(self, tiles, owners, pixels, wide, tall, scale):
        """The pictures read from their own images this look: ({id(node): (node, box, pixels' key)}, the readings
        under way, as (box, job)). Reading starts for each one whose pixels on screen are new; one that keeps changing (an
        animation) is not asked for again and keeps what it last said."""
        mine = [(node, box) for tile in tiles for node, box, _ in tile.holders if picture(node) and asks_own(node)]
        before, self._own_places = self._own_places, {}
        own, waits = {}, []
        for (node, box), (key, _) in zip(mine, cut(pixels, wide, tall, [b for _, b in mine], scale), strict=True):
            place = (node["h"], box)
            last = before.get(place)
            changed = 0 if last is None or last[0] == key else last[1] + 1
            found = reader.cache.get(("own", key), MISSING)
            if found is None:
                continue  # nothing of its own: read off the screen
            if found is MISSING and changed >= RESTLESS and last is not None:
                found = last[2]
            elif found is MISSING:
                job = self._pending.get(key)
                if job is None:
                    job = self._pending[key] = asyncio.ensure_future(self.own_words(owners.get(id(node)), node, key))
                    job.add_done_callback(lambda _, key=key: self._pending.pop(key, None))
                waits.append((box, job))
            self._own_places[place] = (key, changed, found if found is not MISSING else (last[2] if last else ()))
            own[id(node)] = (node, box, key)
        return own, waits

    async def close(self):
        channel, self._channel, self._shot = self._channel, None, None
        if channel is not None:
            await channel.close()

    def reachable(self):
        """Whether this phone's emulator offers its gRPC service (the app's own phones do; a phone started without
        `-grpc ... -grpc-use-token` does not, and then nothing is read, nor is the recogniser loaded)."""
        from ..gateway import emulator_frames  # here: the gateway's package imports this one

        if self._shot is None:
            found = emulator_frames.discover(self.serial) if self.serial else None
            if found:
                self._channel, self._shot = emulator_frames.open_screenshot(*found)
        return self._shot is not None

    async def picture(self, width, height):
        """The screen now as (width, height, RGB bytes) from the emulator's gRPC service, or None without one."""
        if not self.reachable():
            return None
        try:
            wide, tall, pixels = await self._shot(width, height)
        except Exception:  # noqa: BLE001 - the emulator went away or was restarted: found again on the next look
            await self.close()
            return None
        return (wide, tall, pixels) if wide and len(pixels) == wide * tall * 3 else None

    async def add(self, windows, keyboard=False, bars=()):
        """Put `seen` on the wordless tappable elements of a display snapshot's windows, in place. With the keyboard
        up nothing is read: its keys would be read as a tile's words. `bars`: the system bars' frames."""
        if not app_settings.picture_words or not reader.installed() or not self.reachable():
            return
        reader.warm()
        if keyboard:
            return
        began = time.monotonic()
        size = display_size(windows)
        tiles = wordless(windows, size, bars) if size else []
        if not tiles:
            return
        width = min(size[0], FRAME_WIDTH)
        shot = await self.picture(width, round(size[1] * width / size[0]))
        if not shot:
            return
        wide, tall, pixels = shot
        if abs(wide / tall - size[0] / size[1]) > 0.03:  # turned or letterboxed: the bounds would not fit it
            return
        scale = wide / size[0]
        own, waits = self.own_pictures(tiles, processes(windows), pixels, wide, tall, scale) if self.fetch else ({}, [])
        # Off the screen: the tiles with an element that is not read from its own image.
        screen_tiles = [t for t in tiles if any(id(node) not in own for node, *_ in t.holders)]
        pieces = cut(pixels, wide, tall, [t.box for t in screen_tiles], scale)
        # A tile whose pixels change from look to look (a video, a banner that turns) would be waited for on every
        # look: after RESTLESS changes in a row it is read behind the look, and shows what it last said. So is
        # anything new where something was new on each of the last RESTLESS looks: a carousel's banners slide
        # through one place, each a new element at a new place on every look.
        busy = len(self._new_areas) >= RESTLESS

        def settled(box):
            return not busy or not all(any(overlap(box, seen_new) for seen_new in look) for look in self._new_areas)

        places, restless = {}, set()
        for tile, (key, _) in zip(screen_tiles, pieces, strict=True):
            place = (tile.holders[0][0].get("h"), tile.box)
            before = self._places.get(place)
            changed = 0 if before is None or before[0] == key else before[1] + 1
            places[place] = (key, changed, before[2] if before else None)
            if changed >= RESTLESS:
                restless.add(key)
        missing = [piece for piece in pieces if piece[0] not in reader.cache]
        boxes = {key: tile.box for tile, (key, _) in zip(screen_tiles, pieces, strict=True)}
        new_areas = [box for box, _ in waits] + [boxes[key] for key, _ in missing]
        waits = [job for box, job in waits if settled(box)]
        if missing:
            job = asyncio.get_running_loop().run_in_executor(reader.thread, reader.read, missing, time.monotonic(), wide)
            if any(key not in restless and settled(boxes[key]) for key, _ in missing):
                waits.append(job)
        # Only where the rest of the screen stayed as it was: after a scroll most of it is new, and is waited for.
        if len(new_areas) > max(2, (len(own) + len(pieces)) / 3):
            new_areas = []
        self._new_areas = [*self._new_areas, new_areas][-RESTLESS:]
        left = MAX_WAIT - (time.monotonic() - began)
        if waits and left > 0:
            await asyncio.wait(waits, timeout=left)
        lines = []
        for tile, (place, (key, changed, last)) in zip(screen_tiles, places.items(), strict=True):
            last = key if key in reader.cache else last
            places[place] = (key, changed, last)
            for text, x, y in reader.cache.get(last) or ():
                lines.append((text, tile.box[0] + x / scale, tile.box[1] + y / scale))
        self._places = places
        words = {}
        for ident, (node, box, key) in own.items():
            found = reader.cache.get(("own", key), MISSING)
            if found is None:
                continue  # learnt just now that it has no image of its own: off the screen from the next look
            if found is MISSING:  # still being read: nothing yet, or what it last said if it keeps changing
                _, changed, last = self._own_places.get((node["h"], box), (None, 0, ()))
                found = last if changed >= RESTLESS else ()
            else:
                self._own_places[(node["h"], box)] = (key, self._own_places[(node["h"], box)][1], found)
            words[ident] = (node, box, found)
        assign(tiles, lines, said(windows), words)
