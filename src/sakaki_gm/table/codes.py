"""The codes of invitations: short enough to type, too many to guess."""

from __future__ import annotations

import hashlib
import secrets

# Without I, L, O, 0 and 1, which look alike.
ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
LENGTH = 12


def new() -> str:
    code = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    return "-".join(code[at:at + 4] for at in range(0, LENGTH, 4))


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _plain(typed: str) -> str:
    return "".join(letter for letter in typed.upper() if letter.isalnum())


def digest(code: str) -> str:
    """What is stored of a code."""
    return _hash(_plain(code))


def matches(typed: str, digest: str) -> bool:
    """Case and dashes don't matter, except in the links from before there were codes."""
    typed = str(typed)
    return any(secrets.compare_digest(_hash(form), digest) for form in (typed, _plain(typed)))
