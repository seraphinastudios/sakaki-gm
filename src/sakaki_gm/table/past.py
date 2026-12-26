"""Finds past events that mean nearly what an action says, although no word is the same.

A help beside the words of ``search``. It sees only what everybody read, and only events that no longer
stand in the story before everybody's eyes. When the embedding model does not answer, the words alone do.
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
import time
from array import array
from contextlib import suppress
from weakref import WeakKeyDictionary

from sakaki_gm.table.meaning import Meaning, nearest
from sakaki_gm.table.teller import NoAnswer

MOST = 10
# "I sit down" is about as near to one event as to any other. What an action is about stands out from the
# rest. The likeness itself says little, because each model has its own scale, so it is counted in standard
# deviations. The best of many stands out by chance alone, and the more the longer a campaign is: this much
# more than chance it has to be.
MORE_THAN_CHANCE = 0.2
FEWEST = 10  # among fewer events nothing can stand out like that
AT_ONCE, SECONDS = 32, 2  # a long campaign from before gets its vectors in several turns
_asked: WeakKeyDictionary[Meaning, tuple[str, list[float]]] = WeakKeyDictionary()  # a turn looks twice


def like(db, events: dict[int, dict], action: str, meaning: Meaning | None) -> list[int]:
    """The ids of the ``events`` that an action seems to be about, the best first."""
    if meaning is None or len(events) < FEWEST:
        return []
    texts = {ref: f"{event['action']} {event['told']}".strip() for ref, event in events.items()}
    marks = {ref: _mark(meaning.model, text) for ref, text in texts.items()}
    try:
        asked = _asked.get(meaning, ("", []))
        if asked[0] != action:
            asked = _asked[meaning] = action, meaning.of([action], asked=True)[0]
        vectors = _vectors(db, texts, marks, meaning, len(asked[1]))
    except NoAnswer:
        return []
    known = [ref for ref in events if marks[ref] in vectors]
    if len(known) < FEWEST:
        return []
    near = nearest(asked[1], [vectors[marks[ref]] for ref in known], len(known))
    middle = math.fsum(one for _n, one in near) / len(near)
    spread = math.sqrt(math.fsum((one - middle) ** 2 for _n, one in near) / len(near))
    least = by_chance(len(near)) + MORE_THAN_CHANCE
    return [known[n] for n, one in near[:MOST] if spread and (one - middle) / spread >= least]


def by_chance(many: int) -> float:
    """By how many standard deviations the best of so many stands out when none of them fits."""
    root = math.sqrt(2 * math.log(many))
    return root - (math.log(math.log(many)) + math.log(4 * math.pi)) / (2 * root)


def together(words: list[int], meant: list[int]) -> list[int]:
    """One list from two, the best first: what stands high in both comes before what stands high in one."""
    worth: dict[int, float] = {}
    for found in (words, meant):
        for place, ref in enumerate(found):
            worth[ref] = worth.get(ref, 0) + 1 / (10 + place)
    return sorted(worth, key=lambda ref: -worth[ref])


def _mark(model: str, text: str) -> str:
    return hashlib.sha256(f"{model}\n{text}".encode()).hexdigest()


def _vectors(db, texts: dict[int, str], marks: dict[int, str], meaning: Meaning, length: int) -> dict[str, array]:
    """The vector of every event that has one. Those that are new are asked for, the newest first, and each
    lot is kept at once, so that a slow server gets there too."""
    kept = {mark: array("f", vector) for mark, vector in db.execute("SELECT mark, vector FROM table_vectors")}
    wanted = set(marks.values())
    gone = [mark for mark, vector in kept.items() if mark not in wanted or len(vector) != length]
    for mark in gone:  # corrected, or from another model of the same name
        del kept[mark]
    new = list({marks[ref]: texts[ref] for ref in sorted(texts, reverse=True) if marks[ref] not in kept}.items())
    end = time.monotonic() + SECONDS
    while new:
        lot, new = new[:AT_ONCE], new[AT_ONCE:]
        try:
            vectors = meaning.of([text for _mark, text in lot])
        except NoAnswer:
            break
        found = {mark: array("f", vector) for (mark, _text), vector in zip(lot, vectors, strict=True)}
        if any(len(vector) != length for vector in found.values()):
            break
        kept.update(found)
        with suppress(sqlite3.OperationalError), db:  # busy: the next turn asks again
            db.executemany("DELETE FROM table_vectors WHERE mark=?", [(mark,) for mark in gone])
            db.executemany("INSERT OR REPLACE INTO table_vectors (mark, vector) VALUES (?, ?)",
                           [(mark, vector.tobytes()) for mark, vector in found.items()])
        if time.monotonic() >= end:
            break
    return kept
