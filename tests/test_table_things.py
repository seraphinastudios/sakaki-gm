"""What stands at places the party reaches, and the Game Master's list of all things."""
import json

import pytest
from table_campaign import Script, campaign, table, verdict
from test_table_gm import App, Table
from test_table_server import act, play, ready, wait_for  # noqa: F401 - a fixture

from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.table import store, things, world
from sakaki_gm.table.engine import ChangedSinceTurn, TurnEngine
from sakaki_gm.table.helper import Helper
from sakaki_gm.table.server import Refused
from sakaki_gm.table.teller import Answer, Cancelled

ROOM = {"things": [{"name": name, "text": "Plain.", "owner": "Odile"} for name in ("Bench", "Barrel", "Broom")],
        "doors": [{"to": "The mill", "name": "Back door", "state": "locked"}],
        "special": [{"name": "Silver cup", "text": "Thin.", "sort": "treasure", "hidden": True, "spot": "ZZbehind the hay"}]}
TOOK = {"things": [{"name": "Red scarf", "who": "Tess"}, {"name": "dagger", "who": "Tess"}, {"name": "Crown", "who": "Odile"}]}


class Asked:
    """Answers both questions, and keeps them."""

    def __init__(self):
        self.asked, self.held = [], False

    def cancel(self):
        self.held = True

    def go_on(self):
        self.held = False

    def ask_json(self, messages, schema, read, **_options):
        if self.held:
            raise Cancelled("held")
        if "soon" in schema["properties"] or "people" in schema["properties"]:
            return Answer({"people": [], "soon": None, "wrong": []}, "fake", "here")
        self.asked.append((json.loads(messages[1]["content"]), schema["properties"]))
        return Answer(read(ROOM if "doors" in schema["properties"] else TOOK), "fake", "here")


def played(tmp_path, *more):
    game, db, ids, _seen = table(tmp_path, Script([verdict(), *more], ["Odile leans on the counter.", "Rain falls."]))
    create_object(db, "inn", "The inn", "location")
    create_object(db, "mill", "The mill", "location")
    create_object_link(db, "route", "inn", "mill")
    with db:
        world.put(db, ids.odile, "inn")
    assert things.prepare(db) is None, "nothing was told yet"
    game.take_turn(ids.tess, {ids.tess}, "I sit down.")
    return game, db, ids


def step(game):
    work = things.prepare(game.db)
    assert things.save(game, work, things.think(asked := Asked(), work))
    return work, asked.asked[0]


def test_this_place_comes_first_then_those_next_door_and_then_the_heroes_bags(tmp_path):
    game, db, ids = played(tmp_path)
    work, (about, shape) = step(game)
    assert work["place"]["name"] == "The inn" and "special" not in shape, "nothing dear appears where they are already"
    assert "leans on the counter" in about["TOLD HERE"] and "betrayed" not in json.dumps(about)
    scene = store.load_scene(db)
    assert [thing["name"] for thing in scene.things] == ["Bench", "Barrel", "Broom"]
    assert scene.things[0]["owner"] == "Odile" and scene.doors[0]["state"] == "closed", "nobody has a key"
    work, (about, shape) = step(game)
    assert work["place"]["name"] == "The mill" and "special" in shape and about["TOLD HERE"] == ""
    mill = {thing["name"]: thing for thing in world.things_at(db, "mill")}
    assert mill["Silver cup"]["hidden"] and len(world.doors_at(db, "mill")) == 1, "it is the same door"
    work, _ = step(game)
    assert work["do"] == "maybe" and things._maybe(db) == [{"name": "Red scarf", "who": "Tess"}]
    assert things.prepare(db) is None, "everything is asked once"


def test_what_the_table_adds_is_no_edit_and_goes_with_the_turn(tmp_path):
    game, db, _ids = played(tmp_path)
    step(game)
    assert game.undo(), "without asking whether edits may be lost"
    assert not store.load_scene(db).things


def test_an_edit_of_the_game_masters_is_still_asked_about(tmp_path):
    game, db, ids = played(tmp_path)
    work = things.prepare(db)
    store.set_public_text(db, "character", ids.odile, "The Game Master wrote this.")
    assert things.save(game, work, things.think(Asked(), work))
    with pytest.raises(ChangedSinceTurn):
        game.undo()


def test_an_answer_that_comes_too_late_is_not_kept(tmp_path):
    game, db, ids = played(tmp_path, verdict())
    work = things.prepare(db)
    found = things.think(Asked(), work)
    game.take_turn(ids.bram, {ids.bram}, "I nod.")
    assert not things.save(game, work, found) and not store.load_scene(db).things


def test_a_hero_does_not_find_again_what_they_took(tmp_path):
    game, db, ids = played(tmp_path)
    with db:
        world.get(db, ids.tess, "Broom")
    step(game)
    assert [thing["name"] for thing in store.load_scene(db).things] == ["Bench", "Barrel"]


def test_at_the_table_it_happens_by_itself_between_the_turns(play):  # noqa: F811
    asked = Asked()
    game, ids, gm, player = play(Script([verdict()], ["Odile nods."]), helper=Helper(asked))
    zoey, _token = player("Zoey", ids.tess)
    assert zoey.ask("GET", "/api/state")[1]["things"] == [] and not asked.asked
    act(zoey, ids.tess)
    ready(game)
    state = wait_for(lambda: (now := zoey.ask("GET", "/api/state")[1])["things"] and now)
    assert state["things"] == ["Bench", "Barrel", "Broom"]
    wait_for(lambda: gm.ask("GET", "/api/gm/state?secrets=1")[1]["secret"]["things"]["maybe"])
    assert len(asked.asked) == 2, "the place and the bags, each once"
    assert zoey.ask("POST", "/api/gm/things", {"name": "Crown"})[0] in (401, 403)


@pytest.fixture
def page(tmp_path):
    db, path, ids = campaign(tmp_path)
    create_object(db, "inn", "The inn", "location")
    create_object(db, "mill", "The mill", "location")
    create_object_link(db, "route", "inn", "mill")
    app = App(Table(TurnEngine(db, path, Script([])), path))
    app.for_each_table = lambda _work: None
    things.register(app)
    return app, db, ids


def listed(app, at):
    found = app.get("/api/gm/state", secrets="1")["secret"]["things"]["holders"]
    return next(holder for holder in found if holder["at"] == at)


def test_the_game_master_adds_moves_hides_and_removes_a_thing(page):
    app, db, ids = page
    ref = app.post("/api/gm/things", name="Brass bell", at="place:inn", sort="treasure", owner=ids.odile, count=2)["id"]
    assert app.table.events[-1] == ("changed", {}, "all")
    assert app.get("/api/gm/state")["around"] == ["Brass bell (2)"]
    app.post("/api/gm/things", id=ref, name="Old bell", at="place:inn", hidden=True, spot="Below a board", state="cracked")
    bell = listed(app, "place:inn")["things"][0]
    assert (bell["name"], bell["count"], bell["owner_id"], bell["state"], bell["spot"]) == (
        "Old bell", 1, None, "cracked", "Below a board")
    assert not app.get("/api/gm/state")["around"]
    app.post("/api/gm/things", id=ref, name="Old bell", at="place:mill", hidden=True)
    assert app.table.events[-1] == ("changed", {}, "gm"), "players are not told of what they cannot see"
    app.post("/api/gm/things", id=ref, name="Old bell", at=f"person:{ids.tess}")
    assert "Old bell" in [item["name"] for item in store.load_scene(db).by_id(ids.tess).items]
    assert not listed(app, "place:mill")["things"]
    app.post("/api/gm/things/remove", id=ref)
    assert not [t for t in listed(app, f"person:{ids.tess}")["things"] if t["name"] == "Old bell"]
    with pytest.raises(Refused):
        app.post("/api/gm/things/remove", id=ref)


def test_what_is_worn_stays_worn_and_a_weapon_has_numbers(page):
    app, db, ids = page
    before = listed(app, f"person:{ids.tess}")["things"][0]
    assert before["name"] == "Dagger"
    app.post("/api/gm/things", id=before["id"], name="Notched dagger", at=f"person:{ids.tess}", sort="weapon")
    item = next(i for i in store.load_scene(db).by_id(ids.tess).items if i["name"] == "Notched dagger")
    assert item["equipment_location"] == "hand" and "weapon" in item["properties"]
    app.post("/api/gm/things", name="Rusty mace", at=f"person:{ids.bram}", sort="weapon")
    assert "weapon" in next(i for i in store.load_scene(db).by_id(ids.bram).items if i["name"] == "Rusty mace")["properties"]


def test_doors_and_old_things_are_the_game_masters_to_settle(page):
    app, db, ids = page
    app.post("/api/gm/doors", at="place:inn", to="the mill", name="Gate", state="locked")
    with pytest.raises(Refused, match="already"):
        app.post("/api/gm/doors", at="place:mill", to="The inn", name="Gate")
    gate = listed(app, "place:mill")["doors"][0]
    app.post("/api/gm/doors", id=gate["id"], name="Iron gate", state="open")
    assert store.load_scene(db).doors[0] == {"id": gate["id"], "name": "Iron gate", "to": "The mill", "state": "open"}
    app.post("/api/gm/doors/remove", id=gate["id"])
    assert not store.load_scene(db).doors and store.load_scene(db).exits == ["The mill"]
    things._keep_maybe(db, [{"name": "Red scarf", "who": "Tess"}, {"name": "Moon", "who": "Bram"}])
    app.post("/api/gm/things/maybe", name="Red scarf", real=True)
    app.post("/api/gm/things/maybe", name="Moon", real=False)
    assert things._maybe(db) == []
    assert "Red scarf" in [item["name"] for item in store.load_scene(db).by_id(ids.tess).items]
    assert "Moon" not in [item["name"] for item in store.load_scene(db).by_id(ids.bram).items]


@pytest.mark.parametrize("wrong", [
    {}, {"name": "Cup"}, {"name": "Cup", "at": "place:nowhere at all"}, {"name": "Cup", "at": "person:999"},
    {"name": "Cup", "at": "place:inn", "sort": "magic"}, {"name": "Cup", "at": "place:inn", "count": 0},
    {"name": "Cup", "at": "place:inn", "id": "place:inn"}, {"name": "Cup", "at": "place:inn", "id": "inn"}])
def test_a_wrong_form_changes_nothing(page, wrong):
    app, _db, _ids = page
    with pytest.raises(Refused):
        app.post("/api/gm/things", **wrong)
    assert not listed(app, "place:inn")["things"]


def test_new_things_are_marked_until_somebody_looked(page):
    app, db, _ids = page
    with db:
        things._add(db, {"id": "inn"}, {"name": "Stool", "text": "", "sort": "plain"}, None, new=True)
    assert listed(app, "place:inn")["things"][0]["new"]
    app.post("/api/gm/things/seen")
    assert not listed(app, "place:inn")["things"][0]["new"]
