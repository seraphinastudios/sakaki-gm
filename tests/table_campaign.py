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
from sakaki_gm.table import combat, judge, prompts, store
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


def sees(action, kinds=(), *, sleeps="no", **flags):
    """What the judge answers. ``kinds`` are those of the first parts, the rest is tried."""
    kinds = [*kinds, *["tries"] * len(prompts.parts(action))][:len(prompts.parts(action))]
    return {"parts": {str(n): kind for n, kind in enumerate(kinds, 1)}, "sleeps": sleeps,
            **{key: False for key in judge.FLAGS}, **flags}


class Script:
    """Stands in for ``Teller`` and keeps every prompt it was given."""

    def __init__(self, verdicts, stories=("The scene goes on.",), notes=None, plans=()):
        self.verdicts, self.stories = list(verdicts), list(stories)
        self.notes, self.plans = notes, list(plans)
        self.referee, self.told, self.noted, self.planned = [], [], [], []

    def cancel(self):
        pass

    def go_on(self):
        pass

    def ask_json(self, messages, schema, read, **_options):
        if "reaction" in schema["properties"]:
            self.referee.append(messages[1]["content"])
            answer = self.verdicts.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return Answer(read(answer), "fake", "here")
        if "plans" in schema["properties"]:
            self.planned.append(json.loads(messages[1]["content"]))
            if not self.plans:
                raise NoAnswer("no plans")
            return Answer(read({"plans": self.plans.pop(0)}), "fake", "here")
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


class Pair(Script):
    """With a second model that reads along: ``views`` of the judge, ``checks`` of the stories.

    A check may be a pair: what the reader finds, and what the editor makes of it.
    An exception is raised instead of an answer. A callable is called first, for example to
    be late, and gives the answer.
    """

    def __init__(self, verdicts, *args, views=(), checks=(), **options):
        super().__init__(verdicts, *args, **options)
        self.views, self.checks = list(views), list(checks)
        self.judged, self.checked, self.thought, self.fixed, self.cancelled = [], [], [], [], 0

    def aside(self):
        return self

    def cancel(self):
        self.cancelled += 1

    def ask_json(self, messages, schema, read, **options):
        if options.get("think"):
            self.thought.append(messages[1]["content"])
        if "strikes" in schema["properties"] and "reaction" not in schema["properties"]:
            asked, answers = self.judged, self.views
        elif "sentences" in schema["properties"]:
            asked, answers = self.checked, self.checks
        elif "how" in schema["properties"]:
            return Answer(read({"verb": "", "how": "only about them"}), "fake", "there")
        elif "wrong" in str(schema):
            self.fixed.append(messages[1]["content"])
            return Answer(read(self.fixes), "fake", "there")
        else:
            return super().ask_json(messages, schema, read, **options)
        asked.append(messages[1]["content"])
        answer = answers.pop(0) if answers else NoAnswer("nobody there")
        answer = answer() if callable(answer) else answer
        if isinstance(answer, tuple):  # what the reader finds, and what the editor makes of it
            answer, self.fixes = answer
        if isinstance(answer, Exception):
            raise answer
        return Answer(read(answer), "fake", "there")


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
