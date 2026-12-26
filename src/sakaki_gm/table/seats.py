"""Who may sit at the table: invite codes and sessions.

They live in a file next to the campaign, not in it, so that undoing a turn
never brings an old link back or logs anybody out. Only hashes are stored.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import unicodedata
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from sakaki_gm.table import codes


class SeatError(ValueError):
    """The text can be shown to whoever asked."""


def write_private(path: Path, data: dict) -> None:
    """All of a JSON file or nothing, for this user alone."""
    temporary = path.with_suffix(".tmp")
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(json.dumps(data, ensure_ascii=False, indent=1))
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)


# Letters and signs that show nothing, although Python calls them printable.
INVISIBLE = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")
# Their letters look like each other's.
_ALPHABETS = ("LATIN ", "CYRILLIC ", "GREEK ")


def plain_name(name: str) -> str:
    """A name without spaces, signs and other forms of the same letters."""
    return "".join(c for c in unicodedata.normalize("NFKC", name).casefold()
                   if unicodedata.category(c)[0] in "LMN")


def misleading(name: str) -> bool:
    """Whether a name can look like another one: with hidden signs or mixed alphabets."""
    letters = [unicodedata.name(c, "") for c in unicodedata.normalize("NFKC", name)
               if c.isalpha()]
    return not name.isprintable() or bool(INVISIBLE.search(name)) or sum(
        any(letter.startswith(alphabet) for letter in letters) for alphabet in _ALPHABETS) > 1


def seat_name(text) -> str:
    name = " ".join(str(text or "").split())[:40].strip()
    if not name:
        raise SeatError("A seat needs a name.")
    if misleading(name):
        raise SeatError("This name has hidden signs or letters of two alphabets. Write it differently.")
    return name


def same_name(one: str, other: str) -> bool:
    return (plain_name(one) or one) == (plain_name(other) or other)


@dataclass
class Seat:
    id: int
    name: str
    characters: list[int] = field(default_factory=list)
    invite: str = ""
    session: str = ""


class Seats:
    """Safe to use from every thread."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._next = 1
        self._seats: dict[int, Seat] = {}
        if self.path.exists():
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
                self._next = int(stored["next"])
                self._seats = {seat["id"]: Seat(**seat) for seat in stored["seats"]}
            except (ValueError, KeyError, TypeError) as exc:
                raise SeatError(
                    f"{self.path} is damaged. Move it away and make new links for everybody."
                ) from exc

    @contextmanager
    def _changing(self):
        """A change that cannot be stored did not happen."""
        with self._lock:
            before = self._next, {seat.id: Seat(**asdict(seat)) for seat in self._seats.values()}
            try:
                yield
                self._save()
            except BaseException:
                self._next, self._seats = before
                raise

    def _save(self) -> None:
        write_private(self.path, {
            "next": self._next, "seats": [asdict(seat) for seat in self._seats.values()]})

    # -- seats --

    def all(self) -> list[Seat]:
        with self._lock:
            return [Seat(**asdict(seat)) for seat in self._seats.values()]

    def get(self, seat_id) -> Seat | None:
        with self._lock:
            seat = self._seats.get(seat_id) if isinstance(seat_id, int) else None
            return Seat(**asdict(seat)) if seat else None

    def _known(self, seat_id) -> Seat:
        seat = self._seats.get(seat_id) if isinstance(seat_id, int) else None
        if seat is None:
            raise SeatError("There is no such seat.")
        return seat

    def add(self, name: str, characters: list[int]) -> tuple[Seat, str]:
        name = seat_name(name)
        code = codes.new()
        with self._changing():
            if any(same_name(seat.name, name) for seat in self._seats.values()):
                raise SeatError(f"There is already a seat for {name}.")
            seat = Seat(self._next, name, invite=codes.digest(code))
            self._give(seat, characters)
            self._seats[seat.id] = seat
            self._next += 1
            return Seat(**asdict(seat)), code

    def new_link(self, seat_id) -> str:
        """A new single-use code. The old session ends."""
        code = codes.new()
        with self._changing():
            seat = self._known(seat_id)
            seat.invite, seat.session = codes.digest(code), ""
        return code

    def set_characters(self, seat_id, characters: list[int]) -> None:
        with self._changing():
            self._give(self._known(seat_id), characters)

    def claim(self, seat_id, character: int) -> None:
        """Add a character to a seat. Whoever is slower than somebody else gets a refusal."""
        with self._changing():
            seat = self._known(seat_id)
            self._give(seat, [*seat.characters, character])

    def release(self, character: int) -> None:
        """Nobody plays this character any more."""
        with self._changing():
            for seat in self._seats.values():
                seat.characters = [c for c in seat.characters if c != character]

    def _give(self, seat: Seat, characters: list[int]) -> None:
        """One character, one seat. What two seats shared before this rule stays."""
        new = set(characters).difference(seat.characters)
        if any(new.intersection(other.characters) for other in self._seats.values()):
            raise SeatError("Somebody else plays this character already.")
        seat.characters = sorted(set(characters))

    def keep_characters(self, existing: set[int]) -> list[int]:
        """Take away every character that no longer exists. Gives the seats that have nobody left."""
        with self._lock:
            if all(existing.issuperset(seat.characters) for seat in self._seats.values()):
                return []
            emptied = [seat.id for seat in self._seats.values()
                       if seat.characters and existing.isdisjoint(seat.characters)]
            with self._changing():
                for seat in self._seats.values():
                    seat.characters = [c for c in seat.characters if c in existing]
            return emptied

    def remove(self, seat_id) -> None:
        with self._changing():
            del self._seats[self._known(seat_id).id]

    def join(self, code: str) -> tuple[Seat, str]:
        with self._changing():
            for seat in self._seats.values():
                if seat.invite and codes.matches(code, seat.invite):
                    session = secrets.token_urlsafe(32)
                    seat.invite, seat.session = "", codes._hash(session)
                    return Seat(**asdict(seat)), session
        raise SeatError("This code was used already or replaced. Ask for a new one.")

    def by_session(self, session: str) -> Seat | None:
        if not session:
            return None
        wanted = codes._hash(session)
        with self._lock:
            for seat in self._seats.values():
                if seat.session and secrets.compare_digest(seat.session, wanted):
                    return Seat(**asdict(seat))
        return None
