"""The games server: a second, read-only web server where games run.

A game is untrusted JavaScript, so it never runs on the library page's origin (where it could
call the library's or a host's APIs as the signed-in user). It runs here, on its own port:

* Only ``/play/<token>/…``. A play token is minted by the library page's API for one user and
  one game (``Tokens``), kept in memory, and expires after ``TOKEN_TTL`` without use. It reaches
  only that game's files and that user's saves for it.
* **Cookies are never read.** Browsers send a host's cookies to every port, so a session cookie
  from the page arrives here too; nothing here looks at it. The page opens games under the other
  loopback name (``localhost`` / ``127.0.0.1``) so the two don't share a cookie jar at all.
* Read-only files: every path is resolved inside the game's folder, symlinks pointing out and
  ``..`` refused. ``Range`` for audio.
* Every answer: a CSP that keeps the game on this origin, ``Referrer-Policy: no-referrer`` and
  ``Cache-Control: no-store`` (the token is in the URL). Nothing is logged: paths carry tokens.
* Play time: ``clock.js`` (put before the save script) posts ``…/__rpgm/played`` ``{seconds}``
  every minute while the game's page is visible. The server credits at most the time that really
  passed since that token's last report, so a game can only inflate its own user's number for it.
* Saves: ``GET …/__rpgm/saves``, ``POST …/__rpgm/save`` ``{id, data}`` and ``…/__rpgm/remove``
  ``{id}``, JSON only, from this origin only. The save script for the game's engine
  (``shim_mv.js`` or ``shim_mz.js``) is put before the game's ``main.js``. With the library's
  ``local_saves`` the same endpoints read and write the game's own ``save/`` files instead.
"""

from __future__ import annotations

import json
import mimetypes
import re
import secrets
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

SHIMS = {engine: (Path(__file__).parent / f"shim_{engine}.js").read_bytes() for engine in ("mv", "mz")}
CLOCK = (Path(__file__).parent / "clock.js").read_bytes()
# A library with ``local_saves`` keeps saves in the engine's own files; the save scripts are told
# by this one line (MV then compresses as the engine does). No inline script: the CSP forbids it.
LOCAL_OFF, LOCAL_ON = b"var localFiles = false;", b"var localFiles = true;"
assert all(LOCAL_OFF in shim for shim in SHIMS.values())
TOKEN_TTL = 12 * 3600  # seconds a play token lasts without use
TOKENS_MAX = 1000
POST_MAX = 10 * 1024 * 1024
CHUNK = 256 * 1024
MAIN_JS = re.compile(rb"""<script\b[^>]*\bsrc\s*=\s*["']?js/main\.js["']?[^>]*>""", re.I)
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".css": "text/css",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".webm": "video/webm",
    ".mp4": "video/mp4",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".wasm": "application/wasm",  # MZ's effekseer.wasm
}


def csp(frame_ancestors: str) -> str:
    """What a game may load: only from this origin (plus data: and blob: for what it builds).
    ``'unsafe-eval'`` is needed: MV's PIXI builds its WebGL code with ``new Function`` and gets no
    renderer without it (checked with the real engine, tests/e2e). The game can't reach other
    origins either way: ``connect-src``, ``img-src`` and the rest stay on this server."""
    return (
        "default-src 'self'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; media-src 'self' data: blob:; font-src 'self' data:; "
        "connect-src 'self'; worker-src 'self' blob:; object-src 'none'; base-uri 'self'; "
        f"form-action 'none'; frame-ancestors {frame_ancestors}"
    )


class Tokens:
    """Play tokens: random, bound to (user, game), forgotten after ``ttl`` seconds without use."""

    def __init__(self, ttl: float = TOKEN_TTL):
        self.ttl = ttl
        self._lock = threading.Lock()
        self._tokens: dict[str, tuple[int, int, float]] = {}
        self._reported: dict[str, float] = {}  # token -> when play time was last credited

    def mint(self, user_id: int, game_id: int) -> str:
        token = secrets.token_urlsafe(24)
        now = time.monotonic()
        with self._lock:
            self._tokens = {t: v for t, v in self._tokens.items() if v[2] > now}
            if len(self._tokens) >= TOKENS_MAX:  # the oldest go first
                for t in sorted(self._tokens, key=lambda t: self._tokens[t][2])[
                    : len(self._tokens) // 10 + 1
                ]:
                    del self._tokens[t]
            self._reported = {t: v for t, v in self._reported.items() if t in self._tokens}
            self._tokens[token] = (int(user_id), int(game_id), now + self.ttl)
            self._reported[token] = now
        return token

    def credit(self, token: str, seconds) -> int:
        """Seconds of play to add for a report from ``token``: what the game says, but never more
        than the time since the token was minted or last reported. Unknown tokens get 0."""
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds != seconds:
            raise ValueError("seconds must be a number")
        now = time.monotonic()
        with self._lock:
            last = self._reported.get(token)
            if last is None or token not in self._tokens:
                return 0
            self._reported[token] = now
            return int(max(0, min(seconds, now - last + 1)))  # clamp as floats: inf is a number too

    def check(self, token: str) -> tuple[int, int] | None:
        """(user, game) for a live token, and its life extended; None otherwise."""
        now = time.monotonic()
        with self._lock:
            v = self._tokens.get(token)
            if v is None or v[2] <= now:
                self._tokens.pop(token, None)
                return None
            self._tokens[token] = (v[0], v[1], now + self.ttl)
            return v[0], v[1]

    def revoke_game(self, game_id: int) -> None:
        with self._lock:
            self._tokens = {t: v for t, v in self._tokens.items() if v[1] != int(game_id)}
            self._reported = {t: v for t, v in self._reported.items() if t in self._tokens}


def _range(header: str | None, size: int) -> tuple[int, int] | None:
    """(start, end inclusive) for one ``bytes=`` range, or None to send everything."""
    if not header:
        return None
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not m or (not m.group(1) and not m.group(2)):
        return None
    if m.group(1):
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else size - 1
    else:
        start, end = max(0, size - int(m.group(2))), size - 1
    if start >= size or start > end:
        raise ValueError("range not satisfiable")
    return start, min(end, size - 1)


def make_handler(library, tokens: Tokens, port_of, frame_ancestors: str = "'none'", allowed_hosts=()):
    """The request handler. ``port_of()`` gives the port listened on (known after binding)."""
    policy = csp(frame_ancestors)
    extra_hosts = {h.lower() for h in allowed_hosts}

    class Handler(BaseHTTPRequestHandler):
        server_version = "rpgm-shelf"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:  # paths carry play tokens: log nothing
            pass

        def log_error(self, *args) -> None:
            pass

        # ---------------------------------------------------------------- answers
        def _head(self, status: int, ctype: str, length: int, extra: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("Content-Security-Policy", policy)
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()

        def _send(self, status: int, body: bytes, ctype: str = "text/plain; charset=utf-8", extra=None):
            self._head(status, ctype, len(body), extra)
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, status: int = 200) -> None:
            self._send(status, json.dumps(obj).encode(), "application/json")

        def _error(self, status: int, message: str) -> None:
            self._json({"error": message}, status)

        # ---------------------------------------------------------------- checks
        def _host_ok(self) -> bool:
            host = self.headers.get("Host", "").lower()
            port = port_of()
            return host in (f"127.0.0.1:{port}", f"localhost:{port}") or host in extra_hosts

        def _target(self):
            """(user, game id, game, path inside it, token) for /play/<token>/<path>, or None after
            answering. The token alone decides who and which game."""
            if not self._host_ok():
                self._error(HTTPStatus.FORBIDDEN, "forbidden")
                return None
            parts = urlsplit(self.path).path.split("/", 3)
            if len(parts) < 3 or parts[0] != "" or parts[1] != "play" or not parts[2]:
                self._error(HTTPStatus.NOT_FOUND, "not found")
                return None
            who = tokens.check(parts[2])
            if who is None:
                self._error(HTTPStatus.UNAUTHORIZED, "this play session has ended")
                return None
            if len(parts) == 3:  # /play/<token>: the page's own folder, so relative URLs resolve
                self._send(HTTPStatus.MOVED_PERMANENTLY, b"", extra={"Location": f"/play/{parts[2]}/"})
                return None
            try:
                game = library.game(who[1])
            except KeyError:
                self._error(HTTPStatus.NOT_FOUND, "that game is gone from the library")
                return None
            return who[0], who[1], game, unquote(parts[3]), parts[2]

        # ---------------------------------------------------------------- GET
        def do_HEAD(self) -> None:
            self.do_GET()

        def do_GET(self) -> None:
            t = self._target()
            if t is None:
                return
            user, game_id, game, rel, _token = t
            if rel == "__rpgm/saves":
                try:
                    return self._json(library.saves(user, game_id))
                except (KeyError, ValueError) as e:
                    return self._error(HTTPStatus.CONFLICT, str(e).strip("'"))
            if rel == "__rpgm/shim.js":
                shim = SHIMS.get(game["engine"])
                if shim is None:
                    return self._error(HTTPStatus.NOT_FOUND, "not found")
                if getattr(library, "local_saves", False):
                    shim = shim.replace(LOCAL_OFF, LOCAL_ON, 1)
                return self._send(200, shim, TYPES[".js"])
            if rel == "__rpgm/clock.js":
                return self._send(200, CLOCK, TYPES[".js"])
            self._file(Path(game["path"]), rel or "index.html")

        def _file(self, root: Path, rel: str) -> None:
            root = root.resolve()
            if "\0" in rel or rel.startswith("/") or "\\" in rel:
                return self._error(HTTPStatus.NOT_FOUND, "not found")
            f = (root / rel).resolve()
            if not f.is_relative_to(root) or not f.is_file():
                return self._error(HTTPStatus.NOT_FOUND, "not found")
            ctype = (
                TYPES.get(f.suffix.lower()) or mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            )
            if f == root / "index.html":
                body = f.read_bytes()
                tag = b'<script src="__rpgm/clock.js"></script><script src="__rpgm/shim.js"></script>'
                body, n = MAIN_JS.subn(lambda m: tag + m.group(0), body, count=1)
                if not n:
                    return self._error(HTTPStatus.NOT_FOUND, "this game's index.html doesn't load js/main.js")
                return self._send(200, body, TYPES[".html"])
            size = f.stat().st_size
            try:
                span = _range(self.headers.get("Range"), size)
            except ValueError:
                return self._send(
                    HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
                    b"",
                    extra={"Content-Range": f"bytes */{size}"},
                )
            start, end = span if span else (0, size - 1)
            length = max(0, end - start + 1)
            extra = {"Accept-Ranges": "bytes"}
            if span:
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"
            self._head(HTTPStatus.PARTIAL_CONTENT if span else HTTPStatus.OK, ctype, length, extra)
            if self.command == "HEAD":
                return
            with f.open("rb") as fh:
                fh.seek(start)
                left = length
                while left > 0:
                    chunk = fh.read(min(CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)

        # ---------------------------------------------------------------- POST
        def do_POST(self) -> None:
            origin = self.headers.get("Origin")
            if origin is not None and origin.lower() != f"http://{self.headers.get('Host', '').lower()}":
                return self._error(HTTPStatus.FORBIDDEN, "forbidden")
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                return self._error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "JSON only")
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self._error(HTTPStatus.BAD_REQUEST, "bad length")
            if length > POST_MAX:
                return self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "that save is too big")
            raw = self.rfile.read(length) if length > 0 else b""
            t = self._target()
            if t is None:
                return
            user, game_id, _game, rel, token = t
            try:
                body = json.loads(raw or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("body must be a JSON object")
                if rel == "__rpgm/save":
                    library.put_save(user, game_id, body.get("id"), body.get("data"))
                elif rel == "__rpgm/remove":
                    library.remove_save(user, game_id, body.get("id"))
                elif rel == "__rpgm/played":
                    library.add_play_time(user, game_id, tokens.credit(token, body.get("seconds")))
                else:
                    return self._error(HTTPStatus.NOT_FOUND, "not found")
            except ValueError as e:
                return self._error(HTTPStatus.BAD_REQUEST, str(e))
            except KeyError:
                return self._error(HTTPStatus.NOT_FOUND, "that game is gone from the library")
            self._json({"ok": True})

        def do_PUT(self) -> None:
            self._error(HTTPStatus.METHOD_NOT_ALLOWED, "not allowed")

        do_DELETE = do_PATCH = do_OPTIONS = do_PUT

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address) -> None:  # dropped connections: say nothing
        pass


class GameServer:
    """The games server on 127.0.0.1 (``port`` 0 picks a free one). ``frame_ancestors`` is the CSP
    value for who may frame the player: "'none'" standalone (games open in their own tab), or a
    host's page origin when it frames them."""

    def __init__(
        self,
        library,
        port: int = 0,
        *,
        frame_ancestors: str = "'none'",
        allowed_hosts=(),
        tokens: Tokens | None = None,
    ):
        self.library = library
        self.tokens = tokens or Tokens()
        self.httpd = _Server(
            ("127.0.0.1", port),
            make_handler(library, self.tokens, lambda: self.port, frame_ancestors, allowed_hosts),
        )
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self.httpd.server_address[1]

    def start(self) -> GameServer:
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="games", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def play(self, user_id: int, game_id: int) -> dict:
        """A token for one user and game, and the path to open on this server."""
        game = self.library.game(game_id)  # KeyError when it isn't there
        if not game["playable"]:
            raise ValueError("only RPG Maker MV and MZ games can be played")
        token = self.tokens.mint(user_id, game_id)
        self.library.mark_played(user_id, game_id)
        return {"token": token, "port": self.port, "path": f"/play/{token}/"}
