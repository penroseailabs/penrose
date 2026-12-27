"""penrose's own apps on the phone: run their actions, put them there, keep the list of them fresh (penrose_apps.py).

An action goes over the home app's socket (`app_run`), and the home app calls the app's content provider: Android
starts the app when it is not running, nothing comes on screen, and an answer takes a few milliseconds. So, like the
home app's search, it needs no lease and can run while a step works on the phone.

The home app also says when the app is missing or older than the catalogue's version. Then the APK is installed (kept
on this computer, or downloaded once) and the actions run after it: the first use of an app installs it, with no
store and no account. An update that cannot be had does not stop the version that is there from being used.
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import time
from collections import defaultdict

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .. import penrose_apps
from ..config import settings
from . import core
from .home import MAX_REPLY_BYTES, SOCKET

router = APIRouter()
log = logging.getLogger("gateway.own_apps")

RUN_SECONDS = 30
DOWNLOAD_SECONDS = 120
CHECK_SECONDS = 3600  # how often it looks whether the catalogue is due: this computer may have slept through it
installing = defaultdict(asyncio.Lock)  # one install at a time on each phone
_job = None


class Call(BaseModel):
    action: str = Field(min_length=1, max_length=60)
    args: dict = Field(default_factory=dict)


class RunRequest(BaseModel):
    app: str
    calls: list[Call] = Field(min_length=1)
    # The user's private values that are in the calls' args: hidden from every answer and screen read from now on.
    private: list[str] = Field(default_factory=list)


async def ask(slot, request):
    """One request to the home app on the phone; HTTPException when it does not answer."""
    port = (await core.adb(slot, "forward", "tcp:0", f"localabstract:{SOCKET}", timeout=8)).decode().strip()
    if not port.isdigit():
        raise HTTPException(503, f"adb forward returned {port!r}")
    writer = None
    sent = False
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", int(port), limit=MAX_REPLY_BYTES)
        writer.write((json.dumps(request) + "\n").encode())
        await writer.drain()
        sent = True
        line = await asyncio.wait_for(reader.readline(), RUN_SECONDS)
        # adb accepts the connection even when nothing listens on the phone, and then closes it.
        if not line:
            raise HTTPException(503, "The penrose home app is not running on the phone.")
        return json.loads(line)
    except TimeoutError:
        raise HTTPException(504, "The app did not answer in time: whether it was done is not known.") from None
    except (OSError, ValueError) as exc:
        raise HTTPException(503, f"The penrose home app did not answer ({type(exc).__name__})"
                                 + (": whether it was done is not known." if sent else ".")) from None
    finally:
        if writer:
            with contextlib.suppress(Exception):
                writer.close()
        with contextlib.suppress(Exception):
            await core.command_result("-s", core.slots[slot], "forward", "--remove", f"tcp:{port}", timeout=5)


async def download(app):
    """The app's APK from where the catalogue came from, kept once it matches the catalogue's hash."""
    if not settings.apps_feed:
        raise OSError("downloads are off")
    data = await fetch(app["file"], app["size"])
    if hashlib.sha256(data).hexdigest() != app["sha256"]:
        raise OSError("the download is not the file the catalogue describes")
    return keep(f"{app['id']}-{app['version']}.apk", data)


async def fetch(name, limit):
    """A file of the feed, at most `limit` bytes."""
    data = b""
    async with (httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": "penrose"}) as client,
                asyncio.timeout(DOWNLOAD_SECONDS), client.stream("GET", settings.apps_feed.rstrip("/") + "/" + name) as r):
        r.raise_for_status()
        async for chunk in r.aiter_bytes():
            data += chunk
            if len(data) > limit:
                raise OSError(f"{name} is larger than it should be")
    return data


def keep(name, data):
    folder = penrose_apps.fetched_dir()
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f"{name}.part"
    part.write_bytes(data)
    return part.replace(folder / name)


async def install(slot, app):
    """Put the app on the phone, or its newer version over the older (its data stays). None, or why not."""
    file = await asyncio.to_thread(penrose_apps.apk, app)
    if file is None:
        try:
            file = await download(app)
        except (httpx.HTTPError, OSError) as exc:  # TimeoutError is an OSError
            log.warning("%s %s could not be downloaded: %s", app["id"], app["version"], exc)
            return "it could not be downloaded"
    stdout, stderr, code = await core.command_result("-s", core.slots[slot], "install", "-r", "-g", str(file), timeout=120)
    if code:
        why = (stdout + stderr).decode(errors="replace").strip()
        log.warning("%s %s was not installed: %s", app["id"], app["version"], why[-500:])
        return f"Android refused it: {why[-200:]}"
    log.info("installed %s %s", app["id"], app["version"])
    return None


@router.post("/devices/{slot}/apps/run")
async def run(slot: str, body: RunRequest):
    """{"answers": [...]}: each call's answer in order, up to the first that failed. `installed`: true when the app was
    put on the phone for it."""
    core.require_slot(slot)
    app = penrose_apps.find(body.app)
    if app is None:
        raise HTTPException(404, f"penrose has no app of its own called {body.app!r}.")
    request = {"cmd": "app_run", "package": app["package"], "version": app["version"],
               "calls": [call.model_dump() for call in body.calls]}
    for value in body.private:
        core.redactions[slot].add(value)  # before the call: its own answer is scrubbed too
    reply, new = await ask(slot, request), False
    if not reply.get("ok") and "installed" in reply:
        async with installing[slot]:
            reply = await ask(slot, request)  # another request may have installed it meanwhile
            if not reply.get("ok") and "installed" in reply:
                there = reply["installed"]
                problem = await install(slot, app)
                if problem and not there:
                    raise HTTPException(503, f"{app['name']} could not be put on the phone: {problem}.")
                new = not there
                reply = await ask(slot, {**request, "version": there if problem else app["version"]})
    if not reply.get("ok"):
        raise HTTPException(503, str(reply.get("error") or f"{app['name']} is not on the phone.")[:300])
    return core.scrub({"answers": reply["answers"], "installed": new}, core.redactions.get(slot, set()))


# --- the catalogue, once a day ------------------------------------------------------------------------------------

async def refresh():
    """Fetch the catalogue; True when a readable one came. A feed that fails leaves the last one in use."""
    try:
        data = await fetch("catalog.json", penrose_apps.MAX_CATALOG_BYTES)
        penrose_apps.parse(data.decode("utf-8"))
    except (httpx.HTTPError, OSError, ValueError) as exc:
        log.info("the list of penrose's apps was not fetched: %s", exc)
        return False
    keep("catalog.json", data)
    return True


def due():
    """Whether the last catalogue is older than a day."""
    try:
        return time.time() - (penrose_apps.fetched_dir() / "catalog.json").stat().st_mtime > settings.apps_feed_hours * 3600
    except OSError:
        return True


async def follow():
    while True:
        if due():
            await refresh()
        await asyncio.sleep(CHECK_SECONDS)


async def start():
    global _job
    if settings.apps_feed:
        _job = asyncio.create_task(follow())


async def close():
    if _job:
        _job.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _job
