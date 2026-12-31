# AGENTS.md

Instructions for coding agents working in this repository. Read `README.md` for what it does for its users.

## What this repo is

A library and browser player for RPG Maker MV and MZ games, with saves on the server per user. A public tool; harbor (also public) mounts it as a Games tab, as it does cbz-shelf.

| Path | What it is |
|---|---|
| `rpgmshelf/library.py` | `Library`: folders (`roots`), the games found in them, saves per `(user, game, save id)`, per-user favourites, last played and play time (`game_users`), shared tags (`game_tags`). Scanning, covers (decrypting encrypted title images), the NW.js flag. SQLite, migrations in `MIGRATIONS` |
| `rpgmshelf/gameserver.py` | `GameServer`: the games' own read-only HTTP server on a second port. `Tokens` (play tokens), file serving, the save endpoints, headers |
| `rpgmshelf/clock.js` | Loaded before the save script in every game: counts the time the page is visible and posts it to `__rpgm/played` every minute, when hidden, and on close. Errors ignored |
| `rpgmshelf/shim_mv.js`, `shim_mz.js` | The save script for the game's engine, loaded before its `js/main.js`: `StorageManager` reads and writes saves on the server. MV's is synchronous (saves fetched at boot, `Scene_Boot` waits); MZ's is promise-based (`updateForageKeys` fetches them) and its engine is loaded by `main.js`, so `shim_mz.js` patches when `rmmz_managers.js` has run. MZ save names map to ids next to `SAVE_IDS` in `library.py` |
| `rpgmshelf/web.py` | `GamesAPI` at `/api/games/` on cbz-webp's console server, and `serve_games` |
| `rpgmshelf/ui.html` | The library page: grid, search, game dialog with Play, folders. One file, no CDN. Between the two comments "harbor header" is the CSS of the top of the page (title, count, Folders, then search, sort, ★ Favourites and the page's own filters), the same text in cbz-shelf, rpgm-shelf and video-shelf; harbor's tests compare them, so change all three together |
| `rpgmshelf/cli.py` | `rpgm-shelf ui`, `add`, `scan`, `roots`, `list` |
| `tests/` | Unit tests over fake games (`helpers.make_game`); `tests/e2e/` is the by-hand browser test with the real engine |
| `ci/release_notes.py`, `.github/workflows/` | Release gate, CI and release pipelines, as in the other tools |

The only dependency is cbz-webp (pinned by tag), for the library page's guarded server (`serve`: Host and Origin checks, JSON-only POST), `normalize_path` and `natural_key`.

## A game is untrusted code

These rules are the reason the tool is shaped as it is. Don't weaken one without the user asking, and keep a test for each.

- **Games never run on the library page's origin.** Nothing from a game folder is served by `web.py`'s server except the cover image, as `image/png` bytes (decrypted in Python, never executed). Everything else of a game is served only by `GameServer`.
- **The games server never reads cookies.** Browsers send a host's cookies to every port. No code in `gameserver.py` may look at `Cookie`, set cookies, or authenticate by anything but the play token in the path. `test_a_hosts_cookie_changes_nothing` sends a host's session cookie and checks the answer is the same as without it.
- **Play tokens** (`Tokens`) are random, bound to one user and one game, in memory only, and expire `TOKEN_TTL` after their last use. A token reaches only its game's files and its user's saves for that game. Never put a user id or game id in a URL the game can change.
- **Paths stay inside the game folder:** resolve, then `is_relative_to` the resolved game folder; refuse `..`, absolute paths, backslashes and NUL; symlinks that point out fail the check. Keep `test_stays_inside_the_game` covering every way out.
- **Every answer** carries the CSP from `csp()`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`. `script-src` has `'unsafe-eval'` only because PIXI needs it (checked with `tests/e2e`); don't add `'unsafe-inline'` scripts or other origins.
- **Play time is the game's own claim.** `Tokens.credit` adds at most the time since the token was minted or last reported, so game code can only inflate its own user's number for its own game. Last played is set by `GameServer.play` (the page's `play` action), never by the game.
- **Nothing is logged** by the games server (`log_message`, `log_error`, `handle_error`): paths carry tokens. `test_nothing_is_logged` checks it.
- **Save POSTs**: JSON only, `Origin` (when sent) must be the games server itself, size capped (`POST_MAX`, and `SAVE_MAX` / `SAVES_MAX` in the library). Everything, the token included, is checked before a body over `DRAIN_MAX` is read, because with `public_url` other devices can connect; a refusal closes the connection, so an unread body can't be taken for the next request. A connection may stall `IDLE` seconds. A proxy sends several visitors' requests over one connection, so nothing may leave a body unread and the connection open (`parse_request`, `test_a_body_is_never_taken_for_the_next_request`).
- **Other devices** (`public_url`, off by default): the server still binds 127.0.0.1 only, and an HTTPS proxy on this computer passes requests on with `Host` unchanged. `public_origin` makes the one exact address added to the Host and Origin checks. No forwarding or identity header (`X-Forwarded-*`, `Tailscale-*`) is ever read, as for cookies (`test_a_proxys_headers_change_nothing`). It must never be the library page's own origin: a host has to refuse that in its settings, and `ui.html` won't open a game at its own origin.
- **`frame_ancestors`** is a constructor argument: `'none'` standalone (games open in their own tab); a host that frames the player passes its page origin.
- A plugin that replaces `StorageManager` itself runs after the shim and wins (`shim_mz.js` patches before `main.js` loads plugins). That's accepted: the game then saves in the browser, not on the server.

## Never change the user's games

Game folders are only read: no writes, no renames, no deletes, no extracted files next to them. Saves live in the database, never in a game folder, with one exception the user asked for: local saves.

**Local saves** (`Library(local_saves=True)`, off by default; harbor's `HARBOR_GAMES_LOCAL_SAVES`): saves are the game's own files in `save/` next to its `index.html` (`game["path"]`), in the engine's format, so desktop (NW.js) play shares them. Every user shares one set. The rules:
- Write only into `save/`, only names `_local_name` makes (`config`, `global`, `fileN` + `.rpgsave` / `.rmmzsave`). Read only names `_local_id` accepts; other files there (the engine's `_` backups, anything else) are never touched.
- A `save/` that is a link, or not a folder, is refused. Save files that are links are never read; a write replaces the link itself (`os.replace`), never its target. Write through a temp file in `save/`, never `mkdir(parents=True)`: a game folder that's gone stays gone.
- Formats (checked against MV corescript and MZ 1.1.0 `rmmz_managers.js`): MV writes `LZString.compressToBase64(json)`, so `shim_mv.js` compresses and decompresses when the server sets `localFiles` (the server swaps `LOCAL_OFF` for `LOCAL_ON` in the served shim; no inline script, the CSP forbids it). MZ writes its zip binary string as UTF-8; `shim_mz.js` is unchanged and the library converts base64 ↔ that. MZ `fileN` is id N + 1, MV `fileN` is id N.
- Database saves are kept and hidden while it's on. Never copy, move or delete them because of this switch. Tests: `tests/test_local_saves.py`.

The one write into a library folder is `Library.unpack` (a game zip, `games.manage`), and it only ever makes a **new** folder:
- Named by `unpack_name` from the zip's file name, with ` (2)`, ` (3)`… when taken; the name is claimed with `mkdir` (fails if anything is there), so it never merges into or replaces a file or folder.
- Unpacked into a hidden `.rpgm-unpack-*` temp folder in the same library folder, then moved into place; any failure removes the temp folder.
- Every member path is refused before writing if it is absolute, has a drive letter, a backslash or `..`, and each written file is checked to resolve inside the temp folder. Symlink members and `__MACOSX/` are skipped.
- `UNPACK_MAX` bytes (counted as written, since a zip's index can lie) and `UNPACK_FILES_MAX` files stop zip bombs.
- The zip is only read, never deleted. Not into a library folder that is itself a game. `tests/test_unpack.py` covers each of these.

Removing a folder or a game going missing marks the game `missing` and keeps its saves; never delete saves except through `remove_save` (a game asking to delete one of its own).

## Database and threads

One SQLite connection (`check_same_thread=False`) behind an `RLock`, WAL, foreign keys on, file mode 0600. Schema changes are new steps in `MIGRATIONS`, never edits to old ones, and never drop user data. Scans run in the calling thread (games are few; folders are searched `SCAN_DEPTH` deep and a game's own folders aren't searched).

## The page

`#game/<id>` shows that game's dialog and is then removed from the address (harbor's Home tab uses it). It must never start the game: Play stays a click, since it mints a token and opens a tab.

Plain JS, no CDN, works offline and in dark mode; colours only through the `:root` tokens (the same as harbor's `docs/design.md`). The colours are one block between two comments, the same text in harbor's `harbor/ui/shell.html` (the original) and every tool's page: change it there and copy it, because harbor's tests compare the copies. It opens games under the other loopback name than its own (`localhost` / `127.0.0.1`), so the two origins don't share cookies. `/api/state` keys: `games`, `games_roots`, `games_can`, `games_remote` (other devices can play: `play`'s answer has a `url`). A host withholds things through `GamesAPI(user_of=, can=)`: `games.play`, `games.manage`; a game's `folder` (a server path) is only sent to managers.

## Testing

```bash
pip install --target .deps .
PYTHONPATH=.deps python3 -m unittest discover -s tests
ruff check . && ruff format --check .
```

- Tests use temp folders and fake games from `tests/helpers.py`. Never point a test at a real game folder or the user's database.
- After changing the games server, the shim or the CSP, run `tests/e2e` by hand (see its README) and compare with its expected result.
- The engine for `tests/e2e` is downloaded code: keep it in its own folder and only read it.

## Releasing

1. Set `__version__` in `rpgmshelf/__init__.py`.
2. Move the `## Unreleased` notes in `CHANGELOG.md` under a new `## <version>` heading.
3. Commit, push to `main`, wait for CI to pass.
4. `git tag v<version> && git push origin v<version>`.

`release.yml` checks the tag against `__version__` and the CHANGELOG, runs CI, builds the sdist and wheel, and publishes a GitHub release. Tag only when the user asks for a release.
