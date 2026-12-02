"""The games server: tokens, files kept inside the game, saves, headers, and cookies ignored."""

import contextlib
import http.client
import io
import json
import os
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

from helpers import make_game

from rpgmshelf.gameserver import GameServer, Tokens
from rpgmshelf.library import Library


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.root = make_game(self.dir / "Games" / "A", title="A")
        make_game(self.dir / "Games" / "B", title="B")
        make_game(self.dir / "Games" / "Z", title="Z", engine="mz")
        (self.dir / "secret.txt").write_text("outside the game")
        self.lib = Library(self.dir / "games.db")
        self.lib.add_root(str(self.dir / "Games"))
        self.ids = {g["title"]: g["id"] for g in self.lib.games()}
        self.games = GameServer(self.lib).start()
        self.port = self.games.port

    def tearDown(self):
        self.games.stop()
        self.lib.close()
        self.tmp.cleanup()

    def token(self, user=1, game="A"):
        return self.games.play(user, self.ids[game])["token"]

    def req(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": host or f"127.0.0.1:{self.port}", **(headers or {})}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        out = r.status, dict(r.getheaders()), r.read()
        conn.close()
        return out


class FileTests(Base):
    def test_index_gets_the_shim_before_main(self):
        t = self.token()
        status, headers, body = self.req("GET", f"/play/{t}/")
        self.assertEqual(status, 200)
        self.assertIn(
            b'<script src="__rpgm/shim.js"></script><script type="text/javascript" src="js/main.js">', body
        )
        self.assertLess(body.index(b"rpg_core.js"), body.index(b"__rpgm/shim.js"))
        self.assertIn(b'<script src="__rpgm/clock.js"></script><script src="__rpgm/shim.js">', body)
        status, headers, clock = self.req("GET", f"/play/{t}/__rpgm/clock.js")
        self.assertIn(b'"played"', clock)
        self.assertTrue(headers["Content-Type"].startswith("text/javascript"))
        self.assertEqual(self.req("GET", f"/play/{t}/index.html")[2], body)
        status, headers, shim = self.req("GET", f"/play/{t}/__rpgm/shim.js")
        self.assertIn(b"StorageManager.save = ", shim)
        self.assertNotIn(b"saveZip", shim)
        self.assertTrue(headers["Content-Type"].startswith("text/javascript"))

    def test_mz_gets_the_mz_shim(self):
        t = self.token(game="Z")
        status, _, body = self.req("GET", f"/play/{t}/")
        self.assertEqual(status, 200)
        self.assertIn(
            b'<script src="__rpgm/shim.js"></script><script type="text/javascript" src="js/main.js">', body
        )
        shim = self.req("GET", f"/play/{t}/__rpgm/shim.js")[2]
        self.assertIn(b"StorageManager.saveZip = ", shim)
        self.assertNotIn(b"StorageManager.save = ", shim)

    def test_mz_save_ids(self):
        t = self.token(game="Z")
        url = f"/play/{t}/__rpgm/save"
        for i in (-1, 0, 1, 21):  # config, global, file0 (autosave), file20
            self.assertEqual(self.req("POST", url, {"id": i, "data": "eJw="})[0], 200, i)
        self.assertEqual(
            set(json.loads(self.req("GET", f"/play/{t}/__rpgm/saves")[2])), {"-1", "0", "1", "21"}
        )

    def test_headers_on_every_answer(self):
        t = self.token()
        for path in (f"/play/{t}/", f"/play/{t}/js/main.js", f"/play/{t}/nope", "/play/bad/x", "/"):
            _, headers, _ = self.req("GET", path)
            self.assertEqual(headers["Referrer-Policy"], "no-referrer", path)
            self.assertEqual(headers["Cache-Control"], "no-store", path)
            self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertIn("connect-src 'self'", headers["Content-Security-Policy"])
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_frame_ancestors_for_a_host(self):
        g = GameServer(self.lib, frame_ancestors="http://127.0.0.1:8765").start()
        try:
            t = g.play(1, self.ids["A"])["token"]
            conn = http.client.HTTPConnection("127.0.0.1", g.port, timeout=10)
            conn.request("GET", f"/play/{t}/", headers={"Host": f"127.0.0.1:{g.port}"})
            policy = conn.getresponse().getheader("Content-Security-Policy")
            conn.close()
            self.assertIn("frame-ancestors http://127.0.0.1:8765", policy)
        finally:
            g.stop()

    def test_stays_inside_the_game(self):
        t = self.token()
        link = self.root / "img" / "out.png"
        os.symlink(self.dir / "secret.txt", link)
        for path in (
            "../../../secret.txt",
            "%2e%2e/%2e%2e/%2e%2e/secret.txt",
            "img/out.png",
            "%2Fetc%2Fpasswd",
            "..%5c..%5csecret.txt",
            "js/../../B/index.html",
        ):
            status, _, body = self.req("GET", f"/play/{t}/{path}")
            self.assertEqual(status, 404, path)
            self.assertNotIn(b"outside the game", body)

    def test_range_for_audio(self):
        t = self.token()
        full = (self.root / "audio" / "bgm" / "Theme.ogg").read_bytes()
        status, headers, body = self.req("GET", f"/play/{t}/audio/bgm/Theme.ogg")
        self.assertEqual((status, body, headers["Content-Type"]), (200, full, "audio/ogg"))
        status, headers, body = self.req(
            "GET", f"/play/{t}/audio/bgm/Theme.ogg", headers={"Range": "bytes=10-19"}
        )
        self.assertEqual(
            (status, body, headers["Content-Range"]), (206, full[10:20], f"bytes 10-19/{len(full)}")
        )
        status, _, body = self.req("GET", f"/play/{t}/audio/bgm/Theme.ogg", headers={"Range": "bytes=-5"})
        self.assertEqual((status, body), (206, full[-5:]))
        status, headers, _ = self.req(
            "GET", f"/play/{t}/audio/bgm/Theme.ogg", headers={"Range": f"bytes={len(full)}-"}
        )
        self.assertEqual(status, 416)
        status, headers, body = self.req("HEAD", f"/play/{t}/audio/bgm/Theme.ogg")
        self.assertEqual((status, body, headers["Content-Length"]), (200, b"", str(len(full))))

    def test_index_without_main_js(self):
        (self.root / "index.html").write_text("<html><script src='other.js'></script></html>")
        self.assertEqual(self.req("GET", f"/play/{self.token()}/")[0], 404)

    def test_bare_token_redirects_to_its_folder(self):
        t = self.token()
        status, headers, _ = self.req("GET", f"/play/{t}")
        self.assertEqual((status, headers["Location"]), (301, f"/play/{t}/"))


class TokenTests(Base):
    def test_unknown_expired_and_wrong_host(self):
        self.assertEqual(self.req("GET", "/play/nope/index.html")[0], 401)
        self.assertEqual(self.req("GET", "/index.html")[0], 404)
        t = self.token()
        self.assertEqual(self.req("GET", f"/play/{t}/", host="evil.example")[0], 403)
        self.assertEqual(self.req("GET", f"/play/{t}/", host=f"localhost:{self.port}")[0], 200)
        tokens = Tokens(ttl=0.05)
        short = tokens.mint(1, 2)
        self.assertEqual(tokens.check(short), (1, 2))
        time.sleep(0.1)
        self.assertIsNone(tokens.check(short))

    def test_use_extends_a_token(self):
        tokens = Tokens(ttl=0.3)
        t = tokens.mint(1, 2)
        for _ in range(4):
            time.sleep(0.1)
            self.assertEqual(tokens.check(t), (1, 2))

    def test_missing_games_cant_be_played(self):
        self.assertTrue(self.games.play(1, self.ids["Z"])["token"])  # MZ plays
        with self.assertRaises(KeyError):
            self.games.play(1, 999)

    def test_a_game_removed_after_its_token(self):
        t = self.token()
        (self.root / "index.html").rename(self.root / "gone.html")
        self.lib.scan()
        self.assertEqual(self.req("GET", f"/play/{t}/")[0], 404)


class SaveTests(Base):
    def test_saves_belong_to_the_tokens_user_and_game(self):
        ann, bo, ann_b = self.token(1), self.token(2), self.token(1, "B")
        self.assertEqual(self.req("POST", f"/play/{ann}/__rpgm/save", {"id": 1, "data": "ann slot"})[0], 200)
        self.assertEqual(self.req("POST", f"/play/{ann}/__rpgm/save", {"id": 0, "data": "global"})[0], 200)
        self.assertEqual(
            json.loads(self.req("GET", f"/play/{ann}/__rpgm/saves")[2]), {"1": "ann slot", "0": "global"}
        )
        self.assertEqual(json.loads(self.req("GET", f"/play/{bo}/__rpgm/saves")[2]), {})
        self.assertEqual(json.loads(self.req("GET", f"/play/{ann_b}/__rpgm/saves")[2]), {})
        self.assertEqual(self.req("POST", f"/play/{ann}/__rpgm/remove", {"id": "1"})[0], 200)
        self.assertEqual(self.lib.saves(1, self.ids["A"]), {"0": "global"})

    def test_refused_posts(self):
        t = self.token()
        url = f"/play/{t}/__rpgm/save"
        self.assertEqual(self.req("POST", url, {"id": "x", "data": "d"})[0], 400)
        self.assertEqual(self.req("POST", url, {"id": 1, "data": 5})[0], 400)
        self.assertEqual(
            self.req("POST", url, {"id": 1, "data": "d"}, {"Origin": "http://evil.example"})[0], 403
        )
        ok_origin = {"Origin": f"http://127.0.0.1:{self.port}"}
        self.assertEqual(self.req("POST", url, {"id": 1, "data": "d"}, ok_origin)[0], 200)
        self.assertEqual(
            self.req("POST", url, {"id": 1, "data": "d"}, {"Content-Type": "text/plain"})[0], 415
        )
        self.assertEqual(self.req("POST", "/play/nope/__rpgm/save", {"id": 1, "data": "d"})[0], 401)
        self.assertEqual(self.req("POST", f"/play/{t}/js/main.js", {"id": 1})[0], 404)
        self.assertEqual(self.req("PUT", url, {"id": 1})[0], 405)


class PlayTimeTests(Base):
    def test_play_marks_last_played(self):
        before = time.time()
        self.token(1)
        a = next(g for g in self.lib.games(user_id=1) if g["title"] == "A")
        self.assertGreaterEqual(a["last_played_at"], before)
        self.assertIsNone(next(g for g in self.lib.games(user_id=2) if g["title"] == "A")["last_played_at"])

    def test_credit_is_capped_by_the_time_that_passed(self):
        tokens = Tokens()
        clock = [100.0]
        with mock.patch("rpgmshelf.gameserver.time.monotonic", lambda: clock[0]):
            t = tokens.mint(1, 2)
            clock[0] += 60
            self.assertEqual(tokens.credit(t, 60), 60)
            clock[0] += 10
            self.assertEqual(tokens.credit(t, 3600), 11)  # 10 s passed (plus a second of slack)
            self.assertEqual(tokens.credit(t, 3600), 1)  # straight after: nothing more
            self.assertEqual(tokens.credit(t, -50), 0)
            self.assertEqual(tokens.credit("nope", 60), 0)
            self.assertEqual(tokens.credit(t, float("-inf")), 0)
            clock[0] += 5
            self.assertEqual(tokens.credit(t, float("inf")), 6)  # JSON's 1e999: capped, not a crash
            for bad in ("60", None, True, float("nan")):
                with self.assertRaises(ValueError):
                    tokens.credit(t, bad)

    def test_played_adds_to_the_tokens_user_and_game(self):
        t = self.token(1)
        self.games.tokens._reported[t] -= 30  # as if the game had been open for 30 seconds
        self.assertEqual(self.req("POST", f"/play/{t}/__rpgm/played", {"seconds": 5000})[0], 200)
        mine = {g["title"]: g["play_seconds"] for g in self.lib.games(user_id=1)}
        self.assertTrue(30 <= mine["A"] <= 32, mine)
        self.assertEqual((mine["B"], self.lib.games(user_id=2)[0]["play_seconds"]), (0, 0))
        self.assertEqual(self.req("POST", f"/play/{t}/__rpgm/played", {"seconds": "x"})[0], 400)
        self.assertEqual(self.req("POST", "/play/nope/__rpgm/played", {"seconds": 5})[0], 401)


class CookieAndLogTests(Base):
    def test_a_hosts_cookie_changes_nothing(self):
        t = self.token()
        self.req("POST", f"/play/{t}/__rpgm/save", {"id": 1, "data": "mine"})
        cookie = {"Cookie": "harbor_session=abc123; other=1"}
        for path in (
            f"/play/{t}/",
            f"/play/{t}/__rpgm/saves",
            "/play/nope/__rpgm/saves",
            f"/play/{t}/js/main.js",
        ):
            plain, with_cookie = self.req("GET", path), self.req("GET", path, headers=cookie)
            self.assertEqual(plain[0], with_cookie[0], path)
            self.assertEqual(plain[2], with_cookie[2], path)
            drop = {"Date"}
            self.assertEqual(
                {k: v for k, v in plain[1].items() if k not in drop},
                {k: v for k, v in with_cookie[1].items() if k not in drop},
                path,
            )
            self.assertNotIn("Set-Cookie", with_cookie[1])

    def test_nothing_is_logged(self):
        t = self.token()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.req("GET", f"/play/{t}/")
            self.req("GET", f"/play/{t}/missing.png")
            self.req("GET", "/play/nope/")
            time.sleep(0.1)
        self.assertEqual(err.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
