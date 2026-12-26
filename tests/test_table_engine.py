import json
import sqlite3

import pytest
from table_campaign import (
    SECRET, TRAPDOOR, Dice, Script, attack, campaign, check, data, no_fight, verdict,
)

from sakaki_gm.campaigns import create_campaign_backup, restore_campaign_from_backup
from sakaki_gm.character_db import create_character
from sakaki_gm.db import get_db
from sakaki_gm.item_db import create_item, set_character_items
from sakaki_gm.table import gm_actions, engine, prompts, store
from sakaki_gm.table.teller import NoAnswer


def table(tmp_path, script, *dice, **options):
    db, path, ids = campaign(tmp_path)
    seen = []
    game = engine.TurnEngine(
        db, path, script, rng=Dice(*dice),
        emit=lambda kind, value: seen.append((kind, value)), **options,
    )
    return game, db, ids, seen


def log(db):
    return [(r["speaker"], r["message"]) for r in db.execute("SELECT * FROM log ORDER BY id")]


def test_a_turn_rolls_first_then_tells_then_saves(tmp_path):
    script = Script(
        [verdict(checks=[attack()])], ["Snikket falls. Odile runs off."],
        {"event": "Tess killed Snikket.", "left": ["Odile"]},
    )
    game, db, ids, seen = table(tmp_path, script, 15, 4)
    store.set_present(db, ids.snikket)
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert [kind for kind, _ in seen] == ["dice", "gm", "story", "told"]
    assert "Snikket falls." in script.told[0]
    story = "Snikket falls. Odile runs off."
    assert data(db, ids.snikket)["hp_current"] == 0
    assert log(db) == [
        ("Tess", "I stab Snikket."), ("Dice", turn.dice[0]), ("GM", story),
    ]
    assert store.load_scene(db).by_name("Odile").visible is False
    events = db.execute("SELECT value FROM world WHERE key='events'").fetchone()["value"]
    assert json.loads(events) == ["Tess struck Snikket down: Snikket is unconscious but alive."]
    assert game.pending() is None


def test_the_story_never_sees_secrets(tmp_path):
    script = Script([verdict(checks=[check()])], notes={"event": "", "left": []})
    game, db, ids, _seen = table(tmp_path, script, 2)
    store.add_fact(db, TRAPDOOR)
    store.whisper(db, 1, "Only you hear the bell.")
    game.take_turn(ids.tess, {ids.tess}, "I look for a way down.")
    assert SECRET in script.referee[0] and TRAPDOOR in script.referee[0]
    for secret in (SECRET, TRAPDOOR, "bell", "Snikket", "traitor", "betrayal", "hidden curse"):
        assert secret not in script.told[0], secret
        assert secret not in script.noted[0], secret
    assert "bell" not in script.referee[0]
    assert "The innkeeper." in script.told[0]


@pytest.mark.parametrize("die, found", [(2, False), (18, True)])
def test_a_fact_is_released_only_by_its_roll(tmp_path, die, found):
    reveal = {"fact": "F1", "when": "success", "check": "c1"}
    script = Script([verdict(checks=[check()], reveals=[reveal])])
    game, db, ids, _seen = table(tmp_path, script, die)
    store.add_fact(db, TRAPDOOR)
    game.take_turn(ids.tess, {ids.tess}, "I search the altar.")
    assert (TRAPDOOR in script.told[0]) is found
    assert ("F1" in store.load_scene(db).facts) is not found


def test_players_do_not_see_the_number_to_beat(tmp_path):
    script = Script([verdict(checks=[check(difficulty="hard")])])
    game, _db, ids, seen = table(tmp_path, script, 7)
    game.take_turn(ids.tess, {ids.tess}, "I sneak.")
    public = json.dumps([event for event in seen if event[0] != "gm"])
    assert "= 12" in public and "20 " not in public.replace("d20 ", "")
    assert "20" not in script.told[0].split("WHAT HAPPENED\n")[-1]


def test_moving_leaves_others_behind_and_brings_new_ones_into_view(tmp_path):
    script = Script([verdict(
        move={"place": "The old mill", "when": "always", "check": "none"},
        appears=[{"character": "Snikket", "when": "always", "check": "none"}],
    )])
    game, db, ids, _seen = table(tmp_path, script)
    game.take_turn(ids.tess, {ids.tess}, "We walk to the old mill.")
    scene = store.load_scene(db)
    assert scene.location == "The old mill"
    assert [p.name for p in scene.visible] == ["Tess", "Bram", "Snikket"]
    assert "Snikket comes into view" in script.told[0]
    assert "Odile" not in script.told[0]


@pytest.mark.parametrize("die, place", [(2, "The inn"), (18, "The cellar")])
def test_a_failed_sneak_gets_nobody_into_the_cellar(tmp_path, die, place):
    move = {"place": "The cellar", "when": "success", "check": "c1"}
    game, db, ids, _seen = table(tmp_path, Script([verdict(checks=[check()], move=move)]), die)
    game.take_turn(ids.tess, {ids.tess}, "I sneak down to the cellar.")
    assert store.load_scene(db).location == place


def test_whoever_the_story_just_described_can_be_attacked(tmp_path, no_fight):
    script = Script([verdict(), verdict(checks=[attack()])], ["Snikket watches you.", "A miss."])
    game, db, ids, _seen = table(tmp_path, script, 2)
    game.take_turn(ids.tess, {ids.tess}, "I look around.")
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert turn.outcome["rolls"][0]["target"] == "Snikket"
    assert store.load_scene(db).by_name("Snikket").visible


def test_a_refused_action_explains_itself_without_the_referees_words(tmp_path):
    ruling = "She has no wand, and the altar hides a trapdoor."
    script = Script([verdict(
        possible=False, reason="missing item", missing="wand of fireballs", ruling=ruling,
    )])
    game, db, ids, seen = table(tmp_path, script)
    before = log(db)
    with pytest.raises(engine.TurnRefused, match="^Tess does not have what that needs.$"):
        game.take_turn(ids.tess, {ids.tess}, "I use my wand of fireballs.")
    # No turn: nobody tells it, nobody notes it, and nothing of it is kept.
    assert script.told == script.noted == seen == [] and log(db) == before
    assert db.execute("SELECT COUNT(*) FROM table_turns").fetchone()[0] == 0


def test_a_broken_story_keeps_its_dice_and_changes_nothing(tmp_path):
    script = Script([verdict(checks=[attack()])], [NoAnswer("busy"), "He falls."])
    game, db, ids, seen = table(tmp_path, script, 15, 4)
    store.set_present(db, ids.snikket)
    with pytest.raises(engine.StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert ("withdrawn", None) in seen
    assert log(db) == [] and data(db, ids.snikket)["hp_current"] == 7
    with pytest.raises(engine.TurnRefused, match="waits"):
        game.take_turn(ids.tess, {ids.tess}, "I stab again.")

    # A restarted server finds the same turn and rolls nothing.
    again = engine.TurnEngine(db, game.snapshots.db_path, script, rng=Dice())
    turn = again.resume()
    assert turn.outcome["rolls"][0]["d20"] == 15
    assert data(db, ids.snikket)["hp_current"] == 0
    assert len(log(db)) == 3


def test_a_waiting_turn_can_be_dropped(tmp_path):
    script = Script([verdict(), verdict()], [NoAnswer("busy"), "Fine."])
    game, db, ids, _seen = table(tmp_path, script)
    with pytest.raises(engine.StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I wait.")
    game.drop_pending()
    assert game.pending() is None
    assert game.take_turn(ids.tess, {ids.tess}, "I wait again.").story == "Fine."


def test_damage_counts_from_the_current_hit_points(tmp_path, no_fight):
    script = Script([verdict(checks=[attack()])], [NoAnswer("busy"), "He falls."])
    game, db, ids, _seen = table(tmp_path, script, 15, 1)
    store.set_present(db, ids.snikket)
    with pytest.raises(engine.StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    changed = {**data(db, ids.snikket), "hp_current": 6}
    with db:
        db.execute("UPDATE characters SET data=? WHERE id=?", (json.dumps(changed), ids.snikket))
    game.resume()
    assert data(db, ids.snikket)["hp_current"] == 2


def test_undo_puts_everything_back(tmp_path):
    script = Script([verdict(checks=[attack()]), verdict()], notes={"event": "Hit.", "left": []})
    game, db, ids, _seen = table(tmp_path, script, 15, 4)
    store.set_present(db, ids.snikket)
    before = store._fingerprint(db)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    game.take_turn(ids.tess, {ids.tess}, "I look around.")
    game.undo()
    assert data(db, ids.snikket)["hp_current"] == 0
    game.undo()
    assert store._fingerprint(db) == before
    with pytest.raises(engine.TurnRefused, match="no turn"):
        game.undo()


def test_undo_warns_about_later_edits(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([verdict()]))
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    store.add_fact(db, "Something new.")
    with pytest.raises(engine.ChangedSinceTurn) as error:
        game.undo()
    assert error.value.tables == ["table_facts"]
    game.undo(lose_edits=True)
    assert log(db) == []


@pytest.mark.parametrize("who, controls, action, words", [
    ("bram", ["tess"], "I act.", "not your character"),
    ("snikket", ["snikket"], "I act.", "not your character"),
    ("tess", ["tess"], "  ", "Say what"),
    ("tess", ["tess"], "x" * 1001, "under 1000"),
])
def test_turns_that_cannot_start(tmp_path, who, controls, action, words):
    game, _db, ids, _seen = table(tmp_path, Script([]))
    with pytest.raises(engine.TurnRefused, match=words):
        game.take_turn(getattr(ids, who), {getattr(ids, c) for c in controls}, action)


def test_whispers_reach_one_seat_only(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    store.whisper(db, 1, "You hear a bell.")
    assert [line["message"] for line in store.lines_for_seat(db, 1)] == ["You hear a bell."]
    assert store.lines_for_seat(db, 2) == []
    assert store.public_lines(db) == []


def test_recap_uses_public_lines_and_moves_on(tmp_path):
    recapper = Script([], ["Tess waited."])
    game, db, ids, _seen = table(tmp_path, Script([verdict()]), recapper=recapper)
    store.whisper(db, 1, "You hear a bell.")
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    assert game.renew_recap() is False
    assert game.renew_recap(force=True) is True
    # What a player wrote is no part of it: it may be a boast.
    assert "The scene goes on." in recapper.told[0]
    assert "I wait." not in recapper.told[0] and "bell" not in recapper.told[0]
    assert store.load_scene(db).recap == "Tess waited."
    assert game.renew_recap(force=True) is False
    game.undo()


@pytest.mark.parametrize("word, most", [("story ", 11_000), ("\u7269\u8a9e", 14_500)])
def test_long_campaigns_still_fit(tmp_path, word, most):
    db, _path, ids = campaign(tmp_path)
    long = word * 700
    for number in range(200):
        store.add_fact(db, (f"Fact {number} " + long)[:store.MAX_FACT])
        create_character(db, f"Villager {number}", {"notes": long}, "npc")
    with db:
        db.execute("UPDATE table_facts SET revealed_turn=1 WHERE id > 100")
        db.executemany("INSERT INTO notes (title, content) VALUES (?, ?)",
                       [(f"Note {n}", long) for n in range(200)])
        db.executemany("INSERT INTO quests (name, description, status) VALUES (?, ?, 'active')",
                       [(f"Quest {n}", long) for n in range(200)])
        db.executemany("INSERT INTO log (speaker, message, visibility) VALUES ('GM', ?, 'table')",
                       [(long,) for _ in range(40)])
        for table_name, kind in (("notes", "note"), ("quests", "quest")):
            db.execute("INSERT INTO table_public SELECT ?, id, ? FROM " + table_name, (kind, long))
        db.execute("INSERT INTO table_recap VALUES (1, ?, 0)", (long,))
        db.execute("INSERT INTO table_public VALUES ('world', 'prompt', ?)", (long,))
        db.execute("INSERT INTO table_scene (character_id) SELECT id FROM characters "
                   "WHERE name LIKE 'Villager 1%'")
        db.execute("INSERT INTO table_public SELECT 'character', id, ? FROM characters "
                   "WHERE name LIKE 'Villager%'", (long,))
        db.execute("UPDATE characters SET data=? WHERE id=?",
                   (json.dumps({"features": [long] * 50, "spells": long, "notes": long, "background": long}), ids.tess))
    late = create_character(db, "Latecomer", {}, "npc")
    with db:
        db.execute("INSERT INTO table_scene (character_id) VALUES (?)", (late,))
    scene = store.load_scene(db)
    actor = scene.by_name("Tess")
    outcome = {"rolls": [], "damage": {}, "facts": [],
               "appears": [], "move_to": "", "ids": {}}
    referee = prompts.referee_messages(scene, actor, {"Tess"}, "I wait for Latecomer.")
    assert '"party": [{"name": "Tess"' in referee[1]["content"]
    assert "Latecomer" in referee[1]["content"]
    for messages in (
        referee, prompts.story_messages(scene, actor, "I wait.", outcome, [], None),
        prompts.recap_messages(["Tess"], prompts.recap_batch(scene.lines)),
    ):
        size = sum(prompts.estimate_tokens(m["content"]) for m in messages)
        assert size <= most
    assert "I wait for Latecomer." in referee[1]["content"]


# --- what the reviews found -----------------------------------------------------


def change(db, person_id, **values):
    with db:
        db.execute("UPDATE characters SET data=? WHERE id=?",
                   (json.dumps({**data(db, person_id), **values}), person_id))


def test_undo_warns_about_edits_made_while_the_turn_waited(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([verdict()], [NoAnswer("busy"), "Fine."]))
    with pytest.raises(engine.StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I wait.")
    store.add_fact(db, "Something new.")
    game.resume()
    with pytest.raises(engine.ChangedSinceTurn) as error:
        game.undo()
    assert error.value.tables == ["table_facts"]


def test_undo_warns_about_an_edit_from_elsewhere_during_the_story(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([verdict()]))

    def emit(kind, _value):
        if kind == "story":
            other = get_db(game.snapshots.db_path)
            with other:
                other.execute("INSERT INTO notes (title, content) VALUES ('New', 'x')")
            other.close()

    game.emit = emit
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    with pytest.raises(engine.ChangedSinceTurn) as error:
        game.undo()
    assert error.value.tables == ["notes"]


def test_two_goblins_are_two_goblins(tmp_path, no_fight):
    script = Script([verdict(checks=[attack(target=name)]) for name in ("Goblin", "Goblin 2")])
    game, db, ids, _seen = table(tmp_path, script, 15, 4, 15, 4)
    goblins = [create_character(db, "Goblin", {"ac": 10, "hp_current": 7, "hp_max": 7}, "monster")
               for _ in range(2)]
    for goblin in goblins:
        store.set_present(db, goblin)
    game.take_turn(ids.tess, {ids.tess}, "I stab a goblin.")
    assert [data(db, g)["hp_current"] for g in goblins] == [0, 7]
    game.take_turn(ids.tess, {ids.tess}, "I stab the other goblin.")
    assert [data(db, g)["hp_current"] for g in goblins] == [0, 0]


def test_a_namesake_is_not_your_character(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([]))
    other = create_character(db, "Tess", {}, "player")
    with pytest.raises(engine.TurnRefused, match="not your character"):
        game.take_turn(ids.tess, {other}, "I act.")


@pytest.mark.parametrize("edit", [
    "UPDATE characters SET name='Renamed'", "DELETE FROM characters", "UPDATE characters SET data='{'",
])
def test_a_waiting_turn_survives_changes_to_its_target(tmp_path, edit):
    appears = [{"character": "Snikket", "when": "always", "check": "none"}]
    script = Script([verdict(checks=[attack()], appears=appears)], [NoAnswer("busy"), "He falls."])
    game, db, ids, _seen = table(tmp_path, script, 15, 4)
    with pytest.raises(engine.StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    with db:
        db.execute(edit + " WHERE id=?", (ids.snikket,))
    game.resume()
    assert game.pending() is None and len(log(db)) == 3
    if "Renamed" in edit:
        assert data(db, ids.snikket)["hp_current"] == 0


def test_healing_while_the_turn_waits_changes_who_falls(tmp_path):
    script = Script([verdict(checks=[attack()])], [NoAnswer("busy"), "Still up."])
    game, db, ids, _seen = table(tmp_path, script, 15, 4)
    store.set_present(db, ids.snikket)
    with pytest.raises(engine.StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    change(db, ids.snikket, hp_current=20)
    game.resume()
    assert "Snikket falls" in script.told[0] and "still conscious" in script.told[1]


def test_a_told_story_is_not_told_differently_after_a_failed_save(tmp_path, monkeypatch):
    script = Script([verdict()], ["One.", "Two."])
    game, db, ids, _seen = table(tmp_path, script)
    with monkeypatch.context() as patch:
        patch.setattr(game, "_save", lambda *_args: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            game.take_turn(ids.tess, {ids.tess}, "I wait.")
    db.close()
    db = get_db(game.snapshots.db_path)
    again = engine.TurnEngine(db, game.snapshots.db_path, script, rng=Dice())
    assert again.resume().story == "One."
    assert len(script.told) == 1


def test_undo_still_works_after_going_back_to_an_old_backup(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([verdict()] * 15))
    for _ in range(2):
        game.take_turn(ids.tess, {ids.tess}, "I wait.")
    backup = create_campaign_backup(db, game.snapshots.db_path)
    for _ in range(12):
        game.take_turn(ids.tess, {ids.tess}, "I wait.")
    restore_campaign_from_backup(db, game.snapshots.db_path, backup)
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    assert game.snapshots.turn_ids() == [3]
    assert game.undo() == 3


def test_a_secret_cannot_hide_in_the_name_of_a_place(tmp_path):
    place = "the cellar where Odile's brother is held by the marsh king"
    move = {"place": place, "when": "always", "check": "none"}
    script = Script([verdict(move=move, involves=["travel"])])
    game, db, ids, seen = table(tmp_path, script)
    game.take_turn(ids.tess, {ids.tess}, "I go down to the cellar.")
    assert store.load_scene(db).location == "the cellar"
    assert "marsh king" not in script.told[0]
    assert "marsh king" not in json.dumps([e for e in seen if e[0] != "gm"])
    assert "marsh king" in json.dumps([e for e in seen if e[0] == "gm"])


@pytest.mark.parametrize("role, party", [
    ("Player", True), ("Party member", True), ("ally", True), ("Player character", True),
    ("Non-player character", False), ("enemy of the party", False),
    ("ally of the marsh king", False), ("Villain's companion", False), ("", False),
])
def test_only_the_partys_own_are_party(tmp_path, role, party):
    db, _path, _ids = campaign(tmp_path)
    create_character(db, "Someone", {}, role)
    person = store.load_scene(db).by_name("Someone")
    assert (person.party, person.visible) == (party, party)


def test_an_allys_bags_stay_with_the_gm(tmp_path):
    script = Script([verdict()])
    game, db, ids, _seen = table(tmp_path, script)
    ally = create_character(db, "Wren", {}, "ally")
    set_character_items(db, ally, [(create_item(db, "Vial of poison", ""), 1, False, "")])
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    assert "Vial of poison" in script.referee[0]
    assert "Wren" in script.told[0] and "Vial" not in script.told[0]
    assert "Longsword" in script.told[0]


@pytest.mark.parametrize("name, visible, story, found", [
    ("The Marsh King", None, "You look at the fire. The wind howls.", False),
    ("The Marsh King", None, "The Marsh King rises.", True),
    ("Old Tom", None, "Old beams creak.", False),
    ("Perrin Marsh", None, "Perrin nods.", True),
    ("Perrin Marsh", False, "Perrin is not here.", False),
])
def test_who_counts_as_just_described(tmp_path, name, visible, story, found):
    game, db, ids, _seen = table(tmp_path, Script([verdict()], [story]))
    person = create_character(db, name, {}, "npc")
    if visible is not None:
        store.set_present(db, person, visible=visible)
    game.take_turn(ids.tess, {ids.tess}, "I look.")
    scene = store.load_scene(db)
    assert scene.just_described(scene.by_name(name)) is found


def test_someone_the_story_kept_around_can_be_attacked(tmp_path, no_fight):
    move = {"place": "The cellar", "when": "always", "check": "none"}
    script = Script(
        [verdict(move=move), verdict(checks=[attack()])], ["Snikket glares down at you.", "A miss."],
    )
    game, db, ids, _seen = table(tmp_path, script, 2)
    store.set_present(db, ids.snikket)
    game.take_turn(ids.tess, {ids.tess}, "I slip past him into the cellar.")
    assert not store.load_scene(db).by_name("Snikket").here
    assert game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.").outcome["rolls"]


def test_facts_the_table_learned_stay_known(tmp_path):
    reveal = {"fact": "F1", "when": "always", "check": "none"}
    script = Script([verdict(reveals=[reveal]), verdict()])
    game, db, ids, _seen = table(tmp_path, script)
    store.add_fact(db, TRAPDOOR)
    game.take_turn(ids.tess, {ids.tess}, "I ask about the altar.")
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    assert TRAPDOOR in script.referee[1] and TRAPDOOR in script.told[1]


def test_half_a_character_does_not_break_the_turn(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([verdict()]))
    game.take_turn(ids.tess, {ids.tess}, "I wait \ud800 here.")
    assert log(db)[0] == ("Tess", "I wait ? here.")


def test_the_recap_of_a_long_log_skips_nothing(tmp_path):
    recapper = Script([], ["A recap."])
    game, db, _ids, _seen = table(tmp_path, Script([]), recapper=recapper)
    with db:
        db.executemany("INSERT INTO log (speaker, message, visibility) VALUES ('GM', ?, 'table')",
                       [(f"Line {n}. " + "word " * 100,) for n in range(400)])
    while game.renew_recap(force=True):
        pass
    told = "".join(recapper.told)
    assert all(f"Line {n}. " in told for n in range(400))


def test_a_chapter_is_never_written_again_and_the_newest_are_shown(tmp_path):
    recapper = Script([], ["The first part. " + "Old. " * 300, "The second part.", "The third part."])
    game, db, _ids, _seen = table(tmp_path, Script([]), recapper=recapper)
    with db:
        db.execute("INSERT INTO table_recap VALUES (1, 'From an older version.', 0)")
    for part in range(3):
        with db:
            db.executemany("INSERT INTO log (speaker, message, visibility) VALUES (?, ?, 'table')",
                           [("Bram", "I boast."), ("GM", f"He wins {part}.")])
        assert game.renew_recap(force=True) is True
    assert recapper.told[2].count("He wins") == 1 and "second part" not in recapper.told[2]
    assert "(Bram) GM: He wins 2." in recapper.told[2] and "I boast" not in "".join(recapper.told)
    assert "HEROES" in recapper.told[0] and "Tess" in recapper.told[0]
    scene = store.load_scene(db)
    assert scene.recap.startswith("From an older version.\nThe first part.")
    assert prompts._recap(scene, 200).endswith("The second part.\nThe third part.")
    assert game.recap_work(force=True) is None


def test_a_recap_does_not_keep_the_marks_of_its_prompt():
    assert prompts.read_recap("(Tess) GM: She wins. [Settled: x.] (Due in ten days.) (Bram) He pays (five gold).", ["Tess", "Bram"]) == (
        "She wins. (Due in ten days.) He pays (five gold).")


def test_a_corrected_story_gets_its_chapter_anew(tmp_path):
    recapper = Script([], ["Gorrak owes Tess ten gold.", "Gorrak owes nothing.", "Gorrak owes a horse."])
    game, db, ids, _seen = table(tmp_path, Script([verdict()]), recapper=recapper)
    turn = game.take_turn(ids.tess, {ids.tess}, "I wait.")
    assert game.renew_recap(force=True)
    gm_actions.edit_story(db, {"turn": turn.id, "text": "The debt is paid."})
    assert store.load_scene(db).recap == "" and game.renew_recap(force=True)
    assert "The debt is paid." in recapper.told[1]
    game.correct(turn.id, "The debt is paid.", "He owes a horse.")
    assert store.load_scene(db).recap == "" and game.renew_recap(force=True)
    assert store.load_scene(db).recap == "Gorrak owes a horse."


def test_a_chapter_has_about_thirty_lines_and_never_none_of_the_story(tmp_path):
    game, db, _ids, _seen = table(tmp_path, Script([]), recapper=Script([], []))
    with db:
        db.executemany("INSERT INTO log (speaker, message, visibility) VALUES ('Tess', ?, 'table')", [("Hm.",)] * 40)
    assert game.recap_work() is None
    with db:
        db.executemany("INSERT INTO log (speaker, message, visibility) VALUES ('GM', ?, 'table')", [("Yes.",)] * 100)
    assert len(game.recap_work()["lines"]) == 41


def test_undo_keeps_the_database_up_to_date(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([verdict()]))
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    copy = sqlite3.connect(game.snapshots._path(1))
    copy.execute("DROP TABLE table_recap")
    copy.commit()
    copy.close()
    game.undo()
    assert db.execute("PRAGMA user_version").fetchone()[0] == version
    assert store.load_scene(db).recap == ""


def test_someone_provoked_stays_an_enemy_when_hidden_for_a_while(tmp_path, no_fight):
    game, db, ids, _seen = table(tmp_path, Script([verdict(checks=[attack(target="Odile")])]), 2)
    game.take_turn(ids.tess, {ids.tess}, "I stab Odile.")
    store.set_present(db, ids.odile, visible=False)
    store.set_present(db, ids.odile)
    assert store.load_scene(db).by_name("Odile").hostile


@pytest.mark.parametrize("action, wanted, place", [
    ("I go outside.", "The street", "The street"),
    ("We travel to Marshford.", "Road to Marshford", "Road to Marshford"),
    ("I follow the goblin tracks.", "The goblin cave", "The goblin cave"),
    ("I go to the tower on the map.", "Tower of Vex", "Tower of Vex"),
    ("I go to the anchor inn.", "The Rusty Anchor", "The Rusty Anchor"),
    ("I sneak after him.", "Lair of Zorblax", "Lair of Zorblax"),
    ("\u6211\u4eec\u53bb\u78e8\u574a", "\u78e8\u574a", "\u78e8\u574a"),
    ("I go on.", "Zorblax", "A new place"),
])
def test_ordinary_travel_works(tmp_path, action, wanted, place):
    move = {"place": wanted, "when": "always", "check": "none"}
    game, db, ids, _seen = table(tmp_path, Script([verdict(move=move, involves=["travel"])]))
    with db:
        db.execute("INSERT INTO table_recap VALUES (1, 'They slept at the Rusty Anchor.', 0)")
    note = db.execute("SELECT id FROM notes").fetchone()["id"]
    store.set_public_text(db, "note", note, "The Tower of Vex lies north.")
    if "Lair" in wanted:
        store.add_fact(db, "Zorblax has a lair.")
        with db:
            db.execute("UPDATE table_facts SET revealed_turn=1")
    game.take_turn(ids.tess, {ids.tess}, action)
    assert store.load_scene(db).location == place


@pytest.mark.parametrize("wanted", ["N/A", "unchanged", "none", "The inn", "Zorblax", ""])
def test_staying_is_no_move(tmp_path, wanted):
    move = {"place": wanted, "when": "always", "check": "none"}
    game, db, ids, _seen = table(tmp_path, Script([verdict(move=move)]))
    game.take_turn(ids.tess, {ids.tess}, "I look around.")
    assert store.load_scene(db).location == "The inn"


def test_the_number_of_a_namesake_does_not_give_away_the_hidden_one(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    real, impostor = (create_character(db, "Aldous", {}, "npc") for _ in range(2))
    store.set_present(db, impostor)
    assert store.load_scene(db).by_id(impostor).name == "Aldous"
    store.set_present(db, real, visible=False)
    assert store.load_scene(db).by_id(impostor).name == "Aldous"
    store.set_present(db, real)
    scene = store.load_scene(db)
    assert (scene.by_id(impostor).name, scene.by_id(real).name) == ("Aldous", "Aldous 2")


def test_one_goblin_in_the_story_does_not_make_every_goblin_present(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([verdict()], ["The Goblin snarls."]))
    for name in ("Goblin", "Goblin", "Goblin Boss"):
        create_character(db, name, {}, "monster")
    game.take_turn(ids.tess, {ids.tess}, "I look.")
    scene = store.load_scene(db)
    assert [p.name for p in scene.people if scene.just_described(p)] == ["Goblin"]


def test_stories_from_before_a_move_no_longer_count(tmp_path):
    move = {"place": "The cellar", "when": "always", "check": "none"}
    script = Script([verdict(), verdict(move=move)], ["Perrin nods.", "It is dark."])
    game, db, ids, _seen = table(tmp_path, script)
    create_character(db, "Perrin", {}, "npc")
    game.take_turn(ids.tess, {ids.tess}, "I look.")
    game.take_turn(ids.tess, {ids.tess}, "I go down to the cellar.")
    scene = store.load_scene(db)
    assert not scene.just_described(scene.by_name("Perrin"))


def test_a_busy_file_takes_the_story_back(tmp_path):
    game, db, ids, seen = table(tmp_path, Script([verdict()], ["One.", "Two."]))
    db.execute("PRAGMA busy_timeout=10")
    other = get_db(game.snapshots.db_path)
    emit = game.emit

    def block(kind, value):
        emit(kind, value)
        if kind == "story" and not other.in_transaction:
            other.execute("BEGIN IMMEDIATE")

    game.emit = block
    with pytest.raises(engine.StoryWaiting, match="busy"):
        game.take_turn(ids.tess, {ids.tess}, "I wait.")
    assert seen[-1] == ("withdrawn", None)
    other.rollback()
    other.close()
    game.emit = emit
    assert game.resume().story == "Two."


def test_nobody_can_write_between_the_comparison_and_the_save(tmp_path, monkeypatch):
    game, db, ids, _seen = table(tmp_path, Script([verdict()]))
    compare = game.snapshots.edited_meanwhile

    def meanwhile(turn_id):
        other = sqlite3.connect(game.snapshots.db_path, timeout=0)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.execute("INSERT INTO notes (title, content) VALUES ('New', 'x')")
        other.close()
        return compare(turn_id)

    monkeypatch.setattr(game.snapshots, "edited_meanwhile", meanwhile)
    game.take_turn(ids.tess, {ids.tess}, "I wait.")


def test_undo_updates_a_copy_from_before_an_app_update(tmp_path, monkeypatch):
    game, db, ids, _seen = table(tmp_path, Script([verdict()]))
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    updated = []
    monkeypatch.setattr(store, "migrate", updated.append)
    game.undo()
    assert updated == [db]


@pytest.mark.parametrize("hp, falls", [(0, 1), (4, 1), (9, 0)])
def test_only_the_last_hit_fells_after_an_edit(tmp_path, hp, falls):
    hits = [attack(), attack(id="c2")]
    script = Script([verdict(checks=hits)], [NoAnswer("busy"), "Told."])
    game, db, ids, _seen = table(tmp_path, script, 15, 1, 15, 1)
    change(db, ids.snikket, hp_current=5)
    store.set_present(db, ids.snikket)
    with pytest.raises(engine.StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I stab Snikket twice.")
    change(db, ids.snikket, hp_current=hp)
    game.resume()
    assert script.told[1].count("Snikket falls") == falls


def test_someone_who_appears_and_leaves_is_gone(tmp_path):
    appears = [{"character": "Snikket", "when": "always", "check": "none"}]
    script = Script([verdict(appears=appears)], ["Snikket laughs and slips away."], {"event": "", "left": ["Snikket"]})
    game, db, ids, _seen = table(tmp_path, script)
    game.take_turn(ids.tess, {ids.tess}, "I look.")
    snikket = store.load_scene(db).by_name("Snikket")
    assert not snikket.here and snikket.place == "The inn"


def test_other_scripts_cost_more():
    assert prompts.estimate_tokens("\u7269" * 300) > 5 * prompts.estimate_tokens("a" * 300)
    assert len(prompts._cut("\u7269" * 300, 300)) <= 51


def test_the_first_goblin_the_players_meet_is_called_goblin(tmp_path, no_fight):
    appears = [{"character": "Goblin 2", "when": "always", "check": "none"}]
    script = Script([
        verdict(checks=[attack(target="Goblin 2")], appears=appears),
        verdict(checks=[attack(target="Goblin")]),
    ])
    game, db, ids, seen = table(tmp_path, script, 15, 1, 15, 1)
    first, second = (
        create_character(db, "Goblin", {"ac": 5, "hp_current": 9, "hp_max": 9}, "monster")
        for _ in range(2)
    )
    for goblin in (first, second):
        store.set_present(db, goblin, visible=False)
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab whatever jumps out.")
    assert "attack on Goblin (" in turn.dice[0]
    assert "Goblin 2" not in script.told[0] + json.dumps([e for e in seen if e[0] != "gm"])
    assert store.load_scene(db).by_id(second).name == "Goblin"
    game.take_turn(ids.tess, {ids.tess}, "I stab the goblin again.")
    assert (data(db, first)["hp_current"], data(db, second)["hp_current"]) == (9, 1)


def test_numbers_stay_when_a_goblin_runs(tmp_path, no_fight):
    hit = verdict(checks=[attack(target="Goblin 2")])
    script = Script([hit, hit], ["Goblin runs away. Goblin 2 snarls."],
                    {"event": "", "left": ["Goblin"]})
    game, db, ids, _seen = table(tmp_path, script, 15, 1, 15, 1)
    first, second = (
        create_character(db, "Goblin", {"ac": 5, "hp_current": 9, "hp_max": 9}, "monster")
        for _ in range(2)
    )
    for goblin in (first, second):
        store.set_present(db, goblin)
    game.take_turn(ids.tess, {ids.tess}, "I stab Goblin 2.")
    assert store.load_scene(db).by_id(second).name == "Goblin 2"
    game.take_turn(ids.tess, {ids.tess}, "I stab Goblin 2.")
    assert (data(db, first)["hp_current"], data(db, second)["hp_current"]) == (9, 1)
    assert not store.load_scene(db).by_id(first).here


def test_numbers_start_again_somewhere_else(tmp_path):
    def go(place, **more):
        return verdict(move={"place": place, "when": "always", "check": "none"}, **more)

    script = Script([go("The old mill"), go("The cellar"), verdict(
        appears=[{"character": "Goblin", "when": "always", "check": "none"}])])
    game, db, ids, _seen = table(tmp_path, script)
    old = create_character(db, "Goblin", {}, "monster")
    store.set_present(db, old)
    game.take_turn(ids.tess, {ids.tess}, "We go to the old mill.")
    assert store.load_scene(db).by_id(old).seen
    game.take_turn(ids.tess, {ids.tess}, "We go to the cellar.")
    assert not store.load_scene(db).by_id(old).seen


def test_every_journey_goes_somewhere(tmp_path):
    def go(place):
        move = {"place": place, "when": "always", "check": "none"}
        return verdict(move=move, involves=["travel"])

    game, db, ids, _seen = table(tmp_path, Script([go("Zorblax"), go("Vexhold"), go("Quorn")]))
    places = []
    for _ in range(3):
        game.take_turn(ids.tess, {ids.tess}, "I go on.")
        places.append(store.load_scene(db).location)
    assert places == ["A new place", "Another place", "A new place"]


@pytest.mark.parametrize("wanted, name", [
    ("Trapdoor to the crypt under the altar", "crypt"),
    ("St. Cuthbert's shrine", "St. Cuthbert's shrine"),
    ("Zorblax's cellar", "cellar"),
    ("\u6cbc\u6cfd\u738b\u7684\u7262\u623f", ""),
    ("The Rusty-Mill's yard", "Mill's yard"),
    ("", ""), ("!!!", ""), ("of the", ""),
])
def test_names_of_places_stay_names(tmp_path, wanted, name):
    db, _path, _ids = campaign(tmp_path)
    with db:
        db.execute("INSERT INTO log (speaker, message, visibility) VALUES "
                   "('GM', '\u6cbc \u6cfd \u738b \u7684 \u7262 \u623f', 'table')")
    safe = prompts._safe_place(wanted, store.load_scene(db), "I visit St. Cuthbert.")
    assert safe.removeprefix("the ") == name


def test_two_people_never_share_a_name(no_fight, tmp_path):
    script = Script(
        [verdict(checks=[attack(target="Goblin 2")],
                 appears=[{"character": "Goblin 2", "when": "always", "check": "none"}]),
         verdict(checks=[attack(target="Goblin")])],
        [NoAnswer("off"), "You hit the goblin. Goblin snarls."])
    game, db, ids, _seen = table(tmp_path, script, 15, 1, 15, 1)
    first, second = (
        create_character(db, "Goblin", {"ac": 5, "hp_current": 9, "hp_max": 9}, "monster")
        for _ in range(2)
    )
    for goblin in (first, second):
        store.set_present(db, goblin, visible=False)
    with pytest.raises(engine.StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I stab whatever jumps out.")
    store.set_present(db, first)
    game.resume()
    scene = store.load_scene(db)
    assert (scene.by_id(second).name, scene.by_id(first).name) == ("Goblin", "Goblin 2")
    game.take_turn(ids.tess, {ids.tess}, "I stab the goblin again.")
    assert (data(db, first)["hp_current"], data(db, second)["hp_current"]) == (9, 1)


def test_a_renamed_person_keeps_the_new_name(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    goblin = create_character(db, "Goblin", {}, "monster")
    orc = create_character(db, "Orc", {}, "monster")
    store.set_present(db, orc)
    with db:
        db.execute("UPDATE characters SET name='Goblin' WHERE id=?", (orc,))
    store.set_present(db, goblin)
    scene = store.load_scene(db)
    assert (scene.by_id(orc).name, scene.by_id(goblin).name) == ("Goblin", "Goblin 2")


def test_breaking_a_door_down_stands_in_the_way():
    move = {"place": "The cellar", "when": "success", "check": "c1"}
    strength = check(kind="ability", ability="str", skill="Perception")
    assert prompts._move_condition(move, [strength], ["travel"]) == move


def go(place):
    return verdict(move={"place": place, "when": "always", "check": "none"}, involves=["travel"])


def test_whoever_waits_somewhere_is_met_there(tmp_path):
    script = Script([go("the old mill"), go("The inn")])
    game, db, ids, _seen = table(tmp_path, script)
    lurker = create_character(db, "Grik", {}, "monster")
    store.set_home(db, ids.snikket, "The old mill")
    store.set_home(db, lurker, "The old mill", hidden=True)
    turn = game.take_turn(ids.tess, {ids.tess}, "We walk to the old mill.")
    assert turn.outcome["appears"] == ["Snikket"] and "Snikket" in script.told[0]
    assert "Grik" not in script.told[0]
    scene = store.load_scene(db)
    assert [p.name for p in scene.visible if not p.party] == ["Snikket"]
    assert scene.by_id(lurker).here and not scene.by_id(lurker).visible
    game.take_turn(ids.tess, {ids.tess}, "We go back to the inn.")
    scene = store.load_scene(db)
    assert [p.name for p in scene.visible if not p.party] == ["Odile"]
    assert scene.by_id(ids.snikket).place == "The old mill" and scene.by_id(lurker).lurks


def test_whoever_is_hidden_stays_hidden_on_a_short_walk(tmp_path):
    script = Script([go("The old mill"), go("Inside the old mill")])
    game, db, ids, _seen = table(tmp_path, script)
    store.set_home(db, ids.snikket, "The old mill")
    with db:
        db.execute("INSERT OR REPLACE INTO world (key, value) VALUES ('location', 'The old mill')")
    store.set_present(db, ids.snikket, visible=False)
    turn = game.take_turn(ids.tess, {ids.tess}, "We walk around the mill.")
    assert "Snikket" not in turn.outcome["appears"]
    turn = game.take_turn(ids.tess, {ids.tess}, "We go inside the mill.")
    person = store.load_scene(db).by_id(ids.snikket)
    assert "Snikket" not in turn.outcome["appears"] and person.here and not person.visible


def test_whoever_went_away_is_met_again_at_home(tmp_path):
    script = Script([verdict(), go("The mill"), go("The inn")], ["Odile hurries out."],
                    {"event": "", "left": ["Odile"]})
    game, db, ids, _seen = table(tmp_path, script)
    store.set_home(db, ids.odile, "The inn")
    for action in ("I wait.", "We go to the mill.", "We go to the inn."):
        script.notes = {"event": "", "left": ["Odile"] if action == "I wait." else []}
        game.take_turn(ids.tess, {ids.tess}, action)
        assert store.load_scene(db).by_id(ids.odile).here is (action == "We go to the inn.")


def test_whoever_was_sent_away_is_not_met_where_the_desk_recorded_them(tmp_path):
    from sakaki_gm.object_graph_db import create_object, create_object_link

    back = [{"character": "Odile", "when": "always", "check": "none"}]
    script = Script([go("The mill"), go("The inn"), verdict(appears=back)])
    game, db, ids, _seen = table(tmp_path, script)
    odile = db.execute("SELECT object_id FROM characters WHERE id=?", (ids.odile,)).fetchone()
    create_object_link(
        db, "located_at", odile["object_id"], create_object(db, "inn", "The inn", "location"))
    store.set_absent(db, ids.odile)
    store.set_home(db, ids.odile, "")
    for action in ("We go to the mill.", "We go to the inn."):
        game.take_turn(ids.tess, {ids.tess}, action)
    assert not store.load_scene(db).by_id(ids.odile).here
    # The story may bring her back, and undo takes that back.
    game.take_turn(ids.tess, {ids.tess}, "I call for Odile.")
    assert store.load_scene(db).by_id(ids.odile).visible
    game.undo()
    assert not store.load_scene(db).by_id(ids.odile).here


@pytest.mark.parametrize("place, home, met", [
    ("old mill", "The old mill", True), ("mill", "The old mill", True),
    ("inside the old mill", "The old mill", True), ("Inside the mill", "The old mill", True),
    ("Inside the old mill", "Inside the old mill", True), ("Under the mill", "Under the mill", True),
    ("Outside the old mill", "Inside the old mill", False), ("Brynn", "The tavern in Brynn", False),
    ("The village", "The village inn", False), ("The town", "The town shop", False),
    ("The village", "The abandoned house in the village", False),
    ("The cellar of the mill", "the mill's cellar", True), ("The main hall", "Main hall", True),
    ("The cellar of the mill", "the cellar of the mill", True),
    ("The old mill's cellar", "The old mill", False), ("The cellar", "The old mill", False),
    ("The inn", "The old mill", False), ("The old inn", "The old mill", False),
    ("The hall", "The main yard", False), ("A new place", "", False), ("", "", False),
    *(("The old mill", home, False) for home in (
        "The old mill's cellar", "Mill tower", "The cellar of the old mill",
        "In the cellar of the old mill", "Under the old mill", "Beneath the floor of the old mill",
        "Behind the altar in the old mill", "The cellar inside the old mill", "Cellar, old mill",
        "The old mill's cellar room", "Old mill cellar (locked)", "Near the old mill",
    )),
])
def test_which_places_are_the_same(place, home, met):
    assert store.same_area(place, home) is met


def test_only_places_are_exits(tmp_path):
    from sakaki_gm.object_graph_db import create_object, create_object_link

    db, _path, ids = campaign(tmp_path)
    create_object(db, "inn", "The inn", "location")
    snikket = db.execute("SELECT object_id FROM characters WHERE id=?", (ids.snikket,)).fetchone()
    inside = {
        "cellar": create_object(db, "cellar", "The cellar", "room"),
        "marsh": create_object(db, "marsh", "The marsh", "region", geography_kind="area"),
        "dagger": create_object(db, "dagger", "Dagger that killed Perrin", "item"),
        "sack": create_object(db, "sack", "Sack of stolen coins", "container"),
        "rune": create_object(db, "rune", "Rune of the marsh king", "clue"),
        "snikket": snikket["object_id"],
    }
    for target in inside.values():
        create_object_link(db, "contains", "inn", target)
    create_object(db, "road", "The marsh road", "road")
    create_object_link(db, "route", "inn", "road")
    create_object_link(db, "route", "inn", "sack")
    assert store.load_scene(db).exits == ["The cellar", "The marsh", "The marsh road"]


@pytest.mark.parametrize("here", [False, True])
def test_the_note_is_asked_only_for_what_it_may_hold(tmp_path, here):
    asked = []

    class Noting(Script):
        def ask_json(self, messages, schema, read, **options):
            if "event" in schema["properties"]:
                asked.append((messages[0]["content"], schema["properties"], options))
            return super().ask_json(messages, schema, read, **options)

    game, db, ids, _seen = table(tmp_path, Noting([verdict()], ["A cup falls."]))
    store.set_present(db, ids.odile, visible=here)
    game.take_turn(ids.tess, {ids.tess}, "I wave.")
    [(rules, properties, options)] = asked
    assert ("left" in properties) is here and ("left:" in rules) is here
    assert options["attempts"] == 1 and options["deadline"] == engine.NOTES_SECONDS


def test_a_note_without_end_is_cut_and_shows_it():
    limit = prompts.notes_schema([])["properties"]["event"]["maxLength"]
    event = prompts.read_notes({"event": ("Tess looks for the lamp. " * 20)[:limit]}, [])["event"]
    assert event.endswith("…") and limit - 5 <= len(event) <= prompts.MOST_EVENT
    assert prompts.read_notes({"event": "Odile gave Tess a key"}, [])["event"] == "Odile gave Tess a key"
