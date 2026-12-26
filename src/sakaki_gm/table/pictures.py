"""Pictures for the web table: places, people and handouts.

A picture is drawn by the image route of the home gateway or added by hand. Its
file is named after its content and lies in ``table.data_dir``. Which picture
belongs to what, and whether players may see it, is kept in a small database
beside the files and not in the campaign: undoing a turn then neither loses the
picture of a place, a person or a handout nor reports one as an edit.

The picture of a turn belongs to one telling of it, by a key in the campaign. Undoing
or retelling the turn takes the key away, and then the picture is deleted for good,
also one that was added by hand.

A picture for the players is described with public text only. One that needed
more, or that the Game Master described in words of their own, waits for approval.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import http.client
import json
import logging
import os
import re
import sqlite3
import struct
import threading
import time
import urllib.error
import urllib.request
import weakref
import zlib
from collections import deque
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from sakaki_gm.gm import world_value
from sakaki_gm.local_net import NotLocalError, open_local
from sakaki_gm.table import store
from sakaki_gm.table.server import Refused, Reply

log = logging.getLogger(__name__)

URL_SETTING = "SAKAKI_PICTURES_URL"
KEY_SETTING = "SAKAKI_PICTURES_KEY_FILE"
DEFAULT_URL = "http://ollama.milkyway:11434/v1/images/generations"
DEFAULT_KEY_FILE = "~/.config/dnd-gm/images.key"
MODEL = "flux2-klein-4b"
BACKGROUND_MODEL = "flux2-klein-4b-background"
ANSWER_SECONDS = 300
# The key allows ten requests a minute.
SECONDS_BETWEEN = 7
LOOK_AGAIN_SECONDS = 5
# The background model leaves alone every machine whose chat model is loaded, and is
# refused when no other one is free. So ask again a few times, ever more slowly.
AUTO_WAITS = (60, 120, 300, 600, 900)
TURN_WAITS = (10, 20, 40)

MAX_WAITING = 5
MAX_BYTES = 6_000_000
MAX_ANSWER = 40_000_000
SMALLEST_SIDE, LARGEST_SIDE = 16, 4096
MAX_PROMPT = 4000
MAX_STYLE = 500
MAX_WORDS = 800
MAX_OTHERS = 4  # beside the party, in the picture of a turn

SHAPES = {"wide": "1344x768", "tall": "832x1088", "square": "1024x1024",
          "scene": "1024x576"}
DEFAULT_SHAPE = {"place": "wide", "character": "tall", "note": "square", "turn": "scene"}
DEFAULT_STYLE = (
    "Painterly fantasy illustration, visible brush strokes, warm muted colours, "
    "soft natural light, calm composition."
)
DEFAULTS = {"style": DEFAULT_STYLE, "auto": True, "turns": True, "show_at_once": True}

PEOPLE_RULE = (
    "Everything and everyone is invented; nobody resembles a real person. "
    "Everyone is fully clothed. Suitable for all ages."
)
CALM_RULE = "Everybody looks clean and unhurt. "
NO_WRITING_RULE = " No writing, captions, logos or watermarks."

_SEXUAL = re.compile(
    r"\b(nud(e|es|ity|ist)|naked|topless|undress\w*|sex(y|ual\w*)?|erotic\w*|porn\w*|nsfw"
    r"|lewd\w*|genital\w*|penis|vagina\w*|breasts?|nipples?|orgasm\w*|fetish\w*|lingerie"
    r"|hentai|brothels?|seduc\w*|rape[ds]?|intercourse|masturbat\w*)\b",
    re.IGNORECASE,
)
_GORE = re.compile(
    r"\b(blood(?![ -]red\b)\w*|bleed\w*|gor(e|y)|wound(s|ed)?|injur\w*|corpses?|guts|entrails"
    r"|severed|gash\w*|behead\w*|decapitat\w*|dismember\w*|mutilat\w*|disembowel\w*|impal\w*"
    r"|dead|died|dies|dying|lifeless|slain|slay\w*|kill\w*|stab(s|bed|bing)?|cut(s|ting)? (open|off)"
    r"|(slit|cut)(s|ting)? \w+ throats?)\b",
    re.IGNORECASE,
)
# With what follows it, such as "she says." Without a closing mark it goes on to the end
# of the paragraph.
_SPEECH = re.compile(r"[“\"][^“”\"]*([”\"](\s+[a-z][^.!?“”\"]*[.!?]?)?|$)")
# What a player's own sheet may add. Notes stay out: the whole party sees the picture.
_LOOKS = ("race", "class", "char_class", "gender", "sex", "age", "appearance")


# A name with one of these says what somebody is, so it stays in the description.
_CREATURES = frozenset(
    "aboleth ankheg banshee basilisk bat bear beholder boar bugbear bullywug centaur "
    "chimera cockatrice crab crocodile cultist cyclops demon devil dog dragon drake drow "
    "dryad duergar dwarf eagle elemental elf ettin gargoyle ghast ghost ghoul giant gnoll "
    "gnome goat goblin golem griffon hag halfling harpy hobgoblin horse hound hydra imp "
    "kobold lich lizardfolk manticore medusa mephit merfolk mimic minotaur mummy naga "
    "nymph ogre ooze orc owlbear pixie quasit rat raven roper sahuagin satyr scorpion "
    "shadow skeleton snake specter spider sprite stirge tiefling toad treant troll "
    "unicorn vampire wasp werewolf wight wolf worg wraith wyvern zombie".split()
)


# What else can be said of somebody in one word, when the players know it.
_KINDS = _CREATURES | frozenset(
    "creature beast monster spirit statue acolyte alchemist apprentice archer baker bandit bard "
    "beggar blacksmith boy butcher captain carpenter child clerk cook druid farmer ferryman "
    "fighter fisherman fishwife girl guard healer herbalist hermit hunter innkeeper jailer judge "
    "knight lady lord man mayor merchant messenger midwife miller miner minstrel monk noble nun "
    "nurse paladin peddler pilgrim pirate priest priestess prisoner ranger rogue sailor scholar "
    "scout servant shepherd smith smuggler soldier sorcerer stablehand tailor thief trader "
    "traveller warlock widow witch wizard woman woodcutter".split()
)
_KIND = rf"(?:{'|'.join(sorted(_KINDS, key=len, reverse=True))})"
# So that heroes nobody has described look the same in every picture.
_SMALL_FOLK = re.compile(r"\b(?:halfling|gnome)\b")
_CLOAKS = ("green", "red", "blue", "grey", "yellow", "brown")
# Where most of a story happens inside. Without a word about it, the house is drawn.
_INDOORS = re.compile(r"^(?=.*\b(cave|cellar|chapel|crypt|hall|house|inn|kitchen|library|mill|room"
                      r"|shop|tavern|temple|tomb)$)")
_NUMBERS = ("", "One", "Two", "Three", "Four", "Five", "Six")
_YOU = {
    "you": "{}", "you're": "{} is", "you are": "{} is", "you've": "{} has", "you have": "{} has",
    "you'll": "{} will", "you'd": "{} would", "you were": "{} was", "yourself": "themself",
    "your": "{}'s", "yours": "{}'s",
}


class Busy(Exception):
    """The campaign file could not be read just now. Nothing was asked for yet."""


class CannotDraw(RuntimeError):
    """No picture this time. The text is for the GM page and holds no secrets."""

    def __init__(self, text: str, *, later: bool = False):
        super().__init__(text if text.endswith(".") else text + ".")
        self.later = later


# --- is it really a picture? --------------------------------------------------


class NotAPicture(ValueError):
    pass


@dataclass
class Picture:
    data: bytes
    content_type: str
    width: int
    height: int


def read_picture(data: bytes) -> Picture:
    """Check a PNG, JPEG or WebP and drop everything that is not picture.

    Drawing programs write the prompt into the file and phones write where a photo
    was taken. Neither may reach the players.
    """
    if len(data) > MAX_BYTES:
        raise NotAPicture(f"The picture is larger than {MAX_BYTES // 1_000_000} MB.")
    try:
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            picture = _read_png(data)
        elif data.startswith(b"\xff\xd8\xff"):
            picture = _read_jpeg(data)
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            picture = _read_webp(data)
        else:
            raise NotAPicture("Only PNG, JPEG and WebP pictures work here.")
    except (struct.error, IndexError) as exc:
        raise NotAPicture("The picture file is damaged.") from exc
    if not all(SMALLEST_SIDE <= s <= LARGEST_SIDE for s in (picture.width, picture.height)):
        raise NotAPicture(
            f"Each side must be {SMALLEST_SIDE} to {LARGEST_SIDE} pixels long."
        )
    return picture


_PNG_KEPT = {b"IHDR", b"PLTE", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"sBIT", b"IDAT", b"IEND"}


def _read_png(data: bytes) -> Picture:
    kept, at, kinds, size = [data[:8]], 8, [], (0, 0)
    while not kinds or kinds[-1] != b"IEND":
        length, kind = struct.unpack_from(">I4s", data, at)
        end = at + 12 + length
        body = data[at + 8:end - 4]
        if end > len(data) or zlib.crc32(kind + body) != struct.unpack_from(">I", data, end - 4)[0]:
            raise NotAPicture("The picture file is damaged.")
        if not kinds:
            if kind != b"IHDR" or length != 13:
                raise NotAPicture("The picture file is damaged.")
            size = struct.unpack_from(">II", body)
        kinds.append(kind)
        if kind in _PNG_KEPT:
            kept.append(data[at:end])
        at = end
    if b"IDAT" not in kinds:
        raise NotAPicture("The picture file is empty.")
    return Picture(b"".join(kept), "image/png", *size)


_JPEG_FRAMES = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_JPEG_KEPT = _JPEG_FRAMES | {0xC4, 0xCC, 0xDA, 0xDB, 0xDD}
_NEXT_MARKER = re.compile(rb"\xff[^\x00\xff\xd0-\xd7]", re.DOTALL)


def _read_jpeg(data: bytes) -> Picture:
    kept, at, size, scanned = [data[:2]], 2, None, False
    while True:
        while data[at] == 0xFF and data[at + 1] == 0xFF:
            at += 1
        if data[at] != 0xFF:
            raise NotAPicture("The picture file is damaged.")
        marker = data[at + 1]
        if marker == 0xD9:
            break
        length = struct.unpack_from(">H", data, at + 2)[0]
        end = at + 2 + length
        if length < 2 or end > len(data):
            raise NotAPicture("The picture file is damaged.")
        body = data[at + 4:end]
        if marker in _JPEG_FRAMES:
            height, width = struct.unpack_from(">HH", body, 1)
            if size not in (None, (width, height)):
                raise NotAPicture("The picture file is damaged.")
            size = (width, height)
        if marker == 0xDA:
            following = _NEXT_MARKER.search(data, end)
            if size is None or following is None:
                raise NotAPicture("The picture file is damaged or cut off.")
            end, scanned = following.start(), True
        if marker in _JPEG_KEPT:
            kept.append(data[at:end])
        elif marker == 0xE0 and body.startswith(b"JFIF\0") and len(body) >= 12:
            kept.append(b"\xff\xe0\0\x10" + body[:12] + b"\0\0")  # without a small preview
        elif marker == 0xEE and body.startswith(b"Adobe") and len(body) >= 12:
            kept.append(b"\xff\xee\0\x0e" + body[:12])
        at = end
    if not scanned:
        raise NotAPicture("The picture file is empty.")
    return Picture(b"".join(kept) + b"\xff\xd9", "image/jpeg", *size)


def _read_webp(data: bytes) -> Picture:
    end = 8 + struct.unpack_from("<I", data, 4)[0]
    if end > len(data):
        raise NotAPicture("The picture file is cut off.")
    chunks, at, size, canvas = [], 12, None, None
    while at + 8 <= end:
        kind, length = struct.unpack_from("<4sI", data, at)
        body = data[at + 8:at + 8 + length]
        if len(body) != length or at + 8 + length > end:
            raise NotAPicture("The picture file is damaged.")
        at += 8 + length + length % 2
        if kind in (b"ANIM", b"ANMF"):
            raise NotAPicture("Moving pictures do not work here.")
        if kind == b"VP8X":
            if length != 10:
                raise NotAPicture("The picture file is damaged.")
            canvas = tuple(int.from_bytes(body[i:i + 3], "little") + 1 for i in (4, 7))
            # Without the marks for what is dropped here: colour profile, EXIF, XMP.
            body = bytes([body[0] & ~0x2C]) + body[1:]
        elif kind == b"VP8 ":
            if body[3:6] != b"\x9d\x01\x2a":
                raise NotAPicture("The picture file is damaged.")
            size = tuple(side & 0x3FFF for side in struct.unpack_from("<HH", body, 6))
        elif kind == b"VP8L":
            if body[0] != 0x2F:
                raise NotAPicture("The picture file is damaged.")
            bits = struct.unpack_from("<I", body, 1)[0]
            size = ((bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1)
        elif kind != b"ALPH":
            continue
        chunks.append(struct.pack("<4sI", kind, length) + body + b"\0" * (length % 2))
    if size is None or canvas not in (None, size):
        raise NotAPicture("The picture file is damaged.")
    inside = b"WEBP" + b"".join(chunks)
    return Picture(b"RIFF" + struct.pack("<I", len(inside)) + inside, "image/webp", *size)


# --- the files and what they belong to ----------------------------------------


class Shelf:
    """Picture files named after their content, and what each one shows.

    Safe from every thread. At most one picture of a thing is shown at a time.
    """

    _ENDINGS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}

    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.folder / "pictures.db", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock, self._db:
            self._db.execute("""
            CREATE TABLE IF NOT EXISTS links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                object TEXT NOT NULL,
                name TEXT NOT NULL,
                hash TEXT NOT NULL,
                content_type TEXT NOT NULL,
                width INTEGER NOT NULL,
                height INTEGER NOT NULL,
                source TEXT NOT NULL,
                prompt TEXT NOT NULL DEFAULT '',
                from_secrets INTEGER NOT NULL,
                secret INTEGER NOT NULL,
                shown INTEGER NOT NULL
            )""")
            self._db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS one_shown ON links (object) WHERE shown"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            # What had a picture for the players. After that, nothing appears by itself.
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS had_one "
                "(object TEXT, name TEXT, PRIMARY KEY (object, name))"
            )

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _path(self, row) -> Path:
        return self.folder / f"{row['hash']}.{self._ENDINGS[row['content_type']]}"

    def add(self, thing: Thing, picture: Picture, *, source: str, prompt: str = "",
            from_secrets: bool = False, secret: bool, show: bool,
            only_first: bool = False) -> tuple[int, bool]:
        """Keep a picture. ``only_first``: show it only if there never was another."""
        digest = hashlib.sha256(picture.data).hexdigest()
        row = {"hash": digest, "content_type": picture.content_type}
        with self._lock:
            path = self._path(row)
            temporary = path.with_suffix(".tmp")
            temporary.write_bytes(picture.data)
            temporary.replace(path)
            show = show and not (only_first and self.had_one(thing))
            with self._db:
                link = self._db.execute(
                    "INSERT INTO links (object, name, hash, content_type, width, height, "
                    "source, prompt, from_secrets, secret, shown) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
                    (thing.object, thing.name, digest, picture.content_type, picture.width,
                     picture.height, source, prompt, int(from_secrets), int(secret)),
                ).lastrowid
                if show:
                    self._show(link, thing)
                elif not secret:
                    self._remember(thing)
            return link, show

    def _remember(self, thing: Thing) -> None:
        self._db.execute("INSERT OR IGNORE INTO had_one VALUES (?, ?)", _same(thing))

    def _show(self, link: int, thing: Thing) -> None:
        self._remember(thing)
        self._db.execute("UPDATE links SET shown=0 WHERE object=?", (thing.object,))
        # Once shown it is no secret any more, even when it is taken back.
        self._db.execute(
            "UPDATE links SET shown=1, secret=0, name=? WHERE id=?", (thing.name, link)
        )

    def show(self, link: int, thing: Thing) -> None:
        with self._lock, self._db:
            self._show(link, thing)

    def hide(self, link: int) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE links SET shown=0 WHERE id=?", (link,))

    def remove(self, link: int) -> None:
        with self._lock:
            row = self.get(link)
            if row is None:
                return
            with self._db:
                self._db.execute("DELETE FROM links WHERE id=?", (link,))
            if not self._rows("SELECT 1 FROM links WHERE hash=?", row["hash"]):
                self._path(row).unlink(missing_ok=True)

    def forget_turns(self, told) -> None:
        """Remove the pictures of every turn that is not in ``told``."""
        with self._lock:
            gone = {row["object"] for row in self._rows(
                "SELECT object FROM links UNION SELECT object FROM had_one")
                if row["object"].startswith("turn:")} - set(told)
            for key in gone:
                for row in self._rows("SELECT id FROM links WHERE object=?", key):
                    self.remove(row["id"])
                with self._db:
                    self._db.execute("DELETE FROM had_one WHERE object=?", (key,))

    def of_turns(self, *, everything: bool) -> dict[str, dict]:
        """One picture for each turn: the shown one, or else the newest."""
        rows = self._rows(
            "SELECT * FROM links WHERE object LIKE 'turn:%' AND NOT secret AND (shown OR ?) "
            "ORDER BY shown, id", everything)
        return {row["object"]: row for row in rows}

    def _rows(self, query: str, *values) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._db.execute(query, values)]

    def get(self, link: int) -> dict | None:
        rows = self._rows("SELECT * FROM links WHERE id=?", link)
        return rows[0] if rows else None

    def all(self) -> list[dict]:
        return self._rows("SELECT * FROM links ORDER BY id DESC")

    def shown(self) -> dict[str, dict]:
        return {row["object"]: row for row in self._rows("SELECT * FROM links WHERE shown")}

    def had_one(self, thing: Thing) -> bool:
        return bool(self._rows("SELECT 1 FROM had_one WHERE object=? AND name=?", *_same(thing)))

    def open(self, digest: str, *, everything: bool) -> tuple[bytes, str, bool] | None:
        """The bytes, their type, and whether players may see them."""
        with self._lock:
            rows = self._rows(
                "SELECT * FROM links WHERE hash=? ORDER BY shown DESC LIMIT 1", digest
            )
            if not rows or not (everything or rows[0]["shown"]):
                return None
            try:
                data = self._path(rows[0]).read_bytes()
            except OSError:
                return None
            return data, rows[0]["content_type"], bool(rows[0]["shown"])

    def settings(self) -> dict:
        saved = {r["key"]: json.loads(r["value"]) for r in self._rows("SELECT * FROM settings")}
        return {**DEFAULTS, **saved}

    def change_settings(self, changes: dict) -> None:
        with self._lock, self._db:
            for key, value in changes.items():
                self._db.execute(
                    "INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value))
                )


# --- what can have a picture --------------------------------------------------


@dataclass
class Thing:
    """``object`` is ``character:3``, ``place:the old mill``, ``note:5`` or ``turn:`` with
    the key of its telling.

    ``name`` is what the campaign calls it now. A picture shown under another name
    waits for the GM: after an undo the number may belong to somebody else.
    """

    object: str
    name: str
    label: str
    known: bool  # the players know that it exists
    visible: bool  # its picture belongs on the players' page now


def _place(name) -> str:
    return "place:" + " ".join(str(name).split()).casefold()


def _lasting(key: str) -> bool:
    """A number may go to somebody else. A place is its name, and a turn's key is its own."""
    return key.startswith(("place:", "turn:"))


def _same(thing: Thing) -> tuple[str, str]:
    return thing.object, "" if _lasting(thing.object) else thing.name


def _renamed(thing: Thing, row: dict) -> bool:
    return not _lasting(thing.object) and thing.name != row["name"]


def _tellings(db) -> dict[str, int]:
    """The turns that are part of the story, with the line that tells each."""
    return {f"turn:{row['key']}": row["log_id"]
            for row in db.execute("SELECT key, log_id FROM table_tellings")}


def _newest_telling(db):
    """Only what a storyteller told: "Tess waits." is no scene."""
    return db.execute(
        "SELECT key, place, story, actor_id FROM table_tellings "
        "JOIN table_turns ON table_turns.id = turn_id WHERE model != '' "
        "ORDER BY turn_id DESC LIMIT 1"
    ).fetchone()


def _newest_turn(db) -> Thing | None:
    row = _newest_telling(db)
    # Not visible beside the story: its picture belongs inside it.
    return row and Thing(f"turn:{row['key']}", row["place"], "The last turn", True, False)


def _current_place(db) -> Thing | None:
    name = world_value(db, "location", "")
    name = name.strip() if isinstance(name, str) else ""
    return Thing(_place(name), name, name, True, True) if name else None


def _things(db) -> dict[str, Thing]:
    """Everything that can have a picture, the current place first."""
    scene = store.load_scene(db)
    things = {}
    for number, name in enumerate([scene.location, *scene.exits]):
        if name.strip():
            things.setdefault(
                _place(name), Thing(_place(name), name, name, True, number == 0)
            )
    if turn := _newest_turn(db):
        things[turn.object] = turn
    for person in scene.people:
        key = f"character:{person.id}"
        things[key] = Thing(key, person.sheet_name, person.name, person.seen, person.visible)
    for note in scene.notes:
        key, public = f"note:{note['id']}", bool(note["public"])
        title = note["title"] or "Handout"
        things[key] = Thing(key, title, title, public, public)
    return things


# --- describing a picture -----------------------------------------------------


def _tasteful(text, limit: int) -> str:
    """Campaign text without sentences that have no business in a picture."""
    text = " ".join(str(text or "").split())
    sentences = re.split(r"(?<=[.!?])\s+", text)
    text = " ".join(s for s in sentences if not _SEXUAL.search(s))
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " …"


def _refuse_sexual(text: str) -> None:
    found = _SEXUAL.search(text)
    if found:
        raise Refused(f"Pictures at this table stay tasteful. Please leave out “{found[0]}”.")


def _arrival(db, place: Thing) -> str:
    """The story of coming here. Empty when the GM moved the party by hand, because
    the latest stories may then be about another place."""
    for row in db.execute(
        "SELECT outcome, story FROM table_turns WHERE status='done' ORDER BY id DESC"
    ):
        if moved := json.loads(row["outcome"]).get("move_to"):
            return row["story"] if _place(moved) == place.object else ""
    return ""


def _creature(person: store.Person) -> bool:
    """By the name alone. Going by "enemy" would give away who is one in secret."""
    return any(word in _CREATURES for word in re.findall(r"[a-z]+", person.sheet_name.casefold()))


def _without_name(text: str, person: store.Person) -> str:
    """The model would paint a name across the picture as a title."""
    if _creature(person):
        return text
    first = person.sheet_name.split()[:1]
    # Words such as "old" or "captain" may well describe somebody.
    first = [w for w in first if len(w) > 2 and w.casefold() not in store._TITLES]
    for name in filter(str.strip, (person.name, person.sheet_name, *first)):
        text = re.sub(rf"\b{re.escape(name)}\b", "this person", text)
    return text


def _own(person: store.Person) -> bool:
    """A player's own character. A companion's sheet is the GM's, whoever plays them."""
    return person.player and not person.companion


def _sheet_looks(person: store.Person, clean: Callable, limit: int) -> str:
    """Each field is cleaned alone, so that a word in one does not cost the others."""
    fields = (clean(person.data[k], limit) for k in _LOOKS if person.data.get(k))
    return ", ".join(filter(None, fields))


def _calm(text, limit: int) -> str:
    """What can be seen in a text: no speech, no questions and no gore."""
    text = " ".join(_SPEECH.sub(" ", part) for part in str(text or "").splitlines())
    text = " ".join(text.split())
    return _tasteful(" ".join(
        s for s in re.split(r"(?<=[.!?])\s+", text)
        if not s.endswith("?") and not _GORE.search(s)), limit)


def _a(noun: str) -> str:
    return f"{'an' if noun[:1] in 'aeiou' else 'a'} {noun}"


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:].rstrip(".")


def _listed(parts: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(parts[:-1]), *parts[-1:]]))


def _plain_place(name: str) -> str:
    """"The Wick and Barrel inn" is an "inn": the name would become a shop sign."""
    words = name.split()
    plain = [w for w in words if w.islower() and w not in ("a", "an", "and", "of", "the")]
    # "Lake Vell", but "Thornwatch Keep".
    sort = [w.casefold() for w in words if re.fullmatch(
        "castle|fort|house|isle|lake|mount|port|river|temple|tower", w, re.IGNORECASE)]
    return " ".join(plain or sort[:1] or [w.casefold() for w in words[1:]][-1:]) or "place"


def _names(person: store.Person) -> list[str]:
    """What a story may call somebody."""
    first = person.sheet_name.split()[:1]
    if _creature(person) or first and (len(first[0]) < 3 or first[0].casefold() in store._TITLES):
        first = []
    return [name for name in (person.name, person.sheet_name, *first) if name.strip()]


def _named(person: store.Person, story: str) -> bool:
    return any(re.search(rf"\b{re.escape(name)}\b", story, re.IGNORECASE if _creature(person) else 0)
               for name in _names(person))


def _kind(person: store.Person, told: list[str], strangers: list[store.Person]) -> str:
    """What the players know somebody to be, never what the GM's notes or the sheet say.

    ``told`` is what they read and wrote, the newest last. A story often says "the goblin" of
    somebody it also names, which is clear when it names none of the other ``strangers``.
    """
    if _creature(person):
        return person.sheet_name.casefold()
    # "Keeper of the goblin king" is neither a goblin nor a king.
    known = re.split(r"[,.;:!?]|\b(?:of|for|to|from|with|who|that|by)\b", person.public)[0]
    if found := re.search(rf"\b{_KIND}\b(?!['’]s)", known, re.IGNORECASE):
        return found[0].casefold()
    if re.match(r"(keeps|runs|owns)\b.*\b(inn|tavern)\b", person.public, re.IGNORECASE):
        return "innkeeper"
    names = "|".join(map(re.escape, _names(person)))
    said = re.compile(rf"\b(?:{names}),? (?:is )?(?:the|an?) (?:\w+ )?({_KIND})\b"
                      rf"|\b({_KIND}),? (?:named |called )?(?:{names})\b")
    for text in reversed(told):
        if found := said.search(text):
            return (found[1] or found[2]).casefold()
        if [p for p in strangers if _named(p, text)] == [person]:
            kinds = set(re.findall(rf"\bthe (?:\w+ )?({_KIND})\b", text.casefold()))
            if len(kinds := kinds & (_CREATURES | {"creature"})) == 1:
                return kinds.pop()
    return "companion" if person.companion else "stranger"


def _hero(person: store.Person, *fields: str) -> str:
    """Race and class in plain words."""
    words = " ".join(_tasteful(
        person.data.get(field) or person.data.get(f"char_{field}"), 40) for field in fields)
    return " ".join(re.findall(r"[^\W\d_][\w'-]*", words)).casefold() or "adventurer"


def _call_heroes(heroes: list[store.Person], cloaks: dict[int, str]) -> dict[int, str]:
    """By class, or by race and class, or by the cloak too: what tells them apart."""
    called = {}
    for fields in (("class",), ("race", "class")):
        words = {p.id: _hero(p, *fields) for p in heroes}
        for number, word in words.items():
            if list(words.values()).count(word) == 1:
                called.setdefault(number, word)
    return {p.id: f"{_hero(p, 'race', 'class')} in the {cloaks[p.id]} cloak" for p in heroes} | called


def _hero_looks(person: store.Person, called: str, cloak: str) -> str:
    """"an elf rogue in leather armor with a shortsword, red hair"."""
    looks = [_calm(person.data.get(key), 150) for key in _LOOKS if key not in ("race", "class", "char_class")]
    looks = [f"{text} years old" if text.isdigit() else text for text in looks if text]
    looks.append(_calm(re.sub(r"^Once an? [^.]*\.", "", person.public), 200))  # their trade before
    looks = [_lower(text) for text in looks if text]
    text = _a(_hero(person, "race", "class"))
    armor = next((i["name"] for i in person.items if re.search(r"\b(armor|mail)\b", i["name"], re.I)), "")
    wears = [armor.casefold()] if armor else []
    if "cloak" in called or not looks:
        wears.append(f"a {cloak} cloak")
    if wears:
        text += " in " + _listed(wears)
    if weapon := next(iter(person.weapons), ""):
        text += " with " + _a(weapon.casefold())
    return _grown_up(", ".join([text, *looks]))


def _grown_up(looks: str) -> str:
    """Halflings and gnomes, or they are drawn as children."""
    if not (found := _SMALL_FOLK.search(looks)):
        return looks
    return f"{looks[:found.start()]}grown-up {looks[found.start():]}, with an adult face and half as tall as the others"


def _without_you(story: str, actor: str) -> str:
    """Tell a story for the acting hero as one about them. Else the viewer is the hero."""
    def sentence(text: str) -> str:
        mentioned = False

        def third(found) -> str:
            nonlocal mentioned
            word = " ".join(found[0].casefold().replace("’", "'").split())
            again, mentioned = mentioned, True
            return "their" if again and word == "your" else _YOU[word].format(f"the {actor}")

        return re.sub(r"\b(you(?:['’](?:re|ve|ll|d)|\s+(?:are|have|were)|rself|rs?)?)\b", third, text,
                      flags=re.IGNORECASE)

    return " ".join(map(sentence, re.split(r"(?<=[.!?])\s+", story)))


def _describe_turn(db, thing: Thing, scene: store.Scene) -> list[str]:
    """One moment, from the story and from what everybody knows of the people in it."""
    turn = _newest_telling(db)
    if turn is None or thing.object != f"turn:{turn['key']}":
        raise CannotDraw("The story has gone on since then.")
    told = [line["message"] for line in scene.lines] + [
        f"{row['action']}\n{row['story']}" for row in db.execute(
            "SELECT COALESCE(json_extract(outcome, '$.does'), action) AS action, story "
            "FROM (SELECT * FROM table_turns WHERE status='done' "
            "ORDER BY id DESC LIMIT 40) ORDER BY id")]
    party = [person for person in scene.people if person.party]
    others = [p for p in scene.visible if not p.party and _named(p, turn["story"])][:MAX_OTHERS]
    cloaks = {person.id: _CLOAKS[at % len(_CLOAKS)] for at, person in enumerate(party)}
    called = _call_heroes([person for person in party if _own(person)], cloaks)
    known = [person for person in scene.people if person.seen and person.id not in called]
    called |= {p.id: _kind(p, told, known) for p in known}
    names = {}
    for person in scene.people:
        for name in _names(person) if person.seen else ():
            names.setdefault(name, f"the {called[person.id]}")
    here, plain = turn["place"], _plain_place(turn["place"])
    proper = re.sub(r"^[Tt]he |( [a-z]+)+$", "", here)  # "Wick and Barrel"
    names |= {name: f"the {plain}" for name in (here, re.sub(r"^[Tt]he ", "", here), proper)
              if re.search("[A-Z]", name)}
    pattern = "|".join(map(re.escape, sorted(names, key=len, reverse=True))) or "(?!)"

    def anonymous(text: str) -> str:
        text = re.sub(rf"\b(?:[Tt]he )?({pattern})\b", lambda found: names[found[1]], text)
        text = re.sub(rf"\b({_KIND}),? the \1\b,?", r"\1", text)  # "a goblin, Snikket,"
        text = _SEXUAL.sub("", text)  # in a name or a thing
        return re.sub(r"(?:^|(?<=[.!?] ))[a-z]", lambda found: found[0].upper(), text)

    place = store.find_place(db, here)
    looks = place and _calm(store.public_text(db, "place", place["object_id"]), 400)
    looks = looks or _INDOORS.sub("inside ", _a(plain))
    lines = ["One scene in a fantasy world, seen from a little distance.",
             f"The place: {looks.rstrip('.')}."]
    heroes = [
        _hero_looks(p, called[p.id], cloaks[p.id]) if _own(p)
        else _other_looks(p, called[p.id]) + ("" if p.public else f" in a {cloaks[p.id]} cloak")
        for p in party]
    heroes = [looks + _lying(p) for looks, p in zip(heroes, party)]
    if len(heroes) > 1:
        many = _NUMBERS[len(heroes)] if len(heroes) < len(_NUMBERS) else str(len(heroes))
        lines.append(f"{many} adventurers are in view, each only once: {'; '.join(heroes)}.")
    elif heroes:
        lines.append(f"One adventurer is in view: {heroes[0]}.")
    if others:
        lines.append("Also in view: " + "; ".join(
            _other_looks(p, called[p.id]) + _lying(p) for p in others) + ".")
    story, actor = _calm(turn["story"], 900), called.get(turn["actor_id"])
    lines.append(_without_you(story, actor) if actor else story)
    return [anonymous(line) for line in lines]


def _lying(person: store.Person) -> str:
    out = any(c["name"] == "unconscious" for c in person.state.get("conditions") or [])
    return ", lying still on the ground with closed eyes" if person.down or out else ""


def _other_looks(person: store.Person, kind: str) -> str:
    """Their public text, which often says the kind already: "A goblin with one ear."."""
    text = _lower(_calm(person.public, 200))
    if len(text.split()) < 3:
        return _grown_up(_a(kind))
    if re.search(rf"\b{re.escape(kind)}\b", text, re.IGNORECASE):
        return _grown_up(text)
    return _grown_up(_a(kind) + (" who " if re.match(r"\w+s\b", text) else ", ") + text)  # "keeps the inn"


def describe(db, thing: Thing, *, style: str, words: str = "", secrets: bool = False) -> str:
    """The text a picture is drawn from. Without ``secrets``, public text only."""
    kind, _, ref = thing.object.partition(":")
    scene = store.load_scene(db)
    if not secrets and not thing.known:
        raise CannotDraw("The players do not know this yet, so it can only be drawn for the GM.")
    if _SEXUAL.search(thing.label):
        raise CannotDraw("This name does not fit a picture.")
    lines = [style]
    if words:
        lines.append(words)
    if kind == "turn":
        lines += _describe_turn(db, thing, scene)
    elif kind == "place":
        here = thing.object == _place(scene.location)
        place = scene.place if here else db.execute(
            "SELECT object_id, name, description FROM objects WHERE name=? COLLATE NOCASE",
            (thing.name,),
        ).fetchone()
        lines.append(f"A wide view of a place in a fantasy world: {thing.label}.")
        if place is not None:
            lines.append(_tasteful(store.public_text(db, "place", place["object_id"]), 900))
            if secrets:
                lines.append(_tasteful(place["description"], 900))
        if world := _tasteful(scene.world_public, 400):
            lines.append("The world around it: " + world)
        if here and (story := _tasteful(_arrival(db, thing), 900)):
            lines.append("What was told about it: " + story)
    elif kind == "character":
        person = scene.by_id(int(ref))
        if person is None:
            raise CannotDraw("This character no longer exists.")
        lines.append("A portrait of one person in a fantasy world, from the waist up, "
                     "in front of a plain, softly blurred background.")
        if _creature(person):
            lines.append(f"This is a {person.sheet_name.casefold()}.")
        about = len(lines)
        if _own(person) or secrets:
            lines.append(_sheet_looks(person, _tasteful, 500))
        lines.append(_tasteful(person.public, 700))
        if secrets:
            lines.append(_tasteful(person.data.get("notes"), 700))
        lines[about:] = [_without_name(line, person) for line in lines[about:]]
    else:
        note = next((n for n in scene.notes if str(n["id"]) == ref), None)
        if note is None:
            raise CannotDraw("This handout no longer exists.")
        lines.append(f"{thing.label}: one object from a fantasy world, seen from above, "
                     "lying on a dark wooden table.")
        lines.append(_tasteful(note["public"], 900))
        if secrets:
            lines.append(_tasteful(note["content"], 900))
    ending = PEOPLE_RULE + ("" if kind == "note" else NO_WRITING_RULE)
    if kind == "turn":
        ending = CALM_RULE + ending
    text = "\n".join(line for line in lines if line.strip())
    return text[:MAX_PROMPT - len(ending) - 1] + "\n" + ending


# --- the gateway --------------------------------------------------------------


def _url() -> str:
    return os.environ.get(URL_SETTING) or DEFAULT_URL


def _key_file() -> Path:
    return Path(os.environ.get(KEY_SETTING) or DEFAULT_KEY_FILE).expanduser()


@dataclass(frozen=True)
class Gateway:
    """The picture server. The settings are read once, the key each time."""

    url: str = field(default_factory=_url)
    key_file: Path = field(default_factory=_key_file)

    @property
    def ready(self) -> bool:
        return self.key_file.is_file()

    def draw(self, prompt: str, *, model: str, size: str) -> Picture:
        """Ask once. Runs for up to five minutes, never on the table's thread."""
        try:
            key = self.key_file.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            key = ""
        if not key or not key.isprintable():
            raise CannotDraw("There is no usable key for drawing pictures.")
        try:
            request = urllib.request.Request(
                self.url,
                data=json.dumps({
                    "model": model, "prompt": prompt, "n": 1, "size": size,
                    "response_format": "b64_json",
                }).encode(),
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            )
            with closing(open_local(request, ANSWER_SECONDS)) as answer:
                raw = answer.read(MAX_ANSWER + 1)
        except urllib.error.HTTPError as exc:
            with exc:
                raise _refusal(exc) from None
        except NotLocalError as exc:
            raise CannotDraw(str(exc), later=True) from exc
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise CannotDraw("The picture server did not answer properly.", later=True) from exc
        try:
            found = json.loads(raw)["data"][0]["b64_json"]
            return read_picture(base64.b64decode(found, validate=True))
        except (ValueError, TypeError, LookupError) as exc:
            raise CannotDraw(
                "The picture server sent something that is not a picture.") from exc


def _refusal(error: urllib.error.HTTPError) -> CannotDraw:
    if error.code in (401, 403):
        return CannotDraw("The picture server refused the key.")
    if error.code in (429, 500, 502, 503, 504):
        return CannotDraw("No machine can draw right now.", later=True)
    try:
        reason = json.loads(error.read(10_000))["error"]["message"]
    except (OSError, ValueError, LookupError, TypeError, http.client.HTTPException):
        reason = f"error {error.code}"
    return CannotDraw(f"The picture server refused the request: {str(reason)[:200]}")


# --- one table's pictures -----------------------------------------------------


@dataclass
class Job:
    id: int
    thing: Thing
    words: str
    secrets: bool
    size: str
    state: str = "waiting"  # or "drawing" or "failed"
    text: str = ""


@dataclass
class Auto:
    """What is drawn without anybody asking: only the thing that ``find`` names now."""

    find: Callable
    switch: str
    model: str
    size: str
    waits: tuple
    object: str = ""  # what is wanted, or nothing
    tries: int = 0
    due: float = 0.0
    trouble: str = ""

    def want(self, key: str, trouble: str = "") -> None:
        self.object, self.tries, self.due, self.trouble = key, 0, 0.0, trouble


class Studio:
    """Draws one picture at a time, between turns, on a thread of its own."""

    def __init__(self, table, *, clock=time.monotonic, thread: bool = True):
        self.table = weakref.proxy(table)
        self.shelf = Shelf(Path(table.data_dir) / "pictures")
        self.gateway = Gateway()
        self.clock = clock
        self._wake = threading.Condition()
        self._jobs: deque[Job] = deque()
        self._last_job = 0
        self.turn = Auto(_newest_turn, "turns", BACKGROUND_MODEL, SHAPES["scene"], TURN_WAITS)
        self.place = Auto(_current_place, "auto", BACKGROUND_MODEL, SHAPES["wide"], AUTO_WAITS)
        self._autos = (self.turn, self.place)  # who goes first
        self._gave_up: dict[str, str] = {}  # why, for each object
        self._next_request = 0.0
        self._look = self._tidy = True
        self._closed = False
        table.watch(_waker(self))
        table.at_stop(self.close)
        if thread:
            threading.Thread(target=self._run, name="table-pictures", daemon=True).start()

    def close(self) -> None:
        """End the thread soon. A picture that is being drawn is still kept."""
        with self._wake:
            self._closed = True
            self._wake.notify_all()

    # -- what there is --

    def things(self) -> dict[str, Thing]:
        return self.table.read(_things)

    def look_again(self) -> None:
        """The party may be somewhere else now, or a turn undone."""
        with self._wake:
            self._look = self._tidy = True
            self._wake.notify_all()

    def thing(self, name) -> Thing:
        things = self.things()
        if name == "scene":
            found = next((t for t in things.values()
                          if t.visible and t.object.startswith("place:")), None)
        else:
            found = things.get(name) if isinstance(name, str) else None
        if found is None:
            raise Refused("There is nothing like that to draw.", 404)
        return found

    def _between_turns(self) -> bool:
        return self.table.status in ("ready", "paused")

    def for_state(self) -> dict:
        things = self.things()
        result = {"scene": None, "people": {}, "handouts": {}}
        for key, row in self.shelf.shown().items():
            thing = things.get(key)
            if thing is None or not thing.visible or _renamed(thing, row):
                continue
            kind, _, ref = key.partition(":")
            address = "/pictures/" + row["hash"]
            if kind == "place":
                result["scene"] = address
            else:
                result["people" if kind == "character" else "handouts"][int(ref)] = address
        return result

    # -- what the GM does --

    def ask(self, thing: Thing, *, words: str, secrets: bool, shape: str) -> int:
        if not self.gateway.ready:
            raise Refused("There is no key for drawing pictures yet.", 409)
        if not secrets and not thing.known:
            raise Refused("The players do not know this yet. Draw it for the GM instead.")
        _refuse_secret_turn(thing, secrets)
        kind = thing.object.partition(":")[0]
        with self._wake:
            waiting = [job for job in self._jobs if job.state != "failed"]
            if len(waiting) >= MAX_WAITING:
                raise Refused("Enough pictures are waiting already.", 429)
            if any((j.thing.object, j.words, j.secrets) == (thing.object, words, secrets)
                   for j in waiting):
                raise Refused("This picture is already on its way.", 409)
            for job in [j for j in self._jobs
                        if j.state == "failed" and j.thing.object == thing.object]:
                self._jobs.remove(job)
            self._last_job += 1
            self._jobs.append(Job(
                self._last_job, thing, words, secrets, SHAPES[shape or DEFAULT_SHAPE[kind]]
            ))
            self._wake.notify_all()
            return self._last_job

    def forget(self, number) -> None:
        with self._wake:
            for job in list(self._jobs):
                if job.id == number and job.state != "drawing":
                    self._jobs.remove(job)

    def jobs(self) -> list[Job]:
        with self._wake:
            return list(self._jobs)

    def changed(self, *, shown: bool) -> None:
        self.table.publish("picture", {}, "all" if shown else "gm")

    # -- drawing --

    def _run(self) -> None:
        while True:
            with self._wake:
                if self._closed:
                    return
            try:
                self.step()
            except ReferenceError:
                return  # the table is gone
            except Exception:
                log.exception("Pictures: this step failed")
            with self._wake:
                if not self._closed:
                    self._wake.wait(1)

    def step(self) -> None:
        """Draw one picture if one is wanted and nobody is playing a turn."""
        self._forget_undone()  # also when nothing can be drawn
        now = self.clock()
        if not self._between_turns() or now < self._next_request:
            return
        with self._wake:
            if self._closed:
                return
            wanted = any(j.state == "waiting" for j in self._jobs)
        look = self._look or any(auto.object and now >= auto.due for auto in self._autos)
        if not wanted and not (look and self.gateway.ready):
            return
        if self.table.status == "paused" and self.table.read(_story_waits):
            self._next_request = now + LOOK_AGAIN_SECONDS
            return
        with self._wake:
            job = next((j for j in self._jobs if j.state == "waiting"), None)
            if job:
                job.state = "drawing"
        if job:
            self._draw_job(job)
        else:
            before = [auto.trouble for auto in self._autos]
            try:
                self._draw_by_itself(now)
            finally:
                if [auto.trouble for auto in self._autos] != before:
                    self.changed(shown=False)

    def _forget_undone(self) -> None:
        if self._tidy:
            self._tidy = False
            try:
                self.shelf.forget_turns(self.table.read(_tellings))
            except sqlite3.Error:
                self._tidy = True

    def _draw(self, thing: Thing, *, model: str, size: str, source: str,
              words: str = "", secrets: bool = False) -> None:
        settings = self.shelf.settings()
        try:
            prompt = self.table.read(lambda db: describe(
                db, _things(db).get(thing.object, thing),
                style=settings["style"], words=words, secrets=secrets,
            ))
        except sqlite3.Error as exc:
            self._next_request = self.clock() + LOOK_AGAIN_SECONDS
            raise Busy from exc
        self._next_request = self.clock() + SECONDS_BETWEEN
        picture = self.gateway.draw(prompt, model=model, size=size)
        # The switch may have changed meanwhile. Nothing pushes aside what the GM chose.
        show = self.shelf.settings()["show_at_once"] and not secrets and not words
        _link, shown = self.shelf.add(
            thing, picture, source=source, prompt=prompt, from_secrets=bool(secrets or words),
            secret=secrets, show=show, only_first=True,
        )
        self.changed(shown=shown)

    def _draw_job(self, job: Job) -> None:
        self.changed(shown=False)
        try:
            self._draw(job.thing, model=MODEL, size=job.size, source="drawn",
                       words=job.words, secrets=job.secrets)
        except Busy:
            job.state = "waiting"
        except CannotDraw as exc:
            job.state = "failed"
            job.text = str(exc) + (" Try again later." if exc.later else "")
        except Exception:
            job.state, job.text = "failed", "Something went wrong while drawing."
            log.exception("Pictures: drawing failed")
        else:
            with self._wake:
                self._jobs.remove(job)
            self._gave_up.pop(job.thing.object, None)
            self.look_again()
        self.changed(shown=False)

    def _draw_by_itself(self, now: float) -> None:
        """At most one request. The others are looked at again after it."""
        self._look = False
        try:
            self._look = any(self._draw_wanted(auto, now) for auto in self._autos) or self._look
        except sqlite3.Error:
            self._look = True

    def _draw_wanted(self, auto: Auto, now: float) -> bool:
        """Whether it tried to draw."""
        if not self.shelf.settings()[auto.switch]:
            auto.want("")
            return False
        thing = self.table.read(auto.find)
        if thing is None or self.shelf.had_one(thing):
            auto.want("")
            return False
        key = thing.object
        if key in self._gave_up:
            auto.want("", self._gave_up[key])
            return False
        if auto.object != key:
            auto.want(key)
        if now < auto.due:
            return False
        if auto is self.turn and self.table.is_checking():
            self._next_request = now + 1  # the story may still change a little
            return True
        try:
            self._draw(thing, model=auto.model, size=auto.size, source="auto")
            auto.want("")
        except Busy:
            pass  # it is still due
        except CannotDraw as exc:
            if not exc.later or auto.tries >= len(auto.waits):
                self._gave_up[key] = f"{exc} Ask for it yourself when you want it."
                auto.want("", self._gave_up[key])
            else:
                auto.due = self.clock() + auto.waits[auto.tries]
                auto.tries += 1
                auto.trouble = f"{exc} The table tries again by itself."
        except Exception:
            self._gave_up[key] = "Something went wrong while drawing."
            auto.want("", self._gave_up[key])
            raise
        return True


def _story_waits(db) -> bool:
    """A pause hides this from the status, but the chat model is about to be needed."""
    return bool(db.execute("SELECT 1 FROM table_turns WHERE status='pending'").fetchone())


def _waker(studio: Studio):
    found = weakref.ref(studio)

    def watcher(kind, _data, _to):
        here = found()
        if here is not None and kind == "changed":
            here.look_again()

    return watcher


_studios: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_studios_lock = threading.Lock()


def studio(table) -> Studio:
    with _studios_lock:
        if table not in _studios:
            _studios[table] = Studio(table)
        return _studios[table]


# --- addresses ----------------------------------------------------------------


def for_state(table) -> dict:
    """The pictures players may see now: ``scene``, ``people`` and ``handouts`` by id."""
    return studio(table).for_state()


def in_story(table, db, *, gm: bool = False) -> dict[int, dict]:
    """The pictures of all turns by the line that tells each: players only shown ones."""
    here = _studios.get(table)
    if here is None:
        return {}
    found, result = here.shelf.of_turns(everything=gm), {}
    for key, line in _tellings(db).items():
        if row := found.get(key):
            result[line] = {
                "address": "/pictures/" + row["hash"], "width": row["width"],
                "height": row["height"], "alt": f"The scene at {row['name'] or 'this moment'}",
            }
            if gm:
                result[line] |= {
                    "address": "/api/gm/pictures/file/" + row["hash"], "id": row["id"],
                    "shown": bool(row["shown"]),
                }
    return result


def put_in_log(table, db, lines: list[dict], *, gm: bool = False) -> None:
    """Give the lines of the story the pictures of their turns."""
    found = in_story(table, db, gm=gm)
    for line in lines:
        if line["id"] in found:
            line["picture"] = found[line["id"]]


def register(app) -> None:
    app.for_each_table(studio)
    app.route("GET", "/pictures/*", get_picture, who="any")
    # A Game Master who also plays has both cookies, and counts as a player above.
    app.route("GET", "/api/gm/pictures/file/*", get_picture, who="gm")
    app.route("GET", "/api/gm/pictures", get_list, who="gm")
    app.route("POST", "/api/gm/pictures", post_ask, who="gm")
    # Base64 makes a picture a third larger.
    app.route("POST", "/api/gm/pictures/add", post_add, who="gm", max_body=8_100_000)
    app.route("POST", "/api/gm/pictures/show", post_show, who="gm")
    app.route("POST", "/api/gm/pictures/remove", post_remove, who="gm")
    app.route("POST", "/api/gm/pictures/forget", post_forget, who="gm")
    app.route("POST", "/api/gm/pictures/settings", post_settings, who="gm")


def get_picture(request) -> Reply:
    digest = request.path_rest or ""
    found = None
    if re.fullmatch(r"[0-9a-f]{64}", digest):
        found = studio(request.table).shelf.open(digest, everything=request.seat is None)
    if found is None:
        raise Refused("There is no such picture.", 404)
    data, content_type, shown = found
    return Reply(200, data, content_type, {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cache-Control": "private, max-age=86400" if shown else "no-store",
    })


def get_list(request) -> dict:
    """What the GM page shows. Without ``secrets=1``, nothing players don't know.
    ``earlier=12`` adds the newest twelve pictures of turns before the last one."""
    here = studio(request.table)
    secrets = request.query.get("secrets") == "1"
    wanted = request.query.get("earlier", "")
    wanted = int(wanted) if re.fullmatch(r"[0-9]{1,6}", wanted) else 0
    things, told = here.table.read(lambda db: (_things(db), _tellings(db)))
    pictures, earlier, withheld, earlier_turns = [], [], 0, 0
    for row in here.shelf.all():
        thing, group = things.get(row["object"]), pictures
        if thing is None and row["object"].startswith("turn:"):
            earlier_turns += row["object"] in told
            if row["object"] not in told or earlier_turns > wanted:
                continue
            label = f"A turn at {row['name'] or 'this moment'}"
            thing, group = Thing(row["object"], row["name"], label, True, False), earlier
        known = _lasting(row["object"]) if thing is None else thing.known
        if not secrets and (row["secret"] or not known):
            withheld += 1
            continue
        renamed = thing is not None and _renamed(thing, row)
        group.append({
            "id": row["id"], "object": row["object"], "source": row["source"],
            "label": thing.label if thing else row["name"],
            "address": "/api/gm/pictures/file/" + row["hash"], "width": row["width"],
            "height": row["height"], "shown": bool(row["shown"]) and not renamed,
            "renamed": renamed,
            "prompt": row["prompt"] if secrets or not row["from_secrets"] else "",
            "secret": bool(row["secret"]), "exists": thing is not None,
        })
    jobs = [job for job in here.jobs() if secrets or not job.secrets]
    settings = here.shelf.settings()
    return {
        "can_draw": here.gateway.ready,
        "trouble": here.place.trouble if settings["auto"] else "",
        "turn_trouble": here.turn.trouble if settings["turns"] else "",
        "settings": settings,
        "things": [
            {"object": t.object, "label": t.label, "known": t.known}
            for t in things.values() if secrets or t.known
        ],
        "jobs": [
            {"id": j.id, "object": j.thing.object, "label": j.thing.label,
             "state": j.state, "text": j.text} for j in jobs
        ],
        "pictures": pictures,
        "withheld": withheld,
        "earlier": earlier,
        "earlier_turns": earlier_turns,
    }


def _text(data: dict, key: str, limit: int) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise Refused(f"“{key}” must be text.")
    value = " ".join(value.split())
    if len(value) > limit:
        raise Refused(f"Please keep it under {limit} characters.")
    return value


def _flag(data: dict, key: str, default: bool = False) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise Refused(f"“{key}” must be true or false.")
    return value


def _refuse_secret_turn(thing: Thing, secrets: bool) -> None:
    if secrets and thing.object.startswith("turn:"):
        raise Refused("The picture of a turn holds only what the players know. "
                      "Leave the secrets out.")


def post_ask(request) -> dict:
    here, data = studio(request.table), request.data
    words, shape = _text(data, "words", MAX_WORDS), data.get("shape") or ""
    _refuse_sexual(words)
    if shape and (not isinstance(shape, str) or shape not in SHAPES):
        raise Refused("There is no such shape.")
    number = here.ask(
        here.thing(data.get("object")), words=words, secrets=_flag(data, "secrets"), shape=shape
    )
    here.changed(shown=False)
    return {"job": number}


def post_add(request) -> dict:
    here, data = studio(request.table), request.data
    thing, show = here.thing(data.get("object")), _flag(data, "show")
    secrets = _flag(data, "secrets")
    _refuse_secret_turn(thing, secrets)
    try:
        raw = base64.b64decode(data.get("picture") or "", validate=True)
        picture = read_picture(raw)
    except NotAPicture as exc:
        raise Refused(str(exc)) from exc
    except (binascii.Error, TypeError, ValueError) as exc:
        raise Refused("The picture did not arrive in one piece.") from exc
    secret = not show and (secrets or not thing.known)
    link, _shown = here.shelf.add(thing, picture, source="added", secret=secret, show=show)
    here.look_again()
    here.changed(shown=show)
    return {"id": link}


def _link(here: Studio, data: dict) -> dict:
    number = data.get("id")
    row = here.shelf.get(number) if type(number) is int else None
    if row is None:
        raise Refused("This picture is gone.", 404)
    return row


def post_show(request) -> dict:
    here = studio(request.table)
    row = _link(here, request.data)
    if _flag(request.data, "shown", True):
        thing = here.things().get(row["object"])
        if thing is None and not _lasting(row["object"]):
            raise Refused("What this picture shows no longer exists.", 409)
        here.shelf.show(row["id"], thing or Thing(row["object"], row["name"], "", True, False))
    else:
        here.shelf.hide(row["id"])
    here.look_again()
    here.changed(shown=True)
    return {}


def post_remove(request) -> dict:
    here = studio(request.table)
    row = _link(here, request.data)
    here.shelf.remove(row["id"])
    here.changed(shown=bool(row["shown"]))
    return {}


def post_forget(request) -> dict:
    here = studio(request.table)
    here.forget(request.data.get("job"))
    here.changed(shown=False)
    return {}


def post_settings(request) -> dict:
    here, data, changes = studio(request.table), request.data, {}
    if "style" in data:
        style = _text(data, "style", MAX_STYLE)
        _refuse_sexual(style)
        changes["style"] = style or DEFAULT_STYLE
    for key in ("auto", "turns", "show_at_once"):
        if key in data:
            changes[key] = _flag(data, key)
    here.shelf.change_settings(changes)
    here.look_again()
    here.changed(shown=False)
    return {"settings": here.shelf.settings()}
