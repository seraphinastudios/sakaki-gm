"""The table's web server, for the home network only. Standard library."""

from __future__ import annotations

import ipaddress
import json
import queue
import re
import sys
import traceback
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from sakaki_gm.local_net import _is_home_address
from sakaki_gm.table.engine import MAX_ACTION, ChangedSinceTurn, TurnRefused
from sakaki_gm.table.host import Busy, Table
from sakaki_gm.table.seats import Seat, SeatError
from sakaki_gm.table.state import log_lines, part, player_state
from sakaki_gm.table.teller import _parse

WEB = Path(__file__).with_name("web")
BODY = 64 * 1024
HEARTBEAT = 15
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


@dataclass
class _Route:
    handler: object
    who: str
    max_body: int


class App:
    """The routes, and who may use them."""

    def __init__(self, table: Table, names: list[str], port: int, public: str = "",
                 gm_public: str = ""):
        self.table = table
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
        for path, page in (("/", "player"), ("/gm", "gm"), ("/join/*", "join"),
                           ("/gm/*", "gm-join")):
            self.route("GET", path, _page(page), who="public")
        self.route("GET", "/static/*", _static, who="public")
        self.route("POST", "/api/join", _join, who="public")
        self.route("POST", "/api/gm/join", _gm_join, who="public")
        self.route("GET", "/api/state", lambda r: player_state(r.table, r.seat), who="seat")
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
        for name in ("gm_actions", "pictures", "combat"):
            found = part(name)
            if hasattr(found, "register"):
                found.register(self)

    def route(self, method: str, path: str, handler, *, who: str, max_body: int = BODY) -> None:
        if who not in ("seat", "gm", "any", "public"):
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

    def invite(self, token: str) -> str:
        return f"{self.address}/join/{token}"

    @property
    def gm_link(self) -> str:
        return f"{self.gm_address}/gm/{self.table.seats.gm_secret}"

    def _add_seat(self, request: Request) -> dict:
        seat, token = request.table.seats.add(
            request.data.get("name", ""), _characters(request.data))
        request.table.publish("changed", {})
        return {"id": seat.id, "link": self.invite(token)}

    def _new_link(self, request: Request) -> dict:
        seat_id = request.data.get("seat")
        link = self.invite(request.table.seats.new_link(seat_id))
        request.table.end_seat(seat_id)
        return {"link": link}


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


def _cookie(name: str, session: str, secure: bool) -> Reply:
    # Browsers share cookies between ports, so the name keeps two tables apart.
    value = f"{name}={session}; Path=/; HttpOnly; SameSite=Strict; Max-Age={180 * 86400}"
    if secure:
        value += "; Secure"
    return Reply(200, b"{}", "application/json", {"Set-Cookie": value})


def _join(request: Request) -> Reply:
    seat, session = request.table.seats.join(str(request.data.get("token", "")))
    request.table.end_seat(seat.id)
    return _cookie(f"{SEAT_COOKIE}_{request.port}", session, request.public)


def _gm_join(request: Request) -> Reply:
    session = request.table.seats.gm_join(str(request.data.get("secret", "")))
    return _cookie(f"{GM_COOKIE}_{request.port}", session, request.public)


def _older(request: Request) -> dict:
    try:
        before = int(request.query.get("before", ""))
        if not 0 < before < 2**62:
            raise ValueError
    except ValueError:
        raise Refused("Say before which line.") from None
    return {"log": request.table.read(lambda db: log_lines(db, request.seat.id, before=before))}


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
    request.table.act(
        request.seat, character, row["name"], text, str(request.data.get("request") or "")[:100])
    return Reply(202, b"{}", "application/json")


def _seats(request: Request) -> dict:
    online = request.table.online
    return {"seats": [
        {"id": s.id, "name": s.name, "characters": s.characters, "online": s.id in online,
         "joined": bool(s.session)}
        for s in request.table.seats.all()
    ]}


def _remove_seat(request: Request) -> None:
    seat_id = request.data.get("seat")
    request.table.seats.remove(seat_id)
    request.table.end_seat(seat_id)
    request.table.publish("changed", {})


def _pause(request: Request) -> None:
    request.table.pause(request.data.get("paused") is True)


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
        except (SeatError, TurnRefused) as exc:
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
        seat = self._who(route.who)
        data = self._body(route.max_body) if method == "POST" else {}
        result = route.handler(Request(
            self.app.table, seat, data, query, rest, self.app.port, public))
        return result if isinstance(result, Reply) else _json(result or {})

    def _cookie(self, name: str) -> str:
        """Read by hand: other programs on this machine may set odd cookies."""
        name = f"{name}_{self.app.port}"
        for part_ in (self.headers.get("Cookie") or "").split(";"):
            found, _, value = part_.partition("=")
            if found.strip() == name:
                return value.strip()
        return ""

    def _who(self, who: str) -> Seat | None:
        seats = self.app.table.seats
        if who == "public":
            return None
        # A player's own page answers as the player, also on the GM's computer.
        if who in ("seat", "any") and (seat := seats.by_session(self._cookie(SEAT_COOKIE))):
            return seat
        if who in ("gm", "any") and seats.is_gm(self._cookie(GM_COOKIE)):
            return None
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
        seat = self._who("gm" if for_gm else "seat")
        stream = table.open_stream(
            None if for_gm else seat.id, for_gm and query.get("secrets") == "1")
        try:
            # The link may have been replaced while the stream was being opened.
            self._who("gm" if for_gm else "seat")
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
    gm_public: str = "",
) -> tuple[TableServer, App]:
    """Bind first, so that port 0 (any free one) works in tests."""
    server = TableServer((listen, port), Handler)
    try:
        app = App(table, names, server.server_address[1], public, gm_public)
    except BaseException:
        server.server_close()
        raise
    server.RequestHandlerClass = type("TableHandler", (Handler,), {"app": app})
    return server, app
