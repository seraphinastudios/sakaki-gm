import json
import random

import pytest
from table_campaign import Dice, Script, attack, campaign, change, data, table, verdict

from sakaki_gm.item_db import create_item, get_character_items, set_character_items
from sakaki_gm.table import engine, prompts, rules, spells, store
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


# --- spells, slots and rests ----------------------------------------------------


def caster(db, person_id, names, **more):
    change(db, person_id, **{"class": "Cleric", "level": 3, "wis": 16, "spells": names, **more})


def spell(name, *targets, **more):
    return verdict(spell={"name": name, "targets": list(targets)}, **more)


def read(db, raw, action, controls=("Tess",)):
    scene = store.load_scene(db)
    return prompts.read_verdict(raw, scene, scene.by_name("Tess"), set(controls), action)


def test_healing_uses_a_slot_and_wakes(tmp_path):
    script = Script([spell("Cure Wounds", "Bram")])
    game, db, ids, _seen = table(tmp_path, script, 5)
    caster(db, ids.tess, "Cure Wounds, Sacred Flame")
    change(db, ids.bram, hp_current=0)
    turn = game.take_turn(ids.tess, {ids.tess}, "I cast cure wounds on Bram.")
    assert turn.dice == ["Tess: casts Cure Wounds (level 1 slot)",
                         "Tess: Cure Wounds for Bram \u2014 8 hit points back"]
    assert person(db, ids.bram).hp == 8 and "Bram wakes" in script.told[0]
    tess = person(db, ids.tess)
    assert spells.slots_left(tess.data, tess.state) == {1: 3, 2: 2}
    game.undo()
    assert person(db, ids.tess).state == {}


def test_a_spell_without_a_slot_is_refused_and_a_cantrip_is_free(tmp_path):
    script = Script([spell("Cure Wounds", "Tess"), spell("Sacred Flame", "Snikket")])
    game, db, ids, _seen = table(tmp_path, script, 4, 10)
    caster(db, ids.tess, "Cure Wounds, Sacred Flame", level=1)
    store.set_present(db, ids.snikket)
    with db:
        store.put_state(db, ids.tess, {"slots": {"1": 2}})
    turn = game.take_turn(ids.tess, {ids.tess}, "I cast cure wounds.")
    assert "too drained" in turn.outcome["refusal"]
    turn = game.take_turn(ids.tess, {ids.tess}, "I cast sacred flame at Snikket.")
    assert turn.dice[1] == ("Snikket: DEX saving throw against Sacred Flame \u2014 "
                            "d20 10 +2 = 12 \u2014 failure, 4 radiant damage")
    assert person(db, ids.snikket).hp == 3 and person(db, ids.tess).state == {"slots": {"1": 2}}


def test_an_unknown_spell_is_refused(tmp_path):
    db, _path, ids = campaign(tmp_path)
    for raw in (verdict(), verdict(involves=["attack"]), verdict(spell={"name": "another spell"})):
        assert read(db, raw, "I cast fireball at Odile.")["reason"] == rules.UNKNOWN_SPELL
    caster(db, ids.tess, "Light")
    assert read(db, verdict(), "I cast a doom spell.")["reason"] == rules.UNKNOWN_SPELL
    give(db, ids.tess, ("Scroll of Fireball", 1))
    assert read(db, verdict(), "I cast fireball from my scroll.")["possible"]


@pytest.mark.parametrize("action, raw, cast", [
    ("I ask Odile who cast the sleep spell.", verdict(involves=["talk"]), None),
    ("I shield my eyes from the light.", verdict(), None),
    ("I cast my line into the river.", verdict(), None),
    ("I cast light on my dagger.", verdict(), "Light"),
    ("I throw a ray of holy fire at Snikket.", spell("Sacred Flame", "Snikket"), "Sacred Flame"),
    ("I stab Snikket with my dagger.", spell("Sacred Flame", "Snikket", checks=[attack()]), None),
    ("I use guiding bolt on Snikket.", verdict(involves=["attack"]), "Guiding Bolt"),
    ("I cast light.", {**verdict(), "spell": [5]}, "Light"),
])
def test_when_a_spell_is_cast(tmp_path, action, raw, cast):
    db, _path, ids = campaign(tmp_path)
    caster(db, ids.tess, "Light, Sacred Flame, Guiding Bolt, Shield")
    store.set_present(db, ids.snikket)
    result = read(db, raw, action)
    assert result["possible"] and (result["spell"] or {}).get("name") == cast
    if cast:
        assert not any(c["kind"] == "attack" for c in result["checks"])


def test_a_known_spell_is_not_impossible(tmp_path):
    db, _path, ids = campaign(tmp_path)
    caster(db, ids.tess, "Light")
    with pytest.raises(prompts.InvalidAnswer, match="can cast Light"):
        read(db, verdict(possible=False, reason="beyond ability"), "I cast light.")


def test_targets_come_from_the_referee_then_the_action_then_the_scene(tmp_path):
    db, _path, ids = campaign(tmp_path)
    caster(db, ids.tess, "Fireball, Cure Wounds, Fire Bolt", level=5)
    store.set_present(db, ids.snikket)

    def targets(raw, action):
        return read(db, raw, action)["spell"]["targets"]

    assert targets(spell("Fireball", "Snikket", "Tess", "Bram"), "I cast fireball.") == ["Snikket"]
    assert targets(spell("Fireball", "Snikket", "Bram"), "I cast fireball at Bram.") == ["Snikket", "Bram"]
    assert targets(verdict(), "I cast fire bolt at Odile.") == ["Odile"]
    assert targets(verdict(), "I cast fire bolt.") == ["Snikket"]
    assert targets(spell("Fire Bolt"), "I cast fire bolt at the rope.") == []
    assert targets(verdict(), "I cast cure wounds.") == ["Tess"]


def test_an_area_rolls_damage_once_and_half_after_a_save(tmp_path):
    script = Script([spell("Burning Hands", "Snikket", "Odile")])
    game, db, ids, _seen = table(tmp_path, script, 1, 1, 1, 20, 1)
    caster(db, ids.tess, "Burning Hands")
    store.set_present(db, ids.snikket)
    turn = game.take_turn(ids.tess, {ids.tess}, "I cast burning hands.")
    assert turn.outcome["damage"] == {str(ids.snikket): 1, str(ids.odile): 3}
    assert "8 + " not in " ".join(turn.dice) and "13" not in " ".join(turn.dice)


def test_a_new_concentration_ends_the_old_one(tmp_path):
    script = Script([spell("Bless", "Bram", "Tess"), spell("Shield of Faith", "Bram")])
    game, db, ids, _seen = table(tmp_path, script)
    caster(db, ids.tess, "Bless, Shield of Faith")
    game.take_turn(ids.tess, {ids.tess}, "I cast bless.")
    assert person(db, ids.tess).state["focus"] == "Bless"
    assert [c["name"] for c in person(db, ids.bram).state["conditions"]] == ["blessed"]
    game.take_turn(ids.tess, {ids.tess}, "I cast shield of faith on Bram.")
    assert [c["name"] for c in person(db, ids.bram).state["conditions"]] == ["shielded"]
    assert "conditions" not in person(db, ids.tess).state


def test_damage_can_break_concentration(tmp_path):
    db, _path, ids = campaign(tmp_path)
    scene = store.load_scene(db)
    tess, bram = scene.by_id(ids.tess), scene.by_id(ids.bram)
    tess.state = {"focus": "Bless"}
    bram.state = {"conditions": [{"name": "blessed", "by": ids.tess, "focus": True}]}
    run = rules.Run(scene, Dice(10, 9))
    snikket = scene.by_name("Snikket")
    run.harm(snikket, "attack", tess, 5, "", weapon="unarmed", bonus=0, d20=1, total=1, critical=False)
    assert run.tally.conditions(bram)
    run.harm(snikket, "attack", tess, 5, "", weapon="unarmed", bonus=0, d20=1, total=1, critical=False)
    assert not run.tally.conditions(bram) and "focus" not in run.tally.state[ids.tess]


def test_rests(tmp_path):
    script = Script([verdict(involves=["short rest"]), verdict(involves=["long rest"])])
    game, db, ids, _seen = table(tmp_path, script, 5, 6)
    caster(db, ids.tess, "Light", hp_current=1)
    with db:
        store.put_state(db, ids.tess, {"slots": {"1": 1}})
    turn = game.take_turn(ids.tess, {ids.tess}, "We take a short rest.")
    assert turn.dice[0] == "Tess: short rest \u2014 2 hit dice, 11 hit points back"
    assert person(db, ids.tess).state == {"slots": {"1": 1}, "dice": 2}
    game.take_turn(ids.tess, {ids.tess}, "We make camp for the night.")
    assert person(db, ids.tess).hp == 15 and person(db, ids.tess).state == {"dice": 1}


def test_nobody_rests_beside_an_enemy_or_by_talking(tmp_path):
    db, _path, ids = campaign(tmp_path)
    assert read(db, verdict(involves=["short rest"]), "I sit down and tell Bram a joke.")["rest"] == ""
    assert read(db, verdict(), "Can we take a long rest here?")["rest"] == ""
    store.set_present(db, ids.snikket)
    assert read(db, verdict(involves=["long rest"]), "We sleep.")["reason"] == rules.NO_REST


@pytest.mark.parametrize("sheet, slots", [
    ({"class": "Wizard", "level": 5}, {1: 4, 2: 3, 3: 2}),
    ({"class": "Paladin", "level": 5}, {1: 4, 2: 2}),
    ({"class": "Warlock", "level": 5}, {3: 2}),
    ({"class": "Fighter 1 / Wizard 4", "level": 5}, {1: 4, 2: 3}),
    ({"class": "Rogue", "level": 3}, {}),
    ({"class": "Rogue", "subclass": "Arcane Trickster", "level": 3}, {1: 2}),
    ({"class": "Marsh Witch", "level": "2nd"}, {1: 3}),
    ({}, {1: 2}),
])
def test_slots_by_class_and_level(sheet, slots):
    assert spells.slots(sheet) == slots


def test_every_spell_can_be_cast(tmp_path):
    db, _path, ids = campaign(tmp_path)
    caster(db, ids.tess, ", ".join(spells.SPELLS), level=20)
    store.set_present(db, ids.snikket)
    for name, spell_facts in spells.SPELLS.items():
        scene = store.load_scene(db)
        scene.by_name("Bram").data["hp_current"] = 3
        raw = verdict(spell={"name": name, "targets": ["Snikket", "Bram"]})
        read_ = prompts.read_verdict(raw, scene, scene.by_name("Tess"), {"Tess"}, f"I cast {name}.")
        assert read_["spell"]["name"] == name
        outcome = rules.resolve(scene, scene.by_name("Tess"), read_, random.Random(3))
        json.dumps(outcome)
        assert all(map(rules.dice_line, outcome["rolls"])) and prompts.what_happened(outcome, [])
        assert spell_facts["how"] in ("raise",) or len(outcome["rolls"]) > 1
