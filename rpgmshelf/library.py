"""The games library: folders to scan, the RPG Maker games found in them, and saves per user.

A game is a folder with ``index.html`` and ``data/System.json``, or a deployed NW.js game whose
``www/`` holds them. ``js/rpg_core.js`` makes it MV, ``js/rmmz_core.js`` MZ. Game folders are only
ever read. Saves live in this database, never in a game folder.

Per user, a game also has a favourite flag, when it was last played and the time played
(``game_users``); tags are shared (``game_tags``), set by whoever manages the library.

Removing a folder, or a game going missing, keeps its saves, tags and play data: the game is marked missing and comes
back with them when its folder is added or found again.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

from cbzwebp.core import natural_key, normalize_path

SCAN_DEPTH = 4  # folders below a library folder searched for games
SKIP_DIRS = {"node_modules", ".git", "save", "locales", "swiftshader"}
PLUGIN_READ_MAX = 2 * 1024 * 1024  # bytes of one plugin file searched for NW.js-only calls
NWJS_ONLY = re.compile(rb"\brequire\s*\(|\bnw\.gui\b|\bprocess\.(?:env|platform|argv|execPath|mainModule)\b")
SAVE_MAX = 8 * 1024 * 1024  # characters in one save file (MV saves are compressed text)
SAVES_MAX = 200  # save files per user and game
# MV: -1 config, 0 global info, 1.. save slots. MZ (shim_mz.js): -1 "config", 0 "global",
# N + 1 for "fileN" ("file0" is MZ's autosave).
SAVE_IDS = range(-1, 1000)
TAG_MAX = 40  # characters in one tag
TAGS_MAX = 20  # tags on one game
PLAYABLE = ("mv", "mz")  # engines with a save script (shim_<engine>.js)
ENCRYPTED_HEADER = bytes.fromhex("5250474d560000000003010000000000")  # corescript Decrypter

MIGRATIONS = [
    """CREATE TABLE roots (id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, added_at REAL NOT NULL)""",
    """CREATE TABLE games (
           id INTEGER PRIMARY KEY,
           root_id INTEGER REFERENCES roots(id) ON DELETE SET NULL,
           folder TEXT NOT NULL UNIQUE,      -- the game's folder, as the library shows it
           path TEXT NOT NULL,               -- the folder served: folder, or folder/www
           title TEXT NOT NULL, engine TEXT NOT NULL, version TEXT NOT NULL DEFAULT '',
           cover TEXT NOT NULL DEFAULT '',   -- the title screen image, relative to path
           encryption_key TEXT NOT NULL DEFAULT '',
           nwjs INTEGER NOT NULL DEFAULT 0,  -- plugins call NW.js-only features
           missing INTEGER NOT NULL DEFAULT 0,
           added_at REAL NOT NULL, updated_at REAL NOT NULL)""",
    """CREATE TABLE saves (
           user_id INTEGER NOT NULL, game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
           save_id INTEGER NOT NULL, data TEXT NOT NULL, updated_at REAL NOT NULL,
           PRIMARY KEY (user_id, game_id, save_id))""",
    """CREATE TABLE game_users (
           user_id INTEGER NOT NULL, game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
           favourite INTEGER NOT NULL DEFAULT 0,
           last_played_at REAL,              -- when Play was last pressed (a token minted)
           play_seconds INTEGER NOT NULL DEFAULT 0,
           PRIMARY KEY (user_id, game_id))""",
    """CREATE TABLE game_tags (
           game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
           tag TEXT NOT NULL,
           PRIMARY KEY (game_id, tag))""",
]


def default_db() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "rpgm-shelf" / "games.db"


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def game_root(folder: Path) -> Path | None:
    """The folder to serve when ``folder`` is a game: itself, or its ``www/``."""
    for d in (folder / "www", folder):
        if (d / "index.html").is_file() and (d / "data" / "System.json").is_file():
            return d
    return None


def engine_of(root: Path) -> str | None:
    if (root / "js" / "rmmz_core.js").is_file():
        return "mz"
    if (root / "js" / "rpg_core.js").is_file():
        return "mv"
    return None


def uses_nwjs(root: Path) -> bool:
    """Whether a plugin calls NW.js-only features (Node's require, nw.gui, process...)."""
    plugins = root / "js" / "plugins"
    try:
        files = sorted(plugins.glob("*.js"))
    except OSError:
        return False
    for f in files:
        try:
            with f.open("rb") as fh:
                if NWJS_ONLY.search(fh.read(PLUGIN_READ_MAX)):
                    return True
        except OSError:
            continue
    return False


def find_cover(root: Path, system: dict) -> str:
    """The title screen image, relative to ``root``: .png, or MV's .rpgmvp / MZ's .png_ when
    encrypted. '' when there is none."""
    name = system.get("title1Name")
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or name.startswith("."):
        return ""
    for ext in (".png", ".rpgmvp", ".png_"):
        rel = f"img/titles1/{name}{ext}"
        if (root / rel).is_file():
            return rel
    return ""


def decrypt(data: bytes, key_hex: str) -> bytes:
    """An encrypted MV/MZ asset as the engine decrypts it: drop the 16-byte header, then XOR the
    first 16 bytes with the key from System.json. Raises ValueError for anything else."""
    if data[:16] != ENCRYPTED_HEADER:
        raise ValueError("not an RPG Maker encrypted file")
    try:
        key = bytes.fromhex(key_hex)
    except ValueError:
        raise ValueError("bad encryption key in System.json") from None
    if len(key) != 16:
        raise ValueError("bad encryption key in System.json")
    body = bytearray(data[16:])
    for i in range(min(16, len(body))):
        body[i] ^= key[i]
    return bytes(body)


def read_game(folder: Path) -> dict | None:
    """What the library keeps about a game folder, or None if it isn't one."""
    root = game_root(folder)
    if root is None:
        return None
    engine = engine_of(root)
    if engine is None:
        return None
    system = _read_json(root / "data" / "System.json")
    package = _read_json(folder / "package.json") or _read_json(root / "package.json")
    title = system.get("gameTitle")
    if not isinstance(title, str) or not title.strip():
        title = folder.name
    version = package.get("version") if isinstance(package.get("version"), str) else ""
    key = system.get("encryptionKey") if isinstance(system.get("encryptionKey"), str) else ""
    return {
        "folder": str(folder),
        "path": str(root),
        "title": title.strip()[:200],
        "engine": engine,
        "version": version[:40],
        "cover": find_cover(root, system),
        "encryption_key": key,
        "nwjs": uses_nwjs(root),
    }


class Library:
    def __init__(self, db_path: str | Path):
        path = Path(db_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._migrate()
        try:
            path.chmod(0o600)
        except OSError:
            pass

    def _migrate(self) -> None:
        with self._lock:
            have = self._db.execute("PRAGMA user_version").fetchone()[0]
            for i, step in enumerate(MIGRATIONS[have:], start=have + 1):
                self._db.execute("BEGIN")
                self._db.execute(step)
                self._db.execute(f"PRAGMA user_version = {i}")
                self._db.execute("COMMIT")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def _x(self, sql: str, args=()) -> int:
        with self._lock:
            return self._db.execute(sql, args).rowcount

    # ------------------------------------------------------------ folders
    def roots(self) -> list[dict]:
        rows = self._q(
            """SELECT r.id, r.path, count(g.id) AS games FROM roots r
               LEFT JOIN games g ON g.root_id = r.id AND g.missing = 0 GROUP BY r.id ORDER BY r.path"""
        )
        return [dict(r) for r in rows]

    def add_root(self, folder: str) -> dict:
        path = normalize_path(str(folder))
        if not path.is_dir():
            raise ValueError(f"not a folder: {path}")
        for r in self.roots():
            other = Path(r["path"])
            if path == other or other in path.parents or path in other.parents:
                raise ValueError(f"{path} overlaps the library folder {other}")
        with self._lock:
            self._db.execute("INSERT INTO roots(path, added_at) VALUES (?, ?)", (str(path), time.time()))
            root_id = self._db.execute("SELECT id FROM roots WHERE path = ?", (str(path),)).fetchone()[0]
        self.scan(root_id)
        return next(r for r in self.roots() if r["id"] == root_id)

    def remove_root(self, root_id: int) -> bool:
        """Forget a folder. Its games are marked missing; their saves are kept."""
        with self._lock:
            self._db.execute("UPDATE games SET missing = 1 WHERE root_id = ?", (int(root_id),))
            return bool(self._db.execute("DELETE FROM roots WHERE id = ?", (int(root_id),)).rowcount)

    # ------------------------------------------------------------ scanning
    def _walk(self, top: Path):
        """Game folders under ``top``; a game's own folders aren't searched further."""
        stack = [(top, 0)]
        while stack:
            d, depth = stack.pop()
            game = read_game(d)
            if game is not None:
                yield game
                continue
            if depth >= SCAN_DEPTH:
                continue
            try:
                subs = sorted((p for p in d.iterdir() if p.is_dir()), key=natural_key, reverse=True)
            except OSError:
                continue
            for p in subs:
                if p.name not in SKIP_DIRS and not p.name.startswith(".") and not p.is_symlink():
                    stack.append((p, depth + 1))

    def scan(self, root_id: int | None = None) -> dict:
        """Find games in every folder (or one). Returns counts: added, updated, missing."""
        counts = {"added": 0, "updated": 0, "missing": 0}
        roots = [r for r in self.roots() if root_id is None or r["id"] == root_id]
        for r in roots:
            found = {}
            for g in self._walk(Path(r["path"])):
                found[g["folder"]] = g
            now = time.time()
            with self._lock:
                known = {row["folder"]: row for row in self._db.execute("SELECT * FROM games").fetchall()}
                for folder, g in found.items():
                    fields = (g["path"], g["title"], g["engine"], g["version"], g["cover"])
                    fields += (g["encryption_key"], int(g["nwjs"]))
                    if folder in known:
                        self._db.execute(
                            """UPDATE games SET root_id = ?, path = ?, title = ?, engine = ?, version = ?,
                               cover = ?, encryption_key = ?, nwjs = ?, missing = 0, updated_at = ?
                               WHERE folder = ?""",
                            (r["id"], *fields, now, folder),
                        )
                        counts["updated"] += 1
                    else:
                        self._db.execute(
                            """INSERT INTO games(root_id, folder, path, title, engine, version, cover,
                               encryption_key, nwjs, added_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                            (r["id"], folder, *fields, now, now),
                        )
                        counts["added"] += 1
                for folder, row in known.items():
                    if row["root_id"] == r["id"] and folder not in found and not row["missing"]:
                        self._db.execute("UPDATE games SET missing = 1 WHERE id = ?", (row["id"],))
                        counts["missing"] += 1
        return counts

    # ------------------------------------------------------------ games
    @staticmethod
    def _game(row) -> dict:
        return {
            "id": row["id"],
            "title": row["title"],
            "engine": row["engine"],
            "version": row["version"],
            "folder": row["folder"],
            "has_cover": bool(row["cover"]),
            "nwjs": bool(row["nwjs"]),
            "playable": row["engine"] in PLAYABLE,
            "updated_at": row["updated_at"],
        }

    def games(self, q: str = "", user_id: int | None = None) -> list[dict]:
        """Present games, with their tags and, for ``user_id``, its favourite flag, last played
        time and seconds played (defaults without a user)."""
        rows = self._q("SELECT * FROM games WHERE missing = 0")
        tags = self.tags()
        mine = self._user_rows(user_id)
        words = [w.lower() for w in str(q).split() if w]
        out = []
        for r in rows:
            g = self._game(r)
            g["tags"] = tags.get(r["id"], [])
            u = mine.get(r["id"])
            g["favourite"] = bool(u and u["favourite"])
            g["last_played_at"] = u["last_played_at"] if u else None
            g["play_seconds"] = u["play_seconds"] if u else 0
            text = [r["title"].lower(), Path(r["folder"]).name.lower(), *(x.lower() for x in g["tags"])]
            if all(any(w in s for s in text) for w in words):
                out.append(g)
        return sorted(out, key=lambda g: natural_key(g["title"].lower()))

    def game(self, game_id: int) -> dict:
        """A game that is present, with the folder it's served from. KeyError if there's none."""
        rows = self._q("SELECT * FROM games WHERE id = ? AND missing = 0", (int(game_id),))
        if not rows:
            raise KeyError(f"no game {game_id}")
        return {
            **self._game(rows[0]),
            "path": rows[0]["path"],
            "cover_rel": rows[0]["cover"],
            "encryption_key": rows[0]["encryption_key"],
        }

    def cover(self, game_id: int) -> bytes | None:
        """The title screen image as PNG bytes (decrypted if needed), or None."""
        g = self.game(game_id)
        if not g["cover_rel"]:
            return None
        root = Path(g["path"]).resolve()
        f = (root / g["cover_rel"]).resolve()
        if not f.is_relative_to(root) or not f.is_file():
            return None
        data = f.read_bytes()
        if g["cover_rel"].endswith(".png"):
            return data
        try:
            return decrypt(data, g["encryption_key"])
        except ValueError:
            return None

    # ------------------------------------------------------------ per user: favourites, play
    def _user_rows(self, user_id: int | None) -> dict[int, sqlite3.Row]:
        if user_id is None:
            return {}
        rows = self._q("SELECT * FROM game_users WHERE user_id = ?", (int(user_id),))
        return {r["game_id"]: r for r in rows}

    def _touch_user(self, user_id: int, game_id: int) -> None:
        """Make the (user, game) row exist; called under the lock. KeyError for an unknown game."""
        if not self._db.execute("SELECT 1 FROM games WHERE id = ?", (int(game_id),)).fetchone():
            raise KeyError(f"no game {game_id}")
        self._db.execute(
            "INSERT OR IGNORE INTO game_users(user_id, game_id) VALUES (?, ?)", (int(user_id), int(game_id))
        )

    def set_favourite(self, user_id: int, game_id: int, on: bool) -> None:
        with self._lock:
            self._touch_user(user_id, game_id)
            self._db.execute(
                "UPDATE game_users SET favourite = ? WHERE user_id = ? AND game_id = ?",
                (int(bool(on)), int(user_id), int(game_id)),
            )

    def mark_played(self, user_id: int, game_id: int, at: float | None = None) -> None:
        with self._lock:
            self._touch_user(user_id, game_id)
            self._db.execute(
                "UPDATE game_users SET last_played_at = ? WHERE user_id = ? AND game_id = ?",
                (time.time() if at is None else float(at), int(user_id), int(game_id)),
            )

    def add_play_time(self, user_id: int, game_id: int, seconds: int) -> None:
        seconds = int(seconds)
        if seconds <= 0:
            return
        with self._lock:
            self._touch_user(user_id, game_id)
            self._db.execute(
                "UPDATE game_users SET play_seconds = play_seconds + ? WHERE user_id = ? AND game_id = ?",
                (seconds, int(user_id), int(game_id)),
            )

    # ------------------------------------------------------------ tags (shared)
    def tags(self) -> dict[int, list[str]]:
        out: dict[int, list[str]] = {}
        for r in self._q("SELECT game_id, tag FROM game_tags"):
            out.setdefault(r["game_id"], []).append(r["tag"])
        for v in out.values():
            v.sort(key=lambda s: natural_key(s.lower()))
        return out

    @staticmethod
    def clean_tags(tags) -> list[str]:
        """Tags as given, trimmed, inner spaces collapsed, duplicates (any case) dropped.
        ValueError for anything but a list of short strings."""
        if not isinstance(tags, list):
            raise ValueError("tags must be a list")
        out, seen = [], set()
        for tag in tags:
            if not isinstance(tag, str):
                raise ValueError("a tag must be text")
            tag = " ".join(tag.split())
            if not tag:
                continue
            if len(tag) > TAG_MAX or any(ord(c) < 32 for c in tag):
                raise ValueError(f"a tag is at most {TAG_MAX} characters of text")
            if tag.lower() not in seen:
                seen.add(tag.lower())
                out.append(tag)
        if len(out) > TAGS_MAX:
            raise ValueError(f"at most {TAGS_MAX} tags on a game")
        return out

    def set_tags(self, game_id: int, tags) -> list[str]:
        """Replace a game's tags. Returns them as stored. KeyError for an unknown game."""
        clean = self.clean_tags(tags)
        with self._lock:
            if not self._db.execute("SELECT 1 FROM games WHERE id = ?", (int(game_id),)).fetchone():
                raise KeyError(f"no game {game_id}")
            self._db.execute("BEGIN")
            try:
                self._db.execute("DELETE FROM game_tags WHERE game_id = ?", (int(game_id),))
                self._db.executemany(
                    "INSERT INTO game_tags(game_id, tag) VALUES (?, ?)", [(int(game_id), x) for x in clean]
                )
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return self.tags().get(int(game_id), [])

    # ------------------------------------------------------------ saves
    def saves(self, user_id: int, game_id: int) -> dict[str, str]:
        rows = self._q(
            "SELECT save_id, data FROM saves WHERE user_id = ? AND game_id = ?", (int(user_id), int(game_id))
        )
        return {str(r["save_id"]): r["data"] for r in rows}

    def save_count(self, user_id: int, game_id: int) -> int:
        return self._q(
            "SELECT count(*) AS n FROM saves WHERE user_id = ? AND game_id = ? AND save_id > 0",
            (int(user_id), int(game_id)),
        )[0]["n"]

    @staticmethod
    def _save_id(save_id) -> int:
        if isinstance(save_id, int) and not isinstance(save_id, bool):
            n = save_id
        elif isinstance(save_id, str) and re.fullmatch(r"-?\d{1,4}", save_id):
            n = int(save_id)
        else:
            raise ValueError("bad save id")
        if n not in SAVE_IDS:
            raise ValueError("bad save id")
        return n

    def put_save(self, user_id: int, game_id: int, save_id, data) -> None:
        n = self._save_id(save_id)
        if not isinstance(data, str) or len(data) > SAVE_MAX:
            raise ValueError(f"a save is text of at most {SAVE_MAX} characters")
        with self._lock:
            have = self._db.execute(
                "SELECT count(*) FROM saves WHERE user_id = ? AND game_id = ? AND save_id != ?",
                (int(user_id), int(game_id), n),
            ).fetchone()[0]
            if have >= SAVES_MAX:
                raise ValueError(f"at most {SAVES_MAX} save files per game")
            self._db.execute(
                """INSERT INTO saves(user_id, game_id, save_id, data, updated_at) VALUES (?,?,?,?,?)
                   ON CONFLICT(user_id, game_id, save_id) DO UPDATE
                   SET data = excluded.data, updated_at = excluded.updated_at""",
                (int(user_id), int(game_id), n, data, time.time()),
            )

    def remove_save(self, user_id: int, game_id: int, save_id) -> bool:
        n = self._save_id(save_id)
        return bool(
            self._x(
                "DELETE FROM saves WHERE user_id = ? AND game_id = ? AND save_id = ?",
                (int(user_id), int(game_id), n),
            )
        )
