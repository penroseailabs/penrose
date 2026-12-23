"""Files on a message: the chunked upload, what a task reads about them, and putting one on the phone."""

import base64
import io
import json
import zipfile

import httpx
import pytest
from app import attachments, delivery
from app.config import settings
from app.errors import DeviceError
from fakes import make_state, step_spec
from PIL import Image
from test_api import api_client


@pytest.fixture(autouse=True)
def files_under_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")


def chat(store):
    make_state(store, steps=[step_spec("a")])
    store.execute("UPDATE runs SET status='completed' WHERE id='run'")  # no task is working: a message starts one


def upload(client, name, data, purpose="read", mime="", cut=attachments.CHUNK):
    begun = client.post("/api/uploads", json={"chat_id": "chat", "name": name, "size": len(data), "mime": mime, "purpose": purpose})
    assert begun.status_code == 201, begun.text
    file_id = begun.json()["id"]
    for offset in range(0, len(data), cut):
        sent = client.post(f"/api/uploads/{file_id}/chunks",
                           json={"offset": offset, "data": base64.b64encode(data[offset:offset + cut]).decode()})
        assert sent.status_code == 200, sent.text
    return file_id


def png(size=(300, 200)):
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


def docx(text):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("word/document.xml",
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                   f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
    return out.getvalue()


# --- the upload ------------------------------------------------------------------------------------------


def test_a_file_arrives_in_chunks_and_a_chunk_beyond_what_arrived_says_how_much_has(store, monkeypatch):
    chat(store)
    data = b"hello " * 100_000
    with api_client(store, monkeypatch) as client:
        begun = client.post("/api/uploads", json={"chat_id": "chat", "name": "notes.txt", "size": len(data), "purpose": "read"}).json()
        file_id = begun["id"]
        ahead = client.post(f"/api/uploads/{file_id}/chunks", json={"offset": 4096, "data": base64.b64encode(b"x").decode()})
        assert ahead.status_code == 409 and ahead.json()["detail"] == {"received": 0}
        half = len(data) // 2
        for offset, part in ((0, data[:half]), (half, data[half:]), (half, data[half:])):  # the last one again: harmless
            sent = client.post(f"/api/uploads/{file_id}/chunks", json={"offset": offset, "data": base64.b64encode(part).decode()})
            assert sent.status_code == 200
        assert client.get(f"/api/uploads/{file_id}").json()["received"] == len(data)
        done = client.post(f"/api/uploads/{file_id}/complete").json()
        assert done["kind"] == "document" and done["detail"] == "text file" and done["ref"] == f"file:{file_id}"
        assert client.post(f"/api/uploads/{file_id}/complete").status_code == 200  # again: the same file
    assert attachments.get(store, file_id)["text"].startswith("hello hello")


def test_a_file_that_did_not_all_arrive_is_not_complete(store, monkeypatch):
    chat(store)
    with api_client(store, monkeypatch) as client:
        file_id = client.post("/api/uploads", json={"chat_id": "chat", "name": "a.txt", "size": 10, "purpose": "read"}).json()["id"]
        client.post(f"/api/uploads/{file_id}/chunks", json={"offset": 0, "data": base64.b64encode(b"123").decode()})
        assert client.post(f"/api/uploads/{file_id}/complete").status_code == 422


def test_penrose_reads_photos_and_documents_but_any_file_goes_to_the_phone(store, monkeypatch):
    chat(store)
    with api_client(store, monkeypatch) as client:
        body = {"chat_id": "chat", "name": "app.apk", "size": 100, "mime": "application/vnd.android.package-archive"}
        assert client.post("/api/uploads", json={**body, "purpose": "read"}).status_code == 422
        assert client.post("/api/uploads", json={**body, "purpose": "phone"}).status_code == 201
        too_big = {**body, "size": attachments.PHONE_LIMIT + 1, "purpose": "phone"}
        assert client.post("/api/uploads", json=too_big).status_code == 422
        assert client.post("/api/uploads", json={**body, "chat_id": "nobody", "purpose": "phone"}).status_code == 404


def test_a_photo_becomes_a_jpeg_with_a_thumbnail(store, monkeypatch):
    chat(store)
    with api_client(store, monkeypatch) as client:
        file_id = upload(client, "red.png", png((3000, 1500)), mime="image/png")
        done = client.post(f"/api/uploads/{file_id}/complete").json()
        assert done["kind"] == "image" and done["mime"] == "image/jpeg"
        assert max(done["w"], done["h"]) == attachments.PHOTO_SIDE  # a larger photo is made the size a model reads
        thumb = client.get(f"/api/uploads/{file_id}/thumb")
        assert thumb.headers["content-type"] == "image/jpeg" and thumb.content[:2] == b"\xff\xd8"
        assert client.get(f"/api/uploads/{file_id}/nonsense").status_code == 404


def test_a_phone_screenshot_keeps_every_pixel(store, monkeypatch):
    chat(store)
    with api_client(store, monkeypatch) as client:
        file_id = upload(client, "screen.png", png((1080, 2340)), mime="image/png")
        done = client.post(f"/api/uploads/{file_id}/complete").json()
        assert (done["w"], done["h"]) == (1080, 2340)


def test_a_photo_too_heavy_for_a_model_is_saved_lighter():
    from PIL import Image

    noise = Image.effect_noise((2576, 2576), 90).convert("RGB")
    out = io.BytesIO()
    noise.save(out, "PNG")
    jpeg, size = attachments.jpeg_of(out.getvalue())
    assert len(jpeg) <= attachments.PHOTO_BYTES and size[0] == size[1] and Image.open(io.BytesIO(jpeg)).size == size


def test_a_word_document_gives_up_its_text(store, monkeypatch):
    chat(store)
    with api_client(store, monkeypatch) as client:
        file_id = upload(client, "plan.docx", docx("Dinner at eight"))
        assert client.post(f"/api/uploads/{file_id}/complete").json()["detail"] == "Word document"
    assert "Dinner at eight" in attachments.get(store, file_id)["text"]


def test_names_are_one_plain_component():
    assert attachments.safe_name("../../etc/passwd") == "passwd"
    assert attachments.safe_name("C:\\Users\\x\\a<b>.pdf") == "ab.pdf"
    assert attachments.safe_name("") == "file"
    assert len(attachments.safe_name("a" * 300 + ".pdf")) <= 120


def test_a_file_nobody_finished_is_dropped_after_a_day(store, monkeypatch):
    chat(store)
    with api_client(store, monkeypatch) as client:
        stale = client.post("/api/uploads", json={"chat_id": "chat", "name": "a.txt", "size": 5, "purpose": "read"}).json()["id"]
        store.execute("UPDATE attachments SET created=created-100000 WHERE id=?", (stale,))
        client.post("/api/uploads", json={"chat_id": "chat", "name": "b.txt", "size": 5, "purpose": "read"})
    assert attachments.get(store, stale) is None


# --- the message -----------------------------------------------------------------------------------------


def ready(client, name, data, purpose="read", mime=""):
    file_id = upload(client, name, data, purpose, mime)
    done = client.post(f"/api/uploads/{file_id}/complete")
    assert done.status_code == 200, done.text
    return file_id


def test_a_message_with_files_starts_a_task_that_reads_a_line_on_each(store, monkeypatch):
    chat(store)
    with api_client(store, monkeypatch) as client:
        photo = ready(client, "menu.png", png(), mime="image/png")
        sent = client.post("/api/chats/chat/messages", json={"content": "What is good here?", "attachments": [photo]})
        assert sent.status_code == 202
        state = sent.json()
        assert state["request"].startswith("What is good here?\n\n📎 menu.png (photo, file:%d)" % photo)
        assert state["attached"] == [photo]
        message = client.get("/api/chats/chat").json()["messages"][-1]
        assert message["content"] == "What is good here?"  # the stored message keeps the user's words
        assert [a["name"] for a in message["attachments"]] == ["menu.png"]
        # Once a message carries a file it cannot be taken back, and it is in the conversation the agents read.
        assert client.delete(f"/api/uploads/{photo}").status_code == 409
    conversation = store.conversation_context("chat")["conversation"]
    assert conversation[-1]["attachments"] == [f"file:{photo} menu.png"]


def test_a_file_on_the_phone_is_told_with_its_path_and_where_the_files_app_is(store, monkeypatch):
    from app import api

    chat(store)
    pushed = []

    def handler(request):
        if request.url.path == "/devices":
            return httpx.Response(200, json=[{"id": "device-1", "connected": True}])
        pushed.append((request.url.path, request.content))
        return httpx.Response(200, json={"path": "/sdcard/Download/penrose/app.apk", "size": 2000})

    with api_client(store, monkeypatch) as client:
        monkeypatch.setattr(api.common, "gateway", httpx.AsyncClient(base_url="http://gateway", transport=httpx.MockTransport(handler)))
        file_id = upload(client, "app.apk", b"PK" * 1000, purpose="phone")
        # The upload reaches the phone when it completes, with no agent step; the window sees the path.
        done = client.post(f"/api/uploads/{file_id}/complete").json()
        assert done["phone_path"] == "/sdcard/Download/penrose/app.apk"
        assert pushed == [("/devices/device-1/files/app.apk", b"PK" * 1000)]
        sent = client.post("/api/chats/chat/messages", json={"content": "install this", "attachments": [file_id]})
    request = sent.json()["request"]
    assert f"The user uploaded app.apk (2.0 KB) to the phone: /sdcard/Download/penrose/app.apk (file:{file_id})" in request
    assert "primary%3ADownload%2Fpenrose" in request
    assert attachments.phone_files(store, "chat") == [{"ref": f"file:{file_id}", "name": "app.apk", "path": "/sdcard/Download/penrose/app.apk"}]


def test_a_phone_upload_that_cannot_reach_the_phone_is_kept_to_try_again(store, monkeypatch):
    from app import api

    chat(store)
    phone = {"up": False}

    def handler(request):
        if request.url.path == "/devices":
            return httpx.Response(200, json=[{"id": "device-1", "connected": phone["up"]}])
        return httpx.Response(200, json={"path": "/sdcard/Download/penrose/a.txt", "size": 3})

    with api_client(store, monkeypatch) as client:
        monkeypatch.setattr(api.common, "gateway", httpx.AsyncClient(base_url="http://gateway", transport=httpx.MockTransport(handler)))
        file_id = upload(client, "a.txt", b"abc", purpose="phone")
        failed = client.post(f"/api/uploads/{file_id}/complete")
        assert failed.status_code == 502 and "no phone running" in failed.json()["detail"]
        phone["up"] = True  # the window's Retry is the same call
        assert client.post(f"/api/uploads/{file_id}/complete").json()["phone_path"] == "/sdcard/Download/penrose/a.txt"


def test_files_alone_are_a_message_and_name_the_chat(store, monkeypatch):
    chat(store)
    store.execute("UPDATE chats SET title='New conversation' WHERE id='chat'")
    with api_client(store, monkeypatch) as client:
        file_id = ready(client, "receipt.png", png(), mime="image/png")
        assert client.post("/api/chats/chat/messages", json={"content": "", "attachments": []}).status_code == 422
        assert client.post("/api/chats/chat/messages", json={"attachments": [file_id]}).status_code == 202
        assert store.rows("SELECT title FROM chats WHERE id='chat'")[0]["title"] == "📎 receipt.png"
        # Another chat's file, or one that is not there, cannot ride on this chat's message.
        assert client.post("/api/chats/chat/messages", json={"content": "x", "attachments": [999]}).status_code == 422


def test_a_message_to_a_working_task_waits_with_its_files_and_the_task_reads_them_when_it_hears(store, monkeypatch):
    from app.runtime.runner import Runner

    make_state(store, steps=[step_spec("a")])
    with api_client(store, monkeypatch) as client:
        doc = ready(client, "notes.txt", b"the code is 4821")
        client.post("/api/chats/chat/messages", json={"content": "see attached", "attachments": [doc]})
        pending = client.get("/api/chats/chat").json()["pending"]
        assert json.loads(pending[0]["attachments"]) == [doc] and pending[0]["content"] == "see attached"
    state = store.load("run")
    heard = Runner(store).hear(state)
    assert heard == [f"see attached\n\n📎 notes.txt (text file, file:{doc}), attached for you to read"]
    assert state["attached"] == [doc]
    # The document's text is in what every agent reads, as the chat's files.
    docs = attachments.sent_documents(store, "chat")
    assert docs == [{"ref": f"file:{doc}", "name": "notes.txt", "text": "the code is 4821"}]


def test_a_queued_message_keeps_its_files_until_it_goes_out(store, monkeypatch):
    make_state(store, steps=[step_spec("a")])
    with api_client(store, monkeypatch) as client:
        photo = ready(client, "p.png", png(), mime="image/png")
        client.post("/api/chats/chat/messages", json={"content": "then this", "mode": "next", "attachments": [photo]})
        assert store.rows("SELECT attachments FROM messages WHERE role='user'") == []  # not in the conversation yet
    store.execute("UPDATE runs SET status='completed' WHERE id='run'")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        state = delivery.settle(db, "run")
    assert "📎 p.png (photo" in state["request"] and state["attached"] == [photo]
    sent = store.rows("SELECT content,attachments FROM messages WHERE role='user'")
    assert sent == [{"content": "then this", "attachments": json.dumps([photo])}]


def test_a_photo_that_came_with_a_message_is_opened_as_a_picture(store, monkeypatch):
    chat(store)
    with api_client(store, monkeypatch) as client:
        photo = ready(client, "p.png", png(), mime="image/png")
        state = client.post("/api/chats/chat/messages", json={"content": "look", "attachments": [photo]}).json()
    jpegs, files = attachments.opened(store, "chat", attachments.arrived(store, state["attached"]))
    assert len(jpegs) == 1 and jpegs[0][:2] == b"\xff\xd8"
    assert files == [{"ref": f"file:{photo}", "name": "p.png", "pictures": "picture 1"}]
    assert attachments.arrived(store, []) == []


def test_deleting_the_chat_deletes_its_files(store, monkeypatch):
    chat(store)
    with api_client(store, monkeypatch) as client:
        file_id = ready(client, "notes.txt", b"hello")
        path = attachments.get(store, file_id)["path"]
        assert client.delete("/api/chats/chat").status_code == 200
    assert attachments.get(store, file_id) is None
    assert not attachments.folder("chat").exists() and path


# --- QR codes -----------------------------------------------------------------------------------------------


def qr_png(text, photo=False):
    """A picture of a QR code saying `text`: alone, or small in a larger grey photo."""
    import cv2
    import numpy as np

    code = cv2.resize(cv2.QRCodeEncoder.create().encode(text), None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST)
    code = cv2.copyMakeBorder(code, 40, 40, 40, 40, cv2.BORDER_CONSTANT, value=255)
    if photo:
        canvas = np.full((1500, 2000), 200, np.uint8)
        canvas[300:300 + code.shape[0], 700:700 + code.shape[1]] = code
        code = canvas
    return cv2.imencode(".png", code)[1].tobytes()


def test_a_qr_code_is_read_alone_or_small_in_a_photo_and_a_picture_without_one_reads_nothing():
    assert attachments.qr_codes(qr_png("https://example.com/menu?table=12")) == ["https://example.com/menu?table=12"]
    assert attachments.qr_codes(qr_png("https://example.com/pay", photo=True)) == ["https://example.com/pay"]
    assert attachments.qr_codes(png()) == []
    assert attachments.qr_codes(b"not a picture") == []


def test_a_qr_code_upload_says_what_it_reads_and_the_task_is_told_it(store, monkeypatch):
    chat(store)
    with api_client(store, monkeypatch) as client:
        refused = client.post("/api/uploads", json={"chat_id": "chat", "name": "a.zip", "size": 10, "purpose": "qr"})
        assert refused.status_code == 422
        blank = upload(client, "blank.png", png(), purpose="qr", mime="image/png")
        assert client.post(f"/api/uploads/{blank}/complete").status_code == 422
        code = upload(client, "table.png", qr_png("https://example.com/menu"), purpose="qr", mime="image/png")
        done = client.post(f"/api/uploads/{code}/complete").json()
        assert done["purpose"] == "qr" and done["detail"] == "QR code: https://example.com/menu"
        assert done["kind"] == "image" and client.get(f"/api/uploads/{code}/thumb").status_code == 200
        state = client.post("/api/chats/chat/messages", json={"content": "order for me", "attachments": [code]}).json()
    assert f"📎 A QR code the user sent to open on the phone (file:{code}) says: https://example.com/menu." in state["request"]
    assert attachments.codes_of(store, state["attached"]) == [
        {"id": code, "ref": f"file:{code}", "text": "https://example.com/menu"}]
    assert attachments.arrived(store, state["attached"]) == []  # what it says is in the words, not a photo to look at


async def test_a_qr_code_is_opened_on_the_phone_once_and_the_phone_let_go(store, monkeypatch):
    from fakes import FakeDevices
    from app.runtime.runner import Runner

    chat(store)
    with api_client(store, monkeypatch) as client:
        code = ready(client, "t.png", qr_png("https://example.com/menu"), purpose="qr", mime="image/png")
        state = client.post("/api/chats/chat/messages", json={"attachments": [code]}).json()
    devices = FakeDevices()
    runner = Runner(store, devices=devices)
    await runner.open_codes(state)
    opened = lambda: [op for op in devices.op_log if op["op"] == "open"]  # noqa: E731 (leasing also readies the phone)
    assert opened() == [{"op": "open", "uri": "https://example.com/menu"}]
    assert state["qr_opened"] == [{"file": f"file:{code}", "says": "https://example.com/menu", "opened": "open done"}]
    assert devices.released == [state["id"]] and "slot" not in state
    assert runner.base_context(state)["qr_opened"] == state["qr_opened"]
    await runner.open_codes(state)  # a later decision: already opened
    assert len(opened()) == 1


async def test_a_qr_code_the_phone_cannot_open_says_why(store, monkeypatch):
    from fakes import FakeDevices
    from app.runtime.runner import Runner

    chat(store)
    with api_client(store, monkeypatch) as client:
        code = ready(client, "w.png", qr_png("WIFI:T:WPA;S:Cafe;P:secret;;"), purpose="qr", mime="image/png")
        state = client.post("/api/chats/chat/messages", json={"attachments": [code]}).json()
    devices = FakeDevices()

    async def refused(slot, owner, ops):
        return [{"op": "open", "ok": False, "summary": "open not done: no installed app opens wifi: links"}]

    devices.ops = refused
    await Runner(store, devices=devices).open_codes(state)
    assert state["qr_opened"][0]["not_opened"] == "open not done: no installed app opens wifi: links"


# --- the phone ----------------------------------------------------------------------------------------------


def gateway_client(handler):
    return httpx.AsyncClient(base_url="http://gateway", transport=httpx.MockTransport(handler))


async def test_the_same_route_puts_a_file_on_the_phone_for_the_user_and_for_an_agent(store, tmp_path):
    chat(store)
    local = tmp_path / "menu.jpg"
    local.write_bytes(b"jpegdata")
    row_id = store.connect().__enter__().execute(
        "INSERT INTO attachments(chat_id,name,kind,size,purpose,path,done,sent,created) VALUES ('chat','menu.jpg','image',8,'read',?,1,1,0)",
        (str(local),)).lastrowid
    seen = []

    def handler(request):
        if request.url.path == "/devices":
            return httpx.Response(200, json=[{"id": "device-1", "connected": False}, {"id": "device-2", "connected": True}])
        seen.append((request.method, request.url.path, request.content))
        return httpx.Response(200, json={"path": "/sdcard/Download/penrose/menu.jpg", "size": 8})

    row = attachments.get(store, row_id)
    async with gateway_client(handler) as client:
        path = await attachments.put_on_phone(store, client, row)
        again = await attachments.put_on_phone(store, client, row)  # already there: not pushed again
    assert path == again == "/sdcard/Download/penrose/menu.jpg"
    assert seen == [("PUT", "/devices/device-2/files/menu.jpg", b"jpegdata")]
    assert attachments.get(store, row_id)["phone_path"] == path


async def test_with_no_phone_up_the_file_is_kept_and_the_user_is_told(store, tmp_path):
    chat(store)
    local = tmp_path / "a.txt"
    local.write_bytes(b"x")
    row = {"id": 1, "name": "a.txt", "path": str(local), "phone_path": ""}
    async with gateway_client(lambda request: httpx.Response(200, json=[])) as client:
        with pytest.raises(DeviceError, match="no phone running"):
            await attachments.put_on_phone(store, client, row)


async def test_the_gateway_pushes_into_one_folder_and_never_overwrites(monkeypatch):
    from app import gateway

    monkeypatch.setattr(gateway.core, "slots", {"device-1": "emulator-5554"})
    calls, existing = [], {"/sdcard/Download/penrose/a.pdf"}

    async def command_result(*args, **kwargs):
        calls.append(args)
        command = args[-1] if args[2] == "shell" else ""
        if command.startswith("[ -e "):
            path = command.split("'")[1] if "'" in command else command.split()[2]
            return (b"yes\n" if path in existing else b""), b"", 0
        return b"", b"", 0

    monkeypatch.setattr(gateway.core, "command_result", command_result)
    async with httpx.AsyncClient(base_url="http://gateway", transport=httpx.ASGITransport(app=gateway.app)) as client:
        put = await client.put("/devices/device-1/files/a.pdf", content=b"%PDF")
        assert put.json() == {"path": "/sdcard/Download/penrose/a (2).pdf", "size": 4}
        # A name is only a name: a path in it is cut down to its last part, or does not route at all.
        sneaky = await client.put("/devices/device-1/files/..%5C..%5Csdcard%5Cx.txt", content=b"x")
        assert sneaky.json()["path"] == "/sdcard/Download/penrose/x.txt"
        assert (await client.put("/devices/device-1/files/..", content=b"x")).status_code in (404, 422)
        assert (await client.put("/devices/device-1/files/e.txt", content=b"")).status_code == 422
        assert (await client.put("/devices/nowhere/files/a.pdf", content=b"x")).status_code == 404
    pushes = [c for c in calls if "push" in c]
    assert [p[-1] for p in pushes] == ["/sdcard/Download/penrose/a (2).pdf", "/sdcard/Download/penrose/x.txt"]
    assert any("scan_file" in c[-1] for c in calls if c[2:3] == ("shell",))  # the phone's media index is told


# --- what an agent may run -------------------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["adb push big.zip /sdcard/", "adb -s emulator-5554 pull /sdcard/x .", "adb shell ls; adb pull /x y"])
async def test_adb_push_and_pull_are_not_available_to_the_agent(command):
    from app.tools.device import AdbCommand

    result = await AdbCommand(command=command).run(None)
    assert result.startswith("NOT RUN") and "Download/penrose" in result


def test_installing_and_opening_the_folder_are_not_refused():
    from app.tools.device import FILE_TRANSFER, MOVES_PHONE

    for command in ("adb shell pm install -r -g /sdcard/Download/penrose/app.apk",
                    "adb shell am start -a android.intent.action.VIEW -t vnd.android.document/directory "
                    "-d content://com.android.externalstorage.documents/document/primary%3ADownload%2Fpenrose"):
        assert not FILE_TRANSFER.search(command) and not MOVES_PHONE.search(command)


# --- the agents ---------------------------------------------------------------------------------------------------


async def test_the_gate_and_orchestrator_see_the_photo_and_the_document_and_can_put_a_file_on_the_phone(store, monkeypatch, tmp_path):
    from fakes import FakeDevices, Script, finish, orch, runner_for

    chat(store)
    store.execute("DELETE FROM runs")
    with api_client(store, monkeypatch) as client:
        photo = ready(client, "p.png", png(), mime="image/png")
        doc = ready(client, "notes.txt", b"the code is 4821")
        state = client.post("/api/chats/chat/messages", json={"content": "use these", "attachments": [photo, doc]}).json()
    pushed = []

    def handler(request):
        if request.url.path == "/devices":
            return httpx.Response(200, json=[{"id": "device-1", "connected": True}])
        pushed.append(request.url.path)
        return httpx.Response(200, json={"path": "/sdcard/Download/penrose/p.jpg", "size": 1})

    class Devices(FakeDevices):
        client = httpx.AsyncClient(base_url="http://gateway", transport=httpx.MockTransport(handler))

    put = {"tool": "put_on_phone", "files": [f"file:{photo}", "file:999"]}
    model = Script(Orchestrator=[orch(put, finish("Done."))])
    runner = runner_for(store, model, devices=Devices())
    state = store.load(state["id"])
    await runner.run(state)

    gate, orchestrator = model.calls[0], next(c for c in model.calls if c["agent"] == "Orchestrator")
    assert [len(c["images"]) for c in (gate, orchestrator)] == [1, 1]  # shown once, to each that decides
    assert orchestrator["context"]["attached_files"] == [{"ref": f"file:{doc}", "name": "notes.txt", "text": "the code is 4821"}]
    for call in (gate, orchestrator):  # and which picture is which file, with the document's text
        assert call["context"]["files_read"] == [
            {"ref": f"file:{photo}", "name": "p.png", "pictures": "picture 1"},
            {"ref": f"file:{doc}", "name": "notes.txt", "text": "the code is 4821"}]
    assert "attached" not in store.load(state["id"])  # looked at: not carried to the next decision
    journal = [j["line"] for j in store.load(state["id"])["journal"]]
    assert f"put file:{photo} (p.png) on the phone: /sdcard/Download/penrose/p.jpg" in journal
    assert any("could not put file:999" in line for line in journal)
    assert pushed == ["/devices/device-1/files/p.png"]
    # The next message's agents are told where it is.
    assert runner.base_context(store.load(state["id"]))["phone_files"] == [
        {"ref": f"file:{photo}", "name": "p.png", "path": "/sdcard/Download/penrose/p.jpg"}]


async def test_the_orchestrator_puts_a_clipped_picture_on_the_phone_once_named_after_its_caption(store, monkeypatch, tmp_path):
    from fakes import FakeDevices, Script, finish, orch, runner_for

    chat(store)
    store.execute("DELETE FROM runs")
    with api_client(store, monkeypatch) as client:
        state = client.post("/api/chats/chat/messages", json={"content": "send me screenshots on Teams"}).json()
    clip = store.image(state["id"], "capture", b"jpegbytes", kind="clip", caption="Boss waistcoat sheet")
    state = store.load(state["id"])
    state["pictures"] = [{"ref": f"image:{clip}", "caption": "Boss waistcoat sheet", "kind": "screen", "step": "capture"}]
    store.save(state)
    pushed = []

    def handler(request):
        if request.url.path == "/devices":
            return httpx.Response(200, json=[{"id": "device-1", "connected": True}])
        pushed.append((request.url.path, request.content))
        return httpx.Response(200, json={"path": "/sdcard/Download/penrose/Boss waistcoat sheet.jpg", "size": 9})

    class Devices(FakeDevices):
        client = httpx.AsyncClient(base_url="http://gateway", transport=httpx.MockTransport(handler))

    put = {"tool": "put_on_phone", "files": [f"image:{clip}", "image:999"]}
    model = Script(Orchestrator=[orch(put, put, finish("Done."))])
    runner = runner_for(store, model, devices=Devices())
    await runner.run(store.load(state["id"]))

    after = store.load(state["id"])
    journal = [j["line"] for j in after["journal"]]
    assert f'put image:{clip} ("Boss waistcoat sheet") on the phone: /sdcard/Download/penrose/Boss waistcoat sheet.jpg' in journal
    assert any("could not put image:999" in line for line in journal)
    assert any(f"image:{clip} is on the phone already" in line for line in journal)  # the second call pushes nothing
    assert pushed == [("/devices/device-1/files/Boss waistcoat sheet.jpg", b"jpegbytes")]
    assert after["pictures"][0]["phone_path"] == "/sdcard/Download/penrose/Boss waistcoat sheet.jpg"


def test_a_database_from_before_files_were_marked_sent_gets_the_column(tmp_path):
    import sqlite3

    from app.store import Store

    db = sqlite3.connect(tmp_path / "agent.sqlite3")
    db.execute("CREATE TABLE attachments(id INTEGER PRIMARY KEY AUTOINCREMENT,chat_id TEXT,name TEXT,mime TEXT,kind TEXT,"
               "size INTEGER,purpose TEXT,path TEXT,phone_path TEXT,w INTEGER DEFAULT 0,h INTEGER DEFAULT 0,text TEXT,"
               "note TEXT,created REAL,done INTEGER DEFAULT 0)")
    db.commit()
    db.close()
    store = Store(tmp_path)
    assert store.rows("SELECT sent FROM attachments") == []


def test_a_recording_penrose_kept_is_on_its_message_and_read_back_in_parts(store, monkeypatch):
    """A call's recording (runtime/call.py): a file of the chat on a message of its own, fetched a megabyte at a
    time so it also reaches the phone app, and an agent can name it."""
    from app.api import uploads

    chat(store)
    monkeypatch.setattr(uploads, "AUDIO_PART", 1000)
    path = attachments.folder("chat") / "call.wav"
    path.parent.mkdir(parents=True)
    path.write_bytes(bytes(range(250)) * 10)
    row = attachments.keep(store, "chat", path, "Call with Grace.wav", "audio/wav", "audio", "call", note="0:02")
    message = store.message("chat", "assistant", "Call with Grace · 0:02\nGrace: Hello?", source="Call", attachments=[row["id"]])
    assert message["attachments"] == [attachments.view(row)] and message["attachments"][0]["kind"] == "audio"
    with api_client(store, monkeypatch) as client:
        shown = [m for m in client.get("/api/chats/chat").json()["messages"] if m["source"] == "Call"]
        assert [f["ref"] for f in shown[0]["attachments"]] == [f"file:{row['id']}"]
        parts = [client.get(f"/api/uploads/{row['id']}/audio?part={n}") for n in range(4)]
        assert [p.status_code for p in parts] == [200, 200, 200, 404]
        assert parts[0].headers["content-type"] == "audio/wav" and b"".join(p.content for p in parts[:3]) == path.read_bytes()
    assert store.conversation("chat") == [] or all("Call with" not in m["content"] for m in store.conversation("chat"))


# --- files penrose writes ------------------------------------------------------------------------------------------

PAGE = ("<!doctype html><html><head><meta charset=\"utf-8\"><style>h1{color:teal}</style></head>"
        "<body><h1>Austin trip</h1><p>Day 1: Barton Springs</p></body></html>")


async def test_the_orchestrator_writes_a_file_the_chat_shows_and_a_later_turn_puts_it_on_the_phone(store, monkeypatch, tmp_path):
    from fakes import FakeDevices, Script, finish, kinds, orch, runner_for

    chat(store)
    store.execute("DELETE FROM runs")
    with api_client(store, monkeypatch) as client:
        state = client.post("/api/chats/chat/messages", json={"content": "make a page of the plan and send it"}).json()
    pushed = []

    def handler(request):
        if request.url.path == "/devices":
            return httpx.Response(200, json=[{"id": "device-1", "connected": True}])
        pushed.append((request.url.path, request.content))
        return httpx.Response(200, json={"path": "/sdcard/Download/penrose/Austin trip plan.html", "size": 1})

    class Devices(FakeDevices):
        client = httpx.AsyncClient(base_url="http://gateway", transport=httpx.MockTransport(handler))

    write = {"tool": "write_file", "name": "Austin trip plan.html", "content": PAGE}
    # As a model that calls tools does it: a note, the file, the file on the phone, each a turn of its own.
    model = Script(Orchestrator=[orch({"tool": "note", "notes": "Write the page, then send it."}), orch(write),
                                 orch({"tool": "put_on_phone", "files": ["file:1"]}), orch(finish("Sent."))])
    runner = runner_for(store, model, devices=Devices())
    await runner.run(store.load(state["id"]))

    row = attachments.get(store, 1)
    assert (row["name"], row["purpose"], row["kind"], row["mime"]) == ("Austin trip plan.html", "written", "document", "text/html")
    assert row["done"] and row["sent"] and row["text"] == PAGE
    journal = [j["line"] for j in store.load(state["id"])["journal"]]
    assert any(line.startswith("wrote file:1 (Austin trip plan.html, ") for line in journal)
    assert "put file:1 (Austin trip plan.html) on the phone: /sdcard/Download/penrose/Austin trip plan.html" in journal
    assert pushed == [("/devices/device-1/files/Austin trip plan.html", PAGE.encode())]
    # The chat shows it at once: a message of its own that carries the file, and its event for the open window.
    card = store.rows("SELECT * FROM messages WHERE source='File'")[0]
    assert card["content"] == "Austin trip plan.html" and json.loads(card["attachments"]) == [1]
    assert "file_written" in kinds(store) and "stage_error" not in kinds(store)
    # The turn after it read the file back, and so does a later message's task: to change it, it writes it again.
    after = [c for c in model.calls if c["agent"] == "Orchestrator"][2]["context"]
    assert after["attached_files"] == [{"ref": "file:1", "name": "Austin trip plan.html", "text": PAGE, "written_by_you": True}]
    with api_client(store, monkeypatch) as client:
        got = client.get("/api/uploads/1/text")
        assert got.status_code == 200 and got.json() == {"name": "Austin trip plan.html", "mime": "text/html", "text": PAGE}
        listed = client.get("/api/chats/chat").json()
    shown = next(m for m in listed["messages"] if m.get("source") == "File")
    assert shown["attachments"][0]["purpose"] == "written" and shown["attachments"][0]["ref"] == "file:1"


async def test_a_file_written_again_with_no_move_between_is_told_to_move(store):
    from fakes import Script, finish, make_state, orch, runner_for

    write = {"tool": "write_file", "name": "Austin trip plan.html", "content": PAGE}

    def orchestrator(context, n):
        if n < 2:
            assert "rejected_decision" not in context
            return orch(write)
        assert "only repeats" in context["rejected_decision"]
        return orch(finish("Here is the page."))

    state = make_state(store)
    await runner_for(store, Script(Orchestrator=orchestrator)).run(state)
    assert state["status"] == "completed"
    assert len(store.rows("SELECT id FROM attachments WHERE purpose='written'")) == 1


def a_jpeg(colour="navy", size=(1600, 900)):
    import io as _io

    from PIL import Image

    out = _io.BytesIO()
    Image.new("RGB", size, colour).save(out, "JPEG")
    return out.getvalue()


async def test_a_page_shows_pictures_by_ref_and_the_file_holds_them_while_its_text_keeps_the_refs(store, monkeypatch):
    import io as _io
    from pathlib import Path

    from fakes import Script, finish, make_state, orch, runner_for
    from PIL import Image

    state = make_state(store)
    clipped = store.image("run", "s1", a_jpeg(), kind="clip", caption="Half Dome from Glacier Point")
    page = PAGE.replace("<h1>", f'<img src="image:{clipped}" alt="Half Dome"><h1>')
    write = {"tool": "write_file", "name": "Yosemite weekend.html", "content": page}
    await runner_for(store, Script(Orchestrator=[orch(write), orch(finish("Here is the page."))])).run(state)

    row = store.rows("SELECT * FROM attachments WHERE purpose='written'")[0]
    kept = Path(row["path"]).read_text(encoding="utf-8")
    assert f"image:{clipped}" not in kept and 'src="data:image/jpeg;base64,' in kept
    # The picture is made small enough for a page, and the text the agents read again keeps the short ref.
    data = base64.b64decode(kept.split("base64,")[1].split('"')[0])
    assert max(Image.open(_io.BytesIO(data)).size) == attachments.PAGE_PICTURE_SIDE
    assert row["text"] == page and row["size"] == len(kept.encode("utf-8"))
    with api_client(store, monkeypatch) as client:
        assert client.get(f"/api/uploads/{row['id']}/text").json()["text"] == kept


async def test_a_page_written_again_in_a_later_task_keeps_the_pictures_of_the_earlier_one(store):
    from pathlib import Path

    from fakes import Script, finish, make_state, orch, runner_for

    make_state(store)
    clipped = store.image("run", "s1", a_jpeg(), kind="clip", caption="Half Dome")
    state = make_state(store, id="later")
    page = PAGE.replace("<h1>", f"<img src='image:{clipped}'><h1>")
    write = {"tool": "write_file", "name": "Yosemite weekend.html", "content": page}
    await runner_for(store, Script(Orchestrator=[orch(write), orch(finish("Updated."))])).run(state)
    row = store.rows("SELECT * FROM attachments WHERE purpose='written'")[0]
    assert "src='data:image/jpeg;base64," in Path(row["path"]).read_text(encoding="utf-8")


async def test_a_page_with_a_picture_the_chat_does_not_hold_is_not_kept_and_the_journal_says_why(store):
    from fakes import Script, finish, make_state, orch, runner_for

    state = make_state(store)
    store.execute("INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?)", ("elsewhere", "other-chat", "completed", "{}", 0))
    theirs = store.image("elsewhere", "s1", a_jpeg(), kind="clip", caption="not this chat's")
    page = PAGE.replace("<h1>", f'<img src="image:{theirs}"><img src="file:77"><h1>')
    write = {"tool": "write_file", "name": "Yosemite weekend.html", "content": page}
    await runner_for(store, Script(Orchestrator=[orch(write), orch(finish("I could not write it."))])).run(state)

    assert store.rows("SELECT id FROM attachments WHERE purpose='written'") == []
    line = next(j["line"] for j in store.load(state["id"])["journal"] if j["line"].startswith("could not write"))
    assert f"image:{theirs}, file:77" in line and "no picture for" in line


async def test_a_page_the_phone_shows_problems_in_is_written_again_and_then_kept(store):
    from fakes import FakeDevices, Script, finish, make_state, orch, runner_for

    devices = FakeDevices(None)
    wide = "1 part(s) stick out past the right edge of a 412 px phone screen: table 640 px wide"
    devices.page_looks = [{"problems": [wide], "notes": []},
                          {"problems": [], "notes": ["it is 6 screens long with no jump links to its parts"]}]
    write = {"tool": "write_file", "name": "Austin trip plan.html", "content": PAGE}

    def orchestrator(context, n):
        assert "rejected_decision" not in context  # writing it again after it was not kept is no repeat
        if n == 1:
            assert "did not keep Austin trip plan.html" in str(context["journal"]) and "640 px wide" in str(context["journal"])
        return orch(write) if n < 2 else orch(finish("Here is the page."))

    state = make_state(store)
    await runner_for(store, Script(Orchestrator=orchestrator), devices=devices).run(state)
    assert state["status"] == "completed" and len(devices.pages_looked_at) == 2
    rows = store.rows("SELECT id FROM attachments WHERE purpose='written'")
    assert len(rows) == 1
    kept = next(j["line"] for j in store.load(state["id"])["journal"] if j["line"].startswith("wrote file:"))
    assert "Looked at on the phone: on a phone (412 px wide) it is 2 screens long; still: it is 6 screens long" in kept


async def test_a_page_that_shows_problems_twice_is_kept_the_second_time_with_them_said(store):
    from fakes import FakeDevices, Script, finish, make_state, orch, runner_for

    devices = FakeDevices(None)
    devices.page_looks = [{"problems": ["2 picture(s) did not show: Half Dome"], "notes": []}] * 2
    write = {"tool": "write_file", "name": "Austin trip plan.html", "content": PAGE}
    state = make_state(store)
    await runner_for(store, Script(Orchestrator=[orch(write), orch(write), orch(finish("Here it is."))]),
                     devices=devices).run(state)
    assert len(store.rows("SELECT id FROM attachments WHERE purpose='written'")) == 1
    kept = next(j["line"] for j in store.load(state["id"])["journal"] if j["line"].startswith("wrote file:"))
    assert "still: 2 picture(s) did not show: Half Dome" in kept


async def test_a_page_is_kept_unlooked_at_when_the_phone_cannot_draw_it(store):
    from app.errors import DeviceError
    from fakes import FakeDevices, Script, finish, make_state, orch, runner_for

    devices = FakeDevices(None)
    devices.page_looks = [DeviceError("Chrome could not be started on the phone")]
    write = {"tool": "write_file", "name": "Austin trip plan.html", "content": PAGE}
    state = make_state(store)
    await runner_for(store, Script(Orchestrator=[orch(write), orch(finish("Here it is."))]), devices=devices).run(state)
    kept = next(j["line"] for j in store.load(state["id"])["journal"] if j["line"].startswith("wrote file:"))
    assert kept.endswith("the user has it as a card in the chat.")


def test_what_the_phone_measured_reads_as_problems_and_notes():
    from app.gateway.pages import findings

    found = findings({"viewport": True, "width": 412, "screens": 7.5, "wide": ["table.flights 640 px wide"],
                      "wide_count": 1, "small": ["9 px: \"Prepared by penrose\""], "small_count": 1, "pictures": 2,
                      "cramped": ["table: 4 columns, 8 of 16 cells wrapped to 3+ lines"],
                      "missing": ["Half Dome"], "web": [], "jumps": 0, "nowhere": ["day-9"], "links": 4})
    assert len(found["problems"]) == 5 and found["notes"] == ["it is 7.5 screens long with no jump links to its parts"]
    assert found["seen"] == "on a phone (412 px wide) it is 7.5 screens long, with 2 picture(s) and 4 link(s) to the web"
    clean = findings({"viewport": True, "width": 412, "screens": 2, "wide": [], "small": [], "pictures": 0,
                      "missing": [], "web": [], "jumps": 0, "nowhere": [], "links": 0})
    assert clean["problems"] == [] and clean["notes"] == []


def test_a_page_with_too_many_pictures_is_refused():
    import io as _io

    from PIL import Image

    page = "".join(f'<img src="image:{n}">' for n in range(40))
    noise = bytes(range(256)) * 4000  # does not shrink: each picture stays big
    out = _io.BytesIO()
    Image.frombytes("RGB", (1200, 800), (noise * 3)[: 1200 * 800 * 3]).save(out, "JPEG", quality=95)
    with pytest.raises(attachments.Rejected, match="Show fewer pictures"):
        attachments.with_pictures(page, lambda ref: out.getvalue())


def test_only_a_file_penrose_wrote_is_read_back_whole(store, monkeypatch):
    chat(store)
    with api_client(store, monkeypatch) as client:
        doc = ready(client, "notes.txt", b"the code is 4821")
        assert client.get(f"/api/uploads/{doc}/text").status_code == 404
        assert client.get("/api/uploads/999/text").status_code == 404


def test_write_file_takes_text_files_and_a_page_without_scripts():
    from app.errors import Rejected
    from app.tools.orchestrator import WriteFile

    WriteFile(name="Austin trip plan.html", content=PAGE).check([], {})
    WriteFile(name="guests.csv", content="name,plus one\nJordan,yes\n").check([], {})
    for name, content, why in (
        ("plan.docx", "x", "text files and PDFs"),
        ("plan", "x" * 10, "text files and PDFs"),
        ("plan.pdf", PAGE.replace("<h1>", "<script>x()</script><h1>"), "no scripts"),
        ("plan.pdf", PAGE + "🎸" * (attachments.PAGE_BYTES // 4 + 1), "A page to print holds"),
        ("plan.html", "   ", "needs content"),
        ("plan.html", PAGE.replace("<h1>", "<SCRIPT src=x></SCRIPT><h1>"), "no scripts"),
        ("plan.txt", "x" * (attachments.WRITTEN_CHARS + 1), "the most is"),
    ):
        with pytest.raises(Rejected, match=why):
            WriteFile(name=name, content=content).check([], {})
    # A script is only what an .html page may not hold: a text file that mentions one is text.
    WriteFile(name="notes.md", content="Use <script src=...> to load it.").check([], {})
    # A .pdf is a page too: the same text, printed.
    WriteFile(name="Jordan Avery resume.pdf", content=PAGE).check([], {})


PDF = b"%PDF-1.7\n" + bytes(range(256)) + b"\n%%EOF"


def printer(monkeypatch, reply=None, token="pdf-token"):
    """The desktop app's control server, as attachments.pdf_of reaches it; returns the requests it got."""
    from app.config import settings

    asked = []

    def handler(request):
        asked.append((request.method, request.url.path, request.headers.get("authorization"), request.content))
        return reply or httpx.Response(200, content=PDF, headers={"content-type": "application/pdf"})

    # Only a client made with no transport of its own (pdf_of's) is answered here; the tests' other clients keep theirs.
    real = httpx.AsyncClient
    monkeypatch.setattr(attachments.httpx, "AsyncClient", lambda **kw: real(**{"transport": httpx.MockTransport(handler), **kw}))
    monkeypatch.setattr(settings, "desktop_control_url", "http://desktop")
    monkeypatch.setattr(settings, "desktop_pdf_token", token)
    return asked


async def test_a_pdf_is_the_page_printed_by_the_desktop_app_and_saved_as_its_bytes(store, monkeypatch):
    from pathlib import Path

    from fakes import Script, finish, make_state, orch, runner_for

    asked = printer(monkeypatch)
    write = {"tool": "write_file", "name": "Jordan Avery resume.pdf", "content": PAGE}
    state = make_state(store)
    await runner_for(store, Script(Orchestrator=[orch(write), orch(finish("Here is the résumé."))])).run(state)

    assert asked == [("POST", "/pdf", "Bearer pdf-token", PAGE.encode())]
    row = store.rows("SELECT * FROM attachments WHERE purpose='written'")[0]
    assert (row["name"], row["mime"], row["kind"], row["size"]) == ("Jordan Avery resume.pdf", "application/pdf", "document", len(PDF))
    # The file is the print; its text is the page, which a later turn reads to write it again.
    assert Path(row["path"]).read_bytes() == PDF and row["text"] == PAGE
    assert any(j["line"].startswith(f"wrote file:{row['id']} (Jordan Avery resume.pdf, ") for j in store.load(state["id"])["journal"])
    with api_client(store, monkeypatch) as client:
        got = client.get(f"/api/uploads/{row['id']}/text").json()
    assert set(got) == {"name", "mime", "base64"} and got["mime"] == "application/pdf"
    assert base64.b64decode(got["base64"]) == PDF


@pytest.mark.parametrize("reply, said", [
    (None, "which is not running here. Write it as an .html page instead."),
    (httpx.Response(422, json={"error": "Drawing the page took too long."}), "could not be printed to a PDF. Drawing the page took too long."),
    (httpx.Response(200, content=b"<html>not a pdf</html>"), "could not be printed to a PDF."),
    (httpx.Response(200, content=b"%PDF" + b"x" * attachments.PDF_BYTES), "the most is"),
])
async def test_a_pdf_that_cannot_be_printed_is_not_kept_and_the_journal_says_why(store, monkeypatch, reply, said):
    from fakes import Script, finish, make_state, orch, runner_for

    if reply is not None:
        printer(monkeypatch, reply)
    write = {"tool": "write_file", "name": "Jordan Avery resume.pdf", "content": PAGE}
    state = make_state(store)
    await runner_for(store, Script(Orchestrator=[orch(write), orch(finish("I could not make the PDF."))])).run(state)

    assert store.rows("SELECT id FROM attachments WHERE purpose='written'") == []
    assert store.rows("SELECT id FROM messages WHERE source='File'") == []
    line = next(j["line"] for j in store.load(state["id"])["journal"] if j["line"].startswith("could not write"))
    assert line.startswith("could not write Jordan Avery resume.pdf: ") and said in line


# --- reading a file again: open it, whatever its type ----------------------------------------------------------------


def pdf_of_pictures(*sizes, rotate=0):
    """A scan: a PDF whose pages are one picture each, with no text."""
    from pypdf import PdfReader, PdfWriter

    out = io.BytesIO()
    pages = [Image.new("RGB", size, (200, 200, 200)) for size in sizes]
    pages[0].save(out, "PDF", save_all=True, append_images=pages[1:])
    if not rotate:
        return out.getvalue()
    writer = PdfWriter()
    for page in PdfReader(out).pages:
        writer.add_page(page.rotate(rotate))
    turned = io.BytesIO()
    writer.write(turned)
    return turned.getvalue()


def kept(store, tmp_path, name, data, kind="document", purpose="read", mime=""):
    path = tmp_path / f"{len(list(tmp_path.iterdir()))}-{name}"
    path.write_bytes(data)
    return attachments.ref(attachments.keep(store, "chat", path, name, mime, kind, purpose))


def read(store, *refs, part=1):
    return attachments.opened(store, "chat", [{"ref": r, "part": part} for r in refs])


async def test_a_photo_read_once_is_opened_again_by_its_ref_beside_the_look_up_that_needs_it(store, monkeypatch):
    from fakes import FakeDevices, Script, finish, orch, runner_for

    chat(store)
    store.execute("DELETE FROM runs")
    with api_client(store, monkeypatch) as client:
        photo = ready(client, "receipt.png", png(), mime="image/png")
        state = client.post("/api/chats/chat/messages", json={"content": "log this", "attachments": [photo]}).json()
    again = {"tool": "read_file", "files": [f"file:{photo}"]}
    look = {"tool": "look_up", "queries": ["exchange rate"]}
    turns = [
        orch(again),  # refused: the photo is open in front of it
        orch(look, again),  # with a call whose answer it wants beside the photo: taken
        orch(look),
        orch(again),  # and later, by itself
        orch(finish("Logged.")),
    ]
    model = Script(Orchestrator=turns)
    await runner_for(store, model, devices=FakeDevices()).run(store.load(state["id"]))
    calls = [c for c in model.calls if c["agent"] == "Orchestrator"]
    assert [len(c["images"] or []) for c in calls] == [1, 1, 1, 0, 1]
    assert "open in front of you now" in calls[1]["context"]["rejected_decision"]
    assert calls[2]["context"]["files_read"] == [{"ref": f"file:{photo}", "name": "receipt.png", "pictures": "picture 1"}]
    assert "files_read" not in calls[3]["context"]  # one decision, then put away
    assert calls[4]["context"]["trigger"] == "files_read"
    after = store.load(state["id"])
    assert "reading" not in after and any(j["line"] == f"opened to read: file:{photo}" for j in after["journal"])


async def test_a_turn_that_only_keeps_a_note_still_has_the_files_in_front_of_it(store, monkeypatch):
    from fakes import FakeDevices, Script, finish, orch, runner_for

    chat(store)
    store.execute("DELETE FROM runs")
    with api_client(store, monkeypatch) as client:
        photo = ready(client, "p.png", png(), mime="image/png")
        state = client.post("/api/chats/chat/messages", json={"content": "look", "attachments": [photo]}).json()
    model = Script(Orchestrator=[orch({"tool": "note", "notes": ["a photo of a receipt"]}), orch(finish("Done."))])
    await runner_for(store, model, devices=FakeDevices()).run(store.load(state["id"]))
    assert [len(c["images"] or []) for c in model.calls if c["agent"] == "Orchestrator"] == [1, 1]


def test_a_long_document_is_listed_by_how_it_begins_and_read_in_parts(store, tmp_path):
    chat(store)
    text = "".join(f"line {n}\n" for n in range(9000))
    assert len(text) > attachments.TEXT_CHARS
    long = attachments.write(store, "chat", "log.txt", text)
    short = attachments.write(store, "chat", "short.txt", "four words are here")
    listed = attachments.sent_documents(store, "chat")
    assert [(d["ref"], len(d["text"]), d.get("cut")) for d in listed] == [
        (attachments.ref(long), attachments.EXCERPT_CHARS, True), (attachments.ref(short), 19, None)]
    # Nothing is lost past what the list shows, for a file penrose wrote and for one the user gave.
    for ref in (attachments.ref(long), kept(store, tmp_path, "log.txt", text.encode())):
        whole, part, more = "", 1, True
        while more:
            _, [entry] = read(store, ref, part=part)
            whole, part, more = whole + entry["text"], part + 1, "more" in entry
            assert not more or entry["more"] == f"it goes on: read_file with part {part}"
        assert whole == text
        assert read(store, ref, part=part)[1][0]["not_read"] == f"there is no part {part}"


def test_documents_that_come_together_share_one_part(store, monkeypatch):
    chat(store)
    with api_client(store, monkeypatch) as client:
        ids = [ready(client, f"{n}.txt", b"x" * 20_000) for n in range(3)]
    _, files = attachments.opened(store, "chat", attachments.arrived(store, ids))
    assert [len(f["text"]) for f in files] == [8000] * 3
    assert all(f["more"] == "it goes on: read_file opens it whole" for f in files)


def test_a_scanned_pdf_is_read_as_pictures_of_its_pages(store, tmp_path):
    chat(store)
    pages = attachments.SCAN_PAGES + 2
    scan = kept(store, tmp_path, "scan.pdf", pdf_of_pictures(*[(300, 400)] * pages))
    jpegs, [entry] = read(store, scan)
    assert len(jpegs) == attachments.SCAN_PAGES and all(j[:2] == b"\xff\xd8" for j in jpegs)
    assert entry["pictures"] == f"pictures 1 to {attachments.SCAN_PAGES}" and entry["more"].endswith("part 2")
    jpegs, [entry] = read(store, scan, part=2)
    assert len(jpegs) == 2 and "more" not in entry
    assert read(store, scan, part=3)[1][0]["not_read"] == "there is no part 3"
    turned, _ = read(store, kept(store, tmp_path, "turned.pdf", pdf_of_pictures((300, 400), rotate=90)))
    assert Image.open(io.BytesIO(turned[0])).size == (400, 300)


def test_every_kind_of_file_opens_the_same_way_or_says_why_not(store, tmp_path):
    chat(store)
    clip = store.image("run", "s1", a_jpeg(), kind="clip", caption="Order")
    refs = [
        f"image:{clip}",
        kept(store, tmp_path, "menu.docx", docx("Soup 4 dollars")),
        kept(store, tmp_path, "photo.png", png(), kind="image", purpose="phone"),  # put on the phone by the user
        kept(store, tmp_path, "app.apk", b"PK", kind="file", purpose="phone"),
        kept(store, tmp_path, "broken.pdf", b"%PDF-1.4 nothing"),
        "file:999", "image:999",
    ]
    jpegs, files = read(store, *refs)
    assert [f["ref"] for f in files] == refs and len(jpegs) == 2
    assert files[0]["pictures"] == "picture 1" and "Soup 4 dollars" in files[1]["text"] and files[2]["pictures"] == "picture 2"
    assert "open_link" in files[3]["not_read"] and "could not be opened" in files[4]["not_read"]
    assert files[5]["not_read"] == "this chat has no such file" and files[6]["not_read"] == "this chat has no such picture"
    store.execute("INSERT INTO chats(id,title,created) VALUES ('other','x',0)")
    assert attachments.opened(store, "other", [{"ref": refs[1]}])[1][0]["not_read"] == "this chat has no such file"


def test_more_pictures_than_a_request_carries_are_left_for_another_turn(store, tmp_path):
    chat(store)
    refs = [kept(store, tmp_path, f"{n}.png", png(), kind="image") for n in range(attachments.PICTURES_AT_ONCE + 1)]
    jpegs, files = read(store, *refs)
    assert len(jpegs) == attachments.PICTURES_AT_ONCE and "in a turn of its own" in files[-1]["not_read"]


def test_text_cut_inside_a_character_keeps_its_encoding(tmp_path):
    path = tmp_path / "menu.txt"
    path.write_bytes(("a" + "\u20ac" * 5000).encode("utf-8"))
    assert attachments.read_document(path, 1000)[0] == "a" + "\u20ac" * 999


async def test_the_gate_opens_a_file_from_earlier_in_the_chat_and_answers_from_it(store, monkeypatch):
    from fakes import FakeDevices, Script, finish, orch, runner_for

    chat(store)
    store.execute("DELETE FROM runs")
    with api_client(store, monkeypatch) as client:
        photo = ready(client, "receipt.png", png(), mime="image/png")
        client.post("/api/chats/chat/messages", json={"content": "what's the total?", "attachments": [photo]})
        store.execute("DELETE FROM runs")
        state = client.post("/api/chats/chat/messages", json={"content": "and when was it printed?"}).json()
    read_it = {"actions": [{"tool": "read_file", "files": [f"file:{photo}"]}]}

    async def run(last):
        model = Script(**{"Fast response": lambda context, n: read_it if n == 0 else {"actions": [last]},
                          "Orchestrator": [orch(finish("Done."))]})
        await runner_for(store, model, devices=FakeDevices()).run(store.load(state["id"]))
        return model.calls

    calls = await run({"tool": "answer", "text": "At 7:42 PM."})
    assert [len(c["images"] or []) for c in calls[:2]] == [0, 1]  # not in front of it until it asks
    assert calls[1]["context"]["files_read"] == [{"ref": f"file:{photo}", "name": "receipt.png", "pictures": "picture 1"}]
    assert "reading" not in store.load(state["id"])


def test_a_file_named_by_its_name_is_told_to_use_its_ref(store):
    chat(store)
    assert "by its ref" in read(store, "receipt.png")[1][0]["not_read"]
