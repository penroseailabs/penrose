"""The orchestrator's loop: plan, run each step with a fresh subagent, read its report, verify, ask, finish."""

import json
import re

import pytest
from app import delivery
from app.config import settings
from app.plan import new_step, plan_view, step_view
from fakes import (
    FakeDevices,
    Script,
    ask_user,
    click,
    finish,
    handover,
    kinds,
    log,
    make_state,
    orch,
    phone,
    report,
    run_step,
    runner_for,
    sections,
    set_plan,
    step_spec,
    verdict,
    verify,
)
from phone import FakePhone, field, screen_of, snapshot

LOGIN, CART = step_spec("login", "Log in to Instacart"), step_spec("cart", "Add milk to the cart")


def two_step_orchestrator(context, n):
    """Plan two steps, run them in order, then finish with what the reports said."""
    plan = {s["id"]: s for s in context["plan"]}
    if not plan:
        return orch(set_plan(LOGIN, CART, context="Order milk on Instacart"), run_step("login"), reply="Logging in first.")
    if plan["login"]["status"] != "done":
        return orch(run_step("login", note="try again"))
    if plan["cart"]["status"] == "pending":
        return orch(run_step("cart"))
    return orch(finish(f"Done: {context['facts']}"))


def step_field(text, key):
    """A field of the step in a subagent's state text ("id", "goal")."""
    return re.search(rf"^{key}: (.*)$", sections(text)["step"], re.M).group(1)


def subagent_reports(text, n):
    return phone(report(summary=f"{step_field(text, 'goal')}: done", facts={step_field(text, "id"): "ok"}))


async def test_each_step_gets_a_fresh_subagent_and_only_its_report_comes_back(store):
    state = make_state(store, request="Order milk", route=None)
    model = Script(Orchestrator=two_step_orchestrator, Subagent=subagent_reports)
    runner = runner_for(store, model)
    await runner.run(state)

    assert state["status"] == "completed"
    assert [s["status"] for s in state["plan"]] == ["done", "done"]
    assert state["facts"] == {"login": "ok", "cart": "ok"}
    # The second subagent never sees the first one's turns: only the facts and the plan.
    second = sections(model.of("Subagent")[1]["context"])
    assert "id: cart" in second["step"] and second["facts"] == "login: ok"
    assert second["Recent actions, oldest first"] == "(none)" and "previous_attempt" not in second
    # The orchestrator reads reports and the journal, never a subagent's turns.
    last = model.of("Orchestrator")[-1]["context"]
    assert last["latest"]["report"]["summary"] == "Add milk to the cart: done"
    assert "turns" not in json.dumps(last["plan"])
    assert any("login done" in line for line in last["journal"])
    # One lease for the whole run, released at the end.
    assert runner.devices.acquired == ["run"] and runner.devices.released == ["run"]
    # The orchestrator's notes and its final answer reach the chat; subagent turns never do.
    chat = [m["content"] for m in store.rows("SELECT content FROM messages ORDER BY created")]
    assert chat[0] == "Logging in first." and chat[-1].startswith("Done:")
    assert "completed" in kinds(store)


async def test_the_frontend_sees_the_plan_as_a_chain_of_nodes(store):
    state = make_state(store)
    await runner_for(store, Script(Orchestrator=two_step_orchestrator, Subagent=subagent_reports)).run(state)
    saved = store.load("run")
    assert list(saved["nodes"]) == ["login", "cart"]
    assert saved["nodes"]["cart"]["spec"]["depends_on"] == ["login"]
    assert saved["nodes"]["login"]["status"] == "succeeded"
    assert saved["nodes"]["login"]["output"] == "Log in to Instacart: done"


async def test_a_failed_step_is_run_again_with_the_orchestrators_note_and_what_the_last_attempt_did(store):
    state = make_state(store)
    attempts = []

    def subagent(text, n):
        attempts.append(sections(text))
        if n == 0:
            return phone(log("App open on the login screen"), click(1))
        if n == 1:
            return phone(report("failed", "The OTP screen never came."))
        return phone(report(summary="Logged in."))

    model = Script(Orchestrator=two_step_orchestrator, Subagent=subagent)
    phone_ = FakePhone(screen_of("Welcome"), screen_of("Login"))
    await runner_for(store, model, phone_).run(state)
    retry = attempts[2]
    assert retry["note_from_orchestrator"] == "try again"
    previous = json.loads(retry["previous_attempt"])
    assert previous["report"]["summary"] == "The OTP screen never came."
    assert [line.split(" | ", 1)[1] for line in previous["log"] if " | " in line] == ["App open on the login screen"]
    assert "tapped [1] Continue" in previous["last_actions"][0]
    log_part = next(v for k, v in retry.items() if k.startswith("Your log"))
    assert log_part == "@ com.example MainActivity"  # a new attempt starts its own log: only where it is
    assert state["plan"][0]["attempts"] == 2 and state["plan"][0]["status"] == "done"


async def test_an_unfinished_handover_is_evaluated_and_a_rewritten_step_keeps_what_it_found(store, monkeypatch):
    monkeypatch.setattr(settings, "subagent_max_turns", 4)
    state = make_state(store)
    seen, attempts = [], []
    website = step_spec("login", "Log in on the Instacart website")

    def orchestrator(context, n):
        seen.append(context)
        if n == 0:
            return orch(set_plan(LOGIN, context="Log in"), run_step("login"))
        if n == 1:  # another route, under the same id
            return orch(set_plan(website), run_step("login", note="continue from the handover"))
        return orch(finish("done"))

    def subagent(text, n):
        attempts.append(sections(text))
        if "Turn: handover" in text:
            return phone(handover("Login screen reached", "control_missing", facts={"screen": "login"}))
        if n < 4:
            return phone(log("The Login button has no number"), click(1))
        return phone(report(summary="Logged in."))

    await runner_for(store, Script(Orchestrator=orchestrator, Subagent=subagent),
                     FakePhone(lambda done: screen_of("Same"))).run(state)
    latest = seen[1]["latest"]["report"]
    assert latest["status"] == "unfinished" and latest["handover"]["cause"] == "control_missing"
    assert latest["summary"].startswith("The session reached 4 turns")
    assert seen[1]["facts"] == {"screen": "login"} and seen[1]["plan"][0]["status"] == "unfinished"
    assert any(line.startswith("login handed back unfinished") for line in seen[1]["journal"])
    assert "problem" not in seen[1]["plan"][0]
    retry = json.loads(attempts[5]["previous_attempt"])
    assert retry["goal"] == "Log in to Instacart" and retry["report"]["status"] == "unfinished"
    assert [line.split(" | ", 1)[1] for line in retry["log"] if " | " in line] == ["The Login button has no number"] * 4 and retry["screens"]
    assert [line for line in retry["log"] if line.startswith("@")] == ["@ com.example MainActivity"]  # where it was, said once
    assert attempts[5]["note_from_orchestrator"] == "continue from the handover"
    assert state["plan"][0]["goal"] == "Log in on the Instacart website" and state["plan"][0]["status"] == "done"


def test_a_step_that_ended_without_a_report_shows_the_orchestrator_what_its_session_kept():
    step = {**new_step(LOGIN), "status": "stopped", "sessions": {"subagent": {
        "progress": "[now] read Sat shows", "notes": ["Fri: 7:50 PM"], "trail": ["T+00:10 com.fandango ShowtimesActivity"]}}}
    assert step_view(step)["unreported_session"] == {
        "progress": "[now] read Sat shows", "notes": ["Fri: 7:50 PM"], "screens": ["T+00:10 com.fandango ShowtimesActivity"]}
    assert "unreported_session" not in step_view({**step, "report": {"status": "failed", "summary": "x"}})


def test_the_plan_names_a_reports_facts_and_their_values_are_sent_once_in_facts():
    report_ = {"status": "completed", "summary": "Found it", "facts": {"price": "$12", "store": "Target"}}
    step = {**new_step(LOGIN), "status": "done", "report": report_}
    assert plan_view({"plan": [step]})[0]["report"] == {**report_, "facts": ["price", "store"]}
    assert step_view(step)["report"] == report_  # the activity panel still gets the values


async def test_a_step_cannot_be_started_more_than_the_attempt_limit(store, monkeypatch):
    monkeypatch.setattr(settings, "max_step_attempts", 1)
    state = make_state(store)
    seen = []

    def orchestrator(context, n):
        seen.append(context)
        if n == 0:
            return orch(set_plan(LOGIN), run_step("login"))
        if n == 1:
            return orch(run_step("login"))  # rejected: one attempt only
        return orch(finish("Could not log in."))

    model = Script(Orchestrator=orchestrator, Subagent=lambda c, n: phone(report("failed", "Blocked.")))
    await runner_for(store, model).run(state)
    assert "has had 1 attempts" in seen[2]["rejected_decision"]
    assert state["status"] == "completed" and state["plan"][0]["attempts"] == 1


async def test_the_orchestrator_runs_the_step_it_names_whatever_its_place_in_the_plan(store):
    # A step that came back unfinished with enough found held up the rest of the plan, and the run failed on it.
    state = make_state(store)
    seen = []

    def orchestrator(context, n):
        seen.append(dict(context))  # as it was read: a refusal is added to it for the retry
        if n == 0:
            return orch(set_plan(LOGIN, CART), run_step("cart"))
        if n == 1:
            return orch(run_step("cart"))  # rejected: it is done
        return orch(finish("Milk is in the cart."))

    await runner_for(store, Script(Orchestrator=orchestrator, Subagent=lambda c, n: phone(report(summary="Added.")))).run(state)
    assert "rejected_decision" not in seen[1] and "cart is done" in seen[2]["rejected_decision"]
    assert [(s["id"], s["status"]) for s in state["plan"]] == [("login", "pending"), ("cart", "done")]


async def test_a_rejected_turn_is_applied_not_at_all(store):
    state = make_state(store)
    seen = []

    def orchestrator(context, n):
        seen.append(context)
        if n == 0:
            return orch(set_plan(LOGIN, CART), run_step("checkout"))
        return orch(finish("Stopped."))

    await runner_for(store, Script(Orchestrator=orchestrator)).run(state)
    assert "There is no step 'checkout'" in seen[1]["rejected_decision"]
    assert state["plan"] == []  # its set_plan included


async def test_a_verifier_checks_a_done_step_without_its_history_and_a_failed_check_fails_the_step(store):
    state = make_state(store)

    def orchestrator(context, n):
        if n == 0:
            return orch(set_plan(CART), run_step("cart"))
        if n == 1:
            return orch(verify("cart", "Milk is in the cart", ["Open the cart"]))
        return orch(finish("Checked."))

    model = Script(Orchestrator=orchestrator, Subagent=lambda c, n: phone(report(summary="Added milk.")),
                   Verifier=lambda c, n: phone(verdict(False, "The cart is empty.")))
    runner = runner_for(store, model)
    await runner.run(state)
    text = model.of("Verifier")[0]["context"]
    check = sections(text)
    assert check["claim"] == "Milk is in the cart" and check["how"] == "- Open the cart"
    assert check["device_state"] == "wifi: on"
    assert "Added milk" not in text  # the verifier does not take the subagent's word
    step = state["plan"][0]
    assert step["status"] == "failed" and step["problem"] == "Verification failed: The cart is empty."
    assert model.of("Orchestrator")[2]["context"]["latest"]["verification"]["passed"] is False


async def test_only_a_done_step_can_be_verified(store):
    state = make_state(store, steps=[CART])
    seen = []

    def orchestrator(context, n):
        seen.append(context)
        return orch(verify("cart")) if n == 0 else orch(finish())

    await runner_for(store, Script(Orchestrator=orchestrator)).run(state)
    assert "Only a done step can be verified" in seen[1]["rejected_decision"]


async def test_a_step_that_failed_only_its_check_may_be_checked_once_more(store):
    state = make_state(store)
    seen = []

    def orchestrator(context, n):
        seen.append(context)
        if n == 0:
            return orch(set_plan(CART), run_step("cart"))
        if n in (1, 2, 3):  # check, check again (allowed), a third check (rejected)
            return orch(verify("cart", "Milk is in the cart", ["Open the cart"]))
        return orch(finish("Added milk; the cart could not be confirmed."))

    model = Script(Orchestrator=orchestrator, Subagent=lambda c, n: phone(report(summary="Added milk.")),
                   Verifier=lambda c, n: phone(verdict(False, "Could not tell.")))
    await runner_for(store, model).run(state)
    assert len(model.of("Verifier")) == 2 and "rejected_decision" not in seen[2]
    assert "checked 2 times" in seen[4]["rejected_decision"]
    assert state["status"] == "completed"


async def test_a_decision_rejected_twice_ends_the_turn_with_what_there_is_not_a_failed_run(store):
    state = make_state(store)
    seen = []

    def orchestrator(context, n):
        seen.append(context)
        return orch(run_step("nope")) if n < 2 else orch(finish("Here is where it stands."))

    await runner_for(store, Script(Orchestrator=orchestrator)).run(state)
    assert seen[2]["must_conclude"] is True and "Twice now" in seen[2]["rejected_decision"]
    assert state["status"] == "completed"


async def test_notes_kept_on_the_last_turn_are_kept_and_the_ending_follows(store):
    # It had the whole answer and wrote its note first: that turn was refused as the third, and the run failed.
    state = make_state(store)
    seen = []

    def orchestrator(context, n):
        seen.append(context)
        if n < 2:
            return orch(run_step("nope"))
        return orch(keep(LEAD)) if n == 2 else orch(finish("Here is where it stands."))

    await runner_for(store, Script(Orchestrator=orchestrator)).run(state)
    assert seen[2]["must_conclude"] is True and "rejected_decision" not in seen[3]
    assert state["status"] == "completed" and state["notes"] == [LEAD]


async def test_a_decision_rejected_three_times_fails_the_run(store):
    state = make_state(store)
    await runner_for(store, Script(Orchestrator=lambda c, n: orch(run_step("nope")))).run(state)
    assert state["status"] == "failed"


async def test_needs_input_goes_to_the_orchestrator_which_asks_the_user_and_the_answer_restarts_the_step(store):
    state = make_state(store)

    def orchestrator(context, n):
        if n == 0:
            return orch(set_plan(CART), run_step("cart"))
        if context["trigger"] == "user_message":
            return orch(run_step("cart", note=f"The user chose: {context['new_user_messages'][0]}"))
        if context["latest"] and context["latest"]["report"]["status"] == "needs_input":
            return orch(ask_user("Horizon or Organic Valley?"))
        return orch(finish("Added."))

    def subagent(text, n):
        if sections(text).get("note_from_orchestrator"):
            return phone(report(summary="Added Horizon."))
        return phone(report("needs_input", "Two brands match.", question="Horizon or Organic Valley?"))

    model = Script(Orchestrator=orchestrator, Subagent=subagent)
    runner = runner_for(store, model)
    await runner.run(state)
    assert state["status"] == "waiting_user" and state["plan"][0]["status"] == "needs_input"
    assert store.rows("SELECT content FROM messages")[-1]["content"] == "Horizon or Organic Valley?"
    # The user answers in the chat; the run continues with the orchestrator.
    state["inbox"] = ["Horizon"]
    await runner.run(state)
    assert state["status"] == "completed" and state["plan"][0]["status"] == "done"
    assert any(line == "user: Horizon" for line in (j["line"] for j in state["journal"]))


async def test_what_the_user_is_asked_for_is_kept_as_one_line_until_they_answer(store):
    state = make_state(store)

    def orchestrator(context, n):
        if context["trigger"] == "user_message":
            return orch(finish("Booked for the morning."))
        return orch({**ask_user("Morning or evening?"), "needs": "  Choose a   time for the technician "})

    runner = runner_for(store, Script(Orchestrator=orchestrator))
    await runner.run(state)
    assert state["status"] == "waiting_user" and state["needs"] == "Choose a time for the technician"
    state["inbox"] = ["Morning"]
    await runner.run(state)
    assert state["status"] == "completed" and "needs" not in state


async def test_a_resumed_run_leases_its_phone_again_instead_of_trusting_the_saved_slot(store):
    # Stopping releases the lease after the run's state was saved, so the slot in it can be stale.
    state = make_state(store, slot="device-1")
    model = Script(Orchestrator=lambda c, n: orch(set_plan(CART), run_step("cart")) if n == 0 else orch(finish("Added.")),
                   Subagent=lambda text, n: phone(report(summary="Added.")))
    devices = FakeDevices()
    await runner_for(store, model, devices=devices).run(state)
    assert state["status"] == "completed" and devices.acquired == [state["id"]]
    assert "node_status" in kinds(store)
    assert not any("waiting_device" in r["payload"] for r in store.rows("SELECT payload FROM events"))


def otp_screen(pkg="com.example", focused=True, label="One-time password"):
    """A bank's code box, focused (the keyboard is up) unless said otherwise."""
    flags = ("edit", "click", "focused") if focused else ("edit", "click")
    return snapshot(field(5, hint=label, flags=flags, id="otp"), pkg=pkg)


def code_run(store, subagent, screen=None):
    """A run whose one step (login) the subagent works on the phone showing `screen` (the OTP box)."""
    state = make_state(store)

    def orchestrator(context, n):
        return orch(set_plan(LOGIN), run_step("login")) if n == 0 else orch(finish("Done."))

    model = Script(Orchestrator=orchestrator, Subagent=subagent)
    devices = FakeDevices(FakePhone(screen or otp_screen()))
    return state, model, devices, runner_for(store, model, devices=devices)


def ask(kind, question):
    return phone({"tool": "ask_for_password_or_code", "kind": kind, "question": question})


async def test_a_one_time_code_is_asked_in_the_conversation_and_the_agent_types_it_itself(store):
    def subagent(text, n):
        if n == 0:
            return ask("code", "The OTP Instacart sent")
        if n == 1:
            assert "From the user: 123456" in sections(text)["Notices"]
            return phone({"tool": "interact", "element": 1, "interaction": "type", "value": "123456"})
        return phone(report(summary="Logged in."))

    # No field has focus: asking needs none, and nothing is typed for the agent.
    state, model, devices, runner = code_run(store, subagent, otp_screen(focused=False))
    await runner.run(state)
    step = state["plan"][0]
    assert state["status"] == "waiting_user" and step["status"] == "waiting_user"
    assert step["question"] == {"question": "The OTP Instacart sent", "sensitive": False, "kind": "code"}
    assert state["questions"][0]["node_id"] == "login"
    assert store.rows("SELECT content FROM messages WHERE role='assistant'")[-1]["content"] == "The OTP Instacart sent"
    assert devices.released == []  # the phone stays leased while the user answers
    with store.connect() as db:  # the user answers as to any question
        state = delivery.deliver(db, "chat", "123456", "deepseek")
    assert state["plan"][0]["status"] == "resume" and not state.get("inbox")
    await runner.run(state)
    assert state["status"] == "completed"
    assert any(c.get("cmd") == "set_text" and c.get("text") == "123456" for c in devices.phone.calls)
    assert not [a for a in devices.actions if a["kind"] == "type_text"]  # nothing typed behind the agent's back
    assert len(model.of("Orchestrator")) == 2  # resuming the step needed no orchestrator turn


async def test_a_second_code_may_be_asked_for_and_the_agent_sees_the_earlier_one_in_its_log(store):
    seen = []

    def subagent(text, n):
        seen.append(text)
        if n == 0:
            return ask("code", "The OTP the bank sent")
        if n == 1:
            return ask("code", "The screen says the code expired and a new one was sent: the new OTP")
        return phone(report(summary="Paid."))

    state, model, devices, runner = code_run(store, subagent)
    await runner.run(state)
    for code in ("111111", "222222"):
        assert state["status"] == "waiting_user"
        store.execute("DELETE FROM jobs")  # the worker's job for the answer before is over
        with store.connect() as db:
            state = delivery.deliver(db, "chat", code, "deepseek")
        await runner.run(state)
    assert state["status"] == "completed"
    assert "From the user: 222222" in sections(seen[2])["Notices"]
    assert "111111" in seen[2].split("Notices")[0]  # the earlier code stays in its brief (user_messages), as an old one


@pytest.mark.parametrize(("message", "code"), [
    ("482913", True), (" 482 913 ", True), ("G-482913", True), ("4821", True),
    ("Skip that, the code is not working. Email the store instead", False), ("resend it", False), ("", False),
    ("Watch my mail for ticket 50012345 and tell me", False), ("Your OTP for shop.example is 482913.", False),
])
def test_only_a_bare_code_goes_straight_to_the_step_that_asked(message, code):
    assert delivery.only_a_code(message) is code


async def test_skipping_a_code_drops_its_step_and_the_rest_of_the_message_is_done(store):
    state = make_state(store)

    def orchestrator(context, n):
        if n == 0:
            return orch(set_plan(LOGIN), run_step("login"))
        if n == 1:
            assert context["new_user_messages"] == ["Skip the code for now. Put milk in the cart"]
            return orch(set_plan(CART), run_step(CART.id))
        return orch(finish("Added."))

    model = Script(Orchestrator=orchestrator,
                   Subagent=lambda text, n: ask("code", "The OTP") if n == 0 else phone(report(summary="Added.")))
    runner = runner_for(store, model, devices=FakeDevices(FakePhone(otp_screen())))
    await runner.run(state)
    assert state["status"] == "waiting_user"
    with store.connect() as db:
        state = delivery.deliver(db, "chat", "Skip the code for now. Put milk in the cart", "deepseek")
    assert state["plan"][0]["status"] == "waiting_user" and "answers" not in state["plan"][0]
    await runner.run(state)
    assert state["status"] == "completed" and [s["id"] for s in state["plan"]] == [CART.id]
    assert len(model.of("Subagent")) == 2  # the step that asked was not asked again


async def test_a_code_among_words_reaches_the_step_in_the_users_own_words(store):
    def subagent(text, n):
        if n == 0:
            return ask("code", "The OTP")
        notices = sections(text)["Notices"]
        assert "From the user: Your OTP for shop.example is 482913." in notices and "From the orchestrator: Type it" in notices
        return phone(report(summary="Logged in."))

    def orchestrator(context, n):
        return [orch(set_plan(LOGIN), run_step("login")), orch(run_step("login", "Type it")), orch(finish("In."))][n]

    state = make_state(store)
    model = Script(Orchestrator=orchestrator, Subagent=subagent)
    runner = runner_for(store, model, devices=FakeDevices(FakePhone(otp_screen())))
    await runner.run(state)
    with store.connect() as db:
        state = delivery.deliver(db, "chat", "Your OTP for shop.example is 482913.", "deepseek")
    await runner.run(state)
    assert state["status"] == "completed" and state["plan"][0]["attempts"] == 1


async def test_a_look_up_while_a_step_waits_for_a_code_is_read(store):
    """The run used to wait again right after the look-up, and the user's message was never answered."""
    def orchestrator(context, n):
        if n == 0:
            return orch(set_plan(LOGIN), run_step("login"))
        if n == 1:
            return orch({"tool": "look_up", "queries": ["store hours"]})
        assert context["looked_up"]
        return orch(finish("Open until nine."))

    state = make_state(store)
    model = Script(Orchestrator=orchestrator, Subagent=lambda text, n: ask("code", "The OTP"))
    runner = runner_for(store, model, devices=FakeDevices(FakePhone(otp_screen())))
    await runner.run(state)
    with store.connect() as db:
        state = delivery.deliver(db, "chat", "When does the store close?", "deepseek")
    await runner.run(state)
    assert state["status"] == "completed" and len(model.of("Orchestrator")) == 3


async def test_a_message_to_a_task_that_asked_no_code_still_goes_to_the_orchestrator(store):
    state = make_state(store)
    state["status"] = "waiting_user"
    state["plan"] = [{**new_step(LOGIN), "status": "waiting_user", "question": {"question": "Sign in", "kind": "login"}}]
    store.save(state)
    with store.connect() as db:
        state = delivery.deliver(db, "chat", "Done", "deepseek")
    assert state["inbox"] == ["Done"] and state["plan"][0]["status"] == "waiting_user"


async def test_a_password_becomes_a_private_entry_the_agent_types_by_number(store):
    def subagent(text, n):
        if n == 0:
            return ask("password", "Your Instacart password")
        if n == 1:
            assert "private entry #1" in sections(text)["Notices"] and "hunter2" not in text
            return phone({"tool": "interact", "element": 1, "interaction": "type", "value": "{private:1}"})
        return phone(report(summary="Logged in."))

    state, model, devices, runner = code_run(store, subagent, otp_screen(focused=False, label="Password"))
    await runner.run(state)
    step = state["plan"][0]
    assert step["status"] == "waiting_user"
    assert step["question"] == {"question": "Your Instacart password", "sensitive": True}
    # The user enters it in the sealed box (app/api/runs.py holds it and marks the step to resume).
    store.execute("INSERT INTO secrets VALUES (?,?,?)", ("run", "login", "hunter2"))
    step["status"] = "resume"
    await runner.run(state)
    assert state["status"] == "completed" and "private_ask" not in step
    assert store.consume_secret("run", "login") is None
    assert any(c.get("cmd") == "set_text" and c.get("text") == "hunter2" for c in devices.phone.calls)
    assert "hunter2" not in json.dumps(model.calls) and "hunter2" not in json.dumps(store.rows("SELECT * FROM events"))
    assert len(model.of("Orchestrator")) == 2


async def test_a_plan_with_nothing_started_runs_its_first_step(store):
    state = make_state(store)
    model = Script(Orchestrator=lambda c, n: orch(set_plan(CART)) if n == 0 else orch(finish("Added.")),
                   Subagent=lambda text, n: phone(report(summary="Added.")))
    await runner_for(store, model).run(state)
    assert state["status"] == "completed" and state["plan"][0]["status"] == "done"
    assert len(model.of("Orchestrator")) == 2  # the plan-only turn was not rejected


async def test_a_plan_written_beside_kept_findings_runs_its_first_step(store):
    """Findings kept in the turn that writes the plan change nothing: its first step starts, in the same turn."""
    kept = {"tool": "remember", "findings": ["Milk comes from Instacart"]}
    turns = [orch(keep("The mail had nothing: the app is next"), kept, set_plan(CART), reply="Trying the app."), orch(finish("Added."))]
    state = make_state(store)
    model = Script(Orchestrator=lambda c, n: turns[n], Subagent=lambda text, n: phone(report(summary="Added.")),
                   Memory=lambda c, n: {"actions": [{"tool": "remember", "save": [], "forget": []}]})
    await runner_for(store, model).run(state)
    assert state["status"] == "completed" and state["plan"][0]["status"] == "done"
    assert len(model.of("Orchestrator")) == 2 and len(model.of("Subagent")) == 1


async def test_a_sign_in_handed_to_the_user_parks_the_step_and_their_note_reaches_the_same_session(store):
    state = make_state(store)

    def subagent(text, n):
        if n == 0:
            return phone({"tool": "ask_login", "app": "Instagram", "why": "The verification screen cannot be read."})
        assert "From the user: I signed in on the phone myself. Continue from the screen." in sections(text)["Notices"]
        return phone(report(summary="Signed in."))

    def orchestrator(context, n):
        if n == 0:
            return orch(set_plan(LOGIN), run_step("login"))
        return orch(finish("Signed in."))

    model = Script(Orchestrator=orchestrator, Subagent=subagent)
    devices = FakeDevices()
    runner = runner_for(store, model, devices=devices)
    await runner.run(state)
    step = state["plan"][0]
    assert state["status"] == "waiting_user" and step["status"] == "waiting_user"
    assert step["question"] == {"question": "Sign in to Instagram on the phone. The verification screen cannot be read.",
                                "sensitive": False, "kind": "login"}
    assert state["questions"][0]["kind"] == "login" and devices.released == []
    # The user signs in on the phone panel and says so (app/api/runs.py keeps the note and marks the step to resume).
    step["answers"] = ["I signed in on the phone myself. Continue from the screen."]
    step["status"] = "resume"
    await runner.run(state)
    assert state["status"] == "completed" and "answers" not in step
    assert len(model.of("Orchestrator")) == 2


async def test_set_plan_keeps_done_steps_and_replaces_the_rest(store):
    from app.tools.orchestrator import SetPlan

    state = make_state(store, steps=[LOGIN, CART])
    state["plan"][0]["status"] = "done"
    new = SetPlan(steps=[step_spec("pay", "Pay with cash")]).merged(state["plan"])
    assert [s["id"] for s in new] == ["login", "pay"]
    redo = SetPlan(steps=[step_spec("login", "Log in again"), step_spec("pay")]).merged(state["plan"])
    assert [(s["id"], s["status"]) for s in redo] == [("login", "pending"), ("pay", "pending")]


async def test_the_gate_answers_simple_messages_without_the_orchestrator(store):
    state = make_state(store, route=None)
    model = Script(**{"Fast response": lambda c, n: {"actions": [{"tool": "answer", "text": "Hello!"}]}})
    await runner_for(store, model).run(state)
    assert state["status"] == "completed" and not model.of("Orchestrator")
    assert store.rows("SELECT content, source FROM messages") == [{"content": "Hello!", "source": "Fast response"}]


async def test_a_follow_up_task_sees_the_previous_tasks_facts(store):
    state = make_state(store)
    await runner_for(store, Script(Orchestrator=two_step_orchestrator, Subagent=subagent_reports)).run(state)
    follow = {**state, "id": "run2", "plan": [], "facts": {}, "journal": [], "status": "running"}
    store.execute("INSERT INTO runs VALUES (?,?,?,?,?)", ("run2", "chat", "running", json.dumps(follow), 0))
    model = Script(Orchestrator=lambda c, n: orch(finish("ok")))
    await runner_for(store, model).run(follow)
    previous = model.of("Orchestrator")[0]["context"]["previous_task"]
    assert previous["facts"] == {"login": "ok", "cart": "ok"}
    assert previous["ended"].endswith("UTC")  # when its facts were true; no time zone is set in tests


async def test_stop_marks_the_working_step_stopped_and_unconfirmed_actions_uncertain(store):
    from app.store import halt

    state = make_state(store, steps=[LOGIN])
    state["plan"][0].update(status="running", turns=[{"summary": "Tap Pay", "action": "click", "status": "started"}])
    halt(state)
    assert state["plan"][0]["status"] == "stopped"
    assert state["plan"][0]["turns"][0]["status"] == "uncertain"
    assert state["nodes"]["login"]["status"] == "stopped"


async def test_no_step_is_shown_a_budget_and_every_brief_says_where_the_phone_is(store):
    state = make_state(store, request="pharmacy near me", route=None)
    devices = FakeDevices()
    devices.fix = {"lat": 53.443, "lng": -2.2746, "accuracy": 10}
    seen = []

    def orchestrator(context, n):
        seen.append(context)
        if n == 0:
            return orch(set_plan(step_spec("look", "Find a pharmacy", kind="question"), step_spec("buy", "Order it")), run_step("look"))
        if n == 1:
            return orch(run_step("buy"))
        return orch(finish("done"))

    def subagent(text, n):
        brief = sections(text)
        assert brief["phone_location"].startswith("GPS at lat 53.4430, lng -2.2746 (the user's computer's position")
        assert brief["Turn"] == "1. Clock: T+00:00.", brief["Turn"]  # a question step and an action step alike
        assert ("kind: question" in brief["step"]) is (n == 0)
        return phone(report(summary="ok"))

    await runner_for(store, Script(Orchestrator=orchestrator, Subagent=subagent), devices=devices).run(state)
    assert state["status"] == "completed"
    assert seen[0]["phone_location"] == {"lat": 53.443, "lng": -2.2746}  # before the phone was leased: the one phone there is
    assert seen[1]["plan"][0]["kind"] == "question" and seen[1]["plan"][1]["kind"] == "action"
    assert devices.refreshed == 2  # the fix is sent again as each step starts


async def test_without_a_fix_the_brief_says_so_and_nothing_is_asked_of_the_gateway_twice(store):
    state = make_state(store, request="weather", route=None)
    devices = FakeDevices()
    briefs = []

    def orchestrator(context, n):
        assert context["phone_location"] is None
        if n == 0:
            return orch(set_plan(step_spec("s1", "Look it up")), run_step("s1"))
        return orch(finish("done"))

    def subagent(text, n):
        briefs.append(sections(text)["phone_location"])
        return phone(log("x"), click(1)) if n == 0 else phone(report())

    await runner_for(store, Script(Orchestrator=orchestrator, Subagent=subagent), devices=devices).run(state)
    assert briefs == ["not set on this phone (no fix was given). Apps may show no position; ask nothing and move nothing."] * 2


async def test_a_session_that_reaches_its_turn_limit_hands_back_and_the_step_goes_on_without_using_an_attempt(store, monkeypatch):
    monkeypatch.setattr(settings, "subagent_max_turns", 1)
    monkeypatch.setattr(settings, "max_step_attempts", 1)
    state = make_state(store, request="find things", route=None)
    seen = []

    def orchestrator(context, n):
        seen.append(context)
        assert "phone_time" not in context and context["must_conclude"] is False  # no budget of time or turns
        if n == 0:
            return orch(set_plan(step_spec("s1", "Look", kind="question")), run_step("s1"))
        if n < 4:  # the look-ins: it is getting somewhere, so it goes on, past the attempt limit
            assert context["latest"]["report"]["handover"]["cause"] == "on_track"
            return orch(run_step("s1", note="continue"))
        return orch(finish("done"))

    def subagent(text, n):
        if sections(text)["Turn"].startswith("handover"):
            return phone(handover("Read one more page"))
        return phone(report()) if n == 6 else phone(log("reading"), click(1))

    runner = runner_for(store, Script(Orchestrator=orchestrator, Subagent=subagent), FakePhone(lambda done: screen_of(f"Screen {done}")))
    await runner.run(state)
    assert state["status"] == "completed" and state["plan"][0]["status"] == "done" and len(seen) == 5
    assert all("rejected_decision" not in c for c in seen) and "phone_seconds" not in state


# --- notes to itself: what a turn worked out that the plan, the facts and the journal do not show ------------

RULED_OUT, LEAD = "Ruled out the camp stove: Sam already has one (Amazon order email)", "Not checked yet: Target order history"


def keep(*lines):
    return {"tool": "note", "notes": "\n".join(lines)}


class Thinks(Script):
    """A model that reasons before every turn."""

    async def ask(self, agent, context, on_thinking=None, **kw):
        if on_thinking:
            await on_thinking("Weighing the options.")
        return await super().ask(agent, context, on_thinking=on_thinking, **kw)


async def test_the_orchestrator_reads_its_own_notes_on_later_turns_and_in_the_task_that_follows(store):
    state = make_state(store)

    def orchestrator(context, n):
        if n == 0:
            return orch(keep(RULED_OUT), set_plan(CART), run_step("cart"))
        return orch(keep(LEAD), finish("Added."))

    model = Script(Orchestrator=orchestrator, Subagent=subagent_reports)
    await runner_for(store, model).run(state)
    first, second = (call["context"] for call in model.of("Orchestrator"))
    assert "notes" not in first and second["notes"] == [RULED_OUT]
    assert state["status"] == "completed" and state["notes"] == [RULED_OUT, LEAD]  # kept as written, in order
    assert "camp stove" not in json.dumps(state["journal"])  # the journal says what happened, not what was thought
    follow = {**state, "id": "run2", "plan": [], "facts": {}, "journal": [], "notes": [], "status": "running"}
    store.execute("INSERT INTO runs VALUES (?,?,?,?,?)", ("run2", "chat", "running", json.dumps(follow), 0))
    model = Script(Orchestrator=lambda c, n: orch(finish("ok")))
    await runner_for(store, model).run(follow)
    assert model.of("Orchestrator")[0]["context"]["previous_task"]["notes"] == [RULED_OUT, LEAD]


async def test_notes_join_any_turn_and_a_turn_of_notes_alone_is_followed_by_a_move(store):
    state = make_state(store)
    turns = [orch(keep(LEAD)), orch(keep(RULED_OUT), set_plan(CART)), orch(finish("Added."))]
    model = Script(Orchestrator=turns, Subagent=subagent_reports)
    await runner_for(store, model).run(state)
    # The notes-only turn was a turn, and the plan beside a note still started its first step.
    assert state["status"] == "completed" and state["plan"][0]["status"] == "done" and len(model.of("Orchestrator")) == 3
    assert state["notes"] == [LEAD, RULED_OUT]


async def test_the_chat_keeps_each_turns_notes_and_the_reasoning_of_a_turn_that_said_nothing(store):
    from app.api.chats import thoughts

    state = make_state(store)
    turns = [orch(keep(RULED_OUT), set_plan(CART), run_step("cart")), orch(run_step("cart")), orch(keep(LEAD), finish("Added."))]
    model = Thinks(Orchestrator=turns, Subagent=lambda text, n: phone(report("failed" if n == 0 else "completed")))
    await runner_for(store, model).run(state)
    with store.connect() as db:
        planned, again, ended = thoughts(db, "chat")
    # Said nothing: its reasoning is kept here, with its notes. No notes: the reasoning alone.
    assert (planned["thinking"], planned["notes"]) == ("Weighing the options.", [RULED_OUT])
    assert (again["thinking"], again["notes"]) == ("Weighing the options.", [])
    # Wrote to the user: the reasoning is on its message (the same id), the notes here.
    message = store.rows("SELECT id, thinking FROM messages WHERE role='assistant' AND content='Added.'")[0]
    assert ended == {"id": message["id"], "created": ended["created"], "thinking": "", "notes": [LEAD]}
    assert message["thinking"] == "Weighing the options."


# --- a turn that calls a tool goes on; only an ending ends (2026-12-10) -----------------------------------------

def words(text):
    """A turn of words and no call, as orchestrator_turn makes it: a finish the model did not call."""
    return {"summary": "Answering the user", "wrote_only": True, "actions": [finish(text)]}


def said(store):
    return [m["content"] for m in store.rows("SELECT content FROM messages WHERE role='assistant' ORDER BY rowid")]


async def test_words_beside_kept_findings_are_a_reply_and_the_task_goes_on(store):
    """The run that ended mid-way: the steps were done, and the model said what it would do next and kept its
    findings. Any call means the work goes on, so that turn is done and the next one answers."""
    kept = {"tool": "remember", "findings": ["Milk comes from Instacart"]}
    turns = [orch(set_plan(CART), run_step("cart")), orch(kept, reply="I have what I need: comparing the two now."),
             words("The half gallon is the better price.")]
    state = make_state(store)
    model = Script(Orchestrator=turns, Subagent=subagent_reports,
                   Memory=lambda c, n: {"actions": [{"tool": "remember", "save": [], "forget": []}]})
    await runner_for(store, model).run(state)
    assert state["status"] == "completed" and len(model.of("Orchestrator")) == 3
    assert said(store) == ["I have what I need: comparing the two now.", "The half gallon is the better price."]
    # Nothing the turn was told is used up: the next decision reads the same report.
    answering = model.of("Orchestrator")[2]["context"]
    assert answering["trigger"] == "step_reported" and answering["latest"]["report"]["summary"].endswith("done")


async def test_words_alone_do_not_end_a_task_whose_steps_are_not_done(store):
    turns = [orch(set_plan(LOGIN, CART), run_step("login")), words("Logged in. Adding the milk next."),
             orch(run_step("cart")), words("The milk is in your cart.")]
    state = make_state(store)
    model = Script(Orchestrator=turns, Subagent=subagent_reports)
    await runner_for(store, model).run(state)
    assert state["status"] == "completed" and [s["status"] for s in state["plan"]] == ["done", "done"]
    assert said(store) == ["Logged in. Adding the milk next.", "The milk is in your cart."]
    planned, wrote, reminded, last = (call["context"] for call in model.of("Orchestrator"))
    assert "reminder" not in planned and "Not done" not in wrote["reminder"]
    assert "cart (pending)" in reminded["reminder"] and "finish" in reminded["reminder"]
    assert reminded["latest"]["step"] == "login"  # with the report it had not acted on
    assert "Not done" not in last["reminder"]  # said once; and with every step done, words end the task


async def test_a_turn_that_kept_no_note_is_reminded_on_the_next_and_not_refused(store):
    """Notes are required on every turn: they are all of a turn's thinking that later turns and the next task
    read. One left out costs no turn: the next decision is told to cover it."""
    turns = [orch(set_plan(LOGIN, CART), run_step("login")), orch(keep(LEAD), run_step("cart")), orch(keep(RULED_OUT), finish("Added."))]
    state = make_state(store)
    model = Script(Orchestrator=turns, Subagent=subagent_reports)
    await runner_for(store, model).run(state)
    first, second, third = (call["context"] for call in model.of("Orchestrator"))
    assert "reminder" not in first and "kept no note" in second["reminder"] and "reminder" not in third
    assert state["status"] == "completed" and "stage_error" not in kinds(store) and state["notes"] == [LEAD, RULED_OUT]


async def test_an_ending_in_words_that_is_repeated_stands(store):
    turns = [orch(set_plan(LOGIN, CART), run_step("login")), words("Logged in, and that is all I can do here."),
             words("The cart needs your card, which I do not have.")]
    state = make_state(store)
    model = Script(Orchestrator=turns, Subagent=subagent_reports)
    await runner_for(store, model).run(state)
    assert state["status"] == "completed" and [s["status"] for s in state["plan"]] == ["done", "pending"]
    assert len(model.of("Orchestrator")) == 3


async def test_an_ending_called_while_steps_are_not_done_is_not_questioned(store):
    turns = [orch(set_plan(LOGIN, CART), run_step("login")), orch(finish("Logged in; the cart needs your card."))]
    state = make_state(store)
    model = Script(Orchestrator=turns, Subagent=subagent_reports)
    await runner_for(store, model).run(state)
    assert state["status"] == "completed" and len(model.of("Orchestrator")) == 2


async def test_an_answer_never_shares_a_turn_with_the_step_or_the_search_it_has_not_read(store):
    state = make_state(store)
    turns = [orch(set_plan(CART), run_step("cart"), finish("Added.")), orch(finish("Added."), run_step("cart")),
             orch(finish("Here is where it stands."))]
    model = Script(Orchestrator=turns)
    await runner_for(store, model).run(state)
    seen = [call["context"] for call in model.of("Orchestrator")]
    assert all("never in a turn that runs a step" in context["rejected_decision"] for context in seen[1:])
    assert state["status"] == "completed" and not state["plan"]


async def test_turns_that_only_prepare_follow_each_other_until_one_only_repeats(store):
    kept = {"tool": "remember", "findings": ["Milk comes from Instacart"]}
    turns = [orch(keep("Thought 0")), orch(kept), orch(keep("Thought 2"), kept), orch(finish("Here is where it stands."))]
    state = make_state(store)
    model = Script(Orchestrator=turns, Memory=lambda c, n: {"actions": [{"tool": "remember", "save": [], "forget": []}]})
    await runner_for(store, model).run(state)
    first, second, third, last = (call["context"] for call in model.of("Orchestrator"))
    assert all("rejected_decision" not in context for context in (first, second, third))
    assert "only repeats" in last["rejected_decision"] and "note, remember" in last["rejected_decision"]
    assert state["status"] == "completed" and state["notes"] == ["Thought 0"]  # the refused turn kept nothing


async def test_a_follow_up_task_reads_how_each_step_of_the_last_one_ended(store):
    """Notes are written when a turn settled something, not on every turn: the plan's outcome is passed itself."""
    state = make_state(store)
    await runner_for(store, Script(Orchestrator=two_step_orchestrator, Subagent=subagent_reports)).run(state)
    follow = {**state, "id": "run2", "plan": [], "facts": {}, "journal": [], "status": "running"}
    store.execute("INSERT INTO runs VALUES (?,?,?,?,?)", ("run2", "chat", "running", json.dumps(follow), 0))
    model = Script(Orchestrator=lambda c, n: orch(finish("ok")))
    await runner_for(store, model).run(follow)
    assert model.of("Orchestrator")[0]["context"]["previous_task"]["steps"] == [
        {"id": "login", "goal": "Log in to Instacart", "status": "done", "result": "Log in to Instacart: done"},
        {"id": "cart", "goal": "Add milk to the cart", "status": "done", "result": "Add milk to the cart: done"},
    ]


# --- the phone's apps and the step's app's shortcuts in the brief (2026-11-22) -----------------------------------

PHONE_APPS = [
    {"name": "Amazon", "package": "com.amazon.mShop.android.shopping", "shortcuts": ["Search", "Orders", "Cart"]},
    {"name": "Maps", "package": "com.google.android.apps.maps", "shortcuts": []},
]


async def test_the_brief_names_every_app_and_the_shortcuts_of_the_steps_app(store):
    devices = FakeDevices()
    devices.apps_list = PHONE_APPS
    amazon, maps, absent = ({"name": name, "package": package} for name, package in (
        ("Amazon", "com.amazon.mShop.android.shopping"), ("Maps", "com.google.android.apps.maps"), ("Lyft", "me.lyft.android")))

    def orchestrator(context, n):
        if n == 0:
            return orch(set_plan(step_spec("orders", "Read the last order", app=amazon), step_spec("route", "Find the way", app=maps),
                                 step_spec("ride", "Book a ride", app=absent)), run_step("orders"))
        return orch(run_step(("route", "ride")[n - 1])) if n < 3 else orch(finish("done"))

    turns = [phone(log("x"), click(1)), phone(report()), phone(report()), phone(report())]
    model = Script(Orchestrator=orchestrator, Subagent=turns)
    await runner_for(store, model, devices=devices).run(make_state(store, request="orders", route=None))
    first, second, route, ride = (sections(call["context"]) for call in model.of("Subagent"))
    # Every app with an icon, by name, a system app (Maps) among them: on the session's first turn only.
    assert first["installed_apps"] == "- Amazon com.amazon.mShop.android.shopping\n- Maps com.google.android.apps.maps"
    assert "installed_apps" not in second and "installed_packages" not in first
    # Where the step's app can be opened straight to, on every turn of the step.
    assert first["app_entry_points"] == second["app_entry_points"] == "- Search\n- Orders\n- Cart"
    assert first["target_app_installed"] == "true"
    assert route["target_app_installed"] == "true" and "app_entry_points" not in route  # Maps offers none
    assert ride["target_app_installed"] == "false" and "app_entry_points" not in ride


async def test_the_verifier_reads_the_apps_too_and_may_not_open_a_shortcut(store):
    devices = FakeDevices()
    devices.apps_list = PHONE_APPS

    def orchestrator(context, n):
        if n == 0:
            return orch(set_plan(step_spec("orders", "Read the last order", app={"name": "Amazon", "package": PHONE_APPS[0]["package"]})),
                        run_step("orders"))
        return orch(verify("orders", "The order is listed", ["Open Orders"])) if n == 1 else orch(finish("done"))

    model = Script(Orchestrator=orchestrator, Subagent=lambda c, n: phone(report(summary="Read it.")),
                   Verifier=[phone({"tool": "open_app", "app": "Amazon", "shortcut": "Orders"}), phone(verdict(True, "Listed"))])
    await runner_for(store, model, devices=devices).run(make_state(store))
    first, second = (sections(call["context"]) for call in model.of("Verifier"))
    assert first["installed_apps"].splitlines()[0] == "- Amazon com.amazon.mShop.android.shopping"
    assert "app_entry_points" not in first and "installed_apps" not in second
    assert "a check opens the app and looks" in second["Last result"]
    assert not [op for op in devices.op_log if op.get("op") == "launch"]
