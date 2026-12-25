import json

import pytest
from table_campaign import (
    SECRET, TRAPDOOR, Dice, Script, attack, campaign, check, data, verdict,
)

from sakaki_gm.table import engine, prompts, store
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
        [verdict(checks=[attack()])], ["Snikket falls."],
        {"event": "Tess killed Snikket.", "left": ["Odile"]},
    )
    game, db, ids, seen = table(tmp_path, script, 15, 4)
    store.set_present(db, ids.snikket)
    turn = game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert [kind for kind, _ in seen] == ["dice", "gm", "story", "told"]
    assert "Snikket falls." in script.told[0]
    assert data(db, ids.snikket)["hp_current"] == 0
    assert log(db) == [
        ("Tess", "I stab Snikket."), ("Dice", turn.dice[0]), ("GM", "Snikket falls."),
    ]
    assert store.load_scene(db).by_name("Odile").visible is False
    events = db.execute("SELECT value FROM world WHERE key='events'").fetchone()["value"]
    assert json.loads(events) == ["Tess killed Snikket."]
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
    game.take_turn(ids.tess, {ids.tess}, "We walk to the mill.")
    scene = store.load_scene(db)
    assert scene.location == "The old mill"
    assert [p.name for p in scene.visible] == ["Tess", "Bram", "Snikket"]
    assert "Snikket comes into view" in script.told[0]
    assert "Odile" not in script.told[0]


@pytest.mark.parametrize("die, place", [(2, "The inn"), (18, "The cellar")])
def test_a_failed_sneak_gets_nobody_into_the_cellar(tmp_path, die, place):
    move = {"place": "The cellar", "when": "success", "check": "c1"}
    game, db, ids, _seen = table(tmp_path, Script([verdict(checks=[check()], move=move)]), die)
    game.take_turn(ids.tess, {ids.tess}, "I sneak down.")
    assert store.load_scene(db).location == place


def test_whoever_the_story_just_described_can_be_attacked(tmp_path):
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
    game.take_turn(ids.tess, {ids.tess}, "I use my wand of fireballs.")
    assert "Tess does not have what that needs." in script.told[0]
    assert "trapdoor" not in script.told[0]
    assert "trapdoor" not in json.dumps([e for e in seen if e[0] != "gm"])
    assert ruling not in json.dumps(log(db))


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


def test_damage_counts_from_the_current_hit_points(tmp_path):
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


def test_someone_who_is_down_cannot_act(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([]))
    with db:
        db.execute(
            "UPDATE characters SET data=? WHERE id=?",
            (json.dumps({**data(db, ids.tess), "hp_current": 0}), ids.tess),
        )
    with pytest.raises(engine.TurnRefused, match="is down"):
        game.take_turn(ids.tess, {ids.tess}, "I stand up.")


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
    assert "I wait." in recapper.told[0] and "bell" not in recapper.told[0]
    assert store.load_scene(db).recap == "Tess waited."
    assert game.renew_recap(force=True) is False
    game.undo()


def test_long_campaigns_still_fit(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    with db:
        db.executemany("INSERT INTO notes (title, content) VALUES (?, ?)",
                       [(f"Note {n}", "word " * 2000) for n in range(200)])
        db.executemany("INSERT INTO log (speaker, message, visibility) VALUES ('GM', ?, 'table')",
                       [("story " * 700,) for _ in range(40)])
    scene = store.load_scene(db)
    actor = scene.by_name("Tess")
    outcome = {"possible": True, "refusal": "", "rolls": [], "damage": {}, "facts": [],
               "appears": [], "move_to": ""}
    for messages in (
        prompts.referee_messages(scene, actor, {"Tess"}, "I wait."),
        prompts.story_messages(scene, actor, "I wait.", outcome, [], None),
    ):
        size = sum(prompts.estimate_tokens(m["content"]) for m in messages)
        assert size <= prompts.PROMPT_TOKENS + 1
        assert "I wait." in messages[1]["content"]
