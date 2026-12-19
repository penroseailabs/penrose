"""What the phone's camera shows: the user's photo, their own camera or their shared screen, from the phone view.

The phone is an emulator: it has no lens. relay-bridge gives every app that opens the camera one picture, read from a
file on the phone (android/bridge CameraFeed.java), and this module writes that file. A photo stays until it is
replaced or taken off. A camera or a shared screen is a run of pictures from the window or the phone app: when they
stop coming, the last one is taken off, so a view that closed never leaves a frozen frame of the user's room behind.
A phone that comes up starts with nothing on its camera.

No lease: nothing on the screen changes, and an app sees the picture only when it opens the camera.
"""

import asyncio
import base64
import binascii
import io
import logging
import time
import typing
from collections import defaultdict

from fastapi import APIRouter, HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field

from ..bridge import adbwire
from ..config import settings
from . import core, watch

log = logging.getLogger("gateway.camera")
router = APIRouter(prefix="/devices/{slot}")
PICTURE = "/data/local/tmp/penrose-camera.jpg"  # CameraFeed.PICTURE
# Written beside it and moved over it, so an app never reads half a picture; readable by every app.
WRITE = f"cat > {PICTURE}.new && chmod 644 {PICTURE}.new && mv -f {PICTURE}.new {PICTURE}"
LIVE = ("camera", "screen")
QUIET_SECONDS = 6  # a camera or screen that sent nothing for this long has stopped
PHOTO_SIDE = 2600  # the longest side a photo keeps (CameraFeed reads no more)
MAX_SIDE = 4096
MAX_BYTES = 3 * 1024 * 1024

now_showing = {}  # slot -> {"kind": "photo" | "camera" | "screen", "at": monotonic seconds}
locks = defaultdict(asyncio.Lock)
guards = {}


class Shown(BaseModel):
    kind: typing.Literal["photo", "camera", "screen"]
    picture: str = Field(min_length=100, max_length=4_000_000)  # a JPEG, base64


def showing(slot):
    return now_showing.get(slot, {}).get("kind")


def prepared(kind, encoded):
    """The JPEG to put on the phone. A photo is decoded whole and written again: turned the way its EXIF says, no
    larger than the camera reads. A frame of a live view arrives many times a second and is only checked."""
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "That picture did not arrive whole") from None
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "That picture is too big for the phone's camera")
    try:
        image = Image.open(io.BytesIO(data))
        if image.format != "JPEG" or not 16 <= min(image.size) or max(image.size) > MAX_SIDE:
            raise HTTPException(422, "The phone's camera takes a JPEG picture of an ordinary size")
        if kind in LIVE:
            return data
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((PHOTO_SIDE, PHOTO_SIDE))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=90)
        return out.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise HTTPException(422, "That picture could not be read") from None


async def put(serial, data):
    try:
        _, stderr, code = await adbwire.write(serial, WRITE, data, timeout=15)
    except adbwire.Unavailable:
        proc = await asyncio.create_subprocess_exec(
            settings.adb_path, "-s", serial, "exec-in", WRITE,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(data), 15)
        except BaseException:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            raise
        code = proc.returncode
    if code:
        raise HTTPException(502, "The phone did not take the picture" + (
            f": {stderr.decode(errors='replace').strip()[-200:]}" if stderr else "."))


@router.put("/camera")
async def show(slot: str, body: Shown):
    core.require_slot(slot)
    data = await asyncio.to_thread(prepared, body.kind, body.picture)
    async with locks[slot]:
        try:
            await put(core.slots[slot], data)
        except TimeoutError:
            raise HTTPException(504, "The phone did not answer") from None
        before = showing(slot)
        now_showing[slot] = {"kind": body.kind, "at": time.monotonic()}
    if body.kind in LIVE and (slot not in guards or guards[slot].done()):
        guards[slot] = asyncio.create_task(guard(slot))
    if before != body.kind:
        watch.notify()
    return {"camera": body.kind}


async def guard(slot):
    """While a camera or screen is shown: take it off once its pictures stop coming."""
    while (shown := now_showing.get(slot)) and shown["kind"] in LIVE:
        if time.monotonic() - shown["at"] > QUIET_SECONDS:
            log.info("%s: the %s shown on the camera stopped: taken off", slot, shown["kind"])
            await take_off(slot)
            return
        await asyncio.sleep(2)


@router.delete("/camera")
async def clear(slot: str):
    core.require_slot(slot)
    await take_off(slot)
    return {"camera": None}


async def take_off(slot):
    async with locks[slot]:
        await core.command_result("-s", core.slots[slot], "shell", f"rm -f {PICTURE} {PICTURE}.new")
        gone = now_showing.pop(slot, None)
    if gone:
        watch.notify()


async def forget(slot):
    """The phone has just come up, or this process has: whatever an earlier session left on the camera goes."""
    if slot not in now_showing:
        try:
            await take_off(slot)
        except Exception as exc:  # the phone is up either way
            log.info("%s: could not clear the camera: %s", slot, exc)
