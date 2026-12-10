"""Words printed inside pictures, read for the elements an app gives no words for (app/bridge/seen.py)."""

import asyncio
import time

import pytest
from app.bridge import seen
from app.bridge.screen import render
from phone import element, label, snapshot


def tile(h, box, *children, **extra):
    return element(h, cls="android.view.ViewGroup", b=list(box), **({"c": list(children)} if children else {}), **extra)


def windows_of(*nodes):
    return snapshot(*nodes)["windows"]


SIZE = (1080, 2400)


def test_a_tappable_element_without_words_is_a_tile_and_one_with_words_is_not():
    banner = tile(1, (0, 300, 540, 700))
    named = tile(2, (540, 300, 1080, 700), label(3, "Shoes", b=[560, 320, 700, 360]))
    tiles = seen.wordless(windows_of(banner, named), SIZE)
    assert [t.box for t in tiles] == [(0, 300, 540, 700)]
    assert tiles[0].holders[0][0] is banner


def test_lists_and_fields_are_never_tiles():
    scroll = element(1, cls="android.widget.ScrollView", flags=("click", "can_scroll_down"), b=[0, 0, 1080, 1200])
    box = element(2, flags=("edit", "click"), cls="android.widget.EditText", b=[0, 1200, 1080, 1300])
    assert seen.wordless(windows_of(scroll, box), SIZE) == []


def test_a_named_icon_and_a_web_link_without_words_are_read_like_any_tile():
    cart = element(3, cls="android.widget.ImageButton", icon="ic_cart", b=[0, 1300, 200, 1500])
    link = element(4, cls="a", dom=True, wrole="link", b=[0, 1500, 400, 1700])
    assert [t.box for t in seen.wordless(windows_of(cart, link), SIZE)] == [(0, 1500, 400, 1700), (0, 1300, 200, 1500)]


def test_every_picture_is_read_whatever_words_come_with_it_and_at_any_size():
    # Not tappable, named by its alt text or description, or as large as the screen: each is still read.
    photo = element(1, cls="android.widget.ImageView", flags=(), b=[0, 200, 1080, 2300])
    pin = element(2, cls="img", dom=True, wrole="img", flags=(), desc="Pin image", b=[0, 300, 500, 900])
    chart = element(3, cls="canvas", dom=True, wrole="canvas", flags=("opaque",), b=[540, 300, 1000, 900])
    named = element(4, cls="android.widget.ImageView", flags=(), desc="Banner", b=[0, 100, 300, 180])
    tiles = seen.wordless(windows_of(photo, pin, chart, named), SIZE)
    held = {node["h"] for t in tiles for node, *_ in t.holders}
    assert held == {1, 2, 3, 4}


def test_a_picture_inside_a_covered_element_is_not_read():
    # A page's pins under its sign-up wall: the pins are marked covered, their images are not, and their pixels show
    # the wall.
    pin_image = element(2, cls="img", dom=True, wrole="img", flags=(), b=[0, 300, 500, 900])
    pin = element(1, cls="button", dom=True, wrole="button", flags=("click", "covered"), b=[0, 300, 500, 900],
                  c=[pin_image])
    assert seen.wordless(windows_of(pin), SIZE) == []


def test_a_pictures_own_alt_text_is_not_repeated_in_what_is_seen():
    pin = element(1, cls="img", dom=True, wrole="img", flags=(), desc="Summer sale", b=[0, 300, 500, 900])
    windows = windows_of(pin)
    tiles = seen.wordless(windows, SIZE)
    seen.assign(tiles, [("SUMMER SALE", 250, 500), ("Up to 70% off", 250, 600)], seen.said(windows))
    assert pin["seen"] == "Up to 70% off"


def test_a_picture_with_words_in_it_gets_a_line_of_its_own_when_it_is_not_an_element():
    pin = element(1, cls="img", dom=True, wrole="img", flags=(), b=[0, 300, 500, 900], seen="Up to 70% off")
    named = element(2, cls="android.widget.ImageView", flags=(), desc="Banner", b=[0, 100, 300, 180], seen="FREE SHIPPING")
    text = render(snapshot(pin, named, element(3, "Cart"))).text
    assert 'Image seen="Up to 70% off"' in text
    assert '"Banner" seen="FREE SHIPPING"' in text


def test_a_tile_is_cut_to_the_scroll_area_it_sits_in():
    half_out = tile(2, (0, 100, 500, 500))
    scroll = element(1, cls="android.widget.ScrollView", flags=("can_scroll_down",), b=[0, 300, 1080, 2000], c=[half_out])
    assert [t.box for t in seen.wordless(windows_of(scroll), SIZE)] == [(0, 300, 500, 500)]


def test_too_small_too_large_and_covered_elements_are_left_out():
    dot = tile(1, (0, 0, 20, 20))
    background = tile(2, (0, 0, 1080, 2000))
    assert seen.wordless(windows_of(dot, background), SIZE) == []
    under = snapshot(tile(3, (0, 300, 540, 700)))["windows"]
    dialog = {**snapshot()["windows"][0], "kind": "dialog", "frame": [100, 400, 980, 1200], "nodes": []}
    assert seen.wordless([*under, dialog], SIZE) == []


def test_a_tile_inside_a_tile_shares_its_picture_and_takes_the_lines_drawn_on_it():
    heart = tile(2, (400, 320, 500, 420))
    card = tile(1, (0, 300, 540, 900), heart)
    (one,) = seen.wordless(windows_of(card), SIZE)
    assert [node["h"] for node, *_ in one.holders] == [1, 2]
    seen.assign([one], [("NIKE", 100, 500), ("Min. 50% Off", 120, 560), ("NEW", 450, 370)], known=[])
    assert card["seen"] == "NIKE · Min. 50% Off"
    assert heart["seen"] == "NEW"


def test_a_line_the_app_says_itself_at_that_place_and_a_stray_mark_are_dropped():
    card = tile(1, (0, 300, 540, 900))
    caption = label(2, "Top deals", b=[20, 820, 300, 880])
    windows = windows_of(card, caption)
    (one,) = seen.wordless(windows, SIZE)
    seen.assign([one], [("Topdeals", 150, 850), ("5", 60, 400), ("ADIDAS", 200, 500)], seen.said(windows))
    assert card["seen"] == "ADIDAS"


def test_what_is_kept_for_one_element_is_capped_and_cannot_break_the_line():
    card = tile(1, (0, 0, 500, 2000))
    (one,) = seen.wordless(windows_of(card), SIZE)
    seen.assign([one], [(f'say "word{i}" again', 100, 100 + 40 * i) for i in range(30)], known=[])
    assert card["seen"].count(" · ") == seen.MAX_LINES - 1
    assert '"' not in card["seen"] and len(card["seen"]) <= seen.MAX_SEEN + 1


def test_the_screen_prints_seen_on_the_elements_line():
    banner = tile(1, (0, 300, 540, 700), seen="NIKE · Min. 50% Off")
    screen = render(snapshot(banner, element(2, "Cart")))
    line = next(el.summary() for el in screen.elements.values() if el.node is banner)
    assert 'seen="NIKE · Min. 50% Off"' in line
    assert "seen=" not in next(el.summary() for el in screen.elements.values() if el.label == "Cart")


def test_tiles_are_packed_apart_on_pictures_that_are_never_a_thin_strip():
    np = pytest.importorskip("numpy")
    pieces = [(i, np.full((h, w, 3), i, np.uint8)) for i, (w, h) in enumerate([(300, 200), (300, 180), (300, 60), (700, 40)], 1)]
    pages = list(seen.pack(pieces, 720))
    assert len(pages) == 1
    canvas, placed = pages[0]
    assert canvas.shape[1] / canvas.shape[0] <= 6
    for key, x, y, wide, tall in placed:
        assert (canvas[y:y + tall, x:x + wide] == key).all()
    assert len({key for key, *_ in placed}) == 4


def test_more_tiles_than_one_picture_holds_go_onto_the_next():
    np = pytest.importorskip("numpy")
    pieces = [(i, np.zeros((900, 700, 3), np.uint8)) for i in range(5)]
    pages = list(seen.pack(pieces, 720))
    assert len(pages) == 3 and sum(len(placed) for _, placed in pages) == 5
    assert all(canvas.shape[0] <= seen.CANVAS_HEIGHT + seen.GAP * 2 for canvas, _ in pages)


class FakeReader:
    """Reads "SALE" in the middle of every tile, after `delay` seconds."""

    def __init__(self, delay=0.0):
        from concurrent.futures import ThreadPoolExecutor
        self.cache, self.delay, self.readings = {}, delay, 0
        self.thread = ThreadPoolExecutor(1)

    def installed(self):
        return True

    def warm(self):
        self.warmed = getattr(self, "warmed", 0) + 1

    def read(self, pieces, asked, width):
        time.sleep(self.delay)
        self.readings += 1
        for key, px in pieces:
            self.cache[key] = (("SALE", px.shape[1] / 2, px.shape[0] / 2),)


def a_phone(monkeypatch, reader, pixel=7):
    np = pytest.importorskip("numpy")
    monkeypatch.setattr(seen, "reader", reader)
    phone = seen.PictureWords("emulator-5570")
    asked = []

    async def picture(width, height):
        asked.append((width, height))
        return width, height, np.full((height, width, 3), pixel, np.uint8).tobytes()

    phone.picture = picture
    phone.reachable = lambda: True
    return phone, asked


async def test_a_look_gives_a_wordless_tile_the_words_its_picture_shows(monkeypatch):
    phone, asked = a_phone(monkeypatch, FakeReader())
    banner = tile(1, (0, 300, 540, 700))
    await phone.add(windows_of(banner, element(2, "Cart", b=[0, 0, 200, 100])))
    assert banner["seen"] == "SALE"
    assert asked == [(720, 1600)]  # a 1080 x 2400 display, asked for no wider than 720


async def test_a_tile_seen_before_is_not_read_again(monkeypatch):
    reader = FakeReader()
    phone, _ = a_phone(monkeypatch, reader)
    for _ in range(3):
        banner = tile(1, (0, 300, 540, 700))
        await phone.add(windows_of(banner))
        assert banner["seen"] == "SALE"
    assert reader.readings == 1


async def test_a_slow_reading_does_not_hold_the_look_and_is_there_on_the_next(monkeypatch):
    reader = FakeReader(delay=seen.MAX_WAIT + 0.3)
    phone, _ = a_phone(monkeypatch, reader)
    banner = tile(1, (0, 300, 540, 700))
    began = time.monotonic()
    await phone.add(windows_of(banner))
    assert time.monotonic() - began < seen.MAX_WAIT + 0.2
    assert "seen" not in banner
    await asyncio.sleep(0.5)
    again = tile(1, (0, 300, 540, 700))
    await phone.add(windows_of(again))
    assert again["seen"] == "SALE"


async def test_nothing_is_read_with_the_keyboard_up_or_without_a_wordless_tile_or_a_picture(monkeypatch):
    reader = FakeReader()
    phone, asked = a_phone(monkeypatch, reader)
    banner = tile(1, (0, 300, 540, 700))
    await phone.add(windows_of(banner), keyboard=True)
    await phone.add(windows_of(element(2, "Cart", b=[0, 0, 200, 100])))
    assert asked == [] and "seen" not in banner

    async def none(width, height):
        return None

    phone.picture = none
    await phone.add(windows_of(banner))
    assert "seen" not in banner and reader.readings == 0


async def test_the_setting_turns_it_off(monkeypatch):
    phone, asked = a_phone(monkeypatch, FakeReader())
    monkeypatch.setattr(seen.app_settings, "picture_words", False)
    banner = tile(1, (0, 300, 540, 700))
    await phone.add(windows_of(banner))
    assert asked == [] and "seen" not in banner


def test_the_system_bars_are_cut_off_a_tile_that_reaches_under_them():
    hero = tile(1, (0, 0, 1080, 600))
    last = tile(2, (0, 2000, 1080, 2400))
    bars = [[0, 0, 1080, 128], [0, 2316, 1080, 2400]]
    assert seen.free_of_bars(SIZE, bars) == (0, 128, 1080, 2316)
    assert [t.box for t in seen.wordless(windows_of(hero, last), SIZE, bars)] == [(0, 128, 1080, 600), (0, 2000, 1080, 2316)]
    assert seen.free_of_bars((2400, 1080), [[2316, 0, 2400, 1080]]) == (0, 0, 2316, 1080)  # held sideways


async def test_the_recogniser_is_loaded_ahead_of_the_first_tiles(monkeypatch):
    reader = FakeReader()
    phone, asked = a_phone(monkeypatch, reader)
    await phone.add(windows_of(element(2, "Cart", b=[0, 0, 200, 100])))
    assert reader.warmed == 1 and asked == []


def test_where_two_tiles_overlap_the_one_drawn_on_top_takes_the_words():
    scrolled_under = tile(1, (0, 300, 540, 700))
    bar_tab = tile(2, (0, 600, 300, 760))  # later in the tree: drawn over the first
    tiles = seen.wordless(windows_of(scrolled_under, bar_tab), SIZE)
    assert len(tiles) == 2
    # Both tiles' pictures show the bar's word where they overlap; the first one's own word is above it.
    seen.assign(tiles, [("Travel", 150, 650), ("Travel", 150, 650), ("PUMA", 200, 400)], known=[])
    assert bar_tab["seen"] == "Travel"
    assert scrolled_under["seen"] == "PUMA"


async def test_a_tile_that_keeps_changing_is_no_longer_waited_for_and_shows_what_it_last_said(monkeypatch):
    np = pytest.importorskip("numpy")
    reader = FakeReader(delay=0.25)  # under MAX_WAIT, and far enough from no wait at all for a slow machine
    phone, _ = a_phone(monkeypatch, reader)
    frame = [0]

    async def picture(width, height):  # a video: every look sees other pixels
        frame[0] += 1
        return width, height, np.full((height, width, 3), frame[0], np.uint8).tobytes()

    phone.picture = picture
    waits = []
    for _ in range(4):
        video = tile(1, (0, 300, 540, 700))
        began = time.monotonic()
        await phone.add(windows_of(video))
        waits.append(time.monotonic() - began)
        await asyncio.sleep(0.5)  # the reading behind the look finishes
    assert min(waits[:2]) >= 0.2  # new, then changed once: waited for
    assert max(waits[2:]) < 0.2  # changed again and again: read behind the look
    assert video["seen"] == "SALE"  # what it last said


async def test_a_phone_without_the_emulators_picture_service_reads_nothing_and_loads_nothing(monkeypatch):
    from app.gateway import emulator_frames

    reader = FakeReader()
    monkeypatch.setattr(seen, "reader", reader)
    monkeypatch.setattr(emulator_frames, "discover", lambda serial: None)
    banner = tile(1, (0, 300, 540, 700))
    await seen.PictureWords("emulator-5600").add(windows_of(banner))
    assert "seen" not in banner and not hasattr(reader, "warmed")


class KindReader(FakeReader):
    """Reads "OWN WORDS" in a picture's own image and "ON SCREEN" in a tile of the screen."""

    def read(self, pieces, asked, width):
        self.readings += 1
        for key, px in pieces:
            text = "OWN WORDS" if isinstance(key, tuple) else "ON SCREEN"
            self.cache[key] = ((text, px.shape[1] / 2, px.shape[0] / 2),)


def an_image(size=(400, 200), colour=(200, 30, 30)):
    import base64
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


async def settled(phone, windows):
    await phone.add(windows)
    await asyncio.sleep(0.2)  # what was still being read is there on the next look
    await phone.add(windows)


async def test_a_picture_with_an_image_of_its_own_is_read_from_it_and_not_from_the_screen(monkeypatch):
    reader = KindReader()
    phone, _ = a_phone(monkeypatch, reader)
    asked = []

    async def fetch(process, node):
        asked.append(node["h"])
        return {"ok": True, "source": "cache", "jpeg": an_image()}

    phone.fetch = fetch
    # A sign-in page's illustration: its box runs under the page's own form, whose words the screen shows there.
    art = element(1, cls="img", dom=True, wrole="img", flags=(), b=[0, 300, 1080, 1400])
    await phone.add(windows_of(art))
    assert art["seen"] == "OWN WORDS" and asked == [1]
    await phone.add(windows_of(art))
    assert asked == [1]  # the same pixels on screen: not asked for again


async def test_a_picture_with_no_image_of_its_own_is_read_off_the_screen(monkeypatch):
    phone, _ = a_phone(monkeypatch, KindReader())

    async def fetch(process, node):
        return {"ok": False, "error": "no image of its own: it is drawn"}

    phone.fetch = fetch
    chart = element(1, cls="canvas", dom=True, wrole="canvas", flags=(), b=[0, 300, 1080, 900])
    await settled(phone, windows_of(chart))
    assert chart["seen"] == "ON SCREEN"


async def test_a_card_around_a_picture_keeps_the_words_laid_over_the_picture_but_not_the_pictures_own(monkeypatch):
    phone, _ = a_phone(monkeypatch, KindReader())

    async def fetch(process, node):
        return {"ok": True, "source": "bitmap", "jpeg": an_image()}

    phone.fetch = fetch
    photo = element(2, cls="android.widget.ImageView", flags=(), b=[0, 300, 540, 700])
    card = tile(1, (0, 300, 540, 700), photo)
    await settled(phone, windows_of(card))
    assert photo["seen"] == "OWN WORDS"
    assert card["seen"] == "ON SCREEN"


def test_a_line_in_a_pictures_own_image_that_the_page_says_over_it_is_dropped():
    art = element(1, cls="img", dom=True, wrole="img", flags=(), b=[0, 300, 1080, 1400])
    heading = label(2, "You've already requested access", b=[500, 700, 1000, 760])
    initials = label(3, "RP", b=[900, 320, 960, 360])
    windows = windows_of(art, heading, initials)
    own = {id(art): (art, (0, 300, 1080, 1400), (("You've already requested access", 10, 10), ("Spring sale", 10, 60),
                                                   ("RPM 4000", 10, 90)))}
    seen.assign([], [], seen.said(windows), own)
    assert art["seen"] == "Spring sale · RPM 4000"  # a two-letter word of the page is not a reason to drop a line


def test_a_pictures_own_image_is_cut_to_the_part_that_shows_and_made_no_larger_than_needed():
    pytest.importorskip("PIL")
    px = seen.decode(an_image((4000, 1000)), part=[0.5, 0, 1, 1])
    assert px.shape == (640, 1280, 3)  # the right half, 2000 x 1000, shrunk to 1280 on its longer side
    assert seen.decode(an_image((12, 12))) is None  # an icon holds no words



def test_an_svg_drawing_is_drawn_larger_to_be_read_and_never_pulls_in_a_file_of_this_computer(monkeypatch):
    import base64

    pytest.importorskip("resvg_py")
    logo = '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="24"><rect width="60" height="24" fill="red"/></svg>'
    px = seen.decode(base64.b64encode(logo.encode()).decode())
    assert px.shape == (192, 960, 3)  # 120 x 24, drawn 8 times larger
    assert tuple(px[10, 10]) == (255, 0, 0) and tuple(px[10, 900]) == (255, 255, 255)  # on white
    drawn = []
    monkeypatch.setattr(seen.resvg_py, "svg_to_bytes", lambda svg_string, **_: drawn.append(svg_string) or b"")
    seen.drawn_svg(b'<svg><image href="file:///C:/secret.png"/><image xlink:href=\'../x.png\'/>'
                   b'<image href="data:image/png;base64,AA"/><use href="#a"/></svg>')
    assert drawn == ['<svg><image/><image/><image href="data:image/png;base64,AA"/><use href="#a"/></svg>']


def test_a_card_does_not_repeat_its_pictures_words_misread_or_cut_short_on_the_screen():
    photo = element(2, cls="android.widget.ImageView", flags=(), b=[0, 300, 540, 700])
    card = tile(1, (0, 300, 540, 700), photo)
    tiles = seen.wordless(windows_of(card), SIZE)
    own = {id(photo): (photo, (0, 300, 540, 700), (("Min.60% Off", 10, 10), ("MamyPoko", 10, 50)))}
    seen.assign(tiles, [("Min.60% O1", 250, 650), ("CamyPoko", 250, 400), ("NEW", 100, 320)], [], own)
    assert card["seen"] == "NEW"
    assert not seen.alike("SALE", "Travel") and not seen.alike("Off", "Old Navy Sport")


async def test_where_something_new_shows_on_look_after_look_the_look_no_longer_waits(monkeypatch):
    # A carousel: each look a new banner slides through the same place, a new element each time.
    np = pytest.importorskip("numpy")
    reader = FakeReader(delay=0.25)
    phone, _ = a_phone(monkeypatch, reader)
    frame = [0]

    async def picture(width, height):
        frame[0] += 1
        return width, height, np.full((height, width, 3), frame[0], np.uint8).tobytes()

    phone.picture = picture
    waits = []
    for n in range(4):
        banner = tile(10 + n, (0, 300 + 10 * n, 1080, 700 + 10 * n))
        began = time.monotonic()
        await phone.add(windows_of(banner))
        waits.append(time.monotonic() - began)
        await asyncio.sleep(0.3)
    assert min(waits[:2]) >= 0.2 and max(waits[2:]) < 0.1


async def test_a_screen_scrolled_look_after_look_is_still_waited_for(monkeypatch):
    np = pytest.importorskip("numpy")
    reader = FakeReader(delay=0.2)
    phone, _ = a_phone(monkeypatch, reader)
    frame = [0]

    async def picture(width, height):
        frame[0] += 1
        return width, height, np.full((height, width, 3), frame[0], np.uint8).tobytes()

    phone.picture = picture
    waits = []
    for n in range(4):  # every tile new on every look
        tiles = [tile(100 * n + i, (0, 200 + 400 * i, 1080, 560 + 400 * i)) for i in range(4)]
        began = time.monotonic()
        await phone.add(windows_of(*tiles))
        waits.append(time.monotonic() - began)
        await asyncio.sleep(0.3)
    assert min(waits) >= 0.15
