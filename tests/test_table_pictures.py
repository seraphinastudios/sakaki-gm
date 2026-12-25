"""Pictures, against a stand-in table and a picture server that is not real."""
import base64
import http.client
import json
import sqlite3
import struct
import threading
import time
import urllib.error
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest
from table_campaign import SECRET, TRAPDOOR, Script, campaign

from sakaki_gm.table import pictures, store
from sakaki_gm.table.host import Table
from sakaki_gm.table.pictures import NotAPicture, Refused, read_picture
from sakaki_gm.table.server import make_server


def png(width=64, height=48, extra=b"", colour=0):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(
            ">I", zlib.crc32(kind + body))

    head = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    rows = zlib.compress((b"\0" + bytes([colour]) * width) * height)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head)
            + (chunk(b"tEXt", extra) if extra else b"")
            + chunk(b"IDAT", rows) + chunk(b"IEND", b""))


def jpeg(width=64, height=48, extra=b""):
    def part(marker, body):
        return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body

    return (b"\xff\xd8" + part(0xE0, b"JFIF\0" + bytes(9))
            + (part(0xE1, b"Exif\0\0" + extra) if extra else b"")
            + part(0xC0, struct.pack(">BHHB", 8, height, width, 1) + b"\1\x11\0")
            + part(0xDA, b"\1\1\0\0\x3f\0") + b"\x12\xff\x00\x34\xff\xd0\x56" + b"\xff\xd9")


def webp(width=64, height=48, extra=b""):
    def chunk(kind, body):
        return struct.pack("<4sI", kind, len(body)) + body + b"\0" * (len(body) % 2)

    bits = (width - 1) | (height - 1) << 14
    inside = b"WEBP" + chunk(b"VP8X", bytes([0x0C, 0, 0, 0])
                             + (width - 1).to_bytes(3, "little")
                             + (height - 1).to_bytes(3, "little"))
    inside += chunk(b"VP8L", b"\x2f" + struct.pack("<I", bits) + b"xx")
    inside += chunk(b"EXIF", extra) if extra else b""
    return b"RIFF" + struct.pack("<I", len(inside)) + inside


class FakeTable:
    def __init__(self, db, path, folder):
        self.db, self.path, self.data_dir = db, path, folder
        self.status = "ready"
        self.events, self.watchers = [], []

    def read(self, work):
        copy = sqlite3.connect(":memory:")
        copy.row_factory = sqlite3.Row
        self.db.commit()
        self.db.backup(copy)
        try:
            return work(copy)
        finally:
            copy.close()

    def publish(self, kind, data=None, to="all"):
        self.events.append((kind, to))

    def at_stop(self, work):
        self.stopping = work

    def watch(self, watcher):
        self.watchers.append(watcher)

    def move_to(self, name):
        with self.db:
            self.db.execute("UPDATE world SET value=? WHERE key='location'", (name,))
        for watcher in self.watchers:
            watcher("changed", {}, "all")


@pytest.fixture
def gateway(monkeypatch, tmp_path, no_picture_key):
    """Answers like the lab's gateway and keeps every request."""
    fake = SimpleNamespace(asked=[], keys=[], status=200, error="no", picture=png())

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            fake.keys.append(self.headers["Authorization"])
            fake.asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            body = {"error": {"message": fake.error}} if fake.status != 200 else {
                "data": [{"b64_json": base64.b64encode(fake.picture).decode()}]}
            raw = json.dumps(body).encode()
            self.send_response(fake.status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    fake.key_file = tmp_path / "images.key"
    fake.key_file.write_text("sk-test\n")
    monkeypatch.setenv(pictures.URL_SETTING,
                       f"http://127.0.0.1:{server.server_port}/v1/images/generations")
    monkeypatch.setenv(pictures.KEY_SETTING, str(fake.key_file))
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def play(tmp_path, gateway):
    db, path, ids = campaign(tmp_path)
    folder = tmp_path / "camp-table"
    folder.mkdir()
    table = FakeTable(db, path, folder)
    now = [1000.0]
    here = pictures.Studio(table, clock=lambda: now[0], thread=False)
    pictures._studios[table] = here
    routes = {}
    app = SimpleNamespace(table=table)
    app.route = lambda method, path, handler, **_o: routes.__setitem__((method, path), handler)
    pictures.register(app)

    def request(method, path, data=None, *, rest="", seat=None, **query):
        return routes[method, path](SimpleNamespace(
            table=table, seat=seat, data=data or {}, query=query, path_rest=rest))

    def step(seconds=10):
        now[0] += seconds
        here.step()

    game = SimpleNamespace(
        table=table, db=db, ids=ids, here=here, step=step, gateway=gateway, routes=routes,
        get=lambda path="/api/gm/pictures", **o: request("GET", path, **o),
        post=lambda path="", **data: request("POST", "/api/gm/pictures" + path, data),
    )
    yield game
    here.shelf.close()
    db.close()


def quiet(play):
    play.post("/settings", auto=False)


def see(play, address, seat):
    return play.get("/pictures/*", rest=address.rsplit("/", 1)[1], seat=seat)


SEAT = SimpleNamespace(id=1, name="Avery", characters=[1])


# --- the files ----------------------------------------------------------------


@pytest.mark.parametrize("make, kind", [
    (png, "image/png"), (jpeg, "image/jpeg"), (webp, "image/webp"),
])
def test_pictures_are_measured_and_lose_what_is_hidden_in_them(make, kind):
    found = read_picture(make(120, 90, b"prompt\0the king is a vampire") + b"<script>")
    assert (found.content_type, found.width, found.height) == (kind, 120, 90)
    assert b"vampire" not in found.data and b"script" not in found.data
    assert read_picture(found.data).data == found.data


@pytest.mark.parametrize("data", [
    b"", b"<svg onload=alert(1)>", b"GIF89a" + bytes(40), png()[:-20], jpeg()[:-6],
    webp()[:-4], png(8000, 20), png(8, 8), jpeg(9000, 9000), b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff", b"RIFF\x04\0\0\0WEBP", png().replace(b"IDAT", b"IDAX"),
    png(extra=b"x" * pictures.MAX_BYTES),
])
def test_anything_else_is_refused(data):
    with pytest.raises(NotAPicture):
        read_picture(data)


def test_a_hostile_file_does_not_hold_up_the_table():
    start = time.monotonic()
    with pytest.raises(NotAPicture):
        read_picture(jpeg()[:-2] + b"\xff" * 2_000_000 + b"\0")
    assert time.monotonic() - start < 2


def test_colour_profiles_and_previews_are_dropped():
    data = jpeg()
    data = (data[:2] + b"\xff\xe0\0\x16JFIF\0" + bytes(9) + b"secret"
            + b"\xff\xe2\0\x14ICC_PROFILE\0secret" + data[20:])
    assert b"secret" not in read_picture(data).data
    data = webp()
    data = data + b"ICCP\x06\0\0\0secret"
    data = data[:4] + struct.pack("<I", len(data) - 8) + data[8:]
    assert b"secret" not in read_picture(data).data


# --- drawing ------------------------------------------------------------------


def test_a_picture_for_the_players_is_drawn_from_public_text_only(play):
    quiet(play)
    store.set_public_text(play.db, "place", "x", "unused")
    store.add_fact(play.db, TRAPDOOR)
    for thing in ("scene", f"character:{play.ids.odile}", f"character:{play.ids.tess}"):
        play.post(object=thing)
        play.step()
    prompts = [asked["prompt"] for asked in play.gateway.asked]
    assert len(prompts) == 3
    assert "The innkeeper." in prompts[1] and "Rogue" in prompts[2]
    for prompt in prompts:
        for secret in (SECRET, TRAPDOOR, "Snikket", "traitor", "marsh king", "curse"):
            assert secret not in prompt
        assert pictures.DEFAULT_STYLE in prompt and "real person" in prompt
    assert play.gateway.asked[0] == {
        "model": "flux2-klein-4b", "prompt": prompts[0], "n": 1, "size": "1344x768",
        "response_format": "b64_json"}
    assert play.gateway.keys[0] == "Bearer sk-test"


def test_a_finished_picture_reaches_the_players_page(play):
    quiet(play)
    play.post(object=f"character:{play.ids.odile}")
    play.step()
    state = pictures.for_state(play.table)
    address = state["people"][play.ids.odile]
    assert state["scene"] is None
    assert play.table.events[-2:] == [("picture", "all"), ("picture", "gm")]
    reply = see(play, address, SEAT)
    assert (reply.status, reply.content_type, reply.body) == (200, "image/png", png())
    assert reply.headers["X-Content-Type-Options"] == "nosniff"


def test_a_picture_from_secrets_stays_with_the_gm_until_it_is_shown(play):
    quiet(play)
    snikket = f"character:{play.ids.snikket}"
    with pytest.raises(Refused, match="do not know this"):
        play.post(object=snikket)
    play.post(object=snikket, secrets=True)
    assert play.get()["jobs"] == [] and "Snikket" not in json.dumps(play.get())
    play.step()
    assert "Waits behind the altar" in play.gateway.asked[0]["prompt"]
    public = play.get()
    assert public["pictures"] == [] and public["withheld"] == 1
    assert "Snikket" not in json.dumps(public)
    (row,) = play.get(secrets="1")["pictures"]
    assert not row["shown"]
    assert ("picture", "all") not in play.table.events
    assert see(play, row["address"], None).status == 200
    with pytest.raises(Refused) as refused:
        see(play, row["address"], SEAT)
    assert refused.value.status == 404

    play.post("/show", id=row["id"])
    # Shown, but nobody has met Snikket yet.
    assert pictures.for_state(play.table)["people"] == {}
    store.set_present(play.db, play.ids.snikket)
    assert list(pictures.for_state(play.table)["people"]) == [play.ids.snikket]
    play.post("/show", id=row["id"], shown=False)
    assert pictures.for_state(play.table)["people"] == {}


def test_the_gms_own_words_wait_for_approval(play):
    quiet(play)
    play.post(object=f"character:{play.ids.odile}", words="She hides a letter")
    play.step()
    assert "She hides a letter" in play.gateway.asked[0]["prompt"]
    assert pictures.for_state(play.table)["people"] == {}
    (row,) = play.get()["pictures"]
    assert row["prompt"] == ""  # their words may hold a secret
    assert "letter" in play.get(secrets="1")["pictures"][0]["prompt"]


def test_a_second_picture_waits_for_approval(play):
    quiet(play)
    odile = f"character:{play.ids.odile}"
    play.post(object=odile)
    play.step()
    first = pictures.for_state(play.table)["people"]
    play.gateway.picture = png(colour=2)
    play.post(object=odile)
    play.step()
    assert first and pictures.for_state(play.table)["people"] == first
    play.post("/show", id=play.get()["pictures"][0]["id"])
    assert pictures.for_state(play.table)["people"] != first
    assert [p["shown"] for p in play.get()["pictures"]] == [True, False]


def test_a_redrawn_picture_waits_when_the_first_was_hidden(play):
    quiet(play)
    odile = f"character:{play.ids.odile}"
    play.post(object=odile)
    play.step()
    play.post("/show", id=play.get()["pictures"][0]["id"], shown=False)
    play.gateway.picture = png(colour=2)
    play.post(object=odile)
    play.step()
    assert pictures.for_state(play.table)["people"] == {}


def test_the_switch_counts_when_the_picture_arrives(play, monkeypatch):
    quiet(play)
    draw = pictures.Gateway.draw

    def slowly(self, *args, **options):
        play.post("/settings", show_at_once=False)
        return draw(self, *args, **options)

    monkeypatch.setattr(pictures.Gateway, "draw", slowly)
    play.post(object="scene")
    play.step()
    assert len(play.get()["pictures"]) == 1
    assert pictures.for_state(play.table)["scene"] is None


def test_showing_a_secret_picture_keeps_its_description_secret(play):
    quiet(play)
    odile = f"character:{play.ids.odile}"
    play.post(object=odile, secrets=True)
    play.step()
    (row,) = play.get(secrets="1")["pictures"]
    assert "sold her brother" in row["prompt"]
    for shown in (True, False):
        play.post("/show", id=row["id"], shown=shown)
        assert len(play.get()["pictures"]) == 1
        assert "sold her brother" not in json.dumps(play.get())
    assert "sold her brother" in json.dumps(play.get(secrets="1"))


def test_the_plain_list_never_names_somebody_unknown(play):
    quiet(play)
    add(play, f"character:{play.ids.snikket}", png(), show=True)
    note = play.db.execute("SELECT id FROM notes").fetchone()["id"]
    add(play, f"note:{note}", png(colour=1), show=True)
    plain = play.get()
    assert plain["pictures"] == [] and plain["withheld"] == 2
    assert "Snikket" not in json.dumps(plain) and "Plot" not in json.dumps(plain)


def test_a_name_is_not_painted_on_a_portrait(play):
    quiet(play)
    store.set_public_text(play.db, "character", play.ids.odile, "Odile keeps the inn.")
    with play.db:
        play.db.execute("UPDATE characters SET name='Odile Marsh' WHERE id=?", (play.ids.odile,))
    play.post(object=f"character:{play.ids.odile}")
    play.step()
    prompt = play.gateway.asked[0]["prompt"]
    assert "Odile" not in prompt and "this person keeps the inn." in prompt


@pytest.mark.parametrize("name, public, kept", [
    ("Goblin", "Goblin with a torn ear.", "This is a goblin.\nGoblin with a torn ear."),
    ("Skeleton Archer", "Skeleton in rusty mail.", "This is a skeleton archer.\nSkeleton in"),
])
def test_a_creature_is_still_drawn_as_one(play, name, public, kept):
    quiet(play)
    with play.db:
        play.db.execute("UPDATE characters SET name=? WHERE id=?", (name, play.ids.odile))
    store.set_public_text(play.db, "character", play.ids.odile, public)
    play.post(object=f"character:{play.ids.odile}")
    play.step()
    assert kept in play.gateway.asked[0]["prompt"]


def told(play, story, move_to=""):
    with play.db:
        play.db.execute(
            "INSERT INTO table_turns (actor_id, action, status, verdict, outcome, story) "
            "VALUES (1, 'x', 'done', '{}', ?, ?)", (json.dumps({"move_to": move_to}), story))


def test_a_place_uses_only_a_story_that_was_told_there(play):
    quiet(play)
    told(play, "The wheel turns slowly.", "The old mill")
    play.table.move_to("The old mill")
    play.post(object="scene")
    play.step()
    assert "The wheel turns slowly." in play.gateway.asked[0]["prompt"]
    told(play, "Frogs sing in the marsh.")
    play.table.move_to("The marsh")  # by the GM, without a turn
    play.post(object="scene")
    play.step()
    assert "told about it" not in play.gateway.asked[1]["prompt"]
    play.table.move_to("The old mill")
    play.post(object="scene")
    play.step()
    assert "wheel" in play.gateway.asked[2]["prompt"]
    assert "Frogs" not in play.gateway.asked[2]["prompt"]


def test_nothing_is_drawn_while_a_turn_is_played(play):
    play.post(object="scene")
    for status in ("thinking", "telling", "waiting"):
        play.table.status = status
        play.step()
    assert play.gateway.asked == []
    play.table.status = "paused"
    play.step()
    assert len(play.gateway.asked) == 1


def test_a_waiting_story_goes_first_even_when_paused(play):
    told(play, "")
    with play.db:
        play.db.execute("UPDATE table_turns SET status='pending'")
    play.table.status = "paused"
    play.post(object="scene")
    play.step()
    assert play.gateway.asked == []
    with play.db:
        play.db.execute("DELETE FROM table_turns")
    play.step()
    assert len(play.gateway.asked) == 1


def test_nothing_is_drawn_after_the_table_stops(play):
    play.post(object="scene")
    play.table.stopping()
    play.step()
    assert play.gateway.asked == []


def test_requests_keep_their_distance_and_never_repeat_by_themselves(play):
    quiet(play)
    play.gateway.status = 503
    play.post(object="scene")
    play.step()
    play.step()
    assert len(play.gateway.asked) == 1
    (job,) = play.get()["jobs"]
    assert job["state"] == "failed" and "Try again later" in job["text"]
    play.gateway.status = 200
    play.post(object="scene")
    play.step(1)
    play.post(object=f"character:{play.ids.odile}")
    play.step(1)
    assert len(play.gateway.asked) == 2
    play.step(pictures.SECONDS_BETWEEN)
    assert len(play.gateway.asked) == 3
    assert play.get()["jobs"] == []


@pytest.mark.parametrize("status, text", [(401, "refused the key"), (400, "bad size")])
def test_other_refusals_say_why(play, status, text):
    quiet(play)
    play.gateway.status, play.gateway.error = status, "bad size"
    play.post(object="scene")
    play.step()
    assert text in play.get()["jobs"][0]["text"]
    play.post("/forget", job=play.get()["jobs"][0]["id"])
    assert play.get()["jobs"] == []


def test_an_answer_that_is_no_picture_is_not_kept(play):
    quiet(play)
    play.gateway.picture = b"<html>hello</html>"
    play.post(object="scene")
    play.step()
    assert "not a picture" in play.get()["jobs"][0]["text"]
    assert play.get()["pictures"] == []


def test_without_a_key_the_table_works_without_pictures(play):
    play.gateway.key_file.unlink()
    play.step()
    assert play.get()["can_draw"] is False and play.gateway.asked == []
    with pytest.raises(Refused, match="no key"):
        play.post(object="scene")
    assert pictures.for_state(play.table) == {"scene": None, "people": {}, "handouts": {}}
    play.gateway.key_file.write_text("sk-later")
    play.step()
    assert play.gateway.keys == ["Bearer sk-later"]


def test_only_a_few_may_wait_and_none_twice(play):
    play.post(object="scene")
    with pytest.raises(Refused, match="already on its way"):
        play.post(object="scene")
    for number in range(pictures.MAX_WAITING - 1):
        play.post(object="scene", words=f"light {number}")
    with pytest.raises(Refused, match="Enough"):
        play.post(object="scene", words="more")


# --- a new place --------------------------------------------------------------


def test_a_new_place_gets_one_picture_by_itself(play):
    play.step()
    play.step()
    assert [a["model"] for a in play.gateway.asked] == ["flux2-klein-4b-background"]
    inn = pictures.for_state(play.table)["scene"]
    assert inn
    play.gateway.picture = png(colour=9)
    play.table.move_to("The old mill")
    assert pictures.for_state(play.table)["scene"] is None
    play.step()
    mill = pictures.for_state(play.table)["scene"]
    assert mill and mill != inn
    play.table.move_to("the  Inn")
    play.step()
    assert pictures.for_state(play.table)["scene"] == inn
    assert len(play.gateway.asked) == 2


def test_a_removed_place_picture_does_not_come_back(play):
    play.step()
    play.post("/remove", id=play.get()["pictures"][0]["id"])
    play.table.move_to("The inn")
    play.step(5000)
    assert len(play.gateway.asked) == 1
    assert pictures.for_state(play.table)["scene"] is None


def test_a_refused_automatic_picture_comes_later_by_itself(play):
    play.gateway.status = 503
    play.step()
    assert "tries again by itself" in play.get()["trouble"]
    play.gateway.status = 200
    play.step(pictures.AUTO_WAITS[0] - 5)
    assert len(play.gateway.asked) == 1
    play.step(6)
    assert len(play.gateway.asked) == 2
    assert pictures.for_state(play.table)["scene"] and play.get()["trouble"] == ""


def test_each_given_up_place_keeps_its_own_reason(play):
    play.gateway.status, play.gateway.error = 400, "bad size"
    play.step()
    final = play.get()["trouble"]
    assert "bad size. Ask for it yourself" in final
    play.gateway.status = 503
    play.table.move_to("The old mill")
    play.step()
    assert "tries again by itself" in play.get()["trouble"]
    play.table.move_to("The inn")
    play.table.events.clear()
    play.step()
    assert play.table.events == [("picture", "gm")]  # so that the page loads it again
    assert play.get()["trouble"] == final and len(play.gateway.asked) == 2


def test_the_background_picture_waits_longer_each_time_then_gives_up(play):
    play.gateway.status = 503
    play.step()
    play.step(30)
    assert len(play.gateway.asked) == 1
    for wait in pictures.AUTO_WAITS:
        play.step(wait + 1)
    assert len(play.gateway.asked) == 1 + len(pictures.AUTO_WAITS)
    play.step(50_000)
    assert len(play.gateway.asked) == 1 + len(pictures.AUTO_WAITS)
    assert "Ask for it yourself" in play.get()["trouble"]


def test_an_answer_that_breaks_off_is_tried_again_later(play, monkeypatch):
    def broken(*_args, **_options):
        raise http.client.IncompleteRead(b"")

    real = pictures.open_local
    monkeypatch.setattr(pictures, "open_local", broken)
    play.step()
    assert "did not answer" in play.get()["trouble"]
    monkeypatch.setattr(pictures, "open_local", real)
    play.step(pictures.AUTO_WAITS[0] + 1)
    assert pictures.for_state(play.table)["scene"]
    assert play.get()["trouble"] == ""


def test_a_picture_drawn_by_hand_ends_the_wait(play):
    play.gateway.status = 503
    play.step()
    assert play.get()["trouble"]
    play.gateway.status = 200
    play.post(object="scene")
    play.step()
    play.step()
    assert play.get()["trouble"] == "" and len(play.gateway.asked) == 2


@pytest.mark.parametrize("asked", [True, False])
def test_a_busy_file_while_describing_only_delays(play, monkeypatch, asked):
    describe = pictures.describe

    def locked(*_args, **_options):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(pictures, "describe", locked)
    if asked:
        play.post(object="scene")
    play.step()
    assert play.gateway.asked == [] and play.get()["trouble"] == ""
    monkeypatch.setattr(pictures, "describe", describe)
    play.step()
    assert len(play.gateway.asked) == 1 and play.get()["jobs"] == []


def test_a_picture_added_by_hand_ends_the_trouble(play):
    play.gateway.status = 401
    play.step()
    assert "refused the key" in play.get()["trouble"]
    add(play, "scene", png(), show=True)
    play.step()
    assert play.get()["trouble"] == ""


def test_a_busy_campaign_file_only_delays(play, monkeypatch):
    read = play.table.read

    def locked(_work):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(play.table, "read", locked)
    play.step()
    monkeypatch.setattr(play.table, "read", read)
    play.step()
    assert pictures.for_state(play.table)["scene"]


def test_a_secret_picture_does_not_replace_the_automatic_one(play):
    add(play, "scene", png(colour=5), secrets=True)
    play.step()
    assert pictures.for_state(play.table)["scene"]


def test_the_switch_and_a_party_that_moved_on_stop_it(play):
    play.gateway.status = 503
    play.step()
    play.gateway.status = 200
    play.table.move_to("The old mill")
    play.step()
    assert "The old mill" in play.gateway.asked[1]["prompt"]
    play.post("/settings", auto=False)
    play.table.move_to("The marsh")
    play.step(5000)
    assert len(play.gateway.asked) == 2


# --- by hand, settings, and taste ----------------------------------------------


def add(play, thing, data, **more):
    return play.post("/add", object=thing, picture=base64.b64encode(data).decode(), **more)


def test_a_picture_can_be_added_shown_and_removed(play):
    quiet(play)
    link = add(play, "scene", jpeg(), show=True)["id"]
    address = pictures.for_state(play.table)["scene"]
    assert see(play, address, SEAT).content_type == "image/jpeg"
    twin = add(play, "scene", jpeg())["id"]
    play.post("/remove", id=link)
    assert see(play, address, None).status == 200  # the twin still uses the file
    play.post("/remove", id=twin)
    with pytest.raises(Refused):
        see(play, address, None)
    assert list((play.table.data_dir / "pictures").glob("*.jpg")) == []


def test_an_added_picture_is_secret_only_when_it_should_be(play):
    add(play, "scene", png())
    add(play, "scene", png(colour=1), secrets=True)
    add(play, f"character:{play.ids.snikket}", png(colour=2))
    found = play.get()
    assert [p["label"] for p in found["pictures"]] == ["The inn"] and found["withheld"] == 2


def test_bad_input_is_refused(play):
    for data in ("", "no base64!", 5, base64.b64encode(b"<svg>").decode()):
        with pytest.raises(Refused):
            play.post("/add", object="scene", picture=data)
    for thing in (None, 3, [], "character:999", "place:../../etc", "nonsense"):
        with pytest.raises(Refused):
            play.post(object=thing)
    for number in (None, "1", True, 99):
        with pytest.raises(Refused):
            play.post("/show", id=number)
    for shape in ("round", ["wide"], 7):
        with pytest.raises(Refused):
            play.post(object="scene", shape=shape)


@pytest.mark.parametrize("rest", ["", "../pictures.db", "a" * 63, "A" * 64, "a" * 64, "%2e%2e"])
def test_no_address_opens_another_file(play, rest):
    with pytest.raises(Refused) as refused:
        play.get("/pictures/*", rest=rest)
    assert refused.value.status == 404


def test_sexual_words_never_reach_the_gateway(play):
    quiet(play)
    with pytest.raises(Refused, match="tasteful"):
        play.post(object="scene", words="a naked dancer")
    with pytest.raises(Refused, match="tasteful"):
        play.post("/settings", style="Erotic oil painting")
    store.set_public_text(play.db, "character", play.ids.odile,
                          "She keeps the inn. She is topless. She laughs a lot.")
    play.post(object=f"character:{play.ids.odile}")
    play.step()
    prompt = play.gateway.asked[0]["prompt"]
    assert "topless" not in prompt and "keeps the inn" in prompt and "laughs" in prompt


def test_one_style_for_the_campaign(play):
    quiet(play)
    play.post("/settings", style="Ink on parchment")
    play.post(object="scene")
    play.step()
    assert play.gateway.asked[0]["prompt"].startswith("Ink on parchment\n")
    assert play.post("/settings", style=" ")["settings"]["style"] == pictures.DEFAULT_STYLE


def test_a_long_description_keeps_the_rules_at_the_end(play):
    quiet(play)
    long = "Many old stones stand here. " * 400
    store.set_public_text(play.db, "character", play.ids.odile, long)
    store.set_public_text(play.db, "world", "prompt", long)
    play.post(object=f"character:{play.ids.odile}", words="w " * 300 + "end", secrets=True)
    play.step()
    prompt = play.gateway.asked[0]["prompt"]
    assert "w end" in prompt and len(prompt) <= pictures.MAX_PROMPT and pictures.PEOPLE_RULE in prompt


def test_somebody_else_with_the_same_number_does_not_inherit_a_picture(play):
    """Undo can bring a number back for another character."""
    quiet(play)
    play.post(object=f"character:{play.ids.odile}")
    play.step()
    with play.db:
        play.db.execute("UPDATE characters SET name='Mira' WHERE id=?", (play.ids.odile,))
    assert pictures.for_state(play.table)["people"] == {}
    (row,) = play.get()["pictures"]
    assert row["renamed"] and not row["shown"]
    play.post("/show", id=row["id"])
    assert list(pictures.for_state(play.table)["people"]) == [play.ids.odile]


def test_somebody_new_under_an_old_number_gets_a_first_picture(play):
    quiet(play)
    for name in ("Odile", "Mira"):
        with play.db:
            play.db.execute("UPDATE characters SET name=? WHERE id=?", (name, play.ids.odile))
        play.post(object=f"character:{play.ids.odile}")
        play.step()
        assert list(pictures.for_state(play.table)["people"]) == [play.ids.odile]


def test_the_settings_are_read_once(play, monkeypatch, tmp_path):
    """A table that outlives its test must not find this machine's key."""
    quiet(play)
    monkeypatch.setenv(pictures.KEY_SETTING, str(tmp_path / "another.key"))
    monkeypatch.setenv(pictures.URL_SETTING, "http://127.0.0.1:9/none")
    play.post(object="scene")
    play.step()
    assert play.gateway.keys == ["Bearer sk-test"]


def test_only_places_are_drawn_with_the_world(play):
    quiet(play)
    store.set_public_text(play.db, "world", "prompt", "A misty frontier.")
    for thing in ("scene", f"character:{play.ids.odile}"):
        play.post(object=thing)
        play.step()
    assert ["misty" in a["prompt"] for a in play.gateway.asked] == [True, False]


def test_handouts_have_pictures_once_players_have_them(play):
    quiet(play)
    note = play.db.execute("SELECT id FROM notes").fetchone()["id"]
    add(play, f"note:{note}", webp(), show=True)
    assert pictures.for_state(play.table)["handouts"] == {}
    store.set_public_text(play.db, "note", note, "A torn map.")
    assert list(pictures.for_state(play.table)["handouts"]) == [note]


# --- through the real server ---------------------------------------------------


def test_through_the_real_server(tmp_path, gateway):
    db, path, _ids = campaign(tmp_path)
    db.close()
    table = Table(path, Script([]))
    server, app = make_server(table, "127.0.0.1", 0, ["127.0.0.1"])
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()

    def ask(path, data=None, cookie=""):
        request = urllib.request.Request(
            app.address + path, None if data is None else json.dumps(data).encode(),
            {"Origin": app.address, "Cookie": cookie})
        try:
            with urllib.request.urlopen(request, timeout=10) as answer:
                return answer.status, answer.headers, answer.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.headers, error.read()

    def join(path, data):
        return ask(path, data)[1]["Set-Cookie"].split(";")[0]

    try:
        gm = join("/api/gm/join", {"secret": app.gm_link.rsplit("/", 1)[1]})
        _, _, made = ask("/api/gm/seats", {"name": "Avery", "characters": []}, gm)
        player = join("/api/join", {"token": json.loads(made)["link"].rsplit("/", 1)[1]})
        for _ in range(300):
            scene = json.loads(ask("/api/state", cookie=player)[2])["scene_picture"]
            if scene:
                break
            time.sleep(0.02)
        status, headers, body = ask(scene, cookie=player)
        assert (status, headers["Content-Type"], body) == (200, "image/png", png())
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert ask(scene)[0] == 401
        assert ask("/api/gm/pictures", cookie=player)[0] == 401

        large = base64.b64encode(png(extra=b"x" * 300_000, colour=3)).decode()
        assert ask("/api/gm/pictures/add", {"object": "scene", "picture": large}, gm)[0] == 200
        listed = json.loads(ask("/api/gm/pictures?secrets=1", cookie=gm)[2])["pictures"]
        hidden = next(p["address"] for p in listed if not p["shown"])
        # The host plays too, so this browser holds both cookies.
        assert ask(hidden, cookie=f"{player}; {gm}")[0] == 200
        assert ask("/pictures/" + hidden.rsplit("/", 1)[1], cookie=player)[0] == 404
        assert ask(hidden, cookie=player)[0] == 401
    finally:
        server.shutdown()
        server.server_close()
        table.stop()
    for _ in range(100):
        if not any(t.name == "table-pictures" for t in threading.enumerate()):
            break
        time.sleep(0.02)
    else:
        raise AssertionError("The drawing thread outlives its table")
