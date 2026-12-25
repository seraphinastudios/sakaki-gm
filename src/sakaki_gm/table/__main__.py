"""Start the table: ``python -m sakaki_gm.table CAMPAIGN --model NAME``."""

from __future__ import annotations

import argparse
import signal
import socket
import sqlite3
import sys
from pathlib import Path

from sakaki_gm.local_net import NotLocalError, _is_home_address, require_local_url
from sakaki_gm.table import store
from sakaki_gm.table.host import Busy, Table
from sakaki_gm.table.seats import SeatError
from sakaki_gm.table.server import make_server
from sakaki_gm.table.teller import Model, Teller


def _arguments(argv):
    parser = argparse.ArgumentParser(prog="sakaki-table", description="A D&D table in the browser.")
    parser.add_argument("campaign", type=Path, help="the campaign's .db file")
    parser.add_argument("--demo", action="store_true",
                        help="write a small adventure into the file if it does not exist")
    parser.add_argument("--listen", default="127.0.0.1", metavar="ADDRESS",
                        help="this machine's address in the home network (default: only this machine)")
    parser.add_argument("--name", action="append", default=[],
                        help="a name players use for this machine; the first is used in links")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--url", default="http://127.0.0.1:11434/v1", help="the model server")
    parser.add_argument("--key-file", type=Path, help="a file with the model server's key")
    parser.add_argument("--model", action="append", required=True,
                        help="may be given several times, best first; NAME@none sends reasoning_effort")
    parser.add_argument("--first-words", type=float, default=30,
                        help="seconds to wait for a model before asking the next one")
    parser.add_argument("--seat", action="append", default=[], metavar="PLAYER=CHARACTER[,CHARACTER]",
                        help="add a seat, or make a new link for it, and print the link")
    return parser, parser.parse_args(argv)


def _models(names: list[str]) -> list[Model]:
    models = []
    for text in names:
        name, _, effort = text.partition("@")
        models.append(Model(name, {"reasoning_effort": effort} if effort else {}))
    return models


def _seat_link(table: Table, app, text: str) -> str:
    player, _, wanted = text.partition("=")
    party = {p.name.casefold(): p.id for p in table.read(store.load_scene).people if p.party}
    characters = []
    for name in filter(None, (part.strip() for part in wanted.split(","))):
        if name.casefold() not in party:
            raise SeatError(f"{name} is not in the party.")
        characters.append(party[name.casefold()])
    known = next(
        (s for s in table.seats.all() if s.name.casefold() == player.strip().casefold()), None)
    if known:
        if characters:
            table.seats.set_characters(known.id, characters)
        return app.invite(table.seats.new_link(known.id))
    return app.invite(table.seats.add(player, characters)[1])


def main(argv=None) -> int:
    parser, args = _arguments(argv)
    try:
        address = socket.gethostbyname(args.listen)
    except OSError as exc:
        parser.error(f"--listen {args.listen}: {exc}")
    if not _is_home_address(address):
        parser.error("--listen needs one address of this machine in the home network.")
    if not 0 < args.port < 65536:
        parser.error("--port must be between 1 and 65535.")
    if not args.campaign.exists():
        if not args.demo:
            parser.error(f"{args.campaign} does not exist. Add --demo for a small adventure.")
        from sakaki_gm.table.demo import build

        args.campaign.parent.mkdir(parents=True, exist_ok=True)
        build(args.campaign)[0].close()
    try:
        require_local_url(args.url)
        key = args.key_file.read_text().strip() if args.key_file else "local"
    except (NotLocalError, OSError) as exc:
        parser.error(str(exc))
    settings = {"base_url": args.url, "api_key": key}
    teller, recapper = (
        Teller(settings, _models(args.model), first_words=args.first_words) for _ in range(2))
    try:
        table = Table(args.campaign, teller, recapper=recapper)
    except (Busy, SeatError) as exc:
        parser.error(str(exc))
    except sqlite3.DatabaseError as exc:
        parser.error(f"{args.campaign} cannot be used as a campaign: {exc}")
    try:
        names = [*args.name, address]
        server, app = make_server(table, address, args.port, names)
    except OSError as exc:
        table.stop()
        parser.error(f"Cannot listen on {address}:{args.port}: {exc}")
    try:
        links = [(text.partition("=")[0], _seat_link(table, app, text)) for text in args.seat]
    except SeatError as exc:
        server.server_close()
        table.stop()
        parser.error(str(exc))
    print(f"Game Master (keep this one to yourself): {app.gm_link}")
    for player, link in links:
        print(f"{player} (works once): {link}")
    sys.stdout.flush()

    def end(*_args):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # once is enough
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, end)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Closing the table.")
    finally:
        server.server_close()
        table.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
