# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: Copyright 2026 samuelm333

"""Test hat D-pad navigation and that input is ignored in the background."""

import importlib
import sys
import types
from pathlib import Path
from typing import Any

import gi

gi.require_versions({"Gtk": "4.0", "Adw": "1", "Manette": "0.2"})

from gi.repository import Gtk

# Importing the real `cartridges` package needs the meson-generated `config.py`
# and compiled resources, so stub it with only what `gamepads` uses.
_package = types.ModuleType("cartridges")
_package.__path__ = [str(Path(__file__).resolve().parents[1] / "cartridges")]
sys.modules["cartridges"] = _package
sys.modules["cartridges.ui"] = types.ModuleType("cartridges.ui")
for _name, _class in (
    ("collection_details", "CollectionDetails"),
    ("game_item", "GameItem"),
):
    _module = types.ModuleType(f"cartridges.ui.{_name}")
    setattr(_module, _class, type(_class, (), {}))
    sys.modules[_module.__name__] = _module

gamepads = importlib.import_module("cartridges.gamepads")

_HAT_X = 16
_HAT_Y = 17


# `Any` because the tests replace private methods and `window` with stand-ins.
def _gamepad(*, active: bool = True) -> Any:  # noqa: ANN401
    gamepad = gamepads.Gamepad()
    gamepad.window = types.SimpleNamespace(
        props=types.SimpleNamespace(is_active=active)
    )
    return gamepad


def _moves(*events: tuple[int, int], active: bool = True) -> list[Gtk.DirectionType]:
    """Return the directions moved in after sending hat `events`."""
    gamepad = _gamepad(active=active)
    moves: list[Gtk.DirectionType] = []
    gamepad._move_horizontally = moves.append  # noqa: SLF001
    gamepad._move_vertically = moves.append  # noqa: SLF001
    for axis, value in events:
        event = types.SimpleNamespace(get_hat=lambda a=axis, v=value: (True, a, v))
        gamepad._on_hat_axis_event(None, event)  # noqa: SLF001
    return moves


def _expect(actual: object, expected: object, what: str) -> None:
    if actual != expected:
        msg = f"Expected {what} to be {expected!r}, got {actual!r}"
        raise AssertionError(msg)


def check_directions() -> None:
    """Validate that each hat direction moves the focus the same way."""
    _expect(_moves((_HAT_X, -1)), [Gtk.DirectionType.LEFT], "left")
    _expect(_moves((_HAT_X, 1)), [Gtk.DirectionType.RIGHT], "right")
    _expect(_moves((_HAT_Y, -1)), [Gtk.DirectionType.UP], "up")
    _expect(_moves((_HAT_Y, 1)), [Gtk.DirectionType.DOWN], "down")


def check_release() -> None:
    """Validate that releasing the D-pad does not move the focus."""
    _expect(
        _moves((_HAT_X, 1), (_HAT_X, 0), (_HAT_X, 1), (_HAT_X, 0)),
        [Gtk.DirectionType.RIGHT] * 2,
        "two presses",
    )
    _expect(_moves((_HAT_Y, 0)), [], "release")


def check_inactive_window() -> None:
    """Validate that no input is handled while another window has focus."""
    _expect(_moves((_HAT_X, 1), active=False), [], "hat in the background")

    for active, expected in ((True, ["activate", "move"]), (False, [])):
        gamepad = _gamepad(active=active)
        calls: list[str] = []
        gamepad._on_activate_button_pressed = lambda c=calls: c.append("activate")  # noqa: SLF001
        gamepad._move_horizontally = lambda _, c=calls: c.append("move")  # noqa: SLF001
        button = types.SimpleNamespace(get_button=lambda: (True, 304))
        gamepad._on_button_press_event(None, button)  # noqa: SLF001
        stick = types.SimpleNamespace(get_absolute=lambda: (True, 0, 1.0))
        gamepad._on_analog_axis_event(None, stick)  # noqa: SLF001
        _expect(calls, expected, f"input with active={active}")


if __name__ == "__main__":
    check_directions()
    check_release()
    check_inactive_window()
    print("All gamepad tests passed.")  # noqa: T201
