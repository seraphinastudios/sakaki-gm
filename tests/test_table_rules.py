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
    outcome, _ = play(tmp_path, verdict(checks=[attack("Bram", "Longsword")]))
    assert outcome["possible"] is False
    assert outcome["rolls"] == []
    assert "someone else" in outcome["refusal"]


def test_one_player_may_play_two_characters(tmp_path):
    outcome, _ = play(
        tmp_path, verdict(checks=[attack("Bram", "Longsword")]), 10, 1, controls=("Tess", "Bram"),
    )
    assert outcome["rolls"][0]["character"] == "Bram"


@pytest.mark.parametrize("raw, words", [
    (verdict(checks=[attack(target="none")]), "visible target"),
    (verdict(checks=[attack(weapon="Longsword")]), "carries: Dagger"),
    (verdict(checks=[check(skill="none")]), "name of a skill"),
    (verdict(checks=[check(difficulty="none")]), "difficulty"),
    (verdict(checks=[check(character="Snikket")]), "for the party"),
    (verdict(checks=[check(), check()]), "own id"),
    (verdict(checks=[check(id=f"c{n}") for n in range(4)]), "at most 3"),
    (verdict(possible=False), "reason"),
    (verdict(possible=False, reason="missing item"), "what they do not have"),
    (verdict(involves=["attack"]), "kind .attack"),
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


def test_an_attack_on_someone_out_of_view_is_refused(tmp_path):
    outcome, _ = play(tmp_path, verdict(checks=[attack()]), visible=False)
    assert outcome["refusal"] == "Tess finds nobody like that within reach."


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
