import random

import pytest
from table_campaign import Dice, attack, campaign, check, verdict

from sakaki_gm.table import prompts, rules, store


def play(tmp_path, raw, *dice, controls=("Tess",), visible=True):
    db, _path, ids = campaign(tmp_path)
    if visible:
        store.set_present(db, ids.snikket)
    scene = store.load_scene(db)
    actor = scene.by_name("Tess")
    ruling = prompts.read_verdict(raw, scene, actor, set(controls))
    if not ruling["possible"]:
        raise rules.refusal(ruling, actor.name)
    roller = Dice(*dice)
    outcome = rules.resolve(scene, actor, ruling, roller)
    assert roller.numbers == []
    return outcome, ids


def test_skill_uses_the_sheet_and_the_named_difficulty(tmp_path):
    outcome, _ = play(tmp_path, verdict(checks=[check()]), 10)
    roll = outcome["rolls"][0]
    assert (roll["bonus"], roll["total"], roll["target_number"], roll["success"]) == (5, 15, 15, True)
    line = rules.dice_line(roll)
    assert line == "Tess: Stealth — d20 10 +5 = 15 — success"


def test_attack_adds_ability_to_damage_and_reads_armor_class(tmp_path):
    outcome, ids = play(tmp_path, verdict(checks=[attack()]), 8, 4)
    roll = outcome["rolls"][0]
    assert roll["bonus"] == 5 and roll["target_number"] == 13 and roll["success"]
    assert outcome["damage"] == {str(ids.snikket): 7}
    assert roll["target_falls"] is True


def test_a_natural_one_misses(tmp_path):
    outcome, _ = play(tmp_path, verdict(checks=[attack()]), 1)
    assert not outcome["rolls"][0]["success"]


def test_a_natural_twenty_doubles_the_dice(tmp_path):
    outcome, ids = play(tmp_path, verdict(checks=[attack()]), 20, 1, 2)
    assert outcome["damage"] == {str(ids.snikket): 6}


def test_a_fallen_enemy_does_not_react(tmp_path):
    reaction = {"character": "Snikket", "weapon": "unarmed", "target": "Tess"}
    outcome, _ = play(tmp_path, verdict(checks=[attack()], reaction=reaction), 15, 4)
    assert [r["character"] for r in outcome["rolls"]] == ["Tess"]


def test_a_standing_enemy_reacts_without_a_recorded_weapon(tmp_path):
    reaction = {"character": "Snikket", "weapon": "unarmed", "target": "Tess"}
    outcome, ids = play(tmp_path, verdict(checks=[attack()], reaction=reaction), 2, 10, 3)
    miss, hit = outcome["rolls"]
    assert not miss["success"]
    assert hit["reaction"] and hit["bonus"] == 4 and hit["success"]
    assert outcome["damage"] == {str(ids.tess): 5}


def test_a_hidden_enemy_does_not_react(tmp_path):
    reaction = {"character": "Snikket", "weapon": "unarmed", "target": "Tess"}
    outcome, _ = play(tmp_path, verdict(reaction=reaction), visible=False)
    assert outcome["rolls"] == []


def test_class_decides_weapon_proficiency(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    scene = store.load_scene(db)
    sword = scene.by_name("Bram").weapons["Longsword"]
    greataxe = {"category": "martial melee"}
    assert rules.knows_weapon(scene.by_name("Bram"), "Longsword", sword)
    assert rules.knows_weapon(scene.by_name("Tess"), "Longsword", sword)
    assert not rules.knows_weapon(scene.by_name("Tess"), "Greataxe", greataxe)


def test_nobody_acts_for_someone_else(tmp_path):
    with pytest.raises(rules.TurnRefused, match="someone else"):
        play(tmp_path, verdict(checks=[attack("Bram", "Longsword")]))


def test_one_player_may_play_two_characters(tmp_path):
    outcome, _ = play(
        tmp_path, verdict(checks=[attack("Bram", "Longsword")]), 10, 1, controls=("Tess", "Bram"),
    )
    assert outcome["rolls"][0]["character"] == "Bram"


@pytest.mark.parametrize("raw, words", [
    (verdict(checks=[attack(target="Tess")]), "visible target"),
    (verdict(checks=[attack(weapon="Longsword")]), "carries: Dagger"),
    (verdict(checks=[check(skill="none")]), "name of a skill"),
    (verdict(checks=[check(character="Snikket")]), "for the party"),
    (verdict(checks=[check(), check()]), "own id"),
    (verdict(checks=[check(id=f"c{n}") for n in range(4)]), "at most 3"),
    (verdict(possible=False), "reason"),
    (verdict(possible=False, reason="missing item"), "what they do not have"),
    (verdict(checks=[attack()], involves=["sneak"]), "no check may be one"),
    (verdict(involves=["travel"]), "place they go to"),
    ({"possible": "yes"}, "possible"),
    ([], "possible"),
])
def test_broken_verdicts_say_what_is_wrong(tmp_path, raw, words):
    db, _path, ids = campaign(tmp_path)
    store.set_present(db, ids.snikket)
    scene = store.load_scene(db)
    with pytest.raises(prompts.InvalidAnswer, match=words):
        prompts.read_verdict(raw, scene, scene.by_name("Tess"), {"Tess"})


def test_small_slips_of_the_referee_cost_no_second_question(tmp_path):
    db, _path, ids = campaign(tmp_path)
    store.set_present(db, ids.snikket)
    scene = store.load_scene(db)

    def read(raw, action):
        return prompts.read_verdict(raw, scene, scene.by_name("Tess"), {"Tess"}, action)

    assert read(verdict(checks=[check(difficulty="none")]), "I hide.")["checks"][0]["difficulty"] == "medium"
    assert read(verdict(involves=["attack"]), "I look closely at the knot in the rope.")["checks"] == []
    with pytest.raises(prompts.InvalidAnswer, match="kind .attack"):
        read(verdict(involves=["attack"]), "I stab Snikket.")


def test_an_attack_on_someone_out_of_view_is_refused(tmp_path):
    with pytest.raises(rules.TurnRefused, match="Nobody was hit"):
        play(tmp_path, verdict(checks=[attack()]), visible=False)


def test_someone_who_steps_into_view_can_be_attacked(tmp_path):
    appears = [{"character": "Snikket", "when": "always", "check": "none"}]
    outcome, _ = play(tmp_path, verdict(checks=[attack()], appears=appears), 2, visible=False)
    assert outcome["rolls"][0]["target"] == "Snikket" and outcome["appears"] == ["Snikket"]


def test_a_bystander_strikes_back_only_when_attacked(tmp_path):
    reaction = {"character": "Odile", "weapon": "unarmed", "target": "Tess"}
    outcome, _ = play(tmp_path, verdict(reaction=reaction))
    assert outcome["rolls"] == []
    (tmp_path / "b").mkdir()
    outcome, _ = play(tmp_path / "b", verdict(checks=[attack(target="Odile")], reaction=reaction), 2, 3)
    assert [r["character"] for r in outcome["rolls"]] == ["Tess", "Odile"]


def test_a_carried_item_is_not_missing(tmp_path):
    with pytest.raises(prompts.InvalidAnswer, match="does carry: Dagger"):
        play(tmp_path, verdict(possible=False, reason="missing item", missing="a dagger"))


def test_odd_answers_of_any_shape_are_refused_not_crashed(tmp_path):
    db, _path, ids = campaign(tmp_path)
    store.add_fact(db, "A secret.")
    store.set_present(db, ids.snikket)
    scene = store.load_scene(db)
    tess = scene.by_name("Tess")
    condition = {"when": "always", "check": "none"}
    good = verdict(
        checks=[attack(), check(id="c2")],
        reveals=[{"fact": "F1", **condition}],
        appears=[{"character": "Snikket", **condition}],
        move={"place": "The cellar", **condition},
        reaction={"character": "Snikket", "weapon": "unarmed", "target": "Tess"},
    )

    def spoiled(value):
        """The answer again and again, each time with one odd value in it."""
        for odd in (None, True, 5, 1.5, "x", [], [1], [[]], {}, {"a": []}):
            yield odd
        if isinstance(value, dict):
            for key in value:
                for odd in spoiled(value[key]):
                    yield {**value, key: odd}
        if isinstance(value, list):
            for index in range(len(value)):
                for odd in spoiled(value[index]):
                    yield [*value[:index], odd, *value[index + 1:]]

    refused = 0
    for base in (good, {**good, "possible": False, "reason": "missing item", "missing": "rope"}):
        assert prompts.read_verdict(base, scene, tess, {"Tess"}, "I go to the cellar.")
        for raw in spoiled(base):
            try:
                result = prompts.read_verdict(raw, scene, tess, {"Tess"}, "I go to the cellar.")
            except prompts.InvalidAnswer:
                refused += 1
            else:
                rules.resolve(scene, tess, result, random.Random(1))
    assert refused > 50


def test_only_a_few_facts_at_once_and_hard_ones_need_a_roll(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    for number in range(20):
        store.add_fact(db, f"Secret {number}.", needs_roll=number == 0)
    scene = store.load_scene(db)
    reveals = [{"fact": f"F{n}", "when": "always", "check": "none"} for n in range(1, 21)]
    result = prompts.read_verdict(verdict(reveals=reveals), scene, scene.by_name("Tess"), {"Tess"})
    assert [r["fact"] for r in result["reveals"]] == ["F2", "F3", "F4"]


@pytest.mark.parametrize("missing, carried", [
    ("a dagger", True), ("Dagger", True), ("dagger of fireballs", False), ("rope", False),
])
def test_what_counts_as_missing(tmp_path, missing, carried):
    raw = verdict(possible=False, reason="missing item", missing=missing)
    if carried:
        with pytest.raises(prompts.InvalidAnswer, match="does carry"):
            play(tmp_path, raw)
    else:
        with pytest.raises(rules.TurnRefused, match="does not have"):
            play(tmp_path, raw)


@pytest.mark.parametrize("damage, dealt", [("1 piercing", 4), ("special", 0)])
def test_weapons_without_dice(tmp_path, damage, dealt):
    db, _path, ids = campaign(tmp_path)
    store.set_present(db, ids.snikket)
    scene = store.load_scene(db)
    tess = scene.by_name("Tess")
    tess.weapons["Dagger"]["damage"] = damage
    result = prompts.read_verdict(verdict(checks=[attack()]), scene, tess, {"Tess"})
    outcome = rules.resolve(scene, tess, result, Dice(15))
    assert sum(outcome["damage"].values()) == dealt
    assert ("does no harm" in " ".join(prompts.what_happened(outcome, []))) is (dealt == 0)


def test_two_classes_know_the_weapons_of_both(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    bram = store.load_scene(db).by_name("Bram")
    bram.data["class"] = "Fighter 1 / Bard 4"
    assert rules.knows_weapon(bram, "Halberd", {"category": "martial melee"})
    assert rules._class(bram)[1] == ("str", "con")


def test_unreadable_hit_points_mean_unhurt_not_immortal():
    assert store.hit_points({"hp_current": None, "hp_max": 5}) == 5
    assert store.hit_points({"hp": "7"}) == 7
    assert store.hit_points({}) is None


def test_nobody_strikes_someone_who_is_already_down(tmp_path):
    db, _path, ids = campaign(tmp_path)
    store.set_present(db, ids.snikket)
    scene = store.load_scene(db)
    scene.by_name("Bram").data["hp_current"] = 0
    raw = verdict(reaction={"character": "Snikket", "weapon": "unarmed", "target": "Bram"})
    assert prompts.read_verdict(raw, scene, scene.by_name("Tess"), {"Tess"})["reaction"] is None


def test_fleeing_leaves_the_attacked_behind(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    scene = store.load_scene(db)
    scene.told_here = ["Snikket watches you."]
    move = {"place": "The old mill", "when": "always", "check": "none"}
    tess = scene.by_name("Tess")
    result = prompts.read_verdict(
        verdict(checks=[attack()], move=move), scene, tess, {"Tess"}, "I stab him and run to the old mill.",
    )
    outcome = rules.resolve(scene, tess, result, Dice(2))
    assert outcome["appears"] == []
    lines = prompts.what_happened(outcome, [])
    assert "attacks" in lines[0] and "goes to" in lines[1]


@pytest.mark.parametrize("skill, involves, when, linked, arrives", [
    ("Perception", ["travel", "look"], "success", "none", True),
    ("Perception", ["travel", "look"], "success", "c1", True),
    ("Perception", ["travel", "search"], "success", "c1", False),
    ("Stealth", ["travel", "sneak"], "success", "c1", False),
    ("Stealth", ["travel", "sneak"], "success", "none", False),
    ("Stealth", ["sneak"], "failure", "c1", True),
    (None, ["travel"], "success", "none", True),
    ("both", ["travel", "sneak"], "success", "c2", False),
])
def test_a_failed_roll_stops_a_move_only_when_it_stands_in_the_way(
    tmp_path, skill, involves, when, linked, arrives,
):
    db, _path, _ids = campaign(tmp_path)
    scene = store.load_scene(db)
    tess = scene.by_name("Tess")
    raw = verdict(
        checks={None: [], "both": [check(), check(id="c2", skill="Perception")]}.get(
            skill, [check(skill=skill)]), involves=involves,
        move={"place": "The old mill", "when": when, "check": linked},
    )
    result = prompts.read_verdict(raw, scene, tess, {"Tess"}, "We go to the old mill.")
    outcome = rules.resolve(scene, tess, result, Dice(*([2, 20] if skill == "both" else [2] if skill else [])))
    assert bool(outcome["move_to"]) is arrives
