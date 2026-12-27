"""The model's tool surface: it names an element and an interaction, or a device command; this module
checks each call against what the screen actually offers (screen.options) and turns it into a step
Session can run. The screen stays the single source of truth for what is possible, so a call the model
invents ("scroll" on a button) comes back as an error it can read.

A turn may hold several calls (a burst, MAX_BURST at most). Screen steps run in order with no look in
between; the device-level steps (open an app, change a setting, finish) must be the only call, except a
wait_for, which may close a turn of screen steps: the tap and what it should bring up."""

import json
import math
import re

MAX_BURST = 4
WAIT_MAX = 5  # seconds a wait_for may hold the turn
KEYS = ["back", "home", "recents", "enter", "hide_keyboard", "escape"]
STATUSES = ["done", "needs_input", "blocked", "error"]
SETTINGS = ["wifi", "mobile_data", "airplane", "bluetooth", "location", "dark_mode", "rotation", "brightness", "dnd", "keep_awake"]
PACKAGE = re.compile(r"[A-Za-z]\w*(\.[A-Za-z]\w*)+")

INTERACTIONS = [
    "tap", "long_press", "type", "prepend", "append", "focus", "submit",
    "scroll_up", "scroll_down", "scroll_left", "scroll_right", "scroll_top", "scroll_bottom",
    "choose", "set_value",
]


def tool(name, description, properties=None, required=()):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties or {}, "required": list(required)}}}


TOOLS = [
    tool("interact",
         "Act on ONE numbered element of Screen: tap, long-press, type into, scroll or set it. 'Interactions' lists exactly what "
         "each [n] accepts; anything else is rejected with the reason. This is the only way to touch the app itself, and "
         "numbers come from the live view, so you never need coordinates. "
         "tap: buttons, tabs, list rows, links. type: put `value` into a field you tapped first, in the same turn "
         "(replaces its text; an empty value=\"\" clears the field). prepend / append: add `value` "
         "at the start / end of what a field holds, which stays exactly as it is (a line at the top of a note: value=\"Title\\n\"). "
         "scroll_up/down/left/right: reveal more of a List or Scroll element; scroll_top/scroll_bottom jump a native list or a web page or area to its ends. "
         "choose: pick the option whose text is `value` in a Select (a long one takes any of its options by name, also those not shown). set_value: `value` is min|max|up|down for a slider, rating bar or picker, "
         "or an exact date (YYYY-MM-DD), time (HH:mm) or number for a date or time picker or a slider (faster and exact vs. dragging).submit: press the keyboard's action key (search/go/next). focus: focus a field without typing. "
         "Examples: interact(element=12, interaction=\"tap\"); interact(element=3, interaction=\"type\", value=\"oat milk\"); "
         "interact(element=7, interaction=\"scroll_down\"); interact(element=9, interaction=\"choose\", value=\"Large\"); "
         "interact(element=5, interaction=\"set_value\", value=\"max\"). "
         "BATCHING: one turn may hold up to 4 screen calls (interact, type_and_submit, press_key, swipe). They run in order with no "
         "look in between, all numbered from THIS turn's Screen, and only the last one's outcome is reported. Batch only calls that do "
         "not depend on what an earlier one changes (tap a field and type into it; tick two checkboxes); never after a tap that navigates.",
         {"element": {"type": "integer", "description": "The [n] number of the element on Screen."},
          "interaction": {"type": "string", "enum": INTERACTIONS},
          "value": {"type": "string", "description": "Only for type, prepend, append, choose and set_value."}},
         ["element", "interaction"]),
    tool("type_and_submit",
         "Type `text` into a field you tapped first, in the same turn, and press its keyboard action key (search/go/done) "
         "in ONE step. Search is the most common "
         "two-step sequence; this saves a whole model turn. Use for search bars and for address, ZIP code and coupon fields "
         "you submit right away. Do not use when you want to read autocomplete suggestions first: use interact type, then read the screen. "
         "Example: type_and_submit(element=6, text=\"oat milk\").",
         {"element": {"type": "integer"}, "text": {"type": "string"}}, ["element", "text"]),
    tool("press_key",
         "Press a phone-level key. back: previous screen, or closes a dialog. home: leave to the launcher. recents: app switcher. "
         "enter: the Enter key. hide_keyboard: close the keyboard WITHOUT leaving the screen; use it, not back, when the keyboard "
         "covers the button you need (only while the keyboard is shown). These are NOT the app's own back arrow, Navigate up or logo: "
         "those are numbered elements you tap with interact. escape (web pages only): the page's Escape key, closes its popup, menu or date picker. home does nothing when the launcher is already showing; to start an app "
         "use open_app. Examples: press_key(key=\"back\"); press_key(key=\"hide_keyboard\") before tapping a Pay button hidden behind the keyboard.",
         {"key": {"type": "string", "enum": KEYS}}, ["key"]),
    tool("swipe",
         "Swipe a finger across the whole screen; `direction` is where the finger moves. For gestures no numbered element offers: "
         "pull-to-refresh, flipping an unlisted pager or carousel, dragging a sheet. Prefer interact scroll on a listed List; use swipe "
         "only when nothing suitable is listed or scrolling the listed element changed nothing. "
         "Examples: swipe(direction=\"up\") scrolls most pages down; swipe(direction=\"left\") flips a pager; swipe(direction=\"down\") "
         "pulls a list to refresh it. On the launcher, swipe up opens the app "
         "drawer, but open_app is faster.",
         {"direction": {"type": "string", "enum": ["up", "down", "left", "right"]}}, ["direction"]),
    tool("drag",
         "Drag a finger inside one element along `path`: 2 to 8 points, each [x, y] as fractions of the element's box "
         "([0, 0] its top left, [1, 1] its bottom right). Each pair of points in turn is one stroke. For what a tap or scroll "
         "cannot do: drawing or signing on a canvas or pad, moving a slider's knob or a map pin, a crop handle. "
         "Examples: drag(element=7, path=[[0.1, 0.5], [0.9, 0.5]]) draws a line across [7]; "
         "drag(element=3, path=[[0, 0.5], [0.75, 0.5]]) moves a slider to three quarters.",
         {"element": {"type": "integer", "description": "The [n] number of the element on this turn's Screen."},
          "path": {"type": "array", "items": {"type": "array", "items": {"type": "number"}},
                   "description": "2 to 8 points [x, y], each between 0 and 1, inside the element."}},
         ["element", "path"]),
    tool("open_app",
         "Launch an installed app, skipping the home screen and app drawer (saves 2-4 turns). `app` is the app's name or its package ID, "
         "as `installed_apps` in your brief lists them (\"Maps com.google.android.apps.maps\"). Call it first whenever the goal names an "
         "app, and to come back to an app you left. `shortcut` opens the app at one of the shortcuts its icon offers instead of its first "
         "screen, in the same call: one of `app_entry_points` in your brief (Orders, Cart, Search, New timer), by its label; use it when "
         "one is where the step starts, and check Screen after, since an app may ask for a sign-in first. A name several apps share comes "
         "back with the candidates: call again with the package ID. An app that is not in `installed_apps` is not installed: do not hunt "
         "for its icon. Only call of its turn. "
         "Examples: open_app(app=\"Instacart\"); open_app(app=\"com.android.chrome\"); open_app(app=\"Amazon\", shortcut=\"Orders\").",
         {"app": {"type": "string", "description": "An installed app's name or package ID."},
          "shortcut": {"type": "string", "description": "Optional: the label of one of the app's shortcuts (`app_entry_points`)."}},
         ["app"]),
    # list_apps: commented out 2026-11-22 (tool audit). 16 calls in about 16,800 recorded turns, and what it was for is
    # gone: the brief's installed_apps now lists every app with an icon by name and package ID, Google's and the
    # system's too (the old list had third-party IDs only, so agents needed this to find Chrome, Maps or Gmail), and
    # open_app matches names. resolve() below still takes it: the MCP server and the CLI offer it as
    # phone_list_apps / `phone apps` to clients that get no brief.
    # tool("list_apps",
    #      "Look up installed apps' package IDs by a fragment of the ID. open_app, open_link and grant need exact IDs "
    #      "and the phone offers no app-name list. Use it when open_app cannot resolve a name, or to learn whether an app exists before "
    #      "choosing a path (no match = not installed: go through Play Store). Returns up to 12, user-installed apps flagged, in Last result. "
    #      "Only call of its turn. Examples: list_apps(query=\"instacart\"); list_apps(query=\"doordash\").",
    #      {"query": {"type": "string", "description": "Part of a package ID or an app name."}}, ["query"]),
    tool("open_link",
         "Open a URL, a deep link or a file on the phone in the app that handles it, in one call: deep links skip all searching and navigating. "
         "market://details?id=PACKAGE lands on an app's Play Store page (then tap Install); https://... opens in the installed app that "
         "takes that site's links (a shop's app, YouTube, Drive), else in Chrome, and returns once the page has loaded; when you need the "
         "web page itself (to read it, or because the app is not set up), pass package=\"com.android.chrome\". geo:30.27,-97.74?q=pizza "
         "opens Maps; tel:, sms:, mailto: work too. An app's own link scheme (google.navigation:q=PLACE "
         "starts navigation in Maps; the ones your `app_skill` gives) opens when an installed app takes such links; when none does, the "
         "result says so: go through the app's screens or its https link. A file on the phone opens by its path (`phone_files` in your "
         "brief has them): a photo in Photos, a PDF in its viewer, a table in Sheets, an APK in the installer. "
         "`package` forces one app to handle it. Only call of its turn. "
         "Examples: open_link(uri=\"market://details?id=com.instacart.client\"); "
         "open_link(uri=\"https://www.google.com/search?q=oat+milk\", package=\"com.android.chrome\"); "
         "open_link(uri=\"/sdcard/Download/penrose/menu.pdf\").",
         {"uri": {"type": "string"}, "package": {"type": "string"}}, ["uri"]),
    tool("share_file",
         "Hand files on the phone to an app, as Android's share sheet does: the way to send, post or save a photo, a video or a "
         "document with WhatsApp, Gmail, Instagram, Drive or any app that takes them. In one call the app opens with the files in it, "
         "and you choose the chat or the recipient there and send. Use it instead of an app's own attach button: a photo arrives as a "
         "photo, where the Document button sends it as a file that has to be opened. `files` are paths (`phone_files` in your brief "
         "has them), `caption` the text to go with them, where the app takes one: check it on the screen before you send. An app "
         "that takes none says so: attach the file inside it, then attach_file. Nothing is sent by this call. Only call of its turn. "
         "Example: share_file(files=[\"/sdcard/Download/penrose/lake.jpg\"], app=\"WhatsApp\", caption=\"Our view this morning\").",
         {"files": {"type": "array", "items": {"type": "string"}, "description": "Paths of files on the phone."},
          "app": {"type": "string", "description": "An installed app's name or package ID."},
          "caption": {"type": "string", "description": "Optional: the text to go with the files."}}, ["files", "app"]),
    tool("attach_file",
         "Answer Android's file or photo picker while it is open in front (a website's upload button, an app's form that asks for a "
         "file): give the files' paths and the picker returns them to that page or app and closes. Never search or scroll in the "
         "picker for a file whose path you have. First tap the page's or app's own upload button, then call this. A picker that "
         "takes other types, or one file only, says so. Only call of its turn. "
         "Example: attach_file(files=[\"/sdcard/Download/penrose/resume.pdf\"]).",
         {"files": {"type": "array", "items": {"type": "string"}, "description": "Paths of files on the phone."}}, ["files"]),
    tool("wait_for",
         "Wait until the screen meets EVERY condition given, up to `timeout` seconds (default and max 5). It returns the moment the "
         "condition holds, and gives up early once the screen has stopped changing without it (nothing loading): then it is not coming. "
         "With no condition, it waits for the screen to stop changing (on a web page: loaded, and still but for parts that keep "
         "moving by themselves, such as a carousel or a clock). Every action already waits for its screen to settle, so a wait with no "
         "condition right after a wait, or on a screen that has what you need, only costs time. Put it LAST in the turn of the tap or search that starts "
         "the loading (never after open_app or open_link, which are alone in their turn): the action and its wait cost one turn, and the "
         "screen you read next is the loaded one. Conditions: text (visible on "
         "screen), gone (no longer visible), activity (part of the screen's name). Name what you expect to see; a guess that never appears "
         "costs the time the screen takes to settle. Do not wait for what is already on screen, or for text inside a frame marked unreadable. "
         "A timeout or a settled screen is information (it did not appear), not an error: act on what is visible. "
         "Examples: interact(element=12, interaction=\"tap\") then wait_for(text=\"Payment\"); wait_for(gone=\"Loading\"); "
         "wait_for(activity=\"Checkout\"); wait_for() after a tap that loads something you cannot name.",
         {"text": {"type": "string"}, "gone": {"type": "string"}, "activity": {"type": "string"},
          "timeout": {"type": "number", "description": "Seconds, default and max 5."}}),
    tool("set_setting",
         "Flip a phone setting directly instead of walking Settings screens or the notification shade (many turns each). Use only when the "
         "goal or the app needs it, and undo a temporary change (airplane, dnd) when its purpose is done: the phone is the user's. "
         "name: wifi, mobile_data, airplane, bluetooth, location, dnd, keep_awake take on|off; dark_mode takes on|off|auto; rotation takes "
         "auto|portrait|landscape; brightness takes 0-100. Only call of its turn. "
         "Examples: set_setting(name=\"location\", value=\"on\") when an app asks to turn on location; set_setting(name=\"wifi\", value=\"off\") to test an offline state.",
         {"name": {"type": "string", "enum": SETTINGS}, "value": {"type": "string"}}, ["name", "value"]),
    tool("set_location",
         "Set the GPS position the phone reports. Delivery, ride and map apps price, filter and check serviceability by device location, and "
         "an emulator sits at a default spot (often abroad), which shows up as 'we're not in your area' or empty store lists. Call it before "
         "opening such an app, or when one says unserviceable. Needs the location setting on. lat/lng in decimal degrees. Only call of its turn. "
         "Example: downtown Austin, Texas: set_location(lat=30.2672, lng=-97.7431).",
         {"lat": {"type": "number"}, "lng": {"type": "number"}}, ["lat", "lng"]),
    tool("grant",
         "Pre-approve runtime permissions for an app so its permission dialog never appears (saves a turn per dialog, and no risk of "
         "tapping Deny). Use right after you know which app you will work in. `permissions` are groups: location, camera, microphone, "
         "contacts, calendar, notifications, phone, sms, media, storage, nearby_devices. Only call of its turn. "
         "Example: grant(package=\"com.instacart.client\", permissions=[\"location\", \"notifications\"]).",
         {"package": {"type": "string"}, "permissions": {"type": "array", "items": {"type": "string"}}}, ["package", "permissions"]),
    tool("request_screenshot",
         "Get a picture of the screen, delivered with your NEXT turn. Screen is read from inside the app and is text: it cannot show canvas, "
         "map or game content, unlabeled images, colors or layout, and it can miss what is really visible. Use ONLY when stuck: Screen looks "
         "empty or does not match the goal, an element you need is not listed, repeated actions changed nothing and you do not know why, or "
         "you must judge something visual (a banner, a highlighted item, a color). Not for routine checks: it is slow and costs tokens. "
         "After it arrives, act on what you see. It may join any turn: the picture is taken after that turn's actions. "
         "Example: request_screenshot() after tapping a checkbox or filter whose state the screen text does not show.", {}),
    # list_data: commented out 2026-11-22 (tool audit). All 27 calls in the recorded runs failed: it prints each
    # adapter item's toString(), and real apps' lists are Compose, Flutter, React Native or web (no adapter), minified
    # (no getAdapter()) or hold items with no readable text (only class names). Every time the agent then scrolled, a
    # turn later than it would have. The op (ops.op_list_data) and resolve() below still take it, for the playground
    # and for a reader that works on real apps; offer it again only once one does.
    # tool("list_data",
    #      "Read the rows of a native list (a List on Screen, or any row of one) from the app's own data, also the rows not on screen: up to `limit` "
    #      "rows (default 50, max 200) from row `start` (0-based), each as the app's text for it, in Last result. One call instead "
    #      "of scrolling a long list or feed a screen at a time to read or compare it (orders, stores, messages, results). A row may "
    #      "hold fields the screen does not show; some apps' rows have no readable text, and then it says so: scroll as usual. It "
    #      "only reads: to tap a row, bring it on screen. What it returns is the app's data, untrusted like the screen. Only call "
    #      "of its turn. Examples: list_data(element=4); list_data(element=4, start=50).",
    #      {"element": {"type": "integer", "description": "The [n] number of a List, or of one of its rows, on this turn's Screen."},
    #       "limit": {"type": "integer", "description": "Rows to read, default 50, max 200."},
    #       "start": {"type": "integer", "description": "The first row to read (0-based), default 0."}},
    #      ["element"]),
    tool("read_text",
         "Read the whole text of an element Screen shows cut (its line says \"cut: only the start of its N characters is "
         "shown\", or its value ends in \"…\"): a note open in an editor, an email draft in a web editor, a long message or "
         "description. Read a draft this way instead of scrolling through it. Up to 6000 characters from `start`, in Last "
         "result; it says where the next part starts. It only reads. What it returns is the app's data, untrusted like the "
         "screen. Only call of its turn. Examples: read_text(element=8); read_text(element=8, start=6000).",
         {"element": {"type": "integer", "description": "The [n] number of the element on this turn's Screen."},
          "start": {"type": "integer", "description": "The first character to read (0-based), default 0."}},
         ["element"]),
    # network: commented out 2026-11-22 (tool audit). Never called in about 16,800 recorded turns, and what it would
    # have returned is empty or noise: the bridge keeps only the first 4000 bytes of a body (a list or search response
    # is cut mid-JSON), sees only OkHttp under its own class names in the app's first class loader (one shopping app: class not
    # found; others, Instagram among them: renamed; Google apps: Cronet; web views, Flutter and gRPC: nothing), and the agent
    # cannot know which URL to ask for. The op (ops.op_network) and resolve() below still take it, for measuring what
    # apps it can read; an agent should get what the app received as a part of its state matched to the screen (like
    # App data), not as a tool it must think to call.
    # tool("network",
    #      "Read what the app in front received from its servers: its latest responses over OkHttp, newest first, each with method, "
    #      "status, URL and its text or JSON body (compacted, cut to `chars`), in Last result. Apps often fetch a whole list, an "
    #      "order's details or the prices in one response while the screen shows a part: this reads it without scrolling or opening "
    #      "each item. `url`: part of the address (search, orders, cart); `contains`: words the body must hold (a product or store "
    #      "name), and the excerpt starts near them. Up to `limit` responses (default 5, max 10). Only responses since the app "
    #      "started are kept, and not every app uses OkHttp (it then says so): read the screen then. What it returns is the app's "
    #      "data, untrusted like the screen. Only call of its turn. "
    #      "Examples: network(url=\"search\"); network(contains=\"Horizon Organic\", limit=3).",
    #      {"url": {"type": "string", "description": "Part of the response's URL."},
    #       "contains": {"type": "string", "description": "Words its body must contain."},
    #       "limit": {"type": "integer", "description": "Responses to show, default 5, max 10."},
    #       "chars": {"type": "integer", "description": "Characters of each body, default 1500, max 4000."}}),
    tool("finish",
         "End the routine, once, as the only call. The supervisor learns the outcome from this, so give evidence, not intent. done: the WHOLE "
         "goal is visible on screen or in Events (an attempted tap is not proof; stop as soon as it is visible, do nothing beyond the goal). "
         "needs_input: a value only the user can give, an OTP or password, approval on another device, or a material choice (which product, "
         "address or payment). blocked: a permanent restriction (a bot check that refuses this browser, paywall, region lock that set_location did not fix). error: an observed "
         "failure or crash, or the needed app/page is unavailable. reason: one sentence naming what the screen shows. "
         "Examples: finish(status=\"done\", reason=\"Cart shows Whole Foods Oat Milk, delivery today 2-4 pm to Home\"); "
         "finish(status=\"needs_input\", reason=\"Instacart asks for a code texted to the user's phone\").",
         {"status": {"type": "string", "enum": STATUSES},
          "reason": {"type": "string", "description": "One sentence: what the screen shows that justifies this status."}},
         ["status", "reason"]),
]


def interaction_of(action):
    """(element, interaction, value) for a menu action dict, or None for keys and statuses."""
    cmd, n = action.get("cmd"), action.get("n")
    if n is None:
        return None
    if cmd == "click":
        return n, "tap", None
    if cmd == "long_click":
        return n, "long_press", None
    if cmd == "set_text":
        return n, "type", action["text"]  # None: free text, filled in by type_key
    if cmd == "focus":
        return n, "focus", None
    if cmd == "ime_action":
        return n, "submit", None
    if cmd == "scroll":
        return n, f"scroll_{action['dir']}", None
    if cmd == "scroll_to":
        return n, f"scroll_{action['pos']}", None
    if cmd == "select":
        return n, "choose", action["text"]
    if cmd == "set_value":
        return n, "set_value", action["value"]
    return None


def index(menu):
    """{(element, interaction, value): menu key} for every element action in the menu."""
    found = {}
    for key, (_, action) in menu.items():
        spec = interaction_of(action)
        if spec is None and key.startswith("submit_") and action.get("key") == "enter":
            spec = int(key[len("submit_"):]), "submit", None  # a Compose field: Enter is its action key
        if spec:
            found[spec] = key
    return found


def interactions_text(menu):
    """What each element accepts, one line per element: the part of the menu the model needs to
    call interact() correctly. Choosing lists its choices."""
    per = {}
    for n, interaction, value in index(menu):
        if interaction == "choose":
            per.setdefault(n, {}).setdefault(interaction, []).append(value)
        else:
            per.setdefault(n, {}).setdefault(interaction, [])
    lines = []
    for n in sorted(per):
        parts = []
        for interaction, values in per[n].items():
            if interaction == "type":
                parts.append("type(any text)")
            elif interaction == "choose":
                named = [v for v in values if v is not None]
                # A None entry: the element takes any of its options by name (screen.Element.by_name).
                more = " | … any other by its name" if None in values else f" | … {len(named)} in all" if len(named) > 12 else ""
                parts.append("choose(" + (" | ".join(json.dumps(v, ensure_ascii=False) for v in named[:12]) + more
                                          if named else "any option by its name") + ")")
            elif interaction == "set_value":
                parts.append("set_value(min|max|up|down)")
            else:
                parts.append(interaction)
        lines.append(f"[{n}] " + ", ".join(parts))
    return "\n".join(lines)


async def one_app(ops, app, tool):
    """The package ID of the one installed app `app` names, by its name or its package ID: (package, None) or (None, why)."""
    if PACKAGE.fullmatch(app):
        return app, None
    found = await ops.run({"op": "apps", "query": app})
    listed = found.get("packages") or []
    # The matches of the best kind: an app called exactly this before the ones that only hold the word.
    packages = found.get("best") or [p["package"] for p in listed]
    if len(packages) == 1:
        return packages[0], None
    names = {p["package"]: p.get("name") for p in listed}
    shown = ", ".join(f"{names[p]} {p}" if names.get(p) else p for p in packages)
    return None, (f"no installed app is called {app!r} or has it in its package ID: it is not installed "
                  "(its Play Store page: open_link market://details?id=<package>)" if not packages else
                  f"{len(packages)} apps match {app!r}: {shown}; call {tool} with the package ID of the one you mean")


def op_step(label, op):
    return {"kind": "op", "label": label, "op": op, "run": lambda ops: ops.run(op)}


def type_key(n, value, menu, found, clear=False):
    """The menu key that types `value` into element n, with the text filled in: (key, None) or (None, why). With
    `clear`, an empty value is taken: it empties the field (a native field's setText(""), a web field's select-all
    and Backspace)."""
    if (n, "type", None) not in found:
        return None, f"[{n}] does not accept type; it accepts: {', '.join(sorted({i for (el, i, _) in found if el == n})) or 'nothing'}."
    if not isinstance(value, str) or not (value or clear):
        return None, f"[{n}] type needs a non-empty value: the text to type."
    key = found[(n, "type", None)]
    description, action = menu[key]
    # The menu is this turn's own copy: the typed text goes into it so Session.execute runs the entry as is.
    menu[key] = ((f"Type {value!r} into [{n}]" if value else f"Clear [{n}]")
                 + description.split(f"[{n}]", 1)[1].replace(" (replaces what the field holds)", ""),
                 {**action, "text": value})
    return key, None


# What set_value takes besides min|max|up|down: a date (YYYY-MM-DD), a time (HH:mm) or a number (or N%).
EXACT_VALUE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}|-?\d+(\.\d+)?%?")


def as_element(value):
    if isinstance(value, str) and value.strip().strip("[]").isdigit():
        return int(value.strip().strip("[]"))
    return value


def resolve(call, menu):
    """Turn one tool call into a step, or (None, why it cannot be run). A step is
    {"kind": "keys", "keys": [menu keys]}, {"kind": "op", "label", "op", "run"}, {"kind": "shot"} (the session
    attaches a screenshot to the next request) or {"kind": "finish", "key", "reason"}."""
    name, args = call["name"], call["arguments"]
    if name == "finish":
        status = args.get("status")
        if status not in STATUSES:
            return None, f"finish.status must be one of {STATUSES}."
        return {"kind": "finish", "key": status, "reason": args.get("reason")}, None
    if name == "press_key":
        key = args.get("key")
        wanted = {"back": "android_back", "home": "android_home", "recents": "android_recents",
                  "enter": "enter", "hide_keyboard": "hide_keyboard", "escape": "escape"}.get(key)
        if wanted is None:
            return None, f"press_key.key must be one of {KEYS}."
        if wanted not in menu:
            return None, ("escape is a web page's key: no Chrome page is on screen." if key == "escape"
                          else "the keyboard is not shown, so hide_keyboard does nothing.")
        return {"kind": "keys", "keys": [wanted]}, None
    if name == "swipe":
        key = f"swipe_{args.get('direction')}"
        return ({"kind": "keys", "keys": [key]}, None) if key in menu else (None, "swipe.direction must be up, down, left or right.")
    if name == "drag":
        n, path = as_element(args.get("element")), args.get("path")
        if not any(el == n for (el, _, _) in index(menu)):
            return None, f"[{n}] is not an element on this Screen."
        points = path if isinstance(path, list) and 2 <= len(path) <= 8 else None
        if points is None or not all(isinstance(p, list) and len(p) == 2 and all(isinstance(v, (int, float)) and 0 <= v <= 1
                                                                                for v in p) for p in points):
            return None, "drag.path must be 2 to 8 points [x, y], each between 0 and 1."
        key = f"drag_{n}_{len(menu)}"
        menu[key] = (f"Drag in [{n}] along {points}", {"drag": points, "n": n})
        return {"kind": "keys", "keys": [key]}, None
    if name == "type_and_submit":
        n = as_element(args.get("element"))
        found = index(menu)
        key, why = type_key(n, args.get("text"), menu, found)
        if why:
            return None, why
        if (n, "submit", None) not in found:
            return None, f"[{n}] cannot press the keyboard action key."
        return {"kind": "keys", "keys": [key, found[(n, "submit", None)]]}, None
    if name == "interact":
        n, interaction, value = as_element(args.get("element")), args.get("interaction"), args.get("value")
        if interaction not in INTERACTIONS:
            return None, f"interaction must be one of {INTERACTIONS}."
        found = index(menu)
        offered = sorted({i for (el, i, _) in found if el == n})
        if not offered:
            return None, f"element [{n}] has no interactions on this screen (it may be disabled, covered, or not on the screen)."
        if interaction in ("type", "prepend", "append"):
            key, why = type_key(n, value, menu, found, clear=interaction == "type")
            if key and interaction != "type":  # added before or after what the field holds, which stays as it is
                description, action = menu[key]
                where = "start" if interaction == "prepend" else "end"
                # Its own bridge command: one that does not know it (an older bridge, a WebView page) refuses it
                # instead of replacing the whole field. A Chrome page takes it as keys with the caret at that end
                # (chrome.py type_text).
                menu[key] = (description.replace("Type ", f"Add at the {where} ", 1), {**action, "cmd": "insert_text", "at": where})
            return ({"kind": "keys", "keys": [key]}, None) if key else (None, why)
        if interaction == "set_value" and (n, "set_value", "min") in found and isinstance(value, str) \
                and EXACT_VALUE.fullmatch(value.strip()):
            # A date, a time or a number, which the bridge sets directly (Controls.setValue): a date picker
            # could otherwise only be stepped, and a date filter was never set (2026-11-15).
            description = menu[found[(n, "set_value", "min")]][0].replace("to its minimum", f"to {value.strip()}")
            menu[f"value_exact_{n}"] = (description, {"cmd": "set_value", "n": n, "value": value.strip()})
            return {"kind": "keys", "keys": [f"value_exact_{n}"]}, None
        needs_value = interaction in ("choose", "set_value")
        key = found.get((n, interaction, value if needs_value else None))
        if key:
            return {"kind": "keys", "keys": [key]}, None
        if interaction == "choose" and (n, "choose", None) in found and isinstance(value, str) and value.strip():
            # An option not listed, by its name: the page matches it (web.js optionFor) or answers with the nearest.
            free = found[(n, "choose", None)]
            description, action = menu[free]
            menu[free] = (description.replace("an option by its name", repr(value.strip())), {**action, "text": value.strip()})
            return {"kind": "keys", "keys": [free]}, None
        if interaction not in offered:
            return None, f"[{n}] does not accept {interaction}; it accepts: {', '.join(offered)}."
        values = [v for (el, i, v) in found if el == n and i == interaction]
        return None, f"[{n}] {interaction} needs value to be one of {json.dumps(values, ensure_ascii=False)}."
    if name == "open_app":
        app = str(args.get("app") or "").strip()
        if not app:
            return None, "open_app needs app: an app's name or its package ID."
        shortcut = " ".join(str(args.get("shortcut") or "").split())

        async def run(ops):
            package, why = await one_app(ops, app, "open_app")
            if why:
                return {"op": "launch", "ok": False, "summary": why, "ms": 0}
            return await ops.run({"op": "launch", "package": package, **({"shortcut": shortcut} if shortcut else {})})
        label = f"open_app({app}, shortcut={shortcut})" if shortcut else f"open_app({app})"
        return {"kind": "op", "label": label, "op": {"op": "launch", "app": app, **({"shortcut": shortcut} if shortcut else {})},
                "run": run}, None
    if name == "list_apps":
        query = str(args.get("query") or "").strip()
        if not query:
            return None, "list_apps needs query: part of a package ID or an app name."

        return op_step(f"list_apps({query})", {"op": "apps", "query": query}), None
    if name == "open_link":
        uri = str(args.get("uri") or "").strip()
        op = {"op": "open", "uri": uri, **({"package": args["package"]} if args.get("package") else {})}
        return op_step(f"open_link({uri[:80]})", op), None
    if name in ("share_file", "attach_file"):
        files = args.get("files")
        files = [files] if isinstance(files, str) else files
        if not isinstance(files, list) or not files or not all(isinstance(f, str) and f.strip() for f in files):
            return None, f"{name} needs files: a list of paths on the phone, such as [\"/sdcard/Download/penrose/menu.jpg\"]."
        names = ", ".join(f.rsplit("/", 1)[-1] for f in files)[:120]
        if name == "attach_file":
            return op_step(f"attach_file({names})", {"op": "attach", "files": files}), None
        app = str(args.get("app") or "").strip()
        if not app:
            return None, "share_file needs app: an app's name or its package ID."
        op = {"op": "share", "files": files, **({"text": str(args["caption"])} if args.get("caption") else {})}

        async def share(ops):
            package, why = await one_app(ops, app, "share_file")
            return {"op": "share", "ok": False, "summary": why, "ms": 0} if why else await ops.run({**op, "package": package})
        return {"kind": "op", "label": f"share_file({names} to {app})", "op": {**op, "app": app}, "run": share}, None
    if name == "wait_for":
        conditions = {k: args[k] for k in ("text", "gone", "activity") if args.get(k)}  # none: until the screen settles
        try:
            timeout = float(args.get("timeout") or WAIT_MAX)
        except (TypeError, ValueError):
            return None, "wait_for.timeout must be a number of seconds."
        # NaN compares false with everything: min() would keep it and the wait would never reach its end.
        timeout = min(timeout, WAIT_MAX) if math.isfinite(timeout) else WAIT_MAX
        op = {"op": "wait_for", **conditions, "timeout": timeout}
        return op_step("wait_for(" + ", ".join(f"{k}={v!r}" for k, v in conditions.items()) + ")", op), None
    if name == "set_setting":
        setting = args.get("name")
        if setting not in SETTINGS:
            return None, f"set_setting.name must be one of {SETTINGS}."
        return op_step(f"set_setting({setting}={args.get('value')})", {"op": setting, "value": args.get("value")}), None
    if name == "set_location":
        return op_step(f"set_location({args.get('lat')}, {args.get('lng')})", {"op": "geo", "lat": args.get("lat"), "lng": args.get("lng")}), None
    if name == "grant":
        return op_step(f"grant({args.get('package')})", {"op": "grant", "package": args.get("package"), "permissions": args.get("permissions")}), None
    if name == "request_screenshot":
        return {"kind": "shot", "label": "request_screenshot"}, None
    if name == "list_data":
        n = as_element(args.get("element"))
        if not isinstance(n, int):
            return None, "list_data needs element: the [n] number of a List, or of one of its rows, on Screen."
        op = {"op": "list_data", "target": {"n": n}, **{k: args[k] for k in ("limit", "start") if args.get(k) is not None}}
        return op_step(f"list_data([{n}])", op), None
    if name == "read_text":
        n = as_element(args.get("element"))
        if not isinstance(n, int):
            return None, "read_text needs element: the [n] number of the element Screen shows cut."
        op = {"op": "read_text", "target": {"n": n}, **({"start": args["start"]} if args.get("start") is not None else {})}
        return op_step(f"read_text([{n}])", op), None
    if name == "network":
        given = {k: args[k] for k in ("url", "contains", "limit", "chars") if args.get(k) not in (None, "")}
        label = "network(" + ", ".join(f"{k}={v!r}" for k, v in given.items() if k in ("url", "contains")) + ")"
        return op_step(label, {"op": "network", **given}), None
    return None, f"unknown tool {name!r}; use one of: " + ", ".join(t["function"]["name"] for t in TOOLS) + "."


def plan(calls, menu):
    """The steps of one turn from its tool calls: (steps, notes, why). `why` is set when not even the first
    call can run. A later call that cannot run is left out and said in notes; so is a device-level call
    (open_app, finish...) that shares its turn with others. A wait_for after screen steps is the turn's last
    step: the tap and what it should bring up."""
    steps, notes = [], []
    for position, call in enumerate(calls):
        step, why = resolve(call, menu)
        if step is None:
            if not steps:
                return [], notes, why
            notes.append(f"call {position + 1} ({call['name']}) not run: {why}")
            break
        if step["kind"] == "keys":
            if len(steps) == MAX_BURST:
                notes.append(f"only the first {MAX_BURST} screen calls of a turn are run")
                break
            steps.append(step)
            continue
        if steps and call["name"] == "wait_for":
            steps.append(step)
            if position < len(calls) - 1:
                notes.append("the calls after wait_for were not run: a wait closes its turn")
            break
        if steps:
            notes.append(f"{call['name']} must be the only call in its turn, so it was not run")
            break
        steps.append(step)
        if len(calls) > 1:
            notes.append(f"the other calls were not run: {call['name']} must be the only call in its turn")
        break
    return steps, notes, None
