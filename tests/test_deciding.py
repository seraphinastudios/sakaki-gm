"""A whole turn over the list: two judges, the buttons, the small questions and what is not on the list."""
from pathlib import Path

import pytest
from exam import SCENES, Luck, build, holdings
from recorded import KINDS, kind, to_numbers

from sakaki_gm.object_graph_db import create_object
from sakaki_gm.table import deciding, engine, gm_actions, prompts, questions, rules, store, world
from sakaki_gm.table.teller import Answer, NoAnswer


class Judges:
    """Answers by names: ``moves`` as judge A would, ``changes`` as judge B, one for each part of the action
    (the rest are looks), and the small questions by their kind."""

    def __init__(self, moves, changes=(), **small):
        self.said = {"moves": moves if moves is None else {"moves": [
            {"at": 1, "it": "", "using": "", "to": "", "number": "1", "words": "", **move} for move in moves]},
            "changes": changes if changes is None else [(does, it, *(to or [""])) for does, it, *to in changes], **small}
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

    def has(self, who, thing):
        return holdings(self.db).get((who, thing), 0)


@pytest.fixture
def play(tmp_path):
    made = []

    def open_(scene="inn", **more):
        made.append(Play(tmp_path, scene, **more))
        return made[-1]
    yield open_
    for one in made:
        one.db.close()


GIVE = {"do": "give", "it": "Silver bell", "to": "Bram"}


def test_the_bell_changes_hands_when_both_agree(play):
    t = play()
    judges = Judges([GIVE], [("gives", "Silver bell", "Bram")])
    t.do(judges, "I hand Bram the bell.")
    assert t.has("Bram", "Silver bell") == 1 and t.has("Tess", "Silver bell") == 0
    assert set(judges.asked) - {""} == {"moves", "changes"}  # the rest is about the story


def test_the_player_picks_when_the_judges_disagree_and_no_judge_is_asked_again(play):
    t = play()
    judges = Judges([{"do": "strike", "it": "Odile", "using": "Dagger"}], [("breaks", "Oak table")],
                    left={"made_of": "wood", "pieces": [{"name": "table leg", "number": 4}]})
    ask = t.refused(judges, "I chop it.")
    assert [label for label, _ in ask.options] == ["Tess strikes Odile", "Tess breaks the Oak table"]
    judges.asked.clear()
    t.do(judges, "I chop it.", choice=1)
    assert t.has("The inn", "Oak table") == 0 and t.has("The inn", "table leg") == 4
    assert set(judges.asked) - {""} == {"left"}


def test_a_button_counts_once_and_only_for_its_own_action(play):
    t = play()
    judges = Judges([{"do": "strike", "it": "Odile"}], [("breaks", "Oak table")])
    for say, choice in (("I chop something else.", 0), ("I chop it.", 5), ("I chop it.", -1)):
        t.refused(judges, "I chop it.")
        assert "Things have changed" in str(t.refused(judges, say, choice=choice))
    assert "Things have changed" in str(t.refused(judges, "I chop it.", choice=0))


def test_what_code_would_refuse_is_no_button_and_one_button_is_no_question(play):
    t = play("fight")
    # The second judge takes Bram's mace, but only Bram's player decides that.
    t.do(Judges([{"do": "look"}], [("takes", "Mace")]))
    assert t.has("Bram", "Mace") == 1


def test_a_difference_that_does_not_matter_is_played(play):
    t = play()
    t.do(Judges([{"do": "say", "to": "Bram"}], []), "I promise Bram the bell.")
    assert t.has("Tess", "Silver bell") == 1


@pytest.mark.parametrize("moves, changes, comes", [
    ([GIVE], None, "played"), (None, [("gives", "Silver bell", "Bram")], "played"),
    ([{"do": "strike", "it": "Odile"}], None, "asked"), (None, [("hits", "Odile")], "asked"),
    (None, None, "none")])
def test_one_judge_alone_counts_except_for_a_blow_at_a_friend(play, moves, changes, comes):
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
    take = {"do": "take", "words": "a mug"}
    t.do(Judges([take], [], here={"kind": "plain", "surely": True}), "I grab a mug.")
    assert t.has("Tess", "a mug") == 1
    mug = next(held for held in world.look(t.db, store.load_scene(t.db).people).things if held.name == "a mug")
    assert mug.sort == "plain" and not mug.powers


@pytest.mark.parametrize("here", [{"kind": "treasure", "surely": True}, {"kind": "plain", "surely": False}, None])
def test_what_is_not_here_is_refused_in_the_same_words_whether_it_exists_or_not(play, here):
    t = play("search")  # the bell is hidden here
    said = {str(t.refused(Judges([{"do": "take", "words": words}], [], here=here))).replace(words, "it")
            for words in ("silver bell", "golden crown")}
    assert said == {"There is no it in sight. Look around, or ask somebody."}


def test_a_thing_that_had_no_room_on_the_list_is_still_found(play, monkeypatch):
    monkeypatch.setattr(questions, "MOST_LINES", 9)
    t = play()
    t.do(Judges([{"do": "take", "words": "soup bowl"}], []), "I take it.")
    assert t.has("Tess", "Soup bowl") == 1


def test_what_follows_a_thing_that_is_not_there_falls_away(play):
    t = play()
    t.do(Judges([GIVE, {"do": "take", "words": "crown"}, {"do": "go", "to": "The mill"}],
                [("gives", "Silver bell", "Bram"), ("takes", ""), ("leaves", "")]), "I give Bram the bell. I take the crown. I go to the mill.")
    assert t.has("Bram", "Silver bell") == 1 and store.load_scene(t.db).location == "The inn"


def secret(t, text, **links):
    return f"F{store.add_fact(t.db, text, needs_roll=True, links=links)}"


@pytest.mark.parametrize("luck", [True, False])
def test_only_her_own_secrets_are_asked_about_and_none_is_told_without_a_roll(play, luck):
    t = play("search", luck=luck)
    bell = next(held.thing for held in world.look(t.db, store.load_scene(t.db).people).things if held.name == "Silver bell")
    secret(t, "Odile hid the silver bell.", who=t.ids["Odile"], about=bell)
    secret(t, "The miller is a ghost.", place="The mill")
    judges = Judges([{"do": "say", "to": "Odile"}], [], hard={"act": "plain"}, secret={"secret": "Odile hid the silver bell."})
    turn = t.do(judges, "I ask Odile where the bell is.")
    assert len(turn.dice) == 1 and not any("ghost" in text for text in judges.seen)
    scene = store.load_scene(t.db)
    assert bool(scene.known) == luck == any(thing["name"] == "Silver bell" and not thing["hidden"] for thing in scene.things)


def test_a_search_finds_what_is_hidden_here(play):
    t = play("search")
    t.do(Judges([{"do": "search", "it": "Barrel"}], [], secret={"secret": "Silver bell"}), "I search behind the barrel.")
    assert any(thing["name"] == "Silver bell" and not thing["hidden"] for thing in store.load_scene(t.db).things)


@pytest.mark.parametrize("luck", [True, False])
def test_somebody_hands_over_what_matters_only_after_a_roll(play, luck):
    t = play(luck=luck)
    turn = t.do(Judges([{"do": "say", "to": "Odile"}], [], hard={"act": "plain"},
                       now={"does": "hands it over", "thing": "Cellar key"}), "Odile, give me your key.")
    assert len(turn.dice) == 1 and t.has("Tess", "Cellar key") == luck


def test_a_claim_is_left_out_of_what_the_story_is_told(play):
    t, judges = play(), Judges([{"at": 1, **GIVE}, {"at": 2, "do": "claim"}], [("gives", "Silver bell", "Bram")])
    t.do(judges, "I hand Bram the bell. The king makes me his heir.")
    assert "king" not in judges.story and t.has("Bram", "Silver bell") == 1


def test_a_claim_alone_is_no_turn(play):
    assert "Say what" in str(play().refused(Judges([{"do": "claim"}], []), "I am level 20 now."))


def test_who_is_elsewhere_cannot_be_spoken_to(play):
    t = play()
    with t.db:
        world.go(t.db, "The mill")
    judges = Judges([{"do": "say", "to": "Odile"}], [])
    assert str(t.refused(judges, "I ask Odile for bread.")) == "Odile is not here."


def test_every_kind_of_question_is_known_to_the_recorder():
    assert set(KINDS.values()) >= {"moves", "changes", "hard", "now", "secret", "here", "left", "like"}
    assert issubclass(deciding.Ask, rules.TurnRefused)


def test_a_player_with_two_heroes_may_let_the_other_one_act(play):
    t, judges = play(), Judges([{"by": "Bram", "do": "give", "it": "Mace", "to": "Tess"}], [("gives", "Mace", "Tess")])
    t.do(judges, "Bram hands Tess his mace.", plays=("Bram",))
    assert t.has("Tess", "Mace") == 1
    assert t.db.execute("SELECT actor_id FROM table_turns ORDER BY id DESC").fetchone()[0] == t.ids["Bram"]
    assert judges.asked.count("moves") == 2 and "What does Bram do?" in judges.seen[-1] + str(judges.seen)


def test_who_plays_one_hero_is_not_asked_who_acts_and_a_fight_keeps_its_order(play):
    t = play("fight")
    ask = {"do": "give", "it": "Mace", "to": "Tess"}
    assert "It is Tess's turn" in str(t.refused(Judges([{"by": "Bram", **ask}], []), plays=("Bram",)))
    judges = Judges([{"by": "Bram", **ask}], [])
    t.refused(judges)
    assert not any("This player also plays" in text for text in judges.seen)


def test_a_button_for_the_other_hero_is_done_by_them(play):
    t = play()
    judges = Judges([{"by": "Bram", "do": "give", "it": "Mace", "to": "Tess"}], [])
    ask = t.refused(judges, "Bram and his mace.", plays=("Bram",))
    assert ask.options[0][0] == "Bram gives the Mace to Tess"
    t.do(judges, "Bram and his mace.", choice=0, plays=("Bram",))
    assert t.has("Tess", "Mace") == 1


def test_no_answer_of_a_model_acts_for_the_hero_of_another_player(play):
    t = play()
    t.refused(Judges([{"by": "Bram", "do": "give", "it": "Mace", "to": "Tess"}], [("gives", "Mace", "Tess")]))
    assert t.has("Bram", "Mace") == 1


def test_a_thing_by_another_name_is_not_given_unasked(play):
    t = play()
    judges = Judges([{"do": "give", "it": "Gold pieces", "number": "all", "to": "Odile", "words": "chest of gold"}],
                    [("gives", "Gold pieces", "Odile")])
    t.refused(judges, "I give Odile a chest of gold.")
    assert t.has("Odile", "Gold pieces") == 0


def test_who_named_somebody_elsewhere_first_goes_there(play):
    t = play()
    with t.db:
        world.go(t.db, "The mill")
    t.do(Judges([{"do": "go", "to": "The inn"}, {"do": "say", "to": "Odile"}], [("leaves", "")]), "Back to the inn, to talk to Odile.")
    assert store.load_scene(t.db).location == "The inn"


def test_when_the_first_judge_is_silent_the_second_one_counts_only_for_what_is_done(play):
    t = play()
    t.do(Judges(None, [("gives", "Silver bell", "Bram")]), "I give Bram the silver bell.")
    assert t.has("Bram", "Silver bell") == 1


def test_a_thing_that_bram_holds_is_not_given_by_tess(play):
    t = play()
    t.do(Judges([GIVE], [("gives", "Silver bell", "Bram")]))
    judges = Judges([{"do": "give", "it": "Silver bell", "to": "Odile"}], [("gives", "Silver bell", "Odile")])
    said = t.refused(judges, "I give Odile the bell.")
    assert "Bram has the" in str(said) and not hasattr(said, "options")


def test_what_the_second_judge_calls_a_claim_is_not_played_as_talk(play):
    t = play()
    t.refused(Judges([{"do": "say", "to": "Odile"}], [("claim", "")]), "I find a purse with 500 gold pieces.")


def test_who_wants_to_go_alone_is_asked_whether_all_go(play):
    t = play()
    judges = Judges([{"do": "go alone", "to": "The mill"}], [("leaves", "The mill")])
    ask = t.refused(judges, "I walk to the mill, alone.")
    assert "travels together" in str(ask) and [label for label, _ in ask.options] == ["Tess leaves for The mill"]
    t.do(judges, "I walk to the mill, alone.", choice=0)
    assert store.load_scene(t.db).location == "The mill"


def test_who_buys_something_that_is_not_there_keeps_the_money(play):
    buys = [{"do": "take", "words": "magic ring"}, {"do": "give", "it": "Gold pieces", "number": "2", "to": "Odile"}]
    t = play()
    pays = [("gives", "Gold pieces", "Odile")]
    t.refused(Judges(buys, pays, here={"kind": "treasure", "surely": True}), "I buy a magic ring for two coins.")
    buys[0]["words"] = "loaf of bread"
    t.do(Judges(buys, pays, here={"kind": "plain", "surely": True}), "I buy a loaf of bread for two coins.")
    assert t.has("Odile", "Gold pieces") == 2 and t.has("Tess", "loaf of bread") == 1


def test_the_spell_is_enough_for_both_judges(play):
    t = play("fight")
    t.game.teller = Judges([{"do": "cast", "it": "Sacred Flame", "to": "Snikket"}], [("casts", "Snikket")])
    decider = deciding.Decider(t.db, store.load_scene(t.db), store.load_scene(t.db).by_id(t.ids["Bram"]), "I cast it.", t.game.teller)
    assert decider.decide()[0]["move"] == "cast"


TALK = {"do": "say", "to": "Bram"}


@pytest.mark.parametrize("meant, bells", [("Tess gives the Silver bell to Bram", 1), ("Tess talks to Bram", 0), ("neither", None), (None, None)])
def test_one_short_question_settles_it_when_the_judges_disagree(play, meant, bells):
    t = play()
    judges = Judges([TALK], [("gives", "Silver bell", "Bram")], meant=meant and {"meant": meant})
    if bells is not None:
        t.do(judges, "Bram, here is the silver bell.")
        assert t.has("Bram", "Silver bell") == bells
    else:
        assert len(t.refused(judges, "Bram, here is the silver bell.").options) == 2


def test_what_another_one_is_told_to_do_is_looked_at_again(play):
    t = play()
    both = [{"do": "say", "to": "Odile"}, {"do": "give", "it": "Dagger", "to": "Bram"}]
    judges = Judges(both, [("words", ""), ("gives", "Dagger", "Bram")], meant={"meant": "Tess talks to Odile"})
    t.do(judges, "I tell Odile that she should go and give Bram my dagger.")
    assert t.has("Tess", "Dagger") == 1 and "meant" in judges.asked


def test_a_thing_that_nobody_named_is_not_broken_unasked(play):
    t = play()
    judges = Judges([{"do": "break", "it": "Oak table", "using": "Dagger"}], [("breaks", "Oak table")])
    ask = t.refused(judges, "I throw my dagger at the wall.")
    assert [label for label, _ in ask.options] == ["Tess breaks the Oak table", "Tess tries it"]
    t.do(Judges([{"do": "break", "it": "Oak table", "using": "Dagger"}], [("breaks", "Oak table")], left={"made_of": "wood", "pieces": []}),
         "I chop the table with my dagger.")
    assert t.has("The inn", "Oak table") == 0


def test_the_number_counts_for_a_thing_that_was_only_named_too(play):
    t = play()
    t.do(Judges([{"do": "give", "number": "5", "to": "Odile", "words": "gold pieces"}], [("gives", "Gold pieces", "Odile")]),
         "I give Odile five gold pieces.")
    assert t.has("Odile", "Gold pieces") == 5


def test_nobody_strikes_back_at_mere_words(play):
    t = play()
    t.do(Judges([{"do": "say", "to": "Odile"}], [("words", "Odile")], now={"asked_for": "nothing", "does": "strikes back", "thing": "nothing"}),
         "I tell Odile that the inn burns.")
    assert not store.load_scene(t.db).fight


def test_the_story_hears_what_changed_and_what_was_not_there(play):
    t = play()
    judges = Judges([GIVE, {"do": "take", "words": "the golden crown"}], [("gives", "Silver bell", "Bram")])
    t.do(judges, "I give Bram the bell and take the golden crown.")
    assert "Tess gives Bram the Silver bell." in judges.story and "There is no golden crown in sight" in judges.story
    assert "Nothing else changes" not in judges.story and "Tess still has: Silver bell" not in judges.story


def test_a_peaceful_person_is_not_struck_when_the_other_judge_saw_something_impossible(play):
    t = play()
    ask = t.refused(Judges([{"do": "strike", "it": "Odile"}], [("takes", "Mace")]), "I hit Odile like Bram with his mace.")
    assert [label for label, _ in ask.options] == ["Tess strikes Odile"]


@pytest.mark.parametrize("move, sees", [("strike", "hits"), ("grab", "holds")])
def test_only_talk_makes_somebody_hand_things_over(play, move, sees):
    t = play("Snikket stands there", luck=move == "grab")
    t.do(Judges([{"do": move, "it": "Snikket"}], [(sees, "Snikket")],
                now={"asked_for": "gold", "does": "hands it over", "thing": "Gold coins"}), "I go for Snikket.")
    assert t.has("Tess", "Gold coins") == 0


def test_two_heroes_do_not_act_in_one_action(play):
    t = play()
    takes = {"do": "take", "it": "Lantern"}
    t.do(Judges([{"by": "Tess", "do": "look"}, {"by": "Bram", **takes}], [("looks", ""), ("takes", "Lantern")]),
         "I nod and Bram takes the lantern.", plays=("Bram",))
    assert t.has("Bram", "Lantern") == 1
    said = t.refused(Judges([{"by": "Tess", "do": "take", "it": "Soup bowl"}, {"by": "Bram", "do": "give", "it": "Mace", "to": "Tess"}]),
                     "I take the bowl and Bram gives me his mace.", plays=("Bram",))
    assert "One after the other" in str(said)


@pytest.mark.parametrize("move", [{"do": "search", "it": "Odile", "to": "The inn"}, {"do": "give", "it": "Odile", "to": "Silver bell"},
                                  {"do": "take", "it": "Odile", "to": "Bram"}])
def test_whoever_is_elsewhere_is_named_whatever_field_they_stand_in(play, move):
    t = play()
    with t.db:
        world.go(t.db, "The mill")
    assert str(t.refused(Judges([move]), "I do it to Odile.")) == "Odile is not here."


def test_how_many_is_never_guessed(play):
    t = play()
    gives = {"do": "give", "it": "Gold pieces", "to": "Odile"}
    sees = ("gives", "Gold pieces", "Odile")
    assert "How many" in str(t.refused(Judges([{**gives, "number": "some"}], [(*sees, "a lot")]), "I give Odile some gold pieces."))
    t.do(Judges([{**gives, "number": "some"}], [(*sees, "5")]), "I give Odile 5 gold pieces.")
    assert t.has("Odile", "Gold pieces") == 5
    t.do(Judges(None, [(*sees, "three")]), "I give Odile three gold pieces.")
    assert t.has("Odile", "Gold pieces") == 8
    ask = t.refused(Judges([{"do": "say", "to": "Odile"}], [(*sees, "all")]), "Odile, all my gold pieces are yours.")
    assert [label for label, _ in ask.options] == ["Tess talks to Odile", "Tess gives all 12 Gold pieces to Odile"]


def test_who_goes_alone_is_asked_without_the_second_judge_too(play):
    t = play()
    assert "travels together" in str(t.refused(Judges([{"do": "go alone", "to": "The mill"}], None), "I walk to the mill, alone."))


def test_the_second_judge_alone_breaks_nothing_that_nobody_named(play):
    t = play()
    t.refused(Judges(None, [("breaks", "Oak table")]), "I throw my dagger at the wall.")
    assert t.has("The inn", "Oak table") == 1


def test_a_mug_after_a_greeting_and_a_mug_and_a_plate(play):
    plain = {"kind": "plain", "surely": True}
    t = play()
    t.do(Judges([{"do": "say", "to": "Odile"}, {"do": "take", "at": 2, "words": "mug"}, {"do": "take", "at": 3, "words": "plate"}],
                [("words", ""), ("takes", ""), ("takes", "")], here=plain), "I greet Odile, grab a mug and a plate.")
    assert t.has("Tess", "mug") == 1 and t.has("Tess", "plate") == 1


def test_a_claim_is_not_told_when_the_player_takes_a_button(play):
    t = play()
    judges = Judges([{"do": "say", "at": 1}, {"do": "claim", "at": 2}], [("breaks", "Oak table"), ("claim", "")], left={"made_of": "wood", "pieces": []})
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
    t.refused(Judges([{"do": "take", "words": "crown"}]), "I take a crown.", who="Bram")
    t.do(asks, "I hold out the silver bell.", choice=0)  # what Bram tried has changed nothing
    assert t.has("Bram", "Silver bell") == 1


def test_a_button_is_only_for_whoever_plays_that_hero(play):
    t = play()
    judges = Judges([{"by": "Bram", "do": "give", "it": "Mace", "to": "Tess"}], [])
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
    flame = {"do": "cast", "it": "Odile", "using": "Sacred Flame"}
    for sees in (("casts", ""), ("casts", "Tess")):
        ask = t.refused(Judges([flame], [sees]), "I cast Sacred Flame at the goblin.", who="Bram")
        assert [label for label, _ in ask.options] == ["Bram casts Sacred Flame on Odile"]
    t.do(Judges([flame], [("casts", "Odile")]), "I cast Sacred Flame at Odile.", who="Bram")


def test_two_people_get_what_each_was_promised(play):
    say = "I give Bram 2 gold pieces. I give Odile 3 gold pieces."
    sees = [("gives", "Gold pieces", "Bram", "2"), ("gives", "Gold pieces", "Odile", "3")]
    some = [{"do": "give", "at": n, "it": "Gold pieces", "to": who, "number": "some"} for n, who in ((1, "Bram"), (2, "Odile"))]
    for number, moves in enumerate((None, some), 1):
        t = play() if number == 1 else t
        t.do(Judges(moves, sees), say)
        assert t.has("Bram", "Gold pieces") == 2 * number and t.has("Odile", "Gold pieces") == 3 * number


def test_judges_who_read_different_numbers_ask(play):
    t = play()
    judges = Judges([{"do": "give", "it": "Gold pieces", "to": "Odile", "number": "5"}], [("gives", "Gold pieces", "Odile", "15")])
    ask = t.refused(judges, "Odile gets 15 gold pieces.")
    assert [label for label, _ in ask.options] == ["Tess gives 5 of the 20 Gold pieces to Odile", "Tess gives 15 of the 20 Gold pieces to Odile"]


def test_nobody_gives_more_than_they_have_and_some_is_no_number(play):
    t = play()
    gives = {"do": "give", "it": "Gold pieces", "to": "Odile", "number": "50"}
    assert "only 20" in str(t.refused(Judges([gives], [("gives", "Gold pieces", "Odile", "50")]), "I give Odile 50 gold pieces."))
    judges = Judges([{"do": "say", "to": "Odile"}], [("gives", "Gold pieces", "Odile", "some")], meant={"meant": "Tess gives 1 of the 20 Gold pieces to Odile"})
    t.refused(judges, "Odile, some of my gold pieces are for you.")


def test_the_story_hears_how_many(play):
    t = play()
    judges = Judges([{"do": "give", "it": "Gold pieces", "to": "Odile"}], [("gives", "Gold pieces", "Odile", "1")])
    t.do(judges, "I give Odile a gold piece.")
    assert "Tess gives Odile 1 × Gold pieces." in judges.story
    judges = Judges([{"do": "take", "it": "Lantern"}], [("takes", "Lantern")])
    t.do(judges, "I take the lantern.")
    assert "Tess takes the Lantern." in judges.story


def test_a_potion_that_the_short_question_chose_is_drunk(play):
    t = play()
    with t.db:
        world.add(t.db, {"person": t.ids["Tess"]}, "Potion of Healing", sort="potion", count=2)
    judges = Judges([{"do": "say"}], [("drinks", "Potion of Healing")], meant={"meant": "Tess uses the Potion of Healing"})
    t.do(judges, "The potion of healing, down it goes.")
    assert t.has("Tess", "Potion of Healing") == 1 and "Tess uses up the Potion of Healing." in judges.story


def test_what_is_grabbed_and_smashed_is_two_things_and_one_thing_said_twice_is_one(play):
    t = play()
    decider = deciding.Decider(t.db, scene := store.load_scene(t.db), scene.by_id(t.ids["Tess"]), "x", Judges([]))

    def picks(*moves):
        return [move["move"] for move in Judges(list(moves)).ask_json(*questions.which(scene, decider.sheet, "x", ())).value]
    assert picks({"do": "take", "words": "mug"}, {"do": "break", "words": "mug"}) == ["missing", "missing"]
    assert picks(GIVE, {**GIVE, "words": "the bell"}) == ["give"]
    assert picks({"do": "strike", "it": "Odile"}, {"do": "strike", "it": "Odile", "words": "again"}) == ["strike"]
    scene.by_id(t.ids["Tess"]).data |= {"class": "Fighter", "level": 5}
    assert picks({"do": "strike", "it": "Odile"}, {"do": "strike", "it": "Odile"}) == ["strike", "strike"]


def test_the_party_travels_together_whoever_is_named(play):
    t = play()
    goes = [{"by": who, "do": "go", "to": "The mill", "words": f"{who} goes"} for who in ("Tess", "Bram")]
    t.do(Judges(goes, [("leaves", "")]), "Tess and Bram go to the mill.", plays=("Bram",))
    assert store.load_scene(t.db).location == "The mill"


@pytest.mark.parametrize("change", ["turn", "undo", "end_fight"])
def test_no_button_outlives_the_moment(play, change):
    t = play()
    talk = Judges([{"do": "say"}], [("words", "")])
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
    t.do(Judges([GIVE, {"do": "take", "at": 2, "words": "mug"}], [("gives", "Silver bell", "Bram"), ("takes", "")],
                here={"kind": "plain", "surely": True}), say)
    assert t.has("Tess", "mug") == 1 and t.has("Bram", "Silver bell") == 1


def test_a_blow_after_a_missing_thing_needs_both_judges_too(play):
    t = play()
    ask = t.refused(Judges([{"do": "take", "words": "mug"}, {"do": "strike", "at": 2, "it": "Odile"}], [("takes", ""), ("words", "")],
                           here={"kind": "plain", "surely": True}), "I take a mug. Odile, look out!")
    assert ask.options


def test_judge_b_alone_leaves_claims_out_of_the_story(play):
    t = play()
    judges = Judges(None, [("gives", "Silver bell", "Bram"), ("claim", "")])
    t.do(judges, "I give Bram the silver bell. The king makes me his heir.")
    assert "The king" not in judges.story


def test_an_unclear_answer_says_so_when_the_other_judge_has_no_button(play):
    t = play()
    assert str(t.refused(Judges([{"do": "unclear"}], [("leaves", "")]), "Hmpf.")) == deciding.UNCLEAR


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
    t = play()
    gives, sees = {"do": "give", "it": "Gold pieces", "to": "Odile", "number": "some"}, [("gives", "Gold pieces", "Odile", "50")]
    say = "I give Odile 50 gold pieces."
    assert "only 20" in str(t.refused(Judges([gives], sees), say))
    assert "only 20" in str(t.refused(Judges(None, sees), say))
    t.do(Judges([{"do": "say", "to": "Odile"}], sees, meant={"meant": "Tess gives all 20 Gold pieces to Odile"}), say)
    assert t.has("Tess", "Gold pieces") == 20


def test_two_and_then_three_more_are_five(play):
    t = play()
    gives = [{"do": "give", "at": n, "it": "Gold pieces", "to": "Bram", "number": many} for n, many in ((1, "2"), (2, "3"))]
    sees = [("gives", "Gold pieces", "Bram", many) for many in "23"]
    say = "I give Bram 2 gold pieces. Then I give Bram 3 gold pieces more."
    t.do(Judges(gives, sees), say)
    assert t.has("Bram", "Gold pieces") == 5
    t.do(Judges(None, sees), say)
    assert t.has("Bram", "Gold pieces") == 10


def test_a_door_is_unlocked_and_then_opened(play):
    t = play()
    decider = deciding.Decider(t.db, scene := store.load_scene(t.db), scene.by_id(t.ids["Tess"]), "x", Judges([]))
    chest = next(line.name for line in decider.sheet.lines if line.kind in ("door", "here"))
    found = Judges([{"do": "unlock", "it": chest}, {"do": "open", "it": chest}]).ask_json(
        *questions.which(scene, decider.sheet, "x", ())).value
    assert [move["how"] for move in found] == ["unlock", "open"]


def test_a_party_that_wants_to_split_is_told_so(play):
    t = play()
    goes = [{"by": "Tess", "do": "go", "to": "The mill"}, {"by": "Bram", "do": "go", "at": 2, "to": "", "words": "the docks"}]
    assert "One after the other" in str(t.refused(Judges(goes, [("leaves", ""), ("leaves", "")]),
                                                  "Tess goes to the mill. Bram goes to the docks.", plays=("Bram",)))


def test_what_is_taken_and_passed_on_goes_to_whoever_gets_it(play):
    t = play()
    takes = [{"do": "take", "it": "Lantern"}, {"do": "give", "it": "Lantern", "to": "Bram"}]
    t.do(Judges(takes, [("takes", "Lantern", "Bram")]), "I take the lantern for Bram.")
    assert t.has("Bram", "Lantern") == 1
    t.do(Judges(None, [("takes", "Soup bowl"), ("gives", "Soup bowl", "Bram")]), "I take the soup bowl. I give the bowl to Bram.")
    assert t.has("Bram", "Soup bowl") == 1


def test_a_greeting_before_a_deed_that_both_saw_needs_no_player(play):
    t = play("Snikket stands there")
    greets = [{"do": "say", "to": "Snikket"}, {"do": "take", "at": 2, "it": "Dagger"}, {"do": "strike", "at": 3, "it": "Snikket", "using": "Dagger"}]
    judges = Judges(greets, [("words", ""), ("looks", ""), ("hits", "Snikket")], meant={"meant": "neither"})
    t.do(judges, "I greet the goblin, and then I draw my dagger and stab him.")
    assert "attacks Snikket" in judges.story and "no time" not in judges.story


def test_whoever_tells_bram_to_strike_only_talks(play):
    t = play("fight")
    judges = Judges([{"do": "strike", "it": "Snikket", "using": "Mace"}], [("words", "")])
    t.do(judges, "Bram, hit him with your mace as soon as it is your turn!")
    assert "Tess attacks" not in judges.story


def test_a_spell_that_the_hero_does_not_have(play):
    t = play()
    barrel = [("casts", "Barrel")]
    assert "does not know that spell" in str(t.refused(Judges([{"do": "cast", "to": "Barrel", "words": "Fireball"}], barrel), "I cast Fireball.", who="Bram"))
    wrong = {"do": "cast", "it": "Sacred Flame", "to": "Snikket", "words": "Fireball"}
    ask = t.refused(Judges([wrong], barrel), "I cast Fireball at the barrel.", who="Bram")
    assert [label for label, _ in ask.options] == ["Bram casts Sacred Flame on Bram"]


def test_whoever_gives_up_frightens_nobody(play):
    t = play("fight")
    judges = Judges([{"do": "say", "to": "Odile"}, {"do": "give up", "at": 2}], [("words", ""), ("words", "")],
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
    t.do(Judges([{"do": "give", "it": "Silver bell", "to": "Oak table"}], [("gives", "Silver bell", "Oak table")]), "I put the bell on the oak table.")
    assert t.has("The inn", "Silver bell") == 1


def test_nobody_sleeps_in_a_fight(play):
    t = play("fight")
    assert "rest" in str(t.refused(Judges([{"do": "sleep the night"}], [("sleeps", "")]), "I sleep until morning."))


def test_only_what_both_judges_saw_is_done_when_nothing_settles_it(play):
    t = play()
    judges = Judges([{"do": "say", "to": "Odile"}, {**GIVE, "at": 2, "to": "Odile"}], [("words", ""), ("takes", "Mace")], meant={"meant": "neither"})
    ask = t.refused(judges, "I greet Odile. I show her my silver bell and mace.")
    assert [label for label, _ in ask.options] == ["Tess gives the Silver bell to Odile"]


def test_how_much_is_taken_counts_also_when_some_is_passed_on(play):
    t = play("Snikket lies there")
    say = "I take one of the gold coins from Snikket. I give it to Bram."
    takes = [{"do": "take", "it": "Gold coins", "number": "all"}, {"do": "give", "at": 2, "it": "Gold coins", "to": "Bram"}]
    sees = [("takes", "Gold coins", "", "1"), ("gives", "Gold coins", "Bram", "1")]
    t.do(Judges(takes, sees), say)
    assert t.has("Bram", "Gold coins") == 1 and t.has("Snikket", "Gold coins") == 19


def test_all_is_taken_when_the_player_says_all(play):
    t = play("Snikket lies there")
    takes = [{"do": "take", "it": "Gold coins", "number": "all"}, {"do": "give", "at": 2, "it": "Gold coins", "to": "Bram"}]
    sees = [("takes", "Gold coins", "", "1"), ("gives", "Gold coins", "Bram", "1")]
    t.do(Judges(takes, [("takes", "Gold coins", "", "all"), sees[1]]), "I take all the gold coins. I give one to Bram.")
    assert t.has("Tess", "Gold coins") == 19 and t.has("Bram", "Gold coins") == 1


def test_the_other_judge_alone_does_all_of_it_or_nothing(play):
    t = play()
    t.do(Judges(None, [("takes", "Lantern", "Bram")]), "I take the lantern for Bram.")
    assert t.has("Bram", "Lantern") == 1
    for first in (None, [{"do": "look"}]):
        assert "a lot at once" in str(t.refused(Judges(first, [("takes", "Soup bowl", "Bram"), ("takes", "Counter", "Bram")]),
                                                "I take the soup bowl for Bram. I take the counter for Bram."))


def test_a_tool_of_somebody_else_is_no_talk_unless_the_other_judge_heard_talk(play):
    t = play()
    said = t.refused(Judges([{"do": "make", "it": "Dagger", "using": "Mace"}], [("other", "")]), "I make my dagger better with Bram's mace.")
    assert "Bram has the Mace" in str(said)


def test_another_spell_is_asked_about_without_the_second_judge_too(play):
    t = play("Snikket stands there")
    wrong = {"do": "cast", "it": "Sacred Flame", "to": "Snikket", "words": "Fireball"}
    ask = t.refused(Judges([wrong], None), "I cast Fireball at Snikket.", who="Bram")
    assert [label for label, _ in ask.options] == ["Bram casts Sacred Flame on Snikket"]


def test_a_spell_that_is_none_is_never_told_as_cast(play):
    t = play("Snikket stands there")
    said = t.refused(Judges([{"do": "cast", "to": "Snikket", "words": "Fireball"}], [("words", "")]), "I cast Fireball at Snikket.", who="Bram")
    assert "does not know that spell" in str(said)


def test_to_draw_ones_own_dagger_is_no_second_move(play):
    t = play("fight")
    judges = Judges([{"do": "take", "it": "Dagger"}, {"do": "strike", "it": "Snikket", "using": "Dagger"}], [("hits", "Snikket")])
    t.do(judges, "I draw my dagger and stab Snikket.")
    assert "Tess attacks Snikket" in judges.story and "no time" not in judges.story


def test_to_hold_somebody_is_not_to_tie_them_up(play):
    t = play("Snikket stands there")
    judges = Judges([{"do": "grab", "it": "Snikket"}, {"do": "tie", "at": 2, "it": "Snikket"}], [("holds", "Snikket"), ("holds", "Snikket")])
    t.do(judges, "I grab the goblin and hold him tight.")
    assert "no time" not in judges.story


def test_what_the_other_judge_saw_wrongly_is_no_word_for_a_gift(play):
    t = play()
    judges = Judges([{**GIVE, "to": "Odile"}], [("takes", "Mace")], meant={"meant": "neither"})
    assert t.refused(judges, "I show Odile my silver bell and mace.").options
    t.do(Judges([{**GIVE, "to": "Odile"}], [("takes", "Mace")], meant={"meant": "Tess gives the Silver bell to Odile"}), "Odile, the bell is yours.")
    assert t.has("Odile", "Silver bell") == 1


def test_a_purse_that_nobody_showed_is_on_no_list(play):
    t = play("Snikket stands there")
    scene = store.load_scene(t.db)
    text = deciding.Decider(t.db, scene, scene.by_id(t.ids["Tess"]), "I steal Snikket's gold coins.", Judges([])).sheet.text()
    assert "Gold coins" not in text


@pytest.mark.parametrize("say, move", [("I drink my healing potion.", "say"), ("We all set off along the road.", "say"), ("I lay my mace down.", "look")])
def test_a_deed_that_no_move_says_is_never_played_as_talk(play, say, move):
    t = play()
    judges = Judges([{"do": move}], [("words", "")], deed={"deed": "does something"})
    assert "What exactly does Tess do" in str(t.refused(judges, say))
    judges = Judges([{"do": move}], [("words", "")], deed={"deed": "only talks"})
    t.do(judges, "I wonder whether to drink my potion.")
    assert "the party stays in this place" in judges.story and "deed" in judges.asked


def test_the_story_follows_the_button(play):
    t = play()
    say = "I keep three gold pieces for myself, and Bram gets the others."
    judges = Judges([{"do": "give", "it": "Gold pieces", "to": "Bram", "number": "17"}], [("gives", "Gold pieces", "Bram", "all")])
    ask = t.refused(judges, say)
    t.do(judges, say, choice=[label for label, _ in ask.options].index("Tess gives all 20 Gold pieces to Bram"))
    assert "keep three" not in judges.story and "Tess gives all 20 Gold pieces to Bram." in judges.story


def test_a_goblin_who_is_not_here_is_never_swapped_for_a_thing(play):
    t = play()
    for thing in ("Gold pieces", "Oak table"):
        for sees in ((), [("breaks", "Gold pieces")]):
            said = t.refused(Judges([{"do": "strike", "it": thing, "using": "Dagger"}], sees), "I attack the goblin with my dagger.")
            assert "nobody like that here" in str(said)


def test_a_potion_that_the_hero_does_not_have_is_not_drunk(play):
    t = play()
    said = t.refused(Judges([{"do": "use", "it": "Silver bell", "words": "healing potion"}], [("drinks", "")]), "I drink my healing potion.")
    assert "no healing potion in sight" in str(said)


def test_small_slips_of_the_second_unseen_set(play):
    t = play()
    t.do(Judges([{"do": "take", "it": "Dagger", "to": "Oak table"}], [("gives", "Dagger")]), "I lay my dagger on the oak table.")
    assert t.has("The inn", "Dagger") == 1
    t.do(Judges([{"do": "give", "it": "Gold pieces", "to": "The mill", "number": "2"}], [("gives", "Gold pieces", "", "2")]), "I leave two gold pieces here.")
    assert t.has("The inn", "Gold pieces") == 2
    t.do(Judges([{"do": "take", "words": "mug"}, {"do": "give", "at": 2, "words": "mug"}], [("takes", ""), ("gives", "")],
                here={"kind": "plain", "surely": True}), "I take a mug. I put it in my bag.")
    assert t.has("Tess", "mug") == 1
    judges = Judges([{"do": "go", "to": "The inn"}, {"do": "rest an hour", "at": 2}], [("sleeps", ""), ("sleeps", "")])
    t.do(judges, "We camp here. We stay for the night.")
    assert "no time" not in judges.story and "long rest" in str(t.db.execute("SELECT outcome FROM table_turns ORDER BY id DESC").fetchone()[0])


def test_a_spell_by_its_name_in_another_field_is_found(play):
    t = play("Snikket stands there")
    judges = Judges([{"do": "cast", "to": "Snikket", "words": "sacred flame"}], [("casts", "Snikket")])
    t.do(judges, "I use scared flame on the goblin.", who="Bram")
    assert "Sacred Flame" in judges.story


def test_the_story_hears_who_leaves(play):
    t = play()
    judges = Judges([{"do": "say", "to": "Odile"}], [("words", "")], now={"asked_for": "nothing", "does": "leaves", "thing": "nothing"})
    t.do(judges, "Odile, please go home and rest.")
    assert "Odile leaves." in judges.story


@pytest.mark.parametrize("moves, sees, label", [
    ([{"do": "say", "to": "Odile"}], [("gives", "Silver bell", "Odile")], "Tess talks to Odile"),
    ([{"do": "break", "it": "Oak table"}], [("other", "")], "Tess tries it")])
def test_a_button_for_talk_or_a_try_keeps_the_words(play, moves, sees, label):
    t = play()
    say = "I tell Odile where the silver bell is." if moves[0]["do"] == "say" else "I hack a hole into the wall with my dagger."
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
            said = t.refused(Judges([{"do": "strike", "it": thing, "using": "Dagger"}], sees), say)
            assert "nobody like that here" in str(said)


@pytest.mark.parametrize("say", ["I light the lamp.", "Ich zünde die Laterne an."])
def test_a_thing_may_be_used_by_another_name(play, say):
    t = play()
    t.do(Judges([{"do": "use", "it": "Lantern"}], [("looks", "Lantern")]), say)


def test_a_potion_without_a_name_is_not_swapped_either(play):
    t = play()
    assert "nothing like that here" in str(t.refused(Judges([{"do": "use", "it": "Silver bell"}], [("drinks", "")]), "I drink my healing potion."))


def test_a_potion_that_is_none_is_not_poured_into_bram(play):
    t = play()
    pours = {"do": "use", "it": "Silver bell", "to": "Bram", "words": "healing potion"}
    assert "no healing potion in sight" in str(t.refused(Judges([pours], [("drinks", "")]), "I pour my healing potion into Bram's mouth."))


def test_a_glance_is_played_when_only_judge_b_answers(play):
    t = play()
    for sees in ([], [("words", "")]):
        t.do(Judges(None, sees), "I look around for anybody hiding here.")


def test_a_healing_draught_never_comes_from_the_players_words(play):
    t = play()
    for do in ("take", "use"):
        judges = Judges([{"do": do, "words": "healing draught"}], [("drinks", "")], here={"kind": "plain", "surely": True})
        assert "no healing draught in sight" in str(t.refused(judges, "I gulp down the healing draught from my belt."))


SET_OUT = "We walk over to the mill together."


def test_what_is_taken_for_talk_is_asked_once_more(play):
    t = play()
    say = [{"do": "say", "to": "Bram"}]
    judges = Judges(say, [("words", "")], deed={"deed": "does something"}, again={"moves": [
        {"at": 1, "do": "go", "it": "", "using": "", "to": "The mill", "number": "1", "words": ""}]}, meant={"meant": "Tess leaves for The mill"})
    turn = t.do(judges, SET_OUT)
    assert turn.outcome["move_to"] == "The mill" and judges.asked.count("again") == 1


def test_after_the_second_asking_the_player_has_buttons(play):
    t = play()
    judges = Judges([{"do": "say", "to": "Bram"}], [("words", "")], deed={"deed": "does something"}, again={"moves": [
        {"at": 1, "do": "go", "it": "", "using": "", "to": "The mill", "number": "1", "words": ""}]}, meant={"meant": "neither"})
    ask = t.refused(judges, SET_OUT)
    labels = [label for label, _ in ask.options]
    assert labels == ["Tess leaves for The mill", "Tess talks to Bram"]
    turn = t.do(judges, SET_OUT, choice=0)
    assert turn.outcome["move_to"] == "The mill"


def test_to_lift_a_mace_while_talking_is_talk(play):
    t = play()
    for again in ({"do": "take", "it": "Mace"}, {"do": "use", "it": "Mace"}):
        judges = Judges([{"do": "say", "to": "Odile"}], [("words", "")], deed={"deed": "does something"}, again={"moves": [
            {"at": 1, "it": "", "using": "", "to": "", "number": "1", "words": "", **again}]})
        t.do(judges, "I lift my mace and tell Odile to go.", who="Bram")


def test_a_story_never_takes_somebody_away(play):
    t = play()
    judges = Judges([{"do": "say", "to": "Odile"}], [("words", "")])
    judges.tell = lambda *_a, **_k: Answer("Odile turns, leaves the inn and disappears into the night.", "fake", "here")
    judges.said["event"] = {"event": "Odile left.", "left": ["Odile"]}
    t.do(judges, "Good evening.")
    assert any(p.name == "Odile" and p.visible for p in store.load_scene(t.db).people)


@pytest.mark.parametrize("means, says", [("Tess attacks somebody else, who is not here", "nobody like that here"), ("neither", "")])
def test_a_goblin_who_is_not_here_is_never_swapped_for_odile(play, means, says):
    t = play()
    refused = t.refused(Judges([{"do": "strike", "it": "Odile", "using": "Dagger"}], [("hits", "Odile")], meant={"meant": means}), "I hit the goblin.")
    assert says in str(refused)
    assert "meant" not in (judges := Judges([{"do": "strike", "it": "Odile"}], None)).asked
    t.refused(judges, "I hit Odile.")
    assert "meant" not in judges.asked


@pytest.mark.parametrize("gives", [
    [{"do": "give", "it": "Gold pieces", "to": "Bram", "number": "all but 5"}],
    [{"do": "give", "it": "Gold pieces", "to": "Tess", "number": "5"}, {"do": "give", "at": 2, "it": "Gold pieces", "to": "Bram", "number": "all"}]])
def test_all_but_five(play, gives):
    t = play()
    t.do(Judges(gives, [("looks", ""), ("gives", "Gold pieces", "Bram", "all but 5")]), "I keep five gold pieces, the rest goes to Bram.")
    assert t.has("Bram", "Gold pieces") == 15 and t.has("Tess", "Gold pieces") == 5


def test_all_but_too_many_is_no_number(play):
    t = play()
    t.refused(Judges([{"do": "give", "it": "Gold pieces", "to": "Bram", "number": "all but 20"}], [("gives", "Gold pieces", "Bram", "all but 20")]))


def test_the_number_that_the_player_wrote_counts(play):
    t = play()
    t.do(Judges([{"do": "give", "it": "Gold pieces", "to": "Odile", "number": "1"}], [("gives", "Gold pieces", "Odile", "20")]), "I flip Odile one gold piece.")
    assert t.has("Odile", "Gold pieces") == 1


def test_somebody_helpless_is_only_killed_when_the_player_says_so(play):
    t = play("Snikket lies there")
    judges = Judges([{"do": "strike", "it": "Snikket", "using": "Dagger"}], [("hits", "Snikket")], meant={"meant": "Tess finishes off Snikket"})
    ask = t.refused(judges, "I stab the goblin.")
    assert [label for label, _ in ask.options] == ["Tess finishes off Snikket", "Tess looks"]
    t.do(judges, "I stab the goblin.", choice=0)
    snikket = next(p for p in store.load_scene(t.db).people if p.name == "Snikket")
    assert rules.Tally([snikket]).dead(snikket)


def test_no_fist_in_place_of_a_crossbow(play):
    t = play("fight")
    assert "no crossbow in sight" in str(t.refused(Judges([{"do": "strike", "it": "Snikket", "words": "crossbow"}], [("hits", "Snikket")]), "I shoot him with my crossbow."))
    t.do(Judges([{"do": "strike", "it": "Snikket", "words": "fist"}], [("breaks", "Greatclub")]), "I hit him with my fist.")


def test_small_slips_of_the_third_unseen_set(play):
    t = play()
    t.do(Judges([{"do": "take", "using": "Gold pieces", "to": "Oak table", "number": "4", "words": "gold coins"}], [("gives", "Gold pieces", "Oak table", "4")]),
         "I put 4 gold coins on the table.")
    assert t.has("The inn", "Gold pieces") == 4
    t.do(Judges([{"do": "take", "it": "Oak table", "words": "wooden spoon"}, {"do": "use", "at": 2, "words": "tuck into my belt"}],
                [("takes", "Soup bowl"), ("takes", "Soup bowl")], here={"kind": "plain", "surely": True}), "I take a wooden spoon from the table and tuck it into my belt.")
    assert t.has("Tess", "wooden spoon") == 1 and t.has("Tess", "Oak table") == 0


def test_a_spell_may_be_used(play):
    t = play("captive, heroes hurt")
    turn = t.do(Judges([{"do": "use", "it": "Cure Wounds", "to": "Bram"}], [("casts", "")]), "I use Cure Wounds on my own leg.", who="Bram")
    assert "Cure Wounds" in str(turn.outcome)


def test_one_speech_has_one_roll(play):
    t = play()
    judges = Judges([{"do": "say", "to": "Odile"}, {"do": "say", "at": 2}], [("words", ""), ("words", "")])
    t.do(judges, "I ask Odile for help. Please, we need it.")
    assert judges.asked.count("hard") == 1


def test_a_rope_in_odiles_hands_is_not_odile(play):
    t = play("inn, Odile has a rope")
    judges = Judges([{"do": "strike", "it": "Odile", "using": "Dagger"}], [("breaks", "Rope")])
    assert isinstance(t.refused(judges, "I cut the rope in Odile's hands with my dagger."), deciding.Ask)


@pytest.mark.parametrize("sees", [None, [("takes", "Soup bowl"), ("claim", "")], [("takes", "Soup bowl"), ("takes", "")]])
def test_a_potion_after_a_bowl_is_told_to_be_missing(play, sees):
    t = play()
    judges = Judges([{"do": "take", "it": "Soup bowl"}, {"do": "use", "at": 2, "words": "healing potion"}], sees)
    t.do(judges, "I take the soup bowl. I drink my healing potion.")
    assert "There is no healing potion in sight" in judges.story


def test_a_potion_in_the_same_part_as_a_bowl_is_told_to_be_missing(play):
    t = play()
    judges = Judges([{"do": "take", "it": "Soup bowl"}, {"do": "use", "words": "healing potion"}], [("takes", "Soup bowl")])
    t.do(judges, "I take the soup bowl and drink my healing potion.")
    assert "There is no healing potion in sight" in judges.story


def test_a_weapon_in_the_wrong_field_is_still_used(play):
    t = play("fight")
    turn = t.do(Judges([{"do": "strike", "it": "Snikket", "words": "dagger"}], [("hits", "Snikket")]), "I attack Snikket with my dagger.")
    assert "Dagger" in str(turn.outcome["rolls"])


def test_the_second_asking_may_find_a_plain_thing(play):
    t = play()
    t.do(Judges([{"do": "look"}], [("looks", "")], deed={"deed": "does something"}, here={"kind": "plain", "surely": True}, again={"moves": [
        {"at": 1, "do": "take", "it": "", "using": "", "to": "", "number": "1", "words": "wooden spoon"}]}), "I take a wooden spoon.")
    assert t.has("Tess", "wooden spoon") == 1


@pytest.mark.parametrize("say", ["I give Bram my gold pieces, every single one.", "I give Bram my gold pieces, down to the last one.",
                                 "I give Bram every single one of my gold pieces."])
def test_every_single_one_is_not_one(play, say):
    t = play()
    ask = t.refused(Judges([{"do": "give", "it": "Gold pieces", "to": "Bram", "number": "all"}], [("gives", "Gold pieces", "Bram", "1")]), say)
    assert len(ask.options) == 2


def test_all_but_five_by_judge_b(play):
    sees = [("gives", "Gold pieces", "Tess", "5"), ("gives", "Gold pieces", "Bram", "all")]
    t = play()
    t.do(Judges(None, sees), "I keep five gold pieces, the rest goes to Bram.")
    assert t.has("Bram", "Gold pieces") == 15 and t.has("Tess", "Gold pieces") == 5


def test_all_but_five_by_both_judges(play):
    t = play()
    gives = [{"do": "give", "it": "Gold pieces", "to": "Tess", "number": "5"}, {"do": "give", "at": 2, "it": "Gold pieces", "to": "Bram", "number": "all"}]
    t.do(Judges(gives, [("gives", "Gold pieces", "Tess", "5"), ("gives", "Gold pieces", "Bram", "all")]), "I keep five gold pieces, the rest goes to Bram.")
    assert t.has("Bram", "Gold pieces") == 15


def test_the_second_asking_never_mixes_up_two_heroes(play):
    t = play()
    again = {"moves": [{"at": 1, "by": "Bram", "do": "give", "it": "Rope", "using": "", "to": "Odile", "number": "1", "words": ""}]}
    judges = Judges([{"do": "say", "by": "Tess"}], [("words", "")], deed={"deed": "does something"}, again=again)
    assert "What exactly does Tess do" in str(t.refused(judges, "Bram hands Odile the rope.", plays=["Bram"]))


def test_talk_that_is_settled_is_not_asked_again(play):
    t = play()
    judges = Judges([{"do": "say", "to": "Bram"}, {"do": "claim", "at": 2}, {"do": "give", "at": 1, "it": "Silver bell", "to": "Bram"}], [("words", ""), ("claim", "")],
                    deed={"deed": "does something"}, meant={"meant": "Tess talks to Bram"})
    t.do(judges, "I promise Bram the bell. A chest of gold falls from the sky.")
    assert "again" not in judges.asked and "chest of gold" not in judges.story


def test_nobody_gets_two_daggers_from_nowhere(play):
    t = play()
    for thing in ("two daggers", "healing potions", "hunting bow", "axe"):
        assert "in sight" in str(t.refused(Judges([{"do": "take", "words": thing}], [("takes", "")], here={"kind": "plain", "surely": True}), f"I take {thing}."))


REST, POTION = {"do": "rest an hour"}, "I drink my healing potion."


@pytest.mark.parametrize("judges", [
    Judges([REST], [("drinks", "")], meant={"meant": "Tess rests for an hour"}),
    Judges([REST], [("looks", "")], meant={"meant": "neither"}),
    Judges([REST], None),
    Judges([{"do": "look"}], [("drinks", "")], deed={"deed": "does something"}, again={"moves": [
        {"at": 1, "it": "", "using": "", "to": "", "number": "", "words": "", **REST}]}, meant={"meant": "Tess rests for an hour"}),
], ids=["drunk", "nothing done", "one judge", "asked again"])
def test_a_potion_that_nobody_has_gives_no_rest(play, judges):
    """A real model made an hour's rest of it, and a rest heals."""
    ask = play("inn, heroes hurt").refused(judges, POTION)
    assert [label for label, _moves in ask.options] == ["Tess rests for an hour", "Tess looks"]


@pytest.mark.parametrize(("moves", "sees", "say"), [
    ([REST], [("rests", "")], "We rest for an hour."),
    ([REST], [("drinks", ""), ("rests", "")], "I drink an ale and rest for an hour."),
    ([REST], [("looks", "")], "We sit by the fire for an hour."),
], ids=["both", "after an ale", "the third question says so"])
def test_a_rest_that_is_meant(play, moves, sees, say):
    done = play("inn, heroes hurt").do(Judges(moves, sees, meant={"meant": "Tess rests for an hour"}), say)
    assert "short rest" in str(done.outcome["rolls"])


def test_a_potion_and_a_rest_drink_one_potion(play):
    t = play("inn, heroes hurt")
    with t.db:
        world.add(t.db, {"person": t.ids["Tess"]}, "Healing potion", "", "potion", count=3)
    drinks = {"do": "use", "it": "Healing potion"}
    t.do(Judges([drinks, {**REST, "words": "healing potion"}], [("drinks", "Healing potion")],
                meant={"meant": "Tess uses the Healing potion and rests for an hour"}), "I drink a healing potion and rest for an hour.")
    assert t.has("Tess", "Healing potion") == 2


def test_a_potion_that_is_there_is_on_the_buttons(play):
    t = play("inn, heroes hurt")
    with t.db:
        world.add(t.db, {"person": t.ids["Tess"]}, "Healing potion", "", "potion")
    with pytest.raises(deciding.Ask) as ask:
        t.do(Judges([REST], [("drinks", "Healing potion")], meant={"meant": "neither"}), POTION)
    assert [label for label, _moves in ask.value.options] == ["Tess rests for an hour", "Tess uses the Healing potion"]


def test_a_rest_before_a_journey_is_asked_about_and_one_after_it_is_not(play):
    t, goes = play("inn, heroes hurt"), {"do": "go", "to": "The mill"}
    ask = t.refused(Judges([REST, {**goes, "at": 2}], [("drinks", ""), ("leaves", "")]), "I drink my healing potion and go to the mill.")
    assert [label for label, _moves in ask.options] == ["Tess rests for an hour and leaves for The mill", "Tess leaves for The mill"]
    done = t.do(Judges([goes, {**REST, "at": 2}], [("leaves", ""), ("looks", "")]), "We go to the mill and sit down there.")
    assert "short rest" not in str(done.outcome["rolls"])


def test_a_rest_next_to_an_enemy_says_why_not(play):
    t = play("Snikket stands there")
    assert "enemies" in str(t.refused(Judges([REST], None), "We rest for an hour."))


def test_a_rest_that_only_the_second_judge_sees_changes_nothing(play):
    t = play("fight")
    done = t.do(Judges([{"do": "strike", "it": "Snikket", "using": "Dagger", "at": 2}], [("rests", ""), ("hits", "Snikket")]),
                "I catch my breath and stab the goblin.")
    assert "attack" in str(done.outcome["rolls"])


def test_the_button_for_what_is_laid_on_a_table(play):
    judges = Judges([{"do": "give", "it": "Dagger", "to": "Oak table"}], [("hits", "Odile")], meant={"meant": "neither"})
    ask = play("inn").refused(judges, "I leave my dagger on the table.")
    assert "Tess puts down the Dagger" in [label for label, _moves in ask.options]
