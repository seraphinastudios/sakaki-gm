"""Dice and damage for one turn. No model is involved here.

``resolve`` only works out what happens. It returns plain data, so a turn can be
stored before the story is told and applied afterwards.
"""

from __future__ import annotations

import copy
import random
import re
from collections import Counter

from sakaki_gm.checks import (
    ability_modifier,
    parse_damage_expression,
    resolve_attack_ability_mod,
)
from sakaki_gm.skill_db import skill_bonus
from sakaki_gm.table import spells
from sakaki_gm.table.store import Person, Scene, free_name, same_area

# The model picks a word; these are the standard 5e difficulty numbers.
DIFFICULTIES = {"very easy": 5, "easy": 10, "medium": 15, "hard": 20, "very hard": 25}

REFUSALS = {
    "missing item": "{name} does not have what that needs.",
    "not possible here": "That cannot be done here and now. {name} can look around first, or try it with what is here.",
    "beyond ability": "That is beyond what {name} can do.",
    "not their character": "{name} cannot decide that for someone else.",
    "they will not": "Whoever {name} asked will not do that.",
    "declared result": "Say what {name} tries to do. What comes of it is not for you to decide.",
}

# Set by code, never offered to the model.
NOBODY_THERE = "nobody there"
UNKNOWN_SPELL, NO_SLOT, NO_REST = "unknown spell", "no slot", "no rest"
NOT_SEEN, NOT_HERE, NOT_THEIRS = "not seen", "not here", "not theirs"
NOT_THEIR_TURN = "not their turn"
_SENTENCES = {
    **REFUSALS,
    UNKNOWN_SPELL: "{name} does not know that spell.",
    NO_SLOT: "{name} is too drained to cast that before a rest.",
    NOT_THEIR_TURN: "It is {name}'s turn, and only {name} can act now.",
    NOT_SEEN: "Nobody has seen such a thing here. {name} can look or ask for it first.",
    NOT_HERE: "{name} is not here.",
    NOT_THEIRS: "{name} does not have that now.",
    NO_REST: "Nobody can rest with enemies so close.",
}

UNARMED = "unarmed"


class TurnRefused(ValueError):
    """The turn cannot start; the text can be shown to the player."""


def refusal(verdict: dict, name: str) -> TurnRefused:
    """Why an action cannot be. It is no turn: nobody tells it and no model reads it later."""
    if verdict["reason"] == NOBODY_THERE:
        return TurnRefused(verdict["dropped"][0]["refusal"])
    return TurnRefused(_SENTENCES[verdict["reason"]].format(name=verdict.get("who", name)))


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


def blows_at_once(person: Person) -> int:
    """How often somebody may strike in one turn, however many blows the player writes."""
    text = str(person.data.get("class") or person.data.get("char_class") or "").casefold()
    level = spells.level_of(person.data)
    if level >= 5 and re.search("barbarian|fighter|monk|paladin|ranger", text):
        return 3 if level >= 11 and "fighter" in text else 2
    light = sum(
        item["quantity"] for item in person.items
        if "light" in ((person.weapons.get(item["name"]) or {}).get("properties") or ()))
    return 2 if light > 1 else 1


def armor_class(person: Person) -> int:
    """The number on the sheet. Worn armor is not worked out here."""
    try:
        return int(person.data.get("ac"))
    except (TypeError, ValueError):
        return 10 + (ability_modifier(person.data.get("dex")) or 0)


def knows_weapon(person: Person, name: str, weapon: dict) -> bool:
    """People of the story know their own weapons; the players' characters go by class."""
    if not person.party or person.companion:
        return True
    handled = _class(person)[0]
    category = str(weapon.get("category") or "").casefold()
    return any(
        word in category if word in _ALL else word in name.casefold()
        for word in handled
    )


def _d20(rng: random.Random, bonus: int, edge: int = 0, blessed: bool = False) -> dict:
    """``edge`` is 1 for advantage and -1 for disadvantage."""
    value = rng.randint(1, 20)
    roll = {"d20": value, "bonus": bonus, "total": value + bonus}
    if edge:
        dice = [value, rng.randint(1, 20)]
        value = max(dice) if edge > 0 else min(dice)
        roll = {"d20": value, "bonus": bonus, "total": value + bonus, "dice": dice, "edge": edge}
    if blessed:
        roll["blessing"] = rng.randint(1, 4)
        roll["total"] += roll["blessing"]
    return roll


def _saving_throw(person: Person, ability: str) -> int:
    """The bonus on a saving throw."""
    bonus = ability_modifier(person.data.get(ability)) or 0
    return bonus + (_proficiency(person) if ability in _class(person)[1] else 0)


def _swing(rng, bonus: int, target: Person, how: dict) -> dict:
    """The roll to hit, with a weapon or a spell. ``how`` comes from ``Run.aim``."""
    roll = _d20(rng, bonus, how["edge"], how["blessed"])
    number = armor_class(target) + (2 if how["shielded"] else 0)
    hit = roll["d20"] == 20 or (roll["d20"] != 1 and roll["total"] >= number)
    return {
        **roll,
        "target_number": number,
        # Whoever lies helpless is hit where it hurts most.
        "critical": hit and (roll["d20"] == 20 or how["helpless"]),
        "success": hit,
    }


def _is_near(person: Person, weapon_name: str) -> bool:
    weapon = person.weapons.get(weapon_name) or {}
    return "ranged" not in str(weapon.get("category") or "").casefold()


def _attack(rng, attacker: Person, target: Person, weapon_name: str, how: dict) -> dict:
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
    roll = _swing(rng, ability + (_proficiency(attacker) if proficient else 0), target, how)
    critical = roll["critical"]
    result = {**roll, "weapon": weapon_name, "damage": 0, "damage_type": ""}
    if not roll["success"]:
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


# Abilities that somebody helpless cannot use to save themselves.
_BODY = ("str", "dex")
# Getting free, and what a check can do to somebody else.
_STRUGGLES = frozenset({"Athletics", "Acrobatics", "STR check", "DEX check"})
_INFLICTS = {
    "prone": _STRUGGLES,
    "grappled": _STRUGGLES,
    "restrained": _STRUGGLES | {"Sleight of Hand"},
    "blinded": _STRUGGLES | {"Sleight of Hand"},
    "frightened": frozenset({"Intimidation", "Performance", "CHA check"}),
    "surrender": frozenset({"Intimidation", "Persuasion", "CHA check"}),
}
INFLICTS = tuple(_INFLICTS)
# Done with words alone. A bystander who is threatened does not become an enemy.
_BY_WORDS = ("frightened", "surrender")


def hostile_act(kind: str, inflicts: str, target: Person | None) -> bool:
    """Whether something done to ``target`` is a blow in a fight, or starts one."""
    return kind in ("attack", "burst", "resist") or bool(
        inflicts and inflicts != "none"
        and (inflicts not in _BY_WORDS or (target is not None and target.hostile))
    )


def _test(rng, person: Person, check: dict, edge: int, blessed: bool) -> tuple[str, dict]:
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
        label = f"{ability.upper()} {'saving throw' if kind == 'save' else 'check'}"
        bonus = _saving_throw(person, ability) if kind == "save" else ability_modifier(
            person.data.get(ability))
    roll = _d20(rng, bonus or 0, edge, blessed and kind == "save")
    number = DIFFICULTIES[check["difficulty"]]
    return label, {**roll, "target_number": number, "success": roll["total"] >= number}


# What the story and the dice line need to know about a change.
FALLS, DIES, HURT_WHILE_DOWN, ALREADY_DOWN = "falls", "dies", "hurt while down", "already down"
WAKES, STABLE, TOO_LATE = "wakes", "stable", "too late"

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
            bool(self.state[person.id].get("dead"))
        )

    def dying(self, person: Person) -> bool:
        return (
            person.party and self.down(person) and not self.dead(person)
            and not self.state[person.id].get("stable")
        )

    def saves(self, person: Person) -> list[int]:
        """Death saves so far: successes and failures."""
        saves = self.state[person.id].get("saves")
        return list(saves) if saves else [0, 0]

    def health(self, person: Person) -> str:
        """How somebody looks, for the story."""
        if self.down(person):
            return (
                "dead" if self.dead(person)
                else "unconscious but alive" if not person.party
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
            "use up": self._use_up, "raise": self._raise, "slot": self._slot,
            "focus": self._focus, "lose focus": self._lose_focus,
            "condition": self._condition, "cure": self._cure, "rest": self._rest,
            "tick": self._tick, "surrender": self._surrender, "provoke": self._provoke,
            "along": self._along,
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
        if hp <= 0 and (person.party or person.id in self._fell or change.get("finish")):
            if not self.dead(person) and change.get("finish"):
                self.state[person.id]["dead"] = True
                return DIES
            if self.dead(person) or not person.party:
                return ALREADY_DOWN
            return DIES if self._fail(person, 2 if change.get("critical") else 1) else HURT_WHILE_DOWN
        self.hp[person.id] = max(0, hp - amount)
        if hp > amount:
            self._keep(person, lambda c: not c.get("breaks"))
            return ""
        self._fell.add(person.id)
        self._lose_focus(person)
        self._keep(person, lambda c: c["name"] == "poisoned")
        # A blow that would have felled an unhurt character kills at once.
        state = self.state[person.id]
        if person.party:
            state.pop("stable", None)
            state["saves"] = [0, 0]
        if self.hp_max(person) and amount - hp >= self.hp_max(person):
            state["dead"] = True
            return DIES
        return FALLS

    def _heal(self, person: Person, change: dict) -> str:
        hp = self.hp[person.id]
        if self.dead(person):
            return TOO_LATE
        if hp is None or change["amount"] <= 0:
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


    def _raise(self, person: Person, _change: dict) -> str:
        """Only the party's dead come back."""
        if not person.party or not self.dead(person):
            return ""
        self.state[person.id].pop("dead")
        return self._heal(person, {"amount": 1})

    def _slot(self, person: Person, change: dict) -> str:
        used = self.state[person.id].setdefault("slots", {})
        key = str(change["level"])
        used[key] = used.get(key, 0) + 1
        return ""

    def conditions(self, person: Person) -> list[dict]:
        return self.state[person.id].get("conditions") or []

    def has(self, person: Person, *names: str) -> bool:
        """Whoever is at 0 hit points is unconscious without a word about it."""
        return ("unconscious" in names and self.down(person)) or any(
            c["name"] in names for c in self.conditions(person)
        )

    def helpless(self, person: Person) -> bool:
        return self.has(person, "stunned", "unconscious")

    def effects(self, person: Person) -> list[str]:
        """What everybody can see is the matter with somebody."""
        words = [c["name"] for c in self.conditions(person)]
        if self.surrendered(person):
            words.append("surrendered")
        return words + (["concentrating"] if self.state[person.id].get("focus") else [])

    def surrendered(self, person: Person) -> bool:
        return bool(self.state[person.id].get("surrendered"))

    def _surrender(self, person: Person, _change: dict) -> str:
        self.state[person.id]["surrendered"] = True
        return "surrenders"

    def _provoke(self, person: Person, _change: dict) -> str:
        self.state[person.id].pop("surrendered", None)
        return ""

    def _along(self, person: Person, change: dict) -> str:
        """The party takes them along, or leaves them."""
        self.state[person.id]["along"] = change["on"]
        return ""

    def _tick(self, person: Person, change: dict) -> str:
        """A round less. Whoever sees it reach 0 says so and ends it."""
        for c in self.conditions(person):
            if c["name"] == change["name"] and c.get("rounds"):
                c["rounds"] -= 1
        return ""

    def _keep(self, person: Person, keep) -> None:
        self.touched.add(person.id)
        before = self.conditions(person)
        self.state[person.id]["conditions"] = [c for c in before if keep(c)]
        for c in before:
            by = c.get("by")
            # Nothing is left to concentrate on. The GM may have deleted the caster.
            if c.get("focus") and by in self.people and not keep(c) and not self.holds(by):
                self.touched.add(by)
                self.state[by].pop("focus", None)

    def holds(self, caster_id: int) -> bool:
        """Whether a spell somebody concentrates on still has hold of anybody."""
        return any(
            c.get("focus") and c.get("by") == caster_id
            for person in self.people.values() for c in self.conditions(person)
        )

    def _focus(self, person: Person, change: dict) -> str:
        """Nobody concentrates on two spells at once."""
        self._lose_focus(person)
        self.state[person.id]["focus"] = change["spell"]
        return ""

    def _lose_focus(self, person: Person, _change: dict | None = None) -> str:
        spell = self.state[person.id].pop("focus", None)
        if spell:
            for other in self.people.values():
                if any(c.get("by") == person.id and c.get("focus") for c in self.conditions(other)):
                    self._keep(other, lambda c: c.get("by") != person.id or not c.get("focus"))
        return ""

    def _condition(self, person: Person, change: dict) -> str:
        """The same condition twice is one condition, the newer one."""
        if self.down(person):
            return ""
        self._cure(person, {"names": [change["name"]]})
        self.state[person.id]["conditions"] = [
            *self.conditions(person),
            {key: value for key, value in change.items() if key not in ("who", "do")},
        ]
        return change["name"]

    def _cure(self, person: Person, change: dict) -> str:
        before = len(self.conditions(person))
        self._keep(person, lambda c: c["name"] not in change["names"])
        return "cured" if len(self.conditions(person)) < before else ""

    def _rest(self, person: Person, change: dict) -> str:
        if self.down(person) and not self.state[person.id].get("stable"):
            return ""
        state = self.state[person.id]
        most = self.hp_max(person)
        used, regained = state.get("dice", 0), change.get("dice", 0)
        if change["long"]:
            if most is not None and self.hp[person.id] is not None:
                self.hp[person.id] = max(most, self.hp[person.id])
            regained = -max(1, spells.level_of(person.data) // 2)
            self._keep(person, lambda c: False)
            for key in ("saves", "stable", "conditions"):
                state.pop(key, None)
            self._lose_focus(person)
        else:
            self._heal(person, {"amount": max(1 if self.down(person) else 0, change["amount"])})
        state["dice"] = max(0, used + regained)
        if change["long"] or spells.rests_quickly(person.data):
            state.pop("slots", None)
        return ""


def replay(scene: Scene, outcome: dict) -> Tally:
    """Where everybody stands after a stored turn, counted from ``scene``.

    Also brings up to date what each roll says about who falls and wakes.
    """
    tally = Tally(scene.people)
    for entry in outcome["rolls"]:
        _settle(tally, entry)
    for change in outcome.get("ticks", ()):
        tally.apply(change)
    return tally


def effects(person: Person) -> list[str]:
    return Tally([person]).effects(person)


def _settle(tally: Tally, entry: dict) -> None:
    """The first change of a roll is the one the story tells."""
    if "changes" not in entry:
        # A turn that waited for its story while the table was updated.
        entry["changes"] = [{
            "who": entry["damage_to"], "do": "damage", "amount": entry["damage"],
            "critical": entry.get("critical", False),
        }] if entry.get("damage_to") is not None else []
    ends = [tally.apply(change) for change in entry["changes"]]
    entry["end"] = ends[0] if ends else ""
    entry["target_falls"] = entry["end"] == FALLS
    struck = tally.people.get(entry["damage_to"])
    entry["health"] = tally.health(struck) if struck else ""


class Run:
    """One turn while it is rolled: the outcome so far and everybody's state."""

    def __init__(self, scene: Scene, rng: random.Random, plans: dict | None = None):
        self.scene = scene
        self.rng = rng
        # What companions without a player mean to do in a fight, by their id.
        self.plans = plans or {}
        self.tally = Tally(scene.people)
        self.outcome = {
            "rolls": [],
            "damage": {},
            "facts": [],
            "appears": [],
            "move_to": "",
            # Who joins the party or leaves it, or was asked in vain.
            "party_change": None,
            # What was only said, and what counts of the action when not all of it does,
            # see ``prompts.read_verdict``.
            "said": None, "does": None,
            # Where the turn began.
            "at": scene.location,
            # Whom the party carries or leads, and whom it lets go now.
            "along": [], "let_go": [],
            # Whom it wants to take along, and who still stands.
            "not_along": [],
            # Rounds that passed for conditions, which nobody needs to read.
            "ticks": [],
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
               reaction: bool = False, edge: int = 0, finish: bool = False) -> dict | None:
        """One attack, unless there is nobody left to make or take it. Only ``finish``
        strikes an enemy who lies unconscious, and kills."""
        spared = self.tally.down(target) and not target.party and not finish
        if self.tally.helpless(attacker) or self.tally.dead(target) or spared:
            return None
        how = self.aim(attacker, target, _is_near(attacker, weapon), edge)
        result = _attack(self.rng, attacker, target, weapon, how)
        return self.harm(attacker, "attack", target, reaction=reaction, finish=finish, **result)

    @staticmethod
    def _harm(target: Person, amount: int, critical: bool = False, finish: bool = False) -> list[dict]:
        if not amount:
            return []
        return [{"who": target.id, "do": "damage", "amount": amount, "critical": critical,
                 **({"finish": True} if finish else {})}]

    def aim(self, attacker: Person, target: Person, near: bool, edge: int = 0) -> dict:
        """What the state of both does to a roll to hit."""
        has = self.tally.has
        good = edge > 0 or has(
            target, "blinded", "restrained", "stunned", "unconscious", "outlined"
        ) or (near and has(target, "prone"))
        bad = edge < 0 or has(
            attacker, "blinded", "poisoned", "prone", "restrained", "frightened"
        ) or (not near and has(target, "prone"))
        return {
            "edge": good - bad, "blessed": has(attacker, "blessed"),
            "shielded": has(target, "shielded"), "helpless": near and has(target, "unconscious"),
        }

    def save(self, person: Person, ability: str, number: int) -> dict:
        """A saving throw against ``number``."""
        bonus = _saving_throw(person, ability)
        if ability in _BODY and self.tally.helpless(person):
            return {"d20": 0, "bonus": bonus, "total": 0, "target_number": number, "success": False}
        edge = -1 if ability == "dex" and self.tally.has(person, "restrained") else 0
        roll = _d20(self.rng, bonus, edge, self.tally.has(person, "blessed"))
        return {**roll, "target_number": number, "success": roll["total"] >= number}

    def _out(self, person: Person) -> bool:
        """Whom a spell no longer looks for: the dead, and enemies who lie there."""
        return self.tally.dead(person) or (self.tally.down(person) and not person.party)

    def cast(self, spell: dict) -> None:
        """A spell with everything it does. The slot is gone, whatever comes of it."""
        caster = self.scene.by_name(spell["caster"])
        name, slot, level = spell["name"], spell["slot"], spell["level"]
        facts = spells.facts(name, level)
        changes = [{"who": caster.id, "do": "slot", "level": slot}] if slot else []
        if facts["keeps"]:
            changes.append({"who": caster.id, "do": "focus", "spell": name})
        self.add(caster, "cast", name=name, slot=slot, changes=changes)
        targets = [self.scene.by_name(target) for target in spell["targets"]]
        dice, shots = spells.dice_for(name, slot, spells.level_of(caster.data), level)
        modifier = spells.casting_modifier(caster.data)
        adds = modifier if facts["adds"] else 0
        dc = 8 + _proficiency(caster) + modifier

        def given(target: Person) -> list[dict]:
            if not facts["gives"]:
                return []
            return [{
                "who": target.id, "do": "condition", "name": facts["gives"], "by": caster.id,
                "spell": name, "focus": facts["keeps"], "rounds": facts["rounds"],
                "breaks": facts["breaks"],
                **({"save": facts["how"], "dc": dc} if facts["again"] else {}),
            }]

        if facts["how"] in ("attack", "auto"):
            for shot in range(shots):
                standing = [t for t in targets if not self._out(t)]
                if not standing:
                    break
                target = standing[shot % len(standing)]
                roll = {"success": True, "critical": False}
                if facts["how"] == "attack":
                    roll = _swing(self.rng, _proficiency(caster) + modifier, target,
                                  self.aim(caster, target, facts["near"]))
                damage = max(0, roll_dice(self.rng, dice, twice=roll["critical"]) + adds) if (
                    roll["success"]) else 0
                self.harm(
                    caster, "attack" if facts["how"] == "attack" else "burst", target, damage,
                    facts["kind"], given(target) if roll["success"] else [], weapon=name, **roll,
                )
        elif facts["how"] in spells.HARMFUL:
            # One roll for the damage, and a saving throw for each target.
            damage = max(0, roll_dice(self.rng, dice) + adds) if dice else 0
            for target in targets:
                if self._out(target):
                    continue
                roll = self.save(target, facts["how"], dc)
                saved = roll["success"]
                self.harm(
                    caster, "resist", target,
                    damage if not saved else damage // 2 if facts["half"] else 0, facts["kind"],
                    [] if saved else given(target),
                    name=name, ability=facts["how"], **roll,
                )
        elif facts["how"] == "heal":
            for target in targets:
                amount = max(1, roll_dice(self.rng, dice) + adds)
                self.add(caster, "heal", target=target, name=name, amount=amount,
                         changes=[{"who": target.id, "do": "heal", "amount": amount}])
        elif facts["how"] == "raise":
            for target in targets:
                self.add(caster, "raise", target=target, name=name,
                         changes=[{"who": target.id, "do": "raise"}])
        elif facts["how"] == "bless":
            for target in targets:
                cures = [{"who": target.id, "do": "cure", "names": list(facts["cures"])}]
                self.add(caster, "effect", target=target, name=name, gives=facts["gives"],
                         changes=given(target) or cures)
        if facts["keeps"] and facts["gives"] and not self.tally.holds(caster.id):
            # Everybody resisted, so there is nothing to concentrate on.
            change = {"who": caster.id, "do": "lose focus"}
            self.tally.apply(change)
            self.outcome["ticks"].append(change)

    def harm(self, person: Person, kind: str, target: Person, damage: int, damage_type: str,
             also: list[dict] = (), finish: bool = False, **more) -> dict:
        """Damage with whatever else it does, and the test to keep concentrating."""
        changes = self._harm(target, damage, more.get("critical", False), finish)
        # Neither side's word counts any longer.
        also = [*also, *({"who": p.id, "do": "provoke"} for p in (person, target)
                         if self.tally.surrendered(p))]
        entry = self.add(
            person, kind, target=target, damage=damage, damage_type=damage_type,
            damage_to=target.id if damage else None, changes=[*changes, *also], **more,
        )
        self._hold_focus(target, damage)
        return entry

    def _hold_focus(self, person: Person, damage: int) -> None:
        spell = self.tally.state[person.id].get("focus")
        if not damage or not spell or self.tally.down(person):
            return
        roll = self.save(person, "con", max(10, damage // 2))
        self.add(person, "focus", name=spell, **roll,
                 changes=[] if roll["success"] else [{"who": person.id, "do": "lose focus"}])

    def rest(self, long: bool) -> None:
        """The whole party rests. Whoever is dying lives or dies first."""
        for person in self.scene.people:
            if not person.party:
                continue
            while self.tally.dying(person):
                self.death_save(person)
            if self.tally.dead(person):
                continue
            count = amount = 0
            if not long:
                count, amount = self._hit_dice(person)
            self.add(person, "rest", name="long rest" if long else "short rest", amount=amount,
                     dice=count, changes=[{"who": person.id, "do": "rest", "long": long,
                                           "dice": count, "amount": amount}])

    def _hit_dice(self, person: Person) -> tuple[int, int]:
        """Spend hit dice while most of a die would not be wasted."""
        hp, most = self.tally.hp[person.id], self.tally.hp_max(person)
        if hp is None or most is None:
            return 0, 0
        die = spells.hit_die(person.data)
        bonus = ability_modifier(person.data.get("con")) or 0
        left = spells.level_of(person.data) - self.tally.state[person.id].get("dice", 0)
        count = amount = 0
        while count < left and most - hp - amount > die // 2:
            amount += max(1, self.rng.randint(1, die) + bonus)
            count += 1
        return count, amount

    def test(self, person: Person, check: dict) -> dict | None:
        if self.tally.helpless(person):
            return None
        kind, edge = check["kind"], check.get("edge", 0)
        if kind == "save":
            bad = check["ability"] == "dex" and self.tally.has(person, "restrained")
        else:
            bad = self.tally.has(person, "poisoned", "frightened")
        name, result = _test(
            self.rng, person, check, (edge > 0) - (edge < 0 or bad), self.tally.has(person, "blessed"),
        )
        changes = []
        if result["success"] and name in _STRUGGLES:
            held = [c["name"] for c in self.tally.conditions(person)
                    if c["name"] in ("grappled", "restrained")]
            if held:
                changes.append({"who": person.id, "do": "cure", "names": held})
        target = None
        if name in _INFLICTS.get(check.get("inflicts"), ()):
            target = self.scene.by_name(check["target"])
            if result["success"] and not self.tally.down(target):
                changes.append(self._inflict(person, target, check["inflicts"]))
                if self.tally.surrendered(target) and check["inflicts"] != "surrender":
                    changes.append({"who": target.id, "do": "provoke"})
        entry = self.add(person, kind, name=name, target=target, **result, changes=changes)
        entry["inflicts"] = check["inflicts"] if target else ""
        return entry

    def _inflict(self, person: Person, target: Person, name: str) -> dict:
        if name == "surrender":
            most = self.tally.hp_max(target)
            if most and self.tally.hp[target.id] * 2 <= most:
                return {"who": target.id, "do": "surrender"}
            # Still too sure of themselves, but shaken.
            return {"who": target.id, "do": "condition", "name": "frightened",
                    "by": person.id, "rounds": 1}
        ability = {"frightened": "cha"}.get(name, "str")
        number = 8 + _proficiency(person) + max(
            ability_modifier(person.data.get(ability)) or 0,
            (ability_modifier(person.data.get("dex")) or 0) if ability == "str" else -5,
        )
        lasts = {
            "prone": {}, "grappled": {"dc": number}, "blinded": {"rounds": 1},
            "restrained": {"rounds": 10, "save": "str", "dc": number},
            "frightened": {"rounds": 3, "save": "wis", "dc": number},
        }[name]
        return {"who": target.id, "do": "condition", "name": name, "by": person.id, **lasts}

    def begin_turn(self, person: Person) -> None:
        """Get free and get up."""
        if self.tally.helpless(person):
            return
        for c in list(self.tally.conditions(person)):
            if c["name"] != "grappled" or not c.get("by"):
                continue
            holder = self.tally.people.get(c["by"])
            if holder is None or not holder.visible or self.tally.helpless(holder):
                self._ends(person, "grappled")
            elif not person.party:
                # The party's own say when they struggle.
                ability = max(_BODY, key=lambda a: ability_modifier(person.data.get(a)) or 0)
                roll = _d20(self.rng, ability_modifier(person.data.get(ability)) or 0)
                free = roll["total"] >= c["dc"]
                self.add(person, "struggle", name="grappled", **roll, success=free, changes=[
                    {"who": person.id, "do": "cure", "names": ["grappled"]}] if free else [])
        if self.tally.has(person, "prone") and not self.tally.has(person, "grappled", "restrained"):
            self._ends(person, "prone")

    def end_turn(self, person: Person) -> None:
        """Shake off what can be shaken off, and count the rounds."""
        for c in list(self.tally.conditions(person)):
            if self.tally.down(person) or not self.tally.has(person, c["name"]):
                continue
            cure = [{"who": person.id, "do": "cure", "names": [c["name"]]}]
            if c.get("save"):
                roll = self.save(person, c["save"], c["dc"])
                self.add(person, "shake off", name=c["name"], ability=c["save"], **roll,
                         changes=cure if roll["success"] else [])
                if roll["success"]:
                    continue
            if not c.get("rounds"):
                continue
            if c["rounds"] <= 1:
                self._ends(person, c["name"])
            else:
                tick = {"who": person.id, "do": "tick", "name": c["name"]}
                self.tally.apply(tick)
                self.outcome["ticks"].append(tick)

    def _ends(self, person: Person, name: str) -> None:
        self.add(person, "over", name=name,
                 changes=[{"who": person.id, "do": "cure", "names": [name]}])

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
        """Outside a fight, a turn is a round for everybody at once."""
        new = {
            (change["who"], change["name"]) for entry in self.outcome["rolls"]
            for change in entry["changes"] if change["do"] == "condition"
        }
        for person in self.scene.people:
            if person.party and person is not but and self.tally.dying(person):
                self.death_save(person)
            elif person.visible and not any((person.id, c["name"]) in new
                                            for c in self.tally.conditions(person)):
                self.begin_turn(person)
                self.end_turn(person)


def roll_dice(rng: random.Random, dice: str, *, twice: bool = False) -> int:
    """``2d4+2``, or ``2d8+4d6``. A critical hit rolls the dice ``twice``."""
    total = 0
    times = 2 if twice else 1
    for count, sides, flat in re.findall(r"(\d+)d(\d+)|(\d+)", dice):
        total += int(flat) if flat else sum(rng.randint(1, int(sides)) for _ in range(int(count) * times))
    return total


def resolve(scene: Scene, actor: Person, verdict: dict, rng: random.Random, then=None,
            plans: dict | None = None) -> dict:
    """Roll everything the referee asked for, the player's action first.

    ``then(run, actor)`` plays on in a fight. It says whether there was one. ``plans`` is
    what ``companions.plan`` gave.
    """
    run = Run(scene, rng, plans)
    outcome = run.outcome
    outcome["said"], outcome["does"] = verdict["said"], verdict["does"]
    if verdict.get("yields"):
        run.add(actor, "yield", target=actor, changes=[{"who": actor.id, "do": "surrender"}])

    struck = Counter()

    def roll(check: dict) -> bool | None:
        person = scene.by_name(check["character"])
        if check["kind"] == "attack":
            struck[person.id] += 1
            if struck[person.id] > (most := blows_at_once(person)):
                if struck[person.id] == most + 1:
                    run.add(person, "no target", name=f"{person.name} has no time for more blows.")
                return None
            entry = run.strike(person, scene.by_name(check["target"]), check["weapon"],
                               edge=check.get("edge", 0), finish=check.get("finish", False))
        else:
            entry = run.test(person, check)
            if entry and check.get("search"):
                sought = [i["fact"] for i in verdict["reveals"] if i["check"] == check["id"]]
                entry["search"] = {"by": person.id, "at": scene.location, "facts": sought}
                if any((person.id, fact) in scene.searched for fact in sought):
                    # Nobody rolls until it works. A good roll finds nothing then, as it does
                    # where nothing is hidden, so it gives nothing away.
                    return False
        return entry and entry["success"]

    if verdict.get("potion"):
        run.drink(verdict["potion"])
    if verdict.get("spell"):
        run.cast(verdict["spell"])
    results = {check["id"]: roll(check) for check in verdict["checks"]}
    for blow in verdict.get("dropped", ()):
        run.add(scene.by_name(blow["character"]), "no target", name=blow["text"])

    def earned(item: dict) -> bool:
        if item["when"] == "always":
            return True
        success = results.get(item["check"])
        return success is not None and success == (item["when"] == "success")

    for item in verdict["reveals"]:
        if earned(item) and item["fact"] not in outcome["facts"]:
            outcome["facts"].append(item["fact"])
    if (item := verdict.get("item")) and earned(item):
        outcome["item"] = {key: item[key] for key in ("change", "name", "who", "id", "to")}
        outcome["item"] |= {key: item[key] for key in ("amount", "had", "keeps") if key in item}
        outcome["item"]["holder"] = scene.by_name(item["who"]).id
        outcome["item"]["to_id"] = scene.by_name(item["to"]).id if item["to"] else None
    return conclude(run, actor, verdict, earned, then)


def conclude(run: Run, actor: Person, verdict: dict, earned=lambda _item: True, then=None) -> dict:
    """What follows once the player's action is rolled: who comes along and who waits there, who
    strikes back, the fight, and time."""
    scene, outcome = run.scene, run.outcome
    _take_along(run, verdict.get("along"))
    if verdict["move"] is not None and earned(verdict["move"]):
        if run.tally.has(actor, "grappled", "restrained"):
            run.add(actor, "held")
        else:
            outcome["move_to"] = verdict["move"]["place"]
    for item in verdict["appears"]:
        # Someone attacked where the party just was does not travel along.
        if item.get("was_here") and outcome["move_to"]:
            continue
        if earned(item) and item["character"] not in outcome["appears"]:
            outcome["appears"].append(item["character"])
            outcome["ids"][item["character"]] = scene.by_name(item["character"]).id
    # Small models forget who waits at a place, so the records decide.
    for person in scene.people if outcome["move_to"] else []:
        hidden = person.lurks or (person.here and not person.visible)
        if person.party or hidden or person.name in outcome["appears"] + outcome["along"]:
            continue
        waits_at = scene.location if person.visible else person.place
        if same_area(outcome["move_to"], waits_at):
            outcome["appears"].append(person.name)
            outcome["ids"][person.name] = person.id

    reaction = verdict["reaction"]
    if reaction is not None:
        person = scene.by_name(reaction["character"])
        # Only an enemy, or someone the party just attacked, strikes back.
        provoked = person.hostile or any(
            entry["target"] == person.name for entry in outcome["rolls"]
        )
        # Words, coming in and other harmless things provoke only whoever has fought the party
        # already, or is written that way. Whoever just guards a place answers.
        if not outcome["rolls"] and not (outcome["move_to"] and person.visible):
            provoked = person.fought or _fierce(str(person.data.get("notes") or ""))
        if run.tally.surrendered(person) or person.along:  # a captive answers blows, and no words
            provoked = any(entry["target"] == person.name and hostile_act(
                entry["kind"], entry.get("inflicts", ""), person) for entry in outcome["rolls"])
        left_behind = outcome["move_to"] and person.name not in outcome["appears"]
        in_view = person.visible or person.name in outcome["appears"]
        target = scene.by_name(reaction["target"])
        if provoked and in_view and not left_behind and not run.tally.down(target):
            run.strike(person, target, reaction["weapon"], reaction=True)
    if then is None or not then(run, actor):  # a fight keeps its own time
        if verdict.get("rest"):
            run.rest(verdict["rest"] == "long")
        else:
            run.time_passes()
        _change_party(run, verdict.get("party_change"), earned)
    _name_newcomers(scene, outcome)
    return outcome


_FIERCE = re.compile(
    r"\b(?:attack|ambush|strike|kill|murder|fight|charge)(?:s|es)?\b|\bon sight\b", re.IGNORECASE)
_TAME = re.compile(
    r"\b(?:not|never|no|nobody|only|unless|if|when|avoids?|refuses?|hates?|afraid|without|\w+n['’]t)\b", re.IGNORECASE)


def _fierce(notes: str) -> bool:
    """Whether the GM's notes say that somebody strikes first. "Never attacks" does not."""
    return any(_FIERCE.search(part) and not _TAME.search(part) for part in re.split(r"[.;!?\n]", notes))


def _take_along(run: Run, wish: dict | None) -> None:
    """Whoever lies unconscious or has given up is in the party's hands: they come along
    from the moment somebody says so, until somebody lets them go."""
    outcome, tally = run.outcome, run.tally
    for person in run.scene.visible:
        # Whoever came to in this turn was in their hands when it began.
        if person.party or not (person.down or tally.down(person) or tally.surrendered(person)):
            if not person.party and wish and person.id in wish["takes"]:
                outcome["not_along"].append(person.name)
                outcome["ids"][person.name] = person.id
            continue
        had = bool(tally.state[person.id].get("along"))
        has = person.id in wish["takes"] or (had and person.id not in wish["leaves"]) if wish else had
        if has != had:
            change = {"who": person.id, "do": "along", "on": has}
            tally.apply(change)
            outcome["ticks"].append(change)
        if has and not (tally.down(person) or tally.surrendered(person)):
            # Healed or awake again, a captive is still a captive, and nobody's enemy in a fight.
            change = {"who": person.id, "do": "surrender"}
            tally.apply(change)
            outcome["ticks"].append(change)
        if has or had:
            outcome["along" if has else "let_go"].append(person.name)
            outcome["ids"][person.name] = person.id


def _change_party(run: Run, wish: dict | None, earned) -> None:
    """Settled before the story. Whoever cannot join only declines: why is a secret."""
    person = wish and run.scene.by_name(wish["person"])
    if not person or not person.seen:
        return
    outcome, joins = run.outcome, wish["change"] == "joins"
    struck = any(
        entry["target"] == person.name
        and hostile_act(entry["kind"], entry.get("inflicts", ""), person)
        for entry in outcome["rolls"]
    )
    if not wish["why_not"] and earned(wish) and not (joins and (struck or run.tally.down(person))):
        change = wish["change"]
    else:
        change = "declines" if joins else "stays"
    outcome["party_change"] = {"person": person.name, "id": person.id, "change": change}
    outcome["ids"][person.name] = person.id
    if change == "joins":  # a companion walks beside them, and is no captive any more
        for key in ("appears", "along", "let_go", "not_along"):
            outcome[key] = [name for name in outcome[key] if name != person.name]


def lie_still(scene: Scene, actor: Person, rng: random.Random) -> dict:
    """The turn of somebody who cannot act: a death save, or waking up in time."""
    run = Run(scene, rng)
    if not run.tally.down(actor):
        run.time_passes()
        return run.outcome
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
    if kind == "resist":
        return f"{entry['name']} against {entry['target']}"
    if kind == "burst":
        return f"{entry['weapon']} on {entry['target']}"
    if kind == "struggle":
        return "tries to get free"
    if kind == "shake off":
        return f"{entry['ability'].upper()} saving throw to stop being {entry['name']}"
    if kind == "over":
        return f"no longer {entry['name']}"
    if kind == "focus":
        return f"concentrates on {entry['name']}"
    return {"death save": "death saving throw", "wake": "comes to", "yield": "surrenders",
            "initiative": "strikes first", "fight over": "The fight is over",
            "held": "is held fast and cannot leave"}.get(kind, entry.get("name", ""))


def _name_newcomers(scene: Scene, outcome: dict) -> None:
    """The referee counts hidden goblins as well. The players' first is "Goblin"."""
    taken = {person.name.casefold() for person in scene.people if person.seen}
    names = {}
    for name, person_id in outcome["ids"].items():
        person = scene.by_id(person_id)
        names[name] = name if person.seen else free_name(person.sheet_name, taken)
    outcome["ids"] = {names[name]: person_id for name, person_id in outcome["ids"].items()}
    for key in ("appears", "along", "let_go", "not_along"):
        outcome[key] = [names[name] for name in outcome[key]]
    for entry in outcome["rolls"]:
        entry["character"] = names.get(entry["character"], entry["character"])
        entry["target"] = names.get(entry["target"], entry["target"])
        entry["label"] = _label(entry)
        if entry["kind"] == "initiative":
            entry["totals"] = {names.get(n, n): total for n, total in entry["totals"].items()}


def _shown(roll: dict) -> str:
    """The die with everything that is added to it."""
    if not roll["d20"]:
        return "helpless"
    both = ""
    if roll.get("edge"):
        word = "advantage" if roll["edge"] > 0 else "disadvantage"
        both = f" ({roll['dice'][0]} and {roll['dice'][1]}, {word})"
    blessing = f" {roll['blessing']:+d} (blessed)" if roll.get("blessing") else ""
    return f"d20 {roll['d20']}{both} {roll['bonus']:+d}{blessing} = {roll['total']}"


def dice_line(roll: dict) -> str:
    """What the players see: die, bonus and result, never the number to beat."""
    who = roll["character"]
    if roll["kind"] == "heal":
        to = "" if roll["target"] == who else f" for {roll['target']}"
        back = "too late" if roll.get("end") == TOO_LATE else f"{roll['amount']} hit points back"
        return f"{who}: {roll['label']}{to} — {back}"
    damage = f"{roll['damage']} {roll.get('damage_type', '')} damage".replace("  ", " ")
    if roll["kind"] == "cast":
        return f"{who}: casts {roll['name']}" + (f" (level {roll['slot']} slot)" if roll["slot"] else "")
    if roll["kind"] in ("effect", "raise"):
        return f"{who}: {roll['name']} on {roll['target']}"
    if roll["kind"] == "burst":
        return f"{who}: {roll['label']} — {damage}"
    if roll["kind"] == "rest":
        back = f" — {roll['dice']} hit dice, {roll['amount']} hit points back" if roll["dice"] else ""
        return f"{who}: {roll['name']}{back}"
    if roll["kind"] == "resist":
        return (
            f"{roll['target']}: {roll['ability'].upper()} saving throw against {roll['name']} — "
            f"{_shown(roll)} — "
            f"{'success' if roll['success'] else 'failure'}"
            + (f", {damage}" if roll["damage"] else "")
        )
    if roll["kind"] == "wake":
        return f"{who}: comes to with 1 hit point"
    if roll["kind"] == "death save":
        how = "success" if roll["success"] else "failure"
        if roll["d20"] in (1, 20):
            how = "two failures" if roll["d20"] == 1 else "back up with 1 hit point"
        return f"{who}: {roll['label']} — d20 {roll['d20']} — {how}"
    if roll["kind"] in ("fight over", "no target"):
        return roll["label"]
    if roll["kind"] == "initiative":
        others = ", ".join(f"{name} {total}" for name, total in roll["totals"].items())
        return f"Initiative: {who} {roll['label']}, then {others}"
    if roll["kind"] in ("over", "held", "yield"):
        return f"{who}: {roll['label']}"
    on = f" on {roll['target']}" if roll["kind"] != "attack" and roll["target"] else ""
    text = f"{who}: {roll['label']}{on} — {_shown(roll)}"
    if roll["kind"] != "attack":
        return f"{text} — {'success' if roll['success'] else 'failure'}"
    if not roll["success"]:
        return f"{text} — miss"
    return f"{text} — {'critical hit' if roll['critical'] else 'hit'}, {damage}"


def condition(hp: int | None, hp_max: int | None) -> str:
    """How hurt someone looks, without giving their hit points away."""
    if hp is None or not hp_max:
        return ""
    if hp <= 0:
        return "down"
    if hp >= hp_max:
        return "unhurt"
    return "wounded" if hp * 2 > hp_max else "badly wounded"
