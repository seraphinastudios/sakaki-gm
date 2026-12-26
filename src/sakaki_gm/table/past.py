"""Finds past events that mean nearly what an action says, although no word is the same.

A help beside the words of ``search``. It sees only what everybody read, and only events that no longer
stand in the story before everybody's eyes. When the embedding model does not answer, the words alone do.
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
from array import array
from contextlib import suppress

from sakaki_gm.table.meaning import Meaning, nearest
from sakaki_gm.table.teller import NoAnswer

MOST = 10
# "I sit down" is about as near to one event as to any other. What an action is about stands out from
# the rest, by so many standard deviations. The likeness itself says little: each model has its own scale.
STANDS_OUT = 2.25
FEWEST = 10  # among fewer events nothing can stand out like that
AT_ONCE = 256  # a long campaign from before gets its vectors in several turns


def like(db, events: dict[int, dict], action: str, meaning: Meaning | None) -> list[int]:
    """The ids of the ``events`` that an action seems to be about, the best first."""
    if meaning is None or len(events) < FEWEST:
        return []
    marks = {ref: _mark(meaning.model, text) for ref, text in _texts(events).items()}
    try:
        vectors = _vectors(db, _texts(events), marks, meaning)
        known = [ref for ref in events if marks[ref] in vectors]
        if len(known) < FEWEST:
            return []
        near = nearest(meaning.of([action], asked=True)[0], [vectors[marks[ref]] for ref in known], len(known))
    except (NoAnswer, ValueError):  # another model of the same name may give vectors of another length
        return []
    middle = math.fsum(one for _n, one in near) / len(near)
    spread = math.sqrt(math.fsum((one - middle) ** 2 for _n, one in near) / len(near))
    return [known[n] for n, one in near[:MOST] if spread and (one - middle) / spread >= STANDS_OUT]


def together(words: list[int], meant: list[int]) -> list[int]:
    """One list from two, the best first: what stands high in both comes before what stands high in one."""
    worth: dict[int, float] = {}
    for found in (words, meant):
        for place, ref in enumerate(found):
            worth[ref] = worth.get(ref, 0) + 1 / (10 + place)
    return sorted(worth, key=lambda ref: -worth[ref])


def _texts(events: dict[int, dict]) -> dict[int, str]:
    return {ref: f"{event['action']} {event['told']}".strip() for ref, event in events.items()}


def _mark(model: str, text: str) -> str:
    return hashlib.sha256(f"{model}\n{text}".encode()).hexdigest()


def _vectors(db, texts: dict[int, str], marks: dict[int, str], meaning: Meaning) -> dict[str, array]:
    """The vector of every event that has one. Those that are new are asked for, the newest first."""
    kept = {row[0]: array("f", row[1]) for row in db.execute("SELECT mark, vector FROM table_vectors")}
    new = {marks[ref]: texts[ref] for ref in sorted(texts, reverse=True) if marks[ref] not in kept}
    new = dict(list(new.items())[:AT_ONCE])
    if new:
        found = {mark: array("f", vector) for mark, vector in zip(new, meaning.of(list(new.values())), strict=True)}
        gone = [(mark,) for mark in kept if mark not in set(marks.values())]
        kept.update(found)
        with suppress(sqlite3.OperationalError), db:  # busy: the next turn asks again
            db.executemany("DELETE FROM table_vectors WHERE mark=?", gone)
            db.executemany("INSERT OR REPLACE INTO table_vectors (mark, vector) VALUES (?, ?)",
                           [(mark, vector.tobytes()) for mark, vector in found.items()])
    return kept
