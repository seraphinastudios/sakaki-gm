"""Answers of real models to the questions of ``questions.py``, kept by names.

A recording belongs to a sentence of the exam and one question about it, such as "reading" or
"changes". So a new line in a list breaks nothing. ``mark`` tells whether the fixed part of the
prompt has changed since."""
from __future__ import annotations

import hashlib
import re
import threading
import time

from sakaki_gm.table.teller import Answer, NoAnswer

# A question is known by one key of its answer.
KINDS = {"reading": "reading", "means": "means", "parts": "changes", "how_hard": "hard", "secret": "secret", "fits": "here",
         "made_of": "left", "like": "like", "does": "now", "asks": "asks"}


def kind(schema: dict) -> str:
    return next((KINDS[key] for key in schema["properties"] if key in KINDS), "")


def mark(messages: list[dict]) -> str:
    """Of the fixed part, without the names in it."""
    fixed = re.sub(r"\b(?:Tess|Bram|Odile|Snikket)\b", "NAME", messages[0]["content"])
    return hashlib.sha256(fixed.encode()).hexdigest()[:8]


def _secrets(messages: list[dict]) -> dict[int, str]:
    return {int(number): text for number, text in re.findall(
        r"(?m)^(\d+) (.+)$", messages[1]["content"].split("\n\nTHE PLAYER WRITES\n")[0])}


def to_names(raw, messages, what: str):
    """All answers are names, but for a secret, which is too long. It is kept by its text."""
    if what != "secret" or not isinstance(raw, dict):
        return raw
    return {**raw, "secret": _secrets(messages).get(raw.get("secret"), "")}


def to_numbers(raw, messages, what: str):
    if what != "secret" or not isinstance(raw, dict):
        return raw
    return {**raw, "secret": next((number for number, text in _secrets(messages).items() if text == raw.get("secret")), 0)}


def about(messages: list[dict], what: str) -> str:
    """Which of several questions of a kind this is: each move of an action may have its own."""
    if what in ("hard", "now"):
        return f"{what}: {messages[0]['content'].split('settled: ')[-1].split('. What kind')[0]}" if what == "hard" else (
            f"{what}: {messages[1]['content'].split(':')[0]}")
    if what == "here":
        return f"{what}: {messages[1]['content'].rsplit('THE THING: ', 1)[-1]}"
    if what == "asks":
        return f"{what}: {messages[1]['content'].splitlines()[0].split(': ', 1)[-1]}"
    return f"{what}: {messages[1]['content'].split(': ', 1)[-1]}" if what in ("left", "like") else what


class Recorder:
    """Asks a real teller and keeps what it said. The storyteller and the checker are not asked."""

    def __init__(self, teller, kept: dict | None = None, seconds: list | None = None):
        self.teller = teller
        self.kept = {} if kept is None else kept
        self.seconds = [] if seconds is None else seconds
        self.lock = threading.Lock()

    def aside(self, patience: float = 1):
        return Recorder(self.teller.aside(patience), self.kept, self.seconds)

    def cancel(self):
        self.teller.cancel()

    @property
    def meaning(self):
        return self.teller.meaning

    def ask_json(self, messages, schema, read, **options):
        what = kind(schema)
        if not what:
            raise NoAnswer("no part of the exam")
        said = []

        def reads(raw):
            said.append(raw)
            return read(raw)

        began = time.monotonic()
        answer = self.teller.ask_json(messages, schema, reads, **options)
        with self.lock:
            self.seconds.append((what, time.monotonic() - began))
            self.kept[about(messages, what)] = {"mark": mark(messages), "said": to_names(said[-1], messages, what)}
        return answer

    def tell(self, _messages, on_text=lambda _t: None, on_withdrawn=lambda: None, **_options):
        return Answer("The moment passes.", "fake", "here")


class Playback:
    """Gives the recorded answers. ``old`` are the questions whose prompt has changed since."""

    def __init__(self, kept: dict):
        self.kept, self.old = kept, set()

    def aside(self, patience: float = 1):
        return self

    def cancel(self):
        pass

    def ask_json(self, messages, schema, read, **_options):
        what = kind(schema)
        key = about(messages, what) if what else ""
        if key not in self.kept:
            raise NoAnswer(f"nothing was recorded for {key or 'this question'}")
        if self.kept[key]["mark"] != mark(messages):
            self.old.add(key)
        return Answer(read(to_numbers(self.kept[key]["said"], messages, what)), "recorded", "here")

    tell = Recorder.tell


class AsNow(Recorder):
    """For the game as it is without the list: every question goes on, but the story isn't told or checked."""

    def aside(self, patience: float = 1):
        return AsNow(self.teller.aside(patience), self.kept, self.seconds)

    def go_on(self):
        self.teller.go_on()

    def ask_json(self, messages, schema, read, **options):
        if "sentences" in schema["properties"]:
            raise NoAnswer("no part of the exam")
        what = ", ".join(list(schema["properties"])[:2]) + ", thinking" * options.get("think", False)
        said, began = [], time.monotonic()
        answer = self.teller.ask_json(messages, schema, lambda raw: (said.append(raw), read(raw))[1], **options)
        with self.lock:
            self.seconds.append((what, time.monotonic() - began))
            self.kept[what] = {"said": said[-1]}
        return answer
