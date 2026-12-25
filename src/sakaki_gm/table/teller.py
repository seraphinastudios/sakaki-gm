"""Ask the local models, and move on to the next one when the first is slow.

The gateway does not say when a machine is busy; it only stays silent or
refuses. So every call streams, and silence is what counts.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

from sakaki_gm.local_net import local_openai_client
from sakaki_gm.table.prompts import InvalidAnswer

FIRST_WORDS_SECONDS = 30
WHOLE_ANSWER_SECONDS = 180
STAY_SECONDS = 300
# Seconds between tries while the server refuses because the key is in use.
BUSY_WAITS = (2, 4, 8)
# One slow start is a model being loaded. Two in a row are a slow machine.
SLOW_SECONDS = 10
MACHINE_HEADER = "x-litellm-model-id"


class NoAnswer(RuntimeError):
    """No model gave a usable answer. The text says why, and is for the GM only."""


class WrongKey(NoAnswer):
    """The server does not know the key, so another model will not help."""


class _Cut(Exception):
    """This model stopped, refused or took too long."""


@dataclass
class Model:
    name: str
    extra_body: dict = field(default_factory=dict)


@dataclass
class Answer:
    value: object
    model: str
    machine: str


class Teller:
    """A list of models, best first, behind one local server."""

    def __init__(
        self, settings: dict, models: list[Model], *, client=None, clock=time.monotonic,
        first_words: float = FIRST_WORDS_SECONDS, whole_answer: float = WHOLE_ANSWER_SECONDS,
        stay: float = STAY_SECONDS, busy_waits: tuple = BUSY_WAITS,
    ):
        if not models:
            raise ValueError("At least one model is needed.")
        self.models = list(models)
        self.first_words = first_words
        self.whole_answer = whole_answer
        self.stay = stay
        self.busy_waits = busy_waits
        self._settings = settings
        self._client = client
        self._clock = clock
        self._preferred = 0
        self._preferred_until = 0.0
        self._first_after = 0.0
        self._slow = 0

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

    def _stream(self, model: Model, messages: list[dict], options: dict):
        """Yield ``(machine, text)`` pieces, then ``(machine, None)`` if cut short."""
        import openai

        # Reads that stall for this long mean that nobody is answering.
        if self._client is None:
            self._client = local_openai_client(self._settings)
        client = self._client.with_options(max_retries=0, timeout=self.first_words)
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
                    time.sleep(pause)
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
                elif waiting and self._clock() - started > self.first_words:
                    # Some models think out loud in a field of its own.
                    raise _Cut(f"{model.name} took too long to begin")
            if finish is None:
                raise _Cut(f"{model.name} broke off")
            if finish == "length":
                yield machine, None
        except _Cut:
            raise
        except openai.AuthenticationError as exc:
            raise WrongKey("The model server refuses the key.") from exc
        except openai.APIStatusError as exc:
            # The server's own words may name the key.
            raise _Cut(f"{model.name}: the model server answered {exc.status_code}") from exc
        except openai.APIError as exc:
            raise _Cut(f"{model.name}: {type(exc).__name__}") from exc
        except Exception as exc:
            # Also errors of the HTTP library, and pieces that make no sense.
            raise _Cut(f"{model.name}: {type(exc).__name__} {str(exc)[:200]}") from exc
        finally:
            if stream is not None:
                stream.close()

    def ask_json(self, messages: list[dict], schema: dict, read, *, max_tokens: int = 700) -> Answer:
        """One checked JSON answer. A broken one gets a single second chance."""
        options = {
            "max_tokens": max_tokens,
            "temperature": 0.2,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": schema},
            },
        }
        problems = []
        for index in self._order():
            model = self.models[index]
            asked = messages
            try:
                for _attempt in range(2):
                    text, machine = "", ""
                    for machine, piece in self._stream(model, asked, options):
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
        options = {"max_tokens": max_tokens, "temperature": temperature}
        problems = []
        for index in self._order():
            model = self.models[index]
            text, machine, shown, cut = "", "", 0, False
            try:
                for machine, piece in self._stream(model, messages, options):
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
            except (_Cut, WrongKey) as exc:
                if shown:
                    on_withdrawn()
                if isinstance(exc, WrongKey):
                    raise
                problems.append(str(exc))
                self._failed(index)
                continue
            self._worked(index)
            return Answer(text, model.name, machine)
        raise NoAnswer("; ".join(problems))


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
