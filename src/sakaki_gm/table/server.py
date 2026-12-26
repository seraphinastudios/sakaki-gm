"""The table's web server, for the home network only. Standard library."""

from __future__ import annotations

import ipaddress
import json
import queue
import re
import secrets
import sys
import threading
import traceback
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from sakaki_gm.local_net import _is_home_address
from sakaki_gm.table import codes
from sakaki_gm.table.engine import MAX_ACTION, ChangedSinceTurn, TurnRefused
from sakaki_gm.table.host import Busy, Table
from sakaki_gm.table.seats import Seat, SeatError
from sakaki_gm.table.shelf import Shelf, ShelfError
from sakaki_gm.table.state import part, player_state, shared_log
from sakaki_gm.table.teller import _parse

WEB = Path(__file__).with_name("web")
BODY = 64 * 1024
HEARTBEAT = 15
SESSIONS_KEPT = 10
SEAT_COOKIE, GM_COOKIE = "table_seat", "table_gm"
TYPES = {
    "html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8",
    "css": "text/css; charset=utf-8", "svg": "image/svg+xml",
}
SAFETY = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
        "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}


# Their texts are written to be shown to the Game Master.
TOLD = (SeatError, Busy, ShelfError)


class Refused(Exception):
    def __init__(self, text: str, status: int = 400, **more):
        super().__init__(text)
        self.status = status
        self.body = {"error": text, **more}


@dataclass
class Reply:
    status: int = 200
    body: bytes = b""
    content_type: str = "application/octet-stream"
    headers: dict = field(default_factory=dict)


@dataclass
class Request:
    table: Table
    seat: Seat | None
    data: dict
    query: dict
    path_rest: str = ""
    port: int = 0
    # Whether it came through the public address.
    public: bool = False
    # The seat this device has in the campaign already. Only for ``who="public"``.
    device: Seat | None = None

    @property
    def campaign(self) -> int:
        return self.table.number


@dataclass
class _Route:
    handler: object
    who: str
    max_body: int


class App:
    """The routes, and who may use them."""

    def __init__(self, table: Table, names: list[str], port: int, public: str = "",
                 gm_public: str = "", shelf: Shelf | None = None):
        self.table = table
        self.shelf = shelf or Shelf(table.campaign)
        self.notice = ""  # what the Game Master has to know since the start
        self.gm_secret = secrets.token_urlsafe(24)
        self._gm_sessions: list[str] = []
        self._switching = threading.RLock()
        self._for_tables: list = []
        self.port = port
        self.hosts = {f"{name}:{port}".casefold() for name in names}
        if port == 80:  # browsers leave it out
            self.hosts |= {name.casefold() for name in names}
        # Behind a tunnel, browsers use https and another name.
        self.public = urlsplit(public).netloc.casefold()
        self.gm_public = urlsplit(gm_public).netloc.casefold()
        self.address = f"https://{self.public}" if public else f"http://{names[0]}:{port}"
        self.gm_address = f"https://{self.gm_public}" if gm_public else self.address
        self._routes: dict[tuple[str, str], _Route] = {}
        for path, page in (("/", "player"), ("/gm", "gm"), ("/join", "join"), ("/join/*", "join"),
                           ("/waiting", "waiting"), ("/gm/*", "gm-join")):
            self.route("GET", path, _page(page), who="public")
        self.route("GET", "/static/*", _static, who="public")
        self.route("POST", "/api/join", _join, who="public")
        self.route("POST", "/api/gm/join", self._gm_join, who="public")
        self.route("GET", "/api/state", _state, who="seat")
        self.route("GET", "/api/log", _older, who="seat")
        self.route("POST", "/api/act", _act, who="seat")
        self.route("GET", "/api/gm/seats", _seats, who="gm")
        self.route("POST", "/api/gm/seats", self._add_seat, who="gm")
        self.route("POST", "/api/gm/seats/link", self._new_link, who="gm")
        self.route("POST", "/api/gm/seats/characters", _set_characters, who="gm")
        self.route("POST", "/api/gm/seats/remove", _remove_seat, who="gm")
        self.route("POST", "/api/gm/pause", _pause, who="gm")
        self.route("POST", "/api/gm/finish", lambda r: r.table.finish(), who="gm")
        self.route("POST", "/api/gm/drop", lambda r: r.table.drop(), who="gm")
        self.route("POST", "/api/gm/undo", lambda r: r.table.undo(_loses(r)), who="gm")
        self.route("POST", "/api/gm/retell", lambda r: r.table.retell(_loses(r)), who="gm")
        for name in (
            "gm_actions", "pictures", "combat", "worldmaking", "companion_seats", "joining",
            "things", "plans",  # the first asks one quick question, the second thinks long
        ):
            found = part(name)
            if hasattr(found, "register"):
                found.register(self)

    def route(self, method: str, path: str, handler, *, who: str, max_body: int = BODY) -> None:
        if who not in ("seat", "waiting", "gm", "any", "public"):
            raise ValueError(f"Unknown: {who}")
        if (method, path) in self._routes:
            raise ValueError(f"{method} {path} is taken.")
        self._routes[method, path] = _Route(handler, who, max_body)

    def find(self, method: str, path: str) -> tuple[_Route | None, str]:
        if route := self._routes.get((method, path)):
            return route, ""
        parts = path.split("/")
        for cut in range(len(parts) - 1, 0, -1):
            if route := self._routes.get((method, "/".join(parts[:cut]) + "/*")):
                return route, "/".join(parts[cut:])
        return None, ""

    # -- the campaign that is played --

    @property
    def campaign(self) -> int:
        return self.table.number

    @property
    def helper(self):
        return self.table.helper

    def for_each_table(self, work) -> None:
        """Call ``work(table)`` now, and for every campaign that is opened later."""
        with self._switching:
            self._for_tables.append(work)
            work(self.table)

    def switch(self, number: int) -> None:
        """Play another campaign, or raise ``Refused`` and go on with this one."""
        with self._switching:
            old = self.table
            if number == old.number:
                return
            path = self.shelf.path(number)
            try:
                old.close_for_switch()
            except Busy as exc:
                raise Refused(str(exc), 409) from exc
            new = None
            try:
                new = old.open_other(path, number)
                for work in self._for_tables:
                    work(new)
                self.shelf.choose(number)
            except Exception as exc:  # noqa: BLE001 - whatever is wrong with it
                traceback.print_exc()
                if new:
                    if new.helper:
                        new.helper.forget(number)
                    new.stop()
                old.reopen()
                why = f" {exc}" if isinstance(exc, TOLD) else ""
                raise Refused(
                    f"That campaign cannot be opened, so this one goes on.{why}", 409) from exc
            self.table, self.notice = new, ""
            if old.helper:
                old.helper.forget(old.number)
            old.stop()

    def remove(self, number: int) -> None:
        """Take a campaign off the shelf, but never while it is being opened."""
        with self._switching:
            self.shelf.remove(number)

    # -- the Game Master --

    def gm_join(self, secret: str) -> str:
        if not secrets.compare_digest(codes._hash(secret), codes._hash(self.gm_secret)):
            raise SeatError("This link is from an earlier start. Use the newest one.")
        session = secrets.token_urlsafe(32)
        self._gm_sessions = [*self._gm_sessions, codes._hash(session)][-SESSIONS_KEPT:]
        return session

    def is_gm(self, session: str) -> bool:
        wanted = codes._hash(session)
        return any(secrets.compare_digest(known, wanted) for known in self._gm_sessions)

    def _gm_join(self, request: Request) -> Reply:
        session = self.gm_join(str(request.data.get("secret", "")))
        return _cookie(f"{GM_COOKIE}_{request.port}", session, request.public)

    @property
    def gm_link(self) -> str:
        return f"{self.gm_address}/gm/{self.gm_secret}"

    # -- players --

    def invite(self, code: str) -> str:
        return f"{self.address}/join/{code}"

    def _add_seat(self, request: Request) -> dict:
        seat, code = request.table.seats.add(
            request.data.get("name", ""), _characters(request.data))
        request.table.publish("changed", {})
        return {"id": seat.id, "link": self.invite(code), "code": code}

    def _new_link(self, request: Request) -> dict:
        seat_id = request.data.get("seat")
        code = request.table.seats.new_link(seat_id)
        request.table.end_seat(seat_id)
        return {"link": self.invite(code), "code": code}


def _characters(data: dict) -> list[int]:
    characters = data.get("characters") or []
    if not isinstance(characters, list) or not all(type(c) is int for c in characters):
        raise Refused("Choose the characters from the list.")
    return characters


def _set_characters(request: Request) -> dict:
    """The player keeps the link and sees the change at once."""
    request.table.seats.set_characters(request.data.get("seat"), _characters(request.data))
    request.table.publish("changed", {})
    return {}


def _is_this_machine(address: str) -> bool:
    return ipaddress.ip_address(address.partition("%")[0]).is_loopback


def _is_gm_path(path: str) -> bool:
    return any(path == start or path.startswith(f"{start}/") for start in ("/gm", "/api/gm"))


def _file(name: str) -> Reply:
    found = re.fullmatch(r"[a-z0-9][a-z0-9_-]*\.(html|js|css|svg)", name)
    path = WEB / name
    if not found or not path.is_file():
        raise Refused("Not found.", 404)
    return Reply(200, path.read_bytes(), TYPES[found[1]], {"Cache-Control": "no-cache"})


def _page(name: str):
    return lambda _request: _file(f"{name}.html")


def _static(request: Request) -> Reply:
    return _file(request.path_rest)


def _seat_cookie(port: int, campaign: int) -> str:
    """A device may have a seat in several campaigns. The first keeps its old name."""
    return f"{SEAT_COOKIE}_{port}" if campaign == 1 else f"{SEAT_COOKIE}_{port}_{campaign}"


def _cookie(name: str, session: str, secure: bool) -> Reply:
    # Browsers share cookies between ports, so the name keeps two tables apart.
    value = f"{name}={session}; Path=/; HttpOnly; SameSite=Strict; Max-Age={180 * 86400}"
    if secure:
        value += "; Secure"
    return Reply(200, b"{}", "application/json", {"Set-Cookie": value})


def _join(request: Request) -> Reply | dict:
    guests = request.table.guests
    if guests and guests.invites(str(request.data.get("token", ""))):
        if request.device:
            return {}  # it goes to its own seat, and nothing is used up
        return _cookie(_seat_cookie(request.port, request.campaign), guests.join(request.data),
                       request.public)
    seat, session = request.table.seats.join(str(request.data.get("token", "")))
    request.table.end_seat(seat.id)
    return _cookie(_seat_cookie(request.port, request.campaign), session, request.public)


def _line(request: Request, key: str) -> int:
    try:
        line = int(request.query.get(key, ""))
        if not 0 < line < 2**62:
            raise ValueError
    except ValueError:
        raise Refused(f"Say {key} which line.") from None
    return line


def _state(request: Request) -> dict:
    oldest = _line(request, "from") if "from" in request.query else None
    return player_state(request.table, request.seat, oldest)


def _older(request: Request) -> dict:
    before = _line(request, "before")
    return {"log": request.table.read(
        lambda db: shared_log(request.table, db, request.seat.id, before=before))}


def _act(request: Request) -> Reply:
    character, text = request.data.get("character"), request.data.get("text")
    if type(character) is not int or character not in request.seat.characters:
        raise Refused("That is not your character.", 403)
    text = " ".join(text.split()) if isinstance(text, str) else ""
    if not text:
        raise Refused("Say what your character does.")
    if len(text) > MAX_ACTION:
        raise Refused(f"Please keep it under {MAX_ACTION} characters.")
    row = request.table.read(lambda db: db.execute(
        "SELECT name FROM characters WHERE id=?", (character,)).fetchone())
    if row is None:
        raise Refused("That character is no longer in the campaign.", 409)
    choice = request.data.get("choice")
    request.table.act(
        request.seat, character, row["name"], text, str(request.data.get("request") or "")[:100],
        choice if type(choice) is int else None)
    return Reply(202, b"{}", "application/json")


def _seats(request: Request) -> dict:
    online = request.table.online
    return {"seats": [
        {"id": s.id, "name": s.name, "characters": s.characters, "online": s.id in online,
         "joined": bool(s.session), "waiting": request.table.is_waiting(s)}
        for s in request.table.seats.all()
    ]}


def _remove_seat(request: Request) -> None:
    seat_id = request.data.get("seat")
    request.table.seats.remove(seat_id)
    request.table.end_seat(seat_id)
    if request.table.helper:
        request.table.helper.forget(request.campaign, seat_id)
    request.table.publish("changed", {})


def _pause(request: Request) -> None:
    request.table.pause(request.data.get("paused") is True)


def _fits(table: Table, campaign) -> None:
    """Whether a page means this campaign. Numbers of people are the same in all of them."""
    if str(campaign) != str(table.number):
        raise Refused("Another campaign is being played now.", 409, campaign=table.number)


def _loses(request: Request) -> bool:
    return request.data.get("lose_edits") is True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    app: App

    def do_GET(self):
        self._answer("GET")

    def do_POST(self):
        self._answer("POST")

    def _answer(self, method: str) -> None:
        self.close_connection = True
        try:
            reply = self._run(method)
        except Refused as exc:
            reply = _json(exc.body, exc.status)
        except (SeatError, ShelfError, TurnRefused) as exc:
            reply = _json({"error": str(exc)}, 400)
        except Busy as exc:
            reply = _json({"error": str(exc)}, 409)
        except ChangedSinceTurn as exc:
            reply = _json({"error": "The campaign was edited after this turn.",
                           "changed": exc.tables}, 409)
        except (ConnectionError, TimeoutError):
            return
        except Exception:  # noqa: BLE001 - the details stay on this machine
            traceback.print_exc()
            reply = _json({"error": "Something went wrong at the table."}, 500)
        if reply is not None:
            try:
                self._send(reply)
            except (ConnectionError, TimeoutError):
                pass

    def _run(self, method: str) -> Reply | None:
        if not _is_home_address(self.client_address[0]):
            raise Refused("This table is for the home network.", 403)
        host = (self.headers.get("Host") or "").casefold()
        # Another website cannot pretend to be this one, whatever its name points to.
        # The tunnel ends on this machine. Nobody else may use the public name.
        public = bool(host) and host in (self.app.public, self.app.gm_public) and (
            _is_this_machine(self.client_address[0]))
        if not public and host not in self.app.hosts:
            raise Refused("Unknown address. Use the link you were given.", 421)
        page = f"{'https' if public else 'http'}://{host}"
        if method == "POST" and (self.headers.get("Origin") or "").casefold() != page:
            raise Refused("This request did not come from the table's page.", 403)
        # The library shortens "//gm" to "/gm". A tunnel's rule for "/gm" may not see that.
        if self.requestline.split()[1].startswith("//"):
            raise Refused("Not found.", 404)
        url = urlsplit(self.path)
        # With a name of its own, the Game Master's page does not exist under the players' one.
        if self.app.gm_public and host == self.app.public and _is_gm_path(url.path):
            raise Refused("Not found.", 404)
        query = dict(parse_qsl(url.query))
        if method == "GET" and url.path in ("/api/events", "/api/gm/events"):
            return self._events(url.path == "/api/gm/events", query)
        route, rest = self.app.find(method, url.path)
        if route is None:
            raise Refused("Not found.", 404)
        table = self.app.table  # once, because another campaign may be opened meanwhile
        seat = self._who(route.who, table)
        data = self._body(route.max_body) if method == "POST" else {}
        if method == "POST":
            seat = self._who(route.who, table)  # the body may come slowly, and the seat be gone by then
        if method == "GET":
            _fits(table, query.get("campaign", table.number))
        elif route.who != "public":
            # Pages from before there were several campaigns know only the first.
            _fits(table, data.pop("campaign", 1))
        device = table.seats.by_session(self._cookie(
            _seat_cookie(self.app.port, table.number))) if route.who == "public" else None
        result = route.handler(
            Request(table, seat, data, query, rest, self.app.port, public, device))
        return result if isinstance(result, Reply) else _json(result or {})

    def _cookie(self, name: str) -> str:
        """Read by hand: other programs on this machine may set odd cookies."""
        for part_ in (self.headers.get("Cookie") or "").split(";"):
            found, _, value = part_.partition("=")
            if found.strip() == name:
                return value.strip()
        return ""

    def _who(self, who: str, table: Table) -> Seat | None:
        if who == "public":
            return None
        # A player's own page answers as the player, also on the GM's computer.
        mine = "" if who == "gm" else self._cookie(_seat_cookie(self.app.port, table.number))
        seat = table.seats.by_session(mine)
        waiting = seat is not None and table.is_waiting(seat)
        if seat and waiting == (who == "waiting"):
            return seat
        if who in ("gm", "any") and self.app.is_gm(self._cookie(f"{GM_COOKIE}_{self.app.port}")):
            return None
        if seat:
            raise Refused("Your character is not at the table yet." if waiting
                          else "You are at the table already.", 403, waiting=waiting)
        if who != "gm" and not mine and any(
            self._cookie(_seat_cookie(self.app.port, campaign["number"]))
            for campaign in self.app.shelf.list()
        ):
            raise Refused("Another campaign is being played right now.", 409,
                          campaign=table.number)
        raise Refused("Please open the link you were given.", 401)

    def _body(self, limit: int) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or self.headers.get("Transfer-Encoding"):
            raise Refused("Unreadable request.")
        if length > limit:
            raise Refused("That is too long.", 413)
        try:
            data = _parse(self.rfile.read(length) or b"{}")
        except (ValueError, RecursionError):
            raise Refused("Unreadable request.") from None
        if not isinstance(data, dict):
            raise Refused("Unreadable request.")
        return data

    def _send(self, reply: Reply) -> None:
        self.send_response(reply.status)
        headers = {"Cache-Control": "no-store", **SAFETY, **reply.headers,
                   "Content-Type": reply.content_type, "Content-Length": str(len(reply.body)),
                   "Connection": "close"}
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(reply.body)

    def _events(self, for_gm: bool, query: dict) -> None:
        table = self.app.table
        who = "gm" if for_gm else "seat"
        seat = self._who(who, table)
        _fits(table, query.get("campaign", table.number))
        stream = table.open_stream(
            None if for_gm else seat.id, for_gm and query.get("secrets") == "1")
        try:
            # The link may have been replaced while the stream was being opened.
            self._who(who, table)
            self.send_response(200)
            for name, value in {**SAFETY, "Content-Type": "text/event-stream",
                                "Cache-Control": "no-store", "Connection": "close"}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            quiet = 0
            while not stream.closed.is_set():
                try:
                    number, kind, data = stream.queue.get(timeout=1)
                except queue.Empty:
                    quiet += 1
                    if quiet >= HEARTBEAT:
                        quiet = 0
                        self.wfile.write(b": still here\n\n")
                        self.wfile.flush()
                    continue
                if stream.closed.is_set():
                    break
                self.wfile.write(f"id: {number}\nevent: {kind}\ndata: {data}\n\n".encode())
                self.wfile.flush()
        except (ConnectionError, TimeoutError):
            pass
        finally:
            table.close_stream(stream)
        return None

    def log_message(self, format, *args):  # noqa: A002 - the library's name
        """Links hold secrets, so addresses are not logged."""


def _json(data: dict, status: int = 200) -> Reply:
    return Reply(status, json.dumps(data, ensure_ascii=False).encode(), "application/json")


class TableServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


def make_server(
    table: Table, listen: str, port: int, names: list[str], public: str = "",
    gm_public: str = "", shelf: Shelf | None = None,
) -> tuple[TableServer, App]:
    """Bind first, so that port 0 (any free one) works in tests."""
    server = TableServer((listen, port), Handler)
    try:
        app = App(table, names, server.server_address[1], public, gm_public, shelf)
    except BaseException:
        server.server_close()
        raise
    server.RequestHandlerClass = type("TableHandler", (Handler,), {"app": app})
    return server, app
