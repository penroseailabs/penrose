"""Build penrose's own apps into desktop/assets/android/apps, with the catalogue penrose reads (catalog.json).

    python android/apps/build.py              # every app
    python android/apps/build.py expenses     # only this one; the others keep their entry and APK
    python android/apps/build.py --out DIR     # to try them: what ships, and so what the running penrose uses, stays

An app is a folder here with an AndroidManifest.xml (its versionCode decides what is newer: raise it for every
change that ships), assets/app.json (what it is and does, for the agent), res/ and src/. The kit's sources are
compiled into each. Same toolchain as the bridge and the home app (android/toolchain.py): no Gradle.
"""

import argparse
import hashlib
import json
import shutil
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from toolchain import ASSETS, Tools, run  # noqa: E402

OUT = ASSETS / "apps"
ANDROID = "{http://schemas.android.com/apk/res/android}"
# Files an app takes from penrose itself, into its assets: one copy of the script that reads a web page.
BRIDGE = HERE.parents[1] / "backend" / "app" / "bridge"
SHARED = {"web": [BRIDGE / "web.js", BRIDGE / "autoconsent.js"]}


def names():
    return sorted(p.parent.name for p in HERE.glob("*/AndroidManifest.xml"))


def build(name, tools, to=OUT):
    """One app's APK and its entry in the catalogue, the APK in `to`."""
    app = HERE / name
    about = json.loads((app / "assets" / "app.json").read_text("utf-8"))
    manifest = ET.parse(app / "AndroidManifest.xml").getroot()
    if about["id"] != name or about["package"] != manifest.get("package"):
        sys.exit(f"{name}: assets/app.json and the manifest name different apps")
    out = app / "build"
    shutil.rmtree(out, ignore_errors=True)
    classes, dex, gen = out / "classes", out / "dex", out / "gen"
    for d in (classes, dex, gen):
        d.mkdir(parents=True)
    assets = shutil.copytree(app / "assets", out / "assets")
    for file in SHARED.get(name, ()):
        shutil.copyfile(file, assets / file.name)
    compiled, unsigned, aligned = out / "res.zip", out / "unsigned.apk", out / "aligned.apk"
    run(tools.tool("aapt2"), "compile", "--dir", app / "res", "-o", compiled)
    run(tools.tool("aapt2"), "link", "-o", unsigned, "--manifest", app / "AndroidManifest.xml", "-A", assets,
        "-I", tools.android_jar, "--java", gen, "--auto-add-overlay", compiled)
    sources = [*(HERE / "kit" / "src").rglob("*.java"), *(app / "src").rglob("*.java"), *gen.rglob("*.java")]
    run(tools.javac, *tools.java8(), "-d", classes, *sorted(sources))
    run(tools.tool("d8"), "--release", "--min-api", "30", "--lib", tools.android_jar, "--output", dex,
        *sorted(classes.rglob("*.class")))
    with zipfile.ZipFile(unsigned, "a") as apk:
        apk.write(dex / "classes.dex", "classes.dex")
    run(tools.tool("zipalign"), "-f", "-p", "4", unsigned, aligned)
    to.mkdir(parents=True, exist_ok=True)
    final = to / f"{name}.apk"
    tools.sign(aligned, out / f"{name}.apk")
    shutil.copyfile(out / f"{name}.apk", final)
    data = final.read_bytes()
    return {**about, "version": int(manifest.get(f"{ANDROID}versionCode")), "file": final.name, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def build_all(wanted=(), tools=None, to=OUT):
    catalog = to / "catalog.json"
    known = {a["id"]: a for a in json.loads(catalog.read_text("utf-8"))["apps"]} if catalog.exists() else {}
    tools = tools or Tools()
    for name in wanted or names():
        known[name] = build(name, tools, to)
    apps = [known[name] for name in names() if name in known]
    catalog.write_text(json.dumps({"format": 1, "apps": apps}, indent=2, ensure_ascii=False) + "\n", "utf-8", newline="\n")
    return [to / a["file"] for a in apps] + [catalog]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("apps", nargs="*", choices=[*names(), []], help="which to build (default: all)")
    parser.add_argument("--out", type=Path, default=OUT, help="the folder to build into (default: what ships)")
    parser.add_argument("--sdk")
    parser.add_argument("--jdk")
    args = parser.parse_args()
    for path in build_all(args.apps, Tools(args.sdk, args.jdk), args.out.resolve()):
        print(f"{path}  {path.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
