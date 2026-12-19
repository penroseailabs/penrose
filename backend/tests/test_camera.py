"""gateway/camera.py: what is put on the phone's camera, and when a live view comes off by itself."""

import asyncio
import base64
import io

import pytest
from fastapi import HTTPException
from PIL import Image

from app.gateway import camera, core, watch


def picture(kind="JPEG", size=(640, 480), **save):
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, kind, **save)
    return base64.b64encode(out.getvalue()).decode()


@pytest.fixture
def phone(monkeypatch):
    """One phone whose camera file is a list here: what was written, None for taken off."""
    written = []

    async def put(serial, data):
        written.append(data)

    async def command_result(*args, **kwargs):
        written.append(None)
        return b"", b"", 0

    monkeypatch.setitem(core.slots, "device-1", "emulator-5554")
    monkeypatch.setattr(camera, "put", put)
    monkeypatch.setattr(core, "command_result", command_result)
    monkeypatch.setattr(watch, "notify", lambda: None)
    camera.now_showing.clear()
    yield written
    camera.now_showing.clear()


def test_a_photo_is_written_again_upright_and_no_larger_than_the_camera_reads():
    sideways = Image.new("RGB", (4000, 3000), "white")
    exif = Image.Exif()
    exif[0x0112] = 6  # turn a quarter clockwise to see it upright
    out = io.BytesIO()
    sideways.save(out, "JPEG", exif=exif)
    made = Image.open(io.BytesIO(camera.prepared("photo", base64.b64encode(out.getvalue()).decode())))
    assert made.format == "JPEG" and made.size == (1950, 2600) and not made.getexif().get(0x0112)


def test_a_live_frame_goes_through_as_it_came_and_anything_but_a_jpeg_is_refused():
    frame = picture()
    assert camera.prepared("camera", frame) == base64.b64decode(frame)
    for bad in (picture("PNG"), base64.b64encode(b"not a picture at all" * 20).decode(), "%%%" * 50, picture(size=(8, 8))):
        with pytest.raises(HTTPException) as refused:
            camera.prepared("screen", bad)
        assert refused.value.status_code == 422


async def test_a_photo_stays_and_a_live_view_comes_off_when_its_pictures_stop(phone, monkeypatch):
    monkeypatch.setattr(camera, "QUIET_SECONDS", 0.05)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(camera.asyncio, "sleep", lambda seconds: real_sleep(0.02))
    await camera.show("device-1", camera.Shown(kind="photo", picture=picture()))
    await real_sleep(0.15)
    assert camera.showing("device-1") == "photo" and None not in phone

    await camera.show("device-1", camera.Shown(kind="camera", picture=picture()))
    assert camera.showing("device-1") == "camera"
    await real_sleep(0.2)
    assert camera.showing("device-1") is None and phone[-1] is None


async def test_taking_it_off_and_a_phone_coming_up_leave_the_camera_empty(phone):
    await camera.show("device-1", camera.Shown(kind="photo", picture=picture()))
    await camera.forget("device-1")  # this process put it there: it stays
    assert camera.showing("device-1") == "photo"
    assert await camera.clear("device-1") == {"camera": None}
    assert camera.showing("device-1") is None and phone[-1] is None
    phone.clear()
    await camera.forget("device-1")  # nothing known: what an earlier session left is removed
    assert phone == [None]


async def test_the_agents_are_told_what_is_on_the_camera_of_the_phone_they_use():
    from types import SimpleNamespace

    from app.runtime import runner

    class Devices:
        async def phones(self):
            return [{"id": "device-1", "camera": "screen"}, {"id": "device-2"}]

    async def slot_of(state):
        return state

    stand_in = SimpleNamespace(devices=Devices(), search_slot=slot_of)
    assert await runner.Runner.phone_camera(stand_in, "device-1") == "the user's shared screen, live"
    assert await runner.Runner.phone_camera(stand_in, "device-2") == runner.CAMERA_EMPTY
    assert await runner.Runner.phone_camera(stand_in, None) == runner.CAMERA_EMPTY
