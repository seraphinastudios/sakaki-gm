"""The search: its index is always what the list says, and no secret comes out for the players."""
import json
import random
import re

import pytest
from table_campaign import campaign
from test_world_play import any_verdict, refresh, table

from sakaki_gm import item_db
from sakaki_gm.object_graph_db import create_object
from sakaki_gm.table import gm_actions, judge, prompts, rules, search, store, world

HIDDEN = "zanzibar"  # stands in every text that only the Game Master knows


def index(db):
    return sorted(map(tuple, db.execute("SELECT key, secret, title, body, told FROM table_search")))


def rebuilt(db):
    """The index as it would be if it were made anew, and the campaign as it was."""
    db.commit()
    db.execute("BEGIN")
    db.execute("DELETE FROM table_search")
    search.refresh(db)
    found = index(db)
    db.rollback()
    return found


def tell(db, *lines):
    with db:
        for speaker, message in lines:
            db.execute("INSERT INTO log (timestamp, speaker, message, visibility) VALUES ('', ?, ?, 'table')", (speaker, message))


def look_up(db, action):
    scene = store.load_scene(db)
    search.remember(db, scene, action)
    return scene


@pytest.mark.parametrize("seed", range(3))
def test_after_every_turn_the_index_is_what_a_new_one_would_be(tmp_path, monkeypatch, seed):
    game, db, _ids, rng = table(tmp_path, seed)
    monkeypatch.setattr(game, "_verdict", lambda scene, actor, _mine, _action: any_verdict(scene, actor, rng))
    played = 0
    for number in range(60):
        scene = store.load_scene(db)
        if scene.fight or any(p.party and p.down for p in scene.people):
            refresh(db, scene, rng)
            scene = store.load_scene(db)
        actor = rng.choice([p for p in scene.people if p.party and p.player])
        real = number % 20 == 19
        if real:
            copies, game.snapshots = game.snapshots, game.real
        before = rebuilt(db)
        try:
            game.take_turn(actor.id, {actor.id}, "I look at the bell.")
        except rules.TurnRefused:
            continue
        finally:
            if real:
                game.snapshots = copies
        played += 1
        assert index(db) == rebuilt(db)
        if real:
            game.real.db.commit()
            game.snapshots = game.real
            game.undo()
            game.snapshots = copies
            assert index(db) == before == rebuilt(db)
    assert played > 20


def test_a_corrected_story_is_found_and_the_first_one_is_not(tmp_path):
    game, db, ids, _rng = table(tmp_path, 1)
    game._verdict = lambda *_args: prompts.no_verdict("")
    turn = game.take_turn(ids.tess, {ids.tess}, "I wait.")
    game.correct(turn.id, turn.story, "A walrus walks by.")
    assert search.find(db, "walrus", whom=search.PLAYERS) and index(db) == rebuilt(db)
    assert not search.find(db, "passes moment", whom=search.PLAYERS)


def test_what_the_game_master_changes_is_found_at_the_next_question(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    tell(db, ("GM", "The party crosses a bridge."))
    fact = store.add_fact(db, "The ferryman is a duke.")
    assert ("fact", str(fact)) not in look_up(db, "Who is the ferryman?").hits["players"]
    with db:
        db.execute("UPDATE table_facts SET revealed_turn=1 WHERE id=?", (fact,))
    assert ("fact", str(fact)) in look_up(db, "Who is the ferryman?").hits["players"]


@pytest.fixture
def secrets(tmp_path):
    """Everything that only the Game Master knows has the same word in it."""
    db, _path, ids = campaign(tmp_path)
    with db:
        db.execute("DELETE FROM quests")
        db.execute("DELETE FROM notes")
        db.execute("UPDATE characters SET name='Zanzibar', data=? WHERE id=?",
                   (json.dumps({"notes": f"{HIDDEN} is the murderer"}), ids.snikket))
        db.execute("INSERT INTO quests (name, description, status) VALUES ('The bell', ?, 'active')", (f"{HIDDEN} has it",))
        db.execute("INSERT INTO notes (title, content) VALUES (?, 'x')", (HIDDEN,))
        world.get(db, ids.odile, f"{HIDDEN} key")
        kind = item_db.create_item(db, "Lantern", f"cursed by {HIDDEN}", commit=False)
        for holder in (item_db.get_character_inventory_container(db, ids.tess), create_object(db, "cave", f"{HIDDEN} cave", "location", "x")):
            world._link(db, holder, item_db.create_item_instance(db, kind), 1)
        chest = item_db.create_item(db, f"{HIDDEN} chest", commit=False)
        db.execute("INSERT INTO object_links (relation, from_object_id, to_object_id) VALUES ('contains', ?, ?)",
                   (world.party_place(db, make=True), item_db.create_item_instance(db, chest)))  # as the desk does
        db.execute("UPDATE objects SET description=? WHERE object_id=?", (HIDDEN, world.party_place(db)))
        db.execute("INSERT INTO log (timestamp, speaker, message, visibility) VALUES ('', 'GM', ?, 'gm')", (HIDDEN,))
    store.set_public_text(db, "character", ids.snikket, f"{HIDDEN}, written before anybody met him")
    store.set_public_text(db, "place", "cave", f"{HIDDEN}, written before anybody was there")
    store.add_fact(db, f"{HIDDEN} hid the bell.")
    return db, ids


def test_no_secret_comes_out_for_the_players(secrets):
    db, ids = secrets
    scene = look_up(db, "Who is Zanzibar, and where are the bell, the lantern, the key, the cave, the chest and the murderer?")
    assert search.find(db, HIDDEN, whom=search.GM) and not search.find(db, HIDDEN, whom=search.PLAYERS)
    assert HIDDEN not in json.dumps([scene.looked_up["players"]]).casefold()
    assert not db.execute("SELECT 1 FROM table_search WHERE secret=0 AND (title || body || told) LIKE ?", (f"%{HIDDEN}%",)).fetchone()
    actor = scene.by_id(ids.tess)
    outcome = rules.resolve(scene, actor, prompts.no_verdict(""), random.Random(1))
    assert HIDDEN not in str(prompts.story_messages(scene, actor, "I wait.", outcome, [], scene.place)).casefold()


def test_what_is_written_for_the_next_meeting_stays_secret(tmp_path):
    db, _path, ids = campaign(tmp_path)
    tell(db, ("GM", "Odile pours the wine."))
    store.set_absent(db, ids.odile)
    with db:
        db.execute("UPDATE characters SET name='Duchess Vell' WHERE id=?", (ids.odile,))
    store.set_public_text(db, "character", ids.odile, "Duchess Vell, the ruler of the marsh.")
    scene = look_up(db, "Where is Odile, or the duchess of the marsh?")
    assert scene.hits["players"] == [("event", "1")] and "Vell" not in json.dumps(scene.looked_up["players"])
    assert search.find(db, "duchess", whom=search.GM)


@pytest.mark.parametrize("whom", [None, "", "everybody"])
def test_whoever_searches_says_for_whom(tmp_path, whom):
    db, _path, _ids = campaign(tmp_path)
    with pytest.raises(ValueError):
        search.find(db, "bell", whom=whom)


def test_an_old_event_comes_back_and_the_list_puts_it_right(tmp_path):
    db, _path, ids = campaign(tmp_path)
    tell(db, ("Tess", "I ask the merchant for his name."), ("GM", "The merchant is called Corvin. Odile is dead."),
         *[("GM", f"The rain goes on, day {n}.") for n in range(store.STORY_LINES)])
    scene = look_up(db, "Who was that merchant?")
    (event,) = scene.looked_up["players"]["earlier"]
    assert "Corvin" in event["told"] and event["action"].startswith("Tess: I ask")
    text = prompts._looked_up(scene, "players")
    assert '"in_truth_alive": ["Odile"]' in text
    assert "LOOKED UP" in str(prompts.referee_messages(scene, scene.by_id(ids.tess), {"Tess"}, "Who was that merchant?"))
    # What still stands in the story so far is not said twice.
    assert all(re.search(r"day \d\b", e["told"]) for e in look_up(db, "rain").looked_up["players"]["earlier"])


def test_the_part_that_answers_is_shown_and_counts_as_known(tmp_path):
    db, _path, ids = campaign(tmp_path)
    long = "The rain drums on the roof while carts roll by. " * 12
    tell(db, ("GM", f"{long}At last the merchant gives his name: Corvin."),
         *[("GM", f"Day {n} goes by.") for n in range(store.STORY_LINES)])
    scene = look_up(db, "What was the merchant's name?")
    assert "Corvin" in prompts._looked_up(scene, "players")
    tess = scene.by_id(ids.tess)
    outcome = rules.resolve(scene, tess, prompts.no_verdict(""), random.Random(1))
    assert any("Corvin" in line for line in judge.check_facts(scene, tess, "I wait.", outcome, [], []))


def test_an_old_story_is_not_told_again(tmp_path):
    game, db, ids, _rng = table(tmp_path, 1)
    old = "A pale rider crosses the ford at midnight and drops a glove of white leather into the reeds."
    tell(db, ("GM", old), *[("GM", f"Day {n} goes by.") for n in range(store.STORY_LINES)])
    game._verdict = lambda *_args: prompts.no_verdict("")
    real, asked = game.teller.tell, []

    def telling(messages, on_text=lambda _text: None, *args, **options):
        asked.append(str(messages))
        return real(messages, on_text, *args, **options) if len(asked) > 1 else type(
            real(messages, on_text, *args, **options))(old, "fake", "here")

    game.teller.tell = telling
    turn = game.take_turn(ids.tess, {ids.tess}, "I think of the pale rider.")
    assert old not in turn.story and "pale rider crosses" in asked[0] and "pale rider crosses" not in asked[1]


def test_names_are_found_in_any_letters(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    tell(db, ("GM", "Bo wohnt in der Straße."), ("GM", "李白 waves."), ("GM", "Zoë sings."))
    look_up(db, "x")
    for text, line in (("Straße", "1"), ("Where is Bo?", "1"), ("李白", "2"), ("zoe", "3")):
        assert search.find(db, text, whom=search.PLAYERS) == [("event", line)]


def test_small_words_are_no_names(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    tell(db, ("GM", "We wait. It is late."), *[("GM", f"Day {n} goes by.") for n in range(store.STORY_LINES)],
         ("GM", "Something rings: the silver bell!"))
    look_up(db, "x")
    for text in ("We take it.", "Is it here?", "In we go!", "à"):
        assert not search.find(db, text, whom=search.PLAYERS)
    assert look_up(db, "We take it.").hits["gm"] == search.find(db, "Something rings: the silver bell!", whom=search.GM) != []


def test_an_index_of_another_version_is_made_anew(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    db.execute("DROP TABLE table_search")
    db.execute("CREATE VIRTUAL TABLE table_search USING fts5(title, body, key UNINDEXED, secret UNINDEXED)")
    store.ensure_tables(db)
    assert search.find(db, "Odile", whom=search.GM)


def test_a_thing_that_is_nowhere_says_no_place(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    with db:
        kind = item_db.create_item(db, "Lamp", commit=False)
        world._link(db, world.place_id(db, "", make=True), item_db.create_item_instance(db, kind), 1)
    assert look_up(db, "the lamp").looked_up["gm"]["records"] == [{"thing": "Lamp", "amount": 1}]
    assert not search.find(db, "inventory", whom=search.GM)


def test_the_referee_hears_who_holds_a_thing_now(tmp_path):
    db, _path, ids = campaign(tmp_path)
    with db:
        world.get(db, ids.odile, "silver bell")
    assert {"thing": "silver bell", "with": "Odile", "amount": 1} in look_up(db, "Where are the bells?").looked_up["gm"]["records"]
    bell = store.load_scene(db).by_id(ids.odile).items[0]["id"]
    with db:
        world.hand(db, ids.odile, bell, {"place": "The mill"})
    scene = look_up(db, "Where are the bells?")
    assert {"thing": "silver bell", "lies": "at the mill", "amount": 1} in scene.looked_up["gm"]["records"]
    assert not scene.looked_up["players"]["records"]


def test_words_that_mean_nothing_are_looked_up_by_the_last_story(tmp_path):
    db, _path, ids = campaign(tmp_path)
    with db:
        world.get(db, ids.snikket, "silver bell")
    tell(db, ("GM", "Something rings: the silver bell!"))
    assert look_up(db, "What is it?").looked_up["gm"]["records"][0]["thing"] == "silver bell"


def test_quotes_and_signs_are_only_words(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    for text in ('"', "bell* OR (key:", "NEAR(a b)", "title:bell", "' ; --", ""):
        assert isinstance(search.find(db, text, whom=search.GM), list)


def test_the_index_counts_as_nobodys_edit(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    before = store._fingerprint(db)
    with db:
        db.execute("DELETE FROM table_search")
    assert store._fingerprint(db) == before and not [name for name in before if "search" in name]


def test_a_real_place_edit_is_found(tmp_path):
    db, _path, _ids = campaign(tmp_path)
    gm_actions._new_place(db, "Heron tower", "An owl lives there.")
    look_up(db, "owl")
    assert search.find(db, "owl", whom=search.GM) and not search.find(db, "heron owl", whom=search.PLAYERS)
