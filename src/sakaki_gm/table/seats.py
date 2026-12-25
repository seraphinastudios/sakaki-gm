"""Who may sit at the table: invite links, sessions and the Game Master's key.

They live in a file next to the campaign, not in it, so that undoing a turn
never brings an old link back or logs anybody out. Only hashes are stored.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

SESSIONS_KEPT = 10


class SeatError(ValueError):
    """The text can be shown to whoever asked."""


def _hash(token: str) -> str:
    return hashlib.sha256(str(token).encode()).hexdigest()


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
        self._gm_secret = secrets.token_urlsafe(24)
        self._next = 1
        self._seats: dict[int, Seat] = {}
        self._gm_sessions: list[str] = []
        if self.path.exists():
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            self._next = stored["next"]
            self._seats = {seat["id"]: Seat(**seat) for seat in stored["seats"]}
            self._gm_sessions = stored["gm_sessions"]

    def _save(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.unlink(missing_ok=True)
        text = json.dumps({
            "next": self._next, "seats": [asdict(seat) for seat in self._seats.values()],
            "gm_sessions": self._gm_sessions,
        }, ensure_ascii=False, indent=1)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(text)
        temporary.replace(self.path)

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
        name = " ".join(str(name or "").split())[:40]
        if not name:
            raise SeatError("A seat needs a name.")
        token = secrets.token_urlsafe(24)
        with self._lock:
            if any(seat.name.casefold() == name.casefold() for seat in self._seats.values()):
                raise SeatError(f"There is already a seat for {name}.")
            seat = Seat(self._next, name, sorted(set(characters)), invite=_hash(token))
            self._seats[seat.id] = seat
            self._next += 1
            self._save()
            return Seat(**asdict(seat)), token

    def new_link(self, seat_id) -> str:
        """A new single-use token. The old session ends."""
        token = secrets.token_urlsafe(24)
        with self._lock:
            seat = self._known(seat_id)
            seat.invite, seat.session = _hash(token), ""
            self._save()
        return token

    def remove(self, seat_id) -> None:
        with self._lock:
            del self._seats[self._known(seat_id).id]
            self._save()

    def join(self, token: str) -> tuple[Seat, str]:
        wanted = _hash(token)
        with self._lock:
            for seat in self._seats.values():
                if seat.invite and secrets.compare_digest(seat.invite, wanted):
                    session = secrets.token_urlsafe(32)
                    seat.invite, seat.session = "", _hash(session)
                    self._save()
                    return Seat(**asdict(seat)), session
        raise SeatError("This link was used already or replaced. Ask for a new one.")

    def by_session(self, session: str) -> Seat | None:
        if not session:
            return None
        wanted = _hash(session)
        with self._lock:
            for seat in self._seats.values():
                if seat.session and secrets.compare_digest(seat.session, wanted):
                    return Seat(**asdict(seat))
        return None

    # -- the Game Master --

    @property
    def gm_secret(self) -> str:
        """New at every start of the server. Never stored."""
        return self._gm_secret

    def gm_join(self, secret: str) -> str:
        if not secrets.compare_digest(_hash(secret), _hash(self._gm_secret)):
            raise SeatError("This link is from an earlier start. Use the newest one.")
        session = secrets.token_urlsafe(32)
        with self._lock:
            self._gm_sessions = [*self._gm_sessions, _hash(session)][-SESSIONS_KEPT:]
            self._save()
        return session

    def is_gm(self, session: str) -> bool:
        if not session:
            return False
        wanted = _hash(session)
        with self._lock:
            return any(secrets.compare_digest(known, wanted) for known in self._gm_sessions)
