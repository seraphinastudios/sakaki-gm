"""The judge, the checker, the plans and new worlds at one table."""
import threading
import time

from table_campaign import Pair, sees, table, verdict
from test_table_joining import arrival
from test_table_judge import Late, fine, slip
from test_table_plans import GOOD, Planner, make
from test_table_server import act, play, wait_for  # noqa: F401 - a fixture

from sakaki_gm.table import companions, engine, plans, store
from sakaki_gm.table.helper import Helper
from sakaki_gm.table.teller import Cancelled


def begun(tmp_path, *verdicts, dice=(), **options):
    script = Pair([verdict(), *verdicts], ["Odile pours ale for Tess.", "The evening goes on."], **options)
    game, db, ids, seen = table(tmp_path, script, *dice)
    game.played = {ids.tess, ids.bram}
    game.take_turn(ids.tess, {ids.tess}, "I sit down.")
    return game, db, ids, script


def test_the_checker_knows_the_signs_and_the_judge_nothing_of_the_plans(tmp_path):
    game, db, ids, script = begun(
        tmp_path, verdict(), {**verdict(), **sees("I nod.")}, checks=[fine(), fine()],
        views=[sees("I sit down."), sees("I nod.", strikes=True)])
    make(db, Planner(), ids)
    game.take_turn(ids.bram, {ids.bram}, "I nod.")
    assert "it is fine: Odile: Odile starts to clear the table." in script.checked[1]
    assert "it is fine" not in script.checked[0]
    for prompt in (*script.judged, *script.checked):
        assert "send the party away" not in prompt and "betrayal" not in prompt
    # Thinking it over, the referee still knows what the people of the story want.
    assert "PARTS OF THE ACTION" in script.thought[-1] and "send the party away" in script.thought[-1]


def test_an_arrival_and_a_companions_turn_need_no_judge(tmp_path):
    game, db, ids, script = begun(tmp_path, dice=(1, 1, 1), checks=[fine(), fine(), fine()])
    make(db, Planner(), ids)
    judged = len(script.judged)
    game.arrive([arrival(look="Ink on every finger.")])
    assert "comes in now, meets the party" in script.checked[-1] and "Ink on every finger." in script.checked[-1]
    assert "clear the table" not in script.told[-1] + script.checked[-1], "one thing at a time"
    companions.recruit(db, store.load_scene(db).by_id(ids.odile))
    db.commit()
    store.set_present(db, ids.snikket)
    with db:
        store.put_fight(db, {"round": 1, "order": [ids.odile, ids.snikket, ids.tess], "now": ids.odile,
                             "played": [ids.tess, ids.odile]})
    game.played.add(ids.odile)
    assert game.skip_turn().dice[0].startswith("Odile: attack on Snikket")
    assert len(script.judged) == judged and "Odile attacks Snikket" in script.checked[-1]


def test_plans_wait_for_a_late_check_and_follow_the_corrected_story(play, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine, "CHECK_SECONDS", 0.05)
    answer, planner = Late(fine(slip(2, "Odile gives her a tired look."))), Planner()
    script = Pair([verdict()], ["Tess looks around. Odile gives her a golden key."], checks=[answer])
    running, ids, _gm, player = play(script, helper=Helper(planner))
    page, _ = player("Zoey", ids.tess)
    act(page, ids.tess)
    wait_for(lambda: running.status == "ready" and script.checked)
    time.sleep(0.2)
    assert planner.asked == []
    answer.go.set()
    wait_for(lambda: planner.asked)
    assert "a tired look" in planner.asked[0] and "golden key" not in planner.asked[0]


def test_plans_are_made_when_the_late_check_fails(play, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine, "CHECK_SECONDS", 0.05)
    answer, planner = Late({"sentences": 3}), Planner()
    running, ids, _gm, player = play(Pair([verdict()], checks=[answer]), helper=Helper(planner))
    page, _ = player("Zoey", ids.tess)
    act(page, ids.tess)
    wait_for(lambda: running.status == "ready" and script_done(running))
    assert planner.asked == []
    answer.go.set()
    wait_for(lambda: planner.asked)


def script_done(running):
    return running.read(plans._telling)


def test_a_question_beside_a_job_stops_for_a_turn_and_is_asked_again():
    helper, tries, go = Helper(Planner()), [], threading.Event()

    def ask(teller):
        tries.append(1)
        while not go.wait(0.01):
            if teller.stopped:
                raise Cancelled("A turn comes first.")

    job = helper.start("world", (None, None), lambda teller, _job: teller.patiently(ask, teller), lambda _r: None)
    wait_for(lambda: tries)
    helper.turn_begins()
    time.sleep(0.1)
    assert len(tries) == 1 and job.state == "working"
    go.set()
    helper.turn_ended()
    wait_for(lambda: job.state == "done")
    assert len(tries) == 2
