"""Unpacking a game zip into a new folder of a library folder: layouts, names, and every way a zip
could reach outside that new folder or fill the disk."""

import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from helpers import make_game, zip_game

from rpgmshelf import library as L
from rpgmshelf.library import Library, unpack_name


class UnpackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.games_dir = self.dir / "Games"
        self.games_dir.mkdir()
        self.src = self.dir / "src"
        make_game(self.src / "Quest", title="Quest")
        self.lib = Library(self.dir / "games.db")
        self.root = self.lib.add_root(str(self.games_dir))["id"]

    def tearDown(self):
        self.lib.close()
        self.tmp.cleanup()

    def zip(self, name="Quest v1.2.zip", **kw):
        return zip_game(self.src / "Quest", self.dir / name, **kw)

    def listing(self):
        return sorted(p.name for p in self.games_dir.iterdir())

    def test_root_top_folder_and_www_layouts(self):
        g = self.lib.unpack(str(self.zip()), self.root)
        self.assertEqual((g["title"], g["engine"]), ("Quest", "mv"))
        self.assertEqual(g["folder"], str(self.games_dir / "Quest v1.2"))
        self.assertTrue((self.games_dir / "Quest v1.2" / "index.html").is_file())
        g = self.lib.unpack(str(self.zip("b.zip", prefix="Quest/", extra={"readme.txt": b"hi"})), self.root)
        self.assertTrue((self.games_dir / "b" / "data" / "System.json").is_file())
        self.assertFalse((self.games_dir / "b" / "readme.txt").exists())  # beside the game's folder
        make_game(self.src / "Deployed", title="Deployed", engine="mz", www=True)
        z = zip_game(
            self.src / "Deployed", self.dir / "c.zip", prefix="Deployed/", extra={"__MACOSX/._x": b""}
        )
        g = self.lib.unpack(str(z), self.root)
        self.assertEqual((g["title"], g["engine"]), ("Deployed", "mz"))
        self.assertTrue((self.games_dir / "c" / "www" / "index.html").is_file())
        self.assertEqual(self.listing(), ["Quest v1.2", "b", "c"])
        self.assertEqual(len(self.lib.games()), 3)
        self.assertTrue(self.zip().is_file())  # the zip is kept

    def test_a_taken_name_gets_a_number_and_nothing_is_merged(self):
        (self.games_dir / "Quest v1.2").mkdir()
        (self.games_dir / "Quest v1.2" / "mine.txt").write_text("keep")
        (self.games_dir / "Quest v1.2 (2)").write_text("a file, not a folder")
        g = self.lib.unpack(str(self.zip()), self.root)
        self.assertEqual(g["folder"], str(self.games_dir / "Quest v1.2 (3)"))
        self.assertEqual(os.listdir(self.games_dir / "Quest v1.2"), ["mine.txt"])
        self.assertEqual((self.games_dir / "Quest v1.2 (2)").read_text(), "a file, not a folder")

    def test_names(self):
        self.assertEqual(unpack_name(Path("/x/My Game.zip")), "My Game")
        self.assertEqual(unpack_name(Path("/x/...zip")), "game")
        self.assertEqual(unpack_name(Path("/x/.hidden.zip")), "hidden")
        self.assertEqual(unpack_name(Path("/x/Game.v2.ZIP")), "Game.v2")
        self.assertEqual(unpack_name(Path("/x/a\x01b:c?.zip")), "a b c")
        self.assertEqual(len(unpack_name(Path("/x/" + "a" * 300 + ".zip"))), L.UNPACK_NAME_MAX)

    def refused(self, z, words):
        with self.assertRaises(ValueError) as cm:
            self.lib.unpack(str(z), self.root)
        self.assertIn(words, str(cm.exception))
        self.assertEqual(self.listing(), [])  # nothing half-made, no temp folder left

    def test_unsafe_member_paths_are_refused_before_writing(self):
        for i, bad in enumerate(["../evil.txt", "/etc/evil", "a\\..\\evil", "C:/evil", "a/../../evil"]):
            with self.subTest(bad=bad):
                self.refused(self.zip(f"bad{i}.zip", extra={bad: b"x"}), "unsafe path")
        self.assertFalse((self.dir / "evil.txt").exists())

    def test_symlink_members_are_skipped(self):
        z = self.zip()
        with zipfile.ZipFile(z, "a") as zf:
            info = zipfile.ZipInfo("js/link.js")
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "/etc/passwd")
        self.lib.unpack(str(z), self.root)
        self.assertFalse((self.games_dir / "Quest v1.2" / "js" / "link.js").exists())

    def test_not_a_game_bad_zips_and_two_games(self):
        self.refused(zip_game(self.src / "Quest" / "data", self.dir / "data.zip"), "no RPG Maker")
        (self.dir / "fake.zip").write_bytes(b"not a zip")
        self.refused(self.dir / "fake.zip", "can't unpack")
        make_game(self.src / "Two" / "A")
        make_game(self.src / "Two" / "B")
        self.refused(zip_game(self.src / "Two", self.dir / "two.zip"), "more than one game")
        self.refused(self.dir / "missing.zip", "not a file")
        with self.assertRaises(KeyError):
            self.lib.unpack(str(self.zip()), 999)

    def test_size_and_count_caps(self):
        with mock.patch.object(L, "UNPACK_MAX", 50):
            self.refused(self.zip(), "more than")
        with mock.patch.object(L, "UNPACK_FILES_MAX", 3):
            self.refused(self.zip(), "more than 3 files")
        # a zip whose index understates a member's size is stopped by the bytes actually written
        z = self.zip()
        real = zipfile.ZipFile.open

        def lying_open(zf, info, *a, **kw):
            fh = real(zf, info, *a, **kw)
            fh.read = lambda n=-1, _r=fh.read: _r(n) + b"x" * 100 if n else b""
            return fh

        with (
            mock.patch.object(L, "UNPACK_MAX", 10_000),
            mock.patch.object(zipfile.ZipFile, "open", lying_open),
        ):
            self.refused(z, "more than")

    def test_a_failure_while_writing_leaves_nothing(self):
        with mock.patch.object(L.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.lib.unpack(str(self.zip()), self.root)
        self.assertEqual(self.listing(), [])

    def test_a_library_folder_that_is_itself_a_game(self):
        make_game(self.dir / "Solo")
        root = self.lib.add_root(str(self.dir / "Solo"))["id"]
        with self.assertRaises(ValueError) as cm:
            self.lib.unpack(str(self.zip()), root)
        self.assertIn("itself a game", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
