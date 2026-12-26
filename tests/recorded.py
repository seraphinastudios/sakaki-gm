"""Answers of real models to the questions of ``questions.py``, kept by names and not by numbers.

A recording belongs to a sentence of the exam and one question about it, such as "moves" or
"changes". So a new line in a list breaks nothing. ``mark`` tells whether the fixed part of the
prompt has changed since."""
from __future__ import annotations

import hashlib
import re
import threading
import time

from sakaki_gm.table.teller import Answer, NoAnswer

# A question is known by one key of its answer. The numbers in an answer are under these keys.
KINDS = {"moves": "moves", "changes": "changes", "rolls": "hard", "secret": "secret", "here": "here",
         "strength": "left", "like": "like", "does": "now", "how": "afar"}
NUMBERS = {"moves": ("what", "with", "to"), "changes": ("what", "to"), "now": ("thing",), "secret": ("secret",)}


def kind(schema: dict) -> str:
    keys = schema["properties"]
    return "hard" if "rolls" in keys else next((KINDS[key] for key in keys if key in KINDS), "")


def mark(messages: list[dict]) -> str:
    """Of the fixed part, without the names in it."""
    fixed = re.sub(r"\b(?:Tess|Bram|Odile|Snikket)\b", "NAME", messages[0]["content"])
    return hashlib.sha256(fixed.encode()).hexdigest()[:8]


def names(messages: list[dict]) -> dict[int, str]:
    """The numbered lines of a question. Of two with one name the second is "Dagger #2"."""
    text = re.split(r"\n\n(?:PARTS|WHAT HAPPENED|THE PLAYER WRITES|\w+ DOES)\n", messages[1]["content"])[0]
    found: dict[int, str] = {}
    for number, name in re.findall(r"(?m)(?:^|  )(\d+) (.+?)(?= \(|  |$)", text.split("LIST\n")[-1]):
        if int(number) == len(found) + 1:
            same = sum(re.sub(r" #\d+$", "", other) == name for other in found.values())
            found[int(number)] = f"{name} #{same + 1}" if same else name
    return found


def _swap(raw, keys: tuple, change):
    if isinstance(raw, dict):
        return {key: change(value) if key in keys else _swap(value, keys, change) for key, value in raw.items()}
    return [_swap(one, keys, change) for one in raw] if isinstance(raw, list) else raw


def to_names(raw, messages, what: str):
    called = names(messages)
    return _swap(raw, NUMBERS.get(what, ()), lambda n: called.get(n, "") if type(n) is int else "")


def to_numbers(raw, messages, what: str):
    called = {name: number for number, name in names(messages).items()}
    return _swap(raw, NUMBERS.get(what, ()), lambda name: called.get(name, 0))


def about(messages: list[dict], what: str) -> str:
    """Which of several questions of a kind this is: each move of an action may have its own."""
    if what in ("hard", "now"):
        return f"{what}: {messages[0]['content'].split('settled: ')[-1].split('. Could')[0]}" if what == "hard" else (
            f"{what}: {messages[1]['content'].split(':')[0]}")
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

    def ask_json(self, messages, schema, read, **options):
        what = kind(schema)
        if not what or "sentences" in schema["properties"]:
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
