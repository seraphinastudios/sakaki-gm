"""What an action is: two judges, the comparing, and the small questions that a move needs.

``decide`` gives moves that ``moves.play`` can do, or raises ``Ask`` with buttons for the player, or
``TurnRefused`` with a sentence. In all of these nothing has happened yet. ``finish`` is the second half,
for moves that a player chose with a button: then no judge is asked again."""
from __future__ import annotations

import random
import time

from sakaki_gm.table import moves, prompts, world
from sakaki_gm.table import questions as q
from sakaki_gm.table.rules import NOT_HERE, Tally, TurnRefused, refusal
from sakaki_gm.table.store import Person, Scene
from sakaki_gm.table.teller import NoAnswer, Question

# How long the second judge may take once the first has answered, and a small question.
SECOND, SMALL = 6, 8
SURE = "That could mean two things. Which one is it?"
ELSE = "Something else: I'll write it again"
UNCLEAR = "That could mean two different things. Please say it a little more exactly."
# What somebody does only when they are won over or scared.
_EARNED = {"comes along": "Persuasion", "gives up": "Intimidation"}


class Ask(TurnRefused):
    """The judges disagree about something that matters, so the player says which it is.
    ``options`` are pairs of a button's text and its moves. No turn is lost."""

    def __init__(self, options: list[tuple[str, list[dict]]]):
        super().__init__(SURE)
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

    def ask(self, asked: tuple, tokens: int = 200) -> Question:
        messages, schema, read = asked
        return Question(self.teller, lambda line: line.ask_json(
            messages, schema, read, max_tokens=tokens, attempts=2, deadline=SMALL).value)

    # --- the two judges ---

    def decide(self, afar: Question | None = None, away: str = "") -> list[dict]:
        """``afar`` is the question whether ``away``, who is elsewhere, is spoken to as if they were here."""
        messages, schema, read = q.which(self.scene, self.sheet, self.action, self.heroes)
        second = self.ask(q.different(self.scene, self.sheet, self.action), 400) if self.aside else None
        try:
            try:
                first = self.teller.ask_json(messages, schema, read, max_tokens=500).value
            except NoAnswer:
                first = None
                if not second:
                    raise
            if first and (other := self.scene.by_id(first[0].get("by"))) not in (None, self.actor) and other.id in self.heroes:
                return self.as_other(other)
            seen = second.wait(SECOND) if second else None
            if afar and afar.wait(SECOND):
                raise not_here(away)
            if first is None:
                if not seen:
                    raise NoAnswer("Neither judge answered.")
                first = q.as_moves(seen, [], self.actor, self.now)
                if not first:
                    raise NoAnswer("Only the second judge answered, and not what is done.")
                if self.harsh(first):
                    self.choose(first)
                return first
        finally:
            for question in filter(None, (second, afar)):
                question.drop()
        found = q.settle_counts(self.on_the_list(first), self.now)
        if seen is None:
            if self.harsh(found):
                self.choose(found)
            return found
        # The second judge can say nothing of what had no room on the list.
        shown = {line.ref for line in self.sheet.lines}
        mine = {one for one in q.effects(found, self.actor, self.now) if not one[1:] or one[1] in shown}
        for move in found:  # a place that is no way on the list, and nobody leaves: a corner of this one
            if move["move"] == "go" and move["to"] not in shown and ("leaves this place",) not in seen:
                move["move"], mine = "look", mine - {("leaves this place",)}
        only_first, only_second = q.compare(mine, seen)
        # What is on no list the second judge can't see, and code decides about it.
        lost = any(move["move"] == "missing" for move in found)
        if any(move["move"] == "unclear" for move in found):
            if not seen:
                raise TurnRefused(UNCLEAR)
            self.choose(q.as_moves(seen, found, self.actor, self.now))
        elif only_first or only_second and not lost:
            self.choose(found, q.as_moves(seen, found, self.actor, self.now) or [{"move": "look"}])
        return found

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

    def choose(self, *ways: list[dict]) -> None:
        """Ask the player, with what code would allow. Two buttons never say the same."""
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
        raise Ask(list(options.items()))

    def possible(self, way: list[dict]) -> None:
        """Try it with dice that count for nothing. All of it is taken back."""
        if way and all(move["move"] == "missing" for move in way):
            raise self.not_there(way[0]["words"])
        moves.play(self.db, self.scene, self.actor, [move for move in way if move["move"] != "missing"], random.Random(0))

    # --- what is not on the list ---

    def on_the_list(self, found: list[dict]) -> list[dict]:
        """Somebody named a thing that no number fitted: it had no room, or the judge missed it."""
        return [self.looked_up(move) if move["move"] == "missing" else move for move in found]

    def looked_up(self, move: dict) -> dict:
        lines = [line for line in (*self.sheet.lines, *self.sheet.rest) if line.kind in ("mine", "theirs", "here", "door")]
        fits = prompts._meant_thing([{"name": line.name, "hidden": False, "line": line} for line in lines], move["words"])
        if move["for"] in ("take", "give", "use", "open", "break", "make") and fits:
            return {**move, "move": move["for"], "what": fits["line"].ref}
        return move

    def not_there(self, words: str) -> TurnRefused:
        """The same sentence whether the thing exists somewhere or not, so it gives nothing away."""
        thing = " ".join(word for word in words.split() if word.casefold() not in ("the", "a", "an", "my"))
        return TurnRefused(f"There is no {thing} in sight. Look around, or ask somebody." if thing
                           else f"{self.actor.name} finds nothing like that here. Look around, or ask somebody.")

    # --- the small questions ---

    def finish(self, found: list[dict]) -> list[dict]:
        """Everything that these moves need to know, asked side by side."""
        found = [dict(move) for move in found]
        if (first := next((move for move in found if move["move"] == "missing"), None)) and first is not found[0]:
            found = found[:found.index(first)]  # what follows leans on what is not there
            first = None if any(move["move"] not in moves.FREE for move in found) else first
            if first:
                raise self.not_there(first["words"])
        asked: list[tuple[Question, object]] = []

        def ask(what: tuple, then) -> None:
            asked.append((self.ask(what), then))

        for move in found:
            self.needs(move, ask)
        try:
            until = time.monotonic() + SMALL
            for question, then in asked:
                then(question.wait(max(until - time.monotonic(), 0)))
        finally:
            for question, _then in asked:
                question.drop()
        return [self.earned(move) for move in found]

    def needs(self, move: dict, ask) -> None:
        kind, what = move["move"], move.get("what")
        if kind == "missing":
            def here(yes) -> None:
                if not yes or move["for"] not in ("take", "use", "break", "make"):
                    raise self.not_there(move["words"])
                move.update(move=move["for"], what=None, adds=" ".join(move["words"].split()))

            if not move["words"]:
                raise self.not_there("")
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
            ask(q.what_now(other, f"{self.actor.name}: {self.action}", things), lambda found: self.answers(move, other, found))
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
        does, thing = found or ("nothing", None)
        if does != "nothing":
            move["does"] = [(other.id, does)]
            move["asks"] = thing

    def earned(self, move: dict) -> dict:
        """Nobody gives away a secret or anything of worth, gives up or joins without a roll."""
        does = next((does for _who, does in move.get("does", ())), "nothing")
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
