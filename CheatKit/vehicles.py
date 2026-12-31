"""Every vehicle and every vehicle part unlocked at once: what the story and its rewards would
hand out one at a time at the Catch-A-Ride."""

from __future__ import annotations

from typing import Any

from mods_base import BaseOption, ButtonOption, GroupedOption, KeybindType

from . import feedback, lang

# What is given back when the game would not say how many there are
UNCOUNTED = -1


def _field(obj: Any, name: str) -> Any:
    """A field of a game object, or None should the game not give it."""
    try:
        return getattr(obj, name)
    except Exception:  # noqa: BLE001
        return None


def _length(*lists: Any) -> int:
    """How long the first of some lists the game will tell the length of is, or `UNCOUNTED`."""
    for thing in lists:
        try:
            return len(thing)
        except Exception:  # noqa: BLE001
            continue
    return UNCOUNTED


def _total(spawner: Any) -> int:
    """How many kinds of vehicle the game has, or `UNCOUNTED`."""
    try:
        return int(spawner.GetTotalNumVehicles())
    except Exception:  # noqa: BLE001
        return UNCOUNTED


def read(pc: Any) -> tuple[int, int, int]:
    """How many vehicles and parts a player has unlocked, and how many vehicles there are.

    The spawner component's lists are read first, for they are what the game goes by; the
    save's are fallen back upon. Wheels are kept apart from the other parts, so they are added.
    Anything which cannot be read is `UNCOUNTED`.
    """
    spawner, save = _field(pc, "VehicleSpawnerComponent"), _field(pc, "CurrentSavegame")
    vehicles = _length(_field(spawner, "VehiclesUnlocked"), _field(save, "VehiclesUnlockedData"))
    parts = _length(_field(spawner, "PartsUnlocked"), _field(save, "VehiclePartsUnlocked"))
    if parts != UNCOUNTED:
        parts += max(_length(_field(spawner, "WheelsUnlocked")), 0)
    return vehicles, parts, _total(spawner)


def unlock(pc: Any) -> tuple[str, int, int, int]:
    """Unlock every vehicle and every part for a player.

    Returns which message that amounts to, and the counts it should name: vehicles unlocked,
    parts unlocked, vehicles there are.

    The game takes this from whichever player made it, hosting a game or having joined one
    alike. The first call is a server function, done on the host's copy of the character; the
    second is the one the game then sends on to the player's own game, where the save is, made
    here as well so that it does not depend on the first being passed on. Doing it twice
    changes nothing the second time.
    """
    vehicles, parts, total = read(pc)
    pc.UnlockAllVehiclesAndParts()
    pc.ClientUnlockAllVehiclesAndParts()
    now_vehicles, now_parts, _ = read(pc)
    lang.log(f"vehicles unlocked {vehicles}/{total}, parts {parts} -> vehicles {now_vehicles}/{total}, parts {now_parts}")

    if now_vehicles == UNCOUNTED or now_parts == UNCOUNTED:
        return "vehicles_unknown", 0, 0, 0
    if now_vehicles == vehicles and now_parts == parts:
        if total != UNCOUNTED and now_vehicles >= total:
            return "vehicles_already", now_vehicles, now_parts, total
        return "vehicles_unchanged", now_vehicles, now_parts, total
    return "vehicles_unlocked", now_vehicles, now_parts, total


def _message(key: str, vehicles: int, parts: int, total: int) -> str:
    return lang.text(key, vehicles=vehicles, parts=parts, total="?" if total == UNCOUNTED else total)


def _unlock_all(pc: Any, _character: Any, report: feedback.Report) -> None:
    """Ask first, then unlock every vehicle and every part."""
    vehicles, parts, total = read(pc)
    if total != UNCOUNTED and vehicles >= total:
        # Nothing left to unlock, so there is nothing to ask about
        report(_message("vehicles_already", vehicles, parts, total))
        return

    def confirmed() -> None:
        key, vehicles, parts, total = unlock(pc)
        lang.log(f"vehicles: {key}")
        report(_message(key, vehicles, parts, total))

    feedback.ask(lang.text("vehicles"), lang.text("vehicles_question"), lang.text("confirm_vehicles"), confirmed, report)


_unlock_button = ButtonOption(
    identifier="Unlock Vehicles",
    on_press=lambda _option: feedback.run(feedback.in_menu, _unlock_all),
)
lang.name(_unlock_button, "解锁全部载具和部件", "Unlock Every Vehicle and Part")
lang.describe(
    _unlock_button,
    "解锁游戏里的全部载具和它们的全部部件（车型、护甲、核心模组、武器、装饰、涂装），会先问你一次。"
    "联机当客机时也能用，不需要主机装本模组。它会存进存档，撤不回来。",
    "Unlocks every vehicle in the game and every part for them - bodies, armour, core mods,"
    " weapons, ornaments, paint - after asking first. Works having joined somebody else's game"
    " as well; the host does not need this mod. This is saved with your character and cannot be"
    " taken back.",
)

group = GroupedOption("Vehicles", [_unlock_button])
lang.name(group, "载具", "Vehicles")

# What the mod's entry lists. Nothing to ask of the host: the game carries the request itself
options: list[BaseOption] = []
keybinds: list[KeybindType] = []
network_functions: list = []
