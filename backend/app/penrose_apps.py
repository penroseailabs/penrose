"""penrose's own apps (android/apps): small Android apps made for the agents, for work that is slow or needs an
account in the apps people use. The user's data lives in them, on the phone; penrose only operates them.

The catalogue (catalog.json, written by android/apps/build.py) says for each what it is for, its actions, its version
and its APK's hash. Two copies are read as one, the newer version of each app counting:
- the one that ships with penrose, APKs beside it (desktop/assets/android/apps; `android/apps` in an installed copy);
- the one the gateway fetches once a day from penrose's public repository (gateway/own_apps.py) into
  `<data_dir>/apps`, so an app can be added or improved without a new penrose. Its APKs are downloaded when an app is
  first used, and are only installed when they match the hash.

The orchestrator reads what every app does (`for_agent`) and uses one with `use_app`; whether it is on the phone yet is
the gateway's business.
"""

import hashlib
import json
import logging
import re
from pathlib import Path

from .config import settings

log = logging.getLogger("penrose_apps")

FORMAT = 1  # of the catalogue; one written for a later penrose is left alone
CONTENT = Path(__file__).resolve().parents[2]  # the repository, or an installed copy's content folder
SHIPPED = (CONTENT / "desktop" / "assets" / "android" / "apps", CONTENT / "android" / "apps")
MAX_CATALOG_BYTES = 1_000_000
MAX_APK_BYTES = 50_000_000
_read = {}  # path -> (mtime, its apps)


def fetched_dir():
    return settings.data_dir / "apps"


def parse(text):
    """The apps a catalogue lists, those that are whole and well named; ValueError when it is not a catalogue."""
    body = json.loads(text)
    if not isinstance(body, dict) or body.get("format") != FORMAT or not isinstance(body.get("apps"), list):
        raise ValueError("not a catalogue this penrose reads")
    return [app for app in body["apps"] if whole(app)]


def whole(app):
    return (isinstance(app, dict)
            and re.fullmatch(r"[a-z][a-z0-9-]{0,40}", str(app.get("id", ""))) is not None
            and re.fullmatch(r"app\.penrose\.[a-z0-9_.]{1,60}", str(app.get("package", ""))) is not None
            and re.fullmatch(r"[a-z0-9][a-z0-9-]*\.apk", str(app.get("file", ""))) is not None
            and re.fullmatch(r"[0-9a-f]{64}", str(app.get("sha256", ""))) is not None
            and isinstance(app.get("version"), int) and app["version"] > 0
            and isinstance(app.get("size"), int) and 0 < app["size"] <= MAX_APK_BYTES
            and all(isinstance(app.get(k), str) and app[k] for k in ("name", "description"))
            and isinstance(app.get("actions"), list)
            and all(isinstance(a, dict) and isinstance(a.get("name"), str) for a in app["actions"]))


def _apps(folder):
    """The apps of the catalogue in `folder`, [] without a readable one; read again only when the file changes."""
    file = folder / "catalog.json"
    try:
        stamp = file.stat().st_mtime_ns
        if _read.get(file, (None,))[0] != stamp:
            _read[file] = (stamp, parse(file.read_text("utf-8")))
        return _read[file][1]
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log.warning("%s is not read: %s", file, exc)
        return []


def catalog():
    """Every app penrose has, by name; of one listed twice the newer version, the shipped one when they are equal."""
    found = {}
    for folder in (*SHIPPED, fetched_dir()):
        for app in _apps(folder):
            if app["id"] not in found or app["version"] > found[app["id"]]["version"]:
                found[app["id"]] = {**app, "folder": folder}
    return sorted(found.values(), key=lambda app: app["name"].lower())


def find(name):
    """The app by its id, name or package, or None."""
    wanted = " ".join(str(name or "").lower().split())
    return next((app for app in catalog() if wanted in (app["id"], app["name"].lower(), app["package"])), None)


def apk(app):
    """Its APK on this computer, checked against the catalogue's hash; None when it has yet to be downloaded."""
    for file in (app["folder"] / app["file"], fetched_dir() / f"{app['id']}-{app['version']}.apk"):
        if file.is_file() and hashlib.sha256(file.read_bytes()).hexdigest() == app["sha256"]:
            return file
    return None


def action(named):
    """(app, action) for an action by the name the agent gives it, "Expenses.add"; (None, None) when no app has it.
    The action alone is enough while only one app has one of that name."""
    name, _, last = str(named or "").strip().rpartition(".")
    apps = [app for app in catalog() if any(a["name"] == last for a in app["actions"])]
    if name:
        apps = [app for app in apps if app["package"] == (find(name) or {}).get("package")]
    return (apps[0], last) if len(apps) == 1 else (None, None)


def for_agent():
    """What the orchestrator reads of each app: the same on every call until the catalogue changes. An action's name
    says its app, "Expenses.add". Apart, in a field of its own, the app was left out: by deepseek-flash without
    thinking in 41 of 100 calls, and in none of 100 with the one name (2026-12-23)."""
    return [{"name": app["name"], "package": app["package"], "description": app["description"],
             "actions": [{"name": f"{app['name']}.{a['name']}",
                          **{k: a[k] for k in ("description", "args", "example") if a.get(k)}} for a in app["actions"]]}
            for app in catalog()]
