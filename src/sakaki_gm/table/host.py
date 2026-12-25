"""The running table: one thread for the campaign, and events for the pages."""

from __future__ import annotations

import json
import queue
import sqlite3
import sys
import threading
import time
import traceback
from collections import deque
from concurrent.futures import Future
from pathlib import Path

from sakaki_gm.db import get_db
from sakaki_gm.table import rules
from sakaki_gm.table.engine import StoryWaiting, TurnEngine, TurnRefused
from sakaki_gm.table.seats import Seats
from sakaki_gm.table.teller import NoAnswer

EVENTS_WAITING = 2000
# Only for a stream that was opened with the secrets.
SECRET_KINDS = frozenset({"gm", "trouble"})
# A story that broke off is often told a moment later, when the machine is free.
RETRY_AFTER = (5, 20, 60)
REQUESTS_KEPT = 200
LOOK_AGAIN = 5
READ_SECONDS = 10


class Busy(RuntimeError):
    """Not now. The text can be shown to whoever asked."""


class Stream:
    """One open page. ``None`` in the queue ends it."""

    def __init__(self, seat_id: int | None, secrets: bool = False):
        self.seat_id = seat_id
        self.secrets = secrets and seat_id is None
        self.queue: queue.Queue = queue.Queue(EVENTS_WAITING)
        self.closed = threading.Event()

    @property
    def is_gm(self) -> bool:
        return self.seat_id is None

    def put(self, event) -> None:
        try:
            self.queue.put_nowait(event)
        except queue.Full:
            self.close()  # the page connects again and loads the state

    def close(self) -> None:
        self.closed.set()


class Table:
    """See docs/table-parts.md, "Threads"."""

    def __init__(self, campaign, teller, *, recapper=None, rng=None, retry_after=RETRY_AFTER):
        self.campaign = Path(campaign).resolve()
        self.data_dir = self.campaign.parent / f"{self.campaign.stem}-table"
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._only_one = _hold(self.data_dir / "lock")
        self.seats = Seats(self.data_dir / "seats.json")
        self._teller, self._recapper, self._rng = teller, recapper, rng
        self._retry_after = retry_after
        self._work: queue.Queue = queue.Queue()
        self._lock = threading.RLock()
        self._streams: list[Stream] = []
        self._watchers: list = []
        self._at_stop: list = []
        self._seen: deque = deque(maxlen=REQUESTS_KEPT)
        self._number = 0
        self._phase = ""
        self._acting = ""
        self._paused = False
        self._waiting = False
        self._live: dict | None = None
        self._tries = 0
        self._timer: threading.Timer | None = None
        self._recap_runs = threading.Event()
        self.trouble = ""
        started: Future = Future()
        self._thread = threading.Thread(target=self._run, args=(started,), name="table", daemon=True)
        self._thread.start()
        try:
            started.result()
        except BaseException:
            self._only_one.close()
            raise

    # -- the campaign's thread --

    def _run(self, started: Future) -> None:
        try:
            db = get_db(self.campaign)
            engine = TurnEngine(
                db, self.campaign, self._teller, recapper=self._recapper,
                emit=self._from_engine, rng=self._rng,
            )
            self._look_for_waiting_turn(engine)
            if self._waiting:
                self._try_again_later()
        except BaseException as exc:  # noqa: BLE001 - handed to whoever starts the table
            started.set_exception(exc)
            return
        started.set_result(None)
        while (job := self._work.get()) is not None:
            work, result = job
            try:
                result.set_result(work(engine))
            except BaseException as exc:  # noqa: BLE001 - handed to the caller
                if db.in_transaction:
                    db.rollback()
                result.set_exception(exc)
        db.close()

    def call(self, work):
        """Run ``work(engine)`` on the campaign's thread and return its result."""
        if threading.current_thread() is self._thread:
            raise RuntimeError("This already runs on the campaign's thread; use its engine.")
        result: Future = Future()
        self._work.put((work, result))
        return result.result()

    def start(self, work) -> None:
        """The same without waiting. An error is only printed."""
        result: Future = Future()
        result.add_done_callback(_print_error)
        self._work.put((work, result))

    def read(self, work):
        """Run ``work(db)`` on a copy in memory, also while a turn is played.

        A copy, because even looking at an inventory may write to the campaign.
        """
        copy = sqlite3.connect(":memory:")
        copy.row_factory = sqlite3.Row
        until = time.monotonic() + READ_SECONDS

        def give_up(status, _remaining, _total):
            if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic() > until:
                raise sqlite3.OperationalError("database is locked")

        try:
            file = sqlite3.connect(self.campaign.as_uri() + "?mode=ro", uri=True, timeout=1)
            try:
                # Without this it would wait for a locked file forever.
                file.backup(copy, progress=give_up)
            finally:
                file.close()
            return work(copy)
        finally:
            copy.close()

    def at_stop(self, work) -> None:
        """Call ``work()`` once when the table stops. It must not use ``call``."""
        self._at_stop.append(work)

    def stop(self) -> None:
        works, self._at_stop = self._at_stop, []
        for work in works:
            try:
                work()
            except Exception:  # noqa: BLE001 - the others still have to end
                traceback.print_exc()
        with self._lock:
            if self._timer:
                self._timer.cancel()
            for stream in self._streams:
                stream.close()
        self._work.put(None)
        self._thread.join(timeout=10)
        self._only_one.close()

    # -- events --

    def publish(self, kind: str, data: dict | None = None, to="all") -> None:
        """Send an event. Whatever goes to "all" is public."""
        if kind in SECRET_KINDS and to != "gm":
            raise ValueError(f"{kind} is for the Game Master only.")
        with self._lock:
            self._number += 1
            event = (self._number, kind, json.dumps(data or {}, ensure_ascii=False))
            for stream in self._streams:
                if to == "all" or (to == "gm" and stream.is_gm) or (
                    to != "gm" and stream.seat_id is not None and stream.seat_id == to
                ):
                    if kind not in SECRET_KINDS or stream.secrets:
                        stream.put(event)
            watchers = list(self._watchers)
        for watcher in watchers:
            try:
                watcher(kind, data or {}, to)
            except Exception:  # noqa: BLE001 - one part must not stop the game
                traceback.print_exc()

    def watch(self, watcher) -> None:
        """Call ``watcher(kind, data, to)`` for every event. It must return at once."""
        self._watchers.append(watcher)

    def open_stream(self, seat_id: int | None, secrets: bool = False) -> Stream:
        stream = Stream(seat_id, secrets)
        with self._lock:
            mine = [s for s in self._streams if s.seat_id == seat_id]
            for old in mine[:-5]:
                old.close()
            self._streams.append(stream)
        if seat_id is not None and not mine:
            self._seat_changed()
        return stream

    def close_stream(self, stream: Stream) -> None:
        stream.close()
        with self._lock:
            if stream in self._streams:
                self._streams.remove(stream)
            gone = stream.seat_id is not None and stream.seat_id not in self.online
        if gone:
            self._seat_changed()

    def end_seat(self, seat_id: int) -> None:
        """Close a seat's pages at once."""
        with self._lock:
            for stream in self._streams:
                if stream.seat_id == seat_id:
                    stream.close()

    def _seat_changed(self) -> None:
        self.publish("seat", {}, to="gm")
        self.publish("changed", {})

    @property
    def online(self) -> set[int]:
        with self._lock:
            return {
                s.seat_id for s in self._streams if s.seat_id is not None and not s.closed.is_set()
            }

    # -- status --

    @property
    def status(self) -> str:
        with self._lock:
            if self._phase:
                return self._phase
            if self._paused:
                return "paused"
            return "waiting" if self._waiting else "ready"

    def now(self) -> dict:
        """What is going on, with the number of the last event it includes."""
        with self._lock:
            live = self._live
            return {
                "status": self.status, "paused": self._paused, "acting": self._acting,
                "seq": self._number,
                "live": {**live, "dice": list(live["dice"])} if live else None,
            }

    def _tell_status(self) -> None:
        with self._lock:
            self.publish("status", {"status": self.status, "acting": self._acting})

    def _enter(self, phase: str, acting: str | None = None) -> None:
        with self._lock:
            if self._phase == phase and acting is None:
                return
            self._phase = phase
            if acting is not None:
                self._acting = acting
            self._tell_status()

    def pause(self, paused: bool) -> None:
        with self._lock:
            self._paused = bool(paused)
            self._tell_status()
            if self._waiting and not paused and not self._phase:
                self._try_again_later()

    # -- turns --

    def act(self, seat, character: int, name: str, text: str, request: str) -> None:
        """Start a turn, or raise ``Busy``. A repeated request does nothing."""
        with self._lock:
            key = (seat.id, request)
            if request and key in self._seen:
                return
            if self.status != "ready":
                raise Busy({
                    "paused": "The table is paused.",
                    "waiting": "The last turn still waits for its story.",
                }.get(self.status, "Somebody else is acting right now."))
            self._seen.append(key)
            self._live = {"who": name, "text": text, "dice": [], "story": ""}
            self._enter("thinking", name)
            self.publish("action", {"who": name, "text": text})
        controls = set(seat.characters)
        self.start(lambda engine: self._play(
            engine, lambda: engine.take_turn(character, controls, text), seat.id))

    def play(self, turn) -> None:
        """Play a turn nobody typed: ``turn(engine)``. Returns at once; events follow."""
        self._claim(needs_waiting=False)
        with self._lock:
            self._live = {"who": "", "text": "", "dice": [], "story": ""}
        self.start(lambda engine: self._play(engine, lambda: turn(engine)))

    def finish(self) -> None:
        """Tell the waiting story again."""
        self._claim(needs_waiting=True)
        self.start(lambda engine: self._play(engine, engine.resume))

    def drop(self) -> None:
        self._claim(needs_waiting=True)
        self._change(lambda engine: engine.drop_pending())

    def undo(self, lose_edits: bool = False) -> None:
        self._claim(needs_waiting=False)
        self._change(lambda engine: engine.undo(lose_edits=lose_edits))

    def retell(self, lose_edits: bool = False) -> None:
        """The last turn once more: the same dice, another story."""
        self._claim(needs_waiting=False)

        def again(engine):
            row = engine.db.execute(
                "SELECT * FROM table_turns WHERE status='done' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if row is None:
                raise TurnRefused("There is no turn to tell again.")
            engine.undo(lose_edits=lose_edits)
            engine._store_pending(
                row["actor_id"], row["action"], json.loads(row["verdict"]),
                json.loads(row["outcome"]),
            )

        self._change(again)
        try:
            self.finish()
        except Busy:
            pass  # somebody was quicker, which does the same

    def _claim(self, *, needs_waiting: bool) -> None:
        with self._lock:
            if self._phase:
                raise Busy("A turn is being played. Try again when it is over.")
            if needs_waiting != self._waiting:
                raise Busy(
                    "No turn is waiting." if needs_waiting
                    else "Finish or drop the waiting turn first."
                )
            if self._timer:
                self._timer.cancel()
            self._enter("telling")

    def _change(self, work) -> None:
        def run(engine):
            try:
                work(engine)
                self._forget_undone_people(engine)
            except BaseException:
                self._after_turn(engine)
                if self._waiting:
                    self._try_again_later()
                raise
            self._after_turn(engine)

        self.call(run)

    def _forget_undone_people(self, engine) -> None:
        """Their numbers are given out again, and must not reach the old player."""
        try:
            self.seats.keep_characters(
                {row["id"] for row in engine.db.execute("SELECT id FROM characters")})
        except (OSError, sqlite3.Error):
            # The change itself is done. The seats can be set by hand.
            traceback.print_exc()

    def _look_for_waiting_turn(self, engine) -> None:
        row = engine.pending()
        with self._lock:
            self._waiting = row is not None
            self._live, self._acting = None, ""
            if row is None:
                self._tries = 0
                return
            person = engine.db.execute(
                "SELECT name FROM characters WHERE id=?", (row["actor_id"],)).fetchone()
            name = person["name"] if person else "?"
            dice = [rules.dice_line(roll) for roll in json.loads(row["outcome"])["rolls"]]
            self._acting = name
            self._live = {"who": name, "text": row["action"], "dice": dice, "story": ""}

    def _settle(self) -> None:
        with self._lock:
            self._phase = ""
            self._tell_status()
            self.publish("changed", {})

    def _play(self, engine, turn, seat_id: int | None = None) -> None:
        """Play a turn and say what happened to everybody it concerns."""
        refused = ""
        # Whether telling a stored turn again can help.
        again = True
        self.trouble = ""
        try:
            engine.played = {c for seat in self.seats.all() for c in seat.characters}
            turn()
        except TurnRefused as exc:
            refused, again = str(exc), False
        except StoryWaiting as exc:
            self.trouble = str(exc)
        except NoAnswer as exc:
            self.trouble = str(exc)
            refused = "The Game Master could not think of an answer just now. Please try again."
        except Exception as exc:  # noqa: BLE001 - the table must stay usable
            traceback.print_exc()
            self.trouble = f"{type(exc).__name__}: {exc}"
            refused = "Something went wrong at the table. Please try again."
        if refused and (seat_id is None or self._waiting):
            self.trouble = self.trouble or refused
        self._after_turn(engine)
        if self.trouble:
            print(f"Trouble: {self.trouble}", file=sys.stderr, flush=True)
            self.publish("trouble", {"text": self.trouble}, to="gm")
        if refused and seat_id is not None and not self._waiting:
            self.publish("refused", {"text": refused}, to=seat_id)
        if self._waiting and again:
            self._try_again_later()
        elif not self._waiting and not refused:
            self._renew_recap(engine)

    def _after_turn(self, engine) -> None:
        """Always ends the phase, or nobody could act again."""
        try:
            if engine.db.in_transaction:
                engine.db.rollback()
            self._look_for_waiting_turn(engine)
        except sqlite3.Error as exc:
            # Another program holds the file. Look again when it may be free.
            self.trouble = f"The campaign file is busy: {exc}"
            again = threading.Timer(LOOK_AGAIN, lambda: self.start(self._look_again))
            again.daemon = True
            again.start()
        finally:
            self._settle()

    def _look_again(self, engine) -> None:
        with self._lock:
            if self._phase:
                return  # a turn is being played and will look itself
            # Looking can take a while, and nobody may begin a turn meanwhile.
            self._phase = "telling"
        self._after_turn(engine)
        if self._waiting:
            self._try_again_later()

    def _renew_recap(self, engine) -> None:
        """The model works on a thread of its own, so that nobody waits for it."""
        if self._recap_runs.is_set():
            return
        try:
            work = engine.recap_work()
        except Exception:  # noqa: BLE001 - the recap can wait
            traceback.print_exc()
            return
        if work is None:
            return
        self._recap_runs.set()

        def tell():
            try:
                text = engine.tell_recap(work)
                if text:
                    self.start(lambda same: same.save_recap(work, text))
            except Exception:  # noqa: BLE001 - the recap can wait
                traceback.print_exc()
            finally:
                self._recap_runs.clear()

        threading.Thread(target=tell, name="recap", daemon=True).start()

    def _try_again_later(self) -> None:
        with self._lock:
            if self._timer:
                self._timer.cancel()
            if self._tries >= len(self._retry_after):
                return
            self._timer = threading.Timer(self._retry_after[self._tries], self._retry)
            self._timer.daemon = True
            self._timer.start()

    def _retry(self) -> None:
        with self._lock:
            if self._paused:
                return  # going on starts the clock again
            self._tries += 1
        try:
            self.finish()
        except Busy:
            pass

    def _from_engine(self, kind: str, data) -> None:
        with self._lock:
            live = self._live if self._live is not None else {"dice": [], "story": ""}
            if kind == "dice":
                live["dice"] = list(data["lines"])
                self._enter("telling")
                self.publish("dice", data)
            elif kind == "story":
                live["story"] += data
                self.publish("story", {"text": data})
            elif kind == "withdrawn":
                live["story"] = ""
                self.publish("withdrawn", {})
            elif kind == "told":
                live["story"] = data["text"]
                self.publish("told", data)
            elif kind == "gm":
                self.publish("gm", data, to="gm")
            elif kind == "undone":
                pass  # "changed" follows


def _print_error(result: Future) -> None:
    if result.exception():
        traceback.print_exception(result.exception())


def _hold(path: Path):
    """Two servers for one campaign would play over each other."""
    file = open(path, "a+")
    try:
        import fcntl
    except ImportError:
        return file
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        file.close()
        raise Busy("Another table server already runs this campaign.") from None
    return file
