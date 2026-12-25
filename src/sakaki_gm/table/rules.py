"""Dice and damage for one turn. No model is involved here.

``resolve`` only works out what happens. It returns plain data, so a turn can be
stored before the story is told and applied afterwards.
"""

from __future__ import annotations

import random
import re

from sakaki_gm.checks import (
    ability_modifier,
    parse_damage_expression,
    resolve_attack_ability_mod,
)
from sakaki_gm.skill_db import skill_bonus
from sakaki_gm.table.store import Person, Scene, free_name, same_area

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


def resolve(scene: Scene, actor: Person, verdict: dict, rng: random.Random) -> dict:
    """Roll everything the referee asked for, the player's action first."""
    outcome = {
        "possible": verdict["possible"],
        "refusal": "",
        "rolls": [],
        "damage": {},
        "facts": [],
        "appears": [],
        "move_to": "",
        # Names are for reading. A rename while the turn waits must not matter.
        "ids": {},
    }
    if not verdict["possible"]:
        outcome["refusal"] = _SENTENCES[verdict["reason"]].format(name=actor.name)
        return outcome

    left = {p.id: p.hp for p in scene.people}

    def is_down(person: Person) -> bool:
        return left[person.id] is not None and left[person.id] <= 0

    def roll(check: dict, reaction: bool) -> bool | None:
        person = scene.by_name(check["character"])
        if is_down(person):
            return None
        entry = {
            "character": person.name,
            "kind": check["kind"],
            "reaction": reaction,
            "target": "",
            "damage_to": None,
        }
        if check["kind"] == "attack":
            target = scene.by_name(check["target"])
            if is_down(target):
                return None
            entry.update(_attack(rng, person, target, check["weapon"]))
            entry["target"] = target.name
            entry["label"] = f"attack on {target.name} ({entry['weapon']})"
            outcome["ids"][target.name] = target.id
            entry["damage_to"] = target.id if entry["damage"] else None
            if entry["damage"]:
                outcome["damage"][str(target.id)] = (
                    outcome["damage"].get(str(target.id), 0) + entry["damage"]
                )
                if left[target.id] is not None:
                    left[target.id] -= entry["damage"]
                entry["target_falls"] = is_down(target)
        else:
            entry["label"], result = _test(rng, person, check)
            entry.update(result)
        outcome["rolls"].append(entry)
        return entry["success"]

    results = {check["id"]: roll(check, False) for check in verdict["checks"]}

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
    # Small models forget who waits at a place, so the records decide.
    for person in scene.people if outcome["move_to"] else []:
        hidden = person.lurks or (person.here and not person.visible)
        if person.party or hidden or person.name in outcome["appears"]:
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
        left_behind = outcome["move_to"] and person.name not in outcome["appears"]
        in_view = person.visible or person.name in outcome["appears"]
        if provoked and in_view and not left_behind:
            roll(reaction, True)
    _name_newcomers(scene, outcome)
    return outcome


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
        if entry["kind"] == "attack":
            entry["target"] = names[entry["target"]]
            entry["label"] = f"attack on {entry['target']} ({entry['weapon']})"


def dice_line(roll: dict) -> str:
    """What the players see: die, bonus and result, never the number to beat."""
    text = (
        f"{roll['character']}: {roll['label']} — "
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
