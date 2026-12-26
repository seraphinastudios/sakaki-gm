"""What the table keeps in a campaign file: scene, secrets, turns and undo.

The tables here are the table's own (``table_*``). They are created on demand
and leave the desk's numbered migrations alone.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sakaki_gm.campaign_roles import (
    ALLYISH_ROLE_TOKENS,
    HOSTILE_ROLE_TOKENS,
    PLAYERISH_ROLE_TOKENS,
    campaign_role_tokens,
    role_has_any,
)
from sakaki_gm.campaigns import restore_campaign_from_backup
from sakaki_gm.character_db import _is_design_scaffold
from sakaki_gm.db import migrate
from sakaki_gm.gm import _resolve_location_object, world_value
from sakaki_gm.item_db import (
    ITEM_INSTANCE_PREFIX,
    _delete_orphan_item_instance,
    archetype_id_for_instance,
    create_item,
    create_item_instance,
    get_character_inventory_container,
    get_character_inventory_tree,
    get_character_items,
)
from sakaki_gm.object_graph_db import get_navigation_exits
from sakaki_gm.seat_db import character_recorded_places
from sakaki_gm.skill_db import get_character_skills
from sakaki_gm.table.spells import catalog, known_spells

PUBLIC_KINDS = ("character", "place", "quest", "note", "world")
# More than the recap waits for, so that no line falls between the two.
STORY_LINES = 40
SNAPSHOTS_KEPT = 10
MAX_FACT = 500
CONDITIONS = (
    "prone", "poisoned", "restrained", "stunned", "unconscious", "frightened", "blinded",
    "grappled",
)
KNOWN_FACTS = 15

# Roles are free text. Only a role made of nothing but these words is the party's,
# so "ally of the marsh king" and "non-player character" are not. A seat proves
# nothing: the desk gives one to every role that mentions a player.
_PARTY_WORDS = PLAYERISH_ROLE_TOKENS | ALLYISH_ROLE_TOKENS | {"character", "main", "member", "hero"}

# Not enough to recognise somebody by.
_TITLES = frozenset(
    "the a an old young big little black white red grey gray green blue sir lady lord "
    "king queen prince princess captain master mistress brother sister father mother "
    "mr mrs ms dr saint".split()
)

# Bookkeeping that may change after a turn without anybody losing work.
_NOT_COMPARED = frozenset({"desk_occupancy", "session_state", "table_recap", "table_plans"})


def ensure_tables(db) -> None:
    db.executescript("""
    CREATE TABLE IF NOT EXISTS table_public (
        kind TEXT NOT NULL,
        ref TEXT NOT NULL,
        text TEXT NOT NULL,
        PRIMARY KEY (kind, ref)
    );
    CREATE TABLE IF NOT EXISTS table_facts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        text TEXT NOT NULL,
        needs_roll INTEGER NOT NULL DEFAULT 0,
        revealed_turn INTEGER
    );
    CREATE TABLE IF NOT EXISTS table_scene (
        character_id INTEGER PRIMARY KEY
            REFERENCES characters(id) ON DELETE CASCADE,
        visible INTEGER NOT NULL DEFAULT 1,
        attacked INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS table_labels (
        character_id INTEGER PRIMARY KEY
            REFERENCES characters(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        label TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS table_companions (
        character_id INTEGER PRIMARY KEY
            REFERENCES characters(id) ON DELETE CASCADE,
        old_role TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS table_met (
        character_id INTEGER PRIMARY KEY
            REFERENCES characters(id) ON DELETE CASCADE,
        name TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS table_homes (
        character_id INTEGER PRIMARY KEY
            REFERENCES characters(id) ON DELETE CASCADE,
        place TEXT NOT NULL,
        hidden INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS table_turns (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        actor_id INTEGER NOT NULL,
        action TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('pending', 'done')),
        verdict TEXT NOT NULL,
        outcome TEXT NOT NULL,
        story TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        machine TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    );
    CREATE TABLE IF NOT EXISTS table_tellings (
        turn_id INTEGER PRIMARY KEY,
        log_id INTEGER NOT NULL REFERENCES log(id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        place TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS table_state (
        character_id INTEGER PRIMARY KEY
            REFERENCES characters(id) ON DELETE CASCADE,
        data TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS table_fight (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        data TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS table_whispers (
        log_id INTEGER PRIMARY KEY REFERENCES log(id) ON DELETE CASCADE,
        seat_id INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS table_recap (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        text TEXT NOT NULL,
        through_log_id INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS table_plans (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        telling TEXT NOT NULL,
        turn_id INTEGER NOT NULL,
        place TEXT NOT NULL,
        data TEXT NOT NULL
    );
    """)


# --- secrets -----------------------------------------------------------------


def set_public_text(db, kind: str, ref, text: str) -> None:
    """Say what the players may know. Everything else stays with the GM."""
    if kind not in PUBLIC_KINDS:
        raise ValueError(f"Unknown kind: {kind}")
    with db:
        put_public_text(db, kind, ref, text)


def put_public_text(db, kind: str, ref, text: str) -> None:
    """Part of a larger transaction."""
    if text.strip():
        db.execute(
            "INSERT OR REPLACE INTO table_public (kind, ref, text) VALUES (?, ?, ?)",
            (kind, str(ref), text.strip()),
        )
    else:
        db.execute("DELETE FROM table_public WHERE kind=? AND ref=?", (kind, str(ref)))


def public_text(db, kind: str, ref) -> str:
    row = db.execute(
        "SELECT text FROM table_public WHERE kind=? AND ref=?", (kind, str(ref))
    ).fetchone()
    return row["text"] if row else ""


def add_fact(db, text: str, *, needs_roll: bool = False) -> int:
    """A secret the referee may release. ``needs_roll``: never without a roll."""
    text = text.strip()
    if not text:
        raise ValueError("A fact needs text.")
    if len(text) > MAX_FACT:
        raise ValueError(f"Keep a fact under {MAX_FACT} characters, or make it two.")
    with db:
        return db.execute(
            "INSERT INTO table_facts (text, needs_roll) VALUES (?, ?)",
            (text, int(needs_roll)),
        ).lastrowid


def set_present(db, character_id: int, *, visible: bool = True) -> None:
    with db:
        # Whoever is in view keeps their name, also after a rename.
        for person in load_scene(db).visible:
            keep_label(db, person.id, person.name)
        put_on_scene(db, character_id, visible)
        person = load_scene(db).by_id(character_id)
        if visible and person is not None:
            keep_label(db, character_id, person.name)


def put_on_scene(db, character_id: int, visible: bool) -> None:
    """Part of a larger transaction. Someone who was deleted is skipped."""
    db.execute(
        "INSERT INTO table_scene (character_id, visible) "
        "SELECT id, ? FROM characters WHERE id=? "
        "ON CONFLICT (character_id) DO UPDATE SET visible=excluded.visible",
        (int(visible), character_id),
    )


def set_home(db, character_id: int, place: str, *, hidden: bool = False) -> None:
    """Say where somebody waits. The party meets them when it arrives there.

    An empty place means nowhere: they went away, whatever place the desk recorded.
    """
    with db:
        put_home(db, character_id, place, hidden=hidden)


def put_home(db, character_id: int, place: str, *, hidden: bool = False) -> None:
    """Part of a larger transaction. Someone who was deleted is skipped."""
    db.execute(
        "INSERT OR REPLACE INTO table_homes (character_id, place, hidden) "
        "SELECT id, ?, ? FROM characters WHERE id=?",
        (place.strip(), int(hidden), character_id),
    )


def stay_behind(db, place: str) -> None:
    """The party moves on; the others stay where they are and can be met again. Only whom
    the party takes along stays with it."""
    along = [p.id for p in load_scene(db).people if p.along]
    others = f"character_id NOT IN ({','.join('?' * len(along))})"
    if place:
        db.execute(
            "INSERT OR REPLACE INTO table_homes (character_id, place, hidden) "
            f"SELECT character_id, ?, NOT visible FROM table_scene WHERE {others}", (place, *along),
        )
    db.execute(f"DELETE FROM table_scene WHERE {others}", along)


def go_away(db, character_id: int) -> None:
    """They are gone, and nobody has them along any more. Part of a transaction."""
    db.execute("DELETE FROM table_scene WHERE character_id=?", (character_id,))
    row = db.execute("SELECT data FROM table_state WHERE character_id=?", (character_id,)).fetchone()
    if row:
        put_state(db, character_id, {**read_sheet(row["data"]), "along": False})


# Words that may be added on arrival: going there still means meeting people there.
_NEARBY = frozenset(
    "inside outside in at of to by near entrance door doorway front yard main hall room "
    "ground floor building".split()
)
# Words of a waiting place that may be left out. Any other word, such as "cellar",
# "inn" or "inside", makes it a place of its own: not to meet somebody is the milder mistake.
_LEFT_OUT = frozenset("old small little big great".split())


def same_area(place: str, home: str) -> bool:
    """Whether arriving at ``place`` means meeting whoever waits at ``home``."""
    there, here = (
        set(re.findall(r"[^\W_]+", text.casefold())) - {"the", "a", "an", "my", "s"}
        for text in (place, home)
    )
    if there == here:
        return bool(there)
    return bool((there & here) - _NEARBY) and (
        there - here <= _NEARBY and here - there <= _LEFT_OUT
    )


def keep_label(db, character_id: int, label: str) -> None:
    """Remember what the players call someone, so that numbers never move."""
    row = db.execute("SELECT name FROM characters WHERE id=?", (character_id,)).fetchone()
    # Not after a rename: the old label would hide the new name.
    if not row or not re.fullmatch(re.escape(row["name"]) + r"( \d+)?", label):
        return
    db.execute(
        "INSERT OR REPLACE INTO table_labels (character_id, name, label) VALUES (?, ?, ?)",
        (character_id, row["name"], label),
    )
    # The GM may have shown somebody else under this name while the turn waited.
    # The players just read it in the story, so the other one gets a new number.
    labels = db.execute("SELECT character_id, name, label FROM table_labels").fetchall()
    taken = {other["label"].casefold() for other in labels}
    for other in labels:
        if other["character_id"] != character_id and other["label"].casefold() == label.casefold():
            db.execute(
                "UPDATE table_labels SET label=? WHERE character_id=?",
                (free_name(other["name"], taken), other["character_id"]),
            )


def release_labels(db) -> None:
    """When the party moves on, whoever was gone already gives up their number.

    The players still know the name, so nobody new may take it.
    """
    db.execute("INSERT OR REPLACE INTO table_met SELECT character_id, label FROM table_labels")
    db.execute(
        "DELETE FROM table_labels WHERE character_id NOT IN "
        "(SELECT character_id FROM table_scene UNION SELECT character_id FROM table_companions)"
    )


def free_name(name: str, taken: set[str]) -> str:
    """``name``, or "name 2" and so on. Adds it to ``taken``."""
    label, number = name, 1
    while label.casefold() in taken:
        number += 1
        label = f"{name} {number}"
    taken.add(label.casefold())
    return label


def put_state(db, character_id: int, state: dict) -> None:
    """What the sheet has no place for, such as death saves. Part of a transaction."""
    state = {key: value for key, value in state.items() if value}
    db.execute("DELETE FROM table_state WHERE character_id=?", (character_id,))
    if state:
        db.execute(
            "INSERT INTO table_state (character_id, data) SELECT id, ? FROM characters WHERE id=?",
            (json.dumps(state, ensure_ascii=False), character_id),
        )


def put_fight(db, fight: dict | None) -> None:
    """Round, order and whose turn it is, or None after the fight."""
    db.execute("DELETE FROM table_fight")
    if fight:
        db.execute("INSERT INTO table_fight (id, data) VALUES (1, ?)", (json.dumps(fight),))


def put_telling(db, turn_id: int, log_id: int, place: str) -> None:
    """Mark this telling of a turn. After an undo or a retelling the numbers are given
    out again, but the key never is. Part of a larger transaction."""
    db.execute(
        "INSERT INTO table_tellings (turn_id, log_id, key, place) "
        "VALUES (?, ?, lower(hex(randomblob(16))), ?)", (turn_id, log_id, place),
    )


def no_fight(db) -> None:
    """The fight is over, and with it whoever of the party had given up."""
    put_fight(db, None)
    for person in load_scene(db).people:
        if person.party and person.state.get("surrendered"):
            put_state(db, person.id, {k: v for k, v in person.state.items() if k != "surrendered"})


def set_condition(db, character_id: int, name: str, on: bool = True) -> None:
    """The GM's own hand: it lasts until the GM or a spell ends it."""
    if name not in CONDITIONS:
        raise ValueError(f"Unknown condition: {name}")
    row = db.execute(
        "SELECT data FROM table_state WHERE character_id=?", (character_id,)
    ).fetchone()
    state = read_sheet(row["data"]) if row else {}
    others = [c for c in state.get("conditions") or [] if c["name"] != name]
    with db:
        put_state(db, character_id, {
            **state, "conditions": [*others, {"name": name}] if on else others,
        })


def put_hit_points(db, character_id: int, hp: int, hp_max: int | None) -> None:
    """Part of a larger transaction. Someone who was deleted is skipped."""
    row = db.execute("SELECT data FROM characters WHERE id=?", (character_id,)).fetchone()
    if row is None:
        return
    data = read_sheet(row["data"])
    only_hp = "hp" in data and "hp_current" not in data
    data["hp" if only_hp else "hp_current"] = hp
    if _most_hit_points(data) is None and hp_max is not None:
        data["hp_max"] = hp_max
    db.execute(
        "UPDATE characters SET data=? WHERE id=?",
        (json.dumps(data, ensure_ascii=False), character_id),
    )


# Marks an item that somebody came by in the story.
FROM_STORY = "from_story"


def hand_over(db, character_id: int, name: str) -> None:
    """Somebody has a thing of the story from now on. Part of a larger transaction."""
    # The campaign may know the thing already, for example when it was given away before.
    known = db.execute("SELECT object_id FROM objects WHERE name=? COLLATE NOCASE AND object_type='item'", (name,)).fetchone()
    item = known["object_id"] if known else create_item(db, name, "Came to the party in the story.", commit=False)
    db.execute("INSERT INTO object_links (relation, from_object_id, to_object_id, properties) "
               "VALUES ('contains', ?, ?, ?)",
               (get_character_inventory_container(db, character_id),
                create_item_instance(db, item, overrides={FROM_STORY: True}),
                json.dumps({"quantity": 1, "attuned": False, "equipment_location": ""})))


def pass_on(db, giver: int, item_id: str, receiver: int, amount: int = 1) -> None:
    """So many of an item go from one person to another. Part of a larger transaction."""
    row = db.execute("SELECT properties, object_type FROM objects WHERE object_id=?", (item_id,)).fetchone()
    if row is None or not (amount := use_up(db, giver, item_id, amount, delete=False)):
        return  # the GM took it away while the turn waited
    if row["object_type"] != "item" and db.execute(
            "SELECT 1 FROM object_links WHERE relation='contains' AND to_object_id=?", (item_id,)).fetchone():
        # The giver keeps some of them, so these become a thing of their own.
        if of := archetype_id_for_instance(db, item_id):
            item_id = create_item_instance(db, of, overrides=read_sheet(row["properties"]))
        else:  # written by hand, so there is no catalog entry to make another one from
            copy = f"{ITEM_INSTANCE_PREFIX}{uuid.uuid4().hex}"
            db.execute("INSERT INTO objects (object_id, name, object_type, geography_kind, description, properties) "
                       "SELECT ?, name, object_type, geography_kind, description, properties FROM objects WHERE object_id=?", (copy, item_id))
            item_id = copy
    bag = get_character_inventory_container(db, receiver)
    if same := _same_stack(db, bag, item_id):
        db.execute("UPDATE object_links SET properties=? WHERE id=?",
                   (json.dumps({**same[1], "quantity": max(_whole(same[1].get("quantity", 1)) or 1, 1) + amount}, ensure_ascii=False), same[0]))
        _delete_orphan_item_instance(db, item_id)
        return
    db.execute("INSERT INTO object_links (relation, from_object_id, to_object_id, properties) "
               "VALUES ('contains', ?, ?, ?)",
               (bag, item_id, json.dumps({"quantity": amount, "attuned": False, "equipment_location": ""})))


def _same_stack(db, bag: str, item_id: str) -> tuple[int, dict] | None:
    """The link to just such a thing in this bag, with its properties. Nothing that is worn, no bag,
    and nothing without an entry in the catalog: two of those only look alike."""
    def kind(object_id: str):
        row = db.execute("SELECT name, description, properties, object_type FROM objects WHERE object_id=?", (object_id,)).fetchone()
        full = db.execute("SELECT 1 FROM object_links WHERE relation='contains' AND from_object_id=?", (object_id,)).fetchone()
        of = object_id if row["object_type"] == "item" else archetype_id_for_instance(db, object_id)
        single = full or of is None or row["object_type"] == "container"
        return None if single else (of, row["name"], row["description"], read_sheet(row["properties"]), row["object_type"])

    wanted = kind(item_id)
    for link in db.execute("SELECT id, to_object_id, properties FROM object_links "
                           "WHERE relation='contains' AND from_object_id=? ORDER BY id", (bag,)).fetchall():
        properties = read_sheet(link["properties"])
        if wanted and not (properties.get("attuned") or properties.get("equipment_location")) and kind(link["to_object_id"]) == wanted:
            return link["id"], properties
    return None


def use_up(db, character_id: int, item_id: str, amount: int = 1, delete: bool = True) -> int:
    """So many fewer of an item somebody carries, and how many there were to take. Part of a
    larger transaction."""
    open_nodes = [get_character_inventory_tree(db, character_id)]
    while open_nodes:
        node = open_nodes.pop()
        open_nodes.extend(node["children"])
        if not any(child["object_id"] == item_id for child in node["children"]):
            continue
        link = db.execute(
            "SELECT id, properties FROM object_links "
            "WHERE relation='contains' AND from_object_id=? AND to_object_id=? ORDER BY id",
            (node["object_id"], item_id),
        ).fetchone()
        properties = read_sheet(link["properties"])
        had = max(_whole(properties.get("quantity", 1)) or 1, 1)
        left = had - amount
        if left > 0:
            db.execute(
                "UPDATE object_links SET properties=? WHERE id=?",
                (json.dumps({**properties, "quantity": left}, ensure_ascii=False), link["id"]),
            )
        else:
            db.execute("DELETE FROM object_links WHERE id=?", (link["id"],))
            if delete:
                _delete_orphan_item_instance(db, item_id)
        return min(amount, had)
    return 0


def set_absent(db, character_id: int) -> None:
    with db:
        go_away(db, character_id)


# --- the scene ---------------------------------------------------------------


@dataclass
class Person:
    """``name`` is unique in a scene: a second Goblin is called "Goblin 2"."""

    id: int
    name: str
    role: str
    data: dict
    party: bool
    here: bool
    visible: bool
    player: bool = False
    # Travels with the party, but is a person of the story. A player may play them, too.
    companion: bool = False
    # Their secret role before they joined the party.
    was: str = ""
    hostile: bool = False
    # Blows have fallen between them and the party.
    fought: bool = False
    # The name on the sheet, and whether the players know this person by ``name``.
    sheet_name: str = ""
    seen: bool = False
    public: str = ""
    items: list = field(default_factory=list)
    skills: list = field(default_factory=list)
    # Where they wait when they are not on the scene, and whether out of sight.
    place: str = ""
    lurks: bool = False
    # Death saves and the like. Whoever has hit points is neither dying nor dead.
    state: dict = field(default_factory=dict)
    # What they can cast, with the spell's level.
    spells: dict[str, int] = field(default_factory=dict)

    @property
    def dead(self) -> bool:
        """At 0 hit points everybody lies unconscious. Only the party has to fear for its
        life then; the others die by a blow that means it."""
        return self.down and bool(self.state.get("dead"))

    @property
    def along(self) -> bool:
        """Carried or led by the party, which has them in its power: they go where it goes."""
        return bool(self.state.get("along")) and self.visible and not self.party and (
            self.down or bool(self.state.get("surrendered")))

    @property
    def hp(self) -> int | None:
        return hit_points(self.data)

    @property
    def hp_max(self) -> int | None:
        return _most_hit_points(self.data)

    @property
    def down(self) -> bool:
        return self.hp is not None and self.hp <= 0

    @property
    def open_data(self) -> dict:
        """The sheet as its player may see it.

        The GM wrote a companion's about somebody of the story. So it shows numbers, the
        spells they know, and of race and class only what the public text says already.
        """
        if not self.companion:
            return self.data
        shown = {
            key: value for key, value in self.data.items()
            if type(value) in (int, float) or isinstance(value, str) and (
                value.strip().isdigit() or key in ("class", "char_class", "race")
                and re.search(rf"(?<!\w){re.escape(value.strip())}(?!\w)", self.public, re.IGNORECASE))
        }
        return {**shown, "spells": ", ".join(self.spells)}

    @property
    def weapons(self) -> dict[str, dict]:
        """Weapons this person carries, by name."""
        found = {}
        for item in self.items:
            weapon = (item.get("properties") or {}).get("weapon")
            if isinstance(weapon, dict):
                found.setdefault(item["name"], weapon)
        return found


@dataclass
class Scene:
    location: str
    place: dict | None
    exits: list[str]
    people: list[Person]
    facts: dict[str, str]
    needs_roll: set[str]
    known: list[str]
    quests: list[dict]
    notes: list[dict]
    world: str
    world_public: str
    recap: str
    lines: list[dict]
    # Where the party has been so far.
    been: list[str]
    # The names of all places that the campaign records.
    places: list[str]
    # The last stories told at this place, with the one about coming here.
    told_here: list[str]
    # Every spell there is a name for, with its level.
    spell_names: dict[str, int] = field(default_factory=dict)
    # Who missed which fact here since the party came or rested, see ``_searched``.
    searched: set[tuple[int, str]] = field(default_factory=set)
    # Round, the ids in order, and the id of whose turn it is.
    fight: dict | None = None

    def by_name(self, name: str) -> Person | None:
        return next((p for p in self.people if p.name == name), None)

    def by_id(self, person_id: int) -> Person | None:
        return next((p for p in self.people if p.id == person_id), None)

    def use_names(self, ids: dict[str, int]) -> None:
        """Call people what a stored turn called them."""
        for name, person_id in ids.items():
            person, other = self.by_id(person_id), self.by_name(name)
            if person is None or person is other:
                continue
            if other is not None:
                other.name = person.name
            person.name = name

    @property
    def visible(self) -> list[Person]:
        return [p for p in self.people if p.visible]

    def just_described(self, person: Person) -> bool:
        """The last two stories here named this person, so they count as in reach.

        The story may keep somebody around whom the records left behind. Players
        go by the story, so it wins, even if it only says goodbye to someone.
        """
        if person.here and not person.visible:
            return False  # the GM keeps them hidden on purpose
        words = person.name.split()
        names = [person.name]
        first = words[0].casefold() if words else ""
        namesakes = sum(1 for p in self.people if p.name.casefold().split()[:1] == [first])
        if len(first) > 2 and first not in _TITLES and namesakes == 1:
            names.append(words[0])
        return any(
            re.search(rf"\b{re.escape(name)}\b", story)
            for name in names for story in self.told_here
        )


def _whole(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _most_hit_points(data: dict) -> int | None:
    most = _whole(data.get("hp_max"))
    return _whole(data.get("max_hp")) if most is None else most


def hit_points(data: dict) -> int | None:
    """Current hit points; a sheet that only knows the maximum counts as unhurt."""
    for key in ("hp_current", "hp"):
        value = _whole(data.get(key))
        if value is not None:
            return value
    return _most_hit_points(data)


def read_sheet(text) -> dict:
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _state_now(state: dict, hp: int | None) -> dict:
    """The GM may have healed somebody by hand, which ends their dying."""
    if hp is None or hp > 0:
        return {key: value for key, value in state.items() if key not in ("saves", "stable", "dead")}
    return state


def _fight_now(db, people: list[Person]) -> dict | None:
    """The fight, unless one side is gone. The GM may have changed that by hand."""
    row = db.execute("SELECT data FROM table_fight").fetchone()
    standing = [p for p in people if not p.down and not p.state.get("surrendered")]
    if (
        row is None or not any(p.party for p in standing)
        or not any(p.hostile and p.visible for p in standing)
    ):
        return None
    return read_sheet(row["data"]) or None


def _told_here(db) -> list[str]:
    stories = []
    for row in db.execute(
        "SELECT story, outcome FROM table_turns WHERE status='done' ORDER BY id DESC LIMIT 2"
    ):
        stories.append(row["story"])
        if json.loads(row["outcome"])["move_to"]:
            break
    return stories


def _searched(db, location: str) -> set[tuple[int, str]]:
    found = set()
    for row in db.execute(
        "SELECT outcome FROM table_turns WHERE status='done' ORDER BY id DESC LIMIT 40"
    ):
        outcome = json.loads(row["outcome"])
        if outcome["move_to"] or any(roll["kind"] == "rest" for roll in outcome.get("rolls", ())):
            break
        found |= {
            (roll["search"]["by"], fact) for roll in outcome.get("rolls", ())
            if roll.get("search") and not roll["success"] and roll["search"]["at"] == location
            for fact in roll["search"]["facts"]
        }
    return found


# Told of somebody who is alive, although they lie there.
_SPARED = re.compile(
    r"\b(?:unconscious|captives?|prisoners?|still (?:alive|breath\w+)|t(?:ie|ies|ied|ying)|bound|carr(?:y|ies|ied)|"
    r"drag\w*|shoulder)\b", re.IGNORECASE)


def _killed_before(db) -> set[int]:
    """Whom the party struck down before an update: at 0 hit points everybody else was dead
    then. Only whom the table took prisoner afterwards still lives. Newer turns say so
    themselves, and always hold "along"."""
    found = set()
    for row in db.execute(
        "SELECT outcome, story FROM table_turns WHERE status='done' AND outcome LIKE '%\"falls\"%' "
        "AND json_type(outcome, '$.along') IS NULL"
    ).fetchall():
        after = db.execute("SELECT MIN(id) FROM log WHERE message=?", (row["story"],)).fetchone()[0]
        lines = db.execute("SELECT message FROM log WHERE visibility='table' AND speaker != 'Dice' "
                           "AND id >= ?", (after or 0,)).fetchall()
        if not any(_SPARED.search(line[0]) for line in lines):
            found |= {r.get("damage_to") for r in json.loads(row["outcome"])["rolls"] if r.get("end") == "falls"}
    return found - {None}


def public_lines(db, *, after: int = 0, limit: int | None = None) -> list[dict]:
    """Story lines everybody at the table may read, oldest first.

    Whispers are stored as GM lines, so they never appear here. A story comes with
    ``actor``, who acted in it, and ``truth``, what the dice made of it. What did not count
    in an action is left out.
    """
    rows = db.execute(
        "SELECT id, speaker, message FROM log "
        "WHERE visibility='table' AND speaker NOT IN ('System', 'Dice') AND id > ? "
        "ORDER BY id DESC LIMIT ?",
        (after, -1 if limit is None else limit),
    ).fetchall()
    first = db.execute(
        "SELECT MIN(id) FROM log WHERE visibility='table' AND speaker NOT IN ('System', 'Dice', 'GM')"
    ).fetchone()[0]
    turns = {
        row["story"]: row for row in db.execute(
            "SELECT story, outcome, action, name FROM table_turns LEFT JOIN characters "
            "ON characters.id = actor_id WHERE status='done' AND story IN "
            "(SELECT message FROM log WHERE speaker='GM' AND id > ? ORDER BY id DESC LIMIT ?) "
            "ORDER BY table_turns.id", (after, -1 if limit is None else limit))
    }
    lines = []
    for line in map(dict, reversed(rows)):
        turn = turns.get(line["message"]) if line["speaker"] == "GM" else None
        if turn:
            outcome = json.loads(turn["outcome"])
            # Nobody in particular acts when somebody new arrives.
            line |= {"actor": "" if outcome.get("arrivals") else turn["name"] or "",
                     "truth": _truth(outcome)}
            does = outcome.get("does")
            if does is not None and lines and lines[-1]["message"] == turn["action"]:
                lines[-1]["message"] = does or "(acts)"
        elif line["speaker"] == "GM" and (first is None or line["id"] < first):
            line["actor"] = "the whole party"  # the opening
        lines.append(line)
    return lines


_ENDS = {
    "falls": "{} fell unconscious", "dies": "{} died", "wakes": "{} came to again",
    "surrenders": "{} surrendered", "": "{} was hurt but stayed up",
}
_CHANGES = {
    "joins": "{} joined the party", "leaves": "{} left the party",
    "declines": "{} did not join the party", "stays": "{} did not leave the party",
}


def _truth(outcome: dict) -> str:
    """In a few words what a story must not contradict: who fell, who did not, who moved."""
    if outcome.get("refusal"):  # from when a refused action was still told
        return "What was tried did not happen."
    ends = {}
    for roll in outcome["rolls"]:
        if roll.get("damage") or roll.get("end") in ("dies", "wakes", "surrenders"):
            if roll.get("end", "") in _ENDS:
                ends[roll["target"]] = _ENDS[roll.get("end", "")]
                if roll.get("end") == "falls" and "along" not in outcome:
                    ends[roll["target"]] = "{} fell"  # from when that could mean dead
    found = [words.format(name) for name, words in ends.items()]
    if item := outcome.get("item"):
        many = f" ({item['amount']})" if item.get("amount", 1) > 1 else ""
        found.append(f"{item['to']} has {item['name']}{many}" if item.get("to") else
                     f"{item['who']} {'has' if item['change'] == 'gets' else 'gave away'} {item['name']}")
    if change := outcome.get("party_change"):
        found.append(_CHANGES[change["change"]].format(change["person"]))
    if outcome["move_to"]:
        found.append(f"the party went to: {outcome['move_to']}")
    return "; ".join(found)


def _tell_apart(db, people: list[Person]) -> None:
    """Number namesakes. Whoever the players know keeps their name.

    A number must not hint at somebody the players have not seen, and must not
    move to another goblin in the middle of a fight.
    """
    labels = {
        row["character_id"]: row["label"]
        for row in db.execute(
            "SELECT character_id, label FROM table_labels JOIN characters "
            "ON characters.id = character_id AND characters.name = table_labels.name"
        )
    }
    taken = {label.casefold() for label in labels.values()}
    for person in sorted(people, key=lambda p: (not p.party, not p.visible, p.id)):
        person.seen = person.party or person.visible or person.id in labels
        person.name = labels.get(person.id) or free_name(person.sheet_name, taken)


# Things that can share a word with a place's name without being the place.
NOT_PLACES = ("character", "container", "item", "item_instance")


def find_place(db, text: str) -> dict | None:
    """The recorded place that a location means, never somebody named like it."""
    return _resolve_location_object(db, text, NOT_PLACES)


def _is_place(target: dict, relation: str) -> bool:
    """A place also contains people, bags and lost daggers. Those are no exits."""
    kind = (target["object_type"] or "").casefold()
    if kind in NOT_PLACES:
        return False
    # A route leads somewhere by its nature; what a place contains must say so.
    geography = (target["geography_kind"] or "").casefold()
    return relation != "contains" or kind in ("location", "room", "place") or (
        geography not in ("", "unspecified")
    )


def load_scene(db, played=None) -> Scene:
    """Everything a turn needs to know.

    ``played`` holds the ids of everybody with a player, because an ally may have
    one as well. Without it, the fight remembers who had.
    """
    location = world_value(db, "location", "")
    location = location.strip() if isinstance(location, str) else ""
    place = find_place(db, location)
    exits = []
    if place is not None:
        exits = sorted({
            row["target"]["name"]
            for row in get_navigation_exits(db, place["object_id"])
            if _is_place(row["target"], row["relation"])
        })
        place = {**place, "public": public_text(db, "place", place["object_id"])}
    present = {
        row["character_id"]: row
        for row in db.execute("SELECT * FROM table_scene")
    }
    states = {
        row["character_id"]: read_sheet(row["data"])
        for row in db.execute("SELECT * FROM table_state")
    }
    spell_names = catalog(db)
    were = dict(db.execute("SELECT character_id, old_role FROM table_companions").fetchall())
    homes = {row["character_id"]: row for row in db.execute("SELECT * FROM table_homes")}
    people = []
    killed = _killed_before(db)
    for row in db.execute(
        "SELECT id, name, data, campaign_role, object_id FROM characters ORDER BY id"
    ).fetchall():
        data = read_sheet(row["data"])
        if _is_design_scaffold(data):
            continue
        role = campaign_role_tokens(row["campaign_role"])
        party = role <= _PARTY_WORDS and bool(
            role & (PLAYERISH_ROLE_TOKENS | ALLYISH_ROLE_TOKENS)
        )
        if not party and row["id"] in killed:
            states[row["id"]] = {"dead": True, **states.get(row["id"], {})}
        places = character_recorded_places(db, row["object_id"])
        on_scene = present.get(row["id"])
        home = homes.get(row["id"])
        people.append(Person(
            id=row["id"],
            name=row["name"],
            sheet_name=row["name"],
            role=row["campaign_role"],
            data=data,
            party=party,
            here=party or on_scene is not None,
            visible=party or bool(on_scene and on_scene["visible"]),
            player=party and bool(role & PLAYERISH_ROLE_TOKENS),
            companion=party and not role & PLAYERISH_ROLE_TOKENS,
            was=were.get(row["id"], ""),
            hostile=not party and not states.get(row["id"], {}).get("surrendered") and (
                role_has_any(row["campaign_role"], HOSTILE_ROLE_TOKENS)
                and not states.get(row["id"], {}).get("calm")
                or bool(on_scene and on_scene["attacked"])
            ),
            fought=bool(on_scene and on_scene["attacked"]),
            public=public_text(db, "character", row["id"]),
            items=get_character_items(db, row["id"]),
            skills=[dict(skill) for skill in get_character_skills(db, row["id"])],
            state=_state_now(states.get(row["id"], {}), hit_points(data)),
            spells=known_spells(db, row["id"], data, spell_names),
            place=home["place"] if home else places[0]["name"] if places else "",
            lurks=bool(home and home["hidden"]),
        ))
    _tell_apart(db, people)
    fight = _fight_now(db, people)
    for person in people:
        person.player |= person.party and person.id in (
            (fight or {}).get("played", ()) if played is None else played)
    recap = db.execute("SELECT text FROM table_recap WHERE id=1").fetchone()
    world = world_value(db, "prompt", "")
    open_facts = db.execute(
        "SELECT id, text, needs_roll FROM table_facts WHERE revealed_turn IS NULL ORDER BY id"
    ).fetchall()
    return Scene(
        location=location,
        place=place,
        exits=exits,
        people=people,
        facts={f"F{row['id']}": row["text"] for row in open_facts},
        needs_roll={f"F{row['id']}" for row in open_facts if row["needs_roll"]},
        known=[
            row["text"] for row in db.execute(
                "SELECT text FROM table_facts WHERE revealed_turn IS NOT NULL "
                "ORDER BY revealed_turn DESC, id DESC LIMIT ?", (KNOWN_FACTS,)
            )
        ],
        quests=[
            {**dict(row), "public": public_text(db, "quest", row["id"])}
            for row in db.execute(
                "SELECT id, name, description, status FROM quests ORDER BY id"
            ).fetchall()
        ],
        notes=[
            {**dict(row), "public": public_text(db, "note", row["id"])}
            for row in db.execute("SELECT id, title, content FROM notes ORDER BY id").fetchall()
        ],
        world=world if isinstance(world, str) else "",
        world_public=public_text(db, "world", "prompt"),
        recap=recap["text"] if recap else "",
        lines=public_lines(db, limit=STORY_LINES),
        been=[row[0] for row in db.execute(
            "SELECT DISTINCT place FROM (SELECT json_extract(outcome, '$.at') AS place, status FROM table_turns "
            "UNION ALL SELECT json_extract(outcome, '$.move_to'), status FROM table_turns) "
            "WHERE status='done' AND place != ''")],
        places=[row["name"] for row in db.execute("SELECT name, object_type, geography_kind FROM objects")
                if _is_place(row, "contains")],
        told_here=_told_here(db),
        spell_names=spell_names,
        searched=_searched(db, location),
        fight=fight,
    )


# --- whispers ----------------------------------------------------------------


def whisper(db, seat_id: int, text: str) -> int:
    """A line for one seat. The story and the recap never see it."""
    with db:
        log_id = db.execute(
            "INSERT INTO log (timestamp, speaker, message, visibility) "
            "VALUES (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'GM', ?, 'gm')",
            (text,),
        ).lastrowid
        db.execute(
            "INSERT INTO table_whispers (log_id, seat_id) VALUES (?, ?)",
            (log_id, seat_id),
        )
    return log_id


def lines_for_seat(db, seat_id: int, *, after: int = 0) -> list[dict]:
    """Everything one player may read: the shared log and their own whispers."""
    rows = db.execute(
        "SELECT log.id, log.speaker, log.message, "
        "       table_whispers.seat_id IS NOT NULL AS whisper "
        "FROM log LEFT JOIN table_whispers ON table_whispers.log_id = log.id "
        "WHERE log.id > ? AND log.speaker != 'System' "
        "  AND (log.visibility='table' OR table_whispers.seat_id = ?) "
        "ORDER BY log.id",
        (after, seat_id),
    ).fetchall()
    return [{**dict(row), "whisper": bool(row["whisper"])} for row in rows]


# --- snapshots ---------------------------------------------------------------


def _fingerprint(db) -> dict[str, str]:
    """One hash per table, to see what changed since a turn."""
    names = [
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        if row[0] not in _NOT_COMPARED
    ]
    result = {}
    for name in names:
        digest = hashlib.sha256()
        quoted = '"' + name.replace('"', '""') + '"'
        for row in sorted(repr(tuple(row)) for row in db.execute(f"SELECT * FROM {quoted}")):
            digest.update(row.encode())
        result[name] = digest.hexdigest()
    return result


def _different(before: dict, now: dict) -> set[str]:
    # A table that an update has just added counts as empty before.
    empty = hashlib.sha256().hexdigest()
    return {
        name for name in before.keys() | now.keys()
        if before.get(name, empty) != now.get(name, empty)
    }


class Snapshots:
    """A copy of the campaign before each turn, next to the campaign file."""

    def __init__(self, db, db_path):
        self.db = db
        self.db_path = Path(db_path).resolve()
        self.directory = self.db_path.parent / "turns" / self.db_path.stem

    def _path(self, turn_id: int) -> Path:
        return self.directory / f"turn-{turn_id}.db"

    def take(self, turn_id: int) -> None:
        # Going back to an older backup leaves copies of turns that never happened.
        for later in self.turn_ids():
            if later >= turn_id:
                self.drop(later)
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(turn_id)
        temporary = path.with_suffix(".tmp")
        temporary.unlink(missing_ok=True)
        copy = sqlite3.connect(temporary)
        try:
            self.db.backup(copy)
        finally:
            copy.close()
        temporary.replace(path)
        for old in self.turn_ids()[:-SNAPSHOTS_KEPT]:
            self.drop(old)

    def begin(self, turn_id: int) -> None:
        """What the turn changed before its story is not somebody's edit."""
        self._path(turn_id).with_suffix(".json").write_text(
            json.dumps({"before": self.fingerprint()}), encoding="utf-8")

    def turn_ids(self) -> list[int]:
        return sorted(
            int(path.stem.removeprefix("turn-"))
            for path in self.directory.glob("turn-*.db")
        )

    def drop(self, turn_id: int) -> None:
        self._path(turn_id).unlink(missing_ok=True)
        self._path(turn_id).with_suffix(".json").unlink(missing_ok=True)

    def edited_meanwhile(self, turn_id: int) -> list[str]:
        """Tables somebody else changed between the copy and the saving of the turn."""
        if not self.exists(turn_id):
            return []  # nothing to undo to either
        before = (self._marks(turn_id) or {}).get("before")
        if before is None:
            copy = sqlite3.connect(self._path(turn_id).as_uri() + "?mode=ro", uri=True)
            try:
                before = _fingerprint(copy)
            finally:
                copy.close()
        return sorted(_different(before, _fingerprint(self.db)) - {"table_turns"})

    def fingerprint(self) -> dict[str, str]:
        return _fingerprint(self.db)

    def mark_done(self, turn_id: int, edited: list[str], after: dict[str, str]) -> None:
        if self.exists(turn_id):
            self._path(turn_id).with_suffix(".json").write_text(
                json.dumps({"edited": edited, "after": after}), encoding="utf-8"
            )

    def changed_since(self, turn_id: int) -> list[str] | None:
        """Tables edited since the copy, not by the turn; None when that is unknown."""
        marks = self._marks(turn_id)
        if marks is None or "after" not in marks:
            return None
        return sorted(
            set(marks["edited"]) | _different(marks["after"], _fingerprint(self.db))
        )

    def _marks(self, turn_id: int) -> dict | None:
        try:
            return json.loads(
                self._path(turn_id).with_suffix(".json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return None

    def exists(self, turn_id: int) -> bool:
        return self._path(turn_id).is_file()

    def restore(self, turn_id: int) -> None:
        restore_campaign_from_backup(self.db, self.db_path, self._path(turn_id))
        # The copy may come from before an update of the app.
        migrate(self.db)
        ensure_tables(self.db)
        self.drop(turn_id)
