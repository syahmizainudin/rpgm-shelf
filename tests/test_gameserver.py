"""The games server: tokens, files kept inside the game, saves, headers, and cookies ignored."""

import contextlib
import http.client
import io
import json
import os
import socket
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

from helpers import make_game

from rpgmshelf.gameserver import DRAIN_MAX, GameServer, Tokens, public_origin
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


class PublicAddressTests(Base):
    """``public_url``: other devices, through an HTTPS proxy on this computer."""

    HOST = "my-pc.tail1234.ts.net:8443"

    def setUp(self):
        super().setUp()
        self.games.stop()
        self.games = GameServer(self.lib, public_url=f"https://{self.HOST}/").start()
        self.port = self.games.port

    def test_public_origin(self):
        for url, origin in (
            ("https://My-PC.tail1234.ts.net:8443/", "https://my-pc.tail1234.ts.net:8443"),
            ("https://games.lan:443", "https://games.lan"),
            ("https://games.lan.", "https://games.lan"),
            ("https://[fd7a::1]:8443", "https://[fd7a::1]:8443"),
        ):
            self.assertEqual(public_origin(url), origin)
        for bad in (
            "http://x.lan",
            "x.lan:8443",
            "https://",
            "https://x.lan/games",
            "https://x.lan?a=1",
            "https://x.lan#a",
            "https://me:pw@x.lan",
            "https://x.lan:99999",
            "https://x.lan:0",
            "https://a b.lan",
            "https://x.lan;script-src",
        ):
            with self.subTest(bad), self.assertRaises(ValueError):
                public_origin(bad)

    def test_play_gives_both_addresses(self):
        p = self.games.play(1, self.ids["A"])
        self.assertEqual(p["url"], f"https://{self.HOST}{p['path']}")
        self.assertEqual(self.games.httpd.server_address[0], "127.0.0.1")  # still this computer only
        self.assertNotIn("url", GameServer.play(mock.Mock(public_url="", library=self.lib), 1, self.ids["A"]))

    def test_only_that_address(self):
        t = self.token()
        self.assertEqual(self.req("GET", f"/play/{t}/", host=self.HOST)[0], 200)
        self.assertEqual(self.req("GET", f"/play/{t}/")[0], 200)
        for host in ("my-pc.tail1234.ts.net", "my-pc.tail1234.ts.net:443", "evil.example:8443"):
            self.assertEqual(self.req("GET", f"/play/{t}/", host=host)[0], 403, host)

    def test_saves_only_from_that_origin(self):
        url, save = f"/play/{self.token()}/__rpgm/save", {"id": 1, "data": "d"}
        local = f"127.0.0.1:{self.port}"
        for host, origin, status in (
            (self.HOST, f"https://{self.HOST}", 200),
            (self.HOST, f"http://{self.HOST}", 403),
            (self.HOST, "https://my-pc.tail1234.ts.net", 403),  # the library page
            (self.HOST, f"http://{local}", 403),
            (self.HOST, "null", 403),
            (local, f"http://{local}", 200),
            (local, f"https://{self.HOST}", 403),
        ):
            with self.subTest(host=host, origin=origin):
                self.assertEqual(self.req("POST", url, save, {"Origin": origin}, host=host)[0], status)

    def test_a_proxys_headers_change_nothing(self):
        said = {
            "Tailscale-User-Login": "ann@example.com",
            "X-Forwarded-Host": self.HOST,
            "X-Forwarded-Proto": "https",
            "Cookie": "harbor_session=x",
        }
        self.assertEqual(self.req("GET", "/play/nope/", headers=said, host=self.HOST)[0], 401)
        t = self.token()
        self.assertEqual(self.req("GET", f"/play/{t}/", headers=said, host="evil.example")[0], 403)
        plain, with_them = (self.req("GET", f"/play/{t}/", headers=h, host=self.HOST) for h in ({}, said))
        self.assertEqual(plain[2], with_them[2])

    def test_a_large_body_is_not_read_without_a_token(self):
        for path, origin, status in (("nope", None, b"401"), (self.token(), "https://evil.example", b"403")):
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
                extra = f"Origin: {origin}\r\n" if origin else ""
                head = (
                    f"POST /play/{path}/__rpgm/save HTTP/1.1\r\nHost: {self.HOST}\r\n{extra}"
                    f"Content-Type: application/json\r\nContent-Length: {DRAIN_MAX + 1}\r\n\r\n"
                )
                s.sendall(head.encode())  # and no body: the answer must not wait for it
                answer = s.makefile("rb").read()  # ends because the connection is closed
                self.assertIn(status, answer.split(b"\r\n")[0])
                self.assertIn(b"Connection: close", answer)

    def test_a_body_is_never_taken_for_the_next_request(self):
        """A proxy reuses connections between visitors: a request hidden in another's body would get
        an answer meant for someone else."""
        t = self.token()
        hidden = f"GET /play/{t}/ HTTP/1.1\r\nHost: {self.HOST}\r\n\r\n"
        chunked = f"{len(hidden):x}\r\n{hidden}\r\n0\r\n\r\n"
        length, json_type = f"Content-Length: {len(hidden)}\r\n", "Content-Type: application/json\r\n"
        for what, line, headers, body in (
            ("GET", f"GET /play/{t}/js/main.js", length, hidden),
            ("HEAD", f"HEAD /play/{t}/", length, hidden),
            ("PUT", f"PUT /play/{t}/", length, hidden),
            ("OPTIONS", f"OPTIONS /play/{t}/", length, hidden),
            ("GET chunked", f"GET /play/{t}/", "Transfer-Encoding: chunked\r\n", chunked),
            ("POST chunked", f"POST /play/{t}/x", json_type + "Transfer-Encoding: chunked\r\n", chunked),
            ("POST type", f"POST /play/{t}/x", "Content-Type: text/plain\r\n" + length, hidden),
            ("POST token", "POST /play/nope/x", json_type + length, hidden),
        ):
            with self.subTest(what), socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
                s.sendall(f"{line} HTTP/1.1\r\nHost: {self.HOST}\r\n{headers}\r\n{body}".encode())
                answer = s.makefile("rb").read()  # ends because the connection is closed
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1, answer[:300])

    def test_a_stalled_connection_is_dropped(self):
        self.games.httpd.RequestHandlerClass.timeout = 0.2
        line = f"POST /play/{self.token()}/__rpgm/save HTTP/1.1"
        head = f"{line}\r\nHost: {self.HOST}\r\nContent-Length: 9\r\n\r\n"
        for sent in ("", head):  # says nothing; or never sends the body it promised
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
                s.sendall(sent.encode())
                self.assertEqual(s.recv(100), b"")

    def test_a_large_save_still_works_on_a_kept_connection(self):
        t = self.token()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        for data in ("x" * (DRAIN_MAX * 3), "small"):
            body = json.dumps({"id": 1, "data": data})
            h = {"Host": self.HOST, "Content-Type": "application/json", "Origin": f"https://{self.HOST}"}
            conn.request("POST", f"/play/{t}/__rpgm/save", body, h)
            r = conn.getresponse()
            self.assertEqual((r.status, r.read(), r.getheader("Connection")), (200, b'{"ok": true}', None))
        conn.close()
        self.assertEqual(self.lib.saves(1, self.ids["A"]), {"1": "small"})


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
