# Browser test with the real MV engine

Not part of `unittest discover`. Run it by hand after changing the games server, the save script (`rpgmshelf/shim_mv.js`) or the CSP.

| File | What it does |
|---|---|
| `make_game.py` | Builds a tiny RPG Maker MV game: the MIT-licensed official corescript, generated `data/*.json` and PNGs, and any TTF as the game font. Commercial game assets can't go in this repo. |
| `drive.cjs` | Against a running `rpgm-shelf ui`: adds the folder, mints a play token, opens the game under the other loopback name, starts a New Game, saves to slot 1, opens it again with a new token, checks Continue is on, loads, and checks the position. Also checks the game sees no cookies and can't read the library page. Prints JSON. |

## Run it

The engine is downloaded code: put it in its own empty folder, don't run its build (`npm install`), and keep these scripts outside it. `make_game.py` only reads it.

```bash
W=$(mktemp -d)
mkdir "$W/src" "$W/games"
gh api repos/rpgtkoolmv/corescript/tarball/master | tar xz -C "$W/src" --strip-components=1
# Pillow is needed (cbz-webp brings it)
python3 -P tests/e2e/make_game.py "$W/src" "$W/games/Demo" /usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf

rpgm-shelf --db "$W/games.db" ui -p 18870 --games-port 18871 &
PLAYWRIGHT=/path/to/node_modules/playwright CHROME=~/.cache/ms-playwright/chromium-*/chrome-linux64/chrome \
  node tests/e2e/drive.cjs 18870 "$W/games"
kill %1
```

`drive.cjs` launches Chromium with SwiftShader so WebGL is on; check `"webgl": true` before trusting a result. Key presses reach the game unreliably in headless Chromium, so it moves through the scenes' own handlers (`commandNewGame`, `onSavefileOk`); only the walk uses keys. Screenshots go next to the script (`shot-*.png`, git-ignored).

## Expected result (2026-11-23)

`webgl: true`, `serverSaves` `["0", "1"]`, `notice: null`, `continueEnabled: true`, `loadedPos` equal to `pos`, `cookies: ""`, and `gameReadsLibrary` starting with `blocked`. A few 404s (`img/system/Loading.png` and other images the generated game doesn't include) and `CanvasTextAlign` warnings are expected.

Without `'unsafe-eval'` in the games server's CSP, `webgl` is `null` and the engine has no renderer: PIXI builds its WebGL code with `new Function`.
