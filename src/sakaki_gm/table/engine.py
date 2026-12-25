"""One turn at the table: referee, dice, story, notes, save.

The campaign changes only in the last step, in one transaction. The dice are
stored before the story starts, so a story that breaks off is told again with
the same dice.
"""

from __future__ import annotations

import json
import random
import threading
from dataclasses import dataclass

from sakaki_gm.gm import _resolve_location_object, _write_events
from sakaki_gm.table import prompts, rules, store
from sakaki_gm.table.teller import NoAnswer, Teller

MAX_ACTION = 1000
RECAP_AFTER_LINES = 30


class TurnRefused(ValueError):
    """The turn cannot start; the text can be shown to the player."""


class StoryWaiting(RuntimeError):
    """The dice are rolled and stored, but no model could tell the story."""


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
    id: int
    story: str
    dice: list[str]
    outcome: dict
    verdict: dict
    model: str
    machine: str


class TurnEngine:
    """Runs turns for one campaign file, one at a time.

    ``emit(kind, data)`` receives what the pages show: ``dice`` (public lines),
    ``story`` (a piece of text), ``withdrawn`` (drop the partial story),
    ``told`` (the final text) and ``undone``. ``gm`` carries what only the GM
    page may show.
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
        self._busy = threading.Lock()

    # -- a turn --

    def pending(self) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM table_turns WHERE status='pending' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def take_turn(self, actor_id: int, controls, action: str) -> Turn:
        """Play one action. ``controls`` holds the ids this player may act for."""
        action = " ".join(str(action or "").split())
        if not action:
            raise TurnRefused("Say what your character does.")
        if len(action) > MAX_ACTION:
            raise TurnRefused(f"Please keep it under {MAX_ACTION} characters.")
        with self._one_at_a_time():
            if self.pending():
                raise TurnRefused("The last turn still waits for its story.")
            scene = store.load_scene(self.db)
            actor = scene.by_id(actor_id)
            mine = {p.name for p in scene.people if p.party and p.id in set(controls)}
            if actor is None or actor.name not in mine:
                raise TurnRefused("That is not your character.")
            if actor.down:
                raise TurnRefused(f"{actor.name} is down and cannot act.")
            answer = self.teller.ask_json(
                prompts.referee_messages(scene, actor, mine, action),
                prompts.referee_schema(scene, mine),
                lambda raw: prompts.read_verdict(raw, scene, actor, mine),
            )
            verdict = answer.value
            outcome = rules.resolve(scene, actor, verdict, self.rng)
            turn_id = self._store_pending(actor_id, action, verdict, outcome)
            return self._finish(turn_id)

    def resume(self) -> Turn:
        """Tell the story of a stored turn, with the dice it already has."""
        with self._one_at_a_time():
            row = self.pending()
            if row is None:
                raise TurnRefused("No turn is waiting.")
            return self._finish(row["id"])

    def drop_pending(self) -> None:
        """Forget a turn whose story was never told. Nothing else changed."""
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

    def _store_pending(self, actor_id, action, verdict, outcome) -> int:
        self.db.commit()
        row = self.db.execute("SELECT seq FROM sqlite_sequence WHERE name='table_turns'").fetchone()
        turn_id = (row["seq"] if row else 0) + 1
        self.snapshots.take(turn_id)
        with self.db:
            self.db.execute(
                "INSERT INTO table_turns (id, actor_id, action, status, verdict, outcome) "
                "VALUES (?, ?, ?, 'pending', ?, ?)",
                (turn_id, actor_id, action, json.dumps(verdict, ensure_ascii=False),
                 json.dumps(outcome, ensure_ascii=False)),
            )
        return turn_id

    def _finish(self, turn_id: int) -> Turn:
        row = self.db.execute("SELECT * FROM table_turns WHERE id=?", (turn_id,)).fetchone()
        verdict, outcome = json.loads(row["verdict"]), json.loads(row["outcome"])
        scene = store.load_scene(self.db)
        actor = scene.by_id(row["actor_id"])
        if actor is None:
            raise TurnRefused("The acting character no longer exists.")
        dice = [rules.dice_line(roll) for roll in outcome["rolls"]]
        self.emit("dice", dice)
        self.emit("gm", {"turn": turn_id, "verdict": verdict, "outcome": outcome})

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
        story = told.value
        self.emit("told", story)
        notes = self._take_notes(scene, outcome, story)
        self._save(row, scene, actor, outcome, dice, story, notes, told)
        self.snapshots.mark_done(turn_id)
        return Turn(turn_id, story, dice, outcome, verdict, told.model, told.machine)

    def _take_notes(self, scene, outcome, story: str) -> dict:
        """Suggestions only. The turn is saved without them when they fail."""
        names = outcome["appears"] + [
            p.name for p in scene.visible if not p.party and not outcome["move_to"]
        ]
        try:
            return self.teller.ask_json(
                prompts.notes_messages(story), prompts.notes_schema(names),
                lambda raw: prompts.read_notes(raw, names), max_tokens=200,
            ).value
        except NoAnswer:
            return {"event": "", "left": []}

    def _save(self, row, scene, actor, outcome, dice, story, notes, told) -> None:
        db = self.db
        with db:
            for speaker, message in [
                (actor.name, row["action"]), *(("Dice", line) for line in dice), ("GM", story),
            ]:
                db.execute(
                    "INSERT INTO log (timestamp, speaker, message, visibility) "
                    "VALUES (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), ?, ?, 'table')",
                    (speaker, message),
                )
            for person_id, amount in outcome["damage"].items():
                self._hurt(int(person_id), amount)
            if outcome["move_to"]:
                db.execute(
                    "INSERT OR REPLACE INTO world (key, value) VALUES ('location', ?)",
                    (outcome["move_to"],),
                )
                # Whoever does not travel with the party stays behind.
                db.execute("DELETE FROM table_scene")
            for name in outcome["appears"]:
                db.execute(
                    "INSERT OR REPLACE INTO table_scene (character_id, visible) VALUES (?, 1)",
                    (scene.by_name(name).id,),
                )
            for roll in outcome["rolls"]:
                if roll["kind"] == "attack" and not roll["reaction"]:
                    db.execute(
                        "UPDATE table_scene SET attacked=1 WHERE character_id=?",
                        (scene.by_name(roll["target"]).id,),
                    )
            for name in notes["left"]:
                db.execute(
                    "DELETE FROM table_scene WHERE character_id=?", (scene.by_name(name).id,)
                )
            for fact in outcome["facts"]:
                db.execute(
                    "UPDATE table_facts SET revealed_turn=? WHERE id=?",
                    (row["id"], int(fact.removeprefix("F"))),
                )
            if notes["event"]:
                _write_events(db, notes["event"])
            db.execute(
                "UPDATE table_turns SET status='done', story=?, model=?, machine=? WHERE id=?",
                (story, told.model, told.machine, row["id"]),
            )

    def _hurt(self, person_id: int, amount: int) -> None:
        """Subtract from what is there now; the GM may have changed it meanwhile."""
        row = self.db.execute("SELECT data FROM characters WHERE id=?", (person_id,)).fetchone()
        data = json.loads(row["data"]) if row else {}
        key = "hp_current" if "hp_current" in data else "hp"
        try:
            data[key] = max(0, int(data[key]) - amount)
        except (KeyError, TypeError, ValueError):
            return
        self.db.execute(
            "UPDATE characters SET data=? WHERE id=?",
            (json.dumps(data, ensure_ascii=False), person_id),
        )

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
        """Fold older public lines into the recap. Safe to skip or repeat."""
        if self.recapper is None:
            return False
        with self._one_at_a_time():
            row = self.db.execute("SELECT * FROM table_recap WHERE id=1").fetchone()
            text, through = (row["text"], row["through_log_id"]) if row else ("", 0)
            lines = store.public_lines(self.db, after=through)
            if not lines or (len(lines) < RECAP_AFTER_LINES and not force):
                return False
            try:
                told = self.recapper.tell(
                    prompts.recap_messages(text, lines), max_tokens=400, temperature=0.2
                )
            except NoAnswer:
                return False
            with self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO table_recap (id, text, through_log_id) "
                    "VALUES (1, ?, ?)",
                    (told.value, lines[-1]["id"]),
                )
            return True
