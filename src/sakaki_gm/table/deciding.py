"""What an action is, from ``reading`` and a second judge, and the small questions that a move needs.

``decide`` gives moves that ``moves.play`` can do, or raises ``Ask`` with buttons for the player, or
``TurnRefused`` with a sentence. In all of these nothing has happened yet. ``finish`` is the second half,
for moves that a player chose with a button: then no judge is asked again."""
from __future__ import annotations

import random
import re
import time

from sakaki_gm.rules_5e_equipment import DEFAULT_5E_EQUIPMENT
from sakaki_gm.table import judge, moves, prompts, reading, world
from sakaki_gm.table import questions as q
from sakaki_gm.table.rules import _SENTENCES, NOT_HERE, UNKNOWN_SPELL, Tally, TurnRefused, refusal
from sakaki_gm.table.store import Person, Scene
from sakaki_gm.table.teller import Question

SMALL = 8  # seconds for a small question
TOGETHER = "The party travels together. Shall all of them go?"
MEANT = "Is this what you mean?"
SURE = "That could mean two things. Which one is it?"
ELSE = "Something else: I'll write it again"
UNCLEAR = "That could mean two different things. Please say it a little more exactly."
# What the judges are not compared on.
_BESIDE = ("say", "search", "try", "open", "make", "cast")
# What somebody does only when they are won over or scared.
_EARNED = {"comes along": "Persuasion", "gives up": "Intimidation"}


# Of these no player's word makes one, whatever a model thinks of it.
_NEVER_PLAIN = {"potion", "elixir", "draught", "trank", "heiltrank", "elixier", "scroll", "letter", "armor", "armour"} | judge.WORTH | judge.WEAPONS - {"net", "knife"}
# What adventurers buy as their gear, such as a rope or a lantern, isn't free wherever it would be usual, only where every place has it.
_NAMES = [(prompts._words(re.split(r"[,(]", entry["name"])[0]), "armor" in entry["properties"]) for entry in DEFAULT_5E_EQUIPMENT if "weapon" not in entry["properties"]]
_ARMOUR, _GEAR = [name for name, worn in _NAMES if worn], [name for name, worn in _NAMES if not worn]
_OWNED = re.compile(r"\w['’]s\b|s['’](?!\w)")  # the miller's, the guards'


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
        # What the story hears of the action when a part of it was only claimed, and what of it did not happen, as sentences.
        self.does, self.notes = None, []
        self.speaks = True  # the hero of whoever wrote the action

    def ask(self, asked: tuple, tokens: int = 200) -> Question:
        messages, schema, read = asked
        return Question(self.teller, lambda line: line.ask_json(
            messages, schema, read, max_tokens=tokens, attempts=2, deadline=SMALL).value)

    # --- what is done ---

    def decide(self) -> list[dict]:
        return reading.decide(self)

    def ready(self, found: list[dict]) -> list[dict]:
        """The reading without its small slips. Raises when it is about somebody who is elsewhere, and for what can't be."""
        if gone := next((move for move in found if move["move"] == "away"), None):
            raise not_here(self.scene.by_id(gone["what"]).known_as)
        if any(move["move"] == "missing" and move["for"] == "cast" for move in found):
            raise TurnRefused(_SENTENCES[UNKNOWN_SPELL].format(name=self.actor.name))
        found = self.tidy(q.settle_counts(self.on_the_list(found), self.actor, self.now))
        for move in found:
            if move["move"] == "go":
                same = world.called(move["to"], (*self.scene.exits, *self.scene.been))
                if len(same) > 1:
                    raise self.choose(*([{**one, "to": place} if one is move else one for one in found] for place in same))
                move["to"] = same[0] if same else move["to"]
        for move in found:
            other = self.scene.by_id(move["what"]) if move["move"] == "strike" and isinstance(move["what"], int) else None
            if other and not other.party and not move["finish"] and self.tally.down(other) and not self.tally.dead(other):
                raise TurnRefused(f"{other.name} is already down.")
        for move in found:
            if move.get("count") == "?":
                if q.effects([move], self.actor, self.now):
                    raise self.how_many(move)
                move["count"] = 1
        self.enough(found)
        found = reading.at_most(found)
        self.together(found)
        return found

    def how_many(self, move: dict) -> TurnRefused:
        return TurnRefused(f"How many of the {self.name(move['what'])}? Please say it with a number.")

    def enough(self, found: list[dict]) -> None:
        """Before anything is done, so that nothing is done by half."""
        if short := next((move for move in found if move.get("short")), None):
            held = self.now.find(short["what"])
            if self.now.has(self.actor.id, held.thing) and short["count"] > held.amount:
                raise TurnRefused(f"{self.actor.name} has only {held.amount} × {held.name}.")
            raise TurnRefused(f"{self.actor.name} would not have that many of the {self.name(short['what'])} by then.")

    def parts_kept(self, parts: dict[int, tuple]) -> dict[int, tuple]:
        """What the second judge saw. "I keep five and give Bram the rest": what somebody gives to themselves is not in the rest."""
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

    def together(self, found: list[dict]) -> None:
        if any(move["move"] == "go" and move["how"] == "alone" for move in found):
            raise Ask(self.choose(found).options, TOGETHER)

    def matter(self, changed: set[tuple]) -> set[tuple]:
        """That a pipe is smoked or a match is burnt changes nothing on the list."""
        return {one for one in changed if one[0] != "used up" or (held := self.now.find(one[1])) and held.sort == "potion"}

    def other(self, seen: set[tuple], found: list[dict], parts: dict[int, tuple]) -> list[dict]:
        """What the second judge saw, as moves. How many it can't say is one, if the player says so.
        The rest of the reading was never in doubt and stays: talk, a search, a spell that both saw."""
        made = reading.at_most(q.as_moves(seen, found, self.actor, self.now, parts))
        made = [{**move, "count": 1} if move.get("count") == "?" else move for move in made]
        if made and self.scene.fight or seen and not made:
            return made  # in a fight there is time for one thing, and what no move can say is still in doubt
        doubted = {n for n, (_kind, effect, _many) in parts.items() if effect and effect[0] != "casts"}
        spell = any(kind == "casts" for kind, *_ in parts.values())
        kept = [move for move in found if move["move"] in _BESIDE and not doubted.issuperset(range(move["part"], move.get("until", move["part"]) + 1))
                and (spell or not q.effects([move], self.actor, self.now))
                and not (move["move"] == "cast" and ("hurt", move["what"]) in seen)][:moves.MOST - len(made)]
        first = min(doubted, default=0)
        whole = [move for move in kept if move["part"] < first] + made + [move for move in kept if move["part"] >= first]
        try:
            for way in filter(None, (made, whole)):  # beside talk, what cannot be would seem possible
                self.possible(way)
        except TurnRefused:
            return made
        return whole

    def tidy(self, found: list[dict]) -> list[dict]:
        """Small slips of the reading that code can see."""
        blow, fight, kept = any(move["move"] == "strike" for move in found), self.scene.fight, []
        deeds = any(move["move"] in ("strike", "cast", "take", "give", "break", "grab", "shove", "use") for move in found)
        for move in found:
            held = self.now.find(move["what"]) if isinstance(move.get("what"), str) else None
            tool = self.now.find(move["with"]) if move.get("with") else None
            idle = (
                # The dagger is in hand already.
                move["move"] == "take" and held and len(found) > 1 and self.sight.holder(held) is self.actor
                # To hold somebody is not to tie them up too, unless a rope is named.
                or move["move"] == "tie" and kept and kept[-1]["move"] == "grab" and kept[-1]["what"] == move["what"] and not tool
                # They are there already.
                or move["move"] == "go" and len(found) > 1 and world._same(str(move["to"])) == self.now.party
                # Whoever climbs over the table to strike somebody strikes, and in a fight there is time for one thing.
                or move["move"] == "try" and (blow or any(one["move"] == "cast" for one in found) or fight and deeds)
                or move["move"] == "say" and fight and deeds)
            if (move["move"] == "give" and held and move["to"] is not None and self.now.root(held.holder) == f"person {move['to']}"
                    and not any(one["move"] == "take" and one["what"] == move["what"] for one in kept)):
                self.notes.append(f"{self.scene.by_id(move['to']).name} has the {held.name} already.")
            elif move["move"] == "missing" and fight and blow and not move.get("bought"):  # a stool that is in the way
                self.notes.append(self.nothing_of(move))
            elif not idle:
                kept.append(move)
        if not kept and self.notes:
            raise TurnRefused(self.notes[0])
        return kept or [{"move": "look", "part": 1}]

    def named(self, thing: str) -> bool:
        """Whether the action names this thing. For a goblin who isn't here a model may take the table."""
        said = set(prompts._words(self.action))
        return any(
            word in said or len(word) > 3 and any(len(one) > 3 and (one in word or word in one) for one in said)
            for word in prompts._words(self.name(thing)))

    def is_money(self, thing: str) -> bool:
        held = self.now.find(thing)
        return bool(held) and held.sort == "money"

    def as_other(self, other: Person) -> list[dict]:
        """Another hero of this player acts, so the list and the questions are about them."""
        if self.scene.fight:
            raise TurnRefused(f"It is {self.actor.name}'s turn. {other.name} has to wait.")
        self.__init__(self.db, self.scene, other, self.action, self.teller, self.aside)
        self.speaks = False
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
        self.enough(way)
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
        # Who buys a torch wants another one than their own.
        kinds = ("here",) if move.get("bought") else ("mine", "theirs", "here", "door")
        lines = [line for line in (*self.sheet.lines, *self.sheet.rest) if line.kind in kinds]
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
        return reading._LEAD.sub("", " ".join(words.split()))

    # --- the small questions ---

    def finish(self, found: list[dict], sure: bool = False) -> list[dict]:
        """Everything that these moves need to know, asked side by side. ``sure`` when the player took a button."""
        said, found = found, [dict(move) for move in found]
        asked: list[tuple[Question, object]] = []
        again = self.said_before(found)

        def ask(what: tuple, then) -> None:
            asked.append((self.ask(what), then))

        try:
            for move in found:
                # What somebody says who gives up is no threat and no lie.
                if id(move) not in again and (move["move"] != "say" or all(one["move"] != "give up" for one in found)):
                    self.needs(move, ask)
            until = time.monotonic() + SMALL
            for question, then in asked:
                then(question.wait(max(until - time.monotonic(), 0)))
        finally:
            for question, _then in asked:
                question.drop()
        for move in found:  # "I fetch a candle and hand it to Tess"
            first = None if move.get("bought") else again.get(id(move))
            if first and first["move"] == "look" and move["for"] == "give" and move.get("to") is None:
                move.update(move="look", what=None)  # "I take a log. I throw it into the fire."
            elif first and first.get("adds"):
                move.update(**({"move": "look", "what": None} if move["for"] == "take" else {"move": move["for"], "what": moves.called_new(first["adds"]), "count": 1}))
        # A button's moves are asked about again, so they are kept as they were before the answers, but for a thing that was found.
        rest = self.without_missing(found, None if sure else [now if move["move"] == "missing" else move for move, now in zip(said, found) if now["move"] != "missing"])
        return [self.earned(move) for move in rest]

    def said_before(self, found: list[dict]) -> dict[int, dict]:
        """What is missing in a move and in one before it: that is one and the same thing, however often it is named."""
        firsts, again = [], {}
        for move in found:
            what = prompts.main_words(move["words"]) if move["move"] == "missing" else []
            first = next((one for said, one in firsts if what and all(a & b for a, b in zip(said, what))), None)  # "cup" is the cup of tea, wine is no water
            if first:
                again[id(move)] = first
                if move["for"] != "take" and (move["for"] != "give" or move.get("to") is not None):
                    first["passed_on"] = True  # so somebody still has it, whatever is said of its end
            elif what:
                firsts.append((what, move))
        return again

    def comes_in(self, move: dict, how: str, own: bool, kept: bool) -> None:
        """An ordinary thing that a player reaches for. The model says how it fits here, and code what may come of it:
        one plain thing without powers. The own shoes or comb, and what is burnt at once, need no entry."""
        words, gift = self.bare(move["words"]), move["for"] == "give" and move.get("to") is not None
        said = prompts.one_of(words)
        others = [person for person in self.scene.people if person is not self.actor and said & set(prompts._words(prompts._name_pattern(person)))]

        def called(names) -> bool:
            return any(all(prompts.one_of(word) & said for word in name) for name in names)

        if not prompts.main_words(words) or said & _NEVER_PLAIN or called(_ARMOUR) or _OWNED.search(words) or others:
            return
        gear = called(_GEAR)
        if own and move["for"] != "take":  # who takes it now did not have it
            if not gear and not isinstance(move.get("to"), int) and not move.get("bought"):  # nobody gets a cloak that isn't on the list
                move.update(move="look", what=None)
        elif (how == "always" or how == "usual" and not move.get("bought") and not gear) and not self.elsewhere(words):
            if move["for"] in ("give", "take") and not gift:  # "I put a pebble in my pocket", but not a log on the fire
                kept = kept or "passed_on" in move
                move.update(move="take" if kept else "look", what=None, to=None, **({"adds": words, "count": 1} if kept else {}))
            elif move["for"] in ("give", "use", "break", "make"):
                move.update(move=move["for"], what=None, adds=words, count=1)

    def elsewhere(self, words: str) -> bool:
        """Whether something hidden or worth something, wherever it is, shares a word with this, or a secret says what this is.
        Coins are refused by their name, and "Gold pieces" keep no piece of bread out. Then there is no second one, and the player hears the same as for what doesn't exist."""
        any_word, what = prompts.one_of(prompts.itself(words)) - {"of", "the", "a", "an", "and"}, set().union(*prompts.main_words(words))
        return any(what & prompts.one_of(text) for text in self.scene.facts.values()) or any(
            any_word & prompts.one_of(held.name) and held.sort != "money" and (held.sort != world.PLAIN or self.sight.covered(held) or self.sight.shut_in(held)) for held in self.now.things)

    def nothing_of(self, move: dict) -> str:
        words = self.bare(move["words"]) or "such thing"
        # A detail may be hair, or a napkin: it isn't said to be missing, only that it changes nothing.
        return f"No {words} is at hand here, so nothing changes by that." if move.get("aside") else f"There is no {words} in sight, so nothing comes of that."

    def without_missing(self, found: list[dict], button: list[dict] | None) -> list[dict]:
        """What isn't there falls away, and the player and the story hear that. A deed after it may lean on it:
        then the player is asked with the ``button`` whether to do only the rest. Without one they were asked."""
        gone = [move for move in found if move["move"] == "missing"]
        rest = [move for move in found if move["move"] != "missing"]
        if not gone:
            return found
        deeds, matter = [move for move in rest if move["move"] not in moves.FREE], [move for move in gone if not move.get("aside")]
        # Nobody pays for what isn't there.
        bought = [move for move in gone if move.get("bought")]
        if not rest or bought or matter and not deeds and button is not None:
            raise self.not_there((bought or matter or gone)[0]["words"])
        self.notes += map(self.nothing_of, gone)
        if button is not None and matter and deeds and found.index(matter[0]) < found.index(deeds[-1]):
            raise Ask(self.choose(button).options, f"There is no {self.bare(matter[0]['words']) or 'such thing'} in sight. Shall {self.actor.name} do only the rest?")
        return rest

    def needs(self, move: dict, ask) -> None:
        kind, what = move["move"], move.get("what")
        if kind == "missing":
            if move["words"]:
                ask(q.ordinary(self.scene, self.actor.name, self.action, move["words"]), lambda said: said and self.comes_in(move, *said))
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
            ask(q.what_is_left(self.name(what) if self.now.find(what) or not move.get("words") else self.bare(move["words"])), lambda left: move.update(left or {}))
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
        if does == "hands it over":
            # Asked what is behind the door, a model hands over the key. So a second question looks at the words alone. Without an answer it goes on.
            sure = self.ask(q.asks_for(self.actor.name, other, self.name(thing), self.action), 100)
            try:
                if sure.wait(SMALL) is False:
                    return
            finally:
                sure.drop()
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
