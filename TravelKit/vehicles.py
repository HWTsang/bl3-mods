"""Summon the player's current vehicle next to them, out of thin air."""

from __future__ import annotations

import time
import traceback

from mods_base import BaseOption, BoolOption, GroupedOption, KeybindType, get_pc, keybind
from unrealsdk import find_class, logging
from unrealsdk.unreal import IGNORE_STRUCT, UObject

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


def summon(pc: UObject, wanted_index: int | None = None) -> str:
    """
    Spawns `pc`'s current vehicle next to them. Only the host can actually do this.

    Args:
        pc: The player controller to summon for. On a host that may be a client's.
        wanted_index: Which of the player's vehicle presets to take, or None for the one they used last.
    Returns:
        A line for the log saying which vehicle it was.
    """
    ride = gameplay_statics.SpawnObject(find_class("CatchARide"), pc)
    platform = gameplay_statics.SpawnObject(find_class("CatchARidePlatform"), pc)
    ride.CatchARide_Platform1 = platform

    player_loc = pc.Pawn.K2_GetActorLocation()
    player_rot = pc.Pawn.K2_GetActorRotation()

    loadouts = pc.VehicleSpawnerComponent.VehicleLoadouts
    veh_index = pc.CurrentSavegame.VehicleLastLoadoutIndex if wanted_index is None else wanted_index
    if not 0 <= veh_index < len(loadouts):
        veh_index = 0
    car = loadouts[veh_index]

    if "revolver" in str(car.body).lower():
        platform.PlatformSafeZone.K2_SetRelativeLocationAndRotation(player_loc, player_rot, False, IGNORE_STRUCT, True)
        platform.PlatformSmallVehicleSafeZone1.K2_SetRelativeLocationAndRotation(player_loc, player_rot, False, IGNORE_STRUCT, True)
        platform.SmallVehicleSpawnSocket1.K2_SetRelativeLocationAndRotation(player_loc, player_rot, False, IGNORE_STRUCT, True)
    else:
        platform.K2_SetActorLocationAndRotation(player_loc, player_rot, False, IGNORE_STRUCT, True)

    pc.SpawnVehicleFromConfig(pc.Pawn.PlayerBalanceState.GetExperienceLevel(), car, ride)
    return f"vehicle #{veh_index} of {len(loadouts)}, body {car.body}"


def spawn_vehicle() -> None:
    """Summon a vehicle next to whoever pressed the key."""
    global _unanswered
    pc = get_pc(possibly_loading=True)
    if pc is None or not pc.Pawn or not pc.Pawn.PlayerBalanceState:
        lang.log("summon: not in game yet")
        lang.say("not_in_game")
        return

    if networking is None or not networking.transmission.is_client():
        lang.log(f"summoning here: {summon(pc)}")
        lang.say("summoned")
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
lang.name(kb_summon, "召唤载具", "Spawn Vehicle")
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

        try:
            found = summon(client_pc, veh_index)
        except Exception:  # noqa: BLE001
            # What the host can see of a client's vehicle presets has only been guessed at
            lang.log(f"summoning for {name} went wrong: {traceback.format_exc()}")
            logging.error(f"Travel Kit could not summon for a client: {traceback.format_exc()}")
            _client_note(requester, "summon_failed", {})
            return
        lang.log(f"summoned for {name}: {found}")
        # The message is named, not worded: whoever asked reads it in their own language
        _client_note(requester, "summoned", {})

    @networking.targeted.json_message
    def _client_note(key: str, values: dict[str, float]) -> None:
        """Runs on a client: told how the host got on."""
        global _unanswered
        _unanswered = None
        lang.log(f"the host answered: {key}")
        lang.say(key, 4, **values)

    # The mod switches these on and off together with its keybinds
    network_functions: list[networking.NetworkFunction] = [_server_summon, _client_note]

else:
    network_functions = []
