"""A tiny campaign and a scripted model for the table's tests."""
import json
import random
from types import SimpleNamespace

import pytest

from sakaki_gm.character_db import create_character
from sakaki_gm.db import get_db
from sakaki_gm.item_db import create_item, set_character_items
from sakaki_gm.quest_db import save_quest
from sakaki_gm.skill_db import get_skills, set_character_skills
from sakaki_gm.table import combat, store
from sakaki_gm.table.engine import TurnEngine
from sakaki_gm.table.teller import Answer, NoAnswer

SECRET = "Odile sold her brother to the marsh king."
TRAPDOOR = "A trapdoor lies under the altar."


class Dice(random.Random):
    """Rolls the given numbers, then fails loudly."""

    def __init__(self, *numbers):
        super().__init__(0)
        self.numbers = list(numbers)

    def randint(self, low, high):
        number = self.numbers.pop(0)
        assert low <= number <= high
        return number


def campaign(tmp_path):
    path = tmp_path / "camp.db"
    db = get_db(path)
    store.ensure_tables(db)

    def weapon(name, **block):
        return create_item(db, name, f"{name} with a hidden curse", properties={"weapon": block})

    sword = weapon("Longsword", category="martial melee", damage="1d8 slashing", properties=[])
    dagger = weapon("Dagger", category="simple melee", damage="1d4 piercing", properties=["finesse"])
    skills = {row["name"]: row["id"] for row in get_skills(db)}

    def person(name, role, items=(), known=(), **data):
        person_id = create_character(db, name, {"name": name, **data}, role)
        set_character_skills(db, person_id, [(skills[k], True, False) for k in known])
        if items:
            set_character_items(db, person_id, [(i, 1, False, "hand") for i in items])
        return person_id

    ids = SimpleNamespace(
        tess=person("Tess", "player", [dagger], ["Stealth"], **{"class": "Rogue"}, dex=16,
                    str=10, wis=12, proficiency_bonus=2, ac=14, hp_current=15, hp_max=15),
        bram=person("Bram", "player", [sword], **{"class": "Fighter"}, dex=10, str=16,
                    proficiency_bonus=2, ac=16, hp_current=20, hp_max=20),
        odile=person("Odile", "traitor", ac=10, hp_current=4, hp_max=4, notes=SECRET),
        snikket=person("Snikket", "antagonist", ac=13, str=8, dex=14, proficiency_bonus=2,
                       hp_current=7, hp_max=7, notes="Waits behind the altar."),
    )
    save_quest(db, None, "The betrayal", SECRET, [], "active")
    with db:
        db.execute("INSERT INTO notes (title, content) VALUES ('Plot', ?)", (SECRET,))
        db.execute("INSERT OR REPLACE INTO world (key, value) VALUES ('prompt', ?)", (SECRET,))
        db.execute("INSERT OR REPLACE INTO world (key, value) VALUES ('location', 'The inn')")
    store.set_present(db, ids.odile)
    store.set_public_text(db, "character", ids.odile, "The innkeeper.")
    return db, path, ids


def verdict(**changes):
    fights = any(c["kind"] == "attack" for c in changes.get("checks", []))
    return {
        "ruling": "", "involves": ["attack"] if fights else [], "possible": True,
        "reason": "none", "checks": [], "reveals": [], "appears": [], "missing": "none",
        "move": {"place": "", "when": "always", "check": "none"},
        "reaction": {"character": "none", "weapon": "unarmed", "target": "none"}, **changes,
    }


def check(**changes):
    return {
        "id": "c1", "character": "Tess", "kind": "skill", "skill": "Stealth",
        "ability": "none", "difficulty": "medium", "weapon": "none", "target": "none", **changes,
    }


def attack(who="Tess", weapon="Dagger", target="Snikket", **changes):
    return check(character=who, kind="attack", skill="none", weapon=weapon, target=target, **changes)


class Script:
    """Stands in for ``Teller`` and keeps every prompt it was given."""

    def __init__(self, verdicts, stories=("The scene goes on.",), notes=None):
        self.verdicts, self.stories = list(verdicts), list(stories)
        self.notes = notes
        self.referee, self.told, self.noted = [], [], []

    def ask_json(self, messages, schema, read, max_tokens=0):
        if "reaction" in schema["properties"]:
            self.referee.append(messages[1]["content"])
            return Answer(read(self.verdicts.pop(0)), "fake", "here")
        self.noted.append(messages[1]["content"])
        if self.notes is None:
            raise NoAnswer("no notes")
        return Answer(read(self.notes), "fake", "here")

    def tell(self, messages, on_text=lambda _t: None, on_withdrawn=lambda: None, **_options):
        self.told.append("\n".join(m["content"] for m in messages))
        story = self.stories.pop(0) if len(self.stories) > 1 else self.stories[0]
        if isinstance(story, Exception):
            on_text("Half a sto")
            on_withdrawn()
            raise story
        on_text(story)
        return Answer(story, "fake", "here")


def data(db, person_id):
    row = db.execute("SELECT data FROM characters WHERE id=?", (person_id,)).fetchone()
    return json.loads(row["data"])


def change(db, person_id, **values):
    with db:
        db.execute("UPDATE characters SET data=? WHERE id=?",
                   (json.dumps({**data(db, person_id), **values}), person_id))


def table(tmp_path, script, *dice, **options):
    db, path, ids = campaign(tmp_path)
    seen = []
    game = TurnEngine(
        db, path, script, rng=Dice(*dice),
        emit=lambda kind, value: seen.append((kind, value)), **options,
    )
    return game, db, ids, seen


@pytest.fixture
def no_fight(monkeypatch):
    """For tests about something else: a blow does not start a fight."""
    monkeypatch.setattr(combat, "carry_on", lambda _run, _actor: False)
