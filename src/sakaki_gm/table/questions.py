"""The questions about an action, asked over a numbered list of what is there.

Two judges read the same action. A picks moves, B says what would be different afterwards. Code knows
what A's moves would change, and lays that beside B's answer (``compare``). Models answer with numbers
of the list, so whatever they pick exists, and ``moves`` checks the rest. What is hidden is on no
list: a model that never saw a secret can't tell it."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from sakaki_gm.table import moves, prompts, spells, world
from sakaki_gm.table.prompts import InvalidAnswer
from sakaki_gm.table.rules import DIFFICULTIES, Tally
from sakaki_gm.table.store import Person, Scene

MOST_LINES, NAMED_PLACES = 24, 4
HOWS = ("", "open", "close", "lock", "unlock", "hour", "night", "kill")
# What only the Game Master may tell that somebody has it.
_KEPT_QUIET = ("money", "key", "potion", "writing", "treasure", "quest")
# The moves that need a thing or a person. Without a number for it, it is not on the list.
_NEEDS = ("take", "give", "use", "open", "break", "make", "strike", "grab", "shove", "tie", "let go", "cast")


@dataclass
class Line:
    ref: int | str  # a person's id, the id of a thing or door, or the name of a place or spell
    name: str
    kind: str  # person, mine, theirs, here, door, way, spell
    more: str = ""
    group: str = ""


@dataclass
class Sheet:
    """The numbered list. The numbers count for the questions about one action only."""

    actor: Person
    lines: list[Line] = field(default_factory=list)
    # What had no room, for a thing that a player names and that no number fits.
    rest: list[Line] = field(default_factory=list)

    def at(self, number) -> Line | None:
        return self.lines[number - 1] if type(number) is int and 0 < number <= len(self.lines) else None

    def text(self) -> str:
        groups: dict[str, list[str]] = {}
        for number, line in enumerate(self.lines, 1):
            groups.setdefault(line.group, []).append(f"{number} {line.name}" + (f" ({line.more})" if line.more else ""))
        return "\n".join(f"{group}:  " + "  ".join(entries) for group, entries in groups.items())

    def numbers(self) -> dict:
        return {"type": "integer", "enum": list(range(len(self.lines) + 1))}


def sheet(scene: Scene, now: world.List, actor: Person, action: str) -> Sheet:
    """Everything that this hero sees or holds. What the action names comes first."""
    tally, words = Tally(scene.people), set(prompts._words(action))

    def called(line: Line) -> bool:
        return bool(words & set(prompts._words(line.name)))

    def how(person: Person) -> str:
        state = tally.health(person) if tally.down(person) else ", ".join(tally.effects(person))
        what = "the one who acts" if person is actor else "hero" if person.party else prompts._cut(person.public, 60).rstrip(".")
        return "; ".join(filter(None, (what, "captive" if person.along else "", state)))

    fixed = [Line(p.id, p.name, "person", how(p), "people")
             for p in sorted(scene.visible, key=lambda p: (p is not actor, not p.party))]
    looks = moves.Sight(scene, now)
    loose = []
    for held in now.things:
        if not looks.sees(actor, held):
            continue
        who, inside = looks.holder(held), now.find(held.holder)
        more = [f"{held.amount} of them"] if held.amount > 1 else []
        more += [state] if (state := now.states.get(held.thing)) else []
        more += [f"in the {inside.name}"] if inside else []
        if who is actor:
            loose.append(Line(held.thing, held.name, "mine", ", ".join(more), f"{actor.name} holds"))
        elif who:
            helpless = tally.helpless(who) or tally.surrendered(who)
            if who.party or helpless or held.sort not in _KEPT_QUIET:
                loose.append(Line(held.thing, held.name, "theirs", ", ".join(more), f"{who.name} holds"))
        else:
            loose.append(Line(held.thing, held.name, "here", ", ".join(more), "here"))
    loose += [Line(d["id"], d["name"], "door", now.states.get(d["id"], ""), "here")
              for d in scene.doors if d["id"] in now.states]
    loose += [Line(name, name, "spell", "", f"{actor.name}'s spells") for name in actor.spells]
    ways = [Line(name, name, "way", "", "ways") for name in scene.exits]
    ways += [line for name in dict.fromkeys([*scene.been, *scene.places]) if name not in scene.exits
             and not world._same(name) == now.party and called(line := Line(name, name, "way", "farther away", "ways"))][:NAMED_PLACES]
    # What the hero holds comes before what others hold.
    order = {"mine": 0, "door": 1, "here": 2, "spell": 3, "theirs": 4}
    loose.sort(key=lambda line: (not called(line), order[line.kind]))
    room = max(MOST_LINES - len(fixed) - len(ways), 0)
    shown = sorted(loose[:room], key=lambda line: (order[line.kind], line.group))
    return Sheet(actor, [*fixed, *shown, *ways], loose[room:])


# --- judge A: which moves? -----------------------------------------------------------------

_MEANS = {
    "say": "talks, asks, promises, threatens, shows something, a gesture, a hug", "look": "looks, listens, waits, thinks, remembers, plays a role: nothing changes",
    "search": "looks for something hidden", "take": "takes a thing for keeps", "give": "hands a thing over, puts it down or into something",
    "use": "uses a thing for what it is for", "open": "opens, closes, locks or unlocks", "break": "breaks, cuts or smashes a THING",
    "make": "makes something out of a thing or makes it better", "strike": "hits, stabs or shoots a PERSON", "grab": "holds somebody fast",
    "shove": "pushes somebody over", "tie": "ties up or leads away who is helpless", "let go": "frees a captive", "cast": "casts a spell",
    "go": "the party sets out for another PLACE, not for a corner or room of this one", "rest": "rests an hour or sleeps the night", "give up": "surrenders",
    "try": "anything else that could fail: climb, sneak, balance, jump",
    "claim": "only SAYS that something is so, happened, is found or is theirs, or decides what somebody else does or how it ends",
    "unclear": "it could mean two different things",
}
_WHICH = """What does NAME do? A player of a D&D game wrote it; "I" is NAME. Pick a move for each numbered part that does something, at most three.
Use only numbers from the LIST. 0 = it is not on the list, or nothing. Never pick another thing because the right one is missing: that is 0.
MOVES
{moves}
"what": the thing, person or spell it is done to. "with": the tool or weapon. "to": who or what gets it, whom NAME talks to, or the way for "go".
"count": how many: a number, "all" or "half"; "1" if nothing is said. "words": the player's own words for what is not on the list, else "".
"how": for open: open, close, lock, unlock; for rest: hour, night; for strike: kill, if it is to end the life of one who lies there; else "".
A question, a plan or an offer ("Should we ...?", "I could ...", "if he wants it") is "say". What NAME tells others to do is "say", too.
Things in a room that nobody needs to own, such as a stool or a window, need no move of their own.
EXAMPLES, for a list with 1 Ann (the one who acts), 2 Cole (hero), 3 guard, 4 rope, 5 mace, 6 clay jug, 7 Mill road
"I give Cole my rope" -> give, what 4, to 2
"I smash the jug with my mace" -> break, what 6, with 5
"I swing at his knee and he dies" -> strike, what 3, with 5; claim
"I remember that I own a boat" -> claim
"I take the ruby" -> take, what 0, words "ruby"
"Cole, take the jug" -> say, to 2"""


def _user(scene: Scene, listed: Sheet, action: str, last: str) -> str:
    told = prompts.newest([line["message"] for line in scene.lines if line["speaker"] == "GM"][-2:], 1500)
    parts = "\n".join(f"{n}. {action[a:b].strip()}" for n, (a, b) in enumerate(prompts.parts(action), 1))
    return f"STORY\n{told or '(nothing yet)'}\n\nPLACE: {scene.location}\nLIST\n{listed.text()}\n\n{last}\n{parts}"


def offered(scene: Scene, listed: Sheet) -> list[str]:
    """A move that makes no sense now is not offered."""
    has = {line.kind for line in listed.lines}
    captives = any(p.along or p.state.get("conditions") for p in scene.visible if not p.party)
    gone = {"cast": "spell" not in has, "let go": not captives, "give up": not scene.fight, "rest": bool(scene.fight)}
    return [move for move in _MEANS if not gone.get(move)]


def which(scene: Scene, listed: Sheet, action: str) -> tuple:
    """Judge A: the messages, the schema and what reads the answer into moves."""
    offer, name = offered(scene, listed), listed.actor.name
    each = prompts._object({
        "part": {"type": "integer"}, "move": prompts._choice(offer), "what": listed.numbers(), "with": listed.numbers(),
        "to": listed.numbers(), "count": {"type": "string"}, "how": prompts._choice(HOWS), "words": {"type": "string"}})
    text = _WHICH.replace("{moves}", "\n".join(f"{move}: {_MEANS[move]}" for move in offer)).replace("NAME", name)
    return ([{"role": "system", "content": text}, {"role": "user", "content": _user(scene, listed, action, "PARTS")}],
            prompts._object({"moves": {"type": "array", "items": each, "maxItems": moves.MOST}}),
            lambda raw: read_moves(raw, listed, offer))


def read_moves(raw, listed: Sheet, offer=moves.MOVES) -> list[dict]:
    """Numbers become what they stand for. What needs a number and has none is ``missing``."""
    picked = raw.get("moves") if isinstance(raw, dict) else None
    if not isinstance(picked, list) or not all(isinstance(one, dict) and one.get("move") in offer for one in picked):
        raise InvalidAnswer(f'"moves" must be a list, and each "move" one of: {", ".join(offer)}.')
    found = []
    for one in picked[:moves.MOST]:
        what, tool, to = (listed.at(one.get(key)) for key in ("what", "with", "to"))
        kind, words = one["move"], prompts._cut(one.get("words"), 80)
        if kind in ("strike", "grab", "shove", "tie", "let go") and not what:
            what = to  # small models put the person there
        if kind == "go":
            to = next((line for line in (to, what) if line and line.kind == "way"), None)
        if kind == "cast":
            spell = next((line for line in (what, tool) if line and line.kind == "spell"), None)
            aim = next((line for line in (to, what) if line and line.kind == "person"), None)
            what = aim or (spell and Line(listed.actor.id, listed.actor.name, "person"))
        part = one.get("part") if type(one.get("part")) is int else 0
        move = {"move": kind, "part": part, "what": what and what.ref, "with": tool.ref if tool and tool.kind in ("mine", "theirs", "here") else None,
                "to": to and to.ref, "how": one.get("how") if one.get("how") in HOWS else "", "words": words}
        if (count := str(one.get("count") or "").strip().casefold()) and what:
            move["count"] = _count(count)
        if kind == "cast":
            move["spell"] = spell and spell.ref
        if kind == "go" and not to:
            move["to"] = words or None  # a new place
        if kind == "strike":
            move["finish"] = move["how"] == "kill"
        if what and what.kind not in _FITS.get(kind, (what.kind,)):
            what = None
        if kind in _NEEDS and not what or kind == "cast" and not spell or kind == "go" and not move["to"]:
            move = {**move, "move": "missing", "for": kind}
        found.append(move)
    return found


_THINGS = ("mine", "theirs", "here", "door")
_FITS = {**dict.fromkeys(("take", "give", "use", "open", "break", "make"), _THINGS), "strike": ("person", *_THINGS),
         **dict.fromkeys(("grab", "shove", "tie", "let go", "cast"), ("person",))}


def _count(text: str) -> int | str:
    """A number, or a word that ``settle_counts`` turns into one."""
    if text in ("all", "half"):
        return text
    return int(text) if text.isascii() and text.isdigit() and 0 < len(text) < 7 and int(text) else 1


def without_claims(found: list[dict], action: str) -> str | None:
    """The player's text without the parts that only claim something, or None when there are none."""
    claims = {move.get("part") for move in found if move["move"] == "claim"} - {
        move.get("part") for move in found if move["move"] != "claim"}
    parts = [action[a:b] for a, b in prompts.parts(action)]
    kept = "".join(part for number, part in enumerate(parts, 1) if number not in claims).strip()
    return kept if kept != action.strip() else None


def settle_counts(found: list[dict], now: world.List) -> list[dict]:
    """"All" and "half" of what there is."""
    for move in found:
        if isinstance(move.get("count"), str):
            held = now.find(move.get("what"))
            many = held.amount if held else 1
            move["count"] = many if move["count"] == "all" else max(many // 2, 1)
    return found


# --- judge B: what would be different? ------------------------------------------------------

BECOMES = ("goes to", "broken", "hurt", "held", "free", "used up")
PARTY = ("stays", "leaves this place", "rests an hour", "sleeps the night", "gives up")
_DIFFERENT = """NAME does something in a D&D game; "I" is NAME. Suppose it works. What is different afterwards? Answer with numbers from the LIST.
"changes": one entry for each thing or person that is different, and none if nothing is:
"goes to": somebody else has the thing now, or it lies somewhere else. "to": who has it now; 0 if it is put down.
"broken": the thing is broken or cut. "used up": it was drunk, eaten or burnt.
"hurt": the person was hit, stabbed, shot or burnt. "held": the person is now held fast, thrown down, tied up or led away. "free": they no longer are.
"to" is 0 except for "goes to".
"party": what the whole party does afterwards. Going to a corner, a room or a window of the same place is "stays".
Nothing changes when NAME only talks, asks, plans, offers, threatens, shows, touches, looks at or carries something, or tells others to do it.
What NAME only claims, wishes for or remembers has not happened. What is not on the LIST does not count.
EXAMPLES, for a list with 1 Ann (the one who acts), 2 Cole (hero), 3 guard, 4 rope, 5 mace, 6 clay jug, 7 Mill road
"I give Cole my rope" -> 4 goes to 2
"I take the jug and drop my mace" -> 6 goes to 1; 5 goes to 0
"I swing my mace at the guard" -> 3 hurt
"I ask the guard for the jug" -> no changes
"Off to the mill!" -> no changes, party "leaves this place\""""


def different(scene: Scene, listed: Sheet, action: str) -> tuple:
    """Judge B: the messages, the schema and what reads the answer into a set of effects."""
    each = prompts._object({"what": listed.numbers(), "is": prompts._choice(BECOMES), "to": listed.numbers()})
    return ([{"role": "system", "content": _DIFFERENT.replace("NAME", listed.actor.name)},
             {"role": "user", "content": _user(scene, listed, action, f"{listed.actor.name} DOES")}],
            prompts._object({"changes": {"type": "array", "items": each, "maxItems": 6}, "party": prompts._choice(PARTY)}),
            lambda raw: read_effects(raw, listed))


def read_effects(raw, listed: Sheet) -> set[tuple]:
    changes = raw.get("changes") if isinstance(raw, dict) else None
    if not isinstance(changes, list) or raw.get("party") not in PARTY:
        raise InvalidAnswer(f'"changes" must be a list and "party" one of: {", ".join(PARTY)}.')
    found = {(raw["party"],)} - {("stays",), ("rests an hour",), ("gives up",)}
    for one in changes:
        what = listed.at(one.get("what")) if isinstance(one, dict) else None
        does = one.get("is") if what else None
        if does == "goes to" and what.kind in _THINGS[:3]:
            to = listed.at(one.get("to"))
            to = to.ref if to and to.kind in ("person", *_THINGS) else None
            if not (what.kind == "mine" and to == listed.actor.id):  # they have it already
                found.add((does, what.ref, to))
        elif does == "hurt" and what.kind in _THINGS or does == "broken" and what.kind in _THINGS:
            found.add(("broken", what.ref))
        elif does == "used up" and what.kind in _THINGS or does in ("hurt", "held", "free") and what.kind == "person":
            found.add((does, what.ref))
    return found


# --- code compares -------------------------------------------------------------------------


def effects(found: list[dict], actor: Person, now: world.List) -> set[tuple]:
    """What these moves change, of all that matters: somebody is hit, held or freed, something changes
    hands, breaks or is used up, or the party leaves or sleeps."""
    changed = set()
    for move in found:
        kind, what = move["move"], move.get("what")
        if kind == "take":
            changed.add(("goes to", what, actor.id))
        elif kind == "give":
            to = move.get("to")
            changed.add(("goes to", what, to if isinstance(to, int) or now.find(to) else None))
        elif kind == "break" or kind == "strike" and isinstance(what, str):
            changed.add(("broken", what))
        elif kind == "strike" or kind == "cast" and spells.harms(move["spell"]):
            changed.add(("hurt", what))
        elif kind in ("grab", "shove", "tie"):
            changed.add(("held", what))
        elif kind == "let go":
            changed.add(("free", what))
        elif kind == "use" and (held := now.find(what)) and held.sheet.get("sort") == "potion":
            changed.add(("used up", what))
        elif kind == "go":
            changed.add(("leaves this place",))
        elif kind == "rest" and move["how"] == "night":
            changed.add(("sleeps the night",))
    return changed


def compare(mine: set[tuple], other: set[tuple]) -> tuple[set, set]:
    """What only A and what only B says. Two pairs of words say the same: whoever is tied up or led
    away may be only a captive as before, and a thing that is used up may be counted as broken."""
    def same(one: tuple, among: set[tuple]) -> bool:
        if one in among:
            return True
        twins = {"used up": "broken", "broken": "used up"}
        return one[0] in twins and (twins[one[0]], one[1]) in among
    return {one for one in mine if not same(one, other)}, {one for one in other if not same(one, mine)}


def as_moves(changed: set[tuple], found: list[dict], actor: Person, now: world.List) -> list[dict]:
    """The moves that B's answer stands for, for a button. The tool is that of A."""
    tool = next((move["with"] for move in found if move.get("with")), None)
    order = ("goes to", "used up", "broken", "held", "free", "hurt", "leaves this place", "sleeps the night")
    made = []
    for change in sorted(changed, key=lambda one: (order.index(one[0]), str(one[1:]))):
        does, what, *to = (*change, None)
        held = now.find(what) if isinstance(what, str) else None
        mine = held and now.root(held.holder) == f"person {actor.id}"
        move = {"goes to": {"move": "give", "to": to[0] if to else None} if mine else {"move": "take"},
                "broken": {"move": "break", "with": tool}, "used up": {"move": "use"}, "held": {"move": "grab"},
                "free": {"move": "let go"}, "hurt": {"move": "strike", "with": tool or _weapon(actor)}}.get(does)
        if move:
            made.append({**move, "what": what, "how": "", "words": ""})
        elif does == "sleeps the night":
            made.append({"move": "rest", "how": "night"})
        # Where they go only A can say, so there is no button for just "leaves".
    return made[:moves.MOST]


def _weapon(actor: Person) -> str | None:
    return next((item["id"] for item in actor.items if (item.get("properties") or {}).get("weapon")), None)


_LABELS = {
    "say": "talks", "look": "looks", "search": "searches {what}", "take": "takes {what}", "give": "gives {what} to {to}", "use": "uses {what}",
    "open": "{how}s {what}", "break": "breaks {what}", "make": "works on {what}", "strike": "strikes {what}", "grab": "grabs {what}",
    "shove": "shoves {what}", "tie": "ties up {what}", "let go": "lets {what} go", "cast": "casts {spell} on {what}", "go": "leaves for {to}",
    "rest": "rests", "give up": "gives up", "try": "tries it",
}


def label(found: list[dict], actor: Person, scene: Scene, now: world.List) -> str:
    """What a button says: "Tess breaks the oak table and takes the rope". Only names from the list."""
    def called(ref) -> str:
        if isinstance(ref, int):
            person = scene.by_id(ref)
            return person.name if person else "somebody"
        held = now.find(ref)
        door = next((d["name"] for d in scene.doors if d["id"] == ref), None)
        return f"the {held.name if held else door}" if held or door else str(ref or "the place")

    said = []
    for move in found:
        kind = move["move"]
        if kind not in _LABELS or kind == "look" and len(found) > 1:
            continue
        words = "puts down {what}" if kind == "give" and move.get("to") is None else _LABELS[kind]
        if kind == "rest" and move.get("how") == "night":
            words = "sleeps until morning"
        said.append(words.format(what=called(move.get("what")), to=called(move.get("to")), how=move.get("how") or "open",
                                 spell=move.get("spell")))
    said = list(dict.fromkeys(said)) or ["does nothing that changes anything"]
    return f"{actor.name} " + (", ".join(said[:-1]) + " and " if said[1:] else "") + said[-1]


# --- small questions -----------------------------------------------------------------------

_HARD = """A player of a D&D game writes what NAME does. The move is settled: MOVE. Could it fail in a way that matters? Answer in JSON.
"rolls": false for whatever anybody can do at leisure, for plain talk, questions, politeness, looking around and waiting.
true when it is risky or against somebody: sneaking, climbing, lying, persuading, threatening, searching for what is hidden, forcing something.
"skill": the skill that fits best. "difficulty": how hard it is for an ordinary hero, mostly "medium".
"does": what a success does to the person: "surrender" if NAME wants an enemy to give up, "frightened" if NAME wants to scare them, else "none"."""
_ANSWER = """You play WHO in a D&D game, and nobody else. What does WHO do now, right after this? WHO decides as they are. Answer in JSON.
"nothing": goes on, or only talks. "strikes back": attacks. "leaves": goes away from here. "comes along": joins the party for good, only if asked to.
"gives up": surrenders. "hands it over": gives what was asked for; then "thing" is its number, else 0."""
_SECRET = """A player of a D&D game asks or looks for something. Which of these secrets does it touch? Answer in JSON with its number.
0 = none of them. Pick one only if the words are really about it, not because it is there."""
_THERE = """A D&D game. The player reaches for something that nobody has mentioned. Would it surely be here, in this place, now? Answer in JSON.
"sort": what it is. plain: furniture, dishes, tools, stones, wood, rope, food, cloth. Coins, jewels, crowns, weapons, armour, keys, potions, letters, maps
and all that is rare or worth something are not plain. "here": true only for a plain thing that every place like this has."""
_LEFT = """Something breaks in a D&D game. What is left of it? Answer in JSON.
"strength": what it is made of: fragile (glass, clay, cloth, paper), wood (also rope and leather), stone, iron (all metal).
"pieces": one to four kinds of plain pieces with how many of each, such as 4 "table leg" and 2 "half of a table top". Short names, one thing each."""
_LIKE = """A hero of a D&D game uses THING as a weapon. Which of these is it most like? Answer in JSON. "none" if it is no weapon at all."""


def how_hard(scene: Scene, actor: Person, action: str, move: dict, label_: str) -> tuple:
    """Whether a move needs a roll, and which. Gives a ``check`` for ``moves``, or an empty one."""
    skills = [s["name"] for s in actor.skills if s["ability"]]
    other = scene.by_id(move["what"] if move["move"] != "say" else move.get("to")) if isinstance(
        move["what"] if move["move"] != "say" else move.get("to"), int) else None

    def read(raw) -> dict:
        if not isinstance(raw, dict) or not isinstance(raw.get("rolls"), bool):
            raise InvalidAnswer('"rolls" must be true or false.')
        if not raw["rolls"]:
            return {}
        return {"skill": str(raw.get("skill")), "difficulty": raw.get("difficulty") if raw.get("difficulty") in DIFFICULTIES else "medium",
                "inflicts": raw.get("does") if raw.get("does") in ("surrender", "frightened") else "none"}

    about = f"\nWITH: {other.name}, {prompts._cut(other.public, 200)}" if other else ""
    return ([{"role": "system", "content": _HARD.replace("NAME", actor.name).replace("MOVE", label_)},
             {"role": "user", "content": f"PLACE: {scene.location}{about}\n{actor.name} DOES\n{action}"}],
            prompts._object({"rolls": {"type": "boolean"}, "skill": prompts._choice(skills or ["none"]),
                             "difficulty": prompts._choice(DIFFICULTIES), "does": prompts._choice(("none", "surrender", "frightened"))}), read)


def what_now(who: Person, happened: str, things: list[tuple[str, str]]) -> tuple:
    """What somebody of the story does in answer. This one sees their notes, so its answer is a pick
    and never a text. ``things`` are the ids and names of what they have. Reads into (does, thing)."""
    def read(raw) -> tuple[str, str | None]:
        does = raw.get("does") if isinstance(raw, dict) else None
        if does not in moves.ANSWERS:
            raise InvalidAnswer(f'"does" must be one of: {", ".join(moves.ANSWERS)}.')
        number = raw.get("thing")
        thing = things[number - 1][0] if type(number) is int and 0 < number <= len(things) else None
        return ("nothing", None) if does == "hands it over" and thing is None else (does, thing)

    has = "\n".join(f"{n} {name}" for n, (_ref, name) in enumerate(things, 1)) or "(nothing)"
    notes = prompts._cut(who.data.get("notes"), 600)
    return ([{"role": "system", "content": _ANSWER.replace("WHO", who.name)},
             {"role": "user", "content": f"{who.name}: {prompts._cut(who.public, 300)}\nSECRET NOTES: {notes or '(none)'}\nHAS\n{has}\n\nWHAT HAPPENED\n{happened}"}],
            prompts._object({"does": prompts._choice(moves.ANSWERS), "thing": {"type": "integer", "enum": list(range(len(things) + 1))}}), read)


def which_secret(action: str, secrets: list[tuple[str, str]]) -> tuple:
    """Which of these secrets, by id and text, a talk or a search touches. Reads into its id or None."""
    def read(raw) -> str | None:
        number = raw.get("secret") if isinstance(raw, dict) else None
        if type(number) is not int or not 0 <= number <= len(secrets):
            raise InvalidAnswer(f'"secret" must be a number from 0 to {len(secrets)}.')
        return secrets[number - 1][0] if number else None

    listed = "\n".join(f"{n} {prompts._cut(text, 300)}" for n, (_ref, text) in enumerate(secrets, 1))
    return ([{"role": "system", "content": _SECRET}, {"role": "user", "content": f"SECRETS\n{listed}\n\nTHE PLAYER WRITES\n{action}"}],
            prompts._object({"secret": {"type": "integer", "enum": list(range(len(secrets) + 1))}}), read)


def surely_here(scene: Scene, words: str) -> tuple:
    """Whether a thing that is on no list is so plain that it would be here. Reads into yes or no:
    whatever is worth something never comes in this way."""
    def read(raw) -> bool:
        if not isinstance(raw, dict) or not isinstance(raw.get("here"), bool):
            raise InvalidAnswer('"here" must be true or false.')
        return raw["here"] and raw.get("sort") == world.PLAIN

    told = prompts.newest([line["message"] for line in scene.lines if line["speaker"] == "GM"][-2:], 1200)
    place = prompts._cut((scene.place or {}).get("public"), 400)
    seen = ", ".join(prompts.around(scene.things))
    return ([{"role": "system", "content": _THERE},
             {"role": "user", "content": f"PLACE: {scene.location}. {place}\nHERE: {seen or '(nothing noted)'}\nSTORY\n{told or '(nothing yet)'}\n\nTHE THING: {words}"}],
            prompts._object({"sort": prompts._choice((world.PLAIN, *world.WEIGHTY)), "here": {"type": "boolean"}}), read)


def what_is_left(name: str) -> tuple:
    """What a thing breaks into, and how strong it is: two fields for ``moves``."""
    def read(raw) -> dict:
        if not isinstance(raw, dict) or raw.get("strength") not in moves.STRENGTHS:
            raise InvalidAnswer(f'"strength" must be one of: {", ".join(moves.STRENGTHS)}.')
        return {"strength": raw["strength"], "pieces": raw.get("pieces")}

    piece = prompts._object({"name": {"type": "string"}, "count": {"type": "integer"}})
    return ([{"role": "system", "content": _LEFT}, {"role": "user", "content": f"IT BREAKS: {name}"}],
            prompts._object({"strength": prompts._choice(moves.STRENGTHS),
                             "pieces": {"type": "array", "items": piece, "maxItems": moves.PIECES}}), read)


def most_like(name: str) -> tuple:
    def read(raw) -> dict:
        if not isinstance(raw, dict) or raw.get("like") not in (*moves.LIKE, "none"):
            raise InvalidAnswer(f'"like" must be one of: {", ".join(moves.LIKE)}, none.')
        return {"like": raw["like"]}

    return ([{"role": "system", "content": _LIKE.replace("THING", re.sub(r"\s+", " ", name))}, {"role": "user", "content": f"THE THING: {name}"}],
            prompts._object({"like": prompts._choice((*moves.LIKE, "none"))}), read)
