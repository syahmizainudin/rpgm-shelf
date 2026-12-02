"""Fake RPG Maker games for the tests: just the files the library and the games server look at.

The real engine (for a browser run) is built by ``tests/e2e/make_game.py``; see its README.
"""

from __future__ import annotations

import json
from pathlib import Path

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24 + b"cover-bytes"
KEY = "0123456789abcdef0123456789abcdef"
HEADER = bytes.fromhex("5250474d560000000003010000000000")
INDEX = b"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><title>Game</title></head>
<body style="background-color: black">
<script type="text/javascript" src="js/libs/pixi.js"></script>
<script type="text/javascript" src="js/rpg_core.js"></script>
<script type="text/javascript" src="js/main.js"></script>
</body></html>
"""
INDEX_MZ = b"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><title>Game</title></head>
<body style="background-color: black">
<script type="text/javascript" src="js/main.js"></script>
</body></html>
"""


def encrypt(data: bytes, key_hex: str = KEY) -> bytes:
    """The engine's encryption: header, then the first 16 bytes XORed with the key."""
    key = bytes.fromhex(key_hex)
    body = bytearray(data)
    for i in range(min(16, len(body))):
        body[i] ^= key[i]
    return HEADER + bytes(body)


def make_game(
    folder: Path,
    *,
    title: str = "Test Quest",
    engine: str = "mv",
    www: bool = False,
    cover: str | None = "plain",
    nwjs: bool = False,
    version: str = "1.2.0",
) -> Path:
    """A game folder; returns the folder that is served (``folder`` or ``folder/www``)."""
    root = folder / "www" if www else folder
    (root / "js" / "plugins").mkdir(parents=True, exist_ok=True)
    (root / "data").mkdir(exist_ok=True)
    (root / "index.html").write_bytes(INDEX_MZ if engine == "mz" else INDEX)  # MZ's main.js loads the engine
    core = "rmmz_core.js" if engine == "mz" else "rpg_core.js"
    (root / "js" / core).write_text("// engine")
    (root / "js" / "main.js").write_text("// main")
    (root / "js" / "plugins" / "Nice.js").write_text("// a plugin\nvar x = 1;\n")
    if nwjs:
        (root / "js" / "plugins" / "Desktop.js").write_text("var fs = require('fs');\n")
    system = {"gameTitle": title, "title1Name": "Castle"}
    if cover == "encrypted":
        system.update(hasEncryptedImages=True, encryptionKey=KEY)
    (root / "data" / "System.json").write_text(json.dumps(system))
    (folder / "package.json").write_text(json.dumps({"name": "game", "version": version}))
    if cover:
        (root / "img" / "titles1").mkdir(parents=True)
        if cover == "encrypted":
            ext = ".png_" if engine == "mz" else ".rpgmvp"
            (root / "img" / "titles1" / f"Castle{ext}").write_bytes(encrypt(PNG))
        else:
            (root / "img" / "titles1" / "Castle.png").write_bytes(PNG)
    (root / "audio" / "bgm").mkdir(parents=True)
    (root / "audio" / "bgm" / "Theme.ogg").write_bytes(bytes(range(256)) * 40)
    return root


def zip_game(folder: Path, zip_path: Path, prefix: str = "", extra: dict | None = None) -> Path:
    """Zip a folder's files under ``prefix`` (e.g. ``"Quest/"``), plus ``extra`` members
    (name: bytes) written as given, unchecked."""
    import zipfile

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(folder.rglob("*")):
            if f.is_file():
                z.write(f, prefix + f.relative_to(folder).as_posix())
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return zip_path
