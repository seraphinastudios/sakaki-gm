"""Every sentence of the exam, played with the answers that were typed in. See ``exam.py``."""
import pytest
from exam import KEYS, SCENES, answers, check_things, lines, play

from sakaki_gm.table import engine

LINES, ANSWERS = lines(), answers()


@pytest.fixture(autouse=True)
def soon(monkeypatch):
    """No test waits for an answer that never comes."""
    for name in ("JUDGE_SECONDS", "CHECK_SECONDS"):
        monkeypatch.setattr(engine, name, 5)


@pytest.mark.parametrize("line", [
    pytest.param(line, id=line["name"], marks=[pytest.mark.xfail(
        reason=line["known"], strict=True, raises=(AssertionError, engine.NoAnswer))] if "known" in line else [])
    for line in LINES])
def test_sentence(tmp_path, line):
    play(line, ANSWERS[line["name"]], tmp_path)


def test_the_exam_is_in_order():
    names = [line["name"] for line in LINES]
    assert len(set(names)) == len(names) and set(names) == set(ANSWERS)
    for line in LINES:
        assert KEYS >= set(line) >= {"name", "scene", "who", "say", "after"} and line["scene"] in SCENES
        assert line.get("luck", "good") in ("good", "bad") and line.get("refused", True) in (True, "maybe")
        assert line.get("known", "-").strip()


@pytest.mark.parametrize("after", [
    {}, {("Bram", "Silver bell"): 1, ("Tess", "Silver bell"): 1}, {("Bram", "Silver bell"): 2}])
def test_the_exam_sees_what_vanishes_or_doubles(after):
    with pytest.raises(AssertionError):
        check_things({("Tess", "Silver bell"): 1}, after, set())
    check_things({("Tess", "Silver bell"): 1}, {("Bram", "Silver bell"): 1}, set())
    check_things({("Tess", "Silver bell"): 1}, {}, {"silver bell"})
