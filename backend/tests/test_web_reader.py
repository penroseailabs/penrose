"""How the page reader's nodes read on Screen (bridge/web.js dump, bridge/screen.py render): options of two
questions told apart by their question, and a cut paragraph saying where the rest is."""

from app.bridge.screen import render
from phone import snapshot


def web(i, role, text, **extra):
    return {"cls": "web:input", "wrole": role, "b": [0, 100 * i, 500, 100 * i + 80], "h": f"cdp:e:{i}", "dom": True,
            "virtual": True, "text": text, "f": ["click", "checkable"], **extra}


def page(*nodes):
    return {"cls": "android.webkit.WebView", "b": [0, 0, 1080, 2400], "webview": True, "chrome": True,
            "h": "cdp:root", "url": "https://jobs.example/apply", "title": "Apply", "f": [], "c": list(nodes)}


def test_yes_and_no_of_two_questions_are_told_apart_by_their_question():
    snap = snapshot(page(
        {"cls": "web:div", "b": [0, 0, 1080, 900], "dom": True, "virtual": True, "c": [
            web(1, "radio", "Yes", grp="Are you authorized to work in the US?"),
            web(2, "radio", "No", grp="Are you authorized to work in the US?"),
            web(3, "radio", "Yes", grp="Will you need sponsorship?"),
            web(4, "radio", "No", grp="Will you need sponsorship?")]}), pkg="com.android.chrome")
    screen = render(snap)
    ctx = {el.ctx for el in screen.elements.values() if el.role == "Radio"}
    assert ctx == {"Are you authorized to work in the US?", "Will you need sponsorship?"}


def test_a_web_paragraph_cut_by_the_page_reader_says_where_the_rest_is():
    words = "Terms of carriage apply to every ticket sold " * 7
    text = {"cls": "web:text", "b": [0, 100, 1080, 300], "dom": True, "virtual": True, "text": words[:300] + "…", "cut": 315}
    screen = render(snapshot(page(text), pkg="com.android.chrome"))
    line = next(t for t in screen.text.splitlines() if "Terms of carriage" in t)
    assert "(cut: read_page has all of it)" in line and len(line) < 260


def test_a_labelled_grid_says_its_name_on_its_first_member_only():
    # web.js gives every member of a labelled grid or list its label (grp) and marks the first listed one (gfirst):
    # a calendar's month is said once over day buttons drawn as bare numbers, not 31 times.
    days = [web(i, "button", str(i), grp="March 1958", f=["click"], **({"gfirst": True} if i == 1 else {}))
            for i in range(1, 6)]
    screen = render(snapshot(page({"cls": "web:div", "b": [0, 0, 1080, 900], "dom": True, "virtual": True, "c": days}),
                             pkg="com.android.chrome"))
    ctx = [el.ctx for el in screen.elements.values() if el.role == "Button"]
    assert ctx[0] == "March 1958" and not any(ctx[1:])
    assert screen.text.count("March 1958") == 1


def test_options_under_two_questions_keep_their_question_where_labels_repeat():
    snap = snapshot(page(
        {"cls": "web:div", "b": [0, 0, 1080, 900], "dom": True, "virtual": True, "c": [
            web(1, "radio", "Yes", grp="Do you drive?", gfirst=True), web(2, "radio", "No", grp="Do you drive?"),
            web(3, "radio", "Yes", grp="Do you own a car?", gfirst=True), web(4, "radio", "No", grp="Do you own a car?")]}),
        pkg="com.android.chrome")
    ctx = [el.ctx for el in render(snap).elements.values() if el.role == "Radio"]
    assert ctx == ["Do you drive?", "Do you drive?", "Do you own a car?", "Do you own a car?"]
