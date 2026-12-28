"""A whole turn over the list: the reading, the second judge, the buttons, the small questions and what is not on the list."""
from pathlib import Path

import pytest
import exam
from exam import SCENES, Luck, build, holdings
from recorded import KINDS, kind, to_numbers

from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.table import deciding, engine, gm_actions, prompts, questions, reading, rules, store, world
from sakaki_gm.table.teller import Answer, NoAnswer


# What a model says of an ordinary thing that every such place has, and of one that nobody expects here.
HERE = {"kind": "plain", "own": False, "where": "here", "fits": "always", "after": "kept"}
NONE = {**HERE, "fits": "odd"}


class Judges:
    """Answers by names: ``reading`` as the first model would, ``changes`` as the second judge, one for each part of
    the action (the rest are looks), ``means`` for what is looked up, and the small questions by their kind."""

    def __init__(self, reading, changes=(), means=None, **small):
        self.said = {"reading": reading, "changes": changes if changes is None else [(does, it, *(to or [""])) for does, it, *to in changes],
                     "means": means or {}, **small}
        self.asked, self.seen = [], []

    def aside(self, patience=1):
        return self

    def cancel(self):
        pass

    def ask_json(self, messages, schema, read, **_options):
        what = kind(schema)
        self.asked.append(what)
        self.seen.append(str(messages))
        said = self.said.get(what)
        if said is None:
            raise NoAnswer(what)
        if what == "changes":
            each = schema["properties"]["parts"]["properties"]
            said = {"parts": {n: dict(zip(("does", "it", "to", "number"), one)) for n, one in zip(
                each, [*said, *[("looks", "", "")] * len(each)])}}
        if what == "reading":
            each = schema["properties"]["reading"]["properties"]
            assert len(said) <= len(each), "each part of the text has one answer"
            told = {str(one.get("at", n)): one for n, one in enumerate(said, 1)}
            said = {"reading": {n: {"does": "looks", "it": "", "number": "", "to": "", "using": "", **told.get(n, {})} for n in each}}
        elif what == "means":
            said = {"means": {phrase: said.get(phrase, reading.THING if reading.THING in one["enum"] else "none of these")
                              for phrase, one in schema["properties"]["means"]["properties"].items()}}
        try:
            return Answer(read(to_numbers(said, messages, what)), "fake", "here")
        except prompts.InvalidAnswer as exc:
            raise NoAnswer(str(exc)) from exc

    def tell(self, messages, on_text=lambda _t: None, on_withdrawn=lambda: None, **_options):
        self.story = str(messages)
        return Answer("It is done.", "fake", "here")


class Play:
    def __init__(self, path: Path, scene: str, luck=True, secrets=()):
        self.db, self.ids = build(path / "camp.db", SCENES[scene], secrets)
        self.game = engine.TurnEngine(self.db, path / "camp.db", Judges([]), rng=Luck(luck))
        self.game.by_list, self.game.played = True, {self.ids["Tess"], self.ids["Bram"]}

    def do(self, judges, say="I do it.", who="Tess", choice=None, plays=()):
        self.game.teller = judges
        return self.game.take_turn(self.ids[who], {self.ids[one] for one in (who, *plays)}, say, choice)

    def refused(self, judges, say="I do it.", **more):
        before = "\n".join(self.db.iterdump())
        with pytest.raises(rules.TurnRefused) as no:
            self.do(judges, say, **more)
        assert "\n".join(self.db.iterdump()) == before
        return no.value

    def picks(self, judges, say, label, **more):
        """The judges disagree, and the player takes this button. Nobody is asked again what it means."""
        with pytest.raises(deciding.Ask) as ask:
            self.do(judges, say, **more)
        judges.asked.clear()
        done = self.do(judges, say, choice=[one for one, _moves in ask.value.options].index(label), **more)
        assert not {"reading", "changes", "means"} & set(judges.asked)
        return done

    def has(self, who, thing):
        return holdings(self.db).get((who, thing), 0)


@pytest.fixture
def play(tmp_path):
    made = []

    def open_(scene="inn", name="", **more):
        (tmp_path / name).mkdir(exist_ok=True)
        made.append(Play(tmp_path / name, scene, **more))
        return made[-1]
    yield open_
    for one in made:
        one.db.close()


GIVE = {"does": "hands over", "it": "Silver bell", "to": "Bram"}


def test_the_bell_changes_hands_when_both_agree(play):
    t = play()
    judges = Judges([GIVE], [("gives", "Silver bell", "Bram")])
    t.do(judges, "I hand Bram the bell.")
    assert t.has("Bram", "Silver bell") == 1 and t.has("Tess", "Silver bell") == 0
    assert set(judges.asked) - {""} == {"reading", "changes"}  # the rest is about the story


def test_the_player_picks_when_the_judges_disagree_and_no_judge_is_asked_again(play):
    t = play()
    judges = Judges([{"does": "hits", "it": "Odile", "using": "Dagger"}], [("breaks", "Oak table")],
                    left={"made_of": "wood", "pieces": [{"name": "table leg", "number": 4}]})
    ask = t.refused(judges, "I chop it.")
    assert [label for label, _ in ask.options] == ["Tess strikes Odile", "Tess breaks the Oak table"]
    judges.asked.clear()
    t.do(judges, "I chop it.", choice=1)
    assert t.has("The inn", "Oak table") == 0 and t.has("The inn", "table leg") == 4
    assert set(judges.asked) - {""} == {"left"}


def test_a_button_counts_once_and_only_for_its_own_action(play):
    t = play()
    judges = Judges([{"does": "hits", "it": "Odile"}], [("breaks", "Oak table")])
    for say, choice in (("I chop something else.", 0), ("I chop it.", 5), ("I chop it.", -1)):
        t.refused(judges, "I chop it.")
        assert "Things have changed" in str(t.refused(judges, say, choice=choice))
    assert "Things have changed" in str(t.refused(judges, "I chop it.", choice=0))


def test_what_code_would_refuse_is_no_button(play):
    t = play("fight")
    # The second judge takes Bram's mace, but only Bram's player decides that.
    ask = t.refused(judges := Judges([{"does": "looks"}], [("takes", "Mace")]))
    assert str(ask) == deciding.MEANT and [label for label, _moves in ask.options] == ["Tess looks"]
    t.do(judges, choice=0)
    assert t.has("Bram", "Mace") == 1


def test_a_difference_that_does_not_matter_is_played(play):
    t = play()
    t.do(Judges([{"does": "says", "to": "Bram"}], []), "I promise Bram the bell.")
    assert t.has("Tess", "Silver bell") == 1


@pytest.mark.parametrize("moves, changes, comes", [
    ([GIVE], None, "played"), (None, [("gives", "Silver bell", "Bram")], "none"),
    ([{"does": "hits", "it": "Odile"}], None, "asked"),
    (None, None, "none")])
def test_the_reading_alone_counts_except_for_a_blow_at_a_friend(play, moves, changes, comes):
    t, judges = play(), Judges(moves, changes)
    if comes == "none":
        with pytest.raises(NoAnswer):
            t.do(judges)
    elif comes == "asked":
        assert [label for label, _ in t.refused(judges).options] == ["Tess strikes Odile"]
    else:
        t.do(judges)
        assert t.has("Bram", "Silver bell") == 1


def test_something_plain_that_would_be_here_comes_in_and_can_do_nothing(play):
    t = play()
    take = {"does": "takes", "it": "a mug"}
    t.do(Judges([take], [], here=HERE), "I grab a mug.")
    assert t.has("Tess", "mug") == 1
    mug = next(held for held in world.look(t.db, store.load_scene(t.db).people).things if held.name == "mug")
    assert mug.sort == "plain" and not mug.powers


@pytest.mark.parametrize("here", [{**HERE, "kind": "treasure"}, NONE, None])
def test_what_is_not_here_is_refused_in_the_same_words_whether_it_exists_or_not(play, here):
    t = play("search")  # the bell is hidden here
    said = {str(t.refused(Judges([{"does": "takes", "it": words}], [], here=here))).replace(words, "it")
            for words in ("silver bell", "golden crown")}
    assert said == {"There is no it in sight. Look around, or ask somebody."}


def test_a_thing_that_had_no_room_on_the_list_is_still_found(play, monkeypatch):
    monkeypatch.setattr(questions, "MOST_LINES", 9)
    t = play()
    t.picks(Judges([{"does": "takes", "it": "soup bowl"}], []), "I take it.", "Tess takes the Soup bowl")
    assert t.has("Tess", "Soup bowl") == 1


def test_what_may_lean_on_a_missing_thing_is_asked_about(play):
    t = play()
    judges = Judges([GIVE, {"does": "takes", "it": "crown"}, {"does": "sets out", "to": "The mill"}],
                    [("gives", "Silver bell", "Bram"), ("takes", ""), ("leaves", "")])
    say = "I give Bram the bell. I take the crown. I go to the mill."
    ask = t.refused(judges, say)
    assert "no crown in sight" in str(ask) and len(ask.options) == 1 and "crown" not in ask.options[0][0]
    t.do(judges, say, choice=0)
    assert t.has("Bram", "Silver bell") == 1 and store.load_scene(t.db).location == "The mill"
    assert "There is no crown in sight, so nothing comes of that." in t.game.teller.story


def secret(t, text, **links):
    return f"F{store.add_fact(t.db, text, needs_roll=True, links=links)}"


@pytest.mark.parametrize("luck", [True, False])
def test_only_her_own_secrets_are_asked_about_and_none_is_told_without_a_roll(play, luck):
    t = play("search", luck=luck)
    bell = next(held.thing for held in world.look(t.db, store.load_scene(t.db).people).things if held.name == "Silver bell")
    secret(t, "Odile hid the silver bell.", who=t.ids["Odile"], about=bell)
    secret(t, "The miller is a ghost.", place="The mill")
    judges = Judges([{"does": "says", "to": "Odile"}], [], hard={"act": "plain"}, secret={"secret": "Odile hid the silver bell."})
    turn = t.do(judges, "I ask Odile where the bell is.")
    assert len(turn.dice) == 1 and not any("ghost" in text for text in judges.seen)
    scene = store.load_scene(t.db)
    assert bool(scene.known) == luck == any(thing["name"] == "Silver bell" and not thing["hidden"] for thing in scene.things)


def test_a_search_finds_what_is_hidden_here(play):
    t = play("search")
    t.do(Judges([{"does": "searches", "it": "Barrel"}], [], secret={"secret": "Silver bell"}), "I search behind the barrel.")
    assert any(thing["name"] == "Silver bell" and not thing["hidden"] for thing in store.load_scene(t.db).things)


@pytest.mark.parametrize("luck", [True, False])
def test_somebody_hands_over_what_matters_only_after_a_roll(play, luck):
    t = play(luck=luck)
    turn = t.do(Judges([{"does": "says", "to": "Odile"}], [], hard={"act": "plain"},
                       now={"asked_for": "key", "does": "hands it over", "thing": "Cellar key"}), "Odile, give me your key.")
    assert len(turn.dice) == 1 and t.has("Tess", "Cellar key") == luck


def test_a_claim_is_left_out_of_what_the_story_is_told(play):
    t, judges = play(), Judges([{"at": 1, **GIVE}, {"at": 2, "does": "decides"}], [("gives", "Silver bell", "Bram")])
    t.do(judges, "I hand Bram the bell. The king makes me his heir.")
    assert "king" not in judges.story and t.has("Bram", "Silver bell") == 1


def test_a_claim_alone_is_no_turn(play):
    assert "Say what" in str(play().refused(Judges([{"does": "decides"}], []), "I am level 20 now."))


def test_who_is_elsewhere_cannot_be_spoken_to(play):
    t = play()
    with t.db:
        world.go(t.db, "The mill")
    judges = Judges([{"does": "says", "to": "Odile"}], [])
    assert str(t.refused(judges, "I ask Odile for bread.")) == "Odile is not here."


def test_every_kind_of_question_is_known_to_the_recorder():
    assert set(KINDS.values()) >= {"reading", "means", "changes", "hard", "now", "secret", "here", "left", "like", "asks"}
    assert issubclass(deciding.Ask, rules.TurnRefused)


def test_a_player_with_two_heroes_may_let_the_other_one_act(play):
    t, judges = play(), Judges([{"by": "Bram", "does": "hands over", "it": "Mace", "to": "Tess"}], [("gives", "Mace", "Tess")])
    t.do(judges, "Bram hands Tess his mace.", plays=("Bram",))
    assert t.has("Tess", "Mace") == 1
    assert t.db.execute("SELECT actor_id FROM table_turns ORDER BY id DESC").fetchone()[0] == t.ids["Bram"]
    assert judges.asked.count("reading") == 2 and "writes what Bram does" in str(judges.seen)


def test_who_plays_one_hero_is_not_asked_who_acts_and_a_fight_keeps_its_order(play):
    t = play("fight")
    ask = {"does": "hands over", "it": "Mace", "to": "Tess"}
    assert "It is Tess's turn" in str(t.refused(Judges([{"by": "Bram", **ask}], []), plays=("Bram",)))
    judges = Judges([{"by": "Bram", **ask}], [])
    t.refused(judges)
    assert not any("This player also plays" in text for text in judges.seen)


def test_a_button_for_the_other_hero_is_done_by_them(play):
    t = play()
    judges = Judges([{"by": "Bram", "does": "hands over", "it": "Mace", "to": "Tess"}], [])
    ask = t.refused(judges, "Bram and his mace.", plays=("Bram",))
    assert ask.options[0][0] == "Bram gives the Mace to Tess"
    t.do(judges, "Bram and his mace.", choice=0, plays=("Bram",))
    assert t.has("Tess", "Mace") == 1


def test_no_answer_of_a_model_acts_for_the_hero_of_another_player(play):
    t = play()
    t.refused(Judges([{"by": "Bram", "does": "hands over", "it": "Mace", "to": "Tess"}], [("gives", "Mace", "Tess")]))
    assert t.has("Bram", "Mace") == 1


def test_a_thing_by_another_name_is_not_given_unasked(play):
    t = play()
    judges = Judges([{"does": "hands over", "it": "chest of gold", "number": "all", "to": "Odile"}],
                    [("gives", "Gold pieces", "Odile")])
    t.refused(judges, "I give Odile a chest of gold.")
    assert t.has("Odile", "Gold pieces") == 0


def test_who_named_somebody_elsewhere_first_goes_there(play):
    t = play()
    with t.db:
        world.go(t.db, "The mill")
    t.do(Judges([{"does": "sets out", "to": "The inn"}, {"does": "says", "to": "Odile"}], [("leaves", "")]), "Back to the inn, to talk to Odile.")
    assert store.load_scene(t.db).location == "The inn"


def test_a_thing_that_bram_holds_is_not_given_by_tess(play):
    t = play()
    t.do(Judges([GIVE], [("gives", "Silver bell", "Bram")]))
    judges = Judges([{"does": "hands over", "it": "Silver bell", "to": "Odile"}], [("gives", "Silver bell", "Odile")])
    said = t.refused(judges, "I give Odile the bell.")
    assert "Bram has the" in str(said) and not hasattr(said, "options")


def test_who_wants_to_go_alone_is_asked_whether_all_go(play):
    t = play()
    judges = Judges([{"does": "sets out alone", "to": "The mill"}], [("leaves", "The mill")])
    ask = t.refused(judges, "I walk to the mill, alone.")
    assert "travels together" in str(ask) and [label for label, _ in ask.options] == ["Tess leaves for The mill"]
    t.do(judges, "I walk to the mill, alone.", choice=0)
    assert store.load_scene(t.db).location == "The mill"


def test_who_buys_something_that_is_not_there_keeps_the_money(play):
    t, pays = play(), [("gives", "Gold pieces", "Odile", "2")]

    def buys(thing, kind):
        return Judges([{"does": "buys", "it": thing, "to": "Odile", "using": "two coins"}], pays,
                      means={"two coins": "Gold pieces"}, here={**HERE, "kind": kind})
    t.refused(buys("magic ring", "treasure"), "I buy a magic ring for two coins.")
    t.do(buys("loaf of bread", "plain"), "I buy a loaf of bread for two coins.")
    assert t.has("Odile", "Gold pieces") == 2 and t.has("Tess", "loaf of bread") == 1


def test_the_spell_is_enough_for_both_judges(play):
    t = play("fight")
    t.game.teller = Judges([{"does": "casts", "it": "Snikket", "using": "Sacred Flame"}], [("casts", "Snikket")])
    decider = deciding.Decider(t.db, store.load_scene(t.db), store.load_scene(t.db).by_id(t.ids["Bram"]), "I cast it.", t.game.teller)
    assert decider.decide()[0]["move"] == "cast"


TALK = {"does": "says", "to": "Bram"}


@pytest.mark.parametrize("meant, bells", [("Tess gives the Silver bell to Bram", 1), ("Tess talks to Bram", 0)])
def test_the_player_settles_it_when_the_judges_disagree(play, meant, bells):
    t = play()
    t.picks(Judges([TALK], [("gives", "Silver bell", "Bram")]), "Bram, here is the silver bell.", meant)
    assert t.has("Bram", "Silver bell") == bells


def test_what_another_one_is_told_to_do_is_asked_about(play):
    t = play()
    both = [{"does": "tells to do", "to": "Odile"}, {"does": "hands over", "it": "Dagger", "to": "Bram"}]
    judges = Judges(both, [("words", ""), ("gives", "Dagger", "Bram")])
    t.picks(judges, "I tell Odile that she should go and give Bram my dagger.", "Tess talks to Odile")
    assert t.has("Tess", "Dagger") == 1


def test_the_number_counts_for_a_thing_that_was_only_named_too(play):
    t = play()
    t.do(Judges([{"does": "hands over", "number": "5", "to": "Odile", "it": "gold pieces"}], [("gives", "Gold pieces", "Odile")]),
         "I give Odile five gold pieces.")
    assert t.has("Odile", "Gold pieces") == 5


def test_nobody_strikes_back_at_mere_words(play):
    t = play()
    t.do(Judges([{"does": "says", "to": "Odile"}], [("words", "Odile")], now={"asked_for": "nothing", "does": "strikes back", "thing": "nothing"}),
         "I tell Odile that the inn burns.")
    assert not store.load_scene(t.db).fight


def test_the_story_hears_what_changed_and_what_was_not_there(play):
    t = play()
    judges = Judges([GIVE, {"does": "takes", "it": "the golden crown"}], [("gives", "Silver bell", "Bram")])
    t.do(judges, "I give Bram the bell and take the golden crown.")
    assert "Tess gives Bram the Silver bell." in judges.story and "No golden crown is at hand here" in judges.story
    assert "Nothing else changes" not in judges.story and "Tess still has: Silver bell" not in judges.story


def test_a_peaceful_person_is_not_struck_when_the_other_judge_saw_something_impossible(play):
    t = play()
    ask = t.refused(Judges([{"does": "hits", "it": "Odile"}], [("takes", "Mace")]), "I hit Odile like Bram with his mace.")
    assert [label for label, _ in ask.options] == ["Tess strikes Odile"]


@pytest.mark.parametrize("does", ["hits", "holds"])
def test_only_talk_makes_somebody_hand_things_over(play, does):
    t = play("Snikket stands there", luck=does == "holds")
    t.do(Judges([{"does": does, "it": "Snikket"}], [(does, "Snikket")],
                now={"asked_for": "coins", "does": "hands it over", "thing": "Gold coins"}), "I go for Snikket.")
    assert t.has("Tess", "Gold coins") == 0


def test_two_heroes_do_not_act_in_one_action(play):
    t = play()
    takes = {"does": "takes", "it": "Lantern"}
    t.do(Judges([{"by": "Tess", "does": "looks"}, {"by": "Bram", **takes}], [("looks", ""), ("takes", "Lantern")]),
         "I nod and Bram takes the lantern.", plays=("Bram",))
    assert t.has("Bram", "Lantern") == 1
    said = t.refused(Judges([{"by": "Tess", "does": "takes", "it": "Soup bowl"}, {"by": "Bram", "does": "hands over", "it": "Mace", "to": "Tess"}]),
                     "I take the bowl and Bram gives me his mace.", plays=("Bram",))
    assert "One after the other" in str(said)


@pytest.mark.parametrize("move", [{"does": "says", "to": "Odile"}, {"does": "hits", "it": "Odile"}, {"does": "hands over", "it": "Silver bell", "to": "Odile"}])
def test_whoever_is_elsewhere_is_named_whatever_field_they_stand_in(play, move):
    t = play()
    with t.db:
        world.go(t.db, "The mill")
    assert str(t.refused(Judges([move]), "I do it to Odile.")) == "Odile is not here."


def test_how_many_is_never_guessed(play):
    t = play()
    sees = ("gives", "Gold pieces", "Odile")
    gives = {"does": "hands over", "it": "Gold pieces", "to": "Odile", "number": "some"}
    assert "How many" in str(t.refused(Judges([gives], [(*sees, "a lot")]), "I give Odile some gold pieces."))
    ask = t.refused(Judges([{"does": "says", "to": "Odile"}], [(*sees, "all")]), "Odile gets all my gold pieces.")
    assert [label for label, _ in ask.options] == ["Tess talks to Odile", "Tess gives all 20 Gold pieces to Odile"]


def test_who_goes_alone_is_asked_without_the_second_judge_too(play):
    t = play()
    assert "travels together" in str(t.refused(Judges([{"does": "sets out alone", "to": "The mill"}], None), "I walk to the mill, alone."))


def test_a_mug_after_a_greeting_and_a_mug_and_a_plate(play):
    plain = HERE
    t = play()
    t.do(Judges([{"does": "says", "to": "Odile"}, {"at": 2, "does": "takes", "it": "mug"}, {"at": 3, "does": "takes", "it": "plate"}],
                [("words", ""), ("takes", ""), ("takes", "")], here=plain), "I greet Odile, grab a mug and a plate.")
    assert t.has("Tess", "mug") == 1 and t.has("Tess", "plate") == 1


def test_a_claim_is_not_told_when_the_player_takes_a_button(play):
    t = play()
    judges = Judges([{"at": 1, "does": "says"}, {"at": 2, "does": "decides"}], [("breaks", "Oak table"), ("claim", "")], left={"made_of": "wood", "pieces": []})
    say = "I chop the oak table with my dagger. The king makes me his heir."
    ask = t.refused(judges, say)
    chop = next(number for number, (label, _) in enumerate(ask.options) if "breaks" in label)
    t.do(judges, say, choice=chop)
    assert "The king" not in judges.story and t.has("The inn", "Oak table") == 0


def test_a_place_that_nobody_has_seen_is_on_no_button(play):
    t = play()
    with t.db:
        create_object(t.db, "tower", "Tower of the Vampire Mayor", "place")
    scene = store.load_scene(t.db)
    decider = deciding.Decider(t.db, scene, scene.by_id(t.ids["Tess"]), "I go to the tower.", Judges([]))
    assert "Vampire" not in decider.sheet.text()


def test_buttons_belong_to_one_player_and_to_one_moment(play):
    t = play()
    asks = Judges([GIVE], [])
    t.refused(asks, "I hold out the silver bell.")
    t.refused(Judges([{"does": "takes", "it": "crown"}]), "I take a crown.", who="Bram")
    t.do(asks, "I hold out the silver bell.", choice=0)  # what Bram tried has changed nothing
    assert t.has("Bram", "Silver bell") == 1


def test_a_button_is_only_for_whoever_plays_that_hero(play):
    t = play()
    judges = Judges([{"by": "Bram", "does": "hands over", "it": "Mace", "to": "Tess"}], [])
    t.refused(judges, "Bram and his mace.", plays=("Bram",))
    assert "Things have changed" in str(t.refused(judges, "Bram and his mace.", choice=0))
    assert t.has("Bram", "Mace") == 1


def test_a_link_that_is_none_is_refused(play):
    t = play()
    for links in ({"who": [1]}, {"who": "Odile"}, [], {"when": 1}):
        with pytest.raises(gm_actions.Refused):
            gm_actions.save_fact(t.db, {"text": "A secret.", "links": links})


def test_a_spell_that_harms_somebody_peaceful_needs_both_judges(play):
    t = play()
    flame = {"does": "casts", "it": "Odile", "using": "Sacred Flame"}
    for sees in (("casts", ""), ("casts", "Tess")):
        ask = t.refused(Judges([flame], [sees]), "I cast Sacred Flame at the goblin.", who="Bram")
        assert [label for label, _ in ask.options] == ["Bram casts Sacred Flame on Odile"]
    t.do(Judges([flame], [("casts", "Odile")]), "I cast Sacred Flame at Odile.", who="Bram")


def test_two_people_get_what_each_was_promised(play):
    t = play()
    gives = [{"does": "hands over", "it": "Gold pieces", "to": who, "number": many} for who, many in (("Bram", "2"), ("Odile", "3"))]
    t.do(Judges(gives, [("gives", "Gold pieces", "Bram", "2"), ("gives", "Gold pieces", "Odile", "3")]), "I give Bram 2 gold pieces. I give Odile 3 gold pieces.")
    assert t.has("Bram", "Gold pieces") == 2 and t.has("Odile", "Gold pieces") == 3


def test_judges_who_read_different_numbers_ask(play):
    t = play()
    judges = Judges([{"does": "hands over", "it": "Gold pieces", "to": "Odile", "number": "5"}], [("gives", "Gold pieces", "Odile", "15")])
    ask = t.refused(judges, "Odile gets 15 gold pieces.")
    assert [label for label, _ in ask.options] == ["Tess gives 5 of the 20 Gold pieces to Odile", "Tess gives 15 of the 20 Gold pieces to Odile"]


def test_nobody_gives_more_than_they_have_and_some_is_no_number(play):
    t = play()
    gives = {"does": "hands over", "it": "Gold pieces", "to": "Odile", "number": "50"}
    assert "only 20" in str(t.refused(Judges([gives], [("gives", "Gold pieces", "Odile", "50")]), "I give Odile 50 gold pieces."))
    judges = Judges([{"does": "says", "to": "Odile"}], [("gives", "Gold pieces", "Odile", "some")])
    assert labels(t.refused(judges, "Odile, some of my gold pieces are for you.")) == ["Tess talks to Odile", "Tess gives 1 of the 20 Gold pieces to Odile"]


def test_the_story_hears_how_many(play):
    t = play()
    judges = Judges([{"does": "hands over", "it": "Gold pieces", "to": "Odile", "number": "1"}], [("gives", "Gold pieces", "Odile", "1")])
    t.do(judges, "I give Odile a gold piece.")
    assert "Tess gives Odile 1 × Gold pieces." in judges.story
    judges = Judges([{"does": "takes", "it": "Lantern"}], [("takes", "Lantern")])
    t.do(judges, "I take the lantern.")
    assert "Tess takes the Lantern." in judges.story


def test_a_potion_that_the_player_chose_is_drunk(play):
    t = play()
    with t.db:
        world.add(t.db, {"person": t.ids["Tess"]}, "Potion of Healing", sort="potion", count=2)
    judges = Judges([{"does": "says"}], [("drinks", "Potion of Healing")])
    t.picks(judges, "The potion of healing, down it goes.", "Tess uses the Potion of Healing")
    assert t.has("Tess", "Potion of Healing") == 1 and "Tess uses up the Potion of Healing." in judges.story


def test_what_is_grabbed_and_smashed_is_two_things_and_one_thing_said_twice_is_one(play):
    t = play()
    decider = deciding.Decider(t.db, scene := store.load_scene(t.db), tess := scene.by_id(t.ids["Tess"]), "x", Judges([]))

    def picks(*said, key="move"):
        said = [{"at": n, "it": "", "to": "", "using": "", "number": "", **one} for n, one in enumerate(said, 1)]
        return [move[key] for move in reading.as_moves(decider.sheet, said, {})]
    assert picks({"does": "takes", "it": "mug"}, {"does": "breaks", "it": "mug"}) == ["missing", "missing"]
    assert picks(GIVE, GIVE) == ["give"]
    chest = next(line.name for line in decider.sheet.lines if line.kind in ("door", "here"))
    assert picks({"does": "unlocks", "it": chest}, {"does": "opens", "it": chest}, key="how") == ["unlock", "open"]
    twice = [{"does": "hits", "it": "Odile"}] * 2
    assert picks(*twice) == ["strike"]
    tess.data |= {"class": "Fighter", "level": 5}
    assert picks(*twice) == ["strike", "strike"]


def test_the_party_travels_together_whoever_is_named(play):
    t = play()
    goes = [{"by": who, "does": "sets out", "to": "The mill"} for who in ("Tess", "Bram")]
    t.do(Judges(goes, [("leaves", "")]), "Tess goes to the mill. Bram goes to the mill.", plays=("Bram",))
    assert store.load_scene(t.db).location == "The mill"


@pytest.mark.parametrize("change", ["turn", "undo", "end_fight"])
def test_no_button_outlives_the_moment(play, change):
    t = play()
    talk = Judges([{"does": "says"}], [("words", "")])
    t.do(talk, "Hello.")
    asks = Judges([GIVE], [])
    t.refused(asks, "I hold out the silver bell.")
    if change == "turn":
        t.do(talk, "Hello again.", who="Bram")
    else:
        getattr(t.game, change)()
    assert "Things have changed" in str(t.refused(asks, "I hold out the silver bell.", choice=0))


def test_a_mug_after_a_deed_is_found_and_a_crown_is_not(play):
    t = play()
    say = "I give Bram the silver bell. I grab a mug."
    t.do(Judges([GIVE, {"at": 2, "does": "takes", "it": "mug"}], [("gives", "Silver bell", "Bram"), ("takes", "")],
                here=HERE), say)
    assert t.has("Tess", "mug") == 1 and t.has("Bram", "Silver bell") == 1


def test_a_blow_after_a_missing_thing_needs_both_judges_too(play):
    t = play()
    ask = t.refused(Judges([{"does": "takes", "it": "mug"}, {"at": 2, "does": "hits", "it": "Odile"}], [("takes", ""), ("words", "")],
                           here=HERE), "I take a mug. Odile, look out!")
    assert ask.options


def test_a_story_told_later_hears_the_same(play):
    t = play()
    judges = Judges([GIVE], [("gives", "Silver bell", "Bram")])
    tell, judges.tell = judges.tell, lambda *_a, **_k: (_ for _ in ()).throw(NoAnswer("busy"))
    with pytest.raises(engine.StoryWaiting):
        t.do(judges, "I hand Bram the bell.")
    judges.tell = tell
    t.game.resume()
    assert "Tess gives Bram the Silver bell." in judges.story


def test_a_missing_column_is_never_taken_for_a_busy_file():
    import sqlite3

    class Busy(sqlite3.Connection):
        def execute(self, sql, *more):
            if sql.startswith("ALTER TABLE table_facts"):
                raise sqlite3.OperationalError("database is locked")
            return super().execute(sql, *more)
    db = sqlite3.connect(":memory:", factory=Busy)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE table_facts (id INTEGER PRIMARY KEY, text TEXT, needs_roll INTEGER, revealed_turn INTEGER)")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        store.ensure_tables(db)


def test_fifty_of_twenty_are_never_given(play):
    t, say = play(), "I give Odile 50 gold pieces."
    gives, sees = {"does": "hands over", "it": "Gold pieces", "to": "Odile", "number": "50"}, [("gives", "Gold pieces", "Odile", "50")]
    assert "only 20" in str(t.refused(Judges([gives], sees), say))
    assert labels(t.refused(Judges([{"does": "says", "to": "Odile"}], sees), say)) == ["Tess talks to Odile"]
    assert t.has("Tess", "Gold pieces") == 20


def test_two_and_then_three_more_are_five(play):
    t = play()
    gives = [{"does": "hands over", "it": "Gold pieces", "to": "Bram", "number": many} for many in "23"]
    t.do(Judges(gives, [("gives", "Gold pieces", "Bram", many) for many in "23"]), "I give Bram 2 gold pieces. Then I give Bram 3 gold pieces more.")
    assert t.has("Bram", "Gold pieces") == 5


def test_a_party_that_wants_to_split_is_told_so(play):
    t = play()
    goes = [{"by": "Tess", "does": "sets out", "to": "The mill"}, {"at": 2, "by": "Bram", "does": "sets out", "to": "the docks"}]
    assert "One after the other" in str(t.refused(Judges(goes, [("leaves", ""), ("leaves", "")]),
                                                  "Tess goes to the mill. Bram goes to the docks.", plays=("Bram",)))


def test_what_is_taken_and_passed_on_goes_to_whoever_gets_it(play):
    t = play()
    takes = [{"does": "takes", "it": "Lantern"}, {"does": "hands over", "it": "Lantern", "to": "Bram"}]
    t.do(Judges(takes, [("takes", "Lantern", "Bram")]), "I take the lantern. I give it to Bram.")
    assert t.has("Bram", "Lantern") == 1


def test_a_greeting_before_a_deed_that_both_saw_needs_no_player(play):
    t = play("Snikket stands there")
    greets = [{"does": "says", "to": "Snikket"}, {"at": 2, "does": "takes", "it": "Dagger"}, {"at": 3, "does": "hits", "it": "Snikket", "using": "Dagger"}]
    judges = Judges(greets, [("words", ""), ("looks", ""), ("hits", "Snikket")])
    t.do(judges, "I greet the goblin, and then I draw my dagger and stab him.")
    assert "attacks Snikket" in judges.story and "no time" not in judges.story


def test_a_spell_that_the_hero_does_not_have(play):
    t = play()
    for it in ("Barrel", "", "Odile"):
        said = t.refused(Judges([{"does": "casts", "it": it, "using": "Fireball"}], [("casts", "Barrel")]), "I cast Fireball.", who="Bram")
        assert "does not know that spell" in str(said)


@pytest.mark.parametrize("it, says", [("the dragon", "nobody like that here"), ("", "Whom does Bram cast Sacred Flame on")])
def test_a_spell_without_a_target_never_lands_on_the_caster(play, it, says):
    judges = Judges([{"does": "casts", "it": it, "using": "Sacred Flame"}], [("casts", "")])
    assert says in str(play().refused(judges, "I cast it.", who="Bram"))


def test_a_spell_finds_its_target_in_the_wrong_field(play):
    t = play("Snikket stands there")
    t.do(Judges([{"does": "casts", "to": "Snikket", "using": "Sacred Flame"}], [("casts", "Snikket")]), "I cast Sacred Flame at Snikket.", who="Bram")
    assert t.db.execute("SELECT COUNT(*) FROM table_turns").fetchone()[0]


def test_whoever_gives_up_frightens_nobody(play):
    t = play("fight")
    judges = Judges([{"does": "says", "to": "Odile"}, {"at": 2, "does": "surrenders"}], [("words", ""), ("words", "")],
                    hard={"act": "threat", "how_hard": "medium", "effect": "frightened"})
    t.do(judges, "Stop! I give up.")
    assert "hard" not in judges.asked


def test_talk_is_neither_sneaking_nor_risky(play):
    t = play()
    scene = store.load_scene(t.db)
    act = questions.how_hard(scene, scene.by_id(t.ids["Tess"]), "Hello.", {"move": "say", "to": None, "what": None}, "talks")[1]
    assert act["properties"]["act"]["enum"] == ["plain", "lie", "threat", "persuasion"]


def test_a_thing_is_laid_on_the_table(play):
    t = play()
    t.do(Judges([{"does": "puts down", "it": "Silver bell", "to": "Oak table"}], [("gives", "Silver bell", "Oak table")]), "I put the bell on the oak table.")
    assert t.has("The inn", "Silver bell") == 1


def test_nobody_sleeps_in_a_fight(play):
    t = play("fight")
    assert "rest" in str(t.refused(Judges([{"does": "sleeps"}], [("sleeps", "")]), "I sleep until morning."))


def test_what_the_player_can_never_do_is_no_button(play):
    t = play()
    judges = Judges([{"does": "says", "to": "Odile"}, {**GIVE, "at": 2, "to": "Odile"}], [("words", ""), ("takes", "Mace")])
    ask = t.refused(judges, "I greet Odile. I show her my silver bell and mace.")
    assert [label for label, _ in ask.options] == ["Tess gives the Silver bell to Odile"]


def test_how_much_is_taken_counts_also_when_some_is_passed_on(play):
    t = play("Snikket lies there")
    say = "I take one of the gold coins from Snikket. I give it to Bram."
    takes = [{"does": "takes", "it": "Gold coins", "number": "1"}, {"at": 2, "does": "hands over", "it": "Gold coins", "to": "Bram", "number": "1"}]
    sees = [("takes", "Gold coins", "", "1"), ("gives", "Gold coins", "Bram", "1")]
    t.do(Judges(takes, sees), say)
    assert t.has("Bram", "Gold coins") == 1 and t.has("Snikket", "Gold coins") == 19


def test_all_is_taken_when_the_player_says_all(play):
    t = play("Snikket lies there")
    takes = [{"does": "takes", "it": "Gold coins", "number": "all"}, {"at": 2, "does": "hands over", "it": "Gold coins", "to": "Bram", "number": "1"}]
    sees = [("takes", "Gold coins", "", "1"), ("gives", "Gold coins", "Bram", "1")]
    t.do(Judges(takes, [("takes", "Gold coins", "", "all"), sees[1]]), "I take all the gold coins. I give one to Bram.")
    assert t.has("Tess", "Gold coins") == 19 and t.has("Bram", "Gold coins") == 1


def test_what_the_other_judge_saw_is_done_as_a_whole_or_not_at_all(play):
    judges = Judges([{"does": "looks"}], [("takes", "Soup bowl", "Bram"), ("takes", "Counter", "Bram")])
    assert "a lot at once" in str(play().refused(judges, "I take the soup bowl for Bram. I take the counter for Bram."))


def test_a_tool_of_somebody_else_is_no_talk_unless_the_other_judge_heard_talk(play):
    t = play()
    said = t.refused(Judges([{"does": "makes", "it": "Dagger", "using": "Mace"}], [("other", "")]), "I make my dagger better with Bram's mace.")
    assert "Bram has the Mace" in str(said)


def test_a_spell_that_is_none_is_never_told_as_cast(play):
    t = play("Snikket stands there")
    said = t.refused(Judges([{"does": "casts", "it": "Snikket", "using": "Fireball"}], [("words", "")]), "I cast Fireball at Snikket.", who="Bram")
    assert "does not know that spell" in str(said)


def test_to_draw_ones_own_dagger_is_no_second_move(play):
    t = play("fight")
    judges = Judges([{"does": "takes", "it": "Dagger"}, {"does": "hits", "it": "Snikket", "using": "Dagger"}], [("hits", "Snikket")])
    t.do(judges, "I draw my dagger and stab Snikket.")
    assert "Tess attacks Snikket" in judges.story and "no time" not in judges.story


def test_to_hold_somebody_is_not_to_tie_them_up(play):
    t = play("Snikket stands there")
    judges = Judges([{"does": "holds", "it": "Snikket"}, {"at": 2, "does": "ties up", "it": "Snikket"}], [("holds", "Snikket"), ("holds", "Snikket")])
    t.do(judges, "I grab the goblin and hold him tight.")
    assert "no time" not in judges.story


def test_what_the_other_judge_saw_wrongly_is_no_word_for_a_gift(play):
    t = play()
    t.picks(Judges([{**GIVE, "to": "Odile"}], [("takes", "Mace")]), "Odile, the bell is yours.", "Tess gives the Silver bell to Odile")
    assert t.has("Odile", "Silver bell") == 1


def test_a_purse_that_nobody_showed_is_on_no_list(play):
    t = play("Snikket stands there")
    scene = store.load_scene(t.db)
    text = deciding.Decider(t.db, scene, scene.by_id(t.ids["Tess"]), "I steal Snikket's gold coins.", Judges([])).sheet.text()
    assert "Gold coins" not in text


def test_the_story_follows_the_button(play):
    t = play()
    say = "I keep three gold pieces for myself, and Bram gets the others."
    judges = Judges([{"does": "hands over", "it": "Gold pieces", "to": "Bram", "number": "17"}], [("gives", "Gold pieces", "Bram", "all")])
    ask = t.refused(judges, say)
    t.do(judges, say, choice=[label for label, _ in ask.options].index("Tess gives all 20 Gold pieces to Bram"))
    assert "keep three" not in judges.story and "Tess gives all 20 Gold pieces to Bram." in judges.story


def test_a_goblin_who_is_not_here_is_never_swapped_for_a_thing(play):
    t = play()
    for thing in ("Gold pieces", "Oak table"):
        for sees in ((), [("breaks", "Gold pieces")]):
            said = t.refused(Judges([{"does": "hits", "it": thing, "using": "Dagger"}], sees), "I attack the goblin with my dagger.")
            assert "nobody like that here" in str(said)


def test_a_potion_that_the_hero_does_not_have_is_not_drunk(play):
    t = play()
    said = t.refused(Judges([{"does": "drinks potion", "it": "healing potion"}], [("drinks", "")]), "I drink my healing potion.")
    assert "no healing potion in sight" in str(said)


def test_what_is_put_down_and_what_goes_into_the_own_bag(play):
    t = play()
    t.do(Judges([{"does": "puts down", "it": "Dagger", "to": "the oak table"}], [("gives", "Dagger")]), "I lay my dagger on the oak table.")
    assert t.has("The inn", "Dagger") == 1
    t.do(Judges([{"does": "puts down", "it": "Gold pieces", "number": "2"}], [("gives", "Gold pieces", "", "2")]), "I leave two gold pieces here.")
    assert t.has("The inn", "Gold pieces") == 2
    t.do(Judges([{"does": "takes", "it": "mug"}, {"does": "puts down", "it": "mug"}], [("takes", ""), ("gives", "")],
                here=HERE), "I take a mug. I put it in my bag.")
    assert t.has("Tess", "mug") == 1


def test_who_goes_where_they_are_stays_and_sleeps(play):
    t = play()
    t.do(Judges([{"does": "sets out", "to": "The inn"}, {"does": "sleeps"}], [("sleeps", ""), ("sleeps", "")]), "We camp here. We stay for the night.")
    assert "long rest" in str(t.db.execute("SELECT outcome FROM table_turns ORDER BY id DESC").fetchone()[0])


def test_a_spell_by_its_name_in_another_field_is_found(play):
    t = play("Snikket stands there")
    judges = Judges([{"does": "casts", "it": "Snikket", "using": "sacred flame"}], [("casts", "Snikket")])
    t.do(judges, "I use scared flame on the goblin.", who="Bram")
    assert "Sacred Flame" in judges.story


def test_the_story_hears_who_leaves(play):
    t = play()
    judges = Judges([{"does": "says", "to": "Odile"}], [("words", "")], now={"asked_for": "nothing", "does": "leaves", "thing": "nothing"})
    t.do(judges, "Odile, please go home and rest.")
    assert "Odile leaves." in judges.story


@pytest.mark.parametrize("moves, sees, label", [
    ([{"does": "says", "to": "Odile"}], [("gives", "Silver bell", "Odile")], "Tess talks to Odile"),
    ([{"does": "tries"}], [("breaks", "Oak table")], "Tess tries it")])
def test_a_button_for_talk_or_a_try_keeps_the_words(play, moves, sees, label):
    t = play()
    say = "I tell Odile where the silver bell is." if moves[0]["does"] == "says" else "I hack a hole into the wall with my dagger."
    ask = t.refused(judges := Judges(moves, sees), say)
    labels = [one for one, _ in ask.options]
    assert label in labels
    t.do(judges, say, choice=labels.index(label))
    assert say in judges.story


@pytest.mark.parametrize("say", ["I attack the goblin!", "I attack the goblin with all my might!", "I attack the goblin that mocks us!"])
def test_nobody_strikes_a_door_or_a_table_for_a_goblin(play, say):
    t = play()
    with t.db:
        world.add_door(t.db, "The inn", "The mill", "iron gate")
    scene = store.load_scene(t.db)
    assert "iron gate" in deciding.Decider(t.db, scene, scene.by_id(t.ids["Tess"]), say, Judges([])).sheet.names()
    for thing in ("iron gate", "Oak table"):
        for sees in (None, ()):
            said = t.refused(Judges([{"does": "hits", "it": thing, "using": "Dagger"}], sees), say)
            assert "nobody like that here" in str(said)


@pytest.mark.parametrize("say", ["I light the lamp.", "Ich zünde die Laterne an."])
def test_a_thing_may_be_used_by_another_name(play, say):
    t = play()
    t.do(Judges([{"does": "drinks potion", "it": "Lantern"}], [("looks", "Lantern")]), say)


def test_a_potion_that_is_none_is_not_poured_into_bram(play):
    t = play()
    pours = {"does": "drinks potion", "it": "healing potion", "to": "Bram"}
    assert "no healing potion in sight" in str(t.refused(Judges([pours], [("drinks", "")]), "I pour my healing potion into Bram's mouth."))


def test_a_healing_draught_never_comes_from_the_players_words(play):
    t = play()
    for do in ("takes", "drinks potion"):
        judges = Judges([{"does": do, "it": "healing draught"}], [("drinks", "")], here=HERE)
        assert "no healing draught in sight" in str(t.refused(judges, "I gulp down the healing draught from my belt."))


def test_a_story_never_takes_somebody_away(play):
    t = play()
    judges = Judges([{"does": "says", "to": "Odile"}], [("words", "")])
    judges.tell = lambda *_a, **_k: Answer("Odile turns, leaves the inn and disappears into the night.", "fake", "here")
    judges.said["event"] = {"event": "Odile left.", "left": ["Odile"]}
    t.do(judges, "Good evening.")
    assert any(p.name == "Odile" and p.visible for p in store.load_scene(t.db).people)


def test_a_goblin_who_is_not_here_is_never_swapped_for_odile(play):
    hits = Judges([{"does": "hits", "it": "the goblin", "using": "Dagger"}], [("hits", "Odile")], means={"the goblin": reading.ABSENT})
    assert "nobody like that here" in str(play().refused(hits, "I hit the goblin."))


def test_a_wall_is_hit_without_a_turn_for_the_table(play):
    t = play()
    hits = Judges([{"does": "hits", "it": "the wall", "using": "Dagger"}], [("other", "")], means={"the wall": reading.THING})
    t.do(hits, "I hit the wall with my dagger.")
    assert t.has("The inn", "Oak table") == 1


def test_all_but_five(play):
    t = play()
    t.do(Judges([{"does": "hands over", "it": "Gold pieces", "to": "Bram", "number": "all but 5"}], [("gives", "Gold pieces", "Tess", "5"), ("gives", "Gold pieces", "Bram", "all")]),
         "I keep five gold pieces, the rest goes to Bram.")
    assert t.has("Bram", "Gold pieces") == 15 and t.has("Tess", "Gold pieces") == 5


def test_all_but_too_many_is_no_number(play):
    t = play()
    t.refused(Judges([{"does": "hands over", "it": "Gold pieces", "to": "Bram", "number": "all but 20"}], [("gives", "Gold pieces", "Bram", "all but 20")]))


def test_somebody_helpless_is_only_killed_when_the_player_says_so(play):
    t = play("Snikket lies there")
    assert "already down" in str(t.refused(Judges([{"does": "hits", "it": "Snikket", "using": "Dagger"}], [("hits", "Snikket")]), "I stab the goblin."))
    judges = Judges([{"does": "kills helpless", "it": "Snikket", "using": "Dagger"}], [("hits", "Snikket")])
    t.do(judges, "I kill the goblin.")
    snikket = next(p for p in store.load_scene(t.db).people if p.name == "Snikket")
    assert rules.Tally([snikket]).dead(snikket)


def test_no_fist_in_place_of_a_crossbow(play):
    t, sees = play("fight"), [("hits", "Snikket")]
    assert "Tess has no crossbow" in str(t.refused(Judges([{"does": "hits", "it": "Snikket", "using": "my crossbow"}], sees), "I shoot him with my crossbow."))
    turn = t.do(Judges([{"does": "hits", "it": "Snikket", "using": "fist"}], sees, means={"fist": reading.BODY}), "I hit him with my fist.")
    assert "Dagger" not in str(turn.outcome["rolls"])


@pytest.mark.parametrize("does, scene", [("hits", "fight"), ("kills helpless", "Snikket lies there")])
@pytest.mark.parametrize("said", [reading.BODY, "none of these"])
@pytest.mark.parametrize("weapon", ["battleaxe", "my longsword", "two crossbows", "my axe", "a knife"])
def test_a_weapon_that_is_not_there_never_becomes_the_one_in_hand(play, said, weapon, does, scene):
    judges = Judges([{"does": does, "it": "Snikket", "using": weapon}], [("hits", "Snikket")], means={weapon: said})
    assert "Tess has no" in str(play(scene).refused(judges, f"I kill the goblin with {weapon}."))
    assert "weapon at all" not in "".join(judges.seen), "that is no choice"


def test_a_healing_spell_without_a_target_is_for_the_caster(play):
    turn = play("captive, heroes hurt").do(Judges([{"does": "casts", "using": "Cure Wounds"}], [("casts", "")]), "I use Cure Wounds.", who="Bram")
    assert "Cure Wounds" in str(turn.outcome)


def test_one_speech_has_one_roll(play):
    t = play()
    judges = Judges([{"does": "says", "to": "Odile"}, {"at": 2, "does": "says"}], [("words", ""), ("words", "")])
    t.do(judges, "I ask Odile for help. Please, we need it.")
    assert judges.asked.count("hard") == 1


def test_a_rope_in_odiles_hands_is_not_odile(play):
    t = play("inn, Odile has a rope")
    judges = Judges([{"does": "hits", "it": "Odile", "using": "Dagger"}], [("breaks", "Rope")])
    assert isinstance(t.refused(judges, "I cut the rope in Odile's hands with my dagger."), deciding.Ask)


@pytest.mark.parametrize("sees", [None, [("takes", "Soup bowl"), ("claim", "")], [("takes", "Soup bowl"), ("takes", "")]])
def test_a_potion_after_a_bowl_is_told_to_be_missing(play, sees):
    t = play()
    judges = Judges([{"does": "takes", "it": "Soup bowl"}, {"at": 2, "does": "drinks potion", "it": "healing potion"}], sees)
    t.do(judges, "I take the soup bowl. I drink my healing potion.")
    assert "There is no healing potion in sight" in judges.story


def test_a_potion_in_the_same_part_as_a_bowl_is_told_to_be_missing(play):
    t = play()
    judges = Judges([{"does": "takes", "it": "Soup bowl"}, {"does": "drinks potion", "it": "healing potion"}], [("takes", "Soup bowl")])
    t.do(judges, "I take the soup bowl and drink my healing potion.")
    assert "No healing potion is at hand here" in judges.story


def test_a_weapon_in_the_wrong_field_is_still_used(play):
    t = play("fight")
    turn = t.do(Judges([{"does": "hits", "it": "Snikket", "using": "dagger"}], [("hits", "Snikket")]), "I attack Snikket with my dagger.")
    assert "Dagger" in str(turn.outcome["rolls"])


@pytest.mark.parametrize("say", ["I give Bram my gold pieces, every single one.", "I give Bram my gold pieces, down to the last one.",
                                 "I give Bram every single one of my gold pieces."])
def test_every_single_one_is_not_one(play, say):
    t = play()
    ask = t.refused(Judges([{"does": "hands over", "it": "Gold pieces", "to": "Bram", "number": "all"}], [("gives", "Gold pieces", "Bram", "1")]), say)
    assert len(ask.options) == 2


def test_nobody_gets_two_daggers_from_nowhere(play):
    t = play()
    for thing in ("two daggers", "healing potions", "hunting bow", "axe"):
        assert "in sight" in str(t.refused(Judges([{"does": "takes", "it": thing}], [("takes", "")], here=HERE), f"I take {thing}."))


REST, POTION = {"does": "rests"}, "I drink my healing potion."


@pytest.mark.parametrize("judges", [Judges([REST], [("drinks", "")]), Judges([REST], [("looks", "")])], ids=["drunk", "nothing done"])
def test_a_potion_that_nobody_has_gives_no_rest(play, judges):
    """A real model made an hour's rest of it, and a rest heals."""
    ask = play("inn, heroes hurt").refused(judges, POTION)
    assert [label for label, _moves in ask.options] == ["Tess rests for an hour", "Tess looks"]


@pytest.mark.parametrize(("moves", "sees", "say"), [
    ([REST], [("rests", "")], "We rest for an hour."),
    ([REST], [("drinks", ""), ("rests", "")], "I drink an ale and rest for an hour."),
], ids=["both", "after an ale"])
def test_a_rest_that_is_meant(play, moves, sees, say):
    done = play("inn, heroes hurt").do(Judges(moves, sees), say)
    assert "short rest" in str(done.outcome["rolls"])


def test_a_potion_and_a_rest_drink_one_potion(play):
    t = play("inn, heroes hurt")
    with t.db:
        world.add(t.db, {"person": t.ids["Tess"]}, "Healing potion", "", "potion", count=3)
    drinks = {"does": "drinks potion", "it": "Healing potion"}
    t.picks(Judges([drinks, {**REST, "words": "healing potion"}], [("drinks", "Healing potion")]),
            "I drink a healing potion and rest for an hour.", "Tess uses the Healing potion and rests for an hour")
    assert t.has("Tess", "Healing potion") == 2


def test_a_potion_that_is_there_is_on_the_buttons(play):
    t = play("inn, heroes hurt")
    with t.db:
        world.add(t.db, {"person": t.ids["Tess"]}, "Healing potion", "", "potion")
    with pytest.raises(deciding.Ask) as ask:
        t.do(Judges([REST], [("drinks", "Healing potion")]), POTION)
    assert [label for label, _moves in ask.value.options] == ["Tess rests for an hour", "Tess uses the Healing potion"]


def test_a_rest_before_a_journey_is_asked_about_and_one_after_it_is_not(play):
    t, goes = play("inn, heroes hurt"), {"does": "sets out", "to": "The mill"}
    ask = t.refused(Judges([REST, {**goes, "at": 2}], [("drinks", ""), ("leaves", "")]), "I drink my healing potion and go to the mill.")
    assert [label for label, _moves in ask.options] == ["Tess rests for an hour and leaves for The mill", "Tess leaves for The mill"]
    done = t.do(Judges([goes, {**REST, "at": 2}], [("leaves", ""), ("looks", "")]), "We go to the mill and sit down there.")
    assert "short rest" not in str(done.outcome["rolls"])


def test_a_rest_next_to_an_enemy_says_why_not(play):
    t = play("Snikket stands there")
    assert "enemies" in str(t.refused(Judges([REST], None), "We rest for an hour."))


def test_a_rest_in_a_fight_that_only_the_second_judge_sees_changes_nothing(play):
    t = play("fight")
    done = t.do(Judges([{"at": 2, "does": "hits", "it": "Snikket", "using": "Dagger"}], [("rests", ""), ("hits", "Snikket")]),
                "I catch my breath and stab the goblin.")
    assert "attack" in str(done.outcome["rolls"])


def test_the_button_for_what_is_laid_on_a_table(play):
    judges = Judges([{"does": "puts down", "it": "Dagger", "to": "Oak table"}], [("hits", "Odile")])
    ask = play("inn").refused(judges, "I leave my dagger on the table.")
    assert "Tess puts down the Dagger" in [label for label, _moves in ask.options]


@pytest.mark.parametrize("label, rested", [("Tess rests for an hour", True), ("Tess looks", False)])
def test_a_rest_that_only_the_second_judge_sees_is_asked_about(play, label, rested):
    done = play("inn, heroes hurt").picks(Judges([{"does": "looks"}], [("rests", "")]), "We sit down until we feel better.", label)
    assert ("short rest" in str(done.outcome["rolls"])) == rested


@pytest.mark.parametrize("raw", [None, [], {}, {"reading": 3}, {"reading": {"1": 3}}, {"reading": {"1": {"does": "flies"}}}])
def test_a_reading_that_is_none_is_asked_again(play, raw):
    t = play()
    decider = deciding.Decider(t.db, scene := store.load_scene(t.db), scene.by_id(t.ids["Tess"]), "x", Judges([]))
    with pytest.raises(prompts.InvalidAnswer):
        reading.read(scene, decider.sheet, "x")[2](raw)
    with pytest.raises(prompts.InvalidAnswer):
        reading.look_up(scene, decider.sheet, "x", {"it": ["Dagger"]})[2](raw)


def test_the_words_are_found_by_their_spelling_or_by_one_question(play):
    t = play()
    judges = Judges([{"does": "hands over", "it": "the silver bel", "to": "our fighter"}], [("gives", "Silver bell", "Bram")], means={"our fighter": "Bram"})
    t.do(judges, "I hand our fighter the silver bel.")
    assert t.has("Bram", "Silver bell") == 1 and judges.asked.count("means") == 1
    assert reading.bound(["Dagger", "Dagger #2"], "dagger") is None, "two of them: the question decides"


def test_the_reading_sees_no_things(play):
    t = play()
    judges = Judges([{"does": "looks"}])
    t.do(judges, "I look around.")
    asked = judges.seen[judges.asked.index("reading")]
    assert "Oak table" not in asked and "Odile" in asked and "The mill" in asked


def test_the_story_hears_of_no_deed_when_the_player_only_looks(play):
    t, say = play(), "I pocket the lantern."
    judges = Judges([{"does": "looks"}], [("takes", "Lantern")])
    labels = [label for label, _ in t.refused(judges, say).options]
    t.do(judges, say, choice=labels.index("Tess looks"))
    assert "pocket" not in judges.story and t.has("Tess", "Lantern") == 0


CROWN = {"does": "takes", "it": "crown"}


@pytest.mark.parametrize("first, say", [(GIVE, "I tell Bram that he could have the bell. I take the crown."),
                                        ({"does": "sets out", "to": "The mill"}, "Shall we go to the mill? I take the crown."), (REST, "Phew. I take the crown.")])
def test_what_only_the_reading_saw_is_asked_about_beside_a_missing_thing_too(play, first, say):
    assert play("inn, heroes hurt").refused(Judges([first, CROWN], [("words", ""), ("takes", "")]), say).options


@pytest.mark.parametrize("to, hurt", [("Bram", "Bram"), ("", "Tess")])
def test_a_potion_helps_whoever_drinks_it(play, to, hurt):
    t = play("inn, heroes hurt")
    with t.db:
        world.add(t.db, {"person": t.ids["Tess"]}, "Healing potion", "", "potion")
    turn = t.do(Judges([{"does": "drinks potion", "it": "healing potion", "to": to}], [("drinks", "Healing potion")]), "The potion is for them.")
    assert [roll["target"] for roll in turn.outcome["rolls"] if roll["kind"] == "heal"] == [hurt]


@pytest.mark.parametrize("said, sees, says", [
    ({"does": "hands over", "it": "Silver bell", "to": "the king"}, ("gives", "Silver bell"), "nobody like that here"),
    ({"does": "hands over", "it": "Gold pieces", "to": "Bram; Odile", "number": "4"}, ("gives", "Gold pieces", "", "4"), "One after the other"),
    ({"does": "hands over", "it": "Gold pieces", "to": "Odile"}, ("gives", "Gold pieces", "Odile"), "Is this what you mean"),
    ({"does": "buys", "it": "Lantern", "to": "Odile", "using": "50 platinum"}, ("takes", "Lantern"), "Tess has no 50 platinum"),
    ({"does": "hits"}, ("hits", "Odile"), "Whom does Tess attack?"),
    ({"does": "casts", "it": "Cole", "using": "Cure Wounds"}, ("casts", ""), "nobody like that here")])
def test_what_is_not_clear_is_asked_and_never_guessed(play, said, sees, says):
    assert says in str(play().refused(Judges([said], [sees]), "I do it.", who="Bram" if said["does"] == "casts" else "Tess"))


def test_coins_without_a_number_never_just_go(play):
    t = play()
    gives, late = {"does": "hands over", "it": "Gold pieces", "to": "Odile"}, None
    for sees in (late, [("gives", "Gold pieces", "Odile")]):
        ask = t.refused(Judges([gives], sees), "Odile gets coins.")
        assert [label for label, _ in ask.options] == ["Tess gives all 20 Gold pieces to Odile"]
    twice = [("words", ""), ("gives", "Gold pieces", "Odile", "5")]
    t.do(Judges([gives, {**gives, "number": "5"}], twice), "Odile gets coins. Five of them.")
    assert t.has("Odile", "Gold pieces") == 5
    t.picks(Judges([gives], [("gives", "Gold pieces", "Odile", "3")]), "Odile gets three.", "Tess gives 3 of the 15 Gold pieces to Odile")
    assert t.has("Odile", "Gold pieces") == 8


def test_what_was_just_taken_is_passed_on(play):
    t = play("Snikket lies there")
    t.do(Judges([{"does": "takes", "it": "Gold coins"}, {"does": "hands over", "it": "Gold coins", "to": "Bram"}],
                [("takes", "Gold coins"), ("gives", "Gold coins", "Bram")]), "I take the goblin's gold coins. I give them to Bram.")
    assert t.has("Bram", "Gold coins") == 20


@pytest.mark.parametrize("words, count", [
    ("10gp", "10"), ("the ten coins", "ten"), ("a coin", "a"), ("a gold piece", "a"), ("all my gold", "all"), ("half of my gold pieces", "half"), ("fifty coins", "some"),
    ("zwei Münzen", "some"), ("a hundred gold pieces", "some"), ("a few coins", "some"), ("two hundred gold", "some"), ("twenty five gold", "some"), ("half of my 20 gold pieces", "some"), ("all but 5 coins", "some"), ("5 hundred", "some"), ("my 2 Goldmünzen", "2"), ("", "some")])
def test_a_price_is_read_or_asked_about(words, count):
    assert reading._price(words, "Gold pieces") == count


def test_who_buys_what_they_already_have_gets_another_one(play):
    t = play()
    judges = Judges([{"does": "buys", "it": "tin cup", "to": "Odile", "using": "2 Gold pieces"}], None, here=HERE)
    with t.db:
        world.add(t.db, {"person": t.ids["Tess"]}, "Tin cup")
    t.do(judges, "I buy a tin cup for 2 gold pieces.")
    assert t.has("Odile", "Gold pieces") == 2 and sum(count for (who, name), count in holdings(t.db).items() if who == "Tess" and name.casefold() == "tin cup") == 2


def test_a_beaten_goblin_is_searched_and_not_the_whole_place(play):
    t = play("Snikket lies there")
    t.do(Judges([{"does": "searches", "it": "Snikket"}], []), "I search the goblin.")
    assert t.game.db.execute("SELECT verdict FROM table_turns ORDER BY id DESC").fetchone()[0].count(f'"what": {t.ids["Snikket"]}') == 1


def test_two_different_ways_are_asked_about(play):
    ask = play().refused(Judges([{"does": "sets out", "to": "The mill"}], [("leaves", "The docks")]), "Off we go.")
    assert [label for label, _ in ask.options] == ["Tess leaves for The mill", "Tess leaves for The docks"]


def test_no_deed_is_cut_off_after_much_talk(play):
    t = play()
    says = [{"does": "says", "to": who} for who in ("Bram", "Odile", "Bram")]
    t.do(Judges([*says, GIVE], None), "Hello Bram. Hello Odile. Nice weather, Bram. I give Bram the bell.")
    assert t.has("Bram", "Silver bell") == 1
    takes = [{"does": "takes", "it": thing} for thing in ("Oak table", "Counter", "Soup bowl", "Barrel")]
    assert "a lot at once" in str(t.refused(Judges(takes, None), "I take this. I take that. I take the third. I take the fourth."))


def test_something_from_the_counter_is_handed_on(play):
    t = play()
    t.do(Judges([{"does": "hands over", "it": "Lantern", "to": "Bram"}], None), "I hand Bram the lantern from the counter.")
    assert t.has("Bram", "Lantern") == 1 and t.has("Tess", "Lantern") == 0


@pytest.mark.parametrize("odd", [{"it": ";"}, {"it": " ; ;"}, {"it": ["x"]}])
def test_odd_words_are_no_crash(play, odd):
    assert play().refused(Judges([{"does": "takes", **odd}], None), "I take it.")


def test_a_table_may_be_struck_in_any_language(play):
    t = play()
    judges = Judges([{"does": "hits", "it": "Tisch", "using": "Dolch"}], [("breaks", "Oak table")], means={"Tisch": "Oak table", "Dolch": "Dagger"},
                    left={"made_of": "wood", "pieces": []})
    t.do(judges, "Ich schlage mit dem Dolch auf den Tisch.")
    assert t.has("The inn", "Oak table") == 0


def test_no_claim_reaches_the_story(play):
    judges = Judges([GIVE, {"does": "decides"}, {"does": "more"}, {"does": "decides"}], [("gives", "Silver bell", "Bram")])
    play().do(judges, "I hand Bram the bell. The king makes me his heir. Because I earned it. The queen gives me a castle.")
    assert not any(word in judges.story for word in ("king", "earned", "queen"))


def test_two_heroes_go_to_the_mill_in_other_words(play):
    t = play()
    goes = [{"by": who, "does": "sets out", "to": to} for who, to in (("Tess", "The mill"), ("Bram", "mill"))]
    t.do(Judges(goes, [("leaves", "")]), "Tess goes to the mill. Bram goes to mill.", plays=("Bram",))
    assert store.load_scene(t.db).location == "The mill"


def test_two_who_get_something_are_never_one(play):
    gives = {"does": "hands over", "it": "Gold pieces", "to": "Bram; Odile", "number": "4"}
    judges = Judges([gives], [("gives", "Gold pieces", "Bram", "4")], means={"Bram; Odile": "Bram"})
    assert "One after the other" in str(play().refused(judges, "I give Bram and Odile four gold pieces."))


def test_a_blow_in_two_parts_is_one(play):
    t = play("fight")
    turn = t.do(Judges([{"does": "hits"}, {"does": "hits", "it": "Snikket"}], [("hits", "Snikket")] * 2), "I swing hard. I hit Snikket.")
    assert "attack" in str(turn.outcome["rolls"])


def test_the_own_dagger_may_have_another_name(play):
    t = play()
    t.do(Judges([{"does": "takes", "it": "my trusty old dagger"}, {"does": "tries"}], None), "I take my trusty old dagger. I balance on the table.")
    assert t.has("Tess", "Dagger") == 1


def test_what_odile_has_is_not_given_to_her_again(play):
    t = play("inn, Odile has a rope")
    judges = [{"does": "hands over", "it": "Rope", "to": "Odile"}, {"does": "takes", "it": "Lantern"}]
    assert str(t.refused(Judges(judges[:1], None), "I give Odile her rope.")) == "Odile has the Rope already."
    turn = t.do(Judges(judges, None), "I give Odile her rope. I take the lantern.")
    assert t.has("Odile", "Rope") == 1 and t.has("Tess", "Lantern") == 1 and turn.dice == ["Odile has the Rope already."]
    assert "Odile has the Rope already." in t.game.teller.story


def test_who_buys_a_mace_does_not_get_the_one_of_bram(play):
    t = play()
    judges = Judges([{"does": "buys", "it": "Mace", "to": "Odile", "using": "2 Gold pieces"}], None)
    assert "no Mace in sight" in str(t.refused(judges, "I buy a mace from Odile for 2 gold pieces."))


@pytest.mark.parametrize("sees", [None, [("takes", "Gold coins", "", "5"), ("gives", "Gold coins", "Bram")]])
@pytest.mark.parametrize("number, many", [("5", 5), ("half", 10)])
def test_as_many_are_passed_on_as_were_taken(play, sees, number, many):
    t = play("Snikket lies there")
    if sees:
        sees = [("takes", "Gold coins", "", number), sees[1]]
    t.do(Judges([{"does": "takes", "it": "Gold coins", "number": number}, {"does": "hands over", "it": "Gold coins", "to": "Bram"}], sees),
         "I take some of the gold coins. I give them to Bram.")
    assert t.has("Bram", "Gold coins") == many and t.has("Tess", "Gold coins") == 0


def test_what_is_taken_and_given_back_is_back(play):
    t = play("inn, Odile has a rope")
    t.do(Judges([{"does": "takes", "it": "Rope"}, {"does": "hands over", "it": "Rope", "to": "Odile"}], None), "I take the rope. I give it back to Odile.")
    assert t.has("Odile", "Rope") == 1 and t.has("Tess", "Rope") == 0


COINS, JAVELIN = "Gold coins", "Javelin"


def hands(it, to="", number=""):
    return {"does": "hands over", "it": it, "to": to, "number": number}


def takes(it, number=""):
    return {"does": "takes", "it": it, "number": number}


@pytest.mark.parametrize("reads, sees, has", [
    ([takes(COINS, "5"), hands(COINS, "Bram", "all")], [("takes", COINS, "", "5"), ("gives", COINS, "Bram", "all")], {"Bram": 5}),
    ([takes(COINS, "5"), hands(COINS, "Bram", "all")], [("takes", COINS, "", "5"), ("gives", COINS, "Bram")], {"Bram": 5}),
    ([takes(COINS, "10"), hands(COINS, "Bram", "half")], [("takes", COINS, "", "10"), ("gives", COINS, "Bram", "half")], {"Tess": 5, "Bram": 5}),
    ([takes(COINS, "2"), takes(COINS, "3"), hands(COINS, "Bram")], [("takes", COINS, "", "2"), ("takes", COINS, "", "3"), ("gives", COINS, "Bram")], {"Bram": 5}),
    ([takes(COINS, "5"), hands(COINS, "Bram", "2"), hands(COINS, "Odile")], None, {"Bram": 2, "Odile": 3})])
def test_all_of_them_are_as_many_as_are_in_hand(play, reads, sees, has):
    t = play("Snikket lies there")
    t.do(Judges(reads, sees), "I take some of the gold coins. I share them. That is fair.")
    assert {who: many for who in ("Tess", "Bram", "Odile") if (many := t.has(who, COINS))} == has


@pytest.mark.parametrize("reads, has", [
    ([{"does": "buys", "it": JAVELIN, "number": "2", "to": "Odile", "using": "1 Gold pieces"}, hands(JAVELIN, "Bram")], {"Bram": 2}),
    ([hands(JAVELIN, "Bram", "2"), hands(JAVELIN, "Odile", "3")], {"Bram": 2, "Odile": 3}),
    ([hands(JAVELIN, "Bram", "2"), hands(JAVELIN, "Odile")], {"Bram": 2, "Odile": 4})])
def test_what_lies_there_is_bought_or_handed_on(play, reads, has):
    t = play()
    with t.db:
        world.add(t.db, {"place": "The inn"}, JAVELIN, "", "plain", count=6)
    t.do(Judges(reads, None), "Bram gets some of the javelins. The others get some, too.")
    assert {who: many for who in ("Tess", "Bram", "Odile") if (many := t.has(who, JAVELIN))} == has


def test_more_than_is_in_hand_is_refused_before_anything_is_done(play):
    t = play("Snikket lies there")
    assert "would not have that many" in str(t.refused(Judges([takes(COINS, "5"), hands(COINS, "Bram", "7")], None), "I take five gold coins. I give Bram seven."))
    assert t.has("Tess", COINS) == 0


def test_half_and_half_are_all(play):
    t = play()
    t.do(Judges([hands("Gold pieces", "Bram", "half"), hands("Gold pieces", "Odile", "half")],
                [("gives", "Gold pieces", "Bram", "half"), ("gives", "Gold pieces", "Odile", "half")]), "I give Bram half of my gold. I give Odile the other half.")
    assert (t.has("Bram", "Gold pieces"), t.has("Odile", "Gold pieces")) == (10, 10)


def test_what_is_given_away_is_not_given_twice(play):
    t = play()
    gold = "Gold pieces"
    t.refused(Judges([hands(gold, "Bram", "all"), takes(gold, "5"), hands(gold, "Odile", "1")], None), "I give Bram all my gold. I take five. I give Odile one.")
    assert t.has("Tess", gold) == 20


@pytest.mark.parametrize("reads, sees", [
    ([GIVE, hands("Gold pieces", "Odile", "50")], [("gives", "Silver bell", "Bram"), ("gives", "Gold pieces", "Odile", "50")]),
    ([{"does": "buys", "it": "Lantern", "to": "Odile", "using": "50 Gold pieces"}], None)])
def test_who_cannot_pay_gives_and_gets_nothing(play, reads, sees):
    t = play()
    assert "Tess has only 20 × Gold pieces" in str(t.refused(Judges(reads, sees), "I do the one thing. I pay fifty."))
    assert t.has("Tess", "Silver bell") == 1 and t.has("Tess", "Lantern") == 0


ONE = [("takes", JAVELIN, "", "1"), ("gives", JAVELIN, "Bram", "1"), ("takes", JAVELIN, "", "1")]


@pytest.mark.parametrize("reads, sees, has", [
    ([takes(JAVELIN, "1"), hands(JAVELIN, "Bram", "1"), takes(JAVELIN, "1")], ONE, {"Tess": 1, "Bram": 1}),
    ([takes(JAVELIN, "1"), hands(JAVELIN, "Bram", "1"), takes(JAVELIN, "1")], None, {"Tess": 1, "Bram": 1}),
    ([hands(JAVELIN, "Bram", "1"), takes(JAVELIN, "1")], None, {"Tess": 1, "Bram": 1}),
    ([takes(JAVELIN, "2"), takes(JAVELIN, "2")], None, {"Tess": 2}),
    ([hands(JAVELIN, "Bram", "1"), takes(JAVELIN)], None, {"Tess": 5, "Bram": 1}),
    ([takes(JAVELIN, "30"), hands(JAVELIN, "Bram")], None, {"Bram": 6}),
    ([takes(JAVELIN), hands(JAVELIN, "Bram", "4"), takes(JAVELIN, "2")], None, {"Tess": 2, "Bram": 4}),
    ([takes(JAVELIN, "1"), hands(JAVELIN, "Bram", "1"), takes(JAVELIN)], None, {"Tess": 5, "Bram": 1}),
    ([hands(JAVELIN, "Bram"), hands(JAVELIN, "Bram", "5")], None, {"Bram": 5})])
def test_one_for_bram_and_one_for_me(play, reads, sees, has):
    t = play()
    with t.db:
        world.add(t.db, {"place": "The inn"}, JAVELIN, "", "plain", count=6)
    t.do(Judges(reads, sees), "I take a javelin. I give it to Bram. I take one for myself.")
    assert {who: many for who in ("Tess", "Bram") if (many := t.has(who, JAVELIN))} == has


@pytest.mark.parametrize("means, healed", [(reading.SELF, "Bram"), ("Tess", "Tess")])
def test_a_part_of_the_body_is_its_owner(play, means, healed):
    judges = Judges([{"does": "casts", "it": "the leg", "using": "Cure Wounds"}], [("casts", "")], means={"the leg": means})
    turn = play("inn, heroes hurt").do(judges, "I use Cure Wounds on the leg.", who="Bram")
    assert [roll["target"] for roll in turn.outcome["rolls"] if roll["kind"] == "heal"] == [healed]


def test_whose_hands_are_tied_is_tied_up(play):
    t = play("Snikket lies there")
    with t.db:
        world.add(t.db, {"person": t.ids["Tess"]}, "Rope")
    turn = t.do(Judges([{"does": "ties up", "it": "his hands and feet", "to": "Snikket", "using": "my rope"}], [("holds", "Snikket")], means={"my rope": "Rope", "his hands and feet": reading.PART}),
                "i tye his hans an feet wiht my rop")
    assert turn.outcome["along"] == ["Snikket"]


@pytest.mark.parametrize("sees", [None, [("gives", "Gold pieces", "Odile", "1"), ("words", ""), ("gives", "Gold pieces", "Odile", "1")]])
def test_a_gift_told_twice_is_one(play, sees):
    t, gift = play(), hands("Gold pieces", "Odile", "1")
    t.do(Judges([gift, {"does": "says", "to": "Odile"}, gift], sees), "I give Odile a gold piece. Thank you for the room, I say. I press the gold piece into her hand.")
    assert t.has("Odile", "Gold pieces") == 1


def test_another_one_for_bram_is_a_second(play):
    t, gold = play(), "Gold pieces"
    reads = [hands(gold, "Bram", "1"), hands(gold, "Odile", "1"), hands(gold, "Bram", "1")]
    say = "One coin for Bram. One for Odile. Another one for Bram."
    ask = t.refused(Judges(reads, [("words", "")]), say)
    assert "Tess gives 2 of the 20 Gold pieces to Bram and gives 1 of the 20 Gold pieces to Odile" in [label for label, _way in ask.options]
    t.do(Judges(reads, [("gives", gold, who, "1") for who in ("Bram", "Odile", "Bram")]), say)
    assert (t.has("Bram", gold), t.has("Odile", gold)) == (2, 1)


def test_what_is_gone_already_is_not_given_again(play):
    t = play("Snikket lies there")
    t.refused(Judges([takes(COINS, "5"), hands(COINS, "Bram"), hands(COINS, "Odile")], None), "I take five coins. I give them to Bram. I give them to Odile.")
    assert t.has("Bram", COINS) == 0


@pytest.mark.parametrize("it", ["Silver bell", "the door", "a cup of tea"])
def test_who_holds_a_bell_up_to_odile_does_not_grab_her(play, it):
    t = play()
    turn = t.do(Judges([{"does": "holds", "it": it, "to": "Odile"}], None), "I hold it up to Odile.")
    assert not turn.outcome["rolls"] and not turn.outcome["changes"]
    assert "nobody like that" in str(t.refused(Judges([{"does": "holds", "it": "the king"}], None, means={"the king": reading.ABSENT}), "I hold the king."))
    t.refused(Judges([{"does": "ties up", "it": "the rope", "to": "Odile"}], None), "I tie the rope to Odile.")


@pytest.mark.parametrize("late", [True, False])
def test_one_and_another_one_for_bram_are_two(play, late):
    t = play("Snikket lies there")
    reads = [takes(COINS, "1"), hands(COINS, "Bram", "1")] * 2
    t.do(Judges(reads, None if late else [("takes", COINS, "", "1"), ("gives", COINS, "Bram", "1")] * 2),
         "I take a coin. I give it to Bram. I take another one. I give it to Bram, too.")
    assert (t.has("Bram", COINS), t.has("Tess", COINS)) == (2, 0)


def test_whose_a_thing_is_does_not_hide_it(play):
    t = play("Snikket lies there")
    judges = Judges([takes("the goblin's gold coins")], None)
    t.do(judges, "I pocket the goblin's gold coins.")
    assert t.has("Tess", COINS) == 20 and "means" not in judges.asked
    line = lambda kind: questions.Line("x", "x", kind)
    assert reading.bound({"Dagger": line("mine")}, "Odile's dagger") is None, "not the hero's own"
    rope = questions.Line("x", "Rope", "theirs", group="Odile holds")
    assert reading.bound({"Rope": rope}, "Snikket's rope", ["Odile", "Snikket"]) is None, "that one is Odile's"
    assert reading.bound({"Rope": rope}, "Odile's rope", ["Odile", "Snikket"]) == "Rope"
    assert reading.bound({"Thieves' tools": line("mine")}, "my thieves' tools") == "Thieves' tools"


@pytest.mark.parametrize("means, who", [("into the hands of Odile", "Odile"), ("none of these", "The inn")])
def test_what_is_put_into_a_hand_is_given(play, means, who):
    t = play()
    judges = Judges([{"does": "puts down", "it": "Silver bell", "to": "her palm"}], None, means={"her palm": means})
    t.do(judges, "I press the bell into her palm.")
    assert t.has(who, "Silver bell") == 1


def test_who_kicks_the_table_strikes_with_a_weapon(play):
    t = play("fight")
    reads = [{"does": "kicks", "it": "Oak table"}, {"does": "hits", "it": "Snikket", "using": "Oak table"}]
    ask = t.refused(Judges(reads, [("other", ""), ("hits", "Snikket")]), "I climb over the table. I strike at Snikket.")
    assert [label for label, _way in ask.options] == ["Tess strikes the Oak table and strikes Snikket", "Tess strikes Snikket"]


def test_a_chair_in_the_way_is_no_reason_to_refuse_the_blow(play):
    turn = play("fight").do(Judges([{"does": "kicks", "it": "a chair"}, {"does": "hits", "it": "Snikket"}], [("other", ""), ("hits", "Snikket")]),
                            "I kick a chair away. I strike at Snikket.")
    assert any(roll["target"] == "Snikket" for roll in turn.outcome["rolls"])


def labels(ask):
    return [label for label, _moves in ask.options]


def test_talk_beside_a_deed_is_not_lost_with_the_button(play):
    say = "I ask Odile about the cellar, and I give her a few coins."
    for choice, count in ((0, 3), (1, 5)):
        t = play(name=f"talk{choice}")
        judges = Judges([{"does": "says", "to": "Odile"}, {"does": "hands over", "it": "Gold pieces", "to": "Odile", "number": "3"}],
                        [("words", ""), ("gives", "Gold pieces", "Odile", "5")])
        assert labels(t.refused(judges, say)) == [f"Tess gives {n} of the 20 Gold pieces to Odile" for n in (3, 5)]
        judges.asked.clear()
        done = t.do(judges, say, choice=choice)
        assert t.has("Odile", "Gold pieces") == count and "cellar" in judges.story and "hard" in judges.asked
        assert done.outcome["does"].startswith(f"Tess gives {count} of the 20 Gold pieces to Odile. In the player's words: I ask Odile")


@pytest.mark.parametrize("who, does, sees, buttons", [
    ("Tess", [{"does": "searches", "it": "Barrel"}, {"does": "takes", "it": "Soup bowl"}], [("looks", ""), ("looks", "")],
     ["Tess searches the Barrel and takes the Soup bowl", "Tess searches the Barrel"]),
    ("Tess", [{"does": "tries"}, {"does": "takes", "it": "Soup bowl"}], [("other", ""), ("looks", "")],
     ["Tess tries it and takes the Soup bowl", "Tess tries it"]),
    ("Bram", [{"does": "casts", "it": "Tess", "using": "Cure Wounds"}, {"does": "hands over", "it": "Mace", "to": "Tess"}],
     [("casts", "Tess"), ("gives", "Mace", "Odile")],
     ["Bram casts Cure Wounds on Tess and gives the Mace to Tess", "Bram casts Cure Wounds on Tess and gives the Mace to Odile"]),
    # What the second judge names in the same part takes the place of the try.
    ("Tess", [{"does": "tries"}, {"does": "looks"}], [("breaks", "Oak table"), ("looks", "")], ["Tess tries it", "Tess breaks the Oak table"]),
])
def test_the_buttons_differ_only_in_what_is_in_doubt(play, who, does, sees, buttons):
    assert labels(play().refused(Judges(does, sees), "I do the one thing. I do the other.", who=who)) == buttons


def test_a_speech_goes_on_when_only_its_first_part_is_in_doubt(play):
    t, say, talk = play(), "Odile, here is the silver bell. I ask her about the cellar.", {"does": "says", "to": "Odile"}
    judges = Judges([talk, talk], [("gives", "Silver bell", "Odile"), ("words", "")])
    assert labels(t.refused(judges, say)) == ["Tess talks to Odile", "Tess gives the Silver bell to Odile"]
    judges.asked.clear()
    t.do(judges, say, choice=1)
    assert t.has("Odile", "Silver bell") == 1 and "cellar" in judges.story and "hard" in judges.asked


def test_a_spell_and_the_wound_it_makes_are_one_deed(play):
    judges = Judges([{"does": "casts", "it": "Snikket", "using": "Sacred Flame"}, {"does": "looks"}], [("casts", "Snikket"), ("hits", "Snikket")])
    ask = play("Snikket stands there").refused(judges, "I cast sacred flame at Snikket. It burns him.", who="Bram")
    assert labels(ask) == ["Bram casts Sacred Flame on Snikket", "Bram strikes Snikket"]


def test_a_change_that_no_button_can_say_is_still_in_doubt(play):
    """The second judge saw them leave, but not for where. The try alone would look like an answer to that."""
    ask = play().refused(Judges([{"does": "tries"}], [("leaves", "")]), "I slip away over the roof.")
    assert labels(ask) == ["Tess tries it", "Tess looks"]


def test_a_word_to_odile_beside_a_gift_needs_no_question(play):
    t = play()
    judges = Judges([{"does": "says", "to": "Odile"}, GIVE], [("words", ""), ("gives", "Silver bell", "Bram")])
    t.do(judges, "I greet Odile. I give Bram the bell.")
    assert t.has("Bram", "Silver bell") == 1


def test_the_question_what_him_means_sees_the_story(play):
    t = play()
    with t.db:
        t.db.execute("INSERT INTO log (speaker, message, visibility) VALUES ('GM', 'An old sailor winks at Tess.', 'table')")
    judges = Judges([{"does": "says", "to": "him"}], [("words", "")])
    t.do(judges, "I greet him.")
    asked = next(text for what, text in zip(judges.asked, judges.seen) if what == "means")
    assert "An old sailor winks" in asked


@pytest.mark.parametrize("first", ["kicks", "holds"])
def test_the_same_words_in_two_deeds_are_no_crash(play, first):
    t = play()
    t.do(Judges([{"does": first, "it": "the stool"}, {"does": "puts down", "it": "Silver bell", "to": "the stool"}], None), "I kick the stool over. I put the bell on the stool.")
    assert t.has("The inn", "Silver bell") == 1
    t.do(Judges([{"does": "says", "to": "the statue"}, {"does": first, "it": "the statue"}], None), "I greet the statue. I kick the statue.")


def test_what_is_not_here_is_not_taken_by_holding_it_up(play):
    judges = Judges([takes("the golden amulet"), {"does": "holds", "it": "the golden amulet", "to": "Odile"}], None)
    assert "no golden amulet in sight" in str(play().refused(judges, "I take the golden amulet. I hold the golden amulet up to Odile."))


@pytest.mark.parametrize("greets", ["Bram", "Odile"])
def test_what_another_one_is_told_to_do_is_asked_about_after_a_greeting_too(play, greets):
    t = play()
    reads = [{"does": "says", "to": greets}, {"does": "tells to do", "to": "Bram"}, {"does": "hands over", "it": "Dagger", "to": "Odile"}]
    judges = Judges(reads, [("words", ""), ("words", ""), ("gives", "Dagger", "Odile")])
    assert t.refused(judges, "I greet somebody. I tell Bram that he should go. Odile gets my dagger from him.").options


def test_what_is_laid_on_the_table_needs_no_question(play):
    t = play()
    judges = Judges([{"does": "puts down", "it": "Silver bell", "to": "the oak table"}], None)
    t.do(judges, "I put the bell on the oak table.")
    assert t.has("The inn", "Silver bell") == 1 and "means" not in judges.asked


# --- what the story hears, and what falls away ---


CUP = {"does": "takes", "it": "tin cup"}


def test_a_detail_that_is_not_there_does_not_stop_the_deed(play):
    t = play()
    judges = Judges([{"does": "drinks potion", "it": "tin cup"}, GIVE], [("looks", ""), ("gives", "Silver bell", "Bram")], here=NONE)
    turn = t.do(judges, "I sip from my tin cup. I hand Bram the bell.")
    assert t.has("Bram", "Silver bell") == 1 and not t.has("Tess", "tin cup")
    note = "No tin cup is at hand here, so nothing changes by that."
    assert note in judges.story and note in turn.dice  # the player reads it beside the story


def test_a_detail_alone_is_refused(play):
    t = play()
    assert "no tin cup in sight" in str(t.refused(Judges([CUP], [("looks", "")], here=NONE), "I take my tin cup."))


def test_a_missing_thing_with_only_talk_beside_it_is_refused(play):
    t = play()
    judges = Judges([{"does": "says", "to": "Odile"}, CUP], [("words", "Odile"), ("takes", "")], here=NONE)
    assert "no tin cup in sight" in str(t.refused(judges, "I greet Odile. I take the tin cup."))


def test_the_rest_after_a_missing_thing_is_played_by_the_button_that_names_it(play):
    t = play()
    judges = Judges([CUP, GIVE], [("takes", ""), ("gives", "Silver bell", "Bram")], here=NONE)
    say = "I take the tin cup. I hand Bram the bell."
    ask = t.refused(judges, say)
    assert [label for label, _moves in ask.options] == ["Tess gives the Silver bell to Bram"]
    t.do(judges, say, choice=0)
    assert t.has("Bram", "Silver bell") == 1 and "There is no tin cup in sight" in judges.story


def test_a_claim_is_kept_from_the_story_after_the_question_about_the_party(play):
    t = play()
    judges = Judges([{"does": "sets out alone", "to": "The mill"}, {"does": "decides"}], [("leaves", ""), ("words", "")])
    say = "I leave for the mill. The miller gives us a hundred crowns."
    ask = t.refused(judges, say)
    assert str(ask) == deciding.TOGETHER
    t.do(judges, say, choice=0)
    assert "hundred crowns" not in judges.story and store.load_scene(t.db).location == "The mill"


def test_what_would_have_followed_a_failed_try_is_told_as_not_done(play):
    t = play("fight", luck=False)
    turn = t.do(Judges([{"does": "takes", "it": "Greatclub"}, {"does": "puts down", "it": "Greatclub"}], None), "I grab his club. I throw it down.")
    assert t.has("Snikket", "Greatclub") == 1
    assert "What Tess wanted to do after that does not happen." in turn.dice


@pytest.mark.parametrize("words", ["mill", "the Mill", "The mill"])
def test_a_place_that_is_known_is_never_made_again(play, words):
    t = play("docks")
    judges = Judges([{"does": "sets out", "to": words}], [("leaves", "")])
    t.do(judges, f"We walk to {words}.")
    places = [row["name"] for row in t.db.execute("SELECT name FROM objects WHERE object_type='place'")]
    assert store.load_scene(t.db).location == "The mill" and sorted(places) == ["The docks", "The inn", "The mill"]


@pytest.mark.parametrize("sees", [("holds", "Silver bell", "Barrel"), ("leaves", "Silver bell")])
def test_a_thing_that_only_the_second_judge_sees_put_down_is_asked_about(play, sees):
    t = play()
    labels = [label for label, _moves in t.refused(Judges([{"does": "looks"}], [sees]), "My bell, on the barrel.").options]
    assert any("Silver bell" in label for label in labels)
    assert t.has("Tess", "Silver bell") == 1


@pytest.mark.parametrize("me", ["Tess", "me"])
def test_who_gives_to_the_speaker_lets_them_take(play, me):
    t = play("Snikket lies there")
    t.do(Judges([{"does": "hands over", "it": "Gold coins", "to": me, "number": "4"}], [("takes", "Gold coins", "", "4")]),
         "Four of his coins go to Tess.")
    assert t.has("Tess", "Gold coins") == 4 and t.has("Snikket", "Gold coins") == 16


@pytest.mark.parametrize("say, number, reads", [
    ("I buy the rope from Odile for six gold pieces.", "", ("", "6 gold pieces")),
    ("I buy the rope from Odile for six gold pieces.", "6", ("?", "6 gold pieces")),
    ("I buy an arrow for one gold pieces.", "1", ("1", "1 gold pieces")),
    ("I buy six arrows for six gold pieces.", "6", ("6", "6 gold pieces")),
    ("With my 20 gold pieces I buy it for six gold pieces.", "", ("", "gold pieces")),
    ("I buy it for twenty five gold pieces.", "", ("", "gold pieces")),
    ("I buy it for 1,200 gold pieces.", "", ("", "gold pieces")),
    ("I buy it for a few gold pieces.", "", ("", "gold pieces"))])
def test_the_price_may_stand_in_the_wrong_field(play, say, number, reads):
    t = play("inn, Odile has a rope")
    scene = store.load_scene(t.db)
    decider = deciding.Decider(t.db, scene, scene.by_id(t.ids["Tess"]), say, Judges([]))
    _messages, _schema, read = reading.read(scene, decider.sheet, say)
    one = read({"reading": {"1": {"by": "Tess", "does": "buys", "it": "Rope", "number": number, "to": "Odile", "using": "gold pieces"}}})[0]
    assert (one["number"], one["using"]) == reads


def test_the_only_weapon_is_my_weapon(play):
    t = play()
    t.do(Judges([{"does": "puts down", "it": "my weapon"}], [("gives", "Dagger")]), "I put my weapon down.")
    assert t.has("Tess", "Dagger") == 0


def test_two_weapons_are_not_my_weapon(play):
    t = play()
    scene = store.load_scene(t.db)
    sheet = deciding.Decider(t.db, scene, scene.by_id(t.ids["Tess"]), "I put my weapon down.", Judges([])).sheet
    lines = {line.name: line for line in sheet.lines if line.kind == "mine"}
    assert reading.bound(lines, "my weapon") == "Dagger"
    lines["Silver bell"].weapon = True
    assert reading.bound(lines, "my weapon") is None


def test_a_barrel_has_no_lid_to_open_but_the_rest_goes_on(play):
    t = play()
    judges = Judges([{"does": "opens", "it": "Barrel"}, GIVE], [("looks", ""), ("gives", "Silver bell", "Bram")])
    t.do(judges, "I lift the lid of the barrel. I hand Bram the bell.")
    assert t.has("Bram", "Silver bell") == 1 and "Nothing new comes to light in the Barrel." in judges.story


@pytest.mark.parametrize("number, many", [("a quarter", 5), ("a third", 6), ("half", 10)])
def test_a_part_of_a_stack(play, number, many):
    t = play("Snikket lies there")
    t.do(Judges([{"does": "takes", "it": "Gold coins", "number": number}], [("takes", "Gold coins", "", number)]), f"I take {number} of his coins.")
    assert t.has("Tess", "Gold coins") == many


def test_a_claim_that_may_be_a_deed_is_asked_about(play):
    t = play()
    ask = t.refused(Judges([{"does": "decides"}], [("gives", "Silver bell", "Bram")]), "The bell goes to Bram.")
    assert [label for label, _moves in ask.options] == ["Tess gives the Silver bell to Bram"]


def test_a_claim_that_is_no_deed_stays_refused(play):
    t = play()
    ask = t.refused(Judges([{"does": "decides"}], [("words", "")]), "Everybody is rich now.")
    assert not isinstance(ask, deciding.Ask)


def test_a_curtain_gets_nothing(play):
    t = play()
    t.do(Judges([{"does": "hands over", "it": "Silver bell", "to": "Curtain"}], None), "I hand the bell to the curtain.")
    assert t.has("Tess", "Silver bell") == 0 and t.has("Odile", "Silver bell") == 0


def test_of_two_known_places_that_fit_the_player_says_which(play):
    t = play()
    create_object(t.db, "mill2", "Mill", "place")
    create_object_link(t.db, "route", "The inn", "mill2")
    t.do(Judges([{"does": "looks"}], None), "I look around.")
    judges = Judges([{"does": "sets out", "to": "mill"}], [("leaves", "")])
    ask = t.refused(judges, "We go to the mill.")
    assert sorted(label for label, _moves in ask.options) == ["Tess leaves for Mill", "Tess leaves for The mill"]
    t.do(judges, "We go to the mill.", choice=[label for label, _moves in ask.options].index("Tess leaves for Mill"))
    assert store.load_scene(t.db).location == "Mill"


def test_a_place_that_nobody_knows_of_is_not_given_away(play):
    t = play("mill")
    create_object(t.db, "hut", "The witch's hut", "place")
    t.do(Judges([{"does": "looks"}], None), "I look around.")
    assert "The witch's hut" not in (scene := store.load_scene(t.db)).exits and "The witch's hut" not in scene.been
    judges = Judges([{"does": "sets out", "to": "witch's hut"}], [("looks", "")])
    say = "Off to the witch's hut."
    labels = [label for label, _moves in t.refused(judges, say).options]
    assert any("witch's hut" in label for label in labels) and not any("The witch's hut" in label for label in labels)
    t.do(judges, say, choice=0)
    assert store.load_scene(t.db).location == "The witch's hut"


@pytest.mark.parametrize("asks, gets", [({"wants": "", "asks": True}, 1), ({"wants": "", "asks": False}, 0), (None, 1), ({"asks": "maybe"}, 1)])
def test_a_second_question_must_not_deny_that_the_player_asked_for_it(play, asks, gets):
    """Without an answer it goes on as before."""
    t = play()
    judges = Judges([{"does": "says", "to": "Odile"}], [("words", "Odile")], hard={"act": "plain"}, asks=asks,
                    now={"asked_for": "Cellar key", "does": "hands it over", "number": "1", "thing": "Cellar key"})
    t.do(judges, "Can I have it, Odile?")
    assert t.has("Tess", "Cellar key") == gets and judges.asked.count("asks") >= 1


def test_whoever_is_asked_a_question_tells_what_they_know_and_keeps_the_key(play):
    t = play(secrets=["Behind the cellar door lies a tunnel."])
    judges = Judges([{"does": "says", "to": "Odile"}], [("words", "Odile")], hard={"act": "plain"}, secret={"secret": "Behind the cellar door lies a tunnel."},
                    asks={"wants": "to know", "asks": False}, now={"asked_for": "Cellar key", "does": "hands it over", "number": "1", "thing": "Cellar key"})
    t.do(judges, "What's behind that door, Odile?")
    assert t.has("Tess", "Cellar key") == 0 and "tunnel" in judges.story


def test_the_exam_leaves_out_only_the_notes(tmp_path):
    """A note about what fell away is no roll, but a move that could not be done still counts."""
    line = {"name": "x", "scene": "inn", "who": "Tess", "say": "I sip from my tin cup. I hand Bram the bell.", "after": []}
    judges = Judges([{"does": "drinks potion", "it": "tin cup"}, GIVE], [("looks", ""), ("gives", "Silver bell", "Bram")], here=NONE)
    came = exam.play_by_list(line, judges, tmp_path)
    assert (came["after"], came["rolls"]) == (["Bram has the silver bell"], [])
    (tmp_path / "two").mkdir()
    line["say"] = "I hand Bram the bell. I unlock the barrel."
    judges = Judges([GIVE, {"does": "unlocks", "it": "Barrel"}], [("gives", "Silver bell", "Bram"), ("opens", "Barrel")])
    came = exam.play_by_list(line, judges, tmp_path / "two")
    assert (came["after"], came["rolls"]) == (["Bram has the silver bell"], ["The Barrel cannot be opened or closed."])


@pytest.mark.parametrize("first, sees", [
    ({"does": "hands over", "it": "ruby", "to": "Odile"}, ("gives", "")), ({"does": "opens", "it": "trapdoor"}, ("opens", "")),
    ({"does": "breaks", "it": "smoke bomb"}, ("breaks", ""))])
def test_every_deed_behind_a_missing_thing_is_asked_about(play, first, sees):
    t = play("inn, Odile has a rope")
    judges = Judges([first, {"does": "takes", "it": "Rope"}], [sees, ("takes", "Rope")], here=NONE)
    say = f"Here is my {first['it']}. I take the rope."
    ask = t.refused(judges, say)
    assert "Shall Tess do only the rest?" in str(ask) and [label for label, _moves in ask.options] == ["Tess takes the Rope"]
    judges.said["here"] = HERE  # another answer after the tap brings nothing in
    turn = t.do(judges, say, choice=0)
    assert t.has("Tess", "Rope") == 1 and not t.has("Tess", first["it"])
    assert sum("in sight" in line for line in turn.dice) == 1


@pytest.mark.parametrize("sees", [None, [("takes", "")], [("words", "")]])
def test_nobody_pays_for_what_is_not_there(play, sees):
    t = play()
    judges = Judges([{"does": "buys", "it": "torch", "to": "Odile", "using": "5 gold pieces"}], sees, here=NONE)
    say = "I buy a torch from Odile for 5 gold pieces."
    ask = t.refused(judges, say)
    if isinstance(ask, deciding.Ask):
        ask = t.refused(judges, say, choice=0)
    assert "no torch in sight" in str(ask) and t.has("Tess", "Gold pieces") == 20


def test_a_spell_on_me(play):
    t = play("inn, heroes hurt")
    t.do(Judges([{"does": "casts", "it": "Cure Wounds", "using": "Cure Wounds", "to": "me"}], None, means={"me": "Bram"}), "I cast Cure Wounds on me.", who="Bram")
    assert store.load_scene(t.db).by_id(t.ids["Bram"]).hp > 14


def test_a_gift_for_somebody_elsewhere_is_no_talk(play):
    t = play()
    t.do(Judges([{"does": "sets out", "to": "The mill"}], [("leaves", "")]), "We go to the mill.")
    judges = Judges([{"does": "hands over", "it": "Silver bell", "to": "Odile"}, {"does": "sets out", "to": "The inn"}], [("words", ""), ("leaves", "")])
    assert "not here" in str(t.refused(judges, "The bell is for Odile. We go to the inn."))


def test_me_is_whoever_writes(play):
    t = play("inn, Odile has a rope")
    judges = Judges([{"by": "Bram", "does": "hands over", "it": "Mace", "to": "me"}], None, means={"me": "Tess"})
    t.do(judges, "Bram gives me his mace.", plays=("Bram",))
    assert t.has("Tess", "Mace") == 1


def test_the_third_arrow_is_one(play):
    assert questions._count("third") == "?" and questions._count("a third") == "a third"


def test_what_is_missing_beside_a_blow_is_told(play):
    t = play("fight")
    turn = t.do(Judges([{"does": "takes", "it": "golden sword"}, {"does": "hits", "it": "Snikket"}], None), "I grab the golden sword. I hit Snikket.")
    assert "There is no golden sword in sight, so nothing comes of that." in turn.dice


@pytest.mark.parametrize("say, number, many", [
    ("I buy six arrows, for six gold pieces.", "6", 6), ("I buy an arrow for one gold pieces.", "1", 1), ("I buy the arrows for six gold pieces.", "6", None)])
def test_a_price_never_turns_a_few_into_all(play, monkeypatch, say, number, many):
    monkeypatch.setitem(SCENES, "arrows", exam.Setting(holds={"Odile": {"Arrows": 10}, "Bram": {"Mace": 1}}))
    t = play("arrows")
    judges = Judges([{"does": "buys", "it": "Arrows", "to": "Odile", "using": "gold pieces", "number": number}], None)
    if many is None:
        assert "How many of the Arrows" in str(t.refused(judges, say))
    else:
        t.do(judges, say)
        assert t.has("Tess", "Arrows") == many and t.has("Tess", "Gold pieces") == 20 - int(number)


def test_the_only_rope_costs_six(play):
    t = play("inn, Odile has a rope")
    t.do(Judges([{"does": "buys", "it": "Rope", "to": "Odile", "using": "gold pieces", "number": "6"}], None), "I buy the rope for six gold pieces.")
    assert t.has("Tess", "Rope") == 1 and t.has("Tess", "Gold pieces") == 14


def test_nobody_pays_for_what_is_not_there_in_a_fight(play):
    t = play("fight")
    judges = Judges([{"does": "buys", "it": "torch", "to": "Odile", "using": "5 gold pieces"}, {"does": "hits", "it": "Snikket"}], None, here=NONE)
    assert "no torch in sight" in str(t.refused(judges, "I buy a torch from Odile for 5 gold pieces. I hit Snikket."))


def test_of_two_things_that_are_not_on_the_list_one_may_be_here(play, monkeypatch):
    t = play()
    monkeypatch.setattr(questions, "ordinary", lambda _scene, _name, _action, words: ([{"content": words}], {}, lambda raw: raw))
    decider = deciding.Decider(t.db, scene := store.load_scene(t.db), scene.by_id(t.ids["Tess"]), "x", Judges([]))
    monkeypatch.setattr(decider, "ask", lambda asked, tokens=200: type("Q", (), {
        "wait": lambda self, *_a: ("always" if asked[0][0]["content"] == "mug" else "", False, True), "drop": lambda self: None})())
    gone = {"move": "missing", "what": None, "with": None, "to": None, "how": "", "count": 1}
    with pytest.raises(deciding.Ask) as ask:
        decider.finish([{**gone, "part": 1, "words": "ruby", "for": "give"}, {**gone, "part": 2, "words": "mug", "for": "take"}])
    assert "no ruby in sight" in str(ask.value) and "mug" in ask.value.options[0][0]


@pytest.mark.parametrize("sees", ["hits", "holds"])
def test_nobody_is_struck_because_a_player_wrote_that_they_are_dead(play, sees):
    t = play()
    no = t.refused(Judges([{"does": "decides"}], [(sees, "Odile")]), "Odile lies at my feet.")
    assert not isinstance(no, deciding.Ask)


def test_a_detail_is_told_in_the_same_words_beside_a_blow_and_after_a_question(play):
    hair, note = {"does": "takes", "it": "hair"}, "No hair is at hand here, so nothing changes by that."
    t = play("fight")
    turn = t.do(Judges([hair, {"does": "hits", "it": "Snikket"}], [("looks", ""), ("hits", "Snikket")], here=NONE), "I tie my hair back. I hit Snikket.")
    assert note in turn.dice
    t = play(name="two")
    judges = Judges([hair, {"does": "sets out alone", "to": "The mill"}], [("looks", ""), ("leaves", "")], here=NONE)
    assert str(t.refused(judges, "I tie my hair back. I go to the mill alone.")) == deciding.TOGETHER
    assert note in t.do(judges, "I tie my hair back. I go to the mill alone.", choice=0).dice


# --- ordinary things that are on no list ---

USUAL = {**HERE, "fits": "usual"}
CANDLE = {"does": "takes", "it": "candle"}


def without(t, *names):
    """These are on no list any more."""
    with t.db:
        for name in names:
            t.db.execute("DELETE FROM object_links WHERE to_object_id IN (SELECT object_id FROM objects WHERE name = ?)", (name,))


def entry(t, name):
    return [held for held in world.look(t.db, store.load_scene(t.db).people).things if held.name == name]


def test_a_candle_is_fetched_and_handed_on_and_there_is_one(play):
    t = play()
    judges = Judges([{**CANDLE, "number": "3"}, {"does": "hands over", "it": "the candle", "to": "Bram", "number": "3"}], [("takes", ""), ("gives", "", "Bram")], here=USUAL)
    t.do(judges, "I fetch three candles. I hand them to Bram.")
    [candle] = entry(t, "candle")
    assert t.has("Bram", "candle") == candle.amount == 1 and candle.sort == "plain" and not candle.powers
    assert judges.asked.count("here") == 1


def test_a_candle_that_does_not_come_in_is_not_handed_on_either(play):
    t = play()
    judges = Judges([CANDLE, {"does": "hands over", "it": "candle", "to": "Bram"}], [("takes", ""), ("gives", "", "Bram")], here=NONE)
    assert "no candle in sight" in str(t.refused(judges, "I fetch a candle. I hand it to Bram."))


def test_a_button_names_the_candle_that_is_handed_on(play):
    t = play()
    judges = Judges([{"does": "takes", "it": "crown"}, CANDLE, {"does": "hands over", "it": "candle", "to": "Bram"}],
                    [("takes", ""), ("takes", ""), ("gives", "", "Bram")])
    answers = {"crown": {**HERE, "kind": "treasure"}, "candle": USUAL}
    ask_json = judges.ask_json

    def by_thing(messages, schema, read, **options):
        judges.said["here"] = next((said for words, said in answers.items() if str(messages[-1]["content"]).endswith(f"THE THING: {words}")), None)
        return ask_json(messages, schema, read, **options)

    judges.ask_json = by_thing
    say = "I take the crown. I fetch a candle. I hand it to Bram."
    ask = t.refused(judges, say)
    assert "no crown in sight" in str(ask) and [label for label, _moves in ask.options] == ["Tess takes the candle and gives the candle to Bram"]
    t.do(judges, say, choice=0)
    assert t.has("Bram", "candle") == 1 and not entry(t, "crown")


def test_an_ordinary_thing_is_given_at_once(play):
    t = play()
    t.do(Judges([{"does": "hands over", "it": "candle", "to": "Bram"}], [("gives", "", "Bram")], here=USUAL), "Here is a candle, Bram.")
    assert t.has("Bram", "candle") == 1 and t.has("Tess", "candle") == 0


def test_a_pebble_goes_into_the_pocket_and_a_log_on_the_fire(play):
    t = play()
    t.do(Judges([{"does": "puts down", "it": "pebble", "to": "pocket"}], [("looks", "")], here=USUAL), "I put a pebble in my pocket.")
    assert t.has("Tess", "pebble") == 1
    for does in ("puts down", "takes"):
        t.do(Judges([{"does": does, "it": "log", "to": "fire" if does == "puts down" else ""}], [("looks", "")], here={**USUAL, "after": "gone"}), "I put a log on the fire.")
        assert not entry(t, "log")
    judges = Judges([{"does": "takes", "it": "log"}, {"does": "hands over", "it": "log", "to": "Bram"}], [("takes", ""), ("gives", "", "Bram")], here={**USUAL, "after": "gone"})
    t.do(judges, "I take a log. I hand it to Bram.")
    assert t.has("Bram", "log") == 1


@pytest.mark.parametrize("does", ["puts down", "breaks", "drinks potion"])
@pytest.mark.parametrize("kind", ["plain", "nothing"])
def test_the_own_shoes_or_comb_are_no_entry(play, does, kind):
    t = play()
    before = holdings(t.db)
    t.do(Judges([{"does": "looks"}, {"does": does, "it": "sox", "to": "rail" if does == "puts down" else ""}], [("looks", ""), ("looks", "")],
                here={"kind": kind, "own": True, "where": "here", "fits": "odd", "after": "kept"}), "My sox are wet. I hang them up.")
    assert holdings(t.db) == before


def test_nobody_has_gear_because_they_call_it_theirs(play):
    t = play()
    judges = Judges([{"does": "puts down", "it": "crowbar"}], [("looks", "")], here={**HERE, "own": True})
    assert "no crowbar in sight" in str(t.refused(judges, "I put my crowbar down."))


def test_the_own_clothes_are_not_given_away(play):
    t = play()
    judges = Judges([{"does": "hands over", "it": "cloak", "to": "Bram"}], [("gives", "", "Bram")], here={**HERE, "own": True})
    assert "no cloak in sight" in str(t.refused(judges, "I give Bram my cloak."))


@pytest.mark.parametrize("does", [{"does": "takes"}, {"does": "puts down", "to": "pocket"}, {"does": "hands over", "to": "Bram"}, {"does": "breaks"}])
@pytest.mark.parametrize("words, said", [
    ("handkerchief", {"where": "somebody"}), ("wand", {"kind": "magic"}), ("ruby", {"kind": "treasure"}), ("spare key", {"kind": "key"}), ("letter", {"kind": "writing"}),
    ("throne", {"fits": "odd"}), ("hug", {"kind": "nothing"}), ("dagger from under the table", {}), ("healing draught", {}), ("spare keys", {}), ("silver watch", {}), ("love letter", {}), ("coins", {}),
    ("leather armour", {}), ("Odile's handkerchief", {}), ("on the table", {}),
    ("axes", {}), ("two handaxes", {}), ("shield", {}), ("chain mail", {}), ("innkeeper's scarf", {}), ("guards’ mugs", {})])
def test_what_is_not_ordinary_does_not_come_in(play, does, words, said):
    t = play("docks")
    judges = Judges([{**does, "it": words}], [("takes", "")], here={**HERE, **said})
    without(t, "Dagger")
    assert "in sight" in str(t.refused(judges, f"I want a {words}."))


@pytest.mark.parametrize("words, comes", [("rope", False), ("old lantern", False), ("coil of rope", False), ("crowbar", False), ("torches", False), ("grappling hook", False), ("candle", True), ("plate", True), ("shirt", True), ("bucket of water", True)])
def test_gear_comes_in_only_where_every_place_has_it(play, words, comes):
    for said, here in ((USUAL, comes), (HERE, True)):
        t = play("search", name=said["fits"])
        without(t, "Lantern", "Rope")
        judges = Judges([{"does": "takes", "it": words}], [("takes", "")], here=said)
        if here:
            t.do(judges, "I take it.")
            assert t.has("Tess", words) == 1
        else:
            assert "in sight" in str(t.refused(judges, "I take it."))


def test_what_is_bought_is_as_hard_to_get_as_before(play):
    t = play()
    judges = Judges([{"does": "buys", "it": "tin cup", "to": "Odile", "using": "2 Gold pieces"}], None, here=USUAL)
    assert "no tin cup in sight" in str(t.refused(judges, "I buy a tin cup for 2 gold pieces."))


@pytest.mark.parametrize("words", ["candlestick", "old candlesticks", "pair of candlesticks", "candlestick from the shelf", "candlestick near the window", "candlestick made of brass"])
@pytest.mark.parametrize("where", ["hidden", "elsewhere", "worth something", "in a hidden crate", "in a closed crate", "secret"])
def test_there_is_no_second_one_of_what_is_hidden_or_matters(play, where, words):
    t = play()
    with t.db:
        if where == "secret":
            secret(t, "The miller was struck down with a candlestick.")
        elif "crate" in where:
            crate = world.add(t.db, {"place": "The mill"}, "Crate", hidden="hidden" in where)
            if "closed" in where:
                t.db.execute("UPDATE objects SET properties=json_set(properties, '$.state', 'closed') WHERE object_id=?", (crate,))
            world.add(t.db, {"id": crate}, "Brass candlestick")
        else:
            world.add(t.db, {"place": "The inn" if where == "hidden" else "The mill"}, "Brass candlesticks",
                      sort="treasure" if where == "worth something" else "plain", hidden=where != "worth something")
    judges = Judges([{"does": "takes", "it": words}], [("takes", "")], here=HERE)
    with pytest.raises(rules.TurnRefused) as no:
        t.do(judges, f"I take the {words}.")
    assert str(no.value) == f"There is no {words} in sight. Look around, or ask somebody."


def test_the_own_boots_are_no_word_about_a_secret(play):
    t = play()
    with t.db:
        secret(t, "The thief left his boots in the well.")
    own = {**HERE, "own": True}
    t.do(Judges([{"does": "puts down", "it": "boots"}], [("looks", "")], here=own), "I put my boots down.")
    t.do(Judges([{"does": "puts down", "it": "shirt"}], [("looks", "")], here=own), "I put my shirt down.")
    assert "no pair of boots" in str(t.refused(Judges([{"does": "takes", "it": "pair of boots"}], [("takes", "")], here=HERE), "I take a pair of boots."))


def test_a_candle_is_one_however_often_it_is_named(play):
    candle = {"does": "takes", "it": "a candle"}
    t = play()
    t.do(Judges([candle, {"does": "looks"}, {**candle, "it": "candles"}], [("takes", ""), ("looks", ""), ("takes", "")], here=HERE), "I take a candle. I look around. I take candles.")
    assert t.has("Tess", "candle") == 1 and len(entry(t, "candle")) == 1 and not entry(t, "candles")
    t = play(name="bought")
    t.do(Judges([{"does": "buys", "it": "a candle"}, {"does": "hands over", "it": "a candle", "to": "Bram"}], [("takes", ""), ("gives", "", "Bram")], here=HERE), "I buy a candle. I hand it to Bram.")
    assert t.has("Bram", "candle") == 1 and len(entry(t, "candle")) == 1
    t = play(name="two")
    give = {"does": "hands over", "it": "a candle", "to": "Bram"}
    turn = t.do(Judges([give, {**give, "to": "Odile"}], [("gives", "", "Bram"), ("gives", "", "Odile")], here=HERE), "I give Bram a candle. I give Odile a candle.")
    assert turn.dice == ["Bram has the candle, not Tess."] and t.has("Bram", "candle") == 1 and len(entry(t, "candle")) == 1


def test_wine_and_water_are_two_bottles_and_a_cup_of_tea_is_the_cup(play):
    t = play()
    t.do(Judges([{"does": "takes", "it": "bottle of wine"}, {"does": "hands over", "it": "bottle of water", "to": "Bram"}], [("takes", ""), ("gives", "", "Bram")], here=USUAL),
         "I take a bottle of wine. I give Bram a bottle of water.")
    assert t.has("Tess", "bottle of wine") == t.has("Bram", "bottle of water") == 1 and not t.has("Bram", "bottle of wine")
    t.do(Judges([{"does": "takes", "it": "cup of tea"}, {"does": "hands over", "it": "the cup", "to": "Bram"}], [("takes", ""), ("gives", "", "Bram")], here=USUAL),
         "I take a cup of tea. I give Bram the cup.")
    assert t.has("Bram", "cup of tea") == 1 and not entry(t, "cup")


def test_gold_pieces_keep_no_piece_of_bread_out(play):
    t = play()
    t.do(Judges([{"does": "takes", "it": "piece of bread"}], [("takes", "")], here=USUAL), "I take a piece of bread.")
    assert t.has("Tess", "piece of bread") == 1


@pytest.mark.parametrize("words", ["strongbox", "florins", "copper pieces"])
def test_money_that_is_hidden_keeps_its_like_out(play, words):
    t = play()
    with t.db:
        world.add(t.db, {"place": "The mill"}, "Strongbox of florins", sort="money", hidden=True)
        world.add(t.db, {"place": "The mill"}, "Copper pieces", sort="money")
    with pytest.raises(rules.TurnRefused, match=f"no {words} in sight"):
        t.do(Judges([{"does": "takes", "it": words}], [("takes", "")], here=HERE), f"I take the {words}.")


def test_a_log_that_is_taken_and_ends_in_the_fire_is_gone(play):
    t = play()
    judges = Judges([{"does": "takes", "it": "log"}, {"does": "looks"}, {"does": "puts down", "it": "log", "to": "fire"}], [("takes", ""), ("looks", ""), ("looks", "")], here={**USUAL, "after": "gone"})
    t.do(judges, "I take a log. I greet Odile. I throw the log into the fire.")
    assert not entry(t, "log")


def test_an_ordinary_thing_elsewhere_does_not_keep_one_from_being_here(play):
    t = play()
    with t.db:
        world.add(t.db, {"place": "The mill"}, "Candle")
    t.do(Judges([CANDLE], [("takes", "")], here=USUAL), "I take a candle.")
    assert t.has("Tess", "candle") == 1 and t.has("The mill", "Candle") == 1
