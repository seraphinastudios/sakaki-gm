"""What a player's page shows, made from public text and their own sheets."""

from __future__ import annotations

import importlib
import importlib.util
from types import SimpleNamespace

from sakaki_gm.table import store
from sakaki_gm.table.prompts import around
from sakaki_gm.table.rules import condition

LINES = 50


def part(name: str):
    """An optional part of the table, or None while it does not exist."""
    full = f"sakaki_gm.table.{name}"
    return importlib.import_module(full) if importlib.util.find_spec(full) else None


def log_lines(db, seat_id: int, *, before: int | None = None) -> list[dict]:
    rows = db.execute(
        "SELECT log.id, log.speaker, log.message, "
        "       table_whispers.seat_id IS NOT NULL AS whisper "
        "FROM log LEFT JOIN table_whispers ON table_whispers.log_id = log.id "
        "WHERE log.speaker != 'System' AND (? IS NULL OR log.id < ?) "
        "  AND (log.visibility='table' OR table_whispers.seat_id = ?) "
        "ORDER BY log.id DESC LIMIT ?",
        (before, before, seat_id, LINES),
    ).fetchall()
    kinds = {"Dice": "dice", "GM": "story"}
    return [
        {
            "id": row["id"], "who": row["speaker"], "text": row["message"],
            "kind": "whisper" if row["whisper"] else kinds.get(row["speaker"], "action"),
        }
        for row in reversed(rows)
    ]


def shared_log(table, db, seat_id: int, *, before: int | None = None) -> list[dict]:
    """The lines with the pictures of their turns."""
    lines, pictures = log_lines(db, seat_id, before=before), part("pictures")
    if pictures:
        pictures.put_in_log(table, db, lines)
    return lines


def _text(value) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(_text(entry) for entry in value)
    return "" if value is None or isinstance(value, dict) else str(value)


def _sheet(person: store.Person) -> dict:
    data = person.open_data
    items = []
    for item in person.items:
        count = item.get("quantity") or 1
        items.append(item["name"] if count == 1 else f"{item['name']} ({count})")
    return {
        "class": _text(data.get("class")), "level": data.get("level"),
        "race": _text(data.get("race")), "hp": person.hp, "hp_max": person.hp_max,
        "ac": data.get("ac"),
        "abilities": {
            key: data[key] for key in ("str", "dex", "con", "int", "wis", "cha") if key in data
        },
        "skills": [skill["name"] for skill in person.skills if skill["proficient"] or skill["expertise"]],
        "items": items, "spells": _text(data.get("spells")),
        "features": _text(data.get("features")),
        # The sheet's own notes may hold the GM's plans.
        "notes": person.public,
    }


def _older_pictures(table, db, oldest: int | None, log: list[dict]) -> dict[int, dict]:
    """For the lines that a page holds from ``oldest`` on, before the ones in ``log``."""
    pictures = part("pictures")
    if not (pictures and log and oldest is not None and oldest < log[0]["id"]):
        return {}
    return {line: picture for line, picture in pictures.in_story(table, db).items()
            if oldest <= line < log[0]["id"]}


def player_state(table, seat, oldest: int | None = None) -> dict:
    now = table.now()  # first, so that nothing between it and the campaign is missed
    pictures, combat = part("pictures"), part("combat")
    images = pictures.for_state(table) if pictures else {"scene": None, "people": {}}
    seats, online = [s for s in table.seats.all() if not table.is_waiting(s)], table.online

    def read(db):
        scene = store.load_scene(db)
        fight = combat.for_state(SimpleNamespace(db=db)) if combat else {}
        effects = fight.get("effects", {})

        def shown(person: store.Person) -> dict:
            return {
                "id": person.id, "name": person.name,
                "condition": condition(person.hp, person.hp_max),
                "picture": images["people"].get(person.id),
                "effects": effects.get(person.id, []),
            }

        party = [p for p in scene.people if p.party]
        mine = [p for p in party if p.id in seat.characters]
        log = shared_log(table, db, seat.id)
        return {
            "campaign": table.number, "seat": {"id": seat.id, "name": seat.name},
            **now,
            "location": scene.location, "exits": scene.exits,
            "place_text": (scene.place or {}).get("public", ""),
            "things": around(scene.things),
            "doors": [{key: door[key] for key in ("name", "to", "state")} for door in scene.doors],
            "mine": [{**shown(p), **_sheet(p), "companion": p.companion} for p in mine],
            "party": [
                {**shown(p), "companion": p.companion, "player": next((s.name for s in seats if p.id in s.characters), "")}
                for p in party if p not in mine
            ],
            "here": [{**shown(p), "text": p.public} for p in scene.visible if not p.party],
            "quests": [
                {"name": q["name"], "text": q["public"]} for q in scene.quests if q["public"]
            ],
            "handouts": [
                {"title": n["title"], "text": n["public"],
                 "picture": images.get("handouts", {}).get(n["id"])}
                for n in scene.notes if n["public"]
            ],
            "known": scene.known,
            "seats": [{"name": s.name, "online": s.id in online} for s in seats],
            "scene_picture": images["scene"], "fight": fight.get("fight"),
            "log": log, "older_pictures": _older_pictures(table, db, oldest, log),
        }

    return table.read(read)
