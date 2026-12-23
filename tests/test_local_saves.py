"""Local saves: with ``Library(local_saves=True)`` a game's saves are its own save/ files."""

import base64
import http.client
import json
import os
import tempfile
import unittest
from pathlib import Path

from helpers import make_game

from rpgmshelf.gameserver import LOCAL_ON, GameServer
from rpgmshelf.library import Library

# What MZ's pako zip looks like to JavaScript: a binary string, one byte per character.
ZIP = "".join(chr(i) for i in range(256)) * 3


class Base(unittest.TestCase):
    local = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.mv = make_game(self.dir / "Games" / "MV", title="MV")
        self.www = make_game(self.dir / "Games" / "Deployed", title="Deployed", www=True)
        self.mz = make_game(self.dir / "Games" / "MZ", title="MZ", engine="mz")
        self.lib = Library(self.dir / "games.db", local_saves=self.local)
        self.lib.add_root(str(self.dir / "Games"))
        self.ids = {g["title"]: g["id"] for g in self.lib.games()}

    def tearDown(self):
        self.lib.close()
        self.tmp.cleanup()

    def db_saves(self):
        return self.lib._q("SELECT count(*) AS n FROM saves")[0]["n"]


class MVTests(Base):
    def test_files_named_as_the_engine_names_them(self):
        g = self.ids["MV"]
        for n in (-1, 0, 1, 3):
            self.lib.put_save(1, g, n, f"Q0{n + 1}AbC+/=")
        names = sorted(p.name for p in (self.mv / "save").iterdir())
        self.assertEqual(names, ["config.rpgsave", "file1.rpgsave", "file3.rpgsave", "global.rpgsave"])
        self.assertEqual((self.mv / "save" / "file3.rpgsave").read_text(), "Q04AbC+/=")
        self.assertEqual(self.db_saves(), 0)

    def test_every_user_shares_them(self):
        g = self.ids["MV"]
        self.lib.put_save(1, g, 1, "AAAA")
        self.assertEqual(self.lib.saves(2, g), {"1": "AAAA"})
        self.assertEqual(self.lib.save_count(2, g), 1)

    def test_reads_what_the_engine_wrote(self):
        (self.mv / "save").mkdir()
        (self.mv / "save" / "global.rpgsave").write_text("R2xvYmFs")
        (self.mv / "save" / "file2.rpgsave").write_text("U2xvdA==")
        (self.mv / "save" / "file2.rpgsave.bak").write_text("not one")
        (self.mv / "save" / "file0.rpgsave").write_text("no slot 0 in MV")
        self.assertEqual(self.lib.saves(1, self.ids["MV"]), {"0": "R2xvYmFs", "2": "U2xvdA=="})
        self.assertEqual(self.lib.save_count(1, self.ids["MV"]), 1)

    def test_deployed_game_saves_in_www(self):
        self.lib.put_save(1, self.ids["Deployed"], 1, "AAAA")
        self.assertTrue((self.www / "save" / "file1.rpgsave").is_file())
        self.assertEqual(self.www.name, "www")

    def test_remove(self):
        g = self.ids["MV"]
        self.lib.put_save(1, g, 1, "AAAA")
        self.assertTrue(self.lib.remove_save(1, g, 1))
        self.assertFalse((self.mv / "save" / "file1.rpgsave").exists())
        self.assertFalse(self.lib.remove_save(1, g, 1))

    def test_uncompressed_json_is_refused(self):
        with self.assertRaises(ValueError):
            self.lib.put_save(1, self.ids["MV"], 1, '{"party": 1}')
        self.assertFalse((self.mv / "save").exists())


class MZTests(Base):
    def test_zip_written_as_the_engine_writes_it(self):
        g = self.ids["MZ"]
        data = base64.b64encode(ZIP.encode("latin-1")).decode()
        self.lib.put_save(1, g, 1, data)  # file0: the autosave
        self.lib.put_save(1, g, -1, data)
        f = self.mz / "save" / "file0.rmmzsave"
        self.assertEqual(f.read_bytes(), ZIP.encode("utf-8"))  # Node's writeFileSync of a string
        self.assertTrue((self.mz / "save" / "config.rmmzsave").is_file())
        self.assertEqual(self.lib.saves(1, g), {"1": data, "-1": data})

    def test_reads_what_the_engine_wrote(self):
        (self.mz / "save").mkdir()
        (self.mz / "save" / "file2.rmmzsave").write_bytes(ZIP.encode("utf-8"))
        (self.mz / "save" / "file2.rmmzsave_").write_bytes(b"backup")
        (self.mz / "save" / "file1.rpgsave").write_text("an MV name")
        (self.mz / "save" / "global.rmmzsave").write_bytes("€".encode())  # not a byte string
        saves = self.lib.saves(1, self.ids["MZ"])
        self.assertEqual(set(saves), {"3"})
        self.assertEqual(base64.b64decode(saves["3"]).decode("latin-1"), ZIP)

    def test_bad_base64_is_refused(self):
        with self.assertRaises(ValueError):
            self.lib.put_save(1, self.ids["MZ"], 1, "not base64!")


class SafetyTests(Base):
    def test_a_save_folder_linking_out_is_refused(self):
        outside = self.dir / "outside"
        outside.mkdir()
        os.symlink(outside, self.mv / "save")
        with self.assertRaises(ValueError):
            self.lib.put_save(1, self.ids["MV"], 1, "AAAA")
        with self.assertRaises(ValueError):
            self.lib.saves(1, self.ids["MV"])
        self.assertEqual(self.lib.save_count(1, self.ids["MV"]), 0)
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_save_file_linking_out_is_never_followed(self):
        secret = self.dir / "secret.txt"
        secret.write_text("QUFBQQ==")
        (self.mv / "save").mkdir()
        os.symlink(secret, self.mv / "save" / "file1.rpgsave")
        self.assertEqual(self.lib.saves(1, self.ids["MV"]), {})
        self.lib.put_save(1, self.ids["MV"], 1, "AAAA")
        self.assertEqual(secret.read_text(), "QUFBQQ==")
        self.assertFalse((self.mv / "save" / "file1.rpgsave").is_symlink())
        self.assertEqual((self.mv / "save" / "file1.rpgsave").read_text(), "AAAA")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads any folder")
    def test_an_unreadable_save_folder_spoils_only_that_game(self):
        g = self.ids["MV"]
        self.lib.put_save(1, g, 1, "AAAA")
        (self.mv / "save").chmod(0o000)
        try:
            self.assertEqual(self.lib.save_count(1, g), 0)
            with self.assertRaises(ValueError):
                self.lib.saves(1, g)
            with self.assertRaises(ValueError):
                self.lib.put_save(1, g, 2, "AAAA")
            self.assertEqual(self.lib.saves(1, self.ids["MZ"]), {})
        finally:
            (self.mv / "save").chmod(0o755)  # before tearDown removes the temp folder

    def test_no_temp_files_left(self):
        self.lib.put_save(1, self.ids["MV"], 1, "AAAA")
        self.assertEqual([p.name for p in (self.mv / "save").iterdir()], ["file1.rpgsave"])

    def test_a_game_folder_that_is_gone_isnt_made_again(self):
        import shutil

        shutil.rmtree(self.mv)
        with self.assertRaises(ValueError):
            self.lib.put_save(1, self.ids["MV"], 1, "AAAA")
        self.assertFalse(self.mv.exists())


class OffByDefaultTests(Base):
    local = False

    def test_saves_stay_in_the_database(self):
        self.assertFalse(Library(self.dir / "other.db").local_saves)
        self.lib.put_save(1, self.ids["MV"], 1, '{"party": 1}')
        self.assertFalse((self.mv / "save").exists())
        self.assertEqual(self.db_saves(), 1)


class ServerTests(Base):
    def setUp(self):
        super().setUp()
        self.games = GameServer(self.lib).start()

    def tearDown(self):
        self.games.stop()
        super().tearDown()

    def req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.games.port, timeout=10)
        h = {"Host": f"127.0.0.1:{self.games.port}"}
        data = None
        if body is not None:
            data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        out = r.status, r.read()
        conn.close()
        return out

    def test_shims_are_told_and_saves_land_in_the_game(self):
        for game in ("MV", "MZ"):
            t = self.games.play(1, self.ids[game])["token"]
            self.assertIn(LOCAL_ON, self.req("GET", f"/play/{t}/__rpgm/shim.js")[1])
        t = self.games.play(1, self.ids["MV"])["token"]
        self.assertEqual(self.req("POST", f"/play/{t}/__rpgm/save", {"id": 2, "data": "AAAA"})[0], 200)
        self.assertEqual((self.mv / "save" / "file2.rpgsave").read_text(), "AAAA")
        self.assertEqual(json.loads(self.req("GET", f"/play/{t}/__rpgm/saves")[1]), {"2": "AAAA"})
        self.assertEqual(self.req("POST", f"/play/{t}/__rpgm/save", {"id": 3, "data": "{}"})[0], 400)

    def test_a_refused_save_folder_is_an_error_not_a_crash(self):
        os.symlink(self.dir, self.mv / "save")
        t = self.games.play(1, self.ids["MV"])["token"]
        status, body = self.req("GET", f"/play/{t}/__rpgm/saves")
        self.assertEqual(status, 409)
        self.assertIn("link", json.loads(body)["error"])


if __name__ == "__main__":
    unittest.main()
