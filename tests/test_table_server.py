import http.client
import json
import socket
import sqlite3
import threading
import time

import pytest
from table_campaign import SECRET, Dice, Pair, Script, attack, campaign, check, sees, verdict

from sakaki_gm.table import engine, host, server, store
from sakaki_gm.table.__main__ import _arguments, _is_public_url, _seat_link, _wanted_seat, _write_links, main
from sakaki_gm.table.helper import Helper
from sakaki_gm.table.host import Busy, Table
from sakaki_gm.table.seats import SeatError, Seats
from sakaki_gm.table.server import make_server
from sakaki_gm.table.teller import NoAnswer


class Page:
    """A browser with one cookie."""

    def __init__(self, port):
        self.port, self.cookie = port, ""

    def ask(self, method, path, data=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        home = f"127.0.0.1:{self.port}"
        self.headers = {}
        sent = {"Host": home, "Origin": f"http://{home}", "Cookie": self.cookie, **headers}
        body = json.dumps(data or {}) if method == "POST" else None
        connection.request(method, path, body, {k: v for k, v in sent.items() if v})
        answer = connection.getresponse()
        text = answer.read()
        self.headers = answer.headers
        if cookie := answer.headers.get("Set-Cookie"):
            assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
            self.cookie = cookie.split(";")[0]
        kind = answer.headers["Content-Type"]
        return answer.status, json.loads(text) if "json" in kind else text.decode()

    def events(self, path="/api/events"):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("GET", path, headers={"Cookie": self.cookie})
        answer = connection.getresponse()
        assert answer.status == 200
        seen, kind = [], ""

        def listen():
            nonlocal kind
            try:
                for line in answer:
                    text = line.decode().rstrip("\n")
                    if text.startswith("event: "):
                        kind = text[7:]
                    elif text.startswith("data: "):
                        seen.append((kind, json.loads(text[6:])))
            except (OSError, ValueError):
                pass
            seen.append(("closed", None))

        threading.Thread(target=listen, daemon=True).start()
        return seen


def wait_for(condition):
    for _ in range(300):
        if found := condition():
            return found
        time.sleep(0.02)
    raise AssertionError("It never happened")


@pytest.fixture
def play(tmp_path):
    running = []

    def begin(script, *dice, **options):
        db, path, ids = campaign(tmp_path)
        db.close()
        table = Table(path, script, rng=Dice(*dice), **options)
        server, app = make_server(table, "127.0.0.1", 0, ["127.0.0.1"])
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        running.append((server, table))
        port = server.server_address[1]
        gm = Page(port)
        assert gm.ask("POST", "/api/gm/join", {"secret": app.gm_link.split("/")[-1]})[0] == 200

        def player(name, *characters):
            _status, made = gm.ask(
                "POST", "/api/gm/seats", {"name": name, "characters": list(characters)})
            page = Page(port)
            token = made["link"].split("/")[-1]
            assert page.ask("POST", "/api/join", {"token": token})[0] == 200
            return page, token

        return table, ids, gm, player

    yield begin
    for server, table in running:
        server.shutdown()
        server.server_close()
        table.stop()


def ready(table):
    wait_for(lambda: table.status == "ready")


def act(page, character, text="I look around.", request="r1"):
    return page.ask("POST", "/api/act", {"character": character, "text": text, "request": request})


def test_two_players_play_a_turn(play):
    script = Script([verdict(checks=[check()])], ["Tess slips along the wall."])
    table, ids, _gm, player = play(script, 15)
    zoey, _ = player("Zoey", ids.tess)
    avery, _ = player("Avery", ids.bram)
    seen = avery.events()
    assert act(zoey, ids.tess, "I sneak past.") == (202, {})
    wait_for(lambda: any(kind == "told" for kind, _ in seen))
    ready(table)
    kinds = [kind for kind, _ in seen if kind in ("action", "dice", "story", "told")]
    assert kinds == ["action", "dice", "story", "told"]
    assert ("action", {"who": "Tess", "text": "I sneak past."}) in seen
    _status, state = avery.ask("GET", "/api/state")
    assert [line["kind"] for line in state["log"]] == ["action", "dice", "story"]
    assert (state["status"], state["acting"], state["live"]) == ("ready", "", None)
    assert state["mine"][0]["name"] == "Bram" and state["mine"][0]["hp"] == 20
    assert state["mine"][0]["skills"] == []
    assert state["party"][0]["name"] == "Tess" and "hp" not in state["party"][0]
    assert state["here"] == [{"id": ids.odile, "name": "Odile", "text": "The innkeeper.",
                              "condition": "unhurt", "picture": None, "effects": []}]
    assert {s["name"]: s["online"] for s in state["seats"]} == {"Zoey": False, "Avery": True}


def test_players_never_receive_secrets(play):
    script = Script([verdict(ruling="Snikket hides")])
    table, ids, gm, player = play(script)
    page, _ = player("Zoey", ids.tess)
    streams = {"player": page.events(), "gm": gm.events("/api/gm/events"),
               "open": gm.events("/api/gm/events?secrets=1")}
    act(page, ids.tess)
    wait_for(lambda: any(kind == "told" for kind, _ in streams["open"]))
    ready(table)
    state = page.ask("GET", "/api/state")[1]
    for text in (json.dumps(state), str(streams["player"]), str(streams["gm"])):
        assert SECRET not in text and "Snikket" not in text
    assert "Snikket hides" in str(streams["open"])
    with pytest.raises(ValueError):
        table.publish("gm", {"x": 1})


def test_a_link_works_once_and_a_new_one_ends_the_old_page(play):
    _table, ids, gm, player = play(Script([]))
    page, token = player("Zoey", ids.tess)
    assert page.ask("POST", "/api/join", {"token": token})[0] == 400
    seen = page.events()
    seat = gm.ask("GET", "/api/gm/seats")[1]["seats"][0]
    assert seat["joined"] and "invite" not in seat and "session" not in seat
    status, made = gm.ask("POST", "/api/gm/seats/link", {"seat": seat["id"]})
    assert status == 200
    wait_for(lambda: seen and seen[-1][0] == "closed")
    assert page.ask("GET", "/api/state")[0] == 401
    assert page.ask("POST", "/api/join", {"token": made["link"].split("/")[-1]})[0] == 200
    assert page.ask("GET", "/api/state")[0] == 200
    assert gm.ask("POST", "/api/gm/seats/remove", {"seat": seat["id"]})[0] == 200
    assert page.ask("GET", "/api/state")[0] == 401


def test_who_may_do_what(play):
    table, ids, gm, player = play(Script([verdict()]))
    page, _ = player("Zoey", ids.tess)
    stranger = Page(page.port)
    assert act(page, ids.bram)[0] == 403
    assert page.ask("POST", "/api/act", {"character": True, "text": "x"})[0] == 403
    for path in ("/api/gm/undo", "/api/gm/pause", "/api/gm/seats"):
        assert page.ask("POST", path)[0] == stranger.ask("POST", path)[0] == 401
    assert stranger.ask("GET", "/api/state")[0] == 401
    assert stranger.ask("GET", "/api/gm/events?secrets=1")[0] == 401
    assert stranger.ask("POST", "/api/gm/join", {"secret": "guess"})[0] == 400
    assert act(page, ids.tess, "   ")[0] == 400 and act(page, ids.tess, "x" * 1001)[0] == 400
    assert table.status == "ready"


def test_other_websites_are_kept_out(play):
    _table, ids, _gm, player = play(Script([]))
    page, _ = player("Zoey", ids.tess)
    assert page.ask("GET", "/api/state", Host="evil.example")[0] == 421
    for origin in ("http://evil.example", "null", ""):
        assert page.ask("POST", "/api/act", Origin=origin)[0] == 403
    assert page.ask("POST", "/api/act", {"text": "x" * 70_000})[0] == 413
    for path in ("/static/../server.py", "/static/%2e%2e/server.py", "/static/", "/nope"):
        assert page.ask("GET", path)[0] == 404
    assert page.ask("GET", "/static/theme.css")[0] == 200


def test_sending_twice_plays_once_and_nobody_acts_in_between(play):
    class Slow(Script):
        go = threading.Event()

        def ask_json(self, *args, **options):
            self.go.wait(5)
            return super().ask_json(*args, **options)

    script = Slow([verdict(), verdict()])
    table, ids, gm, player = play(script)
    zoey, _ = player("Zoey", ids.tess)
    avery, _ = player("Avery", ids.bram)
    assert act(zoey, ids.tess)[0] == 202
    assert act(zoey, ids.tess)[0] == 202
    status, answer = act(avery, ids.bram)
    assert status == 409 and "acting" in answer["error"]
    # The page can be loaded while the referee thinks.
    state = avery.ask("GET", "/api/state")[1]
    assert (state["status"], state["acting"], state["live"]["text"]) == (
        "thinking", "Tess", "I look around.")
    assert gm.ask("POST", "/api/gm/undo")[0] == 409
    Slow.go.set()
    ready(table)
    assert len(script.referee) == 1
    gm.ask("POST", "/api/gm/pause", {"paused": True})
    assert act(avery, ids.bram, request="r2")[0] == 409
    gm.ask("POST", "/api/gm/pause", {"paused": False})
    assert act(avery, ids.bram, request="r2")[0] == 202
    ready(table)


def test_a_broken_story_is_told_again_by_itself(play):
    script = Script([verdict(checks=[check()])], [NoAnswer("machine off"), "All is well."])
    table, ids, gm, player = play(script, 15, retry_after=(0.3,))
    page, _ = player("Zoey", ids.tess)
    seen = gm.events("/api/gm/events?secrets=1")
    act(page, ids.tess)
    wait_for(lambda: table.status == "waiting")
    state = page.ask("GET", "/api/state")[1]
    assert state["live"]["dice"] and "machine off" not in json.dumps(state)
    assert act(page, ids.tess, request="r2")[0] == 409
    ready(table)
    log = page.ask("GET", "/api/state")[1]["log"]
    assert [line["text"] for line in log][-1] == "All is well." and len(log) == 3
    assert ("trouble", {"text": "machine off"}) in seen


def test_a_waiting_turn_survives_a_restart_and_can_be_dropped(play, tmp_path):
    script = Script([verdict(checks=[check()])], [NoAnswer("off")])
    table, ids, _gm, player = play(script, 15, retry_after=())
    page, _ = player("Zoey", ids.tess)
    act(page, ids.tess)
    wait_for(lambda: table.status == "waiting")
    with pytest.raises(Busy):
        Table(table.campaign, script)
    table.stop()
    again = Table(table.campaign, Script([]), retry_after=())
    assert again.status == "waiting" and again.now()["live"]["dice"]
    assert again.seats.by_session(page.cookie.split("=", 1)[1]).name == "Zoey"
    again.drop()
    assert again.status == "ready" and again.now()["live"] is None
    again.stop()


def test_a_refused_action_tells_only_that_player(play):
    class Silent(Script):
        def ask_json(self, *_args, **_options):
            raise NoAnswer("secret machine name")

    table, ids, _gm, player = play(Silent([]))
    zoey, _ = player("Zoey", ids.tess)
    avery, _ = player("Avery", ids.bram)
    mine, theirs = zoey.events(), avery.events()
    act(zoey, ids.tess)
    refused = wait_for(lambda: [d for k, d in mine if k == "refused"])
    assert "try again" in refused[0]["text"] and "machine" not in refused[0]["text"]
    ready(table)
    assert not [d for k, d in theirs if k == "refused"]
    assert zoey.ask("GET", "/api/state")[1]["log"] == []


def test_undo_and_retell(play):
    script = Script([verdict(checks=[attack(target="Odile")])], ["Odile falls.", "Down she goes, Odile."])
    table, ids, gm, player = play(script, 15, 2)
    page, _ = player("Zoey", ids.tess)
    act(page, ids.tess, "I stab.")
    wait_for(lambda: len(page.ask("GET", "/api/state")[1]["log"]) == 3)
    ready(table)
    assert gm.ask("POST", "/api/gm/retell")[0] == 200
    wait_for(lambda: page.ask("GET", "/api/state")[1]["log"][-1:] and
             page.ask("GET", "/api/state")[1]["log"][-1]["text"] == "Down she goes, Odile.")
    ready(table)
    state = page.ask("GET", "/api/state")[1]
    assert len(state["log"]) == 3 and state["here"][0]["condition"] == "down"
    table.call(lambda engine: store.set_public_text(engine.db, "world", "prompt", "Edited."))
    status, answer = gm.ask("POST", "/api/gm/undo")
    assert status == 409 and answer["changed"] == ["table_public"]
    assert gm.ask("POST", "/api/gm/undo", {"lose_edits": True})[0] == 200
    state = page.ask("GET", "/api/state")[1]
    assert state["log"] == [] and state["here"][0]["condition"] == "unhurt"
    assert state["seat"]["name"] == "Zoey"


def test_older_lines_and_whispers(play):
    table, ids, _gm, player = play(Script([]))
    zoey, _ = player("Zoey", ids.tess)
    avery, _ = player("Avery", ids.bram)

    def fill(engine):
        with engine.db:
            for number in range(60):
                engine.db.execute("INSERT INTO log (speaker, message, visibility) "
                                  "VALUES ('GM', ?, 'table')", (f"line {number}",))
        store.whisper(engine.db, 1, "Only for Zoey.")

    table.call(fill)
    log = zoey.ask("GET", "/api/state")[1]["log"]
    assert len(log) == 50 and log[-1]["kind"] == "whisper"
    older = zoey.ask("GET", f"/api/log?before={log[0]['id']}")[1]["log"]
    assert [line["text"] for line in older][-1] == "line 10" and len(older) == 11
    assert "Only for Zoey" not in json.dumps(avery.ask("GET", "/api/state")[1])
    assert zoey.ask("GET", "/api/log?before=x")[0] == 400


def test_the_demo_starts_with_a_scene_and_only_trained_skills(tmp_path):
    from sakaki_gm.table.demo import build

    db, tess, _bram = build(tmp_path / "demo.db")
    scene = store.load_scene(db)
    assert scene.lines[0]["speaker"] == "GM" and "Perrin" in scene.lines[0]["message"]
    trained = [s["name"] for s in scene.by_id(tess).skills if s["proficient"]]
    assert trained == ["Perception", "Stealth"]


def test_pictures_reach_the_page(play, monkeypatch):
    from types import SimpleNamespace

    from sakaki_gm.table import state as page_state

    table, ids, _gm, player = play(Script([]))
    page, _ = player("Zoey", ids.tess)
    table.call(lambda engine: store.set_public_text(engine.db, "note", 1, "A torn map."))
    assert page.ask("GET", "/api/state")[1]["handouts"] == [
        {"title": "Plot", "text": "A torn map.", "picture": None}]
    fake = SimpleNamespace(for_state=lambda _table: {
        "scene": "/pictures/a", "people": {ids.odile: "/pictures/b"},
        "handouts": {1: "/pictures/c"}}, put_in_log=lambda _table, _db, _lines: None)
    monkeypatch.setattr(page_state, "part", lambda name: fake if name == "pictures" else None)
    state = page.ask("GET", "/api/state")[1]
    assert (state["scene_picture"], state["here"][0]["picture"], state["handouts"][0]["picture"]
            ) == ("/pictures/a", "/pictures/b", "/pictures/c")


def test_the_sheet_and_quests_keep_the_gms_plans(play):
    table, ids, _gm, player = play(Script([]))

    def plan(engine):
        with engine.db:
            engine.db.execute("UPDATE characters SET data=json_set(data, '$.notes', ?) WHERE id=?",
                              (SECRET, ids.tess))

    table.call(plan)
    page, token = player("Zoey", ids.tess)
    state = page.ask("GET", "/api/state")[1]
    assert state["quests"] == [] and state["mine"][0]["notes"] == ""
    assert SECRET not in json.dumps(state) and "betrayal" not in json.dumps(state)
    stored = table.seats.path.read_text()
    assert token not in stored and page.cookie.split("=", 1)[1] not in stored
    assert table.seats.path.stat().st_mode & 0o777 == 0o600


def test_only_the_home_network_and_with_a_strict_policy(play, monkeypatch):
    _table, ids, _gm, player = play(Script([]))
    page, _ = player("Zoey", ids.tess)
    page.ask("GET", "/static/theme.css")
    assert "default-src 'none'" in page.headers["Content-Security-Policy"]
    assert page.headers["X-Content-Type-Options"] == "nosniff"
    monkeypatch.setattr(server, "_is_home_address", lambda _address: False)
    assert page.ask("GET", "/api/state")[0] == 403


def test_half_an_emoji_harms_nobody(play):
    table, ids, _gm, player = play(Script([verdict()]))
    zoey, _ = player("Zoey", ids.tess)
    avery, _ = player("Avery", ids.bram)
    seen = avery.events()
    assert act(zoey, ids.tess, "I wave \ud83d")[0] == 202
    wait_for(lambda: any(kind == "told" for kind, _ in seen))
    assert ("action", {"who": "Tess", "text": "I wave ?"}) in seen
    assert avery.ask("GET", "/api/state")[0] == 200
    assert avery.ask("POST", "/api/join", {"token": "\ud83d"})[0] == 400


def test_a_code_can_be_typed_at_the_join_page(play):
    table, ids, gm, _player = play(Script([]))
    assert gm.ask("GET", "/join") == gm.ask("GET", "/join/K7QM-2XWD-9HTR")
    made = gm.ask("POST", "/api/gm/seats", {"name": "Zoey", "characters": [ids.tess]})[1]
    assert made["link"].endswith(f"/join/{made['code']}")
    page = Page(gm.port)
    typed = made["code"].lower().replace("-", " ")
    assert page.ask("POST", "/api/join", {"token": typed})[0] == 200
    assert page.ask("GET", "/api/state")[1]["campaign"] == table.number == 1


def test_cookies_of_other_programs_and_tables_do_not_matter(play):
    _table, ids, _gm, player = play(Script([]))
    page, _ = player("Zoey", ids.tess)
    mine = page.cookie
    for others in ('prefs={"a":1}', "a=b c", "a[]=1", "table_seat_1=other"):
        page.cookie = f"{others}; {mine}"
        assert page.ask("GET", "/api/state")[0] == 200


def test_a_restart_ends_the_game_masters_session(play):
    table, _ids, _gm, _player = play(Script([]))
    app = server.App(table, ["127.0.0.1"], 1)
    session = app.gm_join(app.gm_secret)
    assert app.is_gm(session) and not app.is_gm("") and not app.is_gm("guess")
    assert not server.App(table, ["127.0.0.1"], 1).is_gm(session)


def test_a_seat_that_cannot_be_stored_is_not_changed(tmp_path, monkeypatch):
    seats = Seats(tmp_path / "seats.json")
    _seat, token = seats.add("Zoey", [1])

    def full(self):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(Seats, "_save", full)
        for change in (lambda: seats.join(token), lambda: seats.add("Avery", []),
                       lambda: seats.remove(1), lambda: seats.new_link(1)):
            with pytest.raises(OSError):
                change()
    assert seats.join(token)[0].name == "Zoey"
    seats.add("Avery", [])
    (tmp_path / "seats.json").write_text('{"next": 2')
    with pytest.raises(SeatError, match="damaged"):
        Seats(tmp_path / "seats.json")


def test_retries_go_on_after_a_pause_and_a_restart(play):
    script = Script([verdict()], [NoAnswer("off"), "Told."])
    table, ids, gm, player = play(script, retry_after=(0.2,))
    page, _ = player("Zoey", ids.tess)
    gm.ask("POST", "/api/gm/pause", {"paused": False})
    act(page, ids.tess)
    wait_for(lambda: table._waiting)
    table.pause(True)
    time.sleep(0.4)
    assert table.status == "paused" and len(script.told) == 1
    table.stop()
    again = Table(table.campaign, script, retry_after=(0.3,))
    again.pause(True)
    time.sleep(0.5)
    assert again.status == "paused"
    again.pause(False)
    ready(again)
    assert again.read(lambda db: store.public_lines(db))[-1]["message"] == "Told."
    again.stop()


def test_a_restart_alone_tells_the_waiting_story(play):
    table, ids, _gm, player = play(Script([verdict()], [NoAnswer("off")]), retry_after=())
    page, _ = player("Zoey", ids.tess)
    act(page, ids.tess)
    wait_for(lambda: table.status == "waiting")
    table.stop()
    again = Table(table.campaign, Script([], ["Told."]), retry_after=(0.1,))
    ready(again)
    again.stop()


def test_a_locked_file_does_not_freeze_the_table(play, monkeypatch):
    class Locked(Script):
        """Another program takes the file while the referee thinks."""

        def ask_json(self, *args, **options):
            if not self.referee:
                self.other = sqlite3.connect(self.path, check_same_thread=False)
                self.other.execute("BEGIN EXCLUSIVE")
            return super().ask_json(*args, **options)

    script = Locked([verdict(), verdict()])
    monkeypatch.setattr(host, "LOOK_AGAIN", 0.3)
    table, ids, gm, player = play(script)
    script.path = table.campaign
    table.call(lambda engine: engine.db.execute("PRAGMA busy_timeout=100").fetchall())
    page, _ = player("Zoey", ids.tess)
    seen = gm.events("/api/gm/events?secrets=1")
    act(page, ids.tess)
    wait_for(lambda: any(kind == "trouble" for kind, _ in seen))
    ready(table)
    script.other.rollback()
    time.sleep(0.5)
    assert act(page, ids.tess, request="r2")[0] == 202
    ready(table)
    assert page.ask("GET", "/api/state")[1]["log"]


def test_the_gm_learns_why_a_waiting_turn_cannot_be_finished(play):
    table, ids, gm, player = play(Script([verdict()], [NoAnswer("off")]), retry_after=())
    page, _ = player("Zoey", ids.tess)
    act(page, ids.tess)
    wait_for(lambda: table.status == "waiting")

    def remove(engine):
        with engine.db:
            engine.db.execute("DELETE FROM characters WHERE id=?", (ids.tess,))

    table.call(remove)
    assert gm.ask("POST", "/api/gm/finish")[0] == 200
    wait_for(lambda: "Drop this turn" in table.trouble)
    wait_for(lambda: table.status == "waiting")
    assert gm.ask("POST", "/api/gm/drop")[0] == 200 and table.status == "ready"


def test_nobody_waits_for_the_recap(play, monkeypatch):
    from sakaki_gm.table import engine as turns

    class Slow(Script):
        go = threading.Event()

        def tell(self, *args, **options):
            self.go.wait(5)
            return super().tell(*args, **options)

    monkeypatch.setattr(turns, "RECAP_AFTER_LINES", 1)
    recapper = Slow([], ["They met Odile."])
    table, ids, _gm, player = play(Script([verdict(), verdict()]), helper=Helper(recapper))
    page, _ = player("Zoey", ids.tess)
    act(page, ids.tess)
    wait_for(lambda: len(page.ask("GET", "/api/state")[1]["log"]) == 2)
    ready(table)
    start = time.monotonic()
    table.undo()
    assert time.monotonic() - start < 2
    recapper.go.set()
    wait_for(lambda: not table.helper.find("recap", (1, None)).runs)
    # The story it was made from is gone, so this recap is thrown away.
    assert table.call(lambda engine: store.load_scene(engine.db).recap) == ""
    act(page, ids.tess, request="r2")
    wait_for(lambda: table.read(lambda db: store.load_scene(db).recap) == "They met Odile.")


def test_what_the_other_parts_build_on(play, monkeypatch):
    from types import SimpleNamespace

    from sakaki_gm.table.server import Reply

    asked = []

    def register(app):
        app.route("GET", "/pictures/*", lambda r: {"rest": r.path_rest, "seat": bool(r.seat)},
                  who="any")
        app.route("POST", "/api/gm/big", lambda r: Reply(200, b"ok", "text/plain"), who="gm",
                  max_body=200_000)
        app.table.watch(lambda kind, data, to: asked.append((kind, to)))
        app.table.watch(lambda *_args: 1 / 0)

    fake = SimpleNamespace(register=register)
    monkeypatch.setattr(server, "part", lambda name: fake if name == "pictures" else None)
    table, ids, gm, player = play(Script([verdict()]))
    page, _ = player("Zoey", ids.tess)
    assert page.ask("GET", "/pictures/a/b")[1] == {"rest": "a/b", "seat": True}
    assert gm.ask("GET", "/pictures/a")[1] == {"rest": "a", "seat": False}
    assert Page(page.port).ask("GET", "/pictures/a")[0] == 401
    assert gm.ask("POST", "/api/gm/big", {"x": "y" * 100_000})[0] == 200
    act(page, ids.tess)
    ready(table)
    wait_for(lambda: ("told", "all") in asked and ("changed", "all") in asked)
    with pytest.raises(ValueError, match="taken"):
        register(server.App(table, ["127.0.0.1"], 1))


def test_events_are_numbered_and_a_page_can_join_in_the_middle(play):
    class Slow(Script):
        go = threading.Event()

        def tell(self, messages, on_text=lambda _t: None, on_withdrawn=lambda: None, **options):
            on_text("Once upon ")
            self.go.wait(5)
            return super().tell(messages, on_text, on_withdrawn, **options)

    table, ids, _gm, player = play(Slow([verdict()], ["a time."]))
    page, _ = player("Zoey", ids.tess)
    stream = table.open_stream(None, secrets=True)
    act(page, ids.tess)
    state = wait_for(lambda: (s := page.ask("GET", "/api/state")[1])["live"]
                     and s["live"]["story"] and s)
    assert state["live"]["story"] == "Once upon " and state["status"] == "telling"
    Slow.go.set()
    ready(table)
    numbers, later = [], []
    while not stream.queue.empty():
        number, kind, _data = stream.queue.get()
        numbers.append(number)
        if number > state["seq"]:
            later.append(kind)
    assert numbers == list(range(numbers[0], numbers[0] + len(numbers)))
    assert [k for k in later if k != "seat"] == ["story", "told", "status", "changed"]
    table.pause(True)
    assert stream.queue.get(timeout=1)[1] == "status"


@pytest.mark.parametrize("late", [False, True])
def test_a_correction_reaches_the_pages_and_the_log(play, monkeypatch, late):
    go = threading.Event()

    def checked():
        go.wait(5)
        return ({"sentences": {"2": {"who": "", "gets": "golden key", "is": "invented"}}},
                {"2": {"wrong": True, "better": "He nods."}})

    monkeypatch.setattr(engine, "CHECK_SECONDS", 0.05 if late else 5)
    script = Pair([verdict()], ["Tess waits. He gives her a golden key."], views=[sees("I wait.")], checks=[checked])
    table, ids, _gm, player = play(script)
    page, _ = player("Zoey", ids.tess)
    stream = table.open_stream(None, secrets=False)
    act(page, ids.tess)
    if late:
        ready(table)
        assert page.ask("GET", "/api/state")[1]["log"][-1]["text"].endswith("golden key.")
    go.set()
    wait_for(lambda: (log := page.ask("GET", "/api/state")[1]["log"]) and log[-1]["text"] == "Tess waits. He nods.")
    ready(table)
    seen = []
    while not stream.queue.empty():
        seen.append(stream.queue.get()[1:])
    kinds = [kind for kind, _data in seen]
    if late:  # the pages may show the next turn already, so they only load the log again
        assert "corrected" not in kinds
    else:
        assert json.loads(dict(seen)["corrected"])["changed"] == ["He nods."]
        assert kinds.index("told") < kinds.index("corrected")
    assert kinds[-1] == "changed"


def test_looking_changes_nothing(play):
    table, ids, _gm, _player = play(Script([]))

    def spoil(db):
        with db:
            db.execute("DELETE FROM characters")

    table.read(spoil)
    assert table.read(lambda db: len(store.load_scene(db).people)) == 4


def test_seats_from_the_start_command(play, tmp_path, capsys):
    table, ids, _gm, _player = play(Script([]))
    app = server.App(table, ["tablehost"], 80)
    assert {"tablehost", "tablehost:80"} == app.hosts
    for text, characters in (("Zoey", []), ("zoey = tess", [ids.tess]), ("Zoey", [ids.tess]),
                             ("Zoey=Bram, Tess", [ids.tess, ids.bram])):
        link, trouble = _seat_link(table, app, *_wanted_seat(text))
        assert link.startswith("http://tablehost:80/join/") and not trouble
        assert [s.characters for s in table.seats.all()] == [characters]
    with pytest.raises(SeatError, match="needs a name"):
        _wanted_seat("=Tess")
    (tmp_path / "no.db").write_text("not a campaign, but long enough to look like a file")
    for arguments in ([str(tmp_path / "gone.db")], [str(tmp_path / "no.db")],
                      [str(table.campaign)], [str(table.campaign), "--port", "70000"],
                      [str(table.campaign), "--listen", "8.8.8.8"]):
        with pytest.raises(SystemExit) as stopped:
            main([*arguments, "--model", "x"])
        assert stopped.value.code == 2
    assert "Traceback" not in capsys.readouterr().err


def test_a_turn_nobody_typed(play):
    table, ids, _gm, player = play(Script([verdict(), verdict()]))
    page, _ = player("Zoey", ids.tess)
    seen = page.events()
    table.play(lambda engine: engine.take_turn(ids.tess, {ids.tess}, "I wait."))
    wait_for(lambda: any(kind == "told" for kind, _ in seen))
    ready(table)
    assert len(page.ask("GET", "/api/state")[1]["log"]) == 2

    def fails(_engine):
        raise ValueError("odd")

    table.play(fails)
    wait_for(lambda: "odd" in table.trouble)
    ready(table)


def test_an_ally_with_a_seat_gets_a_turn_in_the_first_round(play):
    # Tess misses; Bram 15, Snikket 5.
    table, ids, _gm, player = play(Script([verdict(checks=[attack()])]), 2, 15, 5)
    zoey, _ = player("Zoey", ids.tess)
    player("Avery", ids.bram)

    def prepare(engine):
        store.set_present(engine.db, ids.snikket)
        with engine.db:
            engine.db.execute("UPDATE characters SET campaign_role='ally' WHERE id=?", (ids.bram,))

    table.call(prepare)
    act(zoey, ids.tess, "I stab Snikket.")
    ready(table)
    fight = wait_for(lambda: zoey.ask("GET", "/api/state")[1]["fight"])
    assert [entry["name"] for entry in fight["order"] if entry["now"]] == ["Bram"]
    assert table.call(lambda engine: engine.played) == {ids.tess, ids.bram}


def test_a_seat_gets_other_characters_and_keeps_its_page(play):
    table, ids, gm, player = play(Script([verdict()]))
    page, _ = player("Zoey", ids.tess)
    seat = gm.ask("GET", "/api/gm/seats")[1]["seats"][0]["id"]
    seen = page.events()
    where = "/api/gm/seats/characters"
    assert page.ask("POST", where, {"seat": seat, "characters": [ids.bram]})[0] == 401
    assert gm.ask("POST", where, {"seat": seat, "characters": ["1"]})[0] == 400
    assert gm.ask("POST", where, {"seat": 99, "characters": []})[0] == 400
    assert gm.ask("POST", where, {"seat": seat, "characters": [ids.bram]})[0] == 200
    wait_for(lambda: any(kind == "changed" for kind, _ in seen))
    assert [c["id"] for c in page.ask("GET", "/api/state")[1]["mine"]] == [ids.bram]
    assert act(page, ids.bram)[0] == 202
    ready(table)


@pytest.mark.parametrize("change", ["remove", "link", "characters"])
def test_a_request_that_was_held_open_counts_as_of_its_end(play, change):
    script = Script([verdict()])
    table, ids, gm, player = play(script)
    page, _ = player("Zoey", ids.tess)
    home = f"127.0.0.1:{page.port}"
    body = json.dumps({"character": ids.tess, "text": "I burn the inn.", "request": "r1"}).encode()
    head = (f"POST /api/act HTTP/1.1\r\nHost: {home}\r\nOrigin: http://{home}\r\nCookie: {page.cookie}\r\n"
            f"Content-Length: {len(body)}\r\n\r\n").encode()
    with socket.create_connection(("127.0.0.1", page.port), timeout=10) as line:
        line.sendall(head + body[:-1])
        time.sleep(0.3)  # until the server waits for the last byte
        what = {"seat": 1, "characters": [ids.bram]} if change == "characters" else {"seat": 1}
        assert gm.ask("POST", f"/api/gm/seats/{change}", what)[0] == 200
        line.sendall(body[-1:])
        status = int(line.recv(100).split()[1])
    assert status == (403 if change == "characters" else 401) and script.referee == []


def test_an_undone_character_leaves_its_seat(play):
    table, ids, _gm, player = play(Script([verdict()]))
    page, _ = player("Zoey", ids.tess)
    act(page, ids.tess)
    ready(table)

    def join(engine):
        with engine.db:
            return engine.db.execute(
                "INSERT INTO characters (name, data, campaign_role) VALUES ('Nell', '{}', 'player')"
            ).lastrowid

    nell = table.call(join)
    table.seats.set_characters(1, [ids.tess, nell])
    table.undo(lose_edits=True)
    assert table.seats.get(1).characters == [ids.tess]
    # The next person gets the same number, but not the old player.
    assert table.call(join) == nell and table.seats.get(1).characters == [ids.tess]
    assert Seats(table.seats.path).get(1).characters == [ids.tess]


def test_a_pause_during_a_turn_shows(play):
    class Slow(Script):
        go = threading.Event()

        def ask_json(self, *args, **options):
            self.go.wait(5)
            return super().ask_json(*args, **options)

    table, ids, _gm, player = play(Slow([verdict()]))
    page, _ = player("Zoey", ids.tess)
    assert page.ask("GET", "/api/state")[1]["paused"] is False
    act(page, ids.tess)
    table.pause(True)
    state = page.ask("GET", "/api/state")[1]
    assert (state["status"], state["paused"]) == ("thinking", True)
    Slow.go.set()
    wait_for(lambda: table.status == "paused")


def test_parts_end_with_the_table(tmp_path):
    from table_campaign import campaign
    _db, path, _ids = campaign(tmp_path)
    table, seen = Table(path, Script([])), []
    table.at_stop(lambda: 1 / 0)
    table.at_stop(lambda: seen.append("ended"))
    table.stop()
    table.stop()
    assert seen == ["ended"]


def test_a_change_that_fails_leaves_no_turn_behind(play, monkeypatch):
    table, ids, _gm, player = play(
        Script([verdict()], [NoAnswer("off"), "Told.", "Told again."]), retry_after=(0.3,) * 9)
    page, _ = player("Zoey", ids.tess)
    act(page, ids.tess)
    wait_for(lambda: table.status == "waiting")
    hurry(table)
    other = locked(table.campaign, "IMMEDIATE")
    with pytest.raises(sqlite3.OperationalError):
        table.drop()
    other.rollback()
    ready(table)

    def full(_existing):
        raise OSError("disk full")

    monkeypatch.setattr(table.seats, "keep_characters", full)
    table.retell()
    ready(table)
    assert table.read(store.load_scene).lines[-1]["message"] == "Told again."


def locked(path, how):
    other = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    other.execute(f"BEGIN {how}")
    return other


def hurry(table):
    table.call(lambda engine: engine.db.execute("PRAGMA busy_timeout=100").fetchall())


@pytest.mark.parametrize("how", ["IMMEDIATE", "EXCLUSIVE"])
def test_a_told_story_is_saved_when_the_lock_ends(play, monkeypatch, how):
    monkeypatch.setattr(host, "LOOK_AGAIN", 0.2)

    class Locked(Script):
        """Another program takes the file while the story is told."""

        def tell(self, *args, **options):
            if not self.told:
                self.other = locked(self.path, how)
            return super().tell(*args, **options)

    script = Locked([verdict()], ["Once.", "Twice."])
    table, ids, gm, player = play(script, retry_after=(0.2,) * 20)
    script.path = table.campaign
    hurry(table)
    page, _ = player("Zoey", ids.tess)
    act(page, ids.tess)
    wait_for(lambda: table.trouble)
    time.sleep(0.3)
    script.other.rollback()
    wait_for(lambda: table.status == "ready" and table.read(store.load_scene).lines)
    assert len(script.referee) == 1


def test_nobody_begins_while_the_table_looks_again(play, monkeypatch):
    table, ids, _gm, player = play(Script([verdict()]))
    page, _ = player("Zoey", ids.tess)
    looking, go = threading.Event(), threading.Event()
    look = table._look_for_waiting_turn

    def slow(engine):
        looking.set()
        go.wait(5)
        look(engine)

    monkeypatch.setattr(table, "_look_for_waiting_turn", slow)
    table.start(table._look_again)
    assert looking.wait(5)
    assert act(page, ids.tess)[0] == 409
    go.set()
    ready(table)
    assert act(page, ids.tess, request="r2")[0] == 202
    ready(table)


def test_looking_at_a_locked_file_ends(play, monkeypatch):
    table, _ids, _gm, _player = play(Script([]))
    monkeypatch.setattr(host, "READ_SECONDS", 0.3)
    other = locked(table.campaign, "EXCLUSIVE")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        table.read(store.load_scene)
    other.rollback()
    assert table.read(store.load_scene).people


def test_a_tunnel_on_this_machine_brings_the_public_address(tmp_path, monkeypatch):
    _db, path, ids = campaign(tmp_path)
    table = Table(path, Script([verdict()]))
    web, app = make_server(table, "127.0.0.1", 0, ["127.0.0.1"], "https://table.example.com")
    threading.Thread(target=web.serve_forever, args=(0.01,), daemon=True).start()
    try:
        port = web.server_address[1]
        name = "table.example.com"
        there = {"Host": name, "Origin": f"https://{name}"}
        _seat, token = table.seats.add("Zoey", [ids.tess])
        assert app.invite(token) == f"https://{name}/join/{token}"
        assert app.gm_link.startswith(f"https://{name}/gm/")
        page = Page(port)
        for wrong in ({**there, "Origin": f"http://{name}"}, {**there, "Origin": ""},
                      {**there, "Origin": "https://evil.example.com"}):
            assert page.ask("POST", "/api/join", {"token": token}, **wrong)[0] == 403
        assert page.ask("GET", "/", Host="other.example.com")[0] == 421
        assert page.ask("POST", "/api/join", {"token": token}, **there)[0] == 200
        assert "; Secure" in page.headers["Set-Cookie"]
        assert page.ask("GET", "/api/state", **there)[0] == 200
        assert page.ask("POST", "/api/act", {"character": ids.tess, "text": "I wait."}, **there)[0] == 202
        ready(table)
        # At home without the tunnel it works as before.
        _seat, token = table.seats.add("Avery", [ids.bram])
        home = Page(port)
        assert home.ask("POST", "/api/join", {"token": token})[0] == 200
        assert "Secure" not in home.headers["Set-Cookie"]
        # Another machine cannot go around the tunnel's sign-in with the public name.
        monkeypatch.setattr(server, "_is_this_machine", lambda _address: False)
        assert page.ask("GET", "/api/state", **there)[0] == 421
        assert home.ask("GET", "/api/state")[0] == 200
    finally:
        web.shutdown()
        web.server_close()
        table.stop()


def test_an_odd_spelling_does_not_reach_the_game_masters_routes(play):
    _table, _ids, gm, _player = play(Script([]))
    assert gm.ask("GET", "/api/gm/state")[0] == 200
    for path in ("//api/gm/state", "///api/gm/seats", "//gm", "/api//gm/state", "/./gm",
                 "/x/../gm", "/%67m", "/GM", "/gm;x", "http://127.0.0.1//gm"):
        assert gm.ask("GET", path)[0] == 404, path


def test_the_game_masters_page_can_have_a_name_of_its_own(tmp_path, monkeypatch):
    _db, path, ids = campaign(tmp_path)
    table = Table(path, Script([]))
    web, app = make_server(table, "127.0.0.1", 0, ["127.0.0.1"], "https://table.example.com",
                           "https://gm.example.com")
    threading.Thread(target=web.serve_forever, args=(0.01,), daemon=True).start()
    try:
        port = web.server_address[1]
        players, masters = ({"Host": name, "Origin": f"https://{name}"}
                            for name in ("table.example.com", "gm.example.com"))
        assert app.gm_link.startswith("https://gm.example.com/gm/")
        secret = {"secret": app.gm_link.split("/")[-1]}
        gm = Page(port)
        assert gm.ask("POST", "/api/gm/join", secret, **{**masters, "Origin": players["Origin"]})[0] == 403
        assert gm.ask("POST", "/api/gm/join", secret, **masters)[0] == 200
        assert "; Secure" in gm.headers["Set-Cookie"]
        for page in ("/gm", "/static/gm.js", "/static/theme.css", "/api/gm/state"):
            assert gm.ask("GET", page, **masters)[0] == 200, page
        _status, made = gm.ask("POST", "/api/gm/seats", {"name": "Zoey", "characters": [ids.tess]}, **masters)
        assert made["link"].startswith("https://table.example.com/join/")
        # Even the Game Master's own cookie opens nothing under the players' name.
        for page in ("/gm", "/gm/", f"/gm/{secret['secret']}", "/api/gm", "/api/gm/state",
                     "/api/gm/events", "/api/gm/seats", "/api/gm/pictures", "//gm", "//api/gm/state"):
            assert gm.ask("GET", page, **players)[0] == 404, page
        assert gm.ask("POST", "/api/gm/join", secret, **players)[0] == 404
        assert gm.ask("GET", "/", **players)[0] == 200
        assert gm.ask("GET", "/gm")[0] == 200, "at home it stays where it was"
        monkeypatch.setattr(server, "_is_this_machine", lambda _address: False)
        assert gm.ask("GET", "/gm", **masters)[0] == 421
    finally:
        web.shutdown()
        web.server_close()
        table.stop()


def test_without_a_public_address_none_is_accepted(play):
    _table, _ids, gm, _player = play(Script([]))
    assert gm.ask("GET", "/", Host="table.example.com")[0] == 421
    raw = http.client.HTTPConnection("127.0.0.1", gm.port, timeout=10)
    raw.putrequest("GET", "/", skip_host=True)
    raw.endheaders()
    assert raw.getresponse().status == 421
    assert server._is_this_machine("127.0.0.1") and server._is_this_machine("::1")
    assert not server._is_this_machine("10.0.0.7")


@pytest.mark.parametrize("url, fine", [
    ("https://table.example.com", True), ("http://table.example.com", False), ("https://", False),
    ("https://table", False), ("https://table.example.com:8443", False),
    ("https://table.example.com/table", False), ("https://me@table.example.com", False),
])
def test_which_public_addresses_are_fine(url, fine):
    assert _is_public_url(url) is fine


def test_links_go_into_a_private_file(tmp_path, monkeypatch, capsys):
    from sakaki_gm.table import __main__ as start

    links = tmp_path / "links"
    links.write_text("old")
    links.chmod(0o644)
    _write_links(links, "new")
    assert links.read_text() == "new" and links.stat().st_mode & 0o777 == 0o600

    def once(server, *_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(server.TableServer, "serve_forever", once)
    monkeypatch.setattr(start.signal, "signal", lambda *_args: None)
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    arguments = [str(tmp_path / "new.db"), "--demo", "--model", "x", "--port", str(port),
                 "--public-url", "https://TABLE.example.com/", "--seat", "Zoey=Tess Alder"]
    assert main([*arguments, "--links-file", str(links)]) == 0
    shown, written = capsys.readouterr().out, links.read_text()
    assert "https://table.example.com/gm/" in written and "/join/" in written
    assert "/gm/" not in shown and "/join/" not in shown and str(links) in shown
    assert main([*arguments, "--gm-url", "https://gm.example.com", "--links-file", str(links)]) == 0
    written = links.read_text()
    assert "https://gm.example.com/gm/" in written and "https://table.example.com/join/" in written
    for wrong in ("https://table.example.com", "http://gm.example.com"):
        with pytest.raises(SystemExit):
            main([*arguments, "--gm-url", wrong])
    joined = Seats(tmp_path / "new-table" / "seats.json")
    _seat, session = joined.join(written.split("/join/")[1].split()[0])
    folder = tmp_path / "folder"
    folder.mkdir()
    for wrong in (tmp_path / "missing" / "links", folder):
        with pytest.raises(SystemExit):
            main([*arguments, "--links-file", str(wrong)])
    assert not (tmp_path / "folder.new").exists()
    assert Seats(joined.path).by_session(session), "the old seat still works"
    assert "Traceback" not in capsys.readouterr().err


def test_the_new_way_is_a_trial_that_somebody_asks_for(tmp_path):
    db, path, _ids = campaign(tmp_path)
    db.close()
    for wanted, more in ((False, {}), (True, {"by_list": True})):
        table = Table(path, Script([]), **more)
        try:
            assert table.call(lambda engine: engine.by_list) is wanted
            other = tmp_path / f"other{wanted}"
            other.mkdir()
            db, path_, _ids = campaign(other)
            db.close()
            again = table.open_other(path_, 2)
            try:
                assert again.call(lambda engine: engine.by_list) is wanted
            finally:
                again.stop()
        finally:
            table.stop()
    assert not _arguments([str(path), "--model", "x"])[1].by_list and _arguments([str(path), "--model", "x", "--by-list"])[1].by_list
