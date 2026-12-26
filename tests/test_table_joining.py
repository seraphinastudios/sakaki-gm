"""New characters: the open invite, the waiting room, and how they come into the story."""
import json
import re
import stat
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from table_campaign import SECRET, Dice, Script, attack, campaign, change, data, table, verdict
from test_table_campaigns import Browser
from test_table_player_page import program, show
from test_table_server import act, ready, wait_for

from sakaki_gm.table import joining, making, server, store
from sakaki_gm.table.engine import StoryWaiting, TurnRefused
from sakaki_gm.table.helper import Helper
from sakaki_gm.table.host import Table
from sakaki_gm.table.joining import Joining, level_of
from sakaki_gm.table.seats import SeatError
from sakaki_gm.table.server import make_server
from sakaki_gm.table.teller import NoAnswer

WEB = Path(server.__file__).parent / "web"
PAST = "I am the lost queen, and everybody owes me gold."


def form(name="Wren", kind="Wizard", level=1, **changes):
    return making.repair({"name": name, "class": kind, "look": "A green coat.", "past": PAST, **changes}, level)


def arrival(name="Wren", key="k1", level=1, **changes):
    return {"form": form(name, level=level, **changes), "level": level, "key": key}


def people(db):
    return {p.name: p for p in store.load_scene(db).people}


# --- the turn --------------------------------------------------------------------


def test_everybody_who_waits_comes_in_with_one_story(tmp_path):
    script = Script([], ["Two strangers shake off the rain."], notes={"event": "Two came.", "left": []})
    game, db, _ids, _seen = table(tmp_path, script)
    turn = game.arrive([arrival(), arrival("Pip", "k2", kind="Rogue")])
    assert turn.story == "Two strangers shake off the rain." and len(script.told) == 1
    now = people(db)
    assert all(now[name].player and now[name].party for name in ("Wren", "Pip"))
    assert data(db, now["Wren"].id)["join_key"] == "k1"
    # Nobody said anything, so nobody is quoted.
    assert [row["speaker"] for row in db.execute("SELECT speaker FROM log")] == ["GM"]
    prompt = script.told[0]
    assert "claimed_by_player" in prompt and PAST in prompt and SECRET not in prompt
    assert script.referee == []
    assert game.snapshots.changed_since(turn.id) == []


def test_an_arrival_follows_what_the_records_say(tmp_path):
    """Everybody by name, the dead and the living as they are, and nobody leaves meanwhile."""
    script = Script([verdict()], ["Wren steps in. Snikket is dead.", "On."],
                    notes={"event": "Wren came.", "left": ["Odile", "Snikket"]})
    game, db, ids, _seen = table(tmp_path, script)
    store.set_present(db, ids.snikket)
    change(db, ids.snikket, hp_current=0)
    turn = game.arrive([arrival()])
    assert turn.story.endswith("Yet Snikket is still breathing.")
    prompt = script.told[0]
    assert "in the third person" in prompt and '"played_by" "you"' not in prompt
    assert "Snikket: unconscious but alive" in prompt.split("WHEN THIS PART ENDS\n")[-1]
    scene = store.load_scene(db)
    assert scene.by_id(ids.odile).visible and scene.by_id(ids.snikket).visible
    assert store.public_lines(db)[-1]["actor"] == ""
    game.undo()
    assert "Wren" not in people(db) and people(db)["Snikket"].visible


def test_somebody_whose_arrival_waits_counts_for_nothing(tmp_path):
    game, db, _ids, _seen = table(tmp_path, Script([], [NoAnswer("gone"), "Wren steps in."]))
    with pytest.raises(StoryWaiting):
        game.arrive([arrival()])
    wren = people(db)["Wren"]
    assert not wren.party and not wren.visible and not wren.hostile
    with pytest.raises(TurnRefused):
        game.arrive([arrival("Pip", "k2")])
    assert game.resume().story == "Wren steps in." and people(db)["Wren"].player


def test_a_dropped_or_undone_arrival_leaves_nobody_behind(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([], [NoAnswer("gone"), "Wren steps in."]))
    with pytest.raises(StoryWaiting):
        game.arrive([arrival()])
    game.drop_pending()
    assert "Wren" not in people(db) and game.pending() is None
    game.arrive([arrival()])
    game.undo()
    assert "Wren" not in people(db)
    assert db.execute("SELECT count(*) FROM objects WHERE name LIKE 'Wren%'").fetchone()[0] == 0


def test_dropping_an_arrival_keeps_what_the_game_master_changed(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([], [NoAnswer("gone")]))
    with pytest.raises(StoryWaiting):
        game.arrive([arrival()])
    change(db, ids.tess, hp_current=3)
    game.drop_pending()
    assert data(db, ids.tess)["hp_current"] == 3 and "Wren" not in people(db)
    assert store.public_text(db, "character", ids.snikket) == ""


def test_an_arrival_can_be_told_without_a_model(tmp_path):
    script = Script([verdict()], [NoAnswer("gone"), "On."], notes={"event": "x", "left": []})
    game, db, ids, _seen = table(tmp_path, script)
    with pytest.raises(StoryWaiting):
        game.arrive([arrival(race="Elf"), arrival("Pip", "k2", race="Human", kind="Rogue")])
    turn = game.resume(plainly=True)
    assert turn.story == "Wren, an elf wizard, and Pip, a human rogue, join the party."
    assert script.noted == [] and people(db)["Pip"].player
    script.stories = [NoAnswer("gone")]
    with pytest.raises(StoryWaiting):
        game.take_turn(ids.tess, {ids.tess}, "I look around.")
    with pytest.raises(TurnRefused, match="arrival"):
        game.resume(plainly=True)


def test_nobody_comes_in_during_a_fight(tmp_path):
    game, db, ids, _seen = table(tmp_path, Script([verdict(checks=[attack()])]), *[10, 2] * 9)
    store.set_present(db, ids.snikket)
    game.take_turn(ids.tess, {ids.tess}, "I stab Snikket.")
    assert store.load_scene(db).fight
    with pytest.raises(TurnRefused, match="fight"):
        game.arrive([arrival()])


def test_new_characters_begin_at_the_level_of_the_party(tmp_path):
    db, _path, ids = campaign(tmp_path)
    assert level_of(db) == 1
    with db:
        db.execute("INSERT INTO metadata (key, value) VALUES ('party_level', '2')")
    assert level_of(db) == 2
    change(db, ids.tess, level=1)
    assert level_of(db) == 2, "never below what the campaign was made for"
    change(db, ids.tess, level=3)
    change(db, ids.odile, level=5)  # not of the party
    assert level_of(db) == 3


# --- the file --------------------------------------------------------------------


def test_the_file_is_private_and_a_failed_change_did_not_happen(tmp_path, monkeypatch):
    joining = Joining.of(tmp_path / "camp.db")
    joining.add_entry(form())
    assert stat.S_IMODE(joining.path.stat().st_mode) == 0o600
    entry = joining.entries[0]

    def full(*_args):
        raise OSError("disk full")

    monkeypatch.setattr("sakaki_gm.table.joining.write_private", full)
    with pytest.raises(OSError), joining.changing():
        entry.state = "sent"
        joining.entries.clear()
    assert joining.entries == [entry] and entry.state == "draft"
    assert Joining.of(tmp_path / "camp.db").entries == [entry]


def test_a_damaged_file_is_named_before_anything_starts(tmp_path):
    db, path, _ids = campaign(tmp_path)
    db.close()
    file = Joining.of(path).path
    file.parent.mkdir()
    for text in ("{", '{"invite": null, "everybody": false, "entries": [{"id": 1, "state": "odd"}]}'):
        file.write_text(text)
        with pytest.raises(SeatError, match="Move it away"):
            Joining.of(path)


# --- the server ------------------------------------------------------------------


class Ideas(Script):
    """Also answers the helper, whose teller it is as well."""

    idea = None

    def ask_json(self, messages, schema, read, **options):
        if "look" in schema["properties"]:
            self.asked = messages[1]["content"]
            if self.idea is None:
                raise NoAnswer("Odile is a traitor")
            return type("Answer", (), {"value": read(self.idea)})()
        return super().ask_json(messages, schema, read, **options)


@pytest.fixture
def play(tmp_path):
    running = []

    def stop():
        for web, app in running:
            web.shutdown()
            web.server_close()
            app.table.stop()
        running.clear()

    def begin(script, *dice, prepare=None):
        path = tmp_path / "camp.db"
        if not path.exists():
            db, path, begin.ids = campaign(tmp_path)
            if prepare:
                prepare(db, begin.ids)
            db.close()
        helper = Helper(script)
        table = Table(path, script, rng=Dice(*dice), helper=helper)
        web, app = make_server(table, "127.0.0.1", 0, ["127.0.0.1"])
        threading.Thread(target=web.serve_forever, args=(0.01,), daemon=True).start()
        running.append((web, app))
        app.script = script
        gm = Browser(web.server_address[1])
        assert gm.ask("POST", "/api/gm/join", {"secret": app.gm_secret})[0] == 200
        return app, begin.ids, gm

    begin.stop = stop
    yield begin
    stop()


def invite(gm):
    status, made = gm.ask("POST", "/api/gm/invite", {"on": True})
    assert status == 200 and made["link"].endswith(made["code"])
    return made["code"]


def guest(app, code, name="Nia", request="tap"):
    page = Browser(app.port)
    assert page.ask("POST", "/api/join", {"token": code, "name": name, "request": request + name})[0] == 200
    return page


def waiting(page):
    status, state = page.ask("GET", "/api/waiting")
    assert status == 200, state
    return state


def entries(gm):
    return gm.ask("GET", "/api/gm/joining")[1]["entries"]


def let_in(gm, at=0):
    return gm.ask("POST", "/api/gm/joining/letin", {"id": entries(gm)[at]["id"]})


def seated(page):
    return wait_for(lambda: page.ask("GET", "/api/state")[0] == 200)


def test_a_guest_comes_in_with_a_character(play):
    app, _ids, gm = play(Script([], ["Wren steps in from the rain."]))
    code = invite(gm)
    page = Browser(app.port)
    status, said = page.ask("POST", "/api/join", {"token": code})
    assert status == 400 and said["name"] is True and page.jar == {}
    page = guest(app, code)
    assert page.ask("GET", "/api/state")[1]["waiting"] is True
    state = waiting(page)
    assert (state["state"], state["seat"]["name"], state["level"], state["title"]) == ("draft", "Nia", 1, "")
    assert page.ask("GET", "/api/making/options")[1]["classes"]
    assert let_in(gm)[0] == 409  # nothing to let in yet
    assert page.ask("POST", "/api/making/send", {"form": form()})[0] == 200
    assert waiting(page)["character"]["form"]["name"] == "Wren"
    status, said = page.ask("POST", "/api/making/send", {"form": form("Other")})
    assert status == 409 and "Game Master already" in said["error"]
    assert let_in(gm)[0] == 200
    seated(page)
    ready(app.table)
    state = page.ask("GET", "/api/state")[1]
    assert state["mine"][0]["name"] == "Wren" and state["log"][-1]["text"].startswith("Wren steps in")
    assert page.ask("GET", "/api/waiting")[1]["waiting"] is False
    assert entries(gm) == []
    # The invitation still works, and does nothing to somebody who has a seat.
    assert page.ask("POST", "/api/join", {"token": code}) == (200, {})
    assert len(app.table.seats.all()) == 1


def test_a_waiting_guest_learns_nothing_of_the_story(play):
    def prepare(db, _ids):
        with db:
            db.execute("INSERT INTO log (speaker, message, visibility) VALUES ('GM', 'The inn burns.', 'table')")
        store.set_public_text(db, "world", "prompt", "A land of rain.")

    app, ids, gm = play(Script([]), prepare=prepare)
    page = guest(app, invite(gm))
    text = json.dumps(waiting(page))
    assert "A land of rain." in text
    for secret in (SECRET, "The inn burns.", "Odile", "Snikket", "Tess", "Bram", "The inn"):
        assert secret not in text
    for path in ("/api/state", "/api/events", "/api/log?before=99", "/api/gm/state", "/api/gm/joining"):
        assert page.ask("GET", path)[0] in (401, 403), path
    assert act(page, ids.tess)[0] == 403


def test_a_second_tap_and_a_full_table(play, monkeypatch):
    app, _ids, gm = play(Script([]))
    code = invite(gm)
    pages = [Browser(app.port) for _ in range(4)]

    def tap(page):
        return page.ask("POST", "/api/join", {"token": code, "name": "Nia", "request": "same"})[0]

    with ThreadPoolExecutor(4) as fingers:
        assert list(fingers.map(tap, pages)) == [200] * 4
    assert len(app.table.seats.all()) == 1 and all(waiting(page) for page in pages)
    monkeypatch.setattr("sakaki_gm.table.joining.MOST_SEATS", 3)
    others = [Browser(app.port) for _ in range(4)]
    with ThreadPoolExecutor(4) as crowd:
        answers = sorted(crowd.map(lambda at: others[at].ask(
            "POST", "/api/join", {"token": code, "name": f"G{at}", "request": f"g{at}"})[0], range(4)))
    assert answers == [200, 200, 409, 409] and len(app.table.seats.all()) == 3


def test_a_replaced_invite_lets_nobody_in(play):
    app, _ids, gm = play(Script([]))
    old = invite(gm)
    new = invite(gm)
    page = Browser(app.port)
    assert page.ask("POST", "/api/join", {"token": old, "name": "Nia"})[0] >= 400
    page = guest(app, new)
    assert gm.ask("POST", "/api/gm/invite", {"on": False})[0] == 200
    assert Browser(app.port).ask("POST", "/api/join", {"token": new, "name": "Ali"})[0] >= 400
    assert waiting(page)["state"] == "draft"  # who is here stays
    assert app.table.guests.list.invite is None


def test_the_game_master_sends_back_and_removes(play):
    app, _ids, gm = play(Script([]))
    page = guest(app, invite(gm))
    page.ask("POST", "/api/making/send", {"form": form()})
    entry = entries(gm)[0]
    assert entry["skills"] == [*making.BACKGROUNDS[entry["form"]["background"]], *entry["form"]["skills"]]
    assert gm.ask("POST", "/api/gm/joining/back", {"id": entry["id"], "note": " "})[0] == 400
    assert gm.ask("POST", "/api/gm/joining/back", {"id": entry["id"], "note": "No queens, please."})[0] == 200
    state = waiting(page)
    assert (state["state"], state["note"]) == ("draft", "No queens, please.")
    assert state["character"]["form"]["name"] == "Wren"
    # Its own name is not taken by itself.
    assert page.ask("POST", "/api/making/send", {"form": form()})[0] == 200
    assert gm.ask("POST", "/api/gm/joining/remove", {"id": entry["id"]})[0] == 200
    assert page.ask("GET", "/api/waiting")[0] == 401 and entries(gm) == [] and not app.table.seats.all()


def test_two_guests_cannot_have_one_name(play):
    app, _ids, gm = play(Script([], ["They come in."]))
    code = invite(gm)
    first, second = guest(app, code), guest(app, code, "Ali")
    assert first.ask("POST", "/api/making/send", {"form": form()})[0] == 200
    status, said = second.ask("POST", "/api/making/send", {"form": form()})
    assert status == 400 and "name is taken" in said["error"]
    assert second.ask("POST", "/api/making/send", {"form": form("Pip")})[0] == 200
    with app.table.guests.list.changing():  # both wait before the table looks
        for entry in app.table.guests.list.entries:
            entry.state = "approved"
    app.table.look_if_ready()
    for page in (first, second):
        seated(page)
    ready(app.table)
    assert len(app.script.told) == 1


def test_everybody_may_come_in_by_themselves(play):
    app, _ids, gm = play(Script([]))
    code = invite(gm)
    early = guest(app, code)
    early.ask("POST", "/api/making/send", {"form": form()})
    assert waiting(early)["everybody"] is False
    assert gm.ask("POST", "/api/gm/joining/everybody", {"on": True})[0] == 200
    seated(early)
    ready(app.table)
    late = guest(app, code, "Ali")
    assert late.ask("POST", "/api/making/send", {"form": form("Pip")})[0] == 200
    seated(late)


def test_undo_sends_them_back_to_the_waiting_room(play):
    app, _ids, gm = play(Script([]))
    gm.ask("POST", "/api/gm/joining/everybody", {"on": True})
    page = guest(app, invite(gm))
    page.ask("POST", "/api/making/send", {"form": form()})
    seated(page)
    ready(app.table)
    stream = page.events()
    assert gm.ask("POST", "/api/gm/undo")[0] == 200
    # Not approved, or they would come right back in.
    assert waiting(page)["state"] == "sent" and entries(gm)[0]["state"] == "sent"
    assert app.table.status == "ready" and stream is not None
    assert let_in(gm)[0] == 200
    seated(page)
    ready(app.table)
    assert page.ask("GET", "/api/state")[1]["mine"][0]["name"] == "Wren"


def test_retelling_an_arrival_gives_the_character_back(play):
    app, _ids, gm = play(Script([], ["Wren steps in.", "Wren falls through the door."]))
    page = guest(app, invite(gm))
    page.ask("POST", "/api/making/send", {"form": form()})
    let_in(gm)
    seated(page)
    ready(app.table)
    assert gm.ask("POST", "/api/gm/retell")[0] == 200
    wait_for(lambda: len(app.script.told) == 2)
    ready(app.table)
    seated(page)
    state = page.ask("GET", "/api/state")[1]
    assert [person["name"] for person in state["mine"]] == ["Wren"]
    assert [line["text"] for line in state["log"]] == ["Wren falls through the door."]


def test_an_arrival_without_a_model_waits_and_survives_a_restart(play):
    app, _ids, gm = play(Script([], [NoAnswer("gone")]))
    page = guest(app, invite(gm))
    page.ask("POST", "/api/making/send", {"form": form()})
    let_in(gm)
    wait_for(lambda: app.table.status == "waiting")
    assert waiting(page)["state"] == "arriving"
    assert gm.ask("GET", "/api/gm/state")[1]["pending"]["arrival"] is True
    assert gm.ask("POST", "/api/gm/joining/back", {"id": entries(gm)[0]["id"], "note": "Wait."})[0] == 409
    play.stop()
    app, _ids, gm = play(Script([], [NoAnswer("gone")]))
    # The cookie's name holds the port, which is another one now.
    page.jar = {name.replace(str(page.port), str(app.port)): value for name, value in page.jar.items()}
    page.port = app.port
    assert waiting(page)["state"] == "arriving"
    wait_for(lambda: app.table.status == "waiting")
    assert gm.ask("POST", "/api/gm/joining/plain")[0] == 200
    seated(page)
    ready(app.table)
    assert page.ask("GET", "/api/state")[1]["log"][-1]["text"].startswith("Wren, a")


def test_a_dropped_arrival_waits_for_the_game_master(play):
    app, _ids, gm = play(Script([], [NoAnswer("gone")]))
    page = guest(app, invite(gm))
    page.ask("POST", "/api/making/send", {"form": form()})
    let_in(gm)
    wait_for(lambda: app.table.status == "waiting")
    assert gm.ask("POST", "/api/gm/drop")[0] == 200
    assert waiting(page)["state"] == "sent" and app.table.status == "ready"


def test_an_arrival_that_breaks_is_not_tried_in_a_loop(play, monkeypatch):
    app, _ids, gm = play(Script([]))
    page = guest(app, invite(gm))
    page.ask("POST", "/api/making/send", {"form": form()})
    tried = []

    def broken(*_args):
        tried.append(1)
        raise OSError("disk full")

    monkeypatch.setattr(making, "create", broken)
    let_in(gm)
    wait_for(lambda: tried and app.table.status == "ready")
    time.sleep(0.3)
    assert len(tried) < 4 and waiting(page)["state"] == "approved"
    monkeypatch.undo()
    app.table.look_if_ready()
    seated(page)


def test_heroes_are_picked_once_and_come_back(play):
    app, _ids, gm = play(Script([]))
    app.table.guests.list.add_entry(form("Hero"))
    code = invite(gm)
    first, second = guest(app, code), guest(app, code, "Ali")
    hero = waiting(first)["heroes"][0]
    assert hero["form"]["name"] == "Hero" and hero["hp"] > 0
    assert first.ask("POST", "/api/making/hero", {"id": hero["id"]})[0] == 200
    assert waiting(second)["heroes"] == []
    assert second.ask("POST", "/api/making/hero", {"id": hero["id"]})[0] == 409
    gm.ask("POST", "/api/gm/joining/back", {"id": entries(gm)[0]["id"], "note": "Choose another."})
    assert [h["form"]["name"] for h in waiting(second)["heroes"]] == ["Hero"]
    assert waiting(first)["character"] is None


def companion(db, ids):
    with db:
        db.execute("UPDATE characters SET campaign_role='companion' WHERE id=?", (ids.odile,))


def test_a_companion_is_taken_over_without_an_arrival(play):
    app, ids, gm = play(Script([]), prepare=companion)
    code = invite(gm)
    first, second = guest(app, code), guest(app, code, "Ali")
    offered = waiting(first)["companions"]
    assert offered == [{"id": ids.odile, "name": "Odile", "text": "The innkeeper."}]
    assert SECRET not in json.dumps(waiting(first))
    for page in (first, second):
        assert page.ask("POST", "/api/making/companion", {"id": ids.odile})[0] == 200
    assert first.ask("POST", "/api/making/companion", {"id": ids.tess})[0] == 409
    assert let_in(gm)[0] == 200
    seated(first)
    assert first.ask("GET", "/api/state")[1]["mine"][0]["name"] == "Odile"
    assert let_in(gm)[0] == 409  # somebody else was faster
    state = waiting(second)
    assert state["state"] == "draft" and "Somebody else" in state["note"]
    assert app.script.told == []


def test_a_companion_who_leaves_puts_the_player_back(play):
    app, ids, gm = play(Script([]), prepare=companion)
    page = guest(app, invite(gm))
    page.ask("POST", "/api/making/companion", {"id": ids.odile})
    let_in(gm)
    seated(page)
    assert gm.ask("POST", "/api/gm/companions/remove", {"character": ids.odile})[0] == 200
    wait_for(lambda: page.ask("GET", "/api/waiting")[0] == 200)
    assert waiting(page)["state"] == "draft" and app.table.seats.all()[0].characters == []


def test_a_guest_who_gives_a_companion_back_waits_again_and_can_choose(play):
    app, ids, gm = play(Script([]), prepare=companion)
    page = guest(app, invite(gm))
    page.ask("POST", "/api/making/companion", {"id": ids.odile})
    let_in(gm)
    seated(page)
    assert page.ask("POST", "/api/companion/back", {"character": ids.odile})[0] == 200
    wait_for(lambda: page.ask("GET", "/api/waiting")[0] == 200)
    state = waiting(page)
    assert state["state"] == "draft" and [c["id"] for c in state["companions"]] == [ids.odile]


def test_the_game_master_makes_a_player_with_a_character(play):
    app, ids, gm = play(Script([], ["Pip strolls in."]), prepare=companion)
    app.table.guests.list.add_entry(form("Hero"))
    status, said = gm.ask("POST", "/api/gm/newplayer", {"name": "Zoey", "form": form("Tess"), "level": 1})
    assert status == 400 and app.table.seats.all() == []
    status, made = gm.ask("POST", "/api/gm/newplayer", {"name": "Zoey", "form": form("Pip", level=3), "level": 3})
    assert status == 200 and made["link"].endswith(made["code"])
    page = Browser(app.port)
    assert page.ask("POST", "/api/join", {"token": made["code"]})[0] == 200
    seated(page)
    ready(app.table)
    assert page.ask("GET", "/api/state")[1]["mine"][0]["level"] == 3
    hero = gm.ask("GET", "/api/gm/joining")[1]["heroes"][0]["id"]
    for what, name in (({"person": ids.odile}, "Odile"), ({"person": ids.tess}, "Tess"), ({"hero": hero}, "Hero")):
        status, made = gm.ask("POST", "/api/gm/newplayer", {"name": f"For {name}", **what})
        assert status == 200, made
        page = Browser(app.port)
        page.ask("POST", "/api/join", {"token": made["code"]})
        seated(page)
        assert page.ask("GET", "/api/state")[1]["mine"][0]["name"] == name
        assert gm.ask("POST", "/api/gm/newplayer", {"name": "Late", **what})[0] == 409
    assert gm.ask("GET", "/api/gm/joining")[1]["people"] == [{"id": ids.bram, "name": "Bram", "companion": False}]


def test_ideas_come_from_the_helper_and_say_nothing_secret(play):
    script = Ideas([])
    app, _ids, gm = play(script)
    page = guest(app, invite(gm))
    assert page.ask("GET", "/api/making/idea")[1] == {"state": "none"}
    assert page.ask("POST", "/api/making/idea", {"idea": "  "})[0] == 400
    assert page.ask("POST", "/api/making/idea", {"idea": "a shy giant"})[0] == 200
    failed = wait_for(lambda: (idea := page.ask("GET", "/api/making/idea")[1])["state"] == "failed" and idea)
    assert "Odile" not in failed["error"]
    script.idea = {"name": "Tess", "class": "Wizard", "level": 20, "hp": 999}
    page.ask("POST", "/api/making/idea", {"idea": "a shy giant"})
    done = wait_for(lambda: (idea := page.ask("GET", "/api/making/idea")[1])["state"] == "done" and idea)
    character = done["character"]
    assert "a shy giant" in script.asked
    assert character["form"]["name"] != "Tess" and character["level"] == 1 and character["hp"] < 20
    assert page.ask("POST", "/api/making/send", {"form": character["form"]})[0] == 200
    assert page.ask("GET", "/api/making/idea")[1]["state"] == "none"
    other = guest(app, invite(gm), "Ali")
    assert other.ask("GET", "/api/making/idea")[1] == {"state": "none"}


def test_a_seat_has_ten_ideas_an_hour(play, monkeypatch):
    monkeypatch.setattr("sakaki_gm.table.joining.IDEAS_AN_HOUR", 1)
    script = Ideas([])
    script.idea = {"class": "Wizard"}
    app, _ids, gm = play(script)
    page = guest(app, invite(gm))
    assert page.ask("POST", "/api/making/idea", {"idea": "a giant"})[0] == 200
    wait_for(lambda: page.ask("GET", "/api/making/idea")[1]["state"] == "done")
    assert page.ask("POST", "/api/making/idea", {"idea": "a giant"})[0] == 429
    for _ in range(2):
        assert gm.ask("POST", "/api/gm/making/idea", {"idea": "a giant", "level": 2})[0] == 200
        wait_for(lambda: gm.ask("GET", "/api/gm/making/idea")[1]["state"] == "done")


def test_removing_a_seat_ends_the_waiting(play):
    app, _ids, gm = play(Script([]))
    page = guest(app, invite(gm))
    page.ask("POST", "/api/making/send", {"form": form()})
    assert gm.ask("GET", "/api/gm/seats")[1]["seats"][0]["waiting"] is True
    gm.ask("POST", "/api/gm/seats/remove", {"seat": 1})
    assert entries(gm) == [] and page.ask("GET", "/api/waiting")[0] == 401


def test_a_character_given_by_hand_ends_the_waiting(play):
    app, ids, gm = play(Script([]))
    page = guest(app, invite(gm))
    assert gm.ask("POST", "/api/gm/seats/characters", {"seat": 1, "characters": [ids.tess]})[0] == 200
    seated(page)
    assert page.ask("GET", "/api/state")[1]["mine"][0]["name"] == "Tess"


def arrived(play, script, **options):
    app, ids, gm = play(script, **options)
    page = guest(app, invite(gm))
    page.ask("POST", "/api/making/send", {"form": form()})
    let_in(gm)
    seated(page)
    ready(app.table)
    return app, ids, gm, page


def mine(page):
    return [person["name"] for person in page.ask("GET", "/api/state")[1]["mine"]]


def test_a_dropped_retelling_ends_the_open_pages(play):
    app, _ids, gm, page = arrived(play, Script([], ["Wren steps in.", NoAnswer("gone")]))
    stream = app.table.open_stream(1)
    assert gm.ask("POST", "/api/gm/retell")[0] == 200
    wait_for(lambda: app.table.status == "waiting")
    assert gm.ask("POST", "/api/gm/drop")[0] == 200
    assert waiting(page)["state"] == "sent" and stream.closed.is_set()


def test_an_undone_arrival_waits_also_beside_a_companion(play):
    app, ids, gm, page = arrived(play, Script([]), prepare=companion)
    wren = page.ask("GET", "/api/state")[1]["mine"][0]["id"]
    assert gm.ask("POST", "/api/gm/seats/characters", {"seat": 1, "characters": [wren, ids.odile]})[0] == 200
    assert gm.ask("POST", "/api/gm/undo")[0] == 200
    assert mine(page) == ["Odile"] and entries(gm)[0]["state"] == "sent"
    app.table.call(app.table.guests.bring_in_line)
    assert let_in(gm)[0] == 200
    wait_for(lambda: entries(gm) == [])
    ready(app.table)
    assert sorted(mine(page)) == ["Odile", "Wren"]


def test_a_character_the_game_master_removed_does_not_come_back(play):
    app, _ids, gm, page = arrived(play, Script([]))
    wren = page.ask("GET", "/api/state")[1]["mine"][0]["id"]
    assert gm.ask("POST", "/api/gm/people/remove", {"id": wren})[0] == 200
    state = wait_for(lambda: page.ask("GET", "/api/waiting")[0] == 200 and waiting(page))
    assert state["state"] == "draft" and "no longer in the story" in state["note"]
    assert app.table.seats.get(1).characters == []
    app.table.call(app.table.guests.bring_in_line)
    assert entries(gm)[0]["state"] == "draft"


def test_an_idea_may_keep_the_name_that_was_sent_back(play):
    script = Ideas([])
    script.idea = {"name": "Wren", "class": "Wizard"}
    app, _ids, gm = play(script)
    page = guest(app, invite(gm))
    page.ask("POST", "/api/making/send", {"form": form()})
    gm.ask("POST", "/api/gm/joining/back", {"id": entries(gm)[0]["id"], "note": "Older, please."})
    page.ask("POST", "/api/making/idea", {"idea": "Wren, but older"})
    done = wait_for(lambda: (idea := page.ask("GET", "/api/making/idea")[1])["state"] == "done" and idea)
    assert done["character"]["form"]["name"] == "Wren"


def test_a_seat_made_by_hand_waits_too_after_giving_its_only_character_back(play):
    app, ids, gm = play(Script([]), prepare=companion)
    status, made = gm.ask("POST", "/api/gm/seats", {"name": "Zoey", "characters": [ids.odile]})
    page = Browser(app.port)
    page.ask("POST", "/api/join", {"token": made["code"]})
    assert status == 200 and mine(page) == ["Odile"]
    assert page.ask("POST", "/api/companion/back", {"character": ids.odile})[0] == 200
    assert [c["id"] for c in waiting(page)["companions"]] == [ids.odile]


@pytest.mark.parametrize("by_undo", [False, True])
def test_a_seat_made_by_hand_waits_too_when_its_only_character_is_removed(play, by_undo):
    app, ids, gm = play(Script([verdict()]), prepare=companion)
    character = ids.odile
    if by_undo:
        app.table.play(lambda engine: engine.take_turn(ids.tess, {ids.tess}, "I wait."))
        ready(app.table)

        def join(engine):
            with engine.db:
                return engine.db.execute(
                    "INSERT INTO characters (name, data, campaign_role) VALUES ('Nell', '{}', 'player')").lastrowid
        character = app.table.call(join)
    _status, made = gm.ask("POST", "/api/gm/seats", {"name": "Zoey", "characters": [character]})
    page = Browser(app.port)
    page.ask("POST", "/api/join", {"token": made["code"]})
    assert mine(page) == ["Nell" if by_undo else "Odile"]
    if by_undo:
        app.table.undo(lose_edits=True)
    else:
        assert gm.ask("POST", "/api/gm/people/remove", {"id": character})[0] == 200
    state = wait_for(lambda: page.ask("GET", "/api/waiting")[0] == 200 and waiting(page))
    assert state["state"] == "draft" and page.ask("GET", "/api/state")[0] == 403
    assert gm.ask("GET", "/api/gm/seats")[1]["seats"][0]["waiting"] is True


def test_two_players_cannot_look_like_one(play):
    app, _ids, gm = play(Script([]))
    code = invite(gm)
    guest(app, code, "Zoey")
    for number, name in enumerate(("Zoey\u200b", "Z oey", "Z\u043eey", "ZOEY")):
        status, said = Browser(app.port).ask(
            "POST", "/api/join", {"token": code, "name": name, "request": f"r{number}"})
        assert status == 400 and said["name"] is True, name
    guest(app, code, "\u0417\u043e\u044f")  # one alphabet is fine, whichever it is
    guest(app, code, "\U0001f98a")


# --- the pages -------------------------------------------------------------------


def test_every_address_of_the_new_pages_exists(play):
    app, _ids, _gm = play(Script([]))
    known = {path for _method, path in app._routes}
    used = {f"/api/making/{path}" for path in ("idea", "options", "send", "hero", "companion")}
    text = (WEB / "joining.js").read_text(encoding="utf-8")
    used |= {f"/api/gm/{path}" for path in re.findall(
        r'(?:get|post|change|act|sure)\([^;]*?"((?:joining|invite|newplayer)[a-z/]*)"', text)}
    assert len(used) > 10 and used <= known
    assert "/api/waiting" in (WEB / "waiting.js").read_text(encoding="utf-8")


def test_the_form_follows_the_class_like_the_server():
    code = (WEB / "making.js").read_text(encoding="utf-8")
    shown = subprocess.run([program("node"), "--input-type=module", "-e", """
      const [code, given] = JSON.parse((await import("node:fs")).readFileSync(0, "utf8"));
      const m = await import("data:text/javascript," + encodeURIComponent(code));
      const wrong = [], made = [];
      for (const options of given) {
        for (const from of options.classes) for (const to of options.classes) {
          for (const { name: background } of options.backgrounds) {
            const start = { ...from.suggested, name: "Wren", background };
            const form = m.changeClass(start, to.name, options);
            if (m.detailProblem(form, options)) wrong.push([from.name, to.name, background]);
            if (from === to) made.push([options.level, form]);
          }
        }
      }
      const form = structuredClone(given[0].classes[0].suggested);
      form.abilities.str = 15; form.abilities.dex = 15; form.abilities.con = 15; form.abilities.int = 15;
      console.log(JSON.stringify([wrong, made, m.detailProblem(form, given[0])]));
    """], input=json.dumps([code, [making.options(1), making.options(5)]]),
        capture_output=True, text=True, timeout=60, check=True).stdout
    wrong, made, problem = json.loads(shown)
    assert wrong == [] and "too much" in problem
    for level, one in made:
        making.check(one, level)


# ``press`` clicks as the keyboard does: the focus is on the button.
KEYBOARD = """
const results = {};
const later = (ms) => new Promise((done) => setTimeout(done, ms));
const buttons = () => [...document.querySelectorAll("button")];
const at = () => (document.activeElement === document.body ? "BODY"
  : document.activeElement.textContent || document.activeElement.tagName);
async function press(label) {
  const button = buttons().findLast((one) => one.textContent === label && one.offsetParent);
  button.focus();
  button.click();
  await later(300);
  // The browser says this with its next frame, and there may be none here.
  if (button.closest("dialog:not([open])")) button.closest("dialog").dispatchEvent(new Event("close"));
  return at();
}
async function run(scenario) {
  try { await scenario(); } catch (error) { results.error = String(error.stack); }
  const out = document.createElement("pre");
  out.id = "results";
  out.textContent = btoa(unescape(encodeURIComponent(JSON.stringify(results))));
  document.body.append(out);
}
"""


def card(name="Wren", level=1):
    made = form(name, level=level)
    return {**joining._card(made, level), "id": 7}


def given(**values):
    return "".join(f"const {name} = {json.dumps(value)};\n" for name, value in values.items())


def test_a_guest_keeps_their_place_and_their_words(tmp_path):
    page = (WEB / "waiting.html").read_text(encoding="utf-8").replace(
        '<script type="module" src="/static/waiting.js"', '<script src="/test.js"></script><script type="module" src="/static/waiting.js"')
    seen = show(tmp_path, page, KEYBOARD + given(
        lists={level: making.options(level) for level in (1, 4)}, made=card()) + """
      const state = {campaign: 1, title: "", text: "", seat: {id: 1, name: "Nia"}, state: "draft", note: "",
        level: 1, ideas: true, everybody: false, character: null, companion: false, heroes: [], companions: []};
      let idea = {state: "none"};
      const sent = [];
      window.fetch = async (path, options) => {
        await later(20);
        const reply = (body, status = 200) => new Response(JSON.stringify(body), {status});
        if (path === "/api/waiting") return reply(state);
        if (path.startsWith("/api/making/options")) return reply(lists[path.split("=")[1]]);
        if (path === "/api/making/send") { sent.push(JSON.parse(options.body)); return reply({error: "Not this name."}, 400); }
        if (options.method === "POST") idea = {state: "done", character: made};
        return reply(idea);
      };
      window.addEventListener("load", () => run(async () => {
        await later(500);
        results.said = document.getElementById("said").textContent;
        document.querySelector("textarea").value = "a shy giant";
        results.made = await press("Make this character");
        results.details = await press("Change details");
        const name = document.activeElement;
        name.value = "Wrenna";
        name.dispatchEvent(new Event("input"));
        state.level = 4;
        state.everybody = true;
        await later(4000);
        results.kept = document.querySelector("input").value;
        results.now = document.getElementById("said").textContent;
        results.refused = await press("Use this character");
        results.sent = sent.map(({form}) => form);
        results.wrong = document.querySelector("#character [role=alert]").textContent;
        results.other = await press("Start from an idea instead");
        results.empty = await press("Fill in a form instead");
      }));
    """)
    assert seen["made"] == "Wren" and seen["details"] == "INPUT" and seen["kept"] == "Wrenna"
    assert seen["refused"] == "Use this character" and seen["wrong"] == "Not this name."
    assert seen["other"] == "TEXTAREA" and seen["empty"] == "INPUT"
    assert "looks at your character" in seen["said"] and "as soon as" in seen["now"]
    [sent] = seen["sent"]
    assert making.check(sent, 4)["name"] == "Wrenna", "the numbers follow the new level"


def test_the_game_master_keeps_their_place_in_the_waiting_room(tmp_path):
    page = """<!DOCTYPE html><nav><button data-view="seats">Players</button></nav>
      <h2 id="seats-title" tabindex="-1">Players</h2><div id="room"></div>
      <script src="/test.js"></script><script type="module">
      import { mountJoining } from "/static/joining.js";
      window.start(mountJoining);</script>"""
    entry = {"seat": 1, "name": "Nia", "state": "sent", "note": "", "joined": True, "companion": ""}
    seen = show(tmp_path, page, KEYBOARD + given(entry={**card(), **entry}) + """
      const state = {invite: false, everybody: false, places: 12, level: 1, ideas: false,
        entries: [entry, {...entry, id: 8, form: null, companion: "Odile", name: "Ali"}], heroes: [], people: []};
      window.start = (mountJoining) => run(async () => {
        const room = mountJoining(document.getElementById("room"), {
          get: async () => structuredClone(state),
          post: async (path, data) => {
            await later(20);
            if (path === "invite") { state.invite = data.on; return {link: "/join/x", code: "x"}; }
            if (path === "joining/everybody") state.everybody = data.on;
            else state.entries = state.entries.filter(({id}) => id !== data.id);
          },
          load() {}, notice(text) { results.notice = text; }, copy: () => "", sure() {} });
        await room.refresh();
        results.carries = document.getElementById("room").textContent.includes("everything they carry");
        const box = document.querySelector("input[type=checkbox]");
        box.focus();
        box.click();
        await later(200);
        results.everybody = document.activeElement.dataset.key;
        results.link = await press("Make an invite link");
        results.closed = await press("Close");
        results.letIn = await press("Let in");
        await press("Send back");
        document.getElementById("back-note").value = "No.";
        results.back = await press("Send back");
        results.left = state.entries.length;
      });
    """)
    assert seen == {"notice": "", "carries": True, "everybody": "everybody", "link": "INPUT",
                    "closed": "Players", "letIn": "Players", "back": "Players", "left": 0}
