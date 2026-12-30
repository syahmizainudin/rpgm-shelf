"""The library page's endpoints, mounted at ``/api/games/`` on cbz-webp's console server.

Games themselves never run here: ``play`` mints a token and the page opens the game on the games
server (``gameserver.GameServer``), a different origin.
"""

from __future__ import annotations

import json
from http.server import ThreadingHTTPServer
from pathlib import Path

from cbzwebp.web import serve

from .library import Library

UI_HTML = (Path(__file__).parent / "ui.html").read_bytes()
PREFIX = "/api/games/"
# Permissions a host (harbor) can withhold through ``can``. Standalone, everything is allowed.
PLAY, MANAGE = "games.play", "games.manage"
POST_NEEDS = {
    "play": PLAY,
    "favourite": PLAY,
    "tags": MANAGE,
    "add-root": MANAGE,
    "remove-root": MANAGE,
    "unpack": MANAGE,
    "scan": MANAGE,
}
DENIED = {"error": "you don't have permission for this"}


def _json(obj, status: int = 200) -> tuple[int, dict, bytes]:
    return status, {"Content-Type": "application/json"}, json.dumps(obj).encode()


class GamesAPI:
    """``user_of()`` names the user a request acts for (saves, favourites and play time are per
    user; standalone it is 0; None is a guest, who gets defaults and can't change them).
    ``can(permission)`` says whether they may play (``games.play``) or manage folders and scans
    (``games.manage``)."""

    def __init__(self, library: Library, games, user_of=None, can=None):
        self.lib = library
        self.games = games  # gameserver.GameServer
        self.user_of = user_of or (lambda: 0)
        self.can = can or (lambda permission: True)

    def state(self) -> dict:
        can_play, can_manage = self.can(PLAY), self.can(MANAGE)
        user = self.user_of()
        games = self.lib.games(user_id=user) if can_play else []
        for g in games:
            g["saves"] = self.lib.save_count(user, g["id"]) if user is not None else 0
            if not can_manage:
                g.pop("folder")
        return {
            "games": games,
            "games_roots": self.lib.roots() if can_manage else [],
            "games_can": {"play": can_play, "manage": can_manage},
            "games_remote": can_play and bool(getattr(self.games, "public_url", "")),
        }

    def get(self, action: str, query: dict):
        if action == "cover":
            if not self.can(PLAY):
                return _json(DENIED, 403)
            try:
                data = self.lib.cover(int(query.get("id", "")))
            except KeyError:
                data = None
            if data is None:
                return _json({"error": "no cover"}, 404)
            return 200, {"Content-Type": "image/png", "Cache-Control": "private, max-age=3600"}, data
        return _json({"error": "not found"}, 404)

    def post(self, action: str, body: dict):
        need = POST_NEEDS.get(action)
        if need is None:
            return 404, {"error": "not found"}
        if not self.can(need):
            return 403, DENIED
        if action == "play":
            user = self.user_of()
            if user is None:
                return 401, {"error": "sign in first"}
            try:
                return 200, self.games.play(user, int(body["id"]))
            except KeyError:
                return 404, {"error": "no such game"}
        if action == "favourite":
            user = self.user_of()
            if user is None:
                return 401, {"error": "sign in first"}
            try:
                self.lib.set_favourite(user, int(body["id"]), bool(body.get("on", True)))
            except KeyError:
                return 404, {"error": "no such game"}
            return 200, {"ok": True}
        if action == "tags":
            try:
                return 200, {"tags": self.lib.set_tags(int(body["id"]), body.get("tags"))}
            except KeyError:
                return 404, {"error": "no such game"}
        if action == "add-root":
            return 200, self.lib.add_root(str(body.get("path", "")))
        if action == "unpack":
            try:
                return 200, self.lib.unpack(str(body.get("path", "")), int(body["root"]))
            except KeyError:
                return 404, {"error": "no such folder"}
        if action == "remove-root":
            if not self.lib.remove_root(int(body["id"])):
                return 404, {"error": "no such folder"}
            return 200, {"ok": True}
        return 200, self.lib.scan()  # scan


def serve_games(port: int, library: Library, games) -> ThreadingHTTPServer:
    """This package's console: the games library page at /."""
    return serve(port, UI_HTML, {PREFIX: GamesAPI(library, games)})
