"""The questions about an action, asked over a list of what is there.

Two judges read the same action: ``reading`` says what is done, and the second one here what would be different
afterwards. Code knows what the moves would change, and lays that beside it (``compare``). Models answer with names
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

NOTHING = "nothing"  # on the list


@dataclass
class Line:
    ref: int | str  # a person's id, the id of a thing or door, or the name of a place or spell
    name: str
    kind: str  # person, mine, theirs, here, door, way, spell
    more: str = ""
    group: str = ""
    holds: bool = False  # a chest, and not a counter: what is laid there just lies here
    weapon: bool = False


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
    for line in loose:
        line.weapon = bool(now.find(line.ref).powers.get("weapon"))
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


def _user(scene: Scene, listed: Sheet, action: str, last: str) -> str:
    told = prompts.newest([line["message"] for line in scene.lines if line["speaker"] == "GM"][-2:], 1500)
    parts = "\n".join(f"{n}. {action[a:b].strip()}" for n, (a, b) in enumerate(prompts.parts(action), 1))
    return f"STORY\n{told or '(nothing yet)'}\n\nPLACE: {scene.location}\nLIST\n{listed.text()}\n\n{last}\n{parts}"


_THINGS = ("mine", "theirs", "here", "door")
_NUMBERS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
            "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty")


_FRACTIONS = {"half": 2, "a half": 2, "a third": 3, "one third": 3, "quarter": 4, "a quarter": 4}  # "the third" is one of them


def _count(text: str) -> int | str:
    """A number, or a word that ``how_many`` turns into one: -5 is all but five. "?" for what can't be read."""
    if text.startswith(("all but ", "all except ")):
        kept = _count(text.split()[-1])
        return -kept if isinstance(kept, int) else "?"
    if text in ("all", *_FRACTIONS):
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
    return amount if count == "all" else max(amount // _FRACTIONS[count], 1) if count in _FRACTIONS else count


class _Hand:
    """How many of one stack the actor can give in the course of an action."""

    def __init__(self, move: dict | None, many: int):
        # ``move`` is the take they have it from. What is handed on from the counter is taken as it is given.
        self.move, self.many, self.handed, self.given = move, many, bool(move and move.get("handed")), 0
        if self.handed:
            move["count"] = 0
        self.whole = self.left = many if self.handed or not move else move["count"]

    def take(self, count: int) -> None:
        """Two and then three are one take of five, but five said twice are five, unless some were given away in between."""
        if count == self.move["count"] and not self.given:
            return
        if self.handed:
            self.whole = self.left = 0
            self.handed = False
        count = min(count, self.many - self.move["count"])
        self.whole, self.left, self.move["count"] = self.whole + count, self.left + count, self.move["count"] + count

    def give(self, count: int) -> bool:
        if not 0 < count <= self.left:
            return False
        self.left, self.given = self.left - count, self.given + count
        if self.handed:
            self.move["count"] += count
        return True


def settle_counts(found: list[dict], actor: Person, now: world.List) -> list[dict]:
    """"All" and "half" of what is in hand by then: after "I take five", "all of them" are five. A "?" stays
    only where there are several to take or give. A give of more than is left is marked ``short``."""
    kept, hands, given, last = [], {}, set(), None
    for move in found:
        kind, what, count = move["move"], move.get("what"), move.get("count")
        if "count" in move:
            held = now.find(what)
            many = held.amount if held else 1
            hand, to = hands.get(what), (what, move.get("to"))
            if kind == "give" and hand:
                if not hand.left and not isinstance(count, int) and to in given:
                    continue  # "I give them to Bram. All of them."
                count = how_many(count, hand.whole if count in _FRACTIONS else hand.left)
            else:
                count = how_many(count, many)
            if count == "?" and (many == 1 or kind not in ("take", "give")):
                count = 1
            if kind == "give" and last and last["move"] == "give" and (last["what"], last.get("to"), last["count"]) == (*to, count):
                continue  # "I give her a coin. Thank you, I say. I press the coin into her hand."
            move["count"] = count
            if held and isinstance(count, int) and kind == "take":
                move["count"] = count = min(count, many)
                if hand and now.has(actor.id, what):  # some of their own, and no more than they still have
                    hand.whole = hand.left = min(count, hand.left)
                elif hand and hand.move:
                    hand.take(count)
                    last = move
                    continue
                else:
                    hands[what] = _Hand(move, many)
            elif held and isinstance(count, int) and kind == "give":
                if not hands.setdefault(what, _Hand(None, many)).give(count):
                    move["short"] = True
                given.add(to)
        kept.append(move)
        last = last if kind in moves.FREE else move
    return [move for move in kept if move["move"] != "take" or move.get("count") != 0]


# --- the second judge: what would be different? ------------------------------------------------------

# What a part of an action can do, and what is different after it.
_KINDS = {
    "words": "", "looks": "", "plan": "", "claim": "", "other": "", "gives": "goes to", "takes": "goes to", "breaks": "broken",
    "drinks": "used up", "hits": "hurt", "holds": "held", "frees": "free", "leaves": "leaves this place",
    "sleeps": "sleeps the night", "rests": "", "casts": ""}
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
"it": the thing or person of the LIST that it is done to, else "nothing". "number": how many, such as "1", "5", "half", "all" or "all but 5". "to": for "gives", who gets it, for "leaves" the way, else "nothing".
EXAMPLES, for a list with Ann (the one who acts), Cole (hero), Guard, Rope, Mace, Coins, Clay jug, Mill road
"I give Cole my rope" -> gives, it Rope, to Cole
"I give Cole a smile" -> words
"I swing my mace at the guard" -> hits, it Guard
"I hit the jug with my mace" -> breaks, it Clay jug
"Guard, drop your spear!" -> words
"I tell Cole that he should go" "and take the jug" -> words; words
"I cast a spell on the guard" -> casts, it Guard
"Let's go to the mill!" -> leaves, to Mill road"""


def different(scene: Scene, listed: Sheet, action: str) -> tuple:
    """The second judge: the messages, the schema and what reads the answer: for each part what it does, and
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
        person = next((line for line in (it, to) if line and line.kind == "person" and line.ref != listed.actor.id), None)
        thing = next((line for line in (it, to) if line and line.kind in _THINGS), None)
        # A bell held on the barrel, or a mace left in the corner: their hands are free of it.
        if thing and thing is it and it.kind == "mine" and (
                kind == "holds" and to and to.kind in _THINGS and to is not it or kind == "leaves" and not (to and to.kind == "way")):
            kind = "gives"
        does, effect = _KINDS[kind], ()
        if kind in ("leaves", "sleeps"):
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
        if kind == "leaves":  # where to, in place of how many
            found[number] = (kind, effect, next((line.ref for line in (to, it) if line and line.kind == "way"), "?"))
            continue
        found[number] = (kind, effect, _count(str(one.get("number") or NOTHING).strip().casefold()))
    return found


def seen(parts: dict[int, tuple]) -> set[tuple]:
    """All that the second judge sees change."""
    return {effect for _kind, effect, _many in parts.values() if effect and effect[0] != "casts"}


def amounts(said: list[tuple], now: world.List) -> dict[tuple, int | str]:
    """How many of a thing go to whom, from pairs of an effect and a number. "?" when that isn't
    clear. Two and then three are five. More than there is stays so: nobody can give that."""
    many = {}
    for effect, count in said:
        if effect and effect[0] == "goes to" and count is not None and (held := now.find(effect[1])):
            count = how_many(count, held.amount)
            many.setdefault(effect, []).append(1 if held.amount == 1 and count == "?" else count)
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


def of_parts(parts: dict[int, tuple], actor: Person, now: world.List) -> dict[tuple, int | str]:
    """The same for the second judge, whose "all" is what is in hand by then, too. What it says twice is said once."""
    said = [(effect, many) for _kind, effect, many in parts.values() if effect and effect[0] == "goes to"]
    found = [{"move": "take" if to == actor.id else "give", "what": thing, "to": to, "count": many} for (_does, thing, to), many in said]
    return amounts([(("goes to", move["what"], move["to"]), move["count"]) for move in settle_counts(found, actor, now)], now)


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


def as_moves(changed: set[tuple], found: list[dict], actor: Person, now: world.List, parts: dict) -> list[dict]:
    """The moves that the second answer stands for, for a button. The tool is that of the reading, and a number too when it has none."""
    many = of_moves(found, actor, now) | {effect: count for effect, count in of_parts(parts, actor, now).items() if count != "?"}
    tool = next((move["with"] for move in found if move.get("with")), None)
    order = ("goes to", "used up", "broken", "held", "free", "hurt", "leaves this place", "sleeps the night")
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
        elif does == "sleeps the night":
            made.append({"move": "rest", "how": "night"})
        elif does == "leaves this place" and (way := next((way for kind, _effect, way in parts.values() if kind == "leaves" and way != "?"), None)):
            made.append({"move": "go", "to": way, "how": "", "words": ""})
    return settle_counts(made, actor, now)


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
    sums = {}
    for move in found:
        if move["move"] == "give":
            to = move["what"], move.get("to")
            sums[to] = sums.get(to, 0) + (move.get("count") or 1)
    for move in found:
        kind = move["move"]
        if kind not in _LABELS or kind == "look" and len(found) > 1 or kind == "say" and deeds:
            continue
        words = _LABELS[kind]
        if kind == "give" and not isinstance(move.get("to"), int):
            words = "puts {what} into {to}" if move.get("to") in now.states else "puts down {what}"
        if kind == "use" and isinstance(move.get("to"), int) and move["to"] != actor.id:
            words = "uses {what} for {to}"
        if kind == "rest" and move.get("how") == "night":
            words = "sleeps until morning"
        if kind == "say" and move.get("to") is None:
            words = "talks"
        what, held = f"the {move['adds']}" if move.get("adds") else called(move.get("what")), now.find(move["what"]) if isinstance(move.get("what"), str) else None
        if kind in ("take", "give") and held and held.amount > 1:
            many = min(sums[move["what"], move.get("to")] if kind == "give" else move.get("count") or 1, held.amount)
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
_ASKS = """A D&D game. Does NAME ask WHO for the THING? Answer in JSON.
"wants": what NAME wants of WHO, in a few words. "asks": true only if WHO is to hand NAME the THING or to drop it, for good or for a while. NAME may call it "it",
or by another word, or spell it wrong, or want all that WHO has. false for a question about something else, for talk, a joke, a threat, an offer, or if NAME wants another thing."""
_SECRET = """A player of a D&D game asks about something or looks for it. Would one of these SECRETS answer that? Answer in JSON.
"looks_for": what the player wants to know or to find, in a few words. "secret": the number of the secret that is about just that, else 0.
One word in common is not enough: who asks for a rope does not ask about a rope bridge."""
_THERE = """A D&D game. The player reaches for a THING that is on no list. Is it an ordinary thing that can be here, in this place, now? Answer in JSON.
"kind": what it is. plain: furniture, dishes, tools, stones, wood, rope, food, cloth, clothes. nothing: no thing that a hand can hold, such as a hug, a look or a part of the body.
magic: a wand, or whatever can do more than its like. Coins, jewels, crowns, silver, weapons, armour, keys, potions, poison, letters, maps and all that is rare or worth something are not plain.
"own": true only if the text says that it was NAME's own before: "I dry my shoes", "I drop my comb". false for what NAME only now takes, finds, fetches or puts into a pocket.
"where": somebody: on the body, in the clothes, the bag or the hand of somebody else. here: anywhere else, or the text does not say.
"fits": how well it fits this place, whatever the text says. always: every place like this has it. usual: nobody would wonder to see it here: a ladder in a barn. odd: people would wonder: a harp in a barn.
"after": where it is when NAME is done. kept: NAME or somebody else has it, or it was only used. gone: put into a fire, eaten, or left behind here."""
_LEFT = """Something breaks in a D&D game. What is left of it? Answer in JSON.
"made_of": of all it is made of, what breaks first: a lantern is fragile. fragile (glass, clay, cloth, paper), wood (also rope and leather), stone, iron (all metal).
"pieces": one to four kinds of plain pieces with how many of each, such as "table leg" 4 and "half of a table top" 2. Short names, one thing each."""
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


def asks_for(name: str, who: Person, thing: str, action: str) -> tuple:
    """Whether the player really asks for the thing that somebody is about to hand over. Reads into yes or no."""
    def read(raw) -> bool:
        if not isinstance(raw, dict) or not isinstance(raw.get("asks"), bool):
            raise InvalidAnswer('"asks" must be true or false.')
        return raw["asks"]

    return ([{"role": "system", "content": _ASKS.replace("NAME", name).replace("WHO", who.name)},
             {"role": "user", "content": f"THE THING: {who.name}'s {thing}\n\n{name.upper()} WRITES\n{action}"}],
            prompts._object({"wants": {"type": "string"}, "asks": {"type": "boolean"}}), read)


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


def ordinary(scene: Scene, name: str, action: str, words: str) -> tuple:
    """Whether a thing that is on no list is so ordinary that it can be here. Reads into three: how it fits,
    "always", "usual" or "" for what does not come in this way (it is worth something, or somebody else has it on them);
    whether it is only clothes or a trifle that the hero had before; and whether somebody still has it afterwards."""
    kinds, wheres, fits, ends = (world.PLAIN, "nothing", "magic", *world.WEIGHTY), ("here", "somebody"), ("always", "usual", "odd"), ("kept", "gone")

    def read(raw) -> tuple[str, bool, bool]:
        if not isinstance(raw, dict) or not isinstance(raw.get("own"), bool) or not all(
                raw.get(key) in known for key, known in (("kind", kinds), ("where", wheres), ("fits", fits), ("after", ends))):
            raise InvalidAnswer('"kind", "own", "where", "fits" and "after" must each be one of their choices.')
        here = raw["where"] == "here"
        return (raw["fits"] if here and raw["kind"] == world.PLAIN and raw["fits"] != "odd" else "",
                raw["own"] and here and raw["kind"] in (world.PLAIN, "nothing"), raw["after"] == "kept")  # a sleeve is no thing to hold

    told = prompts.newest([line["message"] for line in scene.lines if line["speaker"] == "GM"][-2:], 1200)
    place = prompts._cut((scene.place or {}).get("public"), 400)
    seen = ", ".join(prompts.around(scene.things))
    wrote = prompts._cut(" ".join(action.split()), 600)
    return ([{"role": "system", "content": _THERE.replace("NAME", name)},
             {"role": "user", "content": f"PLACE: {scene.location}. {place}\nHERE: {seen or '(nothing noted)'}\nSTORY\n{told or '(nothing yet)'}\n\n"
                                         f"{name.upper()} WRITES\n{wrote}\n\nTHE THING: {words}"}],
            prompts._object({"kind": prompts._choice(kinds), "own": {"type": "boolean"}, "where": prompts._choice(wheres), "fits": prompts._choice(fits), "after": prompts._choice(ends)}), read)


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
