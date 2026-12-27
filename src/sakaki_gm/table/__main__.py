"""Start the table: ``python -m sakaki_gm.table CAMPAIGN --model NAME``."""

from __future__ import annotations

import argparse
import os
import re
import signal
import socket
import sqlite3
import sys
import traceback
from pathlib import Path

from sakaki_gm.local_net import NotLocalError, _is_home_address, require_local_url
from sakaki_gm.table import store
from sakaki_gm.table.helper import Helper
from sakaki_gm.table.host import Busy, Table, _hold
from sakaki_gm.table.joining import Joining
from sakaki_gm.table.meaning import Meaning
from sakaki_gm.table.seats import SeatError, same_name, seat_name
from sakaki_gm.table.server import TOLD, make_server
from sakaki_gm.table.shelf import Shelf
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
    parser.add_argument("--meaning", default="", metavar="MODEL",
                        help="an embedding model of the same server, to find texts that mean nearly the same")
    parser.add_argument("--by-list", action="store_true",
                        help="a trial: actions are read part by part and looked up on the list of the world, instead of the referee")
    parser.add_argument("--first-words", type=float, default=30,
                        help="seconds to wait for a model before asking the next one")
    parser.add_argument("--seat", action="append", default=[], metavar="PLAYER=CHARACTER[,CHARACTER]",
                        help="add a seat, or make a new link for it, and print the link; only for "
                             "the campaign named here, not for those made later")
    parser.add_argument("--public-url", default="", metavar="https://NAME",
                        help="the address of a tunnel that ends on this machine and checks who "
                             "may come in; links use it")
    parser.add_argument("--gm-url", default="", metavar="https://NAME",
                        help="with --public-url: an address of its own for the Game Master's page, "
                             "which then does not exist under the players' address")
    parser.add_argument("--links-file", type=Path, metavar="FILE",
                        help="write the secret links into this private file instead of showing them")
    return parser, parser.parse_args(argv)


def _is_public_url(text: str) -> bool:
    return bool(re.fullmatch(r"https://[a-z0-9-]+(\.[a-z0-9-]+)+", text))


def _write_links(path: Path, text: str) -> None:
    """Nobody else may read them, not even for a moment."""
    new = path.with_name(f"{path.name}.new")
    new.unlink(missing_ok=True)
    try:
        with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            file.write(text)
        new.replace(path)
    except OSError:
        new.unlink(missing_ok=True)
        raise


def _models(names: list[str]) -> list[Model]:
    models = []
    for text in names:
        name, _, effort = text.partition("@")
        models.append(Model(name, {"reasoning_effort": effort} if effort else {}))
    return models


def _wanted_seat(text: str) -> tuple[str, list[str]]:
    player, _, wanted = text.partition("=")
    return seat_name(player), list(filter(None, (part.strip() for part in wanted.split(","))))


def _seat_link(table: Table, app, player: str, names: list[str]) -> tuple[str, str]:
    """The link, and what the Game Master should know.

    The story may have changed since the command was written. That is no reason not to play.
    """
    party = {p.name.casefold(): p for p in table.read(store.load_scene).people if p.party}
    seat = next((s for s in table.seats.all() if same_name(s.name, player)), None)
    if seat is None:
        seat, _code = table.seats.add(player, [])
    characters = [party[name.casefold()].id for name in names if name.casefold() in party]
    trouble = [f"{name} is not in the party, so {player} does not play them."
               for name in names if name.casefold() not in party]
    if characters:
        # Companions come and go in the story, so whoever has one keeps them.
        kept = [p.id for p in party.values() if p.companion and p.id in seat.characters]
        try:
            table.seats.set_characters(seat.id, [*characters, *kept])
        except SeatError:
            trouble.append(f"{player} did not get the characters named with --seat: "
                           "somebody else plays one of them.")
    return app.invite(table.seats.new_link(seat.id)), " ".join(trouble)


def _open(shelf: Shelf, teller: Teller, helper: Helper, by_list: bool = False) -> tuple[Table, str]:
    """The campaign that was played last, or else the first one and the reason."""
    if shelf.current != 1:
        try:
            path = shelf.path(shelf.current)
            Joining.of(path)  # a damaged one is found before anything is opened
            return Table(path, teller, number=shelf.current, helper=helper, by_list=by_list), shelf.trouble
        except Exception as exc:  # noqa: BLE001 - whatever is wrong with it
            traceback.print_exc()
            why = f" {exc}" if isinstance(exc, TOLD) else ""
            shelf.trouble = (
                f"Campaign {shelf.current} could not be opened, so the first one was opened.{why}")
            shelf.choose(1)
    Joining.of(shelf.first)
    return Table(shelf.first, teller, helper=helper, by_list=by_list), shelf.trouble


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
    args.public_url = args.public_url.casefold().removesuffix("/")
    args.gm_url = args.gm_url.casefold().removesuffix("/")
    for option, url in (("--public-url", args.public_url), ("--gm-url", args.gm_url)):
        if url and not _is_public_url(url):
            parser.error(
                f"{option} needs https and a name without a port, such as https://table.example.com.")
    if args.gm_url and (not args.public_url or args.gm_url == args.public_url):
        parser.error("--gm-url needs --public-url with another name.")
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
    teller = Teller(settings, _models(args.model), first_words=args.first_words)
    if args.meaning:
        teller.meaning = Meaning(settings, args.meaning)
    second = teller.aside()
    shelf = Shelf(args.campaign)
    try:
        shelf.file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Another server may have opened another campaign of this shelf.
        _only_one = _hold(shelf.file.with_suffix(".lock"))
        table, notice = _open(shelf, teller, Helper(second), args.by_list)
    except (Busy, SeatError) as exc:
        parser.error(str(exc))
    except sqlite3.DatabaseError as exc:
        parser.error(f"{args.campaign} cannot be used as a campaign: {exc}")
    try:
        names = [*args.name, address]
        server, app = make_server(
            table, address, args.port, names, args.public_url, args.gm_url, shelf)
        app.notice = notice
    except OSError as exc:
        table.stop()
        parser.error(f"Cannot listen on {address}:{args.port}: {exc}")
    if args.links_file:
        # Before a new link ends an old session, make sure that it can be kept.
        try:
            _write_links(args.links_file, "")
        except OSError as exc:
            server.server_close()
            table.stop()
            parser.error(f"--links-file {args.links_file}: {exc}")
    try:
        # All of them are read before the first new link ends an old session.
        wanted = [_wanted_seat(text) for text in args.seat if table.number == 1]
        links = [(player, *_seat_link(table, app, player, names)) for player, names in wanted]
    except SeatError as exc:
        server.server_close()
        table.stop()
        parser.error(str(exc))
    lines = [f"Game Master (keep this one to yourself): {app.gm_link}"]
    lines += [f"{player} (works once): {link}" for player, link, _trouble in links]
    if args.links_file:
        _write_links(args.links_file, "\n".join(lines) + "\n")
        lines = [f"The table is open. The links are in {args.links_file}."]
    lines += filter(None, [notice, *(trouble for _player, _link, trouble in links)])
    if args.seat and not links:
        lines.append("No links for --seat: they are for the first campaign, and another one is open.")
    print("\n".join(lines), flush=True)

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
        app.table.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
