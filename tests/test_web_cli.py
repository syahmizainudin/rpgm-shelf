"""The library page's API (and its permission hooks) and the command line."""

import contextlib
import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path

from helpers import PNG, make_game, zip_game

from rpgmshelf import cli
from rpgmshelf.gameserver import GameServer
from rpgmshelf.library import Library
from rpgmshelf.web import GamesAPI, serve_games


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        make_game(self.dir / "Games" / "A", title="A")
        make_game(self.dir / "Games" / "Z", title="Z", engine="mz", cover=None)
        self.lib = Library(self.dir / "games.db")
        self.games = GameServer(self.lib).start()
        self.server = serve_games(0, self.lib, self.games)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.games.stop()
        self.lib.close()
        self.tmp.cleanup()

    def req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {}
        if body is not None:
            h = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"}
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
        r = conn.getresponse()
        raw, ctype = r.read(), r.getheader("Content-Type", "")
        conn.close()
        return r.status, (json.loads(raw) if ctype.startswith("application/json") else raw)

    def test_page_state_and_play(self):
        status, page = self.req("GET", "/")
        self.assertIn(b"<title>Games</title>", page)
        self.assertIn(rb"location.hash.match(/^#game\/(\d+)$/)", page)  # harbor opens games with it
        status, root = self.req("POST", "/api/games/add-root", {"path": str(self.dir / "Games")})
        self.assertEqual((status, root["games"]), (200, 2))
        st = self.req("GET", "/api/state")[1]
        self.assertEqual(
            {k for k in st if k.startswith("games")}, {"games", "games_roots", "games_can", "games_remote"}
        )
        a = next(g for g in st["games"] if g["title"] == "A")
        self.assertEqual(self.req("GET", f"/api/games/cover?id={a['id']}"), (200, PNG))
        z = next(g for g in st["games"] if g["title"] == "Z")
        self.assertEqual(self.req("GET", f"/api/games/cover?id={z['id']}")[0], 404)
        status, play = self.req("POST", "/api/games/play", {"id": a["id"]})
        self.assertEqual((status, play["port"]), (200, self.games.port))
        self.assertEqual(self.games.tokens.check(play["token"]), (0, a["id"]))  # standalone: user 0
        self.assertEqual(play["path"], f"/play/{play['token']}/")
        self.assertEqual(self.req("POST", "/api/games/play", {"id": z["id"]})[0], 200)  # MZ plays too
        self.assertEqual(self.req("POST", "/api/games/play", {"id": 999})[0], 404)
        self.assertEqual(self.req("POST", "/api/games/scan", {})[1]["updated"], 2)
        self.assertEqual(self.req("POST", "/api/games/remove-root", {"id": root["id"]})[0], 200)
        self.assertEqual(self.req("GET", "/api/state")[1]["games"], [])

    def test_permission_hooks(self):
        self.lib.add_root(str(self.dir / "Games"))
        gid = self.lib.games()[0]["id"]
        allowed = set()
        api = GamesAPI(self.lib, self.games, user_of=lambda: 7, can=lambda p: p in allowed)
        st = api.state()
        self.assertEqual(
            (st["games"], st["games_roots"], st["games_can"]), ([], [], {"play": False, "manage": False})
        )
        self.assertEqual(api.post("play", {"id": gid})[0], 403)
        self.assertEqual(api.post("scan", {})[0], 403)
        self.assertEqual(api.get("cover", {"id": str(gid)})[0], 403)
        allowed.add("games.play")
        st = api.state()
        self.assertTrue(st["games"])
        self.assertNotIn("folder", st["games"][0])  # a server path: only for managers
        self.assertEqual(st["games_roots"], [])
        self.assertEqual(api.post("add-root", {"path": "/x"})[0], 403)
        status, play = api.post("play", {"id": gid})
        self.assertEqual(status, 200)
        self.assertEqual(self.games.tokens.check(play["token"])[0], 7)
        api_guest = GamesAPI(self.lib, self.games, user_of=lambda: None, can=lambda p: True)
        self.assertEqual(api_guest.post("play", {"id": gid})[0], 401)
        self.assertEqual(api.post("nope", {})[0], 404)

    def test_unpack(self):
        root = self.lib.add_root(str(self.dir / "Games"))["id"]
        make_game(self.dir / "src" / "Q", title="Q")
        z = zip_game(self.dir / "src" / "Q", self.dir / "Q.zip")
        status, g = self.req("POST", "/api/games/unpack", {"path": str(z), "root": root})
        self.assertEqual((status, g["title"], g["folder"]), (200, "Q", str(self.dir / "Games" / "Q")), g)
        status, err = self.req("POST", "/api/games/unpack", {"path": str(z), "root": 999})
        self.assertEqual((status, err), (404, {"error": "no such folder"}))
        self.assertEqual(
            self.req("POST", "/api/games/unpack", {"path": str(self.dir / "x.zip"), "root": root})[0], 400
        )
        api = GamesAPI(self.lib, self.games, user_of=lambda: 7, can=lambda p: p == "games.play")
        self.assertEqual(api.post("unpack", {"path": str(z), "root": root})[0], 403)

    def test_favourites_and_tags(self):
        self.lib.add_root(str(self.dir / "Games"))
        gid = self.lib.games()[0]["id"]
        allowed = {"games.play"}
        api = GamesAPI(self.lib, self.games, user_of=lambda: 7, can=lambda p: p in allowed)
        self.assertEqual(api.post("favourite", {"id": gid, "on": True}), (200, {"ok": True}))
        self.assertEqual(api.post("favourite", {"id": 999})[0], 404)
        self.assertEqual(api.post("tags", {"id": gid, "tags": ["x"]})[0], 403)  # managers only
        allowed.add("games.manage")
        self.assertEqual(
            api.post("tags", {"id": gid, "tags": ["x", "X", " y "]}), (200, {"tags": ["x", "y"]})
        )
        with self.assertRaises(ValueError):
            api.post("tags", {"id": gid, "tags": "x"})
        api.post("play", {"id": gid})
        g = next(g for g in api.state()["games"] if g["id"] == gid)
        self.assertEqual((g["favourite"], g["tags"], g["play_seconds"]), (True, ["x", "y"], 0))
        self.assertIsNotNone(g["last_played_at"])
        other = GamesAPI(self.lib, self.games, user_of=lambda: 8, can=lambda p: True)
        g = next(g for g in other.state()["games"] if g["id"] == gid)
        self.assertEqual((g["favourite"], g["tags"], g["last_played_at"]), (False, ["x", "y"], None))
        guest = GamesAPI(self.lib, self.games, user_of=lambda: None, can=lambda p: True)
        self.assertEqual(guest.post("favourite", {"id": gid})[0], 401)
        self.assertFalse(next(g for g in guest.state()["games"] if g["id"] == gid)["favourite"])


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        make_game(self.dir / "Games" / "A", title="Alpha")
        make_game(self.dir / "Games" / "D", title="Desk", nwjs=True)
        self.db = str(self.dir / "games.db")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--db", self.db, *args])
        return code, out.getvalue(), err.getvalue()

    def test_commands(self):
        code, out, _ = self.run_cli("add", str(self.dir / "Games"))
        self.assertEqual(code, 0)
        self.assertIn("2 game(s)", out)
        code, out, _ = self.run_cli("list")
        self.assertIn("Alpha  (MV)", out)
        self.assertIn("Desk  (MV)  [may need NW.js]", out)
        self.assertIn("Games", self.run_cli("roots")[1])
        self.assertIn("0 added, 2 updated, 0 missing.", self.run_cli("scan")[1])
        code, _, err = self.run_cli("add", str(self.dir / "nope"))
        self.assertEqual(code, 2)
        self.assertIn("not a folder", err)
        make_game(self.dir / "src" / "Q", title="Quest")
        z = zip_game(self.dir / "src" / "Q", self.dir / "Q.zip", prefix="Q/")
        code, out, _ = self.run_cli("unpack", str(z), str(self.dir / "Games"))
        self.assertEqual((code, out), (0, f"Unpacked Quest (MV) into {self.dir / 'Games' / 'Q'}.\n"))
        code, _, err = self.run_cli("unpack", str(z), str(self.dir / "src"))
        self.assertEqual(code, 2)
        self.assertIn("not a game folder", err)


if __name__ == "__main__":
    unittest.main()
