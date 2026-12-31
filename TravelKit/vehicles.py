"""Summon the player's current vehicle next to them, out of thin air."""

from __future__ import annotations

import time
import traceback
from typing import Any, NamedTuple

import unrealsdk
from mods_base import BaseOption, BoolOption, GroupedOption, KeybindType, get_pc, keybind
from unrealsdk import find_class, logging
from unrealsdk.unreal import IGNORE_STRUCT, UObject

try:
    # Not in every version of the sdk; without it a part whose path is needed cannot be loaded
    from unrealsdk.unreal import ZSoftObjectProperty  # type: ignore[attr-defined]
except ImportError:
    ZSoftObjectProperty = None  # type: ignore[assignment, misc]

try:
    import networking  # pyright: ignore[reportMissingImports]
except ImportError:
    # Without it this still works, just not for players who joined somebody else's game
    networking = None

from . import lang

# The spawning itself is Pocket Vehicles, by Yeti, under GPL3
# https://choosealicense.com/licenses/gpl-3.0/
gameplay_statics = find_class("GameplayStatics").ClassDefaultObject

# Seconds after which a request which the host has not answered is not going to be
HOST_ANSWER_TIMEOUT = 5.0

# What a vehicle preset is made of, each kept as a path until the game has resolved it to the
# thing itself
PARTS = ("Body", "Wheel", "Armor", "CoreMod", "GunnerWeapon", "DriverWeapon", "Ornament", "MaterialDecal", "Material")
# The game spawns nothing, and says nothing, from a preset whose vehicle or wheels it has not
# resolved. The other parts are wanted too, but a preset goes without one it cannot have
NEEDED = ("Body", "Wheel")
# How many presets one request may try
TRIES = 3


class Outcome(NamedTuple):
    """How a summon went, in a form which can be sent to another machine."""

    key: str
    """Which message to show."""
    values: dict[str, float]
    """What the message should say."""
    told: str
    """The same for the log."""


_clock = time.monotonic
# When the last request went to the host, if it is still waiting for an answer
_unanswered: float | None = None

_client_summoning = BoolOption(
    identifier="Client Summoning",
    value=True,
    true_text="允许",
    false_text="禁止",
)
lang.label(_client_summoning, "true_text", "允许", "Allow")
lang.label(_client_summoning, "false_text", "禁止", "Disallow")
lang.describe(
    _client_summoning,
    "联机时，客机能不能召唤载具。",
    "In multiplayer, should clients be allowed to summon vehicles.",
)

group = GroupedOption("Vehicles", [_client_summoning])
lang.name(group, "召唤载具", "Vehicles")

# What the mod's entry lists: the settings to remember, and the keys to offer for rebinding
options: list[BaseOption] = [_client_summoning]
keybinds: list[KeybindType] = []


def _part(config: Any, part: str) -> Any:
    """What a preset refers to in one of its parts: the thing when the game has resolved it."""
    return getattr(config, part)


def _path_of(config: Any, part: str) -> str:
    """Where in the game's files the part of a preset sits, or "" when it will not say."""
    if ZSoftObjectProperty is None:
        return ""
    try:
        return str(ZSoftObjectProperty._get_identifier_from(config, part))
    except Exception:  # noqa: BLE001 - a part which is not there has no path either
        return ""


def _load(path: str) -> bool:
    """Have the game load whatever sits at an object path. False when there is nothing there."""
    package = path.split(".", 1)[0]
    try:
        unrealsdk.load_package(package)
    except Exception as error:  # noqa: BLE001
        lang.log(f"      could not load {package}: {error!r}")
        return False
    lang.log(f"      loaded {package}")
    return True


def _prepare(config: Any) -> bool:
    """Have every part of a preset resolved, loading whatever is missing first.

    This is what makes the difference for a client: the host has the client's presets as paths
    only, and has never had reason to load them, so the game turns the preset down. Returns
    whether the preset can be spawned from now.
    """
    ready = True
    for part in PARTS:
        try:
            if _part(config, part) is not None:
                continue
        except Exception:  # noqa: BLE001 - a preset without this part at all
            continue
        path = _path_of(config, part)
        if not path:
            # Plenty of presets simply have nothing in a slot
            continue
        there = _load(path)
        if there:
            # Reading the part after loading it is what makes the game remember it by this preset
            try:
                there = _part(config, part) is not None
            except Exception:  # noqa: BLE001
                there = False
        if not there:
            lang.log(f"   no {part} for this preset here ({path})")
            if part in NEEDED:
                ready = False
    return ready


def _presets_to_try(spawner: Any, wanted: int, count: int) -> list[int]:
    """Which presets to try: the one wanted, then the one used last, then the rest."""
    order = [wanted]
    try:
        order.append(int(spawner.LastUsedVehicleLoadoutIndex))
    except Exception:  # noqa: BLE001 - it is only a second choice
        pass
    order.extend(range(count))
    tried: list[int] = []
    for index in order:
        if 0 <= index < count and index not in tried:
            tried.append(index)
        if len(tried) >= TRIES:
            break
    return tried


def _last_vehicle(spawner: Any) -> str:
    """Which vehicle the game says it spawned last for a player."""
    try:
        return str(spawner.LastVehicleSpawn.PathName)
    except Exception:  # noqa: BLE001 - none yet, or it will not say
        return ""


def _vehicles_in_game() -> int:
    """How many vehicles there are in the game, class default objects left out."""
    return sum(1 for vehicle in unrealsdk.find_all("OakVehicle", exact=False) if vehicle != vehicle.Class.ClassDefaultObject)


def summon(pc: UObject, wanted_index: int | None = None) -> Outcome:
    """
    Spawns one of `pc`'s vehicle presets next to them. Only the host can actually do this.

    Args:
        pc: The player controller to summon for. On a host that may be a client's.
        wanted_index: Which of the player's vehicle presets to take, or None for the one they used last.
    Returns:
        How it went.
    """
    spawner = pc.VehicleSpawnerComponent
    loadouts = spawner.VehicleLoadouts
    wanted = int(pc.CurrentSavegame.VehicleLastLoadoutIndex) if wanted_index is None else int(wanted_index)

    ride = platform = None
    for index in _presets_to_try(spawner, wanted, len(loadouts)):
        car = loadouts[index]
        lang.log(f"   preset #{index}: {getattr(car, 'LoadoutSaveName', '?')}")
        if not _prepare(car):
            continue

        if ride is None:
            # Only once something is about to be spawned from it
            ride = gameplay_statics.SpawnObject(find_class("CatchARide"), pc)
            platform = gameplay_statics.SpawnObject(find_class("CatchARidePlatform"), pc)
            ride.CatchARide_Platform1 = platform

        player_loc = pc.Pawn.K2_GetActorLocation()
        player_rot = pc.Pawn.K2_GetActorRotation()
        if "revolver" in str(car.body).lower():
            platform.PlatformSafeZone.K2_SetRelativeLocationAndRotation(player_loc, player_rot, False, IGNORE_STRUCT, True)
            platform.PlatformSmallVehicleSafeZone1.K2_SetRelativeLocationAndRotation(player_loc, player_rot, False, IGNORE_STRUCT, True)
            platform.SmallVehicleSpawnSocket1.K2_SetRelativeLocationAndRotation(player_loc, player_rot, False, IGNORE_STRUCT, True)
        else:
            platform.K2_SetActorLocationAndRotation(player_loc, player_rot, False, IGNORE_STRUCT, True)

        # The game goes about a spawn at once, so the vehicle it names as the last one tells
        # whether it really did; a preset it turns down leaves no trace
        before = (_last_vehicle(spawner), _vehicles_in_game())
        pc.SpawnVehicleFromConfig(pc.Pawn.PlayerBalanceState.GetExperienceLevel(), car, ride)
        after = (_last_vehicle(spawner), _vehicles_in_game())
        if after[0] and after[0] != before[0]:
            appeared = "by the spawner's last vehicle"
        elif after[1] > before[1]:
            appeared = "by counting vehicles"
        else:
            lang.log(f"   asked for preset #{index}, but no vehicle appeared")
            return Outcome("summon_unverified", {"index": index + 1}, f"unverified, preset #{index}")
        if index == wanted:
            return Outcome("summoned", {"index": index + 1}, f"preset #{index}, {appeared}")
        return Outcome(
            "summon_fallback",
            {"wanted": wanted + 1, "index": index + 1},
            f"preset #{wanted} could not be had, so preset #{index}, {appeared}",
        )

    return Outcome("summon_unloadable", {}, "nothing to summon from: no preset can be loaded here")


def spawn_vehicle() -> None:
    """Summon a vehicle next to whoever pressed the key."""
    global _unanswered
    pc = get_pc(possibly_loading=True)
    if pc is None or not pc.Pawn or not pc.Pawn.PlayerBalanceState:
        lang.log("summon: not in game yet")
        lang.say("not_in_game")
        return

    if networking is None or not networking.transmission.is_client():
        outcome = summon(pc)
        lang.log(f"summoned here: {outcome.told}")
        lang.say(outcome.key, 4, **outcome.values)
        return

    # Somebody else's game: the host has to spawn it, or nobody else will ever see it
    if _unanswered is not None and _clock() - _unanswered > HOST_ANSWER_TIMEOUT:
        # Nothing ever came back, so the host has no way to take this request
        lang.log("   the host never answered the last request")
        lang.say("host_silent_summon", 5)
    _unanswered = _clock()
    veh_index = pc.CurrentSavegame.VehicleLastLoadoutIndex
    lang.log(f"asking the host to summon vehicle #{veh_index}")
    _server_summon(veh_index)


def spawn_keybind() -> None:
    """Summon a vehicle at your feet."""
    try:
        spawn_vehicle()
    except Exception:  # noqa: BLE001
        lang.log(traceback.format_exc())
        lang.say("error", 4)


kb_summon = keybind("Spawn Vehicle", "F6", spawn_keybind)
lang.name(kb_summon, "召唤载具", "Summon Vehicle")
lang.describe(
    kb_summon,
    "在脚下召唤你当前预设的载具。",
    "Summon your current preset vehicle at your feet.",
)
keybinds.append(kb_summon)

if networking is not None:

    @networking.host.json_message
    def _server_summon(veh_index: int) -> None:
        """Runs on the host: summons for whoever pressed the key on a client."""
        requester = _server_summon.sender
        transmission = networking.transmission
        name = transmission.get_player_name(requester)

        if not _client_summoning.value:
            lang.log(f"refused to summon for {name}: client summoning is off")
            _client_note(requester, "summon_refused", {})
            return

        client_pc = transmission.get_player_pc(requester)
        if client_pc is None or not client_pc.Pawn or not client_pc.Pawn.PlayerBalanceState:
            lang.log(f"cannot summon for {name}: no character of theirs is known here")
            _client_note(requester, "no_character", {})
            return

        lang.log(f"{name} asks for vehicle #{veh_index}")
        try:
            outcome = summon(client_pc, veh_index)
        except Exception:  # noqa: BLE001
            # What the host can see of a client's vehicle presets has only been guessed at
            lang.log(f"summoning for {name} went wrong: {traceback.format_exc()}")
            logging.error(f"Travel Kit could not summon for a client: {traceback.format_exc()}")
            _client_note(requester, "summon_failed", {})
            return
        lang.log(f"for {name}: {outcome.told}")
        # The message is named, not worded: whoever asked reads it in their own language
        _client_note(requester, outcome.key, outcome.values)

    @networking.targeted.json_message
    def _client_note(key: str, values: dict[str, float]) -> None:
        """Runs on a client: told how the host got on."""
        global _unanswered
        _unanswered = None
        lang.log(f"the host answered: {key} {values}")
        if key == "summoned" and "index" not in values:
            # Travel Kit 1.0.1 and older on the host: it says "summoned" whatever became of
            # the spawn, and names no preset. The fix for a first summon which never comes
            # is all on the host's side, so the player is told where the trouble is
            lang.log("   the host's Travel Kit is an old one, which does not look after its summons")
            lang.say("summoned_old_host", 7)
            return
        lang.say(key, 4, **values)

    # The mod switches these on and off together with its keybinds
    network_functions: list[networking.NetworkFunction] = [_server_summon, _client_note]

else:
    network_functions = []
