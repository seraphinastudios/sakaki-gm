"""What stands at places the party reaches, and the Game Master's list of all things."""
import json
from collections import Counter

import exam
import pytest
from table_campaign import Script, campaign, table, verdict
from test_table_gm import App, Table
from test_table_server import act, play, ready, wait_for  # noqa: F401 - a fixture

from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.table import gm_actions, store, things, world
from sakaki_gm.table.engine import ChangedSinceTurn, TurnEngine
from sakaki_gm.table.helper import Helper
from sakaki_gm.table.server import Refused
from sakaki_gm.table.teller import Answer, Cancelled, NoAnswer

ROOM = {"things": [{"name": name, "text": "Plain.", "owner": "Odile"} for name in ("Bench", "Barrel", "Broom")],
        "doors": [{"to": "The mill", "name": "Back door", "state": "locked"}],
        "special": [{"name": "Silver cup", "text": "Thin.", "sort": "treasure", "hidden": True, "spot": "ZZbehind the hay"}]}
TOOK = {"things": [{"name": "Red scarf", "who": "Tess"}, {"name": "dagger", "who": "Tess"}, {"name": "Crown", "who": "Odile"}]}

SMALL = {"things": [{"name": name, "sort": sort} for name, sort in (
    ("Cup", "plain"), ("Plate", "plain"), ("cup", "plain"), ("Bench", "plain"), ("Loaf of bread", "plain"), ("Spoon", "plain"),
    ("Dagger", "plain"), ("Healing potion", "plain"), ("Purse", "plain"), ("Cellar key", "key"), ("Ruby", "treasure"), ("Rag", "plain"))]}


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
        everyday = "sort" in schema["properties"]["things"]["items"]["properties"]
        return Answer(read(ROOM if "doors" in schema["properties"] else SMALL if everyday else TOOK), "fake", "here")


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
    game._change(lambda engine: setattr(engine, "by_list", True))
    wait_for(lambda: len(asked.asked) == 3)
    assert set(asked.asked[2][0]) == {"THE PLACE", "on the list"}, "the small things, but only for the questions over the list"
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


def test_the_name_of_a_hidden_thing_is_in_no_question(tmp_path):
    game, db, _ids = played(tmp_path)
    with db:
        world.add(db, {"id": "inn"}, "ZZknife", "Bloody.", hidden=True)
        world.add(db, {"id": "inn"}, "Bench")
    assert things.prepare(db)["about"]["on the list"] == ["Bench"]


def test_an_answer_to_a_turn_that_was_taken_back_is_not_kept(tmp_path):
    game, db, ids = played(tmp_path, verdict())
    work = things.prepare(db)
    game.undo()
    game.take_turn(ids.tess, {ids.tess}, "I look out of the window.")
    assert things.prepare(db)["turn"] == work["turn"], "numbers are used again"
    assert not things.save(game, work, things.think(Asked(), work))


def test_nothing_dear_appears_where_the_party_was_moved(tmp_path):
    game, db, _ids = played(tmp_path)
    step(game)
    work = things.prepare(db)
    assert work["special"] and work["place"]["name"] == "The mill"
    gm_actions.set_location(db, {"place": "The mill"})
    assert not things.save(game, work, things.think(Asked(), work))
    assert not things.prepare(db)["special"]


def test_a_place_without_an_answer_keeps_no_other_waiting(tmp_path):
    _game, db, _ids = played(tmp_path)
    inn = things.prepare(db)["key"]
    mill = things.prepare(db, {inn})["key"]
    assert (inn[0], mill[0], things.prepare(db, {inn, mill})["key"]) == ("inn", "mill", "maybe")
    assert things.prepare(db, tries=Counter({inn: 1}))["key"] == mill, "after the next turn, too"


def test_a_form_older_than_the_last_turn_moves_nothing(page):
    app, db, ids = page
    ref = app.post("/api/gm/things", name="Bell", at="place:inn")["id"]
    was = listed(app, "place:inn")["things"][0]["was"]
    with db:
        world.pick_up(db, ids.tess, "The inn", ref)
    with pytest.raises(Refused, match="meanwhile"):
        app.post("/api/gm/things", id=ref, name="Old bell", at="place:inn", was=was)
    held = next(thing for thing in listed(app, f"person:{ids.tess}")["things"] if thing["name"] == "Bell")
    app.post("/api/gm/things", id=held["id"], name="Old bell", at=f"person:{ids.tess}", was=held["was"])


def test_a_hero_carries_nothing_that_is_hidden_from_who_plays_them(page):
    app, _db, ids = page
    with pytest.raises(Refused, match="sees all"):
        app.post("/api/gm/things", name="Cursed coin", at=f"person:{ids.tess}", hidden=True)
    app.post("/api/gm/things", name="Cursed coin", at=f"person:{ids.odile}", hidden=True)


def test_what_is_in_a_chest_is_on_the_list_as_well(page):
    app, db, ids = page
    chest = create_object(db, "chest", "Oak chest", "container")
    create_object_link(db, "contains", "inn", chest)
    ruby = app.post("/api/gm/things", name="Ruby", at="in:chest")["id"]
    assert listed(app, "place:inn")["things"][0]["box"]
    inside = listed(app, "in:chest")
    assert inside["name"] == "Oak chest (The inn)" and [thing["id"] for thing in inside["things"]] == [ruby]
    app.post("/api/gm/things", id=ruby, name="Ruby", at=f"person:{ids.tess}", was=inside["things"][0]["was"])
    assert not listed(app, "in:chest")["things"]


def test_a_plain_thing_becomes_no_weapon_without_numbers(page):
    app, _db, _ids = page
    ref = app.post("/api/gm/things", name="Rusty mace", at="place:inn")["id"]
    with pytest.raises(Refused, match="numbers"):
        app.post("/api/gm/things", id=ref, name="Rusty mace", at="place:inn", sort="weapon")


def test_a_key_opens_no_door_that_is_gone(page):
    app, db, _ids = page
    with db:
        gate = world.add_door(db, "inn", "mill", "Gate", "locked")
        key = world.add(db, {"id": "inn"}, "Iron key", sort="key", opens=gate)
    app.post("/api/gm/doors/remove", id=gate)
    assert "opens" not in things._properties(db, key)


def test_a_bag_of_a_heros_hides_nothing_either(page):
    app, db, ids = page
    pack = create_object(db, "pack", "Backpack", "container")
    create_object_link(db, "contains", world._holder(db, {"person": ids.tess}), pack)
    with pytest.raises(Refused, match="sees all"):
        app.post("/api/gm/things", name="Coin", at="in:pack", hidden=True)
    app.post("/api/gm/things", name="Coin", at="in:pack")


def test_nothing_is_removed_that_changed_hands_meanwhile(page):
    app, db, ids = page
    ref = app.post("/api/gm/things", name="Bell", at="place:inn")["id"]
    was = listed(app, "place:inn")["things"][0]["was"]
    with db:
        world.pick_up(db, ids.tess, "The inn", ref)
    with pytest.raises(Refused, match="meanwhile"):
        app.post("/api/gm/things/remove", id=ref, was=was)


@pytest.mark.parametrize("trouble, then", [(Cancelled, "The inn"), (NoAnswer, "The mill")])
def test_only_a_place_without_an_answer_waits_behind_the_others(tmp_path, trouble, then):
    game, _db, ids = played(tmp_path, verdict())
    begin, stop, jobs = [], [], []

    class Hand:
        """A helper whose work is done when the test says so."""

        def find(self, *_args):
            return None

        def start(self, _kind, _owner, ask, _keep, yields):
            jobs.append(ask)

    class Quiet:
        number, helper, when_ready, after_change = 1, Hand(), begin.append, stop.append

    class Troubled(Asked):
        def ask_json(self, messages, *_args, **_options):
            self.asked.append(json.loads(messages[1]["content"])["THE PLACE"]["name"])
            raise trouble("not now")

    things.watch(Quiet())
    asked = Troubled()
    for turn in range(2):
        if turn:
            game.take_turn(ids.tess, {ids.tess}, "I wait.")
            stop[0](game)
        begin[0](game)
        with pytest.raises(trouble):
            jobs.pop()(asked, None)
    assert asked.asked == ["The inn", then]


def test_after_a_story_is_told_anew_the_place_is_asked_for_anew(play):  # noqa: F811
    asked = Asked()
    game, ids, gm, player = play(Script([verdict()], ["Odile nods.", "Odile sighs."]), helper=Helper(asked))
    zoey, _token = player("Zoey", ids.tess)
    act(zoey, ids.tess)
    ready(game)
    wait_for(lambda: len(asked.asked) == 2)
    assert gm.ask("POST", "/api/gm/retell", {})[0] == 200
    wait_for(lambda: len(asked.asked) > 2)
    assert "sighs" in asked.asked[2][0]["TOLD HERE"]
    assert wait_for(lambda: zoey.ask("GET", "/api/state")[1]["things"]) == ["Bench", "Barrel", "Broom"]


def test_the_small_things_of_this_place_are_asked_for_last_and_only_for_the_list(tmp_path):
    game, db, _ids = played(tmp_path)
    while things.prepare(db) is not None:
        step(game)
    work = things.prepare(db, everyday=True)
    assert work["do"] == "everyday" and "Bench" in work["about"]["on the list"] and "betrayed" not in json.dumps(work["about"])
    assert things.save(game, work, things.think(Asked(), work))
    assert world.everyday(db) == ["Cup", "Plate", "Loaf of bread", "Spoon", "Rag"], "nothing dear, and nothing twice"
    assert things.prepare(db, everyday=True) is None, "not for the mill, where nobody is"
    assert not any(thing["name"] == "Cup" for thing in world.things_at(db, "inn")), "nothing on it exists"
    game.undo()
    assert world.everyday(db) == []


def test_small_things_of_a_place_that_is_gone_are_not_kept(tmp_path):
    game, db, _ids = played(tmp_path)
    while things.prepare(db) is not None:
        step(game)
    work = things.prepare(db, everyday=True)
    assert not things.save(game, {**work, "place": {"id": "nowhere", "name": "?"}}, ["Cup"])
    with pytest.raises(NoAnswer):
        things.think(Script([]), work)
    assert things.prepare(db, everyday=True)["do"] == "everyday", "it is asked again"


def test_the_exam_asks_for_small_things_as_the_table_does(tmp_path):
    asked = Asked()
    found = exam.everyday(asked, tmp_path)
    assert list(found) == list(exam.PLACES) and found["The mill"][0] == "Cup" and len(asked.asked) == 3
