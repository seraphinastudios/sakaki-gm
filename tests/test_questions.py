"""The questions over the numbered list: what stands on it, how answers are read, and the comparing."""
import json
import random

import pytest
import recorded
from exam import SCENES, build

from sakaki_gm.table import moves, prompts, reading, store, world
from sakaki_gm.table import questions as q


class At:
    """One scene of the exam, with the list for one hero's action."""

    def __init__(self, path, scene="inn", who="Tess", say="I wait."):
        self.db, self.ids = build(path / "camp.db", SCENES[scene])
        self.look(who, say)

    def look(self, who, say):
        self.scene, self.say = store.load_scene(self.db), say
        self.now, self.actor = world.look(self.db, self.scene.people), self.scene.by_id(self.ids[who])
        self.sheet = q.sheet(self.scene, self.now, self.actor, say)
        return self

    def n(self, name):
        return next(called for called, line in zip(self.sheet.names(), self.sheet.lines) if line.name == name)

    def ref(self, name):
        return self.sheet.at(self.n(name)).ref

    def picks(self, *said):
        """The reading, one entry for each part: what is done, and the words for it, to whom and with what."""
        empty = {"it": "", "to": "", "using": "", "number": "1", "by": self.actor.id}
        return q.settle_counts(reading.as_moves(self.sheet, [{**empty, "at": n, "does": does, **words} for n, (does, words) in enumerate(said, 1)], {}), self.actor, self.now)

    def sees(self, *parts):
        """The second judge sees this, one entry for each part."""
        return q.seen(q.read_parts({"parts": {str(number): {
            "does": does, **dict(zip(("it", "to"), names))}
            for number, (does, *names) in enumerate(parts, 1)}}, self.sheet, len(parts)))

    def differ(self, picked, seen):
        return q.compare(q.effects(picked, self.actor, self.now), seen)


@pytest.fixture
def at(tmp_path):
    made = []

    def open_(*args):
        made.append(At(tmp_path, *args))
        return made[-1]
    yield open_
    for one in made:
        one.db.close()


def test_the_list_has_what_the_hero_sees_and_nothing_hidden(at):
    t = at("search")
    text = q.different(t.scene, t.sheet, "I pick up the silver bell.")[0][1]["content"]
    assert "people: Tess (the one who acts) | " in text and "Barrel" in text and "The mill" in text
    assert "ilver bell" not in t.sheet.text()
    assert not any(line.name == "Silver bell" for line in t.sheet.rest)


def test_what_others_keep_to_themselves_is_not_on_the_list(at):
    t = at("inn")
    assert "Cellar key" not in t.sheet.text()  # Odile has it, and only the Game Master knows
    assert "Mace" in t.sheet.text()


def test_the_purse_of_a_foe_shows_once_they_are_beaten(tmp_path):
    for scene, seen in (("fight", False), ("Snikket lies there", True)):
        (folder := tmp_path / scene).mkdir()
        t = At(folder, scene)
        assert ("Gold coins" in t.sheet.text()) == seen
        t.db.close()


def test_what_the_action_names_comes_first_when_there_is_no_room(at, monkeypatch):
    monkeypatch.setattr(q, "MOST_LINES", 9)
    t = at("inn", "Tess", "I put the soup bowl on the counter.")
    assert len(t.sheet.lines) == 9 and {"Soup bowl", "Counter"} <= {line.name for line in t.sheet.lines}
    assert "Lantern" in {line.name for line in t.sheet.rest}


def test_the_prompts_are_short(at):
    t = at("fight", "Bram", "I smash the soup bowl.")
    for ask, most in ((reading.read, 2000), (q.different, 900)):
        messages, schema, _ = ask(t.scene, t.sheet, t.say)
        assert sum(prompts.estimate_tokens(m["content"]) for m in messages) < most and json.dumps(schema)


def test_only_what_makes_sense_is_offered(at):
    offered = reading.offered(at("inn").scene)
    assert "rests" in offered and not {"frees", "surrenders", "kills helpless"} & set(offered)


def test_nobody_rests_in_a_fight(at):
    offered = reading.offered(at("fight").scene)
    assert "surrenders" in offered and "rests" not in offered


def test_a_move_is_read_into_what_the_code_does(at):
    t = at("inn", "Tess", "I hand Bram the bell.")
    found = t.picks(("hands over", {"it": "Silver bell", "to": "Bram"}))
    outcome = moves.play(t.db, t.scene, t.actor, found, random.Random(1))
    assert outcome["deeds"] and t.differ(found, t.sees(("gives", "Silver bell", "Bram"))) == (set(), set())


@pytest.mark.parametrize("count, many", [("half", 10), ("all", 20), ("5", 5), ("three", 3), ("many", "?"), ("-3", "?"), ("²", "?")])
def test_counts(at, count, many):
    assert at("inn").picks(("hands over", {"it": "Gold pieces", "to": "Bram", "number": count}))[0]["count"] == many


def test_what_is_not_on_the_list_is_missing(at):
    t = at("search")
    missing = t.picks(("takes", {"it": "silver bell"}))[0]
    assert (missing["move"], missing["for"], missing["words"]) == ("missing", "take", "silver bell")


@pytest.mark.parametrize("raw", [None, [], {}, {"parts": 3}, {"parts": {"1": 3}}, {"parts": {"1": {"does": "flies"}}}])
def test_an_answer_that_is_none_is_asked_again(at, raw):
    t = at("inn")
    with pytest.raises(prompts.InvalidAnswer):
        q.read_parts(raw, t.sheet, 1)


def test_odd_values_do_no_harm(at):
    t = at("inn")
    odd = {"does": "hands over", "it": 99, "using": True, "to": None, "number": None, "by": 4}
    said = reading.read(t.scene, t.sheet, t.say)[2]({"reading": {"1": odd}})
    assert reading.as_moves(t.sheet, said, {})[0]["move"] == "missing"
    assert q.seen(q.read_parts({"parts": {"1": {"does": "hits", "it": -1, "to": "x"}, "2": {"does": "gives"}}}, t.sheet, 2)) == set()


def test_talk_and_looks_change_nothing(at):
    t = at("inn")
    assert t.differ(t.picks(("says", {"to": "Odile"}), ("looks", {}), ("tries", {})), t.sees()) == (set(), set())


def test_a_table_chopped_or_a_person_struck_is_a_difference_that_matters(at):
    t = at("inn", "Tess", "I chop the table.")
    struck = t.picks(("hits", {"it": "Odile", "using": "Dagger"}))
    only_a, only_b = t.differ(struck, t.sees(("breaks", "Oak table")))
    assert only_a == {("hurt", t.ids["Odile"])} and only_b == {("broken", t.ref("Oak table"))}
    other = q.as_moves(only_b, struck, t.actor, t.now, {})
    assert q.label(struck, t.actor, t.scene, t.now) == "Tess strikes Odile"
    assert q.label(other, t.actor, t.scene, t.now) == "Tess breaks the Oak table"
    assert other[0]["with"] == t.ref("Dagger")


def test_leaving_and_sleeping_matter_and_an_hour_does_not(at):
    t = at("inn")
    assert t.differ(t.picks(("sets out", {"to": "The mill"})), t.sees(("leaves",))) == (set(), set())
    assert t.differ(t.picks(("sleeps", {})), t.sees())[0] == {("sleeps the night",)}
    assert t.differ(t.picks(("rests", {})), t.sees()) == (set(), set())


def test_a_new_place_keeps_its_words(at):
    assert at("inn").picks(("sets out", {"to": "the old tower"}))[0]["to"] == "the old tower"


def test_a_spell_finds_its_target(at):
    t = at("Snikket stands there", "Bram", "I cast Sacred Flame at Snikket.")
    cast = t.picks(("casts", {"it": "Snikket", "using": "Sacred Flame"}))
    assert (cast[0]["spell"], cast[0]["what"]) == ("Sacred Flame", t.ids["Snikket"])
    assert t.differ(cast, t.sees(("hits", "Snikket"))) == (set(), set())
    assert t.picks(("casts", {"using": "Cure Wounds"}))[0]["what"] == t.ids["Bram"]


def test_the_small_questions_read_only_fixed_choices(at):
    t = at("inn")
    hard = q.how_hard(t.scene, t.actor, "I sneak out.", {"move": "try", "what": None}, "tries it")[2]
    assert hard({"act": "plain"}) == {}
    assert hard({"act": "risky", "skill": "Stealth", "how_hard": "absurd", "effect": 4}) == {
        "skill": "Stealth", "difficulty": "medium", "inflicts": "none"}
    odile = t.scene.by_id(t.ids["Odile"])
    does = q.what_now("Tess", odile, "Tess asks for the key.", [("k", "Cellar key")])[2]
    assert does({"asked_for": "the key", "does": "hands it over", "thing": "Cellar key"}) == ("hands it over", "k", True, 1)
    assert does({"asked_for": "a crown", "does": "hands it over", "thing": "Crown"}) == ("nothing", None, True, 1)
    secret = q.which_secret("Where is it?", [("F1", "one"), ("F2", "two")])[2]
    assert (secret({"secret": 2}), secret({"secret": 0})) == ("F2", None)
    here, said = q.ordinary(t.scene, "Tess", "I take a mug.", "a mug")[2], {"kind": "plain", "own": False, "where": "here", "fits": "usual", "after": "kept"}
    assert here(said) == ("usual", False, True) and here({**said, "after": "gone"}) == ("usual", False, False)
    assert here({**said, "own": True, "kind": "nothing"}) == ("", True, True)
    for slip in ({"kind": "treasure"}, {"kind": "magic"}, {"kind": "nothing"}, {"where": "somebody", "own": True}, {"fits": "odd"}, {"own": True, "kind": "weapon"}):
        assert here({**said, **slip})[:2] == ("", False)
    for read in (hard, does, secret, here, q.what_is_left("table")[2], q.most_like("leg")[2]):
        with pytest.raises(prompts.InvalidAnswer):
            read({"secret": 3})


def test_somebodys_notes_reach_only_the_question_about_them(at):
    t = at("inn")
    odile = t.scene.by_id(t.ids["Odile"])
    odile.data["notes"] = "She sold her brother."
    assert "sold her brother" in q.what_now("Tess", odile, "x", [])[0][1]["content"]
    for ask in (reading.read(t.scene, t.sheet, "x"), q.different(t.scene, t.sheet, "x"), q.ordinary(t.scene, "Tess", "x", "x"),
                q.how_hard(t.scene, t.actor, "x", {"move": "say", "what": None, "to": odile.id}, "talks")):
        assert "sold her brother" not in str(ask[0])


@pytest.mark.parametrize("count", [1, 2])
def test_the_last_of_a_thing_with_a_state_can_be_used_up(at, count):
    t = at("inn")
    potion = world.add(t.db, {"person": t.ids["Tess"]}, "Healing potion", "", "potion", count=count)
    t.db.execute("UPDATE objects SET properties=json_set(properties, '$.state', 'open') WHERE object_id=?", (potion,))
    t.db.commit()
    before = world.look(t.db, t.scene.people)
    assert before.states[potion] == "open"
    spent = [{"do": "spend", "who": t.ids["Tess"], "thing": potion, "amount": 1}]
    world.change(t.db, spent[0])
    world.check(before, world.look(t.db, t.scene.people), spent)


def test_what_the_second_judge_sees_is_put_in_its_place(at):
    t = at("fight")
    snikket = t.ids["Snikket"]
    assert t.sees(("hits", "Greatclub", "Snikket")) == {("hurt", snikket)}
    assert t.sees(("hits", "Greatclub")) == {("broken", t.ref("Greatclub"))}
    assert t.sees(("takes", "Dagger"), ("gives", "Greatclub", "Tess"), ("leaves",), ("words", "Snikket")) == {("leaves this place",)}


def test_a_reading_becomes_what_is_done(at):
    t = at("fight")
    snikket, dagger = t.ids["Snikket"], t.ref("Dagger")
    for words in ({"it": "Snikket", "using": "Dagger"}, {"it": "Snikket"}):  # the own weapon when none is named
        struck = t.picks(("hits", words))[0]
        assert (struck["what"], struck["with"]) == (snikket, dagger)
    assert t.picks(("kicks", {"it": "Snikket"}))[0]["with"] is None
    assert [move["move"] for move in t.picks(("pushes over", {}), ("sets out", {}), ("drinks potion", {}))] == ["look"]
    assert len(t.picks(("says", {"to": "Snikket"}), ("says", {"to": "Snikket"}))) == 1
    assert [move["move"] for move in t.picks(("readies", {"it": "Dagger"}), ("hits", {"it": "Snikket"}))] == ["strike"]
    assert t.picks(("readies", {"it": "Greatclub"}))[0]["move"] == "take", "what another holds is taken"


def test_a_recording_still_fits_when_the_list_has_grown(at):
    t = at("inn")
    raw = {"reading": {"1": {"does": "hands over", "it": "bell", "number": "1", "to": "Bram", "using": ""}}}
    messages, _schema, _read = reading.read(t.scene, t.sheet, t.say)
    kept = {"reading": {"mark": recorded.mark(messages), "said": recorded.to_names(raw, messages, "reading")}}
    world.add(t.db, {"person": t.ids["Tess"]}, "Apple")
    t.db.commit()
    t.look("Tess", "I wait.")
    messages, schema, read = reading.read(t.scene, t.sheet, t.say)
    played = recorded.Playback(kept)
    said = played.ask_json(messages, schema, read).value[0]
    assert (said["does"], said["it"], said["to"]) == ("hands over", "bell", "Bram") and not played.old
    messages[0] = {**messages[0], "content": messages[0]["content"] + "Something new."}
    played.ask_json(messages, schema, read)
    assert played.old == {"reading"}
