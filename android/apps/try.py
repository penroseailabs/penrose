"""Try one of penrose's own apps on a test phone, straight from a build that has not shipped (PLAYBOOK.md, section 6).

    python android/apps/build.py --out DIR notes
    python android/apps/try.py emulator-5600 DIR notes                       # install it, then every example as written
    python android/apps/try.py emulator-5600 DIR notes add '{"notes": ...}'  # one call, the JSON exactly as typed
    python android/apps/try.py emulator-5600 DIR notes --screen              # its screen, as an agent reads it

A phone with root (scripts/test_phone.py). It asks the app's provider as root, which needs neither the home app nor the
catalogue. Never the user's phone: what it writes stays in the app.
"""

import argparse
import asyncio
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2] / "backend"
ON_PHONE = "/data/local/tmp/penrose-try.sh"
USERS = ("emulator-5570", "emulator-5580")  # the user's own phone, and the image setup builds


def adb(args, *command):
    done = subprocess.run([args.adb, "-s", args.serial, *command], capture_output=True, text=True, encoding="utf-8", timeout=60)
    if done.returncode:
        sys.exit((done.stdout + done.stderr).strip())
    return done.stdout


def call(args, package, method, typed):
    # `content` takes a colon in a value only as \: and the JSON goes by a file, so that no shell between here and there reads it.
    extra = shlex.quote("args:s:" + typed.replace("\\", "\\\\").replace(":", "\\:"))
    script = f"content call --uri content://{package}.tools --method action --arg {shlex.quote(method)} --extra {extra} 2>&1\n"
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "call.sh"
        file.write_text(script, "utf-8", newline="\n")
        adb(args, "push", str(file), ON_PHONE)
    out = adb(args, "shell", f'su -c "sh {ON_PHONE}"; rm {ON_PHONE}')
    found = re.search(r"answer=(\{.*\})\}\]\s*$", out, re.DOTALL)
    if not found:
        return False, out.strip()
    answer = json.loads(found[1], strict=False)
    return answer["ok"], answer.get("text") or answer.get("error")


async def screen(serial, adb_path):
    sys.path.insert(0, str(BACKEND))
    from app.bridge.devices import XposedDevice
    from app.bridge.screen import render
    from app.config import settings

    settings.adb_path = adb_path
    device = XposedDevice(serial)
    try:
        return render(await device.snapshot_display()).text
    finally:
        await device.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("serial")
    parser.add_argument("folder", type=Path, help="where build.py --out put it")
    parser.add_argument("app")
    parser.add_argument("method", nargs="?")
    parser.add_argument("json", nargs="?", default="{}")
    parser.add_argument("--screen", action="store_true")
    parser.add_argument("--adb", default=os.environ.get("ADB_PATH", "adb"))
    args = parser.parse_args()
    if args.serial in USERS:
        sys.exit(f"{args.serial} is not a test phone")
    sys.stdout.reconfigure(encoding="utf-8")
    app = next(a for a in json.loads((args.folder / "catalog.json").read_text("utf-8"))["apps"] if a["id"] == args.app)
    if args.screen:
        adb(args, "shell", f"am start -W -n {app['package']}/app.penrose.kit.MethodScreen")
        text = asyncio.run(screen(args.serial, args.adb))
        print(f"{text}\n\n{len(text)} characters")
        return
    if args.method:
        calls = [(args.method, args.json)]
    else:
        adb(args, "install", "-r", "-g", str(args.folder / app["file"]))
        calls = [(a["name"], json.dumps(a["example"], ensure_ascii=False)) for a in app["actions"]]
    for method, typed in calls:
        done, said = call(args, app["package"], method, typed)
        print(f"--- {method} {typed}\n{'' if done else 'REFUSED: '}{said}\n")


if __name__ == "__main__":
    main()
