"""What an action is: two judges, the comparing, and the small questions that a move needs.

``decide`` gives moves that ``moves.play`` can do, or raises ``Ask`` with buttons for the player, or
``TurnRefused`` with a sentence. In all of these nothing has happened yet. ``finish`` is the second half,
for moves that a player chose with a button: then no judge is asked again."""
from __future__ import annotations

import random
import re
import time

from sakaki_gm.table import judge, moves, prompts, world
from sakaki_gm.table import questions as q
from sakaki_gm.table.rules import _SENTENCES, NOT_HERE, UNKNOWN_SPELL, Tally, TurnRefused, refusal
from sakaki_gm.table.store import Person, Scene
from sakaki_gm.table.teller import NoAnswer, Question

# How long the first judge may take, the second once the first has answered, and a small question.
FIRST, SECOND, SMALL, AGAIN = 15, 6, 8, 10
TOGETHER = "The party travels together. Shall all of them go?"
MEANT = "Is this what you mean?"
SURE = "That could mean two things. Which one is it?"
ELSE = "Something else: I'll write it again"
UNCLEAR = "That could mean two different things. Please say it a little more exactly."
# What somebody does only when they are won over or scared.
_EARNED = {"comes along": "Persuasion", "gives up": "Intimidation"}


# Of these no player's word makes one, whatever a model thinks of it.
_WEAPONS = judge._WEAPONS | {"bow", "axe", "knife"}
_NEVER_PLAIN = {"potion", "elixir", "draught", "trank", "heiltrank", "elixier"} | _WEAPONS - {"net", "knife"}
_IT = {"it", "them", "this", "that", "these", "those", "both", "everything", "all"}


class Ask(TurnRefused):
    """The judges disagree about something that matters, so the player says which it is.
    ``options`` are pairs of a button's text and its moves. No turn is lost."""

    def __init__(self, options: list[tuple[str, list[dict]]], why: str = ""):
        super().__init__(why or (SURE if len(options) > 1 else MEANT))
        self.options = options


class Decider:
    """The questions about one action."""

    def __init__(self, db, scene: Scene, actor: Person, action: str, teller, aside: bool = True,
                 heroes=()):
        """``heroes`` are the ids of all that this player acts for."""
        self.heroes = [p.id for p in scene.visible if p.id in heroes]
        self.db, self.scene, self.actor, self.action = db, scene, actor, action
        self.teller, self.aside = teller, aside
        self.now = world.look(db, scene.people)
        self.sight = moves.Sight(scene, self.now)
        self.sheet = q.sheet(scene, self.now, actor, action)
        self.tally = Tally(scene.people)
        # What the story hears of the action when a part of it was only claimed, and what was not there.
        self.does, self.lost = None, []
        self.settled = False  # a third question has already said what was meant

    def ask(self, asked: tuple, tokens: int = 200) -> Question:
        messages, schema, read = asked
        return Question(self.teller, lambda line: line.ask_json(
            messages, schema, read, max_tokens=tokens, attempts=2, deadline=SMALL).value)

    # --- the two judges ---

    def decide(self) -> list[dict]:
        second = self.ask(q.different(self.scene, self.sheet, self.action), 400) if self.aside else None
        try:
            try:
                first = self.teller.ask_json(
                    *q.which(self.scene, self.sheet, self.action, self.heroes), max_tokens=500, deadline=FIRST).value
            except NoAnswer:
                if not second:
                    raise
                first = None
            if first and (other := self.who_acts(first)) is not self.actor:
                return self.as_other(other)
            parts = second.wait(SECOND) if second else None
        finally:
            if second:
                second.drop()
        parts = self.parts_kept(parts or {}) if parts is not None else None
        if first is None:
            return self.second_alone(parts)
        found = self.ready(first, parts or {})
        if any(move["move"] == "strike" and move.get("guessed") for move in found):
            raise self.choose(found, [{"move": "look"}])
        unsure = self.aimed(found)
        if parts is None:
            if self.harsh(found) or any(self.unnamed(move) or move["move"] == "cast" and self.other_spell(move) for move in found):
                raise self.choose(found)
            self.together(found)
            return self.rested(found, parts)
        if all(move["move"] == "claim" for move in found):
            return found
        try:
            self.compare(found, parts)
        except Ask as ask:
            return self.settle(ask)
        found = self.rested(found, parts)
        if unsure:
            raise self.choose(found)
        # What NAME tells somebody else to do is easily taken for what NAME does.
        if found[0]["move"] == "say" and q.effects(found, self.actor, self.now):
            talk = [move for move in found if move["move"] == "say"]
            ask = self.choose(talk, found)
            meant = self.meant(ask)
            if meant is not None and ask.options[meant][1] is talk:
                self.settled = True
                return talk
        return found

    def rested(self, found: list[dict], parts: dict | None) -> list[dict]:
        """An hour's rest heals, and a real model made one of a potion that nobody has. So a rest that
        only judge A sees is asked about. After a journey there is no time for one anyway."""
        rest = next((n for n, move in enumerate(found) if move["move"] == "rest" and move["how"] == "hour"), None)
        sees = [(kind, effect) for kind, effect, _many in (parts or {}).values()]
        if not self.aside or rest is None or any(kind in ("rests", "sleeps") for kind, _effect in sees) or any(
                move["move"] == "go" for move in found[:rest]):
            return found
        self.possible(found)  # if it cannot be, the reason says more than a button
        ask = self.choose(found, [move for move in found if move["move"] != "rest"] or [{"move": "look", "part": 1}])
        if parts is None or ("drinks", ()) in sees:  # it is drunk, and it isn't on the list
            raise ask
        return self.settle(ask)

    def aimed(self, found: list[dict]) -> bool:
        """A blow at somebody peaceful whom the action does not name: perhaps it is meant for a goblin who
        isn't here. True when that stays open, so the player is asked."""
        for move in found:
            other = self.scene.by_id(move["what"]) if move["move"] in ("strike", "cast") and isinstance(move.get("what"), int) else None
            if other and other is not self.actor and self.harsh([move]) and not self.named(other.name):
                who = f"{other.name} ({prompts._cut(other.public, 60)})" if other.public else other.name
                answers = [f"{self.actor.name} attacks {who}", f"{self.actor.name} attacks somebody else, who is not here"]
                meant = self.meant(Ask([(answer, []) for answer in answers]))
                if meant == 1:
                    raise TurnRefused("There is nobody like that here.")
                if meant is None:
                    return True
        return False

    def again(self, talk: list[dict]) -> list[dict]:
        """Judge A saw only talk or looks, but something is done. So it is asked once more, without those two,
        and a third question says which of the two answers was meant."""
        try:
            first = self.teller.ask_json(
                *q.which(self.scene, self.sheet, self.action, self.heroes, deed=True), max_tokens=500, attempts=1, deadline=AGAIN).value
        except NoAnswer:
            first = None
        if not first or self.who_acts(first) is not self.actor:
            raise TurnRefused(f"What exactly does {self.actor.name} do, and with what? Please say it in other words.")
        before, found = self.does, self.ready(first, {})
        if all(move["move"] == "missing" for move in found):
            return found  # perhaps it is plain enough to be here
        self.aimed(found)
        if all(move["move"] in moves.FREE or move["move"] in ("use", "take") and not isinstance(
                move["to"], str) and not q.effects([move], self.actor, self.now) for move in found):
            self.does = before
            return talk  # to lift a mace while talking
        self.possible(found)
        if any(move["move"] == "rest" for move in found):
            raise self.choose(found, talk)
        found = self.settle(self.choose(found, talk))
        if found is talk:
            self.does = before
        return found

    def who_acts(self, first: list[dict]) -> Person:
        """One hero of this player in one action: the first who does more than talk. The party travels and rests together."""
        by = [other if (other := self.scene.by_id(move.get("by"))) and other.id in self.heroes else self.actor for move in first]
        ways = {(move["move"], move.get("to"), move["how"]) for move in first if move["move"] in ("go", "rest")}
        doing = [other for other, move in zip(by, first) if move["move"] not in (*moves.FREE, *(("go", "rest") if len(ways) == 1 else ()))]
        if any(other is not doing[0] for other in doing):
            raise TurnRefused(f"One after the other, please: first what {doing[0].name} does, and then the rest.")
        return (doing or by)[0]

    def ready(self, first: list[dict], parts: dict[int, tuple]) -> list[dict]:
        """The answer of judge A without its small slips. Raises when it is about somebody who is elsewhere."""
        if gone := next((move for move in first if move["move"] == "away"), None):
            raise not_here(self.scene.by_id(gone["what"]).known_as)
        self.does = q.without_claims(first, self.action)
        if any(move["move"] == "missing" and move["for"] == "cast" for move in first):
            raise TurnRefused(_SENTENCES[UNKNOWN_SPELL].format(name=self.actor.name))
        touched = {effect[1] for _kind, effect, _many in parts.values() if effect[1:]}
        found = self.tidy(self.kept(q.settle_counts(self.on_the_list([self.misnamed(move, touched) if parts else move for move in first]), self.now)), parts)
        for move in found:
            other = self.scene.by_id(move["what"]) if move["move"] == "strike" and isinstance(move["what"], int) else None
            if other and not other.party and not move["finish"] and self.tally.down(other) and not self.tally.dead(other):
                move |= {"finish": True, "guessed": True}  # only when the player says so
            if other and not move["with"] and set(prompts._words(move["words"])) & set(prompts._words(self.action)) & _WEAPONS:
                own = [{"name": item["name"], "hidden": False, "id": item["id"]} for item in self.actor.items]
                if not (fits := prompts._meant_thing(own, move["words"])):
                    raise self.not_there(move["words"])  # no fist in place of a crossbow
                move["with"] = fits["id"]
            held = self.now.find(move["what"]) if isinstance(move.get("what"), str) else None
            if move["move"] == "strike" and isinstance(move["what"], str) and (held and held.sort == "money" or (
                    move["what"] not in touched and not self.named(self.name(move["what"])))):
                raise TurnRefused("There is nobody like that here.")  # never a thing in place of a goblin
            # Judge A says itself that the player calls it something else, or no potion is there to drink.
            other = held and not isinstance(move["to"], str) and (move["words"] and not set(prompts._words(move["words"])) & set(prompts._words(held.name))
                                                     or parts.get(move["part"], ("",))[0] == "drinks" and held.sort != "potion")
            if move["move"] == "use" and other and move["what"] not in touched and self.is_unnamed(move["what"], alone=True):
                raise self.not_there(move["words"])
        for move in found:
            if move.get("count") == "?":
                move["count"] = next((q.of_parts(parts, self.now).get(one, "?") for one in q.effects([move], self.actor, self.now)), 1)
                if move["count"] == "?":
                    raise TurnRefused(f"How many of the {self.name(move['what'])}? Please say it with a number.")
        if parts and {kind for kind, _effect, _many in parts.values()} == {"claim"} and all(move["move"] in ("say", "look", "search", "missing") for move in found):
            return [{**move, "move": "claim"} for move in found]
        return found

    def misnamed(self, move: dict, touched: set) -> dict:
        """Judge A takes the table, but writes that the player calls it a spoon, and judge B sees no table either."""
        held = self.now.find(move["what"]) if move["move"] == "take" and isinstance(move.get("what"), str) else None
        words = set(prompts._words(move["words"]))
        if held and move["what"] not in touched and words & set(prompts._words(self.action)) and not words & set(prompts._words(held.name)):
            return {**move, "move": "missing", "for": "take", "what": None}
        return move

    def kept(self, found: list[dict]) -> list[dict]:
        """"I keep five and give Bram the rest": what somebody gives to themselves is not in the rest."""
        own = [move for move in found if move["move"] == "give" and move["to"] == self.actor.id and self.now.has(self.actor.id, move["what"])]
        for mine in own:
            for move in found:
                held = self.now.find(move["what"]) if move["move"] == "give" and move["what"] == mine["what"] and move not in own else None
                if held and move["count"] == held.amount and isinstance(mine["count"], int) and mine["count"] < held.amount:
                    move["count"] -= mine["count"]
        return [move for move in found if move not in own] or [{"move": "look", "part": 1}]

    def parts_kept(self, parts: dict[int, tuple]) -> dict[int, tuple]:
        """The same for what judge B saw."""
        def given(part: tuple) -> tuple | None:
            kind, effect, _many = part
            return effect if kind == "gives" and effect and self.now.has(self.actor.id, effect[1]) else None

        own = {n: part for n, part in parts.items() if (effect := given(part)) and effect[2] == self.actor.id}
        parts = {n: (kind, () if n in own else effect, many) for n, (kind, effect, many) in parts.items()}
        for _kind, (_does, thing, _to), many in own.values():
            for n, part in parts.items():
                if given(part) and part[1][1] == thing and part[2] in ("all", self.now.find(thing).amount) and isinstance(many, int):
                    parts[n] = (*part[:2], -many)  # all but so many
        return parts

    def numbered(self, found: list[dict], ours: dict, theirs: dict) -> None:
        """One judge says how many, and the other only copies how many there are: the number that the player wrote counts."""
        said = {q._count(word) for word in prompts._words(self.action)} - {1}
        if set(prompts._words(self.action)) & {"all", "half", "every", "each", "last"}:
            return
        for effect, many in theirs.items():
            count, held = ours.get(effect), self.now.find(effect[1])
            names = "|".join(map(re.escape, prompts._words(held.name))) if held else ""
            one = names and re.search(rf"\b(?:one|1)\s+(?:of\s+\w+\s+)?(?:\w+\s+)?(?:{names}|coin|piece)", self.action, re.IGNORECASE)
            giving = [move for move in found if effect in q.effects([move], self.actor, self.now)]
            if held and len(giving) == 1 and count != many and held.amount in (count, many) and not held.amount in said:
                stated = many if count == held.amount else count
                if isinstance(stated, int) and stated in (said | {1} if one else said):
                    giving[0]["count"] = ours[effect] = theirs[effect] = stated

    def settle(self, ask: Ask) -> list[dict]:
        """One short question more: which of these did the player mean? Only what it can't say is
        left to the player, and a blow at somebody who is no enemy."""
        meant = self.meant(ask)
        # Nor does it say how many "some" are.
        if meant is None or self.harsh(ask.options[meant][1]) or any(move.get("guessed") for move in ask.options[meant][1]):
            raise ask
        self.together(ask.options[meant][1])
        self.settled = len(ask.options) > 1
        return ask.options[meant][1]

    def meant(self, ask: Ask) -> int | None:
        question = self.ask(q.which_one(self.scene, self.actor, self.action, [label for label, _moves in ask.options]))
        try:
            return question.wait(SMALL)
        finally:
            question.drop()

    def together(self, found: list[dict]) -> None:
        if any(move["move"] == "go" and move["how"] == "alone" for move in found):
            raise Ask(self.choose(found).options, TOGETHER)

    def second_alone(self, parts: dict | None) -> list[dict]:
        """Only judge B answered in time. Its word counts when it says what is done."""
        parts = parts or {}
        self.does = q.without_claims([{"move": kind, "part": part} for part, (kind, _effect, _many) in parts.items()], self.action)
        if parts and {kind for kind, _effect, _many in parts.values()} <= {"looks", "words"}:
            return [{"move": "say" if any(kind == "words" for kind, *_ in parts.values()) else "look", "part": 1}]
        found = self.not_too_many(q.as_moves(self.matter(q.seen(parts)), [], self.actor, self.now, parts))
        if not found or any(move.get("count") == "?" for move in found):
            raise NoAnswer("Judge A did not answer, and judge B not what is done.")
        if self.harsh(found) or any(self.unnamed(move) for move in found):
            raise self.choose(found)
        return found

    def matter(self, changed: set[tuple]) -> set[tuple]:
        """That a pipe is smoked or a match is burnt changes nothing on the list."""
        return {one for one in changed if one[0] != "used up" or (held := self.now.find(one[1])) and held.sort == "potion"}

    def compare(self, found: list[dict], parts: dict[int, tuple]) -> None:
        """Whether both judges saw the same change. If not, the player is asked."""
        # The second judge can say nothing of what had no room on the list.
        shown = {line.ref for line in self.sheet.lines}
        struck = {move["what"] for move in found if move["move"] == "strike" and not self.harsh([move])}

        def aimed(one: tuple) -> tuple:  # to break the club in his hands is to strike him
            holder = self.sight.holder(held) if one[0] == "broken" and (held := self.now.find(one[1])) else None
            return ("hurt", holder.id) if holder and holder is not self.actor and holder.id in struck else one

        seen = {aimed(one) for one in self.matter(q.seen(parts)) if not self.is_unnamed(one[1] if one[1:] else None)}
        lost = [move for move in found if move["move"] == "missing"]
        before = found
        if any(kind == "casts" for kind, _effect, _many in parts.values()):  # what a spell does is for the rules to say
            aimed = {effect[1] for _kind, effect, _many in parts.values() if effect[1:]}
            if any(move["move"] == "cast" and move["what"] not in aimed and self.harsh([move]) for move in found):
                raise self.choose(found)
            before = [move for move in before if move["move"] != "cast"]
        mine = {one for one in self.matter(q.effects(before, self.actor, self.now)) if not one[1:] or one[1] in shown}
        if seen and (any(move["move"] == "unclear" for move in found) or lost and not any(move["words"] for move in lost)):
            if other := self.other(seen, found, parts):
                raise self.choose(other)
        if any(move["move"] == "unclear" for move in found):
            raise TurnRefused(UNCLEAR)
        if any(self.unnamed(move) for move in found):
            thing = any(move["move"] in ("break", "strike") for move in found)  # that isn't on the list
            raise self.choose(found, [{"move": "try", "part": 1, "words": ""}] if thing else self.other(seen, found, parts) or found)
        self.together(found)
        if any(move["move"] == "cast" and self.other_spell(move) for move in found):
            raise self.choose(found)
        ours, theirs = q.of_moves(found, self.actor, self.now), q.of_parts(parts, self.now)
        self.numbered(found, ours, theirs)
        only_first, only_second = q.compare(mine - q.passed_on(ours, self.actor), seen - q.passed_on(theirs, self.actor))
        counted = all(ours.get(one, "?") in (many, "?") or many == "?" for one, many in theirs.items())
        if not only_first and (lost or not only_second) and counted:
            return
        other = self.other(seen, found, parts)
        if not other:
            self.possible(found)  # if it cannot be, the reason says more than a button
            other = [move for move in found if move["move"] == "say"] or [{"move": "look"}]
        ask = self.choose(found, other)
        # Whoever sees something that cannot be is mistaken. That is no word for what the other sees.
        if len(ask.options) > 1 or ask.options[0][1] is not found or q.effects(found, self.actor, self.now):
            raise ask

    @staticmethod
    def not_too_many(made: list[dict]) -> list[dict]:
        if len(made) > moves.MOST:  # half of it is not what was meant
            raise TurnRefused("That is a lot at once. One after the other, please.")
        return made

    def other(self, seen: set[tuple], found: list[dict], parts: dict[int, tuple]) -> list[dict]:
        """What judge B saw, as moves. How many it can't say is one, if the player says so."""
        made = self.not_too_many(q.as_moves(seen, found, self.actor, self.now, parts))
        return [{**move, "count": 1, "guessed": True} if move.get("count") == "?" else move for move in made]

    def other_spell(self, move: dict) -> bool:
        """The player calls it something else, and it may be a spell that this hero does not have."""
        called, said = set(prompts._words(move["words"])), set(prompts._words(self.action))
        return bool(called & said) and not said & set(prompts._words(move["spell"]))

    def tidy(self, found: list[dict], parts: dict[int, tuple]) -> list[dict]:
        """Small slips of judge A that code can see."""
        shown = {line.ref for line in self.sheet.lines}
        leaves = any(kind == "leaves" for kind, _effect, _many in parts.values())
        deeds = [move for move in found if move["move"] in ("strike", "cast", "take", "give", "break", "grab", "shove", "use")]
        kept = []
        for move in found:
            kind = parts.get(move["part"], ("",))[0]
            held = self.now.find(move["what"]) if isinstance(move.get("what"), str) else None
            tool = self.now.find(move["with"]) if move.get("with") else None
            theirs = self.sight.holder(tool) if tool and not self.now.has(self.actor.id, tool.thing) else None
            if theirs and theirs.party and kind == "words":
                # Whoever tells Bram to use his mace uses no mace.
                move = {**move, "move": "say", "what": None, "with": None, "to": theirs.id}
            idle = (
                # The dagger is in hand already.
                move["move"] == "take" and held and len(found) > 1 and self.sight.holder(held) is self.actor
                # To hold somebody is not to tie them up too, unless a rope is named.
                or move["move"] == "tie" and kept and kept[-1]["move"] == "grab" and kept[-1]["what"] == move["what"] and not (
                    tool and set(prompts._words(tool.name)) & set(prompts._words(self.action)))
                # They are there already.
                or move["move"] == "go" and len(found) > 1 and world._same(str(move["to"])) == self.now.party
                # A place that is no way on the list, and nobody leaves: a corner of this one.
                or move["move"] == "go" and move["to"] not in shown and parts and not leaves
                # A stool that is in the way: nobody needs to have it.
                or move["move"] == "missing" and len(found) > 1 and (
                    kind in ("words", "looks", "plan", "other") or self.scene.fight and any(one["move"] == "strike" for one in found))
                # "... and tuck it into my belt" is no thing to use: judge B sees the same thing taken.
                or move["move"] == "missing" and move["for"] == "use" and kept and move["part"] != kept[-1]["part"] and (
                    (effect := parts.get(move["part"], ("", ()))[1]) and effect == parts.get(kept[-1]["part"], ("", ()))[1])
                # In a fight there is time for one thing, and the blow is what counts.
                or (move["move"] == "try" or move["move"] == "say" and kind != "words") and deeds and self.scene.fight
                or move["move"] == "break" and self.scene.fight and self.unnamed(move) and any(one["move"] == "strike" for one in found)
                # Bram has the rope already.
                or move["move"] == "give" and held and move["to"] is not None and self.now.root(held.holder) == f"person {move['to']}")
            if move["move"] == "rest" and any(sees == "sleeps" for sees, _effect, _many in parts.values()):
                move = {**move, "how": "night"}
            if not idle:
                kept.append(move)
        return kept or [{"move": "look", "part": 1}]

    def named(self, name: str) -> bool:
        said = set(prompts._words(self.action))
        return any(word in said or len(word) > 3 and any(len(one) > 3 and (one in word or word in one) for one in said)
                   for word in prompts._words(name))

    def is_unnamed(self, ref, alone: bool = False) -> bool:
        """The action names something else on the list, but not this thing or place. A model that finds
        no line for a wall takes the oak table. When nothing at all is named, code can't tell, and only ``alone`` counts it."""
        line = next((one for one in self.sheet.lines if one.ref == ref), None)
        if not line or line.kind in ("person", "away", "spell"):
            return False
        said, named = set(prompts._words(self.action)), self.named
        if named(line.name) or line.kind != "way" and said & _IT:
            return False
        held = self.now.find(ref) if line.kind != "way" else None
        if held and held.sort == "money":
            return False
        return alone or any(named(one.name) for one in self.sheet.lines)

    def unnamed(self, move: dict) -> bool:
        """Judge A took one thing for another: the oak table for a wall, or the gold pieces for a chest of gold."""
        if move["move"] == "go":
            return self.is_unnamed(move["to"])
        if move["move"] not in ("take", "give", "break", "strike") or not isinstance(move.get("what"), str):
            return False
        held = self.now.find(move["what"])
        other = held and held.sort == "money" and move.get("words") and (
            set(prompts._words(move["words"])) - set(prompts._words(held.name)) - {"coin", "coins", "piece", "pieces"} and not prompts._meant_thing([{"name": held.name}], move["words"]))
        return bool(other) or self.is_unnamed(move["what"])

    def as_other(self, other: Person) -> list[dict]:
        """Another hero of this player acts, so the list and both questions are about them."""
        if self.scene.fight:
            raise TurnRefused(f"It is {self.actor.name}'s turn. {other.name} has to wait.")
        self.__init__(self.db, self.scene, other, self.action, self.teller, self.aside)
        return self.decide()

    def harsh(self, found: list[dict]) -> bool:
        """A blow at somebody who is no enemy or lies helpless is not struck on one judge's word."""
        for does, who, *_ in (one for one in q.effects(found, self.actor, self.now) if one[0] == "hurt"):
            other = self.scene.by_id(who) if isinstance(who, int) else None
            if other and (other.party or not (other.hostile or other.fought) or self.tally.helpless(other)):
                return True
        return False

    def choose(self, *ways: list[dict]) -> Ask:
        """What to ask the player, with what code would allow. Two buttons never say the same."""
        options, why = {}, None
        for way in ways:
            try:
                self.possible(way)
            except TurnRefused as no:
                why = why or no
            else:
                options.setdefault(q.label(way, self.actor, self.scene, self.now), way)
        if not options:
            raise why or TurnRefused(UNCLEAR)
        return Ask(list(options.items()))

    def possible(self, way: list[dict]) -> None:
        """Try it with dice that count for nothing. All of it is taken back, also what everybody holds."""
        if way and all(move["move"] == "missing" for move in way):
            raise self.not_there(way[0]["words"])
        held = [(person, person.items) for person in self.scene.people]
        try:
            moves.play(self.db, self.scene, self.actor, [move for move in way if move["move"] != "missing"], random.Random(0))
        finally:
            for person, items in held:
                person.items = items

    # --- what is not on the list ---

    def on_the_list(self, found: list[dict]) -> list[dict]:
        """Somebody named a thing that no line fitted: it had no room, or the judge missed it."""
        return [self.looked_up(move) if move["move"] == "missing" else move for move in found]

    def looked_up(self, move: dict) -> dict:
        lines = [line for line in (*self.sheet.lines, *self.sheet.rest) if line.kind in ("mine", "theirs", "here", "door")]
        fits = prompts._meant_thing([{"name": line.name, "hidden": False, "line": line} for line in lines], move["words"])
        if move["for"] in ("take", "give", "use", "open", "break", "make") and fits:
            return {**move, "move": move["for"], "what": fits["line"].ref}
        return move

    def not_there(self, words: str) -> TurnRefused:
        """The same sentence whether the thing exists somewhere or not, so it gives nothing away."""
        thing = self.bare(words)
        return TurnRefused(f"There is no {thing} in sight. Look around, or ask somebody." if thing
                           else f"{self.actor.name} finds nothing like that here. Look around, or ask somebody.")

    @staticmethod
    def bare(words: str) -> str:
        return " ".join(word for word in words.split() if word.casefold() not in ("the", "a", "an", "my"))

    # --- the small questions ---

    def finish(self, found: list[dict], sure: bool = False) -> list[dict]:
        """Everything that these moves need to know, asked side by side. ``sure``: the player took a button."""
        found = [dict(move) for move in found]
        asked: list[tuple[Question, object]] = []

        def ask(what: tuple, then) -> None:
            asked.append((self.ask(what), then))

        deed = []
        try:
            if not sure and not self.settled and all(move["move"] in ("say", "look") for move in found):
                ask(q.any_deed(self.actor, self.action), deed.append)
            for move in found:
                # What somebody says who gives up is no threat and no lie.
                if move["move"] != "say" or all(one["move"] != "give up" for one in found):
                    self.needs(move, ask)
            until = time.monotonic() + SMALL
            for question, then in asked:
                then(question.wait(max(until - time.monotonic(), 0)))
        finally:
            for question, _then in asked:
                question.drop()
        if deed == [True]:  # else the story tells what never happened
            again = self.again(found)
            if again is not found:
                return self.finish(again, sure=True)
        if gone := next((move for move in found if move["move"] == "missing"), None):
            before = found[:found.index(gone)]
            if all(move["move"] in moves.FREE for move in before):
                raise self.not_there(gone["words"])
            found, self.lost = before, [self.bare(gone["words"]) or "such thing"]  # what follows leans on what is not there
        return [self.earned(move) for move in found]

    def needs(self, move: dict, ask) -> None:
        kind, what = move["move"], move.get("what")
        if kind == "missing":
            def here(yes) -> None:
                if yes and not judge._single(move["words"]) & _NEVER_PLAIN and move["for"] in ("take", "use", "break", "make"):
                    move.update(move=move["for"], what=None, adds=" ".join(move["words"].split()))

            if move["words"]:
                ask(q.surely_here(self.scene, move["words"]), here)
            return
        target = move.get("to") if kind == "say" else what
        other = self.scene.by_id(target) if isinstance(target, int) else None
        free = other and not other.party and not self.tally.helpless(other)
        if kind in ("say", "try", "use", "open") and not (other and other.party):
            if kind not in ("use", "open") or kind == "open" and move.get("with"):
                ask(q.how_hard(self.scene, self.actor, self.action, {**move, "what": what}, q.label([move], self.actor, self.scene, self.now)),
                    lambda check: move.update(check=check or {}))
        if kind in ("say", "search"):
            self.secrets(move, other, ask)
        # Whose thing is taken, or who is touched, has a word to say about it.
        if kind == "take" and (held := self.now.find(what)):
            other = self.sight.holder(held)
            free = other and not other.party and not self.tally.helpless(other)
        if free and kind in ("say", "take", "grab", "shove", "strike"):
            things = [(held.thing, held.name) for held in self.now.things if self.sight.holder(held) is other]
            ask(q.what_now(self.actor.name, other, f"{self.actor.name}: {self.action}", things, kind == "say"), lambda found: self.answers(move, other, found))
        if kind in ("break", "strike") and isinstance(what, str):
            ask(q.what_is_left(self.name(what)), lambda left: move.update(left or {}))
        if kind == "make" and (held := self.now.find(what)) and not held.powers.get("weapon"):
            ask(q.most_like(held.name), lambda like: move.update(like or {}))

    def name(self, thing: str) -> str:
        held = self.now.find(thing)
        return held.name if held else next((d["name"] for d in self.scene.doors if d["id"] == thing), "thing")

    def secrets(self, move: dict, other: Person | None, ask) -> None:
        """Only what this person can tell, or what is to be found at this place."""
        known = {person.id for person in self.scene.people}
        if move["move"] == "say" and (other is None or other.party or self.tally.helpless(other)):
            return

        def fits(links: dict) -> bool:
            if links.get("who") in known:
                return move["move"] == "say" and links["who"] == other.id
            if links.get("place"):
                return move["move"] == "search" and world._same(links["place"]) == self.now.party
            return True

        listed = [(ref, text) for ref, text in prompts.open_facts(self.scene).items() if fits(self.scene.links.get(ref, {}))]
        if move["move"] == "search":
            listed += [(held.thing, held.name) for held in self.now.things
                       if held.hidden and self.now.root(held.holder) == f"at {self.now.party}"]
            listed += [(str(p.id), p.name) for p in self.scene.people if p.here and not p.visible]

        def touches(ref: str | None) -> None:
            if ref is None:
                return
            if move["move"] == "say":
                move["facts"] = [ref]
            else:
                move["finds"] = int(ref) if ref.isdigit() else ref

        if listed:
            ask(q.which_secret(self.action, listed), touches)

    def answers(self, move: dict, other: Person, found) -> None:
        does, thing, asked, many = found or ("nothing", None, False, 1)
        if does == "hands it over" and move.get("facts"):
            if not asked:
                return  # they were asked for what they know
            move["facts"] = []
        if does != "nothing":
            move["does"] = [(other.id, does)]
            effect = "goes to", thing, self.actor.id
            many = q.amounts([(effect, many)], self.now).get(effect)
            move["asks"], move["asks_for"] = thing, many if many != "?" else 1

    def earned(self, move: dict) -> dict:
        """Nobody gives away a secret or anything of worth, gives up or joins without a roll."""
        does = next((does for _who, does in move.get("does", ())), "nothing")
        if move.get("check") and move["check"].get("inflicts") in ("surrender", "frightened"):
            move["check"]["skill"] = "Intimidation"
        if move["move"] != "say" or move.get("check"):
            return move
        held = self.now.find(move.get("asks"))
        if does in _EARNED:
            move["check"] = {"skill": _EARNED[does], "difficulty": "medium"}
            if does == "gives up":  # the roll itself makes them
                move["check"]["inflicts"], move["does"] = "surrender", []
        elif any(fact in self.scene.needs_roll for fact in move.get("facts", ())) or (
                does == "hands it over" and held and held.sort != world.PLAIN):
            move["check"] = {"skill": "Persuasion", "difficulty": "medium"}
        return move


def not_here(name: str) -> TurnRefused:
    return refusal({**prompts.no_verdict(""), "possible": False, "reason": NOT_HERE, "who": name}, name)
