"""Past events that say the same in other words, with an invented embedding model."""
import random
import re

import long_memory
import pytest
from table_campaign import campaign

from sakaki_gm.table import past, prompts, search, store
from sakaki_gm.table.teller import NoAnswer

SAME = [{"mule", "donkey"}, {"shield", "armour"}, {"veil", "lace"}]


class Invented:
    """Two texts are alike when they have words of the same group."""

    model = "invented"

    def __init__(self):
        self.asked, self.kept, self.broken = [], [], False

    def of(self, texts, *, asked=False, deadline=3):
        if self.broken:
            raise NoAnswer("nobody answers")
        (self.asked if asked else self.kept).extend(texts)
        found = []
        for text in texts:
            words = set(re.findall(r"\w+", text.lower()))
            near = [float(bool(words & group)) for group in SAME]
            found.append([one / max(1, sum(near)) ** 0.5 for one in near] + [0.0 if any(near) else 1.0])
        return found


@pytest.fixture
def long(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    return db, long_memory.told(db)


def filled(db):
    """A model that has seen all of the past, as after the first turns."""
    meaning = Invented()
    for number in range(4):
        earlier(db, f"I wait {number} times.", meaning)
    return meaning


def earlier(db, action, meaning=None):
    scene = store.load_scene(db)
    search.remember(db, scene, action, meaning)
    return [event["told"] for event in scene.looked_up["players"]["earlier"]], scene


def story(name):
    return long_memory.EVENTS[name][2]


def test_an_event_is_found_in_other_words_and_the_prompt_tells_it(long):
    db, _names = long
    action = "I ask about the donkey."
    assert story("miller-debt") not in earlier(db, action)[0]
    found, scene = earlier(db, action, filled(db))
    assert found[0] == story("miller-debt")
    assert "Orvik" in prompts._looked_up(scene, "players") and "Orvik" in prompts._looked_up(scene, "gm")


def test_what_the_words_find_stays_when_nothing_stands_out_or_nobody_answers(long):
    db, _names = long
    action = "I ask in Karst for Milo."
    words, meaning = earlier(db, action)[0], filled(db)
    assert words[0] == story("prisoner")
    assert earlier(db, action, meaning)[0] == words
    meaning.broken = True
    assert earlier(db, "I ask Milo about the donkey.", meaning)[0] == earlier(db, "I ask Milo about the donkey.")[0]


def test_each_event_is_asked_for_once_and_again_when_it_was_corrected(long):
    db, names = long
    meaning = filled(db)
    first = len(meaning.kept)
    assert first >= len(names)
    earlier(db, "I wait.", meaning)
    assert len(meaning.kept) == first
    line = next(line for line, name in names.items() if name == "smith-order")
    with db:
        db.execute("UPDATE log SET message='A walrus walks by.' WHERE id=?", (line,))
    earlier(db, "I wait again.", meaning)
    assert len(meaning.kept) == first + 1 and "walrus" in meaning.kept[-1]
    assert db.execute("SELECT count(*) FROM table_vectors").fetchone()[0] == first
    assert story("smith-order") not in earlier(db, "Where is my armour?", meaning)[0]


def test_only_what_everybody_read_and_no_longer_sees_is_sent(long):
    db, _names = long
    with db:
        db.execute("INSERT INTO log (timestamp, speaker, message, visibility) VALUES ('', 'GM', 'zanzibar', 'gm')")
    store.add_fact(db, "zanzibar is the murderer")
    meaning, scene = Invented(), store.load_scene(db)
    search.remember(db, scene, "I wait.", meaning)
    assert not any("zanzibar" in text for text in meaning.kept)
    assert not any(line["message"] in text for text in meaning.kept for line in scene.lines)


def test_a_vector_of_another_length_is_no_reason_to_stop(long):
    db, _names = long
    meaning = filled(db)
    many = len(meaning.kept)
    with db:
        db.execute("UPDATE table_vectors SET vector=?", (b"\0" * 8,))
    for number in range(4):
        earlier(db, f"I rest {number} times.", meaning)
    assert earlier(db, "Where is my armour?", meaning)[0][0] == story("smith-order")
    assert len(meaning.kept) == 2 * many


def test_a_slow_server_gets_there_in_several_turns(long, monkeypatch):
    db, names = long
    meaning = Invented()
    monkeypatch.setattr(past, "QUICK", -1)
    for turn in range(1, 5):
        earlier(db, f"I wait {turn} times.", meaning)
        earlier(db, f"I wait {turn} times.", meaning)  # the second look of the turn
        kept = db.execute("SELECT count(*) FROM table_vectors").fetchone()[0]
        assert kept == len(meaning.kept) and (kept == 32 * turn or kept >= len(names))
    assert len(meaning.asked) == 4, "the same action is asked once"


def test_words_that_nobody_can_search_for_stop_no_turn(long):
    db, _names = long
    with db:
        db.execute("INSERT INTO log (timestamp, speaker, message, visibility) VALUES ('', 'GM', 'You can.', 'table')")
    meaning = Invented()
    meaning.of = lambda texts, *, asked=False, deadline=3: [
        [1.0, 0.0] if asked or "Orvik" in text else [0.0, 1.0] for text in texts]
    for number in range(4):
        earlier(db, f"I wait {number} times.", meaning)
    assert earlier(db, "Can we go to him?", meaning)[0] == [story("miller-debt")]


def test_the_longer_the_campaign_the_more_an_event_has_to_stand_out():
    rng = random.Random(1)
    for many in (100, 1000, 3000):
        over = sum(max(rng.gauss(0, 1) for _ in range(many)) >= past.by_chance(many) for _ in range(300))
        assert abs(over / 300 - past.BY_CHANCE) < 0.1


def test_a_damaged_vector_and_an_empty_action_stop_no_turn(long):
    db, _names = long
    meaning = Invented()
    for number in range(3):
        earlier(db, f"I wait {number} times.", meaning)
    many = len(meaning.kept)
    with db:
        db.execute("UPDATE table_vectors SET vector=x'010203' WHERE rowid=1")
    earlier(db, "", meaning)
    assert len(meaning.kept) == many and "" not in meaning.asked
    assert earlier(db, "Where is my armour?", meaning)[0][0] == story("smith-order") and len(meaning.kept) == many + 1


def test_what_both_find_comes_first():
    assert past.together([1, 2, 3], [4, 3]) == [3, 1, 4, 2]
    assert past.together([1, 2], []) == [1, 2]
