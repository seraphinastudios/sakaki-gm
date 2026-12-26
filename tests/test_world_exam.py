"""Every sentence of the exam, played with the answers that were typed in. See ``exam.py``."""
from pathlib import Path

import pytest
from exam import KEYS, SCENES, answers, lines, play, vanished_or_doubled, wanted

from sakaki_gm.table import engine

LINES, ANSWERS = lines(), answers()


@pytest.fixture(autouse=True)
def every_answer_comes(monkeypatch):
    """The answers are there at once, so which thread is faster must not matter."""
    wait = engine.Question.wait
    monkeypatch.setattr(engine.Question, "wait", lambda self, seconds: wait(self, max(seconds, 10)))


@pytest.mark.parametrize("line", LINES, ids=lambda line: line["name"])
def test_sentence(tmp_path, line):
    came = play(line, ANSWERS[line["name"]], tmp_path)
    if "known" not in line:
        assert came == wanted(line, came)
        return
    assert came != wanted(line, came), "This works now, so known and today go."
    assert came == line["today"], "It fails in another way than today."
    pytest.xfail(line["known"])


def test_the_exam_is_in_order():
    names = [line["name"] for line in LINES]
    assert len(set(names)) == len(names) and set(names) == set(ANSWERS)
    for line in LINES:
        assert KEYS >= set(line) >= {"name", "scene", "who", "say", "after"} and line["scene"] in SCENES
        assert line.get("luck", "good") in ("good", "bad") and line.get("refused", True) in (True, "maybe")
        assert line.get("known", "-").strip() and ("known" in line) == ("today" in line)
        assert set(ANSWERS[line["name"]]) <= {"referee", "judge", "afar", "notes", "story"}


def test_every_test_file_runs_in_one_job():
    """The three jobs on GitHub choose by the name of the file, and only right here."""
    here = Path(__file__).parent
    assert {path.parent for path in here.rglob("test_*.py")} == {here}


@pytest.mark.parametrize("after, says", [
    ({}, {"the silver bell is gone"}), ({("Bram", "Silver bell"): 1}, set()),
    ({("Bram", "Silver bell"): 1, ("Tess", "Silver bell"): 1}, {"there is more silver bell than before"}),
    ({("Bram", "Silver bell"): 2}, {"there is more silver bell than before"})])
def test_the_exam_sees_what_vanishes_or_doubles(after, says):
    assert vanished_or_doubled({("Tess", "Silver bell"): 1}, after) == says
