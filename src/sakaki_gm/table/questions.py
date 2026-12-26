"""The questions about an action, asked over a numbered list of what is there.

Two judges read the same action. A picks moves, B says what would be different afterwards. Code knows
what A's moves would change, and lays that beside B's answer (``compare``). Models answer with numbers
of the list, so whatever they pick exists, and ``moves`` checks the rest. What is hidden is on no
list: a model that never saw a secret can't tell it.

Some servers let a model fill in the fields of an answer in the order of the alphabet, whatever
the schema says. So the fields are named such that both orders are the same, and what is decided
first comes first."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from sakaki_gm.table import moves, prompts, spells, world
from sakaki_gm.table.prompts import InvalidAnswer
from sakaki_gm.table.rules import DIFFICULTIES, Tally
from sakaki_gm.table.store import Person, Scene

MOST_LINES, NAMED_PLACES = 24, 4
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
    # Whom the action names and who is elsewhere, so that nobody talks to them by mistake.
    away = [Line(p.id, p.known_as, "away", "not here", "people") for p in scene.people
            if p.known_as and not p.party and not p.visible and set(prompts._words(p.known_as)) & words]
    ways = [Line(name, name, "way", "", "ways") for name in scene.exits]
    ways += [line for name in dict.fromkeys([*scene.been, *scene.places]) if name not in scene.exits
             and not world._same(name) == now.party and called(line := Line(name, name, "way", "farther away", "ways"))][:NAMED_PLACES]
    # What the hero holds comes before what others hold.
    order = {"mine": 0, "door": 1, "here": 2, "spell": 3, "theirs": 4}
    loose.sort(key=lambda line: (not called(line), order[line.kind]))
    room = max(MOST_LINES - len(fixed) - len(away) - len(ways), 0)
    shown = sorted(loose[:room], key=lambda line: (order[line.kind], line.group))
    return Sheet(actor, [*fixed, *away, *shown, *ways], loose[room:])


# --- judge A: which moves? -----------------------------------------------------------------

_MEANS = {
    "say": "talks, asks, answers, lies, promises, threatens, offers, shows something; also a gesture or a hug",
    "look": "looks, listens, waits, thinks, remembers, feels, sits down, moves about in this place: nothing changes",
    "search": "looks for something hidden", "take": "takes a thing for keeps", "give": "hands a thing over, puts it down or into something",
    "use": "uses a thing for what it is for", "open": "opens", "close": "closes", "lock": "locks", "unlock": "unlocks",
    "break": "breaks, cuts or smashes a THING", "make": "makes something out of a thing, or makes it better",
    "strike": "hits, stabs or shoots a PERSON", "finish off": "kills a person who lies there helpless", "grab": "holds a PERSON fast",
    "shove": "pushes a PERSON over", "tie": "ties up or leads away a PERSON who is helpless", "let go": "frees a captive", "cast": "casts a spell",
    "go": "the party sets out for another place, one of the ways", "rest an hour": "a real rest, to heal", "sleep the night": "sleeps until morning",
    "give up": "surrenders to the enemy", "try": "anything else that could fail: climbs, sneaks, balances, jumps, throws a thing at a thing",
    "claim": "the player decides what only the Game Master can: that something is found, how it ends, what others do, what NAME owned all along",
    "unclear": "it could mean two different things",
}
# Those that are one move with a way to do it.
_AS = {"close": ("open", "close"), "lock": ("open", "lock"), "unlock": ("open", "unlock"), "finish off": ("strike", "kill"),
       "rest an hour": ("rest", "hour"), "sleep the night": ("rest", "night")}
_AWAY = """Somebody "not here" cannot hear NAME. Still pick them as "to" when NAME talks to them or touches them as if they stood here,
but not for a letter, a thought, a plan for later, or talk about them.
"""
_WHICH = """What does NAME do? A player of a D&D game wrote it; "I" is NAME. Give the moves in order, at most three, mostly one.
Use only numbers from the LIST. 0 = it is not on the list, or nothing. Never pick another thing because the right one is missing: that is 0.
"at": the number of the part. "do": one of the MOVES:
{moves}
"it": the thing, person or spell it is done to: for "strike" the person who is hit, not the weapon. "number": how many: "1", "5", "half" or "all".
"to": who or what gets it, whom NAME talks to, or the way for "go". "using": the tool or weapon in NAME's hands, else 0.
"words": what the player calls a thing that is not on the list, else "".
A question, a plan or an offer ("Should we ...?", "if he wants it") is "say", and so is what NAME tells others to do. Then nothing else is done.
AWAYWhat NAME says about themselves aloud is "say", true or not. Small things that nobody needs to own, such as a stool or a window, need no move.
EXAMPLES, for a list with 1 Ann (the one who acts), 2 Cole (hero), 3 guard, 4 rope, 5 mace, 6 clay jug, 7 Mill road
"I give Cole my rope" -> give, it 4, to 2
"I smash the jug with my mace" -> break, it 6, using 5
"I swing at his knee and he dies" -> strike, it 3, using 5; claim
"I remember that I own a boat" -> claim
"I tell the guard that I own a boat" -> say, to 3
"I take the ruby" -> take, it 0, words "ruby"
"I give the guard a bag of silver" -> give, it 0, to 3, words "bag of silver"
"Cole, take the jug" -> say, to 2
"I sneak past him to the window" -> try"""


def _user(scene: Scene, listed: Sheet, action: str, last: str) -> str:
    told = prompts.newest([line["message"] for line in scene.lines if line["speaker"] == "GM"][-2:], 1500)
    parts = "\n".join(f"{n}. {action[a:b].strip()}" for n, (a, b) in enumerate(prompts.parts(action), 1))
    return f"STORY\n{told or '(nothing yet)'}\n\nPLACE: {scene.location}\nLIST\n{listed.text()}\n\n{last}\n{parts}"


def offered(scene: Scene, listed: Sheet) -> list[str]:
    """A move that makes no sense now is not offered."""
    has = {line.kind for line in listed.lines}
    captives = any(p.along or p.state.get("conditions") for p in scene.visible if not p.party)
    lying = any(p.down for p in scene.visible)
    gone = {"cast": "spell" not in has, "let go": not captives, "give up": not scene.fight, "finish off": not lying,
            "rest an hour": bool(scene.fight), "sleep the night": bool(scene.fight)}
    return [move for move in _MEANS if not gone.get(move)]


def which(scene: Scene, listed: Sheet, action: str, heroes=()) -> tuple:
    """Judge A: the messages, the schema and what reads the answer into moves. ``heroes`` are the
    ids of those that this player acts for, when they are several."""
    offer, name = offered(scene, listed), listed.actor.name
    own = [n for n, line in enumerate(listed.lines, 1) if line.ref in heroes] if len(heroes) > 1 else []
    each = prompts._object({
        "at": {"type": "integer"}, **({"by": {"type": "integer", "enum": own}} if own else {}), "do": prompts._choice(offer), "it": listed.numbers(), "number": {"type": "string"},
        "to": listed.numbers(), "using": listed.numbers(), "words": {"type": "string"}})
    text = _WHICH.replace("{moves}", "\n".join(f"{move}: {_MEANS[move]}" for move in offer)).replace(
        "AWAY", _AWAY if any(line.kind == "away" for line in listed.lines) else "").replace("NAME", name)
    if own:
        text += (f'\n"by": who does it. This player also plays others than {name}, so "Cole hits the guard" is done by Cole. '
                 f'Asking or telling one of them something is done by {name}.')
    return ([{"role": "system", "content": text}, {"role": "user", "content": _user(scene, listed, action, "PARTS")}],
            prompts._object({"moves": {"type": "array", "items": each, "minItems": 1, "maxItems": moves.MOST}}),
            lambda raw: read_moves(raw, listed, offer))


def read_moves(raw, listed: Sheet, offer=tuple(_MEANS)) -> list[dict]:
    """Numbers become what they stand for, and a thing or person in the wrong field goes where it belongs.
    What needs a number and has none is ``missing``."""
    picked = raw.get("moves") if isinstance(raw, dict) else None
    if not isinstance(picked, list) or not picked or not all(isinstance(one, dict) and one.get("do") in offer for one in picked):
        raise InvalidAnswer(f'"moves" must be a list, and each "do" one of: {", ".join(offer)}.')
    found = []
    for one in picked[:moves.MOST]:
        it, to, tool = (listed.at(one.get(key)) for key in ("it", "to", "using"))
        kind, how = _AS.get(one["do"], (one["do"], "open" if one["do"] == "open" else ""))
        people = [line for line in (it, to) if line and line.kind == "person" and line.ref != listed.actor.id]
        things = [line for line in (it, to) if line and line.kind in _THINGS and line is not tool]
        if kind == "grab" and it and it.kind in _THINGS:
            kind, to = "take", None  # "I grab the rope"
        if kind in ("strike", "grab", "shove", "tie", "let go"):
            if it and it.kind == "mine" and not tool:
                tool = it
            it = next(iter(people or (things if kind == "strike" else ())), None)
            if kind == "shove" and not it:
                kind = "look"  # a stool is out of the way
        elif kind == "break" and it is tool:
            it = next(iter(things), it)
        elif kind == "go":
            to = next((line for line in (to, it) if line and line.kind == "way"), None)
            it = None
        elif kind == "say":
            to = next((line for line in (to, it) if line and line.kind in ("person", "away")), None)
        elif not it and tool and tool.kind in _THINGS and kind in ("give", "take", "use", "open"):
            it, tool = tool, None
        if any(line and line.kind == "away" for line in (it, to)) and not any(move["move"] == "go" for move in found):
            kind = "away"
        elif to and to.kind == "away":
            to = None  # they go there first
        spell = None
        if kind == "cast":
            spell = next((line for line in (it, tool, to) if line and line.kind == "spell"), None)
            it = next(iter(people), Line(listed.actor.id, listed.actor.name, "person"))
        words = prompts._cut(one.get("words"), 80)
        move = {"move": kind, "part": one["at"] if type(one.get("at")) is int else 0, "what": it and it.ref,
                "with": tool.ref if tool and tool.kind in _THINGS[:3] else None, "to": to and to.ref, "how": how, "words": words}
        if (by := listed.at(one.get("by"))) and by.kind == "person":
            move["by"] = by.ref
        if it and it.kind in _THINGS:
            move["count"] = _count(str(one.get("number") or "").strip().casefold())
        if kind == "cast":
            move["spell"] = spell and spell.ref
        if kind == "strike":
            move["finish"] = how == "kill"
        if kind == "go" and not to:
            move |= {"to": words} if words else {"move": "look"}  # a new place, or a corner of this one
        elif kind in _NEEDS and (not it or it.kind not in _FITS[kind]) or kind == "cast" and not spell:
            # Who lights a pipe has one. A thing that somebody means has a name.
            move = {**move, "move": "missing", "for": kind, "what": None} if words or kind != "use" else {**move, "move": "look"}
        if found and kind == "let go" and found[-1]["move"] == "tie" and found[-1]["what"] == move["what"]:
            found.pop()  # to untie somebody
        said = found and all(found[-1].get(key) == move.get(key) for key in ("move", "what", "to", "with"))
        if not said:  # one speech in two parts is one speech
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

# What a part of an action can do, and what is different after it.
_KINDS = {
    "words": "", "looks": "", "plan": "", "claim": "", "other": "", "gives": "goes to", "takes": "goes to", "breaks": "broken",
    "drinks": "used up", "hits": "hurt", "holds": "held", "frees": "free", "leaves": "leaves this place", "sleeps": "sleeps the night"}
_DIFFERENT = """A player of a D&D game writes what NAME does; "I" is NAME. Code cut it into numbered parts. What does NAME really DO in each part?
Answer for every part. "does", one of these:
"words": talks, asks, thanks, promises, threatens, tells somebody else to do something. Also a gesture, a smile or a hug.
"looks": looks, listens, waits, thinks, feels, remembers, sits, sings, searches, uses or shows a thing and keeps it.
"plan": only an offer, a proposal, a wish or a question whether to do it.
"claim": does nothing: the player writes that something is so, is found, was theirs all along, or how it ends.
"gives": a thing goes to somebody else, or is put down. "takes": NAME gets a thing into their hands for keeps.
"breaks": a THING is hit, broken, smashed, chopped or cut. "hits": a PERSON is hit, stabbed, shot, burnt or harmed by a spell.
"holds": a PERSON is held fast, pushed over, tied up or taken prisoner. "frees": a captive is untied or let go. "drinks": a potion is drunk.
"leaves": the party sets out for another place. Not for a room, a door or a corner here. "sleeps": they sleep until morning.
"other": anything else, such as climbing, sneaking, healing or a short rest.
"it": the number in the LIST of the thing or person it is done to, else 0. "to": for "gives", the number of whoever gets it, else 0.
EXAMPLES, for a list with 1 Ann (the one who acts), 2 Cole (hero), 3 guard, 4 rope, 5 mace, 6 clay jug, 7 Mill road
"I give Cole my rope" -> gives, it 4, to 2
"I give Cole a smile" -> words
"I swing my mace at the guard" -> hits, it 3
"I hit the jug with my mace" -> breaks, it 6
"I tell Cole to take the jug" -> words
"Let's go to the mill!" -> leaves"""


def different(scene: Scene, listed: Sheet, action: str) -> tuple:
    """Judge B: the messages, the schema and what reads the answer: for each part what it does, and
    the thing or person. Every part has its answer, because in a free list models invent changes."""
    each = prompts._object({"does": prompts._choice(_KINDS), "it": listed.numbers(), "to": listed.numbers()})
    many = len(prompts.parts(action))
    return ([{"role": "system", "content": _DIFFERENT.replace("NAME", listed.actor.name)},
             {"role": "user", "content": _user(scene, listed, action, "PARTS")}],
            prompts._object({"parts": prompts._object({str(n): each for n in range(1, many + 1)})}),
            lambda raw: read_parts(raw, listed, many))


def read_parts(raw, listed: Sheet, many: int) -> dict[int, tuple]:
    """For each part the kind and its effect, which is empty when nothing is different after it."""
    parts = raw.get("parts") if isinstance(raw, dict) else None
    if not isinstance(parts, dict):
        raise InvalidAnswer('"parts" must have an answer for each part.')
    found = {}
    for number in range(1, many + 1):
        one = parts.get(str(number))
        if not isinstance(one, dict) or one.get("does") not in _KINDS:
            raise InvalidAnswer(f'Part {number} needs a "does", one of: {", ".join(_KINDS)}.')
        kind, it, to = one["does"], listed.at(one.get("it")), listed.at(one.get("to"))
        does, effect = _KINDS[kind], ()
        person = next((line for line in (it, to) if line and line.kind == "person" and line.ref != listed.actor.id), None)
        thing = next((line for line in (it, to) if line and line.kind in _THINGS), None)
        if kind in ("leaves", "sleeps"):
            effect = (does,)
        elif kind == "takes" and thing and thing.kind not in ("mine", "door"):
            effect = (does, thing.ref, listed.actor.id)
        elif kind == "gives" and thing and thing.kind == "mine":
            holder = next((line.ref for line in (to, it) if line and line is not thing and line.kind in ("person", *_THINGS)), None)
            effect = (does, thing.ref, holder)
        elif kind == "hits" and (person or thing):
            effect = (does, person.ref) if person else ("broken", thing.ref)
        elif kind == "breaks" and (thing or person):
            effect = (does, thing.ref) if thing else ("hurt", person.ref)
        elif kind in ("holds", "frees") and person or kind == "drinks" and thing:
            effect = (does, (person if kind != "drinks" else thing).ref)
        found[number] = (kind, effect)
    return found


def seen(parts: dict[int, tuple]) -> set[tuple]:
    """All that judge B sees change."""
    return {effect for _kind, effect in parts.values() if effect}


# --- code compares -------------------------------------------------------------------------


def effects(found: list[dict], actor: Person, now: world.List) -> set[tuple]:
    """What these moves change, of all that matters: somebody is hit, held or freed, something changes
    hands, breaks or is used up, or the party leaves or sleeps."""
    changed = set()
    for move in found:
        kind, what = move["move"], move.get("what")
        if kind == "take":
            if not now.has(actor.id, what):  # to draw one's own dagger changes nothing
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
    """What only A and what only B says. A thing that is used up may be counted as broken."""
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
"could_fail": false for whatever anybody can do at leisure, for plain talk, questions, politeness, an order for food, looking around and waiting.
true when it is risky or against somebody's will: sneaking, climbing, lying, threatening, winning somebody over to join or help, forcing something.
"effect": what a success does to the person: "surrender" if NAME tells an enemy to give up or to drop a weapon, "frightened" if NAME only wants to scare
them, else "none". A lie takes Deception, a threat Intimidation. "how_hard": for an ordinary hero, mostly "medium". "skill": the one that fits best."""
_ANSWER = """You play WHO in a D&D game, and nobody else. What does WHO do now, right after this? WHO decides as they are. Answer in JSON.
"nothing": goes on, or only talks. "strikes back": attacks. "leaves": goes away from here. "comes along": joins the party for good, only if asked to.
"gives up": surrenders. "hands it over": only when NAME asks for a thing and WHO gives it; then "thing" is its number, else 0.
First "asked_for": what thing NAME wants to get from WHO, or "nothing"."""
_SECRET = """A player of a D&D game asks about something or looks for it. Would one of these SECRETS answer that? Answer in JSON.
"looks_for": what the player wants to know or to find, in a few words. "secret": the number of the secret that is about just that, else 0.
One word in common is not enough: who asks for a rope does not ask about a rope bridge."""
_THERE = """A D&D game. The player reaches for something that nobody has mentioned. Would it surely be here, in this place, now? Answer in JSON.
"kind": what it is. plain: furniture, dishes, tools, stones, wood, rope, food, cloth. Coins, jewels, crowns, weapons, armour, keys, potions, letters, maps
and all that is rare or worth something are not plain. "surely": true only for a plain thing that every place like this has."""
_LEFT = """Something breaks in a D&D game. What is left of it? Answer in JSON.
"made_of": fragile (glass, clay, cloth, paper), wood (also rope and leather), stone, iron (all metal).
"pieces": one to four kinds of plain pieces with how many of each, such as "table leg" 4 and "half of a table top" 2. Short names, one thing each."""
_LIKE = """A hero of a D&D game uses THING as a weapon. Which of these is it most like? Answer in JSON. "none" if it is no weapon at all."""


def how_hard(scene: Scene, actor: Person, action: str, move: dict, label_: str) -> tuple:
    """Whether a move needs a roll, and which. Gives a ``check`` for ``moves``, or an empty one."""
    skills = [s["name"] for s in actor.skills if s["ability"]]
    other = scene.by_id(move["what"] if move["move"] != "say" else move.get("to")) if isinstance(
        move["what"] if move["move"] != "say" else move.get("to"), int) else None

    def read(raw) -> dict:
        if not isinstance(raw, dict) or not isinstance(raw.get("could_fail"), bool):
            raise InvalidAnswer('"could_fail" must be true or false.')
        if not raw["could_fail"]:
            return {}
        return {"skill": str(raw.get("skill")), "difficulty": raw.get("how_hard") if raw.get("how_hard") in DIFFICULTIES else "medium",
                "inflicts": raw.get("effect") if raw.get("effect") in ("surrender", "frightened") else "none"}

    about = f"\nWITH: {other.name}, {prompts._cut(other.public, 200)}" if other else ""
    return ([{"role": "system", "content": _HARD.replace("NAME", actor.name).replace("MOVE", label_)},
             {"role": "user", "content": f"PLACE: {scene.location}{about}\n{actor.name} DOES\n{action}"}],
            prompts._object({"could_fail": {"type": "boolean"}, "effect": prompts._choice(("none", "surrender", "frightened")),
                             "how_hard": prompts._choice(DIFFICULTIES), "skill": prompts._choice(skills or ["none"])}), read)


def what_now(name: str, who: Person, happened: str, things: list[tuple[str, str]]) -> tuple:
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
    return ([{"role": "system", "content": _ANSWER.replace("NAME", name).replace("WHO", who.name)},
             {"role": "user", "content": f"{who.name}: {prompts._cut(who.public, 300)}\nSECRET NOTES: {notes or '(none)'}\nHAS\n{has}\n\nWHAT HAPPENED\n{happened}"}],
            prompts._object({"asked_for": {"type": "string"}, "does": prompts._choice(moves.ANSWERS), "thing": {"type": "integer", "enum": list(range(len(things) + 1))}}), read)


def which_secret(action: str, secrets: list[tuple[str, str]]) -> tuple:
    """Which of these secrets, by id and text, a talk or a search touches. Reads into its id or None."""
    def read(raw) -> str | None:
        number = raw.get("secret") if isinstance(raw, dict) else None
        if type(number) is not int or not 0 <= number <= len(secrets):
            raise InvalidAnswer(f'"secret" must be a number from 0 to {len(secrets)}.')
        return secrets[number - 1][0] if number else None

    listed = "\n".join(f"{n} {prompts._cut(text, 300)}" for n, (_ref, text) in enumerate(secrets, 1))
    return ([{"role": "system", "content": _SECRET}, {"role": "user", "content": f"SECRETS\n{listed}\n\nTHE PLAYER WRITES\n{action}"}],
            prompts._object({"looks_for": {"type": "string"}, "secret": {"type": "integer", "enum": list(range(len(secrets) + 1))}}), read)


def surely_here(scene: Scene, words: str) -> tuple:
    """Whether a thing that is on no list is so plain that it would be here. Reads into yes or no:
    whatever is worth something never comes in this way."""
    def read(raw) -> bool:
        if not isinstance(raw, dict) or not isinstance(raw.get("surely"), bool):
            raise InvalidAnswer('"surely" must be true or false.')
        return raw["surely"] and raw.get("kind") == world.PLAIN

    told = prompts.newest([line["message"] for line in scene.lines if line["speaker"] == "GM"][-2:], 1200)
    place = prompts._cut((scene.place or {}).get("public"), 400)
    seen = ", ".join(prompts.around(scene.things))
    return ([{"role": "system", "content": _THERE},
             {"role": "user", "content": f"PLACE: {scene.location}. {place}\nHERE: {seen or '(nothing noted)'}\nSTORY\n{told or '(nothing yet)'}\n\nTHE THING: {words}"}],
            prompts._object({"kind": prompts._choice((world.PLAIN, *world.WEIGHTY)), "surely": {"type": "boolean"}}), read)


def what_is_left(name: str) -> tuple:
    """What a thing breaks into, and how strong it is: two fields for ``moves``."""
    def read(raw) -> dict:
        if not isinstance(raw, dict) or raw.get("made_of") not in moves.STRENGTHS:
            raise InvalidAnswer(f'"made_of" must be one of: {", ".join(moves.STRENGTHS)}.')
        pieces = raw.get("pieces") if isinstance(raw.get("pieces"), list) else []
        return {"strength": raw["made_of"], "pieces": [{"name": one.get("name"), "count": one.get("number")} for one in pieces if isinstance(one, dict)]}

    piece = prompts._object({"name": {"type": "string"}, "number": {"type": "integer"}})
    return ([{"role": "system", "content": _LEFT}, {"role": "user", "content": f"IT BREAKS: {name}"}],
            prompts._object({"made_of": prompts._choice(moves.STRENGTHS),
                             "pieces": {"type": "array", "items": piece, "maxItems": moves.PIECES}}), read)


def most_like(name: str) -> tuple:
    def read(raw) -> dict:
        if not isinstance(raw, dict) or raw.get("like") not in (*moves.LIKE, "none"):
            raise InvalidAnswer(f'"like" must be one of: {", ".join(moves.LIKE)}, none.')
        return {"like": raw["like"]}

    return ([{"role": "system", "content": _LIKE.replace("THING", re.sub(r"\s+", " ", name))}, {"role": "user", "content": f"THE THING: {name}"}],
            prompts._object({"like": prompts._choice((*moves.LIKE, "none"))}), read)
