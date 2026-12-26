"""The questions about an action, asked over a list of what is there.

Two judges read the same action. A picks moves, B says what would be different afterwards. Code knows
what A's moves would change, and lays that beside B's answer (``compare``). Models answer with names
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
from sakaki_gm.table.rules import DIFFICULTIES, Tally, blows_at_once
from sakaki_gm.table.store import Person, Scene

MOST_LINES, NAMED_PLACES = 24, 4
# What only the Game Master may tell that somebody has it.
_KEPT_QUIET = ("money", "key", "potion", "writing", "treasure", "quest")
# The moves that need a thing or a person. Without a line for it, it is not on the list.
_NEEDS = ("take", "give", "use", "open", "break", "make", "strike", "grab", "shove", "tie", "let go", "cast")


NOTHING = "nothing"  # on the list


@dataclass
class Line:
    ref: int | str  # a person's id, the id of a thing or door, or the name of a place or spell
    name: str
    kind: str  # person, mine, theirs, here, door, way, spell
    more: str = ""
    group: str = ""
    holds: bool = False  # a chest, and not a counter: what is laid there just lies here


@dataclass
class Sheet:
    """The list for the questions about one action. A model picks a line by its name: with numbers
    real models too often gave the number of the line next to it."""

    actor: Person
    lines: list[Line] = field(default_factory=list)
    # What had no room, for a thing that a player names and that no line fits.
    rest: list[Line] = field(default_factory=list)

    def names(self) -> list[str]:
        """One for each line. Of two with one name the second is "Dagger #2"."""
        return unlike([line.name for line in self.lines])

    def at(self, name) -> Line | None:
        return dict(zip(self.names(), self.lines)).get(name) if isinstance(name, str) else None

    def text(self) -> str:
        groups: dict[str, list[str]] = {}
        for name, line in zip(self.names(), self.lines):
            groups.setdefault(line.group, []).append(name + (f" ({line.more})" if line.more else ""))
        return "\n".join(f"{group}: " + " | ".join(entries) for group, entries in groups.items())

    def pick(self) -> dict:
        return prompts._choice((NOTHING, *self.names()))


def unlike(names: list[str]) -> list[str]:
    found: list[str] = []
    for name in names:
        same = sum(re.sub(r" #\d+$", "", other) == name for other in found)
        found.append(f"{name} #{same + 1}" if same else name)
    return found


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
            loose.append(Line(held.thing, held.name, "mine", ", ".join(more), f"{actor.name} holds", bool(state)))
        elif who:
            helpless = tally.helpless(who) or tally.surrendered(who)
            if who.party or helpless or held.sort not in _KEPT_QUIET:
                loose.append(Line(held.thing, held.name, "theirs", ", ".join(more), f"{who.name} holds", bool(state)))
        else:
            loose.append(Line(held.thing, held.name, "here", ", ".join(more), "here", bool(state)))
    loose += [Line(d["id"], d["name"], "door", now.states.get(d["id"], ""), "here")
              for d in scene.doors if d["id"] in now.states]
    loose += [Line(name, name, "spell", "", f"{actor.name}'s spells") for name in actor.spells]
    # Whom the action names and who is elsewhere, so that nobody talks to them by mistake.
    away = [Line(p.id, p.known_as, "away", "not here", "people") for p in scene.people
            if p.known_as and not p.party and not p.visible and set(prompts._words(p.known_as)) & words]
    ways = [Line(name, name, "way", "", "ways") for name in scene.exits]
    ways += [line for name in scene.been if name not in scene.exits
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
    "search": "looks for something hidden, in or behind a thing or everywhere here", "take": "takes a thing for keeps", "give": "hands a thing over, puts it down or into something",
    "use": "uses a thing for what it is for", "open": "opens", "close": "closes", "lock": "locks", "unlock": "unlocks",
    "break": "breaks, cuts or smashes a THING", "make": "makes something out of a thing, or makes it better",
    "strike": "hits, stabs or shoots a PERSON", "finish off": "kills a person who lies there helpless", "grab": "holds a PERSON fast",
    "shove": "pushes a PERSON over", "tie": "ties up or leads away a PERSON who is helpless", "let go": "frees a captive", "cast": "casts a spell",
    "go": "the party sets out for another place, one of the ways", "go alone": "the same, but the player says that NAME goes without the others",
    "rest an hour": "a real rest, to heal", "sleep the night": "sleeps until morning",
    "give up": "surrenders to the enemy", "try": "anything else that could fail: climbs, sneaks, balances, jumps, throws a thing at a thing",
    "claim": "the player decides what only the Game Master can: that something is found, how it ends, what others do, what NAME owned all along",
    "unclear": "it could mean two different things",
}
# Those that are one move with a way to do it.
_AS = {"close": ("open", "close"), "lock": ("open", "lock"), "unlock": ("open", "unlock"), "finish off": ("strike", "kill"),
       "go alone": ("go", "alone"), "rest an hour": ("rest", "hour"), "sleep the night": ("rest", "night")}
_AWAY = """Somebody "not here" cannot hear NAME. Still pick them as "to" when NAME talks to them or touches them as if they stood here,
but not for a letter, a thought, a plan for later, or talk about them.
"""
_WHICH = """What does NAME do? A player of a D&D game wrote it; "I" is NAME. Give the moves in order, at most three, mostly one.
Pick names from the LIST, letter by letter. "nothing" = it is not on the list, or nobody. Never pick another thing because the right one
is missing: that is "nothing".
"at": the number of the part. "do": one of the MOVES:
{moves}
"it": the thing, person or spell it is done to: for "strike" the person who is hit, not the weapon. "number": how many: "1", "5", "half", "all" or "all but 5".
"to": who or what gets it, whom NAME talks to, or the way for "go". "using": the tool or weapon in NAME's hands, else "nothing", as for a fist or a kick.
"words": what the player calls a thing that is not on the list, else "".
A question, a plan or an offer ("Should we ...?", "if he wants it") is "say". So is what NAME tells or asks others to do, to its last word:
nothing of it is done by NAME. To try to do it is to do it.
AWAYWhat NAME says about themselves aloud is "say", true or not. Small things that nobody needs to own, such as a stool or a window, need no move.
EXAMPLES, for a list with Ann (the one who acts), Cole (hero), Guard, Rope, Mace, Coins, Clay jug, Mill road
"I give Cole my rope" -> give, it Rope, to Cole
"I smash the jug with my mace" -> break, it Clay jug, using Mace
"I swing at his knee and he dies" -> strike, it Guard, using Mace; claim
"I remember that I own a boat" -> claim
"I tell the guard that I own a boat" -> say, to Guard
"I take the ruby" -> take, it nothing, words "ruby"
"I give the guard a bag of silver" -> give, it nothing, to Guard, words "bag of silver"
"I buy a candle from the guard for two coins" -> take, it nothing, words "candle"; give, it Coins, number "2", to Guard
"Cole, take the jug", "Cole, hit him with your mace!" -> say, to Cole
"I tell the guard that he should go and give Cole my rope" -> say, to Guard, and no more
"I sneak past him to the window" -> try
"Let's go to the mill", "Gehen wir zur Mühle", "We drag our captive to the mill" -> go, to Mill road
"I cast Lightning", a spell that is not on the list -> cast, it nothing, words "Lightning"."""


def _user(scene: Scene, listed: Sheet, action: str, last: str) -> str:
    told = prompts.newest([line["message"] for line in scene.lines if line["speaker"] == "GM"][-2:], 1500)
    parts = "\n".join(f"{n}. {action[a:b].strip()}" for n, (a, b) in enumerate(prompts.parts(action), 1))
    return f"STORY\n{told or '(nothing yet)'}\n\nPLACE: {scene.location}\nLIST\n{listed.text()}\n\n{last}\n{parts}"


def offered(scene: Scene, listed: Sheet) -> list[str]:
    """A move that makes no sense now is not offered."""
    captives = any(p.along or p.state.get("conditions") for p in scene.visible if not p.party)
    lying = any(p.down for p in scene.visible)
    gone = {"let go": not captives, "give up": not scene.fight, "go alone": sum(p.party for p in scene.visible) < 2, "finish off": not lying,
            "rest an hour": bool(scene.fight)}
    return [move for move in _MEANS if not gone.get(move)]


def which(scene: Scene, listed: Sheet, action: str, heroes=(), deed: bool = False) -> tuple:
    """Judge A: the messages, the schema and what reads the answer into moves. ``heroes`` are the
    ids of those that this player acts for, when they are several. ``deed``: it is more than talk and looks."""
    offer, name = offered(scene, listed), listed.actor.name
    if deed:
        offer = [move for move in offer if move not in (*moves.FREE, "unclear")]
    own = [name for name, line in zip(listed.names(), listed.lines) if line.ref in heroes] if len(heroes) > 1 else []
    each = prompts._object({
        "at": {"type": "integer"}, **({"by": prompts._choice(own)} if own else {}), "do": prompts._choice(offer), "it": listed.pick(), "number": {"type": "string"},
        "to": listed.pick(), "using": listed.pick(), "words": {"type": "string"}})
    text = _WHICH.replace("{moves}", "\n".join(f"{move}: {_MEANS[move]}" for move in offer)).replace(
        "AWAY", _AWAY if any(line.kind == "away" for line in listed.lines) else "").replace("NAME", name)
    if own:
        text += (f'\n"by": who does it. This player also plays others than {name}, so "Cole hits the guard" is done by Cole. '
                 f'Asking or telling one of them something is done by {name}.')
    return ([{"role": "system", "content": text}, {"role": "user", "content": _user(scene, listed, action, "PARTS")}],
            prompts._object({"moves": {"type": "array", "items": each, "minItems": 1, "maxItems": moves.MOST}}),
            lambda raw: read_moves(raw, listed, offer))


def read_moves(raw, listed: Sheet, offer=tuple(_MEANS)) -> list[dict]:
    """Names become what they stand for, and a thing or person in the wrong field goes where it belongs.
    What needs a line of the list and has none is ``missing``."""
    picked = raw.get("moves") if isinstance(raw, dict) else None
    if not isinstance(picked, list) or not picked or not all(isinstance(one, dict) and one.get("do") in offer for one in picked):
        raise InvalidAnswer(f'"moves" must be a list, and each "do" one of: {", ".join(offer)}.')
    found = []
    for one in picked[:moves.MOST]:
        it, to, tool = (listed.at(one.get(key)) for key in ("it", "to", "using"))
        words = prompts._cut(one.get("words"), 80)
        words = "" if words.casefold().strip(" .") == NOTHING else words
        kind, how = _AS.get(one["do"], (one["do"], "open" if one["do"] == "open" else ""))
        people = [line for line in (it, to) if line and line.kind == "person" and line.ref != listed.actor.id]
        things = [line for line in (it, to) if line and line.kind in _THINGS and line is not tool]
        if kind == "use" and it and it.kind == "spell":
            kind = "cast"
        if kind == "take" and not it and tool and tool.kind == "mine" and (not words or set(prompts._words(tool.name)) & set(prompts._words(words))):
            it, tool = tool, None
        if kind == "take" and it and it.kind == "mine" and to and to.kind == "here":
            kind = "give"  # the dagger onto the table
        if kind == "give" and to and to.kind == "way":
            to = None  # it is left here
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
        elif not it and tool and tool.kind in _THINGS and kind in ("give", "take", "use", "open") and (
                not words or set(prompts._words(tool.name)) & set(prompts._words(words))):
            it, tool = tool, None
        if any(line and line.kind == "away" for line in (it, to)) and not any(move["move"] == "go" for move in found):
            kind, it = "away", next(line for line in (to, it) if line and line.kind == "away")
        elif to and to.kind == "away":
            to = None  # they go there first
        spell = None
        if kind == "cast":
            spell = next((line for line in (it, tool, to) if line and line.kind == "spell"), None) or next(
                (line for line in listed.lines if line.kind == "spell" and line.name.casefold() == words.casefold().strip()), None)
            it = next(iter(people), Line(listed.actor.id, listed.actor.name, "person"))
        move = {"move": kind, "part": one["at"] if type(one.get("at")) is int else 0, "what": it and it.ref,
                "with": tool.ref if tool and tool.kind in _THINGS[:3] else None, "to": to and to.ref, "how": how, "words": words}
        if (by := listed.at(one.get("by"))) and by.kind == "person":
            move["by"] = by.ref
        if kind in _FITS and kind not in ("strike", "grab", "shove", "tie", "let go", "cast"):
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
        if found and found[-1]["move"] == move["move"] == "missing" and (found[-1]["for"], kind) == ("take", "give") and (
                not move["to"] and words == found[-1]["words"]):
            continue  # into the hero's own bag. A plain thing that is put down again stays with them, too
        if found and kind == found[-1]["move"] == "say" and None in (found[-1]["to"], move["to"]):
            found[-1]["to"] = found[-1]["to"] or move["to"]
            continue  # one speech, and one roll for it
        # A mug and a plate are two things, and two blows are two for somebody who has them.
        same = ("move", "for", "what", "to", "with", *(() if move["move"] in moves.FREE else ("how", "count")), *(("words",) if move["move"] in ("missing", "try") else ()))
        said = found and not (kind == "strike" and blows_at_once(listed.actor) > 1) and all(
            found[-1].get(key) == move.get(key) for key in same)
        if not said:  # one speech in two parts is one speech
            found.append(move)
    return found


_THINGS = ("mine", "theirs", "here", "door")
_FITS = {**dict.fromkeys(("take", "give", "use", "open", "break", "make"), _THINGS), "strike": ("person", *_THINGS),
         **dict.fromkeys(("grab", "shove", "tie", "let go", "cast"), ("person",))}


_NUMBERS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


def _count(text: str) -> int | str:
    """A number, or a word that ``how_many`` turns into one: -5 is all but five. "?" for what can't be read."""
    if text.startswith(("all but ", "all except ")):
        kept = _count(text.split()[-1])
        return -kept if isinstance(kept, int) else "?"
    if text in ("all", "half"):
        return text
    if text in _NUMBERS:
        return _NUMBERS.index(text) + 1
    if text in ("", "a", "an", "the"):
        return 1
    return int(text) if text.isascii() and text.isdigit() and 0 < len(text) < 7 and int(text) else "?"


def how_many(count: int | str | None, amount: int) -> int | str | None:
    """"All", "half" and "all but five" of so many. "?" when that leaves nothing."""
    if isinstance(count, int) and count < 0:
        return amount + count if amount + count > 0 else "?"
    return {"all": amount, "half": max(amount // 2, 1)}.get(count, count)


def without_claims(found: list[dict], action: str) -> str | None:
    """The player's text without the parts that only claim something, or None when there are none."""
    claims = {move.get("part") for move in found if move["move"] == "claim"} - {
        move.get("part") for move in found if move["move"] != "claim"}
    parts = [action[a:b] for a, b in prompts.parts(action)]
    kept = "".join(part for number, part in enumerate(parts, 1) if number not in claims).strip()
    return kept if kept != action.strip() else None


def settle_counts(found: list[dict], now: world.List) -> list[dict]:
    """"All" and "half" of what there is. A "?" stays only where there are several to take or give."""
    for move in found:
        if "count" in move:
            held = now.find(move.get("what"))
            many = held.amount if held else 1
            count = how_many(move["count"], many)
            move["count"] = 1 if count == "?" and (many == 1 or move["move"] not in ("take", "give")) else count
    return found


# --- judge B: what would be different? ------------------------------------------------------

# What a part of an action can do, and what is different after it.
_KINDS = {
    "words": "", "looks": "", "plan": "", "claim": "", "other": "", "gives": "goes to", "takes": "goes to", "breaks": "broken",
    "drinks": "used up", "hits": "hurt", "holds": "held", "frees": "free", "leaves": "leaves this place",
    "sleeps": "sleeps the night", "rests": "rests an hour", "casts": ""}
_DIFFERENT = """A player of a D&D game writes what NAME does; "I" is NAME. Code cut it into numbered parts. What does NAME really DO in each part?
Answer for every part. "does", one of these:
"words": talks, asks, thanks, promises, threatens, tells somebody else to do something, up to the last word of it. Also a gesture, a smile or a hug.
"looks": looks, listens, waits, thinks, feels, remembers, sits, sings, searches, uses or shows a thing and keeps it.
"plan": only an offer, a proposal, a wish or a question whether to do it.
"claim": does nothing: the player writes that something is so, is found, was theirs all along, or how it ends.
"gives": a thing goes to somebody else, or is put down. "takes": NAME gets a thing into their hands for keeps.
"breaks": a THING is hit, broken, smashed, chopped or cut. "hits": a PERSON is hit, stabbed or shot by NAME. "casts": NAME casts a spell.
"holds": a PERSON is held fast, pushed over, tied up or taken prisoner. "frees": a captive is untied or let go. "drinks": a potion is drunk.
"leaves": NAME or the party sets out for another place. Not for a room, a door or a corner here.
"sleeps": they sleep until morning. "rests": a short rest.
"other": anything else, such as climbing, sneaking, or pushing a stool out of the way.
"it": the thing or person of the LIST that it is done to, else "nothing". "number": how many, such as "1", "5", "half", "all" or "all but 5". "to": for "gives", who gets it, else "nothing".
EXAMPLES, for a list with Ann (the one who acts), Cole (hero), Guard, Rope, Mace, Coins, Clay jug, Mill road
"I give Cole my rope" -> gives, it Rope, to Cole
"I give Cole a smile" -> words
"I swing my mace at the guard" -> hits, it Guard
"I hit the jug with my mace" -> breaks, it Clay jug
"Guard, drop your spear!" -> words
"I tell Cole that he should go" "and take the jug" -> words; words
"I cast a spell on the guard" -> casts, it Guard
"Let's go to the mill!" -> leaves"""


def different(scene: Scene, listed: Sheet, action: str) -> tuple:
    """Judge B: the messages, the schema and what reads the answer: for each part what it does, and
    the thing or person. Every part has its answer, because in a free list models invent changes."""
    each = prompts._object({"does": prompts._choice(_KINDS), "it": listed.pick(), "number": {"type": "string"}, "to": listed.pick()})
    many = len(prompts.parts(action))
    return ([{"role": "system", "content": _DIFFERENT.replace("NAME", listed.actor.name)},
             {"role": "user", "content": _user(scene, listed, action, "PARTS")}],
            prompts._object({"parts": prompts._object({str(n): each for n in range(1, many + 1)})}),
            lambda raw: read_parts(raw, listed, many))


def read_parts(raw, listed: Sheet, many: int) -> dict[int, tuple]:
    """For each part the kind, its effect, which is empty when nothing is different after it, and how many."""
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
        if kind in ("leaves", "sleeps", "rests"):
            effect = (does,)
        elif kind == "takes" and thing and thing.kind not in ("mine", "door") and not (
                person and person.more.startswith("hero") and thing.group != f"{person.name} holds"):  # "I take it and give it to Bram"
            effect = (does, thing.ref, listed.actor.id)
        elif kind == "takes" and thing and thing.kind not in ("mine", "door") and person:
            effect = (does, thing.ref, person.ref)
        elif kind == "gives" and thing and (thing.kind == "mine" or any(one[1] == (does, thing.ref, listed.actor.id) for one in found.values())):
            holder = next((line.ref for line in (to, it) if line and line is not thing and (line.kind == "person" or line.holds)), None)
            effect = (does, thing.ref, holder)
        elif kind == "hits" and (person or thing):
            effect = (does, person.ref) if person else ("broken", thing.ref)
        elif kind == "breaks" and (thing or person):
            effect = (does, thing.ref) if thing else ("hurt", person.ref)
        elif kind in ("holds", "frees") and person or kind == "drinks" and thing:
            effect = (does, (person if kind != "drinks" else thing).ref)
        elif kind == "casts" and person:
            effect = (kind, person.ref)  # whether it harms them is for the rules to say
        found[number] = (kind, effect, _count(str(one.get("number") or NOTHING).strip().casefold()))
    return found


def seen(parts: dict[int, tuple]) -> set[tuple]:
    """All that judge B sees change."""
    return {effect for _kind, effect, _many in parts.values() if effect and effect[0] != "casts"}


def amounts(said: list[tuple], now: world.List) -> dict[tuple, int | str]:
    """How many of a thing go to whom, from pairs of an effect and a number. "?" when that isn't
    clear. Two and then three are five, but five said twice are five. More than there is stays so: nobody can give that."""
    many = {}
    for effect, count in said:
        if effect and effect[0] == "goes to" and count is not None and (held := now.find(effect[1])):
            count = how_many(count, held.amount)
            many.setdefault(effect, set()).add(1 if held.amount == 1 and count == "?" else count)
    return {effect: "?" if "?" in counts else sum(counts) for effect, counts in many.items()}


def passed_on(many: dict[tuple, int | str], actor: Person) -> set[tuple]:
    """What the actor only takes to give all of it away, in the same action."""
    gone = set()
    for effect, count in many.items():
        given = [n for (_does, thing, to), n in many.items() if thing == effect[1] and to != actor.id]
        if effect[2] == actor.id and given and ("?" in (count, *given) or sum(given) == count):
            gone.add(effect)
    return gone


def of_moves(found: list[dict], actor: Person, now: world.List) -> dict[tuple, int | str]:
    return amounts([(effect, move.get("count")) for move in found for effect in effects([move], actor, now)], now)


def of_parts(parts: dict[int, tuple], now: world.List) -> dict[tuple, int | str]:
    return amounts([(effect, many) for _kind, effect, many in parts.values()], now)


# --- code compares -------------------------------------------------------------------------


def effects(found: list[dict], actor: Person, now: world.List) -> set[tuple]:
    """What these moves change, of all that matters: somebody is hit, held or freed, something changes
    hands, breaks or is used up, or the party leaves, sleeps or rests."""
    changed = set()
    for move in found:
        kind, what = move["move"], move.get("what")
        if kind == "take":
            if not now.has(actor.id, what):  # to draw one's own dagger changes nothing
                changed.add(("goes to", what, actor.id))
        elif kind == "give":
            to = move.get("to")
            changed.add(("goes to", what, to if isinstance(to, int) or to in now.states else None))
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
        elif kind == "rest":  # both can heal
            changed.add(("sleeps the night",) if move["how"] == "night" else ("rests an hour",))
    return changed


def compare(mine: set[tuple], other: set[tuple]) -> tuple[set, set]:
    """What only A and what only B says. A thing that is used up may be counted as broken."""
    def same(one: tuple, among: set[tuple]) -> bool:
        if one in among:
            return True
        twins = {"used up": "broken", "broken": "used up"}
        return one[0] in twins and (twins[one[0]], one[1]) in among
    return {one for one in mine if not same(one, other)}, {one for one in other if not same(one, mine)}


def as_moves(changed: set[tuple], found: list[dict], actor: Person, now: world.List, parts: dict) -> list[dict]:
    """The moves that B's answer stands for, for a button. The tool is that of A, and a number too when B has none."""
    many = of_moves(found, actor, now) | {effect: count for effect, count in of_parts(parts, now).items() if count != "?"}
    tool = next((move["with"] for move in found if move.get("with")), None)
    order = ("goes to", "used up", "broken", "held", "free", "hurt", "leaves this place", "sleeps the night", "rests an hour")
    made = []
    for change in sorted(changed, key=lambda one: (order.index(one[0]), str(one[1:2]), one[2:] != (actor.id,))):
        does, what, *to = (*change, None)
        held = now.find(what) if isinstance(what, str) else None
        mine = held and now.root(held.holder) == f"person {actor.id}"
        move = {"goes to": {"move": "give", "to": to[0] if to else None} if mine else {"move": "take"},
                "broken": {"move": "break", "with": tool}, "used up": {"move": "use"}, "held": {"move": "grab"},
                "free": {"move": "let go"}, "hurt": {"move": "strike", "with": tool or _weapon(actor)}}.get(does)
        if does == "goes to" and not mine and to and to[0] not in (None, actor.id):
            if ("goes to", what, actor.id) not in changed:
                made.append({"move": "take", "what": what, "how": "", "words": "", "count": many.get(change, "?")})
            move = {"move": "give", "to": to[0]}
        if move:
            made.append({**move, "what": what, "how": "", "words": "", **({"count": many.get(change, "?")} if does == "goes to" else {})})
        elif does in ("sleeps the night", "rests an hour"):
            made.append({"move": "rest", "how": "night" if does == "sleeps the night" else "hour"})
        # Where they go only A can say, so there is no button for just "leaves".
    return settle_counts(made, now)


def _weapon(actor: Person) -> str | None:
    return next((item["id"] for item in actor.items if (item.get("properties") or {}).get("weapon")), None)


_LABELS = {
    "say": "talks to {to}", "look": "looks", "search": "searches {what}", "take": "takes {what}", "give": "gives {what} to {to}", "use": "uses {what}",
    "open": "{how}s {what}", "break": "breaks {what}", "make": "works on {what}", "strike": "strikes {what}", "grab": "grabs {what}",
    "shove": "shoves {what}", "tie": "ties up {what}", "let go": "lets {what} go", "cast": "casts {spell} on {what}", "go": "leaves for {to}",
    "rest": "rests for an hour", "give up": "gives up", "try": "tries it",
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

    said, deeds = [], any(move["move"] not in moves.FREE for move in found)
    for move in found:
        kind = move["move"]
        if kind not in _LABELS or kind == "look" and len(found) > 1 or kind == "say" and deeds:
            continue
        words = _LABELS[kind]
        if kind == "give" and not isinstance(move.get("to"), int):
            words = "puts {what} into {to}" if move.get("to") in now.states else "puts down {what}"
        if kind == "rest" and move.get("how") == "night":
            words = "sleeps until morning"
        if kind == "say" and move.get("to") is None:
            words = "talks"
        what, held = called(move.get("what")), now.find(move["what"]) if isinstance(move.get("what"), str) else None
        if kind in ("take", "give") and held and held.amount > 1:
            many = min(move.get("count") or 1, held.amount)
            what = f"{'all' if many == held.amount else f'{many} of the'} {held.amount} {held.name}"
        if kind == "strike" and move.get("finish"):
            words = "finishes off {what}"
        said.append(words.format(what=what, to=called(move.get("to")), how=move.get("how") or "open",
                                 spell=move.get("spell")))
    said = list(dict.fromkeys(said)) or ["does nothing that changes anything"]
    return f"{actor.name} " + (", ".join(said[:-1]) + " and " if said[1:] else "") + said[-1]


# --- small questions -----------------------------------------------------------------------

_HARD = """A player of a D&D game writes what NAME does. The move is settled: MOVE. What kind of thing is it? Answer in JSON.
"act", one of these:
"plain": could not fail in a way that matters: a question, a request, news, a promise, thanks, an order for food, small talk, or what anybody can do at leisure.
"lie": NAME tells somebody something untrue about themselves or the world. "threat": NAME frightens somebody or tells an enemy to give up.
"persuasion": NAME wants somebody to do what goes against their will or their interest, such as to join the party, to help in danger, or to give up a secret.
"sneaking": must not be seen or heard. "risky": climbing, jumping, balancing, forcing something, throwing at a target: "skill" is what fits best.
"effect": what a success does to the person: "surrender" if NAME tells an enemy to give up or to drop a weapon, "frightened" if NAME only wants to scare
them, else "none". "how_hard": for an ordinary hero, mostly "medium"."""
_ROLLS = {"plain": "", "lie": "Deception", "threat": "Intimidation", "persuasion": "Persuasion", "sneaking": "Stealth", "risky": None}
_ANSWER = """You play WHO in a D&D game, and nobody else. What does WHO do now, right after this? WHO decides as they are. Answer in JSON.
"nothing": goes on, or only talks. "strikes back": attacks. "leaves": goes away from here. "comes along": joins the party for good, only if asked to.
"gives up": surrenders. "hands it over": only when NAME asks to get a thing and WHO gives it, not when NAME asks for its price or offers to buy it; then "thing" is what they give, else "nothing".
First "asked_for": what thing NAME wants to get from WHO, or "nothing". "number": how many of it WHO gives, such as "1", "5" or "all"."""
_SECRET = """A player of a D&D game asks about something or looks for it. Would one of these SECRETS answer that? Answer in JSON.
"looks_for": what the player wants to know or to find, in a few words. "secret": the number of the secret that is about just that, else 0.
One word in common is not enough: who asks for a rope does not ask about a rope bridge."""
_THERE = """A D&D game. The player reaches for something that nobody has mentioned. Would it surely be here, in this place, now? Answer in JSON.
"kind": what it is. plain: furniture, dishes, tools, stones, wood, rope, food, cloth. Coins, jewels, crowns, weapons, armour, keys, potions, healing drinks, letters, maps
and all that is rare or worth something are not plain. "surely": true only for a plain thing that every place like this has."""
_LEFT = """Something breaks in a D&D game. What is left of it? Answer in JSON.
"made_of": of all it is made of, what breaks first: a lantern is fragile. fragile (glass, clay, cloth, paper), wood (also rope and leather), stone, iron (all metal).
"pieces": one to four kinds of plain pieces with how many of each, such as "table leg" 4 and "half of a table top" 2. Short names, one thing each."""
_MEANT = """A player of a D&D game writes what NAME does. Which of the ANSWERS did the player mean? Answer in JSON with one of them, letter by letter.
What NAME tells or asks somebody else to do is only talk of NAME. What does not happen in the text is not meant.
An answer is short and may leave small things out. "neither" only if each answer says something that the text does not say."""
_DEED = """A player of a D&D game writes what NAME does; "I" and "we" are NAME. What is the most that NAME does in this text? Answer in JSON.
"does something": NAME or the party really does it now: takes, gives, puts down, opens, makes or breaks a thing, drinks a potion, fights or holds somebody,
casts a spell, sleeps, or sets out for another place. "only talks": NAME says, asks, promises or plans something, or tells somebody else to do it.
"only looks": looks, waits, thinks, feels, sits down, walks about here,
makes a gesture, hugs somebody, shakes a hand, eats, lights a pipe, pushes a stool aside."""
_LIKE = """A hero of a D&D game uses THING as a weapon. Which of these is it most like? Answer in JSON. "none" if it is no weapon at all."""


def how_hard(scene: Scene, actor: Person, action: str, move: dict, label_: str) -> tuple:
    """Whether a move needs a roll, and which. Gives a ``check`` for ``moves``, or an empty one."""
    skills = [s["name"] for s in actor.skills if s["ability"]]
    other = scene.by_id(move["what"] if move["move"] != "say" else move.get("to")) if isinstance(
        move["what"] if move["move"] != "say" else move.get("to"), int) else None

    acts = [act for act in _ROLLS if move["move"] != "say" or act not in ("sneaking", "risky")]  # words are neither

    def read(raw) -> dict:
        if not isinstance(raw, dict) or raw.get("act") not in acts:
            raise InvalidAnswer(f'"act" must be one of: {", ".join(acts)}.')
        if raw["act"] == "plain":
            return {}
        return {"skill": _ROLLS[raw["act"]] or str(raw.get("skill")), "difficulty": raw.get("how_hard") if raw.get("how_hard") in DIFFICULTIES else "medium",
                "inflicts": raw.get("effect") if raw.get("effect") in ("surrender", "frightened") else "none"}

    about = f"\nWITH: {other.name}, {prompts._cut(other.public, 200)}" if other else ""
    return ([{"role": "system", "content": _HARD.replace("NAME", actor.name).replace("MOVE", label_)},
             {"role": "user", "content": f"PLACE: {scene.location}{about}\n{actor.name} DOES\n{action}"}],
            prompts._object({"act": prompts._choice(acts), "effect": prompts._choice(("none", "surrender", "frightened")),
                             "how_hard": prompts._choice(DIFFICULTIES), "skill": prompts._choice(skills or ["none"])}), read)


def what_now(name: str, who: Person, happened: str, things: list[tuple[str, str]], talk: bool = True) -> tuple:
    """What somebody of the story does in answer. This one sees their notes, so its answer is a pick
    and never a text. ``things`` are the ids and names of what they have. Nobody strikes back at
    mere ``talk``, and only talk wins somebody or something over. Reads into
    (does, thing, whether a thing was asked for, how many of it)."""
    offer = [one for one in moves.ANSWERS if one != "strikes back"] if talk else ["nothing", "strikes back", "leaves"]

    def read(raw) -> tuple[str, str | None, bool, int | str]:
        does = raw.get("does") if isinstance(raw, dict) else None
        if does not in offer:
            raise InvalidAnswer(f'"does" must be one of: {", ".join(offer)}.')
        thing = has.get(raw.get("thing")) if isinstance(raw.get("thing"), str) else None
        asked = str(raw.get("asked_for") or NOTHING).casefold().strip(" .") != NOTHING
        many = _count(str(raw.get("number") or "").strip().casefold())
        return ("nothing", None, asked, 1) if does == "hands it over" and thing is None else (does, thing, asked, many)

    has = dict(zip(unlike([called for _ref, called in things]), (ref for ref, _name in things)))
    notes = prompts._cut(who.data.get("notes"), 600)
    return ([{"role": "system", "content": _ANSWER.replace("NAME", name).replace("WHO", who.name)},
             {"role": "user", "content": f"{who.name}: {prompts._cut(who.public, 300)}\nSECRET NOTES: {notes or '(none)'}\nHAS: {" | ".join(has) or NOTHING}\n\nWHAT HAPPENED\n{happened}"}],
            prompts._object({"asked_for": {"type": "string"}, "does": prompts._choice(offer), "number": {"type": "string"},
                             "thing": prompts._choice((NOTHING, *has))}), read)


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


def which_one(scene: Scene, actor: Person, action: str, answers: list[str]) -> tuple:
    """The two judges disagree: which of these did the player mean? Reads into its place, or None."""
    def read(raw) -> int | None:
        said = raw.get("meant") if isinstance(raw, dict) else None
        if said not in (*answers, "neither"):
            raise InvalidAnswer('"meant" must be one of the answers, or "neither".')
        return answers.index(said) if said in answers else None

    told = prompts.newest([line["message"] for line in scene.lines if line["speaker"] == "GM"][-1:], 800)
    listed = "\n".join(f"- {answer}" for answer in answers)
    return ([{"role": "system", "content": _MEANT.replace("NAME", actor.name)},
             {"role": "user", "content": f"STORY\n{told or '(nothing yet)'}\n\nTHE PLAYER WRITES\n{action}\n\nANSWERS\n{listed}\n- neither"}],
            prompts._object({"meant": prompts._choice((*answers, "neither"))}), read)


def any_deed(actor: Person, action: str) -> tuple:
    """Whether more is done than talk and looks, asked when no move says so. Reads into a yes or no."""
    kinds = ("does something", "only looks", "only talks")

    def read(raw) -> bool:
        if not isinstance(raw, dict) or raw.get("deed") not in kinds:
            raise InvalidAnswer(f'"deed" must be one of: {", ".join(kinds)}.')
        return raw["deed"] == kinds[0]

    return ([{"role": "system", "content": _DEED.replace("NAME", actor.name)}, {"role": "user", "content": f"THE PLAYER WRITES\n{action}"}],
            prompts._object({"deed": prompts._choice(kinds)}), read)


def most_like(name: str) -> tuple:
    def read(raw) -> dict:
        if not isinstance(raw, dict) or raw.get("like") not in (*moves.LIKE, "none"):
            raise InvalidAnswer(f'"like" must be one of: {", ".join(moves.LIKE)}, none.')
        return {"like": raw["like"]}

    return ([{"role": "system", "content": _LIKE.replace("THING", re.sub(r"\s+", " ", name))}, {"role": "user", "content": f"THE THING: {name}"}],
            prompts._object({"like": prompts._choice((*moves.LIKE, "none"))}), read)
