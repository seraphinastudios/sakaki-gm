"""The questions over the numbered list: what stands on it, how answers are read, and the comparing."""
import json
import random

import pytest
from exam import SCENES, build

from sakaki_gm.table import moves, prompts, store, world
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
        return next(number for number, line in enumerate(self.sheet.lines, 1) if line.name == name)

    def ref(self, name):
        return self.sheet.at(self.n(name)).ref

    def picks(self, *picked):
        """Judge A picks these. Names stand for numbers."""
        raw = [{key: self.n(value) if key in ("what", "with", "to") and isinstance(value, str) else value
                for key, value in {"part": 1, "what": 0, "with": 0, "to": 0, "count": "1", "how": "", "words": "", **one}.items()}
               for one in picked]
        return q.settle_counts(q.which(self.scene, self.sheet, self.say)[2]({"moves": raw}), self.now)

    def sees(self, *changes, party="stays"):
        """Judge B sees these changes."""
        return q.read_effects({"party": party, "changes": [
            {"what": self.n(what), "is": does, "to": self.n(to[0]) if to else 0} for what, does, *to in changes]}, self.sheet)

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
    text = q.which(t.scene, t.sheet, "I pick up the silver bell.")[0][1]["content"]
    assert "1 Tess (the one who acts)" in text and "Barrel" in text and "The mill" in text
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
    for ask, most in ((q.which, 1000), (q.different, 700)):
        messages, schema, _ = ask(t.scene, t.sheet, t.say)
        assert sum(prompts.estimate_tokens(m["content"]) for m in messages) < most and json.dumps(schema)


def test_only_moves_that_make_sense_are_offered(at):
    t = at("inn")
    assert not {"cast", "let go", "give up"} & set(q.offered(t.scene, t.sheet))
    assert "rest" in q.offered(t.scene, t.sheet)


def test_a_move_is_read_into_what_the_code_does(at):
    t = at("inn", "Tess", "I hand Bram the bell.")
    found = t.picks({"move": "give", "what": "Silver bell", "to": "Bram"})
    outcome = moves.play(t.db, t.scene, t.actor, found, random.Random(1))
    assert outcome["deeds"] and t.differ(found, t.sees(("Silver bell", "goes to", "Bram"))) == (set(), set())


@pytest.mark.parametrize("count, many", [("half", 10), ("all", 20), ("5", 5), ("many", 1), ("-3", 1), ("²", 1)])
def test_counts(at, count, many):
    assert at("inn").picks({"move": "give", "what": "Gold pieces", "to": "Bram", "count": count})[0]["count"] == many


def test_what_is_not_on_the_list_is_missing(at):
    t = at("search")
    missing = t.picks({"move": "take", "words": "silver bell"})[0]
    assert (missing["move"], missing["for"], missing["words"]) == ("missing", "take", "silver bell")
    assert t.picks({"move": "take", "what": "Odile", "words": "Odile"})[0]["move"] == "missing"
    assert t.picks({"move": "strike", "to": "Odile"})[0]["what"] == t.ids["Odile"]


@pytest.mark.parametrize("raw", [None, [], {}, {"moves": 3}, {"moves": [3]}, {"moves": [{"move": "fly"}]}])
def test_an_answer_that_is_none_is_asked_again(at, raw):
    t = at("inn")
    with pytest.raises(prompts.InvalidAnswer):
        q.read_moves(raw, t.sheet)
    with pytest.raises(prompts.InvalidAnswer):
        q.read_effects(raw, t.sheet)


def test_odd_values_do_no_harm(at):
    t = at("inn")
    odd = {"move": "give", "what": 99, "with": True, "to": "x", "count": None, "how": 7, "words": None}
    assert q.read_moves({"moves": [odd] * 9}, t.sheet)[0]["move"] == "missing"
    assert q.read_effects({"party": "stays", "changes": [3, {"what": -1, "is": "hurt"}, {"what": 1, "is": []}]}, t.sheet) == set()


def test_talk_and_looks_change_nothing(at):
    t = at("inn")
    assert t.differ(t.picks({"move": "say", "to": "Odile"}, {"move": "look"}, {"move": "try"}), t.sees()) == (set(), set())


def test_a_table_chopped_or_a_person_struck_is_a_difference_that_matters(at):
    t = at("inn", "Tess", "I chop the table.")
    struck = t.picks({"move": "strike", "what": "Odile", "with": "Dagger"})
    only_a, only_b = t.differ(struck, t.sees(("Oak table", "broken")))
    assert only_a == {("hurt", t.ids["Odile"])} and only_b == {("broken", t.ref("Oak table"))}
    other = q.as_moves(only_b, struck, t.actor, t.now)
    assert q.label(struck, t.actor, t.scene, t.now) == "Tess strikes Odile"
    assert q.label(other, t.actor, t.scene, t.now) == "Tess breaks the Oak table"
    assert other[0]["with"] == t.ref("Dagger")


def test_leaving_and_sleeping_matter_and_an_hour_does_not(at):
    t = at("inn")
    assert t.differ(t.picks({"move": "go", "to": "The mill"}), t.sees(party="leaves this place")) == (set(), set())
    assert t.differ(t.picks({"move": "rest", "how": "night"}), t.sees())[0] == {("sleeps the night",)}
    assert t.differ(t.picks({"move": "rest", "how": "hour"}), t.sees()) == (set(), set())


def test_a_new_place_keeps_its_words(at):
    assert at("inn").picks({"move": "go", "words": "the old tower"})[0]["to"] == "the old tower"


def test_a_spell_finds_its_target(at):
    t = at("Snikket stands there", "Bram", "I cast Sacred Flame at Snikket.")
    cast = t.picks({"move": "cast", "what": "Sacred Flame", "to": "Snikket"})
    assert (cast[0]["spell"], cast[0]["what"]) == ("Sacred Flame", t.ids["Snikket"])
    assert t.differ(cast, t.sees(("Snikket", "hurt"))) == (set(), set())
    assert t.picks({"move": "cast", "what": "Cure Wounds"})[0]["what"] == t.ids["Bram"]


def test_the_small_questions_read_only_fixed_choices(at):
    t = at("inn")
    hard = q.how_hard(t.scene, t.actor, "I sneak out.", {"move": "try", "what": None}, "tries it")[2]
    assert hard({"rolls": False}) == {}
    assert hard({"rolls": True, "skill": "Stealth", "difficulty": "absurd", "does": 4}) == {
        "skill": "Stealth", "difficulty": "medium", "inflicts": "none"}
    odile = t.scene.by_id(t.ids["Odile"])
    does = q.what_now(odile, "Tess asks for the key.", [("k", "Cellar key")])[2]
    assert does({"does": "hands it over", "thing": 1}) == ("hands it over", "k")
    assert does({"does": "hands it over", "thing": 0}) == ("nothing", None)
    secret = q.which_secret("Where is it?", [("F1", "one"), ("F2", "two")])[2]
    assert (secret({"secret": 2}), secret({"secret": 0})) == ("F2", None)
    here = q.surely_here(t.scene, "a mug")[2]
    assert here({"sort": "plain", "here": True}) and not here({"sort": "treasure", "here": True})
    for read in (hard, does, secret, here, q.what_is_left("table")[2], q.most_like("leg")[2]):
        with pytest.raises(prompts.InvalidAnswer):
            read({"secret": 3})


def test_somebodys_notes_reach_only_the_question_about_them(at):
    t = at("inn")
    odile = t.scene.by_id(t.ids["Odile"])
    odile.data["notes"] = "She sold her brother."
    assert "sold her brother" in q.what_now(odile, "x", [])[0][1]["content"]
    for ask in (q.which(t.scene, t.sheet, "x"), q.different(t.scene, t.sheet, "x"), q.surely_here(t.scene, "x"),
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
