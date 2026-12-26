"""The list of the world: old campaigns are carried over, and things and people stay in one place."""
import json

from table_campaign import campaign

from sakaki_gm import item_db
from sakaki_gm.character_db import create_character
from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.table import gm_actions, store, world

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
