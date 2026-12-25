"""Spells and spell slots: only the facts that code needs to roll.

The numbers are plain game facts, written down here in a form of our own. What a
spell looks like is up to the story. A spell that is not in the list can still be
cast when the campaign's catalog knows its level: it uses a slot, and the story
tells what comes of it, but nobody is hurt or healed.
"""

from __future__ import annotations

import re

from sakaki_gm.checks import ability_modifier
from sakaki_gm.spell_db import find_spell_names_in_text, get_character_spells


def _spell(level: int, how: str = "", dice: str = "", kind: str = "", **more) -> dict:
    """``how`` is "attack", "auto", "heal", "raise", "bless", or the saving throw's ability.

    ``more`` a higher slot adds, ``many`` targets, ``shots`` for several rolls,
    ``half`` damage after a saving throw, ``adds`` the caster's modifier, ``gives``
    a condition, ``keeps`` for concentration, ``cures`` conditions, ``near`` for a
    touch, ``rounds`` the condition lasts, ``again`` for a new save every turn,
    ``breaks`` when damage ends the condition.
    """
    return {
        "level": level, "how": how, "dice": dice, "kind": kind, "more": "", "many": 1,
        "shots": 1, "half": False, "adds": False, "gives": "", "keeps": False, "cures": (),
        "near": False, "rounds": 10, "again": False, "breaks": False, **more,
    }


# "many" for an area is how many people it can reasonably catch.
SPELLS = {
    # Cantrips. Their dice grow at levels 5, 11 and 17.
    "Acid Splash": _spell(0, "dex", "1d6", "acid", many=2),
    "Chill Touch": _spell(0, "attack", "1d8", "necrotic"),
    "Eldritch Blast": _spell(0, "attack", "1d10", "force"),
    "Fire Bolt": _spell(0, "attack", "1d10", "fire"),
    "Poison Spray": _spell(0, "con", "1d12", "poison"),
    "Produce Flame": _spell(0, "attack", "1d8", "fire"),
    "Ray of Frost": _spell(0, "attack", "1d8", "cold"),
    "Sacred Flame": _spell(0, "dex", "1d8", "radiant"),
    "Shocking Grasp": _spell(0, "attack", "1d8", "lightning", near=True),
    "Thorn Whip": _spell(0, "attack", "1d6", "piercing", near=True),
    "Vicious Mockery": _spell(0, "wis", "1d4", "psychic"),
    # Level 1
    "Bless": _spell(1, "bless", many=3, gives="blessed", keeps=True),
    "Burning Hands": _spell(1, "dex", "3d6", "fire", more="1d6", many=3, half=True),
    "Chromatic Orb": _spell(1, "attack", "3d8", "fire", more="1d8"),
    "Color Spray": _spell(1, "con", many=3, gives="blinded", rounds=1),
    "Cure Wounds": _spell(1, "heal", "1d8", more="1d8", adds=True),
    "Dissonant Whispers": _spell(1, "wis", "3d6", "psychic", more="1d6", half=True),
    "Entangle": _spell(1, "str", many=3, gives="restrained", keeps=True, again=True),
    "Faerie Fire": _spell(1, "dex", many=3, gives="outlined", keeps=True),
    "Guiding Bolt": _spell(1, "attack", "4d6", "radiant", more="1d6"),
    "Healing Word": _spell(1, "heal", "1d4", more="1d4", adds=True),
    "Hellish Rebuke": _spell(1, "dex", "2d10", "fire", more="1d10", half=True),
    "Inflict Wounds": _spell(1, "attack", "3d10", "necrotic", more="1d10", near=True),
    "Magic Missile": _spell(1, "auto", "1d4+1", "force", shots=3),
    "Ray of Sickness": _spell(1, "attack", "2d8", "poison", more="1d8", gives="poisoned", rounds=1),
    "Shield of Faith": _spell(1, "bless", gives="shielded", keeps=True),
    "Sleep": _spell(1, "wis", many=3, gives="unconscious", breaks=True),
    "Thunderwave": _spell(1, "con", "2d8", "thunder", more="1d8", many=3, half=True),
    "Witch Bolt": _spell(1, "attack", "1d12", "lightning", more="1d12"),
    # Level 2
    "Acid Arrow": _spell(2, "attack", "4d4", "acid", more="1d4"),
    "Aid": _spell(2, "heal", "5", more="5", many=3),
    "Blindness/Deafness": _spell(2, "con", gives="blinded", again=True),
    "Cloud of Daggers": _spell(2, "auto", "4d4", "slashing", more="2d4"),
    "Heat Metal": _spell(2, "auto", "2d8", "fire", more="1d8"),
    "Hold Person": _spell(2, "wis", gives="stunned", keeps=True, again=True),
    "Lesser Restoration": _spell(2, "bless", cures=("blinded", "poisoned")),
    "Moonbeam": _spell(2, "con", "2d10", "radiant", more="1d10", half=True),
    "Prayer of Healing": _spell(2, "heal", "2d8", more="1d8", many=6, adds=True),
    "Scorching Ray": _spell(2, "attack", "2d6", "fire", shots=3),
    "Shatter": _spell(2, "con", "3d8", "thunder", more="1d8", many=3, half=True),
    "Spiritual Weapon": _spell(2, "attack", "1d8", "force", adds=True, near=True),
    "Web": _spell(2, "dex", many=3, gives="restrained", keeps=True, again=True),
    # Level 3
    "Call Lightning": _spell(3, "dex", "3d10", "lightning", more="1d10", many=2, half=True),
    "Fear": _spell(3, "wis", many=4, gives="frightened", keeps=True, again=True),
    "Fireball": _spell(3, "dex", "8d6", "fire", more="1d6", many=6, half=True),
    "Hypnotic Pattern": _spell(3, "wis", many=6, gives="stunned", keeps=True,
                               breaks=True),
    "Lightning Bolt": _spell(3, "dex", "8d6", "lightning", more="1d6", many=4, half=True),
    "Mass Healing Word": _spell(3, "heal", "1d4", more="1d4", many=6, adds=True),
    "Revivify": _spell(3, "raise"),
    "Spirit Guardians": _spell(3, "wis", "3d8", "radiant", more="1d8", many=4, half=True),
    "Stinking Cloud": _spell(3, "con", many=4, gives="poisoned", keeps=True, again=True),
    "Vampiric Touch": _spell(3, "attack", "3d6", "necrotic", more="1d6", near=True),
    # Level 4
    "Blight": _spell(4, "con", "8d8", "necrotic", more="1d8", half=True),
    "Ice Storm": _spell(4, "dex", "2d8+4d6", "cold", more="1d8", many=6, half=True),
    "Phantasmal Killer": _spell(4, "wis", "4d10", "psychic", more="1d10", gives="frightened",
                                keeps=True, again=True),
    "Wall of Fire": _spell(4, "dex", "5d8", "fire", more="1d8", many=4, half=True),
    # Level 5
    "Cloudkill": _spell(5, "con", "5d8", "poison", more="1d8", many=4, half=True),
    "Cone of Cold": _spell(5, "con", "8d8", "cold", more="1d8", many=6, half=True),
    "Flame Strike": _spell(5, "dex", "8d6", "radiant", more="1d6", many=4, half=True),
    "Greater Restoration": _spell(5, "bless", cures=("blinded", "poisoned", "stunned")),
    "Hold Monster": _spell(5, "wis", gives="stunned", keeps=True, again=True),
    "Insect Plague": _spell(5, "con", "4d10", "piercing", more="1d10", many=4, half=True),
    "Mass Cure Wounds": _spell(5, "heal", "3d8", more="1d8", many=6, adds=True),
    "Raise Dead": _spell(5, "raise"),
}

HARMFUL = frozenset({"attack", "auto", "str", "dex", "con", "int", "wis", "cha"})


def facts(name: str, level: int = 0) -> dict:
    """What code knows about a spell. ``level`` is the catalog's, for the others."""
    known = next((s for key, s in SPELLS.items() if key.casefold() == name.casefold()), None)
    return known or _spell(level)


def harms(name: str) -> bool:
    return facts(name)["how"] in HARMFUL


def _level(value) -> int:
    try:
        return max(0, min(9, int(value)))
    except (TypeError, ValueError):
        return 0


def catalog(db) -> dict[str, int]:
    """Every spell this campaign has a name for, with its level."""
    names = {name: spell["level"] for name, spell in SPELLS.items()}
    lower = {name.casefold(): name for name in names}
    for row in db.execute("SELECT name, level FROM campaign_spells ORDER BY id"):
        if row["name"].casefold() not in lower:
            names[row["name"]] = _level(row["level"])
    return names


def known_spells(db, person_id: int, data: dict, names: dict[str, int]) -> dict[str, int]:
    """The spells somebody can cast: their spellbook, and what their sheet names."""
    lower = {name.casefold(): name for name in names}
    found = {
        lower[row["name"].casefold()]
        for row in get_character_spells(db, person_id)
        if row["known"] and row["name"].casefold() in lower
    }
    text = data.get("spells")
    if text:
        found.update(find_spell_names_in_text(text if isinstance(text, str) else str(text), list(names)))
    return {name: names[name] for name in sorted(found, key=lambda n: (names[n], n))}


# --- classes and slots ----------------------------------------------------------

_FULL = ("bard", "cleric", "druid", "sorcerer", "wizard")
_HALF = ("paladin", "ranger", "artificer")
_OTHERS = ("barbarian", "fighter", "monk", "rogue", "warlock")
_ABILITY = {
    "wizard": "int", "artificer": "int", "fighter": "int", "rogue": "int",
    "cleric": "wis", "druid": "wis", "ranger": "wis",
}
_HIT_DICE = {"barbarian": 12, "fighter": 10, "paladin": 10, "ranger": 10, "sorcerer": 6, "wizard": 6}

# Slots of spell level 1, 2, 3 ... for each level of a full caster.
_SLOTS = (
    "2", "3", "42", "43", "432", "433", "4331", "4332", "43331", "43332", "433321", "433321",
    "4333211", "4333211", "43332111", "43332111", "433321111", "433331111", "433332111",
    "433332211",
)


def level_of(data: dict) -> int:
    """The level on the sheet, or what the class says, as in "Wizard 5"."""
    match = re.search(r"\d+", str(data.get("level") or ""))
    if match:
        return max(1, min(20, int(match[0])))
    numbers = re.findall(r"\d+(?![\de])", str(data.get("class") or data.get("char_class") or ""))
    return max(1, min(20, sum(map(int, numbers))))


def classes(data: dict) -> dict[str, int]:
    """Class levels, also from texts like "Fighter 1 / Wizard 4"."""
    text = str(data.get("class") or data.get("char_class") or "").casefold()
    found = {name: text.index(name) for name in (*_FULL, *_HALF, *_OTHERS) if name in text}
    if len(found) == 1:
        return {next(iter(found)): level_of(data)}
    result = {}
    for name in sorted(found, key=found.get):
        number = re.match(r"\D{0,30}?(\d+)", text[found[name] + len(name):].split("/")[0])
        result[name] = max(1, min(20, int(number[1]))) if number else 1
    return result


def casting_ability(data: dict) -> str:
    """The first class that casts decides."""
    names = list(classes(data))
    first = next((n for n in names if n not in ("barbarian", "monk", "fighter", "rogue")), None)
    return _ABILITY.get(first or (names[0] if names else ""), "cha")


def casting_modifier(data: dict) -> int:
    return ability_modifier(data.get(casting_ability(data))) or 0


def slots(data: dict) -> dict[int, int]:
    """How many slots of each level a rested character has."""
    levels = classes(data)
    caster = sum(levels.get(name, 0) for name in _FULL)
    half = sum(levels.get(name, 0) for name in _HALF)
    if sum(name in levels for name in (*_FULL, *_HALF)) > 1:
        caster += half // 2
    elif half > 1 or "artificer" in levels:
        caster += (half + 1) // 2  # paladins and rangers start at level 2
    text = " ".join(str(data.get(k) or "") for k in ("class", "subclass", "archetype", "features"))
    if re.search(r"eldritch knight|arcane trickster", text, re.IGNORECASE):
        third = max(levels.get("fighter", 0), levels.get("rogue", 0))
        caster += (third + 2) // 3 if third >= 3 else 0
    if not levels:
        caster = level_of(data)  # a class of the campaign's own, such as "Witch"
    result = {
        level: int(count)
        for level, count in enumerate(_SLOTS[min(caster, 20) - 1] if caster else "", 1)
    }
    if pact := levels.get("warlock", 0):
        count = 1 if pact == 1 else 2 if pact < 11 else 3 if pact < 17 else 4
        level = min(5, (pact + 1) // 2)
        result[level] = result.get(level, 0) + count
    return result


def slots_left(data: dict, state: dict) -> dict[int, int]:
    used = state.get("slots") or {}
    return {level: max(0, count - used.get(str(level), 0)) for level, count in slots(data).items()}


def rests_quickly(data: dict) -> bool:
    """Only a warlock's slots come back after a short rest."""
    return list(classes(data)) == ["warlock"]


def hit_die(data: dict) -> int:
    return _HIT_DICE.get(next(iter(classes(data)), ""), 8)


def dice_for(name: str, slot: int, caster_level: int, level: int = 0) -> tuple[str, int]:
    """Dice for each roll, and how many rolls, with this slot and at this level."""
    spell = facts(name, level)
    dice, shots = spell["dice"], spell["shots"]
    if spell["level"] == 0:
        grown = 1 + sum(caster_level >= step for step in (5, 11, 17))
        if name == "Eldritch Blast":
            return dice, grown
        return re.sub(r"^\d+", str(grown), dice), shots
    above = max(0, slot - spell["level"])
    if spell["shots"] > 1:
        return dice, shots + above
    return dice + f"+{spell['more']}" * above if spell["more"] else dice, shots
