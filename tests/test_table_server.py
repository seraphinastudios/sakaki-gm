import http.client
import json
import threading
import time

import pytest
from table_campaign import SECRET, Dice, Script, attack, campaign, check, verdict

from sakaki_gm.table import store
from sakaki_gm.table.host import Busy, Table
from sakaki_gm.table.server import make_server
from sakaki_gm.table.teller import NoAnswer


class Page:
    """A browser with one cookie."""

    def __init__(self, port):
        self.port, self.cookie = port, ""

    def ask(self, method, path, data=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        home = f"127.0.0.1:{self.port}"
        sent = {"Host": home, "Origin": f"http://{home}", "Cookie": self.cookie, **headers}
        body = json.dumps(data or {}) if method == "POST" else None
        connection.request(method, path, body, {k: v for k, v in sent.items() if v})
        answer = connection.getresponse()
        text = answer.read()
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
        threading.Thread(target=server.serve_forever, daemon=True).start()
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
    script = Script([verdict(ruling="Snikket hides", possible=False, reason="not possible here")])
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
    assert again.seats.by_session(page.cookie.split("=")[1]).name == "Zoey"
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
    script = Script([verdict(checks=[attack(target="Odile")])], ["First.", "Second."])
    table, ids, gm, player = play(script, 15, 2)
    page, _ = player("Zoey", ids.tess)
    act(page, ids.tess, "I stab.")
    wait_for(lambda: len(page.ask("GET", "/api/state")[1]["log"]) == 3)
    ready(table)
    assert gm.ask("POST", "/api/gm/retell")[0] == 200
    wait_for(lambda: page.ask("GET", "/api/state")[1]["log"][-1:] and
             page.ask("GET", "/api/state")[1]["log"][-1]["text"] == "Second.")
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
        "handouts": {1: "/pictures/c"}})
    monkeypatch.setattr(page_state, "part", lambda name: fake if name == "pictures" else None)
    state = page.ask("GET", "/api/state")[1]
    assert (state["scene_picture"], state["here"][0]["picture"], state["handouts"][0]["picture"]
            ) == ("/pictures/a", "/pictures/b", "/pictures/c")
