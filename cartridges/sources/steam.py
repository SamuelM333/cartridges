# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: Copyright 2023 Geoffrey Coulaud
# SPDX-FileCopyrightText: Copyright 2022-2026 kramo

import itertools
import logging
import re
import struct
from collections import defaultdict
from collections.abc import Container, Generator, Iterable, Sequence
from contextlib import suppress
from gettext import gettext as _
from os import SEEK_CUR
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple, Self

from gi.repository import Gdk

from cartridges import cover
from cartridges.games import Game

from . import APPLICATION_SUPPORT, DATA, FLATPAK, OPEN, PROGRAM_FILES_X86, location

ID, NAME = "steam", _("Steam")

_DATA_PATHS = (
    Path.home() / ".steam" / "steam",
    DATA / "Steam",
    FLATPAK / "com.valvesoftware.Steam" / "data" / "Steam",
    PROGRAM_FILES_X86 / "Steam",
    APPLICATION_SUPPORT / "Steam",
)

_MANIFEST_INSTALLED_MASK = 4
_RELEVANT_TYPES = "game", "demo", "mod"
_CAPSULE_NAMES = "library_600x900.jpg", "library_capsule.jpg", "capsule_231x87.jpg"
_CAPSULE_KEYS = ("library_assets_full", "library_capsule", "image"), ("small_capsule",)
_APPINFO_MAGIC = b")DV\x07"
_SHARD_MAGIC = b"*DV\x07"
_SHARD_HEADER = struct.Struct("<4s10I")
_SHARD_INDEX_ENTRY = struct.Struct("<4I")
_SHA1_SIZE = 20
_VDF_TYPES = {
    b"\x00": lambda fp, table: dict(_load_binary_vdf(fp, table)),
    b"\x01": lambda fp, _: _read_string(fp),
    b"\x02": lambda fp, _: struct.unpack("<i", fp.read(4))[0],
    b"\x03": lambda fp, _: struct.unpack("<f", fp.read(4))[0],
    b"\x04": lambda fp, _: struct.unpack("<i", fp.read(4))[0],
    b"\x05": lambda fp, _: _read_string(fp, wide=True),
    b"\x06": lambda fp, _: struct.unpack("<i", fp.read(4))[0],
    b"\x07": lambda fp, _: struct.unpack("<Q", fp.read(8))[0],
    b"\x0a": lambda fp, _: struct.unpack("<q", fp.read(8))[0],
}

_logger = logging.getLogger(__name__)


class _App(NamedTuple):
    name: str
    appid: str
    stateflags: str | None = None
    lastplayed: str | None = None

    @classmethod
    def from_manifest(cls, path: Path) -> Self:
        data = path.read_text("utf-8", "replace")
        try:
            return cls(
                *(
                    m.group(1)
                    if (m := re.search(rf'"{field}"\s+"(.*?)"\n', data, re.IGNORECASE))
                    else cls._field_defaults[field]
                    for field in cls._fields
                )
            )
        except KeyError as e:
            raise ValueError from e


class _AppInfo(NamedTuple):
    type: str | None = None
    developer: str | None = None
    capsule: str | None = None

    @classmethod
    def from_vdf(cls, fp: BinaryIO, key_table: Sequence[str]) -> Self:
        try:
            common = dict(_load_binary_vdf(fp, key_table))["appinfo"]["common"]
        except (SyntaxError, TypeError, KeyError, struct.error) as e:
            _logger.debug("Could not read Steam app info: %s", e)
            return cls()

        try:
            developer = ", ".join(
                association["name"]
                for association in common["associations"].values()
                if association.get("type") == "developer"
            )
        # silent-ok: the developer is optional
        except (TypeError, AttributeError, KeyError):
            developer = None

        capsule = None
        for keys in _CAPSULE_KEYS:
            value = common
            with suppress(AttributeError, KeyError):  # silent-ok: art is optional
                for key in keys:
                    value = value.get(key)

                capsule = value.get("english", value.popitem()[1])
                break

        return cls(common.get("type"), developer, capsule)


def get_games() -> Generator[Game]:
    """Installed Steam games."""
    appcache = _data_dir() / "appcache"
    apps = _installed_apps()
    appinfo = _read_appinfo(appcache, apps)

    for appid, app in apps.items():
        type_, developer, capsule = appinfo[appid]
        if type_ and (type_.lower() not in _RELEVANT_TYPES):
            continue

        lastplayed = app.lastplayed
        yield Game(
            executable=f"{OPEN} steam://rungameid/{appid}",
            game_id=f"{ID}_{appid}",
            source=ID,
            last_played=int(lastplayed) if lastplayed and lastplayed.isdigit() else 0,
            name=app.name,
            developer=developer,
            cover=_find_cover(appcache / "librarycache" / appid, capsule),
        )


def _installed_apps() -> dict[str, _App]:
    """Get the apps with a manifest that says they are installed, by app ID."""
    apps: dict[str, _App] = {}
    for manifest in _manifests():
        try:
            app = _App.from_manifest(manifest)
        except ValueError as e:
            _logger.debug("Skipped Steam manifest %s: %s", manifest, e)
            continue

        installed = (
            int(app.stateflags) & _MANIFEST_INSTALLED_MASK
            if app.stateflags and app.stateflags.isdigit()
            else True
        )
        if installed:
            apps.setdefault(app.appid, app)

    return apps


def _data_dir() -> Path:
    return location("steam-location", _DATA_PATHS)


def _library_folders() -> Generator[Path]:
    vdf = _data_dir() / "steamapps" / "libraryfolders.vdf"
    return (
        steamapps
        for folder in re.findall(
            r'"path"\s+"(.*?)"\n',
            vdf.read_text("utf-8", "replace"),
            re.IGNORECASE,
        )
        if (steamapps := Path(folder) / "steamapps").is_dir()
    )


def _manifests() -> Generator[Path]:
    return (
        manifest
        for folder in _library_folders()
        for manifest in folder.glob("appmanifest_*.acf")
        if manifest.is_file()
    )


def _read_appinfo(appcache: Path, appids: Iterable[str]) -> defaultdict[str, _AppInfo]:
    """Read what Steam knows about `appids` from its `appcache` directory.

    Steam clients since late 2026 split the data into shards in `appinfo/`. Older
    ones have a single `appinfo.vdf`. The games are still worth importing without
    this data, so a file that cannot be read is logged and never raised.
    """
    appinfo: defaultdict[str, _AppInfo] = defaultdict(_AppInfo)

    if (shards := appcache / "appinfo").is_dir():
        by_shard: defaultdict[int, set[str]] = defaultdict(set)
        for appid in appids:
            if appid.isdecimal():
                by_shard[_shard_index(int(appid))].add(appid)

        for index, wanted in by_shard.items():
            path = shards / f"appinfo_{index:02x}.vdf"
            try:
                with path.open("rb") as fp:
                    appinfo.update(_parse_appinfo_shard(fp, wanted))
            except (OSError, SyntaxError, struct.error) as e:
                _logger.warning("Could not read Steam app info from %s: %r", path, e)

        return appinfo

    path = appcache / "appinfo.vdf"
    try:
        with path.open("rb") as fp:
            appinfo.update(_parse_appinfo_vdf(fp))
    except (OSError, SyntaxError, struct.error) as e:
        _logger.warning("Could not read Steam app info from %s: %r", path, e)

    return appinfo


def _shard_index(appid: int) -> int:
    """Get the shard Steam keeps `appid` in: the low byte of its MurmurHash3 mix."""
    h = appid & 0xFFFFFFFF
    h ^= h >> 16
    h = h * 0x85EBCA6B & 0xFFFFFFFF
    h ^= h >> 13
    h = h * 0xC2B2AE35 & 0xFFFFFFFF
    h ^= h >> 16
    return h & 0xFF


def _parse_appinfo_shard(
    fp: BinaryIO, appids: Container[str]
) -> Generator[tuple[str, _AppInfo]]:
    """Read `appids` from a shard: a header, an index, a string table, and the data.

    The format is documented at https://github.com/xPaw/SteamAppInfo.
    """
    (
        magic,
        _universe,
        _shard,
        _shards,
        app_count,
        index_size,
        _strings,
        table_size,
        *_,
    ) = _SHARD_HEADER.unpack(fp.read(_SHARD_HEADER.size))
    if magic != _SHARD_MAGIC:
        msg = f"unknown magic number {magic!r}"
        raise SyntaxError(msg)

    index = fp.read(index_size)
    table = tuple(
        string.decode("utf-8", "replace") for string in fp.read(table_size).split(b"\0")
    )
    data_start = fp.tell()

    position = 0
    for _ in range(app_count):
        appid, offset, _size, summary_size = _SHARD_INDEX_ENTRY.unpack_from(
            index, position
        )
        position += _SHARD_INDEX_ENTRY.size + summary_size
        if str(appid) in appids:
            fp.seek(data_start + offset + _SHA1_SIZE)
            yield str(appid), _AppInfo.from_vdf(fp, table)


def _parse_appinfo_vdf(fp: BinaryIO) -> Generator[tuple[str, _AppInfo]]:
    if fp.read(4) != _APPINFO_MAGIC:
        _logger.warning("Magic number mismatch, parsing appinfo.vdf will likely fail.")

    fp.seek(4, SEEK_CUR)
    table_offset = struct.unpack("q", fp.read(8))[0]
    offset = fp.tell()
    fp.seek(table_offset)
    table = tuple(_read_string(fp) for _ in range(struct.unpack("<I", fp.read(4))[0]))

    fp.seek(offset)
    while appid := struct.unpack("<I", fp.read(4))[0]:
        fp.seek(64, SEEK_CUR)
        yield str(appid), _AppInfo.from_vdf(fp, table)


def _load_binary_vdf(
    fp: BinaryIO, key_table: Sequence[str]
) -> Generator[tuple[str, Any]]:
    for type_ in iter(lambda: fp.read(1), b"\x08"):
        try:
            key = key_table[struct.unpack("<i", fp.read(4))[0]]
            yield key, _VDF_TYPES[type_](fp, key_table)
        except (IndexError, KeyError) as e:
            raise SyntaxError from e


def _read_string(fp: BinaryIO, *, wide: bool = False) -> str:
    size, encoding = (2, "utf-16") if wide else (1, "utf-8")

    string = b""
    for char in iter(lambda: fp.read(size), b"\x00" * size):
        if char == b"":
            raise SyntaxError

        string += char

    return string.decode(encoding, "replace")


def _find_cover(path: Path, capsule: str | None = None) -> Gdk.Paintable | None:
    paths = [*itertools.chain.from_iterable(path.rglob(p) for p in _CAPSULE_NAMES)]
    if capsule:
        paths.insert(0, path / capsule)

    for p in paths:
        if c := cover.at_path(p):
            return c

    return None
