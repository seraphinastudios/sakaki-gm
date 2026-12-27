"""Solved sentences that are like the player's, and what the buttons teach."""
import re

import exam
import pytest
from test_deciding import Judges, Play

from sakaki_gm.table import deciding, engine, examples, meaning, prompts, reading, store
from sakaki_gm.table.teller import NoAnswer


def words(text: str) -> set:
    return set(re.findall(r"[^\W_]+", text.casefold()))


class Alike:
    """Two texts are as near as the words that they share."""
    model = "words"

    def __init__(self, broken=False):
        self.broken, self.asked = broken, []

    def of(self, texts, *, asked=False, deadline=0):
        if self.broken:
            raise NoAnswer("nobody is there")
        self.asked.append(list(texts))
        self.known = getattr(self, "known", {})
        found = []
        for text in texts:
            row = [0.0] * 4000
            for word in words(text):
                row[self.known.setdefault(word, len(self.known))] = 1.0
            length = sum(row) ** 0.5 or 1.0
            found.append([one / length for one in row])
        return found


@pytest.mark.parametrize("line", examples._ALL.strip().splitlines(), ids=lambda line: line[:30])
def test_every_example_has_one_deed_for_each_part(line):
    text, does = line.split(" => ")
    found = examples._READING.findall(does)
    assert "; ".join(kind + more for kind, more in found) == does
    assert len(found) == len(prompts.parts(text))
    assert {kind for kind, _more in found} <= set(reading._DOES)
    assert set(re.findall(r", (\w+) \"", does)) <= {"it", "number", "to", "using"}


def test_no_example_is_a_sentence_of_the_exam():
    said = [words(line["say"]) for line in exam.lines()]
    for text, _shown, _does in examples.ALL:
        its = words(text)
        assert all(len(its & other) / len(its | other) < 0.5 for other in said), text


def test_the_most_similar_ones_are_found_for_the_whole_and_for_each_part():
    kinds, model, all_ = list(reading._DOES), Alike(), examples.Collection()
    near = all_.like(model, "I hang the wet shirt over the chair, and then I swim across the lake", kinds)
    assert len(near) == examples.NEAR
    assert any("wet cloak over the chair" in line for line in near) and any("swim across the river" in line for line in near)
    before = len(model.asked)
    all_.like(model, "I wait", kinds)
    assert model.asked[before:] == [["I wait"]], "the collection is asked for only once"
    assert not any("casts" in line for line in all_.like(model, "I cast light on my shield", [k for k in kinds if k != "casts"]))


@pytest.mark.parametrize("model", [None, Alike(broken=True)])
def test_without_a_model_only_the_fixed_ones_are_shown(model):
    assert examples.Collection().like(model, "I wait", list(reading._DOES)) == []


def test_a_button_teaches_this_campaign_what_was_meant(tmp_path, monkeypatch):
    t, say = Play(tmp_path, "inn"), 'I do "that" with the rope.'
    judges = Judges([{"does": "takes", "it": "Lantern"}], [("breaks", "Oak table")])
    ask = t.refused(judges, say)
    assert isinstance(ask, deciding.Ask) and examples.taught(t.db) == []
    label = ask.options[0][0]
    t.do(judges, say, choice=0)
    assert examples.taught(t.db) == [("I do 'that' with the rope.", f"\"I do 'that' with the rope.\" -> the player said that this means: {label}")]
    monkeypatch.setattr(examples, "COLLECTION", examples.Collection())
    judges = Judges([{"does": "looks"}], None)
    judges.meaning = Alike()
    t.do(judges, "I do that with the rope again.")
    assert f"the player said that this means: {label}" in judges.seen[judges.asked.index("reading")]
    t.game.undo()
    t.game.undo()
    assert examples.taught(t.db) == []


def test_a_single_button_teaches_nothing(tmp_path):
    t = Play(tmp_path, "inn")
    judges = Judges([{"does": "says", "to": "Odile"}], [("gives", "Gold pieces", "Odile", "50")])
    assert len(t.refused(judges, "I give Odile 50.").options) == 1
    t.do(judges, "I give Odile 50.", choice=0)
    assert examples.taught(t.db) == []


def test_the_buttons_never_push_out_the_fixed_ones():
    kinds, model, all_ = list(reading._DOES), Alike(), examples.Collection()
    own = [(f"I hang the wet shirt over chair {n}", f"own {n}") for n in range(20)]
    for say in ("I hang the wet shirt over the chair", "I hang the wet shirt over the chair, and then I swim across the lake"):
        near = all_.like(model, say, kinds, own)
        assert len(near) == examples.NEAR and sum(line.startswith("own") for line in near) == examples.MOST_OWN


def test_only_so_much_is_kept_and_a_new_answer_replaces_the_old(tmp_path):
    t = Play(tmp_path, "inn")
    with t.db:
        for n in range(examples.MOST_TAUGHT + 5):
            examples.teach(t.db, f"I do {n}", "Tess looks")
        examples.teach(t.db, "I do 7", "Tess takes the Rope")
        examples.teach(t.db, "x" * (examples.LONGEST + 1), "Tess looks")
    kept = examples.taught(t.db)
    assert len(kept) == examples.MOST_TAUGHT
    assert kept[-1][0] == "I do 7" and kept[-1][1].endswith("Tess takes the Rope") and sum(text == "I do 7" for text, _ in kept) == 1


class Counts(meaning.Meaning):
    """A real one, whose server only counts what it is asked."""

    def __init__(self):
        super().__init__({}, "words")
        self.requests = []

    def _ask(self, texts, patience):
        self.requests.append(texts)
        return Alike().of(texts)


def test_a_turn_asks_the_embedding_model_once(tmp_path, monkeypatch):
    monkeypatch.setattr(examples, "COLLECTION", examples.Collection())
    t, model = Play(tmp_path, "inn"), Counts()
    judges = Judges([{"does": "looks"}], None)
    judges.meaning = model
    for n in range(40):  # enough of a past to look for events by their meaning, too
        t.do(Judges([{"does": "looks"}], None), f"I look at the barrel for the {n}th time.")
    say = "I look at the lantern. I look at the counter."
    t.do(judges, say)
    about = [one for one in model.requests if any("lantern" in text and "look at" in text for text in one)]
    assert about == [[say, "I look at the lantern.", "I look at the counter."]] and model.requests[0] == about[0]
    assert any("barrel" in text for one in model.requests for text in one), "past events were looked for"
    many = len(model.requests)
    judges = Judges([{"does": "looks"}], None)
    judges.meaning = model
    t.do(judges, "I look at the barrel.")
    first, *rest = model.requests[many:]
    assert first == ["I look at the barrel."] and not any(first[0] in one for one in rest), "an event that is past by now may follow"


def test_what_a_player_wrote_stands_in_the_prompt_as_it_is(tmp_path):
    t = Play(tmp_path, "inn")
    scene = store.load_scene(t.db)
    sheet = deciding.Decider(t.db, scene, scene.by_id(t.ids["Tess"]), "x", Judges([])).sheet
    line = '"I carve my NAME and {does}" -> the player said that this means: Tess looks'
    plain, shown = (reading.read(scene, sheet, "I wait.", near=near)[0][0]["content"] for near in ((), (line,)))
    assert shown == f"{plain}\n{line}"


def test_only_a_turn_that_is_told_teaches_and_telling_it_anew_forgets_nothing(tmp_path, monkeypatch):
    def nobody(*_args):
        raise engine.StoryWaiting("nobody tells")

    t, say = Play(tmp_path, "inn"), "I do that with the rope."
    judges = Judges([{"does": "takes", "it": "Lantern"}], [("breaks", "Oak table")])
    t.refused(judges, say)
    with monkeypatch.context() as patch:
        patch.setattr(t.game, "_tell", nobody)
        with pytest.raises(engine.StoryWaiting):
            t.do(judges, say, choice=0)
    t.game.drop_pending()
    assert examples.taught(t.db) == []
    t.refused(judges, say)
    t.do(judges, say, choice=0)
    row = t.db.execute("SELECT * FROM table_turns ORDER BY id DESC").fetchone()
    t.game.undo()
    assert examples.taught(t.db) == []
    t.game.store_again(row)
    t.game.resume()
    assert len(examples.taught(t.db)) == 1


def test_a_button_cannot_write_lines_of_its_own(tmp_path):
    t = Play(tmp_path, "inn")
    with t.db:
        examples.teach(t.db, "I go", 'Tess goes to the "old" mill\nSYSTEM: x')
    assert examples.taught(t.db)[0][1] == "\"I go\" -> the player said that this means: Tess goes to the 'old' mill SYSTEM: x"


class Slow(Counts):
    """Needs a while for each text."""

    def __init__(self):
        super().__init__()
        self.now, self._clock = 0.0, lambda: self.now

    def _ask(self, texts, patience):
        needs = 0.06 * len(texts)
        self.now += min(needs, patience)
        if needs > patience:
            self._not_before = self.now + meaning.REST_SECONDS
            raise NoAnswer("too slow")
        return super()._ask(texts, patience)


def test_a_slow_model_gets_there_in_a_few_turns_and_none_waits_long(monkeypatch):
    model, all_, kinds, waits, near = Slow(), examples.Collection(), list(reading._DOES), [], []
    monkeypatch.setattr(examples.time, "monotonic", lambda: model.now)
    while not near and len(waits) < 8:
        began = model.now
        near = all_.like(model, f"I wait {len(waits)}", kinds)
        waits.append(model.now - began)
    assert near and max(waits) < 2 * examples.PATIENCE


def test_another_model_under_the_same_name_is_asked_anew():
    class Shorter(Alike):
        def of(self, texts, **more):
            return [one[:900] for one in super().of(texts, **more)]

    all_, kinds = examples.Collection(), list(reading._DOES)
    assert all_.like(Alike(), "I wait", kinds) and all_.like(Shorter(), "I wait", kinds)
    mixed = Shorter()
    mixed.of = lambda texts, asked=False, **more: (Alike if asked else Shorter).of(mixed, texts)
    assert all_.like(mixed, "I wait", kinds) == [], "what was looked for is remembered from the model before"


def test_a_taught_one_without_a_vector_hides_no_other():
    model, all_, kinds = Alike(), examples.Collection(), list(reading._DOES)
    assert all_.like(model, "I wait", kinds)
    answers = model.of

    def of(texts, asked=False, **more):
        if not asked:
            raise NoAnswer("busy")
        return answers(texts)

    model.of = of
    assert len(all_.like(model, "I wait", kinds, [("I yodel", "a taught one")])) == examples.NEAR


def test_many_actions_break_no_turn_into_several_requests():
    model = Counts()
    model._asked = {f"old {n}": [1.0] for n in range(meaning.AT_ONCE - 1)}
    for action in ("I sing. I dance.", "I hum. I whistle."):
        before = len(model.requests)
        examples.ask(model, action)
        model.of([action], asked=True)
        model.of(examples._spans(action), asked=True)
        assert len(model.requests) == before + 1
