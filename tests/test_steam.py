# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: Copyright 2026 samuelm333

"""Test finding installed Steam games with each layout of Steam's app info cache."""

import importlib
import logging
import struct
import sys
import tempfile
import types
from pathlib import Path
from typing import TYPE_CHECKING

import gi

gi.require_versions({"Gdk": "4.0", "Gtk": "4.0"})
from gi.repository import GLib

if TYPE_CHECKING:
    from cartridges.games import Game


class _Settings:
    """Stand-in for the application's `Gio.Settings`, with a Steam location."""

    location = ""

    def get_boolean(self, _key: str) -> bool:
        return False

    def get_string(self, _key: str) -> str:
        return self.location

    def get_user_value(self, _key: str) -> GLib.Variant:
        return GLib.Variant("s", self.location)


_SETTINGS = _Settings()

# Importing the real `cartridges` package needs the meson-generated `config.py`
# and compiled GSettings schemas, so stub the package with only what the Steam
# source uses.
_package = types.ModuleType("cartridges")
_package.__path__ = [str(Path(__file__).resolve().parents[1] / "cartridges")]
_package.DATA_DIR = Path(tempfile.mkdtemp())  # pyright: ignore[reportAttributeAccessIssue]
_package.SETTINGS = _SETTINGS  # pyright: ignore[reportAttributeAccessIssue]
sys.modules["cartridges"] = _package

# Keep expected warnings out of the test output.
_app_logger = logging.getLogger("cartridges")
_app_logger.addHandler(logging.NullHandler())
_app_logger.propagate = False

steam = importlib.import_module("cartridges.sources.steam")
_shard_index = steam._shard_index  # noqa: SLF001

_STRINGS = (
    "appinfo",
    "common",
    "type",
    "associations",
    "0",
    "name",
)

# App ID, name, type, developer
_APPS = (
    (220, "Half-Life 2", "game", "Valve"),
    (400, "Portal", "Game", "Valve"),
    (1493710, "Proton Experimental", "Tool", "Valve"),
)
_GAMES = [("steam_220", "Half-Life 2"), ("steam_400", "Portal")]


def _expect(actual: object, expected: object, what: str) -> None:
    if actual != expected:
        msg = f"Expected {what} to be {expected!r}, got {actual!r}"
        raise AssertionError(msg)


def _key(type_: int, name: str) -> bytes:
    return struct.pack("<Bi", type_, _STRINGS.index(name))


def _vdf(app_type: str, developer: str) -> bytes:
    """Encode an app the way Steam does, with keys that point to `_STRINGS`."""
    return b"".join((
        _key(0, "appinfo"),
        _key(0, "common"),
        _key(1, "type") + app_type.encode() + b"\0",
        _key(0, "associations"),
        _key(0, "0"),
        _key(1, "type") + b"developer\0",
        _key(1, "name") + developer.encode() + b"\0",
        b"\x08" * 5,
    ))


def _string_table() -> bytes:
    return b"".join(string.encode() + b"\0" for string in _STRINGS)


def _shard(index: int, apps: list[tuple[int, str, str, str]]) -> bytes:
    entries = data = b""
    for appid, _name, app_type, developer in apps:
        blob = bytes(20) + _vdf(app_type, developer)
        # The length of the summary differs between apps in real shards
        summary = bytes(63 + appid % 7)
        entries += struct.pack("<4I", appid, len(data), len(blob), len(summary))
        entries += summary
        data += blob

    table = _string_table()
    sizes = (len(apps), len(entries), len(_STRINGS), len(table), len(data), 0, 0)
    header = struct.pack("<4s10I", b"*DV\x07", 1, index, 256, *sizes)
    return header + entries + table + data


def _write_shards(root: Path) -> None:
    directory = root / "appcache" / "appinfo"
    directory.mkdir()
    for index in range(256):
        apps = [app for app in _APPS if _shard_index(app[0]) == index]
        (directory / f"appinfo_{index:02x}.vdf").write_bytes(_shard(index, apps))


def _write_single_file(root: Path) -> None:
    entries = b""
    for appid, _name, app_type, developer in _APPS:
        blob = bytes(60) + _vdf(app_type, developer)
        entries += struct.pack("<2I", appid, len(blob)) + blob
    entries += bytes(4)

    header = b")DV\x07" + struct.pack("<Iq", 1, 16 + len(entries))
    table = struct.pack("<I", len(_STRINGS)) + _string_table()
    (root / "appcache" / "appinfo.vdf").write_bytes(header + entries + table)


def _steam_dir() -> Path:
    """Make a Steam directory with every app in `_APPS` installed."""
    root = Path(tempfile.mkdtemp())
    (root / "appcache" / "librarycache").mkdir(parents=True)
    (root / "steamapps").mkdir()
    (root / "steamapps" / "libraryfolders.vdf").write_text(
        f'"libraryfolders"\n{{\n\t"0"\n\t{{\n\t\t"path"\t\t"{root}"\n\t}}\n}}\n'
    )
    for appid, name, _type, _developer in _APPS:
        (root / "steamapps" / f"appmanifest_{appid}.acf").write_text(
            f'"AppState"\n{{\n\t"appid"\t\t"{appid}"\n\t"name"\t\t"{name}"\n'
            '\t"StateFlags"\t\t"4"\n}\n'
        )
    _SETTINGS.location = str(root)
    return root


def _scan() -> list["Game"]:
    return sorted(steam.get_games(), key=lambda game: game.game_id)


def _names(games: list["Game"]) -> list[tuple[str, str]]:
    return [(game.game_id, game.name) for game in games]


def check_shard_index() -> None:
    """Validate the shard against known MurmurHash3 values, as 1 mixes to 0x514E28B7."""
    _expect(_shard_index(0), 0, "shard of app 0")
    _expect(_shard_index(1), 0xB7, "shard of app 1")


def check_shards() -> None:
    """Validate that games are found when Steam split its app info into shards."""
    _write_shards(_steam_dir())
    games = _scan()
    _expect(_names(games), _GAMES, "games")
    _expect({game.developer for game in games}, {"Valve"}, "developers")


def check_single_file() -> None:
    """Validate that games are found with the app info of older Steam clients."""
    _write_single_file(_steam_dir())
    games = _scan()
    _expect(_names(games), _GAMES, "games")
    _expect({game.developer for game in games}, {"Valve"}, "developers")


def check_shards_win() -> None:
    """Validate that shards are used over an empty file left by another tool."""
    root = _steam_dir()
    _write_shards(root)
    (root / "appcache" / "appinfo.vdf").touch()
    _expect(_names(_scan()), _GAMES, "games")


def check_unreadable_app_info() -> None:
    """Validate that missing or damaged app info does not stop the import."""
    everything = {f"steam_{app[0]}" for app in _APPS}

    root = _steam_dir()
    _expect({game.game_id for game in _scan()}, everything, "games without app info")

    (root / "appcache" / "appinfo.vdf").touch()
    _expect({game.game_id for game in _scan()}, everything, "games with an empty file")

    _write_shards(root)
    shard = root / "appcache" / "appinfo" / f"appinfo_{_shard_index(220):02x}.vdf"
    whole = shard.read_bytes()
    for size in range(len(whole)):
        shard.write_bytes(whole[:size])
        _expect(_names(_scan()), _GAMES, f"games with a shard cut to {size} bytes")

    shard.write_bytes(b"+" + whole[1:])
    _expect(_names(_scan()), _GAMES, "games with a shard of an unknown version")


if __name__ == "__main__":
    check_shard_index()
    check_shards()
    check_single_file()
    check_shards_win()
    check_unreadable_app_info()
