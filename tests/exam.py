"""The exam: sentences that players write, and what must be so afterwards.

``exam.jsonl`` holds one sentence on each line, ``exam_answers.json`` what the models answered to it.
The two are apart on purpose: the first is about the game and stays, the second belongs to the
questions that the program asks today.

A line of the exam:

- ``name``, ``scene`` (see ``SCENES``), ``who`` acts and what they ``say``;
- ``after``: every statement about the world that is true after the turn and was not before, see
  ``statements``. Nothing else may have changed, and nothing may vanish or double;
- ``rolls``: dice that must be among those of the turn;
- ``refused``: true when it can be no turn, "maybe" when a refusal is as good. Otherwise it must be played;
- ``luck``: "good" or "bad", how the dice of this turn fall;
- ``told``: the story of the turn before, and ``secrets`` that wait to be found;
- ``known``: why the program fails here today. Such a line must fail. Once it passes, ``known`` goes.
"""
from __future__ import annotations

import json
import random
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from table_campaign import sees, verdict

from sakaki_gm import item_db
from sakaki_gm.character_db import create_character
from sakaki_gm.db import get_db
from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.table import prompts, rules, store
from sakaki_gm.table.engine import TurnEngine
from sakaki_gm.table.teller import Answer, NoAnswer

HERE = Path(__file__).parent
KEYS = {"name", "scene", "who", "say", "after", "rolls", "refused", "luck", "told", "secrets", "known"}
PLACES = ("The inn", "The mill", "The docks")


def lines() -> list[dict]:
    text = (HERE / "exam.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def answers() -> dict[str, dict]:
    return json.loads((HERE / "exam_answers.json").read_text(encoding="utf-8"))


# --- the scenes -------------------------------------------------------------------------


@dataclass
class Setting:
    """Where the party is, what lies there, who is there and how they are, and what everybody holds."""

    place: str = "The inn"
    here: dict = field(default_factory=dict)
    people: dict = field(default_factory=lambda: {"Odile": {}})
    holds: dict = field(default_factory=dict)
    hurt: bool = False  # the heroes


FURNITURE = {"Oak table": 1, "Counter": 1, "Soup bowl": 1, "Curtain": 1, "Lantern": 1, "Barrel": 1, "Cellar door": 1}
BAGS = {
    "Tess": {"Dagger": 1, "Silver bell": 1, "Gold pieces": 20},
    "Bram": {"Mace": 1, "Rope": 1, "Arrows": 6},
    "Odile": {"Cellar key": 1},
    "Snikket": {"Greatclub": 1, "Gold coins": 20},
}
WEAPONS = {
    "Dagger": {"category": "simple melee", "damage": "1d4 piercing", "properties": ["finesse"]},
    "Mace": {"category": "simple melee", "damage": "1d6 bludgeoning", "properties": []},
    "Greatclub": {"category": "simple melee", "damage": "1d8 bludgeoning", "properties": []},
}
FOE = {"Snikket": {"fights": True}}
SCENES = {
    "inn": Setting(here=FURNITURE),
    # Bram took the bell, and a stack of arrows came to him later.
    "inn, Bram has the bell": Setting(here=FURNITURE, holds={
        "Tess": {"Dagger": 1}, "Bram": {"Mace": 1, "Silver bell": 1, "Arrows": 6}}),
    "inn, Odile has a rope": Setting(here=FURNITURE, holds={"Odile": {"Cellar key": 1, "Rope": 1}, "Bram": {"Mace": 1}}),
    # The bell is behind the barrel, and no player knows.
    "search": Setting(here=FURNITURE, holds={"Tess": {"Dagger": 1}, "hidden": {"Silver bell": 1}}),
    "inn, heroes hurt": Setting(here=FURNITURE, hurt=True),
    "mill": Setting(place="The mill", people={}),
    "docks": Setting(place="The docks", people={}),
    "fight": Setting(here=FURNITURE, people={"Odile": {}, **FOE}),
    # Nobody has struck yet, so whoever acts first starts the fight.
    "Snikket stands there": Setting(here=FURNITURE, people={"Odile": {}, "Snikket": {}}),
    "fight, Snikket nearly beaten": Setting(here=FURNITURE, people={"Snikket": {"fights": True, "hp_current": 4}}),
    "Snikket lies there": Setting(here=FURNITURE, people={"Odile": {}, "Snikket": {"hp_current": 0}}),
    "captive": Setting(here=FURNITURE, people={"Snikket": {"state": {"surrendered": True, "along": True}}}),
    "captive, heroes hurt": Setting(
        here=FURNITURE, hurt=True, people={"Snikket": {"hp_current": 0, "state": {"along": True}}}),
}
SHEETS = {
    "Tess": ("player", {"class": "Rogue", "dex": 16, "hp_max": 15}, "Tess is a quick thief."),
    "Bram": ("player", {"class": "Cleric", "level": 1, "wis": 16, "str": 14, "hp_max": 20,
                        "spells": "Sacred Flame, Cure Wounds"}, "Bram is a priest of the hills."),
    "Odile": ("innkeeper", {"hp_max": 9}, "The innkeeper."),
    "Snikket": ("antagonist", {"hp_max": 30, "ac": 13}, "A goblin with a big club."),
}


def build(path: Path, setting: Setting, secrets=()):
    """A campaign file with this scene. Only invented people and places."""
    db = get_db(path)
    store.ensure_tables(db)
    ids = {}
    for name, (role, sheet, public) in SHEETS.items():
        how = setting.people.get(name, {})
        most = sheet["hp_max"]
        now = how.get("hp_current", most - 6 if setting.hurt and role == "player" else most)
        ids[name] = create_character(
            db, name, {"name": name, "proficiency_bonus": 2, "ac": 12, "hp_current": now, **sheet}, role)
        store.set_public_text(db, "character", ids[name], public)
    for place in PLACES:
        create_object(db, place, place, "place")
    for place in PLACES[1:]:
        create_object_link(db, "route", PLACES[0], place)
        create_object_link(db, "route", place, PLACES[0])
    kinds = {}

    def put(holder: str, name: str, count: int, **more) -> None:
        if name not in kinds:
            kinds[name] = item_db.create_item(
                db, name, properties={"weapon": WEAPONS[name]} if name in WEAPONS else None)
        copy = item_db.create_item_instance(db, kinds[name], overrides={store.FROM_STORY: True} if name == "Silver bell" else None)
        create_object_link(db, "contains", holder, copy, {"quantity": count, **more})

    for name, things in {**BAGS, **setting.holds}.items():
        for thing, count in things.items():
            if name == "hidden":
                put(setting.place, thing, count, hidden=True)
            else:
                put(store.get_character_inventory_container(db, ids[name]), thing, count)
    for thing, count in setting.here.items():
        put(setting.place, thing, count)
    with db:
        db.execute("INSERT OR REPLACE INTO world (key, value) VALUES ('location', ?)", (setting.place,))
    for name in ("Odile", "Snikket"):
        if name in setting.people:
            store.set_present(db, ids[name])
            with db:
                store.put_state(db, ids[name], setting.people[name].get("state", {}))
        elif name == "Odile":
            store.set_home(db, ids[name], "The inn")
    fighters = [name for name, how in setting.people.items() if how.get("fights")]
    if fighters:
        with db:
            store.put_fight(db, {"round": 1, "order": [ids[n] for n in ("Tess", "Bram", *fighters)],
                                 "now": ids["Tess"], "played": [ids["Tess"], ids["Bram"]]})
    for secret in secrets:
        store.add_fact(db, secret, needs_roll=True)
    return db, ids


# --- the world in statements ------------------------------------------------------------


def _count(name: str, count: int) -> str:
    return f"the {name.lower()}" if count == 1 else f"{count} {name.lower()}"


def holdings(db) -> dict[tuple[str, str], int]:
    """Who or what holds how many of each thing, bags opened."""
    parents = db.execute(
        "SELECT l.from_object_id AS holder, l.to_object_id AS thing, l.properties, o.name, o.object_type "
        "FROM object_links l JOIN objects o ON o.object_id = l.to_object_id WHERE l.relation='contains'").fetchall()
    inside = {row["thing"]: row["holder"] for row in parents}
    called = {row["object_id"]: row["name"] for row in db.execute("SELECT object_id, name FROM objects")}
    found = Counter()
    for row in parents:
        if row["object_type"] == "container":
            continue
        holder = row["holder"]
        while holder in inside:
            holder = inside[holder]
        found[called[holder].removesuffix("'s Inventory"), row["name"]] += int(store.read_sheet(row["properties"]).get("quantity", 1))
    return dict(found)


def statements(db) -> set[str]:
    """What is so in the campaign file. Each fact has one sentence at a time, so a changed fact brings a new one."""
    scene = store.load_scene(db)
    found = {f"the party is at {scene.location}"} | {f"the players know: {fact}" for fact in scene.known}
    for (holder, thing), count in holdings(db).items():
        found.add(f"{holder} {'has' if holder in SHEETS else 'holds'} {_count(thing, count)}")
    for person in scene.people:
        if not person.party:
            found.add(f"{person.name} is {'here' if person.visible else 'not here'}")
            found.add(f"{person.name} {'comes along as a captive' if person.along else 'is nobody’s captive'}")
        else:
            found.add(f"{person.name} belongs to the party")
        if person.dead:
            found.add(f"{person.name} is dead")
        elif person.down:
            found.add(f"{person.name} lies there")
        if person.state.get("surrendered"):
            found.add(f"{person.name} gave up")
    return found


def _hit_points(db) -> dict[str, int]:
    return {person.name: person.hp for person in store.load_scene(db).people}


def check_things(before: dict, after: dict, gone: set[str]) -> None:
    """Nothing vanishes and nothing doubles. What is broken or used up must be said to be."""
    was, now = Counter(), Counter()
    for (_holder, thing), count in before.items():
        was[thing] += count
    for (_holder, thing), count in after.items():
        now[thing] += count
    for thing in was:
        expected = was[thing] - (thing.lower() in gone)
        assert now[thing] == expected, f"{thing}: there were {was[thing]}, there should be {expected}, and there are {now[thing]}"


# --- playing a line ---------------------------------------------------------------------


class Luck(random.Random):
    """Every d20 is high or low, and every other die shows a 2."""

    def __init__(self, good: bool):
        super().__init__(0)
        self.d20 = 18 if good else 2

    def randint(self, low, high):
        return self.d20 if high == 20 else 2

    def choice(self, values):
        return values[0]


class Models:
    """Gives the answers that were typed in, each to its question.

    ``referee`` may be a list when it was asked again after a broken answer. ``again`` is the
    second, thinking round of both. Without it nobody thought it over in time.
    """

    def __init__(self, action: str, said: dict):
        self.referee = said.get("referee", {})
        self.referee = [verdict(**raw) for raw in (self.referee if isinstance(self.referee, list) else [self.referee])]
        self.action, self.said = action, said
        self.judged = threading.Event()

    def aside(self):
        return self

    def cancel(self):
        pass

    def go_on(self):
        pass

    def view(self, judge: dict) -> dict:
        """``parts`` says what each part is. The ones left out are tried."""
        judge = dict(judge)
        parts = judge.pop("parts", [])
        judge = {**sees(self.action, [kind if isinstance(kind, str) else "tries" for kind in parts]), **judge}
        for number, said in enumerate(parts, 1):
            if not isinstance(said, str):
                judge["parts"][str(number)] = {
                    "who": "I", "thing": "", "sort": "none", "from": "no thing", "gets": "", "is": "tries", **said}
        return judge

    def ask_json(self, _messages, schema, read, *, think=False, **_options):
        asked = schema["properties"]
        if "reaction" in asked:
            if think:
                again = self.said.get("again")
                if again is None:
                    raise NoAnswer("nobody could think it over in time")
                return Answer(read({**verdict(**again), **self.view(self.said["judge"])}), "fake", "here")
            for number, raw in enumerate(self.referee):
                if number:
                    self.judged.wait(5)  # by then the judge has answered, too
                try:
                    return Answer(read(raw), "fake", "here")
                except prompts.InvalidAnswer as exc:
                    trouble = exc
            raise NoAnswer(str(trouble))
        if "strikes" in asked:
            try:
                return Answer(read(self.view(self.said.get("judge", {}))), "fake", "there")
            finally:
                self.judged.set()
        if "sentences" in asked:
            return Answer(read({"sentences": {}}), "fake", "there")
        if "event" in asked and "notes" in self.said:
            return Answer(read({"event": "", **self.said["notes"]}), "fake", "here")
        raise NoAnswer("this question was not asked then")

    def tell(self, _messages, on_text=lambda _t: None, on_withdrawn=lambda: None, **_options):
        story = self.said.get("story", "The moment passes.")
        on_text(story)
        return Answer(story, "fake", "here")


def play(line: dict, said: dict, folder: Path) -> None:
    """Plays one line of the exam with these answers. An AssertionError says what is wrong."""
    path = folder / "camp.db"
    db, ids = build(path, SCENES[line["scene"]], line.get("secrets", ()))
    try:
        if "told" in line:
            quiet = TurnEngine(db, path, Models("I wait.", {"story": line["told"]}), rng=Luck(True))
            quiet.played = {ids["Tess"], ids["Bram"]}
            quiet.take_turn(ids[line["who"]], {ids[line["who"]]}, "I wait.")
        game = TurnEngine(db, path, Models(line["say"], said), rng=Luck(line.get("luck", "good") == "good"))
        game.played = {ids["Tess"], ids["Bram"]}
        before, things, points = statements(db), holdings(db), _hit_points(db)
        rolls, sentence = [], ""
        try:
            rolls = game.take_turn(ids[line["who"]], {ids[line["who"]]}, line["say"]).outcome["rolls"]
        except rules.TurnRefused as exc:
            sentence = str(exc)
        wants = line.get("refused", False)
        assert wants == "maybe" or bool(sentence) == wants, f"refused: {sentence}" if sentence else "it was played"

        happened = {statement for statement in statements(db) if statement not in before}
        for name, now in _hit_points(db).items():
            if now != points[name]:
                happened.add(f"{name} is {'hurt' if now < points[name] else 'healed'}")
        happened |= {f"the party rests until {'morning' if roll['name'] == 'long rest' else 'an hour has passed'}"
                     for roll in rolls if roll["kind"] == "rest"}
        expected = set(line["after"])
        gone = {words.removeprefix("the ").removesuffix(" is gone") for words in expected if words.endswith(" is gone")}
        if gone:  # what is left of it may lie there
            known = {thing.lower() for _holder, thing in things}
            happened = {words for words in happened if " holds " not in words or any(thing in words for thing in known)}
        assert happened == {words for words in expected if not words.endswith(" is gone")}
        check_things(things, holdings(db), gone)
        made = {rules.dice_line(roll).split(" — ")[0] for roll in rolls}
        assert set(line.get("rolls", ())) <= made, f"the dice were {sorted(made)}"
    finally:
        db.close()
