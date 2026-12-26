"""Finds what matters to a turn: people, places, things, quests, notes, facts and past events.

The index ``table_search`` lies in the campaign file and is made only from what stands there
already, so it can be thrown away and built again at any time. A hit is a pointer: what it means
now is read from the list, never from the text that was indexed. Nothing is added, moved or
proved by a search.

What everybody knows and what only the Game Master knows are different rows. Whoever searches
has to say for whom, and that is part of the query itself.
"""

from __future__ import annotations

import json
import re

from sakaki_gm.table import store, world

PLAYERS, GM = "players", "gm"
ENTRIES, EVENTS = 6, 3
_WORD = re.compile(r"[^\W_]+")
# Words that say nothing about what somebody means.
_SMALL = frozenset(
    "the and that this these those with from into onto over under then than but not for are was were has have had "
    "his her him she they them their our your you its who what where when why how all any some one two can could "
    "will would should may might must does did done let get got take takes took give gives gave look looks ask asks "
    "tell tells say says said want wants try tries about there here back out off again very just also "
    "ich und der die das den dem des ein eine einen einem einer mit von auf aus bei nach ist sind war nicht "
    "sie wir ihr ihm ihn sein seine mein meine dass wie wer was wenn dann noch auch zum zur".split())


def ensure(db) -> None:
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS table_search USING fts5("
               "title, body, key UNINDEXED, secret UNINDEXED, tokenize='porter unicode61 remove_diacritics 2')")


# --- the index --------------------------------------------------------------------


def _known_people(db) -> dict[int, str]:
    """Whom the players have met, by the name they know. A new name of the Game Master's is a secret
    until they see that person again."""
    here, party = world.party_place(db), world.party_ids(db)
    names = {row["id"]: row["name"] for row in db.execute("SELECT id, name FROM characters")}
    view = party | {who for who, spot in world.spots(db).items()
                    if spot.place == here and not (spot.away or spot.hidden)}
    known = dict(db.execute("SELECT character_id, name FROM table_met").fetchall())
    known |= {who: names[who] for who in view if who in names}
    for row in db.execute("SELECT character_id, name, label FROM table_labels"):
        if row["name"] == names.get(row["character_id"]) or row["character_id"] not in known:
            known[row["character_id"]] = row["label"]
    return {who: name for who, name in known.items() if who in names}


def _events(db) -> dict[int, dict]:
    """The past as everybody read it: an action, what the dice made of it, and the story.
    What did not count in an action is left out, as in the story so far."""
    turns = {row["log_id"]: row for row in db.execute(
        "SELECT l.log_id, l.place, t.action, t.outcome FROM table_tellings l "
        "JOIN table_turns t ON t.id = l.turn_id WHERE t.status='done'")}
    found, said = {}, []
    for line in db.execute("SELECT id, speaker, message FROM log WHERE visibility='table' "
                           "AND speaker NOT IN ('System', 'Dice') ORDER BY id"):
        if line["speaker"] != "GM":
            said.append((line["speaker"], line["message"]))
            continue
        turn, truth = turns.get(line["id"]), ""
        if turn:
            outcome = json.loads(turn["outcome"])
            truth, does = store._truth(outcome), outcome.get("does")
            if does is not None and said and said[-1][1] == turn["action"]:
                said[-1] = said[-1][0], does or "(acts)"
        found[line["id"]] = {
            "place": turn["place"] if turn else "", "truth": truth, "told": line["message"],
            "action": " ".join(f"{who}: {what}" for who, what in said)}
        said = []
    return found


def _rows(db) -> dict[tuple[str, int], tuple[str, str]]:
    """Every row that the index has to have, by its key and whether it is a secret."""
    found = {}

    def add(kind: str, ref, title, body="", secret: bool = True) -> None:
        found[f"{kind}:{ref}", int(secret)] = str(title or ""), str(body or "")

    public = {(row["kind"], row["ref"]): row["text"] for row in db.execute("SELECT * FROM table_public")}
    known = _known_people(db)
    for row in db.execute("SELECT id, name, campaign_role, data FROM characters"):
        notes = store.read_sheet(row["data"]).get("notes") or ""
        add("person", row["id"], row["name"], f"{row['campaign_role']} {notes}")
        if row["id"] in known:
            add("person", row["id"], known[row["id"]], public.get(("character", str(row["id"]))), secret=False)

    been = {world._same(place) for place in store.places_been(db)} | {world._same(world.world_value(db, "location", ""))}
    party = world.party_ids(db)
    held = {held.thing for held, holder in _things(db) if holder.startswith("person ") and int(holder[7:]) in party}
    kinds = dict(db.execute("SELECT from_object_id, to_object_id FROM object_links WHERE relation='instance_of'").fetchall())
    objects = {row["object_id"]: row for row in db.execute(
        "SELECT object_id, name, object_type, description, properties FROM objects")}
    for ref, row in objects.items():
        if row["object_type"] in ("item_instance", "container"):
            sheet, kind = store.read_sheet(row["properties"]), objects.get(kinds.get(ref), row)
            if "gone" in sheet or sheet.get("role") == "inventory":
                continue
            name = sheet.get("name") or kind["name"]
            add("thing", ref, name, sheet.get("description") or row["description"] or kind["description"])
            if ref in held:
                add("thing", ref, name, secret=False)
        elif row["object_type"] not in ("item", "character") and ref != world.NOWHERE:
            add("place", ref, row["name"], row["description"])
            if world._same(row["name"]) in been:
                add("place", ref, row["name"], public.get(("place", ref)), secret=False)

    for kind, table, title, body in (("quest", "quests", "name", "description"), ("note", "notes", "title", "content")):
        for row in db.execute(f"SELECT id, {title} AS title, {body} AS body FROM {table}"):
            add(kind, row["id"], row["title"], row["body"])
            if text := public.get((kind, str(row["id"]))):
                add(kind, row["id"], row["title"], text, secret=False)
    for row in db.execute("SELECT id, text, revealed_turn FROM table_facts"):
        add("fact", row["id"], "", row["text"], secret=row["revealed_turn"] is None)
    for ref, event in _events(db).items():
        add("event", ref, event["place"], f"{event['action']} {event['truth']} {event['told']}", secret=False)
    return found


def _things(db) -> list[tuple[world.Held, str]]:
    """Every thing with the person or place that has it in the end."""
    now = world.look(db, [])
    return [(held, now.root(held.holder)) for held in now.things]


def refresh(db) -> int:
    """Bring the index to what the campaign says now, and write only what differs. Gives how many
    rows that was. Part of a larger transaction."""
    want, wrong = _rows(db), []
    for row in db.execute("SELECT rowid, title, body, key, secret FROM table_search"):
        if want.get((row["key"], row["secret"])) == (row["title"], row["body"]):
            del want[row["key"], row["secret"]]
        else:
            wrong.append((row["rowid"],))
    db.executemany("DELETE FROM table_search WHERE rowid=?", wrong)
    db.executemany("INSERT INTO table_search (key, secret, title, body) VALUES (?, ?, ?, ?)",
                   [(*key, *texts) for key, texts in want.items()])
    return len(wrong) + len(want)


# --- asking -------------------------------------------------------------------------


def find(db, text: str, *, whom: str, limit: int = 60) -> list[tuple[str, str]]:
    """What fits the words of a text best, as kind and id. ``whom``: ``PLAYERS`` find only what
    everybody knows, the ``GM`` finds everything."""
    if whom not in (PLAYERS, GM):
        raise ValueError(f"Search for whom? Not for {whom!r}.")
    words = dict.fromkeys(w for w in _WORD.findall(text.casefold()) if len(w) > 2 and w not in _SMALL)
    if not words:
        return []
    rows = db.execute(
        "SELECT key FROM table_search WHERE table_search MATCH ? AND (secret=0 OR ?) "
        "ORDER BY bm25(table_search, 3.0, 1.0), rowid LIMIT ?",
        (" OR ".join(f'"{word}"' for word in list(words)[:40]), int(whom == GM), limit)).fetchall()
    return list(dict.fromkeys(tuple(row["key"].split(":", 1)) for row in rows))


def remember(db, scene: store.Scene, action: str) -> None:
    """Look up what an action may be about and put it on the scene, for each of the two."""
    if db.in_transaction:
        raise RuntimeError("Look things up before the turn is saved.")
    with db:
        refresh(db)  # the Game Master or the desk may have changed something
    # "I give it to her" names nothing. Then it is about what was told last.
    last = next((line["message"] for line in reversed(scene.lines) if line["speaker"] == "GM"), "")
    past, things = _events(db), {held.thing: (held, holder) for held, holder in _things(db)}
    for whom in (PLAYERS, GM):
        hits = find(db, action, whom=whom) or find(db, last, whom=whom)
        scene.hits[whom] = hits
        scene.looked_up[whom] = _entries(db, scene, hits, whom, past, things)


def _entries(db, scene, hits, whom: str, past: dict, things: dict) -> dict[str, list[dict]]:
    """What the list says now about the best hits that are not before everybody's eyes anyway."""
    known, records, events = _known_people(db), [], []
    shown = min((line["id"] for line in scene.lines), default=None)
    people = {f"person {p.id}": p.name for p in scene.people}
    for kind, ref in hits:
        entry = None
        if kind == "event":
            event = past.get(int(ref))
            if event and shown is not None and int(ref) < shown and len(events) < EVENTS:
                events.append({key: value for key, value in event.items() if value})
            continue
        if kind == "person":
            person = scene.by_id(int(ref))
            if person and not (person.party or person.visible) and whom == PLAYERS and int(ref) in known:
                entry = {"person": known[int(ref)], "known": person.public}
        elif kind == "place" and ref != (scene.place or {}).get("object_id"):
            row = db.execute("SELECT name, description FROM objects WHERE object_id=?", (ref,)).fetchone()
            entry = {"place": row["name"], "known": store.public_text(db, "place", ref),
                     **({"gm_notes": row["description"]} if whom == GM else {})}
        elif kind == "thing" and whom == GM and ref in things:
            held, holder = things[ref]
            owner = scene.by_id(int(holder[7:])) if holder.startswith("person ") else None
            if not (owner and owner.party):  # those stand on the sheets
                entry = {"thing": held.name, **({"with": people[holder]} if holder in people else {
                    "lies": holder}), "amount": held.amount}
        elif kind == "fact":
            row = db.execute("SELECT text FROM table_facts WHERE id=? AND revealed_turn IS NOT NULL", (int(ref),)).fetchone()
            if row and row["text"] not in scene.known:
                entry = {"known": row["text"]}
        entry = {key: value for key, value in (entry or {}).items() if value}
        if (len(entry) > 1 or "known" in entry) and len(records) < ENTRIES:  # a mere name helps nobody
            records.append(entry)
    return {"records": records, "earlier": events}
