"""Filing chats: once penrose has replied in a chat, the sorter puts the user's chats under the categories they
belong to (app/categories.py), so the chat list is in order without the user doing it. Like the title agent
(runtime/title.py) it runs beside the run, so it never delays a reply, and what it filed reaches the chat list the
way every other change to it does (an event on the run wakes the chat list's push, api/updates.py).

The list is not fixed. When several chats are about one thing in the user's life that the list only covers broadly
(a trip, a move), the sorter makes a category for it, and whenever the list changes, by the user or by the sorter,
every chat penrose filed is looked at again (categories.look_again), so chats move to where they fit better. What the
user filed, or took out of every category, is theirs and never asked about.

A chat is due when it has a reply and either was never looked at since the list last changed (`category_at` NULL),
or is under no category and has been active since it was last looked at: one nothing fitted is asked about again
once something new happened in it. The due chats go newest first, a batch per model call, until none is left, so a
backlog (a new database, a new category) is filed in a few calls. A pass asks about a chat at most ASKS times, so
categories that keep making earlier chats due again cannot keep it going.

Subjects build up over time, a chat or two at a time, so a batch rarely sees all of one. Every REVIEW_AFTER chats the
sorter has filed, it looks at all of them again together (`review`).
"""

import asyncio
import logging
import time
from collections import Counter

from .. import categories as shelves
from ..agents.registry import SORTER
from ..errors import safe_error
from ..store import ACTIVITY
from .memory import provider_of

log = logging.getLogger(__name__)

BATCH = 40  # chats per model call: enough of them that chats about one subject are seen together
EXCERPT = 300  # characters of a chat's request and of its summary or last reply
ASKS = 2  # times one pass may ask about the same chat
# After this many more chats filed by the sorter than at its last whole look, it looks at all it filed again: chats
# about a subject that built up a few at a time are then seen together, and may get a category of their own.
REVIEW_AFTER = 15
REVIEWED = "sorter_reviewed"  # the profile key: how many chats the sorter had filed at its last whole look
LEAST = 2  # chats one answer must file under a new category for it to be made: one chat is not a category


def begin(runner, state):
    """File the due chats in the background, unless a sort is already running or the user has no categories."""
    if runner.sorting and not runner.sorting.done():
        return
    if not runner.store.categories():
        return
    task = asyncio.get_running_loop().create_task(sort(runner, state))
    runner.sorting = task
    runner.background.add(task)  # held, so it is not collected before it ends
    task.add_done_callback(runner.background.discard)


def due(store, skip=(), limit=BATCH):
    """The ids of the chats to file next, the most recently active first. `skip`: chats this pass may not ask about
    again."""
    marks = ",".join("?" for _ in skip)
    rows = store.rows(
        f"SELECT c.id,{ACTIVITY} AS active FROM chats c WHERE c.category_by IS NOT 'user' "
        "AND EXISTS (SELECT 1 FROM messages m WHERE m.chat_id=c.id) "
        f"AND (c.category_at IS NULL OR (c.category IS NULL AND {ACTIVITY} > c.category_at)) "
        + (f"AND c.id NOT IN ({marks}) " if skip else "")
        + "ORDER BY active DESC LIMIT ?",
        (*skip, limit),
    )
    return [row["id"] for row in rows]


def review(store):
    """When the sorter has filed REVIEW_AFTER chats since its last whole look, everything it filed is due again."""
    filed = store.rows("SELECT COUNT(*) AS n FROM chats WHERE category_by='agent' AND category IS NOT NULL")[0]["n"]
    last = store.profile_get(REVIEWED)
    if last is None or filed < last:  # the first pass, or the user took chats over since: counted from here
        store.profile_set(REVIEWED, filed)
    elif filed - last >= REVIEW_AFTER:
        store.execute("UPDATE chats SET category_at=NULL WHERE category_by='agent'")
        store.profile_set(REVIEWED, filed)


def described(store, chat_id, n, names):
    """A chat as the sorter reads it: its name, what the user first asked, what came of it, and the category it is
    under now (`names`: category id -> name)."""
    row = store.rows("SELECT title,category FROM chats WHERE id=?", (chat_id,))
    first = store.rows("SELECT content FROM messages WHERE chat_id=? AND role='user' ORDER BY created LIMIT 1", (chat_id,))
    entry = {"n": n, "title": row[0]["title"] if row else "", "request": first[0]["content"][:EXCERPT] if first else ""}
    if (summary := store.summary(chat_id)) and summary["summary"]:
        entry["summary"] = summary["summary"][:EXCERPT]
    elif reply := store.last_reply(chat_id):
        entry["reply"] = reply["content"][:EXCERPT]
    if row and row[0]["category"] in names:
        entry["category"] = names[row[0]["category"]]
    return entry


def listed(store):
    """The categories as the sorter reads them: name, what they are for, and how many chats are under each now."""
    counts = {row["category"]: row["n"] for row in store.rows(
        "SELECT category,COUNT(*) AS n FROM chats WHERE category IS NOT NULL GROUP BY category")}
    return [{"name": c["name"], "about": c["about"] or "", "chats": counts.get(c["id"], 0)} for c in store.categories()]


async def sort(runner, state):
    """Ask the sorter about the due chats, a batch at a time, and file them. Best effort: a failure is logged and
    ends the pass; the chats it did not reach are filed after a later reply."""
    store, asked = runner.store, Counter()
    try:
        review(store)
        while chat_ids := due(store, [chat for chat, n in asked.items() if n >= ASKS]):
            asked.update(chat_ids)
            if not (categories := store.categories()):
                return
            names = {c["id"]: c["name"] for c in categories}
            context = {
                "locale": store.user_locale(),
                "categories": listed(store),
                "chats": [described(store, chat_id, n, names) for n, chat_id in enumerate(chat_ids, start=1)],
            }
            usage = runner.on_usage(state, {"stage": SORTER.name})
            turn = await runner.model.ask(SORTER, context, on_usage=usage, **provider_of(state, SORTER))
            action = turn.actions[0]
            done = file(store, chat_ids, action.filed, action.new_categories)
            if any(done.values()):
                store.event(state["id"], "chats_sorted", {k: v for k, v in done.items() if v})
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # best effort; the chats stay where they are
        log.warning("sorting the chats failed: %s", safe_error(exc))


def made(db, proposals, chosen):
    """The categories the sorter proposed, checked, by their name as it wrote it (casefolded) -> what to file under:
    an existing category's id (one of that name is there already), or the new one's fields. A name that is not 1 to
    NAME_CHARS characters is dropped, and so is one fewer than LEAST chats of the answer go under."""
    found = {}
    for proposal in proposals:
        name = shelves.tidy(proposal.name)
        key = name.casefold()
        if not 1 <= len(name) <= shelves.NAME_CHARS or key in found:
            continue
        if existing := shelves.named(db, name):
            found[key] = existing
        elif sum(1 for wanted in chosen.values() if wanted == key) >= LEAST:
            found[key] = {"name": name, "glyph": proposal.glyph, "hue": proposal.hue,
                          "about": " ".join(proposal.about.split())[:shelves.ABOUT_CHARS]}
    return found


def file(store, chat_ids, answers, proposals=()):
    """Apply the sorter's answer to a batch (`n` counts from 1): make the new categories it earned, put each chat
    under the category named for it, and mark the whole batch as looked at, the chats it left out too. A name that is
    no category's, or none, leaves a chat where it is: the sorter moves chats, it never takes one out. Only chats
    nobody else filed meanwhile (the user's are theirs). Returns {"filed": chats put under a category they had none
    of, "moved": chats put under another, "created": the new categories' names}."""
    chosen = {}  # chat id -> the name it goes under, casefolded
    for answer in answers:
        if 1 <= answer.n <= len(chat_ids) and (name := shelves.tidy(answer.category)):
            chosen[chat_ids[answer.n - 1]] = name.casefold()
    now, done = time.time(), {"filed": 0, "moved": 0, "created": []}
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        ids = {row["name"].casefold(): row["id"] for row in db.execute("SELECT id,name FROM categories")}
        for key, new in made(db, proposals, chosen).items():
            if isinstance(new, str):
                ids[key] = new
                continue
            glyph = new["glyph"] if new["glyph"] in shelves.GLYPHS else shelves.FALLBACK_GLYPH
            hue = shelves.free_hue(db, new["hue"])
            ids[key] = shelves.add(db, new["name"], glyph, hue, new["about"], shelves.AGENT)
            done["created"].append(new["name"])
        if done["created"]:
            # The list changed: the chats of earlier batches and passes may fit the new one. This batch's are
            # marked as looked at below.
            shelves.look_again(db)
        for chat_id in chat_ids:
            category = ids.get(chosen.get(chat_id))
            before = db.execute("SELECT category FROM chats WHERE id=? AND category_by IS NOT 'user'", (chat_id,)).fetchone()
            if before is None:
                continue
            if category and category != before["category"]:
                db.execute("UPDATE chats SET category=?,category_by='agent',category_at=? WHERE id=?", (category, now, chat_id))
                done["moved" if before["category"] else "filed"] += 1
            else:
                db.execute("UPDATE chats SET category_at=? WHERE id=?", (now, chat_id))
    return done
