"""The few things every part of this mod needs from the game."""

from __future__ import annotations

from typing import Any

from mods_base import get_pc


def local_pc() -> Any:
    """The controller of whoever is at this keyboard."""
    return get_pc()


def character_of(pc: Any) -> Any | None:
    """Get the character a controller is playing, or None while it is playing none.

    On a host this works for the other players' controllers too; on a client it does not, only
    the host has those.
    """
    if pc is None:
        return None
    try:
        character = pc.OakCharacter
    except Exception:  # noqa: BLE001 - the field is missing altogether before a character is chosen
        return None
    # While a character loads, or a cutscene swaps it for a stand in, the pawn is not there to
    # be changed underneath it
    if character is None or pc.Pawn is None:
        return None
    return character


def local_character() -> Any | None:
    """The character whoever is at this keyboard is playing, or None while not in game."""
    return character_of(get_pc(possibly_loading=True))
