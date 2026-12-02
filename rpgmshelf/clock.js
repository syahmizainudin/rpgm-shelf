/* rpgm-shelf: counts the time this game's page is visible and reports it to the server every
 * minute, when the page is hidden, and when it closes. The server credits at most the time that
 * really passed since the last report, so this number is only ever a game's own claim about
 * itself. Errors are ignored: play time is a nicety, never a reason to interrupt the game. */
(function () {
  "use strict";
  var base = location.pathname.replace(/[^/]*$/, "") + "__rpgm/";
  var since = document.hidden ? null : Date.now(), ms = 0;

  function take() {
    if (since !== null) { var now = Date.now(); ms += now - since; since = now; }
    var s = Math.floor(ms / 1000);
    ms -= s * 1000;
    return s;
  }

  function report() {
    var s = take();
    if (s <= 0) return;
    fetch(base + "played", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ seconds: s }),
      credentials: "omit",
      keepalive: true,
    }).catch(function () {});
  }

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { report(); since = null; } else { since = Date.now(); }
  });
  addEventListener("pagehide", report);
  setInterval(report, 60000);
})();
