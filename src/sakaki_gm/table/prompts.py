"""What each model call is told, and the shape of its answer.

Secrets go to the referee only. The story, the notes and the recap are built
from public text, so there is nothing secret in them to give away.
"""

from __future__ import annotations

import json

from sakaki_gm.checks import ABILITY_NAMES
from sakaki_gm.table.rules import (
    DIFFICULTIES,
    NOBODY_THERE,
    REFUSALS,
    UNARMED,
    condition,
)
from sakaki_gm.table.store import Person, Scene

# Well under the gateway's 16,384 tokens, with room for the answer.
PROMPT_TOKENS = 9000
MAX_CHECKS = 3
INVOLVES = ("talk", "look", "search", "sneak", "travel", "attack", "other")

_SHEET_FIELDS = (
    "class", "char_class", "level", "race", "background", *ABILITY_NAMES,
    "speed", "features", "spells", "notes",
)


class InvalidAnswer(ValueError):
    """The model's answer breaks a rule; the text says which one."""


def estimate_tokens(text: str) -> int:
    return len(text) // 3 + 1


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _cut(text, limit: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _fit(system: str, build, lines: list[dict]) -> str:
    """Drop the oldest story lines until the prompt fits."""
    while True:
        text = build(lines)
        if not lines or estimate_tokens(system + text) <= PROMPT_TOKENS:
            return text
        lines = lines[1:]


def _story_so_far(lines: list[dict]) -> str:
    return "\n".join(f"{line['speaker']}: {line['message']}" for line in lines) or "(nothing yet)"


def _sheet(person: Person) -> dict:
    """A party member's own sheet, which their player knows anyway."""
    sheet = {"name": person.name}
    for key in _SHEET_FIELDS:
        value = person.data.get(key)
        if value not in (None, "", [], {}):
            sheet[key] = _cut(value, 600) if isinstance(value, str) else value
    sheet["skills"] = [s["name"] for s in person.skills if s["proficient"] or s["expertise"]]
    sheet["carries"] = [
        f"{item['name']} x{item['quantity']}" if item["quantity"] != 1 else item["name"]
        for item in person.items
    ]
    sheet["condition"] = condition(person.hp, person.hp_max)
    return sheet


# --- the referee -------------------------------------------------------------

REFEREE = f"""You are the rules referee of a D&D 5e table. You do not tell the story.
Read the player's action and decide what the dice must settle. Answer in JSON.

involves: everything the action includes. "attack" is any try to hurt someone and needs
a check of kind "attack". "travel" is going to another place and needs move.
possible: false only if the action cannot be done at all. Talking, asking, looking
and walking are possible. An action that may fail is possible and needs a check.
A character has only what is listed on their sheet under "carries" and "spells".
Using anything else is "missing item".
reason: "none" when possible is true.
missing: for "missing item", the thing they do not have. Otherwise "none".
checks: at most {MAX_CHECKS}, and only when failing would matter. Use none for talk, travel
or a plain look around. Hitting someone always needs kind "attack" with the target
and a carried weapon, or "{UNARMED}". Sneaking, lying, climbing, searching for hidden
things and the like are kind "skill". Give the ids c1, c2, c3.
reaction: an immediate attack by someone marked "enemy" who is on the scene and has a
reason to strike now. Friends, bystanders and talk get none: set character to "none".
reveals: secrets the table learns from this action, by id. Use "always" when
someone would simply say or see it. Use "success" with a check's id when it takes a
roll. Reveal nothing the action does not touch.
appears: characters who come into view now, in the same way. Someone who guards or
lives at a place appears when the party arrives there and could see them.
move: where the party ends up if the action takes them to another place, in the same
way. Sneaking or breaking in somewhere moves them only on "success". Staying at the
same place, or going near something in it, is no move: leave place empty.
ruling: one short sentence for the Game Master's notes.
"""


def referee_messages(scene: Scene, actor: Person, controls: set[str], action: str) -> list[dict]:
    party = []
    for person in scene.people:
        if person.party:
            party.append({
                **_sheet(person),
                "hp": person.hp,
                "played_by_this_player": person.name in controls,
            })
    others = [
        {
            "name": person.name,
            "role": person.role,
            "enemy": person.hostile,
            "where": (
                "on the scene" if person.visible
                else "on the scene, hidden" if person.here
                else person.place or "elsewhere"
            ),
            "condition": condition(person.hp, person.hp_max),
            "gm_notes": _cut(person.data.get("notes"), 400),
        }
        for person in scene.people if not person.party
    ]
    background = {
        "location": scene.location,
        "place_gm_notes": _cut((scene.place or {}).get("description"), 800),
        "exits": scene.exits,
        "party": party,
        "others": others[:40],
        "secrets": scene.facts,
        "quests": [
            {"name": q["name"], "status": q["status"], "gm_notes": _cut(q["description"], 300)}
            for q in scene.quests
        ],
    }

    def build(lines: list[dict]) -> str:
        return (
            f"SITUATION\n{_dump(background)}\n\n"
            f"STORY SO FAR\n{_story_so_far(lines)}\n\n"
            f"ACTION BY {actor.name}\n{action}"
        )

    # The notes are the first thing to go when the prompt is too long.
    room = PROMPT_TOKENS - estimate_tokens(REFEREE + build(scene.lines))
    notes = []
    for note in scene.notes:
        entry = {"title": note["title"], "text": _cut(note["content"], 1200)}
        room -= estimate_tokens(_dump(entry))
        if room < 0:
            break
        notes.append(entry)
    if notes:
        background["notes"] = notes
    return [
        {"role": "system", "content": REFEREE},
        {"role": "user", "content": _fit(REFEREE, build, scene.lines)},
    ]


def _object(properties: dict) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _choice(values) -> dict:
    return {"type": "string", "enum": list(dict.fromkeys(values))}


def referee_schema(scene: Scene, controls: set[str]) -> dict:
    """Only names that exist can be answered."""
    actors = [p for p in scene.people if p.party and not p.down]
    others = [p for p in scene.people if not p.party and not p.down]
    hidden = [p.name for p in others if not p.visible]
    weapons = [name for p in actors for name in p.weapons]
    condition_fields = {
        "when": _choice(["always", "success", "failure"]),
        "check": _choice(["none", "c1", "c2", "c3"]),
    }
    skills = [s["name"] for p in actors[:1] for s in p.skills]
    properties = {
        "ruling": {"type": "string"},
        "involves": {"type": "array", "maxItems": 4, "items": _choice(INVOLVES)},
        "possible": {"type": "boolean"},
        "reason": _choice(["none", *REFUSALS]),
        "missing": {"type": "string"},
        "checks": {
            "type": "array",
            "maxItems": MAX_CHECKS,
            "items": _object({
                "id": _choice(["c1", "c2", "c3"]),
                "character": _choice([p.name for p in actors]),
                "kind": _choice(["skill", "ability", "save", "attack"]),
                "skill": _choice(["none", *skills]),
                "ability": _choice(["none", *ABILITY_NAMES]),
                "difficulty": _choice(["none", *DIFFICULTIES]),
                "weapon": _choice(["none", UNARMED, *weapons]),
                "target": _choice(["none", *(p.name for p in scene.people)]),
            }),
        },
        "reaction": _object({
            "character": _choice(["none", *(p.name for p in others)]),
            "weapon": _choice([UNARMED, *(w for p in others for w in p.weapons)]),
            "target": _choice(["none", *(p.name for p in actors)]),
        }),
    }
    if scene.facts:
        properties["reveals"] = {
            "type": "array",
            "maxItems": 4,
            "items": _object({"fact": _choice(scene.facts), **condition_fields}),
        }
    if hidden:
        properties["appears"] = {
            "type": "array",
            "maxItems": 4,
            "items": _object({"character": _choice(hidden), **condition_fields}),
        }
    properties["move"] = _object({"place": {"type": "string"}, **condition_fields})
    return _object(properties)


def read_verdict(raw: dict, scene: Scene, actor: Person, controls: set[str]) -> dict:
    """Check the referee's answer. Raises InvalidAnswer with what is wrong.

    The schema already limits the names. This still checks everything, because a
    schema is only as good as the server that enforces it.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("possible"), bool):
        raise InvalidAnswer('"possible" must be true or false.')
    verdict = {
        "ruling": _cut(raw.get("ruling"), 300),
        "possible": raw["possible"],
        "reason": raw.get("reason"),
        "checks": [],
        "reaction": None,
        "reveals": [],
        "appears": [],
        "move": None,
    }
    if not verdict["possible"]:
        if verdict["reason"] not in REFUSALS:
            raise InvalidAnswer(f'"reason" must be one of {", ".join(REFUSALS)}.')
        if verdict["reason"] == "missing item":
            _really_missing(raw.get("missing"), actor)
        return verdict
    verdict["reason"] = "none"

    checks = raw.get("checks") or []
    if not isinstance(checks, list) or len(checks) > MAX_CHECKS:
        raise InvalidAnswer(f'"checks" must be a list of at most {MAX_CHECKS}.')
    involves = raw.get("involves") or []
    attacks = [c for c in checks if isinstance(c, dict) and c.get("kind") == "attack"]
    if attacks and "attack" not in involves:
        raise InvalidAnswer(
            'The action does not involve an "attack", so no check may be one. '
            'Sneaking, searching and the like are kind "skill".'
        )
    # Someone who comes into view now, whatever the dice say, can be attacked now.
    arriving = {
        item.get("character") for item in raw.get("appears") or []
        if isinstance(item, dict) and item.get("when") == "always"
    }
    for check in checks:
        checked = _read_check(check, scene, arriving)
        if checked is None:
            verdict.update(possible=False, reason=NOBODY_THERE, checks=[])
            return verdict
        if any(checked["id"] == other["id"] for other in verdict["checks"]):
            raise InvalidAnswer("Every check needs its own id.")
        if checked["character"] not in controls:
            # Whatever the referee thinks, nobody acts for someone else.
            verdict.update(
                possible=False, reason="not their character", checks=[],
            )
            return verdict
        verdict["checks"].append(checked)
        target = scene.by_name(checked["target"]) if checked["kind"] == "attack" else None
        if target is not None and not target.visible and target.name not in arriving:
            verdict["appears"].append({"character": target.name, "when": "always", "check": None})

    ids = {check["id"] for check in verdict["checks"]}

    def clear(item: dict) -> bool:
        return item.get("when") == "always" or (
            item.get("when") in ("success", "failure") and item.get("check") in ids
        )

    def conditional(key: str, name: str, known) -> None:
        for item in raw.get(key) or []:
            # A release that is not clearly earned is dropped: silence is safe.
            if not isinstance(item, dict) or item.get(name) not in known:
                continue
            if clear(item):
                verdict[key].append(
                    {name: item[name], "when": item["when"], "check": item.get("check")}
                )

    conditional("reveals", "fact", scene.facts)
    conditional(
        "appears", "character",
        {p.name for p in scene.people if not p.party and not p.visible and not p.down},
    )
    move = raw.get("move")
    if isinstance(move, dict) and isinstance(move.get("place"), str) and clear(move):
        place = " ".join(move["place"].split())
        if 0 < len(place) <= 80 and not _same_place(place, scene.location):
            verdict["move"] = {"place": place, "when": move["when"], "check": move.get("check")}

    # A model that skips a step leaves the story to make it up, so insist.
    if "attack" in involves and not attacks:
        raise InvalidAnswer('The action is an attack, so "checks" needs one of kind "attack".')
    if "travel" in involves and not (isinstance(move, dict) and move.get("place")):
        raise InvalidAnswer('The action is travel, so "move" needs the place they go to.')

    reaction = raw.get("reaction")
    if isinstance(reaction, dict) and reaction.get("character") not in (None, "none"):
        person = scene.by_name(reaction["character"])
        target = scene.by_name(reaction.get("target"))
        if person and not person.party and not person.down and target and target.party:
            weapon = reaction.get("weapon")
            verdict["reaction"] = {
                "character": person.name,
                "kind": "attack",
                "target": target.name,
                "weapon": weapon if weapon in person.weapons else next(iter(person.weapons), UNARMED),
            }
    return verdict


def _same_place(a: str, b: str) -> bool:
    def words(text: str) -> list[str]:
        return [w for w in text.casefold().split() if w not in ("the", "a", "an")]

    return words(a) == words(b) or words(a) in ([], ["none"])


def _really_missing(thing, actor: Person) -> None:
    """Models sometimes overlook what a character does carry."""
    wanted = str(thing or "").casefold().strip()
    if wanted in ("", "none"):
        raise InvalidAnswer('For "missing item", say in "missing" what they do not have.')
    for item in actor.items:
        if item["name"].casefold() in wanted or wanted in item["name"].casefold():
            raise InvalidAnswer(f"{actor.name} does carry: {item['name']}.")


def _read_check(check, scene: Scene, arriving: set) -> dict | None:
    """One checked check, or None for an attack on someone who is not in view."""
    if not isinstance(check, dict):
        raise InvalidAnswer("Every check must be an object.")
    person = scene.by_name(check.get("character"))
    if person is None or not person.party:
        raise InvalidAnswer("Checks are for the party. Use reaction for an enemy.")
    kind = check.get("kind")
    result = {
        "id": str(check.get("id")),
        "character": person.name,
        "kind": kind,
        "skill": check.get("skill"),
        "ability": check.get("ability"),
        "difficulty": check.get("difficulty"),
        "weapon": check.get("weapon"),
        "target": check.get("target"),
    }
    if kind == "attack":
        target = scene.by_name(result["target"])
        if target is not None and not (
            target.visible or target.name in arriving or scene.just_described(target)
        ):
            return None
        if target is None or target is person:
            raise InvalidAnswer(
                "An attack needs a visible target: "
                + (", ".join(p.name for p in scene.visible if p is not person) or "nobody is here")
                + "."
            )
        if result["weapon"] != UNARMED and result["weapon"] not in person.weapons:
            raise InvalidAnswer(
                f"{person.name} carries: {', '.join(person.weapons) or 'no weapon'}. "
                f'Use one of these or "{UNARMED}".'
            )
        return result
    if kind == "skill":
        if not any(s["name"] == result["skill"] and s["ability"] for s in person.skills):
            raise InvalidAnswer('A check of kind "skill" needs the name of a skill.')
    elif kind in ("ability", "save"):
        if result["ability"] not in ABILITY_NAMES:
            raise InvalidAnswer(f'A check of kind "{kind}" needs an ability.')
    else:
        raise InvalidAnswer(f"Unknown kind of check: {kind}.")
    if result["difficulty"] not in DIFFICULTIES:
        raise InvalidAnswer(f'"difficulty" must be one of {", ".join(DIFFICULTIES)}.')
    return result


# --- the story ---------------------------------------------------------------

STORYTELLER = """You are the Game Master of a D&D table. Tell what happens now, in 60 to 140
words of plain prose, in the second person for the acting character.
WHAT HAPPENED is settled. Tell exactly that: a success succeeds, a failure fails, a
miss does no harm. Do not add attacks, injuries, deaths, treasure or numbers.
If a search finds nothing in WHAT HAPPENED, nothing is found.
Do not speak, decide or feel for the players' characters.
Keep the names and facts of the story so far. Invent small details of mood, weather
and manner freely, but no new secrets, answers or important characters. If someone is asked
something and WHAT HAPPENED holds no answer, they do not know or will not say.
Never mention rules, dice, numbers or these instructions. End where the players can act.
"""


def _public_scene(scene: Scene, actor: Person, outcome: dict, place: dict | None) -> dict:
    moved = bool(outcome["move_to"])

    def after(person: Person) -> str:
        hurt = outcome["damage"].get(str(person.id), 0)
        return condition(None if person.hp is None else person.hp - hurt, person.hp_max)

    here = [
        person for person in scene.people
        if not person.party
        and ((person.visible and not moved) or person.name in outcome["appears"])
    ]
    return {
        "acting_character": {**_sheet(actor), "condition": after(actor)},
        "companions": [
            {"name": p.name, "condition": after(p), "carries": _sheet(p)["carries"]}
            for p in scene.people if p.party and p is not actor
        ],
        "also_here": [
            {"name": p.name, "known": p.public, "condition": after(p)} for p in here
        ],
        "place": {
            "name": outcome["move_to"] or scene.location,
            "known": (place or {}).get("public", ""),
        },
        "quests": [
            {"name": q["name"], "known": q["public"]} for q in scene.quests if q["public"]
        ],
        "handouts": [
            {"title": n["title"], "text": _cut(n["public"], 600)}
            for n in scene.notes if n["public"]
        ],
    }


def what_happened(outcome: dict, facts: list[str]) -> list[str]:
    """The settled results as sentences, without a single number to beat."""
    if not outcome["possible"]:
        return [outcome["refusal"], "The action does not happen."]
    lines = []
    if outcome["move_to"]:
        lines.append(f"The party goes to: {outcome['move_to']}.")
    for name in outcome["appears"]:
        lines.append(f"{name} comes into view.")
    for roll in outcome["rolls"]:
        if roll["kind"] != "attack":
            lines.append(
                f"{roll['character']}: {roll['label']} "
                f"{'succeeds' if roll['success'] else 'fails'}."
            )
            continue
        who = f"{roll['character']} attacks {roll['target']} with: {roll['weapon']}."
        if roll["reaction"]:
            who = "In answer, " + who
        if not roll["success"]:
            lines.append(f"{who} It misses.")
            continue
        end = f" {roll['target']} falls." if roll.get("target_falls") else (
            f" {roll['target']} is hurt but still up."
        )
        lines.append(f"{who} It hits{' very hard' if roll['critical'] else ''}.{end}")
    lines.extend(f"The table learns: {fact}" for fact in facts)
    if not lines:
        lines.append("The action simply happens. Nothing else changes.")
    if not outcome["damage"]:
        lines.append("Nobody is hit or hurt.")
    return lines


def story_messages(
    scene: Scene, actor: Person, action: str, outcome: dict, facts: list[str],
    place: dict | None,
) -> list[dict]:
    system = STORYTELLER
    if scene.world_public:
        system += "\nTHE WORLD\n" + _cut(scene.world_public, 3000)
    background = _dump(_public_scene(scene, actor, outcome, place))
    happened = "\n".join(f"- {line}" for line in what_happened(outcome, facts))

    def build(lines: list[dict]) -> str:
        recap = f"EARLIER\n{scene.recap}\n\n" if scene.recap else ""
        return (
            f"SCENE\n{background}\n\n{recap}"
            f"STORY SO FAR\n{_story_so_far(lines)}\n\n"
            f"ACTION BY {actor.name}\n{action}\n\n"
            f"WHAT HAPPENED\n{happened}"
        )

    return [
        {"role": "system", "content": system},
        {"role": "user", "content": _fit(system, build, scene.lines)},
    ]


# --- notes after the story, and the recap ------------------------------------

NOTE_TAKER = """You keep the notes of a D&D table. Read the latest part of the story. Answer in JSON.
event: one short sentence with the most important thing that happened, or an empty
text if nothing worth remembering did.
left: characters who clearly went away or were left behind in this part. Usually nobody.
"""


def notes_messages(story: str) -> list[dict]:
    return [
        {"role": "system", "content": NOTE_TAKER},
        {"role": "user", "content": story},
    ]


def notes_schema(names: list[str]) -> dict:
    properties = {"event": {"type": "string"}}
    if names:
        properties["left"] = {
            "type": "array", "maxItems": len(names), "items": _choice(names),
        }
    return _object(properties)


def read_notes(raw: dict, names: list[str]) -> dict:
    if not isinstance(raw, dict) or not isinstance(raw.get("event", ""), str):
        raise InvalidAnswer('"event" must be a text.')
    left = raw.get("left") or []
    if not isinstance(left, list):
        raise InvalidAnswer('"left" must be a list of names.')
    return {
        "event": _cut(" ".join(raw.get("event", "").split()), 240),
        "left": [name for name in names if name in left],
    }


RECAP = """You keep the running recap of a D&D campaign. Merge the recap and the new part into
one recap of at most 200 words. Keep names, promises, debts, places, injuries and open
questions. Leave out mood and description. Write plain sentences and nothing else.
"""


def recap_messages(recap: str, lines: list[dict]) -> list[dict]:
    def build(kept: list[dict]) -> str:
        return f"RECAP\n{recap or '(none yet)'}\n\nNEW PART\n{_story_so_far(kept)}"

    return [
        {"role": "system", "content": RECAP},
        {"role": "user", "content": _fit(RECAP, build, lines)},
    ]
