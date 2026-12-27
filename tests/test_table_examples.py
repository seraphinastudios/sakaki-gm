"""Solved sentences that are like the player's, and what the buttons teach."""
import re

import exam
import pytest
from test_deciding import Judges, Play

from sakaki_gm.table import deciding, examples, meaning, prompts, reading, store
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
    assert len(model.asked) == 2
    all_.like(model, "I wait", kinds)
    assert model.asked[2:] == [["I wait"]], "the collection is asked for only once"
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
    turn = t.do(judges, say, choice=0)
    assert examples.taught(t.db) == [("I do 'that' with the rope.", f"\"I do 'that' with the rope.\" -> the player said that this means: {label}")]
    assert "taught" not in turn.outcome
    monkeypatch.setattr(examples, "COLLECTION", examples.Collection())
    judges = Judges([{"does": "looks"}], None)
    judges.meaning = Alike()
    t.do(judges, "I do that with the rope again.")
    assert f"the player said that this means: {label}" in judges.seen[judges.asked.index("reading")]
    t.game.undo()
    t.game.undo()
    assert examples.taught(t.db) == []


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
    say = "I look at the lantern. I look at the counter."
    t.do(judges, say)
    asked, all_ = model.requests
    assert asked == [say, "I look at the lantern.", "I look at the counter."] and len(all_) == len(examples.ALL)
    judges = Judges([{"does": "looks"}], None)
    judges.meaning = model
    t.do(judges, "I look at the barrel.")
    assert model.requests[2:] == [["I look at the barrel."]]


def test_what_a_player_wrote_stands_in_the_prompt_as_it_is(tmp_path):
    t = Play(tmp_path, "inn")
    scene = store.load_scene(t.db)
    sheet = deciding.Decider(t.db, scene, scene.by_id(t.ids["Tess"]), "x", Judges([])).sheet
    line = '"I carve my NAME and {does}" -> the player said that this means: Tess looks'
    plain, shown = (reading.read(scene, sheet, "I wait.", near=near)[0][0]["content"] for near in ((), (line,)))
    assert shown == f"{plain}\n{line}"
