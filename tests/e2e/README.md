# Browser test with the real MV and MZ engines

Not part of `unittest discover`. Run it by hand, for both engines, after changing the games server, a save script (`rpgmshelf/shim_mv.js`, `shim_mz.js`) or the CSP.

| File | What it does |
|---|---|
| `make_game.py` | Builds a tiny RPG Maker MV game (the MIT-licensed official corescript), or with `--mz` an MZ game (from an MZ `js/` folder), with generated `data/*.json` and PNGs, and any TTF as the game font. Engines and commercial game assets can't go in this repo. |
| `drive.cjs` | Against a running `rpgm-shelf ui`: adds the folder, mints a play token, opens the game under the other loopback name, starts a New Game, moves the player to (11, 8), saves to slot 1, opens it again with a new token, checks Continue is on, loads, and checks the position. Also checks the game sees no cookies and can't read the library page, and (MZ) that nothing was saved in the browser's IndexedDB. Prints JSON. |

## Run it

The engine is downloaded code: put it in its own empty folder, don't run its build (`npm install`), and keep these scripts outside it. `make_game.py` only reads it.

```bash
W=$(mktemp -d)
mkdir "$W/src" "$W/games"
gh api repos/rpgtkoolmv/corescript/tarball/master | tar xz -C "$W/src" --strip-components=1
# Pillow is needed (cbz-webp brings it)
python3 -P tests/e2e/make_game.py "$W/src" "$W/games/Demo" /usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf

# MZ: the engine scripts as they sit in an MZ game's js/ folder (main.js, rmmz_*.js, libs/). They
# aren't MIT like MV's: take them from your own RPG Maker MZ (its newdata/js) or an MZ game you
# have, never commit them. The check on 2026-11-25 used MZ 1.1.0 from a GitHub mirror.
python3 -P tests/e2e/make_game.py --mz /path/to/mz/js "$W/mz/Demo" /usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf

rpgm-shelf --db "$W/games.db" ui -p 18870 --games-port 18871 &
PLAYWRIGHT=/path/to/node_modules/playwright CHROME=~/.cache/ms-playwright/chromium-*/chrome-linux64/chrome \
  node tests/e2e/drive.cjs 18870 "$W/games"
kill %1
```

Run it once per engine, each with its own folder (`"$W/games"`, `"$W/mz"`) and a new `--db`: `drive.cjs` plays the first game it finds.

`drive.cjs` launches Chromium with SwiftShader so WebGL is on. Use Playwright's Chromium build 1228: in build 1234 any MZ page hangs before `load`, even from a plain static server with no rpgm-shelf code (checked 2026-12-02); MV runs in both. Check `"webgl": true` before trusting a result. Key presses reach the game unreliably in headless Chromium, so it moves through the scenes' own handlers (`commandNewGame`, `onSavefileOk`); only the walk uses keys. It focuses the page after each open: MZ's game loop stops while its page isn't focused. Screenshots go next to the script (`shot-*.png`, git-ignored).

## Expected result (MV 2026-11-23, MZ 1.1.0 2026-11-25, rechecked 2026-12-02 with MZ 1.1.0 and 1.9.0)

`webgl: true`, `pos` and `loadedPos` both `[11, 8]`, `notice: null`, `continueEnabled: true`, `cookies: ""`, and `gameReadsLibrary` starting with `blocked`. `serverSaves`: MV `["0", "1"]` (global info, slot 1); MZ `["0", "2"]` (`global`, `file1`: MZ's `fileN` is id N + 1). `browserStore`: MV `"none (MV)"`, MZ `"empty"`. `walked` is wherever the key presses got to. Afterwards `/api/state` shows the game with `last_played_at` set and `play_seconds` above 0 (`clock.js` reports when the page is hidden or closed). A few 404s (images the generated game doesn't include) and `CanvasTextAlign` warnings are expected.

**Local saves** (after changing them): run it again with `ui --local-saves`, a new `--db` and a new game folder. Same result, and the game's `save/` folder holds the engine's own files: MV `file1.rpgsave` and `global.rpgsave`, which the engine's `LZString.decompressFromBase64` turns into JSON (checked 2026-12-23 with MV corescript); MZ `file1.rmmzsave` and `global.rmmzsave`, which `pako.inflate(text, {to: "string"})` reads after `readFileSync(path, {encoding: "utf8"})`, as the engine does.

Without `'unsafe-eval'` in the games server's CSP, `webgl` is `null` and the engine has no renderer: PIXI builds its WebGL code with `new Function`.
