"""Codes, the shelf, the helper, and changing the campaign under a running server."""
import json
import socket
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from table_campaign import SECRET, Dice, Script, campaign, change, verdict
from test_table_server import Page, act, ready, wait_for

from sakaki_gm.table import __main__ as start
from sakaki_gm.table import codes, host, making, server, store
from sakaki_gm.table.helper import FAILED, Helper
from sakaki_gm.table.host import Busy, Closed, Table
from sakaki_gm.table.seats import SeatError, Seats
from sakaki_gm.table.server import Refused, make_server
from sakaki_gm.table.shelf import Shelf, ShelfError
from sakaki_gm.table.teller import Cancelled, NoAnswer


class Browser(Page):
    """Keeps every cookie."""

    def __init__(self, port):
        super().__init__(port)
        self.jar = {}

    def ask(self, method, path, data=None, **headers):
        self.cookie = "; ".join(f"{name}={value}" for name, value in self.jar.items())
        answer = super().ask(method, path, data, **headers)
        if cookie := self.headers.get("Set-Cookie"):
            name, _, value = cookie.split(";")[0].partition("=")
            self.jar[name] = value
        return answer


class Slow(Script):
    """Waits for ``go`` before it answers."""

    def __init__(self, *args):
        super().__init__(*args)
        self.go, self.asked = threading.Event(), threading.Event()

    def ask_json(self, *args, **options):
        self.asked.set()
        self.go.wait(5)
        return super().ask_json(*args, **options)


def second_campaign(tmp_path, shelf):
    """The same people with the same numbers, but Tess is called Nell, in another place."""
    folder = tmp_path / "making"
    folder.mkdir()
    db, path, ids = campaign(folder)
    with db:
        db.execute("UPDATE characters SET name='Nell' WHERE id=?", (ids.tess,))
        db.execute("UPDATE world SET value='The harbour' WHERE key='location'")
        db.execute("INSERT INTO log (speaker, message, visibility) VALUES ('GM', 'Gulls cry.', 'table')")
    db.close()
    return shelf.add(path, "Salt  and\nrope")


@pytest.fixture
def two(tmp_path):
    """A server with two campaigns on its shelf. The first is played."""
    running = []

    def begin(script, **options):
        db, path, ids = campaign(tmp_path)
        db.close()
        table = Table(path, script, rng=Dice(), **options)
        web, app = make_server(table, "127.0.0.1", 0, ["127.0.0.1"])
        threading.Thread(target=web.serve_forever, args=(0.01,), daemon=True).start()
        running.append((web, app))
        assert second_campaign(tmp_path, app.shelf) == 2
        gm = Browser(web.server_address[1])
        assert gm.ask("POST", "/api/gm/join", {"secret": app.gm_secret})[0] == 200
        return app, ids, gm

    yield begin
    for web, app in running:
        web.shutdown()
        web.server_close()
        app.table.stop()


def sit(app, name, *characters, page=None):
    page = page or Browser(app.port)
    _seat, code = app.table.seats.add(name, list(characters))
    assert page.ask("POST", "/api/join", {"token": code})[0] == 200
    return page


# --- codes ---------------------------------------------------------------------


def test_a_code_can_be_typed_in_any_way():
    code = codes.new()
    assert len(code) == 14 and code.count("-") == 2 and code != codes.new()
    kept = codes.digest(code)
    assert code not in kept and code.replace("-", "") not in kept
    for typed in (code, code.lower(), code.replace("-", ""), f" {code.replace('-', ' ')} "):
        assert codes.matches(typed, kept)
    assert not codes.matches(codes.new(), kept) and not codes.matches("", kept)


def test_links_sessions_and_files_from_before_still_work(tmp_path):
    old = "aB-c_dE9-xyz"
    file = tmp_path / "seats.json"
    file.write_text(json.dumps({"next": 3, "seats": [
        {"id": 1, "name": "Zoey", "characters": [1], "invite": codes._hash(old), "session": ""},
        {"id": 2, "name": "Avery", "characters": [1], "invite": "", "session": codes._hash("s")}]}))
    seats = Seats(file)
    assert seats.by_session("s").name == "Avery"
    with pytest.raises(SeatError):
        seats.join(old.upper())
    assert seats.join(old)[0].name == "Zoey"
    # What two seats shared before stays with both.
    seats.set_characters(1, [1, 5])
    assert [seat.characters for seat in seats.all()] == [[1, 5], [1]]


def test_one_character_one_seat(tmp_path):
    seats = Seats(tmp_path / "seats.json")
    for name in ("Zoey", "Avery"):
        seats.add(name, [])

    def claim(seat):
        try:
            seats.claim(seat, 7)
        except SeatError as exc:
            return str(exc)

    with ThreadPoolExecutor(2) as people:
        said = list(people.map(claim, (1, 2)))
    assert sorted(map(bool, said)) == [False, True]
    for wrong in (lambda: seats.add("Third", [7]), lambda: seats.claim(99, 8)):
        with pytest.raises(SeatError):
            wrong()
    seats.release(7)
    seats.claim(2, 7)
    seats.claim(2, 8)
    assert Seats(seats.path).get(2).characters == [7, 8] and len(seats.all()) == 2


# --- the shelf -------------------------------------------------------------------


def made(tmp_path, text="x"):
    path = tmp_path / "finished.tmp"
    path.write_text(text)
    return path


def test_the_shelf_never_uses_a_number_twice(tmp_path):
    first = tmp_path / "camp.db"
    first.write_text("first")
    shelf = Shelf(first)
    assert shelf.list() == [{"number": 1, "title": "camp", "current": True}]
    assert not shelf.file.exists()
    assert shelf.add(made(tmp_path), " Salt \n and rope ") == 2
    assert shelf.add(made(tmp_path), "") == 3
    for number, why in ((1, "first"), (9, "no such")):
        with pytest.raises(ShelfError, match=why):
            shelf.remove(number)
    shelf.choose(3)
    with pytest.raises(ShelfError, match="Play another"):
        shelf.remove(3)
    (shelf.folder / "2-table").mkdir()
    (shelf.folder / "turns" / "2").mkdir(parents=True)
    shelf.remove(2)
    away = shelf.folder / "removed" / "2"
    assert sorted(p.name for p in away.iterdir()) == ["2-table", "2.db", "turns"]
    with pytest.raises(ShelfError):
        shelf.path(2)
    again = Shelf(first)
    assert again.current == 3 and [c["title"] for c in again.list()] == ["camp", "Campaign 3"]
    assert again.add(made(tmp_path), "Next") == 4
    # Another table's campaigns may lie in the same folder.
    other = Shelf(tmp_path / "other.db")
    assert other.add(made(tmp_path), "Theirs") == 5


def test_a_removed_campaign_takes_its_journal_along(tmp_path):
    shelf = Shelf(made(tmp_path))
    number = shelf.add(made(tmp_path, "y"), "Second")
    (shelf.folder / f"{number}.db-journal").write_text("half a change")
    shelf.remove(number)
    away = shelf.folder / "removed" / str(number)
    assert (away / f"{number}.db-journal").read_text() == "half a change"
    assert not list(shelf.folder.glob(f"{number}*"))


def test_a_shelf_that_cannot_be_stored_is_not_changed(tmp_path, monkeypatch):
    shelf = Shelf(tmp_path / "camp.db")

    def full(*_args):
        raise OSError("disk full")

    finished = made(tmp_path)
    monkeypatch.setattr(Shelf, "_save", full)
    with pytest.raises(OSError):
        shelf.add(finished, "Lost?")
    assert finished.exists() and len(shelf.list()) == 1


@pytest.mark.parametrize("text", ['{"next": 2', "[]", '{"next": 3, "current": 1}', '{"campaigns": [1]}'])
def test_a_damaged_shelf_is_put_aside(tmp_path, text):
    first = tmp_path / "camp.db"
    shelf = Shelf(first)
    shelf.add(made(tmp_path), "Two")
    shelf.choose(2)
    shelf.file.write_text(text)
    again = Shelf(first)
    assert again.current == 1 and "damaged" in again.trouble
    assert (shelf.file.parent / "shelf-damaged.json").read_text() == text
    assert again.add(made(tmp_path), "Three") == 3, "the file of number 2 is still there"


# --- changing the campaign ----------------------------------------------------------


def test_the_campaign_changes_under_the_open_pages(two):
    app, ids, gm = two(Script([verdict()]))
    first = app.table
    zoey = sit(app, "Zoey", ids.tess)
    stranger = Browser(app.port)
    assert zoey.ask("GET", "/api/state")[1]["campaign"] == 1
    seen, watched = zoey.events(), gm.events("/api/gm/events?campaign=1")
    app.switch(2)
    wait_for(lambda: seen[-1:] == [("closed", None)] and watched[-1:] == [("closed", None)])
    assert (app.campaign, app.shelf.current, app.table.number) == (2, 2, 2)
    # The Game Master stays, and the page notices what it still means.
    state = gm.ask("GET", "/api/gm/state")[1]
    assert state["campaign"] == 2 and state["location"] == "The harbour"
    status, answer = gm.ask("POST", "/api/gm/hp", {"id": ids.tess, "hp": 1, "campaign": 1})
    assert (status, answer["campaign"]) == (409, 2)
    assert gm.ask("POST", "/api/gm/pause", {"paused": True})[0] == 409, "an old page means 1"
    for path in ("/api/gm/state?campaign=1", "/api/gm/events?campaign=1"):
        assert gm.ask("GET", path)[0] == 409
    # The player has no seat here, and learns nothing but that.
    status, answer = zoey.ask("GET", "/api/state")
    assert (status, set(answer), answer["campaign"]) == (409, {"error", "campaign"}, 2)
    assert zoey.ask("GET", "/api/events")[0] == 409
    assert act(zoey, ids.tess)[0] == 409
    assert stranger.ask("GET", "/api/state")[0] == 401
    # A seat with the same number there is another seat.
    sit(app, "Zoey", ids.bram, page=zoey)
    state = zoey.ask("GET", "/api/state")[1]
    assert [one["name"] for one in state["mine"]] == ["Bram"]
    assert [line["text"] for line in state["log"]] == ["Gulls cry."]
    assert act(zoey, ids.bram)[0] == 409, "written for the first campaign"
    assert zoey.ask("GET", "/api/log?before=99&campaign=1")[0] == 409
    app.switch(1)
    state = zoey.ask("GET", "/api/state")[1]
    assert [one["name"] for one in state["mine"]] == ["Tess"] and "Gulls" not in json.dumps(state)
    assert act(zoey, ids.tess)[0] == 202
    ready(app.table)
    assert app.table is not first
    app.switch(1)  # nothing to do
    app.switch(2)
    assert [line["text"] for line in zoey.ask("GET", "/api/state")[1]["log"]] == ["Gulls cry."]


def test_the_first_campaign_keeps_the_old_cookie(two):
    app, ids, _gm = two(Script([]))
    page = sit(app, "Zoey", ids.tess)
    assert list(page.jar) == [f"table_seat_{app.port}"]
    app.switch(2)
    sit(app, "Zoey", ids.tess, page=page)
    assert list(page.jar) == [f"table_seat_{app.port}", f"table_seat_{app.port}_2"]
    # A seat that was taken away here stays taken away, whatever else the device holds.
    app.table.seats.remove(1)
    assert page.ask("GET", "/api/state")[0] == 401


def test_no_switch_while_a_turn_is_played(two):
    script = Slow([verdict()])
    app, ids, _gm = two(script)
    page = sit(app, "Zoey", ids.tess)
    assert act(page, ids.tess)[0] == 202
    with pytest.raises(Refused, match="A turn is being played") as refused:
        app.switch(2)
    assert refused.value.status == 409 and app.campaign == 1
    script.go.set()
    ready(app.table)
    assert page.ask("GET", "/api/state")[1]["log"]
    app.switch(2)
    assert app.campaign == 2


def test_a_campaign_that_does_not_open_changes_nothing(two, capsys):
    app, ids, gm = two(Script([verdict(), verdict()], [NoAnswer("off"), "Told."]), retry_after=(0.4,))
    page = sit(app, "Zoey", ids.tess)
    seen = page.events()
    act(page, ids.tess)
    wait_for(lambda: app.table.status == "waiting")
    file = app.shelf.path(2)
    file.write_text("not a campaign, but long enough to look like a file")
    with pytest.raises(Refused, match="cannot be opened"):
        app.switch(2)
    # The waiting story is told as if nothing had happened, and the pages stay open.
    ready(app.table)
    assert ("closed", None) not in seen and app.campaign == app.shelf.current == 1
    file.unlink()
    for number in (2, 7):
        with pytest.raises(ShelfError):
            app.switch(number)
    assert not file.exists() and gm.ask("GET", "/api/gm/state")[1]["campaign"] == 1
    assert act(page, ids.tess, request="r2")[0] == 202
    ready(app.table)
    capsys.readouterr()


def test_a_part_that_fails_keeps_the_old_campaign(two, capsys):
    app, _ids, _gm = two(Script([]))
    tables = []

    def join(table):
        tables.append(table)
        if table.number == 2:
            raise OSError("joining.json is damaged")

    app.for_each_table(join)
    with pytest.raises(Refused):
        app.switch(2)
    assert app.campaign == 1 and app.table.status == "ready"
    with pytest.raises(Closed):
        tables[1].call(lambda _engine: None)
    capsys.readouterr()


def test_the_gm_hears_why_a_campaign_does_not_open(two, capsys):
    app, _ids, gm = two(Script([]))
    seats = app.shelf.folder / "2-table" / "seats.json"
    seats.parent.mkdir()
    seats.write_text("{")
    with pytest.raises(Refused, match="cannot be opened.*seats.json is damaged. Move it away"):
        app.switch(2)
    seats.unlink()
    app.table.call(lambda _engine: None)  # the present one had to look around first
    app.switch(2)
    capsys.readouterr()


def test_two_switches_at_once_leave_one_table(two):
    app, _ids, gm = two(Script([]))
    third = app.shelf.path(2).with_name("copy")
    third.write_bytes(app.shelf.path(2).read_bytes())
    app.shelf.add(third, "Third")
    stop = threading.Event()
    odd = []

    def look():
        while not stop.is_set():
            status, state = gm.ask("GET", "/api/gm/state")
            if status != 200 or (state["location"] == "The inn") != (state["campaign"] == 1):
                odd.append((status, state))
            status, _answer = Browser(app.port).ask("POST", "/api/gm/pause", {"campaign": 1})
            if status != 401:
                odd.append(status)

    watcher = threading.Thread(target=look)
    watcher.start()
    with ThreadPoolExecutor(3) as people:
        for _ in range(4):
            list(people.map(app.switch, (2, 3, 1)))
    stop.set()
    watcher.join(10)
    assert not odd and app.campaign == app.shelf.current
    # Every other file is free again.
    for number in {1, 2, 3} - {app.campaign}:
        Table(app.shelf.path(number), Script([]), number=number).stop()


def test_a_closed_table_answers_at_once(two):
    app, ids, _gm = two(Script([]))
    old, seat = app.table, app.table.seats.add("Zoey", [ids.tess])[0]
    app.switch(2)
    for work in (
        lambda: old.call(lambda _engine: None), lambda: old.start(lambda _engine: None),
        lambda: old.open_stream(seat.id), lambda: old.open_stream(None),
        lambda: old.act(seat, ids.tess, "Tess", "I wait.", ""), lambda: old.play(lambda _e: None),
        old.finish, old.drop, old.undo, old.retell, old.close_for_switch,
    ):
        with pytest.raises(Closed):
            work()
    assert issubclass(Closed, Busy) and not old._thread.is_alive() and not old._streams


def test_what_is_queued_still_happens_before_the_end(two):
    app, _ids, _gm = two(Script([]))
    old, go, results = app.table, threading.Event(), []
    old.start(lambda _engine: go.wait(5))
    asked = [threading.Thread(target=lambda: results.append(old.call(lambda _e: "done")))
             for _ in range(3)]
    for thread in asked:
        thread.start()
    wait_for(lambda: old._work.qsize() == 3)
    switching = threading.Thread(target=app.switch, args=(2,))
    switching.start()
    wait_for(lambda: app.campaign == 2)
    go.set()
    for thread in (*asked, switching):
        thread.join(5)
        assert not thread.is_alive()
    assert results == ["done"] * 3


def test_the_file_stays_locked_until_the_last_work_is_over(tmp_path):
    _db, path, _ids = campaign(tmp_path)
    table, go = Table(path, Script([])), threading.Event()
    table._thread.join = lambda timeout: None  # as if it had taken too long
    table.start(lambda _engine: go.wait(5))
    table.stop()
    with pytest.raises(Busy, match="already runs"):
        Table(path, Script([]))
    go.set()
    threading.Thread.join(table._thread, 5)
    Table(path, Script([])).stop()


def test_removing_waits_for_the_switch(two):
    app, _ids, _gm = two(Script([]))
    opening, go = threading.Event(), threading.Event()

    def slow(table):
        if table.number == 2:
            opening.set()
            go.wait(5)

    app.for_each_table(slow)
    switching = threading.Thread(target=app.switch, args=(2,))
    switching.start()
    assert opening.wait(5)
    said = []

    def remove():
        try:
            app.remove(2)
        except ShelfError as exc:
            said.append(str(exc))

    removing = threading.Thread(target=remove)
    removing.start()
    go.set()
    switching.join(5)
    removing.join(5)
    assert said and app.shelf.path(2).exists()
    app.switch(1)
    app.remove(2)
    assert [c["number"] for c in app.shelf.list()] == [1]


# --- hooks for the other parts ----------------------------------------------------------


def test_when_the_table_is_ready(two):
    app, ids, gm = two(Script([verdict(), verdict()]))
    table, told = app.table, []
    table.when_ready(lambda engine: 1 / 0)
    table.when_ready(lambda engine: told.append(table.status))
    wait_for(lambda: told)
    table.pause(True)
    table.call(lambda _engine: None)
    del told[:]
    table.call(lambda _engine: None)
    table.call(lambda _engine: None)
    assert not told
    table.pause(False)
    wait_for(lambda: told)

    def fight(engine):
        store.set_present(engine.db, ids.snikket)
        with engine.db:
            change(engine.db, ids.snikket, hostile=True)
            engine.db.execute("UPDATE characters SET campaign_role='enemy' WHERE id=?", (ids.snikket,))
            store.put_fight(engine.db, {"round": 1, "order": [ids.tess, ids.snikket], "now": ids.tess,
                                        "played": [ids.tess]})

    table.call(fight)
    table.call(lambda _engine: None)
    assert table.call(lambda engine: store.load_scene(engine.db).fight)
    del told[:]
    table.call(lambda _engine: None)
    table.call(lambda _engine: None)
    assert not told
    assert gm.ask("POST", "/api/gm/fight/end")[0] == 200
    wait_for(lambda: told)
    # It may begin a turn of its own.
    turns = []

    def arrive(_engine):
        if not turns:
            turns.append(1)
            table.play(lambda engine: engine.take_turn(ids.tess, {ids.tess}, "I arrive."))

    table.when_ready(arrive)
    wait_for(lambda: turns and table.status == "ready"
             and "I arrive." in str(table.read(store.load_scene).lines))
    assert set(told) == {"ready"}


@pytest.mark.parametrize("fault", [NoAnswer("off"), OSError("disk full")])
def test_a_turn_of_the_tables_own_that_fails_leaves_room(two, capsys, fault):
    app, ids, _gm = two(Script([verdict()] * 2), retry_after=(0.3, 60))
    table, tried = app.table, []

    def arrive(_engine):
        tried.append(time.monotonic())
        raise fault

    table.when_ready(lambda _engine: table.play(arrive))
    wait_for(lambda: len(tried) == 2)
    assert tried[1] - tried[0] >= 0.3
    # Now it rests for a minute, and players can act.
    ready(table)
    page = sit(app, "Zoey", ids.tess)
    assert act(page, ids.tess)[0] == 202
    # A turn that succeeds, a change by the GM and the end of a pause are worth a new try.
    for count, change_ in enumerate((
        lambda: None, lambda: table.call(lambda _engine: None), lambda: table.pause(False),
    ), 3):
        change_()
        wait_for(lambda: len(tried) >= count)
        ready(table)
    app.switch(2)
    capsys.readouterr()


def test_after_every_change_of_the_story(two):
    app, ids, _gm = two(Script([verdict(), verdict()], ["One.", NoAnswer("off")]), retry_after=())
    table, seen = app.table, []

    def look(engine):
        count = engine.db.execute("SELECT COUNT(*) FROM table_turns").fetchone()[0]
        seen.append((count, table.status))
        engine.db.execute("DELETE FROM log")  # left open by mistake: it must not stay

    table.after_change(look)
    page = sit(app, "Zoey", ids.tess)
    act(page, ids.tess)
    ready(table)
    assert seen == [(1, "telling")], "before anybody can act again"
    assert table.read(lambda db: db.execute("SELECT COUNT(*) FROM log").fetchone()[0]) == 2
    act(page, ids.tess, request="r2")
    wait_for(lambda: table.status == "waiting")
    table.drop()
    table.undo()
    assert [count for count, _status in seen] == [1, 2, 1, 0]


def test_a_waiting_seat_sees_nothing_of_the_table(two):
    app, ids, gm = two(Script([]))
    app.route("GET", "/api/lobby", lambda request: {"name": request.seat.name}, who="waiting")
    guest = sit(app, "Robin")
    page = sit(app, "Zoey", ids.tess)
    assert guest.ask("GET", "/api/state")[1]["mine"] == [], "a seat without a character is a seat"
    status, answer = guest.ask("GET", "/api/lobby")
    assert (status, answer["waiting"]) == (403, False)
    app.table.is_waiting = lambda seat: seat.name == "Robin"
    for path in ("/api/state", "/api/log?before=9", "/api/events"):
        status, answer = guest.ask("GET", path)
        assert (status, answer["waiting"]) == (403, True) and SECRET not in json.dumps(answer)
    status, answer = guest.ask("GET", "/pictures/a")
    assert (status, answer.get("waiting")) == (403, True) and act(guest, ids.tess)[0] == 403
    guest.jar |= gm.jar
    assert guest.ask("GET", "/pictures/a")[0] == 404, "the GM's own device sees pictures"
    assert guest.ask("GET", "/api/lobby") == (200, {"name": "Robin"})
    assert page.ask("GET", "/api/lobby")[0] == 403 and gm.ask("GET", "/api/lobby")[0] == 401
    assert [seat["name"] for seat in page.ask("GET", "/api/state")[1]["seats"]] == ["Zoey"]


# --- the helper -----------------------------------------------------------------------


class Model:
    """Answers when told to, and can be interrupted like the real ``Teller``."""

    def __init__(self):
        self.go, self.cut, self.held = threading.Event(), threading.Event(), False
        self.calls = 0

    def cancel(self):
        self.held = True
        self.cut.set()

    def go_on(self):
        self.held = False

    def tell(self, text):
        if self.held:
            raise Cancelled("held")
        self.cut.clear()
        self.calls += 1
        while not self.cut.is_set():
            if self.go.wait(0.01) and not self.cut.is_set():
                return text
        raise Cancelled("cut")


def test_the_helper_does_one_thing_after_the_other():
    model = Model()
    helper, done = Helper(model), []
    first = helper.start("idea", (1, 1), lambda teller, job: teller.tell("a"), done.append)
    second = helper.start("idea", (1, 2), lambda teller, job: teller.tell("b"), done.append)
    wait_for(lambda: model.calls == 1)
    assert (first.state, second.state) == ("working", "waiting")
    with pytest.raises(Busy, match="already"):
        helper.start("idea", (1, 1), lambda *_: None, done.append)
    model.go.set()
    wait_for(lambda: second.state == "done")
    assert done == ["a", "b"] and helper.find("idea", (1, 1)) is first
    assert helper.find("idea", (2, 1)) is None
    wait_for(lambda: helper._thread is None)
    third = helper.start("idea", (1, 1), lambda *_: "c", done.append)
    wait_for(lambda: third.state == "done")


def test_a_turn_interrupts_the_helper_and_the_step_is_repeated():
    model = Model()
    helper, done, steps = Helper(model), [], []

    def work(teller, job):
        for job.step in ("The places", "The people"):
            steps.append(teller.tell(job.step))
        return steps

    job = helper.start("world", (None, None), work, done.append)
    wait_for(lambda: model.calls == 1)
    helper.turn_begins()
    helper.turn_begins()
    helper.turn_ended()
    model.go.set()
    time.sleep(0.1)
    assert (model.calls, steps, job.state, job.step) == (1, [], "working", "The places")
    helper.turn_ended()
    wait_for(lambda: job.state == "done")
    assert steps == ["The places", "The people"] and model.calls == 3


def test_a_job_that_is_no_longer_wanted(capsys):
    model = Model()
    helper, done = Helper(model), []
    seats = [helper.start("idea", (1, seat), lambda teller, job: teller.tell("x"), done.append)
             for seat in (1, 2)]
    other = helper.start("idea", (2, 1), lambda teller, job: teller.tell("y"), done.append)
    wait_for(lambda: model.calls == 1)
    helper.forget(1, 1)
    wait_for(lambda: seats[1].state == "working")
    helper.turn_begins()
    helper.forget(1)
    assert [job.state for job in seats] == ["cancelled"] * 2 and helper.find("idea", (1, 2)) is None
    helper.turn_ended()
    model.go.set()
    wait_for(lambda: other.state == "done")
    other.cancel()
    assert done == ["y"] and other.state == "done"


def test_what_went_wrong_is_a_fixed_sentence(capsys):
    helper = Helper(Model())

    def fails(_teller, _job):
        raise NoAnswer("Odile is not the murderer")

    def explains(_teller, job):
        job.error = "The places could not be made."
        raise ValueError(SECRET)

    job = helper.start("world", (None, None), fails, None)
    wait_for(lambda: job.state == "failed")
    assert job.error == FAILED
    job = helper.start("world", (None, None), explains, None)
    wait_for(lambda: job.state == "failed")
    assert job.error == "The places could not be made."
    capsys.readouterr()


def test_an_idea_becomes_a_character_of_the_campaign_it_was_meant_for(two):
    script = Script([], notes={"name": "Bram", "class": "a wizard", "hp_max": 999})
    app, ids, _gm = two(script, helper=Helper(script))
    table, made = app.table, []
    asked = making.messages("An old sailor.", 1)

    def work(teller, _job):
        return teller.ask_json(*asked, lambda raw: making.repair(raw, 1, ["Bram"])).value

    def done(form):
        def arrive(engine):
            with engine.db:
                made.append(making.create(engine.db, form, 1, "player", "k1"))
        table.call(arrive)

    job = app.helper.start("idea", (1, 1), work, done)
    wait_for(lambda: not job.runs)
    assert job.state == "done"
    person = table.read(lambda db: store.load_scene(db).by_id(made[0]))
    assert person.player and person.data["join_key"] == "k1" and person.hp_max < 10
    assert person.name != "Bram" and person.data["class"] == "Wizard"

    def breaks_off(engine):
        making.create(engine.db, making.repair({"name": "Ghost"}, 1), 1, "player")
        raise RuntimeError("halfway")

    with pytest.raises(RuntimeError):
        table.call(breaks_off)
    assert "Ghost" not in table.read(lambda db: [p.name for p in store.load_scene(db).people])
    app.switch(2)
    assert app.table.read(lambda db: store.load_scene(db).by_id(made[0])) is None


def test_a_turn_makes_the_helper_wait_and_a_switch_drops_its_work(two):
    model = Model()
    script = Slow([verdict()])
    app, ids, _gm = two(script, helper=Helper(model))
    page, done = sit(app, "Zoey", ids.tess), []
    mine = app.helper.start("idea", (1, 1), lambda teller, job: teller.tell("x"), done.append)
    world = app.helper.start("world", (None, None), lambda teller, job: teller.tell("w"), done.append)
    wait_for(lambda: model.calls == 1)
    act(page, ids.tess)
    assert script.asked.wait(5) and model.held
    script.go.set()
    ready(app.table)
    wait_for(lambda: model.calls == 2)
    app.switch(2)
    model.go.set()
    wait_for(lambda: world.state == "done")
    assert mine.state == "cancelled" and done == ["w"] and app.helper.find("idea", (1, 1)) is None


def test_a_closed_campaign_starts_no_more_work(two, monkeypatch):
    model = Model()
    app, ids, _gm = two(Script([verdict()]), helper=Helper(model))
    old, looking, go = app.table, threading.Event(), threading.Event()

    def recap_work(_engine):
        looking.set()
        go.wait(5)
        return {"text": "", "lines": []}

    monkeypatch.setattr(host.TurnEngine, "recap_work", recap_work)
    monkeypatch.setattr(host.TurnEngine, "tell_recap", lambda *_args: model.tell("recap"))
    act(sit(app, "Zoey", ids.tess), ids.tess)
    assert looking.wait(5)
    switching = threading.Thread(target=app.switch, args=(2,))
    switching.start()
    wait_for(lambda: app.campaign == 2)
    go.set()
    switching.join(5)
    assert not old._thread.is_alive() and app.helper.find("recap", (1, None)) is None
    with pytest.raises(Closed):
        app.helper.start("idea", (1, 1), lambda *_args: None, print)
    assert model.calls == 0
    app.switch(1)
    job = app.helper.start("idea", (1, 1), lambda *_args: None, lambda _result: None)
    wait_for(lambda: job.state == "done")


# --- the start command ---------------------------------------------------------------------


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Start the command and stop it at once. Returns what it said and the opened number."""
    opened = []
    make = start.make_server

    def remember(*args):
        web, app = make(*args)
        opened.append(app)
        return web, app

    def once(_server, *_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(start, "make_server", remember)
    monkeypatch.setattr(server.TableServer, "serve_forever", once)
    monkeypatch.setattr(start.signal, "signal", lambda *_args: None)

    def go(*arguments):
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        assert start.main([str(tmp_path / "camp.db"), "--model", "x", "--port", str(port),
                           *arguments]) == 0
        said = capsys.readouterr()
        return opened[-1], said.out, said.err

    return go


def test_the_campaign_that_was_played_last_opens_again(tmp_path, run):
    _db, path, _ids = campaign(tmp_path)
    shelf = Shelf(path)
    second_campaign(tmp_path, shelf)
    app, out, _err = run("--seat", "Zoey=Tess")
    assert app.campaign == 1 and "Zoey (works once)" in out
    shelf.choose(2)
    app, out, err = run("--seat", "Zoey=Tess")
    assert app.campaign == 2 and "/join/" not in out and "--seat" in out and not err
    assert Seats(app.table.data_dir / "seats.json").all() == []


def test_a_seat_that_was_changed_since_does_not_stop_the_start(tmp_path, run):
    _db, path, ids = campaign(tmp_path)
    app, out, _err = run("--seat", "Anna=Bram", "--seat", "Ben=Tess")
    file = app.table.data_dir / "seats.json"
    _seat, session = Seats(file).join(out.split("/join/")[1].split()[0])
    # One wrong seat, and no link was replaced.
    with pytest.raises(SystemExit):
        run("--seat", "Anna=Bram", "--seat", "=Tess")
    assert Seats(file).by_session(session)
    _app, out, _err = run("--seat", "Anna=Tess", "--seat", "Cleo=Tess", "--seat", "Ben")
    assert out.count("/join/") == 3 and out.count("somebody else plays one of them") == 2
    assert {seat.name: seat.characters for seat in Seats(file).all()} == {
        "Anna": [ids.bram], "Ben": [ids.tess], "Cleo": []}


def test_the_table_starts_after_the_story_took_somebody_of_a_seat(tmp_path, run):
    db, path, ids = campaign(tmp_path)

    def role(person, name):
        with db:
            db.execute("UPDATE characters SET campaign_role=? WHERE id=?", (name, person))

    role(ids.odile, "companion")
    role(ids.snikket, "companion")
    app, _out, _err = run("--seat", "Avery=Tess, Odile")
    file = app.table.data_dir / "seats.json"
    Seats(file).claim(1, ids.snikket)
    role(ids.odile, "npc")
    _app, out, _err = run("--seat", "Avery=Tess, Odile")
    assert "Odile is not in the party" in out and "/join/" in out
    assert Seats(file).get(1).characters == [ids.tess, ids.snikket], "another companion stays"
    run("--seat", "Avery=Odile")
    assert ids.snikket in Seats(file).get(1).characters


@pytest.mark.parametrize("harm", [
    lambda shelf: shelf.path(2).write_text("not a campaign, but long enough to look like a file"),
    lambda shelf: shelf.path(2).unlink(),
    lambda shelf: shelf.file.write_text("{"),
    lambda shelf: (shelf.folder / "2-table").mkdir() or (
        shelf.folder / "2-table" / "seats.json").write_text("{"),
])
def test_a_damaged_campaign_gives_way_to_the_first(tmp_path, run, harm):
    _db, path, _ids = campaign(tmp_path)
    shelf = Shelf(path)
    second_campaign(tmp_path, shelf)
    shelf.choose(2)
    harm(shelf)
    app, out, _err = run()
    assert app.campaign == 1 and app.notice and app.notice in out
    assert Shelf(path).current == 1


def test_one_server_for_the_whole_shelf(tmp_path, run, capsys):
    _db, path, _ids = campaign(tmp_path)
    shelf = Shelf(path)
    second_campaign(tmp_path, shelf)
    shelf.choose(2)
    shelf.file.parent.mkdir(exist_ok=True)
    held = host._hold(shelf.file.with_suffix(".lock"))
    with pytest.raises(SystemExit):
        run()
    held.close()
    assert "already runs" in capsys.readouterr().err and Shelf(path).current == 2
    assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM characters").fetchone()[0] == 4
