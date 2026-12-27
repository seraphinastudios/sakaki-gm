"""The exam: sentences that players write, and what must be so afterwards.

``exam.jsonl`` holds one sentence on each line, ``exam_answers.json`` what the models answered to it.
The two are apart on purpose: the first is about the game and stays, the second belongs to the
questions that the program asks today.

A line of the exam:

- ``name``, ``scene`` (see ``SCENES``), ``who`` acts and what they ``say``;
- ``after``: every statement about the world that is true after the turn and was not before, see
  ``statements``. No other statement may be new, and nothing may vanish or double. How many hit points
  a blow costs and which spell slots are left is not said here: the tests of the rules know that;
- ``rolls``: all dice of the turn, without what they show;
- ``refused``: true when it can be no turn, "maybe" when a refusal is as good. Otherwise it must be played;
- ``or``: other ends that are as good, each with its own ``after``, ``rolls`` and ``refused``;
- ``luck``: "good" or "bad", how the dice of this turn fall;
- ``told``: the story of the turn before, and ``secrets`` that wait to be found;
- ``known``: why the program fails here today, and ``today``: what comes of the line instead. Anything
  else is an error, also when it is worse. Once the line passes, both go.
"""
from __future__ import annotations

import json
import random
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from table_campaign import sees, verdict

from sakaki_gm import item_db
from sakaki_gm.character_db import create_character
from sakaki_gm.db import get_db
from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.table import prompts, rules, store, things, world
from sakaki_gm.table.engine import TurnEngine
from sakaki_gm.table.teller import Answer, NoAnswer

HERE = Path(__file__).parent
KEYS = {"name", "scene", "who", "say", "after", "rolls", "or", "refused", "luck", "told", "first", "secrets", "known", "today"}
PLACES = ("The inn", "The mill", "The docks")


def lines(path: Path | None = None) -> list[dict]:
    text = (path or HERE / "exam.jsonl").read_text(encoding="utf-8")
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
SORTS = {"Cellar key": "key", "Gold pieces": "money", "Gold coins": "money"}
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
                db, name, properties={"weapon": WEAPONS[name]} if name in WEAPONS else {"sort": SORTS[name]} if name in SORTS else None)
        copy = item_db.create_item_instance(db, kinds[name], overrides={store.FROM_STORY: True} if name == "Silver bell" else None)
        create_object_link(db, "contains", holder, copy, {"quantity": count, **more})

    for name, things in {**BAGS, **setting.holds}.items():
        for thing, count in things.items():
            if name == "hidden":
                put(setting.place, thing, count, hidden=True)
            else:
                put(item_db.get_character_inventory_container(db, ids[name]), thing, count)
    for thing, count in setting.here.items():
        put(setting.place, thing, count, hidden=False)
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
    """What is so in the campaign file. Each fact but what the players know has one
    sentence at a time, so a changed fact brings a new one."""
    scene = store.load_scene(db)
    found = {f"the party is at {scene.location}", "a fight goes on" if scene.fight else "nobody fights"} | {f"the players know: {fact}" for fact in scene.known}
    for (holder, thing), count in holdings(db).items():
        found.add(f"{holder} {'has' if holder in SHEETS else 'holds'} {_count(thing, count)}")
    for person in scene.people:
        if not person.party:
            found.add(f"{person.name} is {'here' if person.visible else 'not here'}")
            found.add(f"{person.name} {'comes along as a captive' if person.along else 'is nobody’s captive'}")
            found.add(f"{person.name} {'was attacked' if person.fought else 'was not attacked'}")
        else:
            found.add(f"{person.name} belongs to the party")
        found.add(f"{person.name} {'is dead' if person.dead else 'lies there' if person.down else 'is up'}")
        found.add(f"{person.name} {'gave up' if person.state.get('surrendered') else 'has not given up'}")
        ills = sorted(ill["name"] for ill in person.state.get("conditions") or ())
        found.add(f"{person.name} is {' and '.join(ills) or 'free of conditions'}")
    return found


def _dump(db) -> list[str]:
    """The whole file without the search, which can be made again at any time."""
    return [line for line in db.iterdump() if "table_search" not in line]


def _hit_points(db) -> dict[str, int]:
    return {person.name: person.hp for person in store.load_scene(db).people}


def vanished_or_doubled(before: dict, after: dict) -> set[str]:
    """What there is less or more of in the whole world, whoever holds it. What is new altogether
    has a statement of its own by whoever holds it."""
    was, now = Counter(), Counter()
    for held, found in ((before, was), (after, now)):
        for (_holder, thing), count in held.items():
            found[thing] += count
    return {f"{_count(thing, was[thing] - now[thing])} {'is' if was[thing] - now[thing] == 1 else 'are'} gone"
            for thing in was if now[thing] < was[thing]} | {
        f"there is more {thing.lower()} than before" for thing in was if now[thing] > was[thing]}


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

    ``referee`` may be a list when it was asked again after a broken answer. The second, thinking
    round of both never came in time.
    """

    def __init__(self, action: str, said: dict):
        self.referee = said.get("referee", {})
        self.referee = [verdict(**raw) for raw in (self.referee if isinstance(self.referee, list) else [self.referee])]
        self.action, self.said = action, said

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
                raise NoAnswer("nobody could think it over in time")
            for raw in self.referee:
                try:
                    return Answer(read(raw), "fake", "here")
                except prompts.InvalidAnswer as exc:
                    trouble = exc
            raise NoAnswer(str(trouble))
        if "strikes" in asked:
            return Answer(read(self.view(self.said.get("judge", {}))), "fake", "there")
        if "how" in asked:
            return Answer(read({"verb": "", "how": self.said.get("afar", "only about them")}), "fake", "there")
        if "sentences" in asked:
            return Answer(read({"sentences": {}}), "fake", "there")
        if "event" in asked and "notes" in self.said:
            return Answer(read({"event": "", **self.said["notes"]}), "fake", "here")
        raise NoAnswer("this question was not asked then")

    def tell(self, _messages, on_text=lambda _t: None, on_withdrawn=lambda: None, **_options):
        story = self.said.get("story", "The moment passes.")
        on_text(story)
        return Answer(story, "fake", "here")


class Quiet:
    """For the turns before a line: nothing is done, and the story is the one that the line tells of."""

    def __init__(self, story: str):
        self.story = story

    def aside(self):
        return self

    def cancel(self):
        pass

    def ask_json(self, _messages, schema, read, **_options):
        answers = {"reading": {"reading": {"1": {"does": "looks"}}}, "parts": {"parts": {"1": {"does": "looks"}}}}
        for key, raw in answers.items():
            if key in schema["properties"]:
                return Answer(read(raw), "fake", "here")
        raise NoAnswer("nobody asks this here")

    def tell(self, _messages, on_text=lambda _t: None, on_withdrawn=lambda: None, **_options):
        return Answer(self.story, "fake", "here")


def _before(db, ids: dict, first: str) -> None:
    """What the turn before left behind."""
    with db:
        if first == "to the mill":
            world.go(db, "The mill")
        else:
            assert first == "dagger to Odile"
            dagger = next(h.thing for h in world.look(db, store.load_scene(db).people).things if h.name == "Dagger")
            world.hand(db, ids["Tess"], dagger, {"person": ids["Odile"]})


def everyday(teller, folder: Path) -> dict[str, list[str]]:
    """What a model says is surely found at each place of the exam, asked as the table asks between the turns."""
    db, _ids = build(folder / "camp.db", SCENES["inn"])
    try:
        found = {}
        for place in PLACES:
            about = {"THE PLACE": {"name": place, "text": ""}, "on the list": list(FURNITURE) if place == PLACES[0] else []}
            found[place] = things.think(teller, {"do": "everyday", "about": about})
        return found
    finally:
        db.close()


def play_by_list(line: dict, models, folder: Path, by_list: bool = True, small: dict | None = None) -> dict:
    """The same with the questions over the list, asked of ``models``. Without ``by_list`` the game is
    asked as it was before the list."""
    path = folder / "camp.db"
    db, ids = build(path, SCENES[line["scene"]], line.get("secrets", ()))
    try:
        with db:
            for place, names in (small or {}).items():
                things._set(db, place, **{world.EVERYDAY: names})
        if "first" in line:
            _before(db, ids, line["first"])
        game = TurnEngine(db, path, Quiet(line.get("told", "")), rng=Luck(True))
        game.by_list, game.played = True, {ids["Tess"], ids["Bram"]}
        if "told" in line:
            game.take_turn(ids[line["who"]], {ids[line["who"]]}, "I wait.")
        game.by_list, game.teller, game.rng = by_list, models, Luck(line.get("luck", "good") == "good")
        return _played(line, db, ids, game)
    finally:
        db.close()


def play(line: dict, said: dict, folder: Path) -> dict:
    """Plays one line of the exam with these answers, and says what came of it as a line would:
    ``after``, ``rolls`` and ``refused``."""
    path = folder / "camp.db"
    db, ids = build(path, SCENES[line["scene"]], line.get("secrets", ()))
    try:
        if "first" in line:  # another line of the exam, played before this one
            early = next(other for other in lines() if other["name"] == line["first"])
            game = TurnEngine(db, path, Models(early["say"], answers()[early["name"]]), rng=Luck(True))
            game.played = {ids["Tess"], ids["Bram"]}
            game.take_turn(ids[early["who"]], {ids[early["who"]]}, early["say"])
        if "told" in line:
            quiet = TurnEngine(db, path, Models("I wait.", {"story": line["told"]}), rng=Luck(True))
            quiet.played = {ids["Tess"], ids["Bram"]}
            quiet.take_turn(ids[line["who"]], {ids[line["who"]]}, "I wait.")
        game = TurnEngine(db, path, Models(line["say"], said), rng=Luck(line.get("luck", "good") == "good"))
        game.played = {ids["Tess"], ids["Bram"]}
        return _played(line, db, ids, game)
    finally:
        db.close()


def _played(line: dict, db, ids: dict, game: TurnEngine) -> dict:
    """Plays the line itself."""
    before, things, points = statements(db), holdings(db), _hit_points(db)
    rolls, refused, whole, more, pieces = [], False, _dump(db), {}, set()
    try:
        outcome = game.take_turn(ids[line["who"]], {ids[line["who"]]}, line["say"]).outcome
        rolls = outcome["rolls"]
        # What is left of a broken thing may be called anything.
        pieces = {(piece["name"], piece["count"]) for deed in outcome.get("deeds", ()) for piece in deed.get("pieces", ())}
    except rules.TurnRefused as no:
        refused, more = True, {"why": str(no), "asked": [label for label, _ in getattr(no, "options", ())]}
    happened = statements(db) - before | vanished_or_doubled(things, holdings(db))
    happened -= {f"{place} holds {_count(*piece)}" for piece in pieces for place in PLACES}
    if refused and _dump(db) != whole:
        happened.add("the refusal left something behind")
    for name, now in _hit_points(db).items():
        if now != points[name]:
            happened.add(f"{name} is {'hurt' if now < points[name] else 'healed'}")
    happened |= {f"the party rests until {'morning' if roll['name'] == 'long rest' else 'an hour has passed'}"
                 for roll in rolls if roll["kind"] == "rest"}
    return {"after": sorted(happened), "refused": refused,
            "rolls": sorted([rules.dice_line(roll).split(" — ")[0] for roll in rolls
                             if roll["kind"] not in ("initiative", "fight over")]), **(more if not isinstance(game.teller, Models) else {})}


def wanted(line: dict, came: dict) -> dict:
    """What the line asks for, in the form of what ``came`` of it: the first of the good ends, or the one that came."""
    for other in line.get("or", ()):
        if (end := wanted({**line, "rolls": [], "refused": False, **other, "or": ()}, came)) == came:
            return end
    refused = came["refused"] if line.get("refused") == "maybe" else line.get("refused", False)
    return {"after": sorted(line["after"]), "rolls": [] if refused else sorted(line.get("rolls", ())), "refused": refused,
            **{key: came[key] for key in ("why", "asked") if key in came}}
