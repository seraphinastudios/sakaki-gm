"""What the Game Master page can see and change.

``register`` adds the addresses. Changes run on the campaign's thread, through
``table.call``; the page itself is read from a copy and never waits. Without ``secrets=1`` the state is built from public
texts only, so a page that hides nothing still gives nothing away.
"""

from __future__ import annotations

import json
import re
import uuid
from types import SimpleNamespace

from sakaki_gm.character_db import create_character, delete_character, get_character
from sakaki_gm.character_db import update_character
from sakaki_gm.checks import ABILITY_NAMES, ability_modifier, parse_armor_ac
from sakaki_gm.item_db import create_item, get_items, set_character_items
from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.quest_db import delete_quest, get_quest_characters, save_quest
from sakaki_gm.rules_5e_equipment import DEFAULT_5E_EQUIPMENT
from sakaki_gm.skill_db import get_skills, set_character_skills
from sakaki_gm.table import rules, store
from sakaki_gm.table.server import Refused
from sakaki_gm.table.state import part

LOG_LINES = 100
SHORT, LONG = 80, 8000
MOST_HP = 9999
# Things that can share a word with a place's name without being the place.
_NOT_PLACES = ("character", "container", "item", "item_instance")

# --- classes -------------------------------------------------------------------

# The standard array with +1 on the first and +2 on the fourth value.
_SCORES = (16, 14, 14, 13, 10, 8)
_EQUIPMENT = {entry["name"]: entry["properties"] for entry in DEFAULT_5E_EQUIPMENT}
WEAPONS = sorted(name for name, block in _EQUIPMENT.items() if "weapon" in block)


def _kit(die, abilities, skills, weapons, armor="", *, shield=False, expert=()):
    return {
        "die": die, "abilities": abilities.split(), "skills": skills, "weapons": weapons,
        "armor": armor, "shield": shield, "expert": expert,
    }


CLASSES = {
    "Artificer": _kit(8, "int con dex wis cha str", ["Arcana", "Investigation", "Perception",
                      "History"], ["Light Crossbow", "Mace"], "Scale Mail", shield=True),
    "Barbarian": _kit(12, "str con dex wis cha int", ["Athletics", "Perception", "Survival",
                      "Intimidation"], ["Greataxe", "Handaxe"]),
    "Bard": _kit(8, "cha dex con wis int str", ["Performance", "Persuasion", "Deception",
                 "Insight", "Perception"], ["Rapier", "Dagger"], "Leather Armor",
                 expert=(3, ("Performance", "Persuasion"))),
    "Cleric": _kit(8, "wis con str dex cha int", ["Religion", "Insight", "Medicine",
                   "Persuasion"], ["Mace", "Light Crossbow"], "Scale Mail", shield=True),
    "Druid": _kit(8, "wis con dex int str cha", ["Nature", "Perception", "Survival",
                  "Animal Handling"], ["Scimitar", "Quarterstaff"], "Leather Armor", shield=True),
    "Fighter": _kit(10, "str con dex wis cha int", ["Athletics", "Perception", "Intimidation",
                    "Survival"], ["Longsword", "Light Crossbow"], "Chain Mail", shield=True),
    "Monk": _kit(8, "dex wis con str int cha", ["Acrobatics", "Stealth", "Insight", "Religion"],
                 ["Shortsword", "Dart"]),
    "Paladin": _kit(10, "str cha con wis dex int", ["Athletics", "Persuasion", "Religion",
                    "Insight"], ["Longsword", "Javelin"], "Chain Mail", shield=True),
    "Ranger": _kit(10, "dex wis con str int cha", ["Survival", "Perception", "Stealth", "Nature",
                   "Animal Handling"], ["Longbow", "Shortsword"], "Leather Armor"),
    "Rogue": _kit(8, "dex con wis cha int str", ["Stealth", "Sleight of Hand", "Acrobatics",
                  "Perception", "Investigation", "Deception"],
                  ["Shortsword", "Dagger", "Shortbow"], "Leather Armor",
                  expert=(1, ("Stealth", "Sleight of Hand"))),
    "Sorcerer": _kit(6, "cha con dex wis int str", ["Arcana", "Persuasion", "Deception",
                     "Insight"], ["Light Crossbow", "Dagger"]),
    "Warlock": _kit(8, "cha con dex wis int str", ["Arcana", "Deception", "Intimidation",
                    "Investigation"], ["Light Crossbow", "Dagger"], "Leather Armor"),
    "Wizard": _kit(6, "int con dex wis cha str", ["Arcana", "Investigation", "History",
                   "Insight"], ["Dagger", "Quarterstaff"]),
}

# Our own simple stat blocks: armor class, hit points, abilities (str dex con int wis cha).
PRESETS = {
    "bystander": ("Ordinary person", 10, 4, (10, 10, 10, 10, 10, 10), 2, "Club"),
    "sneak": ("Weak and quick", 13, 7, (8, 14, 10, 10, 8, 8), 2, "Shortsword"),
    "guard": ("Trained guard", 16, 11, (13, 12, 12, 10, 11, 10), 2, "Spear"),
    "archer": ("Archer", 13, 11, (11, 14, 12, 10, 11, 10), 2, "Shortbow"),
    "beast": ("Wild beast", 13, 11, (12, 15, 12, 3, 12, 6), 2, "Bite"),
    "brute": ("Big brute", 12, 30, (18, 9, 16, 7, 8, 8), 2, "Greatclub"),
    "leader": ("Dangerous leader", 16, 58, (16, 13, 15, 12, 13, 15), 3, "Longsword"),
}
_BITE = {"tags": ["weapon"], "weapon": {
    "category": "natural", "damage": "1d6 piercing", "properties": ["finesse"], "range": "melee"}}


def class_sheet(class_name: str, level: int, scores: dict | None = None) -> dict:
    """Abilities, hit points and armor class for a class at level 1 to 5."""
    kit = CLASSES[class_name]
    if scores is None:
        scores = dict(zip(kit["abilities"], _SCORES))
        if level >= 4:
            scores[kit["abilities"][0]] += 2
    con, dex, wis = (ability_modifier(scores[key]) for key in ("con", "dex", "wis"))
    die = kit["die"]
    hp = max(1, die + con) + (level - 1) * max(1, die // 2 + 1 + con)
    if kit["armor"]:
        ac = parse_armor_ac(_EQUIPMENT[kit["armor"]]["armor"]["ac"], dex)["ac"]
    else:
        ac = 10 + dex + {"Barbarian": con, "Monk": wis}.get(class_name, 0)
    return {
        **scores, "class": class_name, "level": level,
        "proficiency_bonus": 3 if level >= 5 else 2,
        "hp_current": hp, "hp_max": hp, "ac": ac + (2 if kit["shield"] else 0), "speed": 30,
    }


# --- reading a request -----------------------------------------------------------


def _text(data: dict, key: str, most: int = SHORT, *, needed: str = "") -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise Refused(f'"{key}" must be a text.')
    value = " ".join(value.split()) if most <= SHORT else value.strip()
    if needed and not value:
        raise Refused(needed)
    if len(value) > most:
        raise Refused(f"Please keep it under {most} characters.")
    return value


def _number(data: dict, key: str, low: int, high: int, default=None) -> int | None:
    value = data.get(key)
    if value is None:
        if default is None:
            raise Refused(f'"{key}" is missing.')
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Refused(f'"{key}" must be a whole number from {low} to {high}.')
    return value


def _flag(data: dict, key: str, default: bool = False) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise Refused(f'"{key}" must be true or false.')
    return value


def _names(data: dict, key: str) -> list[str] | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        raise Refused(f'"{key}" must be a list of names.')
    return list(dict.fromkeys(value))


def _scores(data: dict) -> dict | None:
    value = data.get("abilities")
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != set(ABILITY_NAMES):
        raise Refused("Give all six abilities, or none.")
    return {key: _number(value, key, 1, 30) for key in ABILITY_NAMES}


def _id(data: dict, key: str = "id") -> int:
    return _number(data, key, 1, 2**53)


def _person(db, person_id: int) -> store.Person:
    person = store.load_scene(db).by_id(person_id)
    if person is None:
        raise Refused("There is no such person.", status=404)
    return person


def _must_exist(db, table: str, row_id: int) -> None:
    if db.execute(f"SELECT 1 FROM {table} WHERE id=?", (row_id,)).fetchone() is None:
        raise Refused("That is gone already.", status=404)


# --- the state ---------------------------------------------------------------------


def _line(row) -> dict:
    kind = {"Dice": "dice", "GM": "story"}.get(row["speaker"], "action")
    return {"id": row["id"], "kind": kind, "who": row["speaker"], "text": row["message"]}


def _is_place(place: dict | None) -> bool:
    return place is not None and place["object_type"] not in _NOT_PLACES


def _public_state(db, scene: store.Scene) -> dict:
    """Built from what the players may know. Never add a sheet's texts or a role here."""
    combat = part("combat")
    fight = combat.for_state(SimpleNamespace(db=db)) if combat else {}
    effects = fight.get("effects", {})

    def person(p: store.Person) -> dict:
        shown = {
            "id": p.id, "name": p.name, "text": p.public, "effects": effects.get(p.id, []),
            "condition": rules.condition(p.hp, p.hp_max),
        }
        if p.player:
            shown |= {
                "class": str(p.data.get("class") or ""), "level": p.data.get("level"),
                "race": str(p.data.get("race") or ""),
                "hp": p.hp, "hp_max": p.hp_max, "ac": rules.armor_class(p),
            }
        return {**shown, "player": p.player}

    log = db.execute(
        "SELECT id, speaker, message FROM log WHERE visibility='table' "
        "AND speaker != 'System' ORDER BY id DESC LIMIT ?", (LOG_LINES,)
    ).fetchall()
    last = db.execute(
        "SELECT id, story, model, machine FROM table_turns WHERE status='done' "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()
    pending = db.execute(
        "SELECT id, action FROM table_turns WHERE status='pending' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return {
        "location": scene.location,
        "exits": scene.exits,
        "place_text": (scene.place or {}).get("public", ""),
        "world_text": scene.world_public,
        "party": [person(p) for p in scene.people if p.party],
        "here": [person(p) for p in scene.visible if not p.party],
        "quests": [{"name": q["name"], "text": q["public"]} for q in scene.quests if q["public"]],
        "handouts": [{"title": n["title"], "text": n["public"]}
                     for n in scene.notes if n["public"]],
        "known": scene.known,
        "log": [_line(row) for row in reversed(log)],
        "turn": dict(last) if last else None,
        "pending": dict(pending) if pending else None,
    }


def _secret_state(db, scene: store.Scene) -> dict:
    def person(p: store.Person) -> dict:
        return {
            "id": p.id, "name": p.name, "sheet_name": p.sheet_name, "role": p.role,
            "party": p.party, "player": p.player, "enemy": p.hostile,
            "where": "party" if p.party else "visible" if p.visible
                     else "hidden" if p.here else "away",
            "place": p.place, "text": p.public,
            "class": str(p.data.get("class") or ""), "level": p.data.get("level"),
            "hp": p.hp, "hp_max": p.hp_max, "ac": rules.armor_class(p),
            "abilities": {key: p.data.get(key) for key in ABILITY_NAMES},
            "skills": [s["name"] for s in p.skills if s["proficient"]],
            "items": [item["name"] for item in p.items],
            "notes": _as_text(p.data.get("notes")),
        }

    turn = db.execute("SELECT * FROM table_turns ORDER BY id DESC LIMIT 1").fetchone()
    outcome = json.loads(turn["outcome"]) if turn else {}
    marks = ", ".join("?" for _ in _NOT_PLACES)
    return {
        "people": [person(p) for p in scene.people],
        "facts": [
            {"id": row["id"], "text": row["text"], "needs_roll": bool(row["needs_roll"]),
             "revealed": row["revealed_turn"] is not None}
            for row in db.execute("SELECT * FROM table_facts ORDER BY id")
        ],
        "notes": [{"id": n["id"], "title": n["title"], "content": n["content"],
                   "text": n["public"]} for n in scene.notes],
        "quests": [{"id": q["id"], "name": q["name"], "description": q["description"],
                    "status": q["status"], "text": q["public"]} for q in scene.quests],
        "world": {"prompt": scene.world, "text": scene.world_public},
        "place": {"id": scene.place["object_id"], "name": scene.place["name"],
                  "description": scene.place["description"]} if _is_place(scene.place) else None,
        "places": [
            {"id": row["object_id"], "name": row["name"]}
            for row in db.execute(
                f"SELECT object_id, name FROM objects WHERE object_type NOT IN ({marks}) "
                "ORDER BY name COLLATE NOCASE", _NOT_PLACES)
        ],
        "recap": scene.recap,
        "whispers": [
            dict(row) for row in db.execute(
                "SELECT log.id, seat_id AS seat, message AS text FROM table_whispers "
                "JOIN log ON log.id = log_id ORDER BY log.id DESC LIMIT 20")
        ],
        "verdict": {
            "turn": turn["id"], "action": turn["action"],
            "verdict": json.loads(turn["verdict"]), "outcome": outcome,
            "dice": [rules.dice_line(roll) for roll in outcome["rolls"]],
        } if turn else None,
    }


def _as_text(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False) if value else ""


def read_state(table, secrets: bool) -> dict:
    now = table.now()  # first, so that nothing between it and the campaign is missed

    def read(db):
        scene = store.load_scene(db)
        state = {**_public_state(db, scene), **now, "secrets": secrets}
        # Undo only ever goes back to before the last turn.
        state["can_undo"] = bool(
            state["turn"] and not state["pending"]
            and store.Snapshots(db, table.campaign).exists(state["turn"]["id"]))
        if secrets:
            state["secret"] = {**_secret_state(db, scene), "trouble": table.trouble}
        return state

    return table.read(read)


# --- changes: play -------------------------------------------------------------------
# Each takes the database and the request's data. ``db`` belongs to the table's thread.


def _change_sheet(db, person_id: int, change) -> None:
    row = db.execute("SELECT data FROM characters WHERE id=?", (person_id,)).fetchone()
    data = store.read_sheet(row["data"])
    change(data)
    with db:
        db.execute("UPDATE characters SET data=? WHERE id=?",
                   (json.dumps(data, ensure_ascii=False), person_id))


def _put_hp(data: dict, hp: int) -> None:
    only_hp = "hp" in data and "hp_current" not in data
    data["hp" if only_hp else "hp_current"] = hp


def set_hp(db, data):
    """``hp`` sets, ``change`` adds. Neither answer tells what the number was."""
    person = _person(db, _id(data, "character"))
    if "change" in data:
        change = _number(data, "change", -MOST_HP, MOST_HP)
        if person.hp is None:
            raise Refused("There are no hit points on this sheet yet.")
        hp = person.hp + change
    else:
        hp = _number(data, "hp", 0, MOST_HP)
    most = person.hp_max
    hp = max(0, hp if most is None else min(hp, most))
    _change_sheet(db, person.id, lambda sheet: _put_hp(sheet, hp))


def set_location(db, data):
    """The party moves on. Whoever does not come along stays behind, as in a turn."""
    place = _text(data, "place", needed="Where does the party go?")
    along = _flag(data, "together")
    with db:
        db.execute("INSERT OR REPLACE INTO world (key, value) VALUES ('location', ?)", (place,))
        if not along:
            store.release_labels(db)
            db.execute("DELETE FROM table_scene")


def set_scene(db, data):
    person = _person(db, _id(data, "character"))
    where = data.get("where")
    if where not in ("visible", "hidden", "away"):
        raise Refused('"where" must be visible, hidden or away.')
    if person.party:
        raise Refused("The party is always here.")
    if where == "away":
        store.set_absent(db, person.id)
    else:
        store.set_present(db, person.id, visible=where == "visible")


def edit_story(db, data):
    text = _text(data, "text", LONG, needed="The story cannot be empty.")
    turn = db.execute("SELECT * FROM table_turns ORDER BY id DESC LIMIT 1").fetchone()
    if turn is None:
        raise Refused("There is no story yet.")
    if turn["status"] == "pending":
        raise Refused("Finish or drop the waiting turn first.")
    if turn["id"] != _id(data, "turn"):
        raise Refused("The story went on meanwhile. Look at it again first.", status=409)
    line = db.execute(
        "SELECT id FROM log WHERE speaker='GM' AND visibility='table' AND message=? "
        "ORDER BY id DESC LIMIT 1", (turn["story"],)
    ).fetchone()
    with db:
        db.execute("UPDATE table_turns SET story=? WHERE id=?", (text, turn["id"]))
        if line:
            db.execute("UPDATE log SET message=? WHERE id=?", (text, line["id"]))


# --- changes: texts and secrets --------------------------------------------------------


def set_public(db, data):
    kind, ref = data.get("kind"), data.get("ref")
    text = _text(data, "text", LONG)
    if kind == "world":
        ref = "prompt"
    elif kind == "place":
        if ref is None:
            ref = _place_here(db)
        elif not isinstance(ref, str) or not _is_place(db.execute(
            "SELECT object_type FROM objects WHERE object_id=?", (ref,)
        ).fetchone()):
            raise Refused("There is no such place.", status=404)
    elif kind in ("character", "quest", "note"):
        ref = _id(data, "ref")
        _must_exist(db, {"character": "characters", "quest": "quests", "note": "notes"}[kind], ref)
    else:
        raise Refused("That cannot have a public text.")
    store.set_public_text(db, kind, ref, text)


def _place_here(db) -> str:
    """The current place as an object, made now if nobody recorded it."""
    scene = store.load_scene(db)
    if _is_place(scene.place):
        return scene.place["object_id"]
    if not scene.location:
        raise Refused("Say where the party is first.")
    return create_object(db, f"place:{uuid.uuid4().hex}", scene.location, "location")


def save_place(db, data):
    """A new place, or new notes for one. ``exit`` links a new one with where they are."""
    description = _text(data, "description", LONG)
    text = _text(data, "text", LONG)
    ref = data.get("id")
    if ref is None:
        name = _text(data, "name", needed="Give the place a name.")
        here = _place_here(db) if _flag(data, "exit") else None
        ref = create_object(db, f"place:{uuid.uuid4().hex}", name, "location", description)
        if here:
            create_object_link(db, "route", here, ref)
    else:
        row = db.execute(
            "SELECT object_type FROM objects WHERE object_id=?", (str(ref),)
        ).fetchone()
        if not _is_place(row):
            raise Refused("There is no such place.", status=404)
        with db:
            db.execute("UPDATE objects SET description=? WHERE object_id=?", (description, ref))
    store.set_public_text(db, "place", ref, text)
    return {"id": ref}


def save_fact(db, data):
    text = _text(data, "text", store.MAX_FACT, needed="A fact needs text.")
    needs_roll = _flag(data, "needs_roll")
    if data.get("id") is None:
        return {"id": store.add_fact(db, text, needs_roll=needs_roll)}
    fact = _id(data)
    _must_exist(db, "table_facts", fact)
    with db:
        db.execute("UPDATE table_facts SET text=?, needs_roll=? WHERE id=?",
                   (text, int(needs_roll), fact))
        if "revealed" in data:
            turn = db.execute("SELECT COALESCE(MAX(id), 0) FROM table_turns").fetchone()[0]
            if _flag(data, "revealed"):
                db.execute("UPDATE table_facts SET revealed_turn=COALESCE(revealed_turn, ?) "
                           "WHERE id=?", (turn, fact))
            else:
                db.execute("UPDATE table_facts SET revealed_turn=NULL WHERE id=?", (fact,))
    return {"id": fact}


def remove_fact(db, data):
    with db:
        db.execute("DELETE FROM table_facts WHERE id=?", (_id(data),))


def save_note(db, data):
    title = _text(data, "title", needed="Give the note a title.")
    content, text = _text(data, "content", LONG), _text(data, "text", LONG)
    with db:
        if data.get("id") is None:
            note = db.execute(
                "INSERT INTO notes (title, content) VALUES (?, ?)", (title, content)).lastrowid
        else:
            note = _id(data)
            _must_exist(db, "notes", note)
            db.execute("UPDATE notes SET title=?, content=? WHERE id=?", (title, content, note))
    store.set_public_text(db, "note", note, text)
    return {"id": note}


def remove_note(db, data):
    note = _id(data)
    # The number may be used again, and the old public text must not come with it.
    store.set_public_text(db, "note", note, "")
    with db:
        db.execute("DELETE FROM notes WHERE id=?", (note,))


def save_a_quest(db, data):
    name = _text(data, "name", needed="Give the quest a name.")
    description, text = _text(data, "description", LONG), _text(data, "text", LONG)
    status = _text(data, "status") or "active"
    quest, people = None, []
    if data.get("id") is not None:
        quest = _id(data)
        _must_exist(db, "quests", quest)
        people = [row["id"] for row in get_quest_characters(db, quest)]
    quest = save_quest(db, quest, name, description, people, status)
    store.set_public_text(db, "quest", quest, text)
    return {"id": quest}


def remove_quest(db, data):
    quest = _id(data)
    store.set_public_text(db, "quest", quest, "")
    delete_quest(db, quest)


def save_world(db, data):
    prompt, text = _text(data, "prompt", LONG), _text(data, "text", LONG)
    with db:
        db.execute("INSERT OR REPLACE INTO world (key, value) VALUES ('prompt', ?)", (prompt,))
    store.set_public_text(db, "world", "prompt", text)


# --- changes: people ----------------------------------------------------------------------


def _weapon_items(db, names) -> list[tuple]:
    """Plain catalog weapons.

    Catalog names are unique. When the campaign has its own Dagger, perhaps a
    cursed one, this one is called "Dagger (plain)".
    """
    catalog = {item["name"].casefold(): item for item in get_items(db)}
    found = []
    for name in names:
        block = _BITE if name == "Bite" else _EQUIPMENT[name]
        for free in (name, f"{name} (plain)", f"{name} ({uuid.uuid4().hex[:6]})"):
            item = catalog.get(free.casefold())
            if item is None or item["properties"] == block:
                break
        found.append((item["id"] if item else create_item(db, free, properties=block),
                      1, False, ""))
    return found


def _make(db, name, sheet, role, *, skills=(), expert=(), weapons=(), text="") -> int:
    """All of a person, or nothing."""
    items = _weapon_items(db, weapons)
    person_id = create_character(db, name, sheet, role)
    try:
        set_character_skills(db, person_id, [
            (row["id"], True, row["name"] in expert)
            for row in get_skills(db) if row["name"] in skills
        ])
        set_character_items(db, person_id, items)
        store.set_public_text(db, "character", person_id, text)
    except Exception:
        delete_character(db, person_id)
        raise
    return person_id


def _known_weapons(names: list[str] | None, default) -> list[str]:
    if names is None:
        return list(default)
    if not set(names) <= {*WEAPONS, "Bite"}:
        raise Refused("One of these weapons is unknown.")
    return names


def add_player(db, data):
    """A character for a player. Whatever the form leaves out follows the class."""
    name = _text(data, "name", needed="Give the character a name.")
    class_name = data.get("class")
    if class_name not in CLASSES:
        raise Refused("Choose one of the classes.")
    level = _number(data, "level", 1, 5, 1)
    if any(p.sheet_name.casefold() == name.casefold() for p in store.load_scene(db).people):
        raise Refused("Somebody already has this name.")
    kit = CLASSES[class_name]
    sheet = class_sheet(class_name, level, _scores(data))
    hp = _number(data, "hp", 1, MOST_HP, sheet["hp_max"])
    sheet |= {
        "name": name, "race": _text(data, "race"), "notes": _text(data, "notes", LONG),
        "hp_current": hp, "hp_max": hp, "ac": _number(data, "ac", 1, 40, sheet["ac"]),
    }
    skills = _names(data, "skills")
    skills = kit["skills"] if skills is None else skills
    from_level, expert = kit["expert"] or (99, ())
    return {"id": _make(
        db, name, sheet, "player", skills=skills, expert=expert if level >= from_level else (),
        weapons=_known_weapons(_names(data, "weapons"), kit["weapons"]),
        text=_text(data, "text", LONG),
    )}


def _role(data: dict) -> str:
    role = _text(data, "role") or "npc"
    if set(re.findall(r"[a-z]+", role.casefold())) & {"player", "pc", "protagonist", "party"}:
        raise Refused("Use the form for players' characters.")
    return role


def add_people(db, data):
    """People and enemies from a simple stat block, several at once if needed."""
    name = _text(data, "name", needed="Give them a name.")
    role = _role(data)
    preset = data.get("preset", "bystander")
    if preset not in PRESETS:
        raise Refused("Choose one of the stat blocks.")
    where = data.get("where", "hidden")
    if where not in ("visible", "hidden", "away"):
        raise Refused('"where" must be visible, hidden or away.')
    _label, ac, hp, abilities, proficiency, weapon = PRESETS[preset]
    hp = _number(data, "hp", 1, MOST_HP, hp)
    sheet = {
        **dict(zip(ABILITY_NAMES, abilities)), **(_scores(data) or {}), "name": name,
        "proficiency_bonus": proficiency, "hp_current": hp, "hp_max": hp,
        "ac": _number(data, "ac", 1, 40, ac), "notes": _text(data, "notes", LONG),
    }
    weapons = _known_weapons(_names(data, "weapons"), [weapon])
    text = _text(data, "text", LONG)
    ids = []
    for _ in range(_number(data, "count", 1, 8, 1)):
        ids.append(_make(db, name, sheet, role, weapons=weapons, text=text))
        if where != "away" and not _person(db, ids[-1]).party:
            store.set_present(db, ids[-1], visible=where == "visible")
    return {"ids": ids}


def edit_person(db, data):
    """Change what the form names and leave the rest of the sheet as it is."""
    person = _person(db, _id(data))
    sheet = get_character(db, person.id)
    for key in ("id", "campaign_role", "object_id"):
        sheet.pop(key, None)
    name = _text(data, "name", needed="Give them a name.") if "name" in data else person.sheet_name
    role = None
    if "role" in data and data["role"] != person.role:
        if person.player:
            raise Refused("A player's character stays a player's character.")
        role = _role(data)
    if "ac" in data:
        sheet["ac"] = _number(data, "ac", 1, 40)
    if "hp_max" in data:
        most = _number(data, "hp_max", 1, MOST_HP)
        now = person.hp
        sheet["max_hp" if "max_hp" in sheet and "hp_max" not in sheet else "hp_max"] = most
        _put_hp(sheet, most if now is None else min(now, most))
    if "level" in data:
        sheet["level"] = _number(data, "level", 1, 20)
    if data.get("abilities") is not None:
        sheet |= _scores(data)
    if "notes" in data:
        notes = _text(data, "notes", LONG)
        # Older sheets keep a list here. Saving it unread must not turn it into text.
        if notes != _as_text(sheet.get("notes")).strip():
            sheet["notes"] = notes
    text = _text(data, "text", LONG) if "text" in data else None
    sheet["name"] = name
    update_character(db, person.id, name, sheet, role)
    if text is not None:
        store.set_public_text(db, "character", person.id, text)


def remove_person(db, data):
    person = _person(db, _id(data))
    if db.execute("SELECT 1 FROM table_turns WHERE status='pending'").fetchone():
        raise Refused("Finish or drop the waiting turn first.")
    store.set_public_text(db, "character", person.id, "")
    delete_character(db, person.id)


# --- addresses ----------------------------------------------------------------------------


def _seen_by_players(db) -> str:
    """Everything a player's page may show, to tell whether a change concerns them."""
    scene = store.load_scene(db)
    sheets = [(p.id, p.data, p.items, p.skills) for p in scene.people if p.party]
    return json.dumps([_public_state(db, scene), sheets], sort_keys=True, default=str)


def register(app) -> None:
    def state(request):
        return read_state(request.table, request.query.get("secrets") == "1")

    def options(request):
        skills = request.table.read(lambda db: [row["name"] for row in get_skills(db)])
        return {
            "classes": {
                name: {"skills": kit["skills"], "weapons": kit["weapons"], "levels": [
                    class_sheet(name, level) for level in range(1, 6)]}
                for name, kit in CLASSES.items()
            },
            "presets": [{"id": key, "label": block[0], "ac": block[1], "hp": block[2]}
                        for key, block in PRESETS.items()],
            "weapons": WEAPONS,
            "skills": skills,
        }

    def change(work):
        def handler(request):
            def run(engine):
                before = _seen_by_players(engine.db)
                try:
                    result = work(engine.db, request.data)
                except Refused:
                    raise
                except ValueError as exc:
                    raise Refused(str(exc)) from exc
                # Players are not even told that something changed behind the screen.
                return result, "all" if _seen_by_players(engine.db) != before else "gm"

            result, to = request.table.call(run)
            request.table.publish("changed", {}, to=to)
            return result or {}
        return handler

    def whisper(request):
        seat = _id(request.data, "seat")
        if request.table.seats.get(seat) is None:
            raise Refused("There is no such player.", status=404)
        text = _text(request.data, "text", 2000, needed="Write something first.")
        request.table.call(lambda engine: store.whisper(engine.db, seat, text))
        request.table.publish("whisper", {"text": text}, to=seat)
        request.table.publish("changed", {}, to="gm")
        return {}

    app.route("GET", "/api/gm/state", state, who="gm")
    app.route("GET", "/api/gm/options", options, who="gm")
    app.route("POST", "/api/gm/whisper", whisper, who="gm")
    for path, work in {
        "hp": set_hp,
        "location": set_location,
        "scene": set_scene,
        "story": edit_story,
        "public": set_public,
        "place": save_place,
        "facts": save_fact,
        "facts/remove": remove_fact,
        "notes": save_note,
        "notes/remove": remove_note,
        "quests": save_a_quest,
        "quests/remove": remove_quest,
        "world": save_world,
        "players": add_player,
        "people": add_people,
        "people/edit": edit_person,
        "people/remove": remove_person,
    }.items():
        app.route("POST", f"/api/gm/{path}", change(work), who="gm")
