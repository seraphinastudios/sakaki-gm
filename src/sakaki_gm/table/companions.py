"""Companions: people of the story who travel with the party.

They join and leave by the story, or by the Game Master's hand. While nobody has their
seat, the storyteller speaks for them, and in a fight one short call to a model says what
all of them mean to do. Code does the rest: a plan that no longer fits becomes a strike.
"""

from __future__ import annotations

import re

from sakaki_gm.campaign_roles import HOSTILE_ROLE_TOKENS, role_has_any
from sakaki_gm.table import prompts, rules, spells, store, world
from sakaki_gm.table.store import Person, Scene
from sakaki_gm.table.teller import NoAnswer

PLAN_SECONDS = 8

# --- joining and leaving ----------------------------------------------------------
# Part of a larger transaction: nothing here commits.


def recruit(db, person: Person) -> None:
    """They travel with the party from now on."""
    if person.party or person.down:
        return
    store.keep_label(db, person.id, person.name)
    db.execute("INSERT OR REPLACE INTO table_companions (character_id, old_role) VALUES (?, ?)",
               (person.id, person.role or ""))
    _put_role(db, person.id, "companion")
    db.execute("DELETE FROM table_scene WHERE character_id=?", (person.id,))
    world.put(db, person.id, None)  # the party is together
    if person.hp is None:
        store.put_hit_points(db, person.id, rules.PLAIN_HP, rules.PLAIN_HP)
    gave_up = bool(person.state.get("surrendered"))
    store.put_state(db, person.id, {
        **person.state, "surrendered": False, "calm": False, "gave_up": gave_up, "along": False})


def dismiss(db, person: Person) -> None:
    """They stay where the party is now, and are who they were before."""
    if not person.companion:
        return
    row = db.execute("SELECT old_role FROM table_companions WHERE character_id=?",
                     (person.id,)).fetchone()
    role = row["old_role"] if row else "npc"
    _put_role(db, person.id, role)
    db.execute("DELETE FROM table_scene WHERE character_id=?", (person.id,))  # blows they took for the party
    db.execute("DELETE FROM table_companions WHERE character_id=?", (person.id,))
    store.put_on_scene(db, person.id, True)
    store.keep_label(db, person.id, person.name)
    if role_has_any(role, HOSTILE_ROLE_TOKENS):
        # An enemy who changed sides does not strike the moment they leave. The players
        # only read of it when they saw them give up.
        gave_up = bool(person.state.get("gave_up"))
        store.put_state(db, person.id, {
            **person.state, "surrendered": gave_up, "calm": not gave_up, "gave_up": False})


def _put_role(db, person_id: int, role: str) -> None:
    db.execute("UPDATE characters SET campaign_role=? WHERE id=?", (role, person_id))


def settle(db, change: dict | None) -> None:
    """What a turn's ``outcome["party_change"]`` says."""
    work = change and {"joins": recruit, "leaves": dismiss}.get(change["change"])
    person = work and store.load_scene(db).by_id(change["id"])
    if person:
        work(db, person)


# --- what they do in a fight ---------------------------------------------------------

PLANNER = """You decide what the companions of a D&D party do in a fight, in JSON. Give each
companion one plan, taken from what they "can" do and to whom.
"heal" and "potion" help a friend: first whoever is down, then whoever is badly wounded.
"spell" harms enemies and may use up a rare spell. "strike" is a blow with a weapon.
Several blows against the same enemy end a fight sooner.
"""


def plan(scene: Scene, teller, also: Person | None = None) -> dict[int, dict]:
    """One short question for all companions without a player: ``{id: {do, target}}``.

    ``also`` is a companion whose player is away. Without an answer everybody strikes.
    Whoever can only strike needs no model: code picks the enemy who is worst off.
    """
    if scene.fight is None:
        return {}
    tally = rules.Tally(scene.people)
    foes = [p for p in scene.visible if p.hostile and not p.down]
    can = {
        p.name: _choices(tally, p, foes) for p in scene.people
        if p.companion and (not p.player or p is also) and p.id in _acts_soon(scene, tally, also)
        and not tally.helpless(p) and not tally.surrendered(p)
    }
    if all(set(choices) == {"strike"} for choices in can.values()):
        weakest = min(foes, key=lambda p: tally.hp[p.id] / (tally.hp_max(p) or 1) if tally.hp[p.id] else 1, default=None)
        return {scene.by_name(name).id: {"do": "strike", "target": weakest.id} for name in can} if weakest else {}
    names = lambda people: [p.name for p in people]  # noqa: E731
    situation = {
        "companions": [
            {"name": name, "can": {do: names(people) for do, people in choices.items()}}
            for name, choices in can.items()
        ],
        "friends": {p.name: tally.health(p) for p in scene.people if p.party},
        "enemies": {p.name: tally.health(p) for p in foes},
    }
    schema = prompts._object({"plans": {
        "type": "array", "maxItems": len(can), "items": prompts._object({
            "name": prompts._choice(can),
            "do": prompts._choice(do for choices in can.values() for do in choices),
            "target": prompts._choice(
                p.name for choices in can.values() for people in choices.values() for p in people),
        }),
    }})
    messages = [{"role": "system", "content": PLANNER},
                {"role": "user", "content": prompts._dump(situation)}]

    def read(raw) -> dict[int, dict]:
        plans = {}
        for entry in prompts._loose(raw, "plans") if isinstance(raw, dict) else []:
            person, do = scene.by_name(entry.get("name")), entry.get("do")
            target = scene.by_name(entry.get("target"))
            if person and target and target in can.get(person.name, {}).get(do, ()):
                plans.setdefault(person.id, {"do": do, "target": target.id})
        return plans

    try:
        return teller.ask_json(messages, schema, read, max_tokens=200, deadline=PLAN_SECONDS,
                               attempts=1, models=1).value
    except NoAnswer:
        return {}


def _acts_soon(scene: Scene, tally: rules.Tally, also: Person | None) -> set[int]:
    """Whoever has a turn before the next player who can act."""
    order, now = scene.fight["order"], scene.fight["now"]
    at = order.index(now) + 1 if now in order else 0
    found = {also.id} if also else set()
    for person in map(scene.by_id, order[at:] + order[:at]):
        if person and person.party and person.player and person is not also and not tally.helpless(person):
            break
        if person:
            found.add(person.id)
    return found


def follow(run: rules.Run, person: Person, choice: dict, foes: list[Person]) -> bool:
    """Heal, cast or give a potion as planned. False when a strike is what is left."""
    do, target = choice.get("do"), run.scene.by_id(choice.get("target"))
    if do in (None, "strike") or target not in _choices(run.tally, person, foes).get(do, ()):
        return False
    if do == "potion":
        run.drink({**_potion(run.tally, person), "holder": person.name, "drinker": target.name})
        return True
    others = foes if do == "spell" else _hurt(run.tally)
    run.cast(_best_spell(run.tally, person, do, [target, *(p for p in others if p is not target)]))
    return True


def _choices(tally: rules.Tally, person: Person, foes: list[Person]) -> dict[str, list[Person]]:
    """What somebody could do now, and to whom."""
    hurt = _hurt(tally)
    return {do: people for do, people, possible in (
        ("strike", foes, True),
        ("spell", foes, foes and _best_spell(tally, person, "spell", foes)),
        ("heal", hurt, hurt and _best_spell(tally, person, "heal", hurt)),
        ("potion", hurt, hurt and _potion(tally, person)),
    ) if possible}


def _hurt(tally: rules.Tally) -> list[Person]:
    return [
        p for p in tally.people.values()
        if p.party and tally.hp[p.id] is not None and not tally.dead(p)
        and tally.hp[p.id] < (tally.hp_max(p) or 0)
    ]


def _potion(tally: rules.Tally, person: Person) -> dict | None:
    carried = {item["id"]: item.get("quantity") or 1 for item in person.items}
    return next((
        potion for potion in prompts.healing_potions(person)
        if tally.used.count((person.id, potion["item"])) < carried[potion["item"]]
    ), None)


def _best_spell(tally: rules.Tally, person: Person, do: str, people: list[Person]) -> dict | None:
    """The strongest one with a slot left, for as many of ``people`` as it reaches."""
    left = spells.slots_left(person.data, tally.state[person.id])
    best, most = None, 0
    for name, level in person.spells.items():
        facts = spells.facts(name, level)
        if not facts["dice"] or not (facts["how"] == "heal" if do == "heal" else spells.harms(name)):
            continue
        slot = next((s for s in sorted(left) if left[s] and s >= level), None) if level else 0
        if slot is None:
            continue
        dice, shots = spells.dice_for(name, slot, spells.level_of(person.data), level)
        reached = people[:facts["many"]]
        worth = _average(dice) * shots * len(reached)
        if worth > most:
            most = worth
            best = {"name": name, "caster": person.name, "slot": slot, "level": level,
                    "targets": [p.name for p in reached]}
    return best


def _average(dice: str) -> float:
    return sum(
        int(flat) if flat else int(count) * (int(sides) + 1) / 2
        for count, sides, flat in re.findall(r"(\d+)d(\d+)|(\d+)", dice)
    )
