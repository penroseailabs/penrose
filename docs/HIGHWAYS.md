# Highways: reading apps from their own data, and what else root gives

penrose works a phone the way a person does: it looks at the screen, taps, types and scrolls. That is general, and it
is slow where an app holds a lot: forty chats are forty openings, a long thread is a dozen scrolls, a search is a box,
a keyboard and a result list cut at two lines. The phone is rooted and runs the relay-bridge Xposed module, so the
app's own data is one read away. A **Highway** is that read, for one app: while the app is in front, the agent's
state carries "App data", the content of the screen taken from the app's own database, complete where the screen is
cut, with a few one-step actions beside it.

This document is the evaluation behind them (2026-12-03): which apps can have a Highway and which cannot, what was
built, what it measured, and what else root and Xposed give beyond taps, ranked by what it saves.

## The short version

- **What decides it is where the app keeps what it shows.** An app that keeps its content on the phone in a plain
  SQLite database can have a Highway. An app that draws its screens from its server each time cannot: its databases
  hold caches and analytics, not the catalog, the cart or the order. Most shopping, food, grocery, ride and travel
  apps are of the second kind.
- **Messaging is where it pays.** WhatsApp keeps every message on the phone; its Highway reads any chat, every unread
  message and a search of all chats in under a second, without opening anything, so nothing is marked read.
- **The saving is in model turns, not in milliseconds.** A tap costs 0.3 s; the turn that decides it costs 2 to 6 s.
  A read that replaces twelve turns of opening and scrolling with one is where the time goes: the two tasks measured
  below went from minutes to 45 s end to end, with the phone's own part under a second.
- **A Highway only reads.** Writing into an app's database is never done: the app's server would not know, and the
  app's own state would be corrupted. Sending, reacting and deleting stay on the app's interface, where the app's
  own checks run.

## How a Highway reads

`backend/app/gateway/app_data.py` copies the app's database to this computer with root (the main file and its
write-ahead log or journal), opens a working copy read-only and runs SELECTs on it. Nothing in the app is touched,
no lease on the phone is needed, and the copy is reused until the app writes again.

| Step | Cost |
| --- | --- |
| Check whether the app wrote since the last read (one `stat`) | about 60 ms |
| Copy a database again after a write | about 0.9 s per 33 MB |
| The WhatsApp queries for a chat list with every unread message | 17 ms |
| The WhatsApp queries for an open chat | 28 ms |
| For comparison: one `content query` to an Android provider over adb | about 1.1 s |

Each database of an app keeps its own copy (WhatsApp has two: messages in `msgstore.db`, names in `wa.db`).

A Highway class (`backend/app/highways/`) names the app's package and database, checks that the database still has
the tables and columns it reads (an app update may change them), builds the App data text for the screen in front,
and checks itself against that screen before it is shown. When anything fails, the agent is told in one line and
goes on from the screen as before. Everything the agent needs to know about a Highway is in the block itself, shown
only while that app is in front; the shared prompts stay the same for every app.

## Which apps can have one

Surveyed on the test phone by listing every installed app's databases and reading their tables. "On the phone" means
the content the app shows is in a database SQLite can read.

| App or kind | Where its content lives | Verdict |
| --- | --- | --- |
| WhatsApp | `msgstore.db`: every message, chat, group member, reaction, call, poll; `wa.db`: names. Plain SQLite. | **Built.** All of it readable; search is local in the app too, so SQL search is the same search. |
| Microsoft Teams | `SkypeTeams_<id>.db`: what it has synced. | **Built earlier.** Reads what the phone holds, opens a chat to make Teams load the rest. |
| Contacts, calendar, call log, SMS, downloads, media | Android's provider databases (`contacts2.db`, `calendar.db`, `calllog.db`, `mmssms.db`, `downloads.db`, MediaStore). | **Readable, worth building as a look-up**, not as a screen block: "what is Ana's number", "what is on Thursday". Twenty times faster through the copy than through `content query`. |
| Google Messages (SMS/RCS) | `bugle_db`: conversations, messages, participants. | **Readable.** Same shape as WhatsApp; the test phone has no SIM, so it was empty and not built. |
| Play Store | `library.db`, `localappstate.db`: what the account owns and what is installed. | Readable; already answered by `look_up apps`. |
| Chrome | `History`, `Web Data` under `app_chrome/Default`. | Readable; history search is built (`gateway/history.py`). |
| Gmail | `bigTopDataDB`: about the 200 newest threads, as protobuf blobs. | **No.** A cache, not the mailbox; search runs on Google's servers. The home app's Gmail queue and the app's own search stay the way. |
| Google Calendar, Maps, Photos, YouTube, Docs | Protobuf stores and sync caches. | **No.** Not SQL-readable rows; Calendar's events are in Android's `calendar.db` above. |
| Outlook | Its mail store is a format of its own (HxStore); SQLite holds only a body cache. | **No.** |
| Shopping (Amazon and two others) | Widget and layout caches, a WebView's storage. | **No.** The catalog, prices, cart and orders come from the server on every screen. |
| Food and grocery delivery (three apps) | Analytics queues; a cart table that is empty until checkout. | **No.** |
| Travel and home services (two apps) | Mostly empty tables. | **No.** |
| Signal | SQLCipher, key in the Android keystore. | **Not by copying.** Readable only from inside the app's process (see "In-process SQL" below). |
| Telegram | `cache4.db`: SQLite, but each message is a serialized blob in Telegram's own format. | **Hard.** Chats and unread counts are plain columns; message text needs a decoder for that format. Not installed here, not verified. |
| Instagram, Messenger, Slack, Snapchat, X | Not installed on the test phone. | **Unverified.** Instagram and Messenger keep message caches in SQLite; expect the Teams shape (what is synced, not everything). |

The rule that comes out of it: **a Highway is for apps whose content is the user's own and stored on the phone**:
conversations, contacts, calendars, files. For an app that is a window on a server's catalog, the faster reads are
the ones already built on the screen side: a web page read whole (Page text), deep links, and one look that reads
a whole list.

### The general form: show the agent the tables and let it write the SQL (evaluated 2026-12-04, not built)

The idea: no per-app code. The agent is shown an app's databases and tables and runs its own SELECT. Designed
(two `app_action` actions, `tables` and `query`, on the gateway's read-only copy) and dropped before it was applied,
on what a survey of the test phone showed:

- 55 packages keep databases and nearly all are plain SQLite, so reading is never the obstacle. What they hold is:
  shopping and food apps keep megabytes of screen layouts and analytics queues, nothing a question is about.
- Where there is content, its meaning is not in the schema. Android's calendar storage held 292 events where the
  Calendar app's own store (protobuf) held 613, and a repeating event is one row with a rule: a date-range query
  answers "nothing that day" with full confidence and is wrong.
- Several apps keep sign-in tokens in plain tables. Hiding them from the agent is a guess by column name and shape.
- Rules that are not in the tables are lost: WhatsApp's locked chats are a column a hand-written Highway honours
  and a free SELECT does not.
- A tool the state does not point at goes unused (an earlier list-reading tool: 16 calls in 16,800 turns); a
  pointer shown in every app changes what the agent does in all of them.

What is left for it is small: contacts, the call log, the Play library, the media index, and apps that are
local-first (notes, to-dos, budgets), plus counting questions taps cannot answer. Not enough for a mechanism
shown in every app. A Highway per widely used app stays the way; the provider look-up below covers contacts and
the call log.

## The WhatsApp Highway

`backend/app/highways/whatsapp.py`, with `backend/tests/test_highways_whatsapp.py` (a made-up database of the same
shape).

**What the agent sees with WhatsApp in front:**

- On the chat list: every chat on the phone, newest first, with its kind (1:1, group with its head count, business),
  its last message, and **every unread message of every unread chat inline**. Unread chats further down than the
  page are listed too. When there are more unread messages than fit, each chat gets a share by need and says how
  many it has.
- In a chat: its newest 40 messages with who wrote each, replies with what they answer, media with captions and
  transcripts, calls, polls, reactions, a business's buttons, and for the user's own messages how far WhatsApp got:
  not sent yet, sent, delivered, read. That last tag is how a send is confirmed without a second look.
- On any other WhatsApp screen: one line on what works from there.

**Actions (`app_action`), each one step:**

| Action | What it does |
| --- | --- |
| `read` (`items=[…]` or `text="name"`) | Shows up to 8 chats' messages from the data, with a mark where the unread ones start. Nothing is opened: they stay unread and no read receipt goes out. |
| `search` (`text="words"`) | Every message on the phone with all the words, any chat, newest first, with chat, sender and the minute it was sent. Works from any app. |
| `around` (`item=N`) | The messages before and after search hit N. |
| `older` | Earlier messages of the chat on screen or read last; the next page of the list. |
| `open_chat` (`item=N` or `text="name"`) | Opens the chat on WhatsApp's own screen, from anywhere, in about 250 ms: WhatsApp's chat screen is started with the chat's id, so it works for groups and hidden numbers that have no link. Only for doing something in the chat. |
| `list` | The chat list from its start, clearing what read and search showed. |

**What it never shows or does:** chats the user locked (the Highway refuses to read at all when a WhatsApp update
removes the lock column, rather than guess), chats WhatsApp itself hides, and any write.

**Checked against the screen:** the chat names on screen must be in the data, the chat on screen is found by its
title (two chats with one name are told apart by the messages on screen, else the Highway says it cannot tell), and
where WhatsApp's own rows show unread differently, the block says to go by the screen for those.

### Measured on the test phone

Two tasks through the running app, the same model for every run. Times are end to end, the planner's turns
included.

| Task | Without App data | With it |
| --- | --- | --- |
| "Search my WhatsApp messages for a word: which chat has the newest, and when exactly?" | 120 s, 12 phone-agent turns, through WhatsApp's search box. Answer: the chat and the date; the time of day is not on WhatsApp's result row. | 45 s, 5 turns. The search itself took 0.9 s, WhatsApp's launch included. Answer: chat, date and minute, and that there were two hits. |
| "What are my unread WhatsApp messages? One line per chat, mark nothing read." | Not measured by tapping: opening a chat is the only way the screen shows more than a preview, and it marks the chat read. | 45 s, 6 turns, 8 chats. The unread counts in WhatsApp's database were identical before and after. |

The first build of the unread task took 265 s: the list showed five unread messages per chat, the agent went after
the rest with `read` and `older` and went round in circles. Showing every unread message in the list, sharing room
by need and marking where unread starts took it to 45 s. The lesson for the next Highway: **put the answer to the
common question in the first block**; every action the agent has to choose is a turn, and a chance to loop.

### Limits

- **A large message store.** The test phone's is 4 MB. A store of several hundred MB is copied again after each
  write-ahead-log checkpoint, at about a second per 33 MB. That is the case for in-process SQL below.
- **Search matches text as written**: message text, captions, file names, link titles and business templates; not
  the words inside a business's button messages, not transcripts of pictures. No stemming: "order" finds "ordered",
  "ordering" does not find "order".
- **Only chats.** Updates, Communities and the Calls tab are not read.
- **A phone that just woke** may not have received its newest messages yet; the block says what the phone holds, and
  the screen check catches a list that moved.

## Beyond taps: what root and Xposed give

Ranked by how many model turns each saves; a model turn is 2 to 6 s, a phone action 0.1 to 0.5 s.

| Lever | What it replaces | State |
| --- | --- | --- |
| **Read from the app's data** (Highways) | Opening and scrolling to read; an app's search box | Built: Teams, WhatsApp. Next: Google Messages, the provider look-up. |
| **Jump to a screen** (links, an app's own activity started with extras, app shortcuts) | Navigating to it: 3 to 6 turns | Built: `open_link`, and `open` with an activity and text extras on the ops lane (`bridge/ops.py`), used by `open_chat`. An app's exported activities and shortcuts could be listed for the agent per app. |
| **One call with a known outcome** (`app_action`, `type_and_submit`, bursts) | A turn per tap, and a look after each | Built. Each new Highway action should end in a state the data confirms. |
| **Outcomes from data instead of a look** | "Did it send?" checks: 1 to 2 turns | Built for WhatsApp (status tags). General form: the bridge reports a database write as an event, so `wait_for` wakes on "the message row appeared" instead of on pixels. Not built. |
| **Read a web page whole** (Page text, read by the runtime each turn; Chrome over DevTools) | Scrolling a page | Built; this is the lever for server-driven shopping and booking sites. |
| **Notifications as events** | Opening an app to see what arrived | Built (`notifications.py`). |
| **In-process SQL through the bridge** | The copy for large databases; reading SQLCipher stores (Signal) | Not built. The Xposed module already runs inside each app; a `query` command there would run the SELECT on the app's own open connection: no copy, encrypted stores readable, cost independent of size. The largest single step after this one. |
| **Reply from the notification** (RemoteInput) | Opening the chat to answer | Not built, not tested. Works for any messenger that offers "Reply" on its notification; it is the app's own send path, so the server sees it. |
| **Share intents with the target chosen** | The share sheet: 2 to 4 turns | Partly (`put_on_phone` and the app's own pickers). Direct-share targets could be read and chosen by name. |
| **An app's network traffic** (OkHttp hooks) | Reading server-driven apps | Tried 2026-11-22: failed on 7 of 7 apps (pinned or non-OkHttp stacks, obfuscation). Not worth more. |
| **Two apps at once** (second display) | Waiting on one app | Probed 2026-11-12: works in principle, fragile. Shelved. |

What stays off the list on purpose: writing to an app's database or preferences to make something happen, calling an
app's private server API with its tokens, and hiding root from an app that checks for it. The first corrupts state
the server owns, the second is acting outside what the app lets its user do, the third is asked for by the user case
by case.

## Next steps, in order of value

1. **Google Messages Highway**, on a phone with a SIM: same block and actions as WhatsApp (`bugle_db`).
2. **Provider look-up**: contacts, calendar events and the call log answered from their databases in one read, as
   part of `look_up`, so "text Ana that I'm late" has her number and chat before the phone agent starts.
3. **In-process SQL in the bridge**: removes the copy, opens Signal, and gives write events for waits.
4. **Telegram**, once the message format is decoded; until then its chat list and unread counts alone.
5. **A screen index per app**: exported activities and shortcuts as named jumps the agent can take.

## Trying it

Ask penrose anything that reads WhatsApp:

- "What are my unread WhatsApp messages?"
- "Search WhatsApp for the plumber's quote and tell me the amount and when it was sent."
- "What did the lake house group decide about Friday?"
- "Tell Ana on WhatsApp I'm running ten minutes late" (meant to open her chat by id, send on the screen and confirm
  from the data that it was delivered; opening by id and the status tags were tested, a send was not run live in
  this evaluation).

The phone agent's steps show as "Searching messages for …", "Reading chats" and "Opening a chat" in the task's
activity. A line "App data (WhatsApp): not available this turn (…)" in its state means the Highway stood down and
the screen was used; the reason is in the run's log as `runtime: WhatsApp App data unavailable: …`.

```bash
cd backend && ../.venv/Scripts/python -m pytest tests/test_highways.py tests/test_highways_whatsapp.py -q
```
