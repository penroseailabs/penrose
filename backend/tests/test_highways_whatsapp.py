"""WhatsApp's Highway (app/highways/whatsapp.py) over two small WhatsApp-shaped databases: the chat list, reading
without opening, search, a chat on screen, and opening a chat by its id. Every name and message here is invented."""

import asyncio
import sqlite3
import time
from types import SimpleNamespace

import pytest
from app import highways
from app.gateway import app_data
from app.highways import whatsapp

NOW = int(time.time() * 1000)
HOUR, DAY = 3600 * 1000, 86400 * 1000
GROUP, ANA, BEN, AIR, CAI_HIDDEN, DANA_LOCKED, TWIN = 1, 2, 3, 4, 5, 6, 7


def build_messages(path, lock_column=True):
    db = sqlite3.connect(path)
    db.executescript(f"""
        create table jid (_id integer primary key, user text, server text, raw_string text);
        create table jid_map (lid_row_id integer primary key, jid_row_id integer);
        create table chat (_id integer primary key, jid_row_id integer, hidden integer, subject text, archived integer,
            sort_timestamp integer, unseen_message_count integer, display_message_row_id integer,
            last_read_message_sort_id integer {', chat_lock integer' if lock_column else ''});
        create table message (_id integer primary key, chat_row_id integer, from_me integer, sender_jid_row_id integer,
            status integer, timestamp integer, message_type integer, text_data text, starred integer, sort_id integer);
        create table message_media (message_row_id integer primary key, mime_type text, media_name text,
            media_caption text, media_duration integer, file_path text, raw_transcription_text text);
        create table message_quoted (message_row_id integer primary key, from_me integer, text_data text);
        create table group_participant_user (_id integer primary key, group_jid_row_id integer, user_jid_row_id integer);
        create table call_log (_id integer primary key, duration integer, video_call integer);
        create table message_call_log (message_row_id integer primary key, call_log_row_id integer);
        create table message_ui_elements (_id integer primary key, message_row_id integer, element_content text);
    """)
    jids = [(1, "120363", "g.us"), (2, "111", "lid"), (3, "222", "lid"), (4, "333", "lid"), (5, "14155550101", "s.whatsapp.net"),
            (6, "14155550102", "s.whatsapp.net"), (7, "18005550199", "s.whatsapp.net"), (8, "999", "lid_me"),
            (9, "444", "lid"), (10, "14155550103", "s.whatsapp.net"), (11, "555", "lid"), (12, "14155550104", "s.whatsapp.net"),
            (13, "666", "lid"), (14, "14155550105", "s.whatsapp.net")]
    db.executemany("insert into jid values (?,?,?,?)", [(i, user, server, f"{user}@{server}") for i, user, server in jids])
    db.executemany("insert into jid_map values (?,?)", [(2, 5), (3, 6), (4, 7), (9, 10), (11, 12), (13, 14)])
    # id, jid, hidden, subject, archived, last active, unseen, shown message, read mark, locked
    chats = [(GROUP, 1, 0, "Lake house weekend", 0, NOW - HOUR, 2, 6, 4, 0),
             (ANA, 2, 0, None, 0, NOW - 2 * HOUR, 0, 12, 12, 0),
             (BEN, 3, 0, None, 0, NOW - DAY, 1, 14, 0, 0),
             (AIR, 4, 0, None, 1, NOW - 3 * DAY, 0, 16, 16, 0),
             (CAI_HIDDEN, 9, 1, None, 0, NOW - 4 * DAY, 0, 17, 17, 0),
             (DANA_LOCKED, 11, 0, None, 0, NOW - 5 * DAY, 0, 18, 18, 1),
             (TWIN, 13, 0, None, 0, NOW - 6 * DAY, 0, 19, 19, 0)]
    db.executemany(f"insert into chat values (?,?,?,?,?,?,?,?,?{',?' if lock_column else ''})",
                   [row if lock_column else row[:-1] for row in chats])
    db.executemany("insert into group_participant_user (group_jid_row_id, user_jid_row_id) values (?,?)", [(1, 2), (1, 9), (1, 8)])
    # id (= sort_id), chat, from me, sender, status, minutes ago, type, text, starred
    messages = [
        (1, GROUP, 0, 0, 6, 900, 7, None, 0),  # WhatsApp's own notice
        (2, GROUP, 1, 0, 13, 600, 0, "Who is driving to the lake house on Friday?", 0),
        (3, GROUP, 0, 2, 0, 590, 0, "I can drive, leaving at 4 pm", 1),
        (4, GROUP, 0, 9, 0, 580, 0, "Room for one more @14155550101", 0),
        (5, GROUP, 0, 9, 0, 70, 1, None, 0),  # a photo with a caption
        (6, GROUP, 0, 2, 0, 60, 0, "Bring the kayak paddles", 0),
        (10, ANA, 0, 0, 0, 200, 0, "Dinner Thursday at Harbor Grill?", 0),
        (11, ANA, 1, 0, 5, 190, 0, "Yes, 7 pm works", 0),
        (12, ANA, 0, 0, 0, 120, 90, None, 0),  # a call
        (13, BEN, 1, 0, 4, 2000, 0, "Is the standing desk still for sale?", 0),
        (14, BEN, 0, 0, 0, 1440, 0, "Yes, $120, pickup in Oakland", 0),
        (15, AIR, 0, 0, 0, 4400, 0, None, 0),  # a business's message with buttons
        (16, AIR, 1, 0, 13, 4320, 0, "Check in", 0),
        (17, CAI_HIDDEN, 0, 0, 0, 5000, 0, "hidden chat words about the lake house", 0),
        (18, DANA_LOCKED, 0, 0, 0, 7000, 0, "locked chat words about the lake house", 0),
        (19, TWIN, 0, 0, 0, 8640, 0, "Call me about the lease renewal", 0),
    ]
    db.executemany("insert into message values (?,?,?,?,?,?,?,?,?,?)",
                   [(i, chat, mine, sender, status, NOW - minutes * 60000, kind, text, starred, i)
                    for i, chat, mine, sender, status, minutes, kind, text, starred in messages])
    for i in range(20, 70):  # a long chat with Ana, older than the rest
        db.execute("insert into message values (?,?,?,?,?,?,?,?,?,?)",
                   (100 + i, ANA, i % 2, 0, 13, NOW - 30 * DAY + i * 60000, 0, f"old message {i}", 0, i - 60))
    db.execute("insert into message_media values (5, 'image/jpeg', NULL, 'The dock at sunset', NULL, 'Media/IMG-1.jpg', NULL)")
    db.execute("insert into message_quoted values (3, 1, 'Who is driving to the lake house on Friday?')")
    db.execute("insert into call_log values (1, 185, 0)")
    db.execute("insert into message_call_log values (12, 1)")
    db.execute("insert into message_ui_elements (message_row_id, element_content) values (15, ?)",
               ('{"content": "Your flight NW 204 to Denver boards at 6:10 am", "header_thumbnail": "AAAA", '
                '"buttons": [{"displayText": "Check in"}, {"displayText": "Change seat"}]}',))
    db.commit()
    db.close()


def build_contacts(path):
    db = sqlite3.connect(path)
    db.executescript("""create table wa_contacts (jid text, display_name text, wa_name text);
                        create table wa_vnames (jid text, verified_name text);""")
    db.executemany("insert into wa_contacts values (?,?,?)", [
        ("14155550101@s.whatsapp.net", "Ana Lima", "ana"), ("14155550102@s.whatsapp.net", None, "Ben"),
        ("14155550103@s.whatsapp.net", "Cai Wu", None), ("14155550104@s.whatsapp.net", "Dana Fox", None),
        ("14155550105@s.whatsapp.net", "Ana Lima", None)])  # a second contact saved under the same name
    db.execute("insert into wa_vnames values ('18005550199@s.whatsapp.net', 'Northwind Air')")
    db.commit()
    db.close()


class FakeDevices:
    """The gateway's app_db over local databases: the same read-only runner, the same answer shape."""

    def __init__(self, tmp_path):
        self.copies = {name: SimpleNamespace(path=lambda part, folder=tmp_path / name: folder / part, work_stamp=None)
                       for name in ("msgstore.db", "wa.db")}
        self.calls = 0

    async def app_db(self, slot, package, file, queries):
        assert package == whatsapp.PACKAGE
        name = "msgstore.db" if "msgstore" in file else "wa.db"
        self.calls += 1
        results = await asyncio.to_thread(app_data.run_queries, self.copies[name], str(self.calls), queries)
        return {"ok": True, "file": name, "stamp": str(self.calls), "utc_offset": "+0000", "results": results}


def node(**kw):
    return {"c": [], **kw}


def screen(activity, rows=(), title="", package=whatsapp.PACKAGE):
    elements = {i: SimpleNamespace(label=row, node=node(id="contact_row_container")) for i, row in enumerate(rows, 1)}
    if title:
        elements[90] = SimpleNamespace(label=title, node=node(id="conversation_contact"))
    return SimpleNamespace(header={"app": package, "activity": activity, "fragments": []}, elements=elements,
                           snapshot={"windows": []})


def list_screen(*rows):
    return screen("HomeActivity", rows or ("Lake house weekend · 3:10 PM · Ana Lima: Bring the kayak paddles · 2 unread messages",
                                           "Ana Lima · 2:05 PM · Voice call", "+1 415 555 0102 · Yesterday · Yes, $120 · 1 unread message"))


class Session:
    def __init__(self, tmp_path, scr):
        self.devices, self.slot, self.highways, self.lines, self.ops = FakeDevices(tmp_path), "device-1", {}, [], []
        self.driver = SimpleNamespace(screen=scr, device=SimpleNamespace(key=self.key))
        self.lane = SimpleNamespace(run=self.run)

    async def key(self, name):
        self.ops.append({"key": name})

    async def run(self, op):
        self.ops.append(op)
        return {"ok": True}

    def done(self, line):
        self.lines.append(line)

    async def device_action(self, kind, command, work):
        ok, line, _ = await work()
        return ok, line


@pytest.fixture
def phone(tmp_path):
    for name in ("msgstore.db", "wa.db"):
        (tmp_path / name).mkdir()
    build_messages(tmp_path / "msgstore.db" / "main.db")
    build_contacts(tmp_path / "wa.db" / "main.db")
    return lambda scr: Session(tmp_path, scr)


def test_chat_list_names_unread_and_what_is_left_out(phone):
    session = phone(list_screen())
    text = asyncio.run(highways.block(session))
    assert text.startswith("App data (WhatsApp)")
    assert "Chats, newest first: 1-5 of 5, every chat on the phone" in text and "2 unread in all" in text
    # A group with its people counted (the user among them), its unread messages inline, senders by their saved names.
    assert '1. "Lake house weekend" (group, 3 people, UNREAD: 2 new) | ' in text
    assert "its unread messages, oldest first (all 2; read here, they stay unread" in text
    assert "| Cai Wu: (photo) The dock at sunset" in text and "| Ana Lima: Bring the kayak paddles" in text
    # The chat's own last line: a call. A number that is not saved is the number, with the name they gave themselves.
    assert '2. "Ana Lima" (1:1) | ' in text and "Ana Lima: (voice call, 3 min)" in text
    assert '3. "+14155550102" (1:1, calls themselves Ben, UNREAD: 1 new) | ' in text
    # A business by its verified name, its message's words and buttons from the JSON WhatsApp keeps; archived says so.
    assert '4. "Northwind Air" (business, archived) | ' in text and "You: Check in" in text
    # A chat WhatsApp hides and one the user locked are never listed.
    assert "Cai Wu\" (" not in text and "Dana Fox" not in text and "locked chat words" not in text
    assert session.ops == []  # nothing was done on the phone


def test_a_list_that_does_not_match_the_screen_falls_back_to_screen(phone):
    session = phone(list_screen("Somebody Else · 1:00 PM · hi", "Another Person · 1:00 PM · hi", "Third One · 1:00 PM · hi"))
    text = asyncio.run(highways.block(session))
    assert text.startswith("App data (WhatsApp): not available this turn (the chats on screen do not match")
    assert "Read Screen as usual" in text and session.lines


def test_unread_shown_differently_on_screen_is_said(phone):
    session = phone(list_screen("Lake house weekend · 3:10 PM · Bring the kayak paddles", "Ana Lima · 2:05 PM · Voice call"))
    text = asyncio.run(highways.block(session))
    assert 'WhatsApp\'s own rows on screen show unread differently for: "Lake house weekend" (WhatsApp: read)' in text


def test_read_shows_chats_without_opening_them(phone):
    session = phone(list_screen())
    asyncio.run(highways.block(session))
    line = asyncio.run(highways.act(session, "read", 0, "", [1, 4]))
    assert line.startswith('App data now shows "Lake house weekend", "Northwind Air", read from the phone\'s data, not opened')
    assert session.ops == []  # read from the data: no tap, no open, so no read receipt
    text = asyncio.run(highways.block(session))
    assert "Read for you: 2 chats" in text
    assert '1. "Lake house weekend" (group: Ana Lima, Cai Wu, you). 5 messages on the phone' in text
    # A reply names what it answers, a mention the saved name, a star is said; WhatsApp's own notice is left out.
    assert '| Ana Lima: I can drive, leaving at 4 pm [replying to your "Who is driving to the lake house on Friday?"; starred]' in text
    assert "| Cai Wu: Room for one more @Ana Lima" in text and "a notice from WhatsApp" not in text
    assert ("| Northwind Air: Your flight NW 204 to Denver boards at 6:10 am [its buttons: Check in | Change seat]" in text
            and "AAAA" not in text)
    assert "short rows while read or search results are shown above" in text
    again = asyncio.run(highways.act(session, "read", 0, "", [1, 4]))
    assert again.startswith("NOT RUN: App data already shows")
    assert asyncio.run(highways.act(session, "read", 0, "nobody by this name")).startswith("NOT RUN: no WhatsApp chat matches")


def test_unread_messages_share_the_room_and_read_marks_where_they_start(phone, monkeypatch):
    session = phone(list_screen())
    # With room for little, each unread chat still shows its newest and says how many there are.
    monkeypatch.setattr(whatsapp, "NEWS_ROOM", 60)
    text = asyncio.run(highways.block(session))
    assert "its unread messages, oldest first (the newest 1 of 2: app_action read item=1 shows more of them;" in text
    assert "| Ana Lima: Bring the kayak paddles" in text and "The dock at sunset" not in text
    assert "its unread messages, oldest first (all 1;" in text  # the short one fits whole
    asyncio.run(highways.act(session, "read", 1))
    lines = asyncio.run(highways.block(session)).split("\n")
    mark = lines.index("   (unread from here)")
    assert "Room for one more" in lines[mark - 1] and "The dock at sunset" in lines[mark + 1]
    assert whatsapp.shares({"a": 10, "b": 500, "c": 500}, 410) == {"a": 10, "b": 200, "c": 200}
    assert whatsapp.shares({"a": 10, "b": 20}, 400) == {"a": 10, "b": 20}


def test_on_another_whatsapp_screen_the_list_comes_when_asked(phone):
    session = phone(screen("HomeActivity"))  # WhatsApp's own search: no chat rows on screen
    text = asyncio.run(highways.block(session))
    assert "WhatsApp is on a screen App data does not read" in text and "Chats, newest first" not in text
    assert asyncio.run(highways.act(session, "read")).startswith("NOT RUN: name the chat")
    assert asyncio.run(highways.act(session, "list")).startswith("App data shows the chat list from WhatsApp's data")
    text = asyncio.run(highways.block(session))
    assert "(WhatsApp itself is on another screen: this list is from its data.) Chats, newest first: 1-5 of 5" in text
    assert "its unread messages, oldest first (all 2;" in text and session.ops == []
    session.driver.screen = list_screen()  # back on the chat list: the list as always
    assert "WhatsApp itself is on another screen" not in asyncio.run(highways.block(session))


def test_older_pages_a_read_chat_from_the_data(phone):
    session = phone(list_screen())
    asyncio.run(highways.block(session))
    asyncio.run(highways.act(session, "read", 0, "+1 (415) 555-0105"))  # a chat by its number, however it is written
    text = asyncio.run(highways.block(session))
    assert "1 message on the phone" in text and "that is the start of the chat" in text
    assert asyncio.run(highways.act(session, "older")).startswith("nothing older")
    asyncio.run(highways.act(session, "list"))
    asyncio.run(highways.act(session, "read", 2))
    text = asyncio.run(highways.block(session))
    assert "53 messages on the phone" in text and "Its newest 40 messages, oldest first; 13 earlier ones are on the phone" in text
    assert "old message 33" in text and "old message 32" not in text
    assert asyncio.run(highways.act(session, "older")) == 'App data now shows the messages of "Ana Lima" before the ones it showed'
    text = asyncio.run(highways.block(session))
    assert "Earlier: 13 messages, oldest first; that is the start of the chat" in text and "old message 20" in text
    assert session.ops == []


def test_search_finds_every_word_in_any_chat_but_never_a_locked_or_hidden_one(phone):
    session = phone(list_screen())
    asyncio.run(highways.block(session))
    line = asyncio.run(highways.act(session, "search", 0, "lake house"))
    assert line == 'App data now shows every message on the phone with "lake house", newest first'
    text = asyncio.run(highways.block(session))
    assert 'Search for you: "lake house" in every chat on the phone' in text and ": 1 message." in text
    assert 'S1. "Lake house weekend" (group) | ' in text and "You: Who is driving to the lake house on Friday?" in text
    assert "locked chat words" not in text and "hidden chat words" not in text
    # A caption is searched too, and a word that is not there finds nothing.
    asyncio.run(highways.act(session, "search", 0, "dock sunset"))
    assert "Cai Wu: (photo) The dock at sunset" in asyncio.run(highways.block(session))
    asyncio.run(highways.act(session, "search", 0, "100% wrong_word"))
    assert ": 0 messages. Try other words" in asyncio.run(highways.block(session))
    assert asyncio.run(highways.act(session, "around", 1)).startswith("NOT RUN: around takes a search hit")
    # around: the messages before and after a hit, the hit marked.
    asyncio.run(highways.act(session, "search", 0, "kayak"))
    asyncio.run(highways.block(session))
    assert asyncio.run(highways.act(session, "around", 1)) == 'App data now shows the messages around hit S1 in "Lake house weekend"'
    text = asyncio.run(highways.block(session))
    assert 'Around the hit in "Lake house weekend" (group): 5 messages' in text and ">> " in text
    assert text.index("I can drive") < text.index(">> ")
    # list clears what search and read showed.
    assert asyncio.run(highways.act(session, "list")) == "App data shows the chat list from its start, without what read and search showed"
    assert "Search for you" not in asyncio.run(highways.block(session))
    assert session.ops == []


def test_a_chat_on_screen_shows_its_messages_and_how_far_the_users_own_got(phone):
    session = phone(screen("Conversation", title="+1 415 555 0102 · last seen today"))
    text = asyncio.run(highways.block(session))
    assert 'Chat on screen: "+14155550102" (1:1, calls themselves Ben). WhatsApp keeps every message of a chat on the phone: 2 here' in text
    assert "| You: Is the standing desk still for sale? [sent]" in text and "| +14155550102: Yes, $120, pickup in Oakland" in text
    session.driver.screen = screen("Conversation", title="Lake house weekend · Ana, Cai, You")
    text = asyncio.run(highways.block(session))
    assert 'Chat on screen: "Lake house weekend" (group, 3 people: Ana Lima, Cai Wu, you)' in text
    assert "| You: Who is driving to the lake house on Friday? [read]" in text


def test_two_chats_with_one_name_are_told_apart_or_left_to_the_screen(phone):
    session = phone(screen("Conversation", title="Ana Lima"))
    text = asyncio.run(highways.block(session))
    assert 'not available this turn (2 chats are named "Ana Lima"' in text
    scr = screen("Conversation", title="Ana Lima")
    scr.elements[5] = SimpleNamespace(label="Call me about the lease renewal · 9:14 AM", node=node(id="x"))
    text = asyncio.run(highways.block(phone(scr)))
    assert 'Chat on screen: "Ana Lima" (1:1)' in text and "Call me about the lease renewal" in text and "Harbor Grill" not in text


def test_open_chat_starts_whatsapps_chat_screen_with_the_chats_id(phone):
    session = phone(list_screen())
    asyncio.run(highways.block(session))
    line = asyncio.run(highways.act(session, "open_chat", 1))
    assert line == ('opened "Lake house weekend" (group) on WhatsApp\'s screen (its 2 unread messages are now marked '
                    "read): App data shows it")
    assert session.ops == [{"op": "open", "package": "com.whatsapp", "activity": ".Conversation", "extras": {"jid": "120363@g.us"}}]
    line = asyncio.run(highways.act(session, "open_chat", 0, "ana lima"))
    assert line.startswith('NOT RUN: several chats match') and len(session.ops) == 1


def test_from_another_app_the_action_names_its_app(phone):
    session = phone(screen("Launcher", package="app.relay.home"))
    line = asyncio.run(highways.act(session, "open_chat", 0, "Northwind Air"))
    assert line == 'NOT RUN: open_chat works from here in Microsoft Teams and WhatsApp: say which with app="its name"'
    line = asyncio.run(highways.act(session, "open_chat", 0, "Northwind Air", (), "WhatsApp"))
    assert line.startswith('opened "Northwind Air" (business)')
    # A search from outside opens WhatsApp first, so its App data is in front on the next look.
    line = asyncio.run(highways.act(session, "search", 0, "flight"))
    assert line.endswith("; WhatsApp was opened for it") and session.ops[-1] == {"op": "launch", "package": "com.whatsapp"}


def test_a_whatsapp_without_the_lock_column_is_not_read(tmp_path):
    for name in ("msgstore.db", "wa.db"):
        (tmp_path / name).mkdir()
    build_messages(tmp_path / "msgstore.db" / "main.db", lock_column=False)
    build_contacts(tmp_path / "wa.db" / "main.db")
    text = asyncio.run(highways.block(Session(tmp_path, list_screen())))
    assert "not available this turn (WhatsApp's data has changed shape (chat.chat_lock missing))" in text


def test_helpers():
    assert whatsapp.digits("+1 415 555 0102") == "14155550102" and whatsapp.digits("Room 4155550102 group") == ""
    assert whatsapp.cut_near("a" * 500 + " needle " + "b" * 500, "needle", 100).startswith("…") and "needle" in whatsapp.cut_near(
        "a" * 500 + " needle " + "b" * 500, "needle", 100)
    assert whatsapp.media({"mime_type": "audio/ogg; codecs=opus", "media_duration": 75, "media": 1, "file_path": "x"}, 2) == "voice message, 1:15"
    assert whatsapp.media({"mime_type": "application/pdf", "media_name": "lease.pdf", "media": 1, "file_path": None}, 9) == "document, lease.pdf, not downloaded"
