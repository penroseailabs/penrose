"""What reaches a subagent while it works: the conversation, a newer code, a button pressed over and over, a pause.
From the run of 2026-12-22 that typed a dead code, pressed Submit until the site blocked it, and asked for a password
the user had already given."""

import time

import pytest
from app import delivery
from app.agents.registry import SUBAGENT
from app.errors import NeedUser
from app.runtime import phone as phone_module
from app.runtime.phone import code_in
from fakes import (
    FakeDevices,
    Script,
    click,
    finish,
    make_state,
    orch,
    phone,
    report,
    run_step,
    runner_for,
    set_plan,
    step_spec,
)
from phone import FakePhone, element, field, label, snapshot
from test_phone_agent import Session, section

LOGIN = step_spec("login")


def otp_screen(left):
    """A code screen whose countdown moves on every reading, as the site's did."""
    return snapshot(label("t", f"Time Remaining: 2 min {left} sec"), field("f", hint="Please enter OTP character 1"),
                    element("s", "SUBMIT"), element("r", "Resend"))


def type_code(code):
    return {"tool": "interact", "element": 1, "interaction": "type", "value": code}


def tell(store, state, content, mode):
    store.execute("INSERT INTO inbox(run_id,chat_id,mode,content,created) VALUES (?,?,?,?,?)",
                  (state["id"], state["chat_id"], mode, content, time.time()))


def notices(call):
    return section(call["context"], "Notices") or ""


@pytest.mark.parametrize(("message", "code"), [
    ("429626", "429626"), ("482 913", "482913"),
    ("Mail · Shop: Sign-in OTP\nYour one-time password is 429626 on the portal. Valid for 15 minutes.", "429626"),
    ("Your order 429626 is on its way", None), ("Your code will come by mail", None), ("skip it", None),
])
def test_the_code_a_message_brings(message, code):
    assert code_in(message) == code


async def test_the_step_reads_the_conversation_as_it_grows(store):
    state = make_state(store)
    seen = []

    def subagent(text, n):
        seen.append(text)
        if n == 0:
            store.message("chat", "user", "The portal password is maple-42")
            return phone(click(1))
        return phone(report(summary="In."))

    model = Script(Orchestrator=lambda c, n: [orch(set_plan(LOGIN), run_step("login")), orch(finish("In."))][n], Subagent=subagent)
    await runner_for(store, model, devices=FakeDevices(FakePhone(otp_screen(9)))).run(state)
    assert state["status"] == "completed"
    assert "maple-42" not in seen[0]
    assert '"content": "The portal password is maple-42"' in section(seen[1], "conversation")


@pytest.mark.parametrize(("mode", "content", "says"), [
    (delivery.NOTICE, "Mail · Shop: Your one-time password is 429626", "An app on the phone just showed this"),
    ("steer", "429626", "The user just wrote"),
])
async def test_a_newer_code_is_set_against_the_one_typed(store, mode, content, says):
    def decide(text):
        n = len(s.model.of(SUBAGENT.name))
        if n == 1:
            return phone(type_code("196402"))
        if n == 2:
            tell(store, s.state, content, mode)
            return phone(click(2))
        return phone(report())

    s = Session(store, decide, phone=FakePhone(lambda done: otp_screen(50 - done)))
    await listening(s)
    told = notices(s.model.of(SUBAGENT.name)[2])
    assert says in told and "429626, and the last one you typed was 196402" in told


async def listening(s):
    """Runs the session as the orchestrator starts a step: hearing what comes while it works."""
    from app.runtime.phone import PhoneAgent
    from app.tools.subagent import Report

    s.session = PhoneAgent(s.runner, s.state, s.step, SUBAGENT, brief=s.brief, max_turns=s.max_turns,
                           give_up=lambda reason: Report(status="failed", summary=reason), listens=True)
    return await s.session.run()


async def test_a_button_pressed_again_with_the_same_values_is_told_though_a_countdown_moves(store):
    turns = [phone(type_code("196402"))] + [phone(click(2))] * 5 + [phone(type_code("429626")), phone(click(2)), phone(report())]
    s = Session(store, lambda text: turns[len(s.model.of(SUBAGENT.name)) - 1], phone=FakePhone(lambda done: otp_screen(50 - done)))
    await listening(s)
    told = ['pressed "SUBMIT"' in notices(c) for c in s.model.of(SUBAGENT.name)]
    assert told == [False, False, False, False, True, True, True, False, False]
    assert 'pressed "SUBMIT" 5 times' in notices(s.model.of(SUBAGENT.name)[6])


async def test_buttons_pressed_where_nothing_was_typed_are_not_counted(store):
    turns = [phone(click(2))] * 5 + [phone(report())]
    s = Session(store, lambda text: turns[len(s.model.of(SUBAGENT.name)) - 1], phone=FakePhone(lambda done: otp_screen(50 - done)))
    await listening(s)
    assert not any("pressed" in notices(c) for c in s.model.of(SUBAGENT.name))


async def test_a_pause_waits_and_tells_the_time(store, monkeypatch):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)
        clock[0] += seconds

    clock = [0.0]
    turns = [phone({"tool": "pause", "seconds": 240}), phone(report())]
    s = Session(store, lambda text: turns[len(s.model.of(SUBAGENT.name)) - 1])
    monkeypatch.setattr(phone_module, "PAUSE_CHECK_SECONDS", 60)
    monkeypatch.setattr(phone_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(phone_module.asyncio, "sleep", sleep)
    await listening(s)
    text = s.model.of(SUBAGENT.name)[1]["context"]
    assert "waited 240 s. It is now" in text and "UTC" in text and sum(slept) >= 240


async def test_a_message_ends_a_pause(store):
    def decide(text):
        if len(s.model.of(SUBAGENT.name)) == 1:
            tell(store, s.state, "never mind the wait", "steer")
            return phone({"tool": "pause", "seconds": 600})
        return phone(report())

    s = Session(store, decide)
    began = time.monotonic()
    await listening(s)
    text = s.model.of(SUBAGENT.name)[1]["context"]
    assert time.monotonic() - began < 30
    assert "ended early" in text and "never mind the wait" in notices(s.model.of(SUBAGENT.name)[1])


async def test_a_code_that_lands_while_the_agent_decides_to_ask_is_read_first(store):
    """The user is not asked for a code whose mail came in the same moment."""
    def decide(text):
        n = len(s.model.of(SUBAGENT.name))
        if n == 1:
            tell(store, s.state, "Mail · Shop: Your one-time password is 429626", delivery.NOTICE)
            return phone({"tool": "ask_for_password_or_code", "kind": "code", "question": "The code?"})
        return phone(type_code("429626")) if n == 2 else phone(report())

    s = Session(store, decide, phone=FakePhone(lambda done: otp_screen(50 - done)))
    assert (await listening(s)).status == "completed"
    second = s.model.of(SUBAGENT.name)[1]
    assert "the user was not asked yet" in second["context"] and "429626" in notices(second)


async def test_a_code_typed_and_not_submitted_is_submitted_before_another_is_asked_for(store):
    """The page still showed "expired" for the code before it. Said once: a page that submits by itself may have answered."""
    ask = phone({"tool": "ask_for_password_or_code", "kind": "code", "question": "The new code?"})
    turns = [phone(type_code("429626")), ask, ask]
    s = Session(store, lambda text: turns[len(s.model.of(SUBAGENT.name)) - 1], phone=FakePhone(lambda done: otp_screen(50 - done)))
    with pytest.raises(NeedUser):
        await listening(s)
    assert "you typed 429626 and have pressed nothing since" in s.model.of(SUBAGENT.name)[2]["context"]


async def test_a_code_that_was_submitted_may_be_asked_for_again_at_once(store):
    ask = phone({"tool": "ask_for_password_or_code", "kind": "code", "question": "The new code?"})
    turns = [phone(type_code("429626")), phone(click(2)), ask]
    s = Session(store, lambda text: turns[len(s.model.of(SUBAGENT.name)) - 1], phone=FakePhone(lambda done: otp_screen(50 - done)))
    with pytest.raises(NeedUser):
        await listening(s)
    assert len(s.model.of(SUBAGENT.name)) == 3
