"""Dice and damage for one turn. No model is involved here.

``resolve`` only works out what happens. It returns plain data, so a turn can be
stored before the story is told and applied afterwards.
"""

from __future__ import annotations

import copy
import random
import re

from sakaki_gm.checks import (
    ability_modifier,
    parse_damage_expression,
    resolve_attack_ability_mod,
)
from sakaki_gm.skill_db import skill_bonus
from sakaki_gm.table.store import Person, Scene, free_name

# The model picks a word; these are the standard 5e difficulty numbers.
DIFFICULTIES = {"very easy": 5, "easy": 10, "medium": 15, "hard": 20, "very hard": 25}

REFUSALS = {
    "missing item": "{name} does not have what that needs.",
    "not possible here": "That cannot be done here and now.",
    "beyond ability": "That is beyond what {name} can do.",
    "not their character": "{name} cannot decide that for someone else.",
}

# Set by code, never offered to the model.
NOBODY_THERE = "nobody there"
_SENTENCES = {**REFUSALS, NOBODY_THERE: "{name} finds nobody like that within reach."}

UNARMED = "unarmed"

# Which weapons a class handles, and its saving throws.
_ALL = ("simple", "martial")
_CLASSES = {
    "artificer": (("simple",), ("con", "int")),
    "barbarian": (_ALL, ("str", "con")),
    "bard": (("simple", "hand crossbow", "longsword", "rapier", "shortsword"), ("dex", "cha")),
    "cleric": (("simple",), ("wis", "cha")),
    "druid": (
        ("club", "dagger", "dart", "javelin", "mace", "quarterstaff",
         "scimitar", "sickle", "sling", "spear"),
        ("int", "wis"),
    ),
    "fighter": (_ALL, ("str", "con")),
    "monk": (("simple", "shortsword"), ("str", "dex")),
    "paladin": (_ALL, ("wis", "cha")),
    "ranger": (_ALL, ("str", "dex")),
    "rogue": (("simple", "hand crossbow", "longsword", "rapier", "shortsword"), ("dex", "int")),
    "sorcerer": (("dagger", "dart", "sling", "quarterstaff", "light crossbow"), ("con", "cha")),
    "warlock": (("simple",), ("wis", "cha")),
    "wizard": (("dagger", "dart", "sling", "quarterstaff", "light crossbow"), ("int", "wis")),
}


def _class(person: Person) -> tuple[tuple, tuple]:
    """Weapons of every class on the sheet, and the saving throws of the first."""
    text = str(person.data.get("class") or person.data.get("char_class") or "").casefold()
    found = sorted((text.index(name), name) for name in _CLASSES if name in text)
    if not found:
        return ("simple",), ()
    weapons = tuple(word for _at, name in found for word in _CLASSES[name][0])
    return weapons, _CLASSES[found[0][1]][1]


def _proficiency(person: Person) -> int:
    try:
        return int(person.data.get("proficiency_bonus", 2))
    except (TypeError, ValueError):
        return 2


def armor_class(person: Person) -> int:
    """The number on the sheet. Worn armor is not worked out here."""
    try:
        return int(person.data.get("ac"))
    except (TypeError, ValueError):
        return 10 + (ability_modifier(person.data.get("dex")) or 0)


def knows_weapon(person: Person, name: str, weapon: dict) -> bool:
    """Creatures know their own weapons; the party goes by class."""
    if not person.party:
        return True
    handled = _class(person)[0]
    category = str(weapon.get("category") or "").casefold()
    return any(
        word in category if word in _ALL else word in name.casefold()
        for word in handled
    )


def _d20(rng: random.Random, bonus: int) -> dict:
    value = rng.randint(1, 20)
    return {"d20": value, "bonus": bonus, "total": value + bonus}


def _attack(rng, attacker: Person, target: Person, weapon_name: str) -> dict:
    weapon = attacker.weapons.get(weapon_name)
    if weapon is None:
        # A creature without a recorded weapon still has claws, teeth or a club.
        ability = ability_modifier(attacker.data.get("str")) or 0
        damage = None
        if not attacker.party:
            ability = max(ability, ability_modifier(attacker.data.get("dex")) or 0)
            damage = "1d4 bludgeoning"
        proficient = True
        weapon_name = UNARMED
    else:
        ability = resolve_attack_ability_mod(attacker.data, weapon)[1] or 0
        proficient = knows_weapon(attacker, weapon_name, weapon)
        damage = weapon.get("damage")
    roll = _d20(rng, ability + (_proficiency(attacker) if proficient else 0))
    critical = roll["d20"] == 20
    target_number = armor_class(target)
    hit = critical or (roll["d20"] != 1 and roll["total"] >= target_number)
    result = {
        **roll,
        "target_number": target_number,
        "success": hit,
        "critical": critical,
        "weapon": weapon_name,
        "damage": 0,
        "damage_type": "",
    }
    if not hit:
        return result
    if not damage:
        result["damage"] = max(1, 1 + ability)
        result["damage_type"] = "bludgeoning"
        return result
    parsed = parse_damage_expression(damage)
    if parsed is None:
        # "1 piercing" for a blowgun; "special" for a net, which does no damage.
        flat = re.match(r"\s*(\d+)\s*(\w*)", str(damage))
        if flat:
            result["damage"] = max(0, int(flat[1]) + ability)
            result["damage_type"] = flat[2]
        return result
    count = parsed["count"] * (2 if critical else 1)
    dice = [rng.randint(1, parsed["sides"]) for _ in range(count)]
    result["damage"] = max(0, sum(dice) + parsed["modifier"] + ability)
    result["damage_type"] = parsed["damage_type"] or ""
    return result


def _test(rng, person: Person, check: dict) -> tuple[str, dict]:
    kind, ability = check["kind"], check["ability"]
    if kind == "skill":
        skill = next(s for s in person.skills if s["name"] == check["skill"])
        ability = (skill["ability"] or "").lower()
        bonus = skill_bonus(
            person.data.get(ability), _proficiency(person),
            bool(skill["proficient"]), bool(skill["expertise"]),
        )
        label = skill["name"]
    else:
        bonus = ability_modifier(person.data.get(ability))
        label = f"{ability.upper()} {'saving throw' if kind == 'save' else 'check'}"
        if kind == "save" and bonus is not None and ability in _class(person)[1]:
            bonus += _proficiency(person)
    roll = _d20(rng, bonus or 0)
    number = DIFFICULTIES[check["difficulty"]]
    return label, {**roll, "target_number": number, "success": roll["total"] >= number}


# What the story and the dice line need to know about a change.
FALLS, DIES, HURT_WHILE_DOWN, ALREADY_DOWN = "falls", "dies", "hurt while down", "already down"
WAKES, STABLE = "wakes", "stable"

# Somebody without numbers on the sheet can still be fought.
PLAIN_HP = 9


class Tally:
    """Hit points and states while a turn is worked out.

    A turn stores what happens to people as small changes, in order. They are
    applied once to roll the dice, and again to whatever the campaign holds when
    the story is told and saved, because the GM may have edited it meanwhile.
    """

    def __init__(self, people: list[Person]):
        self.people = {p.id: p for p in people}
        self.hp = {
            p.id: PLAIN_HP if p.hp is None and not p.party else p.hp for p in people
        }
        self.state = {p.id: copy.deepcopy(p.state) for p in people}
        self.touched: set[int] = set()
        self.used: list[tuple[int, str]] = []
        self._fell: set[int] = set()

    def hp_max(self, person: Person) -> int | None:
        if person.hp_max is None and not person.party:
            return PLAIN_HP
        return person.hp_max

    def down(self, person: Person) -> bool:
        hp = self.hp[person.id]
        return hp is not None and hp <= 0

    def dead(self, person: Person) -> bool:
        return self.down(person) and (
            not person.party or bool(self.state[person.id].get("dead"))
        )

    def dying(self, person: Person) -> bool:
        return (
            self.down(person) and not self.dead(person)
            and not self.state[person.id].get("stable")
        )

    def saves(self, person: Person) -> list[int]:
        """Death saves so far: successes and failures."""
        saves = self.state[person.id].get("saves")
        return list(saves) if saves else [0, 0]

    def health(self, person: Person) -> str:
        """How somebody looks, for the story."""
        if person.party and self.down(person):
            return (
                "dead" if self.dead(person)
                else "unconscious, stable" if self.state[person.id].get("stable")
                else "unconscious, dying"
            )
        return condition(self.hp[person.id], self.hp_max(person))

    def apply(self, change: dict) -> str:
        """Make one change and say in a word what came of it."""
        person = self.people.get(change["who"])
        if person is None:
            return ""
        self.touched.add(person.id)
        return {
            "damage": self._damage, "heal": self._heal, "death save": self._death_save,
            "use up": self._use_up,
        }[change["do"]](person, change)

    def _use_up(self, person: Person, change: dict) -> str:
        self.used.append((person.id, change["item"]))
        return ""

    def _fail(self, person: Person, count: int) -> bool:
        """Failed death saves. True when that was the last one."""
        state = self.state[person.id]
        good, bad = self.saves(person)
        state.pop("stable", None)
        state["saves"] = [good, min(3, bad + count)]
        if bad + count >= 3:
            state["dead"] = True
        return bool(state.get("dead"))

    def _damage(self, person: Person, change: dict) -> str:
        hp, amount = self.hp[person.id], change["amount"]
        if hp is None or amount <= 0:
            return ""
        if hp <= 0 and (person.party or person.id in self._fell):
            if self.dead(person):
                return ALREADY_DOWN
            return DIES if self._fail(person, 2 if change.get("critical") else 1) else HURT_WHILE_DOWN
        self.hp[person.id] = max(0, hp - amount)
        if hp > amount:
            return ""
        self._fell.add(person.id)
        if not person.party:
            return FALLS
        # A blow that would have felled an unhurt character kills at once.
        state = self.state[person.id]
        state.pop("stable", None)
        state["saves"] = [0, 0]
        if self.hp_max(person) and amount - hp >= self.hp_max(person):
            state["dead"] = True
            return DIES
        return FALLS

    def _heal(self, person: Person, change: dict) -> str:
        hp = self.hp[person.id]
        if hp is None or self.dead(person) or change["amount"] <= 0:
            return ""
        was_down = hp <= 0
        most = self.hp_max(person)
        healed = max(0, hp) + change["amount"]
        self.hp[person.id] = healed if most is None else max(hp, min(healed, most))
        if was_down:
            self._fell.discard(person.id)
            for key in ("saves", "stable"):
                self.state[person.id].pop(key, None)
        return WAKES if was_down else ""

    def _death_save(self, person: Person, change: dict) -> str:
        if not self.dying(person):
            return ""
        d20 = change["d20"]
        if d20 == 20:
            return self._heal(person, {"amount": 1})
        if d20 < 10:
            return DIES if self._fail(person, 2 if d20 == 1 else 1) else ""
        good, bad = self.saves(person)
        self.state[person.id]["saves"] = [good + 1, bad]
        if good + 1 < 3:
            return ""
        self.state[person.id].pop("saves")
        self.state[person.id]["stable"] = True
        return STABLE


def replay(scene: Scene, outcome: dict) -> Tally:
    """Where everybody stands after a stored turn, counted from ``scene``.

    Also brings up to date what each roll says about who falls and wakes.
    """
    tally = Tally(scene.people)
    for entry in outcome["rolls"]:
        _settle(tally, entry)
    return tally


def _settle(tally: Tally, entry: dict) -> None:
    """The first change of a roll is the one the story tells."""
    ends = [tally.apply(change) for change in entry["changes"]]
    entry["end"] = ends[0] if ends else ""
    entry["target_falls"] = entry["end"] == FALLS


class Run:
    """One turn while it is rolled: the outcome so far and everybody's state."""

    def __init__(self, scene: Scene, rng: random.Random):
        self.scene = scene
        self.rng = rng
        self.tally = Tally(scene.people)
        self.outcome = {
            "possible": True,
            "refusal": "",
            "rolls": [],
            "damage": {},
            "facts": [],
            "appears": [],
            "move_to": "",
            # Names are for reading. A rename while the turn waits must not matter.
            "ids": {},
        }

    def add(self, person: Person, kind: str, *, target: Person | None = None,
            changes=(), **more) -> dict:
        """Put one roll or event into the outcome, and make its changes."""
        entry = {
            "character": person.name, "kind": kind, "reaction": False,
            "target": target.name if target else "", "damage_to": None,
            "success": True, "damage": 0, **more, "changes": list(changes),
        }
        entry["label"] = _label(entry)
        for somebody in (person, target):
            if somebody is not None and (somebody is target or not somebody.party):
                self.outcome["ids"][somebody.name] = somebody.id
        _settle(self.tally, entry)
        self.outcome["rolls"].append(entry)
        if entry["damage_to"] is not None:
            total = self.outcome["damage"]
            key = str(entry["damage_to"])
            total[key] = total.get(key, 0) + entry["damage"]
        return entry

    def strike(self, attacker: Person, target: Person, weapon: str, *,
               reaction: bool = False) -> dict | None:
        """One attack, unless there is nobody left to make or take it."""
        if self.tally.down(attacker) or self.tally.dead(target):
            return None
        result = _attack(self.rng, attacker, target, weapon)
        return self.add(
            attacker, "attack", target=target, reaction=reaction, **result,
            changes=self._harm(target, result["damage"], result["critical"]),
            damage_to=target.id if result["damage"] else None,
        )

    @staticmethod
    def _harm(target: Person, amount: int, critical: bool = False) -> list[dict]:
        if not amount:
            return []
        return [{"who": target.id, "do": "damage", "amount": amount, "critical": critical}]

    def test(self, person: Person, check: dict) -> dict | None:
        if self.tally.down(person):
            return None
        name, result = _test(self.rng, person, check)
        return self.add(person, check["kind"], name=name, **result)

    def drink(self, potion: dict) -> None:
        """A potion of healing is gone, also when it comes too late."""
        holder = self.scene.by_name(potion["holder"])
        drinker = self.scene.by_name(potion["drinker"])
        amount = roll_dice(self.rng, potion["dice"])
        self.add(holder, "heal", target=drinker, name=potion["name"], amount=amount, changes=[
            {"who": drinker.id, "do": "heal", "amount": amount},
            {"who": holder.id, "do": "use up", "item": potion["item"]},
        ])

    def death_save(self, person: Person) -> None:
        d20 = self.rng.randint(1, 20)
        self.add(person, "death save", target=person, d20=d20, success=d20 >= 10,
                 changes=[{"who": person.id, "do": "death save", "d20": d20}])

    def time_passes(self, *, but: Person | None = None) -> None:
        """Outside a fight, everybody who is dying makes a save each turn."""
        for person in self.scene.people:
            if person.party and person is not but and self.tally.dying(person):
                self.death_save(person)


def roll_dice(rng: random.Random, dice: str) -> int:
    """``2d4+2``, or ``2d8+4d6``."""
    total = 0
    for count, sides, flat in re.findall(r"(\d+)d(\d+)|(\d+)", dice):
        total += int(flat) if flat else sum(rng.randint(1, int(sides)) for _ in range(int(count)))
    return total


def resolve(scene: Scene, actor: Person, verdict: dict, rng: random.Random) -> dict:
    """Roll everything the referee asked for, the player's action first."""
    run = Run(scene, rng)
    outcome = run.outcome
    if not verdict["possible"]:
        outcome["possible"] = False
        outcome["refusal"] = _SENTENCES[verdict["reason"]].format(name=actor.name)
        return outcome

    def roll(check: dict) -> bool | None:
        person = scene.by_name(check["character"])
        if check["kind"] == "attack":
            entry = run.strike(person, scene.by_name(check["target"]), check["weapon"])
        else:
            entry = run.test(person, check)
        return entry and entry["success"]

    if verdict.get("potion"):
        run.drink(verdict["potion"])
    results = {check["id"]: roll(check) for check in verdict["checks"]}

    def earned(item: dict) -> bool:
        if item["when"] == "always":
            return True
        success = results.get(item["check"])
        return success is not None and success == (item["when"] == "success")

    for item in verdict["reveals"]:
        if earned(item) and item["fact"] not in outcome["facts"]:
            outcome["facts"].append(item["fact"])
    if verdict["move"] is not None and earned(verdict["move"]):
        outcome["move_to"] = verdict["move"]["place"]
    for item in verdict["appears"]:
        # Someone attacked where the party just was does not travel along.
        if item.get("was_here") and outcome["move_to"]:
            continue
        if earned(item) and item["character"] not in outcome["appears"]:
            outcome["appears"].append(item["character"])
            outcome["ids"][item["character"]] = scene.by_name(item["character"]).id

    reaction = verdict["reaction"]
    if reaction is not None:
        person = scene.by_name(reaction["character"])
        # Only an enemy, or someone the party just attacked, strikes back.
        provoked = person.hostile or any(
            entry["target"] == person.name for entry in outcome["rolls"]
        )
        left_behind = outcome["move_to"] and person.name not in outcome["appears"]
        in_view = person.visible or person.name in outcome["appears"]
        target = scene.by_name(reaction["target"])
        if provoked and in_view and not left_behind and not run.tally.down(target):
            run.strike(person, target, reaction["weapon"], reaction=True)
    run.time_passes()
    _name_newcomers(scene, outcome)
    return outcome


def lie_still(scene: Scene, actor: Person, rng: random.Random) -> dict:
    """The turn of somebody at 0 hit points: a death save, or waking up in time."""
    run = Run(scene, rng)
    if run.tally.dying(actor):
        run.death_save(actor)
    else:
        run.add(actor, "wake", target=actor,
                changes=[{"who": actor.id, "do": "heal", "amount": 1}])
    run.time_passes(but=actor)
    return run.outcome


def _label(entry: dict) -> str:
    kind = entry["kind"]
    if kind == "attack":
        return f"attack on {entry['target']} ({entry['weapon']})"
    return {"death save": "death saving throw", "wake": "comes to"}.get(kind, entry.get("name", ""))


def _name_newcomers(scene: Scene, outcome: dict) -> None:
    """The referee counts hidden goblins as well. The players' first is "Goblin"."""
    taken = {person.name.casefold() for person in scene.people if person.seen}
    names = {}
    for name, person_id in outcome["ids"].items():
        person = scene.by_id(person_id)
        names[name] = name if person.seen else free_name(person.sheet_name, taken)
    outcome["ids"] = {names[name]: person_id for name, person_id in outcome["ids"].items()}
    outcome["appears"] = [names[name] for name in outcome["appears"]]
    for entry in outcome["rolls"]:
        entry["character"] = names.get(entry["character"], entry["character"])
        entry["target"] = names.get(entry["target"], entry["target"])
        entry["label"] = _label(entry)


def dice_line(roll: dict) -> str:
    """What the players see: die, bonus and result, never the number to beat."""
    who = roll["character"]
    if roll["kind"] == "heal":
        to = "" if roll["target"] == who else f" for {roll['target']}"
        return f"{who}: {roll['label']}{to} — {roll['amount']} hit points back"
    if roll["kind"] == "wake":
        return f"{who}: comes to with 1 hit point"
    if roll["kind"] == "death save":
        how = "success" if roll["success"] else "failure"
        if roll["d20"] in (1, 20):
            how = "two failures" if roll["d20"] == 1 else "back up with 1 hit point"
        return f"{who}: {roll['label']} — d20 {roll['d20']} — {how}"
    text = (
        f"{who}: {roll['label']} — "
        f"d20 {roll['d20']} {roll['bonus']:+d} = {roll['total']}"
    )
    if roll["kind"] != "attack":
        return f"{text} — {'success' if roll['success'] else 'failure'}"
    if not roll["success"]:
        return f"{text} — miss"
    damage = f"{roll['damage']} {roll['damage_type']}".strip()
    return f"{text} — {'critical hit' if roll['critical'] else 'hit'}, {damage} damage"


def condition(hp: int | None, hp_max: int | None) -> str:
    """How hurt someone looks, without giving their hit points away."""
    if hp is None or not hp_max:
        return ""
    if hp <= 0:
        return "down"
    if hp >= hp_max:
        return "unhurt"
    return "wounded" if hp * 2 > hp_max else "badly wounded"
