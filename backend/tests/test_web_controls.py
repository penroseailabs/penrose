"""Controls on a Chrome page (bridge/chrome.py, screen.py, tools.py): a long select chosen by any option's name, a
slider set by min/max/up/down/number on its own range and step, Escape as a web page's key, and what a look after
an action says about the element that was acted on."""
from app.bridge.chrome import slider_moved, slider_target
from app.bridge.screen import options, render
from app.bridge.tools import resolve
from phone import element, snapshot

COUNTRIES = ["Andorra", "Austria", "Belgium", "Bulgaria", "Croatia", "Cyprus", "Czechia", "Denmark", "Estonia",
             "Finland", "France", "Germany", "Greece", "Hungary"]


def web(*nodes):
    """A Chrome page read over DevTools: its nodes under the page's own node."""
    page = element("cdp:aa:0", cls="web:page", flags=(), chrome=True, dom=True, c=list(nodes))
    return render(snapshot(page, pkg="com.android.chrome", activity="org.chromium.chrome.browser.ChromeTabbedActivity"))


def country_select(**extra):
    return element("cdp:aa:5", "Andorra", flags=("select", "click"), cls="web:select", dom=True,
                   choices=COUNTRIES[:12], nchoices=249, **extra)


def number_of(screen, h):
    return next(n for n, el in screen.elements.items() if el.h == h)


# --- sliders -----------------------------------------------------------------------------------------------

def test_a_slider_is_set_on_its_range_and_step():
    assert slider_target("max", 5, 0, 10, 1) == (10, None)
    assert slider_target("min", 5, 0, 10, 1) == (0, None)
    assert slider_target("up", 5, 0, 10, 1) == (6, None)
    assert slider_target("down", 0, 0, 10, 1)[0] == 0  # clamped at its end, not below it
    assert slider_target("3.4", 5, 0, 10, 1) == (3, None)  # on its step
    assert slider_target("50%", 0, 0, 200, 5) == (100, None)
    assert slider_target("40", 5, 0, 10, 1) == (10, None)


def test_a_slider_that_cannot_say_what_was_asked_is_refused_with_why():
    target, why = slider_target("max", 5, 0, None, 1)
    assert target is None and "maximum" in why
    target, why = slider_target("up", None, 0, 10, 1)
    assert target is None and "value" in why
    target, why = slider_target("loud", 5, 0, 10, 1)
    assert target is None and "min, max, up, down" in why


def test_a_slider_at_its_end_says_so_and_does_not_claim_a_move():
    assert slider_moved(10, 10, 11, {"min": 0, "max": 10}) == {"from": 10, "to": 10, "at_limit": True}
    assert slider_moved(5, 10, 40, {"min": 0, "max": 10}) == {"from": 5, "to": 10, "limited": True}
    assert slider_moved(5, 3, 3, {"min": 0, "max": 10}) == {"from": 5, "to": 3}


def test_a_web_slider_shows_its_range_and_is_set_not_typed_into():
    screen = web(element("cdp:aa:7", "5", flags=("adjust", "click", "edit"), cls="web:slider", dom=True,
                         range=[0, 10, 1]))
    n = number_of(screen, "cdp:aa:7")
    assert "range=0..10" in screen.text
    menu = options(screen, [])
    assert menu[f"value_min_{n}"][1] == {"cmd": "set_value", "n": n, "value": "min"}
    assert f"type_{n}" not in menu and f"focus_{n}" not in menu


# --- long selects ------------------------------------------------------------------------------------------

def test_a_long_select_says_its_count_and_takes_any_option_by_name():
    screen = web(country_select())
    n = number_of(screen, "cdp:aa:5")
    assert "249 in all, any by name" in screen.text
    menu = options(screen, [])
    assert menu[f"pick_{n}"][1] == {"cmd": "select", "n": n, "text": None}
    step, why = resolve({"name": "interact", "arguments": {"element": n, "interaction": "choose", "value": "Zimbabwe"}},
                        menu)
    assert why is None
    assert menu[step["keys"][0]][1]["text"] == "Zimbabwe"


def test_a_listed_option_is_still_picked_from_its_own_entry():
    screen = web(country_select())
    n = number_of(screen, "cdp:aa:5")
    menu = options(screen, [])
    step, why = resolve({"name": "interact", "arguments": {"element": n, "interaction": "choose", "value": "France"}},
                        menu)
    assert why is None and menu[step["keys"][0]][1]["text"] == "France"


def test_a_multi_select_says_several_are_allowed():
    screen = web(country_select(multi=True))
    assert "several allowed" in screen.text


# --- escape ------------------------------------------------------------------------------------------------

def test_escape_is_offered_on_a_chrome_page_only():
    menu = options(web(country_select()), [])
    step, why = resolve({"name": "press_key", "arguments": {"key": "escape"}}, menu)
    assert why is None and step["keys"] == ["escape"]
    native = options(render(snapshot(element("b1", "OK"))), [])
    step, why = resolve({"name": "press_key", "arguments": {"key": "escape"}}, native)
    assert step is None and "no Chrome page" in why
