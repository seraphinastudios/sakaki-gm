"""Who plays a companion: a human with their seat, or else the game.

``companions.py`` holds what happens in the campaign itself.
"""

from __future__ import annotations

from contextlib import suppress

from sakaki_gm.table import combat, companions, store
from sakaki_gm.table.host import Busy
from sakaki_gm.table.server import Refused


def free(table) -> list[dict]:
    """The companions somebody could take over, with what players may know."""
    seated = _seated(table)
    return table.read(lambda db: [
        {"id": p.id, "name": p.name, "text": p.public} for p in store.load_scene(db).people
        if p.companion and not p.dead and p.id not in seated
    ])


def take(table, seat: int, character: int) -> None:
    """Give a companion to a seat. Whoever is slower than somebody else is refused."""
    if character not in {one["id"] for one in free(table)}:
        raise Refused("Nobody can take over this companion now.", 409)
    table.seats.claim(seat, character)
    table.publish("changed", {})


def let_go(table, character: int) -> None:
    """Nobody plays them any more. Whoever has nobody left may choose again."""
    alone = [seat.id for seat in table.seats.all() if seat.characters == [character]]
    table.seats.release(character)
    for seat in alone if table.guests else ():
        table.guests.choose_again(seat)


def _seated(table) -> set[int]:
    return {character for seat in table.seats.all() for character in seat.characters}


def _person(scene: store.Scene, data: dict) -> store.Person:
    person = scene.by_id(data.get("character"))
    if person is None:
        raise Refused("There is no such person.", 404)
    return person


def watch(table) -> None:
    """Keep the seats in line with the campaign, and a fight from waiting for nobody."""
    tried = set()

    def tidy(engine) -> None:
        if engine.pending():
            return  # perhaps the last turn is told again, and they join once more
        party = {p.id for p in store.load_scene(engine.db).people if p.party}
        for character in _seated(table) - party:
            let_go(table, character)

    def play_on(engine) -> None:
        """Their player left in the middle of their turn, so the game plays it. Once for
        each turn: a failure must not repeat itself, nor the GM's undo be undone."""
        now = combat.current(store.load_scene(engine.db))
        if now is None or not now.companion or now.id in _seated(table) or table.status != "ready":
            return
        last = engine.db.execute(
            "SELECT id, created_at FROM table_turns ORDER BY id DESC LIMIT 1").fetchone()
        turn = (now.id, *(last or ()))
        if turn not in tried:
            tried.add(turn)
            with suppress(Busy):  # somebody was quicker
                table.play(lambda same: same.skip_turn())

    def look(kind, _data, _to) -> None:
        if kind == "changed":
            with suppress(Busy):
                table.start(play_on)

    table.after_change(tidy)
    table.watch(look)
    table.start(tidy)
    table.start(play_on)


# --- addresses ---------------------------------------------------------------------


def _change(request, work) -> dict:
    """``work(db, person)`` in one transaction, whatever the story says."""
    def run(engine):
        person = _person(store.load_scene(engine.db), request.data)
        with engine.db:
            work(engine.db, person)

    request.table.call(run)
    request.table.publish("changed", {})
    return {}


def _add(request) -> dict:
    def work(db, person):
        if person.party:
            raise Refused("They travel with the party already.")
        if person.down:
            raise Refused(f"They {'are dead' if person.dead else 'lie unconscious'}. Give them hit points first.")
        companions.recruit(db, person)

    return _change(request, work)


def _remove(request) -> dict:
    def work(db, person):
        if not person.companion:
            raise Refused("They are no companion.")
        if person.down and not person.dead:
            raise Refused("They lie unconscious. Give them hit points first.")
        companions.dismiss(db, person)
        let_go(request.table, person.id)

    return _change(request, work)


def _back(request) -> dict:
    """A player hands a companion back. Their own character stays theirs."""
    character = request.data.get("character")
    if type(character) is not int or character not in request.seat.characters:
        raise Refused("You do not play them.", 403)
    if not _person(request.table.read(store.load_scene), request.data).companion:
        raise Refused("Only a companion can be given back.")
    let_go(request.table, character)
    request.table.publish("changed", {})
    return {}


def register(app) -> None:
    app.route("POST", "/api/gm/companions/add", _add, who="gm")
    app.route("POST", "/api/gm/companions/remove", _remove, who="gm")
    app.route("POST", "/api/companion/back", _back, who="seat")
    app.for_each_table(watch)
