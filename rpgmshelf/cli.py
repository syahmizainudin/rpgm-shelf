"""Command line: ``rpgm-shelf ui``, ``add``, ``unpack``, ``scan``, ``roots`` and ``list``."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import webbrowser
from pathlib import Path

from cbzwebp.core import normalize_path

from . import __version__
from .library import Library, default_db


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="rpgm-shelf", description="A library and browser player for RPG Maker MV games."
    )
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    ap.add_argument(
        "--db",
        default=os.environ.get("RPGM_SHELF_DB") or str(default_db()),
        help="library database (default $RPGM_SHELF_DB or ~/.local/share/rpgm-shelf/games.db)",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("ui", help="start the games library in your browser")
    u.add_argument(
        "-p", "--port", type=int, default=8770, help="library page port on 127.0.0.1 (default 8770)"
    )
    u.add_argument(
        "--games-port", type=int, default=8771, help="port the games run on, 127.0.0.1 (default 8771)"
    )
    u.add_argument("--open", action="store_true", help="open it in a browser")
    u.add_argument("--no-scan", action="store_true", help="don't rescan the folders at start-up")
    u.add_argument(
        "--local-saves",
        action="store_true",
        help="keep saves in each game's own save/ folder, shared with desktop play and by every user",
    )
    a = sub.add_parser("add", help="add a folder of games and scan it")
    a.add_argument("folder")
    z = sub.add_parser("unpack", help="unpack a game zip into a new folder in a game folder")
    z.add_argument("zip")
    z.add_argument("folder", help="the game folder to unpack into (one added with 'add')")
    sub.add_parser("scan", help="rescan every folder for new, changed and missing games")
    sub.add_parser("roots", help="list the game folders")
    sub.add_parser("list", help="list the games")
    return ap


def _counts(c: dict) -> str:
    return f"{c['added']} added, {c['updated']} updated, {c['missing']} missing."


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        lib = Library(args.db, local_saves=getattr(args, "local_saves", False))
    except OSError as e:
        print(f"rpgm-shelf: cannot open {args.db}: {e}", file=sys.stderr)
        return 2
    try:
        if args.cmd == "ui":
            return cmd_ui(lib, args)
        if args.cmd == "add":
            root = lib.add_root(args.folder)
            print(f"Added {root['path']}: {root['games']} game(s).")
        elif args.cmd == "unpack":
            want = normalize_path(args.folder)
            root = next((r for r in lib.roots() if Path(r["path"]) == want), None)
            if root is None:
                raise ValueError(f"not a game folder: {want} (add it first: rpgm-shelf add <folder>)")
            game = lib.unpack(args.zip, root["id"])
            print(f"Unpacked {game['title']} ({game['engine'].upper()}) into {game['folder']}.")
        elif args.cmd == "scan":
            print(_counts(lib.scan()))
        elif args.cmd == "roots":
            roots = lib.roots()
            for r in roots:
                print(f"{r['path']}  ({r['games']} games)")
            if not roots:
                print("No folders yet: rpgm-shelf add <folder>")
        elif args.cmd == "list":
            games = lib.games()
            for g in games:
                flags = "" if g["playable"] else "  [not playable yet]"
                flags += "  [may need NW.js]" if g["nwjs"] else ""
                print(f"{g['title']}  ({g['engine'].upper()}){flags}  {g['folder']}")
            print(f"{len(games)} game(s).")
    except (ValueError, OSError) as e:
        print(f"rpgm-shelf: {e}", file=sys.stderr)
        return 2
    finally:
        lib.close()
    return 0


def cmd_ui(lib: Library, args) -> int:
    from .gameserver import GameServer
    from .web import serve_games

    try:
        games = GameServer(lib, args.games_port).start()
    except OSError as e:
        print(f"rpgm-shelf: cannot listen on 127.0.0.1:{args.games_port}: {e}", file=sys.stderr)
        return 2
    try:
        server = serve_games(args.port, lib, games)
    except OSError as e:
        games.stop()
        print(f"rpgm-shelf: cannot listen on 127.0.0.1:{args.port}: {e}", file=sys.stderr)
        return 2
    url = f"http://127.0.0.1:{args.port}/"
    print(f"rpgm-shelf: {url}  (games on port {games.port}; Ctrl+C to stop)", flush=True)
    if not args.no_scan and lib.roots():
        print(_counts(lib.scan()), flush=True)

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping…", flush=True)
    finally:
        server.server_close()
        games.stop()
    return 0
