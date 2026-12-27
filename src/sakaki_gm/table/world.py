"""The one list of the world: every place, person and thing, and who or what holds it.

It lives in the desk's tables ``objects`` and ``object_links``, so the desk and its search see
the same truth. This module is the only one of the web table that reads and changes it there:
``look`` says what is on it, ``change`` makes one of a few fixed changes, and ``check``
compares the list before and after with the changes that a turn wrote down.

Nothing here commits. A turn is one transaction, and the caller owns it.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

from sakaki_gm.campaign_roles import ALLYISH_ROLE_TOKENS, PLAYERISH_ROLE_TOKENS, campaign_role_tokens
from sakaki_gm.campaigns import create_campaign_backup
from sakaki_gm.gm import world_value
from sakaki_gm.item_db import (
    ITEM_INSTANCE_PREFIX,
    archetype_id_for_instance,
    create_item_instance,
    create_unique_item_instance,
    get_character_inventory_container,
    migrate_catalog_contains_to_instances,
)

# Roles are free text. Only a role made of nothing but these words is the party's,
# so "ally of the marsh king" and "non-player character" are not. A seat proves
# nothing: the desk gives one to every role that mentions a player.
_PARTY_WORDS = PLAYERISH_ROLE_TOKENS | ALLYISH_ROLE_TOKENS | {"character", "main", "member", "hero"}

# A place that only a text named so far. The Game Master makes it a real one by writing about it.
SPOT = "spot"
# Things that can share a word with a place's name without being the place.
DOOR = "door"
NOT_PLACES = ("character", "container", "item", "item_instance", SPOT, DOOR)
# What holds a thing without being the place where it is.
_NO_HOLDERS = ("item", "item_instance", "container")
# Where the party is while no text says it.
NOWHERE = "place:nowhere"
# Marks a thing that somebody came by in the story.
FROM_STORY = "from_story"
# What a thing is. Plain ones are furniture, dishes, tools and food; the others are worth something.
EVERYDAY = "everyday"  # in a place's properties
PLAIN = "plain"
WEIGHTY = ("weapon", "money", "key", "potion", "writing", "treasure", "quest")
DOOR_STATES = ("open", "closed", "locked")
# In ``metadata``: this campaign keeps its people and things on the list.
CARRIED_OVER = "table_world"


class Broken(Exception):
    """The list does not hold what the turn wrote down. ``rules`` says what is wrong, for the GM."""

    def __init__(self, rules: list[str]):
        super().__init__("; ".join(rules))
        self.rules = rules


def _read(text) -> dict:
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _dump(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)


def _same(name) -> str:
    return " ".join(str(name or "").split()).casefold()


# --- places ------------------------------------------------------------------


def place_id(db, name: str, make: bool = False) -> str | None:
    """The entry of a place with just this name. ``make`` writes one when there is none."""
    wanted = _same(name)
    if not wanted:
        found = db.execute("SELECT 1 FROM objects WHERE object_id=?", (NOWHERE,)).fetchone()
        if make and not found:
            _new_object(db, NOWHERE, "Nowhere yet", SPOT)
        return NOWHERE if make or found else None
    spot = None
    for row in db.execute("SELECT object_id, name, object_type FROM objects ORDER BY object_id"):
        if _same(row["name"]) == wanted and row["object_id"] != NOWHERE:
            if (row["object_type"] or "").casefold() not in NOT_PLACES:
                return row["object_id"]
            if row["object_type"] == SPOT:
                spot = row["object_id"]
    if spot or not make:
        return spot
    return _new_object(db, f"place:{uuid.uuid4().hex}", " ".join(name.split()), SPOT)


def _all_places(db, name: str) -> list[str]:
    """Every entry with this name. The desk lets two places be called the same."""
    if not _same(name):
        return [NOWHERE]
    return [row["object_id"] for row in db.execute("SELECT object_id, name, object_type FROM objects ORDER BY object_id")
            if _same(row["name"]) == _same(name) and row["object_id"] != NOWHERE and row["object_type"] not in _NO_HOLDERS]


def everyday(db) -> list[str]:
    """Names of small things that nobody listed but that are surely where the party is. Never one that is
    hidden there: a copy would come in, and the hero would think that they had found it."""
    row = db.execute("SELECT properties FROM objects WHERE object_id=?", (here := party_place(db),)).fetchone()
    found = _read(row["properties"]).get(EVERYDAY) if row else None
    if not isinstance(found, list):
        return []

    def words(name: str) -> set[str]:
        return {word.removesuffix("s") for word in _same(name).split()}

    hidden = [words(thing["name"]) for thing in things_at(db, here) if thing["hidden"]]
    # Neither "Bell" nor "Old silver bell" when the Silver bell is hidden.
    return [name for name in found if isinstance(name, str) and not any(words(name) <= one or one <= words(name) for one in hidden)]


def party_place(db, make: bool = False) -> str | None:
    text = world_value(db, "location", "")
    return place_id(db, text if isinstance(text, str) else "", make)


def _new_object(db, object_id: str, name: str, kind: str) -> str:
    db.execute("INSERT INTO objects (object_id, name, object_type, geography_kind, description) "
               "VALUES (?, ?, ?, 'unspecified', '')", (object_id, name, kind))
    return object_id


# --- people ------------------------------------------------------------------


def of_the_party(role: str) -> bool:
    tokens = campaign_role_tokens(role)
    return tokens <= _PARTY_WORDS and bool(tokens & (PLAYERISH_ROLE_TOKENS | ALLYISH_ROLE_TOKENS))


def party_ids(db) -> set[int]:
    return {row["id"] for row in db.execute("SELECT id, campaign_role FROM characters")
            if of_the_party(row["campaign_role"])}


@dataclass(frozen=True)
class Spot:
    """Where somebody outside the party is. ``away``: they left the scene, but belong to this
    place, so the party meets them when it comes here again."""

    place: str
    name: str
    hidden: bool = False
    away: bool = False


def spots(db) -> dict[int, Spot]:
    """Everybody's place, by their id. Somebody without one is nowhere."""
    found = {}
    for row in db.execute(
            "SELECT c.id, o.object_id, o.name, l.properties FROM object_links l "
            "JOIN characters c ON c.object_id = l.from_object_id "
            "JOIN objects o ON o.object_id = l.to_object_id "
            "WHERE l.relation='located_at' ORDER BY l.id"):
        said, before = _read(row["properties"]), found.get(row["id"])
        if "hidden" not in said and before and before.place == row["object_id"]:
            continue  # the desk says once more what the list knows better
        # The desk writes a link without these. Who stands before the party's eyes is then
        # not known, and nobody comes into view by mistake.
        found[row["id"]] = Spot(row["object_id"], "" if row["object_id"] == NOWHERE else row["name"],
                                bool(said.get("hidden")), bool(said.get("away", "hidden" not in said)))
    return found


def put(db, person_id: int, place: str | None, *, hidden: bool = False, away: bool = False) -> None:
    """Somebody is at this place, by its id, and nowhere else. Someone who was deleted is skipped."""
    row = db.execute("SELECT object_id FROM characters WHERE id=?", (person_id,)).fetchone()
    if row is None:
        return
    if not row["object_id"]:
        get_character_inventory_container(db, person_id)  # gives them their entry
        row = db.execute("SELECT object_id FROM characters WHERE id=?", (person_id,)).fetchone()
    db.execute("DELETE FROM object_links WHERE relation='located_at' AND from_object_id=?", (row["object_id"],))
    if place:
        db.execute("INSERT INTO object_links (relation, from_object_id, to_object_id, properties) "
                   "VALUES ('located_at', ?, ?, ?)",
                   (row["object_id"], place, _dump({"hidden": bool(hidden), "away": bool(away)})))


def go(db, place: str, along: Iterable[int] = ()) -> None:
    """The party goes there. Only whom it takes along comes with it; all others stay."""
    old, new = party_place(db), place_id(db, place, make=True)
    db.execute("INSERT OR REPLACE INTO world (key, value) VALUES ('location', ?)", (place,))
    if old == new:
        return
    for person_id in along:
        put(db, person_id, new)


# --- things ------------------------------------------------------------------


def _kind(db, thing: str) -> str:
    row = db.execute("SELECT object_type FROM objects WHERE object_id=?", (thing,)).fetchone()
    return row["object_type"] if row else ""


def _count(properties: dict) -> int:
    try:
        return max(int(properties.get("quantity", 1)), 1)
    except (TypeError, ValueError, OverflowError):
        return 1


def _holder(db, to: dict) -> str:
    """The bag of a person, or a place by its name or id: what a change calls ``to``."""
    if "id" in to:
        return to["id"]
    if "person" in to:
        return get_character_inventory_container(db, to["person"])
    return place_id(db, to["place"], make=True)


def _held(db, holder: str, thing: str):
    """The link by which somebody has a thing, also in a bag of theirs."""
    parents = {row["to_object_id"]: row["from_object_id"] for row in db.execute(
        "SELECT from_object_id, to_object_id FROM object_links WHERE relation='contains' "
        "AND to_object_id != ?", (thing,))}
    for link in db.execute("SELECT * FROM object_links WHERE relation='contains' AND to_object_id=? "
                           "ORDER BY id", (thing,)).fetchall():
        at, seen = link["from_object_id"], set()
        while at and at not in seen:
            if at == holder:
                return link
            seen.add(at)
            at = parents.get(at)
    return None


def _take(db, person_id: int, thing: str, amount: int) -> tuple[int, bool]:
    """So many fewer of a thing. Gives how many there were to take, and whether that was all."""
    link = _held(db, get_character_inventory_container(db, person_id), thing)
    if link is None:
        return 0, False
    taken = min(amount, _count(_read(link["properties"])))
    return taken, _fewer(db, link, amount)


def _gone(db, thing: str, how: str) -> None:
    """Nothing is deleted by a turn: the entry says what became of the thing."""
    row = db.execute("SELECT object_type, properties FROM objects WHERE object_id=?", (thing,)).fetchone()
    if row and row["object_type"] != "item":  # that is the kind of thing, and not the thing
        db.execute("UPDATE objects SET properties=? WHERE object_id=?",
                   (_dump({**_read(row["properties"]), "gone": how}), thing))


def spend(db, person_id: int, thing: str, amount: int = 1, how: str = "used up") -> int:
    """So many of a thing are used up. Gives how many there were."""
    taken, all_of_it = _take(db, person_id, thing, amount)
    if all_of_it:
        _gone(db, thing, how)
    return taken


def hand(db, person_id: int, thing: str, to: dict, amount: int = 1, new: str | None = None) -> str | None:
    """So many of a thing go from a person to another one, or are put down at a place. Gives the
    thing as it is there: ``new`` when the giver keeps some or it is an entry of the catalog itself,
    or a stack that it was laid on."""
    holder = _holder(db, to)
    taken, all_of_it = _take(db, person_id, thing, amount)
    if not taken:
        return None
    if new or not all_of_it:  # the giver keeps some, so these become a thing of their own
        thing = _copy(db, thing, new)
    return _lay(db, holder, thing, taken)


def pick_up(db, person_id: int, place: str, thing: str, amount: int = 1, new: str | None = None) -> str | None:
    """So many of a thing that lies at a place, by the place's name. Gives it like ``hand``."""
    link = next(filter(None, (_held(db, at, thing) for at in _all_places(db, place))), None)
    if link is None:
        return None
    if (had := _count(_read(link["properties"]))) > amount or new:
        thing = _copy(db, thing, new)
    _fewer(db, link, amount)
    return _lay(db, get_character_inventory_container(db, person_id), thing, min(amount, had))


def _fewer(db, link, amount: int) -> bool:
    """Takes so many off a link. Whether that was all."""
    properties = _read(link["properties"])
    if (had := _count(properties)) > amount:
        db.execute("UPDATE object_links SET properties=? WHERE id=?",
                   (_dump({**properties, "quantity": had - amount}), link["id"]))
        return False
    db.execute("DELETE FROM object_links WHERE id=?", (link["id"],))
    return True


def _link_of(db, thing: str, who: int | None = None):
    """Where a thing is. Of an entry of the catalog in many bags, the one that ``who`` has."""
    if who and (held := _held(db, get_character_inventory_container(db, who), thing)):
        return held
    return db.execute("SELECT * FROM object_links WHERE relation='contains' AND to_object_id=? ORDER BY id",
                      (thing,)).fetchone()


def break_up(db, thing: str, place: str, pieces: list[dict], how: str, who: int | None = None) -> str | None:
    """One of a thing, or a door, is broken. Its pieces and what was in it lie at the place, and
    the pieces belong to whoever owned it. They are plain, whatever they are called."""
    door, link = _kind(db, thing) == DOOR, _link_of(db, thing, who)
    if not door and link is None or "gone" in _read(_properties(db, thing)):
        return None
    floor = _holder(db, {"place": place})
    if door or _fewer(db, link, 1):
        for inside in db.execute("SELECT * FROM object_links WHERE relation='contains' AND from_object_id=?",
                                 (thing,)).fetchall():
            db.execute("DELETE FROM object_links WHERE id=?", (inside["id"],))
            _link(db, floor, inside["to_object_id"], _count(_read(inside["properties"])))
        _gone(db, thing, how)
    for piece in pieces:
        create_unique_item_instance(db, piece["name"], properties={"sort": PLAIN, "made_from": thing},
                                    commit=False, instance_id=piece["id"])
        _link(db, floor, piece["id"], piece["count"])
        db.execute("INSERT INTO object_links (relation, from_object_id, to_object_id) SELECT relation, ?, to_object_id "
                   "FROM object_links WHERE relation='owned_by' AND from_object_id=?", (piece["id"], thing))
    return thing


def make(db, who: int, thing: str, amount: int, powers: dict, new: str | None = None) -> str | None:
    """Something that is held gets the numbers of a weapon. ``new``: only so many of it, as a
    thing of their own."""
    link = _link_of(db, thing, who)
    if link is None:
        return None
    if new:
        holder = link["from_object_id"]
        made = _copy(db, thing, new)
        _fewer(db, link, amount)
        _link(db, holder, made, amount)
        thing = made
    db.execute("UPDATE objects SET properties=? WHERE object_id=?",
               (_dump({**_read(_properties(db, thing)), **powers}), thing))
    return thing


def set_state(db, thing: str, state: str) -> str | None:
    """A door or a chest is open, closed or locked from now on."""
    sheet = _read(_properties(db, thing))
    if not _has_state(db, thing) and _kind(db, thing) != DOOR or "gone" in sheet:
        return None
    db.execute("UPDATE objects SET properties=? WHERE object_id=?", (_dump({**sheet, "state": state}), thing))
    return thing


def _has_state(db, thing: str) -> bool:
    """Whether it, or its kind, is something that can be open or shut."""
    of = archetype_id_for_instance(db, thing)
    return any("state" in _read(_properties(db, one)) for one in (thing, of) if one)


def _properties(db, thing: str):
    row = db.execute("SELECT properties FROM objects WHERE object_id=?", (thing,)).fetchone()
    return row and row["properties"]


def get(db, person_id: int, name: str) -> None:
    """Somebody has a thing of the story from now on that was on no list."""
    known = db.execute("SELECT object_id FROM objects WHERE name=? COLLATE NOCASE AND object_type='item'",
                       (name,)).fetchone()
    thing = create_item_instance(db, known["object_id"], overrides={FROM_STORY: True}) if known else (
        create_unique_item_instance(db, name, "Came to the party in the story.",
                                    properties={FROM_STORY: True}, commit=False))
    _link(db, get_character_inventory_container(db, person_id), thing, 1)


def _copy(db, thing: str, new: str | None = None) -> str:
    copy = _twin(db, thing, new)
    db.execute("INSERT INTO object_links (relation, from_object_id, to_object_id) SELECT relation, ?, to_object_id "
               "FROM object_links WHERE relation='owned_by' AND from_object_id=?", (copy, thing))
    return copy


def _twin(db, thing: str, new: str | None = None) -> str:
    row = db.execute("SELECT * FROM objects WHERE object_id=?", (thing,)).fetchone()
    if row["object_type"] == "item":
        return create_item_instance(db, thing, instance_id=new)
    if of := archetype_id_for_instance(db, thing):
        copy = create_item_instance(db, of, overrides=_read(row["properties"]), instance_id=new)
        # Its catalog entry may have another name by now.
        db.execute("UPDATE objects SET name=?, description=? WHERE object_id=?", (row["name"], row["description"], copy))
        return copy
    copy = new or f"{ITEM_INSTANCE_PREFIX}{uuid.uuid4().hex}"
    db.execute("INSERT INTO objects (object_id, name, object_type, geography_kind, description, properties) "
               "VALUES (?, ?, ?, ?, ?, ?)", (copy, row["name"], row["object_type"], row["geography_kind"],
                                               row["description"], row["properties"]))
    return copy


def _link(db, holder: str, thing: str, amount: int) -> None:
    db.execute("INSERT INTO object_links (relation, from_object_id, to_object_id, properties) "
               "VALUES ('contains', ?, ?, ?)",
               (holder, thing, _dump({"quantity": amount, "attuned": False, "equipment_location": "", "hidden": False})))


def _lay(db, holder: str, thing: str, amount: int) -> str:
    """Into a bag or down at a place, onto a stack of just such things if there is one. Gives
    the thing or that stack."""
    if (same := _stack(db, holder, thing)) is None:
        _link(db, holder, thing, amount)
        return thing
    link, properties, stack = same
    db.execute("UPDATE object_links SET properties=? WHERE id=?",
               (_dump({**properties, "quantity": _count(properties) + amount}), link))
    _gone(db, thing, "put with others of its kind")
    return stack


def _stack(db, holder: str, thing: str) -> tuple[int, dict, str] | None:
    """The link to just such a thing there, with its properties and the thing. Nothing that is worn, no bag,
    and nothing that somebody wrote by hand: two of those only look alike."""
    def alike(object_id: str):
        row = db.execute("SELECT name, description, properties, object_type FROM objects WHERE object_id=?",
                         (object_id,)).fetchone()
        full = db.execute("SELECT 1 FROM object_links WHERE relation='contains' AND from_object_id=?",
                          (object_id,)).fetchone()
        sheet = _read(row["properties"])
        of = object_id if row["object_type"] == "item" else archetype_id_for_instance(db, object_id) or (
            FROM_STORY if sheet.get(FROM_STORY) else None)
        single = full or of is None or _has_state(db, object_id) or row["object_type"] == "container"
        owners = db.execute("SELECT to_object_id FROM object_links WHERE relation='owned_by' AND from_object_id=?",
                            (object_id,)).fetchall()
        return None if single else (of, row["name"], row["description"], sheet, row["object_type"], [o[0] for o in owners])

    wanted, place = alike(thing), _kind(db, holder) not in _NO_HOLDERS
    for link in db.execute("SELECT id, to_object_id, properties FROM object_links "
                           "WHERE relation='contains' AND from_object_id=? ORDER BY id", (holder,)).fetchall():
        properties = _read(link["properties"])
        if (wanted and link["to_object_id"] != thing and alike(link["to_object_id"]) == wanted
                and not _unseen(properties, place) and not (properties.get("attuned") or properties.get("equipment_location"))):
            return link["id"], properties, link["to_object_id"]
    return None


def add(db, holder: dict, name: str, text: str = "", sort: str = PLAIN, *, count: int = 1, hidden: bool = False,
        spot: str = "", owner: int | None = None, opens: str | None = None, kind: str | None = None) -> str:
    """A new thing at a place or with somebody. Only what makes a campaign or a scene, and the Game
    Master, add things so. ``text`` is public. ``spot`` says where exactly it is hidden, ``owner``
    whose it is when that is somebody else than the holder, ``opens`` which door, and ``kind`` is
    the catalog entry that gives a weapon its numbers. A name gives nothing."""
    if sort not in (PLAIN, *WEIGHTY):
        raise ValueError(f"Unknown sort: {sort}")
    said = {"sort": sort, **({"spot": spot} if spot else {}), **({"opens": opens} if opens else {})}
    if kind:
        thing = create_item_instance(db, kind, overrides={**said, "name": name, "description": text})
        db.execute("UPDATE objects SET name=?, description=? WHERE object_id=?", (name, text, thing))
    else:
        thing = create_unique_item_instance(db, name, text, properties=said, commit=False)
    _link(db, _holder(db, holder), thing, count)
    if hidden:
        _hide(db, thing, True)
    if owner is not None:
        own(db, thing, owner)
    return thing


def _hide(db, thing: str, hidden: bool) -> None:
    db.execute("UPDATE object_links SET properties=json_set(properties, '$.hidden', json(?)) "
               "WHERE relation='contains' AND to_object_id=?", ("true" if hidden else "false", thing))


def own(db, thing: str, person_id: int | None) -> None:
    """Whose it is, whoever has it."""
    db.execute("DELETE FROM object_links WHERE relation='owned_by' AND from_object_id=?", (thing,))
    if person_id is not None and (row := db.execute(
            "SELECT object_id FROM characters WHERE id=?", (person_id,)).fetchone()):
        db.execute("INSERT INTO object_links (relation, from_object_id, to_object_id) VALUES ('owned_by', ?, ?)",
                   (thing, row["object_id"]))


def place_thing(db, thing: str, to: dict, count: int, hidden: bool) -> None:
    """The Game Master puts all of a thing there. Where it stays, it is still worn or held as before."""
    holder = _holder(db, to)
    links = db.execute("SELECT * FROM object_links WHERE relation='contains' AND to_object_id=?", (thing,)).fetchall()
    if len(links) == 1 and links[0]["from_object_id"] == holder:
        db.execute("UPDATE object_links SET properties=? WHERE id=?",
                   (_dump({**_read(links[0]["properties"]), "quantity": count}), links[0]["id"]))
    else:
        db.execute("DELETE FROM object_links WHERE relation='contains' AND to_object_id=?", (thing,))
        _link(db, holder, thing, count)
    _hide(db, thing, hidden)


def add_door(db, here: str, there: str, name: str, state: str = "closed") -> str:
    """A door on the way between two places, by their ids."""
    if state not in DOOR_STATES:
        raise ValueError(f"Unknown state: {state}")
    door = _new_object(db, f"door:{uuid.uuid4().hex}", name, DOOR)
    db.execute("UPDATE objects SET properties=? WHERE object_id=?", (_dump({"state": state}), door))
    db.execute("UPDATE object_links SET properties=json_set(COALESCE(NULLIF(properties, ''), '{}'), '$.door', ?) "
               "WHERE relation='route' AND (from_object_id=? AND to_object_id=? OR from_object_id=? AND to_object_id=?)",
               (door, here, there, there, here))
    return door


def _unseen(link: dict, place: bool = True) -> bool:
    """Whether players do not see what lies there. The desk writes a link without this, and what the
    Game Master prepared there comes into view only when they say so. What heroes put down before
    there was a list has "attuned" in its link, and everybody saw it."""
    return bool(link.get("hidden", place and "attuned" not in link))


def things_at(db, place: str) -> list[dict]:
    """What lies at a place, by its id: name, public text, how many, whose it is, and for the
    Game Master whether it is hidden and where."""
    owners = {row["from_object_id"]: row["name"] for row in db.execute(
        "SELECT l.from_object_id, o.name FROM object_links l JOIN objects o ON o.object_id = l.to_object_id "
        "WHERE l.relation='owned_by'")}
    found, is_place = [], _kind(db, place) not in _NO_HOLDERS
    for row in db.execute(
            "SELECT o.object_id, o.name, o.description, o.properties, l.properties AS link, k.name AS kind, "
            "k.description AS kind_text FROM object_links l JOIN objects o ON o.object_id = l.to_object_id "
            "LEFT JOIN object_links i ON i.relation='instance_of' AND i.from_object_id = o.object_id "
            "LEFT JOIN objects k ON k.object_id = i.to_object_id "
            "WHERE l.relation='contains' AND l.from_object_id=? AND o.object_type IN ('item', 'item_instance', 'container') "
            "ORDER BY l.id", (place,)):
        sheet, link = _read(row["properties"]), _read(row["link"])
        if "gone" in sheet:
            continue
        found.append({
            "id": row["object_id"], "name": str(sheet.get("name") or row["kind"] or row["name"]),
            "text": str(sheet.get("description") or row["description"] or row["kind_text"] or ""),
            "sort": sheet.get("sort") if sheet.get("sort") in WEIGHTY else PLAIN, "count": _count(link),
            "hidden": _unseen(link, is_place), "spot": str(sheet.get("spot") or ""),
            "owner": owners.get(row["object_id"], "")})
    return found


def doors_at(db, place: str) -> list[dict]:
    """The doors on the ways from a place: what they are called, where they lead and how they are."""
    found = {}
    for row in db.execute(
            "SELECT o.object_id, o.name, o.properties, t.name AS other FROM object_links l "
            "JOIN objects o ON o.object_id = json_extract(l.properties, '$.door') "
            "JOIN objects t ON t.object_id = CASE l.from_object_id WHEN ? THEN l.to_object_id ELSE l.from_object_id END "
            "WHERE l.relation='route' AND json_valid(l.properties) AND ? IN (l.from_object_id, l.to_object_id)", (place, place)):
        if "gone" not in (sheet := _read(row["properties"])):
            found.setdefault(row["object_id"], {
                "id": row["object_id"], "name": row["name"], "to": row["other"], "state": sheet.get("state", "closed")})
    return list(found.values())


# --- the list as a whole -------------------------------------------------------


@dataclass
class Someone:
    name: str
    party: bool
    hp: int | None = None
    # The name of the place, or None for nowhere and for the party, which is together.
    at: str | None = None
    hidden: bool = False
    away: bool = False


@dataclass
class Held:
    """One link: so many of a thing in a bag, at a place or in another thing."""

    thing: str
    name: str
    holder: str
    amount: int
    hidden: bool = False
    # Whose it is, when somebody wrote that down: "person 3".
    owner: str = ""
    # What its entry and its kind say of it.
    sheet: dict = field(default_factory=dict)
    # An entry of the catalog itself, which may be in many bags of an old campaign.
    shared: bool = False

    @property
    def powers(self) -> dict:
        """What it can do. Only code gives this, never a name and never a model."""
        return {key: self.sheet[key] for key in ("weapon", "better", "opens") if self.sheet.get(key)}

    @property
    def sort(self) -> str:
        return self.sheet.get("sort") or ("weapon" if self.sheet.get("weapon") or self.sheet.get("armor") else PLAIN)


@dataclass
class List:
    # The place of the party, as it is compared and as it is written.
    party: str
    place: str = ""
    people: dict[int, Someone] = field(default_factory=dict)
    things: list[Held] = field(default_factory=list)
    # What has two holders. A turn may not add to these.
    doubled: set[str] = field(default_factory=set)
    # How doors and chests are, by their id.
    states: dict[str, str] = field(default_factory=dict)

    def copy(self) -> List:
        return List(self.party, self.place, {key: replace(one) for key, one in self.people.items()},
                    [replace(held) for held in self.things], set(self.doubled), dict(self.states))

    def find(self, thing, root: str = "") -> Held | None:
        """An entry of the catalog may be in many bags: then the one in this one's, if it is there."""
        found = [held for held in self.things if held.thing == thing]
        return next((held for held in found if len(found) > 1 and self.root(held.holder) == root), found[0] if found else None)

    def above(self) -> dict[str, str]:
        """What each thing is in, for asking ``root`` about many of them."""
        return {held.thing: held.holder for held in self.things}

    def root(self, holder: str, above: dict[str, str] | None = None) -> str:
        """The person or place that has it in the end."""
        above, seen = self.above() if above is None else above, set()
        while holder in above and holder not in seen:
            seen.add(holder)
            holder = above[holder]
        return holder

    def counts(self) -> Counter:
        found, above = Counter(), self.above()
        for held in self.things:
            found[self.root(held.holder, above), _same(held.name)] += held.amount
        return found

    def has(self, person_id: int, thing: str) -> bool:
        return any(held.thing == thing and self.root(held.holder) == f"person {person_id}" for held in self.things)

    def lying(self, place: str) -> list[Held]:
        above = self.above()
        return [held for held in self.things if self.root(held.holder, above) == f"at {_same(place)}"]


def look(db, people) -> List:
    """The list as it is now. ``people`` are those of the scene, who know their hit points."""
    location = world_value(db, "location", "")
    place = " ".join(location.split()) if isinstance(location, str) else ""
    now = List(_same(place), place)
    at = spots(db)
    for person in people:
        spot = None if person.party else at.get(person.id)
        now.people[person.id] = Someone(
            person.sheet_name, person.party, person.hp, spot and _same(spot.name),
            bool(spot and spot.hidden), bool(spot and spot.away))
    owners = {row["object_id"]: f"person {row['id']}" for row in db.execute("SELECT id, object_id FROM characters")}
    objects = {row["object_id"]: row for row in db.execute(
        "SELECT object_id, name, object_type, properties FROM objects")}
    kinds = dict(db.execute("SELECT from_object_id, to_object_id FROM object_links WHERE relation='instance_of'").fetchall())
    links = db.execute("SELECT from_object_id, to_object_id, properties FROM object_links "
                       "WHERE relation='contains' ORDER BY id").fetchall()
    bags = {link["to_object_id"]: owners[link["from_object_id"]] for link in links
            if link["from_object_id"] in owners and _read(link["properties"]).get("role") == "inventory"}
    owned = {row["from_object_id"]: owners[row["to_object_id"]] for row in db.execute(
        "SELECT from_object_id, to_object_id FROM object_links WHERE relation='owned_by'")
        if row["to_object_id"] in owners}
    holders = Counter()
    for link in links:
        thing, holder = objects.get(link["to_object_id"]), link["from_object_id"]
        kind = objects.get(kinds.get(link["to_object_id"]), thing)
        if thing is None or thing["object_id"] in bags or thing["object_type"] not in _NO_HOLDERS:
            continue
        if thing["object_type"] != "item":  # a kind of thing may be in many bags of an old campaign
            holders[thing["object_id"]] += 1
        above = objects.get(holder)
        named = above is not None and above["object_type"] not in _NO_HOLDERS
        # What the sheet shows: its own name, or else that of its kind.
        sheet = _read(thing["properties"])
        if kind is not thing:
            sheet = {**_read(kind["properties"]), **sheet}
        name, said = _read(thing["properties"]).get("name") or kind["name"], _read(link["properties"])
        at = "" if holder == NOWHERE else above["name"] if named else ""
        now.things.append(Held(
            thing["object_id"], str(name),
            bags.get(holder) or owners.get(holder) or (f"at {_same(at)}" if named else holder),
            _count(said), _unseen(said, named and holder not in owners), owned.get(thing["object_id"], ""), sheet,
            thing["object_type"] == "item"))
        if sheet.get("state"):
            now.states[thing["object_id"]] = sheet["state"]
    now.states |= {door["object_id"]: sheet.get("state", "closed") for door in objects.values()
                   if door["object_type"] == DOOR and "gone" not in (sheet := _read(door["properties"]))}
    now.doubled = {thing for thing, many in holders.items() if many > 1}
    return now


def change(db, what: dict) -> str | None:
    """One of the fixed changes. Hit points and who belongs to the party are kept elsewhere.
    Gives the thing it is about as it is afterwards, or None when there is no such thing."""
    do = what["do"]
    if "by" in what and "amount" in what:  # a move means just so many
        link = _link_of(db, what["thing"]) if do == "pick up" else _held(
            db, get_character_inventory_container(db, what["who"]), what["thing"])
        if link is None or _count(_read(link["properties"])) < what["amount"]:
            return None
    if do == "spend":
        return what["thing"] if spend(db, what["who"], what["thing"], what["amount"]) else None
    elif do == "hand":
        return hand(db, what["who"], what["thing"], what["to"], what["amount"], what.get("new"))
    elif do == "pick up":
        return pick_up(db, what["who"], what["place"], what["thing"], what.get("amount", 1), what.get("new"))
    elif do == "break":
        return break_up(db, what["thing"], what["place"], what["pieces"], what["how"], what.get("who"))
    elif do == "make":
        return make(db, what["who"], what["thing"], what["amount"], what["powers"], what.get("new"))
    elif do == "state":
        return set_state(db, what["thing"], what["state"])
    elif do == "reveal":
        if _link_of(db, what["thing"]) is None:
            return None
        _hide(db, what["thing"], False)
        return what["thing"]
    elif do == "add":
        # Something plain that would surely be here, because a player reaches for it. It has no powers.
        thing = _new_object(db, what["thing"], what["name"], "item_instance")
        db.execute("UPDATE objects SET properties=? WHERE object_id=?", (_dump({"sort": PLAIN}), thing))
        _link(db, _holder(db, {"place": what["place"]}), thing, 1)
        return thing
    elif do == "get":
        get(db, what["who"], what["name"])
    elif do == "go":
        go(db, what["place"], what["along"])
    elif do == "put":
        put(db, what["who"], place_id(db, what["place"], make=True), hidden=what["hidden"], away=what["away"])
    else:
        raise ValueError(f"Unknown change: {do}")
    return None


def expected(before: List, changes: list[dict]) -> List:
    """What the list has to be after these changes, worked out without the campaign file."""
    now = before.copy()

    def lose(holder: str, thing: str, amount: int) -> tuple[Held, int] | None:
        held = next((h for h in now.things if h.thing == thing and now.root(h.holder) == holder), None)
        if held is None:
            return None
        amount = min(amount, held.amount)
        held.amount -= amount
        return held, amount

    def give(held: Held, amount: int, holder: str, what: dict) -> Held:
        new, stack = what.get("new"), now.find(what.get("is"))
        if stack and stack is not held:  # it was laid on just such things
            stack.amount += amount
            return stack
        if new and held.thing in now.states:
            now.states[new] = now.states[held.thing]
        if held.amount or new:
            now.things.append(held := replace(held, thing=new or f"{held.thing} (some)", shared=False))
        # Otherwise all of it, with what is inside.
        held.holder, held.amount, held.hidden = holder, amount, False
        return held

    for what in changes:
        do, someone = what["do"], now.people.get(what.get("who"))
        me = f"person {what.get('who')}"
        if do == "hp":
            someone.hp = what["hp"]
        elif do == "spend":
            lose(me, what["thing"], what["amount"])
            if not any(held.amount for held in now.things if held.thing == what["thing"]):
                now.states.pop(what["thing"], None)
        elif do == "hand":
            if lost := lose(me, what["thing"], what["amount"]):
                to = what["to"]
                give(*lost, to["id"] if "id" in to else f"person {to['person']}" if "person" in to
                     else f"at {_same(to['place'])}", what)
        elif do == "pick up":
            if lost := lose(f"at {_same(what['place'])}", what["thing"], what.get("amount", 1)):
                give(*lost, me, what)
        elif do == "get":
            now.things.append(Held("", what["name"], me, 1))
        elif do == "add":
            now.things.append(Held(what["thing"], what["name"], f"at {_same(what['place'])}", 1))
        elif do == "break":
            floor, held = f"at {_same(what['place'])}", now.find(what["thing"], me)
            if held:
                held.amount -= 1
            if not held or not held.amount:
                now.states.pop(what["thing"], None)
                for inside in now.things:
                    if inside.holder == what["thing"]:
                        inside.holder, inside.hidden = floor, False
            now.things += [Held(piece["id"], piece["name"], floor, piece["count"], owner=held.owner if held else "")
                           for piece in what["pieces"]]
        elif do == "make":
            if held := now.find(what["thing"], me):
                if what.get("new"):
                    held.amount -= what["amount"]
                    if held.thing in now.states:
                        now.states[what["new"]] = now.states[held.thing]
                    now.things.append(held := replace(held, thing=what["new"], amount=what["amount"], hidden=False))
                held.sheet = {**held.sheet, **what["powers"]}
        elif do == "state":
            now.states[what["thing"]] = what["state"]
        elif do == "reveal":
            for held in now.things:
                held.hidden &= held.thing != what["thing"]
        elif do == "join":
            someone.party, someone.at, someone.hidden, someone.away = True, None, False, False
        elif do == "leave":
            someone.party, someone.at, someone.hidden, someone.away = False, now.party, False, False
        elif do == "go":
            for person_id in what["along"] if _same(what["place"]) != now.party else ():
                person = now.people[person_id]
                person.at, person.hidden, person.away = _same(what["place"]), False, False
            now.party = _same(what["place"])
        elif do == "put":
            someone.at, someone.hidden, someone.away = _same(what["place"]), what["hidden"], what["away"]
        now.things = [held for held in now.things if held.amount]
    return now


def check(before: List, after: List, changes: list[dict]) -> None:
    """Before plus the written changes is exactly after, or ``Broken``.

    Whether the right changes were written down it cannot know, and who is hostile, conditions
    and what is worn are not on the list."""
    want, wrong = expected(before, changes), []
    if after.party != want.party:
        wrong.append(f'The party is at "{after.party}" and not at "{want.party}".')
    for person_id in want.people.keys() | after.people.keys():
        old, new = want.people.get(person_id), after.people.get(person_id)
        if old is None or new is None:
            wrong.append(f"{(old or new).name} {'vanished' if new is None else 'came from nowhere'}.")
            continue
        if old.party != new.party:
            wrong.append(f"{old.name} {'joined' if new.party else 'left'} the party without a move.")
        if (old.at, old.hidden, old.away) != (new.at, new.hidden, new.away):
            wrong.append(f"{old.name} is not where the turn left them.")
        if old.hp != new.hp:
            wrong.append(f"{old.name} has {new.hp} hit points and not {old.hp}.")
    had, has = want.counts(), after.counts()
    for key in sorted(had.keys() | has.keys()):
        if had[key] != has[key]:
            holder = key[0]
            if holder.startswith("person "):
                someone = after.people.get(int(holder.removeprefix("person ")))
                holder = someone.name if someone else holder
            wrong.append(f'"{key[1]}" with {holder}: {has[key]} and not {had[key]}.')
    old, new = _single(want), _single(after)
    for thing in old.keys() & new.keys():
        if old[thing].hidden != new[thing].hidden:
            wrong.append(f'"{new[thing].name}" {"is hidden" if new[thing].hidden else "came into view"} without a move.')
        if old[thing].powers != new[thing].powers:
            wrong.append(f'"{new[thing].name}" can do something else than before.')
        if old[thing].owner != new[thing].owner:
            wrong.append(f'"{new[thing].name}" belongs to somebody else.')
    if any(after.states.get(thing) != state for thing, state in want.states.items()):
        wrong.append("A door or a chest is not as the turn left it.")
    for what in changes:  # who may do it
        doer, holder = before.people.get(what.get("by")), before.people.get(what.get("who"))
        if doer and doer.hp is not None and doer.hp <= 0:
            wrong.append(f"{doer.name} lies there and does something.")
        if doer and holder and holder.party and holder is not doer and not what.get("won"):
            wrong.append(f"{doer.name} decides about what {holder.name} has.")
    wrong += [f"A thing has two holders: {next((h.name for h in after.things if h.thing == thing), thing)}."
              for thing in sorted(after.doubled - before.doubled)]
    if wrong:
        raise Broken(wrong)


def _single(now: List) -> dict[str, Held]:
    many = Counter(held.thing for held in now.things)
    return {held.thing: held for held in now.things if held.thing and many[held.thing] == 1}


# --- old campaigns ---------------------------------------------------------------


def carry_over(db) -> None:
    """Bring a campaign from before the list onto it. Once, and with a copy of it first."""
    if db.execute("SELECT 1 FROM metadata WHERE key=?", (CARRIED_OVER,)).fetchone():
        return
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    # Who is in view stood in a column of its own then. The homes came later than that.
    old = any(row[1] == "visible" for row in db.execute("PRAGMA table_info(table_scene)"))
    played = old and any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                         for table in ("table_homes", "table_scene", "table_turns") if table in tables)
    path = next((row[2] for row in db.execute("PRAGMA database_list") if row[1] == "main"), "")
    if played and path and Path(path).is_file():
        create_campaign_backup(db, path)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM metadata WHERE key=?", (CARRIED_OVER,)).fetchone():
            return  # somebody else opened it at the same moment
        # The desk may know several places of somebody. The table showed the first by name.
        recorded = {}
        for row in db.execute(
                "SELECT c.id, o.object_id FROM object_links l JOIN characters c ON c.object_id = l.from_object_id "
                "JOIN objects o ON o.object_id = l.to_object_id WHERE l.relation='located_at' ORDER BY o.name COLLATE NOCASE, o.object_id"):
            recorded.setdefault(row["id"], row["object_id"])
        present, homes = {}, {}
        if old:
            present = dict(db.execute("SELECT character_id, visible FROM table_scene").fetchall())
        if "table_homes" in tables:
            homes = {row[0]: (row[1], row[2]) for row in db.execute(
                "SELECT character_id, place, hidden FROM table_homes")}
        party = party_ids(db)
        here = party_place(db, make=bool(present or homes))
        for (person_id,) in db.execute("SELECT id FROM characters ORDER BY id").fetchall():
            if person_id in party:
                continue
            if person_id in present:
                put(db, person_id, here, hidden=not present[person_id])
            elif person_id in homes:
                place, hidden = homes[person_id]
                at = place_id(db, place, make=True) if place else None
                put(db, person_id, at, hidden=bool(hidden), away=at == here)
            elif place := recorded.get(person_id):
                put(db, person_id, place, away=place == here)
        if old:
            attacked = db.execute("SELECT character_id FROM table_scene WHERE attacked").fetchall()
            db.execute("DROP TABLE IF EXISTS table_homes")
            db.execute("DROP TABLE table_scene")
            db.execute("CREATE TABLE table_scene (character_id INTEGER PRIMARY KEY "
                       "REFERENCES characters(id) ON DELETE CASCADE, attacked INTEGER NOT NULL DEFAULT 0)")
            db.executemany("INSERT INTO table_scene (character_id, attacked) VALUES (?, 1)", map(tuple, attacked))
        migrate_catalog_contains_to_instances(db)
        kept = _one_holder(db, party)
        db.execute("INSERT INTO metadata (key, value) VALUES (?, ?)", (CARRIED_OVER, _dump({"two_holders": kept})))


def _one_holder(db, party: set[int]) -> list[str]:
    """What two have at once stays with the hero, or with whoever had it first. Gives the names."""
    bags = {get_character_inventory_container(db, person_id) for person_id in party}
    links = {}
    for link in db.execute("SELECT l.id, l.from_object_id, l.to_object_id, o.name FROM object_links l "
                           "JOIN objects o ON o.object_id = l.to_object_id "
                           "WHERE l.relation='contains' AND o.object_type='item_instance' ORDER BY l.id"):
        links.setdefault(link["to_object_id"], []).append(link)
    names = []
    for doubled in (found for found in links.values() if len(found) > 1):
        keeps = next((link for link in doubled if link["from_object_id"] in bags), doubled[0])
        db.executemany("DELETE FROM object_links WHERE id=?", [(link["id"],) for link in doubled if link is not keeps])
        names.append(keeps["name"])
    return names
