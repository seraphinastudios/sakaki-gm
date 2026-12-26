"""The players' page, against a small server of its own that follows docs/table-parts.md.

To try the page by hand: ``python tests/test_table_player_page.py [port]``. It prints
two invite links. Some words in an action play a certain case: refuse, waiting,
withdraw, slow, busy, whisper, fight, picture, pause, undo.
"""

import base64
import itertools
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "src" / "sakaki_gm" / "table" / "web"
POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
PAGES = ("player.html", "join.html", "waiting.html")
PICTURE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 90"><rect width="160" height="90" '
    'fill="#51606b"/><circle cx="118" cy="24" r="11" fill="#e8d9ae"/><path d="M0 62l40-22 34 '
    '20 30-14 56 22v22H0z" fill="#2c3a35"/></svg>'
)
STORY = (
    "The common room goes quiet as the stair creaks.\n\nOdile Marsh sets down a mug she has "
    "been drying for far too long. \"You are not the first to ask about the mill,\" she says, "
    "\"and I would like you to be the first to come back.\" Rain runs down the shutters, and "
    "somewhere behind the kitchen door a dog begins to growl."
)


class FakeTable:
    """Two seats, one shared log and turns that play by themselves."""

    def __init__(self, pace=0.05):
        self.pace = pace
        self.lock = threading.RLock()
        self.streams = []
        self.requests = set()
        self.tokens = {"tess": 1, "bram": 2}
        self.seats = {1: "Zoey", 2: "Avery"}
        self.ids = itertools.count(1)
        self.turns = itertools.count(1)
        self.status, self.acting = "ready", ""
        self.fight = self.scene = self.live = None
        self.seq = 0
        self.log = []
        for number in range(1, 31):
            self.add("action", "Tess Alder", f"I look behind door number {number}.")
            self.add("dice", "Dice", f"Tess Alder: WIS check (perception) — d20 {number % 20 + 1} "
                     f"+3 = {number % 20 + 4} — {'success' if number % 2 else 'failure'}")
            self.add("story", "GM", f"Door {number}. {STORY}")

    def add(self, kind, who, text, seat=None):
        self.log.append({"id": next(self.ids), "kind": kind, "who": who, "text": text, "seat": seat})

    def lines(self, seat, before=None):
        mine = [
            {key: line[key] for key in ("id", "kind", "who", "text")}
            for line in self.log
            if line["seat"] in (None, seat) and (before is None or line["id"] < before)
        ]
        return mine[-50:]

    def publish(self, kind, data, to="all"):
        with self.lock:
            self.seq += 1
            for seat, stream in self.streams:
                if to in ("all", seat):
                    stream.put((self.seq, kind, data))

    def set_status(self, status, acting=""):
        self.status, self.acting = status, acting
        self.publish("status", {"status": status, "acting": acting})

    def state(self, seat):
        tess = {
            "id": 1, "name": "Tess Alder", "class": "Rogue", "level": 2, "race": "Halfling",
            "hp": 9, "hp_max": 15, "ac": 14, "condition": "wounded",
            "abilities": {"str": 10, "dex": 17, "con": 12, "int": 13, "wis": 8, "cha": 14},
            "skills": ["Stealth", "Perception", "Sleight of Hand"],
            "items": ["Dagger", "Thieves' tools", "A letter she has not opened"],
            "spells": "", "features": "Sneak attack\nCunning action",
            "notes": "Owes Odile four silver.", "picture": self.scene, "effects": ["poisoned"],
            "companion": False,
        }
        wren = {
            **tess, "id": 5, "name": "Wren", "class": "Wizard", "hp": 7, "hp_max": 7, "ac": 12,
            "condition": "unhurt", "effects": [], "spells": "Mage hand\nLight\nSleep", "race": "Elf",
        }
        bram = {**tess, "id": 4, "name": "Bram Holt", "class": "Fighter", "condition": "unhurt", "effects": []}
        other = lambda one, player: {  # noqa: E731
            **{key: one[key] for key in ("id", "name", "condition", "picture", "effects")}, "player": player,
            "companion": False,
        }
        with self.lock:
            online = {one for one, _ in self.streams}
            return {
                "campaign": 1, "seat": {"id": seat, "name": self.seats[seat]},
                "status": self.status, "paused": self.status == "paused", "acting": self.acting, "seq": self.seq,
                "live": self.live and dict(self.live),
                "location": "The Wick and Barrel inn", "exits": ["The old mill", "The river road"],
                "place_text": "A low, smoky inn where the river road meets the forest.",
                "things": ["Long table", "Clay mugs (6)"], "doors": [{"name": "Oak door", "to": "The river road", "state": "closed"}],
                "mine": [tess, wren] if seat == 1 else [bram],
                "party": [other(bram, "Avery")] if seat == 1 else [other(tess, "Zoey"), other(wren, "Zoey")],
                "here": [
                    {"id": 3, "name": "Odile Marsh", "text": "Keeps the inn.", "condition": "unhurt",
                     "picture": None, "effects": []},
                    {"id": 6, "name": "<b>Snikket</b>", "text": "<img src=x onerror=alert(1)>",
                     "condition": "badly wounded", "picture": None, "effects": ["prone"]},
                ],
                "quests": [{"name": "The missing brother", "text": "Find Perrin before the frost."}],
                "handouts": [{"title": "Perrin's map", "picture": self.scene,
                              "text": "A river, a mill, and a cross in red ink."}],
                "known": ["The mill dog is called Bristle.", "Nobody has seen the miller for a week."],
                "seats": [{"name": name, "online": one in online} for one, name in self.seats.items()],
                "scene_picture": self.scene, "fight": self.fight, "log": self.lines(seat),
                "older_pictures": {},
            }

    def act(self, seat, data):
        text = data["text"]
        with self.lock:
            if data["request"] in self.requests:
                return 202, {}
            if self.status != "ready":
                return 409, {"error": "Another turn is being played."}
            self.requests.add(data["request"])
            name = {1: "Tess Alder", 4: "Bram Holt", 5: "Wren"}[data["character"]]
            if "refuse" in text:
                threading.Timer(0.3, self.publish, ("refused", {"text": f"{name} is down and cannot act."}, seat)).start()
                return 202, {}
            self.live = {"who": name, "text": text, "dice": [], "story": ""}
            self.set_status("thinking", name)
            self.publish("action", {"who": name, "text": text})
        threading.Thread(target=self.play, args=(seat, name, text), daemon=True).start()
        return 202, {}

    def tell(self, turn, dice):
        with self.lock:
            self.live.update(dice=dice, story="")
            self.set_status("telling", self.acting)
            self.publish("dice", {"turn": turn, "lines": dice})
        for piece in re.findall(r"\S+\s*", STORY):
            with self.lock:
                self.live["story"] += piece
                self.publish("story", {"text": piece})
            time.sleep(self.pace)

    def play(self, seat, name, text):
        turn = next(self.turns)
        dice = [f"{name}: DEX check (stealth) — d20 14 +5 = 19 — success",
                f"Snikket: attack on {name} (scimitar) — d20 6 +4 = 10 — miss"]
        if "fight" in text:
            dice += [f"Initiative: {name} strikes first, then Snikket 16, Bram Holt 11",
                     f"Bram Holt: Cure Wounds for {name} — 7 hit points back",
                     f"{name}: death save — d20 20 — back up with 1 hit point"]
        time.sleep(12 if "slow" in text else self.pace * 10)
        self.tell(turn, dice)
        if "withdraw" in text or "waiting" in text:
            with self.lock:
                self.live["story"] = ""
                self.publish("withdrawn", {})
            if "waiting" in text:
                self.set_status("waiting", name)
                time.sleep(self.pace * 80)
            self.tell(turn, dice)
        with self.lock:
            self.live["story"] = STORY
            self.publish("told", {"turn": turn, "text": STORY})
            self.live = None
            self.add("action", name, text)
            for line in dice:
                self.add("dice", "Dice", line)
            self.add("story", "GM", STORY)
            if "undo" in text:
                del self.log[-8:]
            if "whisper" in text:
                self.add("whisper", "GM", "The dog is growling at you, and only at you.", seat)
                self.publish("whisper", {"text": "The dog is growling at you, and only at you."}, seat)
            if "picture" in text:
                self.scene = "/pictures/ab12"
            if "fight" in text:
                self.fight = {"round": 2, "order": [
                    {"id": 1, "name": "Tess Alder", "now": False}, {"id": 6, "name": "Snikket", "now": False},
                    {"id": 4, "name": "Bram Holt", "now": True}, {"id": 5, "name": "Wren", "now": False},
                ]}
            self.set_status("paused" if "pause" in text else "ready")
        self.publish("changed", {})
        if "pause" in text:
            time.sleep(self.pace * 120)
            self.set_status("ready")


def handler_for(table):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def reply(self, status, body, kind="application/json", **headers):
            raw = body if isinstance(body, bytes) else (
                body if isinstance(body, str) else json.dumps(body)).encode()
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Content-Security-Policy", POLICY)
            self.send_header("Cache-Control", "no-store")
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(raw)

        @property
        def seat(self):
            found = re.search(r"seat=(\d+)", self.headers.get("Cookie", ""))
            return int(found[1]) if found and int(found[1]) in table.seats else None

        def do_GET(self):
            path, _, query = self.path.partition("?")
            if path.startswith("/static/"):
                file = WEB / Path(path).name
                return self.reply(200, file.read_bytes(), TYPES[file.suffix]) if file.is_file() else self.reply(404, {})
            if path.startswith("/join"):
                return self.reply(200, (WEB / "join.html").read_bytes(), "text/html")
            if path == "/":
                return self.reply(200, (WEB / "player.html").read_bytes(), "text/html")
            if self.seat is None:
                return self.reply(401, {"error": "Ask for a link."})
            if path == "/api/state":
                return self.reply(200, table.state(self.seat))
            if path == "/api/log":
                return self.reply(200, {"log": table.lines(self.seat, int(query.partition("=")[2]))})
            if path.startswith("/pictures/"):
                return self.reply(200, PICTURE, "image/svg+xml")
            if path == "/api/events":
                return self.stream()
            return self.reply(404, {})

        def stream(self):
            mine = (self.seat, queue.Queue())
            with table.lock:
                table.streams.append(mine)
            table.publish("changed", {})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.close_connection = True
            try:
                while True:
                    try:
                        number, kind, data = mine[1].get(timeout=2)
                        self.wfile.write(f"id: {number}\nevent: {kind}\ndata: {json.dumps(data)}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": still here\n\n")
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                with table.lock:
                    table.streams.remove(mine)
                table.publish("changed", {})

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/join":
                seat = table.tokens.pop(data["token"], None)
                if seat is None:
                    return self.reply(403, {"error": "This link was used already."})
                return self.reply(200, {}, Set_Cookie=f"seat={seat}; Path=/; HttpOnly; SameSite=Strict")
            if self.seat is None:
                return self.reply(401, {"error": "Ask for a link."})
            return self.reply(*table.act(self.seat, data))

    return Handler


# ---- The files keep the rules of the page's security policy ----


class Tags(HTMLParser):
    """Every tag of a page with its attributes, however they are written."""

    def __init__(self, text):
        super().__init__()
        self.found = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.found.append((tag, dict(attrs)))


def broken_rules(text):
    """What the security policy would block, or what is not the table's own file."""
    broken = []
    for tag, attrs in Tags(text).found:
        if tag == "style" or (tag == "script" and not attrs.get("src")):
            broken.append(tag)
        broken += [name for name in attrs if name == "style" or name.startswith("on")]
        for address in filter(None, (attrs.get("src"), attrs.get("href"))):
            own = address.startswith("/static/") and (WEB / address.removeprefix("/static/")).is_file()
            if not own and address != "/":
                broken.append(address)
    return broken


@pytest.mark.parametrize("name", PAGES)
def test_pages_hold_no_inline_code_and_load_only_the_tables_own_files(name):
    assert broken_rules((WEB / name).read_text(encoding="utf-8")) == []


def test_the_check_of_the_pages_finds_what_it_looks_for():
    bad = ("<SCRIPT>1</SCRIPT><Style></Style><p STYLE='a' onClick=1><a href='javascript:1'>"
           "<script src=//x.test/a.js></script><script src='/static/missing.js'></script>")
    assert broken_rules(bad) == [
        "script", "style", "style", "onclick", "javascript:1", "//x.test/a.js", "/static/missing.js"]


@pytest.mark.parametrize("name", ["player.js", "join.js", "player.css", "waiting.js", "making.js", "joining.js", "making.css"])
def test_code_never_writes_html_or_reaches_outside(name):
    text = (WEB / name).read_text(encoding="utf-8")
    for word in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                 "new Function", "DOMParser", "://", "@import", "url("):
        assert word not in text


def test_every_id_the_code_asks_for_is_in_its_page():
    for script, page in (("player.js", "player.html"), ("join.js", "join.html"),
                         ("waiting.js", "waiting.html")):
        code = (WEB / script).read_text(encoding="utf-8")
        ids = set(re.findall(r"(?:\$|getElementById)\(\"([\w-]+)\"\)", code))
        assert ids
        assert ids <= set(re.findall(r"\sid=\"([\w-]+)\"", (WEB / page).read_text(encoding="utf-8")))


# ---- The page's own logic, run by node ----


def program(*names):
    found = next(filter(None, map(shutil.which, names)), None)
    if not found:
        assert not os.environ.get("CI"), f"CI must have one of {names}"
        pytest.skip(f"{names[0]} is not installed")
    return found


def run(expression):
    node = program("node")
    code = (
        f"const p = require({json.dumps(str(WEB / 'player.js'))});"
        "const tess = {id: 1, name: 'Tess'}, wren = {id: 5, name: 'Wren'};"
        "const line = (id, kind = 'story', text = 'x', who = 'GM') => ({id, kind, who, text});"
        "const many = (from, to) => Array.from({length: to - from + 1}, (_, i) => line(from + i));"
        "const play = (events, live = null) => events.reduce((l, [k, d]) => p.step(l, k, d), live);"
        f"console.log(JSON.stringify({expression}))"
    )
    done = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


START = "['action', {who: 'Tess', text: 'I  hide'}], ['dice', {turn: 3, lines: ['a', 'b']}]"


def test_dice_of_the_same_turn_never_show_twice():
    live = run(f"play([{START}, ['dice', {{turn: 3, lines: ['a', 'b']}}]])")
    assert live["dice"] == ["a", "b"]
    assert live["text"] == "I  hide"


def test_dice_after_a_finished_story_start_a_turn_nobody_typed():
    live = run(f"play([{START}, ['told', {{turn: 3, text: 'All.'}}], ['dice', {{turn: 4, lines: ['c']}}]])")
    assert (live["who"], live["text"], live["dice"], live["story"]) == ("", "", ["c"], "")


def test_pieces_are_withdrawn_and_replaced_by_the_whole_story():
    pieces = "['story', {text: 'One '}], ['story', {text: 'two'}]"
    assert run(f"play([{START}, {pieces}]).story") == "One two"
    assert run(f"play([{START}, {pieces}, ['withdrawn', {{}}]]).story") == ""
    live = run(f"play([{START}, {pieces}, ['withdrawn', {{}}], {pieces}, ['told', {{turn: 3, text: 'All.'}}]])")
    assert (live["story"], live["done"], live["dice"]) == ("All.", True, ["a", "b"])
    assert run("play([['withdrawn', {}]])") is None


def test_a_story_is_put_right_in_its_place():
    told = "['told', {turn: 3, text: 'A key. A nod.'}], ['corrected', {turn: 3, text: 'A look. A nod.'}]"
    live = run(f"play([{START}, {told}])")
    assert (live["story"], live["done"]) == ("A look. A nod.", True)
    assert run("play([['corrected', {turn: 3, text: 'A look.'}]])") is None


def test_an_unfinished_turn_goes_on_from_the_state():
    state = "{live: {who: 'Tess', text: 'I hide', dice: ['a'], story: 'One '}, log: [line(1)]}"
    live = run(f"play([['story', {{text: 'two'}}]], p.unfinished({state}))")
    assert (live["who"], live["dice"], live["story"]) == ("Tess", ["a"], "One two")
    assert run("p.unfinished({live: null, log: []})") is None


def test_a_turn_that_is_already_in_the_log_is_not_shown_twice():
    state = "{live: {who: 'Tess', text: 'I hide', dice: [], story: 'All.'}, log: [line(8, 'story', 'All.')]}"
    assert run(f"p.unfinished({state})") is None


def test_older_lines_stay_only_without_a_hole():
    joined = run("p.mergeLog(many(1, 60), many(20, 69)).lines.map((l) => l.id)")
    assert joined == list(range(1, 70))
    assert run("p.mergeLog(many(1, 60), many(80, 129)).lines.map((l) => l.id)") == list(range(80, 130))


def test_older_lines_have_the_pictures_that_the_state_names():
    old = "many(1, 60).map((l) => ({...l, picture: 'old'}))"
    lines = run(f"p.mergeLog({old}, many(20, 69), 3, {{5: 'new'}}).lines")
    assert {line["id"]: line["picture"] for line in lines if "picture" in line} == {
        1: "old", 2: "old", 5: "new"}  # nothing was asked about the first two


def test_an_undone_turn_leaves_the_story():
    again = "many(97, 146).map((l) => ({...l, text: 'new'}))"
    assert run(f"p.mergeLog(many(51, 100), {again}).lines.map((l) => l.id)") == list(range(97, 147))
    assert run("p.mergeLog(many(1, 60), many(8, 57)).lines.map((l) => l.id)") == list(range(1, 58))
    assert run("p.mergeLog(many(1, 9), many(1, 5))") == {
        "lines": run("many(1, 5)"), "more": False}


def test_the_engines_dice_lines_are_understood():
    from sakaki_gm.table.rules import dice_line

    roll = {"character": "Tess", "label": "STR check", "d20": 14, "bonus": -1, "total": 13,
            "success": True, "weapon": "", "damage": 0, "damage_type": "", "critical": False, "kind": "ability",
            "target": "Snikket"}
    hit = {**roll, "label": "attack on Snikket (dagger)", "kind": "attack", "damage": 6,
           "damage_type": "piercing", "critical": True}
    check = run(f"p.readDice({json.dumps(dice_line(roll))})")
    assert check.pop("what").startswith("Tess: STR check")
    assert check == {"sum": "d20 14 -1", "total": "13", "result": "success", "won": True}
    attack = run(f"p.readDice({json.dumps(dice_line(hit))})")
    assert attack["result"] == "critical hit, 6 piercing damage"
    assert run(f"p.readDice({json.dumps(dice_line({**hit, 'success': False}))})")["won"] is False
    assert run("p.readDice('Something else')") is None


@pytest.mark.parametrize(("line", "parts"), [
    ("Tess: death save — d20 9 — failure", ("Tess: death save", "d20 9", "9", "failure", False)),
    ("Tess: death save — d20 20 — back up with 1 hit point",
     ("Tess: death save", "d20 20", "20", "back up with 1 hit point", True)),
    ("Tess: attack on Bo (dagger) — d20 9 (9 and 14, disadvantage) +5 +2 (blessed) = 16 — hit, 4 damage",
     ("Tess: attack on Bo (dagger)", "d20 9 (9 and 14, disadvantage) +5 +2 (blessed)", "16", "hit, 4 damage", True)),
    ("Bo: DEX saving throw against Fireball — helpless — failure, 20 fire damage",
     ("Bo: DEX saving throw against Fireball", "helpless", "", "failure, 20 fire damage", False)),
    ("Bram: Cure Wounds for Tess — 7 hit points back", ("Bram: Cure Wounds for Tess", "", "", "7 hit points back", None)),
])
def test_dice_lines_of_fights_and_magic_are_understood(line, parts):
    assert tuple(run(f"p.readDice({json.dumps(line)})")[key]
                 for key in ("what", "sum", "total", "result", "won")) == parts


def test_in_a_fight_only_the_one_whose_turn_it_is_can_act():
    def why(me, now):
        return run(f"p.whyNot({{online: true, length: 5, me: {me}, state: {{status: 'ready', mine: [tess, wren], "
                   f"fight: {{round: 1, order: [{{...tess, now: {now} === 1}}, {{...wren, now: {now} === 5}}, "
                   f"{{id: 4, name: 'Bram', now: {now} === 4}}]}}}}}})")

    assert why("tess", 1) == ""
    assert why("tess", 0) == ""
    assert "Choose Wren" in why("tess", 5)
    assert why("tess", 4) == "It is Bram’s turn. Tess has to wait. You can write ahead."


def test_sending_waits_with_a_plain_reason():
    now = "{online: true, sending: false, slow: false, length: 5, state: {mine: [{}], acting: 'Tess', status: %r}}"
    assert run(f"p.whyNot({now % 'ready'})") == ""
    reasons = [run(f"p.whyNot({now % status})") for status in ("thinking", "telling", "waiting", "paused")]
    assert all(reasons) and len(set(reasons)) == 4
    assert "connection" in run(f"p.whyNot({{...{now % 'ready'}, online: false}})")
    assert "1000" in run(f"p.whyNot({{...{now % 'ready'}, length: 1001}})")


def test_a_sent_text_comes_back_when_it_never_became_a_turn():
    sent = "{text: 'I  hide', who: 'Tess', after: 7, at: 0}"
    saved = "[line(8, 'action', 'I hide', 'Tess')]"
    earlier = "[line(7, 'action', 'I hide', 'Tess')]"
    assert run(f"p.fate({sent}, {{status: 'ready', log: {saved}}}, null, 9000)") == "done"
    assert run(f"p.fate({sent}, {{status: 'telling', log: {earlier}}}, null, 9000)") == "wait"
    assert run(f"p.fate({sent}, {{status: 'ready', log: {earlier}}}, null, 1000)") == "wait"
    assert run(f"p.fate({sent}, {{status: 'ready', log: {earlier}}}, null, 9000)") == "restore"
    later = "many(80, 129)"
    accepted = sent.replace("{", "{accepted: true, ")
    assert run(f"p.fate({accepted}, {{status: 'ready', log: {later}}}, null, 9000)") == "done"
    next_line = "many(8, 57)"
    assert run(f"p.fate({accepted}, {{status: 'ready', log: {next_line}}}, null, 9000)") == "restore"
    playing = "{who: 'Tess', text: 'I hide'}"
    assert run(f"p.fate({sent}, {{status: 'ready', log: {earlier}}}, {playing}, 9000)") == "wait"


# ---- The page itself, in a browser with a scripted server ----

SCRIPTED = """
const results = {};
const $ = (id) => document.getElementById(id);
const later = (ms) => new Promise((done) => setTimeout(done, ms));
const streams = [];
window.EventSource = class extends EventTarget {
  constructor() {
    super();
    streams.push(this);
    setTimeout(() => this.dispatchEvent(new Event("open")), 5);
  }
  close() { this.closed = true; }
};
const server = {
  seq: 1, posts: [], loads: 0,
  state: {campaign: 1, seat: {id: 1, name: "Zoey"}, status: "ready", acting: "", live: null, location: "Inn",
    exits: [], mine: [{id: 1, name: "Tess", hp: 5, hp_max: 5, abilities: {}}], party: [], here: [],
    quests: [], handouts: [], known: [], seats: [], scene_picture: null, fight: null, log: []},
  send(kind, data) {
    this.seq += 1;
    const event = new MessageEvent(kind, {data: JSON.stringify(data), lastEventId: String(this.seq)});
    const stream = streams[streams.length - 1];
    if (!stream.closed) stream.dispatchEvent(event);
  },
  answer: async () => ({}),
  early: 0,
  slow: 0,
  status: 200,
};
const reply = (body, status = 200) => new Response(JSON.stringify(body), {status});
window.fetch = async (address, options) => {
  if (address === "/api/act") {
    server.posts.push(JSON.parse(options.body));
    return reply(await server.answer(), 202);
  }
  server.loads += 1;
  await later(server.early);
  const now = JSON.stringify({...server.state, seq: server.seq});
  await later(server.slow || 1);
  return new Response(now, {status: server.status});
};
const write = (text) => { $("text").value = text; $("text").dispatchEvent(new Event("input")); };
const count = (text) => $("story").textContent.split(text).length - 1;
window.addEventListener("load", async () => {
  try {
    await later(100);
    await scenario();
  } catch (error) { results.error = String(error.stack); }
  const out = document.createElement("pre");
  out.id = "results";
  out.textContent = btoa(unescape(encodeURIComponent(JSON.stringify(results))));
  document.body.append(out);
});
"""


def browse(tmp_path, scenario, before="", seconds=8, page=None):
    """Plays a scenario on the player's page, or another one."""
    page = page or (WEB / "player.html").read_text(encoding="utf-8").replace(
        '<script src="/static/player.js"', '<script src="/test.js"></script><script src="/static/player.js"')
    return show(tmp_path, page, f"{SCRIPTED}\n{before}\nasync function scenario() {{ {scenario} }}", seconds)


def show(tmp_path, page, script, seconds=8):
    """What a page puts into its results in headless Chrome, whose clock runs ahead of the real one."""
    chrome = program("google-chrome", "chromium", "chromium-browser", "chrome")
    files = {"/": (page, "text/html"), "/test.js": (script, "text/javascript")}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            text, kind = files.get(self.path, ("", "text/plain"))
            if self.path.startswith("/static/"):
                file = WEB / Path(self.path).name
                text, kind = file.read_text(encoding="utf-8"), TYPES[file.suffix]
            elif self.path.startswith("/pictures/"):
                text, kind = '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="36"/>', "image/svg+xml"
            self.send_response(200)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.end_headers()
            self.wfile.write(text.encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        done = subprocess.run(
            [chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run",
             "--disable-dev-shm-usage", f"--user-data-dir={tmp_path / 'chrome'}", "--window-size=500,800",
             f"--virtual-time-budget={seconds * 1000}", "--dump-dom",
             f"http://127.0.0.1:{server.server_address[1]}/"],
            capture_output=True, text=True, timeout=60)
    finally:
        server.shutdown()
        server.server_close()
    found = re.search(r'<pre id="results">([^<]*)</pre>', done.stdout)
    assert found, done.stderr[-2000:]
    results = json.loads(base64.b64decode(found[1]))
    assert "error" not in results, results["error"]
    return results


LONG_LOG = """
  // This browser draws a frame only now and then, on a busy machine in the middle of a test.
  // The page would go to the end in it, because it heard of no scrolling before.
  window.requestAnimationFrame = (draw) => setTimeout(draw, 16);
  window.ResizeObserver = class { observe() {} };
  const picture = (name) => ({address: `/pictures/${name}`, width: 1024, height: 576, alt: "The scene at Inn"});
  server.state.log = Array.from({length: 20}, (_, i) => ({id: i + 1, who: i % 2 ? "GM" : "Tess",
    kind: i % 2 ? "story" : "action", text: `Line ${i + 1}. ` + "Rain drums on the roof. ".repeat(12)}));
  const topOf = (id) => Math.round($("log").children[id - 1].getBoundingClientRect().top);
"""


def test_a_picture_comes_under_its_own_story_and_can_be_enlarged(tmp_path):
    seen = browse(tmp_path, """
      const text = $("log").children[9].firstChild;
      server.state.log[9].picture = picture("ab");
      server.send("picture", {});
      await later(300);
      const button = $("log").children[9].lastChild;
      Object.assign(results, {pictures: document.querySelectorAll("#log img").length,
        text: $("log").children[9].firstChild === text, name: button.getAttribute("aria-label"),
        lazy: button.firstChild.loading, flat: button.offsetWidth > button.offsetHeight});
      button.click();
      Object.assign(results, {open: $("picture").open, alt: $("picture").querySelector("img").alt});
      $("picture").close();
      server.state.log[9].picture = undefined;
      server.send("picture", {});
      await later(300);
      results.after = document.querySelectorAll("#log img").length;
    """, before=LONG_LOG)
    assert seen == {"pictures": 1, "text": True, "name": "The scene at Inn: show the picture larger",
                    "lazy": "lazy", "flat": True, "open": True, "alt": "The scene at Inn", "after": 0}


def test_a_picture_does_not_move_what_somebody_reads(tmp_path):
    seen = browse(tmp_path, """
      const come = async (id) => {
        server.state.log[id - 1].picture = picture(`p${id}`);
        server.send("picture", {});
        await later(300);
      };
      const left = () => Math.round($("story").scrollHeight - $("story").scrollTop - $("story").clientHeight);
      $("story").scrollTop += topOf(11) - $("story").getBoundingClientRect().top - 5;
      await later(100);
      const before = topOf(11);
      await come(4);
      results.above = topOf(11) - before;
      await come(20);
      Object.assign(results, {below: topOf(11) - before, newest: $("newest").hidden});
      $("story").scrollTop = $("story").scrollHeight;
      await later(100);
      await come(18);
      results.end = left();
    """, before=LONG_LOG)
    assert seen == {"above": 0, "below": 0, "newest": True, "end": 0}


def test_a_hidden_picture_leaves_older_lines_and_the_large_view(tmp_path):
    seen = browse(tmp_path, """
      const images = () => document.querySelectorAll("#log img").length;
      server.state.log = server.state.log.slice(10);
      server.state.older_pictures = {4: picture("p4")};
      server.send("changed", {});
      await later(300);
      Object.assign(results, {asked: asked.at(-1), lines: $("log").childElementCount, kept: images()});
      $("log").querySelector(".enlarge").click();
      server.send("changed", {});
      await later(300);
      results.stays = $("picture").open;
      server.state.older_pictures = {};
      server.send("picture", {});
      await later(300);
      Object.assign(results, {open: $("picture").open, hidden: images()});
      server.state.older_pictures = {6: picture("p6")};
      server.send("picture", {});
      await later(300);
      results.shown = $("log").children[5].querySelectorAll("img").length;
    """, before=LONG_LOG + """
      server.state.log = Array.from({length: 60}, (_, i) => ({id: i + 1, who: "GM", kind: "story", text: `Line ${i + 1}.`}));
      server.state.log[3].picture = picture("p4");
      const asked = [], answer = window.fetch;
      window.fetch = (address, options) => { asked.push(address); return answer(address, options); };
    """)
    assert seen == {"asked": "/api/state?from=1", "lines": 60, "kept": 1, "stays": True,
                    "open": False, "hidden": 0, "shown": 1}


def test_a_picture_that_did_not_load_is_tried_again(tmp_path):
    seen = browse(tmp_path, """
      const image = () => $("log").children[19].querySelector("img");
      server.state.log[19].picture = picture("ab");
      server.send("picture", {});
      await later(300);
      image().dispatchEvent(new Event("error"));
      results.gone = image() === null;
      server.send("changed", {});
      await later(300);
      results.again = image() !== null;
    """, before=LONG_LOG)
    assert seen == {"gone": True, "again": True}


def test_a_late_picture_does_not_move_the_story_being_told(tmp_path):
    seen = browse(tmp_path, """
      const top = () => Math.round($("live").lastElementChild.lastElementChild.getBoundingClientRect().top);
      server.send("dice", {turn: 9, lines: []});
      server.send("story", {text: "The wind turns.\\n".repeat(80)});
      await later(100);
      $("story").scrollTop = $("story").scrollHeight - 2 * $("story").clientHeight;
      await later(100);
      const before = top();
      server.state.live = {who: "", text: "", dice: [], story: "The wind turns.\\n".repeat(80)};
      server.state.status = "telling";
      server.state.log[19].picture = picture("ab");
      server.send("picture", {});
      await later(300);
      Object.assign(results, {moved: top() - before, picture: document.querySelectorAll("#log img").length,
        inside: $("log").getBoundingClientRect().bottom < $("story").getBoundingClientRect().top});
      server.state.log.push({id: 21, who: "GM", kind: "story", text: server.state.live.story});
      server.state.live = null;
      const at = $("story").scrollTop;
      server.send("changed", {});
      await later(300);
      results.told = Math.round($("story").scrollTop - at);
    """, before=LONG_LOG)
    assert seen == {"moved": 0, "picture": 1, "inside": True, "told": 0}


def test_the_gms_pictures_keep_their_elements_and_earlier_turns(tmp_path):
    seen = browse(tmp_path, """
      const root = $("root"), log = $("story");
      const pictures = mountPictures(root);
      const story = Array.from({length: 10}, (_, i) => ({address: `/pictures/${i}`, alt: "A", shown: true, id: i}));
      const draw = () => { log.replaceChildren(...story.map(pictures.inStory)); return [...log.children]; };
      const first = draw();
      await later(50);
      results.kept = draw().every((node, i) => node === first[i]);
      const earlier = root.querySelectorAll("details.pic-settings")[0];
      results.title = earlier.firstChild.textContent;
      earlier.open = true;
      await later(100);
      const more = earlier.lastChild;
      const cards = () => earlier.querySelectorAll("li").length;
      Object.assign(results, {cards: cards(), more: more.hidden, show: earlier.querySelector("li button").hidden});
      more.click();
      await later(100);
      Object.assign(results, {all: cards(), end: more.hidden});
    """, before="""
      import { mountPictures } from "/static/pictures.js";
      window.fetch = async (address) => {
        const wanted = Number(new URL(address, location.href).searchParams.get("earlier"));
        const card = (id) => ({id, object: "turn:a", label: "A turn", address: `/pictures/${id}`, shown: true, exists: true});
        return reply({can_draw: true, settings: {}, things: [], jobs: [], pictures: [], withheld: 0,
          earlier: Array.from({length: Math.min(wanted, 20)}, (_, i) => card(i)), earlier_turns: 20});
      };
    """, page='<!doctype html><div id="root"></div><div id="story"></div>'
              '<script type="module" src="/test.js"></script>')
    assert seen == {"kept": True, "title": "Pictures of earlier turns: 20", "cards": 12, "more": False,
                    "show": False, "all": 20, "end": True}


def gm_page(tmp_path, scenario, state="", seconds=8, seat=""):
    """Plays a scenario on the Game Master's page, with a campaign that is empty at first."""
    return browse(tmp_path, scenario, before="""
      const gm = {seq: 1, campaign: 1, status: "ready", acting: "", live: null, paused: false, log: [],
        party: [], here: [], exits: [], known: [], quests: [], handouts: [], conditions: [],
        location: "Inn", place_text: "", world_text: "", turn: null, pending: null, fight: null,
        notice: "", %s};
      const seats = [{id: 7, name: "Avery", online: true, characters: []}%s];
      window.fetch = async (address, options) => {
        if (options.method === "POST") { server.posts.push([address, JSON.parse(options.body)]); return reply({}); }
        const path = new URL(address, location.href).pathname;
        return path.endsWith("/state") ? reply(gm) : path.endsWith("/seats") ? reply({seats})
          : path.endsWith("/campaigns") ? reply({campaigns: [], making: null, made: null}) : reply({}, 404);
      };
    """ % (state, seat), page=(WEB / "gm.html").read_text(encoding="utf-8").replace(
        '<script src="/static/gm.js"', '<script type="module" src="/test.js"></script><script src="/static/gm.js"'), seconds=seconds)


def test_a_new_owner_is_led_to_the_campaigns_and_a_whisper_is_confirmed(tmp_path):
    seen = gm_page(tmp_path, """
      const press = (box, label) => [...$(box).querySelectorAll("button")]
        .find((button) => button.textContent === label).click();
      results.first = $("story-tools").textContent;
      results.party = $("people-list").textContent.includes("Under Players");
      press("story-tools", "Choose a campaign");
      results.view = document.querySelector("main").dataset.view;
      press("story-tools", "Whisper");
      $("field-1").value = "Psst.";
      $("submit").click();
      await later(200);
      Object.assign(results, {post: server.posts[0], notice: $("notice").textContent,
        shown: !$("notice").hidden, look: $("notice").className});
      await later(9000);
      results.gone = $("notice").hidden;
    """, seconds=20)
    assert "small starter adventure" in seen["first"] and seen["party"] is False
    assert seen["view"] == "campaign"
    assert seen["post"] == ["/api/gm/whisper", {"seat": 7, "text": "Psst.", "campaign": 1}]
    assert (seen["notice"], seen["shown"], seen["look"]) == ("Avery has your message.", True, "good")
    assert seen["gone"]


def test_removing_a_player_says_what_becomes_of_the_character(tmp_path):
    seen = gm_page(tmp_path, """
      for (const name of ["Avery", "Nia"]) {
        const card = [...$("seat-list").querySelectorAll("article")].find((card) => card.textContent.includes(name));
        [...card.querySelectorAll("button")].find((button) => button.textContent.startsWith("Remove")).click();
        await later(100);
        results[name] = document.querySelector("dialog[open]").textContent;
        document.querySelector("dialog[open]").close();
      }
    """, seat=', {id: 8, name: "Nia", waiting: true, characters: []}')
    assert "at once. The character stays." in seen["Avery"] and "is gone" not in seen["Avery"]
    assert "at once, and the character is gone." in seen["Nia"] and "stays" not in seen["Nia"]


def test_the_gm_reads_whose_story_waits_and_a_dog_carries_no_bite(tmp_path):
    seen = gm_page(tmp_path, """
      Object.assign(results, {status: $("status").textContent, card: $("people-list").textContent,
        first: $("story-tools").textContent});
    """, """status: "waiting", acting: "Caryn", party: [{id: 1, name: "Nora", companion: true}],
      secret: {people: [{id: 1, name: "Nora", party: true, where: "visible", conditions: [], skills: [],
        items: ["Bite", "Red collar"], hp: 5, hp_max: 5, ac: 12}], facts: [], quests: [], notes: [],
        whispers: [], world: {}}""")
    assert seen["status"].startswith(
        "No model could tell the story for Caryn. The dice are kept. · 1 of 1 players here")
    assert "Attacks: Bite" in seen["card"] and "Carries: Red collar" in seen["card"]
    assert "starter" not in seen["first"]


def test_the_sheet_lists_a_bite_as_an_attack_and_a_long_notice_leaves_the_place_whole(tmp_path):
    seen = browse(tmp_path, """
      server.state.location = "Lighthouse";
      server.state.mine[0].items = ["Bite", "Bitter herbs"];
      server.send("changed", {});
      await later(100);
      results.blocks = [...document.querySelectorAll("#sheet .block")].map((block) => block.textContent);
      const top = (id) => $(id).getBoundingClientRect().top;
      const lines = () => Math.round($("place").offsetHeight / parseFloat(getComputedStyle($("place")).lineHeight));
      $("link").textContent = "Reconnecting…";
      results.beside = Math.abs(top("link") - top("place")) < 20;
      $("link").textContent = "Another campaign is being played right now. This page keeps looking for yours.";
      Object.assign(results, {below: top("link") >= $("place").getBoundingClientRect().bottom, lines: lines()});
    """)
    assert seen == {"blocks": ["AttacksBite", "CarriesBitter herbs"], "beside": True, "below": True, "lines": 1}


def test_a_refusal_that_comes_before_the_answer_keeps_its_reason(tmp_path):
    seen = browse(tmp_path, """
      server.answer = async () => {
        server.send("refused", {text: "Tess is down."});
        await later(200);
        return {};
      };
      write("I run");
      $("send").click();
      await later(500);
      Object.assign(results, {problem: $("problem").textContent, text: $("text").value,
        kept: localStorage.getItem("table.1.1.sent"), draft: localStorage.getItem("table.1.1.draft")});
    """)
    assert seen == {"problem": "Tess is down.", "text": "I run", "kept": None, "draft": '"I run"'}


def test_when_it_is_not_clear_what_was_meant_the_player_picks(tmp_path):
    seen = browse(tmp_path, """
      const labels = ["Tess breaks the oak table", "Tess strikes <b>Odile</b>"];
      const buttons = () => [...document.querySelectorAll("#choices button")].map((button) => button.textContent);
      const refuse = async () => { server.send("refused", {text: "Which one is it?", choices: labels}); await later(100); };
      write("I chop at it");
      $("send").click();
      await later(100);
      await refuse();
      results.offered = [buttons(), $("text").value, $("problem").textContent, $("choices").hidden];
      document.querySelectorAll("#choices button")[1].click();
      await later(100);
      results.posted = [server.posts[1].text, server.posts[1].choice, server.posts[1].request !== server.posts[0].request];
      results.sent = [$("choices").hidden, $("text").value];
      await refuse();
      document.querySelectorAll("#choices button")[2].click();
      results.other = [$("choices").hidden, $("text").value, document.activeElement === $("text"), server.posts.length];
      $("send").click();
      await later(100);
      await refuse();
      write("I chop at the table");
      results.typed = $("choices").hidden;
    """)
    assert seen == {
        "offered": [["Tess breaks the oak table", "Tess strikes <b>Odile</b>", "Something else: I’ll write it again"],
                    "I chop at it", "Which one is it?", False],
        "posted": ["I chop at it", 1, True], "sent": [True, ""], "other": [True, "I chop at it", True, 2], "typed": True}


def test_a_lost_answer_repeats_the_same_request(tmp_path):
    seen = browse(tmp_path, """
      server.answer = async () => { throw new Error("lost"); };
      write("I run");
      $("send").click();
      await later(300);
      results.text = $("text").value;
      server.answer = async () => ({});
      $("send").click();
      await later(300);
      results.after = $("text").value;
      results.same = server.posts.length === 2 && server.posts[0].request === server.posts[1].request;
    """)
    assert seen == {"text": "I run", "after": "", "same": True}


def test_a_sign_in_that_ran_out_is_named_and_loses_nothing(tmp_path):
    seen = browse(tmp_path, """
      const real = window.fetch;
      const away = {type: "opaqueredirect", status: 0, ok: false};
      const asked = [];
      window.fetch = async (address, options) => { asked.push(options.redirect); return away; };
      write("I run");
      $("send").click();
      await later(300);
      Object.assign(results, {problem: $("problem").textContent, text: $("text").value,
        link: $("link").textContent, manual: asked.length > 1 && asked.every((how) => how === "manual")});
      const first = JSON.parse(localStorage.getItem("table.1.1.sent")).request;
      window.fetch = real;
      await later(4000);
      $("send").click();
      await later(300);
      Object.assign(results, {later: $("link").textContent, after: $("text").value,
        same: server.posts.length === 1 && server.posts[0].request === first});
    """)
    said = "Your sign-in has run out. Reload this page to sign in again. Your text is kept."
    assert seen == {"problem": said, "text": "I run", "link": said, "manual": True,
                    "later": "", "after": "", "same": True}


def test_another_campaign_is_named_and_the_page_keeps_looking(tmp_path):
    seen = browse(tmp_path, """
      write("I run");
      server.status = 409;
      streams[streams.length - 1].dispatchEvent(new Event("error"));
      await later(6000);
      Object.assign(results, {away: $("link").textContent, reason: $("reason").textContent,
        send: $("send").disabled});
      server.status = 200;
      await later(9000);
      Object.assign(results, {link: $("link").textContent, text: $("text").value,
        back: !$("send").disabled, seats: $("problem").textContent});
    """, seconds=20)
    assert seen == {
        "away": "Another campaign is being played right now. This page keeps looking for yours.",
        "reason": "Nothing can be sent to this campaign now. Your text is kept.", "send": True,
        "link": "", "text": "I run", "back": True, "seats": ""}


def test_a_device_without_a_seat_here_waits_for_its_campaign(tmp_path):
    seen = browse(tmp_path, """
      results.away = $("link").textContent;
      results.gone = document.querySelector("nav").hidden;
      server.status = 200;
      await later(4000);
      results.place = $("place").textContent;
    """, before="server.status = 409;")
    assert seen["away"].startswith("Another campaign") and not seen["gone"] and seen["place"] == "Inn"


def test_the_page_starts_again_for_another_campaign_and_mixes_no_drafts(tmp_path):
    seen = browse(tmp_path, """
      if (!sessionStorage.getItem("first")) {
        write("I run");
        sessionStorage.setItem("first", "yes");
        server.state.campaign = 2;
        server.send("changed", {});
        await later(60000);
      }
      Object.assign(results, {text: $("text").value, kept: localStorage.getItem("table.1.1.draft")});
      write("I swim");
      results.here = localStorage.getItem("table.2.1.draft");
    """, before="""
      if (sessionStorage.getItem("first")) server.state.campaign = 2;
    """)
    assert seen == {"text": "", "kept": '"I run"', "here": '"I swim"'}


def test_a_code_can_be_typed_on_the_join_page():
    code = (WEB / "join.js").read_text(encoding="utf-8")
    shown = subprocess.run([program("node"), "-e", """
      const made = {};
      const element = (id) => made[id] ||= {addEventListener(_kind, act) { this.click = act; }, focus() {}};
      globalThis.document = {getElementById: element};
      globalThis.location = {pathname: "/join/", replace(to) { made.went = to; }};
      const asked = [];
      globalThis.fetch = async (_address, options) => { asked.push(JSON.parse(options.body)); return {ok: true}; };
      element("code").value = " ";
      (0, eval)(process.argv[1]);
      made.join.click().then(() => { made.code.value = " k7qm 2xwd "; return made.join.click(); })
        .then(() => console.log(JSON.stringify([asked, made.went, made.typing.hidden, made.linked.hidden])));
    """, code], capture_output=True, text=True, timeout=20, check=True).stdout
    assert json.loads(shown) == [[{"token": "k7qm 2xwd"}], "/", False, True]


@pytest.mark.parametrize("name, button, address", [
    ("join", "join", "/api/join"), ("gm-join", "open", "/api/gm/join"),
])
def test_the_join_pages_name_a_sign_in_that_ran_out(name, button, address):
    node = program("node")
    code = (WEB / f"{name}.js").read_text(encoding="utf-8")
    shown = subprocess.run([node, "-e", """
      const made = {};
      const element = (id) => made[id] ||= {addEventListener(_kind, act) { this.click = act; }};
      globalThis.document = {getElementById: element};
      globalThis.location = {pathname: "/x/secret", replace() {}};
      const asked = [];
      globalThis.fetch = async (address, options) => {
        asked.push([address, options.redirect]);
        return {type: "opaqueredirect", status: 0, ok: false};
      };
      const [code, button] = process.argv.slice(1);
      (0, eval)(code);
      made[button].click().then(() => console.log(JSON.stringify(
        [asked, made.problem.textContent, made[button].disabled])));
    """, code, button], capture_output=True, text=True, timeout=20, check=True).stdout
    asked, said, disabled = json.loads(shown)
    assert asked == [[address, "manual"]] and not disabled
    assert said.startswith("Your sign-in has run out. Reload this page")


def test_events_during_the_first_load_are_neither_lost_nor_doubled(tmp_path):
    seen = browse(tmp_path, """
      const tell = (text) => {
        server.state.live = {...server.state.live, story: server.state.live.story + text};
        server.send("story", {text});
      };
      tell("in the state, ");
      await later(100);
      tell("after the state");
      server.send("picture", {});
      server.state.scene_picture = "/pictures/ab";
      await later(200);
      results.story = document.querySelector("#live .told").textContent;
      results.loads = server.loads;
      await later(800);
      Object.assign(results, {dice: count("a die"), noPicture: $("scene").hidden});
    """, before="""
      Object.assign(server, {early: 150, slow: 200});
      Object.assign(server.state, {status: "telling", acting: "Tess",
        live: {who: "Tess", text: "I run", dice: ["a die"], story: ""}});
    """)
    assert seen == {"story": "in the state, after the state", "loads": 2, "dice": 1, "noPicture": False}


def test_a_whisper_shows_once_whatever_comes_first(tmp_path):
    seen = browse(tmp_path, """
      const whisper = (id, text) => ({id, kind: "whisper", who: "GM", text});
      server.state.log = [whisper(1, "first")];
      server.send("whisper", {text: "first"});
      results.atOnce = count("first");
      await later(200);
      results.eventFirst = count("first");
      server.state.log = [whisper(1, "first"), whisper(2, "second")];
      server.send("changed", {});
      await later(200);
      server.send("whisper", {text: "second"});
      results.noFlash = count("second");
      await later(200);
      results.logFirst = count("second");
    """)
    assert seen == {"atOnce": 1, "eventFirst": 1, "noFlash": 1, "logFirst": 1}


def test_focus_stays_with_a_player_who_writes_ahead(tmp_path):
    seen = browse(tmp_path, """
      server.answer = async () => { server.send("status", {status: "thinking", acting: "Tess"}); await later(300); return {}; };
      write("I run");
      $("send").focus();
      $("send").click();
      await later(50);
      document.querySelector("nav [data-view=people]").focus();
      await later(600);
      results.on = document.activeElement.dataset.view;
    """)
    assert seen == {"on": "people"}


def test_a_text_written_ahead_is_never_sent_as_another_character(tmp_path):
    seen = browse(tmp_path, """
      const turn = async (id) => {
        server.state.fight = {round: 1, order: [1, 4, 5].map((one) => ({id: one, name: "N" + one, now: one === id}))};
        server.send("changed", {});
        await later(100);
      };
      const now = () => [$("who").value, $("send").disabled, JSON.parse(localStorage.getItem("table.1.1.who"))];
      await turn(4);
      write("I stab with my dagger");
      await turn(5);
      results.written = now();
      write("");
      await turn(4);
      await turn(5);
      results.empty = now();
    """, before="""
      server.state.mine.push({...server.state.mine[0], id: 5, name: "Wren"});
    """)
    assert seen == {"written": ["1 Tess", True, "1 Tess"], "empty": ["5 Wren", True, "5 Wren"]}


def test_a_text_waits_for_a_choice_when_its_character_is_gone(tmp_path):
    seen = browse(tmp_path, """
      const [tess] = server.state.mine;
      const wren = {...tess, id: 5, name: "Wren"};
      const mine = async (...people) => {
        server.state.mine = people;
        server.send("changed", {});
        await later(100);
      };
      const now = () => [$("who").value, $("who").hidden, $("send").disabled, $("text").value];
      write("I stab");
      await mine(wren);
      results.gone = now();
      $("send").click();
      await mine(tess, wren);
      results.back = now();
      await mine({...tess, name: "Odo"}, wren);
      results.sameNumber = now();
      $("who").value = "5 Wren";
      $("who").dispatchEvent(new Event("change"));
      results.chosen = now();
      write("");
      await mine(tess);
      results.empty = now();
      await mine();
      results.nobody = now();
      results.posts = server.posts.length;
    """)
    assert seen == {
        "gone": ["", False, True, "I stab"], "back": ["1 Tess", False, False, "I stab"],
        "sameNumber": ["", False, True, "I stab"], "chosen": ["5 Wren", False, False, "I stab"],
        "empty": ["1 Tess", True, True, ""], "nobody": ["", True, True, ""], "posts": 0,
    }


def test_a_refused_text_keeps_asking_when_its_character_is_gone(tmp_path):
    seen = browse(tmp_path, """
      const [tess, wren] = server.state.mine;
      const change = async (more) => {
        Object.assign(server.state, more);
        server.send("changed", {});
        await later(100);
      };
      const now = () => [$("who").value, $("send").disabled, $("text").value];
      write("I stab");
      $("send").click();
      await later(100);
      const order = [{id: 1, name: "Tess", now: false}, {id: 5, name: "Wren", now: true}];
      await change({fight: {round: 1, order}});
      results.passed = now();
      await change({mine: [wren]});
      server.send("refused", {text: "No."});
      results.refused = now();
      await change({mine: [wren, {...tess, id: 7, name: "Odo"}]});
      results.changed = now();
      server.answer = async () => { await later(200); return {}; };
      await change({mine: [tess, wren], fight: null});
      $("send").click();
      await change({mine: [wren]});
      await later(300);
      results.sent = now();
    """, before="""
      server.state.mine.push({...server.state.mine[0], id: 5, name: "Wren"});
    """)
    assert seen == {"passed": ["5 Wren", True, ""], "refused": ["", True, "I stab"],
                    "changed": ["", True, "I stab"], "sent": ["5 Wren", True, ""]}


def test_a_stream_that_died_in_silence_is_replaced(tmp_path):
    seen = browse(tmp_path, """
      server.send = () => {};
      write("I run");
      $("send").click();
      await later(500);
      server.state = {...server.state, log: [
        {id: 1, kind: "action", who: "Tess", text: "I run"}, {id: 2, kind: "story", who: "GM", text: "You ran."}]};
      await later(9000);
      Object.assign(results, {story: count("You ran."), streams: streams.length, text: $("text").value});
    """, seconds=14)
    assert seen == {"story": 1, "streams": 2, "text": ""}


# ---- The real server gives what the page and the fake server expect ----


def test_the_real_server_sends_the_same_fields_and_files(tmp_path):
    from table_campaign import Dice, Script, attack, campaign, verdict

    from sakaki_gm.table.host import Table
    from sakaki_gm.table.server import make_server

    db, path, ids = campaign(tmp_path)
    db.close()
    table = Table(path, Script([verdict(checks=[attack(target="Odile")])]), rng=Dice(15, 3))
    server, app = make_server(table, "127.0.0.1", 0, ["127.0.0.1"])
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    home = app.address

    def ask(address, data=None):
        request = urllib.request.Request(
            home + address, data and json.dumps(data).encode(), {"Origin": home, "Cookie": cookie})
        with urllib.request.urlopen(request, timeout=10) as answer:
            return answer.headers, answer.read()

    cookie = ""
    try:
        seat, token = table.seats.add("Zoey", [ids.tess])
        table.seats.add("Avery", [ids.bram])
        for name in ("player.js", "player.css", "join.js", "theme.css"):
            assert ask(f"/static/{name}")[1] == (WEB / name).read_bytes()
        assert ask(f"/join/{token}")[1] == (WEB / "join.html").read_bytes()
        cookie = ask("/api/join", {"token": token})[0]["Set-Cookie"].split(";")[0]
        table.act(seat, ids.tess, "Tess", "I stab Odile", "one")
        table.call(lambda engine: None)
        real = json.loads(ask("/api/state")[1])
    finally:
        server.shutdown()
        server.server_close()
        table.stop()
    fake = FakeTable().state(1)
    assert set(real) == set(fake)
    assert real["handouts"] == []
    for part in ("mine", "party", "here", "seats", "log"):
        assert set(real[part][0]) == set(fake[part][0]), part
    assert [line["kind"] for line in real["log"]] == ["action", "dice", "story"]
    assert run(f"p.readDice({json.dumps(real['log'][1]['text'])})")["won"] is True
    sent = json.dumps({"text": "I stab Odile", "who": "Tess", "after": 0, "at": 0})
    assert run(f"p.fate({sent}, {json.dumps(real)}, null, 9000)") == "done"


def test_a_companion_is_given_back_after_a_question_and_a_refusal_stays_in_place(tmp_path):
    seen = browse(tmp_path, """
      const real = window.fetch, posts = [];
      let status = 409;
      window.fetch = async (address, options) => {
        if (address !== "/api/companion/back") return real(address, options);
        posts.push(JSON.parse(options.body));
        return reply(status === 200 ? {} : {error: "<b>Not now.</b>"}, status);
      };
      const mira = {id: 9, name: "<b>Mira</b>", hp: 5, hp_max: 5, abilities: {}, companion: true, notes: "A smith."};
      server.state = {...server.state, mine: [...server.state.mine, mira]};
      server.send("changed", {});
      await later(300);
      const give = [...document.querySelectorAll("#sheet button")].filter((b) => b.textContent.startsWith("Give "));
      results.offers = give.map((b) => b.textContent);
      give[0].click();
      results.question = $("handing-title").textContent;
      results.focus = document.activeElement.id;
      $("keep").click();
      results.kept = [$("handing").open, posts.length];
      give[0].click();
      $("hand").click();
      await later(200);
      results.refused = [$("handing").open, $("handing-problem").textContent];
      status = 200;
      $("hand").click();
      await later(200);
      Object.assign(results, {closed: !$("handing").open, posts, tags: document.querySelectorAll("#sheet b, dialog b").length});
    """)
    assert seen == {
        "offers": ["Give <b>Mira</b> back"], "question": "Give <b>Mira</b> back?", "focus": "keep",
        "kept": [False, 0], "refused": [True, "<b>Not now.</b>"], "closed": True,
        "posts": [{"character": 9, "campaign": 1}] * 2, "tags": 0,
    }


def test_the_page_says_who_plays_whom():
    assert run("[{player: 'Zoey', companion: true}, {player: '', companion: true}, {player: ''}].map(p.playedBy)") == [
        "Played by Zoey", "Companion, played by the storyteller", ""]


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8977
    fake = FakeTable()
    print(f"http://127.0.0.1:{port}/join/tess  http://localhost:{port}/join/bram", flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler_for(fake))
    server.daemon_threads = True
    server.serve_forever()
