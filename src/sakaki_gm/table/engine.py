"""One turn at the table: referee, dice, story, notes, save.

The campaign changes only in the last step, in one transaction. The dice are
stored before the story starts, so a story that breaks off is told again with
the same dice.
"""

from __future__ import annotations

import json
import random
import sqlite3
import threading
from dataclasses import dataclass

from sakaki_gm.gm import _resolve_location_object, _write_events
from sakaki_gm.table import combat, prompts, rules, spells, store
from sakaki_gm.table.rules import TurnRefused
from sakaki_gm.table.teller import Answer, NoAnswer, Teller, _clean

MAX_ACTION = 1000
RECAP_AFTER_LINES = 30


class StoryWaiting(RuntimeError):
    """The dice are rolled and stored, but no model could tell the story.

    The text names models and server errors. Like that of ``NoAnswer``, it is for
    the GM page; players only need to know that the table waits.
    """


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
    ``told`` (the final text) and ``undone``. ``gm`` carries what only the GM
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
        self.emit = emit
        self.rng = rng or random.SystemRandom()
        self.snapshots = store.Snapshots(db, db_path)
        # Characters somebody plays, whatever their role says: an ally may have a
        # player too. Filled from ``controls``; the table may also set it from its seats.
        self.played: set[int] = set()
        self._busy = threading.Lock()

    def _scene(self) -> store.Scene:
        """The scene, with everybody a player plays marked as such."""
        scene = store.load_scene(self.db)
        for person in scene.people:
            person.player |= person.party and person.id in self.played
        return scene

    # -- a turn --

    def pending(self) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM table_turns WHERE status='pending' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def take_turn(self, actor_id: int, controls, action: str) -> Turn:
        """Play one action. ``controls`` holds the ids this player may act for."""
        action = " ".join(_clean(str(action or "")).split())
        if not action:
            raise TurnRefused("Say what your character does.")
        if len(action) > MAX_ACTION:
            raise TurnRefused(f"Please keep it under {MAX_ACTION} characters.")
        with self._one_at_a_time():
            if self.pending():
                raise TurnRefused("The last turn still waits for its story.")
            scene = self._scene()
            actor = scene.by_id(actor_id)
            mine = {p.name for p in scene.people if p.party and p.id in set(controls)}
            if actor is None or actor.name not in mine:
                raise TurnRefused("That is not your character.")
            for name in mine:
                scene.by_name(name).player = True
                self.played.add(scene.by_name(name).id)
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
                    combat.pass_turn(scene, self.rng, actor) if scene.fight
                    else rules.lie_still(scene, actor, self.rng)
                )
            else:
                verdict = self.teller.ask_json(
                    prompts.referee_messages(scene, actor, mine, action),
                    prompts.referee_schema(scene, mine),
                    lambda raw: prompts.read_verdict(raw, scene, actor, mine, action),
                ).value
                if scene.fight or _strikes(verdict, scene):
                    # Enemies have turns of their own in a fight.
                    verdict["reaction"] = None
                outcome = rules.resolve(scene, actor, verdict, self.rng, combat.carry_on)
            turn_id = self._store_pending(actor_id, action, verdict, outcome)
            return self._finish(turn_id)

    def skip_turn(self) -> Turn:
        """The GM passes over whoever's turn it is, for example somebody who is away."""
        with self._one_at_a_time():
            if self.pending():
                raise TurnRefused("The last turn still waits for its story.")
            scene = self._scene()
            if scene.fight is None:
                raise TurnRefused("There is no fight.")
            person = combat.current(scene) or next(p for p in scene.people if p.party)
            verdict = prompts.no_verdict(f"The Game Master passed over {person.name}.")
            outcome = combat.pass_turn(scene, self.rng, person)
            # When nothing happens before the next player, no model is needed.
            story = "" if outcome["rolls"] else f"{person.name} waits."
            return self._finish(self._store_pending(person.id, "", verdict, outcome, story))

    def end_fight(self) -> None:
        """The GM calls the fight off. Enemies stay where they are."""
        with self._one_at_a_time():
            if self.pending():
                raise TurnRefused("Finish or drop the waiting turn first.")
            with self.db:
                store.no_fight(self.db)

    def resume(self) -> Turn:
        """Tell the story of a stored turn, with the dice it already has."""
        with self._one_at_a_time():
            row = self.pending()
            if row is None:
                raise TurnRefused("No turn is waiting.")
            return self._finish(row["id"])

    def drop_pending(self) -> None:
        """Forget a turn that was not saved. Nothing else changed."""
        with self._one_at_a_time():
            row = self.pending()
            if row is None:
                raise TurnRefused("No turn is waiting.")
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

    def _store_pending(self, actor_id, action, verdict, outcome, story="") -> int:
        self.db.commit()
        row = self.db.execute("SELECT seq FROM sqlite_sequence WHERE name='table_turns'").fetchone()
        turn_id = (row["seq"] if row else 0) + 1
        self.snapshots.take(turn_id)
        with self.db:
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
        scene = store.load_scene(self.db)
        scene.use_names(outcome["ids"])
        actor = scene.by_id(row["actor_id"])
        if actor is None:
            raise TurnRefused("The acting character no longer exists. Drop this turn.")
        dice = [rules.dice_line(roll) for roll in outcome["rolls"]]
        self.emit("dice", {"turn": turn_id, "lines": dice})
        self.emit("gm", {"turn": turn_id, "verdict": verdict, "outcome": outcome})

        if row["story"]:
            told = Answer(row["story"], row["model"], row["machine"])
        else:
            told = self._tell(row, scene, actor, outcome)
        story = told.value
        self.emit("told", {"turn": turn_id, "text": story})
        notes = self._take_notes(scene, outcome, story)
        self._save(row, scene, actor, outcome, dice, story, notes, told)
        return Turn(turn_id, story, dice, outcome, verdict, told.model, told.machine)

    def _tell(self, row, scene, actor, outcome) -> Answer:
        """Tell the story and keep it, so that nobody hears two versions of it."""
        # The GM may have changed hit points while the turn was waiting.
        rules.replay(scene, outcome)
        place = scene.place
        if outcome["move_to"]:
            place = _resolve_location_object(self.db, outcome["move_to"])
            if place is not None:
                place["public"] = store.public_text(self.db, "place", place["object_id"])
        facts = [scene.facts[fact] for fact in outcome["facts"] if fact in scene.facts]
        try:
            told = self.teller.tell(
                prompts.story_messages(scene, actor, row["action"], outcome, facts, place),
                lambda text: self.emit("story", text),
                lambda: self.emit("withdrawn", None),
            )
        except NoAnswer as exc:
            raise StoryWaiting(str(exc)) from exc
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

    def _take_notes(self, scene, outcome, story: str) -> dict:
        """Suggestions only. The turn is saved without them when they fail."""
        names = outcome["appears"] + [
            p.name for p in scene.visible if not p.party and not outcome["move_to"]
        ]
        if outcome.get("fight"):
            # Nobody slips out of a fight because a small model says so.
            fighting = {p.name for p in scene.people if p.id in outcome["fight"]["order"]}
            names = [name for name in names if name not in fighting]
        try:
            return self.teller.ask_json(
                prompts.notes_messages(story), prompts.notes_schema(names),
                lambda raw: prompts.read_notes(raw, names), max_tokens=200,
            ).value
        except NoAnswer:
            return {"event": "", "left": []}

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
                db.execute(
                    "INSERT INTO log (timestamp, speaker, message, visibility) "
                    "VALUES (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), ?, ?, 'table')",
                    (speaker, message),
                )
            if store.load_scene(db).fight is None:
                store.no_fight(db)  # also when the GM ended it by hand
            # Counted from what is there now; the GM may have changed it meanwhile.
            tally = rules.replay(store.load_scene(db), outcome)
            for person_id in tally.touched:
                person = tally.people[person_id]
                if tally.hp[person_id] != person.hp:
                    store.put_hit_points(db, person_id, tally.hp[person_id], tally.hp_max(person))
                store.put_state(db, person_id, tally.state[person_id])
            for person_id, item in tally.used:
                store.use_up(db, person_id, item)
            if outcome["move_to"]:
                db.execute(
                    "INSERT OR REPLACE INTO world (key, value) VALUES ('location', ?)",
                    (outcome["move_to"],),
                )
                # Whoever does not travel with the party stays behind.
                store.release_labels(db)
                store.stay_behind(db, scene.location)
                for person in store.load_scene(db).people:
                    if person.lurks and store.same_area(outcome["move_to"], person.place):
                        store.put_on_scene(db, person.id, False)
            for name in outcome["appears"]:
                store.put_on_scene(db, ids[name], True)
            for name, person_id in ids.items():
                store.keep_label(db, person_id, name)
            for roll in outcome["rolls"]:
                target = scene.by_id(ids.get(roll["target"]))
                hostile = rules.hostile_act(roll["kind"], roll.get("inflicts", ""), target)
                if hostile and not roll["reaction"]:
                    db.execute(
                        "UPDATE table_scene SET attacked=1 WHERE character_id=?",
                        (ids[roll["target"]],),
                    )
            for name in notes["left"]:
                person_id = ids.get(name) or scene.by_name(name).id
                db.execute("DELETE FROM table_scene WHERE character_id=?", (person_id,))
                db.execute("DELETE FROM table_homes WHERE character_id=?", (person_id,))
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
            after = self.snapshots.fingerprint()
        self.snapshots.mark_done(row["id"], edited, after)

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
            self.snapshots.restore(turn_id)
            self.emit("undone", turn_id)
            return turn_id

    def renew_recap(self, *, force: bool = False) -> bool:
        """Fold public lines into the recap, the oldest first. Safe to skip.

        Nothing calls this by itself. A long log takes several calls: repeat it
        while it returns True.
        """
        with self._one_at_a_time():
            work = self.recap_work(force=force)
        told = work and self.tell_recap(work)
        with self._one_at_a_time():
            return bool(told) and self.save_recap(work, told)

    def recap_work(self, *, force: bool = False) -> dict | None:
        """What the next recap is made from, or None while there is too little."""
        if self.recapper is None:
            return None
        text, through = self._recap()
        lines = store.public_lines(self.db, after=through)
        if not lines or (len(lines) < RECAP_AFTER_LINES and not force):
            return None
        batch = prompts.recap_batch(lines)
        return {"text": text, "through": through, "lines": batch, "source": lines[:len(batch)]}

    def _recap(self) -> tuple[str, int]:
        row = self.db.execute("SELECT * FROM table_recap WHERE id=1").fetchone()
        return (row["text"], row["through_log_id"]) if row else ("", 0)

    def tell_recap(self, work: dict) -> str | None:
        """Asks the model and touches nothing, so it may run on another thread."""
        try:
            return self.recapper.tell(
                prompts.recap_messages(work["text"], work["lines"]),
                max_tokens=400, temperature=0.2,
            ).value
        except NoAnswer:
            return None

    def save_recap(self, work: dict, text: str) -> bool:
        """False when the story it was made from changed in the meantime."""
        lines = work["source"]
        now = store.public_lines(self.db, after=work["through"])[:len(lines)]
        if self._recap() != (work["text"], work["through"]) or now != lines:
            return False
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO table_recap (id, text, through_log_id) VALUES (1, ?, ?)",
                (text, lines[-1]["id"]),
            )
        return True
