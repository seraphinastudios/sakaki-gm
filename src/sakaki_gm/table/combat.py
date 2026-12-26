"""Fights: whose turn it is, and what everybody does whom no player plays.

A fight begins with the first blow between the two sides. Whoever struck it has had
their turn; the others follow by initiative. After a player's action, code plays on
until the next player who can act: enemies and allies attack, the dying make their
death saves, and whoever is stunned loses the turn. So the table never waits for
somebody who cannot act, and one story tells it all.
"""

from __future__ import annotations

import random

from sakaki_gm.checks import ability_modifier, parse_damage_expression
from sakaki_gm.table import companions, rules, store
from sakaki_gm.table.rules import TurnRefused
from sakaki_gm.table.store import Person, Scene

# So that nobody waits for ever while every player is stunned; then somebody asks again.
ROUNDS_AT_ONCE = 3


def current(scene: Scene) -> Person | None:
    """The player's character whose turn it is, or None when none of them can act."""
    if scene.fight is None:
        return None
    tally = rules.Tally(scene.people)
    order = scene.fight["order"]
    start = order.index(scene.fight["now"]) if scene.fight["now"] in order else 0
    for person_id in order[start:] + order[:start]:
        person = scene.by_id(person_id)
        if person is not None and person.party and person.player and not tally.helpless(person):
            return person
    return None


def carry_on(run: rules.Run, actor: Person) -> bool:
    """What follows an action. False when there is no fight."""
    fight = run.scene.fight
    if fight is None:
        opener = _opener(run)
        if opener is None or run.outcome["move_to"] or _over(run):
            return False
        fight = _begin(run, opener)
        last = opener
    elif run.outcome["move_to"]:
        _leave(run, actor)
        return True
    else:
        run.end_turn(actor)
        last = actor
    _go_on(run, fight, last.id)
    return True


def pass_turn(scene: Scene, rng: random.Random, person: Person, plans=None) -> dict:
    """The turn of somebody who cannot act, or whom the GM passed over. A companion
    acts without their player."""
    run = rules.Run(scene, rng, plans)
    if not run.tally.helpless(person):
        if person.companion:
            _act(run, person)
        run.end_turn(person)
        _go_on(run, scene.fight, person.id)
    else:
        _go_on(run, scene.fight, scene.fight["now"])
    return run.outcome


# --- sides ----------------------------------------------------------------------


def _hostile_act(run: rules.Run, entry: dict) -> bool:
    return rules.hostile_act(
        entry["kind"], entry.get("inflicts", ""), run.scene.by_name(entry["target"]))


def _opener(run: rules.Run) -> Person | None:
    """Whoever struck the first blow against the other side."""
    for entry in run.outcome["rolls"]:
        if _hostile_act(run, entry):
            one, other = map(run.scene.by_name, (entry["character"], entry["target"]))
            if one.party != other.party:
                return one
    return None


def _foes(run: rules.Run) -> list[Person]:
    """Enemies who are still up, and only those the players can see."""
    provoked = {
        entry["target"] for entry in run.outcome["rolls"]
        if _hostile_act(run, entry) and run.scene.by_name(entry["character"]).party
    }
    return [
        p for p in run.scene.people
        if not p.party and (p.visible or p.name in run.outcome["appears"])
        and (p.hostile or p.name in provoked)
        and not run.tally.down(p) and not run.tally.surrendered(p)
    ]


def _heroes(run: rules.Run) -> list[Person]:
    return [
        p for p in run.scene.people
        if p.party and not run.tally.down(p) and not run.tally.surrendered(p)
    ]


def _over(run: rules.Run) -> bool:
    """One side is out of it, or no player has anybody left to play."""
    played = [p for p in run.scene.people if p.party and p.player]
    return not _foes(run) or not _heroes(run) or (
        bool(played) and all(map(run.tally.dead, played))
    )


# --- turns ----------------------------------------------------------------------


def _begin(run: rules.Run, opener: Person) -> dict:
    fighters = [p for p in run.scene.people if p.party and not run.tally.dead(p)] + _foes(run)
    totals = {}
    for person in fighters:
        if person is not opener:
            bonus = ability_modifier(person.data.get("dex")) or 0
            totals[person.id] = run.rng.randint(1, 20) + bonus
    # The party goes first when it is even, as listed above.
    order = sorted(totals, key=lambda person_id: -totals[person_id])
    run.add(opener, "initiative", totals={run.scene.by_id(i).name: totals[i] for i in order})
    return {"round": 1, "order": [opener.id, *order], "now": opener.id}


def _go_on(run: rules.Run, fight: dict, last: int) -> None:
    """Play everybody's turn after ``last``, up to the next player who can act."""
    order, turn = list(fight["order"]), fight["round"]
    if last not in order:
        order.append(last)
    # Newcomers act at the end of the round.
    order += [p.id for p in [*_heroes(run), *_foes(run)] if p.id not in order]
    at = order.index(last)
    for _ in range(len(order) * ROUNDS_AT_ONCE):
        if _over(run):
            _end(run)
            return
        at += 1
        if at == len(order):
            at, turn = 0, turn + 1
        person = run.scene.by_id(order[at])
        if person is None or run.tally.dead(person) or (
            not person.party and person not in _foes(run)
        ):
            continue
        if run.tally.dying(person):
            run.death_save(person)
        if run.tally.down(person):
            continue
        run.begin_turn(person)
        if not run.tally.helpless(person):
            if person.player:
                run.outcome["next"] = person.name
                break
            _act(run, person)
        run.end_turn(person)
    if _over(run):
        _end(run)
        return
    run.outcome["fight"] = {
        "round": turn, "order": order, "now": order[at],
        # The pages and a restart know from this whom the table waits for.
        "played": [p.id for p in run.scene.people if p.party and p.player],
    }


def _act(run: rules.Run, person: Person) -> None:
    """What a companion planned, or the hardest weapon against whoever just hurt them or
    else anybody."""
    others = _heroes(run) if not person.party else _foes(run)
    if not others:
        return
    plan = run.plans.get(person.id) or {}
    if companions.follow(run, person, plan, others):
        return
    target = next((p for p in others if p.id == plan.get("target")), None) or next((
        other for entry in reversed(run.outcome["rolls"]) if entry["target"] == person.name
        for other in others if entry["damage"] and other.name == entry["character"]
    ), None)
    if target is None:
        target = others[run.rng.randint(1, len(others)) - 1 if len(others) > 1 else 0]
    weapon = max(person.weapons, key=lambda name: _average(person.weapons[name]),
                 default=rules.UNARMED)
    run.strike(person, target, weapon)


def _average(weapon: dict) -> float:
    parsed = parse_damage_expression(str(weapon.get("damage") or ""))
    return parsed["count"] * (parsed["sides"] + 1) / 2 + parsed["modifier"] if parsed else 0


def _leave(run: rules.Run, actor: Person) -> None:
    """The party runs. Every enemy who can gets one more blow."""
    for foe in _foes(run):
        # Whoever waits at the other place is not here to strike.
        if foe.visible and _heroes(run):
            _act(run, foe)
    if not _heroes(run):
        _stay(run)
    run.end_turn(actor)
    _end(run)


def _stay(run: rules.Run) -> None:
    """Nobody got away, so nobody meets the people of the other place."""
    outcome = run.outcome
    outcome["move_to"] = ""
    outcome["appears"] = [n for n in outcome["appears"] if run.scene.by_name(n).here]
    met = {*outcome["appears"], *(entry[k] for entry in outcome["rolls"] for k in ("character", "target"))}
    met |= {*outcome["along"], *outcome["let_go"], *outcome["not_along"]}
    outcome["ids"] = {name: i for name, i in outcome["ids"].items() if name in met}


def _end(run: rules.Run) -> None:
    calm = [
        {"who": p.id, "do": "provoke"} for p in run.scene.people
        if p.party and run.tally.surrendered(p)
    ]
    run.add(next(p for p in run.scene.people if p.party), "fight over", changes=calm)
    run.outcome["fight"] = None


# --- for the pages --------------------------------------------------------------


def for_state(engine) -> dict:
    """The turn order and what is the matter with people, as every player may see it."""
    scene = store.load_scene(engine.db)
    tally = rules.Tally(scene.people)
    effects = {}
    for person in scene.visible:
        words = tally.effects(person)
        if person.down:
            words.insert(0, "dead" if person.dead else "unconscious" if not person.party
                         else "stable" if person.state.get("stable") else "dying")
        if words:
            effects[person.id] = words
    if scene.fight is None:
        return {"fight": None, "effects": effects}
    now = current(scene)
    people = [scene.by_id(person_id) for person_id in scene.fight["order"]]
    return {
        "fight": {
            "round": scene.fight["round"],
            "order": [
                {"id": p.id, "name": p.name, "now": p is now}
                for p in people
                if p is not None and p.visible and not p.dead
                and (p.party or (p.hostile and not p.down))
            ],
        },
        "effects": effects,
    }


def register(app) -> None:
    app.route("POST", "/api/gm/fight/skip", _skip, who="gm")
    app.route("POST", "/api/gm/fight/end", _end_fight, who="gm")


def _skip(request) -> dict:
    """Pass over the player whose turn it is. The story follows as events."""
    if request.table.read(lambda db: store.load_scene(db).fight) is None:
        raise TurnRefused("There is no fight.")  # said at once, not after the turn began
    request.table.play(lambda engine: engine.skip_turn())
    return {}


def _end_fight(request) -> dict:
    request.table.call(lambda engine: engine.end_fight())
    request.table.publish("changed", {})
    return {}
