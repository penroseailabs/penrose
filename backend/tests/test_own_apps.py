"""penrose's own apps: the catalogue the orchestrator reads, the gateway's install on first use, and `use_app`."""

import asyncio
import hashlib
import json
import re

import httpx
import pytest
from app import penrose_apps
from app.config import settings
from app.errors import DeviceError
from app.gateway import core, own_apps
from fakes import FakeDevices, Script, finish, make_state, orch, runner_for


def entry(version=1, apk=b"apk", **extra):
    return {"id": "logbook", "name": "Logbook", "package": "app.penrose.logbook", "description": "Keeps a log.",
            "actions": [{"name": "add", "description": "Add a line.", "args": {"line": "required"}}, {"name": "list"}],
            "version": version, "file": "logbook.apk", "size": len(apk), "sha256": hashlib.sha256(apk).hexdigest(), **extra}


def publish(folder, *apps):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "catalog.json").write_text(json.dumps({"format": 1, "apps": list(apps)}), "utf-8")


@pytest.fixture
def shipped(tmp_path, monkeypatch):
    folder = tmp_path / "shipped"
    monkeypatch.setattr(penrose_apps, "SHIPPED", (folder,))
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(penrose_apps, "_read", {})
    monkeypatch.setattr(settings, "apps_feed", "https://feed.example/apps")
    publish(folder, entry())
    (folder / "logbook.apk").write_bytes(b"apk")
    return folder


# --- the catalogue ----------------------------------------------------------------------------------------------

def test_the_catalogue_that_ships_is_whole_and_its_apks_are_the_ones_it_describes(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    apps = penrose_apps.catalog()
    assert "expenses" in [a["id"] for a in apps]
    assert all(penrose_apps.apk(a) for a in apps)
    assert {"add", "list", "change", "remove", "restore", "query"} == {a["name"] for a in penrose_apps.find("Expenses")["actions"]}


def test_the_newer_of_two_versions_counts_and_an_app_only_the_feed_has_is_there_too(shipped):
    publish(penrose_apps.fetched_dir(), entry(3), entry(id="tides", name="Tides", package="app.penrose.tides", file="tides.apk"))
    assert [(a["name"], a["version"]) for a in penrose_apps.catalog()] == [("Logbook", 3), ("Tides", 1)]
    publish(shipped, entry(4))
    penrose_apps._read.clear()
    assert penrose_apps.find("app.penrose.logbook")["version"] == 4


@pytest.mark.parametrize("bad", [
    {"file": "../../evil.apk"}, {"package": "com.someone.else"}, {"version": "9"}, {"sha256": ""}, {"id": "../x"},
    {"size": 10**9}, {"description": ""}, {"actions": ["add"]},
])
def test_an_entry_that_is_not_whole_is_left_out(shipped, bad):
    publish(penrose_apps.fetched_dir(), entry(9, **{k: v for k, v in bad.items() if k != "version"}) | bad)
    assert [a["version"] for a in penrose_apps.catalog()] == [1]


def test_a_catalogue_for_a_later_penrose_or_a_broken_one_changes_nothing(shipped):
    folder = penrose_apps.fetched_dir()
    folder.mkdir(parents=True)
    for text in ('{"format": 2, "apps": []}', "<html>", "[]"):
        (folder / "catalog.json").write_text(text, "utf-8")
        penrose_apps._read.clear()
        assert [a["name"] for a in penrose_apps.catalog()] == ["Logbook"]


def test_the_agent_reads_what_an_app_does_not_how_it_is_shipped(shipped):
    assert penrose_apps.for_agent() == [{
        "name": "Logbook", "package": "app.penrose.logbook", "description": "Keeps a log.",
        "actions": [{"name": "Logbook.add", "description": "Add a line.", "args": {"line": "required"}}, {"name": "Logbook.list"}]}]


def test_the_actions_an_app_describes_are_the_ones_its_code_has():
    """app.json is all the agent knows of an app: an action named only there fails, one only in the code is never used."""
    for folder in (penrose_apps.CONTENT / "android" / "apps").glob("*/assets/app.json"):
        code = "\n".join(f.read_text("utf-8") for f in (folder.parents[1] / "src").rglob("*Actions.java"))
        run = code[code.index("String run("):]
        in_code = re.findall(r'case "(\w+)": return', run[:run.index("default:")])
        actions = json.loads(folder.read_text("utf-8"))["actions"]
        assert [a["name"] for a in actions] == in_code
        assert all(a["description"] and a["args"] and a["example"] for a in actions)


def test_what_an_app_says_of_itself_fits_the_screen_an_agent_reads_it_on():
    """The kit's screen gives each action's example as the hint of its field, which a screen reading cuts at 300
    characters, and all of it has to leave room for an answer (android/apps/kit MethodScreen)."""
    for file in (penrose_apps.CONTENT / "android" / "apps").glob("*/assets/app.json"):
        app = json.loads(file.read_text("utf-8"))
        examples = [json.dumps(a["example"], separators=(",", ":"), ensure_ascii=False) for a in app["actions"]]
        assert max(len(e) for e in examples) <= 300
        assert len(app["description"]) + sum(len(a["description"]) + len(a["args"]) for a in app["actions"]) + sum(map(len, examples)) <= 3_500
        assert app.get("opens_with", "") in ["", *(a["name"] for a in app["actions"])]


# --- the gateway ------------------------------------------------------------------------------------------------

@pytest.fixture
async def phone(shipped, monkeypatch):
    """A phone whose home app runs the calls of the apps installed on it: {"installed", "installs", "ran"}."""
    state = {"installed": 0, "installs": [], "ran": [], "next": 1, "refuse": None}

    async def serve(reader, writer):
        while line := await reader.readline():
            r = json.loads(line)
            if state["installed"] == 0 or state["installed"] < r["version"]:
                reply = {"ok": False, "installed": state["installed"]}
            else:
                state["ran"] += [c["action"] for c in r["calls"]]
                reply = {"ok": True, "answers": [{"ok": True, "did": c["action"]} for c in r["calls"]]}
            writer.write((json.dumps(reply) + "\n").encode())
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)

    async def adb(slot, *args, **kwargs):
        return str(server.sockets[0].getsockname()[1]).encode()

    async def command_result(*args, **kwargs):
        if args[2] == "install":
            state["installs"].append(args[-1])
            if state["refuse"]:
                return b"", state["refuse"], 1
            state["installed"] = state["next"]
        return b"", b"", 0

    monkeypatch.setattr(core, "slots", {"device-1": "emulator-5554"})
    monkeypatch.setattr(core, "adb", adb)
    monkeypatch.setattr(core, "command_result", command_result)
    monkeypatch.setattr(own_apps, "installing", own_apps.defaultdict(asyncio.Lock))
    async with server:
        yield state


def request(*actions, app="Logbook"):
    return own_apps.RunRequest(app=app, calls=[{"action": a} for a in actions])


async def test_the_first_use_installs_the_app_once_and_runs_the_calls_once(phone):
    first, second = await asyncio.gather(own_apps.run("device-1", request("add", "list")), own_apps.run("device-1", request("list")))
    assert len(phone["installs"]) == 1 and phone["ran"].count("add") == 1
    assert [a["did"] for a in first["answers"]] == ["add", "list"]
    assert sorted((first["installed"], second["installed"])) == [False, True]
    assert (await own_apps.run("device-1", request("list")))["installed"] is False


async def test_a_newer_version_is_put_over_the_old_and_one_that_cannot_be_had_leaves_the_old_in_use(phone, monkeypatch):
    phone["installed"] = 1
    publish(penrose_apps.fetched_dir(), entry(2, b"newer"))

    async def offline(name, limit):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(own_apps, "fetch", offline)
    assert (await own_apps.run("device-1", request("list")))["answers"] == [{"ok": True, "did": "list"}]
    assert phone["installs"] == []

    async def online(name, limit):
        return b"newer"

    monkeypatch.setattr(own_apps, "fetch", online)
    phone["next"] = 2
    body = await own_apps.run("device-1", request("list"))
    assert phone["installed"] == 2 and body["installed"] is False  # an update is no news to the user
    assert penrose_apps.apk(penrose_apps.find("Logbook")).read_bytes() == b"newer"


async def test_a_download_that_is_not_the_described_file_is_never_installed(phone, monkeypatch):
    publish(penrose_apps.fetched_dir(), entry(2, b"newer"))

    async def tampered(name, limit):
        return b"other"

    monkeypatch.setattr(own_apps, "fetch", tampered)
    with pytest.raises(own_apps.HTTPException) as failed:
        await own_apps.run("device-1", request("add"))
    assert "could not be put on the phone" in failed.value.detail
    assert phone["installs"] == [] and phone["ran"] == []


async def test_a_refused_install_says_why_and_an_unknown_app_is_no_app_of_penroses(phone):
    phone["refuse"] = b"Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]"
    with pytest.raises(own_apps.HTTPException) as failed:
        await own_apps.run("device-1", request("add"))
    assert "INSUFFICIENT_STORAGE" in failed.value.detail
    with pytest.raises(own_apps.HTTPException) as failed:
        await own_apps.run("device-1", request("add", app="com.example.bank"))
    assert failed.value.status_code == 404


async def test_the_catalogue_is_fetched_when_it_is_a_day_old_and_a_bad_one_is_not_kept(shipped, monkeypatch):
    served = {"body": json.dumps({"format": 1, "apps": [entry(5)]}).encode()}

    async def fetch(name, limit):
        assert name == "catalog.json"
        return served["body"]

    monkeypatch.setattr(own_apps, "fetch", fetch)
    assert own_apps.due()
    assert await own_apps.refresh() and not own_apps.due()
    assert penrose_apps.find("Logbook")["version"] == 5
    served["body"] = b"<html>Not found</html>"
    assert not await own_apps.refresh()
    assert penrose_apps.find("Logbook")["version"] == 5


# --- the orchestrator -------------------------------------------------------------------------------------------

def use(action, **args):
    return {"tool": "use_app", "action": action if "." in action else f"Logbook.{action}", "args": args}


async def test_an_app_is_used_without_a_step_and_the_next_decision_reads_its_answer(store, shipped):
    devices = FakeDevices()
    devices.app_answers = [{"answers": [{"ok": True, "text": "Recorded 1 line:\nid | line\n#7 | Watered the plants"}], "installed": True}]

    def orchestrator(context, n):
        assert context["penrose_apps"][0]["actions"][0]["name"].startswith("Logbook.")
        if n == 0:
            return orch(use("add", line="Watered the plants"))
        assert context["trigger"] == "app_answered"
        entry, = context["app_results"]
        assert entry["action"] == "Logbook.add" and "just now" in entry["installed"]
        assert entry["answer"] == ["Recorded 1 line:", "id | line", "#7 | Watered the plants"]
        return orch(finish("Logged."))

    state = make_state(store)
    await runner_for(store, Script(Orchestrator=orchestrator), devices=devices).run(state)
    assert state["status"] == "completed" and not state["plan"]
    assert devices.app_runs == [("app.penrose.logbook", [{"action": "add", "args": {"line": "Watered the plants"}}])]
    assert devices.acquired == []  # nobody needs the phone for it


async def test_a_call_that_failed_and_the_ones_not_run_are_told_and_so_is_an_app_that_could_not_be_reached(store, shipped):
    devices = FakeDevices()
    devices.app_answers = [{"answers": [{"ok": False, "error": "no such line"}]}, DeviceError("whether it was done is not known")]

    def orchestrator(context, n):
        if n == 0:
            return orch(use("add"), use("list"))
        if n == 1:
            assert context["app_results"] == [{"action": "Logbook.add", "args": {}, "failed": "no such line"},
                                              {"action": "Logbook.list", "not_run": "the one before it failed"}]
            return orch(use("list"))
        assert context["app_results"][2] == {"action": "Logbook.list", "args": {}, "failed": "whether it was done is not known"}
        return orch(finish("That line is not there."))

    state = make_state(store)
    await runner_for(store, Script(Orchestrator=orchestrator), devices=devices).run(state)
    assert state["status"] == "completed"
    assert any("Logbook.add failed: no such line" in line for line in map(str, state["journal"]))


async def test_a_task_a_notification_woke_uses_only_the_apps_its_watch_names(store, shipped):
    def orchestrator(context, n):
        if n == 0:
            return orch(use("add"))
        assert "not among the apps its watch names" in context["rejected_decision"]
        return orch(finish("Not recorded."))

    devices = FakeDevices()
    state = make_state(store, scope=["com.example.bank"])
    await runner_for(store, Script(Orchestrator=orchestrator), devices=devices).run(state)
    assert devices.app_runs == []

    state = make_state(store, scope=["com.example.bank", "app.penrose.logbook"])
    script = Script(Orchestrator=lambda context, n: orch(use("add")) if n == 0 else orch(finish("Recorded.")))
    await runner_for(store, script, devices=devices).run(state)
    assert len(devices.app_runs) == 1


async def test_an_app_penrose_does_not_have_is_refused_with_the_ones_it_has(store, shipped):
    def orchestrator(context, n):
        if n == 0:
            return orch(use("Splitwise.add"))
        assert "there are: Logbook." in context["rejected_decision"]
        return orch(finish("ok"))

    state = make_state(store)
    await runner_for(store, Script(Orchestrator=orchestrator)).run(state)
    assert state["status"] == "completed"


async def test_the_calls_of_a_turn_go_to_each_app_in_order_and_stop_at_a_failure(store, shipped):
    publish(shipped, entry(), entry(id="tides", name="Tides", package="app.penrose.tides", file="tides.apk"))
    penrose_apps._read.clear()
    devices = FakeDevices()
    devices.app_answers = [{"answers": [{"ok": True, "text": "one"}, {"ok": True, "text": "two"}]},
                           {"answers": [{"ok": False, "error": "no tides"}]}]

    def orchestrator(context, n):
        if n == 0:
            return orch(use("add"), use("list"), use("Tides.list"), use("add"))
        assert context["app_results"] == [
            {"action": "Logbook.add", "answer": ["one"]}, {"action": "Logbook.list", "answer": ["two"]},
            {"action": "Tides.list", "args": {}, "failed": "no tides"},
            {"action": "Logbook.add", "not_run": "the one before it failed"}]
        return orch(finish("ok"))

    state = make_state(store)
    await runner_for(store, Script(Orchestrator=orchestrator), devices=devices).run(state)
    assert state["status"] == "completed"
    assert [(app, [c["action"] for c in calls]) for app, calls in devices.app_runs] == [
        ("app.penrose.logbook", ["add", "list"]), ("app.penrose.tides", ["list"])]


def test_an_action_is_found_by_its_whole_name_and_by_its_own_only_while_one_app_has_it(shipped):
    assert [penrose_apps.action(n)[1] for n in ("Logbook.add", "logbook.add", "app.penrose.logbook.add", "add")] == ["add"] * 4
    assert penrose_apps.action("Splitwise.add") == penrose_apps.action("Logbook.fly") == penrose_apps.action("") == (None, None)
    publish(shipped, entry(), entry(id="tides", name="Tides", package="app.penrose.tides", file="tides.apk"))
    penrose_apps._read.clear()
    assert penrose_apps.action("add") == (None, None)
    assert penrose_apps.action("Tides.add")[0]["name"] == "Tides"


async def test_a_private_entry_goes_to_the_app_and_nowhere_else(store, shipped):
    devices = FakeDevices()
    seen = []

    def orchestrator(context, n):
        seen.append(json.dumps(context))
        return orch(use("add", line="{private:1}", more=[{"line": " {private:1} "}])) if n == 0 else orch(finish("Done."))

    state = make_state(store)
    with store.connect() as db:
        store.add_private(db, state["chat_id"], [("Example password", "made-up-Pw-42")])
    devices.app_answers = [{"answers": [{"ok": False, "error": "the page left"}]}]
    await runner_for(store, Script(Orchestrator=orchestrator), devices=devices).run(state)
    (_, [call]), = devices.app_runs
    assert call["args"] == {"line": "made-up-Pw-42", "more": [{"line": "made-up-Pw-42"}]}
    assert devices.app_private == ["made-up-Pw-42"] * 2  # told to the gateway, which hides it from what comes back
    assert "{private:1}" in seen[1] and "made-up-Pw-42" not in "".join(seen) + json.dumps(state)


async def test_an_entry_the_user_never_gave_is_not_typed(store, shipped):
    devices = FakeDevices()

    def orchestrator(context, n):
        if n == 0:
            return orch(use("add", line="{private:3}"))
        assert "no private entry #3" in context["app_results"][0]["failed"]
        return orch(finish("It needs the password."))

    await runner_for(store, Script(Orchestrator=orchestrator), devices=devices).run(make_state(store))
    assert devices.app_runs == []
