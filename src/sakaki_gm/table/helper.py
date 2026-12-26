"""Slow model work beside the game, one job after the other. Turns come first."""

from __future__ import annotations

import sys
import threading
import traceback
from collections import deque

from sakaki_gm.table.host import Busy, Closed
from sakaki_gm.table.teller import Cancelled, NoAnswer

FAILED = "That did not work just now. Please try again."


class Job:
    """``state`` is waiting, working, done, failed or cancelled.

    The work may set ``step`` and ``error``. Pages show them, so they are fixed
    sentences: what a model or an exception says can name secret people.
    """

    def __init__(self, helper: Helper, kind: str, owner: tuple, work, done, yields: bool = False):
        self.kind, self.owner, self.yields = kind, owner, yields
        self.state, self.step, self.error = "waiting", "", ""
        self._helper, self._work, self._done = helper, work, done

    @property
    def runs(self) -> bool:
        return self.state in ("waiting", "working")

    def cancel(self) -> None:
        """Its result is thrown away, and its model call ends."""
        self._helper._cancel(self)


class Helper:
    """Safe to use from every thread. The thread lives while there is something to do."""

    def __init__(self, teller):
        # What a job asks through. It waits for turns, and repeats what they interrupted.
        self.teller = _Patient(self, teller)
        self._model = teller
        self._changed = threading.Condition()
        self._turns = 0
        self._jobs: dict[tuple, Job] = {}
        self._queue: deque[Job] = deque()
        self._now: Job | None = None
        self._gone: set[int] = set()  # campaigns that are no longer played
        self._thread: threading.Thread | None = None

    def start(self, kind: str, owner: tuple, work, done, *, yields: bool = False) -> Job:
        """Run ``work(teller, job)`` and then ``done(result)``, both on the helper's thread.

        ``owner`` is ``(campaign, seat)``, with None for what belongs to neither. Each
        owner has one job of a kind at a time. With ``yields`` it only runs while there is
        nothing else to do: any other job interrupts it, and then it begins anew.
        """
        with self._changed:
            if owner[0] in self._gone:
                raise Closed
            job = self.find(kind, owner)
            if job and job.runs:
                raise Busy("This is being worked on already.")
            job = self._jobs[kind, owner] = Job(self, kind, owner, work, done, yields)
            self._queue.append(job)
            now = self._now
            if now and now.yields and now.state == "working" and not yields:
                now.state = "waiting"
                self._queue.append(now)
                self._interrupt()
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="helper", daemon=True)
                self._thread.start()
            return job

    def find(self, kind: str, owner: tuple) -> Job | None:
        """The last job of this kind, also when it is over."""
        with self._changed:
            return self._jobs.get((kind, owner))

    def welcome(self, campaign: int) -> None:
        """This campaign is played from now on, perhaps again."""
        with self._changed:
            self._gone.discard(campaign)

    def forget(self, campaign: int, seat: int | None = None) -> None:
        """This campaign is no longer played, or this seat of it is gone.

        Whoever still works for a closed campaign cannot start anything new for it.
        """
        with self._changed:
            if seat is None:
                self._gone.add(campaign)
            for key, job in list(self._jobs.items()):
                if job.owner[0] == campaign and seat in (None, job.owner[1]):
                    job.cancel()
                    del self._jobs[key]

    # -- turns --

    def turn_begins(self) -> None:
        """Returns at once. A model call of the helper ends, and is repeated later."""
        with self._changed:
            self._turns += 1
            self._model.cancel()

    def turn_ended(self) -> None:
        with self._changed:
            self._turns -= 1
            self._quiet()

    def _quiet(self) -> None:
        if not self._turns:
            self._model.go_on()
            self._changed.notify_all()

    # -- jobs --

    def _cancel(self, job: Job) -> None:
        with self._changed:
            if not job.runs:
                return
            job.state = "cancelled"
            if job is self._now:
                self._interrupt()

    def _interrupt(self) -> None:
        """The present job is over or put off, so its model call ends."""
        self._model.cancel()
        self._quiet()
        self._changed.notify_all()

    @property
    def _stopped(self) -> bool:
        return bool(self._turns) or self._now.state != "working"

    def _ask(self, call, *args, **options):
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._now.state != "working" or not self._turns)
                if self._now.state != "working":
                    raise Cancelled("Nobody waits for this any more.")
            try:
                return call(*args, **options)
            except Cancelled:
                pass  # a turn began, or the job is over: see above

    def _run(self) -> None:
        while True:
            with self._changed:
                if not self._queue:
                    self._now = self._thread = None
                    return
                self._now = next((job for job in self._queue if not job.yields), self._queue[0])
                self._queue.remove(self._now)
                if not self._now.runs:
                    continue
                self._now.state = "working"
            self._do(self._now)

    def _do(self, job: Job) -> None:
        try:
            result = job._work(self.teller, job)
            if job.state == "working":
                job._done(result)
        except Cancelled:
            return
        except Exception as exc:  # noqa: BLE001 - the next job still has its turn
            if isinstance(exc, NoAnswer):
                print(f"Trouble: {exc}", file=sys.stderr, flush=True)
            else:
                traceback.print_exc()
            self._over(job, "failed", job.error or FAILED)
        else:
            self._over(job, "done")

    def _over(self, job: Job, state: str, error: str = "") -> None:
        with self._changed:
            if job.state == "working":
                job.state, job.error = state, error


class _Patient:
    """The helper's teller, as the jobs see it."""

    def __init__(self, helper: Helper, teller):
        self._helper, self._teller = helper, teller

    def ask_json(self, *args, **options):
        return self._helper._ask(self._teller.ask_json, *args, **options)

    def tell(self, *args, **options):
        return self._helper._ask(self._teller.tell, *args, **options)

    def aside(self, patience: float = 1):
        """A line of its own, for a question at the same time. The helper does not cut it: ask
        inside ``patiently``, and cancel it as soon as ``stopped`` says so."""
        return self._teller.aside(patience) if hasattr(self._teller, "aside") else self._teller

    @property
    def stopped(self) -> bool:
        """A turn is played, or nobody waits for this job any more."""
        return self._helper._stopped

    def patiently(self, work, *args):
        """Run ``work``, and again after each turn that ended it with ``Cancelled``."""
        return self._helper._ask(work, *args)
