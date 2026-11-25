// Play the generated MV or MZ game through a running `rpgm-shelf ui`: title, New Game, walk, Save,
// reopen with a new play token, Continue, Load. Prints what it saw as JSON.
// usage: node drive.cjs <library port> <folder holding the game>
// PLAYWRIGHT: path to a playwright package; CHROME: a Chromium binary (branded Chrome won't do).
const { chromium } = require(process.env.PLAYWRIGHT || 'playwright');
const [port, folder] = process.argv.slice(2);
const lib = `http://127.0.0.1:${port}`;
const sleep = ms => new Promise(r => setTimeout(r, ms));

(async () => {
  const b = await chromium.launch({
    executablePath: process.env.CHROME,
    args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'],
  });
  const ctx = await b.newContext();
  const p = await ctx.newPage();
  const errs = [];
  p.on('pageerror', e => errs.push('page: ' + e.message));
  p.on('console', m => { if (m.type() === 'error' || m.type() === 'warning') errs.push(m.type() + ': ' + m.text()); });
  const out = {};
  const post = (path, body) => p.evaluate(([path, body]) => fetch(path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  }).then(r => r.json()), [path, body]);
  const scene = () => p.evaluate(() => SceneManager._scene && SceneManager._scene.constructor.name);
  const waitScene = async (name, ms = 20000) => {
    for (let t = 0; t < ms; t += 250) { try { if (await scene() === name) return true; } catch (e) {} await sleep(250); }
    throw new Error('never reached ' + name + ', at ' + await scene().catch(e => e.message));
  };
  const key = async (k, n = 1) => { for (let i = 0; i < n; i++) { await p.keyboard.press(k, { delay: 80 }); await sleep(300); } };
  const open = async () => {
    await p.goto(lib + '/');
    const st = await p.evaluate(() => fetch('/api/state').then(r => r.json()));
    const game = st.games[0];
    const play = await post('/api/games/play', { id: game.id });
    const url = `http://localhost:${play.port}${play.path}`;  // the other loopback name, as the page does
    await p.goto(url);
    await p.bringToFront(); await p.evaluate(() => window.focus());  // MZ only runs while focused
    await waitScene('Scene_Title');
    await sleep(1500);
    return { game, url };
  };
  try {
    await p.goto(lib + '/');
    out.added = await post('/api/games/add-root', { path: folder });
    const first = await open();
    out.cover = (await p.request.get(`${lib}/api/games/cover?id=${first.game.id}`)).status();
    out.engine = first.game.engine;
    out.webgl = await p.evaluate(() => typeof Graphics.isWebGL === 'function' ? Graphics.isWebGL()  // MV
      : !!(Graphics._app && Graphics._app.renderer && Graphics._app.renderer.gl) || null);  // MZ
    await p.screenshot({ path: `${__dirname}/shot-title.png` });
    await p.bringToFront(); await p.evaluate(() => window.focus());
    await p.evaluate(() => SceneManager._scene.commandNewGame());  // New Game, through the scene's handler
    await waitScene('Scene_Map');
    await sleep(1500);
    await key('ArrowRight', 2); await sleep(800);
    out.walked = await p.evaluate(() => [$gamePlayer.x, $gamePlayer.y]);
    await p.evaluate(() => $gamePlayer.locate(11, 8));  // keys are unreliable: a known spot, unlike the start (8, 6)
    out.pos = await p.evaluate(() => [$gamePlayer.x, $gamePlayer.y]);
    await p.screenshot({ path: `${__dirname}/shot-map.png` });
    await p.evaluate(() => SceneManager.push(Scene_Save)); await waitScene('Scene_Save'); await sleep(800);
    await p.evaluate(() => { const s = SceneManager._scene; s._listWindow.select(0); s.onSavefileOk(); });  // slot 1
    await sleep(1500);
    out.serverSaves = Object.keys(await p.evaluate(() => fetch('__rpgm/saves').then(r => r.json())));
    out.notice = await p.evaluate(() => document.getElementById('rpgm-notice')?.textContent || null);
    out.browserStore = await p.evaluate(() => typeof localforage === 'undefined' ? 'none (MV)'
      : localforage.keys().then(k => k.length ? k : 'empty'));  // MZ: nothing saved in IndexedDB
    // a new play token: Continue must come from the server's saves
    await open();
    out.continueEnabled = await p.evaluate(() => DataManager.isAnySavefileExists());
    await p.evaluate(() => SceneManager._scene.commandContinue()); await waitScene('Scene_Load'); await sleep(800);
    await p.evaluate(() => { const s = SceneManager._scene; s._listWindow.select(0); s.onSavefileOk(); });
    await waitScene('Scene_Map'); await sleep(1000);
    out.loadedPos = await p.evaluate(() => [$gamePlayer.x, $gamePlayer.y]);
    out.cookies = await p.evaluate(() => document.cookie);
    out.gameReadsLibrary = await p.evaluate(async lib => {
      try { const r = await fetch(lib + '/api/state', { credentials: 'include' }); return 'status ' + r.status; }
      catch (e) { return 'blocked: ' + e.message; }
    }, lib);
  } catch (e) {
    out.failed = e.message;
    await p.screenshot({ path: `${__dirname}/shot-fail.png` }).catch(() => {});
  }
  out.errors = errs.slice(0, 15);
  console.log(JSON.stringify(out, null, 1));
  await b.close();
})();
