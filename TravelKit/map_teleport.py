"""Teleport to the custom waypoint on the map, whether hosting a game or having joined one."""

from __future__ import annotations

import time
import traceback

import unrealsdk
from keybinds import deregister_keybind, register_keybind
from mods_base import (
    BaseOption,
    BoolOption,
    EInputEvent,
    GroupedOption,
    KeybindType,
    get_pc,
    keybind,
)
from unrealsdk import logging
from unrealsdk.hooks import Block
from unrealsdk.unreal import IGNORE_STRUCT, UObject, WrappedStruct

try:
    import networking  # pyright: ignore[reportMissingImports]
except ImportError:
    # Without it this still works, just not for players who joined somebody else's game
    networking = None

from . import lang

# How far down to search for a floor under the waypoint
FLOOR_SWEEP = 3000.0
# The 3d map's height can be quite far off the real level, so the floor is searched from a few
# different starting heights around it
PROBE_LIFTS = (60.0, 0.0, 150.0, -150.0, -400.0, -900.0)
# Small gap between the character's feet and the floor, so it does not start embedded in it
GROUND_GAP = 1.0

# Seconds after which a request which the host has not answered is not going to be
HOST_ANSWER_TIMEOUT = 5.0

_clock = time.monotonic
# When the last request went to the host, if it is still waiting for an answer
_unanswered: float | None = None

_client_teleporting = BoolOption(
    identifier="Client Teleporting",
    value=True,
    true_text="允许",
    false_text="禁止",
)
lang.label(_client_teleporting, "true_text", "允许", "Allow")
lang.label(_client_teleporting, "false_text", "禁止", "Disallow")
lang.describe(
    _client_teleporting,
    "联机时，客机能不能传送到他们自己地图上的图钉。",
    "In multiplayer, should clients be allowed to teleport to the waypoint on their own map.",
)

group = GroupedOption("Map Teleport", [_client_teleporting])
lang.name(group, "地图传送", "Map Teleport")

# What the mod's entry lists: the settings to remember, and the keys to offer for rebinding
options: list[BaseOption] = [_client_teleporting]
keybinds: list[KeybindType] = []


def vector(x: float, y: float, z: float) -> WrappedStruct:
    """Make a python owned vector, so that we never hand game memory back to the game."""
    return unrealsdk.make_struct("Vector", X=x, Y=y, Z=z)


def is_set(location: WrappedStruct) -> bool:
    """Check whether a waypoint location actually holds a position."""
    return bool(location.X or location.Y or location.Z)


def get_waypoint() -> WrappedStruct | None:
    """Get the world position of the custom waypoint the player placed on the map.

    The height of this position comes from the 3d map mesh, and may not match the real level, so
    only x/y should be trusted - see `find_floor`.
    """
    # The hud's minimap widget keeps a copy of the waypoint, which is available whenever in game
    for widget in unrealsdk.find_all("GFxMinimapWidget", exact=False):
        if widget == widget.Class.ClassDefaultObject:
            continue
        try:
            location = widget.CustomWaypointIconData.IconLocation
        except Exception:  # noqa: BLE001 - a widget may be mid teardown
            continue
        if is_set(location):
            return vector(location.X, location.Y, location.Z)

    # Otherwise fall back to the icon the zone map actor spawned for it
    for viewer in unrealsdk.find_all("ZoneMapViewer", exact=False):
        if viewer == viewer.Class.ClassDefaultObject or viewer.CurrentWaypointPOI is None:
            continue
        try:
            location = viewer.CurrentWaypointPOI.POIEntry.PointOfInterestTransform.Translation
        except Exception:  # noqa: BLE001
            continue
        if is_set(location):
            return vector(location.X, location.Y, location.Z)

    return None


def find_floor(pawn: UObject, x: float, y: float, z: float) -> float | None:
    """Find the height of the walkable floor under a position, or None if there is none.

    Uses the character's own floor detection - the same one which decides where it can stand - so
    that slopes, props and non blocking trigger volumes are all handled the same way as normal
    movement would.
    """
    movement = pawn.CharacterMovement
    half_height = pawn.CapsuleComponent.CapsuleHalfHeight
    radius = pawn.CapsuleComponent.CapsuleRadius

    for lift in PROBE_LIFTS:
        # The capsule centre such that the character's feet start `lift` above the given height
        probe = vector(x, y, z + half_height + lift)
        floor = movement.K2_ComputeFloorDist(probe, 45.0, FLOOR_SWEEP, radius, IGNORE_STRUCT)[-1]
        if floor.bBlockingHit and floor.bWalkableFloor:
            return floor.HitResult.ImpactPoint.Z

    return None


def is_zone_map_showing() -> bool:
    """Check whether the player currently has the zone map open."""
    for viewer in unrealsdk.find_all("ZoneMapViewer", exact=False):
        try:
            if viewer != viewer.Class.ClassDefaultObject and viewer.bShowingZoneMap:
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def move_pc(pc: UObject | None, waypoint: WrappedStruct) -> tuple[str, dict[str, float]]:
    """Move a player's character to a waypoint. Returns which message to show them, with what."""
    if pc is None or pc.Pawn is None:
        lang.log("   no character to move")
        return "no_character", {}
    pawn = pc.Pawn

    if not hasattr(pawn, "CharacterMovement"):
        # Not a character (a vehicle for example), no floor detection to lean on
        lang.log("   no character movement, teleporting without a floor search")
        height = waypoint.Z + 100.0
    else:
        floor = find_floor(pawn, waypoint.X, waypoint.Y, waypoint.Z)
        if floor is None:
            lang.log("   no walkable floor found under it")
            return "no_floor", {}
        lang.log(f"   floor at Z={floor:.0f}, teleporting")
        height = floor + GROUND_GAP

    target = vector(waypoint.X, waypoint.Y, height)
    if hasattr(pawn, "CapsuleComponent"):
        # Positions are the centre of the character, so lift it by half its height
        target.Z += pawn.CapsuleComponent.CapsuleHalfHeight

    pawn.K2_TeleportTo(target, pawn.K2_GetActorRotation())
    return "teleported", {"x": waypoint.X, "y": waypoint.Y}


def teleport_to_waypoint() -> None:
    """Teleport the player to the custom waypoint on the map."""
    global _unanswered
    pc = get_pc(possibly_loading=True)
    if pc is None or pc.Pawn is None:
        lang.log("teleport: not in game yet")
        lang.say("not_in_game")
        return

    waypoint = get_waypoint()
    if waypoint is None:
        lang.log("teleport: no waypoint on the map")
        lang.say("no_waypoint")
        return
    lang.log(f"teleport: waypoint ({waypoint.X:.0f}, {waypoint.Y:.0f}, {waypoint.Z:.0f})")

    if networking is not None and networking.transmission.is_client():
        # A client cannot decide where their own character is, the host has to be the one to move it
        if _unanswered is not None and _clock() - _unanswered > HOST_ANSWER_TIMEOUT:
            # Nothing ever came back, so the host has no way to take this request
            lang.log("   the host never answered the last request")
            lang.say("host_silent_teleport", 5)
        _unanswered = _clock()
        lang.log("   joined somebody else's game: asking the host to do it")
        _host_teleport(waypoint.X, waypoint.Y, waypoint.Z)
        return

    key, values = move_pc(pc, waypoint)
    lang.say(key, 3, **values)


def teleport_keybind() -> None:
    """Teleport to the custom waypoint on the map."""
    try:
        teleport_to_waypoint()
    except Exception:  # noqa: BLE001
        lang.log(traceback.format_exc())
        lang.say("error", 4)


kb_teleport = keybind("Teleport to Waypoint", "F7", teleport_keybind)
lang.name(kb_teleport, "传送到图钉", "Teleport to Waypoint")
lang.describe(
    kb_teleport,
    "传送到你在地图上放置的图钉，地图开着也能按。",
    "Teleport to the waypoint you placed on the map. Works while the map is open.",
)
keybinds.append(kb_teleport)

if networking is not None:

    @networking.host.json_message
    def _host_teleport(x: float, y: float, z: float) -> None:
        """Runs on the host: moves whoever asked to the waypoint on their own map."""
        sender = _host_teleport.sender
        name = networking.transmission.get_player_name(sender)
        lang.log(f"request from {name}: waypoint ({x:.0f}, {y:.0f}, {z:.0f})")

        if not _client_teleporting.value:
            lang.log("   refused: client teleporting is off")
            _teleport_reply(sender, "teleport_refused", {})
            return

        key, values = move_pc(networking.transmission.get_player_pc(sender), vector(x, y, z))
        # The message is named, not worded: whoever asked reads it in their own language
        _teleport_reply(sender, key, values)

    @networking.targeted.json_message
    def _teleport_reply(key: str, values: dict[str, float]) -> None:
        """Runs on whoever asked: told how their teleport went."""
        global _unanswered
        _unanswered = None
        lang.log(f"the host answered: {key} {values}")
        lang.say(key, 3, **values)

    # The mod switches these on and off together with its keybinds
    network_functions: list[networking.NetworkFunction] = [_host_teleport, _teleport_reply]

else:
    network_functions = []

_menu_handle = None


def menu_keybind(key: str) -> type[Block] | None:
    """Gets every key pressed while a menu has the input.

    Mod keybinds only trigger during gameplay, so this is what makes the key work while the map
    itself is open - which is the natural moment to want to teleport to a waypoint.
    """
    if key != kb_teleport.key:
        return None

    showing = is_zone_map_showing()
    lang.log(f"menu key: {key} | zone map showing: {showing}")
    if not showing:
        # Somewhere else in the menus, leave the key alone
        return None

    teleport_keybind()
    # Consume the key, so the gameplay keybind does not fire for it as well
    return Block


def on_enable() -> None:
    """Called when the mod gets enabled."""
    global _menu_handle

    lang.log("map teleport enabled")
    if _menu_handle is not None:
        return
    try:
        _menu_handle = register_keybind(None, EInputEvent.IE_Pressed, False, menu_keybind)
        lang.log("menu keybind registered")
    except Exception:  # noqa: BLE001 - never let this break the regular keybind
        lang.log("menu keybind could not be registered: " + traceback.format_exc())


def on_disable() -> None:
    """Called when the mod gets disabled."""
    global _menu_handle

    if _menu_handle is not None:
        deregister_keybind(_menu_handle)
        _menu_handle = None
    lang.log("map teleport disabled")
