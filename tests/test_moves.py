"""The fixed moves: the worked examples of docs/world-list.md with scripted answers, and thousands
of made-up actions that the check of the list has to follow."""
import os
import random
import time
from collections import Counter

import pytest
from table_campaign import Dice, campaign
from test_world_play import NoCopies, Told, everything, refresh

from sakaki_gm import item_db
from sakaki_gm.object_graph_db import create_object, create_object_link
from sakaki_gm.table import combat, engine, moves, prompts, rules, store, world

SEED = int(os.environ.get("SEED") or random.randrange(10**6))
GAMES, TURNS = int(os.environ.get("GAMES") or 10), 100


@pytest.fixture
def inn(tmp_path):
    db, path, ids = campaign(tmp_path)
    db.execute("PRAGMA synchronous=OFF")
    furnish(db, ids)
    yield db, path, ids
    db.close()


def furnish(db, ids) -> None:
    for name in ("The inn", "The cellar", "Marsh"):
        create_object(db, name, name, "location")
    create_object_link(db, "route", "The inn", "The cellar", {})
    create_object_link(db, "route", "The inn", "Marsh", {})
    here = {"place": "The inn"}
    with db:
        ids.door = world.add_door(db, "The inn", "The cellar", "cellar door", "locked")
        ids.table = world.add(db, here, "oak table", owner=ids.odile)
        ids.bell = world.add(db, here, "silver bell", sort="treasure", hidden=True, spot="Behind the barrel.")
        ids.nails = world.add(db, {"person": ids.bram}, "nails", count=6)
        ids.rope = world.add(db, {"person": ids.tess}, "rope", count=3)
        ids.potion = world.add(db, {"person": ids.tess}, "potion of healing", sort="potion", count=2)
        ids.key = world.add(db, {"person": ids.odile}, "cellar key", sort="key", hidden=True, opens=ids.door)
        ids.chest = world.add(db, here, "sea chest")
        db.execute("UPDATE objects SET properties=json_set(properties, '$.state', 'open') WHERE object_id=?", (ids.chest,))
        ids.coins = world.add(db, {"id": ids.chest}, "coins", sort="money", count=20, owner=ids.odile)
        torch = item_db.create_item(db, "Torch", commit=False)
        ids.torches = [item_db.create_item_instance(db, torch) for _ in range(3)]
        for holder, thing, many in ((item_db.get_character_inventory_container(db, ids.tess), 0, 1), ("The inn", 1, 4),
                                    ("The inn", 2, 2)):
            world._link(db, holder, ids.torches[thing], many)
        world.own(db, ids.torches[2], ids.odile)
        ids.crates = world.add(db, here, "crate", count=2)
        world.add(db, {"id": ids.chest}, "golden crown", sort="treasure", hidden=True)
        ids.safe = world.add(db, here, "wall safe", hidden=True)
        for box in (ids.crates, ids.safe):
            db.execute("UPDATE objects SET properties=json_set(properties, '$.state', 'closed') WHERE object_id=?", (box,))
        # An entry of the catalog itself in two bags, as the desk can write it.
        for who in (ids.tess, ids.bram):
            world._link(db, item_db.get_character_inventory_container(db, who), torch, 2)
        ids.kind = torch
    store.set_present(db, ids.odile)  # the place was only a name before
    ids.sword = next(i["id"] for i in store.load_scene(db).by_id(ids.bram).items if i["name"] == "Longsword")
    ids.dagger = next(i["id"] for i in store.load_scene(db).by_id(ids.tess).items if i["name"] == "Dagger")


def play(db, who, *wanted, dice=(), save=True):
    """Play it, and bring the campaign to where it leaves it, with the check."""
    scene = store.load_scene(db)
    outcome = moves.play(db, scene, scene.by_id(who), list(wanted), Dice(*dice))
    if save:
        before = world.look(db, scene.people)
        with db:
            assert all(world.change(db, deed) for deed in outcome["deeds"])
            world.check(before, world.look(db, store.load_scene(db).people), outcome["deeds"])
    return outcome


def refused(db, who, *wanted, dice=()) -> str:
    before = world.look(db, store.load_scene(db).people)
    with pytest.raises(rules.TurnRefused) as why:
        play(db, who, *wanted, dice=dice)
    assert world.look(db, store.load_scene(db).people) == before
    return str(why.value)


def has(db, who) -> dict[str, int]:
    return {item["name"]: item["quantity"] for item in store.load_scene(db).by_id(who).items}


def lying(db) -> dict[str, int]:
    return {thing["name"]: thing["count"] for thing in store.load_scene(db).things
            if not thing["hidden"] and thing["name"] not in ("Torch", "crate")}


CHOP = {"move": "break", "pieces": [{"name": "table leg", "count": 4}, {"name": "half of a table top", "count": 2}]}


def test_a_thing_is_handed_over(inn):
    db, _path, ids = inn
    outcome = play(db, ids.tess, {"move": "give", "what": ids.rope, "to": ids.bram, "count": 2})
    assert has(db, ids.tess)["rope"] == 1 and has(db, ids.bram)["rope"] == 2
    assert moves.told(store.load_scene(db), outcome) == ["Tess gives Bram 2 × rope."]
    assert refused(db, ids.tess, {"move": "give", "what": ids.nails, "to": ids.odile}) == "Bram has the nails, not Tess."
    # Only Bram's player decides about it.
    assert "Bram decides" in refused(db, ids.tess, {"move": "take", "what": ids.nails})


def test_the_table_is_chopped_and_its_legs_become_clubs(inn):
    db, _path, ids = inn
    outcome = play(db, ids.bram, {**CHOP, "what": ids.table, "with": ids.sword})  # wood and a blade: no roll
    assert not outcome["rolls"]
    assert lying(db) == {"table leg": 4, "half of a table top": 2, "sea chest": 1}
    assert "broken by Bram, turn 1" in db.execute(
        "SELECT properties FROM objects WHERE object_id=?", (ids.table,)).fetchone()[0]
    now = world.look(db, store.load_scene(db).people)
    legs = next(held for held in now.things if held.name == "table leg")
    assert (legs.owner, legs.sheet["made_from"], legs.powers) == (f"person {ids.odile}", ids.table, {})

    play(db, ids.tess, {"move": "take", "what": legs.thing, "count": 2}, {"move": "make", "what": legs.thing, "like": "club"})
    assert lying(db)["table leg"] == 2 and has(db, ids.tess)["table leg"] == 2
    weapon = store.load_scene(db).by_id(ids.tess).weapons["table leg"]
    assert weapon["damage"] == "1d4 bludgeoning"
    club = next(i["id"] for i in store.load_scene(db).by_id(ids.tess).items if i["name"] == "table leg")

    # Nails through one of them: a roll, one nail, one point of damage, and only once.
    play(db, ids.bram, {"move": "give", "what": ids.nails, "to": ids.tess, "count": 2})
    nails = next(i["id"] for i in store.load_scene(db).by_id(ids.tess).items if i["name"] == "nails")
    drive = {"move": "make", "what": club, "with": nails}
    play(db, ids.tess, drive, dice=(2,))
    assert has(db, ids.tess)["nails"] == 1
    play(db, ids.tess, drive, dice=(19,))
    better = [i for i in store.load_scene(db).by_id(ids.tess).items if i["properties"].get("better")]
    assert [(i["quantity"], i["properties"]["weapon"]["damage"]) for i in better] == [(1, "1d4+1 bludgeoning")]
    assert "nails" not in has(db, ids.tess)
    assert "any better" in refused(db, ids.tess, {"move": "make", "what": better[0]["id"], "with": ids.rope})
    # And a blow with just this one.
    store.set_present(db, ids.snikket)
    outcome = play(db, ids.tess, {"move": "strike", "what": ids.snikket, "with": better[0]["id"]}, dice=(19, 2, *[1] * 20), save=False)
    assert outcome["rolls"][0]["weapon"] == "table leg" and outcome["rolls"][0]["damage"] == 3


def test_a_blow_at_a_thing_breaks_it_and_bare_hands_need_a_roll(inn):
    db, _path, ids = inn
    assert not play(db, ids.tess, {"move": "strike", "what": ids.table}, dice=(3,))["deeds"]
    play(db, ids.tess, {"move": "strike", "what": ids.table}, dice=(19,))
    assert lying(db) == {"pieces of the oak table": 1, "sea chest": 1}


@pytest.mark.parametrize("answer, left", [
    (None, 1), ("legs", 1), ([{"name": "", "count": 2}, {"name": "leg", "count": 0}, {"name": "top", "count": "2"}], 1),
    ([{"name": f"splinter {n}", "count": 99} for n in range(9)], 4),
])
def test_pieces_are_few_and_plain(inn, answer, left):
    db, _path, ids = inn
    outcome = play(db, ids.bram, {"move": "break", "what": ids.table, "with": ids.sword, "pieces": answer})
    pieces = outcome["deeds"][0]["pieces"]
    assert len(pieces) == left and all(piece["count"] <= moves.OF_ONE for piece in pieces)


def test_a_piece_with_a_great_name_can_do_nothing(inn):
    db, _path, ids = inn
    play(db, ids.bram, {"move": "break", "what": ids.table, "with": ids.sword, "pieces": [
        {"name": "potion of healing", "count": 1}, {"name": "cellar key", "count": 1}, {"name": "longsword", "count": 1}]})
    made = {t["name"]: t["id"] for t in store.load_scene(db).things}
    outcome = play(db, ids.bram, {"move": "take", "what": made["potion of healing"]}, {"move": "use", "what": made["potion of healing"]})
    assert not outcome["rolls"] and "potion of healing" in has(db, ids.bram)
    play(db, ids.bram, {"move": "take", "what": made["cellar key"]}, {"move": "take", "what": made["longsword"]})
    assert "locked" in refused(db, ids.bram, {"move": "open", "what": ids.door})
    scene = store.load_scene(db)
    assert [w["damage"] for w in scene.by_id(ids.bram).weapons.values()] == ["1d8 slashing"]


def test_an_invented_key_opens_nothing_and_the_real_one_does(inn):
    db, _path, ids = inn
    said = refused(db, ids.bram, {"move": "claim"}, {"move": "open", "what": ids.door}, {"move": "unclear"})
    assert said.startswith("The cellar door is locked, and Bram has no key for it.")
    assert refused(db, ids.bram, {"move": "go", "to": "the cellar"}) == "The cellar door is locked."
    assert "not for you" in refused(db, ids.bram, {"move": "claim"})
    # Odile hands over the real one, when a roll wins him.
    play(db, ids.bram, {"move": "say", "to": ids.odile, "check": {"ability": "cha", "difficulty": "easy"},
                        "asks": ids.key, "does": [(ids.odile, "hands it over")]}, dice=(15,))
    assert has(db, ids.bram)["cellar key"] == 1
    outcome = play(db, ids.bram, {"move": "open", "what": ids.door}, {"move": "go", "to": "The cellar"})
    assert store.load_scene(db).doors[0]["state"] == "open" and outcome["move_to"] == "The cellar"
    play(db, ids.bram, {"move": "open", "what": ids.door, "how": "lock"})
    assert store.load_scene(db).doors[0]["state"] == "locked"


def test_a_lock_is_picked_or_the_door_is_broken(inn):
    db, _path, ids = inn
    assert not play(db, ids.tess, {"move": "open", "what": ids.door, "with": ids.dagger, "check": {"difficulty": "hard"}}, dice=(4,))["deeds"]
    play(db, ids.tess, {"move": "open", "what": ids.door, "with": ids.dagger, "check": {"difficulty": "hard"}}, dice=(18,))
    assert store.load_scene(db).doors[0]["state"] == "open"
    play(db, ids.tess, {"move": "break", "what": ids.door, "with": ids.dagger, "strength": "fragile"}, dice=(2,))
    assert store.load_scene(db).doors
    play(db, ids.tess, {"move": "break", "what": ids.door, "with": ids.dagger}, dice=(18,))  # a door is no table
    assert store.load_scene(db).doors == [] and lying(db)["pieces of the cellar door"] == 1


def test_what_is_hidden_is_named_to_nobody_until_a_search_finds_it(inn):
    db, _path, ids = inn
    unseen = refused(db, ids.tess, {"move": "take", "what": ids.bell})
    assert unseen == refused(db, ids.tess, {"move": "take", "what": "no such thing"})
    assert unseen == refused(db, ids.tess, {"move": "unclear"}) and "bell" not in unseen
    assert unseen == refused(db, ids.tess, {"move": "take", "what": ids.key})
    look = {"move": "search", "what": ids.table, "finds": ids.bell}
    outcome = play(db, ids.tess, look, {"move": "take", "what": ids.bell}, dice=(3,))
    assert not outcome["deeds"] and "silver bell" not in str(moves.told(store.load_scene(db), outcome))
    # A search that goes on after a miss does not take the miss for a find.
    play(db, ids.tess, look, {"move": "take", "what": ids.bell}, dice=(19,))
    assert "silver bell" in has(db, ids.tess)


def test_whoever_fails_to_find_it_does_not_roll_until_it_works(inn):
    db, _path, ids = inn
    scene = store.load_scene(db)
    scene.searched = {(ids.tess, ids.bell)}
    look = {"move": "search", "what": ids.table, "finds": ids.bell}
    outcome = moves.play(db, scene, scene.by_id(ids.tess), [look], Dice(20))
    assert outcome["rolls"][0]["success"] and not outcome["deeds"]


def test_a_shut_chest_keeps_what_is_in_it_and_a_broken_one_does_not(inn):
    db, _path, ids = inn
    play(db, ids.tess, {"move": "give", "what": ids.rope, "to": ids.chest, "count": 3},
         {"move": "open", "what": ids.chest, "how": "close"})
    assert "seen such a thing" in refused(db, ids.bram, {"move": "take", "what": ids.coins})
    assert "is closed" in refused(db, ids.bram, {"move": "give", "what": ids.nails, "to": ids.chest})
    # Odile minds, because his coins are in it.
    play(db, ids.bram, {"move": "break", "what": ids.chest, "with": ids.sword}, dice=(19,))
    assert lying(db) == {"golden crown": 1, "oak table": 1, "pieces of the sea chest": 1, "coins": 20, "rope": 3}


def test_a_theft_under_the_owners_eyes_needs_a_roll(inn):
    db, _path, ids = inn
    assert not play(db, ids.tess, {"move": "take", "what": ids.coins, "count": 5}, dice=(2,))["deeds"]
    assert play(db, ids.tess, {"move": "take", "what": ids.coins, "count": 5}, dice=(18,))["deeds"]
    assert has(db, ids.tess)["coins"] == 5
    owner = next(h.owner for h in world.look(db, store.load_scene(db).people).things if h.name == "coins" and h.amount == 5)
    assert owner == f"person {ids.odile}"  # to hold is not to own
    play(db, ids.tess, {"move": "take", "what": ids.table})  # a plain thing: he sees it, and that is all


def test_an_enemy_steals_only_with_a_roll(inn):
    db, _path, ids = inn
    store.set_present(db, ids.snikket)
    grabs = {"move": "take", "what": ids.sword}
    assert not play(db, ids.snikket, grabs, dice=(2, *[1] * 9))["deeds"]
    play(db, ids.snikket, grabs, dice=(19, *[1] * 9))
    assert "Longsword" in has(db, ids.snikket)


def test_a_potion_that_changed_hands_is_drunk_once(inn):
    db, _path, ids = inn
    with db:
        store.put_hit_points(db, ids.bram, 5, None)
    outcome = play(db, ids.tess, {"move": "use", "what": ids.potion, "to": ids.bram}, dice=(3, 3))
    assert outcome["rolls"][0]["amount"] == 8 and has(db, ids.tess)["potion of healing"] == 1


def test_one_deed_in_a_fight(inn):
    db, _path, ids = inn
    store.set_present(db, ids.snikket)
    blow = {"move": "strike", "what": ids.snikket, "with": ids.dagger}
    outcome = play(db, ids.tess, {"move": "say", "to": ids.snikket}, blow, {"move": "take", "what": ids.table}, dice=(2, *[1] * 9), save=False)
    assert not outcome["deeds"] and any("no time" in roll["label"] for roll in outcome["rolls"])


def test_who_is_held_becomes_a_captive_and_goes_along(inn):
    db, _path, ids = inn
    tie = {"move": "tie", "what": ids.odile}
    outcome = play(db, ids.bram, {"move": "grab", "what": ids.odile}, tie, dice=(19, *[10] * 9), save=False)
    assert outcome["rolls"][0]["success"] and "no time" in outcome["rolls"][1]["label"]  # he struggles
    assert "on their feet" in refused(db, ids.bram, {"move": "tie", "what": ids.odile})
    assert "Nobody holds" in refused(db, ids.bram, {"move": "let go", "what": ids.odile})
    for state in ({"conditions": [{"name": "grappled", "by": ids.bram, "dc": 15}]}, {"surrendered": True}):
        with db:
            store.put_state(db, ids.odile, state)
        assert play(db, ids.bram, tie, dice=[10] * 9, save=False)["along"] == ["Odile"]
    with db:
        store.put_state(db, ids.odile, {"surrendered": True, "along": True})
    assert play(db, ids.bram, {"move": "let go", "what": ids.odile}, dice=[10] * 9, save=False)["let_go"] == ["Odile"]


@pytest.mark.parametrize("does, key", [("leaves", "leaves"), ("comes along", "party_change")])
def test_what_others_do_in_answer(inn, does, key):
    db, path, ids = inn
    game = engine.TurnEngine(db, path, Told(random.Random(1)), rng=random.Random(1))
    game._verdict = lambda *_args: {**prompts.no_verdict(""), "moves": [
        {"move": "say", "to": ids.odile, "does": [(ids.odile, does), (ids.tess, "leaves")]}]}
    turn = game.take_turn(ids.tess, {ids.tess}, "I talk to Odile.")
    assert turn.outcome[key]
    odile = store.load_scene(db).by_id(ids.odile)
    assert odile.party if does == "comes along" else not odile.visible


def test_a_deed_that_the_game_master_undid_is_not_told(inn):
    db, _path, ids = inn
    outcome = play(db, ids.tess, {"move": "give", "what": ids.rope, "to": ids.bram}, {"move": "take", "what": ids.table}, save=False)
    with db:
        world.spend(db, ids.tess, ids.rope, 3)
    assert [deed["do"] for deed in moves.still(db, outcome["deeds"])] == ["pick up"]


def test_what_is_picked_up_and_given_away_is_so_on_the_list(inn):
    db, _path, ids = inn
    with db:
        hook = world.add(db, {"place": "The inn"}, "iron hook")
    play(db, ids.tess, {"move": "take", "what": hook})
    assert "iron hook" not in lying(db)
    play(db, ids.tess, {"move": "give", "what": hook, "to": ids.odile})
    assert "iron hook" in has(db, ids.odile) and "iron hook" not in has(db, ids.tess)


# --- what the first review found -------------------------------------------------------------


def shut(db, thing, state="locked"):
    with db:
        world.set_state(db, thing, state)


def test_no_search_and_no_key_reaches_into_what_is_shut(inn):
    db, _path, ids = inn
    shut(db, ids.chest)
    assert "is locked" in refused(db, ids.tess, {"move": "search", "what": ids.chest})
    crown = next(h.thing for h in world.look(db, store.load_scene(db).people).things if h.name == "golden crown")
    assert not play(db, ids.tess, {"move": "search", "what": ids.table, "finds": crown}, dice=(20,))["deeds"]
    assert refused(db, ids.tess, {"move": "search", "what": ids.safe}) == refused(db, ids.tess, {"move": "search", "what": "nothing"})
    assert refused(db, ids.tess, {"move": "give", "what": ids.rope, "to": ids.safe}) == refused(
        db, ids.tess, {"move": "give", "what": ids.rope, "to": "nothing"})
    # Somebody carries the chest away. It is still locked, and Odile minds: his coins are in it.
    assert not play(db, ids.tess, {"move": "take", "what": ids.chest}, dice=(2,))["deeds"]
    play(db, ids.tess, {"move": "take", "what": ids.chest}, dice=(19,))
    assert "seen such a thing" in refused(db, ids.tess, {"move": "give", "what": ids.coins, "to": ids.bram})
    with db:
        world.place_thing(db, ids.key, {"id": ids.chest}, 1, False)
    assert "no key" in refused(db, ids.tess, {"move": "open", "what": ids.door})


def test_what_was_laid_on_a_stack_can_go_on_at_once(inn):
    db, _path, ids = inn
    take = {"move": "take", "what": ids.torches[1], "count": 1}
    play(db, ids.tess, take, {"move": "give", "what": ids.torches[1], "to": ids.odile, "count": 2})
    assert has(db, ids.odile)["Torch"] == 2


def test_a_stack_does_not_forget_whose_it_is(inn):
    db, _path, ids = inn
    play(db, ids.tess, {"move": "take", "what": ids.torches[2], "count": 2})
    now = world.look(db, store.load_scene(db).people)
    assert sorted((h.owner, h.amount) for h in now.things if h.name == "Torch" and h.holder == f"person {ids.tess}" and not h.shared) == [
        ("", 1), (f"person {ids.odile}", 2)]


def test_one_of_two_crates_stays_shut(inn):
    db, _path, ids = inn
    play(db, ids.tess, {"move": "take", "what": ids.crates, "count": 1}, {"move": "open", "what": ids.crates})
    states = [world.look(db, []).states[h.thing] for h in world.look(db, []).things if h.name == "crate"]
    assert sorted(states) == ["closed", "open"]


def test_some_for_bram_and_some_for_odile(inn):
    db, _path, ids = inn
    give = {"move": "give", "what": ids.rope, "count": 1}
    play(db, ids.tess, {**give, "to": ids.bram}, {**give, "to": ids.odile})
    assert [has(db, who)["rope"] for who in (ids.tess, ids.bram, ids.odile)] == [1, 1, 1]


def test_the_next_move_means_what_the_hero_has_now(inn):
    db, _path, ids = inn
    give = {"move": "give", "what": ids.rope, "count": 1}
    play(db, ids.tess, give, {**give, "to": ids.chest}, {**give, "to": ids.bram})
    assert has(db, ids.bram)["rope"] == 1 and "rope" not in has(db, ids.tess)
    with db:
        pennies = world.add(db, {"person": ids.odile}, "pennies", count=20)
    play(db, ids.tess, {"move": "say", "to": ids.odile, "asks": pennies, "asks_for": 5, "does": [(ids.odile, "hands it over")]},
         {"move": "give", "what": pennies, "to": ids.bram, "count": 5})
    assert has(db, ids.bram)["pennies"] == 5 and has(db, ids.odile)["pennies"] == 15


def test_whoever_is_struck_does_not_walk_away(inn):
    db, _path, ids = inn
    leaves = {"move": "say", "to": ids.odile, "does": [(ids.odile, "leaves")]}
    assert play(db, ids.tess, leaves, dice=(), save=False)["leaves"] == [ids.odile]
    for die in (2, 20):  # missed, and struck down
        assert play(db, ids.tess, leaves, {"move": "strike", "what": ids.odile, "with": ids.dagger}, dice=(die, *[4] * 9),
                    save=False)["leaves"] == []


@pytest.mark.parametrize("check", ["hard", ["x"], {"difficulty": 3}, 7])
def test_a_check_that_cannot_be_read_is_still_a_roll(inn, check):
    db, _path, ids = inn
    for move in ({"move": "say", "to": ids.odile}, {"move": "try"}):
        assert len(play(db, ids.tess, {**move, "check": check}, dice=(3,))["rolls"]) == 1


def test_two_shut_boxes_are_two_boxes(inn):
    db, _path, ids = inn
    with db:
        box = item_db.create_item(db, "Small box", properties={"state": "closed"}, commit=False)
        first, second = (item_db.create_item_instance(db, box) for _ in range(2))
        world._link(db, item_db.get_character_inventory_container(db, ids.tess), first, 1)
        world._link(db, "The inn", second, 1)
    play(db, ids.tess, {"move": "take", "what": second}, {"move": "open", "what": second})
    now = world.look(db, [])
    assert (now.states[first], now.states[second]) == ("closed", "open")


def test_a_club_is_not_made_of_what_somebody_else_has_by_now(inn):
    db, _path, ids = inn
    outcome = play(db, ids.tess, {"move": "make", "what": ids.rope, "like": "club"}, save=False)
    with db:
        world.place_thing(db, ids.rope, {"person": ids.bram}, 3, False)
    assert moves.still(db, outcome["deeds"]) == []


def test_what_two_heroes_have_of_one_kind_is_each_ones_own(inn):
    db, _path, ids = inn
    for who in (ids.bram, ids.tess):
        play(db, who, {"move": "make", "what": ids.kind, "like": "club", "count": 1})
        play(db, who, {"move": "break", "what": ids.kind, "strength": "fragile"})
    now = world.look(db, store.load_scene(db).people)
    assert not any(held.shared for held in now.things)
    assert Counter(h.holder for h in now.things if h.name == "Torch" and h.powers) == {f"person {w}": 1 for w in (ids.tess, ids.bram)}


def test_one_hostile_deed_begins_the_fight(inn):
    db, _path, ids = inn
    store.set_present(db, ids.snikket)
    scene = store.load_scene(db)
    tess = scene.by_id(ids.tess)
    tess.spells = {"Fire Bolt": 0}
    bolt = {"move": "cast", "spell": "Fire Bolt", "what": ids.snikket, "does": [(ids.snikket, "leaves"), (ids.snikket, "strikes back")]}
    outcome = moves.play(db, scene, tess, [bolt, bolt, bolt], Dice(2, *[1] * 9))
    assert [roll["kind"] for roll in outcome["rolls"]].count("cast") == 1
    assert not outcome["leaves"] and not any(roll["reaction"] for roll in outcome["rolls"])


def test_a_rope_is_no_pick(inn):
    db, _path, ids = inn
    assert "no key" in refused(db, ids.tess, {"move": "open", "what": ids.door, "with": ids.rope})


def test_a_door_without_a_state_can_be_opened(inn):
    db, _path, ids = inn
    with db:
        db.execute("UPDATE objects SET properties='' WHERE object_id=?", (ids.door,))
    play(db, ids.tess, {"move": "open", "what": ids.door})
    assert store.load_scene(db).doors[0]["state"] == "open"


@pytest.mark.parametrize("cut", [1, 5])
def test_so_many_are_so_many(inn, cut):
    db, _path, ids = inn
    outcome = play(db, ids.tess, {"move": "give", "what": ids.rope, "to": ids.bram, "count": 3}, save=False)
    with db:
        world.place_thing(db, ids.rope, {"person": ids.tess}, cut, False)
    assert moves.still(db, outcome["deeds"]) == []


ODD = (None, True, -1, 0, 3, 10**30, 1.5, "", "2", "all", [], [1], [None], ["leg"], {}, {"a": 1}, [[1]], [["leaves"]], "try")


@pytest.mark.parametrize("kind", moves.MOVES)
def test_odd_answers_are_no_crash(inn, kind):
    db, _path, ids = inn
    keys = ("move", "what", "with", "to", "count", "check", "pieces", "like", "strength", "finds", "facts", "does", "asks", "how", "spell")
    fits = {"what": ids.table, "with": ids.rope, "to": ids.odile, "like": "club", "spell": "Fire Bolt"}
    for key in keys:
        for odd in ODD:
            scene = store.load_scene(db)
            try:
                outcome = moves.play(db, scene, scene.by_id(ids.tess), [{"move": kind, **fits, key: odd}], random.Random(1))
                assert not outcome["move_to"].strip().isdigit() or odd == "2"
            except rules.TurnRefused:
                pass


# --- thousands of made-up actions ----------------------------------------------------------


def any_moves(scene, now, actor, rng) -> list[dict]:
    """What the judges might pick: any move, with things and people that fit it or not."""
    things = [held.thing for held in now.things] + list(now.states) + ["no such thing"]
    mine = [held.thing for held in now.things if now.root(held.holder) == f"person {actor.id}"] or things
    people = [person.id for person in scene.people] + [999]
    found = []
    for _ in range(rng.randint(1, 4)):
        move = {"move": rng.choice(moves.MOVES), "count": rng.choice((None, 1, 1, 2, 99))}
        kind = move["move"]
        if kind in ("strike", "grab", "shove", "tie", "let go", "cast"):
            move["what"] = rng.choice(people if kind != "strike" or rng.random() < 0.8 else things)
        elif kind == "search":
            move |= {"what": rng.choice((None, rng.choice(people), rng.choice(things))),
                     "finds": rng.choice((None, rng.choice(people), rng.choice(things)))}
        elif kind == "open":
            move |= {"what": rng.choice(list(now.states) or things), "how": rng.choice(("open", "close", "lock", "unlock"))}
        else:
            move["what"] = rng.choice(mine if kind in ("give", "use", "make") else things)
        if found and isinstance(found[-1].get("what"), str) and rng.random() < 0.5 and isinstance(move["what"], str):
            move["what"] = found[-1]["what"]
        if rng.random() < 0.5:
            move["with"] = rng.choice(mine)
        move["to"] = rng.choice((None, *people, rng.choice(things), "The cellar", "Marsh", "The inn"))
        if rng.random() < 0.3:
            move["check"] = {"skill": rng.choice(("Stealth", "Persuasion", "")), "ability": rng.choice(("str", "cha", "luck")),
                             "difficulty": rng.choice(("easy", "hard", "impossible")), "inflicts": rng.choice(("none", "frightened"))}
        if rng.random() < 0.3:
            move["does"] = [(rng.choice(people), rng.choice(moves.ANSWERS))]
            move["asks"] = rng.choice(things)
        move |= {"like": rng.choice((None, *moves.LIKE)), "spell": rng.choice(("Fire Bolt", "Cure Wounds")),
                 "strength": rng.choice((None, *moves.STRENGTHS)), "finish": rng.random() < 0.2,
                 "pieces": rng.choice((None, [{"name": "splinter", "count": rng.randint(-1, 20)}]))}
        found.append(move)
    return found


def sizes(db) -> int:
    return db.execute("SELECT count(*) FROM objects").fetchone()[0]


@pytest.mark.parametrize("seed", range(SEED, SEED + GAMES))
def test_any_moves_keep_the_list(tmp_path, seed):
    """``SEED=17 GAMES=1`` plays one of them again."""
    print(f"SEED={seed}")
    db, path, ids = campaign(tmp_path)
    db.execute("PRAGMA synchronous=OFF")
    db.execute("PRAGMA journal_mode=MEMORY")
    furnish(db, ids)
    store.set_present(db, ids.snikket)
    with db:
        db.execute("UPDATE characters SET data=json_set(data, '$.class', 'Cleric', '$.spells', 'Fire Bolt, Cure Wounds') "
                   "WHERE id IN (?, ?)", (ids.tess, ids.bram))
    rng, last, played = random.Random(seed), [], 0
    game = engine.TurnEngine(db, path, Told(rng), rng=rng)
    real, game.snapshots = game.snapshots, NoCopies()
    began = time.monotonic()
    for number in range(TURNS):
        scene = store.load_scene(db)
        if rng.random() < 0.15 or any(p.party and p.down for p in scene.people) or (
                scene.fight and not combat.current(scene)):
            refresh(db, scene, rng)
            scene = store.load_scene(db)
        actor = combat.current(scene) or rng.choice([p for p in scene.people if p.party and p.player])
        before = world.look(db, scene.people)
        wanted = any_moves(scene, before, actor, rng)
        last.append((actor.name, wanted))
        game._verdict = lambda *_args, wanted=wanted: {**prompts.no_verdict(""), "moves": wanted}
        whole, counted = number % 50 == 49, everything(db)
        game.snapshots = real if whole else NoCopies()
        try:
            outcome = game.take_turn(actor.id, {actor.id}, "I do something.").outcome
        except rules.TurnRefused as why:
            assert str(why) != engine.MISTAKE, last[-3:]
            assert everything(db) == counted
            continue
        played += 1
        after = world.look(db, store.load_scene(db).people)
        others(before, after, actor, outcome, last)
        if whole:
            game.undo()
            assert everything(db) == counted
    print(f"{played} turns in {time.monotonic() - began:.1f} s")
    db.close()
    assert played > TURNS / 10


def others(before, after, actor, outcome, last) -> None:
    """Rules of the design that the turn's own check leaves to the moves."""
    deeds = outcome["deeds"]
    named = {thing for deed in deeds for thing in (deed.get("thing"), deed.get("new"))} | {
        piece["id"] for deed in deeds for piece in deed.get("pieces", ())}
    known = {held.thing: held for held in before.things}
    for held in after.things:
        if held.thing not in known:  # a new thing: only pieces, and what was split off
            assert held.thing in named, last[-3:]
        elif known[held.thing].hidden and not held.hidden:
            assert held.thing in named or known[held.thing].holder in named, last[-3:]
        if held.sheet.get("made_from") and held.powers:
            assert any(deed["do"] == "make" for deed in deeds) or held.thing in known or any(
                known[deed["thing"]].powers for deed in deeds if deed.get("new") == held.thing), last[-3:]
    mine = [p for p, one in before.people.items() if one.party and p != actor.id]
    for deed in deeds:
        assert deed.get("who") not in mine or deed.get("won"), last[-3:]


FAULTS = {
    "a thing can do more": lambda db, ids: world.make(db, ids.tess, ids.rope, 1, {"weapon": {"damage": "9d9"}}),
    "a hidden thing is seen": lambda db, ids: world._hide(db, ids.bell, False),
    "a thing is hidden": lambda db, ids: world._hide(db, ids.table, True),
    "a door is open": lambda db, ids: world.set_state(db, ids.door, "open"),
    "a thing has another owner": lambda db, ids: world.own(db, ids.table, ids.bram),
    "a thing breaks": lambda db, ids: world.break_up(db, ids.table, "The inn", [], "broken"),
}


@pytest.mark.parametrize("fault", FAULTS)
def test_the_check_finds_these_faults_too(inn, fault):
    db, _path, ids = inn
    before = world.look(db, store.load_scene(db).people)
    with db:
        FAULTS[fault](db, ids)
    with pytest.raises(world.Broken):
        world.check(before, world.look(db, store.load_scene(db).people), [])


@pytest.mark.parametrize("deed, stops", [({}, True), ({"won": True}, False)])
def test_nobody_else_decides_about_a_heros_things(inn, deed, stops):
    db, _path, ids = inn
    before = world.look(db, store.load_scene(db).people)
    what = {"do": "hand", "by": ids.tess, "who": ids.bram, "thing": ids.nails, "to": {"person": ids.tess}, "amount": 6, **deed}
    with db:
        world.change(db, what)
    after = world.look(db, store.load_scene(db).people)
    if stops:
        with pytest.raises(world.Broken, match="Tess decides about what Bram has"):
            world.check(before, after, [what])
    else:
        world.check(before, after, [what])
