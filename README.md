# rpgm-shelf

A library and browser player for RPG Maker MV and MZ games. Point it at a folder of games, browse them by title screen, and play in the browser. Saves are kept on the server for each user, so they follow you to any browser.

- **MV and MZ games play.** Each engine gets its own save script, so saves go to the server instead of the browser's storage.
- **Games run on their own server.** A game is JavaScript written by someone else. It runs on a second port, never on the library page, so it can't use the page's sign-in or call its API. See [How games are kept apart](#how-games-are-kept-apart).
- **Game folders are only read.** Nothing is written into a game's folder. Saves live in rpgm-shelf's database, unless you turn on local saves (below).
- **Unpack a game zip** into one of your game folders: it goes into a new folder named after the zip, never over anything already there, and the zip is kept. In the page's Game folders dialog, or `rpgm-shelf unpack Game.zip /mnt/d/Games`.

It runs on its own; [harbor](https://github.com/syahmizainudin/harbor) mounts it as a Games tab.

## Install

Python 3.10 or newer.

```bash
pip install git+https://github.com/syahmizainudin/rpgm-shelf@v0.1.0
```

From a checkout: `pip install --target .deps .`, then run `bin/rpgm-shelf` with `PYTHONPATH=.deps`.

## Use

```bash
rpgm-shelf add /mnt/d/Games               # add a folder of games and scan it
rpgm-shelf unpack Game.zip /mnt/d/Games   # unpack a game zip into a new folder there
rpgm-shelf ui --open                      # the library on http://127.0.0.1:8770/, games on port 8771
```

| Command | What it does |
|---|---|
| `ui [-p 8770] [--games-port 8771] [--open] [--no-scan]` | The library page and the games server. Rescans the folders at start-up unless `--no-scan`. |
| `add FOLDER` | Add a folder of games and scan it. |
| `unpack ZIP FOLDER` | Unpack a game zip into a new folder (named after the zip) in FOLDER, one of the added folders, and scan it. The zip is kept. |
| `scan` | Rescan every folder: new, changed and missing games. |
| `roots` | List the folders. |
| `list` | List the games. |

`--db` (or `RPGM_SHELF_DB`) picks the database; the default is `~/.local/share/rpgm-shelf/games.db`.

### What counts as a game

A folder with `index.html` and `data/System.json` (a game exported for the web, or the project folder), or a desktop export whose `www/` folder holds them. `js/rpg_core.js` makes it MV and `js/rmmz_core.js` MZ. Games are found up to four folders deep, one game per folder.

- **Title:** from `System.json`, else the folder name. **Version:** from `package.json`.
- **Cover:** the title screen image, decrypted when the game's images are encrypted.
- **"May not run in a browser":** a plugin uses features of the desktop player (NW.js: `require(`, `nw.gui`, `process.`). The game is still listed and you can try it.
- **Favourites, last played and time played** are kept for each user: star a game in its dialog, filter with **★ Favourites**, sort by **Last played**. Time played counts while the game's tab is visible.
- **Tags** are shared: whoever manages the folders sets them in a game's dialog, and everyone can filter by them or find games by them in search.
- **Missing games keep their saves.** A game whose folder disappears, or whose folder you remove from the library, is hidden, and its saves stay. When the folder is back, the game and its saves are too.

### Playing

Click a game, then **Play** (the address `#game/<id>` shows a game's details directly). It opens in a new tab on the games server. Saving in the game saves to rpgm-shelf, and loading reads from it. If a save can't be stored (the play session ended, the server stopped), the game shows a red note at the top instead of losing it quietly. A play session lasts 12 hours after its last use; after that, reopen the game from the library.

**Local saves** (`rpgm-shelf ui --local-saves`, or `Library(db, local_saves=True)`): saves go to each game's own `save/` folder (next to its `index.html`, so `www/save` for a deployed MV game), as the files the engine itself writes when you play it on the desktop (`file1.rpgsave`, `file0.rmmzsave`…). Browser and desktop play then share them. The trade-offs: every user shares one set of saves per game, rpgm-shelf writes into game folders (only `save/`, only those file names, never through a link out of the game), and saves already in the database aren't shown while it's on (they stay there for when you turn it off).

## How games are kept apart

- **A second port.** The library page and its API are on one port, and games on another. Browsers treat them as different sites, so a game can't call the page's API or read its answers.
- **Separate cookies.** Browsers send a host's cookies to every port of it. The games server never reads cookies, and the page opens games under the other loopback name (`localhost` when you use `127.0.0.1`, and the other way round), so the two don't even share cookies. That second part only helps on this computer: with one shared host name (such as through Tailscale) the cookies are shared, and the first part is what protects you.
- **Other devices.** `rpgm-shelf ui` is for this computer. A host with its own sign-in can pass `GameServer(public_url=)`, the HTTPS address a proxy on this computer serves the games port at. That must never be the library page's own address: a game there could act as you.
- **Play tokens.** Opening a game makes a random token for you and that game. The game's address carries it, and it reaches only that game's files and your saves for it.
- **A strict content policy.** A game may load only from the games server. `'unsafe-eval'` is allowed because the engines' graphics library builds code at run time and doesn't draw without it.
- **No logs, no referrer, no caching.** Addresses carry tokens, so the games server logs nothing, and its answers say not to send referrers or cache.
- **Files stay inside the game.** Every path is checked to stay inside the game's folder, and symlinks pointing out are refused.

## Development

```bash
pip install --target .deps .
PYTHONPATH=.deps python3 -m unittest discover -s tests
ruff check . && ruff format --check .
```

The unit tests use tiny fake games (`tests/helpers.py`). A browser test with the real MV and MZ engines is in [`tests/e2e`](tests/e2e/README.md); run it by hand after changing the games server or the save script.
