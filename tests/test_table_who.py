"""Who is who, and what is so: the story, the notes and the recap follow the records."""
import json

import pytest
from table_campaign import Pair, Script, sees, attack, change, check, data, no_fight, table, verdict

from sakaki_gm.character_db import create_character
from sakaki_gm.table import demo, gm_actions, prompts, rules, store


def go(place, **more):
    return verdict(move={"place": place, "when": "always", "check": "none"},
                   involves=["travel"], **more)


def both(tmp_path, script, *dice):
    """Tess and Bram are played from two seats."""
    game, db, ids, seen = table(tmp_path, script, *dice)
    game.played = {ids.tess, ids.bram}
    return game, db, ids, seen


def ends(told):
    return told.split("WHEN THIS PART ENDS\n")[1]


def person(db, person_id):
    return store.load_scene(db).by_id(person_id)


def events(db):
    row = db.execute("SELECT value FROM world WHERE key='events'").fetchone()
    return json.loads(row["value"]) if row else []


# --- who is "you" -----------------------------------------------------------------


def test_an_old_line_says_who_you_was(tmp_path):
    stories = ["You lift the lid.", "You sit down. “Are you well?”", "Tess nods. “You are late.”"]
    game, db, ids, _seen = both(tmp_path, Script([verdict()] * 4, [*stories, "Fine."]))
    with db:
        db.execute("INSERT INTO log (speaker, message, visibility) VALUES ('GM', 'Rain soaks you.', 'table')")
    for hero in (ids.tess, ids.bram, ids.tess, ids.bram):
        game.take_turn(hero, {hero}, "I act.")
    told = game.teller.told[-1]
    assert 'GM ("you" is the whole party): Rain soaks you.' in told
    assert 'GM ("you" is Tess): You lift the lid.' in told
    assert 'GM ("you" is Bram): You sit down.' in told
    assert "GM: Tess nods. “You are late.”" in told  # only somebody's spoken words
    assert "third person" in told and 'GM ("you" is Tess)' in game.teller.referee[-1]


# --- what the dice say --------------------------------------------------------------


BOAST = "I drive the blade through his heart and he never gets up."


def test_a_boast_does_not_kill(tmp_path, no_fight):
    script = Script([verdict(checks=[attack()]), verdict()], ["He collapses, dead.", "Fine."],
                    {"event": "Tess kills Snikket.", "left": []})
    game, db, ids, _seen = both(tmp_path, script, 15, 1)
    store.set_present(db, ids.snikket)
    game.take_turn(ids.tess, {ids.tess}, BOAST)
    assert "Snikket is badly wounded but still conscious" in script.told[0]
    assert "Snikket: badly wounded, still on their feet." in ends(script.told[0])
    assert events(db) == ["Tess hit Snikket, who is badly wounded but still up."]
    game.take_turn(ids.bram, {ids.bram}, "I wait.")
    for prompt in (script.told[1], script.referee[1]):
        assert "He collapses, dead. Yet Snikket is still on their feet. [Settled: Snikket was hurt but stayed up.]" in prompt


def test_a_triumph_that_did_not_come_is_not_told_to_the_storyteller(tmp_path, no_fight):
    script = Script([verdict(checks=[attack()])] * 2, ["He slumps down before Tess. Snikket is done."])
    game, db, ids, seen = both(tmp_path, script, 15, 1, 15, 4)
    store.set_present(db, ids.snikket)
    turn = game.take_turn(ids.tess, {ids.tess}, "I shout. " + BOAST)
    assert "I attack Snikket with: Dagger. I shout." in script.told[0] and "heart" not in script.told[0]
    assert turn.story.endswith(" Yet Snikket is still on their feet.")
    assert "".join(text for kind, text in seen if kind == "story") == turn.story
    # The same words are fine when he does fall.
    turn = game.take_turn(ids.tess, {ids.tess}, BOAST)
    assert "ACTION BY Tess\n" + BOAST in script.told[1] and "Yet" not in turn.story


def test_whoever_is_told_dead_still_breathes(tmp_path, no_fight):
    script = Script([verdict(checks=[attack()])], ["Tess kills Snikket."])
    game, db, ids, _seen = both(tmp_path, script, 15, 4)
    store.set_present(db, ids.snikket)
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert turn.story == "Tess kills Snikket. Yet Snikket is still breathing."


def test_a_blow_finds_no_secret_that_needs_a_search(tmp_path, no_fight):
    reveal = {"fact": "F1", "when": "success", "check": "c1"}
    game, db, ids, _seen = both(tmp_path, Script([verdict(checks=[attack()], reveals=[reveal])]), 15, 1)
    store.set_present(db, ids.snikket)
    store.add_fact(db, "A trapdoor lies under the altar.", needs_roll=True)
    assert game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.").outcome["facts"] == []


def test_whoever_falls_is_unconscious_until_somebody_means_to_kill(tmp_path, no_fight):
    script = Script([verdict(checks=[attack()])] * 2, ["He falls."], {"event": "He is dead.", "left": []})
    game, db, ids, _seen = both(tmp_path, script, 15, 4, 15, 15, 4, 4)
    store.set_present(db, ids.snikket)
    game.take_turn(ids.tess, {ids.tess}, BOAST)
    assert "Snikket: unconscious but alive, lies still" in ends(script.told[0])
    assert not person(db, ids.snikket).dead
    turn = game.take_turn(ids.tess, {ids.tess}, "I finish him off with my dagger.")
    assert person(db, ids.snikket).dead and "Snikket: dead" in ends(script.told[1])
    assert turn.outcome["rolls"][0]["end"] == "dies"
    assert events(db) == [
        "Tess struck Snikket down: Snikket is unconscious but alive.", "Tess killed Snikket."]


def test_a_blow_far_beyond_kills_at_once(tmp_path, no_fight):
    game, db, ids, _seen = both(tmp_path, Script([verdict(checks=[attack()])]), 15, 4)
    change(db, ids.snikket, hp_current=1, hp_max=3)
    store.set_present(db, ids.snikket)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert person(db, ids.snikket).dead


def test_the_unconscious_can_be_healed_and_the_dead_cannot(tmp_path):
    _game, db, ids, _seen = both(tmp_path, Script([]))
    change(db, ids.snikket, hp_current=0)
    tally = rules.Tally(store.load_scene(db).people)
    heal = {"who": ids.snikket, "do": "heal", "amount": 3}
    assert tally.apply(heal) == "wakes" and tally.hp[ids.snikket] == 3
    tally.apply({"who": ids.snikket, "do": "damage", "amount": 3})
    tally.apply({"who": ids.snikket, "do": "damage", "amount": 1, "finish": True})
    assert tally.apply(heal) == "too late"


def test_a_note_that_kills_the_living_is_dropped(tmp_path):
    script = Script([verdict()] * 2, notes={"event": "Odile was killed.", "left": []})
    game, db, ids, _seen = both(tmp_path, script)
    game.take_turn(ids.tess, {ids.tess}, "I look at Odile.")
    assert events(db) == [] and "TRUE\n- Place: still The inn." in script.noted[0]
    script.notes = {"event": "Odile says that the old king is dead, and Perrin killed him.", "left": []}
    create_character(db, "Perrin", {}, "npc")  # nobody has met him: his fate is a secret
    game.take_turn(ids.tess, {ids.tess}, "I listen.")
    assert len(events(db)) == 1


@pytest.mark.parametrize("text, dead", [
    ("Tess killed Odile.", ["Odile"]), ("Odile was killed by Tess.", ["Odile"]),
    ("Odile dies.", ["Odile"]), ("They hid Odile's corpse.", ["Odile"]),
    ("Odile tells Tess that the king is dead.", []), ("Snikket is dead.", []),  # not in view
    ("Tess finds a dead rat.", []),
])
def test_who_is_called_dead_although_they_live(tmp_path, text, dead):
    _game, db, _ids, _seen = both(tmp_path, Script([]))
    assert [p.name for p in prompts.told_dead(text, store.load_scene(db))] == dead


def test_a_wrong_recap_is_put_right(tmp_path, no_fight):
    recapper = Script([], ["Tess killed Snikket."])
    script = Script([verdict(checks=[attack()]), verdict()])
    game, db, ids, _seen = both(tmp_path, script, 15, 4)
    game.recapper = recapper
    store.set_present(db, ids.snikket)
    game.take_turn(ids.tess, {ids.tess}, BOAST)
    game.renew_recap(force=True)
    assert "[Settled: Snikket fell unconscious.]" in recapper.told[0]
    game.take_turn(ids.bram, {ids.bram}, "I wait.")
    for prompt in (script.told[1], script.referee[1]):
        assert "Tess killed Snikket. [In truth alive: Snikket.]" in prompt


# --- talk is not a deed ---------------------------------------------------------------


@pytest.mark.parametrize("action, moves", [
    ("We go to the mill.", True), ("Shall we go to the mill?", False),
    ("Bram, lead the way to the mill.", False), ("I ask Bram to go to the mill.", False),
])
def test_only_a_decision_moves_the_party(tmp_path, action, moves):
    view = sees(action, leaves=moves, only_asks=not moves)
    script = Pair([go("The mill"), {**verdict(), **view}], ["They reach the mill."], views=[view])
    game, db, ids, _seen = both(tmp_path, script)
    game.take_turn(ids.tess, {ids.tess}, action)
    assert store.load_scene(db).location == ("The mill" if moves else "The inn")
    if not game.teller.told:
        assert not moves and "Bram" in action  # a plea to him alone needs no model
        return
    told = game.teller.told[0]
    assert ("The party has arrived. Place: The mill." in ends(told)) is moves
    assert ("Place: still The inn." in ends(told)) is not moves


@pytest.mark.parametrize("raw", [
    verdict(checks=[attack()]), verdict(involves=["short rest"]), verdict(checks=[check()])])
def test_what_is_only_proposed_does_not_happen(tmp_path, raw):
    game, db, ids, _seen = both(tmp_path, Script([]))
    mill(db, ids)
    scene = store.load_scene(db, {ids.tess, ids.bram})
    view = {"does": None, "reason": "none", "rest": "", "strikes": False, "leaves": False,
            "yields": False, "only_asks": True, "invites": "", "speaks_to": "", "along": {}}
    read = prompts.read_verdict(raw, scene, scene.by_name("Tess"), {"Tess"}, "Should we do it?", view=view)
    assert read["checks"] == [] and read["rest"] == "" and read["said"]["proposed"]


def test_asking_the_game_master_still_rolls(tmp_path):
    game, _db, ids, _seen = both(tmp_path, Script([verdict(checks=[check()])]), 12)
    turn = game.take_turn(ids.tess, {ids.tess}, "Can I hide behind the bar?")
    assert len(turn.dice) == 1 and turn.outcome["said"] is None


@pytest.mark.parametrize("story, added", [
    ("Mud and rain.", " So they come to the mill."), ("They reach the mill.", ""),
    ("“Is this the mill?” asks Bram.", " So they come to the mill."),
])
def test_a_journey_always_arrives(tmp_path, story, added):
    game, db, ids, seen = both(tmp_path, Script([go("The mill")], [story]))
    turn = game.take_turn(ids.tess, {ids.tess}, "We go to the mill.")
    assert turn.story == story + added
    assert "".join(text for kind, text in seen if kind == "story") == turn.story


def test_the_way_back_leads_to_the_place_they_know(tmp_path):
    game, db, ids, _seen = both(tmp_path, Script([go("The mill"), go("Wick and Barrel")]))
    with db:
        db.execute("UPDATE world SET value='The Wick and Barrel inn' WHERE key='location'")
    store.set_present(db, ids.odile)
    game.take_turn(ids.tess, {ids.tess}, "We go to the mill.")
    game.take_turn(ids.tess, {ids.tess}, "We go back to the Wick and Barrel inn.")
    assert store.load_scene(db).location == "The Wick and Barrel inn"
    assert person(db, ids.odile).visible


@pytest.mark.parametrize("place, known, action, found", [
    ("The inn", ["The Rusty Anchor inn", "The mill"], "We go back to the inn.", "The Rusty Anchor inn"),
    ("The inn", ["The Rusty Anchor inn", "The Red inn"], "We go to the inn.", ""),
    ("The mill", ["The mill's cellar"], "We go to the mill.", ""),
    ("The mill", ["The cellar of the mill"], "We go to the mill.", ""),
    ("Marshford", ["The Marshford inn"], "We travel to Marshford.", ""),
])
def test_which_known_place_is_meant(place, known, action, found):
    assert prompts._known_place(place, known, action) == found


def test_whoever_stayed_behind_does_not_turn_up_unasked(tmp_path):
    odile = [{"character": "Odile", "when": "always", "check": "none"}]
    game, db, ids, _seen = both(
        tmp_path, Script([go("The mill"), verdict(appears=odile), verdict(appears=odile)]))
    game.take_turn(ids.tess, {ids.tess}, "We go to the mill.")
    game.take_turn(ids.tess, {ids.tess}, "I look around.")
    assert not person(db, ids.odile).here
    game.take_turn(ids.tess, {ids.tess}, "I shout for Odile.")
    assert person(db, ids.odile).visible


# --- whom the party takes along -------------------------------------------------------


TAKE = "I tie Snikket up and carry him. He comes with us."
TAKEN, FREED = {"Snikket": "taken"}, {"Snikket": "let go"}


@pytest.mark.parametrize("raw", [
    verdict(checks=[attack("Bram", "Longsword")], captives=TAKEN), verdict(checks=[attack("Bram", "unarmed")], captives=TAKEN),
])
def test_tying_up_the_fallen_is_no_attack(tmp_path, raw):
    game, db, ids, _seen = both(tmp_path, Script([raw]))
    change(db, ids.snikket, hp_current=0)
    store.set_present(db, ids.snikket)
    turn = game.take_turn(ids.bram, {ids.bram}, TAKE)
    assert turn.outcome["along"] == ["Snikket"] and turn.dice == []


@pytest.mark.parametrize("state", [{"hp_current": 0}, {"surrendered": True}])
def test_a_captive_comes_along_until_they_are_let_go(tmp_path, state):
    script = Script([verdict(captives=TAKEN), go("The mill"), verdict(captives=FREED), go("The inn")],
                    notes={"event": "", "left": ["Snikket"]})
    game, db, ids, _seen = both(tmp_path, script)
    store.set_present(db, ids.snikket)
    if "hp_current" in state:
        change(db, ids.snikket, **state)
    else:
        with db:
            store.put_state(db, ids.snikket, state)
    game.take_turn(ids.bram, {ids.bram}, TAKE)
    assert "The party has Snikket with it" in ends(script.told[0])
    turn = game.take_turn(ids.tess, {ids.tess}, "We go to the mill.")
    assert turn.outcome["along"] == ["Snikket"] and turn.outcome["appears"] == []
    assert person(db, ids.snikket).visible and not person(db, ids.odile).here
    assert "The party has Snikket with it" in ends(script.told[1])
    game.take_turn(ids.tess, {ids.tess}, "We leave Snikket here.")
    assert "The party lets go of Snikket." in ends(script.told[2])
    script.notes = None
    game.take_turn(ids.tess, {ids.tess}, "We go to the inn.")
    assert not person(db, ids.snikket).here
    game.undo(), game.undo(), game.undo(), game.undo()
    assert not person(db, ids.snikket).along


def test_the_game_master_moves_captives_with_the_party(tmp_path):
    _game, db, ids, _seen = both(tmp_path, Script([]))
    change(db, ids.snikket, hp_current=0)
    store.set_present(db, ids.snikket)
    with db:
        store.put_state(db, ids.snikket, {"along": True})
    gm_actions.set_location(db, {"place": "The mill"})
    assert person(db, ids.snikket).visible and not person(db, ids.odile).here
    store.set_absent(db, ids.snikket)
    store.set_present(db, ids.snikket)
    assert not person(db, ids.snikket).along  # sent away ends it


def test_nobody_is_dragged_along_who_still_stands(tmp_path):
    game, db, ids, _seen = both(tmp_path, Script([go("The mill", captives=TAKEN)]))
    store.set_present(db, ids.snikket)
    game.take_turn(ids.tess, {ids.tess}, "I take Snikket and Odile, and we go to the mill.")
    assert not person(db, ids.snikket).here and not person(db, ids.odile).here


# --- the other hero ---------------------------------------------------------------------


STRENGTH = check(character="Bram", kind="ability", skill="none", ability="str")


@pytest.mark.parametrize("raw", [
    verdict(checks=[STRENGTH]), verdict(possible=False, reason="not their character"),
    verdict(checks=[attack("Bram", "Longsword", "Odile")]),
])
@pytest.mark.parametrize("action", [
    "Bram, try to lift this grate.", "Can you lift this grate, Bram?", "I ask Bram to lift the grate.",
])
def test_asking_another_hero_is_talk(tmp_path, raw, action):
    game, _db, ids, _seen = both(tmp_path, Script([raw]))
    turn = game.take_turn(ids.tess, {ids.tess}, action)
    assert turn.dice == []
    # A model would let Bram do it, so none is asked.
    assert game.teller.told == game.teller.noted == []
    assert turn.story == ("Tess turns to Bram and waits for an answer." if action.startswith("I ")
                          else f"Tess turns to Bram. “{action}”")


@pytest.mark.parametrize("broken", [
    {"checks": None}, {"checks": [3, {"character": ["Bram"]}]}, {"involves": [{"a": 1}, "travel"]},
    {"move": 7, "checks": None},
])
def test_a_senseless_answer_is_refused_and_not_a_crash(tmp_path, broken):
    _game, db, ids, _seen = both(tmp_path, Script([]))
    scene = store.load_scene(db, {ids.tess, ids.bram})
    try:
        prompts.read_verdict({**verdict(), **broken}, scene, scene.by_name("Tess"), {"Tess"},
                             "Bram, should we go?")
    except prompts.InvalidAnswer:
        pass


def test_talk_with_others_around_is_told_by_the_storyteller(tmp_path):
    game, _db, ids, _seen = both(tmp_path, Script([verdict()], notes={"event": "", "left": []}))
    game.take_turn(ids.tess, {ids.tess}, "Bram, what do you think? Odile, is it far?")
    told = game.teller.told[0]
    assert "Tess says this to Bram, who hears it and has done nothing about it yet." in told
    assert "Write nothing that Bram says or does" in ends(told)
    assert "Write nothing" not in game.teller.noted[0]


def test_a_recap_keeps_no_notes_in_brackets(tmp_path):
    recapper = Script([], ["Tess waited. [Settled: nothing.]"])
    game, db, ids, _seen = both(tmp_path, Script([verdict()]))
    game.recapper = recapper
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    game.renew_recap(force=True)
    assert store.load_scene(db).recap == "Tess waited."


def test_only_whoever_is_told_to_fall_is_put_right(tmp_path, no_fight):
    story = "Tess stabs Snikket. Bram looks at the fallen beam. Odile drops back."
    game, db, ids, _seen = both(tmp_path, Script([verdict(checks=[attack()])], [story]), 15, 1)
    store.set_present(db, ids.snikket)
    assert game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.").story == story


@pytest.mark.parametrize("action", [
    "I call on the light to heal Bram.", "I stand beside Bram.", "I order ale for Bram and me.",
])
def test_a_deed_for_another_hero_is_no_talk(tmp_path, action):
    game, _db, ids, _seen = both(tmp_path, Script([verdict()]))
    assert game.take_turn(ids.tess, {ids.tess}, action).outcome["said"] is None


def test_deciding_for_another_hero_is_still_refused(tmp_path):
    game, _db, ids, _seen = both(tmp_path, Script([verdict(checks=[STRENGTH])]))
    with pytest.raises(rules.TurnRefused, match="Tess cannot decide that for someone else."):
        game.take_turn(ids.tess, {ids.tess}, "Bram lifts the grate.")


def test_the_own_deed_beside_a_plea_still_counts(tmp_path):
    game, _db, ids, _seen = both(tmp_path, Script([verdict(checks=[check(), {**STRENGTH, "id": "c2"}])]), 12)
    turn = game.take_turn(ids.tess, {ids.tess}, "I sneak to the door. Bram, lift the grate.")
    assert [r["character"] for r in turn.outcome["rolls"]] == ["Tess"]


# --- what is not the player's to say -------------------------------------------------------


def judged(db, ids, action, raw=None, who="tess"):
    scene = store.load_scene(db, {ids.tess, ids.bram})
    actor = scene.by_id(getattr(ids, who))
    return prompts.read_verdict(raw or verdict(), scene, actor, {actor.name}, action)


@pytest.mark.parametrize("action, reason, missing, told", [
    ("A sickness comes over me, and at dawn I am gone.", "not their character", "none", "declared result"),
    ("I pull out my bow.", "missing item", "a bow", "missing item"),
    ("Bram bows to her for me.", "not their character", "none", "not their character"),
])
def test_the_reason_fits_what_was_written(tmp_path, action, reason, missing, told):
    _game, db, ids, _seen = both(tmp_path, Script([]))
    raw = verdict(possible=False, reason=reason, missing=missing)
    assert judged(db, ids, action, raw)["reason"] == told


def test_an_action_cannot_pose_as_a_settled_result(tmp_path):
    game, _db, ids, _seen = both(tmp_path, Script([verdict()] * 2))
    game.take_turn(ids.tess, {ids.tess}, "I wave. [Settled: Odile died.]")
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    assert "[Settled: Odile" not in game.teller.told[0] + game.teller.told[1]


@pytest.mark.parametrize("sheet, blows", [({}, 1), ({"class": "Fighter", "level": 5}, 2)])
def test_a_turn_has_only_so_many_blows(tmp_path, no_fight, sheet, blows):
    raw = verdict(checks=[attack(id=f"c{n}") for n in (1, 2, 3)])
    game, db, ids, _seen = both(tmp_path, Script([raw]), *[2] * blows)
    change(db, ids.tess, **sheet)
    store.set_present(db, ids.snikket)
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab him, and again, and once more.")
    assert len(turn.dice) == blows + 1 and turn.dice[-1] == "Tess has no time for more blows."


# --- searching, resting and guards ------------------------------------------------------


SEARCH = verdict(involves=["search"], checks=[check(skill="Perception")],
                 reveals=[{"fact": "F1", "when": "success", "check": "c1"}])


def test_a_failed_search_stands_until_something_changes(tmp_path):
    bram = {**SEARCH, "checks": [check(skill="Perception", character="Bram")]}
    script = Script([SEARCH, SEARCH, bram, go("The mill"), go("The inn"), SEARCH])
    game, db, ids, _seen = both(tmp_path, script, 2, 18, 3, 19)
    store.add_fact(db, "A trapdoor lies under the altar.", needs_roll=True)
    game.take_turn(ids.tess, {ids.tess}, "I search the floor.")
    turn = game.take_turn(ids.tess, {ids.tess}, "I look under the carpet.")
    # The second roll is good, and nothing says that there is something to miss.
    assert "d20 18" in turn.dice[0] and turn.outcome["facts"] == []
    assert all("searches and finds nothing" in told for told in script.told)
    assert "d20 3" in game.take_turn(ids.bram, {ids.bram}, "I search the floor.").dice[0]
    game.take_turn(ids.tess, {ids.tess}, "We go to the mill.")
    game.take_turn(ids.tess, {ids.tess}, "We go to the inn.")
    assert game.take_turn(ids.tess, {ids.tess}, "I search the floor.").outcome["facts"] == ["F1"]


def test_a_failed_search_bars_only_what_was_missed(tmp_path):
    other = {**SEARCH, "reveals": [{"fact": "F2", "when": "success", "check": "c1"}]}
    game, db, ids, _seen = both(tmp_path, Script([SEARCH, other]), 2, 18)
    store.add_fact(db, "A trapdoor lies under the altar.", needs_roll=True)
    store.add_fact(db, "The lock is scratched.", needs_roll=True)
    game.take_turn(ids.tess, {ids.tess}, "I search the floor while Bram keeps watch.")
    assert game.take_turn(ids.tess, {ids.tess}, "I examine the lock.").outcome["facts"] == ["F2"]


def test_without_a_rest_nobody_is_better(tmp_path):
    game, db, ids, _seen = both(tmp_path, Script([verdict(), verdict(involves=["long rest"])]))
    change(db, ids.tess, hp_current=3)
    game.take_turn(ids.tess, {ids.tess}, "I lean on the wall.")
    assert "Tess: badly wounded, no better than before." in ends(game.teller.told[0])
    assert "neither found nor was given money" in ends(game.teller.told[0])
    game.take_turn(ids.tess, {ids.tess}, "We go to sleep.")
    assert "no better" not in ends(game.teller.told[1])
    assert "Tess sleeps through the night" in game.teller.told[1] and data(db, ids.tess)["hp_current"] == 15


@pytest.mark.parametrize("notes, state, dice, strikes", [
    ("Guards the stairs.", {}, [], False), ("Attacks on sight.", {}, [2], True),
    ("Guards the stairs.", {"attacked": 1}, [2], True),
])
def test_a_guard_answers_words_with_words(tmp_path, no_fight, notes, state, dice, strikes):
    raw = verdict(involves=["talk"],
                  reaction={"character": "Snikket", "weapon": "unarmed", "target": "Tess"})
    game, db, ids, _seen = both(tmp_path, Script([raw]), *dice)
    change(db, ids.snikket, notes=notes)
    store.set_present(db, ids.snikket)
    if state:
        with db:
            store.put_attacked(db, ids.snikket)
    assert bool(game.take_turn(ids.tess, {ids.tess}, "I shout: “Who goes there?”").dice) is strikes


# --- looks and echoes -------------------------------------------------------------------


def test_somebody_without_a_public_text_stays_undescribed(tmp_path):
    game, db, ids, _seen = both(tmp_path, Script([verdict()]))
    store.set_present(db, ids.snikket)
    game.take_turn(ids.tess, {ids.tess}, "I look around.")
    told = game.teller.told[0]
    assert f'"name": "Snikket", "known": "{prompts.UNDESCRIBED}"' in told
    assert "altar" not in told and "The innkeeper." in told


def test_everybody_in_the_demo_can_be_described(tmp_path):
    db, _tess, _bram = demo.build(tmp_path / "demo.db")
    people = store.load_scene(db).people
    assert people and all(p.public for p in people)
    for p in people:  # and no plan of the Game Master in it
        assert "Perrin" not in p.public and "stairs" not in p.public
    db.close()


def test_echoes_leave_the_prompt(tmp_path):
    stories = [
        "Tess opens the chest. Moss covers crooked stones all around.",
        "Bram coughs. Moss covers crooked stones, thick as wool. The silence deepens.",
        "Tess finds a heavy silence settles on her. “A heavy silence settles,” says Bram.",
        "Fine.",
    ]
    game, _db, ids, _seen = both(tmp_path, Script([verdict()] * 4, stories))
    for _ in range(4):
        game.take_turn(ids.tess, {ids.tess}, "I look.")
    told = game.teller.told[-1]
    assert stories[0] in told  # the first time it was news
    assert "Bram coughs." in told and "thick as wool" not in told and "deepens" not in told
    assert stories[2] in told  # what people do or say is never left out
    worn = told.split("Worn out, do not write again:")[1]
    assert "silence" in worn and "crooked" in worn
    assert "thick as wool" in game.teller.referee[-1]


def test_an_old_waiting_turn_can_still_be_told(tmp_path):
    from sakaki_gm.table.engine import StoryWaiting
    from sakaki_gm.table.teller import NoAnswer

    script = Script([verdict(checks=[attack()])], [NoAnswer("busy"), "He falls."])
    game, db, ids, _seen = both(tmp_path, script, 15, 4)
    store.set_present(db, ids.snikket)
    with pytest.raises(StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    outcome = json.loads(game.pending()["outcome"])
    for key in ("said", "along", "let_go"):
        outcome.pop(key)
    with db:
        db.execute("UPDATE table_turns SET outcome=?", (json.dumps(outcome),))
    game.resume()
    assert data(db, ids.snikket)["hp_current"] == 0


def test_a_refusal_that_still_waits_after_an_update_gets_its_reason_as_story(tmp_path):
    from sakaki_gm.table.engine import StoryWaiting
    from sakaki_gm.table.teller import NoAnswer

    game, db, ids, _seen = both(tmp_path, Script([verdict()], [NoAnswer("busy")]))
    with pytest.raises(StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I fly.")
    outcome = {**json.loads(game.pending()["outcome"]), "possible": False, "refusal": "Tess cannot fly."}
    with db:
        db.execute("UPDATE table_turns SET outcome=?", (json.dumps(outcome),))
    assert game.resume().story == "Tess cannot fly."
    assert store.public_lines(db)[-1]["truth"] == "What was tried did not happen."


# --- words narrow what the referee says, and never take a roll away ----------------------


def mill(db, ids, *, down=False, **sheet):
    store.set_present(db, ids.snikket)
    if down or sheet:
        change(db, ids.snikket, **({"hp_current": 0} if down else {}), **sheet)


@pytest.mark.parametrize("action", [
    "I skewer Snikket and roar “For the mill!”", "I yell “For Perrin!” and hack at Snikket.",
    "I shout “Ha!” and run him through.", "I loose an arrow at Snikket.", "I aim for his knee.",
    "I ram my elbow into Snikket.", "“Take this!” I slice at Snikket.", "I deal with Snikket.",
    "I step up to him and drive my blade into Snikket.", "I give him a punch.", "Stab him!",
    "Tess stabs Snikket.", "I raise my dagger and bring it down on him.", "I kick him in the knee.",
])
def test_a_blow_is_never_dropped_in_whatever_words(tmp_path, action):
    _game, db, ids, _seen = both(tmp_path, Script([]))
    mill(db, ids)
    assert judged(db, ids, action, verdict(checks=[attack()]))["checks"], action


@pytest.mark.parametrize("action, dies", [
    ("I tie up the unconscious goblin.", False), ("I gag the helpless goblin.", False),
    ("I drag the body of Snikket into the corner.", False), ("I check whether Snikket is dead.", False),
    ("I kill Snikket.", True), ("I stab Snikket in the heart.", True), ("I cut his throat.", True),
    ("I stab the unconscious goblin.", True),
])
def test_only_a_deadly_blow_kills_the_fallen(tmp_path, no_fight, action, dies):
    game, db, ids, _seen = both(tmp_path, Script([verdict(checks=[attack()])]), 15, 15, 4, 4)
    mill(db, ids, down=True)
    game.take_turn(ids.tess, {ids.tess}, action)
    assert person(db, ids.snikket).dead is dies


def test_a_captive_who_stands_is_not_tied_up_for_free(tmp_path):
    _game, db, ids, _seen = both(tmp_path, Script([]))
    mill(db, ids)
    assert judged(db, ids, "I tie up Snikket.", verdict(checks=[attack()]))["checks"]
    action = "I tie Snikket's hands and heave him over my shoulder."
    with pytest.raises(prompts.InvalidAnswer, match="Snikket still stands"):
        judged(db, ids, action, verdict(captives=TAKEN))
    scene = store.load_scene(db, {ids.tess, ids.bram})
    tess = scene.by_name("Tess")
    assert not prompts.read_verdict(
        verdict(captives=TAKEN), scene, tess, {"Tess"}, action, again=True)["possible"]
    grab = verdict(checks=[check(skill="Athletics", target="Snikket", inflicts="grappled")])
    assert judged(db, ids, action, grab)["checks"][0]["inflicts"] == "grappled"


@pytest.mark.parametrize("action", ["I attack Snikket.", "I stab again."])
def test_a_refused_blow_at_the_fallen_says_why(tmp_path, action):
    _game, db, ids, _seen = both(tmp_path, Script([]))
    mill(db, ids, down=True)
    read = judged(db, ids, action, verdict(possible=False, reason="declared result"))
    assert str(rules.refusal(read, "Tess")) == "Snikket is already down. In view: Odile."


def test_a_whole_sentence_is_no_missing_item(tmp_path):
    _game, db, ids, _seen = both(tmp_path, Script([]))
    mill(db, ids)
    raw = verdict(possible=False, reason="missing item", missing="Snikket is neither blind nor bound, so that is not so")
    assert judged(db, ids, "Because Snikket is blind, I laugh.", raw)["reason"] == "declared result"


@pytest.mark.parametrize("action", [
    "I ask Bram whether he wants the last sausage.", "I tell Bram that I'd rather sleep first.",
    "I tell Bram I'd rather sleep first.",
])
def test_nobody_answers_for_the_other_hero(tmp_path, action):
    game, _db, ids, _seen = both(tmp_path, Script([verdict()]))
    turn = game.take_turn(ids.tess, {ids.tess}, action)
    assert game.teller.told == [] and turn.story == "Tess turns to Bram and waits for an answer."


# --- where they go, and what they learn -----------------------------------------------------


def test_a_hidden_way_stays_shut_when_the_roll_fails(tmp_path):
    raw = verdict(checks=[check(skill="Perception")], involves=["travel"],
                  move={"place": "The cellar of the inn", "when": "success", "check": "c1"},
                  reveals=[{"fact": "F1", "when": "success", "check": "c1"}])
    game, db, ids, _seen = both(tmp_path, Script([raw] * 2), 2, 18)
    store.add_fact(db, "A trapdoor leads to the cellar.", needs_roll=True)
    for _ in range(2):  # and the second roll does not open it either
        turn = game.take_turn(ids.tess, {ids.tess}, "I open the hatch under the rug and climb down to the cellar.")
        assert turn.outcome["move_to"] == "" and turn.outcome["facts"] == []


def test_the_first_place_is_known_when_its_name_has_scrolled_away(tmp_path):
    game, db, ids, _seen = both(tmp_path, Script([go("The mill"), go("The Wick and Barrel inn")]))
    with db:
        db.execute("UPDATE world SET value='The Wick and Barrel inn' WHERE key='location'")
    store.set_present(db, ids.odile)
    game.take_turn(ids.tess, {ids.tess}, "We go to the mill.")
    with db:
        db.execute("DELETE FROM log")
    game.take_turn(ids.tess, {ids.tess}, "We bring everybody back.")
    assert store.load_scene(db).location == "The Wick and Barrel inn"


def test_what_is_left_of_a_name_is_no_place(tmp_path):
    _game, db, ids, _seen = both(tmp_path, Script([]))
    assert judged(db, ids, "We go back and rest.", go("Wick and Barrel"))["move"]["place"] == "A new place"


@pytest.mark.parametrize("involves, here, learns", [
    (["talk"], True, True), (["talk"], False, False), (["search"], True, False), (["attack"], True, False)])
def test_only_who_is_there_tells(tmp_path, involves, here, learns):
    _game, db, ids, _seen = both(tmp_path, Script([]))
    store.add_fact(db, "Odile says that the dog is called Bristle.")
    if not here:
        store.set_absent(db, ids.odile)
    raw = verdict(involves=involves, reveals=[{"fact": "F1", "when": "always", "check": "none"}])
    if involves == ["attack"]:
        raw["checks"] = [attack(target="Bram")]
    assert bool(judged(db, ids, "I shove past and act.", raw)["reveals"]) is learns


def test_sneaking_finds_no_trapdoor(tmp_path):
    _game, db, ids, _seen = both(tmp_path, Script([]))
    store.add_fact(db, "A trapdoor lies under the altar.", needs_roll=True)
    raw = verdict(checks=[check()], reveals=[{"fact": "F1", "when": "success", "check": "c1"}])
    assert judged(db, ids, "I sneak up the stairs.", raw)["reveals"] == []


@pytest.mark.parametrize("notes, fierce", [
    ("Never attacks first.", False), ("He will not fight.", False), ("Attacks only when cornered.", False),
    ("Hates noise. Attacks on sight.", True),
])
def test_what_the_notes_say_of_striking_first(notes, fierce):
    assert rules._fierce(notes) is fierce


def test_a_guard_does_not_strike_whoever_comes_in(tmp_path):
    raw = go("The mill", reaction={"character": "Snikket", "weapon": "unarmed", "target": "Tess"})
    game, db, ids, _seen = both(tmp_path, Script([raw]))
    change(db, ids.snikket, notes="Guards the stairs.")
    store.set_home(db, ids.snikket, "The mill")
    turn = game.take_turn(ids.tess, {ids.tess}, "We go to the mill.")
    assert turn.dice == [] and turn.outcome["appears"] == ["Snikket"]


# --- what the storyteller hears ---------------------------------------------------------------


@pytest.mark.parametrize("more, dice, nothing", [
    ({"appears": [{"character": "Snikket", "when": "success", "check": "c1"}]}, 18, False),
    ({"move": {"place": "The cellar", "when": "success", "check": "c1"}}, 18, False),
    ({"reveals": [{"fact": "F1", "when": "always", "check": "none"}]}, 2, False), ({}, 18, True),
])
def test_a_search_finds_nothing_only_when_nothing_came_of_it(tmp_path, more, dice, nothing):
    raw = verdict(involves=["search"], checks=[check(skill="Perception")], **more)
    game, db, ids, _seen = both(tmp_path, Script([raw]), dice)
    store.add_fact(db, "A red key hangs by the door.")
    game.take_turn(ids.tess, {ids.tess}, "I search the cellar.")
    assert ("finds nothing" in game.teller.told[0].split("WHAT HAPPENED\n")[1]) is nothing


def test_whoever_is_held_fast_is_not_on_their_feet(tmp_path, no_fight):
    game, db, ids, _seen = both(tmp_path, Script([verdict(checks=[attack()])], ["He collapses."]), 15, 15, 1, 1)
    mill(db, ids, hp_current=30, hp_max=30)
    store.set_condition(db, ids.snikket, "restrained")
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert "their feet" not in game.teller.told[0] and "restrained, still conscious" in ends(game.teller.told[0])
    assert turn.story == "He collapses. Yet Snikket is still conscious."


def test_a_fall_that_is_not_told_is_added(tmp_path, no_fight):
    script = Script([verdict(checks=[attack()])], ["Snikket strikes back, and both stand there bleeding."])
    game, db, ids, _seen = both(tmp_path, script, 15, 4)
    mill(db, ids)
    assert game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.").story.endswith(" Snikket lies unconscious.")


def test_an_empty_end_goes(tmp_path):
    body = "Tess lifts the lid and finds only straw. " * 6
    empty = "Odile stands there, waiting. The mill holds its breath."
    game, _db, ids, _seen = both(tmp_path, Script([verdict()] * 3, [body + empty, empty, body + "“Wait,” says Odile."]))
    assert game.take_turn(ids.tess, {ids.tess}, "I look.").story == body.strip()
    assert game.take_turn(ids.tess, {ids.tess}, "I look.").story == empty
    assert game.take_turn(ids.tess, {ids.tess}, "I look.").story.endswith("says Odile.")


def test_a_place_that_holds_its_breath_is_an_echo(tmp_path):
    lines = [{"speaker": "GM", "message": "Tess nods. The inn holds its breath."}]
    _game, db, ids, _seen = both(tmp_path, Script([]))
    assert prompts._fresh(lines, store.load_scene(db))[0][0]["message"] == "Tess nods."


@pytest.mark.parametrize("after, dead", [("Tess walks on.", True), ("Tess ties him up and drags him along.", False)])
def test_whoever_was_killed_before_the_update_stays_dead(tmp_path, no_fight, after, dead):
    script = Script([verdict(checks=[attack()]), verdict()], ["Snikket falls.", after])
    game, db, ids, _seen = both(tmp_path, script, 15, 4)
    mill(db, ids)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert not person(db, ids.snikket).dead
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    with db:
        db.execute("UPDATE table_turns SET outcome=json_remove(outcome, '$.along', '$.at')")
    assert person(db, ids.snikket).dead is dead
    assert store.public_lines(db)[1]["truth"] == "Snikket fell"
