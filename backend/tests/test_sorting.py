"""Filing chats: after a reply, the sorter puts the chats under no category yet under the user's categories."""

import asyncio
import json
import time
from collections import Counter

from app.runtime import sorting
from fakes import Script, make_state, runner_for

ANSWER = {"actions": [{"tool": "answer", "text": "Sure."}]}


def filing(*names):
    """The sorter's answer: the chat numbered n+1 under names[n] ("" for none)."""
    return lambda context, n: {"actions": [{"tool": "file_chats", "filed": [
        {"n": i, "category": name} for i, name in enumerate(names, start=1)]}]}


def chat(store, chat_id, request, reply="Done.", at=None):
    """A chat the user asked something in and penrose replied to, last active at `at`."""
    at = at if at is not None else time.time() - 3600
    store.execute("INSERT INTO chats(id,title,created) VALUES (?,?,?)", (chat_id, request[:30], at))
    store.execute("INSERT INTO messages(id,chat_id,role,content,created) VALUES (?,?,?,?,?)",
                  (f"{chat_id}-q", chat_id, "user", request, at))
    if reply:
        store.execute("INSERT INTO messages(id,chat_id,role,content,created,source) VALUES (?,?,?,?,?,?)",
                      (f"{chat_id}-a", chat_id, "assistant", reply, at, "Orchestrator"))


def filed(store, chat_id):
    row = store.rows("SELECT category,category_by,category_at FROM chats WHERE id=?", (chat_id,))[0]
    return row["category"], row["category_by"]


def sorted_events(store):
    return [json.loads(r["payload"]) for r in store.rows("SELECT payload FROM events WHERE kind='chats_sorted'")]


async def settled(runner):
    await asyncio.gather(*runner.background)


async def test_a_reply_files_the_chats_under_no_category_newest_first(store):
    chat(store, "older", "Book a table for two at a Thai place on Friday", "Booked for 7 pm.", at=1000)
    chat(store, "newer", "Find a flight to Denver next weekend", "The cheapest is $189 on Frontier.", at=2000)
    store.message("chat", "user", "Order my usual Instacart groceries")
    state = make_state(store, request="Order my usual Instacart groceries", route=None)
    model = Script(**{"Fast response": lambda c, n: ANSWER, "Sorter": filing("Food", "travel", "Food")})
    runner = runner_for(store, model)
    await runner.run(state)
    await settled(runner)

    seen = model.of("Sorter")
    assert len(seen) == 1
    context = seen[0]["context"]
    assert [c["request"] for c in context["chats"]] == [
        "Order my usual Instacart groceries", "Find a flight to Denver next weekend",
        "Book a table for two at a Thai place on Friday"]
    assert [c["n"] for c in context["chats"]] == [1, 2, 3] and context["chats"][1]["reply"].startswith("The cheapest")
    food = {"name": "Food", "about": "Meals and groceries: delivery, restaurants, tables.", "chats": 0}
    assert food in context["categories"]
    assert filed(store, "chat") == ("food", "agent") and filed(store, "newer") == ("travel", "agent")
    assert filed(store, "older") == ("food", "agent")
    assert sorted_events(store) == [{"filed": 3}]


async def test_chats_the_user_filed_and_chats_with_nothing_in_them_are_left_alone(store):
    chat(store, "mine", "Renew the car registration", "Renewed.")
    store.execute("UPDATE chats SET category_by='user' WHERE id='mine'")  # the user took it out of every category
    store.execute("INSERT INTO chats(id,title,created) VALUES ('blank','New conversation',?)", (time.time(),))
    # Asked and not yet answered (its task waits, or works): filed from what was asked.
    chat(store, "unanswered", "Is it raining in Seattle", reply=None, at=time.time() - 7200)
    chat(store, "due", "What is the weather in Boston", "Sunny, 54°F.")
    state = make_state(store)
    model = Script(**{"Sorter": filing("Lookups", "Lookups")})
    await sorting.sort(runner_for(store, model), state)

    assert [c["title"] for c in model.of("Sorter")[0]["context"]["chats"]] == [
        "What is the weather in Boston", "Is it raining in Seattle"]
    assert filed(store, "mine") == (None, "user") and filed(store, "blank") == (None, None)
    assert filed(store, "due") == ("lookups", "agent") and filed(store, "unanswered") == ("lookups", "agent")


async def test_a_chat_nothing_fitted_is_asked_about_again_only_after_new_activity(store):
    chat(store, "hello", "hi")
    state = make_state(store)
    model = Script(**{"Sorter": filing("")})
    runner = runner_for(store, model)
    await sorting.sort(runner, state)

    assert filed(store, "hello") == (None, None) and sorted_events(store) == []
    assert sorting.due(store) == []
    await sorting.sort(runner, state)
    assert len(model.of("Sorter")) == 1

    store.execute("INSERT INTO runs VALUES (?,?,?,?,?)", ("later", "hello", "completed", "{}", time.time() + 60))
    assert sorting.due(store) == ["hello"]


async def test_a_name_that_is_no_category_files_nothing_and_a_left_out_chat_counts_as_looked_at(store):
    chat(store, "garden", "When should I plant tulips", at=2000)
    chat(store, "skipped", "Call the plumber", at=1000)
    state = make_state(store)
    await sorting.sort(runner_for(store, Script(**{"Sorter": filing("Gardening")})), state)

    assert filed(store, "garden") == (None, None) and filed(store, "skipped") == (None, None)
    assert sorted_events(store) == [] and sorting.due(store) == []


async def test_a_backlog_is_filed_in_batches(store):
    for i in range(sorting.BATCH + 5):
        chat(store, f"c{i}", f"Price check number {i}", at=1000 + i)
    state = make_state(store)
    model = Script(**{"Sorter": lambda context, n: {"actions": [{"tool": "file_chats", "filed": [
        {"n": c["n"], "category": "Shopping"} for c in context["chats"]]}]}})
    await sorting.sort(runner_for(store, model), state)

    assert [len(c["context"]["chats"]) for c in model.of("Sorter")] == [sorting.BATCH, 5]
    assert store.rows("SELECT COUNT(*) AS n FROM chats WHERE category='shopping'")[0]["n"] == sorting.BATCH + 5
    assert sorted_events(store) == [{"filed": sorting.BATCH}, {"filed": 5}]


async def test_a_chat_filed_by_the_user_meanwhile_keeps_their_choice(store):
    chat(store, "trip", "Plan a weekend in Chicago")

    def user_files_it_meanwhile(context, n):
        store.execute("UPDATE chats SET category='work',category_by='user' WHERE id='trip'")
        return filing("Travel")(context, n)

    await sorting.sort(runner_for(store, Script(**{"Sorter": user_files_it_meanwhile})), make_state(store))

    assert filed(store, "trip") == ("work", "user") and sorted_events(store) == []


async def test_a_failing_sorter_leaves_the_chats_and_the_run_alone(store):
    def broken(context, n):
        raise RuntimeError("the provider is down")

    store.message("chat", "user", "Order my usual Instacart groceries")
    state = make_state(store, request="Order my usual Instacart groceries", route=None)
    runner = runner_for(store, Script(**{"Fast response": lambda c, n: ANSWER, "Sorter": broken}))
    await runner.run(state)
    await settled(runner)

    assert state["status"] == "completed"
    assert store.rows("SELECT category,category_at FROM chats WHERE id='chat'")[0] == {"category": None, "category_at": None}


async def test_without_categories_the_sorter_is_never_asked(store):
    store.execute("DELETE FROM categories")
    store.message("chat", "user", "Order my usual Instacart groceries")
    state = make_state(store, request="Order my usual Instacart groceries", route=None)
    model = Script(**{"Fast response": lambda c, n: ANSWER})
    runner = runner_for(store, model)
    await runner.run(state)
    await settled(runner)

    assert model.of("Sorter") == []


def test_the_starter_categories_are_given_once(store, tmp_path):
    from app.store import Store

    assert [c["id"] for c in store.categories()][:3] == ["shopping", "food", "travel"]
    store.execute("DELETE FROM categories")
    assert Store(tmp_path).categories() == []  # the user deleted them all: they do not come back


# --- a list that changes: categories the sorter makes, and a second look at what it filed -----------------------

def answer(filed=(), new=()):
    """The sorter's answer: `filed` as (n, name) pairs, `new` as the categories it makes."""
    return {"actions": [{"tool": "file_chats", "filed": [{"n": n, "category": name} for n, name in filed],
                         "new_categories": list(new)}]}


def proposal(name, glyph="plane", hue="rose", about="The trip to Japan in March: flights, hotels, visa."):
    return {"name": name, "glyph": glyph, "hue": hue, "about": about}


def made(store, name):
    rows = store.rows("SELECT * FROM categories WHERE name=?", (name,))
    return rows[0] if rows else None


async def test_the_sorter_makes_a_category_for_a_shared_subject_and_earlier_chats_may_join_it(store):
    chat(store, "older", "Book a hotel in Kyoto for March", at=500)
    store.execute("UPDATE chats SET category='travel',category_by='agent',category_at=? WHERE id='older'", (time.time(),))
    for i, request in enumerate(("Find flights to Osaka", "Do I need a visa for Japan",
                                 "Book a food tour in Hoi An")):
        chat(store, f"v{i}", request, at=1000 + i)
    state = make_state(store)

    def handler(context, n):
        if n == 0:  # a new name, a hue the window does not draw: the first free colour instead
            return answer([(1, "japan trip"), (2, "Japan trip"), (3, "Japan trip")],
                          [proposal("  Japan   trip ", hue="crimson")])
        return answer([(1, "Japan trip")])  # the hotel chat, looked at again now that the list changed

    model = Script(**{"Sorter": handler})
    await sorting.sort(runner_for(store, model), state)

    trip = made(store, "Japan trip")
    assert trip["made_by"] == "agent" and trip["glyph"] == "plane" and trip["position"] == 8
    assert trip["hue"] == "rose" and trip["about"].startswith("The trip to Japan")
    assert all(filed(store, f"v{i}") == (trip["id"], "agent") for i in range(3))
    asked = model.of("Sorter")
    assert len(asked) == 2 and [c["request"] for c in asked[1]["context"]["chats"]] == ["Book a hotel in Kyoto for March"]
    assert asked[1]["context"]["chats"][0]["category"] == "Travel"
    assert {"name": "Japan trip", "about": trip["about"], "chats": 3} in asked[1]["context"]["categories"]
    assert filed(store, "older") == (trip["id"], "agent")
    assert sorted_events(store) == [{"filed": 3, "created": ["Japan trip"]}, {"moved": 1}]


async def test_a_new_category_for_one_chat_is_not_made_and_an_existing_name_is_reused(store):
    chat(store, "tulips", "When should I plant tulips", at=2000)
    chat(store, "denver", "Find a flight to Denver", at=1000)
    model = Script(**{"Sorter": lambda c, n: answer([(1, "Garden"), (2, "TRAVEL")],
                                                    [proposal("Garden", glyph="leaf"), proposal("travel")])})
    await sorting.sort(runner_for(store, model), make_state(store))

    assert made(store, "Garden") is None and filed(store, "tulips") == (None, None)
    assert filed(store, "denver") == ("travel", "agent") and len(store.categories()) == 8


async def test_what_penrose_filed_is_looked_at_again_and_may_move_but_never_what_the_user_filed(store):
    chat(store, "dinner", "Book a table at a steakhouse for my client", at=2000)
    chat(store, "kept", "Order a birthday cake", at=1500)
    chat(store, "mine", "Lunch with the team on Friday", at=1000)
    store.execute("UPDATE chats SET category='food',category_by='agent' WHERE id IN ('dinner','kept')")
    store.execute("UPDATE chats SET category='food',category_by='user' WHERE id='mine'")
    model = Script(**{"Sorter": lambda c, n: answer([(1, "Work"), (2, "")])})
    await sorting.sort(runner_for(store, model), make_state(store))

    seen = model.of("Sorter")[0]["context"]["chats"]
    assert [(c["request"], c["category"]) for c in seen] == [("Book a table at a steakhouse for my client", "Food"),
                                                             ("Order a birthday cake", "Food")]
    assert filed(store, "dinner") == ("work", "agent") and filed(store, "kept") == ("food", "agent")
    assert filed(store, "mine") == ("food", "user") and sorted_events(store) == [{"moved": 1}]
    assert sorting.due(store) == []  # filed and looked at: not asked again for new activity alone
    store.execute("INSERT INTO runs VALUES (?,?,?,?,?)", ("later", "kept", "completed", "{}", time.time() + 60))
    assert sorting.due(store) == []


async def test_after_enough_new_filing_everything_penrose_filed_is_looked_at_again(store):
    for i in range(sorting.REVIEW_AFTER):
        chat(store, f"c{i}", f"Order number {i}", at=1000 + i)
    store.execute("UPDATE chats SET category='shopping',category_by='agent',category_at=?", (time.time(),))
    model = Script(**{"Sorter": lambda c, n: answer()})
    runner = runner_for(store, model)
    store.profile_set(sorting.REVIEWED, 0)
    await sorting.sort(runner, make_state(store))

    assert len(model.of("Sorter")[0]["context"]["chats"]) == sorting.REVIEW_AFTER
    assert store.profile_get(sorting.REVIEWED) == sorting.REVIEW_AFTER
    await sorting.sort(runner, make_state(store))  # nothing new filed since: no second look
    assert len(model.of("Sorter")) == 1


def test_the_first_pass_only_counts_what_was_filed(store):
    chat(store, "c", "Order socks")
    store.execute("UPDATE chats SET category='shopping',category_by='agent',category_at=5")
    sorting.review(store)
    assert store.profile_get(sorting.REVIEWED) == 1 and sorting.due(store) == []


async def test_a_pass_ends_though_every_answer_makes_a_category(store):
    count = sorting.BATCH + 10
    for i in range(count):
        chat(store, f"c{i}", f"Plan number {i}", at=1000 + i)

    def always_a_new_one(context, n):
        name = f"Plan {n}"
        return answer([(c["n"], name) for c in context["chats"]], [proposal(name)])

    model = Script(**{"Sorter": always_a_new_one})
    await sorting.sort(runner_for(store, model), make_state(store))

    assert len(model.of("Sorter")) == 4  # each chat asked about at most twice
    asked = Counter(c["request"] for call in model.of("Sorter") for c in call["context"]["chats"])
    assert len(asked) == count and max(asked.values()) == sorting.ASKS
