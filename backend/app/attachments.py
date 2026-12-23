"""Files on a message: photos and documents the user gives penrose to read, files the user puts on the phone, pictures
of QR codes to open on the phone, and what penrose itself keeps for the chat (`keep`: a call's recording; `write`: a
file it wrote).

An upload (api/uploads.py) is a row here from the first chunk. It is `done` once its bytes are all there and it has
been looked at (a photo is made a JPEG, a document's text is read out, a QR code is read, a phone file is pushed to
the phone), and
`sent` once a message carries it. Every file is the same kind of thing to the agents: a `file:N` they are told
about in the message they read. Nothing here knows what an agent will do with it.

Files live under `<user dir>/uploads/<chat id>/`; the phone's copy is in one folder, `PHONE_FOLDER`, where Files,
Photos and every app's picker find it.
"""

import asyncio
import base64
import codecs
import io
import json
import re
import time
import zipfile
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree

import httpx

from .config import settings
from .errors import DeviceError

CHUNK = 512 * 1024  # what the window sends at a time: raw, so about 700 KB as base64, well under a tunnel frame
READ_LIMIT = 25 * 1024 * 1024  # a photo or document penrose reads
PHONE_LIMIT = 300 * 1024 * 1024  # a file put on the phone
PARTIAL_DAYS = 1  # an upload nobody finished is dropped after this long
TEXT_CHARS = 40_000  # what is kept of one document's text, to list it and to print it
EXCERPT_CHARS = 2_000  # of each of the chat's documents, in every decision; the rest is read by opening it (`opened`)
READ_CHARS = 24_000  # one part of a document an agent opens; the files that come with a message share one
SCAN_PAGES = 5  # one part of a PDF that is pictures of pages (a scan)
# What one request to a model can carry: pictures past these are left for a call of their own, and the agent is told.
PICTURES_AT_ONCE = 10
PICTURE_BYTES_AT_ONCE = 20_000_000
MAX_FILES = 10  # on one message
PHONE_FOLDER = "/sdcard/Download/penrose"
# A photo penrose reads is kept as sharp as a model can read it: small print in a screenshot or on a document is
# what the user sent it for. 2576 px is the longest side the current vision models take at full detail (a phone's
# screenshot is under it and is kept whole); a larger photo is made that size.
PHOTO_SIDE = 2576
PHOTO_QUALITY = (92, 85, 75)  # the first that fits PHOTO_BYTES, with full colour detail (no chroma subsampling)
PHOTO_BYTES = 3_500_000  # of one photo: under what a model's API takes for an image, as base64 too

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic", ".heif"}
TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".log", ".yaml", ".yml", ".ini", ".rtf"}
DOCUMENT_EXTENSIONS = TEXT_EXTENSIONS | {".pdf", ".docx"}

# A picture of a QR code (a menu's, a payment's, a sign-in's): read on the computer when it arrives, and opened on the
# phone when the message that carries it reaches the task (runtime/runner.open_codes), as the phone's camera would.
# The phone (an emulator) has no camera to point at it. What it says is kept as the row's `text`.
QR = "qr"
QR_CHARS = 2000  # of what one code says: what a link the phone opens may be (bridge/ops.py op_open)

# A file penrose wrote itself (`write`, the orchestrator's write_file): its purpose, the source of the chat
# message that shows it (a card that saves it, frontend components/Attachments.tsx), what it may be, and the most
# one holds. Each is written as text. A PRINTED one (.pdf) is written as an .html page and kept as the desktop
# app's print of that page (`pdf_of`); the page stays its text, so it is read back and written again like the rest.
WRITTEN = "written"
WRITTEN_SOURCE = "File"
WRITTEN_MIMES = {
    ".html": "text/html", ".htm": "text/html", ".md": "text/markdown", ".txt": "text/plain", ".csv": "text/csv",
    ".tsv": "text/tab-separated-values", ".json": "application/json", ".xml": "application/xml",
    ".ics": "text/calendar", ".vcf": "text/vcard", ".pdf": "application/pdf",
}
WRITTEN_CHARS = 400_000
PRINTED = {".pdf"}
PAGE_BYTES = 1_400_000  # of a page to print: what the desktop app takes (desktop/src/pdf.js MAX_HTML)
PDF_BYTES = 2_500_000  # of its PDF: the card that saves it gets it whole, as base64 in one frame of the phone app's tunnel
# A page (.html, or the page a .pdf is printed from) shows pictures by ref: `<img src="image:17">` for one a subagent
# clipped, `file:12` for a photo of the chat. `with_pictures` puts each in the page as a data: URL, so the page stays
# one file that loads nothing, and the file kept holds them; its text keeps the refs, short, for writing it again.
PAGES = {".html", ".htm", *PRINTED}
PAGE_PICTURE = re.compile(r"""(\bsrc\s*=\s*["']?|\burl\(\s*["']?)(image|file):(\d+)""", re.IGNORECASE)
PAGE_PICTURE_SIDE = 1200  # a picture in a page: sharp on a phone and on a laptop, about 100-200 KB
PAGE_WITH_PICTURES_BYTES = PDF_BYTES  # the card that saves a page gets it whole, in one frame of the phone app's tunnel

# What an agent is told once a message puts files on the phone: where the folder is in Files.
FILES_HINT = (
    "On the phone, open_link with that path opens the file in its app. The Files app opens at the folder with: adb shell am start -a android.intent.action.VIEW -t vnd.android.document/"
    "directory -d content://com.android.externalstorage.documents/document/primary%3ADownload%2Fpenrose"
)


class Rejected(ValueError):
    """An upload or a message that cannot be taken, in words for the user."""


def folder(chat_id):
    return settings.user_dir / "uploads" / chat_id


def safe_name(name):
    """A file name as one plain path component: no directories, no control characters, a sane length."""
    name = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "", str(name or "")).replace("\\", "/").rsplit("/", 1)[-1].strip(" .")
    if len(name) > 120:
        stem, dot, ext = name.rpartition(".")
        name = (stem[: 115 - len(ext)] + dot + ext) if dot and len(ext) < 12 else name[:120]
    return name or "file"


def extension(name):
    return Path(name).suffix.lower()


def kind_of(name, mime=""):
    if (mime or "").startswith("image/") or extension(name) in IMAGE_EXTENSIONS:
        return "image"
    if extension(name) in DOCUMENT_EXTENSIONS or (mime or "").startswith("text/"):
        return "document"
    return "file"


def ref(row):
    return f"file:{row['id']}"


def size_text(size):
    size = float(size or 0)
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" or size >= 100 else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


# --- the rows ------------------------------------------------------------------------------------------------


def begin(store, chat_id, name, size, mime, purpose):
    """A new upload; returns its row. Raises Rejected when this chat or purpose cannot take it."""
    name = safe_name(name)
    if purpose not in ("read", "phone", QR):
        raise Rejected("An upload is for penrose to read, for the phone, or a QR code to open on the phone.")
    kind = kind_of(name, mime)
    if purpose == "read" and kind == "file":
        raise Rejected("penrose reads photos and documents (PDF, Word, text). To give it any other file, use Upload to phone.")
    if purpose == QR and kind != "image":
        raise Rejected("A QR code comes as a picture: a photo or a screenshot of it.")
    if size < 1:
        raise Rejected("That file is empty.")
    limit = PHONE_LIMIT if purpose == "phone" else READ_LIMIT
    if size > limit:
        raise Rejected(f"That file is {size_text(size)}; the most for this is {size_text(limit)}.")
    sweep(store)
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row_id = db.execute(
            "INSERT INTO attachments(chat_id,name,mime,kind,size,purpose,created) VALUES (?,?,?,?,?,?,?)",
            (chat_id, name, (mime or "")[:100], kind, size, purpose, time.time()),
        ).lastrowid
        path = folder(chat_id) / f"{row_id}-{name}.part"
        db.execute("UPDATE attachments SET path=? WHERE id=?", (str(path), row_id))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return get(store, row_id)


def keep(store, chat_id, path, name, mime, kind, purpose, note=""):
    """A file penrose made for the chat (a call's recording, runtime/call.py), whole at `path` in the chat's folder:
    its row, done and sent, so it is shown, served and deleted with the chat like any other, and the agents can name
    it (`file:N`, e.g. to put it on the phone)."""
    path = Path(path)
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row_id = db.execute(
            "INSERT INTO attachments(chat_id,name,mime,kind,size,purpose,path,note,created,done,sent) "
            "VALUES (?,?,?,?,?,?,?,?,?,1,1)",
            (chat_id, safe_name(name), mime, kind, path.stat().st_size, purpose, str(path), note, time.time()),
        ).lastrowid
    return get(store, row_id)


def page_pictures(page):
    """The refs of the pictures a page shows ("image:17", "file:12"), in order, each once."""
    return list(dict.fromkeys(f"{m.group(2).lower()}:{m.group(3)}" for m in PAGE_PICTURE.finditer(page)))


def with_pictures(page, jpeg_of):
    """The page with each picture it shows by ref put in it as a data: URL (PAGE_PICTURE). `jpeg_of(ref)` gives
    the picture as image bytes, or None when there is no such picture. Raises Rejected, in words the orchestrator
    reads, for refs it has no picture for and for a page that grows too big to hand over whole."""
    refs = page_pictures(page)
    if not refs:
        return page
    urls, missing = {}, []
    for ref in refs:
        data = jpeg_of(ref)
        if not data:
            missing.append(ref)
            continue
        jpeg = thumb(io.BytesIO(data), PAGE_PICTURE_SIDE)
        urls[ref] = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
    if missing:
        raise Rejected(f"The page shows {', '.join(missing)}, which this task has no picture for. A page shows the "
                       "pictures in `pictures` (image:N) and the chat's photos (file:N), by those refs.")
    out = PAGE_PICTURE.sub(lambda m: m.group(1) + urls[f"{m.group(2).lower()}:{m.group(3)}"], page)
    if len(out.encode("utf-8")) > PAGE_WITH_PICTURES_BYTES:
        raise Rejected(f"With its pictures the page comes to {size_text(len(out.encode('utf-8')))}; the most is "
                       f"{size_text(PAGE_WITH_PICTURES_BYTES)}. Show fewer pictures.")
    return out


def write(store, chat_id, name, text, printed=None):
    """A file penrose wrote for the chat (the orchestrator's write_file): kept like any file of the chat
    (`keep`), with its text, which the agents read again when the user wants it changed (`sent_documents`).
    `printed`: the bytes to keep in place of the text: a page's print as a PDF (`pdf_of`), or the page with its
    pictures in it (`with_pictures`)."""
    name = safe_name(name)
    path = folder(chat_id) / WRITTEN / f"{time.time_ns()}-{name}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8") if printed is None else printed)
    row = keep(store, chat_id, path, name, WRITTEN_MIMES.get(extension(name), "text/plain"), "document", WRITTEN)
    update(store, row["id"], {"text": text})  # whole: it is what the file is written again from
    return get(store, row["id"])


async def pdf_of(page):
    """The .html page `page` as a PDF: printed by the desktop app's own browser (desktop/src/pdf.js, where the page
    runs no script and fetches nothing), so it looks as the page does, in any language. Raises Rejected, in words
    the orchestrator reads in its journal."""
    if not (settings.desktop_control_url and settings.desktop_pdf_token):
        raise Rejected("A PDF is printed by the penrose app on the computer, which is not running here. "
                       "Write it as an .html page instead.")
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            reply = await client.post(
                f"{settings.desktop_control_url}/pdf", content=page.encode("utf-8"),
                headers={"Authorization": f"Bearer {settings.desktop_pdf_token}",
                         "Content-Type": "text/html; charset=utf-8"})
    except httpx.HTTPError:
        raise Rejected("The penrose app did not answer, so the PDF was not made. Write it once more.") from None
    if reply.is_error or not reply.content.startswith(b"%PDF"):
        try:
            why = str(reply.json().get("error") or "")
        except (ValueError, AttributeError):
            why = ""
        raise Rejected(f"The page could not be printed to a PDF. {why}".strip())
    if len(reply.content) > PDF_BYTES:
        raise Rejected(f"The PDF came to {size_text(len(reply.content))}; the most is {size_text(PDF_BYTES)}. "
                       "Write it shorter, or with smaller pictures.")
    return reply.content


def get(store, attachment_id, chat_id=None):
    rows = store.rows("SELECT * FROM attachments WHERE id=?" + (" AND chat_id=?" if chat_id else ""),
                      (attachment_id, chat_id) if chat_id else (attachment_id,))
    return rows[0] if rows else None


def sweep(store):
    """Drop the uploads nobody finished, a day after they began."""
    old = store.rows("SELECT id,path FROM attachments WHERE done=0 AND created<?", (time.time() - PARTIAL_DAYS * 86400,))
    for row in old:
        Path(row["path"] or "").unlink(missing_ok=True)
        store.execute("DELETE FROM attachments WHERE id=?", (row["id"],))


def received(row):
    path = Path(row["path"] or "")
    return path.stat().st_size if path.exists() else 0


def write_chunk(row, offset, data):
    """One chunk, at `offset`: a chunk already there is written again, one beyond what has arrived is refused
    (Rejected, with how much has). Returns how much has arrived."""
    have = received(row)
    if offset > have:
        raise Rejected(f"received:{have}")
    if offset + len(data) > row["size"]:
        raise Rejected("That is more data than the file's size.")
    with open(row["path"], "r+b") as f:
        f.seek(offset)
        f.write(data)
    return max(have, offset + len(data))


def view(row):
    """A file as the window reads it."""
    return {
        "id": row["id"], "ref": ref(row), "name": row["name"], "kind": row["kind"], "mime": row["mime"],
        "size": row["size"], "purpose": row["purpose"], "phone_path": row["phone_path"] or None,
        "w": row["w"], "h": row["h"], "detail": row["note"] or "",
    }


def views(store, ids):
    """The files of one message (a JSON list of ids, or None), in order."""
    ids = json.loads(ids) if isinstance(ids, str) else (ids or [])
    if not ids:
        return []
    found = {r["id"]: r for r in store.rows(f"SELECT * FROM attachments WHERE id IN ({','.join('?' for _ in ids)})", ids)}
    return [view(found[i]) for i in ids if i in found]


def rows_of(db, ids):
    """The files a message carries (a JSON list of ids, or None), as rows, in order."""
    ids = json.loads(ids) if isinstance(ids, str) else (ids or [])
    if not ids:
        return []
    found = {r["id"]: dict(r) for r in db.execute(f"SELECT * FROM attachments WHERE id IN ({','.join('?' for _ in ids)})", ids)}
    return [found[i] for i in ids if i in found]


def views_for(store, messages):
    """Each message dict gets its `attachments` as the window reads them (a list, empty for most), in one query."""
    wanted = {i for m in messages for i in json.loads(m.get("attachments") or "[]")}
    found = {}
    if wanted:
        found = {r["id"]: view(r) for r in store.rows(
            f"SELECT * FROM attachments WHERE id IN ({','.join('?' for _ in wanted)})", list(wanted))}
    for m in messages:
        m["attachments"] = [found[i] for i in json.loads(m.get("attachments") or "[]") if i in found]
    return messages


def brief(store, ids):
    """The files a message carried, as the agents read them in the conversation: `file:3 menu.jpg`, and where on
    the phone a file went."""
    ids = json.loads(ids) if isinstance(ids, str) else (ids or [])
    found = {r["id"]: r for r in store.rows(f"SELECT * FROM attachments WHERE id IN ({','.join('?' for _ in ids)})", ids)} if ids else {}
    return [f"{ref(found[i])} {found[i]['name']}" + (f" (on the phone: {found[i]['phone_path']})" if found[i]["phone_path"] else "")
            for i in ids if i in found]


def claim(db, chat_id, ids):
    """The rows of the files a message carries, in the order given, checked: each belongs to this chat and is done.
    Raises Rejected."""
    ids = list(dict.fromkeys(ids))
    if len(ids) > MAX_FILES:
        raise Rejected(f"A message can carry {MAX_FILES} files at most.")
    if not ids:
        return []
    found = {r["id"]: dict(r) for r in db.execute(
        f"SELECT * FROM attachments WHERE chat_id=? AND id IN ({','.join('?' for _ in ids)})", (chat_id, *ids))}
    missing = [i for i in ids if i not in found or not found[i]["done"]]
    if missing:
        raise Rejected("A file on this message is not ready or no longer exists.")
    return [found[i] for i in ids]


def mark_sent(db, ids):
    if ids:
        db.execute(f"UPDATE attachments SET sent=1 WHERE id IN ({','.join('?' for _ in ids)})", ids)


# --- what an agent reads about them -----------------------------------------------------------------------


def note(rows):
    """The lines a task reads with the user's words: one per file, the same for every kind."""
    lines, on_phone = [], False
    for row in rows:
        if row["purpose"] == "phone":
            on_phone = True
            lines.append(f"📎 The user uploaded {row['name']} ({size_text(row['size'])}) to the phone: "
                         f"{row['phone_path']} ({ref(row)})")
        elif row["purpose"] == QR:
            lines.append(f"📎 A QR code the user sent to open on the phone ({ref(row)}) says: {row['text']}. It is "
                         "opened on the phone as this message arrives: `qr_opened` says what opened")
        else:
            what = "photo" if row["kind"] == "image" else (row["note"] or "document")
            lines.append(f"📎 {row['name']} ({what}, {ref(row)}), attached for you to read")
    if on_phone:
        lines.append(FILES_HINT)
    return "\n".join(lines)


def with_note(content, rows):
    """What the task is given: the user's words, then what they attached."""
    text = note(rows)
    return "\n\n".join(part for part in (content.strip(), text) if part) if text else content


def title_of(content, rows):
    """A chat's first title: the words, or the first file when there are none."""
    return content.strip() or (f"📎 {rows[0]['name']}" if rows else "")


def sent_documents(store, chat_id):
    """The chat's documents for the agents, in every decision: each one's text when it is short, else how it begins,
    marked `cut` (the whole is read by opening it, `opened`). The user's, and the files penrose wrote (`write`),
    marked `written_by_you`."""
    rows = store.rows(
        "SELECT id,name,substr(text,1,?) AS text,length(text) AS chars,purpose FROM attachments WHERE chat_id=? AND "
        "purpose IN ('read','written') AND kind='document' AND sent=1 AND text<>'' ORDER BY id", (EXCERPT_CHARS, chat_id))
    return [{"ref": f"file:{row['id']}", "name": row["name"], "text": row["text"],
             **({"written_by_you": True} if row["purpose"] == WRITTEN else {}),
             **({"cut": True} if row["chars"] > EXCERPT_CHARS else {})} for row in rows]


def phone_files(store, chat_id):
    """The chat's files that are on the phone, for the agents' briefs."""
    return [{"ref": f"file:{r['id']}", "name": r["name"], "path": r["phone_path"]} for r in store.rows(
        "SELECT id,name,phone_path FROM attachments WHERE chat_id=? AND sent=1 AND phone_path<>'' ORDER BY id",
        (chat_id,))]


# A file an agent reads is opened for one decision and then put away: the ones that come with a message as it arrives,
# any other when the agent asks (the orchestrator's read_file). The models' APIs differ in the files they take (PDFs on
# some, Word on others), and all of them take text and pictures, so every type comes down to those two here: a photo is
# a picture, a document is its text, a scan is pictures of its pages. A new type to read is one more case in `part_of`.


def arrived(store, ids):
    """What to open of the files `ids` that a message brought for reading: [{"ref", "part", "chars"}]. Documents that
    come together share READ_CHARS."""
    if not ids:
        return []
    rows = store.rows(f"SELECT id,kind FROM attachments WHERE id IN ({','.join('?' for _ in ids)}) AND purpose='read' "
                      "AND done=1 ORDER BY id", list(ids))
    documents = sum(r["kind"] == "document" for r in rows)
    return [{"ref": ref(r), "part": 1, "chars": max(EXCERPT_CHARS, READ_CHARS // max(1, documents))} for r in rows]


def clip(store, chat_id, n):
    """The picture `image:n` a subagent clipped in this chat, as image bytes, or None."""
    rows = store.rows("SELECT jpeg FROM images WHERE id=? AND kind='clip' AND run_id IN "
                      "(SELECT id FROM runs WHERE chat_id=?)", (n, chat_id))
    return rows[0]["jpeg"] if rows else None


def opened(store, chat_id, asked):
    """The files `asked` ([{"ref", "part"}]) opened for a model: (the pictures to send, as JPEGs, and an entry for
    each file: its text, or which of the pictures are its own, `more` when it goes on, `not_read` with why when it
    cannot be read)."""
    jpegs, entries, size = [], [], 0
    for ask in asked:
        entry = {"ref": ask["ref"]}
        entries.append(entry)
        part = ask.get("part") or 1
        if part > 1:
            entry["part"] = part
        try:
            name, text, pictures, more = part_of(store, chat_id, ask["ref"], part, ask.get("chars") or READ_CHARS)
        except Rejected as exc:
            entry["not_read"] = str(exc)
            continue
        except Exception:  # a file its reader cannot take apart: broken, or locked with a password
            entry["not_read"] = "it could not be opened: it is damaged, or needs a password"
            continue
        entry["name"] = name
        heavier = size + sum(map(len, pictures))
        if jpegs and pictures and (len(jpegs) + len(pictures) > PICTURES_AT_ONCE or heavier > PICTURE_BYTES_AT_ONCE):
            entry["not_read"] = "too many pictures to look at together: read this one in a turn of its own"
            continue
        if pictures:
            first, size = len(jpegs) + 1, heavier
            jpegs += pictures
            entry["pictures"] = f"picture {first}" if len(pictures) == 1 else f"pictures {first} to {len(jpegs)}"
        if text:
            entry["text"] = text
        if more:
            entry["more"] = ("it goes on: read_file opens it whole" if ask.get("chars", READ_CHARS) < READ_CHARS
                             else f"it goes on: read_file with part {part + 1}")
    return jpegs, entries


def part_of(store, chat_id, ref, part, chars):
    """One part of a file of this chat: (name, text, pictures as JPEGs, whether it goes on). Raises Rejected, in words
    the agent reads."""
    kind, _, n = ref.partition(":")
    if kind not in ("file", "image") or not n.isdecimal():
        raise Rejected('name a file by its ref, like "file:12"')
    if kind == "image":
        if not (data := clip(store, chat_id, int(n))):
            raise Rejected("this chat has no such picture")
        return ref, "", [data], False
    rows = store.rows("SELECT * FROM attachments WHERE id=? AND chat_id=? AND done=1", (int(n), chat_id))
    if not rows:
        raise Rejected("this chat has no such file")
    row = rows[0]
    path, start = Path(row["path"] or ""), (part - 1) * chars
    if row["purpose"] != WRITTEN and not path.is_file():
        raise Rejected("the file is no longer on the computer")
    if row["kind"] == "image":
        found = jpeg_of(path.read_bytes())  # one kept for reading is the size already: it comes back as it is
        if not found:
            raise Rejected("it is not a picture that can be opened")
        return row["name"], "", [found[0]], False
    if row["purpose"] == WRITTEN:
        text = row["text"]
    elif row["kind"] == "document":
        text = read_document(path, start + chars + 1)[0]
    else:
        raise Rejected("this type of file has no text or picture to read. An app on the phone may open it: a step "
                       "does, with open_link and its path")
    if not text and extension(path.name) == ".pdf":
        pictures, more = scan_pages(path, (part - 1) * SCAN_PAGES)
        if not pictures:
            raise Rejected(f"there is no part {part}" if part > 1 else "it has no text and no pictures of its pages")
        return row["name"], "", pictures, more
    if not text[start:]:
        raise Rejected(f"there is no part {part}" if part > 1 else "it is empty")
    return row["name"], text[start:start + chars], [], len(text) > start + chars


def codes_of(store, ids):
    """The QR codes among files `ids`, done: [{"id", "ref", "text"}], in order."""
    if not ids:
        return []
    rows = store.rows(f"SELECT id,text FROM attachments WHERE id IN ({','.join('?' for _ in ids)}) AND purpose=? "
                      "AND done=1 AND text<>'' ORDER BY id", (*ids, QR))
    return [{"id": r["id"], "ref": f"file:{r['id']}", "text": r["text"]} for r in rows]


# --- looking at what arrived -------------------------------------------------------------------------------


def qr_codes(data):
    """What the QR codes in a picture say, each once, in the order found: [] when there is none, or the picture
    cannot be opened. OpenCV (it comes with the picture-words recogniser, bridge/seen.py) reads them: its ArUco-based
    detector finds a code that fills a small part of a photo, the classic one some the other misses; a light code on
    a dark ground is read from the picture turned negative. A large photo is also tried smaller, which the
    detectors find more readily."""
    import cv2  # here, not at import: numpy's DLLs load once, in the worker thread that reads the upload
    import numpy as np
    from PIL import Image, ImageOps

    try:
        picture = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("L")
    except Exception:
        return []
    gray = np.asarray(picture)
    tries = [gray]
    if max(gray.shape) > 1600:
        scale = 1600 / max(gray.shape)
        tries.append(cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA))
    found = []
    for image in tries + [255 - image for image in tries]:
        for detector in (cv2.QRCodeDetectorAruco(), cv2.QRCodeDetector()):
            try:
                ok, texts, _, _ = detector.detectAndDecodeMulti(image)
            except cv2.error:
                continue
            if ok:
                found += [t.strip()[:QR_CHARS] for t in texts if t and t.strip()]
        if found:
            break
    return list(dict.fromkeys(found))


def jpeg_of(data):
    """A photo as a JPEG for the chat and the models, turned the way it is meant to be seen and no larger than the
    models read at full detail (PHOTO_SIDE): (bytes, (w, h)), or None when it is not a picture."""
    from PIL import Image

    try:
        original = Image.open(io.BytesIO(data))
        if (original.format == "JPEG" and original.mode == "RGB" and max(original.size) <= PHOTO_SIDE
                and len(data) <= PHOTO_BYTES and original.getexif().get(0x0112, 1) == 1):
            return data, original.size  # already a right-way-up JPEG of a good size: re-encoding would only lose detail
    except Exception:
        return None
    return as_jpeg(original)


def as_jpeg(original):
    """`jpeg_of` for a picture Pillow has open."""
    from PIL import Image, ImageOps

    try:
        image = ImageOps.exif_transpose(original)
        if image.mode in ("RGBA", "LA", "P"):
            image = image.convert("RGBA")
            flat = Image.new("RGB", image.size, (255, 255, 255))
            flat.paste(image, mask=image.getchannel("A"))
            image = flat
        else:
            image = image.convert("RGB")
        if max(image.size) > PHOTO_SIDE:
            image.thumbnail((PHOTO_SIDE,) * 2, Image.LANCZOS)
    except Exception:
        return None
    for quality in PHOTO_QUALITY:
        out = io.BytesIO()
        image.save(out, "JPEG", quality=quality, subsampling=0, optimize=True)
        if out.tell() <= PHOTO_BYTES:
            break
    while out.tell() > PHOTO_BYTES:  # all noise, or grain in every pixel: smaller until it fits
        image = image.resize((max(1, image.width * 4 // 5), max(1, image.height * 4 // 5)), Image.LANCZOS)
        out = io.BytesIO()
        image.save(out, "JPEG", quality=PHOTO_QUALITY[-1], optimize=True)
    return out.getvalue(), image.size


def thumb(path, longest):
    """A JPEG of the photo at `path`, no longer than `longest` on a side."""
    from PIL import Image

    from .runtime import pictures

    image = Image.open(path)
    image.thumbnail((longest, longest))
    out = io.BytesIO()
    image.convert("RGB").save(out, "JPEG", quality=pictures.JPEG_QUALITY, optimize=True)
    return out.getvalue()


DOCX_XML_LIMIT = 50 * 1024 * 1024  # bytes of a Word document's text, unpacked


def docx_text(path):
    with zipfile.ZipFile(path) as archive:
        # The size the archive declares for it: a small file can unpack to gigabytes.
        if archive.getinfo("word/document.xml").file_size > DOCX_XML_LIMIT:
            raise Rejected("That Word document is too large to read.")
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraphs = ["".join(t.text or "" for t in p.iter(f"{w}t")) for p in root.iter(f"{w}p")]
    return "\n".join(paragraphs)


def scan_pages(path, start):
    """The pages of a PDF that holds no text, from page `start` (0 is the first), SCAN_PAGES of them: (a JPEG of each,
    whether there are more). A scanned page is one picture that fills it: the largest on the page."""
    from pypdf import PdfReader

    pages, out = PdfReader(str(path)).pages, []
    for page in pages[start:start + SCAN_PAGES]:
        found = []
        for name in page.images.keys():
            try:
                found.append(page.images[name].image)
            except Exception:  # a kind of picture pypdf cannot decode
                continue
        found = [image for image in found if image is not None]
        if found:
            picture = max(found, key=lambda image: image.width * image.height)
            if page.rotation % 360:
                picture = picture.rotate(-page.rotation, expand=True)
            if jpeg := as_jpeg(picture):
                out.append(jpeg[0])
    return out, len(pages) > start + SCAN_PAGES


def pdf_text(path, chars=TEXT_CHARS):
    """(text, pages): the first `chars` or so of its text, "" for a PDF that holds none (a scan)."""
    try:
        from pypdf import PdfReader
    except ImportError:
        raise Rejected("This install cannot read PDFs yet.") from None
    reader = PdfReader(str(path))
    pages = []
    for page in reader.pages:
        pages.append(page.extract_text() or "")
        if sum(len(p) for p in pages) > chars:
            break
    return "\n\n".join(p.strip() for p in pages if p.strip()), len(reader.pages)


def read_document(path, chars=TEXT_CHARS):
    """(the first `chars` of its text, a few words on what it is) of a document at `path`."""
    ext = extension(path.name.removesuffix(".part"))
    if ext == ".pdf":
        text, pages = pdf_text(path, chars)
        label = f"PDF, {pages} page{'s' if pages != 1 else ''}"
        return text[:chars], label if text else f"{label}, no text in it (a scan)"
    if ext == ".docx":
        return docx_text(path)[:chars], "Word document"
    size = READ_LIMIT if ext in (".html", ".htm") else chars * 4  # a page's text is a small part of it
    with open(path, "rb") as f:
        data = f.read(size)
    for encoding in ("utf-8", "utf-16", "cp1252"):
        try:
            # The last character may be cut in two where the reading stopped: that is no other encoding.
            text = codecs.getincrementaldecoder(encoding)().decode(data, final=len(data) < size)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = data.decode("utf-8", errors="replace")
    if ext in (".html", ".htm"):
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
    return text[:chars], "text file" if ext in TEXT_EXTENSIONS else "document"


def finish(store, row):
    """The file's bytes are all here: settle the name, look at it. Returns the changes to its row (not yet written);
    raises Rejected when it cannot be used."""
    part = Path(row["path"])
    if received(row) != row["size"]:
        raise Rejected(f"Only {size_text(received(row))} of {size_text(row['size'])} arrived. Send it again.")
    final = part.with_name(part.name.removesuffix(".part"))
    part.replace(final)
    changes = {"path": str(final), "done": 1}
    if row["purpose"] == "read" and row["kind"] == "image":
        found = jpeg_of(final.read_bytes())
        if not found:
            final.unlink(missing_ok=True)
            raise Rejected(f"{row['name']} is not a picture penrose can open.")
        jpeg, (w, h) = found
        final = final.with_suffix(".jpg")
        final.write_bytes(jpeg)
        if str(final) != changes["path"]:
            Path(changes["path"]).unlink(missing_ok=True)
        changes.update(path=str(final), w=w, h=h, size=len(jpeg), mime="image/jpeg")
    elif row["purpose"] == QR:
        data = final.read_bytes()
        found = qr_codes(data)
        if not found:
            final.unlink(missing_ok=True)
            raise Rejected(f"penrose found no QR code in {row['name']}. Try a sharper picture, with the whole code in it.")
        picture = jpeg_of(data)  # the chat shows the picture the user sent
        if picture:
            jpeg, (w, h) = picture
            Path(final).unlink(missing_ok=True)
            final = final.with_suffix(".jpg")
            final.write_bytes(jpeg)
            changes.update(path=str(final), w=w, h=h, size=len(jpeg), mime="image/jpeg")
        # Several codes in one picture: the first is opened, and the agents read them all.
        changes.update(text="\n".join(found), note=f"QR code: {found[0][:80]}" + (
            f" (and {len(found) - 1} more)" if len(found) > 1 else ""))
    elif row["purpose"] == "read":
        try:
            text, label = read_document(final)
        except Rejected:
            final.unlink(missing_ok=True)
            raise
        except Exception:
            final.unlink(missing_ok=True)
            raise Rejected(f"penrose could not read {row['name']}. Try a PDF, Word or text file.") from None
        changes.update(text=text, note=label)
    return changes


def update(store, attachment_id, changes):
    if changes:
        store.execute(f"UPDATE attachments SET {','.join(f'{k}=?' for k in changes)} WHERE id=?",
                      (*changes.values(), attachment_id))


def delete_chat_files(db, chat_id):
    """A deleted chat's files, on the computer (the phone's copies stay: they are the user's)."""
    db.execute("DELETE FROM attachments WHERE chat_id=?", (chat_id,))
    import shutil

    shutil.rmtree(folder(chat_id), ignore_errors=True)


# --- the phone ---------------------------------------------------------------------------------------------


async def pick_slot(client, preferred=None):
    """The phone to put a file on: `preferred`, else the first one that is up. None when there is none."""
    if preferred:
        return preferred
    try:
        r = await client.get("/devices")
        listed = r.json() if r.is_success else []
    except (httpx.TransportError, ValueError):  # no answer, or one that is not JSON
        return None
    return next((d["id"] for d in listed if d.get("connected")), None)


async def push(client, slot, path, name):
    """Put the file at `path` in the phone's folder (the gateway's files router). Returns the phone path.
    Raises DeviceError in words for the user."""
    async def body():
        with open(path, "rb") as f:
            while chunk := await asyncio.to_thread(f.read, 1 << 20):
                yield chunk

    try:
        r = await client.put(f"/devices/{slot}/files/{quote(name)}", content=body(), timeout=900)
    except httpx.TransportError:
        raise DeviceError("The phone service did not answer. The file is not on the phone.") from None
    if r.is_error:
        detail = r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else None
        raise DeviceError(detail if isinstance(detail, str) else f"The phone could not take the file (HTTP {r.status_code}).")
    return r.json()["path"]


async def put_on_phone(store, client, row, slot=None):
    """Put a file on the phone, for the user's upload and for an agent that needs a file there: the same route.
    Returns the phone path; the file's row keeps it."""
    if row["phone_path"]:
        return row["phone_path"]
    slot = await pick_slot(client, slot)
    if not slot:
        raise DeviceError("There is no phone running to put the file on. Start the phone and try again.")
    phone_path = await push(client, slot, row["path"], row["name"])
    update(store, row["id"], {"phone_path": phone_path})
    row["phone_path"] = phone_path
    return phone_path
