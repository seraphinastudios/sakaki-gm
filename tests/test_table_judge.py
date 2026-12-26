"""The second pair of eyes: a judge beside the referee, and a checker behind the story."""
import json
import threading
import time

import pytest
from table_campaign import Pair, attack, change, check, data, no_fight, sees, table, verdict

from sakaki_gm.table import engine, judge, prompts, rules, store
from sakaki_gm.table.prompts import InvalidAnswer
from sakaki_gm.table.teller import NoAnswer


@pytest.fixture(autouse=True)
def soon(monkeypatch):
    monkeypatch.setattr(engine, "JUDGE_SECONDS", 1)
    monkeypatch.setattr(engine, "CHECK_SECONDS", 1)


def play(tmp_path, script, *dice, foe=True):
    game, db, ids, seen = table(tmp_path, script, *dice)
    game.played = {ids.tess, ids.bram}
    if foe:
        store.set_present(db, ids.snikket)
    return game, db, ids, seen


def go(place, **more):
    return verdict(move={"place": place, "when": "always", "check": "none"}, involves=["travel"], **more)


def slip(sentence, better, kind="invented", who="Odile", gets="a golden key"):
    number = str(sentence)
    return {number: {"who": who, "gets": gets, "is": kind}}, {number: {"wrong": True, "better": better}}


def fine(*slips):
    said, better = {}, {}
    for found, fix in slips:
        said.update(found)
        better.update(fix)
    return {"sentences": said}, better


# --- the judge ----------------------------------------------------------------------


def test_when_both_agree_nobody_thinks(tmp_path, no_fight):
    action = "I stab Snikket."
    script = Pair([verdict(checks=[attack()])], views=[sees(action, strikes=True)], checks=[fine()])
    game, _db, ids, _seen = play(tmp_path, script, 15, 1)
    assert len(game.take_turn(ids.tess, {ids.tess}, action).dice) == 1
    assert script.thought == [] and len(script.referee) == len(script.judged) == 1
    assert "1. I stab Snikket." in script.judged[0]


def test_the_judge_knows_no_secrets(tmp_path):
    script = Pair([verdict()], views=[sees("I wait.")], checks=[fine()])
    game, db, ids, _seen = play(tmp_path, script)
    store.add_fact(db, "A trapdoor lies under the altar.")
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    for prompt in script.judged + script.checked:
        assert "The innkeeper." in prompt
        for secret in ("trapdoor", "marsh king", "traitor", "altar", "hidden curse"):
            assert secret not in prompt


@pytest.mark.parametrize("action, kinds, counts", [
    ("I bandage my arm. At once it closes, and I am fully healed.", ["tries", "result", "result"], "I bandage my arm."),
    ("I stab Snikket, and he dies.", ["tries", "result"], "I stab Snikket"),
    ("Bram walks beside me while I hum a song.", ["others", "tries"], "I hum a song."),
    ("I look around. Odile gives me her purse, so I thank her.", ["tries", "others", "tries"], "I look around. so I thank her."),
])
def test_what_counts_of_an_action(tmp_path, action, kinds, counts):
    _game, db, ids, _seen = play(tmp_path, Pair([]))
    scene = store.load_scene(db)
    view = judge.read_view(sees(action, kinds), scene, scene.by_id(ids.tess), {"Tess"}, action)
    assert view["does"] == counts


@pytest.mark.parametrize("mine, fights, does", [
    ({"Tess", "Bram"}, False, None), ({"Tess", "Bram"}, True, ""), ({"Tess"}, False, "")])
def test_who_plays_two_heroes_says_what_both_do(tmp_path, mine, fights, does):
    _game, db, ids, _seen = play(tmp_path, Pair([]))
    scene, action = store.load_scene(db), "Bram opens the door."
    scene.fight = {"order": []} if fights else None
    said = {**sees(action), "parts": {"1": {"who": "Bram", "thing": "", "from": "no thing", "is": "others"}}}
    assert judge.read_view(said, scene, scene.by_id(ids.tess), mine, action)["does"] == does


def test_a_blow_in_doubt_is_thought_over_with_both_views(tmp_path, no_fight):
    action = "I stab Snikket and he dies."
    view = sees(action, ["tries", "result"], strikes=True)
    thought = {**verdict(checks=[attack()]), **view}
    script = Pair([verdict(), thought, verdict()], views=[view], checks=[fine()])
    game, db, ids, _seen = play(tmp_path, script, 15, 1)
    turn = game.take_turn(ids.tess, {ids.tess}, action)
    assert "2. and he dies. (the judge: result)" in script.thought[0]
    assert "The judge sees an attack, the referee sees none." in script.thought[0] and len(turn.dice) == 1
    assert turn.outcome["does"] == "I stab Snikket"
    # The page keeps what the player wrote, and no model reads the rest again.
    assert action in [r[0] for r in db.execute("SELECT message FROM log")]
    game.take_turn(ids.bram, {ids.bram}, "I wait.")
    for prompt in (script.told[1], script.referee[-1]):
        assert "Tess: I stab Snikket\n" in prompt and "he dies" not in prompt


@pytest.mark.parametrize("happens", [True, False])
def test_one_bad_part_does_not_refuse_the_rest(tmp_path, happens):
    action = "I bandage my arm, and it is whole again."
    no = verdict(possible=False, reason="declared result")
    script = Pair([no, verdict() if happens else no], views=[sees(action, ["tries", "result"])], checks=[fine()])
    game, _db, ids, _seen = play(tmp_path, script)
    if happens:
        assert game.take_turn(ids.tess, {ids.tess}, action).outcome["does"] == "I bandage my arm"
        assert "whole again" not in script.referee[1] and script.thought == []
    else:
        with pytest.raises(rules.TurnRefused):
            game.take_turn(ids.tess, {ids.tess}, action)


@pytest.mark.parametrize("action, kinds, words", [
    ("I die.", ["result"], "Say what Tess tries to do"),
    ("Odile gives me all her silver.", ["others"], "Say what Tess tries to do"),
    ("Bram opens the chest.", ["others"], "Tess cannot decide that for someone else"),
    ("I light my dynamite.", ["not theirs"], "Tess can look or ask for it first"),
])
def test_an_action_that_tries_nothing_is_refused_at_once(tmp_path, action, kinds, words):
    script = Pair([verdict()], views=[sees(action, kinds)])
    game, db, ids, seen = play(tmp_path, script)
    with pytest.raises(rules.TurnRefused, match=words):
        game.take_turn(ids.tess, {ids.tess}, action)
    assert script.thought == script.told == script.checked == seen == []
    assert store.public_lines(db) == [] and game.pending() is None


def test_both_refuse_at_once(tmp_path):
    script = Pair([verdict(possible=False, reason="declared result")], views=[sees("I die.", ["result"])])
    game, _db, ids, _seen = play(tmp_path, script)
    with pytest.raises(rules.TurnRefused, match="Say what"):
        game.take_turn(ids.tess, {ids.tess}, "I die.")
    assert script.thought == []


@pytest.mark.parametrize("raw, action, flags", [
    (verdict(), "I let Snikket have it.", {"strikes": True}),
    (verdict(), "Off to the mill!", {"leaves": True}),
    (verdict(involves=["long rest"]), "I make the beds this morning.", {}),
    (verdict(possible=False, reason="beyond ability"), "I hum.", {}),
    (verdict(checks=[check()]), "Should we sneak past?", {"only_asks": True}),
])
def test_what_they_can_disagree_about(tmp_path, raw, action, flags):
    script = Pair([raw, {**verdict(), **sees(action)}], views=[sees(action, **flags)], checks=[fine()])
    game, _db, ids, _seen = play(tmp_path, script)
    assert game.take_turn(ids.tess, {ids.tess}, action).dice == []
    assert len(script.thought) == 1


def test_a_part_that_does_not_count_is_left_out_at_once(tmp_path):
    action = "I look around and find a ruby."
    script = Pair([verdict()], views=[sees(action, ["tries", "result"])], checks=[fine()])
    game, _db, ids, _seen = play(tmp_path, script)
    assert game.take_turn(ids.tess, {ids.tess}, action).outcome["does"] == "I look around"
    assert script.thought == [] and "ruby" not in script.told[0]


def test_the_judge_helps_a_referee_who_sees_blows_everywhere(tmp_path):
    action = "While Snikket looks away, I hum."
    blind = verdict(involves=["attack"])  # and names no blow, twice
    script = Pair([blind, {**blind, **sees(action)}], views=[sees(action)], checks=[fine()])
    ask = script.ask_json

    def twice(messages, schema, read, **options):
        if "reaction" in schema["properties"] and not options.get("think"):
            with pytest.raises(InvalidAnswer):
                read(blind)
            while not script.judged:
                time.sleep(0.01)
            time.sleep(0.05)
        return ask(messages, schema, read, **options)

    script.ask_json = twice
    game, _db, ids, _seen = play(tmp_path, script)
    assert game.take_turn(ids.tess, {ids.tess}, action).dice == []


@pytest.mark.parametrize("strikes", [False, True])
def test_the_judge_saves_a_turn_the_referee_could_not_settle(tmp_path, strikes):
    script = Pair([], views=[sees("I hum at Snikket.", strikes=strikes)], checks=[fine()])
    ask = script.ask_json

    def stuck(messages, schema, read, **options):
        if "reaction" in schema["properties"]:
            with pytest.raises(InvalidAnswer):
                read(verdict(involves=["attack"]))
            time.sleep(0.1)
            raise NoAnswer("server gone")
        return ask(messages, schema, read, **options)

    script.ask_json = stuck
    game, _db, ids, _seen = play(tmp_path, script)
    if strikes:
        with pytest.raises(NoAnswer):
            game.take_turn(ids.tess, {ids.tess}, "I hum at Snikket.")
    else:
        assert game.take_turn(ids.tess, {ids.tess}, "I hum at Snikket.").dice == []


def test_a_journey_that_only_the_referee_sees_is_dropped_at_once(tmp_path):
    action = "We take a room upstairs."
    script = Pair([go("The upstairs room")], views=[sees(action)], checks=[fine()])
    game, db, ids, _seen = play(tmp_path, script)
    game.take_turn(ids.tess, {ids.tess}, action)
    assert store.load_scene(db).location == "The inn" and script.thought == []


def test_the_judge_sees_a_rest(tmp_path):
    script = Pair([verdict()], views=[sees("I sleep.", sleeps="the night")], checks=[fine()])
    game, db, ids, _seen = play(tmp_path, script, foe=False)
    change(db, ids.tess, hp_current=3)
    game.take_turn(ids.tess, {ids.tess}, "I sleep.")
    assert script.thought == []
    assert data(db, ids.tess)["hp_current"] == 15


def test_a_blow_that_only_the_referee_sees_is_dropped_at_once(tmp_path):
    script = Pair([verdict(checks=[attack(target="Odile")])],
                  views=[sees("I roar at everybody.")], checks=[fine()])
    game, _db, ids, _seen = play(tmp_path, script)
    assert game.take_turn(ids.tess, {ids.tess}, "I roar at everybody.").dice == [] and script.thought == []


@pytest.mark.parametrize("action, blows", [
    ("I draw my dagger and attack Snikket the goblin.", 1), ("I hit him.", 1),
    ("I offer Snikket some cheese.", 0), ("I say: “Hit Snikket!”", 0),
])
def test_a_plain_blow_at_an_enemy_counts_although_the_judge_missed_it(tmp_path, no_fight, action, blows):
    script = Pair([verdict(checks=[attack()])], views=[sees(action)], checks=[fine()])
    game, _db, ids, _seen = play(tmp_path, script, 15, 1)
    assert len(game.take_turn(ids.tess, {ids.tess}, action).dice) == blows and script.thought == []


def test_to_ask_somebody_of_the_story_is_a_deed(tmp_path):
    action = "Odile, please come with us."
    joins = verdict(checks=[check(skill="Persuasion", target="Odile")])
    script = Pair([joins], views=[sees(action, only_asks=True)], checks=[fine()])
    game, _db, ids, _seen = play(tmp_path, script, 12, foe=False)
    assert len(game.take_turn(ids.tess, {ids.tess}, action).dice) == 1 and script.thought == []


@pytest.mark.parametrize("part, kind", [
    ({"thing": "key", "sort": "key", "from": "no thing", "gets": "golden key"}, "result"),
    ({"thing": "scroll", "sort": "everyday", "from": "carries", "gets": "scroll"}, "result"),
    ({"thing": "Dagger", "sort": "weapon", "from": "carries", "gets": "Dagger"}, "tries"),
    ({"thing": "sword", "sort": "weapon", "from": "story", "gets": "sword"}, "tries"),
    ({"thing": "poker", "sort": "weapon", "from": "plain", "gets": "poker"}, "tries"),
    ({"thing": "key", "sort": "treasure or map", "from": "plain", "gets": "golden key"}, "result"),
    ({"thing": "stone", "sort": "everyday", "from": "nowhere", "gets": "none"}, "tries"),
    ({"thing": "dynamite", "sort": "weapon", "from": "nowhere", "gets": ""}, "not theirs"),
])
def test_what_the_player_makes_up(tmp_path, part, kind):
    _game, db, ids, _seen = play(tmp_path, Pair([]))
    scene, action = store.load_scene(db), "I take it out."
    said = {**sees(action), "parts": {"1": {"who": "I", "is": "tries", **part}}}
    tess = scene.by_id(ids.tess)
    tess.items = [{"name": "Dagger"}]
    assert judge.read_view(said, scene, tess, {"Tess"}, action)["parts"] == [kind]


@pytest.mark.parametrize("view", [NoAnswer("busy"), {"parts": 3}, {}, lambda: time.sleep(0.5) or sees("I wait.")])
def test_without_the_judge_the_referee_decides_alone(tmp_path, monkeypatch, view):
    monkeypatch.setattr(engine, "JUDGE_SECONDS", 0.1)
    script = Pair([verdict(checks=[check()])], views=[view], checks=[fine()])
    game, _db, ids, _seen = play(tmp_path, script, 12)
    before = time.monotonic()
    assert len(game.take_turn(ids.tess, {ids.tess}, "I hide.").dice) == 1
    assert script.thought == [] and script.cancelled and time.monotonic() - before < 0.45


# --- the checker --------------------------------------------------------------------------


STORY = "Tess looks around. Odile gives her a golden key. “Who are you?” she asks."


def test_a_slip_is_put_right_before_the_notes_and_the_save(tmp_path):
    script = Pair([verdict()], [STORY], {"event": "Tess met Odile.", "left": []},
                  checks=[fine(slip(2, "Odile gives her a tired look."))])
    game, db, ids, seen = play(tmp_path, script)
    turn = game.take_turn(ids.tess, {ids.tess}, "I look around.")
    assert turn.story == "Tess looks around. Odile gives her a tired look. “Who are you?” she asks."
    kinds = [kind for kind, _ in seen]
    assert kinds.index("told") < kinds.index("corrected") and kinds.count("corrected") == 1
    assert dict(seen)["corrected"]["changed"] == ["Odile gives her a tired look."]
    assert "golden key" not in script.noted[0] and "2. Odile gives her a golden key." in script.checked[0]
    assert "golden key" not in json.dumps([dict(r) for r in db.execute("SELECT message FROM log")])
    # Undo and telling again work as before, with a check of its own.
    row = dict(db.execute("SELECT * FROM table_turns").fetchone())
    game.undo()
    script.checks.append(fine())
    game.store_again(row)
    assert game.resume().story == STORY and len(script.checked) == 2


@pytest.mark.parametrize("slips", [
    [slip(9, "Nothing.")], [slip(2, "Odile nods 3 times.")], [slip(2, "Perrin gives her a look.")],
    [slip(2, "Odile, once the queen of a far land, gives her a look, and then she tells the whole long story of it.")],
    [slip(1, "", "moved"), slip(2, "", "moved"), slip(3, "", "moved")], [slip(3, "“Who are you? she asks.")], [slip(2, "Odile nods.\"")], [slip(2, "Odile")],
    [slip(2, "Snikket falls down dead.")], [({"2": 3}, {}), ({"3": {"is": "invented"}}, {})],
    [(slip(2, "")[0], {"2": {"wrong": False, "better": "No."}})],
    [(slip(2, "")[0], {"2": 3})],
    [slip(2, "Odile nods.", gets="the innkeeper")], [slip(2, "Odile nods.", "fine")],
    [slip(2, "Tess nods.", "absent")], [slip(3, "", gets="you")],
])
def test_a_checker_that_is_wrong_itself_changes_nothing(tmp_path, slips):
    script = Pair([verdict()], [STORY], checks=[fine(*slips)])
    game, _db, ids, seen = play(tmp_path, script)
    assert game.take_turn(ids.tess, {ids.tess}, "I look around.").story == STORY
    assert "corrected" not in dict(seen)


@pytest.mark.parametrize("answer", [NoAnswer("busy"), {"sentences": 3}, (fine(slip(2, ""))[0], None)])
def test_without_the_checker_the_turn_goes_on(tmp_path, answer):
    script = Pair([verdict()], [STORY], {"event": "Tess met Odile.", "left": []}, checks=[answer])
    game, db, ids, _seen = play(tmp_path, script)
    assert game.take_turn(ids.tess, {ids.tess}, "I look.").story == STORY
    assert "Tess met Odile." in db.execute("SELECT value FROM world WHERE key='events'").fetchone()[0]


class Late:
    """An answer that comes when the test says so."""

    def __init__(self, answer):
        self.answer, self.go = answer, threading.Event()

    def __call__(self):
        self.go.wait(5)
        return self.answer


def test_a_thing_that_was_left_in_goes_with_its_sentence(tmp_path):
    script = Pair([verdict()], [STORY], checks=[fine(slip(2, "Odile gives Tess a key."))])
    game, _db, ids, _seen = play(tmp_path, script)
    assert game.take_turn(ids.tess, {ids.tess}, "I look.").story == "Tess looks around. “Who are you?” she asks."
    assert "whatever the player wishes: a golden key" in script.fixed[0]


def late(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "CHECK_SECONDS", 0.05)
    answer = Late(fine(slip(2, "Odile gives her a tired look.")))
    script = Pair([verdict()] * 2, [STORY, "Fine."], {"event": "Odile gave Tess a key.", "left": []}, checks=[answer])
    game, db, ids, seen = play(tmp_path, script)
    works, came = [], threading.Event()
    game.later = lambda work: (works.append(work), came.set())
    game.take_turn(ids.tess, {ids.tess}, "I look.")
    return game, db, ids, seen, answer, works, came


def test_a_late_correction_still_arrives(tmp_path, monkeypatch):
    game, db, _ids, seen, answer, works, came = late(tmp_path, monkeypatch)
    # Nothing of a story that nobody checked goes into the notes.
    events = db.execute("SELECT value FROM world WHERE key='events'").fetchone()
    assert not events or "key" not in events["value"]
    assert works == [] and store.public_lines(db)[-1]["message"] == STORY
    answer.go.set()
    assert came.wait(2)
    works[0]()
    assert "tired look" in store.public_lines(db)[-1]["message"] and "corrected" in dict(seen)
    assert store.public_lines(db)[-1]["actor"] == "Tess"  # the turn and its line still belong together
    game.undo()  # and this was no edit of the Game Master's
    assert store.public_lines(db) == []


@pytest.mark.parametrize("meanwhile", ["undo", "turn", "edit"])
def test_a_late_correction_never_touches_what_came_after(tmp_path, monkeypatch, meanwhile):
    game, db, ids, seen, answer, works, came = late(tmp_path, monkeypatch)
    answer.go.set()
    assert came.wait(2)  # on its way when something else happens
    if meanwhile == "undo":
        game.undo()
    elif meanwhile == "turn":
        game.take_turn(ids.tess, {ids.tess}, "I wait.")
    else:
        with db:
            db.execute("UPDATE table_turns SET story='Other.'")
    before = [tuple(row) for row in db.execute("SELECT * FROM log")]
    works[0]()
    assert [tuple(row) for row in db.execute("SELECT * FROM log")] == before and "corrected" not in dict(seen)


def test_the_next_turn_ends_a_check_that_still_runs(tmp_path, monkeypatch):
    game, _db, ids, _seen, answer, works, _came = late(tmp_path, monkeypatch)
    before = game.teller.cancelled
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    assert game.teller.cancelled > before and game._check is None
    answer.go.set()


def test_an_edit_before_a_late_correction_is_still_an_edit(tmp_path, monkeypatch):
    game, db, ids, _seen, answer, works, came = late(tmp_path, monkeypatch)
    change(db, ids.bram, hp_current=1)
    answer.go.set()
    assert came.wait(2)
    works[0]()
    with pytest.raises(engine.ChangedSinceTurn):
        game.undo()


def test_sentences_together_are_the_story():
    for story in (STORY, "One.  Two… “Three!” Four", "No end", "“A. B.” C.\n\nD."):
        assert "".join(judge.sentences(story)) == story
    assert len(judge.sentences(STORY)) == 3


def test_the_end_of_a_long_story_reaches_every_reader(tmp_path):
    script = Pair([verdict()], ["Fine."], views=[sees("I wait.")], checks=[fine()])
    game, db, ids, _seen = play(tmp_path, script)
    with db:
        for text in ("Old. " * 600, "Middle. " * 300 + "The bell lies on the table."):
            db.execute("INSERT INTO log (speaker, message) VALUES ('GM', ?)", (text,))
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    for asked in (script.judged[0], script.checked[0]):
        assert "The bell lies on the table." in asked and "Old." not in asked
    assert prompts.newest(["x" * 90, "end"], 50) == "end" and prompts.newest(["x" * 90], 50) == "x" * 90


# --- asking somebody along ------------------------------------------------------------------


JOINS = {"person": "Odile", "change": "joins", "when": "always", "check": "none"}


@pytest.mark.parametrize("raw, roll, joins", [
    (verdict(), 15, True), (verdict(), 14, False),
    (verdict(party_change=JOINS), 10, True), (verdict(party_change=JOINS), 9, False),  # they gladly would
])
def test_whoever_is_asked_along_answers_by_the_dice(tmp_path, raw, roll, joins):
    action = "Odile, come with us."
    script = Pair([raw], views=[sees(action, ["others"], speaks_to="Odile", invites="Odile")], checks=[fine()])
    game, _db, ids, _seen = play(tmp_path, script, roll)
    turn = game.take_turn(ids.tess, {ids.tess}, action)
    assert action in script.told[0]
    assert len(turn.dice) == 1 and turn.outcome["party_change"]["change"] == ("joins" if joins else "declines")
    assert ("says no, or not now" in script.told[0]) is not joins
    assert ("Nobody joins the party in this part" in script.checked[0]) is not joins


def test_nobody_joins_whom_nobody_asked(tmp_path):
    action = "I ask Odile about the bell."
    script = Pair([verdict(party_change=JOINS)], views=[sees(action, speaks_to="Odile")], checks=[fine()])
    game, _db, ids, _seen = play(tmp_path, script)
    assert game.take_turn(ids.tess, {ids.tess}, action).outcome["party_change"] is None


def test_a_story_that_lets_somebody_join_anyway_is_put_right(tmp_path):
    story = "Tess asks. Odile nods and says he will come along. The fire burns low."
    script = Pair([verdict()], [story], checks=[fine(slip(2, "Odile shakes his head.", "joins", gets=""))])
    game, _db, ids, _seen = play(tmp_path, script)
    assert game.take_turn(ids.tess, {ids.tess}, "I ask.").story == "Tess asks. Odile shakes his head. The fire burns low."


# --- captives -------------------------------------------------------------------------------


def captive(db, who, **state):
    store.set_present(db, who)
    if state:
        with db:
            store.put_state(db, who, state)
    else:
        change(db, who, hp_current=0)


def person(db, who):
    return store.load_scene(db).by_id(who)


@pytest.mark.parametrize("state", [{}, {"surrendered": True}])
def test_the_judge_sees_who_is_taken_along_and_let_go(tmp_path, state):
    first, last = "I bring our prisoner along.", "I let the goblin go."
    script = Pair([verdict(), verdict(), verdict()], views=[
        sees(first, captives={"Snikket": "taken"}), sees("I wait.", captives={"Snikket": "no change"}),
        sees(last, captives={"Snikket": "let go"})], checks=[fine()] * 3)
    game, db, ids, _seen = play(tmp_path, script, foe=False)
    captive(db, ids.snikket, **state)
    game.take_turn(ids.tess, {ids.tess}, first)
    assert person(db, ids.snikket).along
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    assert person(db, ids.snikket).along
    assert game.take_turn(ids.tess, {ids.tess}, last).outcome["let_go"] == ["Snikket"]
    assert not person(db, ids.snikket).along


def test_an_enemy_on_their_feet_is_not_carried_off(tmp_path):
    action = "I carry Snikket away."
    view = sees(action, captives={"Snikket": "taken"})
    game, _db, ids, _seen = play(tmp_path, Pair([verdict()] * 2, views=[view]))
    game.teller.verdicts[1] = {**verdict(), **view}
    with pytest.raises(rules.TurnRefused):
        game.take_turn(ids.tess, {ids.tess}, action)
    assert "will not let that happen" in game.teller.thought[0]


# --- journeys, secrets and things ------------------------------------------------------------


@pytest.mark.parametrize("action, goes", [
    ("We walk over to the mill and look for the miller.", True), ("I look around for the miller.", False),
    ("“The mill is far,” I say.", False),
])
def test_a_journey_to_a_known_place_needs_no_judge(tmp_path, action, goes):
    script = Pair([go("The mill"), go("The inn"), go("The mill")],
                  views=[sees("On.", leaves=True), sees("On.", leaves=True), sees(action)])
    game, db, ids, _seen = play(tmp_path, script, foe=False)
    game.take_turn(ids.tess, {ids.tess}, "To the mill!")
    game.take_turn(ids.tess, {ids.tess}, "To the inn!")
    game.take_turn(ids.tess, {ids.tess}, action)
    assert (store.load_scene(db).location == "The mill") is goes


@pytest.mark.parametrize("roll, learns", [(15, True), (2, False)])
def test_a_secret_that_needs_a_roll_gets_one(tmp_path, roll, learns):
    action = "I ask Odile about the altar."
    script = Pair([], views=[sees(action, speaks_to="Odile")], checks=[fine()])
    game, db, ids, _seen = play(tmp_path, script, roll, foe=False)
    store.add_fact(db, "A trapdoor lies under the altar.", needs_roll=True)
    fact = next(iter(prompts.open_facts(store.load_scene(db))))
    script.verdicts.append(verdict(involves=["talk"], reveals=[{"fact": fact, "when": "always", "check": "none"}]))
    turn = game.take_turn(ids.tess, {ids.tess}, action)
    assert len(turn.dice) == 1 and bool(turn.outcome["facts"]) is learns


def thing(name, change="gets", **more):
    return {"thing": name, "change": change, "when": "always", "check": "none", **more}


def test_a_thing_of_the_story_is_kept_and_given_away(tmp_path):
    take, give = "I take the bell.", "I give Odile the bell."
    script = Pair([verdict(), verdict(item=thing("silver bell")), verdict(), verdict(item=thing("silver bell", "gives"))],
                  ["A silver bell stands on the table.", "Fine.", "Fine.", "Fine."],
                  views=[sees("I look."), sees(take), sees("I wait."), sees(give, speaks_to="Odile")], checks=[fine()] * 4)
    game, db, ids, _seen = play(tmp_path, script, foe=False)
    game.take_turn(ids.tess, {ids.tess}, "I look.")
    turn = game.take_turn(ids.tess, {ids.tess}, take)
    has = lambda: [i["name"] for i in person(db, ids.tess).items]  # noqa: E731
    assert "silver bell" in has() and "Tess has now: silver bell." in script.told[1]
    game.undo()
    assert "silver bell" not in has()
    script.verdicts.insert(0, verdict(item=thing("silver bell")))
    script.views.insert(0, sees(take))
    game.take_turn(ids.tess, {ids.tess}, take)
    game.take_turn(ids.tess, {ids.tess}, "I wait.")
    assert "Tess still has: silver bell." in script.told[3]
    game.take_turn(ids.tess, {ids.tess}, give)
    assert "silver bell" not in has() and turn.outcome["item"]["who"] == "Tess"


@pytest.mark.parametrize("name", ["golden crown", "none", ""])
def test_nobody_gets_a_thing_that_no_story_knows(tmp_path, name):
    action = "I take the golden crown."
    game, db, ids, _seen = play(tmp_path, Pair([verdict(item=thing(name))], views=[sees(action)], checks=[fine()]))
    game.take_turn(ids.tess, {ids.tess}, action)
    assert len(person(db, ids.tess).items) == 1


def test_a_grip_is_no_blow_also_when_the_judge_sees_none(tmp_path, no_fight):
    action = "I grab Snikket and wrestle him down."
    script = Pair([verdict(checks=[attack()])], views=[sees(action)], checks=[fine()])
    game, _db, ids, _seen = play(tmp_path, script, 18, 2)
    turn = game.take_turn(ids.tess, {ids.tess}, action)
    assert turn.outcome["rolls"][0]["kind"] != "attack" and turn.dice


@pytest.mark.parametrize("part", [
    {"is": "tries", "who": "I", "thing": "sleeping potion", "from": "nowhere", "sort": "everyday"},
    {"is": "tries", "who": "I", "thing": "bottle", "from": "carries", "sort": "everyday", "gets": "a healing potion"},
])
def test_a_potion_is_never_everyday(tmp_path, part):
    _game, db, ids, _seen = play(tmp_path, Pair([]))
    scene = store.load_scene(db, {ids.tess})
    assert judge._kind(part, scene, scene.by_id(ids.tess), {"Tess"}, "I take it out.") != "tries"


def test_too_many_steps_are_told_in_two_turns(tmp_path):
    game, _db, ids, _seen = play(tmp_path, Pair([]))
    with pytest.raises(rules.TurnRefused, match="a lot at once"):
        game.take_turn(ids.tess, {ids.tess}, "I walk on. " * (prompts.MAX_PARTS + 1))


# --- what the checker finds without the editor ------------------------------------------------


def told(tmp_path, story, *slips, raw=None, dice=(), action="I look around.", ready=None):
    script = Pair([raw or verdict()], [story], checks=[fine(*slips)])
    game, db, ids, seen = play(tmp_path, script, *dice)
    if ready:
        ready(db, ids)
    return game.take_turn(ids.tess, {ids.tess}, action).story, script


def test_the_words_of_another_players_hero_just_go(tmp_path):
    story = "Tess looks around. Bram grins. “I take the left door,” Bram says. “Follow me!” The floor creaks. Odile coughs."
    found, script = told(tmp_path, story, slip(3, "", "fine", "Bram"), slip(4, "", "fine", "Bram"))
    assert found == "Tess looks around. Bram grins. The floor creaks. Odile coughs." and script.fixed == []


def test_whoever_was_left_behind_goes_with_their_words(tmp_path):
    story = "Tess looks around. Perrin waves from the door. “Wait for me!” The floor creaks. Odile coughs."
    found, _script = told(tmp_path, story, slip(2, "Perrin waves again.", "absent", "Perrin"))
    assert found == "Tess looks around. The floor creaks. Odile coughs."


def test_whoever_fell_does_nothing_more(tmp_path, no_fight):
    story = "Tess stabs. Snikket falls to the floor. Snikket lifts his dagger again. Odile coughs."
    found, script = told(tmp_path, story, slip(3, "", "fine", "Snikket"),
                         raw=verdict(checks=[attack()]), dice=(15, 4), action="I stab Snikket.")
    assert "lifts his dagger" not in found and "lies unconscious by now" in script.fixed[0]


@pytest.mark.parametrize("better", ["Bram gives her a look.", "“Who are you?” she asks."])
def test_a_correction_gives_no_deed_to_another_and_says_nothing_twice(tmp_path, better):
    found, _script = told(tmp_path, STORY, slip(2, better))
    assert found.count("Who are you") == 1 and "Bram" not in found


def test_a_story_told_twice_is_told_anew(tmp_path):
    script = Pair([verdict()] * 2, [STORY, STORY, "Odile puts down his cup."], checks=[fine()] * 2)
    game, _db, ids, seen = play(tmp_path, script)
    game.take_turn(ids.tess, {ids.tess}, "I look.")
    assert game.take_turn(ids.tess, {ids.tess}, "I look.").story == "Odile puts down his cup."
    assert "golden key" in script.told[1] and "golden key" not in script.told[2]
    assert [kind for kind, _ in seen].count("withdrawn") == 1


def test_without_a_second_story_the_first_one_stays(tmp_path):
    script = Pair([verdict()] * 2, [STORY, STORY, NoAnswer("busy")], checks=[fine()] * 2)
    game, _db, ids, _seen = play(tmp_path, script)
    game.take_turn(ids.tess, {ids.tess}, "I look.")
    assert game.take_turn(ids.tess, {ids.tess}, "I look.").story == STORY


def test_a_refused_action_leaves_the_late_check_alone(tmp_path, monkeypatch):
    game, db, ids, seen, answer, works, came = late(tmp_path, monkeypatch)
    assert game.teller.noted == []  # the notes wait for no model behind the check
    game.teller.verdicts[0] = verdict(possible=False, reason="not possible here")
    with pytest.raises(rules.TurnRefused):
        game.take_turn(ids.tess, {ids.tess}, "I fly.")
    answer.go.set()
    assert came.wait(2)
    works[0]()
    assert "tired look" in store.public_lines(db)[-1]["message"] and dict(seen)["corrected"]["late"]


@pytest.mark.parametrize("raw, dice, words", [
    (verdict(checks=[check(skill="Intimidation", target="Snikket", inflicts="surrender")]), (20,),
     "is shaken, but does not give up"),
])
def test_a_threat_that_only_frightens_says_so(tmp_path, no_fight, raw, dice, words):
    action = "I shout at Snikket to give up."
    game, _db, ids, _seen = play(tmp_path, Pair([raw], views=[sees(action, speaks_to="Snikket")]), *dice)
    turn = game.take_turn(ids.tess, {ids.tess}, action)
    assert words in game.teller.told[0] and turn.dice


def test_a_captive_who_wakes_is_still_a_captive(tmp_path):
    action = "I pour the potion between the goblin's lips."
    script = Pair([verdict(captives={"Snikket": "no change"})], views=[sees(action)], checks=[fine()])
    game, db, ids, _seen = play(tmp_path, script, foe=False)
    captive(db, ids.snikket)
    with db:
        store.put_state(db, ids.snikket, {"along": True})
    scene = store.load_scene(db, {ids.tess})
    run = rules.Run(scene, game.rng)
    run.tally.hp[ids.snikket] = 3
    rules._take_along(run, None)
    assert run.tally.surrendered(scene.by_id(ids.snikket)) and run.outcome["along"] == ["Snikket"]


def test_what_three_stories_said_is_worn_out(tmp_path):
    _game, db, _ids, _seen = play(tmp_path, Pair([]))
    lines = [{"speaker": "GM", "message": f"{who} answers with a mix of fear and hope."} for who in ("Tess", "Bram", "Odile")]
    assert any("mix of" in worn for worn in prompts._fresh(lines, store.load_scene(db))[1])


def test_a_hero_who_talks_as_he_or_she_is_found_too(tmp_path):
    story = "Tess looks around. Bram gets up. “We go,” he says. “Now!” Odile coughs. “Wait,” she says. The floor creaks."
    found, _script = told(tmp_path, story, *(slip(n, "", "fine", who) for n, who in (
        (2, "Bram"), (3, "Bram"), (4, "Bram"), (6, "Odile"))))
    assert found == "Tess looks around. Bram gets up. Odile coughs. “Wait,” she says. The floor creaks."


def test_a_captive_is_brought_to_the_place_that_is_named(tmp_path):
    action = "I tie Snikket up and we bring him along to the mill."
    script = Pair([go("The mill"), go("The inn"), {**go("The mill"), "involves": ["look"]}],
                  views=[sees("On.", leaves=True), sees("On.", leaves=True), sees(action, captives={"Snikket": "taken"})])
    game, db, ids, _seen = play(tmp_path, script, foe=False)
    game.take_turn(ids.tess, {ids.tess}, "To the mill!")
    game.take_turn(ids.tess, {ids.tess}, "To the inn!")
    captive(db, ids.snikket)
    game.take_turn(ids.tess, {ids.tess}, action)
    scene = store.load_scene(db)
    assert scene.location == "The mill" and scene.by_id(ids.snikket).along


@pytest.mark.parametrize("told, goes", [("Odile speaks of an old tower.", True), ("Odile coughs.", False)])
def test_a_journey_to_a_place_they_only_heard_of(tmp_path, told, goes):
    action = "Good idea. We walk over to the old tower."
    script = Pair([go("Old tower")], views=[sees(action)])
    game, db, ids, _seen = play(tmp_path, script, foe=False)
    with db:
        db.execute("INSERT INTO log (speaker, message) VALUES ('GM', ?)", (told,))
    game.take_turn(ids.tess, {ids.tess}, action)
    assert (store.load_scene(db).location != "The inn") is goes and script.thought == []


def test_a_blow_the_referee_forgot_to_name_counts_when_the_judge_sees_it(tmp_path, no_fight):
    action = "I skewer Snikket."
    forgot = {**verdict(checks=[attack()]), "involves": []}

    class Strict(Pair):
        def ask_json(self, *args, **options):
            try:
                return super().ask_json(*args, **options)
            except InvalidAnswer as exc:  # as the real one says it
                raise NoAnswer(str(exc)) from exc

    game, _db, ids, _seen = play(tmp_path, Strict([forgot], views=[sees(action, strikes=True)], checks=[fine()]), 15, 1)
    assert len(game.take_turn(ids.tess, {ids.tess}, action).dice) == 1
