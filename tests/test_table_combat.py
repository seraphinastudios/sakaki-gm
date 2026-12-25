import json
import random
from types import SimpleNamespace

import pytest
from table_campaign import (  # noqa: F401 - no_fight is a fixture
    Dice, Script, attack, campaign, change, check, data, no_fight, table, verdict,
)

from sakaki_gm.character_db import create_character
from sakaki_gm.item_db import create_item, get_character_items, set_character_items
from sakaki_gm.table import combat, engine, prompts, rules, spells, store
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
    assert tally.apply(change_of(ids.tess, "heal")) == rules.TOO_LATE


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


def test_a_spell_without_a_slot_is_refused_and_a_cantrip_is_free(tmp_path, no_fight):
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


def test_an_area_rolls_damage_once_and_half_after_a_save(tmp_path, no_fight):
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


# --- advantage and conditions ---------------------------------------------------


def afflicted(db, person_id, *names, **more):
    with db:
        store.put_state(db, person_id, {"conditions": [{"name": name, **more} for name in names]})


def strike(db, ids, *dice, who="Tess", at="Snikket", weapon="Dagger", edge=0):
    scene = store.load_scene(db)
    run = rules.Run(scene, Dice(*dice))
    entry = run.strike(scene.by_name(who), scene.by_name(at), weapon, edge=edge)
    assert run.rng.numbers == []
    return entry


@pytest.mark.parametrize("mine, theirs, edge, wanted", [
    ("blinded", None, 0, -1), ("poisoned", None, 0, -1), ("prone", None, 0, -1),
    ("restrained", None, 0, -1), ("frightened", None, 0, -1), ("grappled", None, 0, 0),
    (None, "blinded", 0, 1), (None, "restrained", 0, 1), (None, "stunned", 0, 1),
    (None, "prone", 0, 1), (None, "poisoned", 0, 0), ("poisoned", "prone", 0, 0),
    (None, None, 1, 1), ("poisoned", None, 1, 0), (None, None, -1, -1),
])
def test_what_conditions_do_to_an_attack(tmp_path, mine, theirs, edge, wanted):
    db, _path, ids = campaign(tmp_path)
    if mine:
        afflicted(db, ids.tess, mine)
    if theirs:
        afflicted(db, ids.snikket, theirs)
    roll = strike(db, ids, *([3, 4] if wanted else [3]), edge=edge)
    assert roll.get("edge", 0) == wanted
    assert roll["d20"] == {1: 4, -1: 3, 0: 3}[wanted]


def test_the_dice_line_shows_both_dice(tmp_path):
    db, _path, ids = campaign(tmp_path)
    afflicted(db, ids.tess, "poisoned")
    line = rules.dice_line(strike(db, ids, 18, 4))
    assert line == "Tess: attack on Snikket (Dagger) \u2014 d20 4 (18 and 4, disadvantage) +5 = 9 \u2014 miss"


def test_a_hit_on_somebody_unconscious_is_critical_and_somebody_stunned_does_nothing(tmp_path):
    db, _path, ids = campaign(tmp_path)
    afflicted(db, ids.snikket, "unconscious")
    assert strike(db, ids, 10, 9, 1, 1)["critical"]
    assert strike(db, ids, who="Snikket", at="Tess", weapon="unarmed") is None


def test_poison_hinders_checks_and_restraint_hinders_dodging(tmp_path):
    db, _path, ids = campaign(tmp_path)
    afflicted(db, ids.tess, "poisoned", "restrained")
    scene = store.load_scene(db)
    run = rules.Run(scene, Dice(15, 2, 15, 2, 15))
    tess = scene.by_name("Tess")
    look = {"kind": "ability", "ability": "wis", "difficulty": "medium"}
    assert run.test(tess, look)["d20"] == 2
    assert run.save(tess, "dex", 10)["d20"] == 2
    assert run.save(tess, "wis", 10)["d20"] == 15


def test_the_helpless_cannot_dodge(tmp_path):
    db, _path, ids = campaign(tmp_path)
    afflicted(db, ids.tess, "stunned")
    scene = store.load_scene(db)
    roll = rules.Run(scene, Dice()).save(scene.by_name("Tess"), "dex", 1)
    assert roll["success"] is False


def test_blessing_and_shield(tmp_path):
    db, _path, ids = campaign(tmp_path)
    afflicted(db, ids.tess, "blessed")
    afflicted(db, ids.snikket, "shielded")
    roll = strike(db, ids, 8, 1)
    assert (roll["total"], roll["target_number"], roll["success"]) == (14, 15, False)
    assert "+1 (blessed) = 14" in rules.dice_line(roll)


@pytest.mark.parametrize("fields, inflicted", [
    ({"skill": "Athletics", "inflicts": "prone", "target": "Snikket"}, "prone"),
    ({"skill": "Intimidation", "inflicts": "frightened", "target": "Snikket"}, "frightened"),
    ({"skill": "Stealth", "inflicts": "frightened", "target": "Snikket"}, "none"),
    ({"skill": "Athletics", "inflicts": "prone", "target": "none"}, "none"),
    ({"skill": "Athletics", "inflicts": "prone", "target": "Bram"}, "none"),
    ({"skill": "Athletics", "inflicts": ["prone"], "target": "Snikket"}, "none"),
])
def test_what_a_check_can_do_to_somebody(tmp_path, fields, inflicted):
    db, _path, ids = campaign(tmp_path)
    store.set_present(db, ids.snikket)
    result = read(db, verdict(checks=[check(**fields)]), "I act.")
    assert result["checks"][0]["inflicts"] == inflicted


def test_a_shove_counts_as_the_attack(tmp_path):
    db, _path, ids = campaign(tmp_path)
    store.set_present(db, ids.snikket)
    shove = check(skill="Athletics", inflicts="prone", target="Snikket")
    assert read(db, verdict(checks=[shove], involves=["attack"]), "I shove him.")["possible"]


def test_a_spell_wears_off_and_can_be_shaken_off(tmp_path):
    db, _path, ids = campaign(tmp_path)
    store.set_present(db, ids.snikket)
    with db:
        store.put_state(db, ids.snikket, {"conditions": [
            {"name": "stunned", "save": "wis", "dc": 12, "rounds": 3, "by": ids.tess, "spell": "x"},
            {"name": "outlined", "rounds": 1, "by": ids.tess, "spell": "y"},
        ]})
    scene = store.load_scene(db)
    run = rules.Run(scene, Dice(11, 12))
    snikket = scene.by_name("Snikket")
    run.end_turn(snikket)
    assert [c["name"] for c in run.tally.conditions(snikket)] == ["stunned"]
    assert run.tally.conditions(snikket)[0]["rounds"] == 2
    assert rules.replay(scene, run.outcome).conditions(snikket) == run.tally.conditions(snikket)
    run.end_turn(snikket)
    assert not run.tally.conditions(snikket)


def test_damage_wakes_a_sleeper(tmp_path):
    db, _path, ids = campaign(tmp_path)
    afflicted(db, ids.snikket, "unconscious", breaks=True)
    tally = rules.Tally(store.load_scene(db).people)
    tally.apply(change_of(ids.snikket))
    assert not tally.effects(tally.people[ids.snikket])


def test_a_struggle_frees_and_who_is_held_does_not_leave(tmp_path):
    go = {"place": "The old mill", "when": "always", "check": "none"}
    script = Script([verdict(move=go, involves=["travel"]),
                     verdict(checks=[check(skill="Athletics")]), verdict(move=go, involves=["travel"])])
    game, db, ids, _seen = table(tmp_path, script, 15)
    store.set_condition(db, ids.tess, "grappled")
    turn = game.take_turn(ids.tess, {ids.tess}, "We go to the old mill.")
    assert turn.dice == ["Tess: is held fast and cannot leave"] and not turn.outcome["move_to"]
    game.take_turn(ids.tess, {ids.tess}, "I tear myself loose.")
    assert person(db, ids.tess).state == {}
    assert game.take_turn(ids.tess, {ids.tess}, "We go to the old mill.").outcome["move_to"]


def test_the_gm_sets_and_ends_conditions(tmp_path):
    db, _path, ids = campaign(tmp_path)
    store.set_condition(db, ids.tess, "poisoned")
    store.set_condition(db, ids.tess, "blinded")
    store.set_condition(db, ids.tess, "poisoned", False)
    assert rules.effects(person(db, ids.tess)) == ["blinded"]
    with pytest.raises(ValueError):
        store.set_condition(db, ids.tess, "cursed by Odile")


def test_restoration_cures(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([spell("Lesser Restoration", "Bram")]))
    caster(db, ids.tess, "Lesser Restoration")
    store.set_condition(db, ids.bram, "poisoned")
    game.take_turn(ids.tess, {ids.tess}, "I cast lesser restoration on Bram.")
    assert person(db, ids.bram).state == {}


def test_the_spell_check_of_odd_answers_never_crashes(tmp_path):
    db, _path, ids = campaign(tmp_path)
    caster(db, ids.tess, "Fireball, Light", level=5)
    give(db, ids.tess, ("Potion of Healing", 1))
    store.set_present(db, ids.snikket)
    scene = store.load_scene(db)
    tess = scene.by_name("Tess")
    odd = (None, True, 5, "x", [], [1], [[]], {}, {"a": []}, "Fireball", "Snikket", "prone")
    good = check(skill="Athletics", inflicts="prone", target="Snikket", edge="advantage")
    for value in odd:
        for raw in (
            verdict(spell=value), verdict(potion=value), verdict(spell={"name": value, "targets": value}),
            verdict(potion={"name": value, "drinker": value}), verdict(involves=[value]),
            verdict(checks=[{**good, "edge": value}]), verdict(checks=[{**good, "inflicts": value}]),
            verdict(checks=[{**good, "target": value}]), verdict(spell={"name": "Fireball", "targets": [value]}),
        ):
            for action in ("I act.", "I cast fireball.", "I drink my potion.", "We sleep."):
                result = prompts.read_verdict(raw, scene, tess, {"Tess"}, action)
                rules.resolve(scene, tess, result, random.Random(1))


# --- fights ---------------------------------------------------------------------


def brawl(tmp_path, verdicts, *dice, goblins=1, hp=30, **script):
    """Tess and Bram against Snikket, and more of his kind."""
    game, db, ids, seen = table(tmp_path, Script(verdicts, **script), *dice)
    change(db, ids.snikket, hp_current=hp, hp_max=30)
    store.set_present(db, ids.snikket)
    for _ in range(goblins - 1):
        other = create_character(db, "Goblin", {"ac": 10, "dex": 10, "hp_current": 5, "hp_max": 5}, "monster")
        store.set_present(db, other)
    return game, db, ids, seen


def order(db):
    fight = combat.for_state(SimpleNamespace(db=db))["fight"]
    return fight and [entry["name"] + ("*" if entry["now"] else "") for entry in fight["order"]]


def test_the_first_blow_starts_a_fight_and_enemies_act_before_the_next_player(tmp_path):
    script = [verdict(checks=[attack()],
                      reaction={"character": "Snikket", "weapon": "unarmed", "target": "Tess"})]
    # Tess misses; Bram 5, Snikket 15+2; he strikes back at one of the two and misses.
    game, db, ids, _seen = brawl(tmp_path, script, 2, 5, 15, 1, 2)
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert turn.dice[1] == "Initiative: Tess strikes first, then Snikket 17, Bram 5"
    assert turn.dice[2].startswith("Snikket: attack on Tess") and len(turn.dice) == 3
    assert order(db) == ["Tess", "Snikket", "Bram*"]
    told = game.teller.told[0]
    assert "A fight breaks out" in told and "Next to act: Bram." in told


def test_acting_out_of_turn_is_refused_before_any_model_is_asked(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 2, 15, 5)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert order(db) == ["Tess", "Bram*", "Snikket"]
    with pytest.raises(engine.TurnRefused, match="It is Bram's turn. Tess has to wait."):
        game.take_turn(ids.tess, {ids.tess, ids.bram}, "I stab him again.")
    assert len(game.teller.referee) == 1


def test_a_round_goes_round(tmp_path):
    script = [verdict(checks=[attack()]), verdict(checks=[attack("Bram", "Longsword")])]
    game, db, ids, _seen = brawl(tmp_path, script, 2, 15, 5, 2, 2, 3)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    turn = game.take_turn(ids.bram, {ids.bram}, "I swing at Snikket.")
    # He picks one of two, and strikes back at nobody in particular since both missed.
    assert [r["character"] for r in turn.outcome["rolls"]] == ["Bram", "Snikket"]
    assert store.load_scene(db).fight["round"] == 2 and order(db)[0] == "Tess*"


def test_a_refused_action_costs_no_turn(tmp_path):
    script = [verdict(checks=[attack()]), verdict(possible=False, reason="beyond ability")]
    game, db, ids, _seen = brawl(tmp_path, script, 2, 15, 5)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    game.take_turn(ids.bram, {ids.bram}, "I fly away.")
    assert order(db) == ["Tess", "Bram*", "Snikket"]


def test_an_enemy_can_start_it(tmp_path):
    reaction = {"character": "Snikket", "weapon": "unarmed", "target": "Tess"}
    game, db, ids, _seen = brawl(tmp_path, [verdict(reaction=reaction)], 2, 5, 9)
    turn = game.take_turn(ids.tess, {ids.tess}, "I walk past him.")
    assert turn.dice[1] == "Initiative: Snikket strikes first, then Bram 9, Tess 8"
    assert order(db) == ["Snikket", "Bram*", "Tess"]


def test_the_last_enemy_ends_the_fight(tmp_path):
    script = [verdict(checks=[attack()]), verdict(checks=[attack("Bram", "Longsword")])]
    game, db, ids, _seen = brawl(tmp_path, script, 2, 15, 5, 19, 4, hp=3)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    turn = game.take_turn(ids.bram, {ids.bram}, "I swing at Snikket.")
    assert turn.dice[-1] == "The fight is over"
    assert order(db) is None and db.execute("SELECT * FROM table_fight").fetchone() is None


def test_one_blow_that_ends_it_needs_no_fight(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 15, 4, hp=3)
    assert len(game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.").dice) == 1


def test_the_fallen_make_death_saves_and_nobody_waits_for_them(tmp_path):
    script = [verdict(checks=[attack()]), verdict()]
    # Tess misses, Bram 15, Snikket 7. Bram looks; Snikket fells Tess; she saves; Bram again.
    game, db, ids, _seen = brawl(tmp_path, script, 2, 15, 5, 1, 19, 4, 12)
    change(db, ids.tess, hp_current=2)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    turn = game.take_turn(ids.bram, {ids.bram}, "I look around.")
    assert [r["kind"] for r in turn.outcome["rolls"]] == ["attack", "death save"]
    assert order(db) == ["Tess", "Bram*", "Snikket"]
    state = combat.for_state(SimpleNamespace(db=db))
    assert state["effects"] == {ids.tess: ["dying"]}


def test_when_the_whole_party_falls_the_fight_ends_and_they_can_go_on(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 2, 5, 19, 19, 4, 11)
    change(db, ids.tess, hp_current=2)
    change(db, ids.bram, hp_current=0)
    with db:
        store.put_state(db, ids.bram, {"stable": True})
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert turn.dice[-1] == "The fight is over" and order(db) is None
    turn = game.take_turn(ids.tess, {ids.tess}, "I hold on.")
    assert "death saving throw" in turn.dice[0]


def test_a_stunned_player_loses_the_turn(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 2, 15, 5, 1, 2)
    afflicted(db, ids.bram, "stunned", rounds=1)
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert "Bram: no longer stunned" in turn.dice
    assert order(db) == ["Tess*", "Bram", "Snikket"]


def test_when_every_player_is_stunned_somebody_can_still_ask(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], *[2] * 60)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    for who in (ids.tess, ids.bram):
        afflicted(db, who, "stunned", rounds=5)
    assert combat.current(store.load_scene(db)) is None
    turn = game.take_turn(ids.tess, {ids.tess}, "I wait.")
    assert store.load_scene(db).fight["round"] > 2 and len(turn.dice) < 20


def test_the_gm_passes_over_somebody_who_is_away(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 2, 15, 5, 1, 2)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    turn = game.skip_turn()
    assert [r["character"] for r in turn.outcome["rolls"]] == ["Snikket"]
    assert order(db)[0] == "Tess*" and "hesitates" in game.teller.told[1]
    turn = game.skip_turn()
    assert turn.story == "Tess waits." and order(db)[1] == "Bram*"
    assert len(game.teller.told) == 2
    game.undo(), game.undo()
    assert order(db)[1] == "Bram*"


def test_the_gm_calls_it_off(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 2, 15, 5)
    with pytest.raises(engine.TurnRefused, match="no fight"):
        game.skip_turn()
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    game.end_fight()
    assert order(db) is None
    with pytest.raises(engine.ChangedSinceTurn):
        game.undo()


def test_hidden_people_never_show_in_the_order_and_never_act(tmp_path):
    game, db, ids, seen = brawl(tmp_path, [verdict(checks=[attack()]), verdict()], 2, 15, 5, 1, 2)
    lurker = create_character(db, "Grimjaw", {"dex": 20}, "monster")
    store.set_present(db, lurker, visible=False)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    game.take_turn(ids.bram, {ids.bram}, "I look around.")
    assert "Grimjaw" not in json.dumps([e for e in seen if e[0] != "gm"]) + str(order(db))
    # And whoever the GM hides in the middle of a fight is gone from it.
    store.set_present(db, lurker)
    store.set_present(db, ids.snikket, visible=False)
    assert "Snikket" not in str(order(db))


def test_a_newcomer_joins_at_the_end_of_the_round(tmp_path):
    script = [verdict(checks=[attack()]),
              verdict(appears=[{"character": "Goblin", "when": "always", "check": "none"}])]
    game, db, ids, _seen = brawl(tmp_path, script, 2, 15, 5, 1, 2, 1, 2)
    goblin = create_character(db, "Goblin", {}, "monster")
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    turn = game.take_turn(ids.bram, {ids.bram}, "I look around.")
    assert [r["character"] for r in turn.outcome["rolls"]] == ["Snikket", "Goblin"]
    assert order(db) == ["Tess*", "Bram", "Snikket", "Goblin"]
    assert goblin in store.load_scene(db).fight["order"]


def test_running_away_costs_a_blow_and_ends_it(tmp_path):
    go = verdict(move={"place": "The old mill", "when": "always", "check": "none"}, involves=["travel"])
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()]), go], 2, 15, 5, 1, 2)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    turn = game.take_turn(ids.bram, {ids.bram}, "We run to the old mill.")
    assert [r["kind"] for r in turn.outcome["rolls"]] == ["attack", "fight over"]
    assert store.load_scene(db).location == "The old mill" and order(db) is None


def test_running_up_to_somebody_is_not_leaving(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 2, 15, 5)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    raw = verdict(move={"place": "The old mill", "when": "always", "check": "none"})
    scene = store.load_scene(db)
    result = prompts.read_verdict(raw, scene, scene.by_name("Bram"), {"Bram"}, "I run at him.")
    assert result["move"] is None


@pytest.mark.parametrize("hp, ends", [(10, True), (30, False)])
def test_a_beaten_enemy_can_be_talked_into_giving_up(tmp_path, hp, ends):
    talk = check(character="Bram", skill="Intimidation", inflicts="surrender", target="Snikket")
    dice = [2, 15, 5, 20] + ([] if ends else [1, 2, 3])
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()]), verdict(checks=[talk])],
                                 *dice, hp=hp)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    game.take_turn(ids.bram, {ids.bram}, "Give up, Snikket!")
    assert (order(db) is None) is ends
    assert ("Snikket surrenders" in game.teller.told[1]) is ends
    if ends:
        assert not person(db, ids.snikket).hostile
        assert combat.for_state(SimpleNamespace(db=db))["effects"][ids.snikket] == ["surrendered"]


def test_the_party_can_give_up(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()]), verdict()], 2, 15, 5, 2)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    turn = game.take_turn(ids.bram, {ids.bram}, "I surrender!")
    # Snikket only goes for Tess now, so nothing decides between the two.
    assert turn.outcome["rolls"][1]["target"] == "Tess"
    assert person(db, ids.bram).state == {"surrendered": True}


def test_a_player_acts_only_for_the_one_whose_turn_it_is(tmp_path):
    script = [verdict(checks=[attack()]), verdict(checks=[attack()])]
    game, db, ids, _seen = brawl(tmp_path, script, 2, 15, 5)
    game.take_turn(ids.tess, {ids.tess, ids.bram}, "I stab Snikket.")
    turn = game.take_turn(ids.bram, {ids.tess, ids.bram}, "Tess stabs again.")
    assert "Bram's turn" in turn.outcome["refusal"] and order(db)[1] == "Bram*"


def test_an_ally_fights_without_a_player(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 2, 1, 20, 5, 19, 2)
    wren = create_character(db, "Wren", {"str": 14, "hp_current": 9, "hp_max": 9, "ac": 12}, "ally")
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    # Bram 1, Snikket 7, Wren 20: the ally strikes, then Snikket answers whoever hurt him.
    strikes = [(r["character"], r["target"]) for r in turn.outcome["rolls"] if r["kind"] == "attack"]
    assert strikes == [("Tess", "Snikket"), ("Wren", "Snikket"), ("Snikket", "Wren")]
    assert wren not in store.load_scene(db).fight["played"]


def test_a_waiting_fight_is_told_with_the_same_dice(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 2, 5, 15, 1, 2,
                                 stories=[NoAnswer("busy"), "Told."])
    with pytest.raises(engine.StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert order(db) is None
    game.resume()
    assert order(db) == ["Tess", "Snikket", "Bram*"]
    game.undo()
    assert order(db) is None


def test_nobody_leaves_a_fight_because_the_notes_say_so(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 2, 15, 5,
                                 notes={"event": "", "left": ["Snikket", "Odile"]})
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert person(db, ids.snikket).here and not person(db, ids.odile).here


def test_no_number_to_beat_in_a_whole_fight(tmp_path):
    game, db, ids, seen = brawl(tmp_path, [verdict(checks=[attack()])] * 30, goblins=3)
    game.rng = random.Random(5)
    change(db, ids.snikket, ac=23)
    for _ in range(25):
        now = combat.current(store.load_scene(db)) or person(db, ids.tess)
        weapon = "Dagger" if now.name == "Tess" else "Longsword"
        foe = next((p.name for p in store.load_scene(db).visible if p.hostile and not p.down), None)
        if foe is None or now.down:
            break
        game.teller.verdicts = [verdict(checks=[attack(now.name, weapon, foe)])]
        game.take_turn(now.id, {now.id}, f"I strike {foe}.")
        lines = json.dumps([e for e in seen if e[0] != "gm"])
        assert "23" not in lines.replace("= 23", "") and "target_number" not in lines
    assert db.execute("SELECT COUNT(*) FROM table_turns").fetchone()[0] > 3


# --- what the live runs found ----------------------------------------------------


@pytest.mark.parametrize("action, inflicts", [
    ("I try to knock Snikket off his feet with my shoulder.", "prone"),
    ("I shove Snikket.", "prone"), ("I grab Snikket by the collar.", "grappled"),
    ("I grab my dagger and stab Snikket.", None), ("I knock him down with my dagger.", None),
    ("I attack Snikket.", None), ("I throw sand into Snikket's eyes.", "blinded"),
])
def test_a_shove_is_a_check_even_when_the_referee_picks_a_weapon(tmp_path, action, inflicts):
    db, _path, ids = campaign(tmp_path)
    store.set_present(db, ids.snikket)
    found = read(db, verdict(checks=[attack()]), action)["checks"][0]
    assert found["inflicts"] == (inflicts or "none")
    assert found["kind"] == ("skill" if inflicts else "attack")


def test_healing_by_light_is_healing(tmp_path):
    db, _path, ids = campaign(tmp_path)
    caster(db, ids.tess, "Light, Cure Wounds")
    result = read(db, spell("Light", "Bram"), "I call on the light to heal Bram's wounds.")
    assert (result["spell"]["name"], result["spell"]["targets"]) == ("Cure Wounds", ["Bram"])
    assert read(db, spell("Light"), "I cast light and heal nobody.")["spell"]["name"] == "Light"


@pytest.mark.parametrize("action, involves, rest", [
    ("We make camp and sleep until morning.", ["travel"], "long"),
    ("We rest for an hour.", [], "short"),
    ("Let us take a breather.", ["other"], "short"),
    ("I ask Odile whether we can go to sleep here.", ["talk"], ""),
    ("I search the camp.", ["search"], ""),
])
def test_when_the_party_rests(tmp_path, action, involves, rest):
    db, _path, _ids = campaign(tmp_path)
    move = {"place": "The camp", "when": "always", "check": "none"}
    assert read(db, verdict(involves=involves, move=move), action)["rest"] == rest


def test_the_gm_buttons(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 2, 15, 5, 1, 2)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    routes, published = {}, []
    combat.register(SimpleNamespace(
        route=lambda method, path, handler, who: routes.update({(method, path, who): handler})))
    table_ = SimpleNamespace(play=lambda work: work(game), call=lambda work: work(game),
                             read=lambda work: work(db),
                             publish=lambda *event: published.append(event))
    request = SimpleNamespace(table=table_)
    assert routes[("POST", "/api/gm/fight/skip", "gm")](request) == {}
    assert order(db)[0] == "Tess*"
    assert routes[("POST", "/api/gm/fight/end", "gm")](request) == {}
    assert order(db) is None and published == [("changed", {})]
    with pytest.raises(engine.TurnRefused, match="no fight"):
        routes[("POST", "/api/gm/fight/skip", "gm")](request)


def test_the_story_is_told_who_did_not_act(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 2, 15, 5)
    lurker = create_character(db, "Grimjaw", {}, "monster")
    store.set_present(db, lurker, visible=False)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    told = game.teller.told[0]
    assert "Not acting in this part: Bram, Snikket." in told and "Grimjaw" not in told


# --- what the review found --------------------------------------------------------


def test_an_ally_with_a_player_gets_turns(tmp_path):
    game, db, ids, _seen = brawl(
        tmp_path, [verdict(checks=[attack()]), verdict(checks=[attack("Bram", "Longsword")])],
        2, 15, 5, 2, 1, 2)
    with db:
        db.execute("UPDATE characters SET campaign_role='ally' WHERE id IN (?, ?)", (ids.tess, ids.bram))
    game.played = {ids.bram}  # known from a seat
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert order(db) == ["Tess", "Bram*", "Snikket"]
    # A restart forgets nothing.
    again = engine.TurnEngine(db, tmp_path / "camp.db", game.teller, rng=game.rng)
    with pytest.raises(engine.TurnRefused, match="It is Bram's turn"):
        again.take_turn(ids.tess, {ids.tess}, "I stab him again.")
    again.take_turn(ids.bram, {ids.bram}, "I strike Snikket.")
    assert order(db)[0] == "Tess*"


@pytest.mark.parametrize("words", [
    {"skill": "Intimidation", "inflicts": "frightened"},
    {"skill": "Persuasion", "inflicts": "surrender"},
])
def test_words_do_not_make_a_bystander_an_enemy(tmp_path, words):
    game, db, ids, _seen = table(
        tmp_path, Script([verdict(involves=["talk"], checks=[check(target="Odile", **words)])]), 5)
    game.take_turn(ids.tess, {ids.tess}, "Tell me where he is!")
    assert not person(db, ids.odile).hostile and store.load_scene(db).fight is None


def test_a_shove_makes_a_bystander_an_enemy(tmp_path):
    shove = check(skill="Athletics", inflicts="prone", target="Odile")
    game, db, ids, _seen = table(tmp_path, Script([verdict(checks=[shove])]), 5, 15, 5)
    game.take_turn(ids.tess, {ids.tess}, "I shove Odile.")
    assert person(db, ids.odile).hostile and store.load_scene(db).fight


NO_POTION = {"name": "none", "drinker": "none"}


@pytest.mark.parametrize("action, involves, drunk", [
    ("I put down the flask of ale.", ["other"], False),
    ("I look down at the potion in my hand.", ["look"], False),
    ("I give Bram the potion so he can carry it.", ["other"], False),
    ("I give Bram the healing potion to keep.", ["other"], False),
    ("I ask the innkeeper how to use the potion.", ["talk"], False),
    ("I do not drink the potion yet.", ["other"], False),
    ("I won't drink the healing potion.", ["other"], False),
    ("Should I drink the potion?", ["other"], False),
    ("I drink the flask of ale.", ["other"], False),
    ("I pour the vial of acid on the lock.", ["other"], False),
    ("I give Bram the healing potion.", ["other"], True),
    ("I quickly drink the potion.", ["other"], True),
    ("Should I drink the healing potion, Bram?", ["other"], False),
    ("I give Bram the healing potion so he can carry it.", ["other"], False),
    ("Bram can't drink by himself, so I pour my healing potion into his mouth.", ["other"], True),
    ("Not knowing how to stop the bleeding, I give Bram my healing potion.", ["other"], True),
    ("I hold Bram's head and pour my healing potion into his mouth.", ["other"], True),
    ("I toss the flask of ale aside and drink my healing potion.", ["other"], True),
    ("I drink my healing potion. Is Bram all right?", ["other"], True),
    ("I down my healing potion.", ["other"], True),
    ("I down the goblin and grab his potion.", ["other"], False),
])
def test_a_potion_is_only_drunk_by_drinking(tmp_path, action, involves, drunk):
    db, _path, ids = campaign(tmp_path)
    give(db, ids.tess, ("Potion of Healing", 1))
    result = read(db, verdict(involves=involves, potion=NO_POTION), action)
    assert bool(result["potion"]) is drunk


def test_nobody_drinks_against_their_word(tmp_path):
    db, _path, ids = campaign(tmp_path)
    give(db, ids.tess, ("Potion of Healing", 1))
    raw = verdict(potion={"name": "Potion of Healing", "drinker": "Tess"})
    assert read(db, raw, "I do not drink the potion yet.")["potion"] is None
    for action in ("Bram can't drink by himself, so I pour the potion into his mouth.",
                   "Not knowing how to stop the bleeding, I give Bram my potion."):
        assert read(db, raw, action)["potion"]


@pytest.mark.parametrize("action, rest", [
    ("I wait until the guards go to sleep, then creep past.", ""),
    ("I watch the guards make camp.", ""),
    ("I sing the baby a song so it can go to sleep.", ""),
    ("We do not take a break, we push on.", ""),
    ("We won't make camp here.", ""),
    ("Make camp!", "long"),
    ("Finally we all go to sleep.", "long"),
    ("We bar the door and go to sleep.", "long"),
    ("After the battle, let's take a short rest.", "short"),
    ("I wait until dark, then make camp.", "long"),
    ("I watch the innkeeper lock up and go to bed.", ""),
    ("The party takes a long rest.", "long"),
    ("We bandage our wounds and take a short rest.", "short"),
    ("We cannot go any further so we make camp.", "long"),
    ("I'm tired, time to go to bed.", "long"),
])
def test_only_the_partys_own_rest_counts(tmp_path, action, rest):
    db, _path, _ids = campaign(tmp_path)
    assert read(db, verdict(involves=["other"]), action)["rest"] == rest


def test_waiting_for_sleeping_guards_is_no_rest_beside_them(tmp_path):
    db, _path, ids = campaign(tmp_path)
    store.set_present(db, ids.snikket)
    assert read(db, verdict(), "I wait until the guards go to sleep, then creep past.")["possible"]
    assert read(db, verdict(involves=["short rest"]), "We do not take a break.")["possible"]


def test_a_plain_blow_is_no_spell(tmp_path):
    db, _path, ids = campaign(tmp_path)
    caster(db, ids.tess, "Guiding Bolt", level=1)
    store.set_present(db, ids.snikket)
    raw = spell("Guiding Bolt", "Snikket", checks=[attack()])
    for used in ({}, {"slots": {"1": 2}}):
        with db:
            store.put_state(db, ids.tess, used)
        result = read(db, raw, "I attack Snikket.")
        assert result["possible"] and result["spell"] is None and len(result["checks"]) == 1


@pytest.mark.parametrize("action", [
    "I cast aside my fear and open the door.", "I cast a torch into the web.",
    "I cast my rope down to aid Bram.",
])
@pytest.mark.parametrize("known", ["", "Fear, Web, Aid"])
def test_everyday_words_are_no_spells(tmp_path, action, known):
    db, _path, ids = campaign(tmp_path)
    caster(db, ids.tess, known, level=5)
    result = read(db, verdict(spell={"name": "none", "targets": []}), action)
    assert result["possible"] and result["spell"] is None


@pytest.mark.parametrize("action, cast", [
    ("I cast fear.", "Fear"), ("I cast a mighty web over them.", "Web"),
    ("I speak the words and cast my spell: aid!", "Aid"),
    ("I cast at them a terrible Web!", "Web"),
])
def test_everyday_words_can_still_be_spells(tmp_path, action, cast):
    db, _path, ids = campaign(tmp_path)
    assert read(db, verdict(), action)["reason"] == rules.UNKNOWN_SPELL
    caster(db, ids.tess, "Fear, Web, Aid", level=5)
    assert read(db, verdict(), action)["spell"]["name"] == cast


@pytest.mark.parametrize("name, action", [
    ("Lesser Restoration", "I use Lesser Restoration to cure Tess of the poison."),
    ("Revivify", "I use Revivify to heal Bram."),
])
def test_a_named_spell_is_not_swapped_for_healing(tmp_path, name, action):
    db, _path, ids = campaign(tmp_path)
    caster(db, ids.tess, "Cure Wounds, Lesser Restoration, Revivify", level=5)
    assert read(db, spell(name), action)["spell"]["name"] == name


@pytest.mark.parametrize("action, yields", [
    ("We never surrender!", False), ("I never give up.", False), ("I won't surrender!", False),
    ("If I surrender, will you let Bram go?", False), ("I give up trying to pick the lock.", False),
    ("I drop my weapon and draw my dagger.", False),
    ("I surrender and raise my hands.", True), ("I surrender, please don't hit me!", True),
    ("We lay down our arms.", True), ("I quickly give up.", True),
    ("Before he can strike again, I surrender.", True), ("I surrender my sword to Snikket.", True),
    ("When Snikket raises his blade I surrender.", True), ("Before I surrender, I spit at him.", False),
    ("I give in to my anger and stab Snikket.", False), ("I yield no ground.", False),
    ("I surrender to the goblins.", True),
    ("We give in to the goblins.", True), ("I give myself up to the guards.", True),
    ("If Bram falls, I surrender.", False), ("If you let Bram go, I surrender.", False),
])
def test_who_gives_up(tmp_path, action, yields):
    db, _path, ids = campaign(tmp_path)
    store.set_present(db, ids.snikket)
    with db:
        store.put_fight(db, {"round": 1, "order": [ids.tess, ids.snikket], "now": ids.tess})
    assert read(db, verdict(), action)["yields"] is yields


def test_giving_up_ends_with_the_fight(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict()])
    fight = {"round": 1, "order": [ids.tess, ids.snikket], "now": ids.tess}
    with db:
        store.put_state(db, ids.bram, {"surrendered": True})
        store.put_fight(db, fight)
    game.end_fight()
    assert person(db, ids.bram).state == {}
    # Also when the GM takes the enemy away.
    with db:
        store.put_state(db, ids.bram, {"surrendered": True})
        store.put_fight(db, fight)
    store.set_absent(db, ids.snikket)
    game.take_turn(ids.tess, {ids.tess}, "I look around.")
    assert person(db, ids.bram).state == {}


def flight(tmp_path, *dice, hp):
    """Tess runs to the mill, where the hostile Odile waits."""
    go = verdict(move={"place": "The old mill", "when": "always", "check": "none"}, involves=["travel"])
    game, db, ids, _seen = brawl(tmp_path, [go], *dice)
    store.set_absent(db, ids.odile)
    store.set_home(db, ids.odile, "The old mill")
    change(db, ids.tess, hp_current=hp)
    change(db, ids.bram, hp_current=0)
    with db:
        db.execute("UPDATE characters SET campaign_role='enemy' WHERE id=?", (ids.odile,))
        store.put_state(db, ids.bram, {"stable": True})
        store.put_fight(db, {"round": 1, "order": [ids.tess, ids.snikket], "now": ids.tess})
    return game, db, ids, game.take_turn(ids.tess, {ids.tess}, "I run to the old mill.")


def test_a_failed_flight_meets_nobody(tmp_path):
    _game, db, ids, turn = flight(tmp_path, 20, 1, 1, hp=1)
    assert turn.outcome["move_to"] == "" and turn.outcome["appears"] == []
    assert not person(db, ids.odile).visible and "Odile" not in _game.teller.told[0]


def test_only_those_left_behind_get_a_parting_blow(tmp_path):
    _game, db, ids, turn = flight(tmp_path, 2, hp=15)
    assert [r["character"] for r in turn.outcome["rolls"] if r["kind"] == "attack"] == ["Snikket"]
    assert person(db, ids.odile).visible


def test_a_blow_at_the_dead_goblin_meets_the_living_one(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack(target="Goblin")])] * 2, 2, 2, 1,
                                 goblins=3)
    first, second = [p for p in store.load_scene(db).people if p.sheet_name == "Goblin"]
    change(db, first.id, hp_current=0)
    with db:
        store.put_fight(db, {"round": 1, "order": [ids.tess, ids.bram, second.id], "now": ids.tess})
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab the goblin.")
    assert turn.outcome["rolls"][0]["target"] == "Goblin 2"
    change(db, second.id, hp_current=0)
    scene = store.load_scene(db)
    result = prompts.read_verdict(verdict(checks=[attack(target="Goblin")]), scene,
                                  scene.by_name("Tess"), {"Tess"}, "I stab the goblin.")
    assert result["reason"] == rules.NOBODY_THERE  # which costs no turn


@pytest.mark.parametrize("action, target, kind", [
    ("I grab a chair and smash it over Snikket's head.", "Snikket", "attack"),
    ("I grab a bottle and throw it at Snikket.", "Snikket", "attack"),
    ("I throw Snikket to the ground.", "Snikket", "skill"),
    ("I throw sand at Snikket's eyes.", "Snikket", "skill"),
    ("I throw a knife at the blind goblin.", "Snikket", "attack"),
    ("I throw pepper at Snikket to blind him.", "Snikket", "skill"),
    ("I blind Snikket with my cloak.", "Snikket", "skill"),
    ("I throw myself at Snikket and tackle him to the ground.", "Snikket", "skill"),
    ("I grab Bram and drag him behind the altar.", "Bram", "skill"),
])
def test_wrestling_and_real_blows(tmp_path, action, target, kind):
    db, _path, ids = campaign(tmp_path)
    store.set_present(db, ids.snikket)
    raw = verdict(checks=[attack(weapon="unarmed", target=target)])
    assert read(db, raw, action)["checks"][0]["kind"] == kind


def test_a_turn_from_before_the_update_is_still_told(tmp_path):
    script = Script([verdict(checks=[attack()])], [NoAnswer("busy"), "Told."])
    game, db, ids, _seen = table(tmp_path, script, 15, 2, 15, 5)
    change(db, ids.snikket, hp_current=30, hp_max=30)
    store.set_present(db, ids.snikket)
    with pytest.raises(engine.StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    row = game.pending()
    old = json.loads(row["outcome"])
    old["rolls"] = [{k: v for k, v in old["rolls"][0].items() if k not in ("changes", "end", "inflicts")}]
    del old["ticks"], old["fight"], old["next"]
    with db:
        db.execute("UPDATE table_turns SET outcome=? WHERE id=?", (json.dumps(old), row["id"]))
    game.resume()
    assert person(db, ids.snikket).hp == 25


def test_the_fight_ends_when_nobody_is_left_to_play(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [], 1)
    change(db, ids.tess, hp_current=0)
    with db:
        db.execute("UPDATE characters SET campaign_role='ally' WHERE id=?", (ids.bram,))
        store.put_state(db, ids.tess, {"saves": [0, 2]})
        store.put_fight(db, {"round": 1, "order": [ids.bram, ids.tess, ids.snikket], "now": ids.bram})
    game.skip_turn()
    assert person(db, ids.tess).dead and store.load_scene(db).fight is None


def test_a_potion_does_not_help_the_dead(tmp_path):
    script = Script([verdict(potion={"name": "Potion of Healing", "drinker": "Bram"})])
    game, db, ids, _seen = table(tmp_path, script, 1, 1)
    give(db, ids.tess, ("Potion of Healing", 1))
    change(db, ids.bram, hp_current=0)
    with db:
        store.put_state(db, ids.bram, {"dead": True})
    turn = game.take_turn(ids.tess, {ids.tess}, "I give Bram the healing potion.")
    assert turn.dice[0].endswith("too late") and "feels better" not in script.told[0]


def test_concentration_ends_with_what_it_holds(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([spell("Bless", "Bram")] + [verdict()] * 12))
    caster(db, ids.tess, "Bless")
    game.take_turn(ids.tess, {ids.tess}, "I cast bless on Bram.")
    assert person(db, ids.tess).state["focus"] == "Bless"
    for _ in range(12):
        game.take_turn(ids.tess, {ids.tess}, "I look around.")
    assert "focus" not in person(db, ids.tess).state and person(db, ids.bram).state == {}


def test_a_spell_everybody_resists_needs_no_concentration(tmp_path):
    scene_db, _path, ids = campaign(tmp_path)
    caster(scene_db, ids.tess, "Hold Person")
    scene = store.load_scene(scene_db)
    run = rules.Run(scene, Dice(20))
    run.cast({"name": "Hold Person", "caster": "Tess", "slot": 2, "level": 2, "targets": ["Odile"]})
    assert "focus" not in run.tally.state[ids.tess]
    assert "focus" not in rules.replay(scene, run.outcome).state[ids.tess]


def test_what_the_story_hears_about_a_blow_with_a_condition(tmp_path):
    def told(name, hp):
        db, _path, ids = campaign(tmp_path / name.replace(" ", "") / str(hp))
        change(db, ids.odile, hp_current=hp, hp_max=99)
        caster(db, ids.tess, name)
        run = rules.Run(store.load_scene(db), Dice(*([19, 8, 8] if name == "Ray of Sickness"
                                                    else [5, 5, 5, 5, 1])))
        run.cast({"name": name, "caster": "Tess", "slot": 0, "level": 0, "targets": ["Odile"]})
        return " ".join(prompts.what_happened(run.outcome, []))

    for name in ("Ray of Sickness", "Phantasmal Killer"):
        (tmp_path / name.replace(" ", "") / "4").mkdir(parents=True)
        (tmp_path / name.replace(" ", "") / "99").mkdir(parents=True)
    assert "now is" not in told("Ray of Sickness", 4)
    assert "Odile now is poisoned." in told("Ray of Sickness", 99)
    assert "Odile now is frightened." in told("Phantasmal Killer", 99)


@pytest.mark.parametrize("sheet, slots", [
    ({"class": "Paladin", "level": 1}, {}), ({"class": "Ranger", "level": 1}, {}),
    ({"class": "Artificer", "level": 1}, {1: 2}), ({"class": "Paladin", "level": 2}, {1: 2}),
    ({"class": "Paladin 5 / Fighter 3", "level": 8}, {1: 4, 2: 2}),
    ({"class": "Wizard 5"}, {1: 4, 2: 3, 3: 2}),
    ({"class": "Wizard (3rd level)"}, {1: 4, 2: 2}), ({"class": "Wizard (5e)"}, {1: 2}),
])
def test_slots_of_half_casters(sheet, slots):
    assert spells.slots(sheet) == slots


def test_a_spell_outlives_a_deleted_caster(tmp_path):
    db, _path, ids = campaign(tmp_path)
    with db:
        store.put_state(db, ids.bram, {"conditions": [
            {"name": "blessed", "by": 999, "focus": True, "rounds": 1}]})
    tally = rules.Tally(store.load_scene(db).people)
    tally.apply({"who": ids.bram, "do": "cure", "names": ["blessed"]})
    assert tally.touched == {ids.bram} and tally.state[ids.bram]["conditions"] == []


def test_the_story_is_told_that_somebody_was_passed_over(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack()])], 2, 15, 5, 1, 2)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    game.skip_turn()
    assert "Not acting in this part: Tess, Bram." in game.teller.told[1]


def test_the_fallen_and_the_hidden_do_not_stand_and_wait(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict(checks=[attack(target="Goblin")])], 19, 4,
                                 goblins=3)
    first, second = [p for p in store.load_scene(db).people if p.sheet_name == "Goblin"]
    store.set_present(db, ids.snikket, visible=False)
    with db:
        store.put_fight(db, {"round": 1, "now": ids.tess,
                             "order": [ids.tess, ids.bram, ids.snikket, first.id, second.id]})
    game.take_turn(ids.tess, {ids.tess}, "I stab the goblin.")
    told = game.teller.told[0]
    assert "Goblin falls." in told and "Not acting in this part: Bram, Goblin 2." in told
    assert "Snikket" not in told


def test_a_corpse_is_not_its_living_namesake(tmp_path):
    db, _path, ids = campaign(tmp_path)
    for hp in (0, 5):
        guard = create_character(db, "Guard", {"hp_current": hp, "hp_max": 5}, "npc")
        store.set_present(db, guard)
    raw = verdict(checks=[attack(target="Guard")])
    result = read(db, raw, "I stab the dead guard to make sure.")
    assert result["checks"][0]["target"] == "Guard"
    result = read(db, raw, "I stab the guard.")
    assert result["dropped"][0]["refusal"] == "Guard is already down. In view: Odile, Guard 2."


@pytest.mark.parametrize("action", [
    "I hurl a bolt of fire at Snikket.", "I attack Snikket with my magic.",
])
def test_magic_in_other_words_is_still_magic(tmp_path, action):
    db, _path, ids = campaign(tmp_path)
    caster(db, ids.tess, "Fire Bolt")
    store.set_present(db, ids.snikket)
    raw = spell("Fire Bolt", "Snikket", checks=[attack()])
    assert read(db, raw, action)["spell"]["name"] == "Fire Bolt"


def test_an_ally_without_a_seat_any_more_acts_alone(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [verdict()], 2, 1, 2)
    with db:
        db.execute("UPDATE characters SET campaign_role='ally' WHERE id=?", (ids.bram,))
        store.put_fight(db, {"round": 1, "order": [ids.tess, ids.bram, ids.snikket], "now": ids.tess,
                             "played": [ids.tess, ids.bram]})
    game.played = {ids.tess}
    game.take_turn(ids.tess, {ids.tess}, "I look around.")
    assert order(db)[0] == "Tess*" and store.load_scene(db).fight["played"] == [ids.tess]


def test_small_words_of_a_spells_name_are_no_magic(tmp_path):
    db, _path, ids = campaign(tmp_path)
    caster(db, ids.tess, "Shield of Faith, Ray of Frost")
    store.set_present(db, ids.snikket)
    for name, action in (("Shield of Faith", "I swing at the head of Snikket."),
                         ("Ray of Frost", "I stab Snikket in front of the altar.")):
        assert read(db, spell(name, "Snikket", checks=[attack()]), action)["spell"] is None


def test_skip_passes_over_whom_the_page_shows(tmp_path):
    game, db, ids, _seen = brawl(tmp_path, [], 1, 2)
    with db:
        db.execute("UPDATE characters SET campaign_role='ally' WHERE id=?", (ids.bram,))
        store.put_fight(db, {"round": 1, "order": [ids.bram, ids.snikket, ids.tess], "now": ids.bram,
                             "played": [ids.tess, ids.bram]})
    game.played = {ids.tess}  # the seat has just lost Bram
    assert order(db)[0] == "Bram*"
    turn = game.skip_turn()
    assert "Bram" in turn.verdict["ruling"] and order(db) == ["Bram", "Snikket", "Tess*"]


# --- attacks without a target ---------------------------------------------------


def three(tmp_path, verdicts, *dice, goblins=3, **script):
    """A fight with Snikket and two goblins, and it is Tess's turn."""
    game, db, ids, seen = brawl(tmp_path, verdicts, *dice, goblins=goblins, **script)
    foes = [p.id for p in store.load_scene(db).visible if p.hostile]
    with db:
        store.put_fight(db, {"round": 1, "order": [ids.tess, *foes, ids.bram], "now": ids.tess})
    return game, db, ids, seen


def nobody(**changes):
    return verdict(checks=[attack(target="none")], **changes)


SAY_WHO = "Nobody was hit: say who you attack. Still standing: Snikket, Goblin, Goblin 2."


@pytest.mark.parametrize("raw, action", [
    (nobody(), "I attack."),
    (nobody(), "I attack with my dagger!"),
    (nobody(), "I attack the nearest enemy with my dagger."),
    (verdict(involves=["attack"]), "I attack again."),
    (verdict(involves=["other"]), "I attack."),
    (verdict(), "I attack."),
])
def test_an_attack_on_nobody_costs_no_turn_and_tells_no_story(tmp_path, raw, action):
    game, db, ids, seen = three(tmp_path, [raw])
    before = store._fingerprint(db)
    with pytest.raises(engine.TurnRefused) as refused:
        game.take_turn(ids.tess, {ids.tess}, action)
    assert str(refused.value) == SAY_WHO
    assert game.teller.told == [] and seen == [] and game.pending() is None
    assert store._fingerprint(db) == before and order(db)[0] == "Tess*"


def test_an_attack_on_the_fallen_says_so(tmp_path):
    game, db, ids, _seen = three(tmp_path, [verdict(checks=[attack(target="Snikket")])])
    change(db, ids.snikket, hp_current=0)
    with pytest.raises(engine.TurnRefused) as refused:
        game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert str(refused.value) == "Snikket is already down. Still standing: Goblin, Goblin 2."
    assert game.teller.told == [] and order(db)[0] == "Tess*"


def test_a_fallen_goblin_called_by_number_is_not_another_goblin(tmp_path):
    game, db, ids, _seen = three(tmp_path, [verdict(checks=[attack(target="Goblin 2")])])
    change(db, store.load_scene(db).by_name("Goblin 2").id, hp_current=0)
    with pytest.raises(engine.TurnRefused, match="^Goblin 2 is already down. Still standing: Snikket, Goblin.$"):
        game.take_turn(ids.tess, {ids.tess}, "I stab goblin 2.")


def test_an_attack_on_the_fallen_outside_a_fight(tmp_path):
    script = [verdict(checks=[attack(target="Snikket")])] * 2
    game, db, ids, _seen = brawl(tmp_path, script)
    change(db, ids.snikket, hp_current=0)
    with pytest.raises(engine.TurnRefused, match="^Snikket is already down. In view: Odile.$"):
        game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    # Somebody who means the body gets a story.
    assert game.take_turn(ids.tess, {ids.tess}, "I stab Snikket's corpse.").outcome["rolls"] == []


@pytest.mark.parametrize("raw, action", [
    (nobody(), "I attack."),
    (verdict(checks=[attack(target="Snikket")]), "I stab Snikket."),
    (verdict(checks=[attack(target="Snikket")]), "I attack whoever is behind the altar."),
])
def test_a_hidden_enemy_is_never_named(tmp_path, raw, action):
    game, db, ids, seen = three(tmp_path, [raw])
    store.set_present(db, ids.snikket, visible=False)
    with pytest.raises(engine.TurnRefused) as refused:
        game.take_turn(ids.tess, {ids.tess}, action)
    assert str(refused.value) == (
        "Nobody was hit: say who you attack. Still standing: Goblin, Goblin 2.")
    assert seen == []


def test_the_fallen_out_of_view_are_not_named_either(tmp_path):
    db, _path, ids = campaign(tmp_path)
    store.set_absent(db, ids.odile)
    store.set_present(db, ids.snikket, visible=False)
    change(db, ids.snikket, hp_current=0)
    result = read(db, verdict(checks=[attack()]), "I stab Snikket.")
    assert result["dropped"][0]["refusal"] == "Nobody was hit: there is nobody like that within reach."


@pytest.mark.parametrize("action", ["I attack!", "I attack with my dagger."])
def test_the_only_enemy_in_view_is_meant(tmp_path, action):
    game, db, ids, _seen = three(tmp_path, [nobody()], 2, 2, 1, goblins=1)
    turn = game.take_turn(ids.tess, {ids.tess}, action)
    assert turn.outcome["rolls"][0]["target"] == "Snikket"


BESIDE_THE_POINT = [
    "I stab the rope.", "I attack the goblin.", "I throw my dagger at the lamp.", "I smash the door.",
    "I attack the door again.", "I punch her.", "I break the window with my dagger.",
    "I burst through the door.", "I shout and attack.", "I kick the sword away from Snikket.",
    "I cut a strip of cloth and tie up Snikket.", "I cut the purse from Snikket.",
    "I smash the door behind Snikket.", "I attack Molly.", "I attack my ally.", "I hit the dagger.",
    "I attack with Molly.",
]


@pytest.mark.parametrize("goblins", [1, 3])
@pytest.mark.parametrize("fallen", [False, True])
@pytest.mark.parametrize("action", BESIDE_THE_POINT)
def test_only_a_plain_attack_is_decided_without_the_referee(tmp_path, action, fallen, goblins):
    _game, db, ids, _seen = three(tmp_path, [], goblins=goblins)
    if fallen:
        change(db, ids.snikket, hp_current=0)
    with pytest.raises(prompts.InvalidAnswer, match="visible target"):
        read(db, nobody(), action)
    with pytest.raises(prompts.InvalidAnswer, match="needs one of kind"):
        read(db, verdict(involves=["attack"]), action)
    result = read(db, verdict(involves=["other"]), action)
    assert result["possible"] and result["checks"] == result["dropped"] == []


@pytest.mark.parametrize("goblins", [1, 3])
@pytest.mark.parametrize("fallen", [False, True])
@pytest.mark.parametrize("name, action", [
    ("Fire Bolt", "I cast fire bolt to light the torch."),
    ("Fire Bolt", "I burn the rope with fire bolt."),
    ("Fire Bolt", "I cast fire bolt at the rope."),
    ("Fire Bolt", "I cast fire bolt at the barrel next to Snikket."),
    ("Shatter", "I cast shatter to break the window."),
])
def test_a_spell_at_a_thing_hits_nobody(tmp_path, name, action, fallen, goblins):
    _game, db, ids, _seen = three(tmp_path, [], goblins=goblins)
    change(db, ids.tess, **{"class": "Wizard", "level": 5, "spells": "Fire Bolt, Shatter"})
    if fallen:
        change(db, ids.snikket, hp_current=0)
    elif "Snikket" in action:
        pytest.skip("whoever stands and is named counts as the target")
    result = read(db, spell(name), action)
    assert result["possible"] and result["dropped"] == []
    assert (result["spell"]["name"], result["spell"]["targets"]) == (name, [])


def test_a_spell_at_the_fallen_keeps_its_slot(tmp_path):
    _game, db, ids, _seen = three(tmp_path, [])
    change(db, ids.tess, **{"class": "Wizard", "level": 5, "spells": "Hold Person"})
    change(db, ids.snikket, hp_current=0)
    result = read(db, spell("Hold Person", "Snikket"), "I cast hold person at Snikket.")
    assert (result["spell"], result["possible"]) == (None, False)
    assert result["dropped"][0]["refusal"] == (
        "Snikket is already down. Still standing: Goblin, Goblin 2.")


def test_friends_can_be_struck_and_healed(tmp_path):
    _game, db, ids, _seen = three(tmp_path, [])
    change(db, ids.tess, **{"class": "Cleric", "level": 5, "spells": "Cure Wounds"})
    for hp in (20, 0):
        change(db, ids.bram, hp_current=hp)
        result = read(db, verdict(checks=[attack(target="Bram")]), "I stab Bram.")
        assert result["checks"][0]["target"] == "Bram" and result["dropped"] == []
        result = read(db, spell("Cure Wounds", "Bram"), "I heal Bram with cure wounds.")
        assert result["spell"]["targets"] == ["Bram"] and result["dropped"] == []


def test_the_rest_of_the_action_still_happens(tmp_path):
    raw = verdict(checks=[attack(target="Snikket"), check(id="c2")], involves=["attack", "sneak"])
    game, db, ids, _seen = three(tmp_path, [raw], 15, 1, 2, 1, 2)
    change(db, ids.snikket, hp_current=0)
    before = store._fingerprint(db)
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab Snikket and hide.")
    assert [r["kind"] for r in turn.outcome["rolls"]][:2] == ["skill", "no target"]
    line = "Tess's blow at Snikket does not happen: Snikket is already down."
    assert turn.dice[1] == line and line in game.teller.told[0]
    game.undo()
    assert store._fingerprint(db) == before and order(db)[0] == "Tess*"


def test_a_dropped_blow_says_whose_it_was(tmp_path, no_fight):
    raw = verdict(checks=[
        attack(target="Odile"), attack("Bram", "Longsword", "Snikket", id="c2")])
    game, db, ids, _seen = brawl(tmp_path, [raw], 15, 1)
    change(db, ids.snikket, hp_current=0)
    turn = game.take_turn(
        ids.tess, {ids.tess, ids.bram}, "I stab Odile, and Bram strikes at Snikket.")
    assert turn.outcome["rolls"][0]["target"] == "Odile" and turn.outcome["rolls"][0]["success"]
    assert turn.dice[1] == "Bram's blow at Snikket does not happen: Snikket is already down."
    assert turn.dice[1] in game.teller.told[0] and "nobody" not in game.teller.told[0].split(
        "WHAT HAPPENED\n")[1].casefold()


def test_a_potion_is_drunk_though_the_blow_is_dropped(tmp_path):
    raw = verdict(checks=[attack()], potion={"name": "Potion of Healing", "drinker": "Tess"})
    game, db, ids, _seen = three(tmp_path, [raw], 1, 1, 1, 2, 1, 2, 1, 2)
    give(db, ids.tess, ("Potion of Healing", 1))
    change(db, ids.tess, hp_current=5)
    change(db, ids.snikket, hp_current=0)
    turn = game.take_turn(ids.tess, {ids.tess}, "I drink my potion of healing and stab Snikket.")
    assert [r["kind"] for r in turn.outcome["rolls"]][:2] == ["heal", "no target"]
    assert "Potion of Healing" not in carried(db, ids.tess)


def test_the_turn_can_be_taken_after_a_refusal_and_a_restart(tmp_path):
    script = [nobody(), verdict(checks=[attack(target="Goblin")])]
    game, db, ids, _seen = three(tmp_path, script)
    with pytest.raises(engine.TurnRefused):
        game.take_turn(ids.tess, {ids.tess}, "I attack.")
    again = engine.TurnEngine(db, game.snapshots.db_path, game.teller, rng=Dice(2, 2, 1, 2, 1, 2, 1))
    turn = again.take_turn(ids.tess, {ids.tess}, "I attack the goblin.")
    assert turn.id == 1 and turn.outcome["rolls"][0]["target"] == "Goblin"
