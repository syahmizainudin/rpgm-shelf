"""The library: finding games, covers, missing games, saves per user and game."""

import tempfile
import unittest
from pathlib import Path

from helpers import KEY, PNG, encrypt, make_game

from rpgmshelf.library import SAVES_MAX, Library, decrypt


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.games_dir = self.dir / "Games"
        self.games_dir.mkdir()
        self.lib = Library(self.dir / "games.db")

    def tearDown(self):
        self.lib.close()
        self.tmp.cleanup()

    def by_title(self):
        return {g["title"]: g for g in self.lib.games()}


class ScanTests(Base):
    def test_finds_both_layouts_and_engines(self):
        make_game(self.games_dir / "Plain", title="Plain One")
        make_game(self.games_dir / "Deployed", title="Deployed One", www=True)
        make_game(self.games_dir / "Series" / "Part 2", title="Deep One")
        make_game(self.games_dir / "Modern", title="Modern One", engine="mz")
        (self.games_dir / "Not a game").mkdir()
        (self.games_dir / "Not a game" / "index.html").write_text("hi")
        root = self.lib.add_root(str(self.games_dir))
        self.assertEqual(root["games"], 4)
        g = self.by_title()
        self.assertEqual(set(g), {"Plain One", "Deployed One", "Deep One", "Modern One"})
        self.assertEqual((g["Plain One"]["engine"], g["Plain One"]["playable"]), ("mv", True))
        self.assertEqual((g["Modern One"]["engine"], g["Modern One"]["playable"]), ("mz", False))
        self.assertEqual(g["Plain One"]["version"], "1.2.0")
        deployed = self.lib.game(g["Deployed One"]["id"])
        self.assertEqual(Path(deployed["path"]), (self.games_dir / "Deployed" / "www").resolve())
        self.assertEqual(Path(deployed["folder"]), (self.games_dir / "Deployed").resolve())

    def test_title_falls_back_to_the_folder(self):
        make_game(self.games_dir / "Untitled", title="  ")
        self.lib.add_root(str(self.games_dir))
        self.assertIn("Untitled", self.by_title())

    def test_nwjs_flag(self):
        make_game(self.games_dir / "Desk", title="Desk", nwjs=True)
        make_game(self.games_dir / "Web", title="Web")
        self.lib.add_root(str(self.games_dir))
        g = self.by_title()
        self.assertTrue(g["Desk"]["nwjs"])
        self.assertFalse(g["Web"]["nwjs"])

    def test_missing_games_keep_their_saves(self):
        root = make_game(self.games_dir / "Gone", title="Gone")
        r = self.lib.add_root(str(self.games_dir))
        gid = self.by_title()["Gone"]["id"]
        self.lib.put_save(1, gid, 1, "slot one")
        (root / "index.html").rename(root / "index.bak")
        self.assertEqual(self.lib.scan()["missing"], 1)
        self.assertEqual(self.lib.games(), [])
        with self.assertRaises(KeyError):
            self.lib.game(gid)
        (root / "index.bak").rename(root / "index.html")
        self.lib.scan()
        self.assertEqual(self.lib.saves(1, gid), {"1": "slot one"})
        # removing the folder keeps them too
        self.assertTrue(self.lib.remove_root(r["id"]))
        self.assertEqual(self.lib.games(), [])
        self.lib.add_root(str(self.games_dir))
        self.assertEqual(self.by_title()["Gone"]["id"], gid)
        self.assertEqual(self.lib.saves(1, gid), {"1": "slot one"})

    def test_folder_checks(self):
        self.lib.add_root(str(self.games_dir))
        with self.assertRaisesRegex(ValueError, "overlaps"):
            self.lib.add_root(str(self.games_dir / "x" / ".."))
        sub = self.games_dir / "sub"
        sub.mkdir()
        with self.assertRaisesRegex(ValueError, "overlaps"):
            self.lib.add_root(str(sub))
        with self.assertRaisesRegex(ValueError, "not a folder"):
            self.lib.add_root(str(self.dir / "nope"))

    def test_search(self):
        make_game(self.games_dir / "A", title="Dragon Tale")
        make_game(self.games_dir / "B", title="Space Trip")
        self.lib.add_root(str(self.games_dir))
        self.assertEqual([g["title"] for g in self.lib.games("drag")], ["Dragon Tale"])


class CoverTests(Base):
    def test_plain_and_encrypted(self):
        make_game(self.games_dir / "Plain", title="Plain")
        make_game(self.games_dir / "Locked", title="Locked", cover="encrypted")
        make_game(self.games_dir / "LockedZ", title="LockedZ", engine="mz", cover="encrypted")
        make_game(self.games_dir / "None", title="None", cover=None)
        self.lib.add_root(str(self.games_dir))
        g = self.by_title()
        for name in ("Plain", "Locked", "LockedZ"):
            self.assertEqual(self.lib.cover(g[name]["id"]), PNG, name)
        self.assertFalse(g["None"]["has_cover"])
        self.assertIsNone(self.lib.cover(g["None"]["id"]))

    def test_decrypt_checks(self):
        self.assertEqual(decrypt(encrypt(PNG), KEY), PNG)
        with self.assertRaises(ValueError):
            decrypt(PNG, KEY)
        with self.assertRaises(ValueError):
            decrypt(encrypt(PNG), "zz")

    def test_title_name_cant_leave_the_folder(self):
        root = make_game(self.games_dir / "Sneaky", title="Sneaky", cover=None)
        (root / "data" / "System.json").write_text('{"gameTitle": "Sneaky", "title1Name": "../../../etc/x"}')
        self.lib.add_root(str(self.games_dir))
        self.assertFalse(self.by_title()["Sneaky"]["has_cover"])


class SaveTests(Base):
    def setUp(self):
        super().setUp()
        make_game(self.games_dir / "A", title="A")
        make_game(self.games_dir / "B", title="B")
        self.lib.add_root(str(self.games_dir))
        g = self.by_title()
        self.a, self.b = g["A"]["id"], g["B"]["id"]

    def test_per_user_and_game(self):
        self.lib.put_save(1, self.a, 1, "ann a1")
        self.lib.put_save(1, self.a, -1, "ann config")
        self.lib.put_save(2, self.a, 1, "bo a1")
        self.lib.put_save(1, self.b, 1, "ann b1")
        self.assertEqual(self.lib.saves(1, self.a), {"1": "ann a1", "-1": "ann config"})
        self.assertEqual(self.lib.saves(2, self.a), {"1": "bo a1"})
        self.assertEqual(self.lib.save_count(1, self.a), 1)  # config and global info aren't slots
        self.lib.put_save(1, self.a, 1, "ann a1 again")
        self.assertEqual(self.lib.saves(1, self.a)["1"], "ann a1 again")
        self.assertTrue(self.lib.remove_save(1, self.a, "1"))
        self.assertFalse(self.lib.remove_save(1, self.a, 1))
        self.assertEqual(self.lib.saves(2, self.a), {"1": "bo a1"})

    def test_checks(self):
        for bad in ("x", None, True, 1000, -2, 1.5):
            with self.assertRaises(ValueError, msg=bad):
                self.lib.put_save(1, self.a, bad, "d")
        for bad in (None, 5, "x" * (8 * 1024 * 1024 + 1)):
            with self.assertRaises(ValueError):
                self.lib.put_save(1, self.a, 1, bad)
        for i in range(SAVES_MAX):
            self.lib.put_save(1, self.a, i, "d")
        with self.assertRaisesRegex(ValueError, "at most"):
            self.lib.put_save(1, self.a, SAVES_MAX + 1, "d")
        self.lib.put_save(1, self.a, 3, "overwrite is fine")


if __name__ == "__main__":
    unittest.main()
