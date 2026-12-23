/* rpgm-shelf: keeps an RPG Maker MV game's saves on the server instead of in the browser.
 * Loaded before js/main.js. MV's StorageManager is synchronous, so all of this game's saves are
 * fetched once at boot (Scene_Boot waits for them), then reads come from memory and writes go to
 * the server. A failed save is shown on screen, never dropped silently.
 * localFiles (set by the server) means the server keeps them as the game's own save/*.rpgsave
 * files, so they travel as the engine writes them there: LZString.compressToBase64(json). */
(function () {
  "use strict";
  var localFiles = false;
  var base = location.pathname.replace(/[^/]*$/, "") + "__rpgm/";
  var cache = {}, ready = false, failed = null;

  function notice(text) {
    var el = document.getElementById("rpgm-notice");
    if (!el) {
      el = document.createElement("div");
      el.id = "rpgm-notice";
      el.style.cssText = "position:fixed;left:8px;right:8px;top:8px;z-index:100000;padding:8px 12px;" +
        "background:#c0362c;color:#fff;font:14px/1.4 system-ui,sans-serif;border-radius:8px;" +
        "box-shadow:0 4px 14px rgba(0,0,0,.4);cursor:pointer";
      el.title = "Click to hide";
      el.onclick = function () { el.remove(); };
      (document.body || document.documentElement).appendChild(el);
    }
    el.textContent = text;
  }

  function send(action, body) {
    return fetch(base + action, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      credentials: "omit",
    }).then(function (r) {
      if (!r.ok) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          throw new Error(r.status === 401 ? "this play session has ended: reopen the game from the library"
            : (d.error || ("HTTP " + r.status)));
        });
      }
    }).catch(function (e) {
      notice("Not saved on the server: " + e.message);
    });
  }

  fetch(base + "saves", { credentials: "omit" }).then(function (r) {
    if (!r.ok) throw new Error(r.status === 401 ? "this play session has ended" : "HTTP " + r.status);
    return r.json();
  }).then(function (d) {
    if (localFiles) {
      Object.keys(d).forEach(function (id) {
        var json = null;
        try { json = LZString.decompressFromBase64(d[id]); } catch (e) { /* not a save */ }
        if (json) d[id] = json; else delete d[id];
      });
    }
    cache = d; ready = true;
    ConfigManager.load();
  }).catch(function (e) {
    failed = e;
    notice("Saves couldn't be loaded: " + e.message + ". Reopen the game from the library.");
  });

  var isReady = Scene_Boot.prototype.isReady;
  Scene_Boot.prototype.isReady = function () { return ready && isReady.call(this); };

  StorageManager.isLocalMode = function () { return false; };
  StorageManager.save = function (id, json) {
    if (failed) { notice("Not saved: saves couldn't be loaded. Reopen the game from the library."); return; }
    cache[id] = json;
    send("save", { id: id, data: localFiles ? LZString.compressToBase64(json) : json });
  };
  StorageManager.load = function (id) { return Object.prototype.hasOwnProperty.call(cache, id) ? cache[id] : null; };
  StorageManager.exists = function (id) { return Object.prototype.hasOwnProperty.call(cache, id); };
  StorageManager.remove = function (id) { delete cache[id]; send("remove", { id: id }); };
  StorageManager.backup = StorageManager.cleanBackup = StorageManager.restoreBackup = function () {};
  StorageManager.backupExists = function () { return false; };
})();
