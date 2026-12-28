"""First understand, then look up: what an action says part by part in the player's own words, and
only after that which entry of the list each of these words means.

A model that sees the list while it reads takes the oak table for a wall that isn't on it. So the
reading sees no things, and what it finds is looked up by its name, or by a second question when no
name fits. Code turns both into moves. ``check`` lays them beside what the second judge saw change."""
from __future__ import annotations

import difflib
import re

from sakaki_gm.table import examples, moves, prompts, spells
from sakaki_gm.table import questions as q
from sakaki_gm.table.judge import WEAPONS, _single
from sakaki_gm.table.prompts import InvalidAnswer
from sakaki_gm.table.rules import TurnRefused, blows_at_once
from sakaki_gm.table.store import Scene

NONE = "none of these"
# How long the reading may take, the looking up, and the second judge after both.
FIRST, LOOKUP, SECOND = 20, 15, 4

# What a part can be, how it is told to the model, and what is done.
_DOES = {
    "says": ("talks, asks, answers, greets, promises, threatens, jokes, makes a gesture, hugs somebody", "say"),
    "tells to do": ("tells or asks somebody else to do something: nothing of it is done by NAME", "say"),
    "plans": ("only an idea, an offer, a wish or a question whether to do it", "say"),
    "looks": ("looks with the eyes only, listens, waits, thinks, feels, remembers, sits, eats, lights something, walks about in this place", "look"),
    "readies": ("only draws, lifts, shows or plays with a thing that they have already, and keeps it", "look"),
    "searches": ("searches a place or a thing, checks under or behind it; \"it\" is where", "search"),
    "takes": ("gets a thing they did not have: picks up, grabs, snatches, steals, fetches, keeps it, puts it into their own bag", "take"),
    "hands over": ("gives, throws or pays a thing to a person; \"to\" is who gets it", "give"),
    "puts down": ("leaves, lays, drops, hangs up or puts a thing somewhere outside their own bag; \"to\" is where", "give"),
    "buys": ("\"it\" is what NAME gets, \"to\" is the seller, \"using\" is the price if it is named", "buy"),
    "drinks potion": ("drinks or uses up a potion", "use"),
    "opens": ("a door or a chest", "open"), "closes": ("a door or a chest", "close"),
    "locks": ("locks or bars it", "lock"), "unlocks": ("unlocks it or picks the lock", "unlock"),
    "breaks": ("breaks, cuts, tears or smashes a thing", "break"), "makes": ("makes something out of a thing, or makes it better", "make"),
    "hits": ("hits, stabs, shoots or attacks a person, also once more; \"it\" is who, \"using\" the weapon if it is named", "strike"),
    "kicks": ("kicks, punches, bites or butts a person: with the own body and no weapon; \"it\" is who", "strike"),
    "kills helpless": ("kills somebody who lies there helpless, and the player says that they are to die", "finish off"),
    "holds": ("grabs a person and holds them fast", "grab"), "pushes over": ("pushes, trips or tackles a person to the ground", "shove"),
    "ties up": ("ties or binds a person or takes them prisoner", "tie"), "frees": ("unties a captive or lets them go", "let go"),
    "casts": ("casts a spell: \"using\" is the spell, \"it\" on whom", "cast"),
    "sets out": ("walks, goes, leads or leaves with the party for another of the PLACES or for one farther away, not for a room or a corner here; also with a captive; \"to\" is where", "go"),
    "sets out alone": ("the same, but the player says that NAME goes without the others", "go alone"),
    "rests": ("a real rest of an hour", "rest an hour"), "sleeps": ("sleeps until morning", "sleep the night"),
    "surrenders": ("gives up to the enemy", "give up"),
    "sneaks": ("sneaks, hides, or does something so that nobody sees it", "try"),
    "tries": ("anything else that could fail: climbs, jumps, sneaks, balances, throws at a target", "try"),
    "decides": ("not a deed: the player writes how something ends, or that something is found or was theirs all along; not for a question, a joke or a memory: that is \"says\"", "claim"),
    "more": ("nothing new: it only says more about the part before or after, such as why, how, where or to whom", "look"),
}
_READ = """A player of a D&D game writes what NAME does; "I" and "we" are NAME. Code cut the text into numbered parts. What does NAME do in each part?
The text may be misspelled or in another language. Answer for every part, in JSON.
"does", one of these:
{does}
"it": what or whom it is done to, in the player's own words, such as "his club". For "it", "him" or "both of them" write what these words stand for.
Several things: put ";" between them. "" if there is none.
"number": how many, in digits, such as "1" or "15", or "half", "all", "all but 5" (also for the rest, when 5 were kept). "a" and "one of" are "1", "my coins" are "all". "" if the text does not say.
"to": who gets it, whom NAME talks to, or where to, in the player's own words, else "".
"using": the weapon, tool, spell or price, in the player's own words. "" if the text names none, as in "I stab him": never guess one.
Write only what the text says, also if NAME cannot have such a thing.
EXAMPLES, Ann acts
{examples}"""
_EXAMPLES = (
    '"I pick up the jug" "and put it on the shelf" -> takes, it "jug"; puts down, it "jug", to "shelf"',
    '"I fold the map" "and put it into my bag" -> more; takes, it "map"',
    '"I draw my spear" "and stab him with it" -> readies, it "spear"; hits, it "guard", using "spear"',
    '"Here Cole, take three of my coins" "and buy yourself a hat" -> hands over, it "coins", number "3", to "Cole"; tells to do',
    '"Cole gets my rope" -> hands over, it "rope", to "Cole"',
    '"I tell Cole that he should go" "and take the jug" -> tells to do, to "Cole"; tells to do, to "Cole"',
    '"come on Cole we are going to teh mil" -> sets out, to "mill"',
    '"We walk back to the mill" "and I look for the miller" -> sets out, to "mill"; looks',
    '"I give him a kick" -> kicks, it "guard"',
    '"We drag our captive to the mill" -> sets out, to "mill"',
    '"I give the guard two coins for his hat" -> buys, it "hat", to "guard", using "two coins"',
    '"I climb over the wall" "and hit the guard" -> tries; hits, it "guard"',
    '"I roll the map up in my cloak" "and take both" -> more; takes, it "map; cloak"',
    '"I press five coins" "into his hand" "so he can eat" -> hands over, it "coins", number "5", to "guard"; more; more',
    '"The guard falls" "and tells us where the gold is" -> decides; decides',
    '"My father had an axe like this one" -> says',
)


def offered(scene: Scene) -> list[str]:
    """What makes no sense now is not offered."""
    people = scene.visible
    captives = any(p.along or p.state.get("conditions") for p in people if not p.party)
    gone = {"let go": not captives, "give up": not scene.fight, "go alone": sum(p.party for p in people) < 2,
            "finish off": not any(p.down for p in people), "rest an hour": bool(scene.fight)}
    return [does for does, (_text, move) in _DOES.items() if not gone.get(move)]


def read(scene: Scene, listed: q.Sheet, action: str, heroes=(), near=(), speaks: bool = True) -> tuple:
    """The messages, the schema and what reads the answer: for each part what is done, and the words
    for it. ``heroes`` are the ids of those that this player acts for, when they are several.
    ``near`` are solved sentences like this one, shown after those that are always there. "Me" is the
    hero of the list only when it is they who ``speaks``."""
    kinds, name, text = offered(scene), listed.actor.name, {"type": "string"}
    me = (name.casefold(), *(("me", "myself") if speaks else ()))
    own = {line.name: line.ref for line in listed.lines if line.ref in heroes} if len(heroes) > 1 else {}
    each = prompts._object({**({"by": prompts._choice(tuple(own))} if own else {}), "does": prompts._choice(kinds),
                            "it": text, "number": text, "to": text, "using": text})
    parts = [action[a:b].strip() for a, b in prompts.parts(action)]
    told = prompts.newest([line["message"] for line in scene.lines if line["speaker"] == "GM"][-2:], 1500)
    people = " | ".join(line.name + (f" ({line.more})" if line.more else "") for line in listed.lines if line.kind in ("person", "away"))
    places = " | ".join(line.name for line in listed.lines if line.kind == "way")
    system = _READ.replace("{does}", "\n".join(f'"{kind}": {_DOES[kind][0]}' for kind in kinds)).replace("NAME", name).replace(
        "{examples}", "\n".join((*_EXAMPLES, *near)))  # last, since players wrote some of them
    if own:
        system += (f'\n"by": who does it. This player also plays others than {name}, so "Cole hits the guard" is done by Cole. '
                   f'Asking or telling one of them something is done by {name}.')
    user = (f"STORY\n{told or '(nothing yet)'}\n\nHERE: {scene.location}\nPEOPLE: {people}\nPLACES: {places or '(none)'}\n\n"
            f"WHOLE TEXT\n{action}\n\nPARTS\n" + "\n".join(f"{n}. {part}" for n, part in enumerate(parts, 1)))

    def reads(raw) -> list[dict]:
        said = raw.get("reading") if isinstance(raw, dict) else None
        if not isinstance(said, dict):
            raise InvalidAnswer('"reading" must have an answer for each part.')
        found = []
        for number in range(1, len(parts) + 1):
            one = said.get(str(number))
            if not isinstance(one, dict) or not isinstance(one.get("does"), str) or one["does"] not in _DOES:
                raise InvalidAnswer(f'Part {number} needs a "does", one of: {", ".join(kinds)}.')
            does, words = one["does"], {key: _clean(one.get(key)) for key in ("it", "number", "to", "using")}
            by = own.get(one.get("by"), listed.actor.id) if isinstance(one.get("by"), str) else listed.actor.id
            if by == listed.actor.id and does != "casts" and words["to"].casefold() in me:  # "four coins go to me"
                words["to"], does = "", "takes" if does == "hands over" else does
            if _DOES[does][1] == "say":
                words["it"], words["to"] = "", words["to"] or words["it"]
            if does == "buys" and (count := _coins(parts[number - 1], words["using"]) or _coins(action, words["using"])):
                if count > 1 and words["number"] == str(count) and len(_numbers(action)) < 2:  # and not so many loaves
                    words["number"] = "?"
                words["using"] = f"{count} {words['using']}"
            if does == "casts" and words["to"] and words["it"].casefold() in ("", words["using"].casefold()):
                words["it"] = words["to"]
            found += [{**words, "it": it.strip(), "at": number, "does": does, "by": by}
                      for it in [it for it in words["it"].split(";") if it.strip()] or [""]]
        return found

    return ([{"role": "system", "content": system}, {"role": "user", "content": user}],
            prompts._object({"reading": prompts._object({str(n): each for n in range(1, len(parts) + 1)})}), reads)


def _numbers(text: str) -> list[int]:
    said = [q._count(word.strip(".!?\"'").casefold()) for word in text.split() if word.casefold() not in ("a", "an", "the")]
    return [count for count in said if isinstance(count, int)]


def _coins(text: str, price: str) -> int | None:
    """6 for "six gold pieces", when the reading only says that the price is "gold pieces". None when more than one number may be it."""
    before = re.split(rf"\s{re.escape(price)}\b", text, flags=re.IGNORECASE)[:-1] if price else []
    said = [words.split()[-2:] for words in before if words.split() and _numbers(words.split()[-1])]
    return _numbers(said[0][-1])[0] if len(said) == 1 and not _numbers(" ".join(said[0][:-1])) else None


def _clean(text) -> str:
    text = prompts._cut(str(text or ""), 80).strip(" .\"")
    return "" if text.casefold() in ("nothing", "none", "n/a", "-") else text


_LEAD = re.compile(r"^(?:the|a|an|my|our|some|his|her|their)\s+", re.IGNORECASE)
BODY = "the own fist, foot or head"
SELF, PART = "the own body, or a part of it", "a part of the body of somebody else"
THING, ABSENT = "a thing that is not on the LIST", "a person who is not here"
NOBODY = "There is nobody like that here."
_TOGETHER = ("sets out", "sets out alone", "rests", "sleeps")
_WHO, _WHAT, _WHERE = ("person", "away"), ("mine", "theirs", "here", "door"), ("way",)


_IT = {**dict.fromkeys(("hits", "kicks"), (*_WHO, *_WHAT)), **dict.fromkeys(("takes", "searches"), (*_WHAT, "person")), "buys": ("theirs", "here"),
       "holds": (*_WHO, *_WHAT), **dict.fromkeys(("kills helpless", "pushes over", "ties up", "frees", "casts"), _WHO),
       **dict.fromkeys(("sets out", "sets out alone"), _WHERE),
       **dict.fromkeys(("readies", "hands over", "puts down", "drinks potion", "opens", "closes", "locks",
                        "unlocks", "breaks", "makes"), _WHAT)}
_TO = {**dict.fromkeys(("says", "tells to do", "plans", "hands over", "buys", "drinks potion"), _WHO), **dict.fromkeys(("sets out", "sets out alone"), _WHERE)}
_USING = {"casts": ("spell",), "buys": ("mine",),
          **dict.fromkeys(("hits", "kills helpless", "breaks", "makes", "ties up", "unlocks", "opens"), _WHAT)}


def choices(listed: q.Sheet, does: str, key: str) -> dict[str, q.Line]:
    """What a field can mean. Nothing, when it is of no use to this deed."""
    lines = dict(zip(listed.names(), listed.lines))
    if does == "puts down" and key == "to":  # what is laid anywhere else just lies here
        hands = {_HANDS + name: line for name, line in lines.items() if line.kind == "person" and line.ref != listed.actor.id}
        return {name: line for name, line in lines.items() if line.holds} | hands
    kinds = {"it": _IT, "to": _TO, "using": _USING}[key].get(does, ())
    # Nobody hits, holds or pays themselves.
    alone = does == "casts" or (does, key) == ("drinks potion", "to")
    return {name: line for name, line in lines.items() if line.kind in kinds and (line.ref != listed.actor.id or alone)}


def bound(names: dict[str, q.Line], phrase: str, people=()) -> str | None:
    """The one of these names that the phrase is, or is spelled nearly like. "The goblin's club" is the club, but never the
    hero's own, and "Odile's club" is none that another of the ``people`` holds."""
    said = prompts._words(_LEAD.sub("", phrase))
    own = {name: [word for word in prompts._words(re.sub(r" #\d+$", "", name)) if word != "the"] for name in names}
    for fits in (lambda its: its == said, lambda its: difflib.SequenceMatcher(None, " ".join(its), " ".join(said)).ratio() > 0.85):
        found = [name for name, its in own.items() if fits(its)]
        if found:
            return found[0] if len(found) == 1 else None
    if said == ["weapon"]:  # their only one
        mine = bool(re.match(r"my\b", phrase, re.IGNORECASE))
        found = [name for name, line in names.items() if line.weapon and (line.kind == "mine" or not mine)]
        return found[0] if len(found) == 1 else None
    whose = re.match(r".*(?:['’]s|s['’])\s+", phrase)
    if whose:
        owner = next((name for name in people if set(prompts._words(name)) <= set(prompts._words(phrase[:whose.end()]))), None)
        return bound({name: line for name, line in names.items() if line.kind in ("theirs", "here") and (
            not owner or line.group == f"{owner} holds")}, phrase[whose.end():])
    return None


# What else a field can mean than a line of the list.
_MORE = {**dict.fromkeys((("hits", "using"), ("kills helpless", "using"), ("breaks", "using")), (BODY,)), **dict.fromkeys((("hits", "it"), ("kicks", "it")), (THING, ABSENT)),
         ("holds", "it"): (PART, THING, ABSENT), ("ties up", "it"): (PART,), ("frees", "it"): (PART,), ("casts", "it"): (SELF,)}


def _people(listed: q.Sheet) -> list[str]:
    return [line.name for line in listed.lines if line.kind == "person"]


def phrases(listed: q.Sheet, reading: list[dict]) -> dict[str, list[str]]:
    """What has to be looked up, because no name on the list is like it, and what it can be."""
    found = {}
    for one in reading:
        for key in ("it", "to", "using"):
            if not one[key]:
                continue
            names = choices(listed, one["does"], key)
            if (one["does"], key) == ("hands over", "to") and _place(listed, one):
                continue
            if (one["does"], key) == ("puts down", "to") and bound({line.name: line for line in listed.lines if line.kind in _WHAT and not line.holds}, one[key]):
                continue  # on the table, and that is on the list
            if names and not bound(names, one[key], _people(listed)):
                more = _MORE.get((one["does"], key), ())
                found[one[key]] = list(dict.fromkeys([*found.get(one[key], ()), *names, *more]))
    return found


def _place(listed: q.Sheet, one: dict) -> q.Line | None:
    """A thing in place of who gets it: "I hand the lantern to the curtain" lays it there."""
    lines = {name: line for name, line in zip(listed.names(), listed.lines) if line.kind in _WHAT}
    return lines.get(bound(lines, one["to"])) if one["to"] else None


_LOOKUP = """A player of a D&D game writes what NAME does; "I" is NAME. Below is the LIST of all that is there, and some WORDS of the player with the CHOICES for each.
For each of the words: which of its choices does the player mean? Answer in JSON, letter by letter as in the choices, without what stands in brackets.
Misspelled words, other languages, "him" or "it", and other names for the same thing are fine: "teh roap" is the Rope, "the money" the Coins, "his weapon"
the Spear that he holds, "Seil" the Rope. A person may be named by what they are, such as "the innkeeper" or "the guard": see the LIST.
"none of these" if it is really another thing or person: an axe is no Mace, a spoon no Table, a chest of gold no Coins, a wall no Door.
"into the hands of" somebody only if they get it: beside them, before them or at their feet is "none of these"."""
_HANDS = "into the hands of "


def _told(listed: q.Sheet, name: str) -> str:
    line = listed.at(name.removeprefix(_HANDS))
    return f"{name} ({line.more})" if line and line.kind in _WHO and line.more else name


def look_up(scene: Scene, listed: q.Sheet, action: str, wanted: dict[str, list[str]]) -> tuple:
    """The question what some words mean. Who can say that it is some other thing, or somebody who isn't here, needs no "none of these"."""
    keys = q.unlike([prompts._cut(phrase, 60) for phrase in wanted])
    can = {key: tuple(names) if THING in names else (*names, NONE) for key, names in zip(keys, wanted.values())}
    told = prompts.newest([line["message"] for line in scene.lines if line["speaker"] == "GM"][-1:], 800)

    def reads(raw) -> dict[str, str | None]:
        said = raw.get("means") if isinstance(raw, dict) else None
        if not isinstance(said, dict) or any(said.get(key) not in names for key, names in can.items()):
            raise InvalidAnswer('"means" needs one of the choices for each of the WORDS.')
        return {phrase: None if said[key] == NONE else said[key] for key, phrase in zip(keys, wanted)}

    return ([{"role": "system", "content": _LOOKUP.replace("NAME", listed.actor.name)},
             {"role": "user", "content": f"STORY\n{told or '(nothing yet)'}\n\nLIST\n{listed.text()}\n\nTHE PLAYER WRITES\n{action}\n\nWORDS\n"
              + "\n".join(f'"{key}": ' + " | ".join(_told(listed, name) for name in names) for key, names in can.items())}],
            prompts._object({"means": prompts._object({key: prompts._choice(names) for key, names in can.items()})}), reads)


def _price(words: str, name: str) -> str:
    """How many of the coins. What can't be read for sure, such as "a hundred gold", stays so, and is asked about."""
    said = [word for word in re.findall(r"\d+|[^\W\d]+", words.casefold()) if word not in ("the", "my", "of")]
    if said and said[0].isdigit():
        return "some" if any(word.isdigit() or word in ("hundred", "thousand", "dozen") for word in said[1:]) else said[0]
    known = {word.removesuffix("s") for word in (*prompts._words(name), "coin", "piece")}
    plain = said and q._count(said[0]) != "?" and all(word.removesuffix("s") in known for word in said[1:])
    return said[0] if plain else "some"


def _deeds(listed: q.Sheet, reading: list[dict], known: dict[str, str | None]) -> list[dict]:
    """What is done in each part, with lines of the list in place of the words."""
    actor, found = listed.actor, []
    held = {line.ref for line in listed.lines if line.kind == "mine"}

    def meant(one: dict, key: str) -> q.Line | str | None:
        lines, phrase = choices(listed, one["does"], key), one[key]
        name = (bound(lines, phrase, _people(listed)) or known.get(phrase)) if phrase and lines else None
        if name == SELF and key == "it" and one["does"] == "casts":  # "I use Cure Wounds on my own leg"
            return next((line for line in lines.values() if line.ref == actor.id), None)
        # The same words may stand in two deeds. What only one of them can mean is nothing for the other.
        return lines.get(name) or (name if name in (BODY, THING, ABSENT) and name in _MORE.get((one["does"], key), ()) else None)

    def add(one: dict, do: str, it=None, to=None, tool=None, number: str = "", words: str = "", **marks) -> None:
        found.append({"at": one["at"], "do": do, "it": it, "to": to, "tool": tool, "number": number, "words": words, "marks": marks})

    def holds(person: q.Line, thing: q.Line) -> bool:
        return thing.kind == "theirs" and thing.group == f"{person.name} holds"

    for one in reading:
        does, it, to, tool = one["does"], meant(one, "it"), meant(one, "to"), meant(one, "using")
        do = _DOES[does][1]
        number = one["number"] or "all"  # "his coins" are all of them
        if known.get(one["it"]) == PART and PART in _MORE.get((does, "it"), ()):  # "I tie his hands", and it is Snikket who is tied up
            people = choices(listed, does, "it")
            it = people.get(bound(people, one["to"]))
        if it == ABSENT:
            raise TurnRefused(NOBODY)
        if it == THING:  # a match, a stool, a wall
            add(one, "try" if tool else "look")
            continue
        words = "" if it else one["it"]
        if does == "hands over" and (spot := _place(listed, one)):
            does, to = "puts down", spot if spot.holds else None
        if does == "puts down" and to and to.kind == "person":  # into somebody's hand
            does = "hands over"
        if does == "holds" and it and it.kind != "person" and it.kind != "away":  # a bell, up to somebody
            do = "look"
        if do == "take" and it and it.kind == "person":
            do = "tie"
        elif does in ("hands over", "drinks potion") and ";" in one["to"]:
            raise TurnRefused("One after the other, please. Who gets how many?")
        elif does in ("hands over", "drinks potion") and one["to"] and not to:  # never on the floor or for the hero in place of a king
            raise TurnRefused(NOBODY)
        elif does == "hands over" and it and to and it.ref not in held and not holds(to, it):  # "I hand Bram the lantern from the counter"
            add(one, "take", it, number=number, handed=True)
            held.add(it.ref)
        # Who readies what another holds takes it, and who puts away what they never held does so too.
        elif it and (does == "readies" and it.kind == "theirs" or do == "give" and it.ref not in held and not (to and holds(to, it))):
            do, to = "take", None
        if do == "take" and it:
            held.add(it.ref)
        if does == "more":
            continue
        if do in ("look", "claim", "try"):
            add(one, do, number=number)
        elif do == "say":
            add(one, do, to=to, number=number, told=does == "tells to do")
        elif do == "buy":
            heroes = [line for line in listed.lines if line.kind == "person" and line.more.startswith("hero")]
            if it and it.kind == "theirs" and (not holds(to, it) if to else any(holds(hero, it) for hero in heroes)):
                it, words = None, one["it"]  # the seller's rope, and not Bram's
            if one["using"] and not tool:
                raise TurnRefused(f"{actor.name} has no {_LEAD.sub('', one['using'])}.")
            if number == "?" and not (it and "of them" in it.more):  # there is only one of it
                number = "1"
            add(one, "take", it, number=number, words=words, bought=True)
            if it:
                held.add(it.ref)
            if tool:
                add(one, "give", tool, to, number=_price(one["using"], tool.name))
        elif do in ("go", "go alone"):
            add(one, do, to=to or it, words="" if to or it else one["to"] or one["it"])
        elif do == "cast":
            # Never the caster in place of a goblin or of a friend who isn't here.
            if tool and not it and (spells.harms(tool.ref) or one["it"] and spells.facts(tool.ref)["how"] == "heal"):
                raise TurnRefused(NOBODY if one["it"] else f"Whom does {actor.name} cast {tool.name} on?")
            add(one, do, it, tool=tool, words="" if tool else one["using"])
        elif do in ("strike", "finish off"):
            # Neither a fist nor what is in the hand stands in for an axe that isn't there. "weapon" alone names none.
            if tool == BODY and WEAPONS - {"weapon"} & _single(one["using"]):
                tool = None
            if one["using"] and does != "kicks" and not tool:
                raise TurnRefused(f"{actor.name} has no {_LEAD.sub('', one['using'])}.")
            if do == "finish off":
                add(one, do, it, to, None if isinstance(tool, str) else tool, number, words)
                continue
            if not it and not one["it"] and any(other["it"] and _DOES[other["does"]][1] == "strike" for other in reading):
                continue  # "I swing hard." "I hit him."
            if not it:
                raise TurnRefused(NOBODY if one["it"] else f"Whom does {actor.name} attack?")
            # Who kicks the table does not strike with it, too.
            if isinstance(tool, q.Line) and any(_DOES[other["does"]][1] == "strike" and meant(other, "it") is tool for other in reading):
                tool = None
            if not tool and does != "kicks":  # "I stab at his throat"
                own = q._weapon(actor) if it and it.kind == "person" else None
                tool = next((line for line in listed.lines if line.ref == own), None)
            add(one, do, it, tool=None if isinstance(tool, str) or does == "kicks" else tool, number=number)
        else:
            add(one, do, it, to, None if isinstance(tool, str) else tool, number, words)
    return found


def _several(found: list[dict]) -> list[dict]:
    """Without what is said twice, and without looks beside a deed."""
    # "I take his money, all 20 coins" is one deed. What is only taken to hand it on is another.
    takes = [n for n, one in enumerate(found) if one["do"] == "take" and one["it"] and not one["marks"].get("handed")]
    found = [one for n, one in enumerate(found) if not (n in takes and one["number"] == "all" and any(
        found[m]["it"] is one["it"] and (m < n or m > n and found[m]["number"] != "all") and not any(
            other["do"] == "give" and other["it"] is one["it"] for other in found[min(m, n):max(m, n)]) for m in takes))]
    # "I give Odile coins. Five of them, for the room."
    found = [one for n, one in enumerate(found) if not (one["do"] == "give" and one["it"] and one["number"] == "all" and any(
        other["do"] == "give" and (other["it"], other["to"]) == (one["it"], one["to"]) and other["number"] != "all" for other in found[n + 1:]))]
    if any(one["to"] for one in found if one["do"] in ("go", "go alone")):  # "we get out of here and go to the docks"
        found = [one for one in found if one["do"] not in ("go", "go alone") or one["to"]]
    return [one for one in found if one["do"] != "look"] or found[:1]


def at_most(found: list[dict]) -> list[dict]:
    """No more than ``moves`` plays. Talk may fall away, a deed never does."""
    while len(found) > moves.MOST:
        idle = next((n for n in reversed(range(len(found))) if found[n]["move"] in moves.FREE), None)
        if idle is None:
            raise TurnRefused("That is a lot at once. One after the other, please.")
        found = found[:idle] + found[idle + 1:]
    return found


# Those that are one move with a way to do it.
_AS = {"open": ("open", "open"), "close": ("open", "close"), "lock": ("open", "lock"), "unlock": ("open", "unlock"),
       "finish off": ("strike", "kill"), "go alone": ("go", "alone"), "rest an hour": ("rest", "hour"), "sleep the night": ("rest", "night")}
_COUNTED = ("take", "give", "use", "open", "break", "make")
_NEEDS_IT = (*_COUNTED, "strike", "grab", "shove", "tie", "let go")


def _move(listed: q.Sheet, one: dict) -> dict:
    """One deed as a move. What needs a line of the list and has none is ``missing``."""
    (kind, how), it, to, tool, words = _AS.get(one["do"], (one["do"], "")), one["it"], one["to"], one["tool"], one["words"]
    move = {"move": kind, "part": one["at"], "what": it and it.ref, "with": tool.ref if tool and tool.kind in _WHAT[:3] else None,
            "to": to and to.ref, "how": how, "words": words, **one["marks"]}
    if any(line and line.kind == "away" for line in (it, to)):
        return {**move, "move": "away", "deed": one["do"] not in ("say", "look"), "what": next(line.ref for line in (to, it) if line and line.kind == "away")}
    if kind in _COUNTED:
        move["count"] = q._count(one["number"].casefold())
    if kind == "strike":
        move["finish"] = how == "kill"
    if kind == "cast":
        spell = tool or next((line for line in listed.lines if line.kind == "spell" and line.name.casefold() == words.casefold()), None)
        move |= {"what": it.ref if it else listed.actor.id, "spell": spell and spell.ref}
        if not spell:
            return {**move, "move": "missing", "for": kind, "what": None}
    if kind == "go" and not to:
        return {**move, **({"to": words} if words else {"move": "look"})}  # a new place, or a corner of this one
    if kind in _NEEDS_IT and not it:
        # Who pushes a stool out of the way needs none, and a thing that somebody means has a name.
        return {**move, "move": "look"} if kind == "shove" or kind == "use" and not words else {**move, "move": "missing", "for": kind}
    return move


def as_moves(listed: q.Sheet, reading: list[dict], known: dict[str, str | None]) -> list[dict]:
    """A reading as the moves that ``moves`` can play."""
    found = []
    for one in _several(_deeds(listed, reading, known)):
        move, last = _move(listed, one), found[-1] if found else None
        kind = move["move"]
        if kind == "away" and any(other["move"] == "go" for other in found):
            continue  # they go there first
        if last and kind == "let go" and last["move"] == "tie" and last["what"] == move["what"]:
            found.pop()  # to untie somebody
            last = found[-1] if found else None
        if last and last["move"] == kind == "missing" and (last["for"], move["for"]) == ("take", "give") and not move["to"] and move["words"] == last["words"]:
            continue  # into the hero's own bag. A plain thing that is put down again stays with them, too
        if last and kind == last["move"] == "say" and (None in (last["to"], move["to"]) or last["to"] == move["to"]):
            last["to"], last["told"] = last["to"] or move["to"], last["told"] or move["told"]
            last["until"] = move["part"]
            continue  # one speech, and one roll for it
        # A mug and a plate are two things, and two blows are two for somebody who has them.
        same = ("move", "for", "what", "to", "with", *(() if kind in moves.FREE else ("how", "count")), *(("words",) if kind in ("missing", "try") else ()))
        if not last or kind == "strike" and blows_at_once(listed.actor) > 1 or any(last.get(key) != move.get(key) for key in same):
            found.append(move)
    return found or [{"move": "look", "part": 1, "what": None, "with": None, "to": None, "how": "", "words": ""}]


def who_acts(judge, reading: list[dict]):
    """One hero of this player in one action: the first who does more than talk. The party travels and rests together."""
    free = {does for does, (_text, move) in _DOES.items() if move in moves.FREE}
    ways = {(one["does"], _LEAD.sub("", (one["to"] or one["it"]).casefold())) for one in reading if one["does"] in _TOGETHER}
    doing = [one["by"] for one in reading if one["does"] not in free and not (one["does"] in _TOGETHER and len(ways) == 1)]
    first = judge.scene.by_id((doing or [reading[0]["by"]])[0])
    if any(other != first.id for other in doing):
        raise TurnRefused(f"One after the other, please: first what {first.name} does, and then the rest.")
    return first


def decide(judge) -> list[dict]:
    """One reading, the looking up, and the second judge as a check."""
    second = judge.ask(q.different(judge.scene, judge.sheet, judge.action), 400) if judge.aside else None
    near = examples.COLLECTION.like(getattr(judge.teller, "meaning", None), judge.action, offered(judge.scene), examples.taught(judge.db))
    try:
        reading = judge.teller.ask_json(*read(judge.scene, judge.sheet, judge.action, judge.heroes, near, judge.speaks), max_tokens=600, deadline=FIRST).value
        if (other := who_acts(judge, reading)).id != judge.actor.id:
            return judge.as_other(other)
        wanted = phrases(judge.sheet, reading)
        known = judge.teller.ask_json(*look_up(judge.scene, judge.sheet, judge.action, wanted), max_tokens=400, deadline=LOOKUP).value if wanted else {}
        parts = second.wait(SECOND) if second else None
    finally:
        if second:
            second.drop()
    judge.does = told(reading, judge.action)  # also for a question that ``ready`` has
    found, parts = as_moves(judge.sheet, reading, known), judge.parts_kept(parts) if parts else {}
    if any(kind == "leaves" for kind, *_ in parts.values()):  # to where they are, perhaps
        found = [move for move in found if move["move"] != "away" or move["deed"]] or [{"move": "look", "part": 1}]
    for n, move in enumerate(found):  # the lid of a barrel, and no chest
        held = judge.now.find(move["what"]) if move["move"] == "open" and move["how"] == "open" else None
        if held and held.thing not in judge.now.states and parts.get(move["part"], ("",))[0] == "looks":
            judge.notes.append(f"Nothing new comes to light in the {held.name}.")
            found[n] = {"move": "look", "part": move["part"]}
    for move in found:
        # Where the second judge sees only talk or looks, a pipe or a cup is no more than a detail.
        if move["move"] == "missing" and parts.get(move["part"], ("",))[0] in ("words", "looks", "plan"):
            move["aside"] = True
    found = judge.ready(found)
    touched = {effect[1] for _kind, effect, _many in parts.values() if effect[1:]}
    things = [move["what"] for move in found if move["move"] == "strike" and isinstance(move["what"], str)]
    if any(judge.is_money(thing) or thing not in touched and not judge.named(thing) for thing in things):
        raise TurnRefused(NOBODY)  # never a thing in place of a goblin
    if unsaid(judge, found, reading, parts):
        raise judge.choose(found)
    if parts:
        return check(judge, found, parts)
    if judge.harsh(found):  # a blow at somebody peaceful needs two who saw it
        raise judge.choose(found)
    return found


def told(reading: list[dict], action: str) -> str | None:
    """The player's text without what they only claim, or None when nothing is left out."""
    claims, last = set(), ""
    for one in reading:
        last = last if one["does"] == "more" else one["does"]  # what says more of a claim is one too
        if last == "decides":
            claims.add(one["at"])
    parts = [action[a:b] for a, b in prompts.parts(action)]
    return "".join(part for number, part in enumerate(parts, 1) if number not in claims).strip() if claims else None


def unsaid(judge, found: list[dict], reading: list[dict], parts: dict) -> bool:
    """"I give Odile coins", and nobody says how many. All of them go only when the player says so, but what was just taken is passed on."""
    without, many = {one["at"] for one in reading if one["does"] in ("hands over", "puts down") and not one["number"]}, q.of_parts(parts, judge.actor, judge.now)
    for n, move in enumerate(found):
        held = judge.now.find(move["what"]) if move["move"] == "give" and move["part"] in without else None
        if held and held.amount > 1 and not any(one["move"] == "take" and one["what"] == move["what"] for one in found[:n]):
            says = [many.get(effect) for effect in q.effects([move], judge.actor, judge.now)]
            if not parts or "?" in says:
                return True
    return False


def check(judge, found: list[dict], parts: dict) -> list[dict]:
    """The reading, unless the second judge saw another change. Then the player says which."""
    # What a spell does isn't compared below, but one at somebody peaceful needs two who saw it.
    if all(move["move"] in ("claim", "missing") for move in found):
        return found if found[0]["move"] == "missing" else claimed(judge, found, parts)
    aimed = {effect[1] for _kind, effect, _many in parts.values() if effect and effect[0] in ("hurt", "casts")}
    if any(move["move"] == "cast" and judge.harsh([move]) and move["what"] not in aimed for move in found):
        raise judge.choose(found)
    judge.possible(found)  # if it cannot be, the reason says more than a button
    actor, now, kinds = judge.actor, judge.now, {kind for kind, *_ in parts.values()}
    seen, mine = judge.matter(q.seen(parts)), judge.matter(q.effects(found, actor, now))
    if "casts" in kinds:  # what a spell does is for the rules to say
        mine -= {("hurt", move["what"]) for move in found if move["move"] == "cast"}
    ours, theirs = q.of_moves(found, actor, now), q.of_parts(parts, actor, now)
    only_first, only_second = q.compare(mine - q.passed_on(ours, actor), seen - q.passed_on(theirs, actor))
    same = all(ours.get(one, "?") in (many, "?") or many == "?" for one, many in theirs.items())
    talk = [move for move in found if move["move"] == "say"]
    look = [{"move": "look", "part": 1}]
    # What the looking up did not find is not there, whatever the second judge takes for it.
    lost = any(move["move"] == "missing" for move in found)
    ways = [move["to"] for move in found if move["move"] == "go"]
    elsewhere = ways and any(kind == "leaves" and way != "?" and way not in ways for kind, _effect, way in parts.values())
    if only_first or only_second and not lost or not same or elsewhere:
        return choose(judge, found, judge.other(seen, found, parts) or talk or look)
    # What NAME tells somebody else to do is easily taken for what NAME does.
    if found[0]["move"] == "say" and q.effects(found, actor, now) and (any(move.get("told") for move in talk) or judge.harsh(found)):
        return choose(judge, found, talk)
    # An hour's rest heals, so one that only one of them saw is asked about. After a journey there is no time for it.
    rests = next((n for n, move in enumerate(found) if move["move"] == "rest" and move["how"] == "hour"), None)
    if rests is not None and not kinds & {"rests", "sleeps"} and not any(move["move"] == "go" for move in found[:rests]):
        return choose(judge, found, [move for move in found if move["move"] != "rest"] or look)
    rest = [*(move for move in found if move["move"] != "look"), {"move": "rest", "part": 1, "how": "hour"}]
    if "rests" in kinds and not judge.scene.fight and len(rest) <= moves.MOST and not any(move["move"] in ("rest", "go") for move in found):
        return choose(judge, found, rest)
    return found


def claimed(judge, found: list[dict], parts: dict) -> list[dict]:
    """"The bell goes into the bowl" may be a deed. If the second judge saw one that can be, the player says so."""
    made = judge.other(judge.matter(q.seen(parts)), found, parts)
    if made and all(move["move"] in (*moves.FREE, "take", "give") for move in made):  # nobody is struck because a player wrote that they are dead
        try:
            ask = judge.choose(made)
        except TurnRefused:
            return found
        raise ask
    return found


def choose(judge, *ways: list[dict]) -> list[dict]:
    """Two ways to understand it: the player says which. Only when both say the same is there nothing to ask."""
    ask = judge.choose(*ways)
    if len({q.label(way, judge.actor, judge.scene, judge.now) for way in ways}) == 1:
        return ways[0]
    raise ask
