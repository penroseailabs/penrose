"""Chat categories: the shelves the user's chats are filed on in the chat list (Shopping, Travel, Work...).

penrose files a chat itself once it has replied (runtime/sorting.py), and the user can move a chat to another one,
or out of every one, by hand; what the user decides is never undone by penrose. The list is not fixed: a new
database starts with a general set (STARTERS), the user adds, renames and deletes, and the sorter adds one of its
own when several chats are about one thing in the user's life that the list only covers broadly (a trip, a move).
Whenever the list changes, every chat penrose filed is looked at again (look_again), so chats move into a category
that fits them better. A category also tells the agents something: its `about` is the user's own words on what
belongs there, read with the chat's request like a memory (runner.base_context), and `recall` can search only the
chats filed under one.

A category's look is two keys the window maps to an icon and a colour, so the window can change how they are drawn
without the database knowing: GLYPHS and HUES are every key it draws, and the API takes no other.
"""

import json
import time
import uuid

GLYPHS = ("cart", "utensils", "plane", "people", "wallet", "briefcase", "home", "search", "heart", "ticket", "book",
          "car", "gift", "camera", "music", "dumbbell", "paw", "baby", "graduation", "wrench", "leaf", "star", "bell",
          "file")
HUES = ("blue", "teal", "green", "olive", "amber", "orange", "rose", "purple", "indigo", "slate")
# What a category the sorter makes looks like when it named no icon or colour the window draws: this icon, and the
# first colour no category has yet (the last of HUES when every one is taken).
FALLBACK_GLYPH = "star"

NAME_CHARS = 24
ABOUT_CHARS = 300

# What a new database starts with, in this order: (id, name, glyph, hue, about). Each id is a stable slug, so the
# starter set can be told apart from the user's own later on.
STARTERS = (
    ("shopping", "Shopping", "cart", "orange", "Buying things: orders, returns, deliveries, price checks."),
    ("food", "Food", "utensils", "amber", "Meals and groceries: delivery, restaurants, tables."),
    ("travel", "Travel", "plane", "blue", "Trips and getting around: flights, trains, hotels, rides, maps."),
    ("people", "People", "people", "green", "Messages, calls and plans with people."),
    ("money", "Money", "wallet", "teal", "Bills, payments, banking, refunds, subscriptions."),
    ("work", "Work", "briefcase", "indigo", "Job and career: work mail, meetings, documents."),
    ("home", "Home", "home", "olive", "The household: utilities, repairs, services, appointments."),
    ("lookups", "Lookups", "search", "purple", "Questions and research with nothing to do afterwards."),
)
# Who made a category (`made_by`): one of the starter set, the sorter, or the user (who also takes over one whose
# name or `about` they change).
STARTER, AGENT, USER = "starter", "agent", "user"
# The profile key that says the starter set was given: once per database, so a user who deletes them all does not
# get them back at the next start.
SEEDED = "categories_seeded"
# The fields a category is shown with, in the API's and the update stream's order.
FIELDS = ("id", "name", "glyph", "hue", "about", "position", "made_by")


def seed(db):
    """Give a database the starter categories, the first time only (inside the caller's transaction)."""
    if db.execute("SELECT 1 FROM profile WHERE key=?", (SEEDED,)).fetchone():
        return
    now = time.time()
    db.executemany(
        "INSERT OR IGNORE INTO categories(id,name,glyph,hue,about,position,created,made_by) VALUES (?,?,?,?,?,?,?,?)",
        [(*starter, position, now, STARTER) for position, starter in enumerate(STARTERS)],
    )
    db.execute("INSERT OR REPLACE INTO profile VALUES (?,?)", (SEEDED, json.dumps(True)))


def new_id():
    return uuid.uuid4().hex


def tidy(name):
    """A category's name as it is kept: trimmed, one space between words."""
    return " ".join(str(name).split())


def named(db, name, other=None):
    """The id of the category called `name`, whatever its case (other than `other`), or None."""
    row = db.execute("SELECT id FROM categories WHERE lower(name)=lower(?) AND id IS NOT ?", (name, other)).fetchone()
    return row[0] if row else None


def free_hue(db, wanted=None):
    """A colour for a new category: `wanted` when no category has it yet, else the first colour none has, so two
    categories look alike only once every colour is taken (then `wanted`, or the last one)."""
    taken = {row[0] for row in db.execute("SELECT hue FROM categories")}
    if wanted in HUES and wanted not in taken:
        return wanted
    return next((hue for hue in HUES if hue not in taken), wanted if wanted in HUES else HUES[-1])


def add(db, name, glyph, hue, about, made_by):
    """A new category at the end of the list (inside the caller's transaction, `name` already checked). Its id."""
    position = db.execute("SELECT COALESCE(MAX(position),-1)+1 FROM categories").fetchone()[0]
    category_id = new_id()
    db.execute(
        "INSERT INTO categories(id,name,glyph,hue,about,position,created,made_by) VALUES (?,?,?,?,?,?,?,?)",
        (category_id, name, glyph, hue, about, position, time.time(), made_by),
    )
    return category_id


def look_again(db):
    """The list changed (a category was added or deleted, or what one is for changed): every chat penrose filed, or
    found nothing for, is looked at again by the sorter, so it can move to one that fits better. What the user
    filed, or took out of every category, stays as it is."""
    db.execute("UPDATE chats SET category_at=NULL WHERE category_by IS NOT 'user'")


def release(db, category_id):
    """The chats of a deleted category, unfiled and due to be sorted again."""
    db.execute("UPDATE chats SET category=NULL,category_by=NULL,category_at=NULL WHERE category=?", (category_id,))
