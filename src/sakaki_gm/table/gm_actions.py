"""What the Game Master page can see and change.

``register`` adds the addresses. Changes run on the campaign's thread, through
``table.call``; the page itself is read from a copy and never waits. Without ``secrets=1`` the state is built from public
texts only, so a page that hides nothing still gives nothing away.
"""

from __future__ import annotations

import json
import re
import uuid
from contextlib import nullcontext
from types import SimpleNamespace

from sakaki_gm.character_db import create_character, delete_character, update_character
from sakaki_gm.checks import ABILITY_NAMES, ability_modifier, parse_armor_ac
from sakaki_gm.item_db import create_item, get_items, set_character_items
from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.quest_db import delete_quest, get_quest_characters, save_quest
from sakaki_gm.rules_5e_equipment import DEFAULT_5E_EQUIPMENT
from sakaki_gm.skill_db import get_skills, set_character_skills
from sakaki_gm.table import prompts, rules, store, world
from sakaki_gm.table.prompts import around
from sakaki_gm.table.seats import misleading, plain_name
from sakaki_gm.table.server import Refused
from sakaki_gm.table.state import _sheet, part

LOG_LINES = 100
SHORT, LONG = 80, 8000
MOST_HP = 9999
_MARKS = ", ".join("?" for _ in store.NOT_PLACES)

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

# What a caster starts with: cantrips, then the spells of each spell level. A
# character has only what the sheet names, so without these nobody could cast.
_SPELLS = {
    "Artificer": ("Fire Bolt, Acid Splash", "Cure Wounds, Faerie Fire", "Aid, Heat Metal"),
    "Bard": ("Vicious Mockery", "Healing Word, Dissonant Whispers, Faerie Fire",
             "Heat Metal, Shatter", "Hypnotic Pattern"),
    "Cleric": ("Sacred Flame", "Bless, Cure Wounds, Guiding Bolt",
               "Aid, Lesser Restoration, Spiritual Weapon", "Revivify, Spirit Guardians"),
    "Druid": ("Produce Flame, Thorn Whip", "Cure Wounds, Entangle, Thunderwave",
              "Heat Metal, Moonbeam", "Call Lightning"),
    "Paladin": ("", "Bless, Cure Wounds, Shield of Faith", "Aid, Lesser Restoration"),
    "Ranger": ("", "Cure Wounds, Entangle", "Lesser Restoration"),
    "Sorcerer": ("Fire Bolt, Shocking Grasp", "Burning Hands, Magic Missile",
                 "Scorching Ray, Web", "Fireball"),
    "Warlock": ("Eldritch Blast, Chill Touch", "Hellish Rebuke, Witch Bolt",
                "Hold Person, Shatter", "Fear, Vampiric Touch"),
    "Wizard": ("Fire Bolt, Ray of Frost", "Burning Hands, Magic Missile, Sleep",
               "Hold Person, Scorching Ray", "Fireball, Lightning Bolt"),
}
_HALF_CASTERS = {"Artificer": 1, "Paladin": 2, "Ranger": 2}  # and the level they begin at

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


def highest_spell(class_name: str, level: int) -> int:
    """The highest level of spells that a caster of this class can cast."""
    if class_name in _HALF_CASTERS:
        return 0 if level < _HALF_CASTERS[class_name] else 2 if level >= 5 else 1
    return (level + 1) // 2


def class_spells(class_name: str, level: int) -> str:
    """The spells a new character of this class knows, as the text on a sheet."""
    known = _SPELLS.get(class_name, ())[:highest_spell(class_name, level) + 1]
    return ", ".join(filter(None, known))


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
        "hp_current": hp, "hp_max": hp, "ac": ac + (2 if kit["shield"] else 0),
        "speed": 40 if level >= {"Monk": 2, "Barbarian": 5}.get(class_name, 9) else 30,
        "spells": class_spells(class_name, level),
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


def _scores(data: dict, *, some: bool = False) -> dict | None:
    value = data.get("abilities")
    if value is None:
        return None
    if not isinstance(value, dict) or not (
        set(value) <= set(ABILITY_NAMES) if some else set(value) == set(ABILITY_NAMES)
    ):
        raise Refused("Give all six abilities, or none.")
    return {key: _number(value, key, 1, 30) for key in value}


# These mean something of their own in the log and in the models' answers.
_NOT_NAMES = frozenset({
    "gm", "dm", "gamemaster", "dungeonmaster", "thegm", "thedm", "thegamemaster",
    "thedungeonmaster", "narrator", "thenarrator", "storyteller", "thestoryteller", "dice",
    "system", "none",
})


def check_name(name: str, taken=()) -> str:
    """One rule for everybody's name. ``taken`` holds only names that whoever asks may
    know: the answer must not tell of anybody hidden."""
    plain = plain_name(name)
    if (
        not any(c.isalnum() for c in plain) or plain in _NOT_NAMES or ":" in name
        or misleading(name)
    ):
        raise Refused("This cannot be a name. Choose another one.")
    if plain in map(plain_name, taken):
        raise Refused("This name is taken. Choose another one.")
    return name


def known_names(db) -> list[str]:
    """The names a player may be told are taken: of people they know or met earlier, and
    of the place and the ways they see. Never of anybody or anything hidden."""
    scene = store.load_scene(db)
    met = [row["name"] for row in db.execute("SELECT name FROM table_met")]
    seen = [name for p in scene.people if p.seen for name in (p.name, p.sheet_name)]
    return list(dict.fromkeys([*seen, *met, *filter(None, [scene.location]), *scene.exits]))


def _players_names(db, but: int | None = None) -> list[str]:
    return [p.sheet_name for p in store.load_scene(db).people if p.player and p.id != but]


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


# Empty until the table has the part that knows about fights.
CONDITIONS = getattr(store, "CONDITIONS", ())


def _conditions(person: store.Person) -> list[str]:
    return [c["name"] for c in getattr(person, "state", {}).get("conditions") or []]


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
                "class": str(p.open_data.get("class") or ""), "level": p.data.get("level"),
                "race": str(p.open_data.get("race") or ""),
                "hp": p.hp, "hp_max": p.hp_max, "ac": rules.armor_class(p),
            }
        return {**shown, "player": p.player, **({"companion": p.companion} if p.party else {})}

    log = db.execute(
        "SELECT id, speaker, message FROM log WHERE visibility='table' "
        "AND speaker != 'System' ORDER BY id DESC LIMIT ?", (LOG_LINES,)
    ).fetchall()
    last = db.execute(
        "SELECT id, story, model, machine FROM table_turns WHERE status='done' "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()
    pending = db.execute(
        "SELECT id, action, outcome FROM table_turns WHERE status='pending' "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return {
        "location": scene.location,
        "exits": scene.exits,
        "place_text": (scene.place or {}).get("public", ""),
        # Whether that text belongs to this very place and may be edited as such.
        "place_recorded": _is_here(scene),
        "around": around(scene.things),
        "doors": scene.doors,
        "world_text": scene.world_public,
        "party": [person(p) for p in scene.people if p.party],
        "here": [person(p) for p in scene.visible if not p.party],
        "quests": [{"name": q["name"], "text": q["public"]} for q in scene.quests if q["public"]],
        "handouts": [{"title": n["title"], "text": n["public"]}
                     for n in scene.notes if n["public"]],
        "known": scene.known,
        "fight": fight.get("fight"),
        "conditions": list(CONDITIONS),
        "log": [_line(row) for row in reversed(log)],
        "turn": dict(last) if last else None,
        "pending": {
            "id": pending["id"], "action": pending["action"],
            "arrival": bool(json.loads(pending["outcome"]).get("arrivals")),
        } if pending else None,
    }


def _secret_state(db, scene: store.Scene) -> dict:
    def person(p: store.Person) -> dict:
        return {
            "id": p.id, "name": p.name, "sheet_name": p.sheet_name, "role": p.role,
            "party": p.party, "player": p.player, "enemy": p.hostile,
            "where": "party" if p.party else "visible" if p.visible
                     else "hidden" if p.here else "away",
            "place": p.place, "lurks": p.lurks, "text": p.public,
            "class": str(p.data.get("class") or ""), "level": p.data.get("level"),
            "hp": p.hp, "hp_max": p.hp_max, "ac": rules.armor_class(p),
            "abilities": {key: p.data.get(key) for key in ABILITY_NAMES},
            "skills": [s["name"] for s in p.skills if s["proficient"]],
            "items": [item["name"] for item in p.items],
            "notes": _as_text(p.data.get("notes")), "spells": _as_text(p.data.get("spells")),
            "conditions": _conditions(p),
        }

    turn = db.execute("SELECT * FROM table_turns ORDER BY id DESC LIMIT 1").fetchone()
    outcome = json.loads(turn["outcome"]) if turn else {}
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
                  "description": scene.place["description"]} if _is_here(scene) else None,
        "places": [
            {"id": row["object_id"], "name": row["name"]}
            for row in db.execute(
                f"SELECT object_id, name FROM objects WHERE object_type NOT IN ({_MARKS}) "
                "ORDER BY name COLLATE NOCASE", store.NOT_PLACES)
        ],
        "recap": prompts.newest(scene.recap.split("\n"), 10_000),
        "things": things.for_gm(db, scene) if (things := part("things")) else None,
        "plans": planning.for_gm(db, scene) if (planning := part("plans")) else None,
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
        state = {**_public_state(db, scene), **now, "campaign": table.number, "secrets": secrets}
        if pictures := part("pictures"):
            pictures.put_in_log(table, db, state["log"], gm=True)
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


def _read_sheet(db, person_id: int) -> dict:
    row = db.execute("SELECT data FROM characters WHERE id=?", (person_id,)).fetchone()
    try:
        data = json.loads(row["data"])
    except (TypeError, ValueError):
        data = None
    if not isinstance(data, dict):
        raise Refused("This sheet cannot be read, so it is left alone.")
    return data


def _change_sheet(db, person_id: int, change) -> None:
    data = _read_sheet(db, person_id)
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
        # More than the maximum, as with a blessing, is only ever lost.
        hp = min(person.hp + change, max(person.hp, person.hp_max or person.hp + change))
    else:
        hp = _number(data, "hp", 0, MOST_HP)
        hp = hp if person.hp_max is None else min(hp, person.hp_max)
    _change_sheet(db, person.id, lambda sheet: _put_hp(sheet, max(0, hp)))


def set_conditions(db, data):
    """Only what is named in ``on`` or ``off`` changes, so a spell's own time runs on."""
    person = _person(db, _id(data, "character"))
    on, off = _names(data, "on") or [], _names(data, "off") or []
    if not {*on, *off} <= {*CONDITIONS}:
        raise Refused("One of these conditions is unknown.")
    for name in [*off, *on]:
        store.set_condition(db, person.id, name, name in on)


def _drop_old_fight(db) -> None:
    """The store hides a fight without enemies. Called before somebody shows up, who
    would otherwise bring back its old turn order."""
    if hasattr(store, "put_fight") and store.load_scene(db).fight is None:
        with db:
            store.put_fight(db, None)


def set_location(db, data):
    """The party moves on. As in a turn, the others stay behind and the party meets
    whoever waits at the new place."""
    place = _text(data, "place", needed="Where does the party go?")
    scene = store.load_scene(db)
    # Whoever is with them stays, and nobody forgets who was attacked.
    together = _flag(data, "together") or place.casefold() == scene.location.strip().casefold()
    with db:
        if together:
            world.go(db, place, [p.id for p in scene.people if p.here and not p.party])
            for person in scene.people:
                if person.here and not person.party and not person.visible:
                    store.put_on_scene(db, person.id, False)
        else:
            store.travel(db, place, [p.id for p in scene.people if p.along])
    _drop_old_fight(db)
    for person in store.load_scene(db).people:
        if not person.here and store.same_area(place, person.place):
            store.set_present(db, person.id, visible=not person.lurks)


def set_scene(db, data):
    person = _person(db, _id(data, "character"))
    where = data.get("where")
    if where not in ("visible", "hidden", "away"):
        raise Refused('"where" must be visible, hidden or away.')
    if person.party:
        raise Refused("The party is always here.")
    if where == "away":
        store.set_absent(db, person.id)
        store.set_home(db, person.id, "")  # nowhere, or the party would meet them here again
    else:
        _drop_old_fight(db)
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
            store.forget_chapters(db, line["id"])


# --- changes: texts and secrets --------------------------------------------------------


def set_public(db, data):
    kind, ref = data.get("kind"), data.get("ref")
    text = _text(data, "text", LONG)
    if kind == "world":
        ref = "prompt"
    elif kind == "place":
        # A turn may have moved the party while this text was being written.
        if _text(data, "here", LONG) != " ".join(store.load_scene(db).location.split()):
            raise Refused("The party is somewhere else by now. Nothing was changed.", status=409)
        ref = _place_here(db)
    elif kind in ("character", "quest", "note"):
        ref = _id(data, "ref")
        _must_exist(db, {"character": "characters", "quest": "quests", "note": "notes"}[kind], ref)
    else:
        raise Refused("That cannot have a public text.")
    store.set_public_text(db, kind, ref, text)


def _is_here(scene: store.Scene) -> bool:
    """The engine also takes "The inn" for "The inn's cellar". Its texts are the inn's."""
    return scene.place is not None and (
        scene.place["name"].strip().casefold() == scene.location.strip().casefold())


def _free_place(db, name: str) -> None:
    if db.execute(
        f"SELECT 1 FROM objects WHERE trim(name)=? COLLATE NOCASE AND object_type NOT IN ({_MARKS})",
        (name, *store.NOT_PLACES)
    ).fetchone() or (known := world.place_id(db, name)) and db.execute(
        "SELECT 1 FROM objects WHERE object_id=? AND object_type != ?", (known, world.SPOT)
    ).fetchone():
        raise Refused("This name is taken. Call the place differently.")


def _new_place(db, name: str, description: str = "") -> str:
    _free_place(db, name)
    if spot := world.place_id(db, name):  # the party was there before anybody wrote about it
        with db:
            db.execute("UPDATE objects SET name=?, object_type='location', description=? WHERE object_id=?",
                       (name, description, spot))
        return spot
    return create_object(db, f"place:{uuid.uuid4().hex}", name, "location", description)


def _place_here(db) -> str:
    """The current place as an object, made now if nobody recorded it."""
    scene = store.load_scene(db)
    if _is_here(scene):
        return scene.place["object_id"]
    if not scene.location:
        raise Refused("Say where the party is first.")
    return _new_place(db, scene.location)


def save_place(db, data):
    """A new place, or changes to one. ``exit`` links a new one with where they are."""
    description, text = _text(data, "description", LONG), _text(data, "text", LONG)
    ref = data.get("id")
    if ref is None:
        name = _text(data, "name", needed="Give the place a name.")
        here = None
        if _flag(data, "exit"):
            # Before the current place is recorded: all of this happens, or nothing.
            _free_place(db, name)
            if name.casefold() == store.load_scene(db).location.strip().casefold():
                raise Refused("The party is there already. Give the new place another name.")
            here = _place_here(db)
        ref = _new_place(db, name, description)
        if here:
            create_object_link(db, "route", here, ref)
    else:
        row = db.execute(
            "SELECT object_type FROM objects WHERE object_id=?", (str(ref),)
        ).fetchone()
        if row is None or row["object_type"] in store.NOT_PLACES:
            raise Refused("There is no such place.", status=404)
        if "description" in data:
            with db:
                db.execute("UPDATE objects SET description=? WHERE object_id=?",
                           (description, str(ref)))
    if "text" in data:
        store.set_public_text(db, "place", ref, text)
    return {"id": ref}


def _links(links) -> dict:
    """Who can tell a secret, where it is found and what it is about: see ``store.add_fact``."""
    if links is None:
        return {}
    kinds = {"who": int, "place": str, "about": str}
    if not isinstance(links, dict) or not all(type(value) is kinds.get(key) for key, value in links.items()):
        raise Refused("That is no way to link a secret.")
    return links


def save_fact(db, data):
    text = _text(data, "text", store.MAX_FACT, needed="A fact needs text.")
    needs_roll = _flag(data, "needs_roll")
    if data.get("id") is None:
        return {"id": store.add_fact(db, text, needs_roll=needs_roll, links=_links(data.get("links")))}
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
    title, content = _text(data, "title"), _text(data, "content", LONG)
    text = _text(data, "text", LONG)
    if not title and ("title" in data or data.get("id") is None):
        raise Refused("Give the note a title.")
    with db:
        if data.get("id") is None:
            note = db.execute(
                "INSERT INTO notes (title, content) VALUES (?, ?)", (title, content)).lastrowid
        else:
            note = _id(data)
            _must_exist(db, "notes", note)
            if "title" in data:
                db.execute("UPDATE notes SET title=? WHERE id=?", (title, note))
            if "content" in data:
                db.execute("UPDATE notes SET content=? WHERE id=?", (content, note))
    if "text" in data:
        store.set_public_text(db, "note", note, text)
    return {"id": note}


def remove_note(db, data):
    note = _id(data)
    # The number may be used again, and the old public text must not come with it.
    store.set_public_text(db, "note", note, "")
    with db:
        db.execute("DELETE FROM notes WHERE id=?", (note,))


def save_a_quest(db, data):
    name, status = _text(data, "name"), _text(data, "status")
    description, text = _text(data, "description", LONG), _text(data, "text", LONG)
    quest, people = None, []
    if data.get("id") is None:
        status = status or "active"
    else:
        quest = _id(data)
        _must_exist(db, "quests", quest)
        people = [row["id"] for row in get_quest_characters(db, quest)]
        old = db.execute("SELECT * FROM quests WHERE id=?", (quest,)).fetchone()
        name = name if "name" in data else old["name"]
        status = status if "status" in data else old["status"] or ""
        description = description if "description" in data else old["description"] or ""
    if not name:
        raise Refused("Give the quest a name.")
    if db.execute("SELECT 1 FROM quests WHERE name=? COLLATE NOCASE AND id IS NOT ?",
                  (name, quest)).fetchone():
        raise Refused("There is already a quest with this name.")
    quest = save_quest(db, quest, name, description, people, status)
    if "text" in data:
        store.set_public_text(db, "quest", quest, text)
    return {"id": quest}


def remove_quest(db, data):
    quest = _id(data)
    store.set_public_text(db, "quest", quest, "")
    delete_quest(db, quest)


def save_world(db, data):
    prompt, text = _text(data, "prompt", LONG), _text(data, "text", LONG)
    if "prompt" in data:
        with db:
            db.execute("INSERT OR REPLACE INTO world (key, value) VALUES ('prompt', ?)", (prompt,))
    if "text" in data:
        store.set_public_text(db, "world", "prompt", text)


# --- changes: people ----------------------------------------------------------------------


def _gear_items(db, names) -> list[tuple]:
    """Plain weapons and armor for the catalog. Does not commit.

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
        found.append((item["id"] if item else create_item(db, free, properties=block, commit=False),
                      1, False, ""))
    return found


def make_person(
    db, name, sheet, role, *, skills=(), expert=(), gear=(), text="", commit=True
) -> int:
    """All of a person, or nothing. ``commit=False`` leaves that to the caller."""
    with db if commit else nullcontext():
        items = _gear_items(db, gear)
        person_id = create_character(db, name, sheet, role, commit=False)
        set_character_skills(db, person_id, [
            (row["id"], True, row["name"] in expert)
            for row in get_skills(db) if row["name"] in skills
        ], commit=False)
        set_character_items(db, person_id, items, commit=False)
        store.put_public_text(db, "character", person_id, text)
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
    check_name(name, known_names(db))
    kit = CLASSES[class_name]
    sheet = class_sheet(class_name, level, _scores(data))
    hp = _number(data, "hp", 1, MOST_HP, sheet["hp_max"])
    sheet |= {
        "name": name, "race": _text(data, "race"), "notes": _text(data, "notes", LONG),
        "hp_current": hp, "hp_max": hp, "ac": _number(data, "ac", 1, 40, sheet["ac"]),
        "spells": _text(data, "spells", LONG) if "spells" in data else sheet["spells"],
    }
    skills = _names(data, "skills")
    skills = kit["skills"] if skills is None else skills
    from_level, expert = kit["expert"] or (99, ())
    return {"id": make_person(
        db, name, sheet, "player", skills=skills, expert=expert if level >= from_level else (),
        gear=_known_weapons(_names(data, "weapons"), kit["weapons"]),
        text=_text(data, "text", LONG),
    )}


def _role(data: dict) -> str:
    role = _text(data, "role") or "npc"
    if set(re.findall(r"[a-z]+", role.casefold())) & {"player", "pc", "protagonist", "party"}:
        raise Refused("Use the form for players' characters.")
    return role


NO_PLACE = "Say where they wait out of sight."


def add_people(db, data):
    """People and enemies from a simple stat block, several at once if needed."""
    name = check_name(_text(data, "name", needed="Give them a name."), _players_names(db))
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
    text, home, lurks = _text(data, "text", LONG), _text(data, "place"), _flag(data, "lurks")
    if where == "away" and lurks and not home:
        raise Refused(NO_PLACE)
    _drop_old_fight(db)
    ids = []
    for _ in range(_number(data, "count", 1, 8, 1)):
        ids.append(make_person(db, name, sheet, role, gear=weapons, text=text))
        if where != "away" and not _person(db, ids[-1]).party:
            store.set_present(db, ids[-1], visible=where == "visible")
        elif where == "away" and home:
            store.set_home(db, ids[-1], home, hidden=lurks)
    return {"ids": ids}


def edit_person(db, data):
    """Change what the form names and leave the rest of the sheet as it is."""
    person = _person(db, _id(data))
    sheet = _read_sheet(db, person.id)
    name = _text(data, "name", needed="Give them a name.") if "name" in data else person.sheet_name
    if name != person.sheet_name:  # an old name may stay, whatever it is
        check_name(name, _players_names(db, but=person.id))
    role = None
    if "role" in data:
        if person.player:
            raise Refused("A player's character stays a player's character.")
        role = _role(data)
    if "ac" in data:
        sheet["ac"] = _number(data, "ac", 1, 40)
    if "hp_max" in data:
        most = _number(data, "hp_max", 1, MOST_HP)
        sheet["max_hp" if "max_hp" in sheet and "hp_max" not in sheet else "hp_max"] = most
        _put_hp(sheet, most if person.hp is None else min(person.hp, most))
    if data.get("abilities") is not None:
        sheet |= _scores(data, some=True)
    if "notes" in data:
        sheet["notes"] = _text(data, "notes", LONG)
    if "spells" in data:
        sheet["spells"] = _text(data, "spells", LONG)
    text = _text(data, "text", LONG)
    place = _text(data, "place") if "place" in data else person.place
    lurks = _flag(data, "lurks", person.lurks)
    if "lurks" in data and lurks and not place:
        raise Refused(NO_PLACE)
    if "name" in data:
        sheet["name"] = name
    if role is not None:
        _drop_old_fight(db)  # they may become an enemy
    update_character(db, person.id, name, sheet, role)
    if role not in (None, person.role) and person.state.get("calm"):
        with db:  # the new role counts
            store.put_state(db, person.id, {**person.state, "calm": False})
    if (place, lurks) != (person.place, person.lurks):
        store.set_home(db, person.id, place, hidden=lurks)
    if "text" in data:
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
    sheets = [_sheet(p) for p in scene.people if p.player]
    shown = _public_state(db, scene)
    del shown["place_recorded"]  # only the GM's own page asks for it
    return json.dumps([shown, sheets], sort_keys=True, default=str)


def changing(work):
    """An address of the Game Master's that changes the campaign with ``work(db, data)``."""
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


def register(app) -> None:
    def state(request):
        return {**read_state(request.table, request.query.get("secrets") == "1"),
                "notice": app.notice}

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
        "conditions": set_conditions,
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
        app.route("POST", f"/api/gm/{path}", changing(work), who="gm")
