"""One turn at the table: referee, dice, story, notes, save.

The campaign changes only in the last step, in one transaction. The dice are
stored before the story starts, so a story that breaks off is told again with
the same dice.
"""

from __future__ import annotations

import copy
import json
import random
import sqlite3
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, replace

from sakaki_gm.character_db import delete_character, update_character
from sakaki_gm.gm import _write_events
from sakaki_gm.table import combat, companions, deciding, examples, judge, moves, plans, prompts, rules, search, spells, store, world
from sakaki_gm.table.rules import TurnRefused
from sakaki_gm.table.teller import Answer, NoAnswer, Question, Teller, _clean

MAX_ACTION = 1000
RECAP_AFTER_LINES = 30
# How long the judge may take when the referee has answered, one more quick question, and the
# referee to think it over: with 15 seconds, most of the thinking was in vain.
JUDGE_SECONDS = 8
AFAR_SECONDS = 4  # for the short question before all others
AGAIN_SECONDS = 15
THINK_SECONDS = 20
NOTES_SECONDS = 10  # the players wait for this, and a turn does without
# How long a told story waits for its check before it is saved, and the check in all.
CHECK_SECONDS, LATE_SECONDS = 10, 60
# The role of somebody whose arrival is being told. It counts for nothing.
ARRIVING = "arriving"
MISTAKE = "The table made a mistake. Nothing has changed; please try again or say it differently."


class StoryWaiting(RuntimeError):
    """The dice are rolled and stored, but no model could tell the story.

    The text names models and server errors. Like that of ``NoAnswer``, it is for
    the GM page; players only need to know that the table waits.
    """


class Outdated(RuntimeError):
    """The list changed between the story and the saving, so the story is no longer true."""


class ChangedSinceTurn(RuntimeError):
    """Undo would also lose edits made after the turn."""

    def __init__(self, tables: list[str] | None):
        self.tables = tables
        super().__init__(
            "The campaign was edited after this turn: "
            + (", ".join(tables) if tables else "it is not known what changed")
        )


@dataclass
class Turn:
    """A played turn. ``outcome`` and ``verdict`` hold secrets: for the GM only.

    ``outcome`` calls people what the players call them. ``verdict`` keeps the
    referee's own names, so "Goblin 2" there can be "Goblin" in the outcome.
    """

    id: int
    story: str
    dice: list[str]
    outcome: dict
    verdict: dict
    model: str
    machine: str


def _still_there(now: world.List, people: list, item: dict) -> bool:
    """Whether a thing can still change hands, or the Game Master took it or its holder away."""
    if item["change"] == "gets":
        near = {held.thing for held in now.lying(now.place)} | {
            held["id"] for p in people if p.visible and not p.party for held in p.items}
        return item["holder"] in now.people and (not item["id"] or item["id"] in near)
    return item["holder"] in now.people and now.has(item["holder"], item["id"])


def turn_changes(now: world.List, people: list, outcome: dict, tally: rules.Tally, left=()) -> list[dict]:
    """What a settled turn changes on the list, in order, written down before anything is changed."""
    changes, by_id, place = [], {p.id: p for p in people}, now.place
    left = {*left, *outcome.get("leaves", ())}
    change = outcome.get("party_change") or {}
    joins = change.get("id") if change.get("change") == "joins" else None
    for person_id, person in by_id.items():
        if (person_id in tally.touched or person_id == joins) and tally.hp[person_id] != person.hp:
            changes.append({"do": "hp", "who": person_id, "hp": tally.hp[person_id], "most": tally.hp_max(person)})
    # What the moves did, in their order. The others act after that.
    if deeds := outcome.get("deeds"):
        changes, now = changes + deeds, world.expected(now, deeds)
    changes += [{"do": "spend", "who": who, "thing": thing, "amount": 1} for who, thing in tally.used
                if now.has(who, thing)]
    if (item := outcome.get("item")) and _still_there(now, people, item):
        who = item["holder"]
        if item["change"] != "gets":
            to = {"person": item["to_id"]} if item.get("to_id") in by_id else {"place": place}
            changes.append({"do": "hand", "who": who, "thing": item["id"], "to": to, "amount": item.get("amount", 1)})
        # A thing that lies here is this thing, and not a second one.
        elif there := next((h for h in now.lying(place) if h.thing == item["id"]
                            or not item["id"] and h.name.casefold() == item["name"].casefold()), None):
            changes.append({"do": "pick up", "who": who, "place": place, "thing": there.thing})
        elif item["id"]:
            holder = next(p.id for p in people if any(held["id"] == item["id"] for held in p.items))
            changes.append({"do": "hand", "who": holder, "thing": item["id"], "to": {"person": who}, "amount": 1})
        else:
            changes.append({"do": "get", "who": who, "name": item["name"]})
    person = by_id.get(change.get("id"))
    # Before they travel: whoever joins comes along, and whoever leaves stays here.
    if person and joins and not person.party and not tally.down(person):
        changes.append({"do": "join", "who": person.id})
    elif person and change.get("change") == "leaves" and person.companion:
        changes.append({"do": "leave", "who": person.id})
    appears = [outcome["ids"][name] for name in outcome["appears"]]
    others = [p for p in people if not p.party and p.id != joins]
    if outcome["move_to"]:
        place = outcome["move_to"]
        changes.append({"do": "go", "place": place, "along": [
            p.id for p in others if p.visible and tally.state[p.id].get("along")
            and (tally.down(p) or tally.surrendered(p))]})
        changes += [
            {"do": "put", "who": p.id, "place": place, "hidden": True, "away": False} for p in others
            if (p.lurks or p.here and not p.visible) and p.id not in appears and store.same_area(place, p.place)]
    changes += [{"do": "put", "who": p.id, "place": place, "hidden": False, "away": False}
                for p in others if p.id in appears]
    changes += [{"do": "put", "who": p.id, "place": place, "hidden": False, "away": True}
                for p in others if p.id in left]
    return changes


def _strikes(verdict: dict, scene) -> bool:
    spell = verdict["spell"]
    return bool(spell and spell["targets"] and spells.harms(spell["name"])) or any(
        rules.hostile_act(check["kind"], check["inflicts"], scene.by_name(check["target"]))
        for check in verdict["checks"]
    )


class TurnEngine:
    """Runs turns for one campaign file, one at a time.

    ``emit(kind, data)`` receives what the pages show: ``dice`` (public lines),
    ``story`` (a piece of text), ``withdrawn`` (drop the partial story),
    ``told`` (the final text), ``broken`` (why ``world.check`` stopped a turn, for the GM), ``corrected`` (that text with a slip put right, perhaps after
    the turn) and ``undone``. ``gm`` carries what only the GM
    page may show. ``dice``, ``told`` and ``gm`` name their turn, because a
    resumed turn sends them again.

    One thread owns the engine and its connection. Other writes, such as the GM
    page's, go through the same thread.
    """

    def __init__(self, db, db_path, teller: Teller, *, recapper: Teller | None = None,
                 emit=lambda _kind, _data: None, rng: random.Random | None = None):
        store.ensure_tables(db)
        self.db = db
        self.teller = teller
        self.recapper = recapper
        # Whether a second model reads along: the action beside the referee, and the story.
        self.asks_twice = hasattr(teller, "aside")
        # ``later(work)`` runs work() on the engine's thread after the turn. Set by the table.
        self.later = None
        # Whether the judges pick moves over the list, or the referee of before decides.
        self.by_list = False
        # The buttons that wait for a player: who, the action, what each of them does, which hero does it, the action without claims,
        # what the story has to hear, and whether they teach what was meant.
        self._choices: dict[int, tuple[str, list, int, str | None, list[str], bool]] = {}
        self._check: Question | None = None
        self.emit = emit
        self.rng = rng or random.SystemRandom()
        self.snapshots = store.Snapshots(db, db_path)
        # The ids of all characters with a seat, set by the table before each turn.
        self.played: set[int] | None = None
        self._busy = threading.Lock()

    # -- a turn --

    def pending(self) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM table_turns WHERE status='pending' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def take_turn(self, actor_id: int, controls, action: str, choice: int | None = None) -> Turn:
        """Play one action. ``controls`` holds the ids this player may act for, and ``choice`` is the
        button they took when the judges disagreed about this same action."""
        # Square brackets are for what code says about a story.
        action = " ".join(_clean(str(action or "")).split()).replace("[", "(").replace("]", ")")
        if not action:
            raise TurnRefused("Say what your character does.")
        if len(action) > MAX_ACTION:
            raise TurnRefused(f"Please keep it under {MAX_ACTION} characters.")
        if prompts.too_many(action):
            raise TurnRefused("That is a lot at once. Tell the first part now and the rest on your next turn.")
        with self._one_at_a_time():
            if self.pending():
                raise TurnRefused("The last turn still waits for its story.")
            scene = store.load_scene(self.db, self.played)
            actor = scene.by_id(actor_id)
            mine = {p.name for p in scene.people if p.party and p.id in set(controls)}
            if actor is None or actor.name not in mine:
                raise TurnRefused("That is not your character.")
            for name in mine:
                scene.by_name(name).player = True  # whatever their role says
            if actor.dead:
                raise TurnRefused(f"{actor.name} is dead.")
            if scene.fight:
                now = combat.current(scene)
                if now not in (None, actor):
                    raise TurnRefused(f"It is {now.name}'s turn. {actor.name} has to wait.")
            if rules.Tally(scene.people).helpless(actor):
                # Nothing to judge: only the next death save counts, or time.
                verdict = prompts.no_verdict(f"{actor.name} cannot act.")
                outcome = (
                    combat.pass_turn(scene, self.rng, actor, companions.plan(scene, self.teller))
                    if scene.fight
                    else rules.lie_still(scene, actor, self.rng)
                )
            elif self.by_list:
                actor, verdict = self._by_list(scene, actor, set(controls), action, choice)
                actor_id = actor.id
                outcome = moves.play(self.db, scene, actor, verdict["moves"], self.rng, combat.carry_on,
                                     companions.plan(scene, self.teller))
                outcome["does"], outcome["notes"] = verdict["does"], [*verdict["notes"], *outcome.get("notes", ())]
            else:
                verdict = prompts.uses_what_is_gone(scene, actor, mine, action, store.given_away(self.db, actor.id))
                if not verdict:
                    search.remember(self.db, scene, action, getattr(self.teller, "meaning", None))
                    verdict = self._verdict(scene, actor, mine, action)
                if not verdict["possible"]:
                    raise rules.refusal(verdict, actor.name)
                if scene.fight or _strikes(verdict, scene):
                    # Enemies have turns of their own in a fight.
                    verdict["reaction"] = None
                rest = self.rng, combat.carry_on, companions.plan(scene, self.teller)
                outcome = (moves.play(self.db, scene, actor, verdict["moves"], *rest) if verdict.get("moves")
                           else rules.resolve(scene, actor, verdict, *rest))
            turn_id = self._store_pending(actor_id, action, verdict, outcome)
            return self._finish(turn_id)

    def _by_list(self, scene, actor, controls: set[int], action: str, choice: int | None) -> tuple:
        """Who acts and their moves, from the reading and the second judge or from the button that the player took."""
        similar = getattr(self.teller, "meaning", None)
        examples.ask(similar, action)
        search.remember(self.db, scene, action, similar)
        decider = deciding.Decider(self.db, scene, actor, action, self.teller, self.asks_twice, controls)
        waiting, taught = self._choices.pop(actor.id, None), ""
        if choice is not None:
            said, options, hero, does, notes, unclear = waiting or ("", [], 0, None, [], False)
            who = scene.by_id(hero)
            if said != action or not 0 <= choice < len(options) or who is None or hero not in {actor.id, *controls}:
                raise TurnRefused("Things have changed since. Please say it again.")
            found = options[choice][1]
            taught = options[choice][0] if unclear and len(options) > 1 else ""  # a single one was no choice
            if who is not actor:
                decider = deciding.Decider(self.db, scene, who, action, self.teller, self.asks_twice)
            decider.notes = [*notes]
            # The story follows the button, not the unclear text. For talk and tries it needs the words too.
            deed = any(move["move"] not in (*moves.FREE, "try") for move in found) or all(move["move"] == "look" for move in found)
            decider.does = f"{options[choice][0]}." if deed else does
            if deed and any(move["move"] in ("say", "try") for move in found):
                decider.does += f" In the player's words: {action if does is None else does}"
        try:
            if choice is None:
                found = decider.decide()
            done = decider.finish(found, choice is not None)
        except deciding.Ask as ask:
            self._choices[actor.id] = action, ask.options, decider.actor.id, decider.does, decider.notes, str(ask) != deciding.TOGETHER
            raise
        return decider.actor, {**prompts.no_verdict(""), "moves": done, "does": decider.does, "notes": decider.notes, "taught": taught}

    def _as_if_here(self, actor, who, action: str) -> bool:
        """Whether the action talks to somebody who is at another place. A short question, asked
        first: the answer spares the referee the turn. Without one, the action is played."""
        messages, schema, read = judge.afar_question(actor, who, action)
        question = Question(self.teller, lambda line: line.ask_json(
            messages, schema, read, max_tokens=100, attempts=1, deadline=AFAR_SECONDS).value)
        try:
            return bool(question.wait(AFAR_SECONDS))
        finally:
            question.drop()

    def _verdict(self, scene, actor, mine: set[str], action: str) -> dict:
        """What the referee makes of an action. A judge reads it at the same time, and when
        the two disagree, the referee thinks it over. Without the judge its answer stands."""
        if self.asks_twice and (who := prompts.addressed_from_afar(scene, action)) and self._as_if_here(actor, who, action):
            return {**prompts.no_verdict(""), "possible": False, "reason": rules.NOT_HERE, "who": who.known_as}
        asked = judge.judge_messages(scene, actor, action), judge.judge_schema(scene, action)
        beside = self.asks_twice and Question(self.teller, lambda line: line.ask_json(
            *asked, lambda raw: judge.read_view(raw, scene, actor, mine, action),
            max_tokens=1100, attempts=1, deadline=AGAIN_SECONDS).value)
        messages = plans.for_referee(
            self.db, scene, prompts.referee_messages(scene, actor, mine, action))
        schema = prompts.referee_schema(scene, mine, action)
        answers = []

        def read(raw):
            answers.append(raw)
            again = len(answers) > 1  # then the judge can help, for example when no blow is meant
            return prompts.read_verdict(raw, scene, actor, mine, action, again=again,
                                        view=beside.wait(0) if beside and again else None)

        def judged(raw, view):
            return prompts.read_verdict(raw, scene, actor, mine, action, again=True, view=view)

        try:
            verdict = self.teller.ask_json(messages, schema, read).value
            view = beside.wait(JUDGE_SECONDS) if beside else None
        except NoAnswer:
            # Often it saw a blow and could not say which. The judge may know whether one is meant.
            view = beside.wait(0) if beside and answers else None
            if view is None:
                raise
            try:
                return judged(answers[-1], view)
            except prompts.InvalidAnswer:
                pass
            raise
        finally:
            if beside:
                beside.drop()
        if view is None:
            return verdict
        if view["does"] and verdict["reason"] in rules.REFUSALS:
            # The judge took out what the referee refuses. What is left may be fine.
            rest = view["does"]
            with suppress(NoAnswer):
                return self.teller.ask_json(
                    plans.for_referee(self.db, scene, prompts.referee_messages(scene, actor, mine, rest)),
                    prompts.referee_schema(scene, mine, rest),
                    lambda new: prompts.read_verdict(new, scene, actor, mine, rest, again=True, view=view),
                    deadline=AGAIN_SECONDS).value
            return verdict
        raw = answers[-1]
        found = judge.doubts(scene, raw, verdict, view)
        if not found:
            try:
                return judged(raw, view) if verdict["possible"] else verdict
            except prompts.InvalidAnswer:
                return verdict  # fine by itself, and only not together with the judge's view

        try:
            return self.teller.ask_json(
                judge.again_messages(messages, actor.name, action, view, found), judge.again_schema(schema, scene, action),
                lambda new: judged(new, judge.read_view(new, scene, actor, mine, action)),
                think=True, deadline=THINK_SECONDS).value
        except NoAnswer:
            if verdict["reason"] in ("not their character", "declared result", "not possible here") and (
                    view["does"] is None and not view["strikes"]):
                # Nobody could think it over, and the judge finds nothing wrong: plain talk or trying.
                raw = {**raw, "possible": True, "reason": "none", "checks": [], "involves": ["talk"],
                       "spell": {}, "potion": {}, "item": {}, "party_change": {}, "reveals": [], "appears": [],
                       "reaction": {}}
            try:
                return judged(raw, view)
            except prompts.InvalidAnswer:
                return verdict

    def skip_turn(self) -> Turn:
        """The GM passes over whoever's turn it is, for example somebody who is away.
        For a companion, the game plays the turn instead."""
        with self._one_at_a_time():
            if self.pending():
                raise TurnRefused("The last turn still waits for its story.")
            scene = store.load_scene(self.db, self.played)
            if scene.fight is None:
                raise TurnRefused("There is no fight.")
            # Whom the pages show, even if a seat changed since the last turn.
            shown = combat.current(store.load_scene(self.db))
            person = scene.by_id(shown.id) if shown else next(p for p in scene.people if p.party)
            verdict = prompts.no_verdict(
                f"The game plays this turn of {person.name}." if person.companion
                else f"The Game Master passed over {person.name}.")
            outcome = combat.pass_turn(
                scene, self.rng, person, companions.plan(scene, self.teller, also=person))
            # When nothing happens before the next player, no model is needed.
            story = "" if outcome["rolls"] else f"{person.name} waits."
            return self._finish(self._store_pending(person.id, "", verdict, outcome, story))

    def arrive(self, entries: list[dict]) -> Turn:
        """New characters come into the story and meet the party, all in one turn.

        Each entry has a checked ``form``, its ``level`` and the ``key`` for the sheet.
        """
        with self._one_at_a_time():
            if self.pending():
                raise TurnRefused("The last turn still waits for its story.")
            if store.load_scene(self.db).fight:
                raise TurnRefused("Nobody new comes in during a fight.")
            return self._finish(self._store_arrival(entries))

    def store_again(self, row: dict) -> None:
        """An undone turn waits for its story once more, with the same dice."""
        outcome = json.loads(row["outcome"])
        if outcome.get("arrivals"):
            self._store_arrival(outcome["arrivals"])
        else:
            self._store_pending(
                row["actor_id"], row["action"], json.loads(row["verdict"]), outcome)

    def _store_arrival(self, entries: list[dict]) -> int:
        from sakaki_gm.table import making  # it needs the server, which needs this file

        outcome = rules.Run(store.load_scene(self.db), self.rng).outcome
        outcome["arrivals"] = []

        def create() -> int:
            for entry in entries:
                form = entry["form"]
                person_id = making.create(self.db, form, entry["level"], ARRIVING, entry["key"])
                outcome["ids"][form["name"]] = person_id
                outcome["arrivals"].append({
                    "id": person_id, "form": form, "level": entry["level"], "key": entry["key"]})
            return outcome["arrivals"][0]["id"]

        verdict = prompts.no_verdict("Somebody new comes into the story.")
        return self._store_pending(None, "", verdict, outcome, create=create)

    def end_fight(self) -> None:
        """The GM calls the fight off. Enemies stay where they are."""
        with self._one_at_a_time():
            if self.pending():
                raise TurnRefused("Finish or drop the waiting turn first.")
            with self.db:
                store.no_fight(self.db)
            self._choices.clear()

    def resume(self, *, plainly: bool = False) -> Turn:
        """Tell the story of a stored turn, with the dice it already has.

        ``plainly`` tells an arrival in one sentence, without a model.
        """
        with self._one_at_a_time():
            row = self.pending()
            if row is None:
                raise TurnRefused("No turn is waiting.")
            if plainly:
                arrivals = json.loads(row["outcome"]).get("arrivals")
                if not arrivals:
                    raise TurnRefused("Only somebody's arrival can be told without a model.")
                with self.db:
                    self.db.execute("UPDATE table_turns SET story=? WHERE id=? AND story=''",
                                    (prompts.plain_arrival(arrivals), row["id"]))
            return self._finish(row["id"])

    def drop_pending(self) -> None:
        """Forget a turn that was not saved. Nothing else changed."""
        with self._one_at_a_time():
            row = self.pending()
            if row is None:
                raise TurnRefused("No turn is waiting.")
            arrivals = json.loads(row["outcome"]).get("arrivals", [])
            if (arrivals and self.snapshots.exists(row["id"])
                    and not self.snapshots.edited_meanwhile(row["id"])):
                self.snapshots.restore(row["id"])
            else:
                for person in arrivals:
                    store.put_public_text(self.db, "character", person["id"], "")
                    delete_character(self.db, person["id"])
                with self.db:
                    self.db.execute("DELETE FROM table_turns WHERE id=?", (row["id"],))
                self.snapshots.drop(row["id"])
            self.emit("withdrawn", None)

    def _one_at_a_time(self):
        if not self._busy.acquire(blocking=False):
            raise TurnRefused("Another turn is being played.")
        lock = self._busy

        class _Release:
            def __enter__(self):
                return None

            def __exit__(self, *_exc):
                lock.release()

        return _Release()

    def _store_pending(self, actor_id, action, verdict, outcome, story="", create=None) -> int:
        """``create`` makes the people of the turn after the copy and gives the actor's id."""
        story = story or prompts.only_words(action, outcome)
        self.drop_check()  # not before: a refused action leaves the last story as it is
        self._choices.clear()  # the world is another one now
        self.db.commit()
        row = self.db.execute("SELECT seq FROM sqlite_sequence WHERE name='table_turns'").fetchone()
        turn_id = (row["seq"] if row else 0) + 1
        if not create:
            self._try(outcome)
        self.snapshots.take(turn_id)
        with self.db:
            if create:
                actor_id = create()
                self.snapshots.begin(turn_id)
            self.db.execute(
                "INSERT INTO table_turns (id, actor_id, action, status, verdict, outcome, story) "
                "VALUES (?, ?, ?, 'pending', ?, ?, ?)",
                (turn_id, actor_id, action, json.dumps(verdict, ensure_ascii=False),
                 json.dumps(outcome, ensure_ascii=False), story),
            )
        return turn_id

    def _finish(self, turn_id: int) -> Turn:
        row = self.db.execute("SELECT * FROM table_turns WHERE id=?", (turn_id,)).fetchone()
        verdict, outcome = json.loads(row["verdict"]), json.loads(row["outcome"])
        scene = store.load_scene(self.db, self.played)
        scene.use_names(outcome["ids"])
        actor = scene.by_id(row["actor_id"])
        if actor is None:
            raise TurnRefused("The acting character no longer exists. Drop this turn.")
        search.remember(self.db, scene, row["action"], getattr(self.teller, "meaning", None))
        dice = [rules.dice_line(roll) for roll in outcome["rolls"]]
        self.emit("dice", {"turn": turn_id, "lines": dice})
        self.emit("gm", {"turn": turn_id, "verdict": verdict, "outcome": outcome})

        # A refused action from before an update has no story, only its reason.
        if known := row["story"] or outcome.get("refusal"):
            told = Answer(known, row["model"], row["machine"])
        else:
            told = self._tell(row, scene, actor, outcome)
        story = told.value
        self.emit("told", {"turn": turn_id, "text": story})
        notes, checking = {"event": "", "left": []}, None
        if told.model:  # nothing worth a note is in a sentence that code wrote
            story, checking = self._checked(row, scene, actor, outcome, story)
            notes = self._take_notes(scene, actor, outcome, story, sure=not checking)
        try:
            self._save(row, scene, actor, outcome, dice, story, notes, told)
        except BaseException as exc:
            if checking:
                checking.drop()
            if isinstance(exc, (Outdated, world.Broken)):
                self._take_story_back(turn_id, exc)
            raise
        if checking and self.later:
            self._check = checking
            checking.later(lambda new: self.later(lambda: self._check_is_over(checking, turn_id, story, new)))
        elif checking:
            checking.drop()
        return Turn(turn_id, story, dice, outcome, verdict, told.model, told.machine)

    def _tell(self, row, scene, actor, outcome) -> Answer:
        """Tell the story and keep it, so that nobody hears two versions of it."""
        # The GM may have changed something while the turn was waiting. The story is told of
        # what is true now, and it is saved only while that is still so.
        tally = rules.replay(scene, outcome)
        if not outcome.get("arrivals"):
            now = world.look(self.db, scene.people)
            if outcome.get("item") and not _still_there(now, scene.people, outcome["item"]):
                outcome["item"] = None
            if "deeds" in outcome:
                outcome["deeds"] = moves.still(self.db, outcome["deeds"])
                outcome["told"] = moves.told(scene, outcome)
            outcome["changes"] = turn_changes(now, scene.people, outcome, tally)
        place = scene.place
        if outcome["move_to"]:
            place = store.find_place(self.db, outcome["move_to"])
            if place is not None:
                place["public"] = store.public_text(self.db, "place", place["object_id"])
                place["things"] = world.things_at(self.db, place["object_id"])
        facts = [scene.facts[fact] for fact in outcome["facts"] if fact in scene.facts]
        newcomers = [scene.by_id(person["id"]) for person in outcome.get("arrivals", [])]

        def tell(scene) -> Answer:
            return self.teller.tell(
                prompts.arrival_messages(scene, newcomers, outcome) if newcomers
                else plans.for_storyteller(self.db, scene, outcome, prompts.story_messages(
                    scene, actor, row["action"], outcome, facts, place)),
                lambda text: self.emit("story", text),
                lambda: self.emit("withdrawn", None),
            )

        try:
            told = tell(scene)
        except NoAnswer as exc:
            raise StoryWaiting(str(exc)) from exc
        earlier = [line["message"] for line in scene.lines if line["speaker"] == "GM"] + [
            event["told"] for event in scene.looked_up.get("players", {}).get("earlier", ())]
        if copied := prompts.repeated(told.value, earlier):
            # Small models sometimes tell an old story again. Without it in sight they can't.
            self.emit("withdrawn", None)
            try:
                told = tell(replace(scene, looked_up={}, lines=[
                    {**line, "message": "(something else)"} if line["message"] in copied else line for line in scene.lines]))
            except NoAnswer:
                self.emit("story", told.value)
        told.value = prompts.without_empty_end(told.value)
        if first := prompts.own_result(told.value, actor, outcome):
            told.value = f"{first} {told.value}"  # the pages take the whole text once it is told
        if missing := prompts.amend(told.value, scene, outcome):
            self.emit("story", missing)
            told.value += missing
        try:
            with self.db:
                self.db.execute(
                    "UPDATE table_turns SET outcome=?, story=?, model=?, machine=? WHERE id=?",
                    (json.dumps(outcome, ensure_ascii=False), told.value, told.model,
                     told.machine, row["id"]),
                )
        except sqlite3.OperationalError as exc:
            # Another program holds the file. This story is lost, so take it back.
            self.emit("withdrawn", None)
            raise StoryWaiting(f"The campaign file is busy: {exc}") from exc
        return told

    def _checked(self, row, scene, actor, outcome, story: str) -> tuple[str, Question | None]:
        """The story after somebody else read it, and the check itself when that is late.

        The pages show the story already, so only the few wrong sentences change. Once."""
        if not self.asks_twice:
            return story, None
        action = row["action"] if outcome.get("does") is None else outcome["does"]
        facts = [scene.facts[fact] for fact in outcome["facts"] if fact in scene.facts]
        true = judge.check_facts(
            scene, actor, action, outcome, facts, plans.for_checker(self.db, scene, outcome))
        # The storyteller read this, so nobody made it up.
        there = outcome["move_to"] and world.place_id(self.db, outcome["move_to"])
        taken = (outcome.get("item") or {}).get("id")
        things = prompts.around(world.things_at(self.db, there) if there else [] if outcome["move_to"] else [
            thing for thing in scene.things if thing["id"] != taken])
        if things:
            true.append(f"At this place there are also: {', '.join(things)}.")
        asked = judge.check_messages(scene, story, true)

        def read_along(line):
            until = time.monotonic() + LATE_SECONDS
            slips, goes = line.ask_json(
                asked, judge.check_schema(story),
                lambda raw: judge.slips(raw, story, scene, actor, action, outcome, true),
                max_tokens=900, attempts=1, deadline=LATE_SECONDS).value

            def corrected(raw):
                return judge.corrected(raw, slips, goes, story, scene, outcome, true)

            with suppress(NoAnswer):
                if slips and (left := until - time.monotonic()) > 1:
                    return line.ask_json(
                        judge.fix_messages(asked, story, slips), judge.fix_schema(slips), corrected,
                        max_tokens=500, attempts=1, deadline=left, think=True).value
            return corrected({})

        check = Question(self.teller, read_along)
        new = check.wait(CHECK_SECONDS)
        if new is None:
            return story, None if check.is_over else check
        if new == story:
            return story, None
        try:
            with self.db:
                self.db.execute("UPDATE table_turns SET story=? WHERE id=?", (new, row["id"]))
        except sqlite3.OperationalError:
            return story, None  # another program holds the file
        self._tell_correction(row["id"], story, new)
        return new, None

    def _tell_correction(self, turn_id: int, story: str, new: str, late: bool = False) -> None:
        old = judge.sentences(story)
        self.emit("corrected", {"turn": turn_id, "text": new, "late": late, "changed": [
            sentence.strip() for sentence in judge.sentences(new) if sentence not in old]})

    def _check_is_over(self, check: Question, turn_id: int, story: str, new: str | None) -> None:
        try:
            self.correct(turn_id, story, new)
        finally:
            if self._check is check:  # and not the one of a later turn
                self._check = None

    def correct(self, turn_id: int, story: str, new: str) -> None:
        """A check that came after its turn was saved. Too late when anything went on since."""
        row = self.db.execute("SELECT * FROM table_turns ORDER BY id DESC LIMIT 1").fetchone()
        if new in (None, story) or not row or (row["id"], row["status"], row["story"]) != (turn_id, "done", story):
            return
        edited = self.snapshots.changed_since(turn_id)
        with self.db:
            self.db.execute("UPDATE table_turns SET story=? WHERE id=?", (new, turn_id))
            line = self.db.execute("SELECT id FROM log WHERE message=? AND id=("
                                   "SELECT log_id FROM table_tellings WHERE turn_id=? ORDER BY rowid DESC LIMIT 1)",
                                   (story, turn_id)).fetchone()
            if line:
                self.db.execute("UPDATE log SET message=? WHERE id=?", (new, line["id"]))
                store.forget_chapters(self.db, line["id"])
            search.refresh(self.db)
        if edited is not None:  # this was the turn itself, and nobody's edit
            self.snapshots.mark_done(turn_id, edited, self.snapshots.fingerprint())
        self._tell_correction(turn_id, story, new, late=True)

    @property
    def is_checking(self) -> bool:
        """The last story may still be corrected. True until the correction is in the campaign."""
        return self._check is not None

    def forget_check(self) -> None:
        """A check that ended while nobody listened is no longer waited for."""
        if self._check and self._check.is_over:
            self._check = None

    def drop_check(self) -> None:
        """The story goes on, so nobody waits for the check of the last part any more."""
        if self._check:
            self._check.drop()
            self._check = None

    def _take_notes(self, scene, actor, outcome, story: str, sure: bool = True) -> dict:
        """Suggestions only. The turn is saved without them when they fail. Of a story that
        is not ``sure`` yet, only what code knows is noted.

        Blows, falls and deaths are noted by code: a model believes the story.
        """
        known = prompts.fight_event(outcome)
        change = outcome.get("party_change") or {}
        # Nobody leaves while somebody new comes in, or whoever meets the party where it arrives.
        names = [] if outcome.get("arrivals") or outcome["move_to"] else outcome["appears"] + [
            p.name for p in scene.visible if not p.party and p.id != change.get("id")
        ]
        if "deeds" in outcome:
            names = []  # who leaves is on the list already. The story never decides it
        # Whoever lies unconscious or is led by the party goes nowhere alone.
        tally = rules.replay(scene, outcome)
        lying = {p.name for p in scene.people if tally.down(p)} | set(outcome.get("along", ()))
        names = [name for name in names if name not in lying]
        if outcome.get("fight"):
            # Nobody slips out of a fight because a small model says so.
            fighting = {p.name for p in scene.people if p.id in outcome["fight"]["order"]}
            names = [name for name in names if name not in fighting]
        if not sure or known is not None and not names:
            # With one machine, another question would wait behind the check.
            return {"event": known or "", "left": []}
        try:
            notes = self.teller.ask_json(
                prompts.notes_messages(story, prompts.how_it_ends(scene, actor, outcome), names),
                prompts.notes_schema(names),
                lambda raw: prompts.read_notes(raw, names), max_tokens=400,
                attempts=1, deadline=NOTES_SECONDS,
            ).value
            # Small models let people go who only speak, so the story has to say it plainly.
            notes["left"] = [name for name in notes["left"] if prompts.goes_away(story, scene.by_name(name), scene)]
        except NoAnswer:
            notes = {"event": "", "left": []}
        if known is not None:
            notes["event"] = known
        elif prompts.told_dead(notes["event"], scene):
            notes["event"] = ""
        return notes

    def _save(self, row, scene, actor, outcome, dice, story, notes, told) -> None:
        db = self.db
        ids = outcome["ids"]
        db.commit()
        with db:
            # From here on nobody else writes, so every earlier edit is noticed.
            db.execute("BEGIN IMMEDIATE")
            edited = self.snapshots.edited_meanwhile(row["id"])
            for speaker, message in [
                *([(actor.name, row["action"])] if row["action"] else []), *(("Dice", line) for line in dice), ("GM", story),
            ]:
                line = db.execute(
                    "INSERT INTO log (timestamp, speaker, message, visibility) "
                    "VALUES (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), ?, ?, 'table')",
                    (speaker, message),
                )
            place = outcome["move_to"] or scene.location
            store.put_telling(db, row["id"], line.lastrowid, place)
            if store.load_scene(db).fight is None:
                store.no_fight(db)  # also when the GM ended it by hand
            tally = rules.replay(store.load_scene(db), outcome)
            self._change_world(outcome, tally, [
                (scene.by_id(ids.get(name)) or scene.by_name(name)).id for name in notes["left"]])
            for person in outcome.get("arrivals", []):
                self._welcome(person["id"])
            for name, person_id in ids.items():
                store.keep_label(db, person_id, name)
            for roll in outcome["rolls"]:
                target = scene.by_id(ids.get(roll["target"]))
                hostile = rules.hostile_act(roll["kind"], roll.get("inflicts", ""), target)
                if hostile and not roll["reaction"] and not (target and target.party):
                    store.put_attacked(db, ids[roll["target"]])
            for fact in outcome["facts"]:
                db.execute(
                    "UPDATE table_facts SET revealed_turn=? WHERE id=?",
                    (row["id"], int(fact.removeprefix("F"))),
                )
            if notes["event"]:
                _write_events(db, notes["event"])
            if "fight" in outcome:
                store.put_fight(db, outcome["fight"])
            if store.load_scene(db).fight is None:
                store.no_fight(db)
            db.execute(
                "UPDATE table_turns SET status='done', story=?, model=?, machine=? WHERE id=?",
                (story, told.model, told.machine, row["id"]),
            )
            if meant := json.loads(row["verdict"]).get("taught"):
                examples.teach(db, row["action"], meant)
            search.refresh(db)
            after = self.snapshots.fingerprint()
        self.snapshots.mark_done(row["id"], edited, after)

    def _take_story_back(self, turn_id: int, why: Exception) -> None:
        """Nothing was saved. The turn waits, to be told again with what is true now or dropped."""
        with self.db:
            self.db.execute("UPDATE table_turns SET story='' WHERE id=?", (turn_id,))
        self.emit("withdrawn", None)
        if isinstance(why, world.Broken):
            self.emit("broken", {"rules": why.rules})
        raise StoryWaiting(str(why)) from why

    def _change_world(self, outcome: dict, tally: rules.Tally, left=()) -> None:
        """Bring the list to where the turn leaves it, and see that nothing else happened to it.
        Part of a transaction, which a ``world.Broken`` has to take back."""
        db = self.db
        people = list(tally.people.values())
        before = world.look(db, people)
        if outcome.get("changes") not in (None, turn_changes(before, people, outcome, tally)):
            raise Outdated("The Game Master changed something that this story tells of.")
        changes = turn_changes(before, people, outcome, tally, left)
        for person_id in tally.touched:
            store.put_state(db, person_id, tally.state[person_id])
        for change in changes:
            if change["do"] == "hp":
                store.put_hit_points(db, change["who"], change["hp"], change["most"])
            elif change["do"] in ("join", "leave"):
                companions.settle(db, outcome["party_change"])
            elif change["do"] == "go":
                store.travel(db, change["place"], change["along"])
            elif world.change(db, change) != change.get("is") and "by" in change:
                raise Outdated("The Game Master changed something that this story tells of.")
        for person_id in dict.fromkeys([*left, *outcome.get("leaves", ())]):
            store.go_away(db, person_id)
        world.check(before, world.look(db, store.load_scene(db).people), changes)

    def _try(self, outcome: dict) -> None:
        """The turn on the list before its story is told, and all of it taken back again."""
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            scene = store.load_scene(self.db, self.played)
            self._change_world(outcome, rules.replay(scene, copy.deepcopy(outcome)))
        except world.Broken as exc:
            self.emit("broken", {"rules": exc.rules})
            raise TurnRefused(MISTAKE) from exc
        finally:
            self.db.rollback()

    def _welcome(self, person_id: int) -> None:
        """Whoever arrived belongs to the party from now on. Part of a transaction."""
        row = self.db.execute("SELECT * FROM characters WHERE id=?", (person_id,)).fetchone()
        update_character(self.db, person_id, row["name"], json.loads(row["data"]), "player",
                         commit=False)

    # -- afterwards --

    def undo(self, *, lose_edits: bool = False) -> int:
        """Put the campaign back to before the last turn."""
        with self._one_at_a_time():
            if self.pending():
                raise TurnRefused("Finish or drop the waiting turn first.")
            row = self.db.execute("SELECT MAX(id) AS id FROM table_turns").fetchone()
            turn_id = row["id"]
            if turn_id is None or not self.snapshots.exists(turn_id):
                raise TurnRefused("There is no turn to undo.")
            changed = self.snapshots.changed_since(turn_id)
            if changed != [] and not lose_edits:
                raise ChangedSinceTurn(changed)
            self.drop_check()
            self.snapshots.restore(turn_id)
            self._choices.clear()
            self.emit("undone", turn_id)
            return turn_id

    def renew_recap(self, *, force: bool = False) -> bool:
        """Sum up public lines as the next chapter of the recap, the oldest first. Safe to skip.

        Nothing calls this by itself. A long log takes several calls: repeat it
        while it returns True.
        """
        with self._one_at_a_time():
            work = self.recap_work(force=force)
        told = work and self.tell_recap(work)
        with self._one_at_a_time():
            return bool(told) and self.save_recap(work, told)

    def recap_work(self, *, force: bool = False) -> dict | None:
        """What the next chapter is made from, or None while there is too little."""
        if self.recapper is None:
            return None
        through = self._recap_through()
        lines = store.public_lines(self.db, after=through)
        if not lines or (len(lines) < RECAP_AFTER_LINES and not force):
            return None
        stories = [n for n, line in enumerate(lines) if line["speaker"] == "GM"]
        if not stories:
            return None
        # A long log from before becomes several chapters. Each ends with a story, or nothing could be told.
        stories = [n for n in stories if n < max(RECAP_AFTER_LINES, stories[0] + 1)]
        told = prompts.recap_batch([lines[n] for n in stories])
        batch = lines[:stories[len(told) - 1] + 1]
        for n, line in zip(stories, told):
            batch[n] = line
        heroes = [person.name for person in store.load_scene(self.db).people if person.party]
        return {"through": through, "heroes": heroes, "lines": batch, "source": lines[:len(batch)]}

    def _recap_through(self) -> int:
        return self.db.execute("SELECT MAX(through_log_id) FROM (SELECT through_log_id FROM table_recap "
                               "UNION ALL SELECT through_log_id FROM table_chapters)").fetchone()[0] or 0

    def tell_recap(self, work: dict) -> str | None:
        """Asks the model and touches nothing, so it may run on another thread."""
        try:
            return prompts.read_recap(self.recapper.tell(
                prompts.recap_messages(work["heroes"], work["lines"]),
                max_tokens=500, temperature=0.2,
            ).value, {*work["heroes"], *(line.get("actor") or line["speaker"] for line in work["lines"])})
        except NoAnswer:
            return None

    def save_recap(self, work: dict, text: str) -> bool:
        """False when the story it was made from changed in the meantime."""
        lines = work["source"]
        now = store.public_lines(self.db, after=work["through"])[:len(lines)]
        if self._recap_through() != work["through"] or now != lines:
            return False
        text = prompts.true_recap(text, store.load_scene(self.db))
        with self.db:
            self.db.execute("INSERT INTO table_chapters (through_log_id, text) VALUES (?, ?)", (lines[-1]["id"], text))
        return True
