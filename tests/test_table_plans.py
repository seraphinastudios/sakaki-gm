"""Secret plans between the turns: what is kept, who sees it, and when nobody plans."""
import json
import threading
import time
from types import SimpleNamespace

import pytest
from table_campaign import SECRET, Dice, Script, campaign, change, table, verdict
from test_table_server import act, play, ready, wait_for  # noqa: F401 - a fixture

from sakaki_gm.character_db import create_character
from sakaki_gm.table import plans, store
from sakaki_gm.table.helper import Helper
from sakaki_gm.table.prompts import InvalidAnswer
from sakaki_gm.table.teller import Answer, Cancelled, NoAnswer

GOOD = {
    "people": [{"who": "Odile", "wants": "Keep her betrayal quiet.", "next": "She tries to send the party away.",
                "shows": "Odile starts to clear the table."}],
    "soon": {"what": "Odile lets her betrayal slip.", "shows": "Odile drops a cup."}, "wrong": [],
}


class Planner:
    """Answers the two questions about plans; the second one finds everything in order."""

    def __init__(self, *answers, **findings):
        self.answers, self.findings, self.asked = list(answers) or [GOOD], findings, []
        self.go, self.cut, self.held = threading.Event(), threading.Event(), False
        self.go.set()

    def cancel(self):
        self.held = True
        self.cut.set()

    def go_on(self):
        self.held = False

    def ask_json(self, messages, schema, read, **options):
        if self.held:
            raise Cancelled("held")
        if "things" in schema["properties"]:
            raise NoAnswer("only plans here")
        assert options["think"] and options["deadline"]
        self.cut.clear()
        self.asked.append(messages[1]["content"])
        while not self.go.wait(0.01):
            if self.cut.is_set():
                raise Cancelled("cut")
        if "people" not in schema["properties"]:
            fine = {"plans": {"invented": "none"}, "signs": {"learns": "", "strikes": False, "tells": "none"}, "notes": {"outdated": True}}
            raw = {key: {name: self.findings.get(name, fine[key]) for name in part["properties"]}
                   for key, part in schema["properties"].items()}
            return Answer(read(raw), "fake", "here")
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        try:
            return Answer(read(answer), "fake", "here")
        except InvalidAnswer:
            return Answer(read(answer), "fake", "here")


def make(db, planner, ids):
    work = plans.prepare(db, {ids.tess, ids.bram})
    made = plans.think(planner, work)
    assert plans.save(db, work, made)
    return made


def after_a_turn(tmp_path, *verdicts):
    script = Script([verdict(), *verdicts], ["Odile pours ale for Tess.", "The evening goes on."])
    game, db, ids, seen = table(tmp_path, script)
    game.played = {ids.tess, ids.bram}
    assert plans.prepare(db) is None, "nothing was told yet"
    game.take_turn(ids.tess, {ids.tess}, "I sit down.")
    return game, db, ids, seen, script


def test_the_referee_gets_the_plans_and_the_storyteller_only_signs(tmp_path):
    game, db, ids, seen, script = after_a_turn(tmp_path, verdict())
    planner = Planner()
    make(db, planner, ids)
    assert SECRET in planner.asked[0] and "Odile pours ale" in planner.asked[0]
    assert plans.prepare(db) is None, "once for every turn"
    messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "U"}]
    scene = store.load_scene(db, game.played)
    referee = plans.for_referee(db, scene, messages)[0]["content"]
    assert "send the party away" in referee and "lets her betrayal slip" in referee
    game.take_turn(ids.bram, {ids.bram}, "I nod.")
    story = script.told[-1]
    assert "Odile starts to clear the table." in story and "Odile drops a cup." in story
    assert "send the party away" not in story and "slip" not in story and "betrayal" not in story
    assert "betrayal" not in json.dumps(seen[:]), "no event speaks of a plan"
    # The signs were told. Until there are new plans, only the referee remembers them.
    calm = {"move_to": "", "rolls": []}
    scene = store.load_scene(db, game.played)
    assert plans.for_storyteller(db, scene, calm, messages) is messages
    assert plans.for_referee(db, scene, messages) != messages


def test_a_hidden_friend_is_named_behind_the_action_and_an_enemy_is_not(tmp_path):
    game, db, ids, *_ = after_a_turn(tmp_path)
    boy = create_character(db, "Tam", {"notes": "He saw it."}, "witness")
    for hidden in (boy, ids.snikket):
        store.set_present(db, hidden, visible=False)
    people = [person("Tam", next="He comes out.", shows="Tam sneezes."), person("Snikket", next="He listens.")]
    made = make(db, Planner({**GOOD, "people": people}), ids)
    assert [one["shows"] for one in made["people"]] == ["", ""], "nobody has met them"
    system, user = plans.for_referee(db, store.load_scene(db, game.played), [
        {"role": "system", "content": "S"}, {"role": "user", "content": "ACTION BY Tess"}])
    assert user["content"].startswith("ACTION BY Tess") and "- Tam (hidden): He comes out." in user["content"]
    assert "Snikket" not in user["content"] and "Snikket" in system["content"]


@pytest.mark.parametrize("outcome", [
    {"move_to": "The mill", "rolls": []}, {"move_to": "", "rolls": [{"kind": "attack"}]},
    {"move_to": "", "rolls": [], "fight": {"round": 1}},
])
def test_no_signs_when_the_scene_is_not_calm(tmp_path, outcome):
    game, db, ids, *_ = after_a_turn(tmp_path)
    make(db, Planner(), ids)
    messages = [{"role": "system", "content": "S"}]
    assert plans.for_storyteller(db, store.load_scene(db), outcome, messages) is messages


def person(who="Odile", **texts):
    return {"who": who, "wants": "To be safe.", "next": "She sits down.", "shows": "", **texts}


@pytest.mark.parametrize("entry", [
    person("Snikket"), person("Tess"), person(next=""), person(next="She " + "waits " * 60),
    person(next="She takes 40 crowns."), person(next="She calls Marvolo in."),
    person(next="Snikket comes in."), person(next="She nods. Tess obeys."), person(wants="Kill 3 of them."),
])
def test_code_drops_what_cannot_be(tmp_path, entry):
    _game, db, ids, *_ = after_a_turn(tmp_path)
    made = make(db, Planner({"people": [entry], "soon": {"what": "", "shows": ""}, "wrong": []}), ids)
    assert made == {"people": [], "soon": None, "wrong": []}
    assert plans.prepare(db) is None, "an empty answer is an answer"


def test_nobody_dead_is_in_a_plan(tmp_path):
    _game, db, ids, *_ = after_a_turn(tmp_path)
    change(db, ids.odile, hp_current=0)
    with db:
        store.put_state(db, ids.odile, {"dead": True})
    made = make(db, Planner({**GOOD, "soon": {"what": "The ghost of Odile moans.", "shows": ""}}), ids)
    assert made["people"] == [] and made["soon"] is None


@pytest.mark.parametrize("sign", [
    "Odile looks for Snikket.",  # nobody has met him
    "Odile mutters about a marsh.",  # only the secrets speak of one
    "奥迪尔看着门。",
])
def test_a_sign_that_gives_something_away_is_dropped(tmp_path, sign):
    _game, db, ids, *_ = after_a_turn(tmp_path)
    made = make(db, Planner({**GOOD, "people": [person(shows=sign)]}), ids)
    assert made["people"][0]["shows"] == "" and made["people"][0]["next"]


def test_the_second_question_has_the_last_word(tmp_path):
    _game, db, ids, *_ = after_a_turn(tmp_path)
    work = plans.prepare(db)
    assert plans.think(Planner(s0={"tells": "x0", "strikes": False}, p1={"invented": "a golden key"}), work) == {
        "people": [{"id": ids.odile, "name": "Odile", "wants": "Keep her betrayal quiet.",
                    "next": "She tries to send the party away.", "shows": ""}],
        "soon": None, "wrong": []}
    # Blows are for the dice, so no sign may tell one.
    assert plans.think(Planner(s0={"tells": "none", "strikes": True}), work)["people"][0]["shows"] == ""
    # A person here is no invention, whatever the model says.
    assert plans.think(Planner(p0={"invented": "Odile"}), work)["people"]

    class Silent(Planner):
        def ask_json(self, messages, schema, read, **options):
            if "people" not in schema["properties"]:
                raise NoAnswer("nobody there")
            return super().ask_json(messages, schema, read, **options)

    assert plans.think(Silent(), work) == {"people": [], "soon": None, "wrong": []}


def test_old_notes_are_put_right_by_what_code_knows(tmp_path):
    game, db, ids, _seen, script = after_a_turn(tmp_path, verdict())
    with db:
        db.execute("INSERT INTO table_recap VALUES (1, 'They came at dusk. Odile lies dead by the fire.', 0)")
        db.execute("INSERT INTO notes (title, content) VALUES ('Mill', 'Snikket is in the inn right now.')")
    found = [
        {"text": "the recap", "sentence": "Odile lies dead by the fire.", "who": "Odile"},
        {"text": "the note Mill", "sentence": "Snikket is in the inn right now.", "who": "Snikket"},
        {"text": "the recap", "sentence": "Odile rules the marsh.", "who": "Odile"},
    ]
    made = make(db, Planner({**GOOD, "wrong": found}), ids)
    assert [one["truth"] for one in made["wrong"]] == [
        "Odile is alive and awake and is here, at The inn.", "Snikket is alive and awake and is not here."]
    game.take_turn(ids.bram, {ids.bram}, "I nod.")
    assert "Odile is alive and awake" in script.told[-1] and "Snikket" not in script.told[-1]
    scene = store.load_scene(db)
    assert [one["sentence"] for one in plans.for_gm(db, scene)["wrong"]] == [f["sentence"] for f in found[:2]]
    assert scene.recap.endswith("Odile lies dead by the fire."), "nobody's text is rewritten"
    change(db, ids.odile, hp_current=0)
    left = plans.for_gm(db, store.load_scene(db))["wrong"]
    assert [one["id"] for one in left] == [ids.snikket], "it held only for as long as it was so"


def test_plans_end_with_the_place_the_people_and_time(tmp_path):
    game, db, ids, *_ = after_a_turn(tmp_path, *[verdict()] * 3)
    make(db, Planner(), ids)
    fits = lambda: plans.for_gm(db, store.load_scene(db, game.played))  # noqa: E731
    store.set_absent(db, ids.odile)
    assert fits()["people"] == [] and fits()["soon"]
    store.set_present(db, ids.odile)
    with db:
        db.execute("UPDATE world SET value='The mill' WHERE key='location'")
    assert fits() is None
    with db:
        db.execute("UPDATE world SET value='The inn' WHERE key='location'")
    for number in range(3):
        assert fits()["people"], number
        game.take_turn(ids.tess, {ids.tess}, "I wait.")
    assert fits() is None


def test_undo_takes_the_newer_plans_away_and_needs_no_lost_edits(tmp_path):
    game, db, ids, *_ = after_a_turn(tmp_path, verdict(), verdict())
    make(db, Planner(), ids)
    game.take_turn(ids.bram, {ids.bram}, "I nod.")
    late = plans.prepare(db)
    newer = {**GOOD, "people": [person(next="She locks the door.")]}
    make(db, Planner(newer), ids)
    assert "locks the door" in json.dumps(plans.for_gm(db, store.load_scene(db)))
    game.undo()
    assert "send the party away" in json.dumps(plans.for_gm(db, store.load_scene(db)))
    game.take_turn(ids.bram, {ids.bram}, "I nod.")
    assert late["turn"] == plans.prepare(db)["turn"], "the number is given out again"
    assert not plans.save(db, late, GOOD)


# --- at the table --------------------------------------------------------------------


@pytest.fixture
def game(play):  # noqa: F811
    def begin(planner, *verdicts, **options):
        script = Script([verdict(), *verdicts], ["Odile pours ale."])
        running, ids, gm, player = play(script, helper=Helper(planner), **options)
        page, _ = player("Zoey", ids.tess)
        return SimpleNamespace(table=running, ids=ids, gm=gm, page=page, script=script)
    return begin


def shown(game):
    return game.gm.ask("GET", "/api/gm/state?secrets=1")[1]["secret"]["plans"]


def test_the_gm_sees_the_plans_and_clears_them(game):
    planner = Planner()
    now = game(planner)
    seen = now.page.events()
    assert act(now.page, now.ids.tess)[0] == 202
    wait_for(lambda: shown(now))
    assert shown(now)["people"][0]["next"] == "She tries to send the party away."
    state = now.gm.ask("GET", "/api/gm/state?secrets=0")[1]
    assert "send the party" not in json.dumps([state, now.page.ask("GET", "/api/state")[1], seen])
    assert now.page.ask("POST", "/api/gm/plans/clear")[0] in (401, 403) and shown(now)
    assert now.gm.ask("POST", "/api/gm/plans/clear", {})[0] == 200
    time.sleep(0.1)
    assert shown(now) is None and len(planner.asked) == 2, "not made again for the same turn"


def test_a_turn_comes_first_and_only_the_newest_turn_gets_plans(game):
    planner = Planner()
    planner.go.clear()
    now = game(planner, verdict())
    act(now.page, now.ids.tess)
    wait_for(lambda: planner.asked)
    act(now.page, now.ids.tess, request="r2")
    wait_for(lambda: len(now.script.told) == 2)
    wait_for(lambda: now.table.status == "ready" and planner.asked[-1].count("PLAYER'S ACTION") == 2)
    planner.go.set()
    assert wait_for(lambda: shown(now))["turn"] == 2


def test_a_pause_stops_the_planning_until_it_ends(game):
    planner = Planner()
    planner.go.clear()
    now = game(planner)
    act(now.page, now.ids.tess)
    wait_for(lambda: planner.asked)
    now.gm.ask("POST", "/api/gm/pause", {"paused": True})
    planner.go.set()
    wait_for(lambda: not now.table.helper.find("plans", (1, None)).runs)
    time.sleep(0.1)
    assert shown(now) is None and len(planner.asked) == 1
    now.gm.ask("POST", "/api/gm/pause", {"paused": False})
    assert wait_for(lambda: shown(now))["turn"] == 1


def test_no_plans_is_no_trouble(game, capsys):
    planner = Planner(NoAnswer("nobody there"))
    now = game(planner, verdict())
    act(now.page, now.ids.tess)
    wait_for(lambda: planner.asked)
    ready(now.table)
    now.gm.ask("POST", "/api/gm/pause", {"paused": False})
    time.sleep(0.1)
    assert len(planner.asked) == 1 and shown(now) is None
    assert act(now.page, now.ids.tess, request="r2")[0] == 202
    wait_for(lambda: len(now.script.told) == 2)
    capsys.readouterr()


def test_the_helper_does_everything_else_before_the_plans():
    planner = Planner()
    planner.go.clear()
    helper, done = Helper(planner), []
    ask = lambda teller, _job: teller.ask_json(  # noqa: E731
        [{}, {"content": "x"}], {"properties": {}}, lambda _raw: "x", think=True, deadline=1)
    first = helper.start("plans", (1, None), ask, lambda _answer: done.append("plans"), yields=True)
    wait_for(lambda: planner.asked)
    ideas = [helper.start("idea", (1, seat), ask, lambda _answer: done.append("idea")) for seat in (1, 2)]
    wait_for(lambda: ideas[0].state == "working")
    assert first.state == "waiting"
    planner.go.set()
    wait_for(lambda: first.state == "done")
    assert done == ["idea", "idea", "plans"]
