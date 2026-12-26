"""Finds what matters to a turn: people, places, things, quests, notes, facts and past events.

The index ``table_search`` lies in the campaign file and is made only from what stands there
already, so it can be thrown away and built again at any time. A hit is a pointer: what it means
now is read from the list, never from the text that was indexed. Nothing is added, moved or
proved by a search.

What everybody knows and what only the Game Master knows are different rows. Whoever searches
has to say for whom, and that is part of the query itself. Of people, places and things the
players know what the stories told: a public text may have been rewritten for the next meeting.
"""

from __future__ import annotations

import json
import re

from sakaki_gm.table import past as afar, store, world

PLAYERS, GM = "players", "gm"
ENTRIES, EVENTS = 6, 3
PART = 450  # of a story in which none of the words stands
_WORD = re.compile(r"[^\W_]+")
# Words that say nothing about what somebody means.
_SMALL = frozenset(
    "the and that this these those with from into onto over under then than but not for are was were has have had "
    "his her him she they them their our your you its who what where when why how all any some one two can could "
    "will would should may might must does did done let get got take takes took give gives gave look looks ask asks "
    "tell tells say says said want wants try tries wait waits open opens close closes go goes went walk walks come comes "
    "turn turns stand stands sit sits about there here back out off again very just also "
    "ich und der die das den dem des ein eine einen einem einer mit von auf aus bei nach ist sind war nicht "
    "sie wir ihr ihm ihn sein seine mein meine dass wie wer was wenn dann noch auch zum zur "
    "we he me my it is am be do go so no if in on at to of or as by up us an ok oh ah hm "
    "er es wo da ja zu im ob um du".split())


def ensure(db) -> None:
    columns = [row["name"] for row in db.execute("PRAGMA table_info(table_search)")]
    if columns and columns != ["title", "body", "told", "key", "secret"]:
        db.execute("DROP TABLE table_search")  # of another version, and all of it can be made again
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS table_search USING fts5("
               "title, body, told, key UNINDEXED, secret UNINDEXED, tokenize='porter unicode61 remove_diacritics 2')")


# --- the index --------------------------------------------------------------------


def _events(db) -> dict[int, dict]:
    """The past as everybody read it: an action, what the dice made of it, and the story.
    What did not count in an action is left out, as in the story so far."""
    turns = {row["log_id"]: row for row in db.execute(
        "SELECT l.log_id, l.place, t.action, t.outcome FROM table_tellings l "
        "JOIN table_turns t ON t.id = l.turn_id WHERE t.status='done'")}
    # From before the log lines were noted down.
    older = {row["story"]: row for row in db.execute(
        "SELECT story, '' AS place, action, outcome FROM table_turns WHERE status='done' "
        "AND id NOT IN (SELECT turn_id FROM table_tellings)")}
    found, said = {}, []
    for line in db.execute("SELECT id, speaker, message FROM log WHERE visibility='table' "
                           "AND speaker NOT IN ('System', 'Dice') ORDER BY id"):
        if line["speaker"] != "GM":
            said.append((line["speaker"], line["message"]))
            continue
        turn, truth = turns.get(line["id"]) or older.get(line["message"]), ""
        if turn:
            outcome = json.loads(turn["outcome"])
            truth, does = store._truth(outcome), outcome.get("does")
            if does is not None and said and said[-1][1] == turn["action"]:
                said[-1] = said[-1][0], does or "(acts)"
        found[line["id"]] = {
            "place": turn["place"] if turn else "", "truth": truth, "told": line["message"] or "",
            "action": " ".join(f"{who}: {what}" for who, what in said)}
        said = []
    return found


def _rows(db) -> dict[tuple[str, int], tuple[str, str, str]]:
    """Every row that the index has to have, by its key and whether it is a secret."""
    found = {}

    def add(kind: str, ref, title, body="", secret: bool = True, told: str = "") -> None:
        found[f"{kind}:{ref}", int(secret)] = str(title or ""), str(body or ""), told

    public = {(row["kind"], row["ref"]): row["text"] for row in db.execute("SELECT * FROM table_public")}
    for row in db.execute("SELECT id, name, campaign_role, data FROM characters"):
        notes = store.read_sheet(row["data"]).get("notes") or ""
        add("person", row["id"], row["name"], f"{row['campaign_role']} {notes}")
    bags = {row["to_object_id"] for row in db.execute(
        "SELECT to_object_id, properties FROM object_links WHERE relation='contains'")
        if store.read_sheet(row["properties"]).get("role") == "inventory"}
    kinds = dict(db.execute("SELECT from_object_id, to_object_id FROM object_links WHERE relation='instance_of'").fetchall())
    objects = {row["object_id"]: row for row in db.execute(
        "SELECT object_id, name, object_type, description, properties FROM objects")}
    for ref, row in objects.items():
        if row["object_type"] in ("item_instance", "container"):
            sheet, kind = store.read_sheet(row["properties"]), objects.get(kinds.get(ref), row)
            if "gone" in sheet or ref in bags:
                continue
            name = sheet.get("name") or kind["name"]
            add("thing", ref, name, sheet.get("description") or row["description"] or kind["description"])
        elif row["object_type"] not in ("item", "character", world.DOOR) and ref != world.NOWHERE:
            add("place", ref, row["name"], row["description"])

    for kind, table, title, body in (("quest", "quests", "name", "description"), ("note", "notes", "title", "content")):
        for row in db.execute(f"SELECT id, {title} AS title, {body} AS body FROM {table}"):
            add(kind, row["id"], row["title"], row["body"])
            if text := public.get((kind, str(row["id"]))):
                add(kind, row["id"], row["title"], text, secret=False)
    for row in db.execute("SELECT id, text, revealed_turn FROM table_facts"):
        add("fact", row["id"], "", row["text"], secret=row["revealed_turn"] is None)
    for ref, event in _events(db).items():
        add("event", ref, event["place"], f"{event['action']} {event['truth']}", secret=False,
            told=event["told"])
    return found


def _things(db) -> list[tuple[world.Held, str]]:
    """Every thing with the person or place that has it in the end."""
    now = world.look(db, [])
    above = now.above()
    return [(held, now.root(held.holder, above)) for held in now.things]


def refresh(db) -> int:
    """Bring the index to what the campaign says now, and write only what differs. Gives how many
    rows that was. Part of a larger transaction."""
    want, wrong = _rows(db), []
    for row in db.execute("SELECT rowid, title, body, told, key, secret FROM table_search"):
        if want.get((row["key"], row["secret"])) == (row["title"], row["body"], row["told"]):
            del want[row["key"], row["secret"]]
        else:
            wrong.append((row["rowid"],))
    db.executemany("DELETE FROM table_search WHERE rowid=?", wrong)
    db.executemany("INSERT INTO table_search (key, secret, title, body, told) VALUES (?, ?, ?, ?, ?)",
                   [(*key, *texts) for key, texts in want.items()])
    return len(wrong) + len(want)


# --- asking -------------------------------------------------------------------------


def _query(text: str) -> str:
    words = dict.fromkeys(w.lower() for w in _WORD.findall(text) if w.lower() not in _SMALL and (
        len(w) > 2 or len(w) == 2 and w[0].isupper() or w[0] > "\u2e7f"))  # "Bo" and "李"
    return " OR ".join(f'"{word}"' for word in list(words)[:40])


def find(db, text: str, *, whom: str, limit: int = 60) -> list[tuple[str, str]]:
    """What fits the words of a text best, as kind and id. ``whom``: ``PLAYERS`` find only what
    everybody knows, the ``GM`` finds everything."""
    if whom not in (PLAYERS, GM):
        raise ValueError(f"Search for whom? Not for {whom!r}.")
    if not (query := _query(text)):
        return []
    rows = db.execute(
        "SELECT key FROM table_search WHERE table_search MATCH ? AND (secret=0 OR ?) "
        "ORDER BY bm25(table_search, 3.0, 1.0, 1.0), rowid LIMIT ?",
        (query, int(whom == GM), limit)).fetchall()
    return list(dict.fromkeys(tuple(row["key"].split(":", 1)) for row in rows))


def _part(db, text: str, ref: str) -> str:
    """The part of a past story that these words are about."""
    if not (query := _query(text)):
        return ""
    row = db.execute("SELECT snippet(table_search, 2, '', '', ' ... ', 60) FROM table_search "
                     "WHERE table_search MATCH ? AND key=? AND secret=0", (query, f"event:{ref}")).fetchone()
    return row[0] if row else ""


def remember(db, scene: store.Scene, action: str, meaning=None) -> None:
    """Look up what an action may be about and put it on the scene, for each of the two.
    With a ``Meaning`` also past events that say nearly the same in other words."""
    if db.in_transaction:
        raise RuntimeError("Look things up before the turn is saved.")
    with db:
        refresh(db)  # the Game Master or the desk may have changed something
    # "I give it to her" names nothing. Then it is about what was told last.
    last = next((line["message"] for line in reversed(scene.lines) if line["speaker"] == "GM"), "")
    past, things = _events(db), {held.thing: (held, holder) for held, holder in _things(db)}
    shown = min((line["id"] for line in scene.lines), default=0)
    meant = afar.like(db, {ref: event for ref, event in past.items() if ref < shown}, action, meaning)
    for whom in (PLAYERS, GM):
        about = action if (hits := find(db, action, whom=whom)) else last
        hits = hits or find(db, last, whom=whom)
        if meant:
            events = [int(ref) for kind, ref in hits if kind == "event"]
            # What only the last story names comes after what the action itself means.
            events = afar.together(events, meant) if about == action else list(dict.fromkeys(meant + events))
            hits = [hit for hit in hits if hit[0] != "event"] + [("event", str(ref)) for ref in events]
        scene.hits[whom] = hits
        scene.looked_up[whom] = _entries(db, scene, hits, whom, past, things, about)


def _entries(db, scene, hits, whom: str, past: dict, things: dict, about: str) -> dict[str, list[dict]]:
    """What the list says now about the best hits that are not before everybody's eyes anyway."""
    records, events = [], []
    shown = min((line["id"] for line in scene.lines), default=None)
    people = {f"person {p.id}": p.name for p in scene.people}
    for kind, ref in hits:
        entry = None
        if kind == "event":
            event = past.get(int(ref))
            if event and shown is not None and int(ref) < shown and len(events) < EVENTS:
                events.append({**{key: value for key, value in event.items() if value}, "part": _part(db, about, ref) or event["told"][:PART]})
            continue
        if kind == "place" and ref != (scene.place or {}).get("object_id"):
            row = db.execute("SELECT name, description FROM objects WHERE object_id=?", (ref,)).fetchone()
            entry = {"place": row["name"], "gm_notes": row["description"]}
        elif kind == "thing" and ref in things:
            held, holder = things[ref]
            owner = scene.by_id(int(holder[7:])) if holder.startswith("person ") else None
            if not (owner and owner.party):  # those stand on the sheets
                entry = {"thing": held.name, "with": people.get(holder), "amount": held.amount,
                         "lies": holder if holder.startswith("at ") and holder != "at " else None}
        elif kind == "fact":
            row = db.execute("SELECT text FROM table_facts WHERE id=? AND revealed_turn IS NOT NULL", (int(ref),)).fetchone()
            if row and row["text"] not in scene.known:
                entry = {"known": row["text"]}
        entry = {key: value for key, value in (entry or {}).items() if value}
        if (len(entry) > 1 or "known" in entry) and len(records) < ENTRIES:  # a mere name helps nobody
            records.append(entry)
    return {"records": records, "earlier": events}
