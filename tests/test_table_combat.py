import json

import pytest
from table_campaign import Dice, Script, attack, campaign, change, data, table, verdict

from sakaki_gm.item_db import create_item, get_character_items, set_character_items
from sakaki_gm.table import engine, prompts, rules, store
from sakaki_gm.table.teller import NoAnswer


def person(db, person_id):
    return store.load_scene(db).by_id(person_id)


def give(db, person_id, *items):
    """Adds to what they carry: ``(name, quantity)``."""
    before = [(i["archetype_id"], i["quantity"], False, "") for i in get_character_items(db, person_id)]
    new = [(create_item(db, name, ""), quantity, False, "") for name, quantity in items]
    set_character_items(db, person_id, before + new)


def carried(db, person_id):
    return {i["name"]: i["quantity"] for i in get_character_items(db, person_id)}


def change_of(who, do="damage", amount=1, **more):
    return {"who": who, "do": do, "amount": amount, **more}


# --- falling and getting up -----------------------------------------------------


def test_three_failures_kill_and_a_dead_character_stays_down(tmp_path):
    script = Script([], ["It grows dark."])
    game, db, ids, seen = table(tmp_path, script, 5, 1)
    change(db, ids.tess, hp_current=0)
    game.take_turn(ids.tess, {ids.tess}, "I stand up.")
    assert person(db, ids.tess).state == {"saves": [0, 1]}
    assert "slipping away" in script.told[0] and "unconscious, dying" in script.told[0]
    turn = game.take_turn(ids.tess, {ids.tess}, "I hold on.")
    assert turn.dice == ["Tess: death saving throw \u2014 d20 1 \u2014 two failures"]
    assert person(db, ids.tess).dead and "Tess dies." in script.told[1]
    with pytest.raises(engine.TurnRefused, match="dead"):
        game.take_turn(ids.tess, {ids.tess}, "I hold on.")
    game.undo()
    assert person(db, ids.tess).state == {"saves": [0, 1]}


def test_three_successes_are_stable_and_then_they_wake(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([]), 10, 11, 12)
    change(db, ids.tess, hp_current=0)
    for _ in range(3):
        game.take_turn(ids.tess, {ids.tess}, "I hold on.")
    assert person(db, ids.tess).state == {"stable": True}
    turn = game.take_turn(ids.tess, {ids.tess}, "I hold on.")
    assert turn.dice == ["Tess: comes to with 1 hit point"]
    assert person(db, ids.tess).hp == 1 and person(db, ids.tess).state == {}


def test_a_twenty_gets_up(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([]), 20)
    change(db, ids.tess, hp_current=0)
    game.take_turn(ids.tess, {ids.tess}, "I hold on.")
    assert data(db, ids.tess)["hp_current"] == 1


def test_the_dying_make_a_save_while_others_act(tmp_path):
    script = Script([verdict()])
    game, db, ids, _seen = table(tmp_path, script, 4)
    change(db, ids.bram, hp_current=0)
    turn = game.take_turn(ids.tess, {ids.tess}, "I look around.")
    assert [r["character"] for r in turn.outcome["rolls"]] == ["Bram"]


def test_damage_while_down_is_a_failure(tmp_path):
    db, _path, ids = campaign(tmp_path)
    change(db, ids.tess, hp_current=3)
    tally = rules.Tally(store.load_scene(db).people)
    assert tally.apply(change_of(ids.tess, amount=4)) == rules.FALLS
    assert tally.apply(change_of(ids.tess)) == rules.HURT_WHILE_DOWN
    assert tally.apply(change_of(ids.tess, critical=True)) == rules.DIES
    assert tally.apply(change_of(ids.tess)) == rules.ALREADY_DOWN
    assert tally.apply(change_of(ids.tess, "heal")) == ""


def test_a_huge_blow_kills_at_once(tmp_path):
    db, _path, ids = campaign(tmp_path)
    people = store.load_scene(db).people
    assert rules.Tally(people).apply(change_of(ids.tess, amount=29)) == rules.FALLS
    assert rules.Tally(people).apply(change_of(ids.tess, amount=30)) == rules.DIES


def test_the_gm_can_bring_somebody_back_by_hand(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([verdict()]), 1, 1)
    change(db, ids.tess, hp_current=0)
    for _ in range(2):
        game.take_turn(ids.tess, {ids.tess}, "I hold on.")
    change(db, ids.tess, hp_current=5)
    assert not person(db, ids.tess).dead
    assert game.take_turn(ids.tess, {ids.tess}, "I get up.").dice == []


def test_a_potion_wakes_a_friend_and_is_used_up(tmp_path):
    potion = {"name": "Potion of Healing", "drinker": "Bram"}
    script = Script([verdict(potion=potion), verdict(potion=potion), verdict(potion=potion)])
    game, db, ids, _seen = table(tmp_path, script, 1, 2, 4, 4)
    give(db, ids.tess, ("Potion of Healing", 2))
    change(db, ids.bram, hp_current=0)
    turn = game.take_turn(ids.tess, {ids.tess}, "I pour my potion into Bram's mouth.")
    assert turn.dice == ["Tess: Potion of Healing for Bram \u2014 5 hit points back"]
    assert data(db, ids.bram)["hp_current"] == 5 and carried(db, ids.tess)["Potion of Healing"] == 1
    assert "Bram wakes" in script.told[0]
    game.take_turn(ids.tess, {ids.tess}, "I give Bram the other potion.")
    assert "Potion of Healing" not in carried(db, ids.tess) and "Dagger" in carried(db, ids.tess)
    # The third one does not exist, whatever the referee says.
    assert game.take_turn(ids.tess, {ids.tess}, "I give Bram a potion.").dice == []
    game.undo(), game.undo(), game.undo()
    assert carried(db, ids.tess)["Potion of Healing"] == 2


def test_healing_stops_at_the_maximum(tmp_path):
    db, _path, ids = campaign(tmp_path)
    tally = rules.Tally(store.load_scene(db).people)
    tally.apply(change_of(ids.tess, "heal", 50))
    assert tally.hp[ids.tess] == 15
    # The dead of the other side stay dead.
    tally.apply(change_of(ids.snikket, amount=50))
    tally.apply(change_of(ids.snikket, "heal", 50))
    assert tally.hp[ids.snikket] == 0


@pytest.mark.parametrize("action, field, drinker", [
    ("I drink my healing potion.", None, "Tess"),
    ("I give Bram a potion to drink.", None, "Bram"),
    ("I drink a potion.", {"name": "Potion of Healing", "drinker": "none"}, "Tess"),
    ("I look at Odile.", {"name": "Potion of Healing", "drinker": "Tess"}, None),
    ("I drink an ale.", None, None),
    ("I heal Bram.", {"name": "Potion of Healing", "drinker": "Bram"}, "Bram"),
    ("I drink my potion.", 5, "Tess"),
])
def test_when_a_potion_is_used(tmp_path, action, field, drinker):
    db, _path, ids = campaign(tmp_path)
    give(db, ids.tess, ("Potion of Healing", 1))
    scene = store.load_scene(db)
    raw = verdict() if field is None else verdict(potion=field)
    read = prompts.read_verdict(raw, scene, scene.by_name("Tess"), {"Tess"}, action)
    assert (read["potion"] or {}).get("drinker") == drinker


def test_a_potion_that_is_gone_after_a_wait_does_no_harm(tmp_path):
    script = Script([verdict()], [NoAnswer("busy"), "Told."])
    game, db, ids, _seen = table(tmp_path, script, 1, 1)
    give(db, ids.tess, ("Potion of Healing", 1))
    with pytest.raises(engine.StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I drink my potion.")
    set_character_items(db, ids.tess, [])
    game.resume()
    assert game.pending() is None


def test_somebody_without_numbers_can_be_beaten(tmp_path):
    script = Script([verdict(checks=[attack()])], ["A hit."])
    game, db, ids, _seen = table(tmp_path, script, 20, 4, 4)
    with db:
        db.execute("UPDATE characters SET data='{}' WHERE id=?", (ids.snikket,))
    store.set_present(db, ids.snikket)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert (person(db, ids.snikket).hp, person(db, ids.snikket).hp_max) == (0, 9)


def test_a_campaign_from_before_an_update_gets_the_new_tables(tmp_path):
    db, path, ids = campaign(tmp_path)
    db.execute("DROP TABLE table_state")
    db.commit()
    game = engine.TurnEngine(db, path, Script([], ["Dark."]), rng=Dice(5))
    change(db, ids.tess, hp_current=0)
    game.take_turn(ids.tess, {ids.tess}, "I hold on.")
    assert person(db, ids.tess).state == {"saves": [0, 1]}


def test_the_story_of_a_fall_never_shows_secrets_of_the_sheet(tmp_path):
    script = Script([], ["Dark."])
    game, db, ids, seen = table(tmp_path, script, 5)
    change(db, ids.tess, hp_current=0)
    game.take_turn(ids.tess, {ids.tess}, "I hold on.")
    assert "Snikket" not in script.told[0] + json.dumps([e for e in seen if e[0] != "gm"])
