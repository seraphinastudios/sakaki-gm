"""The list of the world: old campaigns are carried over, and things and people stay in one place."""
import json

import pytest
from table_campaign import campaign

from sakaki_gm import gm, item_db
from sakaki_gm.character_db import create_character
from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.table import companions, engine, gm_actions, judge, prompts, rules, search, store, world

OLD = """
    DROP TABLE table_scene;
    CREATE TABLE table_scene (character_id INTEGER PRIMARY KEY, visible INTEGER NOT NULL DEFAULT 1, attacked INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE table_homes (character_id INTEGER PRIMARY KEY, place TEXT NOT NULL, hidden INTEGER NOT NULL DEFAULT 0);
    DELETE FROM metadata WHERE key='table_world';
    DELETE FROM object_links WHERE relation='located_at';
"""


def old_campaign(tmp_path):
    """As the version before the list left it."""
    db, path, ids = campaign(tmp_path)
    db.executescript(OLD)
    ids.recorded = create_character(db, "Marta", {}, "npc")
    ids.nowhere = create_character(db, "Wick", {}, "npc")
    for name in ("The inn", "The mill"):
        create_object(db, name, name, "location")
    for person in (ids.recorded, ids.nowhere, ids.odile):
        row = db.execute("SELECT object_id FROM characters WHERE id=?", (person,)).fetchone()
        for place in ("The inn", "The mill") if person == ids.odile else ("The inn",):
            create_object_link(db, "located_at", row["object_id"], place)
    with db:
        db.execute("INSERT INTO table_scene VALUES (?, 1, 1)", (ids.odile,))
        db.execute("INSERT INTO table_homes VALUES (?, 'Old ferry', 1)", (ids.snikket,))
        db.execute("INSERT INTO table_homes VALUES (?, '', 0)", (ids.nowhere,))
    return db, path, ids


def test_an_old_campaign_is_carried_over_once_and_copied_first(tmp_path):
    db, path, ids = old_campaign(tmp_path)
    dagger = item_db.get_character_items(db, ids.tess)[0]
    with db:  # two hold the same thing
        world._link(db, item_db.get_character_inventory_container(db, ids.odile), dagger["id"], 1)
    store.ensure_tables(db)
    copies = list(path.parent.rglob("backups/**/*.db"))
    store.ensure_tables(db)
    assert len(copies) == 1 and list(path.parent.rglob("backups/**/*.db")) == copies
    scene = store.load_scene(db)
    odile, snikket, marta, wick = map(scene.by_id, (ids.odile, ids.snikket, ids.recorded, ids.nowhere))
    assert odile.visible and odile.fought and odile.place == "The inn"
    assert not snikket.here and (snikket.place, snikket.lurks) == ("Old ferry", True)
    assert not marta.here and marta.place == "The inn"  # recorded here, but nobody has seen her
    assert not wick.here and wick.place == ""
    assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='table_homes'").fetchone()
    assert db.execute("SELECT count(*) FROM object_links WHERE relation='located_at'").fetchone()[0] == 3
    assert [i["name"] for i in scene.by_id(ids.tess).items] == ["Dagger"] and not odile.items
    kept = json.loads(db.execute("SELECT value FROM metadata WHERE key='table_world'").fetchone()[0])
    assert kept == {"two_holders": ["Dagger"]}


def test_a_campaign_from_before_the_waiting_places_keeps_who_is_in_view(tmp_path):
    db, _path, ids = old_campaign(tmp_path)
    db.executescript("DROP TABLE table_homes")
    store.ensure_tables(db)
    assert store.load_scene(db).by_id(ids.odile).visible


def test_a_new_campaign_needs_no_copy(tmp_path):
    _db, path, _ids = campaign(tmp_path)
    assert not list(path.parent.rglob("backups/**/*.db"))


def test_somebody_whom_the_desk_put_here_does_not_step_into_view(tmp_path):
    db, _path, ids = campaign(tmp_path)
    store.set_home(db, ids.snikket, "")
    row = db.execute("SELECT object_id FROM characters WHERE id=?", (ids.snikket,)).fetchone()
    create_object_link(db, "located_at", row["object_id"], world.party_place(db))
    snikket = store.load_scene(db).by_id(ids.snikket)
    assert not snikket.here and snikket.place == "The inn"


def test_a_place_known_by_its_name_only_becomes_a_real_one_and_keeps_its_people(tmp_path):
    db, _path, ids = campaign(tmp_path)
    store.set_home(db, ids.snikket, "Old ferry")
    assert store.find_place(db, "Old ferry") is None and "Old ferry" not in store.load_scene(db).places
    ferry = gm_actions._new_place(db, "Old ferry", "It leaks.")
    assert store.find_place(db, "Old ferry")["object_id"] == ferry == world.spots(db)[ids.snikket].place


def test_what_is_put_down_lies_there_and_can_be_picked_up(tmp_path):
    db, _path, ids = campaign(tmp_path)
    dagger = store.load_scene(db).by_id(ids.tess).items[0]["id"]
    with db:
        world.hand(db, ids.tess, dagger, {"place": "The inn"})
    now = world.look(db, store.load_scene(db).people)
    assert [held.thing for held in now.lying("The inn")] == [dagger] and not store.load_scene(db).by_id(ids.tess).items
    with db:
        world.pick_up(db, ids.bram, "The inn", dagger)
    assert dagger in [i["id"] for i in store.load_scene(db).by_id(ids.bram).items]


def test_a_used_thing_stays_on_the_list_as_gone(tmp_path):
    db, _path, ids = campaign(tmp_path)
    dagger = store.load_scene(db).by_id(ids.tess).items[0]["id"]
    with db:
        assert world.spend(db, ids.tess, dagger) == 1 and world.spend(db, ids.tess, dagger) == 0
    row = db.execute("SELECT properties FROM objects WHERE object_id=?", (dagger,)).fetchone()
    assert store.read_sheet(row["properties"])["gone"] == "used up"


def test_whoever_left_a_place_that_nobody_recorded_stays_out_of_view(tmp_path):
    db, _path, ids = old_campaign(tmp_path)
    with db:
        db.execute("UPDATE world SET value='A nameless ford' WHERE key='location'")
        db.execute("DELETE FROM table_scene")
        db.execute("INSERT INTO table_homes VALUES (?, 'A nameless ford', 0)", (ids.odile,))
    store.ensure_tables(db)
    odile = store.load_scene(db).by_id(ids.odile)
    assert not odile.here and odile.place == "A nameless ford"


def test_carrying_over_keeps_the_place_that_was_shown(tmp_path):
    db, _path, ids = old_campaign(tmp_path)
    row = db.execute("SELECT object_id FROM characters WHERE id=?", (ids.recorded,)).fetchone()
    create_object(db, "Abbey", "abbey", "location")
    create_object_link(db, "located_at", row["object_id"], "Abbey")
    store.ensure_tables(db)
    assert store.load_scene(db).by_id(ids.recorded).place == "abbey"


def test_whoever_was_struck_as_a_companion_is_no_enemy_afterwards(tmp_path):
    db, _path, ids = campaign(tmp_path)
    with db:
        db.execute("UPDATE characters SET campaign_role='npc' WHERE id=?", (ids.odile,))
        companions.recruit(db, store.load_scene(db).by_id(ids.odile))
        store.put_attacked(db, ids.odile)
        companions.dismiss(db, store.load_scene(db).by_id(ids.odile))
    odile = store.load_scene(db).by_id(ids.odile)
    assert odile.visible and not odile.hostile


def test_a_second_link_of_the_desk_to_the_same_place_changes_nothing(tmp_path):
    db, _path, ids = campaign(tmp_path)
    row = db.execute("SELECT object_id FROM characters WHERE id=?", (ids.odile,)).fetchone()
    create_object_link(db, "located_at", row["object_id"], world.party_place(db))
    assert store.load_scene(db).by_id(ids.odile).visible


def test_a_new_place_never_writes_over_another_one(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    create_object(db, "place:school", "École", "location", "Its cellar is haunted.")
    with pytest.raises(gm_actions.Refused):
        gm_actions._new_place(db, "école")
    assert store.find_place(db, "École")["description"] == "Its cellar is haunted."


def test_the_name_of_a_thing_is_the_one_on_the_sheet(tmp_path):
    db, _path, ids = campaign(tmp_path)
    dagger = store.load_scene(db).by_id(ids.tess).items[0]["id"]
    db.execute("UPDATE objects SET name='Fang' WHERE name='Dagger' AND object_type='item'")
    db.commit()
    scene = store.load_scene(db)
    assert [i["name"] for i in scene.by_id(ids.tess).items] == ["Fang"]
    assert next(h.name for h in world.look(db, scene.people).things if h.thing == dagger) == "Fang"


def test_what_lies_here_is_shown_and_hidden_things_only_to_the_game_master(tmp_path):
    db, _path, ids = campaign(tmp_path)
    with db:
        inn = {"place": "The inn"}
        world.add(db, inn, "Brass lantern", "Dented.")
        world.add(db, inn, "Silver ring", "Thin.", "treasure", owner=ids.odile)
        world.add(db, inn, "Purse of coins", "Heavy.", "money", hidden=True, spot="SECRETSPOT in the chimney")
        world.add(db, inn, "Clay mug", count=3)
        with pytest.raises(ValueError):
            world.add(db, inn, "Wand", sort="magic wand of everything")
    scene = store.load_scene(db)
    tess = scene.by_id(ids.tess)
    assert prompts.around(scene.things) == ["Brass lantern", "Silver ring", "Clay mug (3)"]
    asked = [str(messages) for messages in (
        prompts.referee_messages(scene, tess, {"Tess"}, "I look around."), judge.judge_messages(scene, tess, "I look around."))]
    assert "SECRETSPOT" in asked[0] and "belongs to Odile" in asked[0]
    assert "Brass lantern" in asked[1] and "Purse" not in asked[1]

    def lies(name, **more):
        return prompts._lies_here(scene, name, **more)

    assert lies("lantern") == "free", "the one lantern that is here"
    assert lies("silver ring") == "held", "its owner stands beside it"
    assert lies("purse") == "held" and lies("purse", secret=False) == "", "a search has to succeed first"
    assert lies("golden crown") == ""


def test_the_thing_that_is_taken_is_the_one_on_the_list(tmp_path):
    db, _path, ids = campaign(tmp_path)
    with db:
        lantern = world.add(db, {"place": "The inn"}, "Brass lantern", "Dented.", owner=ids.odile)
        purse = world.add(db, {"place": "The inn"}, "Purse of coins", "Heavy.", "money", hidden=True)
        world.pick_up(db, ids.tess, "The inn", lantern)
        world.pick_up(db, ids.tess, "The inn", purse)
        world.hand(db, ids.tess, purse, {"place": "The inn"})
    scene = store.load_scene(db)
    assert "Brass lantern" in [item["name"] for item in scene.by_id(ids.tess).items]
    assert [(thing["name"], thing["hidden"]) for thing in scene.things] == [("Purse of coins", False)], (
        "what somebody put down lies in the open")
    owner = db.execute("SELECT to_object_id FROM object_links WHERE relation='owned_by' AND from_object_id=?", (lantern,)).fetchone()
    assert owner[0] == db.execute("SELECT object_id FROM characters WHERE id=?", (ids.odile,)).fetchone()[0], (
        "taking a thing does not make it theirs")


def test_what_the_game_master_prepared_on_the_desk_stays_out_of_sight(tmp_path):
    db, _path, ids = campaign(tmp_path)
    inn = create_object(db, "The inn", "The inn", "location")
    chest = item_db.create_unique_item_instance(db, "Zanzibar chest")
    create_object_link(db, "contains", inn, chest)
    with db:
        coin = world.add(db, {"person": ids.tess}, "Lucky coin")
        world.hand(db, ids.tess, coin, {"place": "The inn"})
    scene = store.load_scene(db)
    assert prompts.around(scene.things) == ["Lucky coin"], "only what somebody put down before their eyes"
    assert "Zanzibar chest (hidden" in str(prompts._things_for_gm(scene))


def test_a_door_is_on_the_way_and_no_place(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    inn = create_object(db, "The inn", "The inn", "location")
    mill = create_object(db, "The mill", "The mill", "location")
    create_object_link(db, "route", inn, mill)
    with db:
        world.add_door(db, mill, inn, "Oak door", "locked")
        search.refresh(db)
    scene = store.load_scene(db)
    assert scene.exits == ["The mill"] and scene.places == ["The inn", "The mill"]
    assert scene.doors == [{"id": scene.doors[0]["id"], "name": "Oak door", "to": "The mill", "state": "locked"}]
    assert world.doors_at(db, mill)[0]["to"] == "The inn"
    assert not search.find(db, "Oak door", whom=search.GM)


def takes(db, ids, thing, action, told, when="always"):
    """What the referee's words for a thing come to."""
    scene = store.load_scene(db)
    scene.told_here = [told]
    scene.lines.append({"speaker": "GM", "message": told})
    tess = scene.by_id(ids.tess)
    verdict = {"checks": [], "does": None, "dropped": [], "potion": None, "reveals": []}
    item = prompts._read_item({"item": {"thing": thing, "change": "gets", "when": when, "check": "none"}},
                              scene, tess, {"Tess"}, action, None, lambda _wish: True, verdict)
    if item is None:
        return None
    now = world.look(db, scene.people)
    outcome = {"item": {**item, "holder": tess.id, "to_id": None}, "ids": {}, "appears": [], "move_to": ""}
    changes = engine.turn_changes(now, scene.people, outcome, rules.Tally(scene.people))
    with db:
        for change in changes:
            world.change(db, change)
        world.check(now, world.look(db, store.load_scene(db).people), changes)
    return changes[0]["do"]


@pytest.mark.parametrize("called", ["bell", "silver bell", "old silver bell"])
def test_the_one_bell_stays_one_whatever_it_is_called(tmp_path, called):
    db, _path, ids = campaign(tmp_path)
    with db:
        bell = world.add(db, {"place": "The inn"}, "Silver bell", "Old.", "quest")
        world.add(db, {"place": "The inn"}, "Silver bell", "Another.", "quest", hidden=True)
    assert takes(db, ids, called, "I take the bell.", "An old silver bell lies on the counter.") == "pick up"
    assert any(held.thing == bell and held.holder == f"person {ids.tess}" for held in world.look(db, []).things), (
        "the one in the open, not the hidden one")


def test_what_somebody_holds_is_handed_over_and_not_doubled(tmp_path):
    db, _path, ids = campaign(tmp_path)
    with db:
        world.add(db, {"person": ids.odile}, "Silver bell", "Old.", "quest", hidden=True)
    assert takes(db, ids, "bell", "I ask for the bell.", "Odile rings the bell.", "success") == "hand"
    assert [held.holder for held in world.look(db, []).things if held.name == "Silver bell"] == [f"person {ids.tess}"]


def test_a_part_of_a_stack_still_belongs_to_its_owner(tmp_path):
    db, _path, ids = campaign(tmp_path)
    with db:
        mugs = world.add(db, {"place": "The inn"}, "Clay mug", count=3, owner=ids.odile)
        world.pick_up(db, ids.tess, "The inn", mugs)
    assert db.execute("SELECT COUNT(*) FROM object_links WHERE relation='owned_by'").fetchone()[0] == 2


def test_the_desk_does_not_take_things_for_ways(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    inn = create_object(db, "The inn", "The inn", "location")
    create_object_link(db, "route", inn, create_object(db, "The mill", "The mill", "location"))
    with db:
        world.add(db, {"place": "The inn"}, "Hidden bell", hidden=True)
    assert "Hidden bell" not in str(gm.build_scene_pack(db, "I look around.")["routes"])


@pytest.mark.parametrize("listed, said, meant", [
    ("Bell", "bell rope", False), ("Bell rope", "bell", False), ("Oak table", "oak table leg", False),
    ("Bell", "old silver bell", True), ("Old silver bell", "bell", True), ("Bell", "bell on the counter", True),
    ("Silver bell", "bell on the counter", True), ("Silver bell", "Bell from the counter", True),
    ("Knife with a bone handle", "knife", True), ("Flask of water", "flask of oil", False)])
def test_which_thing_is_meant(listed, said, meant):
    assert bool(prompts._meant_thing([{"name": listed}], said)) is meant


def test_what_everybody_sees_goes_before_what_is_hidden():
    things = [{"name": "Letter", "hidden": True}, {"name": "Sealed letter", "hidden": False}]
    assert prompts._meant_thing(things, "letter")["name"] == "Sealed letter"
    assert prompts._meant_thing(things[:1], "letter")["hidden"]
    things = [{"name": "Bell", "hidden": False}, {"name": "Silver bell", "hidden": True}]
    assert prompts._meant_thing(things, "silver bell")["hidden"], "but not when just that one was named"
    things = [{"name": "Letter from Odile", "hidden": False}, {"name": "Letter from Marta", "hidden": True}]
    assert prompts._meant_thing(things, "letter from Marta")["hidden"]


@pytest.mark.parametrize("called", ["sickle", "rusty sickle"])
def test_what_lies_on_the_floor_is_not_taken_out_of_a_hand(tmp_path, called):
    db, _path, ids = campaign(tmp_path)
    with db:
        world.add(db, {"person": ids.odile}, "Sickle", "", "weapon")
    assert takes(db, ids, called, "I take the rusty sickle.", "A rusty sickle lies under the bench.") == "get"


def test_a_waiting_turn_does_not_double_what_went_elsewhere(tmp_path):
    db, _path, ids = campaign(tmp_path)
    with db:
        bell = world.add(db, {"place": "The inn"}, "Silver bell", "Old.", "quest")
    outcome = {"item": {"change": "gets", "name": "Silver bell", "id": bell, "holder": ids.tess, "to_id": None},
               "ids": {}, "appears": [], "move_to": ""}

    def changes():
        people = store.load_scene(db).people
        return [c["do"] for c in engine.turn_changes(world.look(db, people), people, outcome, rules.Tally(people))]

    assert changes() == ["pick up"]
    with db:
        world.pick_up(db, ids.bram, "The inn", bell)
    assert changes() == []


def test_what_heroes_put_down_long_ago_is_still_seen(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    with db:
        rope = world.add(db, {"place": "The inn"}, "Rope")
        db.execute("UPDATE object_links SET properties=? WHERE relation='contains' AND to_object_id=?", (
            json.dumps({"quantity": 1, "attuned": False, "equipment_location": "carried"}), rope))
    assert [thing["hidden"] for thing in store.load_scene(db).things if thing["name"] == "Rope"] == [False]
