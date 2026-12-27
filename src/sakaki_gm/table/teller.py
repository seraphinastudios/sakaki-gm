"""Ask the local models, and move on to the next one when the first is slow.

The gateway does not say when a machine is busy; it only stays silent or
refuses. So every call streams, and silence is what counts.
"""

from __future__ import annotations

import json
import math
import re
import socket
import threading
import time
import traceback
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field

from sakaki_gm.local_net import local_openai_client, require_local_url
from sakaki_gm.table.prompts import InvalidAnswer

FIRST_WORDS_SECONDS = 30
WHOLE_ANSWER_SECONDS = 180
STAY_SECONDS = 300
# Seconds between tries while the server refuses because the key is in use.
BUSY_WAITS = (2, 4, 8)
# Seconds before a server error or a lost connection is tried once more.
AGAIN_AFTER = 0.5
# A machine that starts to draw a picture drops its chat model, also in the middle of an answer.
# The gateway looks at each machine every five seconds, and until then sends the next question
# there too, where nobody answers it. So after such a loss everybody waits a moment.
SETTLE_SECONDS = 7
# One slow start is a model being loaded. Two in a row are a slow machine.
SLOW_SECONDS = 10
# Thinking counts against the length of an answer.
ROOM_TO_THINK = 2500
MACHINE_HEADER = "x-litellm-model-id"


class NoAnswer(RuntimeError):
    """No model gave a usable answer. The text says why, and is for the GM only."""


class WrongKey(NoAnswer):
    """The server does not know the key, so another model will not help."""


class Cancelled(RuntimeError):
    """Somebody gave up this call. It says nothing about the model."""


class _Cut(Exception):
    """This model stopped, refused or took too long."""


class _Stumble(_Cut):
    """An error that is often gone a moment later."""


@dataclass
class Model:
    name: str
    extra_body: dict = field(default_factory=dict)

    def thinking(self) -> Model:
        """The same model, told to think if it was told not to. Others do as they always do."""
        if self.extra_body.get("reasoning_effort") != "none":
            return self
        return Model(self.name, {**self.extra_body, "reasoning_effort": "low"})


@dataclass
class Answer:
    value: object
    model: str
    machine: str


class _Line:
    """The connection of the present call, which another thread may cut.

    Closing it from there would not wake up a thread that waits for an answer, and the
    server would work on. So every request gets a connection of its own, to shut down.
    """

    def __init__(self):
        self.stopped = threading.Event()
        self._lock = threading.Lock()
        self._held = False
        self._reason: Exception | None = None
        self._socket = None

    @property
    def reason(self) -> Exception | None:
        """Why the present call was cut."""
        return self._reason

    def begin(self) -> None:
        with self._lock:
            if self._held:
                raise Cancelled("Not now.")
            self._reason = self._socket = None
            self.stopped.clear()

    def hold(self, held: bool) -> None:
        with self._lock:
            self._held = held

    def cut(self, reason: Exception) -> None:
        with self._lock:
            self._reason = self._reason or reason
            self.stopped.set()
            self._shut()

    def watch(self, request) -> None:
        """The HTTP client calls this before it sends a request."""
        request.headers["Connection"] = "close"
        request.extensions["trace"] = self._trace

    def _trace(self, _event: str, info: dict) -> None:
        stream = info.get("return_value")
        if hasattr(stream, "get_extra_info"):  # connected
            with self._lock:
                self._socket = stream.get_extra_info("socket")
                if self._reason:
                    self._shut()

    def _shut(self) -> None:
        if self._socket is not None:
            with suppress(OSError):
                self._socket.shutdown(socket.SHUT_RDWR)


class Teller:
    """A list of models, best first, behind one local server. One call at a time."""

    def __init__(
        self, settings: dict, models: list[Model], *, client=None, clock=time.monotonic,
        first_words: float = FIRST_WORDS_SECONDS, whole_answer: float = WHOLE_ANSWER_SECONDS,
        stay: float = STAY_SECONDS, busy_waits: tuple = BUSY_WAITS, settle: float = SETTLE_SECONDS,
    ):
        if not models:
            raise ValueError("At least one model is needed.")
        self.models = list(models)
        self.meaning = None  # a ``Meaning``, if there is a model for that
        self.first_words = first_words
        self.whole_answer = whole_answer
        self.stay = stay
        self.busy_waits = busy_waits
        self.settle = settle
        self._settings = settings
        self._client, self._shared = client, client is not None
        self._clock = clock
        self._preferred = 0
        self._preferred_until = 0.0
        self._first_after = 0.0
        self._slow = 0
        self._ask_after = [-math.inf]  # shared with the lines beside this one
        self._line = _Line()

    def aside(self, patience: float = 1) -> Teller:
        """The same models on a line of its own, for a question asked at the same time.
        With ``patience`` it waits so many times as long for the first words."""
        other = Teller(
            self._settings, self.models, client=self._client if self._shared else None,
            clock=self._clock, first_words=self.first_words * patience, whole_answer=self.whole_answer,
            stay=self.stay, busy_waits=self.busy_waits, settle=self.settle)
        other._ask_after, other.meaning = self._ask_after, self.meaning
        other._preferred, other._preferred_until = self._preferred, self._preferred_until
        return other

    def cancel(self) -> None:
        """End the running call with ``Cancelled`` and refuse others until ``go_on``."""
        self._line.hold(True)
        self._line.cut(Cancelled("Given up."))

    def go_on(self) -> None:
        self._line.hold(False)

    @contextmanager
    def _call(self, deadline: float | None = None):
        self._line.begin()
        if deadline is None:
            yield
            return
        late = threading.Timer(
            deadline, self._line.cut, (NoAnswer(f"No answer within {deadline:g} seconds"),))
        late.daemon = True
        late.start()
        try:
            yield
        finally:
            late.cancel()
            late.join()  # or it could still cut the next call

    def _order(self) -> list[int]:
        """Models to try. After a switch, stay there for a while."""
        order = list(range(len(self.models)))
        if self._preferred and self._clock() < self._preferred_until:
            order.remove(self._preferred)
            order.insert(0, self._preferred)
        return order

    def _failed(self, index: int) -> None:
        if index == self._preferred:
            self._preferred = 0

    def _worked(self, index: int) -> None:
        if index == 0:
            # One slow start may be a model being loaded.
            self._slow = self._slow + 1 if self._first_after > SLOW_SECONDS else 0
            if self._slow < 2 or len(self.models) == 1:
                return
            index = 1
        elif index == self._preferred and self._clock() < self._preferred_until:
            return
        self._slow = 0
        self._preferred = index
        self._preferred_until = self._clock() + self.stay

    def _stream(self, *asked):
        """Yield ``(machine, text)`` pieces, then ``(machine, None)`` if cut short."""
        begun = False
        for again in (True, False):
            try:
                for piece in self._pieces(*asked):
                    begun = True
                    yield piece
                return
            except _Cut as exc:
                if self._line.reason:
                    raise self._line.reason from None
                if begun or not again or not isinstance(exc, _Stumble):
                    raise
            if self._line.stopped.wait(AGAIN_AFTER):
                raise self._line.reason

    def _lost(self) -> None:
        """A machine went away in the middle, unless it was this side that hung up. What fails
        again right after the pause is another trouble, and more pauses would not help."""
        if not self._line.reason and self._clock() > self._ask_after[0] + self.settle:
            self._ask_after[0] = self._clock() + self.settle

    def _pieces(self, model: Model, messages: list[dict], options: dict, patience: float):
        import openai

        # Reads that stall for this long mean that nobody is answering.
        if self._client is None:
            self._client = local_openai_client(
                self._settings, on_request=self._line.watch,
                before_request=lambda: require_local_url(self._settings["base_url"]))
        client = self._client.with_options(max_retries=0, timeout=patience)
        pause = self._ask_after[0] - self._clock()
        if pause > 0 and self._line.stopped.wait(pause):
            raise _Cut(f"{model.name}: given up")
        started = self._clock()
        stream = None
        try:
            for pause in (*self.busy_waits, None):
                try:
                    raw = client.chat.completions.with_raw_response.create(
                        model=model.name, messages=messages, stream=True,
                        extra_body=model.extra_body or None, **options,
                    )
                    break
                except openai.RateLimitError as exc:
                    # Another program uses the same key. Its call is soon over.
                    if pause is None:
                        # The server's own words may name the key.
                        raise _Cut(f"{model.name}: too many calls at once with this key") from exc
                    if self._line.stopped.wait(pause):
                        raise _Cut(f"{model.name}: given up") from exc
                    started = self._clock()
            machine = raw.headers.get(MACHINE_HEADER, "")
            stream = raw.parse()
            finish = None
            waiting = True
            for chunk in stream:
                if self._clock() - started > self.whole_answer:
                    raise _Cut(f"{model.name} took too long")
                if not chunk.choices:
                    continue
                finish = chunk.choices[0].finish_reason or finish
                text = _clean(chunk.choices[0].delta.content or "")
                if text:
                    if waiting:
                        waiting = False
                        self._first_after = self._clock() - started
                    yield machine, text
                elif waiting and self._clock() - started > patience:
                    # Some models think out loud in a field of its own.
                    raise _Cut(f"{model.name} took too long to begin")
            if finish is None:
                self._lost()
                raise _Cut(f"{model.name} broke off")
            if finish == "length":
                yield machine, None
        except _Cut:
            raise
        except openai.AuthenticationError as exc:
            raise WrongKey("The model server refuses the key.") from exc
        except openai.APIStatusError as exc:
            if exc.status_code >= 500:
                self._lost()
            # The server's own words may name the key.
            raise (_Stumble if exc.status_code >= 500 else _Cut)(f"{model.name}: the model server answered {exc.status_code}") from exc
        except openai.APIError as exc:
            late = isinstance(exc, openai.APITimeoutError)
            lost = isinstance(exc, openai.APIConnectionError) and not late
            if not late:
                self._lost()
            raise (_Stumble if lost else _Cut)(f"{model.name}: {type(exc).__name__}") from exc
        except Exception as exc:
            # Also errors of the HTTP library, and pieces that make no sense.
            raise _Cut(f"{model.name}: {type(exc).__name__} {str(exc)[:200]}") from exc
        finally:
            if stream is not None:
                stream.close()

    def ask_json(
        self, messages: list[dict], schema: dict, read, *, max_tokens: int = 700,
        deadline: float | None = None, attempts: int = 2, models: int | None = None,
        think: bool = False,
    ) -> Answer:
        """One checked JSON answer. A broken one gets a single second chance.

        ``deadline`` is for everything together, in seconds. ``attempts`` counts for each
        model, and ``models`` says how many of them may be asked. With ``think`` a model
        thinks first, which takes seconds longer: give a deadline and have another way.
        """
        with self._call(deadline):
            return self._ask_json(
                messages, schema, read, max_tokens, deadline, attempts, models, think)

    def _ask_json(self, messages, schema, read, max_tokens, deadline, attempts, models,
                  think) -> Answer:
        patience = min(self.first_words, deadline or self.first_words)
        if think and deadline:
            patience = deadline  # whoever has a minute to spare gives it to the thinking
        options = {
            "max_tokens": max_tokens + (ROOM_TO_THINK if think else 0),
            "temperature": 0.2,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": schema},
            },
        }
        problems = []
        for index in self._order()[:models]:
            model = self.models[index].thinking() if think else self.models[index]
            asked = messages
            try:
                for _attempt in range(attempts):
                    text, machine = "", ""
                    for machine, piece in self._stream(model, asked, options, patience):
                        text += piece or ""
                    text = _without_thinking(text)
                    try:
                        value = read(_parse(text))
                    except (json.JSONDecodeError, RecursionError):
                        problem = "The answer was not complete JSON."
                    except InvalidAnswer as exc:
                        problem = str(exc)
                    else:
                        self._worked(index)
                        return Answer(value, model.name, machine)
                    problems.append(f"{model.name}: {problem}")
                    asked = [
                        *messages,
                        {"role": "assistant", "content": text[:2000] or "{}"},
                        {"role": "user", "content": f"{problem} Answer again, in JSON."},
                    ]
            except _Cut as exc:
                problems.append(str(exc))
            self._failed(index)
        raise NoAnswer("; ".join(problems))

    def tell(
        self, messages: list[dict], on_text=lambda _text: None, on_withdrawn=lambda: None,
        *, max_tokens: int = 500, temperature: float = 0.8,
    ) -> Answer:
        """Plain text, passed on as it comes. A broken story is withdrawn."""
        with self._call():
            return self._tell(messages, on_text, on_withdrawn, max_tokens, temperature)

    def _tell(self, messages, on_text, on_withdrawn, max_tokens, temperature) -> Answer:
        options = {"max_tokens": max_tokens, "temperature": temperature}
        problems = []
        for index in self._order():
            model = self.models[index]
            text, machine, shown, cut = "", "", 0, False
            try:
                for machine, piece in self._stream(model, messages, options, self.first_words):
                    if piece is None:
                        cut = True
                        break
                    text += piece
                    ready = _without_thinking(text, unfinished=True)
                    if len(ready) < shown:
                        # What was shown turns out to be thinking.
                        on_withdrawn()
                        shown = 0
                    if len(ready) > shown:
                        on_text(ready[shown:])
                        shown = len(ready)
                text = _without_thinking(text).strip()
                if cut:
                    text = _whole_sentences(text)
                if not text:
                    raise _Cut(f"{model.name} said nothing")
            except (_Cut, WrongKey, Cancelled) as exc:
                if shown:
                    on_withdrawn()
                if not isinstance(exc, _Cut):
                    raise
                problems.append(str(exc))
                self._failed(index)
                continue
            self._worked(index)
            return Answer(text, model.name, machine)
        raise NoAnswer("; ".join(problems))


class Question:
    """A question on a thread of its own, while something else goes on. Whoever asks says
    how long they wait; without an answer in time, they go on as if nobody had been asked.

    ``work(line)`` asks with ``line``, a teller of its own, and returns the answer.
    """

    def __init__(self, teller: Teller, work):
        self._teller = teller.aside()
        self._work, self._then = work, None
        self._over = threading.Event()
        self._lock = threading.Lock()
        self._value = None
        threading.Thread(target=self._run, name="question", daemon=True).start()

    def _run(self) -> None:
        try:
            self._value = self._work(self._teller)
        except (NoAnswer, Cancelled):
            pass
        except Exception:  # noqa: BLE001 - it only helps, so it must not stop anything
            traceback.print_exc()
        with self._lock:
            self._over.set()
        self._tell()

    def _tell(self) -> None:
        if self._then:
            self._then(self._value)

    @property
    def is_over(self) -> bool:
        """Answered, failed or dropped."""
        return self._over.is_set()

    def later(self, then) -> None:
        """Call ``then(value)`` when it is over, on whatever thread that is. The value is None
        when there is no answer."""
        with self._lock:
            self._then = then
            over = self.is_over
        if over:
            self._tell()

    def wait(self, seconds: float):
        """The answer, or None when there is none yet."""
        return self._value if self._over.wait(seconds) else None

    def drop(self) -> None:
        """Nobody needs it any more, so its machine is free again. Returns at once."""
        self._teller.cancel()


def _clean(text: str) -> str:
    """JSON may hold half a character, which can be neither stored nor sent."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _parse(text: str):
    return json.loads(_clean(json.dumps(json.loads(text), ensure_ascii=False)))


def _without_thinking(text: str, *, unfinished: bool = False) -> str:
    """Drop a leading ``<think>`` block, also while it is still being written."""
    start = text.lstrip()
    if unfinished and len(start) < 7 and "<think>".startswith(start):
        return ""
    if not start.startswith("<think>"):
        # Some models leave out the opening tag.
        return text.rpartition("</think>")[2].lstrip() if "</think>" in text else text
    _thoughts, closed, rest = start.partition("</think>")
    return rest.lstrip() if closed else ""


def _whole_sentences(text: str) -> str:
    """Cut an answer that ran out of room back to its last full sentence."""
    ends = [m.end() for m in re.finditer(r"[.!?…][\"'”’)]*(?=\s|$)", text)]
    return text[: ends[-1]] if ends else text
