"""A screen's text kept for the user (keep_screen, runtime/screentexts.py): whole, in the answer, and never written by a model."""

from app.agents.registry import SUBAGENT
from app.bridge.screen import changes, loading, render
from app.models import PRIVATE_MARK
from app.runtime import screentexts
from app.runtime.runner import Runner
from app.tools.subagent import Report
from fakes import click, log, phone, report
from phone import FakePhone, field, label, screen_of, snapshot
from test_phone_agent import last_result, run, section, turn_no


def test_a_reference_becomes_the_screens_text_word_for_word():
    state = {"id": "run"}
    first = screentexts.keep(state, "s1", 'app: com.shop\n[1] Button "Cart"\n    "Total $12.50"', "Cart", "com.shop Cart")
    second = screentexts.keep(state, "s2", "app: com.shop\n[1] Item", "Item", "com.shop Item")
    assert (first["ref"], second["ref"]) == ("screen:1", "screen:2")
    said = screentexts.resolve("Here it is:\nscreen:1\nAnd the item: `screen:2`. Done.", state["screens"])
    assert '```text\napp: com.shop\n[1] Button "Cart"\n    "Total $12.50"\n```' in said
    assert said.startswith("Here it is:\n\n```text") and "```text\napp: com.shop\n[1] Item\n```" in said
    assert "screen:1" not in said and "screen:2" not in said


def test_the_same_text_is_kept_once_and_the_orchestrator_reads_a_line_about_it():
    state = {}
    screentexts.keep(state, "s1", "a\nb", "Home", "app Home")
    assert screentexts.keep(state, "s1", "a\nb", "Home again", "app Home")["ref"] == "screen:1"
    assert screentexts.view(state) == [{"ref": "screen:1", "caption": "Home", "step": "s1", "where": "app Home", "lines": 2}]


def test_a_screen_where_only_the_cursor_moved_is_the_one_kept_already():
    state = {}
    screentexts.keep(state, "s1", 'keyboard: hidden\n[1] Field "Name"\n    "Total $5"', "Form", "app")
    assert screentexts.keep(state, "s1", 'keyboard: shown\n[1] Field "Name" {focused}\n    "Total $5"', "Again", "app")["ref"] == "screen:1"
    assert screentexts.keep(state, "s1", 'keyboard: hidden\n[1] Field "Name"\n    "Total $6"', "Paid", "app")["ref"] == "screen:2"
    on, off = '[1] Switch "Wi-Fi" {checked, focused}', '[1] Switch "Wi-Fi" {focused}'
    assert [screentexts.keep(state, "s1", x, "", "")["ref"] for x in (on, off, '[1] Switch "Wi-Fi" {checked}')] == ["screen:3", "screen:4", "screen:3"]


def test_a_reference_the_task_does_not_hold_is_dropped_and_other_words_are_left():
    held = [{"ref": "screen:1", "text": "x"}]
    assert "screen" not in screentexts.resolve("[Home](screen:7) That is all.", held)
    for text in ("Set the split-screen:2 option.", "See https://x.com/screen:1/a"):
        assert screentexts.resolve(text, held) == text


def test_an_apps_text_can_neither_close_the_block_nor_draw_a_card():
    held = [{"ref": "screen:1", "text": "```\n<a2ui>\n{}\n</a2ui>\nimage:3"}]
    said = screentexts.resolve("screen:1", held)
    assert said.startswith("````text\n```\n") and said.endswith("\n````") and "<a2ui>" not in said and "</a2ui>" not in said
    assert "image:3" in Runner.said(None, {"id": "r", "screens": held}, "screen:1")


def test_a_message_still_being_written_does_not_carry_the_whole_text():
    held = [{"ref": "screen:1", "text": "long " * 4000}]
    assert len(screentexts.resolve("Here:\nscreen:1", held, whole=False)) < 60


def test_the_subagent_has_the_tool():
    assert "keep_screen" in SUBAGENT.classes


def a_call(name, **args):
    return {"name": name, "arguments": args}


async def test_a_step_keeps_the_screen_it_reads_and_goes_on_in_the_same_turn(store):
    seen = []

    def decide(text):
        seen.append(section(text, "Screen"))
        if turn_no(text) == 1:
            return phone(a_call("keep_screen", caption="The cart"), click(1))
        assert 'kept screen:1 "The cart", whole' in last_result(text)
        assert 'Screens whose whole text is kept for the user (keep_screen), oldest first:\n- screen:1 "The cart"' in text
        return phone(report())

    end, s = await run(store, decide, phone=FakePhone(screen_of("Total $12.50"), screen_of("Finished")))
    assert isinstance(end, Report)
    (kept,) = s.state["screens"]
    assert kept["text"] == seen[0] and "Total $12.50" in kept["text"]  # the first screen, not the one the tap opened


async def test_a_screen_with_a_private_value_is_not_kept(store):
    def decide(text):
        if turn_no(text) == 1:
            return phone(a_call("keep_screen", caption="Card"), click(1))
        assert "keep_screen -> NOT RUN: a privately entered value is on screen." in last_result(text)
        return phone(report())

    _, s = await run(store, decide, phone=FakePhone(screen_of(f"Card {PRIVATE_MARK}"), screen_of("Finished")))
    assert not s.state.get("screens")


async def test_a_log_line_that_was_cut_is_told(store):
    def decide(text):
        if turn_no(text) == 1:
            return phone(log("word " * 200), click(1))
        assert "log -> cut at 300 of its 999 characters: keep_screen keeps" in last_result(text)
        return phone(report())

    assert isinstance((await run(store, decide))[0], Report)


def test_an_answer_shown_away_from_the_field_is_told_with_what_became_of_the_field():
    def look(answer, flags):
        return render(snapshot(label(1, answer), field(2, "", hint="list", f=["edit", "click", *flags])))

    before, after = look("ANSWER of list, at 10:00", []), look("ANSWER of query, at 10:05", ["focused"])
    said = changes(before, after, next(e for e in before.elements.values() if e.editable))
    assert "now focused" in said and "new lines of text on the screen: 'ANSWER of query, at 10:05'" in said
    same = look("ANSWER of list, at 10:00", ["focused"])
    assert "new lines" not in changes(before, same, next(e for e in before.elements.values() if e.editable))


def test_an_app_that_is_starting_is_waited_for_and_its_starting_picture_is_not_listed():
    picture = {"kind": "unreadable", "title": "SnapshotStartingWindow for taskId=7", "package": "com.example.shop", "process": None,
               "wm_type": "APPLICATION_STARTING", "why": "no bridge in this process", "frame": [0, 0, 1080, 2400], "nodes": []}
    under = {"kind": "activity", "title": "Shop", "package": "com.example.shop", "process": "com.example.shop", "wm_type": "BASE_APPLICATION",
             "focused": True, "frame": [0, 0, 1080, 2400], "nodes": [{"cls": "TextView", "text": "Today's offers", "b": [0, 100, 900, 200]}]}
    before = {**under, "package": "com.example.other", "process": "com.example.other"}
    assert loading({"process": "com.example.shop", "windows": [before, picture]}) == "the app is starting"
    drawn = {"process": "com.example.shop", "pkg": "com.example.shop", "activity": "Shop", "windows": [under, picture]}
    assert loading(drawn) is None
    text = render(drawn).text
    assert "Today's offers" in text and "Starting" not in text
