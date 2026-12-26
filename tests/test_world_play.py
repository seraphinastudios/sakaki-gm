"""Thousands of made-up turns against the real engine, and a check that finds every built-in fault.

Each game is short, so that a failure is found again quickly. It prints its seed, and
``SEED=17 GAMES=1 python -m pytest tests/test_world_play.py`` plays that game again.
"""
import os
import random
import time
from contextlib import nullcontext

import pytest
from table_campaign import campaign, sees

from sakaki_gm import item_db
from sakaki_gm.object_graph_db import create_object
from sakaki_gm.table import companions, engine, judge, prompts, rules, store, world
from sakaki_gm.table.teller import Answer, NoAnswer

SEED = int(os.environ.get("SEED") or random.randrange(10**6))
GAMES, TURNS = int(os.environ.get("GAMES") or 15), 100
PLACES = ("The inn", "The mill", "the inn entrance", "Marsh", "The mill's cellar")


class Told:
    """Tells the same story each time. The notes let somebody go now and then."""

    def __init__(self, rng):
        self.rng = rng

    def cancel(self):
        pass

    def ask_json(self, _messages, schema, read, **_options):
        if "event" not in schema["properties"]:
            raise NoAnswer("nothing to plan")
        return Answer(read({"event": "", "left": ["Odile"] if self.rng.random() < 0.3 else []}), "fake", "here")

    def tell(self, _messages, on_text=lambda _text: None, _on_withdrawn=None, **_options):
        story = "Odile leaves the inn." if self.rng.random() < 0.3 else "The moment passes."
        on_text(story)
        return Answer(story, "fake", "here")


class NoCopies:
    """Most turns need no copy of the file."""

    def __getattr__(self, _name):
        return lambda *_args: {} if _name == "fingerprint" else [] if _name == "edited_meanwhile" else False


def table(tmp_path, seed):
    db, path, ids = campaign(tmp_path)
    db.execute("PRAGMA synchronous=OFF")
    db.execute("PRAGMA journal_mode=MEMORY")
    for name in PLACES[:2]:
        create_object(db, name, name, "location")
    store.set_present(db, ids.odile)
    store.set_home(db, ids.snikket, "The mill", hidden=True)
    with db:
        for who, name, many in ((ids.tess, "Gold pieces", 50), (ids.bram, "Arrows", 20), (ids.odile, "Loaf", 5)):
            kind = item_db.create_item(db, name, commit=False)
            thing = item_db.create_item_instance(db, kind)
            world._link(db, item_db.get_character_inventory_container(db, who), thing, many)
        world.get(db, ids.odile, "silver bell")
    # What the desk allows, too: things with a name of their own, a catalog that says something
    # else by now, two places with one name, and a party that is nowhere yet.
    arrows = next(i for i in store.load_scene(db).by_id(ids.bram).items if i["name"] == "Arrows")
    item_db.update_item_instance(db, arrows["id"], name="Elven arrows")
    with db:
        db.execute("UPDATE objects SET name='Honey loaf' WHERE name='Loaf' AND object_type='item'")
    lamp = item_db.create_item(db, "Lamp", commit=False)
    twin = create_object(db, "twin", "the  mill", "location")
    with db:
        world._link(db, twin, item_db.create_item_instance(db, lamp), 3)
        if seed % 3 == 0:
            db.execute("UPDATE world SET value='' WHERE key='location'")
    rng = random.Random(seed)
    game = engine.TurnEngine(db, path, Told(rng), rng=rng)
    game.real, game.snapshots = game.snapshots, NoCopies()
    return game, db, ids, rng


def any_verdict(scene, actor, rng) -> dict:
    """What a referee might make of an action, sensible or not."""
    found = prompts.no_verdict("made up")
    party, others = [p for p in scene.people if p.party], [p for p in scene.people if not p.party]
    seen = [p for p in others if p.visible]
    whether = {"when": "always", "check": None}
    kind = rng.choice(("item", "item", "item", "get", "get", "move", "move", "party", "appears", "fight", "along", "nothing"))
    if kind == "item":
        owner, to = rng.choice([*party, *seen]), rng.choice([*party, *seen, None])
        if owner.items and to is not owner:
            thing = rng.choice(owner.items)
            many = thing.get("quantity") or 1
            found["item"] = {**whether, "change": rng.choice(("gives", "takes")) if to else "gives", "name": thing["name"],
                             "who": owner.name, "id": thing["id"], "to": to and to.name,
                             "amount": rng.randint(1, many + 1), "had": many}
    elif kind == "get":
        name = rng.choice(("silver bell", "Honey loaf", "Lamp", "Dagger", "old boot", "GOLD PIECES"))
        found["item"] = {**whether, "change": "gets", "name": name, "who": actor.name, "id": None, "to": None}
    elif kind == "party" and (seen or party):
        person = rng.choice([p for p in [*seen, *party] if p.companion or not p.party] or [None])
        if person:
            found["party_change"] = {**whether, "person": person.name, "why_not": "",
                                     "change": "leaves" if person.companion else "joins"}
    elif kind == "appears" and others:
        found["appears"] = [{**whether, "character": rng.choice(others).name}]
    elif kind == "fight" and seen:
        found["checks"] = [{
            "id": "c1", "character": actor.name, "kind": "attack", "skill": None, "ability": None, "difficulty": None,
            "weapon": next(iter(actor.weapons), prompts.UNARMED), "target": rng.choice(seen).name, "edge": 0, "inflicts": "none"}]
    elif kind == "along" and seen:
        some = [p.id for p in seen if rng.random() < 0.5]
        found["along"] = {"takes": some, "leaves": [p.id for p in seen if p.id not in some]}
    if kind == "move" or rng.random() < 0.15:
        found["move"] = {**whether, "place": rng.choice(PLACES)}
    return found


def refresh(db, scene, rng) -> None:
    """Like a Game Master between two turns: everybody is up again, and somebody may be moved."""
    with db:
        store.no_fight(db)
        for person in scene.people:
            if person.down or person.hp != person.hp_max:
                store.put_hit_points(db, person.id, person.hp_max or 9, None)
                store.put_state(db, person.id, {"surrendered": True} if not person.party and rng.random() < 0.3 else {})
    other = rng.choice([p for p in scene.people if not p.party] or [None])
    if other and rng.random() < 0.5:
        rng.choice((lambda: store.set_present(db, other.id, visible=rng.random() < 0.7),
                    lambda: store.set_home(db, other.id, rng.choice(("", *PLACES)), hidden=rng.random() < 0.5),
                    lambda: store.set_absent(db, other.id)))()


def everything(db) -> dict[str, int]:
    """How many there are of each thing, whoever holds it. Counted apart from ``world.look``."""
    return {row[0]: row[1] for row in db.execute(
        "SELECT lower(coalesce(json_extract(o.properties, '$.name'), k.name, o.name)), sum(coalesce(json_extract(l.properties, '$.quantity'), 1)) FROM object_links l "
        "JOIN objects o ON o.object_id = l.to_object_id "
        "LEFT JOIN object_links i ON i.relation='instance_of' AND i.from_object_id = o.object_id "
        "LEFT JOIN objects k ON k.object_id = i.to_object_id "
        "WHERE l.relation='contains' AND o.object_type='item_instance' GROUP BY 1")}


@pytest.mark.parametrize("seed", range(SEED, SEED + GAMES))
def test_random_turns_keep_the_list(tmp_path, monkeypatch, seed):
    print(f"SEED={seed}")
    game, db, _ids, rng = table(tmp_path, seed)
    monkeypatch.setattr(game, "_verdict", lambda scene, actor, _mine, _action: any_verdict(scene, actor, rng))
    last, began, played = [], time.monotonic(), 0
    for number in range(TURNS):
        scene = store.load_scene(db)
        if rng.random() < 0.3 or scene.fight or any(p.party and p.down for p in scene.people):
            refresh(db, scene, rng)
            scene = store.load_scene(db)
        actor = rng.choice([p for p in scene.people if p.party and p.player])
        whole, before = number % 50 == 49, everything(db)
        if whole:  # through the file, and back again
            game.snapshots = game.real
        try:
            turn = game.take_turn(actor.id, {actor.id}, "I do something.")
        except rules.TurnRefused as exc:
            assert str(exc) != engine.MISTAKE, last[-5:]
            continue
        finally:
            game.snapshots = game.real if whole else NoCopies()
        last.append(turn.outcome)
        played += 1
        now, item = everything(db), turn.outcome.get("item") or {}
        gained = {name: now.get(name, 0) - before.get(name, 0) for name in before.keys() | now.keys()}
        assert {name: many for name, many in gained.items() if many} in (
            [{}, {item["name"].lower(): 1}] if item.get("change") == "gets" else [{}]), last[-5:]
        if whole:
            game.undo()
            assert everything(db) == before
            game.snapshots = NoCopies()
    print(f"{played} turns in {time.monotonic() - began:.1f} s")
    db.close()
    assert played > TURNS / 2


# --- the check itself ---------------------------------------------------------------------


def _bag(db, person_id):
    return item_db.get_character_inventory_container(db, person_id)


def _thing(db, person_id):
    return db.execute("SELECT * FROM object_links WHERE relation='contains' AND from_object_id=?", (_bag(db, person_id),)).fetchone()


FAULTS = {
    "a thing vanishes": lambda db, ids: db.execute("DELETE FROM object_links WHERE id=?", (_thing(db, ids.tess)["id"],)),
    "a thing doubles": lambda db, ids: world.get(db, ids.tess, "Dagger"),
    "a thing has two holders": lambda db, ids: world._link(db, _bag(db, ids.bram), _thing(db, ids.tess)["to_object_id"], 1),
    "a thing changes hands": lambda db, ids: world.hand(db, ids.tess, _thing(db, ids.tess)["to_object_id"], {"person": ids.bram}),
    "a stack grows": lambda db, ids: db.execute(
        "UPDATE object_links SET properties=json_set(properties, '$.quantity', 7) WHERE id=?", (_thing(db, ids.tess)["id"],)),
    "somebody is elsewhere": lambda db, ids: world.put(db, ids.odile, world.place_id(db, "The mill", make=True)),
    "somebody hidden is seen": lambda db, ids: store.put_on_scene(db, ids.snikket, True),
    "somebody is nowhere": lambda db, ids: world.put(db, ids.odile, None),
    "the party is elsewhere": lambda db, ids: world.go(db, "The mill"),
    "hit points change": lambda db, ids: store.put_hit_points(db, ids.bram, 3, None),
    "somebody joins": lambda db, ids: companions.recruit(db, store.load_scene(db).by_id(ids.odile)),
}


@pytest.mark.parametrize("fault", FAULTS)
def test_the_check_finds_every_fault(tmp_path, fault):
    db, _path, ids = campaign(tmp_path)
    store.set_present(db, ids.snikket, visible=False)
    before = world.look(db, store.load_scene(db).people)
    world.check(before, world.look(db, store.load_scene(db).people), [])
    with db:
        FAULTS[fault](db, ids)
    with pytest.raises(world.Broken):
        world.check(before, world.look(db, store.load_scene(db).people), [])


@pytest.mark.parametrize("late", [False, True])
def test_a_turn_that_breaks_the_list_is_not_saved(tmp_path, monkeypatch, late):
    """``late``: the list only breaks when the story is told already."""
    game, db, ids, rng = table(tmp_path, 1)
    seen = []
    game.emit = lambda kind, data: seen.append(kind)
    bell = next(i for i in store.load_scene(db).by_id(ids.odile).items if i["name"] == "silver bell")
    found = {**prompts.no_verdict(""), "item": {
        "when": "always", "check": None, "change": "takes", "name": "silver bell", "who": "Odile", "id": bell["id"], "to": "Tess"}}
    monkeypatch.setattr(game, "_verdict", lambda *_args: found)
    real, calls = world.hand, []

    def loses(db, who, thing, to, amount=1, _new=None):
        calls.append(1)
        return real(db, who, thing, to, amount) if late and len(calls) == 1 else world.spend(db, who, thing, amount)

    before = world.look(db, store.load_scene(db).people)
    with monkeypatch.context() as patch:
        patch.setattr(world, "hand", loses)
        with pytest.raises(engine.StoryWaiting if late else rules.TurnRefused) as why:
            game.take_turn(ids.tess, {ids.tess}, "I take the bell.")
    assert "broken" in seen and (late or str(why.value) == engine.MISTAKE)
    assert world.look(db, store.load_scene(db).people) == before
    assert bool(game.pending()) is late
    if late:  # and once the fault is gone, the same turn goes on
        game.resume()
        assert "silver bell" in [i["name"] for i in store.load_scene(db).by_id(ids.tess).items]


@pytest.mark.parametrize("matters", [False, True])
def test_a_story_is_told_again_when_the_game_master_changed_what_it_tells_of(tmp_path, monkeypatch, matters):
    game, db, ids, _rng = table(tmp_path, 1)
    bell = next(i for i in store.load_scene(db).by_id(ids.odile).items if i["name"] == "silver bell")
    found = {**prompts.no_verdict(""), "item": {
        "when": "always", "check": None, "change": "takes", "name": "silver bell", "who": "Odile", "id": bell["id"], "to": "Tess"}}
    monkeypatch.setattr(game, "_verdict", lambda *_args: found)
    tell, asked = game.teller.tell, []

    def telling(messages, *args, **options):
        asked.append(str(messages))
        if len(asked) == 1:
            with db:
                if matters:
                    world.spend(db, ids.odile, bell["id"])
                else:
                    store.put_on_scene(db, ids.snikket, False)
        return tell(messages, *args, **options)

    game.teller.tell = telling
    with pytest.raises(engine.StoryWaiting) if matters else nullcontext():
        game.take_turn(ids.tess, {ids.tess}, "I take the bell.")
    assert bool(game.pending()) is matters
    if matters:
        game.resume()
        assert "silver bell" in asked[0] and "silver bell" not in asked[1]
    assert ("silver bell" in [i["name"] for i in store.load_scene(db).by_id(ids.tess).items]) is not matters


@pytest.mark.parametrize("action, refused", [
    ("I throw my dagger at the wall.", True),
    ("I quickly draw my trusty dagger!", True),
    ("I hand Bram my dagger.", True),
    ("I cut the rope with my dagger.", True),
    ("I ask Odile for my dagger.", False),
    ("I grab my dagger and throw it.", False),
    ("I throw my knife at the target.", False),
    ("I drop my dagger belt.", False),
    ("I drop my dagger-belt.", False),
    ("I raise my mug and drink.", False),
    ("I raise my hand to the dagger.", False),
    ("I show my friends the dagger on the wall.", False),
    ("I throw Odile's dagger at the wall.", False),
    ('I say: "I throw my dagger."', False),
])
def test_what_a_hero_gave_away_is_gone(tmp_path, action, refused):
    _game, db, ids, _rng = table(tmp_path, 1)
    scene = store.load_scene(db)
    tess, odile = scene.by_id(ids.tess), scene.by_id(ids.odile)
    dagger = next(item for item in tess.items if item["name"] == "Dagger")

    def answer(given):
        return prompts.uses_what_is_gone(scene, tess, {"Tess"}, action, given)

    assert answer({dagger["id"]}) is None  # it came back
    tess.items.remove(dagger)
    odile.items.append(dagger)
    assert answer(set()) is None  # never theirs, as far as anybody knows
    said = answer({dagger["id"]})
    assert bool(said) == refused
    if said:
        assert str(rules.refusal(said, "Tess")) == "Tess does not have that now."
        tess.items.append({**dagger, "name": "Silver dagger", "id": "another"})
        assert answer({dagger["id"]}) is None


@pytest.mark.parametrize("action, asks", [
    ("I ask Odile what she thinks of this place.", True),
    ("Odile, what do you think?", True),
    ('"Odile, what do you think?"', True),
    ("I whisper to Odile that it is cold.", True),
    ("I ask Bram about Odile.", False),
    ("I ask Bram and Odile what they think.", False),
    ("I look for Odile.", False),
    ("Where is Odile?", False),
])
def test_only_who_is_addressed_and_elsewhere_is_asked_about(tmp_path, action, asks):
    _game, db, ids, _rng = table(tmp_path, 1)

    def asked(**changes):
        scene = store.load_scene(db)
        scene.location = "The inn"
        for key, value in {"visible": False, "here": False, "place": "The far mill", **changes}.items():
            setattr(scene.by_id(ids.odile), key, value)
        found = prompts.addressed_from_afar(scene, action)
        return found.known_as if found else ""

    assert asked() == ("Odile" if asks else "")
    for change in ({"place": "The inn, common room"}, {"place": "The inn entrance"}, {"place": ""},
                   {"here": True}, {"lurks": True}, {"known_as": ""}):  # the last three are not for the players to learn
        assert asked(**change) == ""


@pytest.mark.parametrize("known_as, action, asks", [
    ("Odile the innkeeper", "Odile, wait for me!", True), ("Odile the innkeeper", "Innkeeper, two beers!", False),
    ("the guard", "Guard, let us in!", False), ("Guard", "Guard, let us in!", False),
    ("Innkeeper", "Innkeeper, two beers!", False), ("Old smith", "I ask the smith for nails.", False),
    ("Miller", "I ask the miller for flour.", False), ("Baker", "Baker, two loaves!", False),
    ("Village Elder", "Elder, help us!", False), ("Goblin 2", "Goblin, stop!", False),
    ("Odile", "I think that Odile lies. Odile, come here!", True),
    ("Captain Rook", "I ask Rook for help.", True), ("Captain Rook", "I ask the captain for help.", False)])
def test_a_trade_is_no_name(tmp_path, known_as, action, asks):
    """Any place may have a guard of its own, and to refuse wrongly is worse than to miss one."""
    _game, db, ids, _rng = table(tmp_path, 1)
    scene = store.load_scene(db)
    scene.location = "The inn"
    odile = scene.by_id(ids.odile)
    odile.visible, odile.here, odile.place, odile.known_as = False, False, "The far mill", known_as
    odile.public = ""
    assert bool(prompts.addressed_from_afar(scene, action)) is asks


@pytest.mark.parametrize("how, refused", [
    ({"verb": "ask", "how": "now"}, True), ({"verb": "ask", "how": "later"}, False),
    ({"verb": "ask", "how": "somebody else here"}, False), ({"how": "perhaps"}, False), ("now", False), (None, False)])
def test_whoever_is_elsewhere_is_not_spoken_to(tmp_path, how, refused):
    game, db, ids, _rng = table(tmp_path, 1)
    asked = []

    class Short:
        def aside(self, *_args):
            return self

        def cancel(self):
            pass

        def ask_json(self, messages, schema, read, **_options):
            asked.append((messages, schema))
            if how is None:
                raise NoAnswer("nobody there")
            try:
                return Answer(read(how), "fake", "here")
            except prompts.InvalidAnswer as exc:
                raise NoAnswer(str(exc)) from exc

    game.teller = Short()
    scene = store.load_scene(db)
    odile, tess = scene.by_id(ids.odile), scene.by_id(ids.tess)
    odile.known_as = "Odile the innkeeper"
    assert game._as_if_here(tess, odile, "Odile, wait for me!") is refused
    messages, schema = asked[0]
    assert "Odile the innkeeper is at another place" in messages[0]["content"] and "WHO" not in messages[0]["content"]
    assert messages[1]["content"] == "Odile, wait for me!", "nothing but the player's words"
    assert list(schema["properties"]) == ["verb", "how"], "it looks at the words before it decides"


def test_a_story_that_shows_somebody_who_is_elsewhere_goes_to_the_editor(tmp_path):
    _game, db, ids, _rng = table(tmp_path, 1)
    scene = store.load_scene(db)
    scene.location = "The inn"
    odile = scene.by_id(ids.odile)
    odile.visible, odile.here, odile.place, odile.known_as = False, False, "The far mill", "Odile"
    outcome = {"move_to": "", "appears": [], "rolls": [], "facts": []}
    told = ["Rain falls. ", "Tess tucks the letter into Odile's hand. ", "“Odile will wait,” says Bram."]
    found = judge._elsewhere(told, scene, outcome)
    assert list(found) == [2] and "not there but at another place" in found[2][0], "what is said aloud is fine"
    assert not judge._elsewhere(told, scene, {**outcome, "appears": ["Odile"]})
    assert not judge._elsewhere(told, scene, {**outcome, "move_to": "The far mill"}), "the party goes to her"
    odile.lurks = True
    assert not judge._elsewhere(told, scene, outcome), "where she hides is not for the players to learn"
    odile.lurks = False
    tess = scene.by_id(ids.tess)
    full = {**outcome, "ids": {}, "along": []}
    named = prompts._public_scene(scene, tess, full, None, "I think of Odile.")
    assert named["not_here"] == ["Odile"]
    assert "not_here" not in prompts._public_scene(scene, tess, full, None, "I sit down.")
    comes = {**full, "appears": ["Odile"], "ids": {"Odile": odile.id}}
    assert "not_here" not in prompts._public_scene(scene, tess, comes, None, "I whistle for Odile."), "she comes in"
    speech = ["“I saw Odile. ", "She went. ", "Odile is at the mill now,” says Bram. ", "Odile nods."]
    assert list(judge._elsewhere(speech, scene, outcome)) == [4], "speech goes on over several sentences"
    assert list(judge._elsewhere(["“I am cold.\n\n", "Odile nods."], scene, outcome)) == [2], "a mark was forgotten"
    assert len(judge._elsewhere(["Odile nods. "] * 9, scene, outcome)) == judge.MAX_SLIPS


@pytest.mark.parametrize("known_as, text, named", [
    ("Man with the scar", "Rain falls with a hiss, and a man laughs.", False),
    ("Man with the scar", "The man with the scar nods.", False),
    ("Man with the scar", "The man nods. Rain falls with a hiss on a scar in the rock.", False),
    ("Odile the innkeeper", "Tess gives it to Odile's hand.", True), ("Brother Will", "She will nod.", False),
    ("Captain Odile", "Odile nods.", True), ("Bo", "Bo nods.", True),
    ("Odile Marsh", "Odile nods.", True), ("Goblin", "The goblin grins.", False)])
def test_who_a_text_means(tmp_path, known_as, text, named):
    _game, db, ids, _rng = table(tmp_path, 1)
    scene = store.load_scene(db)
    scene.location = "The inn"
    odile, snikket = scene.by_id(ids.odile), scene.by_id(ids.snikket)
    odile.visible, odile.here, odile.place, odile.known_as = False, False, "The far mill", known_as
    snikket.visible, snikket.here, snikket.name = True, True, "Goblin"
    found = prompts.absent(scene, {"move_to": "", "appears": []}, text)
    assert bool(found) == named, "a goblin who stands here is meant, and not the one from the mill"


def test_a_refused_turn_leaves_nothing_behind(tmp_path):
    game, db, ids, _rng = table(tmp_path, 1)
    scene = store.load_scene(db)
    dagger = next(item["id"] for item in scene.by_id(ids.tess).items if item["name"] == "Dagger")
    game._verdict = lambda *_args: {**prompts.no_verdict(""), "item": {
        "change": "gives", "when": "always", "check": None, "name": "Dagger", "who": "Tess", "id": dagger, "to": "Odile"}}
    game.take_turn(ids.tess, {ids.tess}, "I give Odile my dagger.")
    assert store.given_away(db, ids.tess) == {dagger} and not store.given_away(db, ids.bram)
    asked, before = [], list(db.iterdump())
    game._verdict = lambda *_args: asked.append(1)
    with pytest.raises(rules.TurnRefused, match="Tess does not have that now."):
        game.take_turn(ids.tess, {ids.tess}, "I throw my dagger at the wall.")
    assert not asked and list(db.iterdump()) == before
