"""The phone agents' own tool beside the bridge's (app/bridge/tools.py:
interact, type_and_submit, press_key, swipe and the device-level calls, each checked against the
Interactions the screen offers). Phone agents act only on numbered elements, never on coordinates.

`log` is the subagent's running account of its session, one line a turn in its own words: what its last
action did and what it learned, so a long session reads as a short story instead of a list of raw actions.
`note` is the verifier's: what it will need later, since old screens are not kept. `progress` is the agent's
own plan for its step, the one thing besides the brief that stays in front of it every turn: the
orchestrator's task list, one level down. There is no tool to read the web page on screen: the runtime reads the
whole page each time it reads the screen (runtime.phone.read_page). `read_pages` reads other pages, several at
once and without opening them (gateway/pages.py). `clip` keeps a picture from the screen for the user's answer
(runtime/pictures.py): the agent names the element, the runtime cuts it out of one screenshot. `keep_screen` keeps
the screen's text the same way (runtime/screentexts.py).
"""

from typing import Literal

from pydantic import Field

from .base import Tool, TurnTool


class Log(Tool):
    """Your log: a line, in your own words, on every turn that learned something from the screen in front of
    you: what your last action showed (from Last result and the screen), with the exact values you will need
    (names, prices, ratings, counts, references, what is missing or did not work). It is all you keep of the
    screens you leave: your log is shown back to you every turn, the screens are not, and the runtime adds
    where you were. A turn that only moved and learned nothing needs none: the runtime logs what you did.
    It joins the turn's action and does nothing on the phone. Never a code or a password."""

    tool: Literal["log"] = "log"
    text: str = Field(
        description="One line, 300 characters at most (the rest is cut), e.g. 'Target results for \"desk lamp\": Brightline LED $34 4.5★ (1.2K) is the only one under "
        "$40; Lumo Arc $52. Opening Brightline LED.' or 'Tapping Filters did nothing; Sort is the way.'",
    )


class KeepScreen(Tool):
    """Keep the text of the Screen in front of you, whole and exactly as you read it, for the user's answer: whenever the
    step wants more of a screen's own words than a sentence or two (a message, terms, a list, the screen itself). The
    runtime keeps the text, and the orchestrator puts it in the answer. Never copy a screen into your log or your
    report: a log line is cut at 300 characters, and no one needs you to write it out. It may join any turn and runs before the turn's actions, on this
    Screen: keep this one and go on to the next in the same reply. One already kept needs no second look."""

    tool: Literal["keep_screen"] = "keep_screen"
    caption: str = Field(description="What this screen is, in a few words: 'Target cart, 3 items'.")


class Note(Tool):
    """Write down what you will need later in this session: a price, a name, an order reference, what you
    found out. Your notes are shown back to you every turn; the screens you saw are not. It may join any
    turn and does nothing on the phone. Never a code or a password."""

    tool: Literal["note"] = "note"
    text: str = Field(description="One line, e.g. 'Cart total $11.98 for 2 × Horizon Organic whole milk'.")


class AppAction(TurnTool):
    """Only when your state has an "App data" part, which few apps have (when it is absent, this tool does nothing:
    work on Screen). App data is the content of the app in front read from the app's own data on the phone, and it
    names the actions you can run here: what each takes (item: a number from its list; items: several numbers;
    text: a name) and what it does, e.g. opening a chat by name or loading older messages in one step instead of
    several taps and scrolls. The action runs with a checked outcome, on the app's own screens or in App data alone,
    and the next App data shows the result. If it fails twice the same way, do it on Screen instead. The only call
    of its turn."""

    tool: Literal["app_action"] = "app_action"
    action: str = Field(description="The action's name as App data lists it.")
    item: int = Field(default=0, ge=0, description="The number of the item in App data's list it acts on. 0: none.")
    text: str = Field(default="", description="Instead of item: the item's name as App data shows it.")
    items: list[int] = Field(default_factory=list, description="For an action that takes several items at once: "
                                                               "their numbers in App data's list.")
    app: str = Field(default="", description="Only when the app is not in front and its App data said the action "
                                             "works from anywhere: the app's name, e.g. WhatsApp.")

    async def run(self, session):
        from ..highways import act

        return await act(session, self.action.strip(), self.item, self.text.strip(), self.items, self.app.strip())


class Progress(Tool):
    """Your plan for this step, rewritten whole: the parts of the work in order, each marked [done], [now]
    or [next]. Write it on your first turn when the step has more than one part (log in, set the address,
    search, add to cart) and rewrite it whenever a part is done or the approach changes. It is shown back
    to you every turn, so you never have to work out where you are from your recent actions. It may join
    any turn and does nothing on the phone."""

    tool: Literal["progress"] = "progress"
    text: str = Field(
        description="One line per part, e.g. '[done] Logged in\\n[now] Set the address to Home\\n[next] Add 2 × Horizon Organic whole milk (half gallon)'.",
    )


class Clip(Tool):
    """Keep a picture for the user's answer while you work: the runtime cuts it out of the screen or takes it
    from the page itself (you never see it, it costs no turn). Keep what the orchestrator may show the user
    when it presents the result: the thing the step is about (the product, the room, the dish, the place:
    the element that holds its photo, with picture=true), each option the user will choose between, the
    confirmation of what you did (an order, a booking, a sent message: the card or panel that shows it, or
    element 0 for the whole screen), or, on a research step, a picture of a place or thing the answer will
    name, from a page you are reading anyway (page_image=N from Page text). Only what is relevant: one or
    two per step, not every screen, never a screen with the user's private data (addresses, card numbers,
    codes). The caption is what the user will read under it. It may join any turn and runs before the turn's
    actions, on this Screen."""

    tool: Literal["clip"] = "clip"
    element: int = Field(default=0, ge=0, description="The numbered element on Screen to cut out, or 0 for the whole screen.")
    page_image: int = Field(
        default=0, ge=0,
        description="Instead of an element: the number of an image in this turn's Page text, (image 3 ...) -> 3. "
        "The runtime fetches the page's own image file.",
    )
    picture: bool = Field(
        default=True,
        description="true: the largest image inside the element (a product photo, a hotel photo, a poster) as the "
        "app or page loaded it: the original picture, whole, with nothing drawn over it, for showing the thing itself. "
        "false: a clip of the element as it shows on screen, words and all (a result card, a confirmation, a chart).",
    )
    caption: str = Field(description="A few words for the user, e.g. 'Brightline LED lamp, $34' or 'Your Instacart order IC-1234'.")


MAX_PAGES = 8  # pages one turn reads (the gateway's limit for one request: gateway/pages.py)


class ReadPages(Tool):
    """Read other web pages without opening them: up to eight at once, each loaded out of sight in the phone's
    Chrome (signed in as the user is there) and given to you whole, as text, in about the time one page takes to
    open. The screen stays where it is. Use it whenever the step needs what several pages say: the products
    of a listing, the results of a search, the threads, articles or reviews you were given or found. Stay on
    the list, name its links and read them together; never open them one after another to read them. Name a
    link by its number on Screen, or give a whole address you have (from your task, Page text or a result). It
    may join any turn and runs before the turn's actions, on this Screen: read these links and scroll on to the
    next ones in the same reply. The pages arrive once, in Last result: in your next reply, log what the step
    needs from each of them. A page is only read: to tap, type or choose on one (pick a size, open every
    review, add to a cart), open it. One that cannot be read says why; open that one if you still need it."""

    tool: Literal["read_pages"] = "read_pages"
    links: list[str] = Field(
        min_length=1, max_length=MAX_PAGES,
        description='One to eight links, each a link\'s number on this Screen ("21") or a whole web address '
        '("https://www.example.com/item/123"). Pages only: not a deep link, a file or an app.',
    )
