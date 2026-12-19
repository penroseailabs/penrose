"""What a new request brings to mind: found by the runtime, before any agent decides.

The agents that talk to the user see one line per memory and can search for more (`read_memory`, `recall`,
`look_up`), each a call of its own, and only when they think of it. This is the other half, the one a person
does without thinking: on reading a request, what they already know about it comes to mind. The runtime looks
by the words of the request and puts what it found beside it (`related`, in runner.base_context):

- the memories the request names, in full;
- the one or two earlier conversations that share most with it, each with the part that matched;
- the notifications the phone received that share most with it (the log this computer keeps of them);
- what the user searched for and the pages they went to on their other devices that share most with it
  (Chrome's history, as the gateway last read it from the phone).

Once per request, when the task starts: not on every turn (the request has not changed, and a block that
changes is written to the provider's cache again), not for an answer to a question or a correction (their few
words belong to the request that is already there), and not for the agents on the phone (their step names
what they need). Not for a task a notification or a briefing started either: those bring their own.

Only what is kept on this computer is read, in a few milliseconds. Nothing is asked of a server: a search of
Gmail or Google made unasked for every request would slow each one down, and looks to those services like a
bot at work (2026-12-05). An agent still searches those when it chooses to. Nothing waits for the phone either:
its history is the copy the gateway holds from its last read (gateway/history.py), and when the gateway does
not answer at once (PHONE_WAIT) the request goes on without it.

What comes back is leads, and the agents are told so: it is found by shared words, nobody chose it, and it is
not complete. So it has to share more with the request than a search an agent asks for would need (COVERAGE,
NAMED, the shares): what is wrongly brought is read on every turn of the task, while what is missed is still
there to find: the memory's line is in the index and read by name, the rest is found by the agent's own search.
"""

import asyncio
import logging
import sqlite3
from collections import defaultdict

from .. import notifications
from ..config import settings
from ..errors import safe_error
from ..store import STOP_WORDS, rarity, search_words, stems_of
from .memory import current, shown

log = logging.getLogger(__name__)

MEMORIES, CONVERSATIONS, NOTIFICATIONS = 3, 2, 3
# Of the memories brought, together: what they say past their lines (the index has the lines already).
MEMORY_CHARS = 1500
# The share of the request's word weight an earlier conversation must hold: more than the search asks (store.COVERAGE).
COVERAGE = 0.5
# What the words a request shares with a memory must weigh together for the memory to be brought (a word weighs
# 0 to 1, twice in the memory's name: memories_about). One telling word of the name is enough; a word or two of
# the line alone, or a word of the name that many conversations have, are not. Set on one user's requests
# (2026-12-05): at 1.0 a third more memories came, most of them about something else.
NAMED = 1.3
# A notification or a page of the history must also hold this share of what the request's TOPIC_WORDS most
# telling words weigh together (`least`). NAMED alone brought mostly other things: a long request shares two or
# three middling words ("let", "know", "create") with many emails. The most telling words, not all of them: a
# request of thirty words is about the same few things as one of six. A page's title is a dozen words where a
# notification can be the start of an email, so it is asked for less. Set on one user's requests (2026-12-06,
# 1,900 notifications, 670 searches and pages): at these shares what came was about the request, bar one page.
TOPIC_WORDS = 8
NOTIFICATION_SHARE, PAGE_SHARE = 0.4, 0.3
# How long the gateway may take to say what the history holds, in seconds. It answers from memory.
PHONE_WAIT = 0.4


async def to(store, request, chat_id=None, devices=None):
    """`related` for a request: {memories, earlier_conversations, notifications, history}, each only when
    something was found; {} when nothing was, or when the request has no word that says what it is about ("ok",
    "yes please"). `devices`: the gateway, asked for the history; without it the history is not read."""
    words = [w for w in search_words(request or "") if w not in STOP_WORDS][:24]
    if not words:
        return {}
    found = {}
    try:
        # The database's searches in a thread (they would hold up the loop the gate and the orchestrator start on),
        # while the phone looks through its browsing history: neither waits for the other.
        weights = await asyncio.to_thread(telling, store, words, chat_id)

        def local():
            here = {}
            if memories := memories_about(store, words, chat_id, weights):
                here["memories"] = memories
            if chats := store.search_history(" ".join(words), limit=CONVERSATIONS, exclude_chat=chat_id, coverage=COVERAGE, excerpts=1):
                here["earlier_conversations"] = [
                    {"title": c["title"], "date": c["date"], **({"category": c["category"]} if c.get("category") else {}),
                     "matches": [m["excerpt"] for m in c["matches"]]} for c in chats
                ]
            if lines := notifications.about(store, weights, least(weights, NOTIFICATION_SHARE), chat_id, NOTIFICATIONS):
                here["notifications"] = lines
            return here

        async def history():
            if weights and devices and settings.history_lookup:
                return await devices.history_related(weights, least(weights, PAGE_SHARE), PHONE_WAIT)
            return None

        here, pages = await asyncio.gather(asyncio.to_thread(local), history(), return_exceptions=True)
        for part in (here, pages):
            if isinstance(part, Exception):
                log.warning("not everything was brought to mind: %s", safe_error(part))
        if isinstance(here, dict):
            found.update(here)
        if pages and not isinstance(pages, BaseException):
            found["history"] = pages
    except Exception as exc:  # never the reason a task does not start: what was found until then is kept
        log.warning("not everything was brought to mind: %s", safe_error(exc))
    return found


def telling(store, words, chat_id=None):
    """{word: how much it tells among the user's conversations, 0 to 1 (store.rarity)} for the words of a
    request, one word for each stem ("product" and "products" are one, counted once). `chat_id`: the
    conversation the request is in, not counted. {} without the search index."""
    try:
        by_stem = {}
        for word, stems in zip(words, stems_of(words), strict=True):
            by_stem.setdefault(frozenset(stems), word)
        have, total = store.conversations_with(list(by_stem.values()), chat_id)
    except sqlite3.OperationalError:
        return {}
    return {word: rarity(have[word], total) for word in by_stem.values()}


def least(weights, share):
    """What the words a request shares with a notification or a page must weigh together for it to be brought:
    NAMED, and `share` of what the request's most telling words weigh."""
    return max(NAMED, share * sum(sorted(weights.values(), reverse=True)[:TOPIC_WORDS]))


def memories_about(store, words, chat_id=None, weights=None):
    """The memories the request names, in full, best first.

    A word the request shares with a memory's line (name and description, by stem) weighs by how few memories'
    lines have it and by how few conversations have it, whichever says less (store.rarity): "order" is in many
    lines, "need" and "screenshot" are in one line by chance and in every other conversation, and none of them
    says which memory is meant. The stop list does not know such words; the user's own conversations do. A word
    of the memory's name weighs twice: the name is what the memory is about, the description also says where,
    when and how. A memory is brought when its shared words weigh NAMED together.

    Not the notes about apps: the agent that works in an app is given that app's notes (memory.for_step), and
    they share an app's name with every request that mentions the app. Only memories that hold more than their
    line: the line is in the index. `chat_id`: the conversation the request is in, not counted. `weights`: the
    words' weights among the conversations, when the caller has them (`telling`)."""
    rows = current(store.memories())
    if not rows or not words:
        return []
    weights = telling(store, words, chat_id) if weights is None else weights
    try:
        asked = dict(zip(weights, stems_of(list(weights)), strict=True))
        names = stems_of([m["name"].replace("-", " ") for m in rows])
        lines = stems_of([m["description"] for m in rows])
    except sqlite3.OperationalError:  # no FTS5: nothing is brought, the index and read_memory are as before
        return []
    score = defaultdict(float)
    for word, stems in asked.items():
        named = {i for i in range(len(rows)) if stems and stems <= names[i]}
        got = named | {i for i in range(len(rows)) if stems and stems <= names[i] | lines[i]}
        weight = min(rarity(len(got), len(rows)), weights[word])
        for i in got:
            score[i] += weight * (2 if i in named else 1)
    views, room = [], MEMORY_CHARS
    for i in sorted(score, key=lambda i: (-score[i], -rows[i]["updated"])):
        content = rows[i]["content"].strip()
        if score[i] < NAMED or rows[i]["type"] == "app" or not content or len(content) > room:
            continue
        views.append(shown(rows[i]))
        room -= len(content)
        if len(views) == MEMORIES:
            break
    return views
