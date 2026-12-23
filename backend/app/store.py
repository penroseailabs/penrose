import json
import logging
import math
import sqlite3
import sys
import threading
import time
import unicodedata
import uuid
import weakref
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

from . import attachments, categories
from .config import settings
from .plan import ACTIVE, node_views
from .pricing import add_up, tokens

log = logging.getLogger(__name__)

# The services call the store from their event loops, so a transaction holds the whole service while it runs.
# One is normally well under a millisecond; one this long (another process held the write lock, or the disk was
# busy) is logged with the caller, so a stalled service can be traced to it.
SLOW_SECONDS = 0.5
# The write-ahead log is moved into the database once it is this large (SQLite's own default: 1000 pages), and is
# cut back to this size when it starts over, so the file's size says how much waits. Store.checkpoint_in_background
# looks this often.
WAL_BYTES = 4_000_000
CHECKPOINT_SECONDS = 2

# Chat messages that speak to the user: the gate and the orchestrator (and, in chats saved before
# the orchestrator, the final response). NULL is a runtime notice. Everything else stays in the
# activity panel and never re-enters a model's conversation.
PUBLIC_SOURCES = ("Fast response", "Orchestrator", "Final response")
# A notification passed to the chat (app/notifications.py): part of the conversation, in a role of its own.
NOTIFICATION = "notification"
# The most messages an agent reads word for word; compaction normally keeps a chat far below it.
CONVERSATION_CAP = 1000
# How much of a wording's word weight an earlier conversation must hold to be found (Store.covering): the idea of
# Lucene's minimum_should_match, weighed by rarity. A search that misses the conversation costs more than one that
# also brings an unrelated one, so the share is low. Measured on a history of 37 conversations (2026-12-05), 25
# things asked for as a sentence: at a half 3 were missed, at this share none, with one unrelated conversation
# more per search.
COVERAGE = 0.4
# Words that say nothing about what a conversation is about. A search does not weigh them (search_words). How rare
# a word is in the user's own conversations cannot tell these apart: people write to penrose in short commands, so
# "did", "we" and "last" are in as few conversations as "hotel" and "refund", and stay so however many there are
# (measured 2026-12-05: "did" in 3 of 37 conversations, "hotel" in 3). English only; in another language the
# commonest of them still weigh little, being in most conversations. The last line is the parts every web
# address has: a request with a link in it is not about "https".
STOP_WORDS = frozenset("""
a an the and or but if so as of at by for from in into on onto to with without about over under up down out off
i me my mine we us our you your he him his she her it its they them their this that these those there here
is am are was were be been being do does did done have has had will would shall should can could may might must
what which who whom whose when where why how not no nor yes any some all each every both either neither
just only also too very then than again ever never now last time before after other same get got
ok okay yeah yep sure please thanks thank hi hello hey go ahead
http https www com
""".split())
# How the indexes split a text into words and bring each to its stem (messages_fts, notifications_fts).
TOKENS = "porter unicode61 remove_diacritics 2"


def rarity(holders, total):
    """How much a word tells one text from the others, 0 to 1, when `holders` of `total` texts have it: the IDF
    of BM25 as a share of the weight of a word only one text has. A word none has counts as that; with fewer
    than two texts there is nothing to tell apart, and every word is 1."""
    if total < 2:
        return 1.0
    n = min(max(holders, 1), total)
    return math.log(1 + (total - n + 0.5) / (n + 0.5)) / math.log(1 + (total - 0.5) / 1.5)


def stems_of(texts):
    """The stems of each text's words, a set per text, as the indexes split and stem them: "fridges" and "fridge"
    are one. For matching short texts (a memory's line, a page's title) against a request's words without an
    index of their own. Needs FTS5 (sqlite3.OperationalError without it)."""
    db = sqlite3.connect(":memory:")
    try:
        db.execute(f"CREATE VIRTUAL TABLE texts USING fts5(body, tokenize='{TOKENS}')")
        db.execute("CREATE VIRTUAL TABLE words USING fts5vocab(texts, instance)")
        db.executemany("INSERT INTO texts(rowid, body) VALUES (?,?)", list(enumerate(texts)))
        found = [set() for _ in texts]
        for stem, text in db.execute("SELECT term, doc FROM words"):
            found[text].add(stem)
        return found
    finally:
        db.close()


def search_words(text):
    """The words of one wording of a search, lower case, each once: split as the index splits them (letters and
    digits, with the marks that belong to a letter, so a Hindi word stays whole), without one-letter words and
    without the words that carry no topic (STOP_WORDS). A wording of only such words keeps them."""
    found, word = [], ""
    for ch in f"{text} ":
        if unicodedata.category(ch)[0] in "LNM":
            word += ch
        else:
            if len(word) > 1:
                found.append(word.lower())
            word = ""
    found = list(dict.fromkeys(found))
    return [w for w in found if w not in STOP_WORDS] or found


def public(prefix=""):
    """SQL: the message is part of the conversation as the agents read it (the user's, a public reply, or a
    notification passed to the chat). Bind PUBLIC_SOURCES after the parameters before it."""
    marks = ",".join("?" for _ in PUBLIC_SOURCES)
    return f"({prefix}role IN ('user','{NOTIFICATION}') OR {prefix}source IS NULL OR {prefix}source IN ({marks}))"


PUBLIC = public()
# A user message this long after the one before starts a new request in the conversation as the agents read it
# (Store.conversation_context), as does one that opened a new task: what was seen before then may have changed.
REQUEST_GAP = 10 * 60


def request_break(when, gap, zone=None):
    """The line the agents read where the user came back to the chat: when, and how long after the message before.
    Both are fixed once written, so the conversation's prompt prefix stays the same from call to call."""
    local = datetime.fromtimestamp(when, zone or timezone.utc)
    minutes = int(gap // 60)
    if minutes < 2:
        since = "moments"
    elif minutes < 120:
        since = f"{minutes} minutes"
    elif minutes < 48 * 60:
        since = f"{minutes // 60} hours"
    else:
        since = f"{minutes // (24 * 60)} days"
    stamp = local.strftime("%A %d %B %Y, %H:%M") + ("" if zone else " UTC")
    return f"New request on {stamp}, {since} after the message before."
# A stopped run is paused, not over: the next user message resumes it through the orchestrator.
HALTED = ("cancelled", "stopped")
# In SQL over `runs r`: whether the run is one penrose began on its own (briefings/prepare.py), 1 when it is.
BACKGROUND = "json_extract(r.state,'$.background')"
# In SQL over `chats c`: when the chat was last active, as the chat list orders it (api/chats.py `updated`).
ACTIVITY = "MAX(c.created, COALESCE((SELECT MAX(r.updated) FROM runs r WHERE r.chat_id = c.id), 0))"


def uid():
    return uuid.uuid4().hex


def excerpt(text, words, width=220):
    """The part of `text` around the first of `words` (or of its stem: "booked" finds "booking"), trimmed to
    `width` characters."""
    lower = text.lower()
    stems = [form for w in words for form in (w.lower(), w.lower()[:max(4, len(w) - 3)])]
    hit = min((i for i in (lower.find(w) for w in stems) if i >= 0), default=0)
    start = max(0, hit - width // 3)
    piece = text[start:start + width].strip()
    return ("…" if start else "") + piece + ("…" if start + width < len(text) else "")


# --- a run's saved state ---------------------------------------------------------------------------------
# A run is saved in two parts: its state without the steps' turns (`runs.state`), and the turns, one row each
# (`turns`). The turns are most of a long run and only ever grow, so a save writes the new ones and the last
# few (the only ones that still change: an action's turn gets its result when it ends) instead of the whole
# history. `nodes` is a view of the plan (plan.node_views) and is made when a state is read, never saved.

# Turns this close to the end of a step may still change; older ones are final.
TURN_TAIL = 8


def split(state):
    """(the state to keep in `runs.state`, {step id: its turns}). A state without a plan (saved before there was
    one) is kept whole."""
    if "plan" not in state:
        return state, {}
    head = {k: v for k, v in state.items() if k not in ("plan", "nodes")}
    head["plan"], turns = [], {}
    for step in state["plan"]:
        turns[step["id"]] = step.get("turns", [])
        head["plan"].append({k: v for k, v in step.items() if k != "turns"})
    return head, turns


def assemble(db, run_id, text):
    """A run's whole state from its saved head (`runs.state`) and its turns, with the view the window draws."""
    state = json.loads(text)
    if "plan" not in state:
        return state
    if any("turns" not in step for step in state["plan"]):
        saved = defaultdict(list)
        for row in db.execute("SELECT step_id,turn FROM turns WHERE run_id=? ORDER BY step_id,idx", (run_id,)):
            saved[row[0]].append(json.loads(row[1]))
        for step in state["plan"]:
            step.setdefault("turns", saved.get(step["id"], []))
    state["nodes"] = node_views(state)
    return state


def read_state(db, run_id):
    """The run's whole saved state, or None."""
    row = db.execute("SELECT state FROM runs WHERE id=?", (run_id,)).fetchone()
    return assemble(db, run_id, row[0]) if row else None


def run_states(db, chat_id):
    """The chat's runs, whole, the one updated last at the end."""
    rows = db.execute("SELECT id,state FROM runs WHERE chat_id=? ORDER BY updated", (chat_id,)).fetchall()
    return [assemble(db, row[0], row[1]) for row in rows]


# A task that ends forgets the private entries the user gave its chat (Store.add_private).
ENDED = ("completed", "failed", "cancelled")


def forget_private(db, state):
    if state.get("status") in ENDED and state.get("chat_id"):
        db.execute("DELETE FROM private_entries WHERE chat_id=?", (state["chat_id"],))


def put_state(db, state, insert=False):
    """Replace the run's saved state and every turn (a new run when `insert`). For the rare whole-state writes:
    a reply, a stop, a rewind; the worker's saves go through Store.save."""
    head, turns = split(state)
    forget_private(db, state)
    if insert:
        db.execute("INSERT INTO runs VALUES (?,?,?,?,?)",
                   (state["id"], state["chat_id"], state["status"], json.dumps(head), time.time()))
    else:
        db.execute("UPDATE runs SET status=?,state=?,updated=? WHERE id=?",
                   (state["status"], json.dumps(head), time.time(), state["id"]))
    db.execute("DELETE FROM turns WHERE run_id=?", (state["id"],))
    db.executemany("INSERT INTO turns VALUES (?,?,?,?)", [
        (state["id"], step_id, i, json.dumps(turn)) for step_id, items in turns.items() for i, turn in enumerate(items)
    ])


def dump_state(state):
    """The whole state as one JSON text, for a checkpoint."""
    return json.dumps({k: v for k, v in state.items() if k != "nodes"})


def halt(state):
    """Mark the steps that were working as stopped. An action that was started but never reported back
    may have happened, so it becomes uncertain and is never replayed blindly."""
    for step in state.get("plan", []):
        if step["status"] in ACTIVE:
            step["status"] = "stopped"
        for turn in step.get("turns", []):
            if turn.get("action") and turn.get("status") == "started":
                turn["status"] = "uncertain"
    state["nodes"] = node_views(state)


class Connection(sqlite3.Connection):
    """A connection kept for the next use on its thread (Store.connect). Its cursors are closed after each use: an
    unfinished query would otherwise hold its snapshot, and the next use would read the database as it was."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cursors = weakref.WeakSet()

    def cursor(self, *args, **kwargs):
        cursor = super().cursor(*args, **kwargs)
        self.cursors.add(cursor)
        return cursor

    def execute(self, sql, parameters=()):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, parameters):
        return self.cursor().executemany(sql, parameters)

    def executescript(self, script):
        return self.cursor().executescript(script)

    def finish(self):
        for cursor in list(self.cursors):
            cursor.close()
        if self.in_transaction:
            self.rollback()


def upgraded(total):
    """A chat's aggregate usage as it is kept now: chats priced before OpenAI and Claude were (DeepSeek only)
    summed the usage JSON without naming the provider."""
    usage = total.setdefault("usage", {})
    if usage and not set(usage) <= {"deepseek", "openai", "anthropic"}:
        total["usage"] = {"deepseek": usage}
    return total


def caller():
    """Where the store was called from, for the log: the nearest frame outside this file and contextlib."""
    frame = sys._getframe(1)
    while frame and frame.f_code.co_filename in (__file__, contextmanager.__code__.co_filename):
        frame = frame.f_back
    return f"{frame.f_code.co_filename}:{frame.f_lineno} {frame.f_code.co_name}" if frame else "unknown"


class Store:
    def __init__(self, directory=None):
        self.directory = directory or settings.user_dir
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "agent.sqlite3"
        # What this process last wrote of each run's turns: {run id: {step id: [the turn's JSON, or None once it
        # is older than TURN_TAIL]}}, so a save skips what is already there. Forgotten when the run is read.
        self.turns_written = {}
        # One idle connection per thread, reused: opening one costs milliseconds (and on Windows, a file scan).
        self.idle = threading.local()
        # The thread that moves the write-ahead log into the database, and what stops it (checkpoint_in_background).
        self.checkpointer = self.checkpoints_over = None
        # Told the run id after new events are committed: the doorbell (app/bell.py) that wakes the event streams.
        self.on_event = None
        with self.connect() as db:
            # Memories became named, typed notes; the old flat sentences are not carried over.
            if "name" not in {row["name"] for row in db.execute("PRAGMA table_info(memories)")}:
                db.execute("DROP TABLE IF EXISTS memories")
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS chats(id TEXT PRIMARY KEY,title TEXT,created REAL);
                CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY,chat_id TEXT,role TEXT,content TEXT,created REAL);
                CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,chat_id TEXT,status TEXT,state TEXT,updated REAL);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,kind TEXT,payload TEXT,created REAL);
                CREATE INDEX IF NOT EXISTS events_run ON events(run_id,id);
                CREATE TABLE IF NOT EXISTS ui_calls(id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,node_id TEXT,created REAL,seconds REAL,request TEXT,response TEXT,error TEXT);
                CREATE INDEX IF NOT EXISTS ui_calls_run ON ui_calls(run_id,id);
                CREATE TABLE IF NOT EXISTS images(id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,node_id TEXT,created REAL,jpeg BLOB);
                CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,run_id TEXT,status TEXT,owner TEXT,heartbeat REAL);
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_job ON jobs(run_id) WHERE status IN ('queued','running');
                CREATE TABLE IF NOT EXISTS memories(id TEXT PRIMARY KEY,name TEXT UNIQUE,type TEXT,description TEXT,content TEXT,app TEXT,source TEXT,chat_id TEXT,created REAL,updated REAL,expires TEXT DEFAULT '');
                CREATE TABLE IF NOT EXISTS memory_scans(chat_id TEXT PRIMARY KEY,scanned REAL);
                CREATE TABLE IF NOT EXISTS chat_summaries(chat_id TEXT PRIMARY KEY,summary TEXT,covers_until REAL,folded INTEGER,updated REAL);
                CREATE TABLE IF NOT EXISTS leases(slot TEXT PRIMARY KEY,owner TEXT UNIQUE,created REAL);
                CREATE TABLE IF NOT EXISTS secrets(run_id TEXT,node_id TEXT,value TEXT,PRIMARY KEY(run_id,node_id));
                CREATE TABLE IF NOT EXISTS private_entries(chat_id TEXT,n INTEGER,label TEXT,value TEXT,created REAL,PRIMARY KEY(chat_id,n));
                CREATE TABLE IF NOT EXISTS workers(id TEXT PRIMARY KEY,heartbeat REAL);
                CREATE TABLE IF NOT EXISTS checkpoints(message_id TEXT PRIMARY KEY,run_id TEXT,state TEXT,created REAL);
                CREATE INDEX IF NOT EXISTS checkpoints_run ON checkpoints(run_id);
                CREATE TABLE IF NOT EXISTS profile(key TEXT PRIMARY KEY,value TEXT);
                CREATE TABLE IF NOT EXISTS inbox(id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,chat_id TEXT,mode TEXT,content TEXT,provider TEXT,message_id TEXT,created REAL);
                CREATE INDEX IF NOT EXISTS inbox_run ON inbox(run_id,id);
                CREATE TABLE IF NOT EXISTS usage(id INTEGER PRIMARY KEY AUTOINCREMENT,chat_id TEXT,run_id TEXT,call_id TEXT,stage TEXT,provider TEXT,model TEXT,created REAL,peak INTEGER,credits REAL,usage TEXT);
                CREATE INDEX IF NOT EXISTS usage_chat ON usage(chat_id,id);
                CREATE TABLE IF NOT EXISTS chat_usage(chat_id TEXT PRIMARY KEY,usage TEXT);
                CREATE TABLE IF NOT EXISTS turns(run_id TEXT,step_id TEXT,idx INTEGER,turn TEXT,PRIMARY KEY(run_id,step_id,idx));
                CREATE TABLE IF NOT EXISTS attachments(id INTEGER PRIMARY KEY AUTOINCREMENT,chat_id TEXT,name TEXT,mime TEXT,kind TEXT,size INTEGER,purpose TEXT,path TEXT,phone_path TEXT,w INTEGER DEFAULT 0,h INTEGER DEFAULT 0,text TEXT,note TEXT,created REAL,done INTEGER DEFAULT 0,sent INTEGER DEFAULT 0);
                CREATE INDEX IF NOT EXISTS attachments_chat ON attachments(chat_id);
                CREATE TABLE IF NOT EXISTS desk_log(id INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT,payload TEXT,created REAL,announced INTEGER DEFAULT 1);
                CREATE TABLE IF NOT EXISTS categories(id TEXT PRIMARY KEY,name TEXT,glyph TEXT,hue TEXT,about TEXT,position INTEGER,created REAL);
                CREATE INDEX IF NOT EXISTS images_run ON images(run_id);
                CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
                CREATE INDEX IF NOT EXISTS runs_chat ON runs(chat_id,updated,status);
                CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id,created);
            """)
            db.execute("BEGIN IMMEDIATE")
            if "source" not in {row["name"] for row in db.execute("PRAGMA table_info(messages)")}:
                db.execute("ALTER TABLE messages ADD COLUMN source TEXT")
            # The reasoning behind an orchestrator or gate reply, shown collapsed above it.
            if "thinking" not in {row["name"] for row in db.execute("PRAGMA table_info(messages)")}:
                db.execute("ALTER TABLE messages ADD COLUMN thinking TEXT")
            # What Relay says aloud for a reply when the user is on voice (api/voice.py).
            if "spoken" not in {row["name"] for row in db.execute("PRAGMA table_info(messages)")}:
                db.execute("ALTER TABLE messages ADD COLUMN spoken TEXT")
            # The files a message carries (attachments table), as a JSON list of ids; None for most messages.
            for table in ("messages", "inbox"):
                if "attachments" not in {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN attachments TEXT")
            # A file is `sent` once a message carries it (attachments.py); tables made before it lack the column.
            if "sent" not in {row["name"] for row in db.execute("PRAGMA table_info(attachments)")}:
                db.execute("ALTER TABLE attachments ADD COLUMN sent INTEGER DEFAULT 0")
            # The agent and subagent models a waiting message was sent with (agents/catalog.py).
            if "models" not in {row["name"] for row in db.execute("PRAGMA table_info(inbox)")}:
                db.execute("ALTER TABLE inbox ADD COLUMN models TEXT")
            # A memory with a validity (a trip, a stay) stops being recalled after its date.
            if "expires" not in {row["name"] for row in db.execute("PRAGMA table_info(memories)")}:
                db.execute("ALTER TABLE memories ADD COLUMN expires TEXT DEFAULT ''")
            # The package IDs a lease is limited to (gateway/scope.py); NULL: any app.
            if "apps" not in {row["name"] for row in db.execute("PRAGMA table_info(leases)")}:
                db.execute("ALTER TABLE leases ADD COLUMN apps TEXT")
            # Pictures a phone agent clipped for the user's answer, beside the screenshots models were shown.
            if "kind" not in {row["name"] for row in db.execute("PRAGMA table_info(images)")}:
                db.execute("ALTER TABLE images ADD COLUMN kind TEXT DEFAULT 'shown'")
                db.execute("ALTER TABLE images ADD COLUMN caption TEXT DEFAULT ''")
                db.execute("ALTER TABLE images ADD COLUMN place TEXT DEFAULT ''")
                db.execute("ALTER TABLE images ADD COLUMN w INTEGER DEFAULT 0")
                db.execute("ALTER TABLE images ADD COLUMN h INTEGER DEFAULT 0")
            # The category a chat is filed under (app/categories.py), who filed it ('agent' or 'user'), and when the
            # sorter last decided or looked at it (runtime/sorting.py; NULL: never).
            have = {row["name"] for row in db.execute("PRAGMA table_info(chats)")}
            for column in ("category TEXT", "category_by TEXT", "category_at REAL"):
                if column.split()[0] not in have:
                    db.execute(f"ALTER TABLE chats ADD COLUMN {column}")
            # When the user last had the chat open (api/chats.py `seen`): what penrose wrote in it after that is
            # unread. Added with every chat already there counted as read.
            if "seen" not in have:
                db.execute("ALTER TABLE chats ADD COLUMN seen REAL")
                db.execute("UPDATE chats SET seen=?", (time.time(),))
            # Who made a category: the starter set, the sorter or the user (app/categories.py). Added once the sorter
            # could make categories and move what it had filed: the starters already given are marked as such, and
            # every chat it filed before is looked at again on its next pass.
            if "made_by" not in {row["name"] for row in db.execute("PRAGMA table_info(categories)")}:
                db.execute("ALTER TABLE categories ADD COLUMN made_by TEXT")
                starters = [starter[0] for starter in categories.STARTERS]
                db.execute(f"UPDATE categories SET made_by=? WHERE made_by IS NULL AND id IN ({','.join('?' for _ in starters)})",
                           (categories.STARTER, *starters))
                db.execute("UPDATE chats SET category_at=NULL WHERE category_by='agent'")
            categories.seed(db)
            db.commit()
            self.index_messages(db)
            from .notifications import (
                schema as notification_schema,  # the notification log, and the chats' apps
            )

            notification_schema(db)

    @staticmethod
    def index_messages(db):
        """A full-text index of the messages, kept by triggers, so earlier conversations can be searched
        (`search_history`). Words are indexed by their stem (porter), so "booked" finds "booking" and "hotels"
        finds "hotel". Messages from before the index, or an index from before stems, are indexed once. Without
        FTS5 there is no index and the search falls back to LIKE."""
        try:
            old = db.execute("SELECT sql FROM sqlite_master WHERE name='messages_fts'").fetchone()
            fresh = not old or "porter" not in (old[0] or "")
            if old and fresh:
                db.execute("DROP TABLE messages_fts")
            db.executescript("""
                CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(content, content='messages', content_rowid='rowid',
                  tokenize='porter unicode61 remove_diacritics 2');
                CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
                  INSERT INTO messages_fts(rowid, content) VALUES (new.rowid, new.content);
                END;
                CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
                  INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.rowid, old.content);
                END;
            """)
            if fresh and db.execute("SELECT 1 FROM messages LIMIT 1").fetchone():
                db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('rebuild')")
        except sqlite3.OperationalError:
            pass

    @contextmanager
    def connect(self):
        """A connection for one transaction: this thread's idle one, or a new one when it is in use (a nested
        connect). Committed at the end, rolled back on an error."""
        db, self.idle.db = getattr(self.idle, "db", None), None
        if db is None:
            db = sqlite3.connect(self.path, timeout=15, factory=Connection)
            db.row_factory = sqlite3.Row
            # With WAL, NORMAL syncs at checkpoints rather than at every commit: an app crash loses nothing, a power
            # cut at most the last writes.
            db.execute("PRAGMA synchronous=NORMAL")
            # A deleted row (a private entry, a one-time secret) is overwritten wherever that costs no extra
            # write, not left readable in the file's freed space.
            db.execute("PRAGMA secure_delete=FAST")
            db.execute(f"PRAGMA journal_size_limit={WAL_BYTES}")
            if self.checkpointer:
                db.execute("PRAGMA wal_autocheckpoint=0")
        began = time.monotonic()
        try:
            with db:
                yield db
        finally:
            db.finish()
            if getattr(self.idle, "db", None) is None:
                self.idle.db = db
            else:
                db.close()
            if (took := time.monotonic() - began) >= SLOW_SECONDS:
                # With the time (the services' logs carry none), to match a slow spell with what else ran then.
                log.warning("%s A database transaction took %.1f s (%s)", datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            took, caller())

    def close(self):
        """Close this thread's idle connection."""
        if db := getattr(self.idle, "db", None):
            self.idle.db = None
            db.close()

    def checkpoint_in_background(self):
        """For a service that calls the store from its event loop (the worker, the API). SQLite moves the
        write-ahead log into the database at the end of whichever commit fills it, with two disk syncs: tens of
        milliseconds on a quiet disk and seconds on a busy one, during which the service did nothing else. From
        here on a thread of this store's does that instead, and never holds a writer back (a passive checkpoint).
        Call it before the service's first transaction on a thread it keeps; stop_checkpoints ends it."""
        if self.checkpointer:
            return
        self.checkpoints_over = threading.Event()
        self.checkpointer = threading.Thread(target=self.checkpoints, args=(self.checkpoints_over,), daemon=True,
                                             name="store-checkpoints")
        self.close()  # this thread's idle connection still checkpoints on its own commits: the next one will not
        self.checkpointer.start()

    def stop_checkpoints(self):
        if self.checkpointer:
            self.checkpoints_over.set()
            self.checkpointer.join(timeout=20)
            self.checkpointer = None
            self.close()

    def checkpoints(self, over):
        wal = self.path.with_name(self.path.name + "-wal")
        db = None
        while not over.wait(CHECKPOINT_SECONDS):
            try:
                if wal.stat().st_size <= WAL_BYTES:
                    continue
                db = db or sqlite3.connect(self.path, timeout=15)
                db.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
            except (OSError, sqlite3.Error) as error:  # no log yet, or a busy file: the next look tries again
                if not isinstance(error, FileNotFoundError):
                    log.warning("Could not checkpoint %s: %s", self.path.name, error)
        if db:
            db.close()

    def rows(self, sql, args=()):
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql, args).fetchall()]

    def execute(self, sql, args=()):
        with self.connect() as db:
            db.execute(sql, args)

    def message(self, chat_id, role, content, source=None, message_id=None, thinking=None, spoken=None, attachments=None):
        """`attachments`: the ids of the chat's files the message carries (app/attachments.py), e.g. a call's
        recording; the message comes back with them as the window reads them."""
        message = {
            "id": message_id or uid(),
            "role": role,
            "content": content,
            "created": time.time(),
            "source": source,
            "thinking": thinking or None,
            "spoken": spoken or None,
        }
        self.execute(
            "INSERT INTO messages(id,chat_id,role,content,created,source,thinking,spoken,attachments) VALUES (?,?,?,?,?,?,?,?,?)",
            (message["id"], chat_id, role, content, message["created"], source, message["thinking"], message["spoken"],
             json.dumps(list(attachments)) if attachments else None),
        )
        if attachments:
            from . import attachments as files

            message["attachments"] = files.views(self, list(attachments))
        return message

    def conversation(self, chat_id, limit=30, before=None):
        """The user's messages and Relay's public replies, oldest first."""
        return self.rows(
            f"SELECT role,content FROM (SELECT role,content,created FROM messages WHERE chat_id=? AND created<=? AND {PUBLIC} "
            "ORDER BY created DESC LIMIT ?) ORDER BY created",
            (chat_id, before if before is not None else float("inf"), *PUBLIC_SOURCES, limit),
        )

    def last_reply(self, chat_id):
        """Relay's latest public reply in the chat ({content, created}), or None."""
        rows = self.rows(
            f"SELECT content,created FROM messages WHERE chat_id=? AND role='assistant' AND {PUBLIC} ORDER BY created DESC LIMIT 1",
            (chat_id, *PUBLIC_SOURCES),
        )
        return rows[0] if rows else None

    def public_messages(self, chat_id, after=0.0):
        """The user's messages and Relay's public replies written after `after`, oldest first, with their times."""
        return self.rows(
            f"SELECT role,content,created,attachments FROM messages WHERE chat_id=? AND created>? AND {PUBLIC} ORDER BY created",
            (chat_id, after, *PUBLIC_SOURCES),
        )

    # --- the conversation as the agents read it: a summary of its older part, the rest word for word ----

    def summary(self, chat_id):
        """The chat's summary row ({summary, covers_until, folded, updated}), or None. `covers_until` is the
        time of the last message it stands in for (runtime/compaction.py writes it)."""
        rows = self.rows("SELECT * FROM chat_summaries WHERE chat_id=?", (chat_id,))
        return rows[0] if rows else None

    def save_summary(self, chat_id, summary, covers_until, folded):
        self.execute("INSERT OR REPLACE INTO chat_summaries VALUES (?,?,?,?,?)", (chat_id, summary, covers_until, folded, time.time()))

    def conversation_context(self, chat_id):
        """What an agent that talks to the user reads of the chat: `conversation`, the messages since the summary
        (every one, word for word), and `conversation_summary` when older messages were folded into one. The
        messages are capped so a chat whose compaction keeps failing still fits a prompt. A notification passed
        to the chat is an entry of its own role, with when it came (`at`)."""
        summary = self.summary(chat_id)
        messages = self.public_messages(chat_id, summary["covers_until"] if summary else 0.0)[-CONVERSATION_CAP:]
        previous = summary["covers_until"] if summary else None
        if messages and previous is None:
            earlier = self.rows(
                f"SELECT MAX(created) AS t FROM messages WHERE chat_id=? AND created<? AND {PUBLIC}",
                (chat_id, messages[0]["created"], *PUBLIC_SOURCES),
            )
            previous = earlier[0]["t"] if earlier else None
        starts = {
            row["t"] for row in self.rows("SELECT json_extract(state,'$.created') AS t FROM runs WHERE chat_id=?", (chat_id,))
            if row["t"] is not None
        }
        zone, conversation = self.zone(), []
        for m in messages:
            if m["role"] == "user" and previous is not None and (
                m["created"] - previous >= REQUEST_GAP or any(previous < t <= m["created"] for t in starts)
            ):
                conversation.append({"role": "break", "content": request_break(m["created"], m["created"] - previous, zone)})
            if m["role"] == NOTIFICATION:
                at = datetime.fromtimestamp(m["created"], zone or timezone.utc).strftime("%A %d %B %Y, %H:%M")
                conversation.append({"role": m["role"], "at": at + ("" if zone else " UTC"), "content": m["content"]})
                continue  # not part of the user's and penrose's exchange: the next request's gap is counted without it
            entry = {"role": m["role"], "content": m["content"]}
            if m.get("attachments"):  # the files a message carried, by the names the agents are told them by
                entry["attachments"] = attachments.brief(self, m["attachments"])
            conversation.append(entry)
            previous = m["created"]
        context = {"conversation": conversation}
        if summary:
            context["conversation_summary"] = summary["summary"]
        return context

    def chat_read(self, chat_id):
        """Another conversation, read whole as its own agent reads it (conversation_context): {chat_id, title, date,
        category?, conversation_summary?, conversation}, `date` being the day of its last message where the user is,
        or None when there is no such chat. What `look_up`'s `chats` brings: a search finds a conversation by an
        excerpt or two, and a record kept over many messages (a running log, a list) or what exactly was settled
        there is only in the whole of it."""
        rows = self.rows(
            f"SELECT c.id,c.title,g.name AS category,(SELECT MAX(created) FROM messages m WHERE m.chat_id=c.id AND {public('m.')}) "
            "AS last FROM chats c LEFT JOIN categories g ON g.id=c.category WHERE c.id=?", (*PUBLIC_SOURCES, chat_id))
        if not rows:
            return None
        chat = rows[0]
        return {"chat_id": chat["id"], "title": chat["title"] or "",
                "date": self.local_day(chat["last"], self.zone()) if chat["last"] else "",
                **({"category": chat["category"]} if chat["category"] else {}), **self.conversation_context(chat_id)}

    # --- earlier conversations: what `recall` and `look_up` search ----------------------------------------

    def zone(self):
        """The user's time zone, or None when it is unknown or this Python has no time zone data (UTC then: callers
        say so). Unknown is None, not UTC: with tzdata installed, UTC would pass for a zone the user has."""
        if not (name := self.user_locale().get("timezone")):
            return None
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo(name)
        except Exception:
            return None

    def local_day(self, timestamp, zone=None):
        """The ISO day of `timestamp` where the user is."""
        return datetime.fromtimestamp(timestamp, zone or timezone.utc).date().isoformat()

    def day_bounds(self, first=None, last=None):
        """(start, end) timestamps of the days `first` to `last` (ISO, both included) where the user is; either
        may be None for open. Without the user's time zone, UTC widened by half a day each way, so a day is
        never cut short."""
        zone = self.zone()
        pad = 0 if zone else 12 * 3600

        def start(day):
            return datetime.combine(date.fromisoformat(day), datetime.min.time(), zone or timezone.utc).timestamp()

        return (
            start(first) - pad if first else None,
            start((date.fromisoformat(last) + timedelta(days=1)).isoformat()) + pad if last else None,
        )

    def search_history(self, query, limit=8, exclude_chat=None, after=None, before=None, coverage=COVERAGE, excerpts=2,
                       category=None):
        """Earlier conversations that speak of `query` (a string, or several wordings of the same thing): the
        user's messages and Relay's public replies, by conversation, best first, as
        [{chat_id, title, date, matches: [{role, date, excerpt}]}] (the `excerpts` best matches of each), with the
        `category` a conversation is filed under when it is. Words
        match by their stem; a conversation is found when it holds enough of one wording (`coverage`, see
        covering). `after` / `before` (timestamps) keep it to a stretch of time, and `category` (a category's id)
        to the chats filed under it. The conversation the agent is in
        (`exclude_chat`) is left out: the agent reads that one anyway. `coverage`: the share of one wording's word
        weight a conversation must hold (1: every word of it)."""
        queries = [query] if isinstance(query, str) else list(query)
        wordings = [search_words(q) for q in queries]
        words = list(dict.fromkeys(w for ws in wordings for w in ws))[:24]
        if not words:
            return []
        try:
            self.rows("SELECT 1 FROM messages_fts LIMIT 0")
            fts = True
        except sqlite3.OperationalError:  # no FTS5: plain substring matches, newest first
            fts = False
        lo, hi = after or 0, before if before is not None else float("inf")
        kept = self.covering([[w for w in ws if w in words] for ws in wordings], words, exclude_chat, lo, hi, fts, coverage)
        filed = self.filed_under()
        if category:  # after the weighing, which counts every conversation: how rare a word is does not depend on it
            kept = [chat for chat in kept if filed.get(chat, (None,))[0] == category]
        # Each conversation's own best messages: taken from one list of matching messages, a long conversation
        # filled it and the others that had passed were never listed.
        if fts:
            best = ("SELECT c.title,m.role,m.content,m.created FROM messages_fts JOIN messages m ON m.rowid=messages_fts.rowid "
                    f"JOIN chats c ON c.id=m.chat_id WHERE {public('m.')} AND m.chat_id=? AND m.created>=? AND m.created<? "
                    "AND messages_fts MATCH ? ORDER BY bm25(messages_fts) LIMIT ?")
            match = (" OR ".join(f'"{w}"' for w in words),)
        else:
            best = ("SELECT c.title,m.role,m.content,m.created FROM messages m JOIN chats c ON c.id=m.chat_id "
                    f"WHERE {public('m.')} AND m.chat_id=? AND m.created>=? AND m.created<? AND ("
                    + " OR ".join("m.content LIKE ?" for _ in words) + ") ORDER BY m.created DESC LIMIT ?")
            match = tuple(f"%{w}%" for w in words)
        zone, found = self.zone(), []
        for chat_id in kept[:limit]:
            rows = self.rows(best, (*PUBLIC_SOURCES, chat_id, lo, hi, *match, excerpts))
            if not rows:
                continue
            # The best-matching conversation is most likely the one meant: it is quoted at three times the
            # length, so a reply of several lines is read whole and not finished from imagination.
            width = 220 if found else 660
            found.append({
                "chat_id": chat_id, "title": rows[0]["title"], "date": self.local_day(rows[0]["created"], zone),
                **({"category": filed[chat_id][1]} if chat_id in filed else {}),
                "matches": [{"role": row["role"], "date": self.local_day(row["created"], zone),
                             "excerpt": excerpt(row["content"], words, width=width)} for row in rows],
            })
        return found

    def filed_under(self):
        """{chat id: (its category's id, the category's name)} for every chat filed under one."""
        return {row["id"]: (row["category"], row["name"]) for row in self.rows(
            "SELECT c.id,c.category,g.name FROM chats c JOIN categories g ON g.id=c.category")}

    def covering(self, wordings, words, exclude_chat, lo, hi, fts, coverage=COVERAGE):
        """The conversations that hold at least `coverage` of one wording's weight, best first.

        A word weighs by how few conversations have it (the IDF of BM25, counted by conversation, over every
        conversation there is but the one left out: that one holds the request the search is made for, and
        counted, it made each word of the request look more common than it is). By message it was wrong: a message is a line or two, so every word is in few of
        them and "did" weighed more than "order". A word no conversation has weighs as much as a word one
        conversation has, and no conversation holds it: left out, a search for a product nobody had spoken of
        yet ("Makita DF012 price") was a search for its common words ("price") and found every conversation that
        had those. Any single word matching is not enough: "temperature in New York now" must not find chats
        that only say "new".

        The order is by the weight of all the search's words a conversation holds, a word counting for more
        the more of the conversation's messages (in the stretch of time) have it."""
        join = ("messages_fts JOIN messages m ON m.rowid=messages_fts.rowid" if fts else "messages m") + " JOIN chats c ON c.id=m.chat_id"
        test = "messages_fts MATCH ?" if fts else "m.content LIKE ?"
        found = (lambda w: f'"{w}"') if fts else (lambda w: f"%{w}%")
        total = self.rows(
            f"SELECT count(DISTINCT m.chat_id) AS n FROM messages m JOIN chats c ON c.id=m.chat_id WHERE {public('m.')} "
            "AND m.chat_id IS NOT ?", (*PUBLIC_SOURCES, exclude_chat),
        )[0]["n"]
        weight, holders = {}, {}
        for w in words:
            rows = self.rows(
                f"SELECT m.chat_id, SUM(m.created>=? AND m.created<?) AS n FROM {join} WHERE {public('m.')} AND m.chat_id IS NOT ? "
                f"AND {test} GROUP BY m.chat_id",
                (lo, hi, *PUBLIC_SOURCES, exclude_chat, found(w)),
            )
            n = max(len(rows), 1)
            weight[w] = math.log(1 + (total - n + 0.5) / (n + 0.5))  # never 0, as Lucene counts it
            holders[w] = {r["chat_id"]: r["n"] for r in rows if r["n"]}
        passed = set()
        for ws in wordings:
            whole = sum(weight[w] for w in ws)
            for chat in set().union(*(holders[w] for w in ws)):
                if sum(weight[w] for w in ws if chat in holders[w]) >= coverage * whole - 1e-9:
                    passed.add(chat)

        def held(chat):
            return sum(weight[w] * n / (n + 1) for w in words if (n := holders[w].get(chat)))

        return sorted(passed, key=lambda chat: (-held(chat), chat))

    def conversations_with(self, words, exclude_chat=None):
        """({word: how many conversations have it}, how many conversations there are), the one left out not
        counted. Words match by their stem. Needs the search index (sqlite3.OperationalError without FTS5)."""
        total = self.rows(
            f"SELECT count(DISTINCT m.chat_id) AS n FROM messages m JOIN chats c ON c.id=m.chat_id WHERE {public('m.')} "
            "AND m.chat_id IS NOT ?", (*PUBLIC_SOURCES, exclude_chat),
        )[0]["n"]
        have = {}
        for w in words:
            have[w] = self.rows(
                "SELECT count(DISTINCT m.chat_id) AS n FROM messages_fts JOIN messages m ON m.rowid=messages_fts.rowid "
                f"JOIN chats c ON c.id=m.chat_id WHERE {public('m.')} AND m.chat_id IS NOT ? AND messages_fts MATCH ?",
                (*PUBLIC_SOURCES, exclude_chat, f'"{w}"'),
            )[0]["n"]
        return have, total

    def conversations_between(self, after=None, before=None, limit=12, exclude_chat=None, category=None):
        """The conversations active in a stretch of time (timestamps; None for open), newest first, as
        [{chat_id, title, date, category?, summary | matches}]: the chat's summary when it has one, else its first
        request and its last reply in that time. What "what did I do last week" is answered from. `category` (a
        category's id): only the chats filed under it ("what did I order this month")."""
        lo, hi = after or 0, before if before is not None else float("inf")
        chats = self.rows(
            f"SELECT m.chat_id,c.title,g.name AS category,MAX(m.created) AS last FROM messages m JOIN chats c ON c.id=m.chat_id "
            f"LEFT JOIN categories g ON g.id=c.category WHERE {public('m.')} "
            "AND m.chat_id IS NOT ? AND m.created>=? AND m.created<? AND (? IS NULL OR c.category=?) "
            "GROUP BY m.chat_id ORDER BY last DESC LIMIT ?",
            (*PUBLIC_SOURCES, exclude_chat, lo, hi, category, category, limit),
        )
        zone, found = self.zone(), []
        for chat in chats:
            entry = {"chat_id": chat["chat_id"], "title": chat["title"], "date": self.local_day(chat["last"], zone),
                     **({"category": chat["category"]} if chat["category"] else {})}
            if (summary := self.summary(chat["chat_id"])) and summary["summary"]:
                entry["summary"] = summary["summary"][:800]
            else:
                said = self.rows(
                    f"SELECT role,content,created FROM messages WHERE chat_id=? AND {PUBLIC} AND created>=? AND created<? ORDER BY created",
                    (chat["chat_id"], *PUBLIC_SOURCES, lo, hi),
                )
                ends = [m for m in said if m["role"] == "user"][:1] + [m for m in said if m["role"] == "assistant"][-1:]
                entry["matches"] = [
                    {"role": m["role"], "date": self.local_day(m["created"], zone), "excerpt": m["content"][:300]} for m in ends
                ]
            found.append(entry)
        return found

    # --- memory: one named note per fact (runtime.memory decides what is kept and who reads it) ------

    def memories(self):
        """Every memory, most recently updated first."""
        return self.rows("SELECT * FROM memories ORDER BY updated DESC")

    def save_memory(self, name, type, description, content, app="", source="user", chat_id=None, expires=""):
        """Create the memory `name`, or replace what it says. Returns the saved row."""
        now = time.time()
        with self.connect() as db:
            db.execute(
                "INSERT INTO memories(id,name,type,description,content,app,source,chat_id,created,updated,expires) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET type=excluded.type,"
                "description=excluded.description,content=excluded.content,app=excluded.app,"
                "source=excluded.source,chat_id=excluded.chat_id,updated=excluded.updated,expires=excluded.expires",
                (uid(), name, type, description, content, app or "", source, chat_id, now, now, expires or ""),
            )
            return dict(db.execute("SELECT * FROM memories WHERE name=?", (name,)).fetchone())

    def update_memory(self, memory_id, content, description=None, expires=None):
        """What the user edited in the panel: the memory's words, kept under its name. Returns the row, or None."""
        with self.connect() as db:
            row = db.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
            if not row:
                return None
            db.execute(
                "UPDATE memories SET content=?,description=?,expires=?,updated=? WHERE id=?",
                (content, description if description is not None else row["description"],
                 expires if expires is not None else (row["expires"] or ""), time.time(), memory_id),
            )
            return dict(db.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone())

    def forget_memory(self, name):
        """Delete the memory `name`. Returns the deleted row, or None."""
        with self.connect() as db:
            row = db.execute("SELECT * FROM memories WHERE name=?", (name,)).fetchone()
            db.execute("DELETE FROM memories WHERE name=?", (name,))
            return dict(row) if row else None

    def event(self, run_id, kind, payload):
        self.execute(
            "INSERT INTO events(run_id,kind,payload,created) VALUES (?,?,?,?)",
            (run_id, kind, json.dumps(payload), time.time()),
        )
        self.ring(run_id)

    def ring(self, run_id):
        if self.on_event:
            self.on_event(run_id)

    def changed(self):
        """Something the window lists changed without an event of a run (a briefing was sorted): whoever follows
        the store's writes hears, as after an event, and reads its lists again."""
        self.ring("")

    def record_usage(self, chat_id, run_id, call_id, stage, provider, model, usage, created, credits, peak):
        """One model request's usage, kept with its cost in credits (None: no known price), and added to the
        chat's aggregate: {"requests", "credits", "peak_requests", "tokens": the same terms for every provider,
        summed, "usage": {provider: every field of its usage JSON summed}}. Kept when a rewind drops the run: the
        request was paid for. Returns the request's row."""
        row = {"chat_id": chat_id, "run_id": run_id, "call_id": call_id, "stage": stage, "provider": provider,
               "model": model, "created": created, "peak": bool(peak), "credits": credits, "usage": usage,
               "tokens": tokens(provider, usage)}
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO usage(chat_id,run_id,call_id,stage,provider,model,created,peak,credits,usage) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (chat_id, run_id, call_id, stage, provider, model, created, int(bool(peak)), credits, json.dumps(usage)),
            )
            found = db.execute("SELECT usage FROM chat_usage WHERE chat_id=?", (chat_id,)).fetchone()
            total = upgraded(json.loads(found["usage"]) if found and found["usage"] else {})
            total["requests"] = total.get("requests", 0) + 1
            total["peak_requests"] = total.get("peak_requests", 0) + bool(peak)
            total["credits"] = total.get("credits", 0) + (credits or 0)
            total["tokens"] = add_up(total.get("tokens", {}), row["tokens"])
            total["usage"].setdefault(provider, {})
            add_up(total["usage"][provider], usage)
            db.execute("INSERT OR REPLACE INTO chat_usage VALUES (?,?)", (chat_id, json.dumps(total)))
        return row

    def chat_usage(self, chat_id, last=-1):
        """(the chat's aggregate usage, its requests oldest first). `last`: only that many of the newest ones."""
        found = self.rows("SELECT usage FROM chat_usage WHERE chat_id=?", (chat_id,))
        total = upgraded(json.loads(found[0]["usage"])) if found and found[0]["usage"] else None
        requests = self.rows(
            "SELECT id,run_id,call_id,stage,provider,model,created,peak,credits,usage FROM usage WHERE chat_id=? "
            "ORDER BY id DESC LIMIT ?",
            (chat_id, last),
        )[::-1]
        for r in requests:
            r["peak"], r["usage"] = bool(r["peak"]), json.loads(r["usage"] or "{}")
            r["tokens"] = tokens(r["provider"], r["usage"])
        return total, requests

    def image(self, run_id, node_id, jpeg, kind="shown", caption="", place="", size=None):
        """Keep a picture of the run: a screenshot a model was shown (kind "shown", so the trace can show it too),
        or one a phone agent clipped for the user's answer (kind "clip", with its caption and where it was taken)."""
        w, h = size or (0, 0)
        with self.connect() as db:
            return db.execute(
                "INSERT INTO images(run_id,node_id,created,jpeg,kind,caption,place,w,h) VALUES (?,?,?,?,?,?,?,?,?)",
                (run_id, node_id, time.time(), jpeg, kind, caption, place, w, h),
            ).lastrowid

    def save(self, state, whole=True, event=None):
        """The worker's save of a working run; never over a stop or a discard (the API wrote those). New and
        recent turns always; the rest of the state only when `whole`. `event` ((kind, payload)) is recorded in
        the same transaction."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            head, turns = split(state)
            if whole:
                saved = db.execute(
                    "UPDATE runs SET status=?,state=?,updated=? WHERE id=? AND status NOT IN (?,?)",
                    (state["status"], json.dumps(head), time.time(), state["id"], *HALTED),
                ).rowcount
            else:
                saved = db.execute(
                    "UPDATE runs SET updated=? WHERE id=? AND status NOT IN (?,?)", (time.time(), state["id"], *HALTED)
                ).rowcount
            if saved and "plan" in state:
                self.save_turns(db, state["id"], turns)
            if saved and whole:
                forget_private(db, state)
            if event:
                db.execute("INSERT INTO events(run_id,kind,payload,created) VALUES (?,?,?,?)",
                           (state["id"], event[0], json.dumps(event[1]), time.time()))
        if event:
            self.ring(state["id"])

    def save_turns(self, db, run_id, turns):
        """Write the turns that are new or may have changed since this process last wrote them."""
        known = self.turns_written.get(run_id)
        if known is None:
            known = self.turns_written[run_id] = {
                step_id: [None] * count for step_id, count in db.execute(
                    "SELECT step_id,COUNT(*) FROM turns WHERE run_id=? GROUP BY step_id", (run_id,))
            }
        for step_id in [s for s in known if s not in turns]:  # a step the plan no longer has
            db.execute("DELETE FROM turns WHERE run_id=? AND step_id=?", (run_id, step_id))
            del known[step_id]
        for step_id, items in turns.items():
            have = known.get(step_id, [])
            if len(items) < len(have):  # the step was started over
                db.execute("DELETE FROM turns WHERE run_id=? AND step_id=? AND idx>=?", (run_id, step_id, len(items)))
                have = have[:len(items)]
            start = max(0, len(have) - TURN_TAIL)
            texts = [json.dumps(turn) for turn in items[start:]]
            db.executemany("INSERT OR REPLACE INTO turns VALUES (?,?,?,?)", [
                (run_id, step_id, i, text) for i, text in enumerate(texts, start)
                if i >= len(have) or have[i] != text
            ])
            final = max(0, len(items) - TURN_TAIL)
            known[step_id] = [None] * final + texts[final - start:]

    def status(self, run_id):
        """The run's status, or None: what the worker checks often, without reading the whole state."""
        rows = self.rows("SELECT status FROM runs WHERE id=?", (run_id,))
        return rows[0]["status"] if rows else None

    def set_run_field(self, run_id, key, value):
        """Change one field of a run's saved state, leaving the rest as it is now."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state FROM runs WHERE id=?", (run_id,)).fetchone()
            if row:
                head = json.loads(row["state"])
                head[key] = value
                db.execute("UPDATE runs SET state=? WHERE id=?", (json.dumps(head), run_id))

    def load(self, run_id):
        """The run's whole saved state, or None. What this process wrote of its turns is checked again."""
        self.turns_written.pop(run_id, None)
        with self.connect() as db:
            return read_state(db, run_id)

    def enqueue(self, run_id, db):
        db.execute("INSERT INTO jobs VALUES (?,?,'queued',NULL,?)", (uid(), run_id, time.time()))

    def take_messages(self, run_id, mode="steer"):
        """The run's waiting messages of `mode`, oldest first, taken out of the inbox (app.delivery)."""
        from .delivery import take

        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return take(db, run_id, mode)

    def has_messages(self, run_id, mode="steer"):
        """Whether the run has waiting messages of `mode`, without taking them."""
        with self.connect() as db:
            return db.execute("SELECT 1 FROM inbox WHERE run_id=? AND mode=? LIMIT 1", (run_id, mode)).fetchone() is not None

    def settle(self, run_id):
        """After the run's job: what it did not read goes out as the next message (app.delivery.settle)."""
        from .delivery import settle

        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return settle(db, run_id)

    def queued(self):
        """Whether a job waits: a read, so an idle worker can ask often without taking the write lock."""
        return bool(self.rows("SELECT 1 FROM jobs WHERE status='queued' LIMIT 1"))

    def users_waiting(self):
        """Whether a job of the user's own waits (not one penrose began on its own): a background run then pauses."""
        return bool(self.rows(
            f"SELECT 1 FROM jobs j LEFT JOIN runs r ON r.id=j.run_id WHERE j.status='queued' AND {BACKGROUND} IS NOT 1 LIMIT 1"))

    def background(self, run_id):
        """Whether the run is one penrose began on its own and that gives way to the user's (briefings/prepare.py)."""
        return bool(self.rows(f"SELECT 1 FROM runs r WHERE r.id=? AND {BACKGROUND} IS 1", (run_id,)))

    def claim(self, owner, users_only=False):
        """The next job, the oldest first, the user's own before the ones penrose began on its own (a run's
        `background`: briefings/prepare.py). `users_only`: none of penrose's own (the worker asks so while a task of
        the user's works)."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT j.* FROM jobs j LEFT JOIN runs r ON r.id=j.run_id WHERE j.status='queued' "
                + (f"AND {BACKGROUND} IS NOT 1 " if users_only else "")
                + f"ORDER BY {BACKGROUND} IS 1, j.heartbeat LIMIT 1"
            ).fetchone()
            if row:
                db.execute(
                    "UPDATE jobs SET status='running',owner=?,heartbeat=? WHERE id=?",
                    (owner, time.time(), row["id"]),
                )
                return dict(row)
        return None

    def recover_stale(self):
        """Runs whose worker disappeared are interrupted, never replayed (an external action may already have
        completed). Returns their ids, so the worker frees the phone they held: an interrupted run leases it
        again when the user continues it, and meanwhile other tasks can use it."""
        interrupted = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            stale = db.execute(
                "SELECT * FROM jobs WHERE status='running' AND heartbeat<?", (time.time() - 90,)
            ).fetchall()
            for job in stale:
                state = read_state(db, job["run_id"])
                if state:
                    if state["status"] not in ("completed", "cancelled", "failed", "stopped"):
                        state["status"] = "interrupted"
                        halt(state)
                        state["error"] = (
                            "Worker stopped. Inspect the emulator before resuming; an external action may already have completed."
                        )
                        put_state(db, state)
                        self.turns_written.pop(state["id"], None)
                        interrupted.append(state["id"])
                db.execute("UPDATE jobs SET status='interrupted' WHERE id=?", (job["id"],))
        return interrupted

    def lease(self, slots, owner):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT slot FROM leases WHERE owner=?", (owner,)).fetchone()
            if existing:
                return existing["slot"]
            busy = {r["slot"] for r in db.execute("SELECT slot FROM leases")}
            for slot in slots:
                if slot not in busy:
                    db.execute("INSERT INTO leases(slot,owner,created) VALUES (?,?,?)", (slot, owner, time.time()))
                    return slot
        return None

    def profile_get(self, key, default=None):
        rows = self.rows("SELECT value FROM profile WHERE key=?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def profile_set(self, key, value):
        self.execute("INSERT OR REPLACE INTO profile VALUES (?,?)", (key, json.dumps(value)))

    # --- categories: the shelves of the chat list (app/categories.py) -----------------------------------------

    def categories(self):
        """The user's categories in their order, as the window shows them: [{id, name, glyph, hue, about, position,
        made_by}]."""
        return self.rows(f"SELECT {','.join(categories.FIELDS)} FROM categories ORDER BY position,created")

    def chat_category(self, chat_id):
        """The category the chat is filed under, as the agents read it ({name, about}), or None."""
        rows = self.rows("SELECT g.name,g.about FROM chats c JOIN categories g ON g.id=c.category WHERE c.id=?", (chat_id,))
        return rows[0] if rows else None

    def google_account(self):
        """The Google account last seen signed in on the phone ({account, at}), or {}. The user signs
        in themselves before the first task; the API records the account whenever it reads the phone."""
        saved = self.profile_get("google_account", {}) or {}
        return {"account": saved["account"]} if saved.get("account") else {}

    def set_google_account(self, account):
        if (self.profile_get("google_account", {}) or {}).get("account") != account:
            self.profile_set("google_account", {"account": account, "at": time.time()})

    def user_locale(self):
        """The user's time zone and language ({"timezone", "language"}) as the browser or phone they last used
        Relay from reports them, or {} until one has. Never the server's own: Relay may run far from its user."""
        saved = self.profile_get("locale", {}) or {}
        return {k: saved[k] for k in ("timezone", "language") if saved.get(k)}

    def set_user_locale(self, timezone, language):
        if self.user_locale() != {"timezone": timezone, "language": language}:
            self.profile_set("locale", {"timezone": timezone, "language": language, "at": time.time()})

    # --- private entries: values the user gave a chat privately (a card number, a password) ----------------
    # The agents see only their number and the user's label; the runtime types a value where an agent writes
    # {private:N} (device/driver.py). They go when the chat's task ends (forget_private) or the chat is deleted.

    def add_private(self, db, chat_id, entries):
        """Keep [(label, value)] for the chat; returns [{"n", "label"}] of the new ones, numbered after the rest."""
        last = db.execute("SELECT MAX(n) FROM private_entries WHERE chat_id=?", (chat_id,)).fetchone()[0] or 0
        added = []
        for i, (label, value) in enumerate(entries, start=last + 1):
            db.execute("INSERT INTO private_entries VALUES (?,?,?,?,?)", (chat_id, i, label, value, time.time()))
            added.append({"n": i, "label": label})
        return added

    def private_labels(self, chat_id):
        """The chat's private entries as an agent may read them: [{"n", "label"}], never the values."""
        return [dict(r) for r in self.rows("SELECT n,label FROM private_entries WHERE chat_id=? ORDER BY n", (chat_id,))]

    def private_value(self, chat_id, n):
        rows = self.rows("SELECT value FROM private_entries WHERE chat_id=? AND n=?", (chat_id, n))
        return rows[0]["value"] if rows else None

    def consume_secret(self, run_id, node_id):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT value FROM secrets WHERE run_id=? AND node_id=?", (run_id, node_id)
            ).fetchone()
            db.execute("DELETE FROM secrets WHERE run_id=? AND node_id=?", (run_id, node_id))
            return row["value"] if row else None
