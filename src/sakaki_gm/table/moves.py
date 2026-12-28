"""The fixed moves, over the list of ``world``. Code does them; no model and no word decides here.

A move is a dictionary: ``move`` is one of ``MOVES``, ``what`` the id of a person (a number) or of a
thing or door (a text), ``with`` a thing, ``to`` a person, a chest or the name of a place, ``count``
how many. Small questions may add to it, always with fixed choices:

- ``check``: ``skill`` or ``ability``, ``difficulty`` and ``inflicts``. Without it nothing is
  rolled, except where the rules below want it.
- ``pieces`` (name and count) and ``strength``, for breaking. ``like``: a key of ``LIKE``, for making.
- ``finds``: what a search brings to light, or ``facts``: which secrets are told, by their ids.
- ``adds``: the name of a plain thing that a player reaches for and that is ordinary here.
- ``does``: what others do in answer, as pairs of a person's id and one of ``ANSWERS``; ``asks`` is
  the thing that they hand over.

``play`` does an action's moves one after the other on the campaign itself, so that each sees what
the one before it changed, and takes all of it back. The turn keeps the changes as ``deeds``."""
from __future__ import annotations

import re
import uuid
from contextlib import contextmanager

from sakaki_gm.checks import ABILITY_NAMES, parse_damage_expression
from sakaki_gm.item_db import ITEM_INSTANCE_PREFIX, get_character_items
from sakaki_gm.rules_5e_equipment import DEFAULT_5E_EQUIPMENT
from sakaki_gm.table import combat, prompts, rules, spells, world
from sakaki_gm.table.rules import DIFFICULTIES, TurnRefused
from sakaki_gm.table.store import Person, Scene

MOST = 3
FREE = ("say", "look", "claim")
ANSWERS = ("nothing", "strikes back", "leaves", "comes along", "gives up", "hands it over")
# How hard it is to break something.
STRENGTHS = {"fragile": "very easy", "wood": "medium", "stone": "hard", "iron": "very hard"}
_KINDS = {entry["name"]: entry["properties"] for entry in DEFAULT_5E_EQUIPMENT}
# What a plain thing can become. Its numbers come from the rules.
LIKE = {"club": "Club", "dagger": "Dagger", "staff": "Quarterstaff", "spear": "Spear"}
_ABILITY = {"Sleight of Hand": "dex", "Athletics": "str", "Perception": "wis"}
PIECES, OF_ONE = 4, 12


class Cannot(Exception):
    """A move that can't be. The text is for the players and names nothing that they don't see."""


def _not_seen(name: str) -> Cannot:
    return Cannot(rules._SENTENCES[rules.NOT_SEEN].format(name=name))


@contextmanager
def _on_trial(db):
    """Everything in here is done to the campaign and taken back again."""
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    finally:
        db.rollback()


def _done(db, deed: dict) -> bool:
    """Do it again. Whether the same came of it, with as many of the same things."""
    return world.change(db, deed) == deed["is"]


def still(db, deeds: list[dict]) -> list[dict]:
    """Those that can still be done, after the Game Master may have changed something."""
    with _on_trial(db):
        return [deed for deed in deeds if _done(db, deed)]


def play(db, scene: Scene, actor: Person, moves: list[dict], rng, then=None, plans=None, notes=()) -> dict:
    """What comes of an action: like ``rules.resolve``, and the ``deeds`` that change the list.
    ``notes`` say what of the action falls away. The player reads them beside the story, too.
    Raises ``TurnRefused`` when nothing of it can be. Then no turn is lost."""
    hand = _Hand(db, scene, rules.Run(scene, rng, plans))
    hand.outcome |= {"deeds": [], "leaves": []}
    for note in notes:
        hand.run.add(actor, "no target", name=note, note=True)
    with _on_trial(db):
        try:
            hand.do(actor, [_read(move) for move in moves[:MOST]])
        except Cannot as why:
            if not hand.did:
                raise TurnRefused(str(why)) from why
            hand.run.add(actor, "no target", name=str(why))
    foes = []
    if hand.fights():
        hand.ends["reaction"], foes = None, combat._foes(hand.run)  # they have turns of their own in a fight
    hand.outcome["leaves"] = [one for one in hand.outcome["leaves"] if (who := scene.by_id(one)) not in foes and hand.awake(who)]
    outcome = rules.conclude(hand.run, actor, hand.ends, then=then)
    if outcome["move_to"]:
        outcome["leaves"] = []  # the party left them
    return outcome


def _read(move: dict) -> dict:
    """A move with only what it may hold. A model may write anything, and a slip is no crash."""
    ref = (int, str)
    found = {key: move[key] if isinstance(move.get(key), kind) and not isinstance(move[key], bool) else None
             for key, kind in {"what": (*ref, list), "with": str, "to": ref, "count": int, "asks_for": int, "spell": str, "like": str,
                               "strength": str, "how": str, "finds": ref, "asks": str, "adds": str, "pieces": list}.items()}
    many = found["what"] if isinstance(found["what"], list) else [found["what"]]
    found["what"], found["others"] = next(iter(many), None), [who for who in many if type(who) is int]
    if not isinstance(found["what"], ref):
        found["what"] = None
    check = move.get("check") or {}  # one that can't be read still means a roll
    check = check if isinstance(check, dict) and any(isinstance(v, str) for v in check.values()) else check and {"difficulty": ""}
    does = move.get("does") if isinstance(move.get("does"), (list, tuple)) else ()
    facts = move.get("facts") if isinstance(move.get("facts"), list) else ()
    return {**found, "move": kind if isinstance(kind := move.get("move"), str) and kind in _DO else "unclear",
            "check": {key: value for key, value in check.items() if isinstance(value, str)},
            "facts": [fact for fact in facts if isinstance(fact, str)], "finish": move.get("finish") is True,
            "does": [pair for pair in does if isinstance(pair, (list, tuple)) and len(pair) == 2]}


class Sight:
    """Who has what, and what somebody can get at. The questions and the moves go by the same rules."""

    def __init__(self, scene: Scene, now: world.List):
        self.scene, self.now = scene, now
        # What a thing is called by now, after some of it was split off or laid on a stack.
        self.became: dict[str, str] = {}

    def held(self, thing, person: Person | None = None) -> world.Held | None:
        """Where a thing is. An entry of the catalog may be in many bags; then this person's."""
        return self.now.find(self.became.get(thing, thing), f"person {person.id}" if person else "") if thing else None

    def holder(self, held: world.Held) -> Person | None:
        """Who has it, or None when it lies at a place."""
        root = self.now.root(held.holder)
        return self.scene.by_id(int(root.removeprefix("person "))) if root.startswith("person ") else None

    def shut_in(self, held: world.Held) -> bool:
        """Whether it is in something that is shut, whoever has that."""
        while above := self.now.find(held.holder):
            if self.now.states.get(above.thing, "open") != "open":
                return True
            held = above
        return False

    def sees(self, person: Person, held: world.Held) -> bool:
        """Whether this person can get at it: it is in nothing that is shut, and here in plain view,
        or in their own hands."""
        if self.shut_in(held):
            return False
        who = self.holder(held)
        if who is person:
            return True
        if self.covered(held):
            return False
        return who.visible if who else self.now.root(held.holder) == f"at {self.now.party}"

    def covered(self, held: world.Held | None) -> bool:
        """Whether it is hidden, or in something that is."""
        while held:
            if held.hidden:
                return True
            held = self.now.find(held.holder)
        return False


class _Hand(Sight):
    """An action while it is done: the dice, the list as it is by now, and how the turn ends."""

    def __init__(self, db, scene: Scene, run: rules.Run):
        super().__init__(scene, world.look(db, scene.people))
        self.db, self.run, self.outcome = db, run, run.outcome
        self.ends = prompts.no_verdict("")
        row = db.execute("SELECT seq FROM sqlite_sequence WHERE name='table_turns'").fetchone()
        self.turn = (row[0] if row else 0) + 1
        # Whether anything came of it, and whether a deed was among that.
        self.did = self.did_deed = False

    def do(self, person: Person, moves: list[dict]) -> None:
        """Up to the first one that fails or can't be: what follows leans on it."""
        self.actor = person
        if self.run.tally.helpless(person):
            raise Cannot(f"{person.name} cannot act.")
        if all(move["move"] == "claim" for move in moves):
            raise Cannot(rules.REFUSALS["declared result"].format(name=person.name))
        blows = 0
        for n, move in enumerate(moves):
            kind = move["move"]
            if kind == "strike" and isinstance(move.get("what"), str):
                kind = "break"
            if kind not in FREE:
                again = kind == "strike" and blows and blows < rules.blows_at_once(person)
                if self.ends["move"] or self.did_deed and self.fights() and combat._foes(self.run) and not again:
                    raise Cannot(f"{person.name} has no time for more now.")
            if move["adds"]:
                self.add(person, move)
            went = _DO[kind](self, person, move)
            self.did |= kind != "claim"
            self.did_deed |= kind not in FREE
            blows += kind == "strike"
            self._answers(person, move, went is not False)
            if went is False and kind not in ("say", "search"):
                if any(later["move"] not in FREE for later in moves[n + 1:]):
                    self.run.add(person, "no target", name=f"What {person.name} wanted to do after that does not happen.", note=True)
                break

    def fights(self) -> bool:
        """Whether there is a fight, or somebody has just begun one."""
        return self.scene.fight is not None or any(
            combat._hostile_act(self.run, entry) for entry in self.outcome["rolls"]) and bool(combat._foes(self.run))

    # --- what is there ---

    def thing(self, person: Person, thing) -> world.Held:
        held = self.held(thing, person) if isinstance(thing, str) else None
        if held is None or not self.sees(person, held):
            raise _not_seen(person.name)
        return held

    def door(self, thing) -> str | None:
        """The door here with this id, if it still stands."""
        return next((d["name"] for d in self.scene.doors if d["id"] == thing and thing in self.now.states), None)

    def mine(self, person: Person, thing) -> world.Held:
        """A thing in this person's own hands."""
        held = self.thing(person, thing)
        if (who := self.holder(held)) is not person:
            raise Cannot(f"{who.name} has the {held.name}, not {person.name}." if who else f"{person.name} does not have the {held.name}.")
        return held

    def someone(self, person: Person, who) -> Person:
        other = self.scene.by_id(who) if isinstance(who, int) else None
        if other is None or not other.visible and other.name not in self.outcome["appears"]:
            raise Cannot("There is nobody like that here.")
        return other

    def awake(self, person: Person) -> bool:
        tally = self.run.tally
        return not (tally.helpless(person) or tally.surrendered(person) or person.along)

    def in_the_way(self, held: world.Held) -> bool:
        """Whether somebody here minds: it, or what is in it, is worth something, and its owner looks on."""
        inside = [one for one in self.now.things if one.holder == held.thing]
        owner = self.scene.by_id(int(held.owner.removeprefix("person "))) if held.owner else None
        return bool(owner and held.sort != world.PLAIN and not owner.party and owner.visible and self.awake(owner)
                    ) or any(map(self.in_the_way, inside))

    # --- what is done ---

    def change(self, person: Person, do: str, told: list, **more) -> str:
        """Do it to the list and write it down. ``told`` is what the story has to say: texts and
        the ids of people, whose names may still change."""
        deed = {"do": do, "by": person.id, **more, "told": told}
        after = world.change(self.db, deed)
        if after is None:
            raise _not_seen(person.name)
        self.did, deed["is"], thing = True, after, more["thing"]
        self.outcome["deeds"].append(deed)
        self.now = world.look(self.db, self.scene.people)
        # When only a part went away, the next move means the part that the acting hero has.
        if not more.get("new") or self.holder(self.now.find(after)) is self.actor:
            self.became.update(dict.fromkeys([old for old, new in self.became.items() if new == thing] or [thing], after))
        for one in self.scene.people:  # a fight goes on with what everybody holds by now
            if one.id in (person.id, more.get("who"), more.get("to", {}).get("person")):
                one.items = get_character_items(self.db, one.id)
        return after

    def roll(self, person: Person, move: dict, skill: str = "", difficulty: str = "medium", *, target: Person | None = None, harder: bool = False) -> bool:
        """The check that a small question chose, or else the one of the rules."""
        wish = move["check"]
        level = wish.get("difficulty")
        level = level if level in DIFFICULTIES else difficulty
        if harder:
            level = list(DIFFICULTIES)[min(list(DIFFICULTIES).index(level) + 1, len(DIFFICULTIES) - 1)]
        known = {s["name"] for s in person.skills if s["ability"]}
        name = wish.get("skill") or (not wish.get("ability") and skill)
        ability = wish.get("ability") if wish.get("ability") in ABILITY_NAMES else _ABILITY.get(name or skill, "str")
        able = target and not target.party and not self.run.tally.down(target)
        entry = self.run.test(person, {
            "kind": "skill" if name in known else "ability", "skill": name, "ability": ability, "difficulty": level,
            "inflicts": wish.get("inflicts", "none") if able else "none", "target": target and target.name})
        self.did = True
        return bool(entry and entry["success"])

    def _answers(self, person: Person, move: dict, went: bool) -> None:
        """What the others do now. A model picks from ``ANSWERS``; whether they can is decided here."""
        foes = combat._foes(self.run) if self.fights() else []
        for who, does in dict((str(who), (who, does)) for who, does in move["does"]).values():
            other = self.scene.by_id(who)
            if other is None or other.party or not other.visible or not self.awake(other):
                continue
            if does == "strikes back":
                self.ends["reaction"] = {"character": other.name, "target": person.name, "weapon": max(
                    other.weapons, key=lambda name: combat._average(other.weapons[name]), default=rules.UNARMED)}
            elif does == "leaves" and other not in foes and not self.run.tally.has(other, "grappled", "restrained"):
                if other.id not in self.outcome["leaves"]:
                    self.outcome["leaves"].append(other.id)
            elif not went:
                continue
            elif does == "comes along":
                self.ends["party_change"] = {"person": other.name, "change": "joins", "why_not": "", "when": "always"}
            elif does == "gives up":
                if (change := self.run._inflict(person, other, "surrender"))["do"] == "surrender":
                    self.run.add(other, "yield", target=other, changes=[change])
            elif does == "hands it over" and (held := self.held(move["asks"], other)) and self.holder(held) is other:
                self.pass_on(other, held, move.get("asks_for"), {"person": person.id}, [other.id, " gives ", person.id])

    def pass_on(self, person: Person, held: world.Held, count, to: dict, told: list, after=(), **more) -> str:
        """So many of a thing go from whoever has it, or from where it lies."""
        many = min(max(count or 1, 1), held.amount)
        who = self.holder(held)
        source = {"do": "hand", "who": who.id, "to": to} if who else {
            "do": "pick up", "who": person.id, "place": self.now.place}
        name = f"{many} × {held.name}" if held.amount > 1 else f"the {held.name}"
        return self.change(person, source.pop("do"), [*told, f" {name}", *after, "."], **source, thing=held.thing, amount=many,
                           new=_new() if many < held.amount or held.shared else None, **more)

    # --- the moves ---

    def say(self, person: Person, move: dict) -> bool:
        """Words change nothing by themselves. They may earn a secret, scare somebody or win them."""
        other = self.someone(person, move["to"]) if move.get("to") is not None else None
        went = not move["check"] or self.roll(person, move, target=other)
        self.tells(move, went)
        return went

    def tells(self, move: dict, went: bool) -> None:
        for fact in move["facts"] if went else ():
            if fact in self.scene.facts and fact not in self.outcome["facts"]:
                self.outcome["facts"].append(fact)
                held = self.held(self.scene.links.get(fact, {}).get("about"))
                if held and held.hidden and self.now.root(held.holder) == f"at {self.now.party}":
                    self.change(self.actor, "reveal", [f"The {held.name} is in view now."], thing=held.thing)

    def add(self, person: Person, move: dict) -> None:
        """It lies here before the move, so that this can take, break or use it."""
        what = "with" if move["what"] is not None else "what"
        move[what] = self.change(person, "add", [], thing=_new(), name=move["adds"][:60], place=self.now.place)
        self.became[called_new(move["adds"])] = move[what]  # a later move of the same action means this one
        if what == "with" or move["move"] in ("use", "give", "make"):
            self.pass_on(person, self.held(move[what]), 1, {"person": person.id}, [person.id, " picks up"])

    def look(self, _person: Person, _move: dict) -> None:
        pass

    def search(self, person: Person, move: dict) -> bool:
        """One hidden thing, person or secret. To search a whole place is harder."""
        what = move.get("what")
        if isinstance(what, int):
            other = self.someone(person, what)
            if other.party or self.awake(other):
                raise Cannot(f"{other.name} will not be searched like that.")
        elif what is not None and not self.door(what):
            what = self.thing(person, what).thing
            if self.now.states.get(what, "open") != "open":
                raise Cannot(f"The {self.named(what)} is {self.now.states[what]}.")
        found = move.get("finds")
        if found is None:
            found = next((held.thing for held in self.now.things if self.within(held, what)), None)
        before = (person.id, str(found)) in self.scene.searched
        went = self.roll(person, move, "Perception" if what is None else "Investigation", harder=what is None and move.get("finds") is None)
        self.outcome["rolls"][-1]["search"] = {
            "by": person.id, "at": self.scene.location, "facts": [] if found is None else [str(found)]}
        if not went or found is None or before:
            # Nobody rolls until it works. A good roll finds nothing then, like where nothing is.
            return went
        if isinstance(found, int):
            other = self.scene.by_id(found)
            if other and other.here and not other.visible and other.name not in self.outcome["appears"]:
                self.outcome["appears"].append(other.name)
                self.outcome["ids"][other.name] = other.id
        elif found in self.scene.facts:
            self.tells({"facts": [found]}, went)
        elif (held := self.held(found)) and (
                self.within(held, what) or isinstance(what, str) and self.within(held, None)):
            self.change(person, "reveal", [person.id, f" finds the {held.name}."], thing=held.thing)
        return went

    def within(self, held: world.Held, what) -> bool:
        """Whether a search of this person, of this thing, or of the place (None) could find it."""
        if not held.hidden or self.shut_in(held):
            return False
        if isinstance(what, int):
            return self.now.root(held.holder) == f"person {what}"
        return held.holder == what if what is not None else self.now.root(held.holder) == f"at {self.now.party}"

    def take(self, person: Person, move: dict) -> bool | None:
        held = self.thing(person, move.get("what"))
        who, won = self.holder(held), False
        if who is person:
            return None  # they have it already
        # Only the other player gives away what their hero has. Enemies ask nobody.
        if who and who.party and person.party and who.player and not self.run.tally.dead(who):
            raise Cannot(f"{who.name} has the {held.name}, and {who.name} decides about it.")
        if who and self.awake(who) and not (who.party and person.party) or not who and self.in_the_way(held) or move["check"]:
            if not self.roll(person, move, "Sleight of Hand"):
                return False
            won = True
        self.pass_on(person, held, move.get("count"), {"person": person.id},
                     [person.id, " takes"], [" from ", who.id] if who else [], won=won or bool(who and who.party))
        return True

    def give(self, person: Person, move: dict) -> None:
        held, to = self.mine(person, move.get("what")), move.get("to")
        if (move.get("count") or 1) > held.amount:
            raise Cannot(f"{person.name} has only {held.amount} × {held.name}.")
        if isinstance(to, int):
            other = self.someone(person, to)
            if other is person:
                return
            self.pass_on(person, held, move.get("count"), {"person": other.id}, [person.id, " gives ", other.id])
        elif to is not None and world._same(to) != self.now.party:
            chest = self.thing(person, to)
            inside = chest
            while inside:
                if inside.thing == held.thing:
                    raise Cannot(f"The {held.name} does not fit into itself.")
                inside = self.now.find(inside.holder)
            if self.now.states.get(chest.thing, "") not in ("open", ""):
                raise Cannot(f"The {chest.name} is {self.now.states[chest.thing]}.")
            if chest.thing not in self.now.states:
                if self.holder(chest):
                    raise Cannot(f"Nothing can be put into the {chest.name}.")
                return self.give(person, {**move, "to": None})  # onto the counter, so it lies here
            self.pass_on(person, held, move.get("count"), {"id": chest.thing}, [person.id, f" puts into the {chest.name}"])
        else:
            self.pass_on(person, held, move.get("count"), {"place": self.now.place}, [person.id, " puts down"])

    def use(self, person: Person, move: dict) -> bool | None:
        """What its entry says it does. Everything else is a try."""
        held = self.thing(person, move.get("what"))
        if (to := move.get("to")) is not None and (self.door(to) or self.became.get(to, to) in self.now.states):
            return self.open(person, {**move, "move": "open", "what": move["to"], "with": move["what"]})
        potion = next((p for p in prompts.healing_potions(person) if p["item"] == held.thing), None)
        if not potion or held.sheet.get("sort") == world.PLAIN:
            return self.attempt(person, move)
        drinker = self.someone(person, move["to"]) if isinstance(move.get("to"), int) else person
        self.change(person, "spend", [person.id, f" uses up the {held.name}."], who=person.id, thing=held.thing, amount=1)
        amount = rules.roll_dice(self.run.rng, potion["dice"])
        self.run.add(person, "heal", target=drinker, name=held.name, amount=amount, changes=[
            {"who": drinker.id, "do": "heal", "amount": amount}])
        return None

    def named(self, thing: str) -> str:
        return self.door(thing) or self.now.find(thing).name

    def open(self, person: Person, move: dict) -> bool | None:
        """Open, close, lock or unlock (``how``). What is locked needs its key, or a pick and a
        ``check`` for it; force is for ``break``. A lock names its key, so nothing else is one, whatever it is called."""
        what, how = move.get("what"), move.get("how")
        verb, goal = _HOW.get(how, _HOW["open"])
        if not self.door(what):
            what = self.thing(person, what).thing
            if what not in self.now.states:
                raise Cannot(f"The {self.named(what)} cannot be opened or closed.")
        name, state = self.named(what), self.now.states[what]
        key = any(held.sheet.get("opens") == what and self.holder(held) is person and self.sees(person, held)
                  for held in self.now.things)
        if state == goal or how == "unlock" and state == "open":
            return None
        if "locked" in (state, goal) and not key:
            if state == "locked" and move["with"] and move["check"]:  # somebody found that it can be picked
                self.mine(person, move["with"])
                if not self.roll(person, move, "Sleight of Hand", "hard"):
                    return False
            else:
                raise Cannot(f"The {name} is locked, and {person.name} has no key for it. Ask somebody, look for the key, "
                             "or try to force it." if state == "locked" else f"{person.name} has no key for the {name}.")
        self.change(person, "state", [person.id, f" {verb} the {name}."], thing=what, state=goal)
        return True

    def smash(self, person: Person, move: dict) -> bool | None:
        """No roll for wood with a weapon in hand and no enemy near, but for a door. Its pieces are plain."""
        what = move.get("what")
        held = None if (door := self.door(what)) else self.thing(person, what)
        what = held.thing if held else what
        name, who = self.named(what), held and self.holder(held)
        if who and who is not person and who.party and person.party and who.player:
            raise Cannot(f"{who.name} has the {name}, and {who.name} decides about it.")
        tool = self.mine(person, move["with"]) if move.get("with") is not None else None
        if tool and held and tool.thing == held.thing:
            tool = None
        strength = held.sheet.get("strength") if held else None
        strength = next((s for s in (strength, move.get("strength")) if s in STRENGTHS),
                        "wood" if door or held.sort == world.PLAIN else "iron")
        guarded = bool(who and who is not person and self.awake(who)) or bool(held and self.in_the_way(held))
        easy = not door and (strength == "fragile" or strength == "wood" and tool and tool.powers.get("weapon"))
        if guarded or not easy or self.scene.fight or self.now.states.get(what) == "locked":
            if not self.roll(person, {"check": {}}, "Athletics", STRENGTHS[strength]):
                return False
        pieces = _pieces(move.get("pieces"), name)
        lie = ", ".join(f"{piece['count']} × {piece['name']}" for piece in pieces)
        self.change(person, "break", [person.id, f" breaks the {name}. Of it there lies here: {lie}."], thing=what,
                    who=who.id if who else person.id, won=guarded or bool(who and who.party), place=self.now.place,
                    how=f"broken by {person.sheet_name}, turn {self.turn}", pieces=pieces)
        return True

    def make(self, person: Person, move: dict) -> bool | None:
        """A plain thing gets the numbers of the weapon that it is most like. A weapon gets better by
        one, once, when a roll succeeds. What is built in is used up either way."""
        held = self.mine(person, move.get("what"))
        weapon = held.powers.get("weapon")
        if not weapon:
            if move.get("like") not in LIKE:
                return self.attempt(person, move)
            if held.sort != world.PLAIN or held.thing in self.now.states:
                raise Cannot(f"The {held.name} cannot become a weapon.")
            many = min(max(move.get("count") or held.amount, 1), held.amount)
            powers, told = {"weapon": _KINDS[LIKE[move["like"]]]["weapon"]}, f" makes a {move['like']} of the {held.name}."
        else:
            damage = parse_damage_expression(str(weapon.get("damage") or ""))
            if held.powers.get("better") or not damage:
                raise Cannot(f"The {held.name} cannot be made any better.")
            part = self.mine(person, move["with"]) if move.get("with") is not None else None
            if part is None or part.thing == held.thing or part.sort != world.PLAIN or part.thing in self.now.states:
                raise Cannot(f"{person.name} needs something plain to make the {held.name} better with.")
            went = self.roll(person, {"check": {}}, "Sleight of Hand")
            self.change(person, "spend", [person.id, f" uses up one of the {part.name}."], who=person.id,
                        thing=part.thing, amount=1)
            if not went:
                return False
            many, more = 1, damage["modifier"] + 1
            dice = f"{damage['count']}d{damage['sides']}" + (f"{more:+d}" if more else "")
            powers = {"weapon": {**weapon, "damage": f"{dice} {damage['damage_type'] or ''}".strip()}, "better": True}
            told = f" makes the {held.name} better with the {part.name}."
        self.change(person, "make", [person.id, told], who=person.id, thing=held.thing, amount=many, powers=powers,
                    new=_new() if many < held.amount or held.shared else None)
        return True

    def strike(self, person: Person, move: dict) -> None:
        """With a weapon, with bare hands, or with whatever is in the hand."""
        other = self.someone(person, move.get("what"))
        if other is person:
            raise Cannot(f"{person.name} does not strike {person.name}.")
        weapon, held = rules.UNARMED, None
        if move.get("with") is not None:
            held = self.mine(person, move["with"])
            weapon = held.name
        if self.run.tally.dead(other) or self.run.tally.down(other) and not other.party and not move.get("finish"):
            raise Cannot(f"{other.name} is already down.")
        items = person.items
        if held:  # just this one, also when others have its name
            block = held.powers.get("weapon") or {"category": "improvised", "damage": "1d4 bludgeoning", "properties": []}
            person.items = [{"id": held.thing, "name": weapon, "properties": {"weapon": block}}]
        try:
            self.run.strike(person, other, weapon, finish=bool(move.get("finish")))
        finally:
            person.items = items

    def wrestle(self, person: Person, move: dict) -> bool | None:
        other = self.someone(person, move.get("what"))
        if move["move"] == "grab" and not other.party and self.run.tally.down(other):
            return self.tie(person, move)
        if other is person or other.party and person.party or self.run.tally.down(other):
            raise Cannot(f"{person.name} cannot do that to {other.name}.")
        does = "grappled" if move["move"] == "grab" else "prone"
        return self.roll(person, {"check": {"inflicts": does}}, "Athletics", target=other)

    def tie(self, person: Person, move: dict) -> None:
        """Whoever is down, has given up or is held becomes a captive; ``let go`` frees one."""
        other, free = self.someone(person, move.get("what")), move["move"] == "let go"
        tally = self.run.tally
        held = tally.has(other, "grappled", "restrained")
        if other.party or not person.party or self.run.tally.dead(other):
            raise Cannot(f"{person.name} cannot do that to {other.name}.")
        if free and not (held or tally.state[other.id].get("along")):
            raise Cannot(f"Nobody holds {other.name}.")
        if not free and not (held or tally.down(other) or tally.surrendered(other)):
            raise Cannot(f"{other.name} is on their feet and will not be tied up.")
        if free and held:
            self.run.add(other, "over", name="held", target=other, changes=[
                {"who": other.id, "do": "cure", "names": ["grappled", "restrained"]}])
        elif held and not tally.surrendered(other):
            self.run.add(other, "yield", target=other, changes=[{"who": other.id, "do": "surrender"}])
        wish = self.ends["along"] = self.ends["along"] or {"takes": [], "leaves": []}
        wish["leaves" if free else "takes"].append(other.id)

    def cast(self, person: Person, move: dict) -> None:
        name = move.get("spell")
        if name not in person.spells:
            raise Cannot(rules._SENTENCES[rules.UNKNOWN_SPELL].format(name=person.name))
        level = person.spells[name]
        left = [slot for slot, count in sorted(spells.slots_left(person.data, self.run.tally.state[person.id]).items())
                if count and slot >= level] if level else [0]
        if not left:
            raise Cannot(rules._SENTENCES[rules.NO_SLOT].format(name=person.name))
        facts = spells.facts(name, level)
        aims = [self.someone(person, who) for who in dict.fromkeys(move["others"])]
        harmful = spells.harms(name)
        if harmful and not (aims := [one for one in aims if not self.run._out(one)]):
            raise Cannot(f"Say on whom {person.name} casts it.")
        if facts["how"] == "raise":
            aims = [one for one in aims if self.run.tally.dead(one)]
        self.run.cast({"name": name, "caster": person.name, "level": level,
                       "slot": move["count"] if move.get("count") in left else left[0],
                       "targets": [one.name for one in (aims or ([] if facts["how"] == "raise" else [person]))][
                           :max(facts["many"], facts["shots"])]})

    def go(self, person: Person, move: dict) -> None:
        place = " ".join(move["to"].split()) if isinstance(move["to"], str) else ""
        if not place or self.now.find(place) or place in self.now.states or not person.party:
            raise Cannot(f"{person.name} needs to know where to go.")
        # A place that they only heard of is no second one, and no button may say that it exists.
        same = world.called(place, (*self.scene.exits, *self.scene.been)) or world.called(place, self.scene.places)
        place = same[0] if len(same) == 1 else place
        door = next((d for d in self.scene.doors if world._same(d["to"]) == world._same(place)
                     and self.now.states.get(d["id"]) == "locked"), None)
        if door:
            raise Cannot(f"The {door['name']} is locked.")
        self.ends["move"] = {"place": place, "when": "always"}

    def rest(self, person: Person, move: dict) -> None:
        if self.scene.fight or combat._foes(self.run):
            raise Cannot(rules._SENTENCES[rules.NO_REST])
        if not person.party:
            raise Cannot(f"{person.name} cannot do that.")
        self.ends["rest"] = "long" if move.get("how") == "night" else "short"

    def give_up(self, person: Person, _move: dict) -> None:
        if not self.scene.fight:
            raise Cannot(f"Nobody fights with {person.name}.")
        self.run.add(person, "yield", target=person, changes=[{"who": person.id, "do": "surrender"}])

    def attempt(self, person: Person, move: dict) -> bool | None:
        """Anything else that could fail. It changes nothing on the list."""
        if move.get("with") is not None:
            self.mine(person, move["with"])
        went = self.roll(person, move) if move["check"] else None
        self.tells(move, went is not False)
        return went

    def unclear(self, person: Person, _move: dict) -> None:
        raise _not_seen(person.name)


_DO = {
    "say": _Hand.say, "look": _Hand.look, "claim": _Hand.look, "search": _Hand.search, "take": _Hand.take,
    "give": _Hand.give, "use": _Hand.use, "open": _Hand.open, "break": _Hand.smash, "make": _Hand.make,
    "strike": _Hand.strike, "grab": _Hand.wrestle, "shove": _Hand.wrestle, "tie": _Hand.tie, "let go": _Hand.tie,
    "cast": _Hand.cast, "go": _Hand.go, "rest": _Hand.rest, "give up": _Hand.give_up, "try": _Hand.attempt,
    "unclear": _Hand.unclear,
}
MOVES = tuple(_DO)
_HOW = {"open": ("opens", "open"), "close": ("closes", "closed"), "unlock": ("unlocks", "closed"), "lock": ("locks", "locked")}


def called_new(words: str) -> str:
    """What a move calls a thing that an earlier one of the same action brings in. A button shows it as it is."""
    return f"the {words}"


def _new() -> str:
    return f"{ITEM_INSTANCE_PREFIX}{uuid.uuid4().hex}"


def _pieces(answer, name: str) -> list[dict]:
    """What is left of a thing, from a model's answer. Without one that fits it is just pieces."""
    found = {}
    for piece in answer or ():
        if not isinstance(piece, dict):
            continue
        label = " ".join(re.sub(r"[^\w' -]", " ", str(piece.get("name") or "")).split())[:40]
        count = piece.get("count")
        if label and type(count) is int and count > 0 and len(found) < PIECES:
            found.setdefault(label.casefold(), {"name": label, "count": min(count, OF_ONE)})
    return [{"id": _new(), **piece} for piece in found.values()] or [
        {"id": _new(), "name": f"pieces of the {name}"[:60], "count": 1}]


def told(scene: Scene, outcome: dict) -> list[str]:
    """What the deeds changed, for the story and the log, with the names that everybody has now."""
    def name(part) -> str:
        person = scene.by_id(part) if isinstance(part, int) else None
        return person.name if person else "somebody" if isinstance(part, int) else part
    return ["".join(map(name, deed["told"])) for deed in outcome.get("deeds", ()) if deed["told"]] + [
        f"{name(who)} leaves." for who in outcome.get("leaves", ())]
