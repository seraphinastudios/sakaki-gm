"""What stands where: asked for new places between the turns, and kept in order by the Game Master.

The list itself is ``world.py``. A place that the party has reached, or could reach next, is
asked for once, while nobody acts. Nobody waits for it, and nothing is ever added as the answer
to a player's action.
"""

from __future__ import annotations

import json
from collections import Counter
from contextlib import suppress
from functools import partial

from sakaki_gm.object_graph_db import get_navigation_exits
from sakaki_gm.table import gm_actions, plans, prompts, store, world, worldmaking
from sakaki_gm.table.prompts import InvalidAnswer, _cut, _dump, _limited
from sakaki_gm.table.server import Refused
from sakaki_gm.table.teller import NoAnswer

SORTS = (world.PLAIN, *world.WEIGHTY)
NEW = "new"  # in a thing's properties, until the Game Master has seen it
FILLED = "filled"  # in a place's properties
LEAST_EVERYDAY, MOST_EVERYDAY = 5, 20
# In ``metadata``: what the last stories spoke of and nobody has, or [] once that was asked.
MAYBE = "table_maybe"
MOST_MAYBE = 6

ASK_PLACE = f"""You prepare a place for a game of Dungeons & Dragons. Answer in JSON. All names and texts are
in the language of THE PLACE and its description.
{worldmaking.THINGS_RULES}
Whatever TOLD HERE names as standing or lying there belongs on the list; what somebody took, broke or only spoke of does not.
"""
ASK_SPECIAL = """special: at most one thing worth something that one would find at just such a place, and often none. sort:
what it is. hidden: true when nobody sees it without searching. spot: where exactly it is hidden, else "".
It solves no riddle and has no magic of its own.
"""
ASK_EVERYDAY = f"""You prepare a place for a game of Dungeons & Dragons. Answer in JSON. All names are in the language
of THE PLACE and its description.
things: 12 to {MOST_EVERYDAY} small everyday things that nobody mentions, but that would surely be found at THE PLACE when somebody
needs one: dishes, food, cloth, wood, simple tools, whatever people there use, waste or leave lying about.
name: one or two words for a single one, such as "cup" or "loaf of bread". Nothing that is "on the list" already.
sort: plain for what costs next to nothing. No weapons, money, keys, potions, medicine, letters, maps, jewels,
nothing rare, nothing that a story could turn on, no people or animals.
"""
ASK_MAYBE = f"""STORIES were told at a table of Dungeons & Dragons. Answer in JSON.
things: at most {MOST_MAYBE} things that heroes took, bought or were given in STORIES and that are not under
"on the list". Only things that they really hold by the end; nothing used up, lost, given back or only talked about.
Usually there are none.
name: one to four words, in the language of the stories. who: the hero who has it.
"""


# --- asking between the turns ------------------------------------------------------------
# ``prepare`` and ``save`` run on the campaign's thread, ``think`` anywhere.


def _properties(db, object_id: str) -> dict:
    row = db.execute("SELECT properties FROM objects WHERE object_id=?", (object_id,)).fetchone()
    return world._read(row["properties"]) if row else {}


def _set(db, object_id: str, **values) -> None:
    said = {**_properties(db, object_id), **values}
    db.execute("UPDATE objects SET properties=? WHERE object_id=?",
               (world._dump({key: value for key, value in said.items() if value is not None}), object_id))


def _new_places(db, scene: store.Scene) -> list[dict]:
    """This place and those next door that nobody has asked about yet."""
    here, found = world.party_place(db), []
    if here in (None, world.NOWHERE):
        return []
    ways = [exit_["target"] for exit_ in get_navigation_exits(db, here)
            if exit_["target"]["name"] in scene.exits]
    for ref, name in ((here, scene.location), *((way["object_id"], way["name"]) for way in ways)):
        if not _properties(db, ref).get(FILLED):
            exits = scene.exits if ref == here else [
                exit_["target"]["name"] for exit_ in get_navigation_exits(db, ref) if exit_["target"]["name"] in scene.places]
            found.append({"id": ref, "name": name, "ways": exits, "here": ref == here})
    return found


def prepare(db, skip=(), tries=None, everyday=False) -> dict | None:
    """The next question, from nothing but what the players may know, or None when all is asked.
    ``skip``: what was asked since the last turn. ``tries``: how often each was asked, since a place
    that no model has an answer for may not keep the others waiting. ``everyday``: also what small things
    are where the party is, which only the questions over the list need."""
    told = plans._telling(db)
    if told is None:
        return None
    telling, turn = told
    scene = store.load_scene(db)
    places = {(place["id"], place["here"]): place for place in _new_places(db, scene)}
    here = world.party_place(db)
    bare = everyday and here not in (None, world.NOWHERE) and world.EVERYDAY not in _properties(db, here)
    heroes = [p for p in scene.people if p.party]
    stories = [line["message"] for line in scene.lines if line["speaker"] == "GM"]
    wanted = [about for about in (*places, *(["maybe"] if heroes and stories else []), *([("everyday", here)] if bare else [])) if about not in skip]
    if tries:
        wanted.sort(key=lambda about: tries[about])
    if db.execute("SELECT 1 FROM metadata WHERE key=?", (MAYBE,)).fetchone():
        wanted = [about for about in wanted if about != "maybe"]
    if not wanted:
        return None
    work = {"telling": telling, "turn": turn, "key": wanted[0]}
    if wanted[0] == ("everyday", here):
        about = {"THE PLACE": {"name": scene.location, "text": _cut(store.public_text(db, "place", here), 800)},
                 "on the list": [thing["name"] for thing in world.things_at(db, here) if not thing["hidden"]]}
        return {**work, "do": "everyday", "place": {"id": here, "name": scene.location}, "about": about}
    if place := places.get(wanted[0]):
        there = [p for p in scene.people if not p.party and (
            p.visible if place["here"] else p.place == place["name"] and not p.lurks and p.seen)]
        about = {
            "THE PLACE": {"name": place["name"], "text": _cut(store.public_text(db, "place", place["id"]), 800)},
            "who is there": _limited([{"name": p.name, "text": _cut(p.public, 150)} for p in there], 400),
            "ways": place["ways"],
            "on the list": [thing["name"] for thing in world.things_at(db, place["id"]) if not thing["hidden"]],
            "TOLD HERE": _cut(" ".join(scene.told_here), 3000) if place["here"] else "",
        }
        been = {world._same(name) for name in scene.been}
        return {**work, "do": "place", "place": place, "about": about, "people": [p.name for p in there],
                "special": not place["here"] and world._same(place["name"]) not in been}
    about = {"on the list": {p.name: [item["name"] for item in p.items] for p in heroes},
             "STORIES": prompts.newest(stories, 8000)}
    return {**work, "do": "maybe", "about": about, "people": [p.name for p in heroes]}


def think(teller, work: dict) -> dict:
    text = {"type": "string"}
    if work["do"] == "maybe":
        rules, shape = ASK_MAYBE, {"things": {"type": "array", "maxItems": MOST_MAYBE, "items": prompts._object({
            "name": text, "who": prompts._choice(work["people"])})}}
        read = partial(read_maybe, work)
    elif work["do"] == "everyday":
        rules, shape = ASK_EVERYDAY, {"things": {"type": "array", "maxItems": MOST_EVERYDAY, "items": prompts._object({
            "name": text, "sort": prompts._choice(SORTS)})}}
        read = partial(read_everyday, work)
    else:
        rules = ASK_PLACE + (ASK_SPECIAL if work["special"] else "")
        shape, read = worldmaking.things_shape(work["people"], work["place"]["ways"]), partial(read_place, work)
        if work["special"]:
            shape["special"] = {"type": "array", "maxItems": 1, "items": prompts._object({
                "name": text, "text": text, "sort": prompts._choice(world.WEIGHTY), "hidden": {"type": "boolean"}, "spot": text})}
    return teller.ask_json(
        [{"role": "system", "content": rules}, {"role": "user", "content": _dump(work["about"])}],
        prompts._object(shape), read, max_tokens=1200).value


def read_place(work: dict, raw) -> dict:
    place = work["place"]
    known = {"people": [{"name": name} for name in work["people"]],
             "places": [{"name": name} for name in (place["name"], *place["ways"])],
             "ways": [[place["name"], other] for other in place["ways"]]}
    found = worldmaking.read_things(known, place["name"], raw)
    # A lock needs a key, and nobody asked for one here.
    found["doors"] = [{**door, "state": "closed"} if door["state"] == "locked" else door for door in found["doors"]]
    names = {thing["name"].casefold() for thing in found["things"]}
    if work["special"]:
        for entry in worldmaking._entries(raw, "special")[:1]:
            name, sort = worldmaking._name(entry.get("name")), entry.get("sort")
            if name and sort in world.WEIGHTY and name.casefold() not in names:
                if sort == "weapon" and not worldmaking._weapon(name):
                    sort = "treasure"
                hidden = entry.get("hidden") is True
                found["things"].append({
                    "name": name, "text": worldmaking._field(entry, "text", 200), "sort": sort, "hidden": hidden,
                    "spot": worldmaking._field(entry, "spot", 120) if hidden else "", "owner": ""})
    return found


def read_everyday(work: dict, raw) -> list[str]:
    """Only names, and only of what is worth nothing. They help the question whether something would be here."""
    listed, found = {name.casefold() for name in work["about"]["on the list"]}, {}
    for entry in worldmaking._entries(raw, "things")[:MOST_EVERYDAY]:
        name = worldmaking._name(entry.get("name"))
        if name and entry.get("sort") == world.PLAIN and not worldmaking.dear(name) and name.casefold() not in listed:
            found.setdefault(name.casefold(), name)
    if len(found) < LEAST_EVERYDAY:
        raise InvalidAnswer(f'"things" needs 12 to {MOST_EVERYDAY} different plain things.')
    return list(found.values())


def read_maybe(work: dict, raw) -> list[dict]:
    if not isinstance(raw, dict) or not isinstance(raw.get("things"), list):
        raise InvalidAnswer('"things" is a list, and it may be empty.')
    listed = {name.casefold() for names in work["about"]["on the list"].values() for name in names}
    found = {}
    for entry in worldmaking._entries(raw, "things")[:MOST_MAYBE]:
        name = worldmaking._name(entry.get("name"))
        if name and entry.get("who") in work["people"] and name.casefold() not in listed:
            found.setdefault(name.casefold(), {"name": name, "who": entry["who"]})
    return list(found.values())


def save(engine, work: dict, found) -> bool:
    """False when a turn was played or undone meanwhile, or the party moved. Then it is asked anew."""
    db = engine.db
    if engine.pending() or engine.is_checking or plans._telling(db) != (work["telling"], work["turn"]):
        return False
    if work["do"] == "maybe":
        def write():
            _keep_maybe(db, found)
    elif work["do"] == "everyday":
        if not db.execute("SELECT 1 FROM objects WHERE object_id=?", (work["place"]["id"],)).fetchone():
            return False

        def write():
            with db:
                _set(db, work["place"]["id"], **{world.EVERYDAY: found})
    else:
        place = work["place"]
        row = db.execute("SELECT name FROM objects WHERE object_id=?", (place["id"],)).fetchone()
        if row is None or _properties(db, place["id"]).get(FILLED) or place["here"] != (world.party_place(db) == place["id"]):
            return False

        def write():
            _fill(db, place["id"], found)
    # What the table adds by itself is no edit that taking back a turn would have to ask about.
    engine.snapshots.quietly(work["turn"], write)
    return True


def _fill(db, place: str, found: dict) -> None:
    scene = store.load_scene(db)
    ids = {p.name: p.id for p in scene.people}
    known = {thing["name"].casefold() for thing in world.things_at(db, place)}
    # What a hero took from here already does not stand here once more.
    known |= {item["name"].casefold() for p in scene.people if p.party for item in p.items}
    with db:
        for thing in found["things"]:
            if thing["name"].casefold() not in known:
                _add(db, {"id": place}, thing, ids.get(thing["owner"]), new=True)
        for door in found["doors"]:
            ends = [place if world._same(name) == world._same(_name_of(db, place)) else world.place_id(db, name)
                    for name in door["ways"]]
            taken = {other["to"] for other in world.doors_at(db, place)}
            # Whoever was asked about the other side has said whether there is a door, or removed it.
            settled = any(end != place and _properties(db, end).get(FILLED) for end in ends if end)
            if all(ends) and not settled and not taken & set(door["ways"]):
                world.add_door(db, *ends, door["name"], door["state"])
        _set(db, place, **{FILLED: True})


def _name_of(db, ref: str) -> str:
    row = db.execute("SELECT name FROM objects WHERE object_id=?", (ref,)).fetchone()
    return row["name"] if row else ""


def _add(db, to: dict, thing: dict, owner: int | None, new: bool = False) -> str:
    weapon = worldmaking._weapon(thing["name"]) if thing["sort"] == "weapon" else ""
    ref = world.add(
        db, to, thing["name"], thing["text"], thing["sort"], count=thing.get("count", 1),
        hidden=thing.get("hidden", False), spot=thing.get("spot", ""), owner=owner,
        kind=gm_actions._gear_items(db, [weapon])[0][0] if weapon else None)
    if new:
        _set(db, ref, **{NEW: True})
    return ref


def _maybe(db) -> list[dict]:
    row = db.execute("SELECT value FROM metadata WHERE key=?", (MAYBE,)).fetchone()
    return json.loads(row["value"]) if row else []


def _keep_maybe(db, found: list[dict]) -> None:
    with db:
        db.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)",
                   (MAYBE, json.dumps(found, ensure_ascii=False)))


def watch(table) -> None:
    """Ask for one thing after the other while nobody acts and nothing else runs."""
    from sakaki_gm.table.host import Busy  # it needs the engine, which needs the list

    helper, owner = table.helper, (table.number, None)
    if helper is None:
        return
    told, asked, tries = [None], set(), Counter()  # nothing is asked twice between two turns

    def stop(engine) -> None:
        """What was asked about a turn that is not the last one any more."""
        if plans._telling(engine.db) != told[0]:
            asked.clear()
            if job := helper.find("things", owner):
                job.cancel()

    def begin(engine) -> None:
        if engine.pending() or engine.is_checking:
            return
        job = helper.find("things", owner)
        if job and job.runs:
            return
        if (now := plans._telling(engine.db)) != told[0]:
            asked.clear()
            told[0] = now
        if (work := prepare(engine.db, asked, tries, engine.by_list)) is None:
            return
        asked.add(work["key"])

        def ask(teller, _job):
            try:
                return think(teller, work)
            except NoAnswer:  # and not when a turn interrupted it
                tries[work["key"]] += 1
                raise

        def keep(found) -> None:
            def write(same) -> None:
                before = gm_actions._seen_by_players(same.db)
                if save(same, work, found):
                    table.publish("changed", {}, to="all" if gm_actions._seen_by_players(same.db) != before else "gm")
                else:
                    asked.discard(work["key"])

            with suppress(Busy):
                table.start(write)

        with suppress(Busy):
            helper.start("things", owner, ask, keep, yields=True)

    table.after_change(stop)
    table.when_ready(begin)


# --- the Game Master's tab ------------------------------------------------------------------


def _shown(db, thing: dict) -> dict:
    said = _properties(db, thing["id"])
    owner = db.execute("SELECT c.id FROM object_links l JOIN characters c ON c.object_id = l.to_object_id "
                       "WHERE l.relation='owned_by' AND l.from_object_id=?", (thing["id"],)).fetchone()
    return {**thing, "box": world._kind(db, thing["id"]) == "container", "owner_id": owner["id"] if owner else None,
            "state": str(said.get("state") or ""), "new": bool(said.get(NEW)), "was": _where(db, thing["id"])}


def _boxes(db, holder: str, seen=()) -> list[dict]:
    """The chests and bags there, also one within another."""
    found = []
    for thing in world.things_at(db, holder):
        if thing["id"] not in seen and world._kind(db, thing["id"]) == "container":
            found += [thing, *_boxes(db, thing["id"], (*seen, thing["id"]))]
    return found


def for_gm(db, scene: store.Scene) -> dict:
    """The whole list by place and by person, with what is new or unclear."""
    holders = [{"at": f"place:{row['object_id']}", "name": row["name"], "ref": row["object_id"]} for row in db.execute(
        "SELECT object_id, name, object_type FROM objects WHERE object_id != ? ORDER BY name COLLATE NOCASE", (world.NOWHERE,))
        if row["object_type"] not in ("character", "container", "item", "item_instance", world.DOOR)]
    here = world.party_place(db)
    holders.sort(key=lambda holder: holder["ref"] != here)  # where the party is comes first
    for person in scene.people:
        bag = db.execute(
            "SELECT l.to_object_id FROM characters c JOIN object_links l ON l.from_object_id = c.object_id "
            "WHERE c.id=? AND l.relation='contains' AND json_valid(l.properties) "
            "AND json_extract(l.properties, '$.role')='inventory'", (person.id,)).fetchone()
        holders.append({"at": f"person:{person.id}", "name": person.name, "ref": bag[0] if bag else ""})
    holders += [{"at": f"in:{box['id']}", "name": f"{box['name']} ({holder['name']})", "ref": box["id"]}
                for holder in holders for box in _boxes(db, holder["ref"])]
    row = db.execute("SELECT value FROM metadata WHERE key=?", (world.CARRIED_OVER,)).fetchone()
    return {
        "holders": [{"at": holder["at"], "name": holder["name"],
                     "things": [_shown(db, thing) for thing in world.things_at(db, holder["ref"])],
                     "doors": world.doors_at(db, holder["ref"]) if holder["at"].startswith("place:") else []}
                    for holder in holders],
        "maybe": _maybe(db), "twice": world._read(row["value"]).get("two_holders", []) if row else [],
        "sorts": list(SORTS), "door_states": list(world.DOOR_STATES),
    }


def _to(db, data: dict) -> dict:
    kind, _, ref = gm_actions._text(data, "at", 200, needed="Say who has it or where it is.").partition(":")
    if kind == "person" and ref.isdecimal():
        return {"person": gm_actions._person(db, int(ref)).id}
    row = db.execute("SELECT object_type FROM objects WHERE object_id=?", (ref,)).fetchone()
    if kind == "in" and row and row["object_type"] == "container":
        return {"id": ref}
    if kind != "place" or row is None or row["object_type"] in ("character", "container", "item", "item_instance", world.DOOR):
        raise Refused("There is no such place.", status=404)
    return {"id": ref}


def _thing(db, data: dict) -> str:
    ref = gm_actions._text(data, "id", 200, needed="Which thing?")
    if not db.execute("SELECT 1 FROM objects o JOIN object_links l ON l.to_object_id = o.object_id AND l.relation='contains' "
                      "WHERE o.object_id=? AND o.object_type='item_instance'", (ref,)).fetchone():
        raise Refused("That is gone already.", status=404)
    return ref


def save_thing(db, data):
    """A new thing, or one with everything about it changed."""
    sort = data.get("sort", world.PLAIN)
    if sort not in SORTS:
        raise Refused("Choose one of the sorts.")
    hidden = gm_actions._flag(data, "hidden")
    thing = {
        "name": " ".join(gm_actions._text(data, "name", needed="Give it a name.").split()),
        "text": gm_actions._text(data, "text", 300), "sort": sort, "hidden": hidden,
        "count": gm_actions._number(data, "count", 1, 9999, 1),
        "spot": gm_actions._text(data, "spot", 200) if hidden else ""}
    state = gm_actions._text(data, "state", 80)
    to = _to(db, data)
    owner = gm_actions._person(db, gm_actions._id(data, "owner")).id if data.get("owner") else None
    ref = _thing(db, data) if data.get("id") else None
    if hidden and _with_a_hero(db, world._holder(db, to)):
        raise Refused("Whoever plays a hero sees all they carry, so it cannot be hidden there.")
    if ref is not None:
        if sort == "weapon" and _properties(db, ref).get("sort") != "weapon" and "weapon" not in {
                **_numbers(db, ref), **_properties(db, ref)}:
            raise Refused("This has no numbers of a weapon. Remove it, and add it as a new weapon.")
        _still(db, ref, data)
    with db:
        if ref is None:
            ref = _add(db, to, thing, owner)
        else:
            _set(db, ref, name=thing["name"], description=thing["text"], sort=sort, spot=thing["spot"] or None)
            db.execute("UPDATE objects SET name=?, description=? WHERE object_id=?", (thing["name"], thing["text"], ref))
            world.place_thing(db, ref, to, thing["count"], hidden)
            world.own(db, ref, owner)
        _set(db, ref, state=state or None, new=None)
    return {"id": ref}


def _where(db, ref: str) -> str:
    """Who has a thing and how many, for a form to say what it was made from."""
    return " ".join(f"{row['from_object_id']} {world._count(world._read(row['properties']))}" for row in db.execute(
        "SELECT from_object_id, properties FROM object_links WHERE relation='contains' AND to_object_id=? ORDER BY id", (ref,)))


def _still(db, ref: str, data: dict) -> None:
    """The Game Master's page may be older than the last turn."""
    if data.get("was") is not None and data["was"] != _where(db, ref):
        raise Refused("It changed hands meanwhile. Look at it again.", status=409)


def _with_a_hero(db, holder: str) -> bool:
    """Whether a hero of the party has this bag, also inside another one."""
    party = world.party_ids(db)
    heroes = {row["object_id"] for row in db.execute("SELECT id, object_id FROM characters") if row["id"] in party}
    seen = set()
    while holder and holder not in seen and holder not in heroes:
        seen.add(holder)
        row = db.execute("SELECT from_object_id FROM object_links WHERE relation='contains' AND to_object_id=?", (holder,)).fetchone()
        holder = row["from_object_id"] if row else ""
    return holder in heroes


def _numbers(db, ref: str) -> dict:
    """What the kind of a thing says about it."""
    row = db.execute("SELECT k.properties FROM object_links l JOIN objects k ON k.object_id = l.to_object_id "
                     "WHERE l.relation='instance_of' AND l.from_object_id=?", (ref,)).fetchone()
    return world._read(row["properties"]) if row else {}


def remove_thing(db, data):
    ref = _thing(db, data)
    _still(db, ref, data)
    with db:
        db.execute("DELETE FROM object_links WHERE relation='contains' AND to_object_id=?", (ref,))
        world._gone(db, ref, "taken off the list by the Game Master")


def seen(db, _data):
    """The Game Master has looked at everything that is new."""
    with db:
        for row in db.execute("SELECT object_id, properties FROM objects WHERE object_type='item_instance'").fetchall():
            if world._read(row["properties"]).get(NEW):
                _set(db, row["object_id"], new=None)
        if row := db.execute("SELECT value FROM metadata WHERE key=?", (world.CARRIED_OVER,)).fetchone():
            db.execute("UPDATE metadata SET value=? WHERE key=?",
                       (world._dump({**world._read(row["value"]), "two_holders": []}), world.CARRIED_OVER))


def answer_maybe(db, data):
    """A thing of an earlier story is real and somebody has it, or it is not."""
    name, real = gm_actions._text(data, "name", needed="Which thing?"), gm_actions._flag(data, "real")
    found = _maybe(db)
    one = next((entry for entry in found if entry["name"] == name), None)
    if one is None:
        raise Refused("That is gone already.", status=404)
    if real:
        who = next((p for p in store.load_scene(db).people if p.name == one["who"]), None)
        if who is None:
            raise Refused(f"{one['who']} is not there any more.")
        with db:
            _add(db, {"person": who.id}, {"name": name, "text": "", "sort": world.PLAIN}, None)
    _keep_maybe(db, [entry for entry in found if entry is not one])


def save_door(db, data):
    name = gm_actions._text(data, "name", needed="Give the door a name.")
    if (state := data.get("state", "closed")) not in world.DOOR_STATES:
        raise Refused("A door is open, closed or locked.")
    if data.get("id"):
        with db:
            _set(db, _door(db, data), state=state)
            db.execute("UPDATE objects SET name=? WHERE object_id=?", (name, data["id"]))
        return
    here = _to(db, data).get("id")
    there = world.place_id(db, gm_actions._text(data, "to", needed="Say where it leads."))
    if not here or not there or not db.execute(
            "SELECT 1 FROM object_links WHERE relation='route' AND (from_object_id=? AND to_object_id=? "
            "OR from_object_id=? AND to_object_id=?)", (here, there, there, here)).fetchone():
        raise Refused("There is no way between these two places.")
    if _name_of(db, there) in {door["to"] for door in world.doors_at(db, here)}:
        raise Refused("There is a door already.")
    with db:
        world.add_door(db, here, there, name, state)


def _door(db, data: dict) -> str:
    ref = gm_actions._text(data, "id", 200, needed="Which door?")
    if not db.execute("SELECT 1 FROM objects WHERE object_id=? AND object_type=?", (ref, world.DOOR)).fetchone():
        raise Refused("That is gone already.", status=404)
    return ref


def remove_door(db, data):
    ref = _door(db, data)
    with db:
        db.execute("UPDATE object_links SET properties=json_remove(properties, '$.door') "
                   "WHERE relation='route' AND json_valid(properties) AND json_extract(properties, '$.door')=?", (ref,))
        for row in db.execute("SELECT object_id, properties FROM objects WHERE object_type='item_instance'").fetchall():
            if world._read(row["properties"]).get("opens") == ref:
                _set(db, row["object_id"], opens=None)
        db.execute("DELETE FROM objects WHERE object_id=?", (ref,))


def register(app) -> None:
    for path, work in {
        "things": save_thing, "things/remove": remove_thing, "things/seen": seen, "things/maybe": answer_maybe,
        "doors": save_door, "doors/remove": remove_door,
    }.items():
        app.route("POST", f"/api/gm/{path}", gm_actions.changing(work), who="gm")
    app.for_each_table(watch)
