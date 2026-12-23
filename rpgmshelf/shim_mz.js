/* rpgm-shelf: keeps an RPG Maker MZ game's saves on the server instead of in the browser.
 * Loaded before js/main.js. MZ's index.html loads only main.js, which adds the engine's scripts
 * afterwards, so StorageManager doesn't exist yet: it is patched as soon as rmmz_managers.js has
 * run, before main.js loads the plugins (a plugin that replaces StorageManager still wins).
 *
 * MZ's StorageManager is promise-based and Scene_Boot already waits for updateForageKeys(), so
 * that is where this game's saves are fetched. The engine's own JSON and zip steps are kept; only
 * where the zip goes changes. Save names map to the library's save ids:
 *   "config" -> -1, "global" -> 0, "fileN" -> N + 1 ("file0" is the autosave).
 * The zip is a binary string; it is stored base64-encoded. A failed save rejects, so the game
 * shows its own "save failed" and doesn't list a slot that isn't on the server.
 * localFiles (set by the server: saves are the game's own save/*.rmmzsave files) changes nothing
 * here; the server turns the zip into the engine's file format. */
(function () {
  "use strict";
  var localFiles = false;
  var base = location.pathname.replace(/[^/]*$/, "") + "__rpgm/";
  var cache = {}, loaded = null, failed = null, patched = false;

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

  function saveId(name) {
    if (name === "config") return -1;
    if (name === "global") return 0;
    var m = /^file(\d{1,3})$/.exec(name);
    if (m) return Number(m[1]) + 1;
    return null;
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
      throw e;
    });
  }

  function fetchSaves() {
    if (!loaded) {
      loaded = fetch(base + "saves", { credentials: "omit" }).then(function (r) {
        if (!r.ok) throw new Error(r.status === 401 ? "this play session has ended" : "HTTP " + r.status);
        return r.json();
      }).then(function (d) {
        cache = d;
      }).catch(function (e) {
        failed = e;
        notice("Saves couldn't be loaded: " + e.message + ". Reopen the game from the library.");
      });
    }
    return loaded;
  }

  function has(name) {
    var id = saveId(name);
    return id !== null && Object.prototype.hasOwnProperty.call(cache, String(id));
  }

  function patch() {
    if (patched || typeof StorageManager === "undefined" || !StorageManager.saveZip) return;
    patched = true;
    StorageManager.isLocalMode = function () { return false; };
    StorageManager.updateForageKeys = function () {
      this._forageKeysUpdated = false;
      var self = this;
      return fetchSaves().then(function () {
        self._forageKeysUpdated = true;
        return 0;
      });
    };
    StorageManager.saveZip = function (saveName, zip) {
      var id = saveId(saveName);
      if (id === null) return Promise.reject(new Error("unknown save " + saveName));
      if (failed) {
        notice("Not saved: saves couldn't be loaded. Reopen the game from the library.");
        return Promise.reject(failed);
      }
      var data = btoa(zip);  // a binary string from pako: one byte per character
      return send("save", { id: id, data: data }).then(function () { cache[String(id)] = data; });
    };
    StorageManager.loadZip = function (saveName) {
      return fetchSaves().then(function () {
        return has(saveName) ? atob(cache[String(saveId(saveName))]) : null;
      });
    };
    StorageManager.exists = function (saveName) { return has(saveName); };
    StorageManager.remove = function (saveName) {
      var id = saveId(saveName);
      if (id === null) return Promise.resolve();
      delete cache[String(id)];
      return send("remove", { id: id }).catch(function () {});
    };
  }

  // Script load events don't bubble, but they reach a capturing listener on the document.
  document.addEventListener("load", function (e) {
    var t = e.target;
    if (t && t.tagName === "SCRIPT") patch();
  }, true);
  window.addEventListener("load", patch);  // before main.js's own load handler starts the game
})();
