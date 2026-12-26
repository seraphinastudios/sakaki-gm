"""The campaigns of one table: the one named at the start, and those made later.

The first one stays where it is, as number 1. The others lie in ``campaigns/`` beside
it. Numbers are never used twice.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

LONGEST_TITLE = 80


class ShelfError(ValueError):
    """The text can be shown to the Game Master."""


class Shelf:
    """Safe to use from every thread."""

    def __init__(self, first: Path):
        self.first = Path(first).resolve()
        self.folder = self.first.parent / "campaigns"
        self.file = self.first.parent / f"{self.first.stem}-table" / "shelf.json"
        self.trouble = ""  # for the Game Master
        self._lock = threading.RLock()
        self._next, self._current = 2, 1
        self._titles: dict[int, str] = {}
        if self.file.exists():
            try:
                stored = json.loads(self.file.read_text(encoding="utf-8"))
                titles = {int(c["number"]): str(c["title"]) for c in stored["campaigns"]}
                self._next, self._current = int(stored["next"]), int(stored["current"])
                self._titles = titles
            except (ValueError, KeyError, TypeError, OSError):
                self._put_aside()

    def _put_aside(self) -> None:
        aside = self.file.with_name("shelf-damaged.json")
        self.file.replace(aside)
        self.trouble = (
            "The list of campaigns is damaged, so the first campaign was opened. The files of "
            f"the others are still in {self.folder}, and the old list is {aside}.")

    @property
    def current(self) -> int:
        return self._current

    def list(self) -> list[dict]:
        with self._lock:
            return [
                {"number": number, "title": title, "current": number == self._current}
                for number, title in ((1, self.first.stem), *sorted(self._titles.items()))
            ]

    def path(self, number: int) -> Path:
        with self._lock:
            if number != 1 and number not in self._titles:
                raise ShelfError("There is no such campaign.")
            path = self.first if number == 1 else self._file(number)
        if not path.is_file():
            raise ShelfError("The file of this campaign is gone.")
        return path

    def add(self, finished_file: Path, title: str) -> int:
        """Take over a complete, closed campaign file. It is best built in ``folder``."""
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            number = self._next
            # After a damaged list, or with another table's campaigns in this folder.
            while self._file(number).exists() or self._removed(number).exists():
                number += 1
            Path(finished_file).replace(self._file(number))
            title = " ".join(str(title).split())[:LONGEST_TITLE] or f"Campaign {number}"
            try:
                self._save(number + 1, self._current, {**self._titles, number: title})
            except OSError:
                self._file(number).replace(finished_file)
                raise
            return number

    def choose(self, number: int) -> None:
        """This one opens at the next start."""
        with self._lock:
            if number != self._current:
                self._save(self._next, number, self._titles)

    def remove(self, number: int) -> None:
        """Nothing is deleted. Everything of the campaign moves to ``removed/``."""
        with self._lock:
            if number == 1:
                raise ShelfError("The first campaign cannot be removed.")
            if number == self._current:
                raise ShelfError("Play another campaign first.")
            if number not in self._titles:
                raise ShelfError("There is no such campaign.")
            self._save(self._next, self._current,
                       {n: title for n, title in self._titles.items() if n != number})
            away = self._removed(number)
            away.mkdir(parents=True, exist_ok=True)
            for old in (
                self._file(number), self.folder / f"{number}-table",
                self.folder / "turns" / str(number),
                *(self.folder / "backups").glob(f"{number}-*.db"),
                # After a crash SQLite needs its journal to repair the file.
                *self.folder.glob(f"{number}.db-*"),
            ):
                if old.exists():
                    old.rename(away / ("turns" if old.parent.name == "turns" else old.name))

    def _file(self, number: int) -> Path:
        return self.folder / f"{number}.db"

    def _removed(self, number: int) -> Path:
        return self.folder / "removed" / str(number)

    def _save(self, next_: int, current: int, titles: dict[int, str]) -> None:
        """A change that cannot be stored did not happen."""
        self.file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = self.file.with_suffix(".tmp")
        with open(temporary, "w", encoding="utf-8") as file:
            json.dump({
                "next": next_, "current": current,
                "campaigns": [{"number": n, "title": title} for n, title in titles.items()],
            }, file, ensure_ascii=False, indent=1)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(self.file)
        self._next, self._current, self._titles = next_, current, titles
