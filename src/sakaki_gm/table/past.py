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
# deviations. The best of many stands out by chance alone, and the more the longer a campaign is.
STANDS_OUT = 2.25  # at least
# How often an event may be shown for an action that is about none. That does little harm, and to forget
# what an action is about does more.
BY_CHANCE = 0.3
FEWEST = 10  # among fewer events nothing can stand out like that
# A long campaign from before gets its vectors in several turns: each request counts towards the limit
# of the key, and nobody should wait for them.
AT_ONCE, LOTS, QUICK = 32, 2, 0.5
_asked: WeakKeyDictionary[Meaning, tuple[str, list[float]]] = WeakKeyDictionary()  # a turn looks twice


def like(db, events: dict[int, dict], action: str, meaning: Meaning | None) -> list[int]:
    """The ids of the ``events`` that an action seems to be about, the best first."""
    if meaning is None or not action.strip() or len(events) < FEWEST:
        return []
    texts = {ref: f"{event['action']} {event['told']}".strip() for ref, event in events.items()}
    marks = {ref: _mark(meaning.model, text) for ref, text in texts.items()}
    try:
        asked = _asked.get(meaning, ("", []))
        first = asked[0] != action
        if first:
            asked = _asked[meaning] = action, meaning.of([action], asked=True)[0]
        vectors = _vectors(db, texts, marks, meaning, len(asked[1]), LOTS if first else 0)
    except NoAnswer:
        return []
    known = [ref for ref in events if marks[ref] in vectors]
    if len(known) < FEWEST:
        return []
    near = nearest(asked[1], [vectors[marks[ref]] for ref in known], len(known))
    middle = math.fsum(one for _n, one in near) / len(near)
    spread = math.sqrt(math.fsum((one - middle) ** 2 for _n, one in near) / len(near))
    least = max(STANDS_OUT, by_chance(len(near)))
    return [known[n] for n, one in near[:MOST] if spread and (one - middle) / spread >= least]


def by_chance(many: int) -> float:
    """How far the best of so many stands out in only ``BY_CHANCE`` of all cases where none of them fits,
    if their likeness is spread as usual."""
    root = math.sqrt(2 * math.log(many))
    middle = root - (math.log(math.log(many)) + math.log(4 * math.pi)) / (2 * root)
    return middle - math.log(-math.log(1 - BY_CHANCE)) / root


def together(words: list[int], meant: list[int]) -> list[int]:
    """One list from two, the best first: what stands high in both comes before what stands high in one."""
    worth: dict[int, float] = {}
    for found in (words, meant):
        for place, ref in enumerate(found):
            worth[ref] = worth.get(ref, 0) + 1 / (10 + place)
    return sorted(worth, key=lambda ref: -worth[ref])


def _mark(model: str, text: str) -> str:
    return hashlib.sha256(f"{model}\n{text}".encode()).hexdigest()


def _vectors(db, texts: dict[int, str], marks: dict[int, str], meaning: Meaning, length: int, lots: int) -> dict[str, array]:
    """The vector of every event that has one. Those that are new are asked for, the newest first, and each
    lot is kept at once, so that a slow server gets there too."""
    wanted, gone, kept = set(marks.values()), [], {}
    for mark, vector in db.execute("SELECT mark, vector FROM table_vectors"):
        # Corrected, damaged, or from another model of the same name.
        if mark not in wanted or not isinstance(vector, bytes) or len(vector) != 4 * length:
            gone.append((mark,))
        else:
            kept[mark] = array("f", vector)
    new = list({marks[ref]: texts[ref] for ref in sorted(texts, reverse=True) if marks[ref] not in kept}.items())
    for lot in (new[n:n + AT_ONCE] for n in range(0, min(len(new), lots * AT_ONCE), AT_ONCE)):
        begun = time.monotonic()
        try:
            vectors = meaning.of([text for _mark, text in lot])
        except NoAnswer:
            break
        found = {mark: array("f", vector) for (mark, _text), vector in zip(lot, vectors, strict=True)}
        if any(len(vector) != length for vector in found.values()):
            break
        kept.update(found)
        with suppress(sqlite3.OperationalError), db:  # busy: the next turn asks again
            db.executemany("DELETE FROM table_vectors WHERE mark=?", gone)
            gone = []  # or the next lot would take away what this one brings
            db.executemany("INSERT OR REPLACE INTO table_vectors (mark, vector) VALUES (?, ?)",
                           [(mark, vector.tobytes()) for mark, vector in found.items()])
        if time.monotonic() - begun > QUICK:
            break
    return kept
