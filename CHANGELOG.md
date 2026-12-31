# Changelog

Each release has a `## <version>` section. The release pipeline publishes that section as the GitHub release notes, and refuses to release a version without one.

## Unreleased

- **The top of the page is the same as in harbor's Library and Video tabs:** the title with the number of games beside it and **Folders** on the right, then search, sort, **★ Favourites** and the tag filter, in the same place and size.
- Sorting is labelled **Sort: title**, **last played** and **recently added**. It sorts as before.

## 0.7.2

- **New colours**, the same as harbor's: navy text on a cool grey, a deeper blue for buttons and links, and a dark theme in the same blues. Text has a contrast of at least 4.5:1 in both, hint text inside fields included.
- Pins cbz-webp 0.5.3 (was 0.5.2), so it installs beside the other tools in harbor. Only its page's colours changed.

## 0.7.1

- Pins cbz-webp 0.5.2 (was 0.5.1), so it installs beside video-shelf 0.8.0 in harbor. Nothing else changes.

## 0.7.0

- **Playing from other devices, for a host** (`GameServer(public_url="https://…:8443")`, off by default): the games server still listens on 127.0.0.1 only, and accepts one more address, which an HTTPS proxy on this computer serves it at. `play` answers with that `url`, `/api/state` has `games_remote`, and the page uses it when opened from another device. The page never opens a game at its own address. `rpgm-shelf ui` itself stays local.
- A request body nobody reads can no longer be taken for the connection's next request, which matters behind a proxy.
- A refused save request is answered before a large body is read, and its connection is closed. A connection that stalls for 60 seconds is dropped.

## 0.6.0

- **An address for a game:** `#game/<id>` on the library page shows that game's details, ready to play. A game that is gone says so.

## 0.5.0

- **Local saves** (`Library(local_saves=True)`, `rpgm-shelf ui --local-saves`): saves are each game's own `save/` files in the engine's format (MV `fileN.rpgsave`, MZ `fileN.rmmzsave`), shared with desktop play and by every user. Off by default; database saves are untouched and come back when it's off. The games server tells the save scripts through the served `shim.js`; a save folder that is a link is refused (409 on load, 400 on save).

## 0.4.0

- **Unpack a game zip** into a library folder, from the Game folders dialog or `rpgm-shelf unpack ZIP FOLDER`: the game (at the zip's root, in `www/`, or in one top folder) goes into a new folder named after the zip, never into or over an existing one. Unsafe paths are refused, symlinks skipped, and the size is capped (8 GiB); the zip is kept. New `GamesAPI` action `unpack {path, root}` (`games.manage`).

## 0.3.0

- **Favourites, last played and time played**, per user: a star in the game dialog, a **★ Favourites** filter, and sorting by title, last played or recently added. Time played comes from a small script in the game's page (`clock.js`) that reports every minute while the page is visible; the server never credits more than the time that really passed.
- **Tags**, shared and set by managers (`games.manage`) in the game dialog; a tag filter, and search finds games by tag. New `GamesAPI` actions `favourite` (`games.play`) and `tags` (`games.manage`).
- Database migrations 4 and 5 (`game_users`, `game_tags`); missing games keep their tags and play data like their saves.

## 0.2.0

- **RPG Maker MZ games play**, with saves on the server like MV's (`shim_mz.js`). MZ keeps its saves in the browser's IndexedDB; here they go to the server instead, and a save the server refuses shows the game's own "save failed". Checked with the real MZ 1.1.0 engine through `tests/e2e`, which now builds an MZ game too (`make_game.py --mz`).
- The games server sends `.wasm` as `application/wasm` (MZ's effekseer).

## 0.1.1

- Opened from another device, **Play** says games can only be played on the computer running the server (the games server listens on 127.0.0.1 only), instead of opening an address that doesn't answer.

## 0.1.0

First release.

- **Library:** folders of RPG Maker games, scanned for MV and MZ games (plain or with a `www/` folder), with title, version, title-screen cover (decrypted when encrypted) and a "may not run in a browser" flag for games whose plugins use NW.js. Missing games, and games in a removed folder, keep their saves.
- **Player:** MV games play in the browser on a separate games server (a second port), opened with a play token for one user and one game. MZ games are listed, not playable yet.
- **Saves on the server**, per user and game, through a script loaded before the game's own (`shim_mv.js`). A save that can't be stored shows a note in the game.
- **Kept apart:** the games server never reads cookies, logs nothing, stays inside each game's folder, and sends a strict CSP, `no-referrer` and `no-store`. The page opens games under the other loopback name, so the two don't share cookies.
- **For hosts:** `GamesAPI(user_of=, can=)` with `games.play` and `games.manage`; `GameServer(frame_ancestors=)` for a host that frames the player.
- Commands: `rpgm-shelf ui`, `add`, `scan`, `roots`, `list`.
