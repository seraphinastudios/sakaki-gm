"""New characters on their way into the story: the open invite and the waiting room.

``Joining`` is the file ``joining.json`` beside a campaign. ``Room`` is the waiting room of
the campaign that is played. Who has come in is read from the campaign itself, by the key
on the sheet, so an undone turn or a crash never leaves the two apart for long.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from contextlib import contextmanager, suppress
from copy import deepcopy
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from sakaki_gm.table import codes, companion_seats, making, store
from sakaki_gm.table.gm_actions import _flag, _id, _number, _text, known_names
from sakaki_gm.table.host import Busy
from sakaki_gm.table.seats import SeatError, write_private
from sakaki_gm.table.server import Refused

MOST_SEATS = 12  # through the open invite
IDEAS_AN_HOUR = 10
NOTE = 300
TAPS_KEPT = 50

# What becomes of an entry. Whoever is ``in`` plays; everybody else waits.
STATES = ("draft", "sent", "approved", "arriving", "in")


@dataclass
class Entry:
    """Somebody with a seat, or a ready-made hero whom nobody has picked yet."""

    id: int
    seat: int | None = None
    form: dict | None = None
    level: int | None = None  # None means the level of the party
    companion: int | None = None  # instead of a form: somebody of the party
    key: str = ""
    state: str = "draft"
    note: str = ""
    invited: bool = False  # came through the open invite
    hero: bool = False  # the form was ready-made and can go back to the others


class Joining:
    """The file. Safe to use from every thread."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.invite: str | None = None
        self.everybody = False
        self.entries: list[Entry] = []
        self._next = 1
        self._changing = False
        if self.path.exists():
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
                self.invite, self.everybody = stored["invite"], bool(stored["everybody"])
                names = {field.name for field in fields(Entry)}
                self.entries = [
                    Entry(**{name: value for name, value in entry.items() if name in names})
                    for entry in stored["entries"]]
                if any(entry.state not in STATES for entry in self.entries):
                    raise ValueError("unknown state")
                highest = max((entry.id for entry in self.entries), default=0)
                self._next = max(stored.get("next", 1), highest + 1)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise SeatError(
                    f"{self.path} is damaged. Move it away, and remove the seat of everybody "
                    "who was still waiting to come in.") from exc

    @classmethod
    def of(cls, campaign: Path) -> Joining:
        """That of a campaign's file, whether it is played or not."""
        campaign = Path(campaign)
        return cls(campaign.parent / f"{campaign.stem}-table" / "joining.json")

    @contextmanager
    def changing(self):
        """A change that cannot be stored did not happen. One inside another belongs to it."""
        with self.lock:
            if self._changing:
                yield
                return
            before = self._now()
            self._changing = True
            try:
                yield
                if self._now() != before:
                    self._save()
            except BaseException:
                self.invite, self.everybody, self._next, entries = before
                for entry, values in entries:
                    vars(entry).update(values)
                self.entries = [entry for entry, _values in entries]
                raise
            finally:
                self._changing = False

    def _now(self) -> tuple:
        return (self.invite, self.everybody, self._next,
                [(entry, dict(vars(entry))) for entry in self.entries])

    def _save(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private(self.path, {
            "next": self._next, "invite": self.invite, "everybody": self.everybody,
            "entries": [asdict(entry) for entry in self.entries]})

    def add_entry(self, form: dict | None, *, seat: int | None = None, approved: bool = False,
                  **more) -> int:
        """Without a seat it is a ready-made hero, for anybody to pick."""
        with self.changing():
            entry = Entry(self._next, seat, form, key=secrets.token_hex(8),
                          **{"state": "approved" if approved else "draft", **more})
            self.entries.append(entry)
            self._next += 1
            return entry.id


def level_of(db) -> int:
    """New characters begin at the party's level, and never below the one the campaign was made for."""
    levels = [person.data.get("level") for person in store.load_scene(db).people
              if person.party and not person.companion]
    levels = [level for level in levels if type(level) is int]
    made_for = db.execute("SELECT value FROM metadata WHERE key='party_level'").fetchone()
    return min(5, max(1, int(made_for["value"]) if made_for else 1, *levels))


def _has_arrived(db, key: str) -> bool:
    """Whether a turn that still counts brought them in. Then the Game Master removed them."""
    return db.execute("SELECT 1 FROM table_turns WHERE instr(outcome, ?)", (key,)).fetchone() is not None


class Room:
    """Who waits to come into one campaign, and how they get in."""

    def __init__(self, table):
        self.table = table
        self.list = Joining(table.data_dir / "joining.json")
        self._taps: dict[str, str] = {}  # what a page sent with a name, and its session
        self._ideas: dict[int | None, dict] = {}  # the last one for each seat, None for the GM
        self._asked: dict[int, list[float]] = {}  # when each seat asked for one

    # -- the open invite --

    def set_invite(self, on: bool) -> str:
        """A new code, which replaces the old one, or none at all."""
        code = codes.new() if on else ""
        with self.list.changing():
            self.list.invite = codes.digest(code) if on else None
        return code

    def invites(self, code: str) -> bool:
        invite = self.list.invite
        return bool(invite) and codes.matches(code, invite)

    def join(self, data: dict) -> str:
        """A waiting seat for somebody new. Gives the session for their cookie."""
        tap = str(data.get("request") or "")[:100]
        if not str(data.get("name") or "").strip():
            raise Refused("Say what the others may call you.", name=True)
        seats = self.table.seats
        with self.list.lock:
            if tap in self._taps:
                return self._taps[tap]
            if not self.invites(str(data.get("token", ""))):
                raise SeatError("This invitation was replaced. Ask for the new one.")
            if self.places_left() < 1:
                raise Refused("The table is full. Ask your Game Master for a link of your own.",
                              409)
            try:
                _seat, code = self._add_seat(data["name"], [], None, invited=True)
            except SeatError as exc:
                raise Refused(str(exc), name=True) from exc
            session = seats.join(code)[1]
            if tap:
                self._taps[tap] = session
                for old in list(self._taps)[:-TAPS_KEPT]:
                    del self._taps[old]
        self._tell_gm()
        return session

    def places_left(self) -> int:
        self._tidy()
        return MOST_SEATS - sum(entry.invited for entry in self.list.entries)

    def _add_seat(self, name: str, characters: list[int], form: dict | None, **entry) -> tuple:
        """A seat and its entry. Without one, a seat would not have to wait."""
        seat, code = self.table.seats.add(name, characters)
        try:
            self.list.add_entry(form, seat=seat.id, **entry)
        except BaseException:
            self.table.seats.remove(seat.id)
            raise
        return seat, code

    # -- entries --

    def _tidy(self) -> None:
        """Whoever lost their seat no longer waits, nor who got a character by hand, unless
        one of their own is with the Game Master."""
        with self.list.changing():
            seats = {seat.id: seat for seat in self.table.seats.all()}
            for entry in list(self.list.entries):
                if entry.seat is None:
                    continue
                if entry.seat not in seats:
                    self._put_back_hero(entry)
                    self.list.entries.remove(entry)
                elif seats[entry.seat].characters and (
                        entry.state == "draft"
                        or entry.state in ("sent", "approved") and not entry.form):
                    entry.state, entry.key = "in", ""  # not with a character of their own

    def choose_again(self, seat_id: int) -> None:
        """Their only character went to somebody else. Not every seat had to wait before."""
        with self.list.changing():
            if self._of_seat(seat_id) is None:
                self.list.add_entry(None, seat=seat_id)

    def is_waiting(self, seat) -> bool:
        entry = self._of_seat(seat.id)
        return entry is not None and entry.state != "in" and not seat.characters

    def _of_seat(self, seat_id: int) -> Entry | None:
        with self.list.lock:
            return next((e for e in self.list.entries if e.seat == seat_id), None)

    def _get(self, entry_id: int, *states: str) -> Entry:
        entry = next((e for e in self.list.entries if e.id == entry_id), None)
        if entry is None:
            raise Refused("They are gone already.", 404)
        if states and entry.state not in states:
            raise Refused({
                "arriving": "They are coming into the story right now.",
                "in": "They are in the story already.",
            }.get(entry.state, "Their character is not finished yet."), 409)
        return entry

    def _hero(self, hero_id: int) -> Entry:
        for entry in self.list.entries:
            if entry.id == hero_id and entry.seat is None:
                return entry
        raise Refused("Somebody else was faster. Choose another one.", 409)

    def _put_back_hero(self, entry: Entry) -> None:
        if entry.hero and entry.state not in ("arriving", "in"):
            self.list.add_entry(entry.form)
        if entry.hero:
            entry.form, entry.hero = None, False

    def _send_back(self, entry: Entry, note: str) -> None:
        self._put_back_hero(entry)
        entry.state, entry.note, entry.companion = "draft", note, None

    def _taken(self, db, but: int | None = None) -> list[str]:
        """Names that are gone. ``but`` is the entry that may keep its own."""
        with self.list.lock:
            waiting = [e.form["name"] for e in self.list.entries
                       if e.form and e.state != "in" and e.id != but]
        return [*known_names(db), *waiting]

    # -- a guest's choice --

    def _choose(self, seat_id: int, companion: int | None = None, **what) -> None:
        """The guest is finished. Nothing changes any more until it is sent back."""
        with self.list.changing():
            entry = self._of_seat(seat_id)
            if entry is None or entry.state != "draft":
                raise Refused("Your character is with the Game Master already.", 409)
            if hero_id := what.pop("hero_id", None):
                self.list.entries.remove(self._hero(hero_id))
                what["hero"] = True
            for name, value in {**what, "companion": companion}.items():
                setattr(entry, name, value)
            entry.state, entry.note = "sent", ""
            entry.key = secrets.token_hex(8)
            everybody = self.list.everybody
        self._ideas.pop(seat_id, None)
        if everybody:
            self.let_in(entry.id)
        self._tell_gm()

    def send(self, seat_id: int, raw) -> None:
        entry = self._of_seat(seat_id)
        level, taken = self.table.read(
            lambda db: (level_of(db), self._taken(db, entry and entry.id)))
        self._choose(seat_id, form=making.check(raw, level, taken), level=level, hero=False)

    def pick_hero(self, seat_id: int, hero_id: int) -> None:
        self._choose(seat_id, hero_id=hero_id, **self._grown(hero_id))

    def _grown(self, hero_id: int) -> dict:
        """The hero as they come in now. The party may have grown, or have their name."""
        with self.list.lock:
            hero = self._hero(hero_id)
        level, taken = self.table.read(lambda db: (level_of(db), known_names(db)))
        return {"form": making.repair(hero.form, level, taken), "level": level}

    def pick_companion(self, seat_id: int, companion: int) -> None:
        if companion not in {one["id"] for one in companion_seats.free(self.table)}:
            raise Refused("Somebody else plays them already.", 409)
        self._choose(seat_id, companion=companion, form=None, hero=False)

    def free_people(self) -> list[store.Person]:
        """Everybody of the party without a player. The dead play no more."""
        played = {character for seat in self.table.seats.all() for character in seat.characters}
        return [p for p in self.table.read(store.load_scene).people
                if p.party and not p.dead and p.id not in played]

    # -- ideas --

    def ask_idea(self, seat_id: int | None, data: dict, level: int | None = None) -> None:
        helper = self.table.helper
        if helper is None:
            raise Refused("There is nobody to ask for ideas here. Use the empty form.", 409)
        text = _text(data, "idea", making.IDEA, needed="Write a sentence or two first.")
        entry = None if seat_id is None else self._of_seat(seat_id)
        wanted, taken = self.table.read(
            lambda db: (level or level_of(db), self._taken(db, entry and entry.id)))
        question = making.messages(text, wanted)

        def work(teller, _job):
            return teller.ask_json(
                *question, lambda raw: making.repair(raw, wanted, taken)).value

        def done(form):
            self._ideas[seat_id] = _card(form, wanted)

        with self.list.lock:
            now = time.monotonic()
            asked = [at for at in self._asked.get(seat_id, []) if now - at < 3600]
            if seat_id is not None and len(asked) >= IDEAS_AN_HOUR:
                raise Refused("That were many ideas for one hour. Change the last one by hand, "
                              "or use the empty form.", 429)
            helper.start("idea", (self.table.number, seat_id), work, done)
            self._asked[seat_id] = [*asked, now]

    def idea(self, seat_id: int | None) -> dict:
        helper = self.table.helper
        job = helper and helper.find("idea", (self.table.number, seat_id))
        if job is None:
            return {"state": "none"}
        if job.runs:
            return {"state": "working"}
        if job.state == "done" and seat_id in self._ideas:
            return {"state": "done", "character": self._ideas[seat_id]}
        return {"state": "failed", "error": job.error} if job.error else {"state": "none"}

    # -- the Game Master --

    def let_in(self, entry_id: int) -> None:
        with self.list.changing():
            entry = self._get(entry_id, "sent", "approved")
            entry.state, entry.note = "approved", ""
            wanted = entry.companion
        if wanted is not None:
            self._hand_over(entry, wanted)
        self.table.look_if_ready()

    def _hand_over(self, entry: Entry, companion: int) -> None:
        """Playing somebody of the party needs no arrival."""
        try:
            companion_seats.take(self.table, entry.seat, companion)
        except (Refused, SeatError):
            with self.list.changing():
                self._send_back(entry, "Somebody else plays them now. Choose again.")
            raise Refused("Somebody else plays them now.", 409) from None
        with self.list.changing():
            entry.state = "in"

    def send_back(self, entry_id: int, note: str) -> None:
        with self.list.changing():
            self._send_back(self._get(entry_id, "sent", "approved"), note)

    def remove(self, entry_id: int) -> None:
        with self.list.changing():
            entry = self._get(entry_id, "draft", "sent", "approved")
            seat = entry.seat
            if seat is None:
                self.list.entries.remove(entry)
            else:
                self.table.seats.remove(seat)
                self._tidy()
        if seat is not None:
            self.table.end_seat(seat)
            if self.table.helper:
                self.table.helper.forget(self.table.number, seat)

    def let_everybody_in(self, on: bool) -> None:
        """From now on, and whoever has sent a character already."""
        with self.list.changing():
            self.list.everybody = on
            sent = [e.id for e in self.list.entries if on and e.state == "sent"]
        for entry_id in sent:
            with suppress(Refused):  # their page says why
                self.let_in(entry_id)

    def new_player(self, name: str, data: dict) -> tuple:
        """A seat with somebody to play. Gives the seat and its code."""
        if data.get("person") is not None:
            person = next((p for p in self.free_people() if p.id == _id(data, "person")), None)
            if person is None:
                raise Refused("Somebody else plays them already.", 409)
            return self._add_seat(name, [person.id], None, state="in",
                                  companion=person.id if person.companion else None)
        hero_id = None if data.get("hero") is None else _id(data, "hero")
        if hero_id is not None:
            form, level = self._grown(hero_id).values()
        else:
            level, taken = _number(data, "level", 1, 5), self.table.read(self._taken)
            form = making.check(data.get("form"), level, taken)
        with self.list.changing():
            if hero_id is not None:
                self.list.entries.remove(self._hero(hero_id))
            seat, code = self._add_seat(name, [], form, approved=True, level=level,
                                        hero=hero_id is not None)
        self._ideas.pop(None, None)
        self.table.look_if_ready()
        return seat, code

    def _tell_gm(self) -> None:
        self.table.publish("changed", {}, to="gm")

    # -- on the campaign's thread --

    def begin(self, engine) -> None:
        """The table is ready: everybody who may come in does so together."""
        self.bring_in_line(engine)
        if self._approved():
            self.table.play(self._arrive)

    def _approved(self) -> list[Entry]:
        return [e for e in self.list.entries if e.state == "approved" and e.form]

    def _arrive(self, engine) -> None:
        taken = known_names(engine.db)
        coming = []
        with self.list.changing():
            for entry in self._approved():
                try:
                    form = making.check(entry.form, entry.level or level_of(engine.db), taken)
                except Refused as exc:  # somebody got the name meanwhile
                    self._send_back(entry, str(exc))
                    continue
                taken.append(form["name"])
                entry.state = "arriving"
                coming.append(entry)
        if not coming:
            return
        try:
            engine.arrive([
                {"form": e.form, "level": e.level or level_of(engine.db), "key": e.key}
                for e in coming])
        except BaseException:
            if engine.pending() is None:  # nothing happened, so they may try again
                with self.list.changing():
                    for entry in coming:
                        entry.state = "approved"
            raise

    def bring_in_line(self, engine) -> None:
        """The campaign says who is in, also after an undo, a dropped turn or a restart."""
        for seat in self.table.seats.keep_characters(
                {row["id"] for row in engine.db.execute("SELECT id FROM characters")}):
            self.choose_again(seat)
        self._tidy()
        self._look_who_is_in(engine)
        for seat in self.table.seats.all():
            if self.is_waiting(seat):
                self.table.end_seat(seat.id)

    def _look_who_is_in(self, engine) -> None:
        if pending := engine.pending():
            self._mark_arriving(json.loads(pending["outcome"]).get("arrivals", []))
            return
        if not any(e.seat for e in self.list.entries):
            return
        people = store.load_scene(engine.db).people
        arrived = {p.data["join_key"]: p.id for p in people if p.party and p.data.get("join_key")}
        companions = {p.id for p in people if p.companion}
        seats = self.table.seats
        with self.list.changing():
            before = deepcopy(self.list.entries)
            for entry in self.list.entries:
                if entry.seat is None:
                    continue
                if entry.key in arrived:
                    if entry.state != "in":
                        with suppress(SeatError):  # the Game Master gave them to somebody else
                            seats.claim(entry.seat, arrived[entry.key])
                        entry.state = "in"
                    continue
                self._look_at_companion(entry, companions)
                if entry.state in ("arriving", "in") and entry.form and entry.key:
                    if _has_arrived(engine.db, entry.key):
                        self._send_back(entry, "Your character is no longer in the story.")
                    else:
                        entry.state = "sent"  # their arrival was undone or dropped
                elif entry.state == "in" and not seats.get(entry.seat).characters:
                    entry.state, entry.companion = "draft", None
            changed = before != self.list.entries
        if changed:
            self.table.publish("changed", {})

    def _mark_arriving(self, arrivals: list[dict]) -> None:
        """Also when somebody's arrival is told again, or the table stopped in the middle."""
        keys = {person["key"] for person in arrivals}
        with self.list.changing():
            for entry in self.list.entries:
                if entry.key in keys:
                    entry.state = "arriving"

    def _look_at_companion(self, entry: Entry, companions: set[int]) -> None:
        """They may have left the party, or somebody else was faster."""
        wanted, seats = entry.companion, self.table.seats
        if wanted is None or entry.state == "in":
            return
        if wanted not in companions:
            self._send_back(entry, "They are no longer with the party. Choose again.")
        elif any(wanted in seat.characters for seat in seats.all() if seat.id != entry.seat):
            self._send_back(entry, "Somebody else plays them now. Choose again.")


# --- what the pages see -----------------------------------------------------------


def _card(form: dict, level: int) -> dict:
    """A form with its level and the numbers that code works out."""
    numbers = making.sheet(form, level)
    return {"form": form, "level": level,
            "skills": [*making.BACKGROUNDS[form["background"]], *form["skills"]], "hp": numbers["hp_max"], "ac": numbers["ac"],
            "abilities": {key: numbers[key] for key in form["abilities"]}}


def waiting_state(room: Room, seat, title: str) -> dict:
    """All that somebody may see who is not in the story yet."""
    entry = room._of_seat(seat.id)
    choosing = entry.state == "draft"

    def read(db):
        return level_of(db), store.public_text(db, "world", "prompt")

    level, text = room.table.read(read)
    with room.list.lock:
        heroes = [{"id": e.id, **_card(e.form, level)} for e in room.list.entries
                  if choosing and e.seat is None and e.form]
    return {
        "campaign": room.table.number, "title": title, "text": text,
        "seat": {"id": seat.id, "name": seat.name}, "state": entry.state, "note": entry.note,
        "level": level, "ideas": room.table.helper is not None,
        "everybody": room.list.everybody,
        "character": _card(entry.form, entry.level or level) if entry.form else None,
        "companion": entry.companion is not None,
        "heroes": heroes,
        "companions": companion_seats.free(room.table) if choosing else [],
    }


def gm_state(room: Room) -> dict:
    """Nothing here is secret: it is what players say about themselves."""
    left = room.places_left()
    level = room.table.read(level_of)
    seats = {seat.id: seat for seat in room.table.seats.all()}
    names = {p.id: p.name for p in room.table.read(store.load_scene).people if p.party}
    with room.list.lock:
        entries = deepcopy(room.list.entries)

    def shown(entry: Entry) -> dict:
        return {"id": entry.id,
                **(_card(entry.form, entry.level or level) if entry.form else {"form": None})}

    return {
        "invite": room.list.invite is not None, "everybody": room.list.everybody,
        "places": left, "level": level, "ideas": room.table.helper is not None,
        "entries": [
            {**shown(e), "seat": e.seat, "name": seats[e.seat].name, "state": e.state,
             "note": e.note, "joined": bool(seats[e.seat].session),
             "companion": names.get(e.companion, "")}
            for e in entries if e.seat in seats and e.state != "in"],
        "heroes": [shown(e) for e in entries if e.seat is None and e.form],
        "people": [{"id": p.id, "name": p.name, "companion": p.companion}
                   for p in room.free_people()],
    }


# --- addresses --------------------------------------------------------------------


def register(app) -> None:
    def open_room(table) -> None:
        room = table.guests = Room(table)
        table.is_waiting = room.is_waiting
        table.call(room.bring_in_line)
        table.after_change(room.bring_in_line)
        table.when_ready(room.begin)

        def look(kind, _data, to) -> None:
            """Whoever gives a companion back waits again at once, not after the next turn."""
            if kind == "changed" and to == "all":
                with suppress(Busy):
                    table.start(room.bring_in_line)

        table.watch(look)

    def waiting(request) -> dict:
        title = next(c["title"] for c in app.shelf.list() if c["number"] == request.campaign)
        # The first campaign is only called like its file.
        return waiting_state(
            request.table.guests, request.seat, title if request.campaign != 1 else "")

    def options(request) -> dict:
        return making.options(request.table.read(level_of))

    def gm_options(request) -> dict:
        level = request.query.get("level", "")
        return making.options(int(level) if level in ("1", "2", "3", "4", "5")
                              else request.table.read(level_of))

    def new_player(request) -> dict:
        name = _text(request.data, "name", needed="Say what this player is called.")
        seat, code = request.table.guests.new_player(name, request.data)
        request.table.publish("changed", {})
        return {"id": seat.id, "name": seat.name, "code": code, "link": app.invite(code)}

    def set_invite(request) -> dict:
        code = request.table.guests.set_invite(_flag(request.data, "on"))
        request.table.publish("changed", {}, to="gm")
        return {"code": code, "link": app.invite(code)} if code else {}

    def change(work):
        def handler(request) -> None:
            work(request.table.guests, request.data)
            request.table.publish("changed", {}, to="gm")
        return handler

    app.for_each_table(open_room)
    app.route("GET", "/api/waiting", waiting, who="waiting")
    app.route("GET", "/api/making/options", options, who="waiting")
    app.route("GET", "/api/making/idea",
              lambda r: r.table.guests.idea(r.seat.id), who="waiting")
    app.route("POST", "/api/making/idea",
              lambda r: r.table.guests.ask_idea(r.seat.id, r.data), who="waiting")
    app.route("POST", "/api/making/send",
              lambda r: r.table.guests.send(r.seat.id, r.data.get("form")), who="waiting")
    app.route("POST", "/api/making/hero",
              lambda r: r.table.guests.pick_hero(r.seat.id, _id(r.data)), who="waiting")
    app.route("POST", "/api/making/companion",
              lambda r: r.table.guests.pick_companion(r.seat.id, _id(r.data)), who="waiting")
    app.route("GET", "/api/gm/making/options", gm_options, who="gm")
    app.route("GET", "/api/gm/making/idea", lambda r: r.table.guests.idea(None), who="gm")
    app.route("POST", "/api/gm/making/idea", lambda r: r.table.guests.ask_idea(
        None, r.data, _number(r.data, "level", 1, 5)), who="gm")
    app.route("GET", "/api/gm/joining", lambda r: gm_state(r.table.guests), who="gm")
    app.route("POST", "/api/gm/invite", set_invite, who="gm")
    app.route("POST", "/api/gm/newplayer", new_player, who="gm")
    app.route("POST", "/api/gm/joining/plain", lambda r: r.table.finish(plainly=True), who="gm")
    for path, work in {
        "letin": lambda room, data: room.let_in(_id(data)),
        "back": lambda room, data: room.send_back(_id(data), _text(
            data, "note", NOTE, needed="Say what should be different.")),
        "remove": lambda room, data: room.remove(_id(data)),
        "everybody": lambda room, data: room.let_everybody_in(_flag(data, "on")),
    }.items():
        app.route("POST", f"/api/gm/joining/{path}", change(work), who="gm")
