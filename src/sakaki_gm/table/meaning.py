"""Turns texts into numbers, so that code can find the ones that mean nearly the same.

This is only ever a help. Whoever asks has another way for when nobody answers, and what is
found this way says what is alike, never what is true.
"""

from __future__ import annotations

import math
import threading
import time

from sakaki_gm.local_net import local_openai_client, require_local_url
from sakaki_gm.table.teller import NoAnswer

SECONDS = 3
# After a failure nobody waits for it again for so long.
REST_SECONDS = 60
AT_ONCE = 256  # texts in one request, since each request counts towards the limit of the key
LONGEST = 2000  # characters of one text


class Meaning:
    """One embedding model. It may be asked from several threads."""

    def __init__(self, settings: dict, model: str, *, client=None, clock=time.monotonic):
        self.model = model
        self._settings = settings
        self._client = client
        self._clock = clock
        self._lock = threading.Lock()
        self._not_before = -math.inf
        self._asked: dict[str, list[float]] = {}  # what was looked for last: one turn looks several times

    def of(self, texts: list[str], *, asked: bool = False, deadline: float = SECONDS) -> list[list[float]]:
        """One vector of length 1 for each text, or ``NoAnswer``. ``asked`` marks what is looked for;
        without it the texts are those that can be found. ``deadline`` is for all of them together."""
        if asked:
            known = self._asked
            if new := [text for text in dict.fromkeys(texts) if text not in known]:
                if len(known) >= AT_ONCE:
                    known = {text: known[text] for text in texts if text in known}
                known = self._asked = {**known, **dict(zip(new, self._of(new, True, deadline), strict=True))}
            return [known[text] for text in texts]
        return self._of(texts, False, deadline)

    def _of(self, texts: list[str], asked: bool, deadline: float) -> list[list[float]]:
        if self._clock() < self._not_before:
            raise NoAnswer(f"{self.model}: it did not answer a moment ago")
        texts, end, found = [self._marked(text, asked) for text in texts], self._clock() + deadline, []
        for start in range(0, len(texts), AT_ONCE):
            left = end - self._clock()
            if left <= 0:
                raise NoAnswer(f"{self.model}: not all of it within {deadline:g} seconds")
            found += self._ask(texts[start:start + AT_ONCE], left)
        if len({len(vector) for vector in found}) > 1:
            raise NoAnswer(f"{self.model}: the vectors differ in length")
        return found

    def _marked(self, text: str, asked: bool) -> str:
        text = " ".join(text.split())[:LONGEST] or "-"
        # These models were taught with such a word before each text.
        return f"search_{'query' if asked else 'document'}: {text}" if "nomic" in self.model.casefold() else text

    def _ask(self, texts: list[str], patience: float) -> list[list[float]]:
        import openai
        from openai.types import CreateEmbeddingResponse

        try:
            with self._lock:
                if self._client is None:
                    self._client = local_openai_client(
                        self._settings, before_request=lambda: require_local_url(self._settings["base_url"]))
            # Not ``embeddings.create``: that always names an encoding, and some servers refuse any.
            said = self._client.with_options(max_retries=0, timeout=patience).post(
                "/embeddings", body={"model": self.model, "input": texts}, cast_to=CreateEmbeddingResponse)
            rows = sorted(said.data, key=lambda row: row.index)
            if [row.index for row in rows] != list(range(len(texts))):
                raise ValueError("not one vector for each text")
            return [_whole(row.embedding) for row in rows]
        except Exception as exc:
            self._not_before = self._clock() + REST_SECONDS
            # The server's own words may name the key.
            why = f"the server answered {exc.status_code}" if isinstance(exc, openai.APIStatusError) else type(exc).__name__
            raise NoAnswer(f"{self.model}: {why}") from exc


def _whole(vector) -> list[float]:
    vector = [float(one) for one in vector]
    length = math.hypot(*vector)
    if not vector or not math.isfinite(length) or not length:
        raise ValueError("no vector")
    return [one / length for one in vector]


def nearest(asked: list[float], among: list[list[float]], most: int) -> list[tuple[int, float]]:
    """The places in ``among`` of those that are most alike, best first, with how alike they are:
    1 is the same, 0 has nothing in common."""
    near = [(n, sum(a * b for a, b in zip(asked, one, strict=True))) for n, one in enumerate(among)]
    return sorted(near, key=lambda one: -one[1])[:most]
