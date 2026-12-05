"""WhatsApp's Highway: chats, messages and search read from WhatsApp's own databases (msgstore.db for chats and
messages, wa.db for names) instead of the screen.

What it covers, and what it guarantees (measured on WhatsApp 2.26.42.74, 2026-12-03):
- WhatsApp keeps every message it can show on the phone itself (its servers hold nothing once a message is
  delivered), so the database is the whole of what its screens can show, not a cache of it: nothing has to be
  opened or scrolled to load, and its own search is a search of this same database. That is the difference from
  Teams, whose phone holds a part of each chat.
- The chat list (Chats tab): every chat that is not hidden or locked, newest first, with its unread count and last
  message whole, and every unread chat's new messages inline. Unread is WhatsApp's own count
  (`chat.unseen_message_count`; -1 is a chat the user marked unread by hand); the new messages are the ones after
  its read mark (`last_read_message_sort_id`) from someone else. Read here, they stay unread, and no read receipt
  goes out: opening the chat on the phone is what marks it read (measured: 1 unread -> 0 and the mark moved to the
  last message within seconds of the chat opening). Checked against the chat names on screen before it is shown.
- A chat on screen: its messages, oldest first, with exact times, whole texts, who wrote (a group's senders by
  their saved names), what a message replies to, media with file name, length and caption, voice-message
  transcripts WhatsApp made, link titles, locations, contact cards, polls, calls, reactions, edits, forwards,
  stars, and for the user's own messages whether WhatsApp has sent them, delivered them or seen them read. Which
  chat it is, is decided by its title, and by the messages on screen when two chats share one.
- read: the messages of chats shown above the list, without opening them. search: every message on the phone with
  all the words given (texts, captions, file names, link titles, business templates), newest first. around: the
  messages before and after one search hit. older: earlier messages (of the open chat, or the chat read last) or
  the next chats of the list. All of these read the database and do nothing on the phone.
- open_chat: opens a chat on WhatsApp's own screen by starting its Conversation screen with the chat's id
  (250 ms measured; WhatsApp has links only for phone numbers, none for a group). It marks the chat read.
- Locked chats (`chat_lock`) are never read or listed: the user put them behind their fingerprint. If the column
  is gone after an update, the Highway stops instead of guessing.
- Names: a chat is named as WhatsApp's list names it: a group's subject; else the saved contact name, a
  business's verified name, or the phone number. Chats are kept under WhatsApp's internal ids (`@lid`), mapped to
  phone numbers by `jid_map`.
- Not covered: Updates (status, channels), Communities, the Calls tab, and sending, which stay on Screen.
"""

import json
import re

from . import Highway, HighwayError, clip
from .teams import fit, norm

PACKAGE = "com.whatsapp"
MESSAGES_DB = r"msgstore\.db"
CONTACTS_DB = r"wa\.db"
CHAT_SCREEN = "Conversation"
LIST_SCREEN = "HomeActivity"
CHATS_SCANNED = 3000
CHATS_SHOWN = 30
CHATS_PAGE = 50
MESSAGES_SHOWN = 40
READ_CHATS = 8
READ_CHARS = 320
TEXT_CHARS = 700
UNREAD_SHOWN = 30  # unread messages read per chat for the list
NEWS_ROOM = 6000  # characters the list gives to unread messages, shared between the unread chats by need
HITS_SHOWN = 30
AROUND = 8  # messages shown before and after a search hit
BLOCK_CHARS = 14000
EXTRA_ROOM = 10000  # for what read, search and around show above the list or the chat
SYSTEM = 7  # message_type of WhatsApp's own notices (encryption, group events)
SERVERS = ("g.us", "lid", "s.whatsapp.net")

REQUIRED = {
    "chat": {"_id", "jid_row_id", "hidden", "subject", "archived", "sort_timestamp", "unseen_message_count",
             "display_message_row_id", "last_read_message_sort_id", "chat_lock"},
    "jid": {"_id", "user", "server", "raw_string"},
    "jid_map": {"lid_row_id", "jid_row_id"},
    "message": {"_id", "chat_row_id", "from_me", "sender_jid_row_id", "status", "timestamp", "message_type",
                "text_data", "starred", "sort_id"},
    "message_media": {"message_row_id", "mime_type", "media_name", "media_caption", "media_duration", "file_path"},
    "message_quoted": {"message_row_id", "from_me", "text_data"},
    "group_participant_user": {"group_jid_row_id", "user_jid_row_id"},
}
# Side tables a message's extras come from, read when this WhatsApp has them: table -> (its columns needed,
# the join, the columns it adds to a message row).
OPTIONAL = {
    "message_template": ({"message_row_id", "content_text_data"},
                         "left join message_template tp on tp.message_row_id=m._id", "tp.content_text_data as template"),
    "message_text": ({"message_row_id", "page_title"},
                     "left join message_text lt on lt.message_row_id=m._id", "lt.page_title as link_title"),
    "message_location": ({"message_row_id", "place_name", "place_address", "latitude", "longitude"},
                         "left join message_location lo on lo.message_row_id=m._id",
                         "lo.place_name as place, lo.place_address as address, lo.latitude as lat, lo.longitude as lng"),
    "message_edit_info": ({"message_row_id"}, "left join message_edit_info ed on ed.message_row_id=m._id",
                          "ed.message_row_id is not null as edited"),
    "message_forwarded": ({"message_row_id"}, "left join message_forwarded fw on fw.message_row_id=m._id",
                          "fw.message_row_id is not null as forwarded"),
    "message_album": ({"message_row_id", "image_count", "video_count"},
                      "left join message_album al on al.message_row_id=m._id",
                      "al.image_count as photos, al.video_count as videos"),
    "message_call_log": ({"message_row_id", "call_log_row_id"},
                         "left join message_call_log mc on mc.message_row_id=m._id "
                         "left join call_log cl on cl._id=mc.call_log_row_id",
                         "cl._id as call, cl.duration as call_seconds, cl.video_call as call_video"),
    "message_vcard": ({"message_row_id", "vcard"}, "",
                      "(select group_concat(v.vcard, char(10)) from message_vcard v where v.message_row_id=m._id) as vcards"),
    "message_poll_option": ({"message_row_id", "option_name", "vote_total"}, "",
                            "(select group_concat(o.option_name || ' (' || coalesce(o.vote_total, 0) || ')', '; ') "
                            "from message_poll_option o where o.message_row_id=m._id) as poll"),
    "message_add_on_reaction": ({"message_add_on_row_id", "reaction"}, "",
                                "(select group_concat(r.reaction, ' ') from message_add_on a join message_add_on_reaction r "
                                "on r.message_add_on_row_id=a._id where a.parent_message_row_id=m._id) as reactions"),
    "media_transcript": ({"raw_transcription_text"}, "", "mm.raw_transcription_text as transcript"),
    # A business's message with buttons or a list keeps its words here as JSON, beside a picture that is left out.
    "message_ui_elements": ({"message_row_id", "element_content"}, "",
                            "(select group_concat(case when json_valid(u.element_content) then "
                            "json_remove(u.element_content, '$.header_thumbnail') else '' end, char(10)) "
                            "from message_ui_elements u where u.message_row_id=m._id) as ui"),
    "message_template_button": ({"message_row_id", "text_data"}, "",
                                "(select group_concat(b.text_data, ' | ') from message_template_button b "
                                "where b.message_row_id=m._id) as buttons"),
}
OPTIONAL_TABLE = {"media_transcript": "message_media"}  # an optional column of a required table
ALSO_NEEDED = {"message_call_log": {"call_log": {"_id", "duration", "video_call"}},
               "message_add_on_reaction": {"message_add_on": {"_id", "parent_message_row_id"}}}
# The chats WhatsApp's list can show: not hidden (a number that only wrote in a group), not locked by the user.
LISTED = ("coalesce(c.hidden,0)=0 and coalesce(c.chat_lock,0)=0 and coalesce(c.sort_timestamp,0)>0 and j.server in "
          "('g.us','lid','s.whatsapp.net')")
MEDIA = {1: "photo", 2: "audio", 3: "video", 9: "document", 13: "GIF", 20: "sticker", 42: "view-once photo",
         43: "view-once video"}
DELETED, WAITING = 15, 11
# Of the user's own messages: how far WhatsApp got with it (0 is also what every received message holds).
STATUS = {0: "not sent yet", 4: "sent", 5: "delivered", 13: "read"}


class WhatsApp(Highway):
    package = PACKAGE
    name = "WhatsApp"
    file = MESSAGES_DB
    # The agent's whole guide to WhatsApp's App data, shown with it while WhatsApp is in front and nowhere else.
    guide = ("WhatsApp keeps every message on the phone, so App data has all of every chat: nothing needs opening or "
             "scrolling to be read. The chat list below carries each unread chat's unread messages: what is new is "
             "read right there, with no action. read (items=[numbers in the list below], or text=\"a chat's name\") shows chats' "
             "messages right here in one step; read this way they stay unread and no read receipt is sent. search "
             "(text=\"words\") finds every message on the phone with all those words, in any chat, newest first, "
             "numbered S1, S2...: use it instead of WhatsApp's search box. around (item=N of a search hit SN) shows "
             "the messages before and after that hit. older shows earlier messages of the chat on screen, else of the "
             "chat you read last; with no chat read, the next chats of the list. list shows the chat list from its "
             "start again and clears what read and search showed. open_chat (item=N or text=\"name\") opens a chat "
             "on WhatsApp's screen from anywhere: only to do something in it (write, send, react, forward), never "
             "to read it, since opening marks it read. To learn what chats say, read or search here, several chats "
             "at once, also when your brief says to open or scroll them. After you send a message, App data shows "
             "it with how far WhatsApp got: not sent yet, sent, delivered or read. A number is a chat's place in the "
             "list now and moves when messages come: take it from the list in front of you.")
    anywhere = ("open_chat", "search", "read", "list")  # usable from outside WhatsApp: it is opened first

    def __init__(self, session):
        super().__init__(session)
        self.checked = None  # None: the databases not checked yet; "": fine; else why they cannot be read
        self.extras = []  # the OPTIONAL side tables this WhatsApp has
        self.listed = []  # chat ids in the order the last block numbered them
        self.titles = {}  # chat id -> its title in the last block
        self.chat = None  # the chat on screen at the last look
        self.views = {}  # chat id -> sort_id before which its page starts (older moved it back)
        self.first_shown = {}  # chat id -> sort_id of the oldest message last shown of it
        self.list_page = 0
        self.list_end = 0
        self.list_asked = False  # list was asked for while WhatsApp was on a screen that is not its chat list
        self.reading = []  # chat ids read asked for
        self.searched = ""  # the words search asked for
        self.hits = []  # (chat id, sort_id) of the hits the last block numbered S1...
        self.near = None  # (chat id, sort_id) of the hit around asked for
        self.opened = None  # the chat id open_chat opened last

    # --- reading ------------------------------------------------------------------------------------------

    async def check(self):
        """Whether WhatsApp's database still has what this Highway reads (an update may change it), and which of
        the side tables it has."""
        if self.checked is None:
            wanted = {*REQUIRED, *(OPTIONAL_TABLE.get(name, name) for name in OPTIONAL),
                      *(table for tables in ALSO_NEEDED.values() for table in tables)}
            rows = (await self.query(schema=(
                "select m.name as tbl, p.name as col from sqlite_master m join pragma_table_info(m.name) p "
                "where m.type='table' and m.name in (" + ",".join("?" * len(wanted)) + ")", list(wanted))))["schema"]
            have = {}
            for row in rows:
                have.setdefault(row["tbl"], set()).add(row["col"])
            missing = [f"{t}.{c}" for t, cols in REQUIRED.items() for c in sorted(cols - have.get(t, set()))]
            self.checked = f"WhatsApp's data has changed shape ({', '.join(missing[:4])} missing)" if missing else ""
            self.extras = [name for name, (columns, _, _) in OPTIONAL.items()
                           if columns <= have.get(OPTIONAL_TABLE.get(name, name), set())
                           and all(cols <= have.get(table, set()) for table, cols in ALSO_NEEDED.get(name, {}).items())]
        if self.checked:
            raise HighwayError(self.checked)

    def select(self):
        """"select ... from message m ..." for message rows with their sender, media, quote and extras."""
        columns = ["m._id as id", "m.chat_row_id as chat", "m.sort_id", "m.from_me", "m.timestamp as at",
                   "m.message_type as type", "m.text_data as text", "m.status", "m.starred",
                   "sj.raw_string as sender", "sp.raw_string as sender_phone", "mm.message_row_id as media",
                   "mm.mime_type", "mm.media_name", "mm.media_caption", "mm.media_duration", "mm.file_path",
                   "q.message_row_id as quote", "q.text_data as quoted", "q.from_me as quoted_mine"]
        joins = ["left join jid sj on sj._id=m.sender_jid_row_id",
                 "left join jid_map sm on sm.lid_row_id=m.sender_jid_row_id left join jid sp on sp._id=sm.jid_row_id",
                 "left join message_media mm on mm.message_row_id=m._id",
                 "left join message_quoted q on q.message_row_id=m._id"]
        for name in self.extras:
            _, join, more = OPTIONAL[name]
            columns.append(more)
            if join:
                joins.append(join)
        return f"select {', '.join(columns)} from message m {' '.join(joins)}"

    async def people(self):
        """{jid: (saved name, business's verified name, the name they gave themselves)} from WhatsApp's contacts."""
        got = await self.query(
            _file=CONTACTS_DB,
            contacts=("select jid, display_name, wa_name from wa_contacts where coalesce(display_name,'')!='' "
                      "or coalesce(wa_name,'')!='' limit 50000", []),
            businesses=("select jid, verified_name from wa_vnames where coalesce(verified_name,'')!='' limit 50000", []))
        found = {row["jid"]: [row["display_name"] or "", "", row["wa_name"] or ""] for row in got["contacts"]}
        for row in got["businesses"]:
            found.setdefault(row["jid"], ["", "", ""])[1] = row["verified_name"]
        return found

    @staticmethod
    def named(people, *jids):
        """(the name WhatsApp's list shows for a person: saved, else a business's verified name, else the number;
        whether it is a business; the name they gave themselves, when the list shows only a number)."""
        saved = business = given = ""
        for jid in jids:
            entry = people.get(jid or "")
            if entry:
                saved, business, given = saved or entry[0], business or entry[1], given or entry[2]
        if saved or business:
            return saved or business, bool(business), ""
        for jid in reversed(jids):  # the phone number's id before WhatsApp's internal one
            user, _, server = (jid or "").partition("@")
            if server == "s.whatsapp.net" and user.isdigit():
                return ("WhatsApp" if user == "0" else f"+{user}"), False, given
        return (f"~{given}" if given else "(a number WhatsApp does not show)"), False, ""

    async def chats(self, **more):
        """(every chat WhatsApp's list can show, newest first: id, jid, title, kind, unread, last message; people;
        the rows of `more`, queries asked in the same read)."""
        await self.check()
        people = await self.people()
        got = await self.query(
            chats=(f"""select c._id as id, c.subject, c.sort_timestamp as active, c.unseen_message_count as unseen,
                              c.archived, c.last_read_message_sort_id as read_to, c.display_message_row_id as shown,
                              j.raw_string as jid, j.server, pj.raw_string as phone,
                              (select count(*) from group_participant_user g where g.group_jid_row_id=c.jid_row_id) as members
                       from chat c join jid j on j._id=c.jid_row_id
                       left join jid_map jm on jm.lid_row_id=c.jid_row_id left join jid pj on pj._id=jm.jid_row_id
                       where {LISTED} order by c.sort_timestamp desc limit ?""", [CHATS_SCANNED]),
            last=(f"""{self.select()} where m._id in (select c.display_message_row_id from chat c
                      join jid j on j._id=c.jid_row_id where {LISTED}) limit ?""", [CHATS_SCANNED]),
            **more)
        last = {row["id"]: row for row in got["last"]}
        out = []
        for row in got["chats"]:
            group = row["server"] == "g.us"
            if group:
                title, business, given = row["subject"] or "(unnamed group)", False, ""
            else:
                title, business, given = self.named(people, row["jid"], row["phone"])
            unseen = row["unseen"] or 0
            # A chat answers to its title and to its phone number, however either is written.
            number = next((jid.partition("@")[0] for jid in (row["phone"], row["jid"])
                           if jid and jid.endswith("@s.whatsapp.net")), "")
            out.append({**row, "title": title, "group": group, "given": given,
                        "kind": "group" if group else "business" if business else "1:1",
                        "unread": unseen, "last": last.get(row["shown"]),
                        "names": {norm(title), digits(title), digits("+" + number)} - {""}})
        return out, people, got

    @staticmethod
    def front(screen):
        """Which of WhatsApp's screens is in front: "chat", "list", "other" (another of its screens) or None."""
        if not screen or screen.header.get("app") != PACKAGE:
            return None
        activity = str(screen.header.get("activity") or "")
        if activity.endswith(CHAT_SCREEN):
            return "chat"
        if activity.endswith(LIST_SCREEN) and row_names(screen):
            return "list"
        return "other"

    async def block(self, screen):
        front = self.front(screen)
        if front is None:
            return None
        everything, people, _ = await self.chats()
        # Numbered by place in the whole list, the same on every page and above it.
        self.listed = [c["id"] for c in everything]
        self.titles = {c["id"]: c["title"] for c in everything}
        above = await self.above(everything, people)
        if front == "chat":
            self.list_asked = False
            return await self.chat_block(screen, everything, people, above)
        self.chat = None
        if front == "list":
            self.list_asked = False
            return await self.list_block(screen, everything, people, above)
        # Another of WhatsApp's screens (its search, settings, a profile): the chat list when list asked for it,
        # else what read and search were asked for, else one line on what works from here.
        if self.list_asked:
            return await self.list_block(screen, everything, people, above)
        if above:
            return fit("\n".join(above), limit=BLOCK_CHARS + EXTRA_ROOM)
        return ("(WhatsApp is on a screen App data does not read: not its chat list or a chat. From here app_action list "
                "shows every chat with its unread messages, and read, search and open_chat work as well.)")

    async def above(self, everything, people):
        """What search, around and read asked for, as lines shown above the list or the chat."""
        lines = []
        by_id = {c["id"]: c for c in everything}
        if self.searched:
            lines += await self.search_lines(by_id, people)
        if self.near and self.near[0] in by_id:
            lines += await self.near_lines(by_id[self.near[0]], people)
        reading = [by_id[chat] for chat in self.reading if chat in by_id]
        if reading:
            lines += await self.read_lines(reading, people)
        return lines

    async def list_block(self, screen, everything, people, above):
        shown = row_names(screen)
        known = set().union(*(c["names"] for c in everything)) if everything else set()
        matched = [n for n in shown if norm(n) in known or (digits(n) and digits(n) in known)]
        if len(shown) >= 2 and len(matched) * 2 < len(shown):
            raise HighwayError(f"the chats on screen do not match WhatsApp's data ({len(matched)} of {len(shown)} found)")
        first = self.list_page == 0
        size = CHATS_SHOWN if first else CHATS_PAGE
        self.list_page = min(self.list_page, max(0, len(everything) - 1))
        numbered = list(enumerate(everything, 1))
        page = numbered[self.list_page:self.list_page + size]
        end = page[-1][0] if page else 0
        short = bool(above)
        # Every unread chat is on the first page, wherever it is in the list.
        further = [(n, c) for n, c in numbered if c["unread"] and n > end] if first and not short else []
        unread = [c for c in everything if c["unread"]]
        lines = [("" if shown else "(WhatsApp itself is on another screen: this list is from its data.) ")
                 + f"Chats, newest first: {page[0][0] if page else 0}-{end} of {len(everything)}, every chat on the phone "
                 "(archived ones are tagged; chats the user locked are never shown)"
                 + ("" if end >= len(everything) else f"; app_action older shows the next {min(CHATS_PAGE, len(everything) - end)}"
                    f", all last active before {self.when(page[-1][1]['active'])}")
                 + ("" if first else "; app_action list shows the list from its start again")
                 + f". {len(unread)} unread in all{', every one listed here' if first and not short else ''}. "
                 + ("N. \"name\" (kind, unread) | last active (short rows while read or search results are shown above)"
                    if short else "N. \"name\" (kind, unread) | last message: when, who: text")]
        news = {} if short else await self.unread_messages([c for _, c in page + further if c["unread"] > 0])
        by_id = {c["id"]: c for c in everything}
        told = {chat: [f"   - {self.when(r['at'])} | {self.message_text(r, by_id[chat], people, chars=READ_CHARS)}"
                       for r in rows] for chat, rows in news.items()}
        # Every unread message when they fit; else each chat its share, the newest first.
        room = shares({chat: sum(len(line) + 1 for line in some) for chat, some in told.items()}, NEWS_ROOM)
        for i, (n, c) in enumerate(page + further):
            if i == len(page):
                lines.append("Unread further down the list:")
            lines.append(f"{n}. {self.list_line(c, people, short=short)}")
            if c["id"] in told:
                kept, total = newest(told[c["id"]], room[c["id"]]), news[c["id"]][0]["total"]
                lines.append("   its unread messages, oldest first ("
                             + (f"all {total}" if len(kept) == total else
                                f"the newest {len(kept)} of {total}: app_action read item={n} shows more of them")
                             + "; read here, they stay unread in WhatsApp and no read receipt is sent):")
                lines += kept
        if end >= len(everything):
            lines.append("(the end of the list: that is every chat on the phone)")
        if differ := unread_differs(screen, everything):
            lines.append("WhatsApp's own rows on screen show unread differently for: " + "; ".join(differ)
                         + ". For those, go by Screen.")
        self.list_end = end
        return fit("\n".join(above + lines), limit=BLOCK_CHARS + (EXTRA_ROOM if above else NEWS_ROOM if news else 0))

    async def unread_messages(self, unread):
        """{chat id: its newest UNREAD_SHOWN unread messages, oldest first}: the ones after its read mark, each with
        `total`, how many there are."""
        if not unread:
            return {}
        marks = ",".join("?" * len(unread))
        rows = (await self.query(news=(f"""select * from (select x.*, row_number() over (partition by x.chat order by
                    x.sort_id desc) as rn, count(*) over (partition by x.chat) as total
                    from ({self.select()} join chat c on c._id=m.chat_row_id
                    where m.chat_row_id in ({marks}) and m.from_me=0 and coalesce(m.message_type,0) != {SYSTEM}
                    and m.sort_id > coalesce(c.last_read_message_sort_id, 0)) x) where rn <= ? order by sort_id""",
                [*(c["id"] for c in unread), UNREAD_SHOWN])))["news"]
        found = {}
        for row in rows:
            found.setdefault(row["chat"], []).append(row)
        return found

    def list_line(self, c, people, short=False):
        tags = [c["kind"]] + ([f"{c['members']} people"] if c["group"] and c["members"] else [])
        if c["given"]:
            tags.append(f"calls themselves {c['given']}")
        if c["unread"] > 0:
            tags.append(f"UNREAD: {c['unread']} new")
        elif c["unread"] < 0:
            tags.append("marked unread by the user")
        if c["archived"]:
            tags.append("archived")
        head = f'"{c["title"]}" ({", ".join(tags)})'
        if short or not c["last"]:
            return f"{head} | {self.when(c['active'])}"
        return f"{head} | {self.when(c['last']['at'] or c['active'])}, {self.message_text(c['last'], c, people, short=True)}"

    async def counts(self, ids):
        """{chat id: (messages on the phone, the oldest one's time)}: WhatsApp's own notices are not counted."""
        if not ids:
            return {}
        rows = (await self.query(n=("select chat_row_id as chat, count(*) as stored, min(timestamp) as oldest from message "
                                    f"where chat_row_id in ({','.join('?' * len(ids))}) and coalesce(message_type,0) != {SYSTEM} "
                                    "group by chat_row_id", list(ids))))["n"]
        return {row["chat"]: (row["stored"], row["oldest"]) for row in rows}

    async def page(self, chats, each):
        """{chat id: its newest `each` messages before its page mark, newest first}."""
        ids = [c["id"] for c in chats]
        marks = ",".join("?" * len(ids))
        before = " or ".join("(m.chat_row_id=? and m.sort_id < ?)" for chat in ids if self.views.get(chat))
        params = [value for chat in ids if self.views.get(chat) for value in (chat, self.views[chat])]
        plain = [chat for chat in ids if not self.views.get(chat)]
        where = " or ".join(part for part in (
            f"m.chat_row_id in ({','.join('?' * len(plain))})" if plain else "", before) if part)
        rows = (await self.query(rows=(f"""select * from (select x.*, row_number() over (partition by x.chat order by
                    x.sort_id desc) as rn from ({self.select()} where ({where}) and m.chat_row_id in ({marks})
                    and coalesce(m.message_type,0) != {SYSTEM}) x) where rn <= ? order by sort_id desc""",
                [*plain, *params, *ids, each])))["rows"]
        found = {}
        for row in rows:
            found.setdefault(row["chat"], []).append(row)
        return found

    async def members(self, chats):
        """The other people of the groups among `chats`: rows of (chat, jid, phone). The user's own row (WhatsApp
        keeps it under the server name lid_me) is left out."""
        groups = [c for c in chats if c["group"]]
        if not groups:
            return []
        return (await self.query(people=(
            f"""select c._id as chat, uj.raw_string as jid, pj.raw_string as phone from chat c
                join group_participant_user g on g.group_jid_row_id=c.jid_row_id
                join jid uj on uj._id=g.user_jid_row_id
                left join jid_map jm on jm.lid_row_id=g.user_jid_row_id left join jid pj on pj._id=jm.jid_row_id
                where c._id in ({','.join('?' * len(groups))}) and uj.server != 'lid_me'
                limit 5000""", [c["id"] for c in groups])))["people"]

    async def read_lines(self, chats, people):
        """The messages of the chats read asked for, from the phone's data. Nothing is opened: they stay unread."""
        rows, counts = await self.page(chats, MESSAGES_SHOWN), await self.counts([c["id"] for c in chats])
        who = {}
        for row in await self.members(chats):
            who.setdefault(row["chat"], []).append(self.named(people, row["jid"], row["phone"])[0])
        several = len(chats) > 1
        lines = [f"Read for you: {len(chats)} chat{'s' if several else ''}, from WhatsApp's data on the phone, not opened "
                 "(they stay unread, no read receipt was sent). WhatsApp keeps every message of a chat on the phone. "
                 f"They stay shown while you read others (the {READ_CHATS} read last). when | who: text"]
        told = {c["id"]: [f"   - {self.when(row['at'])} | "
                          f"{self.message_text(row, c, people, chars=READ_CHARS if several else TEXT_CHARS)}"
                          for row in reversed(rows.get(c["id"], []))] for c in chats}  # oldest first
        # A short chat is shown whole and leaves its room to the long ones.
        room = shares({chat: sum(len(line) + 1 for line in some) for chat, some in told.items()}, EXTRA_ROOM)
        for c in chats:
            stored, oldest = counts.get(c["id"], (0, None))
            names = who.get(c["id"], [])
            lines.append(f'{self.number(c["id"])}. "{c["title"]}" ({c["kind"]}'
                         + (f": {', '.join(names[:8])}" + (f" and {len(names) - 8} more" if len(names) > 8 else "") + ", you"
                            if names else "") + f"). {stored} message{'' if stored == 1 else 's'} on the phone"
                         + (f", back to {self.when(oldest)}" if stored else "") + ".")
            shown = newest(told[c["id"]], room[c["id"]])
            if shown:
                self.first_shown[c["id"]] = rows[c["id"]][len(shown) - 1]["sort_id"]
                earlier = await self.earlier(c["id"], self.first_shown[c["id"]])
                lines.append(f"   {'Its newest' if not self.views.get(c['id']) else 'Earlier:'} {len(shown)} messages, oldest first"
                             + (f"; {earlier} earlier ones are on the phone" + (" (app_action older shows them)"
                                                                               if c["id"] == self.reading[-1] else
                                                                               " (read it again, last, then older)")
                                if earlier else "; that is the start of the chat") + ":")
                # Where the unread ones start (rows are newest first, the lines oldest first).
                unread = [at for at, row in enumerate(rows[c["id"]][:len(shown)])
                          if c["unread"] > 0 and not row["from_me"] and row["sort_id"] > (c["read_to"] or 0)]
                if unread:
                    shown.insert(len(shown) - 1 - unread[-1], "   (unread from here)")
                lines += shown
            else:
                lines.append("   (no messages on the phone)")
        return [*lines, ""]

    async def earlier(self, chat, sort_id):
        return (await self.query(n=("select count(*) as n from message where chat_row_id=? and sort_id < ? "
                                    f"and coalesce(message_type,0) != {SYSTEM}", [chat, sort_id])))["n"][0]["n"]

    def match(self, word, extra=True):
        """The SQL for one search word in a message's words, and its parameters."""
        places = ["m.text_data", "mm.media_caption", "mm.media_name"]
        if extra and "message_template" in self.extras:
            places.append("tp.content_text_data")
        if extra and "message_text" in self.extras:
            places.append("lt.page_title")
        pattern = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        return "(" + " or ".join(f"{place} like ? escape '\\'" for place in places) + ")", [pattern] * len(places)

    async def search_lines(self, by_id, people):
        """Every message on the phone with all the words searched, newest first, numbered S1..."""
        words = self.searched.split()[:8]
        parts = [self.match(word) for word in words]
        where = " and ".join(sql for sql, _ in parts)
        params = [p for _, some in parts for p in some]
        listed = f"m.chat_row_id in (select c._id from chat c join jid j on j._id=c.jid_row_id where {LISTED})"
        got = await self.query(
            hits=(f"{self.select()} where {where} and {listed} and coalesce(m.message_type,0) != {SYSTEM} "
                  "order by m.sort_id desc limit ?", [*params, HITS_SHOWN]),
            total=(f"select count(*) as n from ({self.select()} where {where} and {listed} "
                   f"and coalesce(m.message_type,0) != {SYSTEM})", params))
        hits = [row for row in got["hits"] if row["chat"] in by_id]
        total = got["total"][0]["n"] if got["total"] else len(hits)
        self.hits = [(row["chat"], row["sort_id"]) for row in hits]
        lines = [f'Search for you: "{self.searched}" in every chat on the phone, from WhatsApp\'s data (it keeps every '
                 f"message on the phone, so this is all there is): {total} message{'' if total == 1 else 's'}"
                 + (f", the newest {len(hits)} shown (add a word to narrow it)" if total > len(hits) else "")
                 + (". Each hit is the message itself with when it was sent, to the minute (a date without a year is "
                    "this year): nothing more is needed to say where and when. app_action around item=N adds the "
                    "messages before and after hit SN, only when you need those. "
                    "SN. \"chat\" | when | who: text" if hits else ". Try other words: a search matches the words as written.")]
        for n, row in enumerate(hits, 1):
            c = by_id[row["chat"]]
            lines.append(f'S{n}. "{c["title"]}" ({c["kind"]}) | {self.when(row["at"])} | '
                         f"{self.message_text(row, c, people, chars=READ_CHARS, near=words[0])}")
        return [*lines, ""]

    async def near_lines(self, c, people):
        """The messages before and after the search hit around asked for."""
        chat, mark = self.near
        base = f"{self.select()} where m.chat_row_id=? and coalesce(m.message_type,0) != {SYSTEM}"
        got = await self.query(before=(f"{base} and m.sort_id < ? order by m.sort_id desc limit ?", [chat, mark, AROUND]),
                               after=(f"{base} and m.sort_id >= ? order by m.sort_id limit ?", [chat, mark, AROUND + 1]))
        rows = [*reversed(got["before"]), *got["after"]]
        lines = [f'Around the hit in "{c["title"]}" ({c["kind"]}): {len(rows)} messages, oldest first; the hit is marked >>. '
                 "when | who: text"]
        lines += [f"{'>>' if row['sort_id'] == mark else ' -'} {self.when(row['at'])} | {self.message_text(row, c, people)}"
                  for row in rows]
        return [*lines, ""]

    async def identify(self, screen, everything):
        """The chat on screen: by its title; when several chats share it, the one open_chat opened, else the one
        whose last messages are on screen. Raises when WhatsApp's data has nothing that fits."""
        header = next((el.label for el in screen.elements.values() if el.node.get("id") == "conversation_contact"), "")
        title = header.split(" · ")[0].strip()
        found = [c for c in everything if title and (norm(title) in c["names"] or (digits(title) and digits(title) in c["names"]))]
        if not found:
            raise HighwayError("the chat on screen is not in WhatsApp's data under the name it shows")
        if len(found) == 1:
            return found[0]
        if self.opened in [c["id"] for c in found]:
            return next(c for c in found if c["id"] == self.opened)
        words = norm(" ".join(el.label for el in screen.elements.values() if el.label))
        scores = {c["id"]: 0 for c in found}
        for chat, rows in (await self.page(found, 12)).items():
            scores[chat] = sum(1 for row in rows if len(norm(row["text"])) >= 12 and norm(row["text"])[:32] in words)
        best = max(found, key=lambda c: scores[c["id"]])
        if not scores[best["id"]] or sum(1 for s in scores.values() if s == scores[best["id"]]) > 1:
            raise HighwayError(f'{len(found)} chats are named "{title}" and the messages on screen do not tell which this is')
        return best

    async def chat_block(self, screen, everything, people, above):
        c = await self.identify(screen, everything)
        if self.chat != c["id"]:
            self.views.pop(c["id"], None)
        self.chat = c["id"]
        rows = (await self.page([c], MESSAGES_SHOWN)).get(c["id"], [])
        stored, oldest = (await self.counts([c["id"]])).get(c["id"], (0, None))
        names = [self.named(people, row["jid"], row["phone"])[0] for row in await self.members([c])]
        lines = [f'Chat on screen: "{c["title"]}" ({c["kind"]}'
                 + (f", {c['members'] or len(names) + 1} people: {', '.join(names[:8])}"
                    + (f" and {len(names) - 8} more" if len(names) > 8 else "") + ", you" if names else "")
                 + (f", calls themselves {c['given']}" if c["given"] else "") + "). "
                 f"WhatsApp keeps every message of a chat on the phone: {stored} here"
                 + (f", back to {self.when(oldest)}" if stored else "") + "."]
        if rows:
            self.first_shown[c["id"]] = rows[-1]["sort_id"]
            earlier = await self.earlier(c["id"], rows[-1]["sort_id"])
            lines.append(("Shown: the newest messages" if not self.views.get(c["id"]) else "Shown: earlier messages")
                         + ", oldest first" + (f"; {earlier} earlier ones are on the phone (app_action older shows them)"
                                               if earlier else "; that is the start of the chat")
                         + ". Your own messages say how far WhatsApp got with them. when | who: text")
            lines += [f"- {self.when(row['at'])} | {self.message_text(row, c, people, status=True)}" for row in reversed(rows)]
        else:
            lines.append("(no messages on the phone)")
        body = fit("\n".join(lines), keep_end=True)
        return ("\n".join(above) + "\n" + body) if above else body

    # --- acting -------------------------------------------------------------------------------------------

    async def act(self, action, item, text, items=()):
        if action == "open_chat":
            return await self.journal(f"app_action(open_chat, {item or text})", lambda: self.open_chat(item, text))
        if action == "read":
            numbers = list(dict.fromkeys([*(n for n in items if n), *([item] if item else [])]))
            return await self.journal(f"app_action(read, {', '.join(map(str, numbers)) or text})",
                                      lambda: self.read(numbers, text))
        if action == "search":
            return await self.journal(f"app_action(search, {text})", lambda: self.search(text))
        if action == "around":
            return await self.journal(f"app_action(around, {item})", lambda: self.around(item))
        if action == "older":
            return await self.journal("app_action(older)", self.older)
        if action == "list":
            return await self.journal("app_action(list)", self.back_to_list)
        return f"NOT RUN: WhatsApp's actions are read, search, around, open_chat, older and list, not {action!r}"

    def number(self, chat):
        return self.listed.index(chat) + 1 if chat in self.listed else 0

    def pick(self, everything, item, text):
        """(the chat meant by a number of the list App data showed, or by its name; else why not)."""
        if item:
            if not self.listed or item > len(self.listed):
                return None, f"NOT RUN: there is no item {item} in the list App data showed; use text=\"its name\""
            chat = next((c for c in everything if c["id"] == self.listed[item - 1]), None)
            return (chat, "") if chat else (None, "NOT RUN: that chat is no longer in WhatsApp's data")
        wanted, number = norm(text), digits(text)
        if not wanted:
            return None, ("NOT RUN: name the chat (text=\"its name\") or give numbers from App data's list (item=N, "
                          "items=[N, ...]); app_action list shows that list, with every unread message")
        exact = [c for c in everything if wanted in c["names"] or (number and number in c["names"])]
        found = exact or [c for c in everything if wanted in norm(c["title"]) or (c["given"] and wanted in norm(c["given"]))]
        if len(found) > 1:
            return None, ("NOT RUN: several chats match " + repr(text) + ": "
                          + "; ".join(f'"{c["title"]}" ({c["kind"]}, {self.when(c["active"])})' for c in found[:6])
                          + ". Use the full name, or item=N from App data's list")
        if not found:
            return None, ("NOT RUN: no WhatsApp chat matches " + repr(text) + ": name it as App data's list does, or "
                          "use item=N. A person with no chat yet is not in the list: start one on Screen (New chat)")
        return found[0], ""

    async def shown(self):
        """WhatsApp in front, opened when it is not: (which of its screens, or None when it did not come up)."""
        front = self.front(self.s.driver.screen)
        if front is None:
            result = await self.s.lane.run({"op": "launch", "package": PACKAGE})
            if not result.get("ok", True):
                return None
            return "opened"
        return front

    async def read(self, numbers, text):
        if len(numbers) > READ_CHATS:
            return f"NOT RUN: read takes at most {READ_CHATS} chats at once; read the first {READ_CHATS}, then the rest"
        everything, _, _ = await self.chats()
        chats = []
        for wanted in ([(n, "") for n in numbers] or [(0, text)]):
            chat, why = self.pick(everything, *wanted)
            if chat is None:
                return why
            if chat["id"] not in [c["id"] for c in chats]:
                chats.append(chat)
        new = [c["id"] for c in chats]
        front = await self.shown()
        if front is None:
            return "FAILED: WhatsApp did not open"
        if front != "opened" and self.reading[-len(new):] == new and not any(self.views.get(chat) for chat in new):
            return ("NOT RUN: App data already shows " + ", ".join(f'"{c["title"]}"' for c in chats)
                    + "; app_action older shows earlier messages of the one read last")
        kept = [chat for chat in self.reading if chat not in new]
        gone = kept[:max(0, len(kept) + len(new) - READ_CHATS)]
        self.reading = [*kept[len(gone):], *new]
        for chat in new:
            self.views.pop(chat, None)
        titles = {c["id"]: c["title"] for c in everything}
        return ("App data now shows " + ", ".join(f'"{c["title"]}"' for c in chats) + ", read from the phone's data, not "
                "opened (still unread in WhatsApp)"
                + (f", beside the {len(kept) - len(gone)} read before" if len(kept) > len(gone) else "")
                + ("; no longer shown (the ones read longest ago): " + ", ".join(f'"{titles.get(chat, "?")}"' for chat in gone)
                   if gone else "")
                + ("; WhatsApp was opened for it" if front == "opened" else ""))

    async def search(self, text):
        words = " ".join(str(text or "").split())
        if len(words) < 2:
            return "NOT RUN: search needs words: text=\"what to look for\""
        await self.check()
        front = await self.shown()
        if front is None:
            return "FAILED: WhatsApp did not open"
        self.searched, self.near, self.hits = words, None, []
        return (f'App data now shows every message on the phone with "{words}", newest first'
                + ("; WhatsApp was opened for it" if front == "opened" else ""))

    async def around(self, item):
        if not self.hits:
            return "NOT RUN: around takes a search hit: app_action search first, then around item=N of hit SN"
        if not item or item > len(self.hits):
            return f"NOT RUN: there is no hit S{item}; the search shows S1-S{len(self.hits)}"
        self.near = self.hits[item - 1]
        return f'App data now shows the messages around hit S{item} in "{self.titles.get(self.near[0], "?")}"'

    async def back_to_list(self):
        cleared = bool(self.reading or self.searched or self.near)
        self.reading, self.searched, self.near, self.hits, self.list_page = [], "", None, [], 0
        front = self.front(self.s.driver.screen)
        if front == "chat":
            await self.s.driver.device.key("back")
            return "went back from the chat: App data shows the chat list from its start once it is in front"
        if front is None:
            result = await self.s.lane.run({"op": "launch", "package": PACKAGE})
            if not result.get("ok", True):
                return "FAILED: WhatsApp did not open"
            return "opened WhatsApp: App data shows the chat list once its Chats tab is in front"
        if front == "other":
            self.list_asked = True
            return ("App data shows the chat list from WhatsApp's data, from its start (WhatsApp itself stays on the "
                    "screen it is on)")
        return "App data shows the chat list from its start" + (", without what read and search showed" if cleared else "")

    async def open_chat(self, item, text):
        everything, _, _ = await self.chats()
        chat, why = self.pick(everything, item, text)
        if chat is None:
            return why
        if self.front(self.s.driver.screen) == "chat" and self.chat == chat["id"]:
            return f'"{chat["title"]}" is already open: App data shows it'
        # WhatsApp has links for phone numbers only (none for a group, none for a number it hides), so its own
        # chat screen is started with the chat's id, the way its list opens it.
        result = await self.s.lane.run({"op": "open", "package": PACKAGE, "activity": ".Conversation",
                                        "extras": {"jid": chat["jid"]}})
        if not result.get("ok", True):
            return f"FAILED: WhatsApp did not open the chat: {result.get('summary') or 'no answer'}"
        self.opened = chat["id"]
        unread = f" (its {chat['unread']} unread messages are now marked read)" if chat["unread"] > 0 else ""
        return f'opened "{chat["title"]}" ({chat["kind"]}) on WhatsApp\'s screen{unread}: App data shows it'

    async def older(self):
        front = self.front(self.s.driver.screen)
        chat = self.chat if front == "chat" else self.reading[-1] if self.reading else None
        if chat is None:
            if front != "list" and not self.list_asked:
                return "NOT RUN: older works in a chat, after read, or on WhatsApp's chat list"
            if not self.listed or self.list_end >= len(self.listed):
                return ("nothing older: App data's chat list already reached its end (app_action list shows it from "
                        "its start again)")
            self.list_page = self.list_end
            return (f"App data now lists chats {self.list_end + 1}-{min(self.list_end + CHATS_PAGE, len(self.listed))} "
                    f"of {len(self.listed)}")
        mark = self.first_shown.get(chat)
        if not mark or not await self.earlier(chat, mark):
            return f'nothing older: App data already shows the start of "{self.titles.get(chat, "the chat")}"'
        self.views[chat] = mark
        return f'App data now shows the messages of "{self.titles.get(chat, "the chat")}" before the ones it showed'

    # --- words --------------------------------------------------------------------------------------------

    def message_text(self, m, c, people, short=False, chars=TEXT_CHARS, status=False, near=""):
        """One message as "who: text [extras]". `short` for the chat list's last message; `near`: keep the part of
        a long text around this word (a search hit)."""
        if m["from_me"]:
            who = "You"
        elif c["group"]:
            who = self.named(people, m.get("sender"), m.get("sender_phone"))[0]
        else:
            who = c["title"]
        kind = m.get("type") or 0
        words, buttons = interactive(m.get("ui"))
        buttons = " | ".join(part for part in (buttons, m.get("buttons")) if part)
        text = mentions(m.get("text") or m.get("template") or words, people)
        if kind == DELETED:
            body = "(deleted message)"
        elif kind == SYSTEM:
            body = "(a notice from WhatsApp itself: a security or group event)"
        elif kind == WAITING:
            body = "(waiting for this message: WhatsApp has not received it yet)"
        elif m.get("media") is not None or kind in MEDIA:
            body = f"({media(m, kind)})"
            words = m.get("media_caption") or text
            if words:
                body += f" {words}"
            if m.get("transcript"):
                body += f' (its transcript: "{clip(m["transcript"], 300)}")'
        elif m.get("lat") is not None:
            place = ", ".join(part for part in (m.get("place"), m.get("address")) if part)
            body = f"(location: {place + ', ' if place else ''}{m['lat']:.5f},{m['lng']:.5f})" + (f" {text}" if text else "")
        elif m.get("vcards"):
            cards = re.findall(r"^FN:(.+)$", m["vcards"], re.M)
            body = f"(contact card: {', '.join(name.strip() for name in cards[:6]) or '?'})"
        elif m.get("poll"):
            body = f"(poll: {text}: {m['poll']})"
        elif m.get("call") is not None:
            sort = "video call" if m.get("call_video") else "voice call"
            seconds = m.get("call_seconds") or 0
            body = (f"({sort}, {max(1, round(seconds / 60))} min)" if seconds
                    else f"({sort}, not answered)" if m["from_me"] else f"(missed {sort})")
        elif m.get("photos") is not None or m.get("videos") is not None:
            body = f"(album: {m.get('photos') or 0} photos, {m.get('videos') or 0} videos)" + (f" {text}" if text else "")
        else:
            body = text
        if m.get("link_title") and m["link_title"] not in body and not short:
            body += f" (link: {clip(m['link_title'], 120)})"
        if not body:
            body = f"(a message App data cannot read, kind {kind}: see Screen)"
        extras = []
        if buttons and not short:
            extras.append(f"its buttons: {clip(buttons, 200)}")
        if m.get("quote") is not None and not short:
            extras.append("replying to" + (" your" if m.get("quoted_mine") else "")
                          + (f' "{clip(mentions(m["quoted"], people), 90)}"' if m.get("quoted") else " an earlier message"))
        if not short:
            extras += [name for name in ("edited", "forwarded") if m.get(name)]
            if m.get("starred"):
                extras.append("starred")
            if m.get("reactions"):
                extras.append(f"reactions: {m['reactions']}")
            if status and m["from_me"] and kind not in (DELETED,) and m.get("status") in STATUS:
                extras.append(STATUS[m["status"]])
        body = cut_near(body, near, chars) if near else clip(body, 160 if short else chars)
        return f"{who}: {body}" + (f" [{'; '.join(extras)}]" if extras else "")


# --- helpers ------------------------------------------------------------------------------------------------

def digits(text):
    """A phone number's digits ("+1 415 555 0100" and "14155550100" are one), or "" for words."""
    text = str(text or "")
    found = re.sub(r"\D", "", text)
    return found if len(found) >= 7 and not re.search(r"[A-Za-z]", text) else ""


def media(m, kind):
    """A media message in words: what it is, its file's name, how long it runs."""
    mime = (m.get("mime_type") or "").lower()
    what = MEDIA.get(kind) or ("photo" if mime.startswith("image/") else "video" if mime.startswith("video/")
                               else "audio" if mime.startswith("audio/") else "file")
    if what == "audio" and "ogg" in mime:
        what = "voice message"
    parts = [what]
    if m.get("media_name") and what in ("document", "file", "audio"):
        parts.append(m["media_name"])
    if seconds := m.get("media_duration"):
        parts.append(f"{seconds // 60}:{seconds % 60:02d}")
    if m.get("media") is not None and not m.get("file_path") and what not in ("sticker",):
        parts.append("not downloaded")
    return ", ".join(parts)


def interactive(raw):
    """(the words, the buttons) of a business's message with buttons or a list, from the JSON WhatsApp keeps."""
    words, buttons = [], []
    for line in str(raw or "").split("\n"):
        try:
            data = json.loads(line) if line.strip() else None
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        for key in ("title", "content", "description", "footer", "footerText"):
            if isinstance(data.get(key), str) and data[key].strip() and data[key].strip() not in words:
                words.append(data[key].strip())
        for button in data.get("buttons") or []:
            if isinstance(button, dict) and button.get("displayText"):
                buttons.append(str(button["displayText"]))
        for section in data.get("sections") or []:
            for item in (section.get("items") or []) if isinstance(section, dict) else []:
                if isinstance(item, dict) and item.get("title"):
                    buttons.append(str(item["title"]))
    return " / ".join(words), " | ".join(buttons)


def shares(needs, room):
    """{key: the characters it gets of `room`}: what it needs when everything fits, else an equal share, with what
    the small ones leave passed on to the larger."""
    out, left = {}, room
    for key, need in sorted(needs.items(), key=lambda pair: pair[1]):
        out[key] = min(need, left // (len(needs) - len(out)))
        left -= out[key]
    return out


def newest(lines, room):
    """The last of `lines` (oldest first) that fit in `room` characters, at least one."""
    kept, used = [], 0
    for line in reversed(lines):
        if kept and used + len(line) + 1 > room:
            break
        kept.append(line)
        used += len(line) + 1
    return kept[::-1]


def mentions(text, people):
    """A group message's @<number> mentions as the names the user saved."""
    def name(match):
        for server in ("s.whatsapp.net", "lid"):
            entry = people.get(f"{match.group(1)}@{server}")
            if entry and (entry[0] or entry[1]):
                return "@" + (entry[0] or entry[1])
        return match.group(0)

    return re.sub(r"@(\d{7,20})", name, text or "")


def cut_near(text, word, chars):
    """A long text cut to `chars` around the first place `word` is in it."""
    text = " ".join(str(text or "").split())
    if len(text) <= chars:
        return text
    at = text.lower().find(word.lower())
    if at < chars * 2 // 3:
        return clip(text, chars)
    start = at - chars // 3
    return "…" + clip(text[start:], chars - 1)


def row_names(screen):
    """The chat names WhatsApp's list rows on screen show ("name · time · last message")."""
    return [el.label.split(" · ")[0].strip() for el in screen.elements.values()
            if el.node.get("id") == "contact_row_container" and el.label]


def unread_differs(screen, chats):
    """The chats whose row on screen says otherwise than App data about unread messages: a check of the unread
    count against what WhatsApp draws ("N unread messages" in the row)."""
    by_name = {}
    for c in chats:
        for name in c["names"]:
            by_name.setdefault(name, c)
    differ = []
    for el in screen.elements.values():
        if el.node.get("id") != "contact_row_container" or not el.label:
            continue
        name = el.label.split(" · ")[0].strip()
        c = by_name.get(norm(name)) or by_name.get(digits(name))
        said = re.search(r"(\d+) unread message", unread_words(el))
        if c is not None and c["unread"] >= 0 and (int(said.group(1)) if said else 0) != c["unread"]:
            differ.append(f'"{c["title"]}" (WhatsApp: {said.group(1) + " unread" if said else "read"})')
    return differ


def unread_words(el):
    """A list row's words with those of the nodes inside it (the unread badge is a child of the row)."""
    found = [el.label or ""]

    def walk(node):
        for key in ("text", "desc"):
            if node.get(key):
                found.append(str(node[key]))
        for child in node.get("c", []):
            walk(child)

    walk(el.node)
    return " ".join(found)


__all__ = ["WhatsApp"]
