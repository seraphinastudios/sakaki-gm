"""The Game Master page's actions, with a stand-in for the table and scripted models."""
import json
import random
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from table_campaign import SECRET, TRAPDOOR, Dice, Script, attack, campaign, check, data, verdict
from test_table_server import act, ready
from test_table_server import play as served  # noqa: F401 - a fixture

from sakaki_gm.character_db import create_character
from sakaki_gm.db import get_db
from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.table import gm_actions, store
from sakaki_gm.table.engine import ChangedSinceTurn, TurnEngine
from sakaki_gm.table.gm_actions import CLASSES, PRESETS, class_sheet
from sakaki_gm.table.server import Refused

WEB = Path(gm_actions.__file__).parent / "web"


class Table:
    """Follows ``docs/table-parts.md``, without threads."""

    number = 1

    def __init__(self, engine, path):
        self.engine, self.campaign, self.trouble = engine, path, ""
        self.seats = SimpleNamespace(get=lambda seat: seat in (1, 2) or None)
        self.events = []

    def now(self):
        return {"status": "ready", "acting": "", "seq": len(self.events), "live": None}

    def read(self, work):
        return work(self.engine.db)

    def call(self, work):
        return work(self.engine)

    def publish(self, kind, data, to="all"):
        self.events.append((kind, data, to))


class App:
    def __init__(self, table):
        self.table, self.routes, self.notice = table, {}, ""
        gm_actions.register(self)

    def route(self, method, path, handler, who):
        assert who == "gm"
        self.routes[method, path] = handler

    def get(self, path, **query):
        return self.routes["GET", path](SimpleNamespace(
            table=self.table, seat=None, data={}, query=query, path_rest=""))

    def post(self, path, **body):
        return self.routes["POST", path](SimpleNamespace(
            table=self.table, seat=None, data=body, query={}, path_rest=""))


class FirstHits(random.Random):
    """The first roll is a 19. Whatever else is rolled is random, but always the same."""

    first = True

    def randint(self, low, high):
        number = super().randint(low, high)
        if self.first:
            self.first, number = False, min(high, 19)
        return number


@pytest.fixture
def play(tmp_path):
    db, path, ids = campaign(tmp_path)
    store.add_fact(db, TRAPDOOR, needs_roll=True)
    engine = TurnEngine(db, path, Script([]), rng=Dice())
    app = App(Table(engine, path))
    return SimpleNamespace(app=app, db=db, ids=ids, engine=engine, table=app.table)


def a_turn(play, *dice, checks=None, story="Tess strikes. Snikket reels.", **changes):
    checks = [attack()] if checks is None else checks
    play.engine.teller = Script([verdict(checks=checks, **changes)], [story])
    play.engine.rng = Dice(*dice)
    return play.engine.take_turn(play.ids.tess, [play.ids.tess], "I stab the goblin.")


def texts(value, path="state"):
    """Every text and number in a state, with where it is."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield path, str(key)
            yield from texts(item, f"{path}.{key}")
    elif isinstance(value, list):
        for at, item in enumerate(value):
            yield from texts(item, f"{path}[{at}]")
    else:
        yield path, str(value)


def everything_secret(play):
    """Put a marked text in every place that is the GM's alone."""
    db, ids = play.db, play.ids
    post = play.app.post
    place = post("/api/gm/place", name="The inn", description="ZZplace")["id"]
    db.execute("UPDATE objects SET description='ZZplace' WHERE object_id=?", (place,))
    post("/api/gm/notes", title="ZZnotetitle", content="ZZnote")
    post("/api/gm/quests", name="ZZquestname", description="ZZquest", status="ZZstatus")
    post("/api/gm/world", prompt="ZZworld")
    post("/api/gm/facts", text="ZZfact")
    post("/api/gm/people", name="ZZlurker", role="enemy", notes="ZZlurks", text="ZZtext",
         where="hidden")
    post("/api/gm/people", name="ZZfaraway", role="ZZrole", where="away", place="ZZwaits",
         lurks=True)
    post("/api/gm/people/edit", id=ids.odile, notes="ZZodile", role="ZZtraitor", ac=27, hp_max=993)
    post("/api/gm/people/edit", id=ids.bram, notes="ZZbram")
    post("/api/gm/whisper", seat=1, text="ZZwhisper")
    db.execute("INSERT INTO log (speaker, message, visibility) VALUES ('GM', 'ZZgmline', 'gm')")
    db.execute("INSERT INTO log (speaker, message, visibility) "
               "VALUES ('System', 'ZZsystem', 'table')")
    db.commit()


def test_the_state_without_secrets_holds_none_of_them(play):
    a_turn(play, 2, checks=[check(difficulty="very hard")], ruling="ZZruling")
    everything_secret(play)
    state = play.app.get("/api/gm/state", secrets="0")
    assert state["party"] and state["here"] and state["log"] and state["turn"]
    for path, text in texts(state):
        assert "ZZ" not in text, path
        assert SECRET not in text and TRAPDOOR not in text and "altar" not in text, path
        assert "Snikket" not in text or path.startswith(("state.log", "state.turn")), path
        assert text not in ("27", "993"), path
    assert "secret" not in state
    assert set(state["here"][0]) == {"id", "name", "text", "condition", "effects", "player"}
    # The same marks are all there once the GM asks for them.
    shown = json.dumps(play.app.get("/api/gm/state", secrets="1")["secret"])
    for mark in ("place", "notetitle", "note", "questname", "quest", "status", "world", "fact",
                 "lurker", "lurks", "text", "faraway", "waits", "role", "odile", "traitor", "bram",
                 "whisper", "ruling"):
        assert f"ZZ{mark}" in shown, mark


def test_only_an_exact_wish_shows_secrets(play):
    for query in ({}, {"secrets": "0"}, {"secrets": "true"}, {"secrets": ""}):
        assert "secret" not in play.app.get("/api/gm/state", **query)


def test_secrets_hold_the_number_to_beat_and_the_reason(play):
    a_turn(play, 2, checks=[check(difficulty="hard")], ruling="Hard to sneak here.")
    last = play.app.get("/api/gm/state", secrets="1")["secret"]["verdict"]
    assert last["verdict"]["ruling"] == "Hard to sneak here."
    assert last["outcome"]["rolls"][0]["target_number"] == 20
    assert last["dice"][0].startswith("Tess: Stealth")


def test_a_waiting_turn_shows_its_action_but_not_its_verdict(play):
    from sakaki_gm.table.engine import StoryWaiting
    from sakaki_gm.table.teller import NoAnswer

    play.engine.teller = Script([verdict(ruling="ZZ")], [NoAnswer("ZZ model")])
    with pytest.raises(StoryWaiting):
        play.engine.take_turn(play.ids.tess, [play.ids.tess], "I listen.")
    state = play.app.get("/api/gm/state")
    assert state["pending"]["action"] == "I listen." and not state["can_undo"]
    assert "ZZ" not in json.dumps(state)
    with pytest.raises(Refused):
        play.app.post("/api/gm/people/remove", id=play.ids.odile)


def test_the_real_server_keeps_secrets_and_guards_every_address(served):  # noqa: F811
    script = Script([verdict(checks=[check(difficulty="hard")], ruling="ZZruling")], ["She slips by."])
    table, ids, gm, player = served(script, 15)
    zoey, _ = player("Zoey", ids.tess)
    act(zoey, ids.tess, "I sneak past.")
    ready(table)
    table.trouble = "ZZtrouble"
    status, state = gm.ask("GET", "/api/gm/state?secrets=0")
    assert status == 200 and state["turn"]["story"] == "She slips by." and state["can_undo"]
    shown = json.dumps(state)
    assert "ZZ" not in shown and SECRET not in shown and "Snikket" not in shown
    status, state = gm.ask("GET", "/api/gm/state?secrets=1")
    assert state["secret"]["trouble"] == "ZZtrouble" and "ZZruling" in json.dumps(state)
    assert gm.ask("POST", "/api/gm/hp", {"character": ids.tess, "change": -5}) == (200, {})
    assert gm.ask("POST", "/api/gm/hp", {"character": ids.tess})[0] == 400
    assert gm.ask("POST", "/api/gm/whisper", {"seat": 99, "text": "Hello?"})[0] == 404
    assert zoey.ask("GET", "/api/state")[1]["mine"][0]["hp"] == 10
    # A player's cookie opens none of it.
    assert zoey.ask("GET", "/api/gm/state?secrets=1")[0] == 401
    assert zoey.ask("GET", "/api/gm/options")[0] == 401
    assert zoey.ask("POST", "/api/gm/hp", {"character": ids.tess, "hp": 15})[0] == 401


def test_hit_points(play):
    odile, tess = play.ids.odile, play.ids.tess
    assert play.app.post("/api/gm/hp", character=odile, change=-3) == {}
    assert data(play.db, odile)["hp_current"] == 1
    play.app.post("/api/gm/hp", character=odile, change=50)
    assert data(play.db, odile)["hp_current"] == 4
    play.app.post("/api/gm/hp", character=tess, hp=0)
    assert data(play.db, tess)["hp_current"] == 0
    for wrong in ({"character": tess, "hp": -1}, {"character": tess, "hp": True},
                  {"character": 999, "hp": 1}, {"character": tess}):
        with pytest.raises(Refused):
            play.app.post("/api/gm/hp", **wrong)


def test_players_only_hear_of_changes_they_can_see(play):
    def told(path, **body):
        play.table.events.clear()
        play.app.post(path, **body)
        assert [(kind, sent) for kind, sent, _to in play.table.events] == [("changed", {})]
        return play.table.events[0][2]

    snikket, odile = play.ids.snikket, play.ids.odile
    assert told("/api/gm/scene", character=snikket, where="hidden") == "gm"
    assert told("/api/gm/facts", text="A secret.") == "gm"
    assert told("/api/gm/people/edit", id=odile, notes="More secrets.") == "gm"
    assert told("/api/gm/scene", character=snikket, where="visible") == "all"
    assert told("/api/gm/public", kind="character", ref=odile, text="A host.") == "all"
    # Sheet notes are not shown to anybody, not even to the character's player.
    assert told("/api/gm/people/edit", id=play.ids.tess, notes="Afraid of geese.") == "gm"
    assert told("/api/gm/people/edit", id=play.ids.tess, abilities={"str": 12}) == "all"


def test_a_whisper_goes_to_one_seat(play):
    play.app.post("/api/gm/whisper", seat=2, text="You smell smoke.")
    assert play.table.events == [
        ("whisper", {"text": "You smell smoke."}, 2), ("changed", {}, "gm")]
    assert not store.lines_for_seat(play.db, 1)
    assert store.lines_for_seat(play.db, 2)[0]["message"] == "You smell smoke."


def test_moving_leaves_the_others_behind(play):
    play.app.post("/api/gm/location", place="The old mill")
    state = play.app.get("/api/gm/state")
    assert state["location"] == "The old mill" and state["here"] == []
    play.app.post("/api/gm/scene", character=play.ids.odile, where="visible")
    play.app.post("/api/gm/location", place="The river", together=True)
    assert [p["name"] for p in play.app.get("/api/gm/state")["here"]] == ["Odile"]
    with pytest.raises(Refused):
        play.app.post("/api/gm/scene", character=play.ids.tess, where="away")


def test_the_party_meets_whoever_waits_where_it_goes(play):
    post = play.app.post
    guard = post("/api/gm/people", name="Guard", role="enemy", where="away", place="The old mill")
    thief = post("/api/gm/people", name="Thief", role="enemy", where="away", place="The old mill",
                 lurks=True)
    post("/api/gm/location", place="The old mill")
    assert [p["name"] for p in play.app.get("/api/gm/state")["here"]] == ["Guard"]
    people = play.app.get("/api/gm/state", secrets="1")["secret"]["people"]
    where = {p["id"]: p["where"] for p in people}
    assert (where[guard["ids"][0]], where[thief["ids"][0]]) == ("visible", "hidden")
    # Whoever stayed at the inn is met there again.
    post("/api/gm/location", place="The inn")
    assert [p["name"] for p in play.app.get("/api/gm/state")["here"]] == ["Odile"]
    post("/api/gm/people/edit", id=guard["ids"][0], lurks=True)
    post("/api/gm/location", place="The old mill")
    assert play.app.get("/api/gm/state")["here"] == []


def test_a_place_gets_its_public_text_even_when_nobody_recorded_it(play):
    play.app.post("/api/gm/public", kind="place", here="The inn", text="Smells of tallow.")
    play.app.post("/api/gm/place", name="The old mill", description="Rotten floor.", exit=True)
    state = play.app.get("/api/gm/state")
    assert state["place_text"] == "Smells of tallow."
    assert state["exits"] == ["The old mill"]


def test_a_place_text_never_lands_on_another_place(play):
    post = play.app.post
    post("/api/gm/public", kind="place", here="The inn", text="Smells of tallow.")
    # The party moved on while the text was being written.
    post("/api/gm/location", place="The inn's cellar")
    with pytest.raises(Refused) as refused:
        post("/api/gm/public", kind="place", here="The inn", text="Loud.")
    assert refused.value.status == 409
    # The engine takes the inn for its cellar. The page must not edit it as such.
    assert not play.app.get("/api/gm/state")["place_recorded"]
    post("/api/gm/public", kind="place", here="The inn's cellar", text="Knee-deep water.")
    assert play.app.get("/api/gm/state")["place_text"] == "Knee-deep water."
    post("/api/gm/location", place="The inn")
    assert play.app.get("/api/gm/state")["place_text"] == "Smells of tallow."


def test_a_place_may_be_called_like_a_person_or_a_thing(play):
    for name in ("Dagger", "Tess"):
        play.app.post("/api/gm/location", place=name)
        assert play.app.get("/api/gm/state")["place_text"] == ""
        play.app.post("/api/gm/public", kind="place", here=name, text=f"{name} rock.")
        scene = store.load_scene(play.db)
        assert scene.place["object_type"] == "location" and scene.place["public"] == f"{name} rock."


def test_nobody_replaces_the_place_where_the_party_is(play):
    play.app.post("/api/gm/public", kind="place", here="The inn", text="Smells of tallow.")
    play.app.post("/api/gm/place", name="Mill", exit=True)
    for name in ("The Inn", "THE INN", "mill"):
        with pytest.raises(Refused, match="taken"):
            play.app.post("/api/gm/players", name=name, **{"class": "Rogue"})
    # However somebody came by such a name, the place stays the place.
    for name in ("THE INN", "The Old Mill"):
        create_character(play.db, name, {}, "player")
    scene = store.load_scene(play.db)
    assert scene.place["public"] == "Smells of tallow." and scene.exits == ["Mill"]
    # A place nobody has seen is not given away.
    play.app.post("/api/gm/place", name="The Old Mill", text="Its wheel is broken.")
    play.app.post("/api/gm/place", name="Crypt")
    play.app.post("/api/gm/players", name="Crypt", **{"class": "Rogue"})
    play.app.post("/api/gm/location", place="The Old Mill")
    assert play.app.get("/api/gm/state")["place_text"] == "Its wheel is broken."


def test_editing_the_story_changes_the_log_and_undo_warns(play):
    turn = a_turn(play, checks=[])
    with pytest.raises(Refused):
        play.app.post("/api/gm/story", turn=turn.id + 1, text="Other.")
    play.app.post("/api/gm/story", turn=turn.id, text="Tess strikes true.")
    state = play.app.get("/api/gm/state")
    assert state["turn"]["story"] == state["log"][-1]["text"] == "Tess strikes true."
    with pytest.raises(ChangedSinceTurn):
        play.engine.undo()


def test_facts(play):
    post = play.app.post
    fact = post("/api/gm/facts", text="The well is dry.")["id"]
    post("/api/gm/facts", id=fact, text="The well is poisoned.", needs_roll=True)
    assert store.load_scene(play.db).facts[f"F{fact}"] == "The well is poisoned."
    assert "The well is poisoned." not in play.app.get("/api/gm/state")["known"]
    post("/api/gm/facts", id=fact, text="The well is poisoned.", revealed=True)
    assert play.app.get("/api/gm/state")["known"] == ["The well is poisoned."]
    post("/api/gm/facts", id=fact, text="The well is poisoned.", revealed=False)
    assert play.app.get("/api/gm/state")["known"] == []
    post("/api/gm/facts/remove", id=fact)
    assert f"F{fact}" not in store.load_scene(play.db).facts


@pytest.mark.parametrize("path,first,second", [
    ("notes", {"title": "Map", "content": "x"}, {"title": "Plan", "content": "y"}),
    ("quests", {"name": "Map", "description": "x"}, {"name": "Plan", "description": "y"}),
])
def test_a_removed_public_text_never_comes_back(play, path, first, second):
    row = play.app.post(f"/api/gm/{path}", text="For all to read.", **first)["id"]
    assert "For all to read." in json.dumps(play.app.get("/api/gm/state"))
    play.app.post(f"/api/gm/{path}/remove", id=row)
    play.app.post(f"/api/gm/{path}", **second)
    assert "For all to read." not in json.dumps(play.app.get("/api/gm/state"))


@pytest.mark.parametrize("name", CLASSES)
@pytest.mark.parametrize("level", [1, 5])
def test_every_class_can_fight(play, name, level):
    hero = play.app.post("/api/gm/players", name="Nell", level=level, **{"class": name})["id"]
    person = store.load_scene(play.db).by_id(hero)
    assert person.player and person.weapons and any(s["proficient"] for s in person.skills)
    assert person.hp == person.hp_max > 5 and 10 <= person.data["ac"] <= 20
    weapon = next(iter(person.weapons))
    from sakaki_gm.table.rules import knows_weapon
    assert knows_weapon(person, weapon, person.weapons[weapon])
    store.set_present(play.db, play.ids.snikket)
    play.engine.teller = Script([verdict(checks=[attack("Nell", weapon)])])
    play.engine.rng = FirstHits(level)
    turn = play.engine.take_turn(hero, [hero], "I attack Snikket.")
    # Only the hero's own blow: a fight may roll for others as well.
    blow = turn.outcome["rolls"][0]
    assert blow["character"] == "Nell" and blow["success"] and blow["damage"] >= 1


def test_casters_know_spells_of_their_level():
    assert class_sheet("Fighter", 5)["spells"] == class_sheet("Paladin", 1)["spells"] == ""
    assert class_sheet("Wizard", 1)["spells"] == (
        "Fire Bolt, Ray of Frost, Burning Hands, Magic Missile, Sleep")
    assert "Fireball" in class_sheet("Wizard", 5)["spells"]
    assert "Fireball" not in class_sheet("Wizard", 4)["spells"]
    spells = pytest.importorskip("sakaki_gm.table.spells")
    for name in CLASSES:
        sheet = class_sheet(name, 5)
        slots = spells.slots(sheet)
        for spell in filter(None, sheet["spells"].split(", ")):
            level = spells.SPELLS[spell]["level"]
            assert level == 0 or slots.get(level) or name == "Warlock", (name, spell)


def test_spells_can_be_chosen_and_changed(play):
    hero = play.app.post("/api/gm/players", name="Nell", spells="Bless", **{"class": "Wizard"})["id"]
    person = store.load_scene(play.db).by_id(hero)
    assert person.data["spells"] == "Bless"
    play.app.post("/api/gm/people/edit", id=hero, spells="Sleep")
    person = store.load_scene(play.db).by_id(hero)
    assert (person.data["spells"], person.data["class"]) == ("Sleep", "Wizard")


def test_sent_away_is_away_for_good(play):
    post, ids = play.app.post, play.ids
    post("/api/gm/location", place="The mill")
    post("/api/gm/location", place="The inn")
    post("/api/gm/scene", character=ids.odile, where="away")
    post("/api/gm/location", place="The inn's main hall")
    assert not store.load_scene(play.db).by_id(ids.odile).here


def record(db, person_id, place):
    """Say where somebody is, as the desk does."""
    row = db.execute("SELECT object_id FROM characters WHERE id=?", (person_id,)).fetchone()
    create_object_link(db, "located_at", row["object_id"], create_object(db, place, place, "location"))


def test_sent_away_also_from_the_place_the_desk_recorded(play):
    post, ids = play.app.post, play.ids
    record(play.db, ids.odile, "The inn")
    assert store.load_scene(play.db).by_id(ids.odile).place == "The inn"
    post("/api/gm/scene", character=ids.odile, where="away")

    def stays_away(db):
        odile = store.load_scene(db).by_id(ids.odile)
        assert not odile.here and odile.place == ""

    stays_away(play.db)
    # Editing something else brings nobody back.
    post("/api/gm/people/edit", id=ids.odile, name="Odile", text="Gone.", place="", lurks=False)
    post("/api/gm/location", place="The mill")
    post("/api/gm/location", place="The inn")
    stays_away(play.db)
    # After a restart as well.
    path = play.db.execute("PRAGMA database_list").fetchone()["file"]
    again = get_db(path)
    store.ensure_tables(again)
    stays_away(again)
    again.close()
    # Until the Game Master says otherwise.
    post("/api/gm/people/edit", id=ids.odile, name="Odile", place="The inn")
    post("/api/gm/location", place="The mill")
    post("/api/gm/location", place="The inn")
    assert store.load_scene(play.db).by_id(ids.odile).visible


def test_somebody_brought_back_can_be_met_again(play):
    post, ids = play.app.post, play.ids
    record(play.db, ids.odile, "The inn")
    post("/api/gm/scene", character=ids.odile, where="away")
    post("/api/gm/scene", character=ids.odile, where="visible")
    post("/api/gm/location", place="The mill")
    assert not store.load_scene(play.db).by_id(ids.odile).here
    post("/api/gm/location", place="The inn")
    assert store.load_scene(play.db).by_id(ids.odile).visible


def test_a_recorded_place_still_counts_for_everybody_else(play):
    record(play.db, play.ids.snikket, "The mill")
    play.app.post("/api/gm/people/edit", id=play.ids.snikket, name="Snikket", text="Small.",
                  place="The mill", lurks=False)
    play.app.post("/api/gm/location", place="The mill")
    assert store.load_scene(play.db).by_id(play.ids.snikket).visible


def test_moving_to_the_same_place_changes_nobody(play):
    here = store.load_scene(play.db).location
    store.set_present(play.db, play.ids.odile)
    store.put_attacked(play.db, play.ids.odile)
    play.db.commit()
    play.app.post("/api/gm/location", place=here.upper())
    odile = store.load_scene(play.db).by_id(play.ids.odile)
    assert odile.here and odile.hostile


def test_refused_changes_leave_nothing_behind(play):
    post, ids = play.app.post, play.ids
    post("/api/gm/location", place="A new camp")
    with pytest.raises(Refused):
        post("/api/gm/place", name="a new camp", exit=True)
    assert not play.app.get("/api/gm/state")["place_recorded"]
    with pytest.raises(Refused):
        post("/api/gm/people/edit", id=ids.odile, name="Other", place="x" * 81)
    with pytest.raises(Refused):
        post("/api/gm/people/edit", id=ids.odile, name="Other", place="", lurks=True)
    assert store.load_scene(play.db).by_id(ids.odile).sheet_name != "Other"
    with pytest.raises(Refused):
        post("/api/gm/people", name="Rat", where="away", lurks=True)
    assert all(p.sheet_name != "Rat" for p in store.load_scene(play.db).people)


def test_a_taken_name_does_not_say_whose_it_is(play):
    play.app.post("/api/gm/place", name="Vault")
    with pytest.raises(Refused, match="^This name is taken"):
        play.app.post("/api/gm/place", name="Vault")
    play.app.post("/api/gm/place", name="Snikket")  # and nobody hears of the hidden one


def test_recording_the_place_is_not_announced(play):
    play.app.post("/api/gm/location", place="A new camp")
    play.app.post("/api/gm/place", name="A new camp", description="A grave below")
    assert play.table.events[-1] == ("changed", {}, "gm")


needs_fights = pytest.mark.skipif(
    not gm_actions.CONDITIONS, reason="the table has no part for fights yet")


@needs_fights
def test_conditions(play):
    post, ids = play.app.post, play.ids
    post("/api/gm/conditions", character=ids.tess, on=["prone", "poisoned"])
    assert play.table.events[-1] == ("changed", {}, "all")
    post("/api/gm/conditions", character=ids.tess, off=["prone"])
    tess = next(p for p in play.app.get("/api/gm/state")["party"] if p["id"] == ids.tess)
    assert tess["effects"] == ["poisoned"]
    # Nobody learns of somebody who is hidden.
    post("/api/gm/conditions", character=ids.snikket, on=["blinded"])
    assert play.table.events[-1] == ("changed", {}, "gm")
    assert "blinded" not in json.dumps(play.app.get("/api/gm/state")["here"])
    people = play.app.get("/api/gm/state", secrets="1")["secret"]["people"]
    assert next(p for p in people if p["id"] == ids.snikket)["conditions"] == ["blinded"]


@needs_fights
@pytest.mark.parametrize("leave", [
    ("location", {"place": "Far road"}), ("scene", {"where": "away"}), ("people/remove", {}),
    ("hp", {"hp": 0})])
def test_an_old_fight_does_not_come_back(play, leave):
    post, snikket = play.app.post, play.ids.snikket
    store.set_present(play.db, snikket)
    play.engine.teller = Script([verdict(checks=[attack()])])
    play.engine.rng = FirstHits(1)
    play.engine.take_turn(play.ids.tess, [play.ids.tess], "I stab the goblin.")
    assert play.app.get("/api/gm/state")["fight"]
    path, body = leave
    post(f"/api/gm/{path}", **{"id": snikket, "character": snikket, **body})
    post("/api/gm/people", name="Wolf", role="enemy", preset="beast", where="visible")
    assert play.app.get("/api/gm/state")["fight"] is None


def test_unknown_conditions_are_refused(play):
    with pytest.raises(Refused):
        play.app.post("/api/gm/conditions", character=play.ids.tess, on=["cursed"])


@needs_fights
def test_the_state_tells_of_a_fight(play):
    assert play.app.get("/api/gm/state")["fight"] is None
    store.set_present(play.db, play.ids.snikket)
    play.engine.teller = Script([verdict(checks=[attack()])])
    play.engine.rng = FirstHits(1)
    play.engine.take_turn(play.ids.tess, [play.ids.tess], "I stab the goblin.")
    fight = play.app.get("/api/gm/state")["fight"]
    assert fight["round"] >= 1 and all({"id", "name", "now"} <= {*p} for p in fight["order"])


def test_the_numbers_of_a_fighter():
    first, fifth = class_sheet("Fighter", 1), class_sheet("Fighter", 5)
    assert (first["str"], first["hp_max"], first["ac"]) == (16, 12, 18)
    assert (fifth["str"], fifth["hp_max"], fifth["proficiency_bonus"]) == (18, 44, 3)


def test_the_form_can_be_overruled(play):
    hero = play.app.post(
        "/api/gm/players", name="Nell", level=2, hp=9, ac=11, skills=["Arcana"],
        weapons=["Club"], abilities=dict.fromkeys(("str", "dex", "con", "int", "wis", "cha"), 12),
        **{"class": "Wizard"})["id"]
    person = store.load_scene(play.db).by_id(hero)
    assert (person.hp, person.data["ac"], person.data["int"]) == (9, 11, 12)
    assert list(person.weapons) == ["Club"]
    assert [s["name"] for s in person.skills if s["proficient"]] == ["Arcana"]


@pytest.mark.parametrize("body", [
    {"name": "", "class": "Rogue"}, {"name": "Nell", "class": "Baker"},
    {"name": "tess", "class": "Rogue"}, {"name": "Nell", "class": "Rogue", "level": 6},
    {"name": "Nell", "class": "Rogue", "weapons": ["Laser"]},
    {"name": "Nell", "class": "Rogue", "abilities": {"str": 10}},
])
def test_a_wrong_form_leaves_nobody_behind(play, body):
    before = play.db.execute("SELECT COUNT(*) FROM characters").fetchone()[0]
    with pytest.raises(Refused):
        play.app.post("/api/gm/players", **body)
    assert play.db.execute("SELECT COUNT(*) FROM characters").fetchone()[0] == before


def test_a_cursed_catalog_weapon_is_not_handed_out(play):
    hero = play.app.post("/api/gm/players", name="Nell", **{"class": "Rogue"})["id"]
    person = store.load_scene(play.db).by_id(hero)
    assert "Dagger (plain)" in person.weapons and "Dagger" not in person.weapons


@pytest.mark.parametrize("preset", PRESETS)
def test_enemies_come_armed_and_hidden(play, preset):
    ids = play.app.post("/api/gm/people", name="Goblin", role="enemy", preset=preset,
                        count=2)["ids"]
    scene = store.load_scene(play.db)
    for person in map(scene.by_id, ids):
        assert person.hostile and person.here and not person.visible and person.weapons
    assert "Goblin" not in json.dumps(play.app.get("/api/gm/state"))


def test_an_ally_joins_the_party_and_a_player_needs_the_other_form(play):
    play.app.post("/api/gm/people", name="Wren", role="ally")
    wren = next(p for p in play.app.get("/api/gm/state")["party"] if p["name"] == "Wren")
    assert not wren["player"] and "hp" not in wren
    with pytest.raises(Refused):
        play.app.post("/api/gm/people", name="Wren", role="player")


def test_editing_a_person_keeps_the_rest_of_the_sheet(play):
    before = data(play.db, play.ids.tess)
    play.app.post("/api/gm/people/edit", id=play.ids.tess, name="Tess Alder", hp_max=10)
    after = data(play.db, play.ids.tess)
    assert after == {**before, "name": "Tess Alder", "hp_max": 10, "hp_current": 10}


def test_odd_sheets_keep_what_nobody_touched(play):
    tess, post = play.ids.tess, play.app.post
    sheet = {**data(play.db, tess), "ac": "15 (natural armor)", "hp_current": 22, "notes": ["a", "b"]}
    play.db.execute("UPDATE characters SET data=? WHERE id=?", (json.dumps(sheet), tess))
    play.db.commit()
    post("/api/gm/people/edit", id=tess, text="Quick and quiet.")
    assert data(play.db, tess) == sheet
    # Extra hit points above the maximum are lost, never healed back.
    post("/api/gm/hp", character=tess, change=-1)
    assert data(play.db, tess)["hp_current"] == 21
    post("/api/gm/hp", character=tess, change=5)
    assert data(play.db, tess)["hp_current"] == 21


def test_a_broken_sheet_is_left_alone(play):
    play.db.execute("UPDATE characters SET data='{oops' WHERE id=?", (play.ids.snikket,))
    play.db.commit()
    for path, body in (("hp", {"character": play.ids.snikket, "hp": 3}),
                       ("people/edit", {"id": play.ids.snikket, "name": "Snik"})):
        with pytest.raises(Refused, match="cannot be read"):
            play.app.post(f"/api/gm/{path}", **body)
    row = play.db.execute("SELECT data FROM characters WHERE id=?", (play.ids.snikket,)).fetchone()
    assert row["data"] == "{oops"


def test_the_name_check_tells_nothing_about_hidden_people(play):
    play.app.post("/api/gm/players", name="Snikket", **{"class": "Rogue"})
    with pytest.raises(Refused):
        play.app.post("/api/gm/players", name="odile", **{"class": "Rogue"})


def test_quests_and_notes_change_only_what_is_sent(play):
    post = play.app.post
    quest = post("/api/gm/quests", name="Map", description="Hidden.")["id"]
    with pytest.raises(Refused, match="already a quest"):
        post("/api/gm/quests", name="map")
    play.db.execute("UPDATE quests SET status='' WHERE id=?", (quest,))
    long = "x" * 9000
    note = play.db.execute("INSERT INTO notes (title, content) VALUES (?, ?)", ("T", long)).lastrowid
    play.db.commit()
    post("/api/gm/quests", id=quest, text="Find the map.")
    post("/api/gm/notes", id=note, text="A torn page.")
    row = play.db.execute("SELECT * FROM quests WHERE id=?", (quest,)).fetchone()
    assert (row["name"], row["description"], row["status"]) == ("Map", "Hidden.", "")
    row = play.db.execute("SELECT * FROM notes WHERE id=?", (note,)).fetchone()
    assert (row["title"], row["content"]) == ("T", long)
    post("/api/gm/world", text="Rainy.")
    assert store.load_scene(play.db).world == SECRET


def test_a_removed_person_takes_their_public_text_along(play):
    play.app.post("/api/gm/people/remove", id=play.ids.odile)
    assert store.public_text(play.db, "character", play.ids.odile) == ""
    assert play.app.get("/api/gm/state")["here"] == []


def test_the_page_keeps_to_the_security_policy():
    page = (WEB / "gm.html").read_text(encoding="utf-8")
    script = (WEB / "gm.js").read_text(encoding="utf-8")
    assert not re.search(r"<style|\sstyle=|\son\w+=|https?://", page)
    assert not re.search(r"<script(?![^>]*\ssrc=)", page)
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", script)
    assert not re.search(r"https?://|localStorage|sessionStorage", script)


def test_every_address_the_page_uses_exists(play):
    script = (WEB / "gm.js").read_text(encoding="utf-8")
    ours = {path.removeprefix("/api/gm/") for _method, path in play.app.routes}
    server = {"events", "seats", "seats/link", "seats/characters", "seats/remove", "pause", "finish",
              "drop", "undo", "retell", "fight/skip", "fight/end", "joining/plain",
              "companions/add", "companions/remove",
              "things", "things/remove", "things/seen", "things/maybe", "doors", "doors/remove"}
    used = set(re.findall(r'(?:\b(?:post|get)\(|\bsend: )"([a-z/]+)"', script))
    assert used and used <= ours | server
    assert ours <= set(re.findall(r'"([a-z/]+)"', script))
