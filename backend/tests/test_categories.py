"""Categories: the API that lists and changes them, filing a chat by hand, and what the agents learn of them."""

import time

from app.tools.recall import Recall, recalled
from fakes import Script, make_state, runner_for
from fastapi.testclient import TestClient


def api_client(store, monkeypatch):
    from app import api

    monkeypatch.setattr(api.common, "store", store)
    return TestClient(api.app)


def chat(store, chat_id, title, category=None, by=None, at=None):
    store.execute("INSERT INTO chats(id,title,created,category,category_by,category_at) VALUES (?,?,?,?,?,?)",
                  (chat_id, title, 1.0, category, by, at))


def row(store, chat_id):
    return store.rows("SELECT category,category_by,category_at FROM chats WHERE id=?", (chat_id,))[0]


# --- the API ---------------------------------------------------------------------------------------------------

def test_the_starter_categories_are_listed_in_order(store, monkeypatch):
    with api_client(store, monkeypatch) as client:
        listed = client.get("/api/categories").json()
    assert [c["name"] for c in listed] == ["Shopping", "Food", "Travel", "People", "Money", "Work", "Home", "Lookups"]
    assert listed[0] == {"id": "shopping", "name": "Shopping", "glyph": "cart", "hue": "orange",
                         "about": "Buying things: orders, returns, deliveries, price checks.", "position": 0,
                         "made_by": "starter"}


def test_a_new_category_is_checked_and_goes_last(store, monkeypatch):
    with api_client(store, monkeypatch) as client:
        made = client.post("/api/categories", json={"name": "  Pets ", "glyph": "paw", "hue": "rose",
                                                    "about": "The dog: vet visits, food, walkers."})
        assert made.status_code == 201
        assert made.json()["name"] == "Pets" and made.json()["position"] == 8 and len(made.json()["id"]) == 32
        assert made.json()["made_by"] == "user"
        assert client.post("/api/categories", json={"name": "pets", "glyph": "paw", "hue": "rose"}).status_code == 409
        assert client.post("/api/categories", json={"name": " ", "glyph": "paw", "hue": "rose"}).status_code == 422
        assert client.post("/api/categories", json={"name": "x" * 25, "glyph": "paw", "hue": "rose"}).status_code == 422
        assert client.post("/api/categories", json={"name": "Kids", "glyph": "rocket", "hue": "rose"}).status_code == 422
        assert client.post("/api/categories", json={"name": "Kids", "glyph": "baby", "hue": "pink"}).status_code == 422
        assert client.post("/api/categories", json={"name": "Kids", "glyph": "baby", "hue": "rose",
                                                    "about": "a" * 301}).status_code == 422
        assert client.get("/api/categories").json()[-1]["name"] == "Pets"


def test_a_category_is_changed_and_unknown_ones_are_not_found(store, monkeypatch):
    with api_client(store, monkeypatch) as client:
        changed = client.patch("/api/categories/food", json={"name": "Meals", "hue": "rose", "position": 9})
        assert changed.status_code == 200
        assert changed.json() == {**changed.json(), "name": "Meals", "hue": "rose", "glyph": "utensils", "position": 9,
                                  "made_by": "user"}  # renamed: the user's now
        assert client.patch("/api/categories/travel", json={"hue": "teal", "position": 2}).json()["made_by"] == "starter"
        assert client.get("/api/categories").json()[-1]["id"] == "food"
        assert client.patch("/api/categories/food", json={"name": "travel"}).status_code == 409
        assert client.patch("/api/categories/food", json={"name": "MEALS"}).status_code == 200  # its own name
        assert client.patch("/api/categories/nothing", json={"name": "X"}).status_code == 404
        assert client.delete("/api/categories/nothing").status_code == 404


def test_deleting_a_category_releases_its_chats_to_be_sorted_again(store, monkeypatch):
    chat(store, "dinner", "Dinner", "food", "agent", 5.0)
    chat(store, "lunch", "Lunch", "food", "user", 5.0)
    chat(store, "trip", "Trip", "travel", "agent", 5.0)
    with api_client(store, monkeypatch) as client:
        assert client.delete("/api/categories/food").json() == {"deleted": True}
        assert "food" not in [c["id"] for c in client.get("/api/categories").json()]
    assert row(store, "dinner") == row(store, "lunch") == {"category": None, "category_by": None, "category_at": None}
    # The rest penrose filed is looked at again for what the list is now; it keeps its category meanwhile.
    assert row(store, "trip") == {"category": "travel", "category_by": "agent", "category_at": None}


def test_a_new_or_renamed_category_makes_what_penrose_filed_due_again(store, monkeypatch):
    chat(store, "nothing-fitted", "Tulips", None, None, 5.0)
    chat(store, "taken-out", "Tulips again", None, "user", 5.0)
    chat(store, "users", "Lunch", "food", "user", 5.0)
    chat(store, "filed", "Dinner", "food", "agent", 5.0)
    with api_client(store, monkeypatch) as client:
        client.post("/api/categories", json={"name": "Garden", "glyph": "leaf", "hue": "green"})
        assert row(store, "nothing-fitted")["category_at"] is None and row(store, "filed")["category_at"] is None
        assert row(store, "taken-out")["category_at"] == 5.0 and row(store, "users")["category_at"] == 5.0

        store.execute("UPDATE chats SET category_at=5 WHERE category_by IS NOT 'user'")
        client.patch("/api/categories/home", json={"glyph": "wrench", "hue": "slate"})  # its look only
        assert row(store, "nothing-fitted")["category_at"] == row(store, "filed")["category_at"] == 5.0
        client.patch("/api/categories/home", json={"about": "The house and the yard."})
        assert row(store, "nothing-fitted")["category_at"] is None and row(store, "filed")["category_at"] is None
        assert row(store, "users")["category_at"] == 5.0


def test_the_user_files_a_chat_and_the_list_shows_it(store, monkeypatch):
    chat(store, "c1", "Dinner")
    with api_client(store, monkeypatch) as client:
        filed = client.patch("/api/chats/c1", json={"category": "food"})
        assert filed.status_code == 200
        assert filed.json()["category"] == "food" and filed.json()["category_by"] == "user"
        assert {"status", "updated", "title"} <= set(filed.json())
        listed = next(c for c in client.get("/api/chats").json() if c["id"] == "c1")
        assert listed["category"] == "food" and listed["category_by"] == "user"

        out = client.patch("/api/chats/c1", json={"category": None}).json()
        assert out["category"] is None and out["category_by"] == "user"  # out of every category, and kept out
        assert client.patch("/api/chats/c1", json={"category": "nope"}).status_code == 422
        assert client.patch("/api/chats/missing", json={"category": "food"}).status_code == 404
    assert row(store, "c1")["category_at"] is not None


def test_the_update_stream_carries_the_categories(store, monkeypatch):
    from app import api

    monkeypatch.setattr(api.common, "store", store)
    values = api.updates.snapshot(companion=False)
    assert values["categories"] == store.categories() and values["categories"][0]["id"] == "shopping"


# --- what the agents learn -------------------------------------------------------------------------------------

def test_the_agents_read_the_chats_category_after_the_conversation(store):
    state = make_state(store)
    runner = runner_for(store, Script())
    context = runner.base_context(state)
    assert context["categories"][:2] == ["Shopping", "Food"] and "category" not in context

    store.execute("UPDATE chats SET category='food' WHERE id='chat'")
    context = runner.base_context(state)
    assert context["category"] == {"name": "Food", "about": "Meals and groceries: delivery, restaurants, tables."}
    keys = list(context)
    assert keys.index("categories") < keys.index("conversation") < keys.index("category") < keys.index("request")

    store.execute("UPDATE categories SET about='' WHERE id='food'")
    assert runner.base_context(state)["category"] == {"name": "Food"}
    store.execute("DELETE FROM categories")
    assert "categories" not in runner.base_context(state) and "category" not in runner.base_context(state)


def test_recall_keeps_to_a_category_and_labels_what_it_found(store):
    now = time.time()
    for chat_id, title, category, said in (("shoes", "Running shoes", "shopping", "Ordered the running shoes from Zappos"),
                                           ("tacos", "Taco night", "food", "Ordered tacos from DoorDash"),
                                           ("loose", "Lamp", None, "Ordered a lamp from Target")):
        chat(store, chat_id, title, category)
        store.execute("INSERT INTO messages(id,chat_id,role,content,created) VALUES (?,?,?,?,?)",
                      (chat_id, chat_id, "user", said, now))

    everything = recalled(store, Recall(tool="recall", queries=["ordered"]))
    assert {c["chat_id"]: c.get("category") for c in everything["found"]} == {
        "shoes": "Shopping", "tacos": "Food", "loose": None}

    shopping = recalled(store, Recall(tool="recall", queries=["ordered"], category="shopping"))
    assert [c["chat_id"] for c in shopping["found"]] == ["shoes"] and shopping["category"] == "shopping"

    # A category alone is something to search: its chats, newest first.
    food = recalled(store, Recall(tool="recall", category="Food"))
    assert [c["chat_id"] for c in food["found"]] == ["tacos"] and food["found"][0]["category"] == "Food"

    unknown = recalled(store, Recall(tool="recall", queries=["ordered"], category="Gardening"))
    assert len(unknown["found"]) == 3 and "category" not in unknown  # an unknown name searches everything

    nothing = recalled(store, Recall(tool="recall", queries=["umbrella"], category="Food"))
    assert nothing["found"] == "No earlier conversation in Food mentions 'umbrella'."


def test_an_older_database_learns_who_made_its_categories_and_looks_again_at_what_penrose_filed(tmp_path):
    import sqlite3

    from app.store import Store

    Store(tmp_path)
    db = sqlite3.connect(tmp_path / "agent.sqlite3")  # as the first version of categories left it
    db.executescript("""
        CREATE TABLE old AS SELECT id,name,glyph,hue,about,position,created FROM categories;
        DROP TABLE categories;
        ALTER TABLE old RENAME TO categories;
        INSERT INTO categories VALUES ('mine','Pets','paw','rose','',8,1);
        INSERT INTO chats(id,title,created,category,category_by,category_at) VALUES ('a','Dinner',1,'food','agent',5);
        INSERT INTO chats(id,title,created,category,category_by,category_at) VALUES ('u','Lunch',1,'food','user',5);
    """)
    db.commit()
    db.close()

    store = Store(tmp_path)
    made = {c["id"]: c["made_by"] for c in store.categories()}
    assert made["shopping"] == made["lookups"] == "starter" and made["mine"] is None
    assert row(store, "a")["category_at"] is None and row(store, "u")["category_at"] == 5.0
    store.execute("UPDATE chats SET category_at=7 WHERE id='a'")
    assert row(Store(tmp_path), "a")["category_at"] == 7.0  # once only


# --- read and unread ---------------------------------------------------------------------------------------------

def test_a_chat_is_unread_from_what_penrose_writes_until_the_user_has_it_open(store, monkeypatch):
    chat(store, "c1", "Flights to Denver", "travel", "agent", 5.0)
    with api_client(store, monkeypatch) as client:
        def listed():
            return next(c for c in client.get("/api/chats").json() if c["id"] == "c1")

        assert not listed()["unread"]
        store.message("c1", "user", "Find flights to Denver")
        assert not listed()["unread"]  # the user's own words are never news to them
        store.message("c1", "assistant", "Three leave before noon.")
        assert listed()["unread"]
        seen = client.patch("/api/chats/c1", json={"seen": True}).json()
        assert not seen["unread"] and seen["seen"]
        assert row(store, "c1") == {"category": "travel", "category_by": "agent", "category_at": 5.0}  # only read
        store.message("c1", "assistant", "One more, at two.")
        assert listed()["unread"]
