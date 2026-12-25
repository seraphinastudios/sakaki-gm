"""What the table keeps in a campaign file: scene, secrets, turns and undo.

The tables here are the table's own (``table_*``). They are created on demand
and leave the desk's numbered migrations alone.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from sakaki_gm.campaign_roles import (
    HOSTILE_ROLE_TOKENS,
    is_allyish_campaign_role,
    is_playerish_campaign_role,
    role_has_any,
)
from sakaki_gm.campaigns import restore_campaign_from_backup
from sakaki_gm.character_db import _is_design_scaffold
from sakaki_gm.gm import _resolve_location_object, world_value
from sakaki_gm.item_db import get_character_items
from sakaki_gm.object_graph_db import get_navigation_exits
from sakaki_gm.seat_db import character_recorded_places
from sakaki_gm.skill_db import get_character_skills

PUBLIC_KINDS = ("character", "place", "quest", "note", "world")
STORY_LINES = 20
SNAPSHOTS_KEPT = 10

# Bookkeeping that may change after a turn without anybody losing work.
_NOT_COMPARED = frozenset({"desk_occupancy", "session_state", "table_recap"})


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
        revealed_turn INTEGER
    );
    CREATE TABLE IF NOT EXISTS table_scene (
        character_id INTEGER PRIMARY KEY
            REFERENCES characters(id) ON DELETE CASCADE,
        visible INTEGER NOT NULL DEFAULT 1,
        attacked INTEGER NOT NULL DEFAULT 0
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
    CREATE TABLE IF NOT EXISTS table_whispers (
        log_id INTEGER PRIMARY KEY REFERENCES log(id) ON DELETE CASCADE,
        seat_id INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS table_recap (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        text TEXT NOT NULL,
        through_log_id INTEGER NOT NULL
    );
    """)


# --- secrets -----------------------------------------------------------------


def set_public_text(db, kind: str, ref, text: str) -> None:
    """Say what the players may know. Everything else stays with the GM."""
    if kind not in PUBLIC_KINDS:
        raise ValueError(f"Unknown kind: {kind}")
    with db:
        if text.strip():
            db.execute(
                "INSERT OR REPLACE INTO table_public (kind, ref, text) VALUES (?, ?, ?)",
                (kind, str(ref), text.strip()),
            )
        else:
            db.execute(
                "DELETE FROM table_public WHERE kind=? AND ref=?", (kind, str(ref))
            )


def public_text(db, kind: str, ref) -> str:
    row = db.execute(
        "SELECT text FROM table_public WHERE kind=? AND ref=?", (kind, str(ref))
    ).fetchone()
    return row["text"] if row else ""


def add_fact(db, text: str) -> int:
    """A secret the referee may release, on its own or through a roll."""
    if not text.strip():
        raise ValueError("A fact needs text.")
    with db:
        return db.execute(
            "INSERT INTO table_facts (text) VALUES (?)", (text.strip(),)
        ).lastrowid


def set_present(db, character_id: int, *, visible: bool = True) -> None:
    with db:
        db.execute(
            "INSERT OR REPLACE INTO table_scene (character_id, visible) VALUES (?, ?)",
            (character_id, int(visible)),
        )


def set_absent(db, character_id: int) -> None:
    with db:
        db.execute("DELETE FROM table_scene WHERE character_id=?", (character_id,))


# --- the scene ---------------------------------------------------------------


@dataclass
class Person:
    id: int
    name: str
    role: str
    data: dict
    party: bool
    here: bool
    visible: bool
    hostile: bool = False
    public: str = ""
    items: list = field(default_factory=list)
    skills: list = field(default_factory=list)
    place: str = ""

    @property
    def hp(self) -> int | None:
        return _whole(self.data.get("hp_current", self.data.get("hp")))

    @property
    def hp_max(self) -> int | None:
        return _whole(self.data.get("hp_max", self.data.get("max_hp")))

    @property
    def down(self) -> bool:
        return self.hp is not None and self.hp <= 0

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
    quests: list[dict]
    notes: list[dict]
    world: str
    world_public: str
    recap: str
    lines: list[dict]

    def by_name(self, name: str) -> Person | None:
        return next((p for p in self.people if p.name == name), None)

    def by_id(self, person_id: int) -> Person | None:
        return next((p for p in self.people if p.id == person_id), None)

    @property
    def visible(self) -> list[Person]:
        return [p for p in self.people if p.visible]

    def just_described(self, person: Person) -> bool:
        """The last two stories named this person, so the players see them here."""
        stories = [line["message"] for line in self.lines if line["speaker"] == "GM"][-2:]
        first = person.name.split()[0] if person.name.split() else ""
        names = [person.name, *([first] if len(first) > 2 else [])]
        return any(
            re.search(rf"\b{re.escape(name)}\b", story, re.IGNORECASE)
            for name in names for story in stories
        )


def _whole(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def public_lines(db, *, after: int = 0, limit: int | None = None) -> list[dict]:
    """Story lines everybody at the table may read, oldest first.

    Whispers are stored as GM lines, so they never appear here.
    """
    rows = db.execute(
        "SELECT id, speaker, message FROM log "
        "WHERE visibility='table' AND speaker NOT IN ('System', 'Dice') AND id > ? "
        "ORDER BY id DESC LIMIT ?",
        (after, -1 if limit is None else limit),
    ).fetchall()
    return [dict(row) for row in reversed(rows)]


def load_scene(db) -> Scene:
    location = world_value(db, "location", "")
    location = location.strip() if isinstance(location, str) else ""
    place = _resolve_location_object(db, location)
    exits = []
    if place is not None:
        exits = sorted({
            row["target"]["name"]
            for row in get_navigation_exits(db, place["object_id"])
        })
        place = {**place, "public": public_text(db, "place", place["object_id"])}
    present = {
        row["character_id"]: row
        for row in db.execute("SELECT character_id, visible, attacked FROM table_scene")
    }
    people = []
    for row in db.execute(
        "SELECT id, name, data, campaign_role, object_id FROM characters ORDER BY id"
    ).fetchall():
        try:
            data = json.loads(row["data"])
        except (TypeError, json.JSONDecodeError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        if _is_design_scaffold(data):
            continue
        party = is_playerish_campaign_role(row["campaign_role"]) or (
            is_allyish_campaign_role(row["campaign_role"])
        )
        places = character_recorded_places(db, row["object_id"])
        on_scene = present.get(row["id"])
        people.append(Person(
            id=row["id"],
            name=row["name"],
            role=row["campaign_role"],
            data=data,
            party=party,
            here=party or on_scene is not None,
            visible=party or bool(on_scene and on_scene["visible"]),
            hostile=not party and (
                role_has_any(row["campaign_role"], HOSTILE_ROLE_TOKENS)
                or bool(on_scene and on_scene["attacked"])
            ),
            public=public_text(db, "character", row["id"]),
            items=get_character_items(db, row["id"]),
            skills=[dict(skill) for skill in get_character_skills(db, row["id"])],
            place=places[0]["name"] if places else "",
        ))
    recap = db.execute("SELECT text FROM table_recap WHERE id=1").fetchone()
    world = world_value(db, "prompt", "")
    return Scene(
        location=location,
        place=place,
        exits=exits,
        people=people,
        facts={
            f"F{row['id']}": row["text"]
            for row in db.execute(
                "SELECT id, text FROM table_facts WHERE revealed_turn IS NULL ORDER BY id"
            )
        },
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
        row["name"]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        if row["name"] not in _NOT_COMPARED
    ]
    result = {}
    for name in names:
        digest = hashlib.sha256()
        quoted = '"' + name.replace('"', '""') + '"'
        for row in sorted(repr(tuple(row)) for row in db.execute(f"SELECT * FROM {quoted}")):
            digest.update(row.encode())
        result[name] = digest.hexdigest()
    return result


class Snapshots:
    """A copy of the campaign before each turn, next to the campaign file."""

    def __init__(self, db, db_path):
        self.db = db
        self.db_path = Path(db_path).resolve()
        self.directory = self.db_path.parent / "turns" / self.db_path.stem

    def _path(self, turn_id: int) -> Path:
        return self.directory / f"turn-{turn_id}.db"

    def take(self, turn_id: int) -> None:
        import sqlite3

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
        path.with_suffix(".json").unlink(missing_ok=True)
        for old in self.turn_ids()[:-SNAPSHOTS_KEPT]:
            self.drop(old)

    def turn_ids(self) -> list[int]:
        return sorted(
            int(path.stem.removeprefix("turn-"))
            for path in self.directory.glob("turn-*.db")
        )

    def drop(self, turn_id: int) -> None:
        self._path(turn_id).unlink(missing_ok=True)
        self._path(turn_id).with_suffix(".json").unlink(missing_ok=True)

    def mark_done(self, turn_id: int) -> None:
        self._path(turn_id).with_suffix(".json").write_text(
            json.dumps(_fingerprint(self.db)), encoding="utf-8"
        )

    def changed_since(self, turn_id: int) -> list[str] | None:
        """Tables edited after the turn was saved; None when that is unknown."""
        try:
            before = json.loads(
                self._path(turn_id).with_suffix(".json").read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            return None
        now = _fingerprint(self.db)
        return sorted(
            name for name in before.keys() | now.keys()
            if before.get(name) != now.get(name)
        )

    def exists(self, turn_id: int) -> bool:
        return self._path(turn_id).is_file()

    def restore(self, turn_id: int) -> None:
        restore_campaign_from_backup(self.db, self.db_path, self._path(turn_id))
        self.drop(turn_id)
