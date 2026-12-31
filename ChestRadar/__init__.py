"""Chest Radar for Borderlands 3.

Marks every red chest - the kind that can drop legendaries - on the minimap and the zone
map, for as long as it is loaded and not opened yet.

    cr_status            writes what the radar sees right now to a report
    cr_scan              gives every red chest in reach its icon
    cr_probe             writes a report on the current level to disk
    cr_dump <path>...    appends a property dump of the given objects

How it works, as read from the executable: the game draws map icons from
`OakMinimapIconComponent`s. A component which is tracking is in the tracker's list, and the
zone map viewer (subscribed to the tracker) shows it on the minimap, and on the zone map if
the component's icon type is in the viewer's `DynamicMapPOITypes`. The game has an icon type
for red chests already, `POI_RedChest`, so each chest gets a component of its own using it.

When it looks round. A hook only goes off when a function runs through its script entry, as
Blueprint events do (`OnIStateInteractive`, `ReceiveBeginPlay`); the zone map's own
functions are called straight from the engine, so 0.2.0's hooks on them never went off, and
it marked nothing. Now: a chest becoming usable is marked there and then, every actor
beginning play (a level streaming in, a level loading) looks round at most every few seconds,
and the game's own timer (`K2_SetTimer`) is set to call a parameter-less function on a
component made for the purpose, hooked here, as a steady heartbeat.

Where it looks: a map is a folder of worlds - the one the game says it is in, and the layers
streamed round it (a vault has its cathedral and its dynamic part, Sanctuary its mission) -
and a red chest is as likely in a layer as in the main world, so all of them are looked at.

When an icon comes off: the game says a chest was used (`OnUsedBy`) or is no longer usable
(`OnIStateNonInteractive`), and its icon comes off at once; the chest is held as used for the
rest of the map, whatever its interactive state reads - in the game a chest still read
interactive seconds after being opened, and 0.3.2, going by that state alone, marked it afresh
at the next look round. The game saying it is usable again lets it be marked once more.

How an icon is given: read from the game's executable, `SetTracking` is the way in, and it
does nothing unless the component is marked as in control (`bIsInControl`), which the game
does for its own components only, in `SetupTargetting`. `UpdateTracking` adds nothing: a
component already in the tracker it has the map told of once more. Up to 0.3.1 the radar
wrote the tracking flag and called that, so no icon ever reached the tracker - what was taken
for the tracker letting go of icons was their never having been given. Every look round still
checks the tracker, and has any icon it should find out of it begin again, up to a few times
per chest; the map's own handlers are watched, that the log may show what the map hears.
"""

import time
from argparse import Namespace
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from typing import Any, TextIO

import unrealsdk
from mods_base import ENGINE, SETTINGS_DIR, build_mod, command, hook
from unrealsdk.hooks import Block, Type, add_hook, remove_hook
from unrealsdk.unreal import BoundFunction, UObject, WrappedArray, WrappedStruct

try:
    from ui_utils import show_hud_message
except ImportError:  # pyright: ignore[reportMissingImports]
    show_hud_message = None

# Placed red chest blueprints are named like `BPIO_Lootable_Atlas_RedChest_C`,
# `BPIO_Lootable_COV_RedCrate_C` or `BPIO_Hib_Lootable_PortalChest_C`; failing that, what
# they drop is defined by a `LootDef_..._RedChest`
RED_CHEST_MARKERS = ("redchest", "redcrate", "portalchest")
# The game's own map icon type for red chests, a package until it is needed
POI_PACKAGE = "/Game/GameData/ZoneMap/POI_Types/POI_RedChest"
ICON_CLASS = "OakMinimapIconComponent"
ICON_NAME = "ChestRadarIcon"
# How often to look round while playing, for chests which arrived without a word
SCAN_SECONDS = 5.0
# The game's timer calls this function on a component made for the purpose. The icon
# component class has it for the game's own retries; it takes no parameters, so the timer's
# bare call is safe to take over
CLOCK_NAME = "ChestRadarClock"
CLOCK_FUNCTION = "DelayedUpdateIsTracking"
# The engine's script library its timer functions live on, called on the class's default object
TIMER_LIBRARY = "KismetSystemLibrary"
# The zone map's own handlers, told of every component which begins or ends tracking: watched,
# to see which of the radar's icons the map hears of. Their blueprint is only in the game
# once a level is
WATCH_ID = "chestradar.watch"
WATCHED = ("OnMinimapIconComponentBeginTracking", "OnMinimapIconComponentEndTracking")
NATIVE_VIEWER = "/Script/OakGame.ZoneMapViewer"

REPORT_DIR = SETTINGS_DIR / "ChestRadar"
DIAG_LOG = REPORT_DIR / "diag.log"

# Caps so a busy level can't produce an unreadable report
MAX_LISTED = 80
MAX_RED_DUMPS = 12
MAX_ICON_DUMPS = 4
MAX_ARRAY_ENTRIES = 12


def _get(obj: Any, name: str) -> Any:
    """getattr that never raises - unreadable fields come back as a marker."""
    try:
        return getattr(obj, name)
    except Exception as ex:  # noqa: BLE001
        return f"<unreadable {type(ex).__name__}>"


def _path(obj: Any) -> str:
    """The full path of an object, or a placeholder if it can't be read."""
    if obj is None:
        return "None"
    try:
        return obj._path_name()
    except Exception:  # noqa: BLE001
        return str(obj)


def _fmt(val: Any) -> str:
    return _path(val) if isinstance(val, UObject) else repr(val)


def _class_chain(obj: Any) -> str:
    """The class of an object and its superclasses, most derived first."""
    chain: list[str] = []
    cls = _get(obj, "Class")
    while isinstance(cls, UObject) and len(chain) < 12:
        chain.append(str(_get(cls, "Name")))
        cls = _get(cls, "SuperStruct")
        if not isinstance(cls, UObject):
            cls = _get(cls, "SuperClass")
    return " -> ".join(chain)


def _location(actor: UObject) -> str:
    try:
        loc = actor.K2_GetActorLocation()
        return f"({loc.X:.0f}, {loc.Y:.0f}, {loc.Z:.0f})"
    except Exception as ex:  # noqa: BLE001
        return f"<unreadable {type(ex).__name__}>"


def _log(message: str) -> None:
    """Append a line to sdk_mods/settings/ChestRadar/diag.log. Never raises."""
    try:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        with open(DIAG_LOG, "a", encoding="utf-8") as out:
            out.write(f"{datetime.now():%H:%M:%S} {message}\n")
    except OSError:
        pass


# --- reading the game


def _current_world() -> UObject | None:
    world = _get(_get(ENGINE, "GameViewport"), "World")
    return world if isinstance(world, UObject) else None


def _where() -> tuple[UObject | None, str]:
    """The world the game is in right now, and its path ('' if there is none)."""
    world = _current_world()
    return world, (_path(world) if world is not None else "")


def _is_cdo(obj: UObject) -> bool:
    """Whether an object is its class's default object - find_all hands these out too."""
    try:
        return obj == obj.Class.ClassDefaultObject
    except Exception:  # noqa: BLE001
        return False


def _in_world(obj: UObject, world_path: str) -> bool:
    """Whether an object lives in the given world - levels are its outers."""
    if not world_path:
        return False
    outer = _get(obj, "Outer")
    for _ in range(16):
        if not isinstance(outer, UObject):
            return False
        if _path(outer) == world_path:
            return True
        outer = _get(outer, "Outer")
    return False


def _map_folder(world_path: str) -> str:
    """The folder a world lies in: `/Game/Maps/Zone_3/DesertVault/Desertvault_P` is in
    `/Game/Maps/Zone_3/DesertVault`, with its cathedral and its dynamic part."""
    package = world_path.split(":", 1)[0].rsplit(".", 1)[0]
    return package.rsplit("/", 1)[0] if "/" in package else ""


def _map_of(obj: UObject) -> str:
    """The folder of the world an object lives in, found through its outers. '' if it is in none."""
    outer = _get(obj, "Outer")
    for _ in range(16):
        if not isinstance(outer, UObject):
            return ""
        path = _path(outer)
        if ":" in path:
            return _map_folder(path)
        if path.startswith("/Game/Maps/") or str(_get(_get(outer, "Class"), "Name")).lower() == "world":
            return _map_folder(path)
        outer = _get(outer, "Outer")
    return ""


def _map_list(cls: str, world_path: str) -> list[UObject]:
    """Every instance of a class (subclasses included) in the map the given world is the main
    world of: that world and the layers about it."""
    folder = _map_folder(world_path)
    return [obj for obj in unrealsdk.find_all(cls, exact=False) if not _is_cdo(obj) and _map_of(obj) == folder]


def _in_world_list(cls: str, world_path: str) -> list[UObject]:
    """All instances of a class (subclasses included) living in the given world."""
    return [obj for obj in unrealsdk.find_all(cls, exact=False) if _in_world(obj, world_path)]


def _alive(actor: Any) -> bool:
    """Whether an actor is still there to be worked on."""
    try:
        return not actor.IsActorBeingDestroyed()
    except Exception:  # noqa: BLE001 - gone, and the sdk lets go of it
        return False


def _is_red_chest(actor: UObject) -> bool:
    name = str(_get(_get(actor, "Class"), "Name")).lower()
    if any(marker in name for marker in RED_CHEST_MARKERS):
        return True
    loot = _get(actor, "LootDefinition")
    return isinstance(loot, UObject) and "redchest" in _path(loot).lower()


def _is_opened(chest: UObject) -> bool:
    """Whether the game says a chest can no longer be used. Unknown counts as opened."""
    state = _get(chest, "CurrentInteractiveState")
    # The sdk gives states as enum members, whose str is only a number: go by the name
    name = getattr(state, "name", None)
    if isinstance(name, str):
        return name != "Interactive"
    text = repr(state)
    return "Interactive" not in text or "NonInteractive" in text


# --- giving chests their icons


# The world the marked chests are in; another one means they are all gone
_world_path: str | None = None
# Each marked chest, by path: the chest and the icon component given to it
_marked: dict[str, tuple[UObject, UObject]] = {}
_poi: UObject | None = None
# The current world's zone map viewer, found once per world
_viewer: UObject | None = None
_zone_map_ready_for: UObject | None = None
# Icons began tracking while there was no viewer to see it: the map has to have them begin again
_zone_map_missed = False
_tracked_type: Any = None
_last_scan = 0.0
# How many looks round the current world has had; the first is written up in full
_looks = 0
# The component the game's timer calls, the library its timer functions are on, and whether
# the game has refused to set that timer (then there is no asking again)
_timer_target: UObject | None = None
_library: UObject | None = None
_timer_refused = False
# The zone map's handlers under watch, by where the engine keeps them
_watching: list[str] = []
# How often the map has been told that a component began / ended tracking, in this world
_told: Counter[str] = Counter()
# What the tracker and the map last made of the icons, logged whenever it changes
_score: tuple[int, int, int] | None = None
# Every icon component the radar made, by path, from the moment it is made: the map may be
# told of one before the chest is counted as marked
_ours: dict[str, UObject] = {}
# How often the tracker has let each icon go in this world; an icon it will not keep is not
# pushed back after a few tries, for each time has the map make its icon anew. Which ones
# were given up, that each is said so once and not at every look round
_drops: Counter[str] = Counter()
_given_up: set[str] = set()
# Red chests the game has said were used, or are no longer usable, by path: never marked again
# until the game says one is usable once more. 0.3.2 went by the actor's interactive state
# alone, and two seconds after a chest was opened a look round still found it reading
# interactive, and marked it afresh
_used_chests: set[str] = set()

# How many times one icon is put back in a world before the radar gives up on it
MAX_PUT_BACKS = 6

_clock = time.monotonic


def _red_chest_type() -> UObject | None:
    """The game's own map icon type for red chests, loaded if the game has not got it out."""
    global _poi
    if _poi is not None:
        return _poi
    for loading in (False, True):
        try:
            if loading:
                unrealsdk.load_package(POI_PACKAGE)
            _poi = unrealsdk.find_object("ZoneMapPOITypeData", f"{POI_PACKAGE}.POI_RedChest")
            return _poi
        except Exception as ex:  # noqa: BLE001
            _log(f"red chest icon type: {ex!r}")
    return None


def _settle(world_path: str, reason: str) -> None:
    """Make what is marked belong to the world the game is in now.

    Another world means every chest in the last one is gone, and the timer with it, whatever
    is still listed. The world is asked for afresh every time: 0.2.0 kept the one it was
    switched on in (the title screen) and looked for the map of that one ever after.
    """
    global _world_path, _viewer, _zone_map_ready_for, _zone_map_missed, _timer_target, _looks, _score
    if world_path == _world_path:
        return
    if _world_path is not None:
        told = ", ".join(f"{name.removeprefix('OnMinimapIconComponent')} {_told[name]}" for name in WATCHED)
        _log(f"left a level ({reason}): {len(_marked)} icons went with it; the map was told: {told or 'nothing'}")
    _marked.clear()
    _ours.clear()
    _drops.clear()
    _given_up.clear()
    # Chests held as used stay so across the layers of one map - a vault has its cathedral and
    # its dynamic part, and going from one to the other changes the world without any chest
    # going anywhere - and are let go of with the map itself, for a chest is new, and closed,
    # each time its map is come into
    if _map_folder(world_path) != _map_folder(_world_path or ""):
        _used_chests.clear()
    _viewer, _zone_map_ready_for, _zone_map_missed, _timer_target = None, None, False, None
    _told.clear()
    _looks, _score = 0, None
    _world_path = world_path


def _viewer_now() -> UObject | None:
    """The zone map viewer of the world the game is in now: the one actor which decides what
    the map shows. Found again if the game has come to another world."""
    global _viewer
    _settle(_where()[1], "looking for the map")
    if _viewer is not None and _alive(_viewer):
        return _viewer
    _viewer = None
    for viewer in unrealsdk.find_all("ZoneMapViewer", exact=False):
        if not _is_cdo(viewer) and _in_world(viewer, _world_path):
            _viewer = viewer
            # Before any icon is given to a chest, that the map may be caught being told of it
            if not _watching:
                _watch_viewer(viewer)
            break
    return _viewer


def _tracked_type_now() -> Any:
    """How the game's own icon components say they are tracked, for ours to say the same."""
    global _tracked_type
    if _tracked_type is None:
        for comp in unrealsdk.find_all(ICON_CLASS):
            if _is_cdo(comp):
                continue
            value = _get(_get(comp, "MinimapIconProperties"), "TrackedType")
            if not isinstance(value, str):
                _tracked_type = value
            break
    return _tracked_type


def _show_on_zone_map(poi: UObject) -> bool:
    """Have the zone map count the red chest type among the icons it shows.

    Returns False if there is no viewer to tell; the icons track all the same, and the next
    look round tells the map, for the map only makes an icon as tracking begins - which is
    why, when icons began while there was no viewer to see it, they all begin again.
    """
    global _zone_map_ready_for, _zone_map_missed
    viewer = _viewer_now()
    if viewer is None:
        _zone_map_missed = bool(_marked)
        return False
    try:
        missed, _zone_map_missed = _zone_map_missed, False
        for entry in viewer.DynamicMapPOITypes:
            if entry.POIType == poi:
                if not (entry.bShowInMiniMap and entry.bShowInZoneMap):
                    entry.bShowInMiniMap = True
                    entry.bShowInZoneMap = True
                    _log("zone map: its red chest icons were switched on")
                    missed = True
                _zone_map_ready_for = viewer
                if missed:
                    _begin_tracking_anew()
                return True
        viewer.DynamicMapPOITypes.emplace_struct(POIType=poi, bShowInMiniMap=True, bShowInZoneMap=True)
        _log("zone map: red chest icons added to the list of what it shows")
        _zone_map_ready_for = viewer
        _begin_tracking_anew()
        return True
    except Exception as ex:  # noqa: BLE001
        _log(f"zone map: could not have it show red chest icons: {ex!r}")
        return False


def _begin_anew(icon: UObject) -> None:
    """Have an icon stop tracking and start again: the map only makes an icon as tracking
    begins, so one which began with no map to see it is begun once more."""
    icon.bIsInControl = True
    icon.SetTracking(False)
    icon.SetTracking(True)


def _begin_tracking_anew() -> None:
    """Every icon marked begins tracking again, for the map only makes an icon as it begins."""
    for _chest, icon in list(_marked.values()):
        try:
            _begin_anew(icon)
        except Exception:  # noqa: BLE001 - gone with its chest
            pass


def _trackers() -> list[UObject]:
    """Every minimap icon tracker the game has going. find_all hands the class's default
    object out first, and it lists nothing: 0.3.0 went by it and counted none."""
    return [tracker for tracker in unrealsdk.find_all("OakMinimapIconTracker") if not _is_cdo(tracker)]


def _tracked_paths() -> tuple[set[str], int]:
    """Paths of every component any tracker lists, and how many entries no longer are anything."""
    paths: set[str] = set()
    dead = 0
    for tracker in _trackers():
        components = _get(tracker, "TrackedComponents")
        if not isinstance(components, WrappedArray):
            continue
        for comp in components:
            if comp is None:
                dead += 1
            else:
                paths.add(_path(comp))
    return paths, dead


def _keep_tracked(reason: str) -> None:
    """Have the tracker hold every icon marked, and the map show it.

    Nothing in the game's code, as read on 2027-01-01, takes a component back out of the
    tracker; this is a watch kept all the same. An icon found out of the tracker begins again,
    up to a few times per chest, and one the tracker will not keep is left to it, and said so
    once. Logged as the numbers change, so the log says when.
    """
    global _score
    if not _marked:
        return
    tracked, dead = _tracked_paths()
    viewer = _viewer_now()
    lost = [
        path for path, (_chest, icon) in _marked.items()
        if _path(icon) not in tracked and _drops[path] < MAX_PUT_BACKS
    ]
    given_up = [
        path for path, (_chest, icon) in _marked.items()
        if _path(icon) not in tracked and _drops[path] >= MAX_PUT_BACKS
    ]
    for path in given_up:
        if path not in _given_up:
            _given_up.add(path)
            _log(f"the tracker will not keep the icon of {path}: left to it after {MAX_PUT_BACKS} tries")
    for path in lost:
        icon = _marked[path][1]
        _drops[path] += 1
        try:
            _begin_anew(icon)
        except Exception as ex:  # noqa: BLE001
            _log(f"could not have {path} tracked again: {ex!r}")
    if lost:
        tracked, dead = _tracked_paths()
        back = sum(1 for path in lost if path in _marked and _path(_marked[path][1]) in tracked)
        _log(f"{reason}: the tracker had let go of {len(lost)} icon(s); {back} put back"
             f" (try {max(_drops[path] for path in lost)} of {MAX_PUT_BACKS})")
    held = sum(1 for _chest, icon in _marked.values() if _path(icon) in tracked)
    shown = sum(1 for chest, icon in _marked.values() if _path(icon) in tracked and _on_map(viewer, chest)) \
        if viewer is not None else 0
    entries = _map_entries(viewer) if viewer is not None else -1
    score = (held, shown, dead, entries)
    if score != _score:
        _log(f"{reason}: of {len(_marked)} marked, {held} in the tracker, {shown} on the map"
             f" ({len(_trackers())} tracker(s), {dead} dead entr{'y' if dead == 1 else 'ies'}"
             f"{', the map holds ' + str(entries) + ' entries' if entries >= 0 else ''})")
        _score = score


def _map_entries(viewer: UObject) -> int:
    """How many icons the zone map is holding, its own and the radar's alike."""
    total = 0
    for array_name in ("MapStaticIcons", "MapDynamicIcons"):
        icons = _get(viewer, array_name)
        if isinstance(icons, WrappedArray):
            total += len(icons)
    return total


def _on_map(viewer: UObject, chest: UObject) -> bool:
    """Whether the zone map has an icon for a chest: it names the actor in its entry."""
    name = str(_get(chest, "Name"))
    for array_name in ("MapStaticIcons", "MapDynamicIcons"):
        icons = _get(viewer, array_name)
        if not isinstance(icons, WrappedArray):
            continue
        for info in icons:
            if _get(info, "TargetActor") is chest:
                return True
            object_name = str(_get(_get(info, "POIEntry"), "PointOfInterestObjectName"))
            if object_name.endswith("." + name):
                return True
    return False


def _watch_viewer(viewer: UObject) -> None:
    """Hook the zone map's own handlers for components which begin or end tracking, to see
    which of the radar's icons the map is told of. Their functions are only in the game once
    a level is, so this waits for a viewer to turn up."""
    for owner in (_path(_get(viewer, "Class")), NATIVE_VIEWER):
        for name in WATCHED:
            path = f"{owner}:{name}"
            if path in _watching:
                continue
            try:
                unrealsdk.find_object("Function", path)
            except Exception:  # noqa: BLE001 - not kept there
                continue
            try:
                add_hook(path, Type.PRE, WATCH_ID, _on_map_told)
            except Exception as ex:  # noqa: BLE001
                _log(f"could not watch {path}: {ex!r}")
                continue
            _watching.append(path)
            _log(f"watching {path}")
        if _watching:
            return


def _unwatch() -> None:
    for path in _watching:
        try:
            remove_hook(path, Type.PRE, WATCH_ID)
        except Exception as ex:  # noqa: BLE001
            _log(f"could not stop watching {path}: {ex!r}")
    _watching.clear()


def _on_map_told(obj: UObject, args: WrappedStruct, _ret: Any, func: BoundFunction) -> None:
    """The zone map is being told of a component which began or ended tracking."""
    try:
        inner = _get(func, "func")
        name = str(_get(inner, "Name")) if isinstance(inner, UObject) else str(_get(func, "Name"))
        _told[name] += 1
        told = repr(args)
        mine = sum(1 for path in _ours if path in told)
        if mine:
            _log(f"the map was told {name}, of {mine} of the radar's icons: {told[:200]}")
    except Exception as ex:  # noqa: BLE001 - watching must never get in the map's way
        _log(f"watching the map went wrong: {ex!r}")


def _existing_icon(chest: UObject) -> UObject | None:
    """The icon the radar gave a chest earlier, if it is still there."""
    try:
        for component in chest.InstanceComponents:
            if str(_get(component, "Name")) == ICON_NAME:
                return component
    except Exception:  # noqa: BLE001
        return None
    return None


def _mark(chest: UObject) -> bool:
    """Give a chest a map icon of its own. False if the game would not take it, and why, in the log."""
    path = _path(chest)
    if path in _marked:
        return True
    poi = _red_chest_type()
    if poi is None:
        _log(f"could not mark {path}: the game would not give its red chest icon type")
        return False
    # The zone map only makes an icon as tracking begins, so have it told first when there is
    # one to tell. Without a map now the icon tracks all the same, and the next look round
    # has every icon begin again, for the map never saw this one begin. 0.2.0 gave up here
    # without a word, for want of a viewer in a world it was no longer in
    if _viewer_now() is not _zone_map_ready_for:
        _show_on_zone_map(poi)
    try:
        icon = _existing_icon(chest)
        if icon is None:
            icon = unrealsdk.construct_object(unrealsdk.find_class(ICON_CLASS), chest, ICON_NAME)
            props = icon.MinimapIconProperties
            props.ZoneMapPOIData.PointOfInterestType = poi
            props.TargetActor = chest
            props.TargetMinimapIconComponent = icon
            props.bShouldBeVisibleIfInRange = True
            tracked = _tracked_type_now()
            if tracked is not None:
                props.TrackedType = tracked
            icon.bBeginTrackinOnPlay = False
            # The tracker holds its icons weakly, so the chest has to own it for it to last
            chest.InstanceComponents.append(icon)
            _ours[_path(icon)] = icon
        # `SetTracking` is the game's way in, and it does nothing unless the component is marked
        # as in control, which the game does for its own only, in `SetupTargetting`. The radar
        # marks its own so, whatever side of a co-op game it is on. `UpdateTracking` adds nothing:
        # up to 0.3.1 the radar wrote the flag and called that, and no icon ever reached the tracker
        icon.bIsInControl = True
        icon.SetTracking(True)
    except Exception as ex:  # noqa: BLE001
        _log(f"could not give an icon to {path}: {ex!r}")
        return False
    _marked[path] = (chest, icon)
    tracked, dead = _tracked_paths()
    _log(f"marked {path} at {_location(chest)}; in the tracker at once: {_path(icon) in tracked}"
         f" ({len(tracked)} listed, {dead} dead)")
    return True


def _unmark(path: str) -> None:
    """Take a chest's icon off the map. The icon itself goes with the chest."""
    chest, icon = _marked.pop(path, (None, None))
    if icon is None:
        return
    try:
        icon.bIsInControl = True
        icon.SetTracking(False)
    except Exception:  # noqa: BLE001 - gone with its chest
        pass


def _forget(actor: UObject) -> None:
    """The game says something was used, or is no longer usable: a red chest is done. Its icon
    comes off if it had one, and it is not marked again, whatever its state reads."""
    path = _path(actor)
    if path in _marked or _is_red_chest(actor):
        _used_chests.add(path)
    if path in _marked:
        _unmark(path)
        _log(f"unmarked {path}")


def _notice(actor: UObject) -> None:
    """Something became usable: a red chest gets its icon, and is no longer held as used."""
    try:
        if isinstance(actor, UObject) and not _is_cdo(actor) and _is_red_chest(actor):
            _used_chests.discard(_path(actor))
            _mark(actor)
    except Exception as ex:  # noqa: BLE001 - never let a wrong guess about the game get in the way
        _log(f"could not mark {_path(actor)}: {ex!r}")


# --- the game's timer


def _timer_library() -> UObject | None:
    """The default object of the engine's script library, which its timer functions are called on."""
    global _library
    if _library is None:
        try:
            _library = unrealsdk.find_class(TIMER_LIBRARY).ClassDefaultObject
        except Exception as ex:  # noqa: BLE001
            _log(f"the game's timer functions are not to be found: {ex!r}")
    return _library


def _timer_target_now() -> UObject | None:
    """A component of the icon class for the game's timer to call, the zone map viewer owning it.

    The tracker holds nothing, and a component nothing owns is collected.
    """
    global _timer_target
    viewer = _viewer_now()
    if viewer is None:
        return None
    try:
        for component in viewer.InstanceComponents:
            if str(_get(component, "Name")) == CLOCK_NAME:
                _timer_target = component
                return _timer_target
        _timer_target = unrealsdk.construct_object(unrealsdk.find_class(ICON_CLASS), viewer, CLOCK_NAME)
        viewer.InstanceComponents.append(_timer_target)
        return _timer_target
    except Exception as ex:  # noqa: BLE001
        _log(f"could not make the component the game's timer calls: {ex!r}")
        _timer_target = None
        return None


def _timer_running() -> bool | None:
    """Whether the game's timer is set on the radar's component. None if the game will not say."""
    library, target = _library, _timer_target
    if library is None or target is None:
        return False
    try:
        return bool(library.K2_TimerExists(target, CLOCK_FUNCTION))
    except Exception:  # noqa: BLE001
        return None


def _arm_timer() -> bool:
    """Have the game call the radar every few seconds. False if it would not.

    A timer belongs to its world, so it is set again in each one the game comes to; the
    game's own component retries ring the same bell, and are let through.
    """
    global _timer_refused
    if _timer_refused:
        return False
    library, target = _timer_library(), _timer_target_now()
    if library is None or target is None:
        return False
    try:
        if not library.K2_TimerExists(target, CLOCK_FUNCTION):
            library.K2_SetTimer(target, CLOCK_FUNCTION, SCAN_SECONDS, True)
            _log(f"the game will call the radar every {SCAN_SECONDS:g} s")
        return True
    except Exception as ex:  # noqa: BLE001
        _timer_refused = True
        _log(f"the game's timer could not be set ({ex!r}): looking round only as things arrive")
        return False


def _disarm_timer() -> None:
    global _timer_target
    library, target = _library, _timer_target
    _timer_target = None
    if library is None or target is None:
        return
    try:
        library.K2_ClearTimer(target, CLOCK_FUNCTION)
        _log("the game's timer is cleared")
    except Exception as ex:  # noqa: BLE001
        _log(f"the game's timer could not be cleared: {ex!r}")


# --- looking round


def _scan(reason: str) -> int:
    """Look round for red chests without an icon, and give them one. Returns how many."""
    global _last_scan, _looks
    world, world_path = _where()
    _settle(world_path, reason)
    _last_scan = _clock()
    if world is None:
        return 0

    for path in list(_marked):
        chest, _icon = _marked[path]
        if not _alive(chest):
            # Streamed out with its level
            _marked.pop(path)
        elif _is_opened(chest):
            # Opened, and the game said nothing of it
            _forget(chest)
    if _marked and _red_chest_type() is not None:
        # The viewer may have been set up afresh: have it told once more
        _zone_map_ready_for = None
        _show_on_zone_map(_poi)

    started = _clock()
    loaded = waiting = added = 0
    folder = _map_folder(world_path)
    for actor in unrealsdk.find_all("LootableObject", exact=False):
        if _is_cdo(actor) or _map_of(actor) != folder:
            continue
        loaded += 1
        path = _path(actor)
        if not _is_red_chest(actor) or path in _marked or path in _used_chests or _is_opened(actor):
            continue
        waiting += 1
        added += bool(_mark(actor))
    _arm_timer()
    if _looks == 0:
        # Written up in full once per world, so the log says what there was to mark
        _log(f"{reason}: {loaded} lootable actors loaded, {waiting} red chests to mark, "
             f"{len(_marked)} marked in all, in {(_clock() - started) * 1000:.0f} ms")
        for tracker in _trackers():
            components = _get(tracker, "TrackedComponents")
            count = len(components) if isinstance(components, WrappedArray) else components
            _log(f"the tracker {_path(tracker)} lists {count}")
    elif added:
        _log(f"{reason}: gave icons to {added} red chest(s), {len(_marked)} marked in all")
    _looks += 1
    _keep_tracked(reason)
    return added


def _tick() -> None:
    """Called as actors begin play and as the game's timer goes off: looks round now and then,
    and at once when the game has come to another world."""
    global _last_scan
    try:
        if _where()[1] != _world_path or _clock() - _last_scan >= SCAN_SECONDS:
            _scan("looked round")
    except Exception as ex:  # noqa: BLE001
        _log(f"tick went wrong: {ex!r}")
        _last_scan = _clock()


def _say(message: str) -> None:
    if show_hud_message is not None:
        show_hud_message("红箱雷达", message, 4)


def _on_enable() -> None:
    _log("enabled")
    _scan("enabled")
    if _current_world() is not None:
        _say(f"红箱雷达已开启：附近已加载的区域里有 {len(_marked)} 个红箱标在了地图上")


def _on_disable() -> None:
    _unwatch()
    _disarm_timer()
    for path in list(_marked):
        _unmark(path)
    _marked.clear()
    _ours.clear()
    _drops.clear()
    _given_up.clear()
    _log("disabled")


# --- hooks


def _function(cls: str, name: str) -> str | None:
    """Where the engine keeps a function of a class, or None if it has no such thing."""
    for module in ("OakGame", "GbxGameSystemCore", "Engine"):
        path = f"/Script/{module}.{cls}:{name}"
        try:
            unrealsdk.find_object("Function", path)
            return path
        except Exception:  # noqa: BLE001
            continue
    _log(f"the game has no {cls}:{name} to hook")
    return None


HOOKS: list[Any] = []

_became_usable = _function("InteractiveObject", "OnIStateInteractive")
if _became_usable is not None:

    @hook(hook_func=_became_usable, hook_type=Type.POST)
    def _on_became_usable(obj: UObject, _args: WrappedStruct, _ret: Any, _func: BoundFunction) -> None:
        _notice(obj)

    HOOKS.append(_on_became_usable)

_became_unusable = _function("InteractiveObject", "OnIStateNonInteractive")
if _became_unusable is not None:

    @hook(hook_func=_became_unusable, hook_type=Type.POST)
    def _on_became_unusable(obj: UObject, _args: WrappedStruct, _ret: Any, _func: BoundFunction) -> None:
        _forget(obj)

    HOOKS.append(_on_became_unusable)

_used = _function("LootableObject", "OnUsedBy")
if _used is not None:

    @hook(hook_func=_used, hook_type=Type.PRE)
    def _on_used(obj: UObject, _args: WrappedStruct, _ret: Any, _func: BoundFunction) -> None:
        _forget(obj)

    HOOKS.append(_on_used)

# Every actor beginning play: a level streaming in, or a level loading, after which the
# timer of the last world is gone and has to be set again. Only the base class's event is
# caught, which a Blueprint which begins play itself does not run through, so there is no
# counting on any one actor: it is a nudge, no more
_begun = _function("Actor", "ReceiveBeginPlay")
if _begun is not None:

    @hook(hook_func=_begun, hook_type=Type.POST)
    def _on_begin_play(_obj: UObject, _args: WrappedStruct, _ret: Any, _func: BoundFunction) -> None:
        _tick()

    HOOKS.append(_on_begin_play)

_rings = _function(ICON_CLASS, CLOCK_FUNCTION)
if _rings is not None:

    @hook(hook_func=_rings, hook_type=Type.PRE)
    def _on_clock(obj: UObject, _args: WrappedStruct, _ret: Any, _func: BoundFunction) -> Block | None:
        # The game's own components ring this for their own retries: only the radar's is taken
        if _timer_target is not None and obj == _timer_target:
            _tick()
            return Block
        return None

    HOOKS.append(_on_clock)


# --- reports


def dump_object(obj: UObject, out: TextIO) -> None:
    """Writes every property of an object, one per line."""
    out.write(f"\n==== {_path(obj)}\n     class: {_class_chain(obj)}\n")
    out.write(f"     outer: {_path(_get(obj, 'Outer'))}\n")
    for prop in obj.Class._properties():
        name = _get(prop, "Name")
        try:
            val = obj._get_field(prop)
        except Exception as ex:  # noqa: BLE001
            out.write(f"  {name}: <error {type(ex).__name__}>\n")
            continue
        if isinstance(val, WrappedArray):
            out.write(f"  {name}: ({len(val)} entries)\n")
            for idx in range(min(len(val), MAX_ARRAY_ENTRIES)):
                out.write(f"    [{idx}] {_fmt(val[idx])}\n")
        else:
            out.write(f"  {name}: {_fmt(val)}\n")


def _dump_selected(obj: UObject, out: TextIO, needles: tuple[str, ...]) -> None:
    """Writes only the properties of an object whose name contains a needle."""
    out.write(f"\n---- fields matching {needles} on {_path(obj)}\n     class: {_class_chain(obj)}\n")
    for prop in obj.Class._properties():
        name = str(_get(prop, "Name"))
        if not any(needle.lower() in name.lower() for needle in needles):
            continue
        try:
            val = obj._get_field(prop)
        except Exception as ex:  # noqa: BLE001
            out.write(f"  {name}: <error {type(ex).__name__}>\n")
            continue
        if isinstance(val, WrappedArray):
            out.write(f"  {name}: ({len(val)} entries)\n")
            for idx in range(min(len(val), MAX_ARRAY_ENTRIES)):
                out.write(f"    [{idx}] {_fmt(val)}\n")
        else:
            out.write(f"  {name}: {_fmt(val)}\n")


def _describe_chest(actor: UObject, out: TextIO) -> None:
    persistence = _get(actor, "PersistenceData")
    out.write(
        f"  {_path(actor)}\n"
        f"      class: {_class_chain(actor)}\n"
        f"      loc: {_location(actor)}\n"
        f"      lootDef: {_fmt(_get(actor, 'LootDefinition'))}\n"
        f"      openedCond: {_fmt(_get(actor, 'OpenedCondition'))}"
        f" | closedCond: {_fmt(_get(actor, 'ClosedCondition'))}\n"
        f"      storeInSave: {_get(persistence, 'bStoreInSaveGame')!r}"
        f" | currentResponse: {_get(actor, 'CurrentResponse')!r}"
        f" | customResponseIdx: {_get(actor, 'CustomResponseIdx')!r}\n"
        f"      missionIcon: {_fmt(_get(actor, 'MissionIconComponent'))}"
        f" | usable: {_fmt(_get(actor, 'UsableComponent'))}\n",
    )


def _describe_icon_info(info: Any, out: TextIO, prefix: str) -> None:
    """Writes one entry of the zone map viewer's icon arrays."""
    poi = _get(info, "POIEntry")
    out.write(
        f"{prefix} target: {_fmt(_get(info, 'TargetActor'))}"
        f" | poiComp: {_fmt(_get(info, 'IconPOIComponent'))}"
        f" | iconClass: {_fmt(_get(info, 'IconClass'))}\n"
        f"{prefix}   mini: {_get(info, 'bShowInMiniMap')!r}"
        f" | zone: {_get(info, 'bShowInZoneMap')!r}"
        f" | frame: {_get(info, 'IconFrameName')!r}"
        f" | dynamic: {_get(info, 'bIsDynamic')!r}\n"
        f"{prefix}   poiType: {_fmt(_get(poi, 'PointOfInterestType'))}"
        f" | poiName: {_get(poi, 'PointOfInterestObjectName')!r}"
        f" | name: {_get(info, 'DisplayName')!r}\n"
        f"{prefix}   challengeComp: {_fmt(_get(info, 'ChallengeComponent'))}"
        f" | challengeClass: {_fmt(_get(info, 'ChallengeClass'))}\n",
    )


def _section_chests(world_path: str, out: TextIO) -> None:
    lootables = _map_list("LootableObject", world_path)
    class_counts: Counter[str] = Counter(
        str(_get(_get(actor, "Class"), "Name")) for actor in lootables
    )
    out.write(f"{len(lootables)} lootable actors in world, by class:\n")
    for class_name, count in sorted(class_counts.items()):
        out.write(f"  {count:4d}  {class_name}\n")

    red_chests = [actor for actor in lootables if _is_red_chest(actor)]
    out.write(f"\n{len(red_chests)} red chests:\n")
    for actor in red_chests:
        _describe_chest(actor, out)

    for actor in red_chests[:MAX_RED_DUMPS]:
        dump_object(actor, out)
        _dump_selected(actor, out, ("Component",))
        usable = _get(actor, "UsableComponent")
        if isinstance(usable, UObject):
            dump_object(usable, out)


def _section_minimap_icons(world_path: str, out: TextIO) -> None:
    components = [
        comp for comp in _in_world_list("OakMinimapIconComponent", world_path)
        if str(_get(comp, "Name")) != CLOCK_NAME
    ]
    out.write(f"{len(components)} minimap icon components in world:\n")
    for comp in components[:MAX_LISTED]:
        props = _get(comp, "MinimapIconProperties")
        poi = _get(props, "ZoneMapPOIData")
        out.write(
            f"  {_path(comp)}\n"
            f"      class: {_class_chain(comp)}\n"
            f"      outer: {_path(_get(comp, 'Outer'))}\n"
            f"      tracking: {_get(comp, 'bIsTracking')!r}"
            f" | beginOnPlay: {_get(comp, 'bBeginTrackinOnPlay')!r}"
            f" | inControl: {_get(comp, 'bIsInControl')!r}\n"
            f"      frame: {_get(props, 'IconFrameName')!r}"
            f" | poiType: {_fmt(_get(poi, 'PointOfInterestType'))}"
            f" | target: {_fmt(_get(props, 'TargetActor'))}"
            f" | trackedType: {_get(props, 'TrackedType')!r}\n",
        )

    for comp in components[:MAX_ICON_DUMPS]:
        dump_object(comp, out)
        outer = _get(comp, "Outer")
        if isinstance(outer, UObject):
            _dump_selected(outer, out, ("Component", "Icon", "POI"))


def _section_zone_map_viewer(world_path: str, out: TextIO) -> None:
    viewers = list(unrealsdk.find_all("ZoneMapViewer", exact=False))
    out.write(f"{len(viewers)} zone map viewers:\n")
    for viewer in viewers:
        out.write(f"  {_path(viewer)} | in world: {_in_world(viewer, world_path)}\n")

    for viewer in viewers:
        for array_name in (
            "MapStaticIcons",
            "MapDynamicIcons",
            "MapPlayerIcons",
            "MapStaticChallengeIcons",
            "MapDynamicChallengeIcons",
        ):
            icons = _get(viewer, array_name)
            if not isinstance(icons, WrappedArray):
                out.write(f"\n  {array_name}: {icons!r}\n")
                continue
            out.write(f"\n  {array_name} ({len(icons)} entries)\n")
            for idx in range(min(len(icons), MAX_LISTED)):
                _describe_icon_info(icons[idx], out, f"    [{idx}]")

    live = [viewer for viewer in viewers if not _is_cdo(viewer)]
    if live:
        dump_object(live[0], out)


def _section_poi_types(_world_path: str, out: TextIO) -> None:
    poi_types = list(unrealsdk.find_all("ZoneMapPOITypeData", exact=False))
    out.write(f"{len(poi_types)} zone map POI types loaded:\n")
    for poi_type in poi_types[:MAX_LISTED]:
        out.write(
            f"  {_path(poi_type)}\n"
            f"      name: {_get(poi_type, 'DisplayName')!r}"
            f" | category: {_get(poi_type, 'POICategory')!r}\n"
            f"      mini: {_get(poi_type, 'bShowInMiniMap')!r}"
            f" | zone: {_get(poi_type, 'bShowInZoneMap')!r}"
            f" | sprite: {_fmt(_get(poi_type, 'POISprite'))}"
            f" | iconClass: {_fmt(_get(poi_type, 'POIIconClass'))}\n"
            f"      poiClass: {_fmt(_get(poi_type, 'POIClass'))}"
            f" | frame: {_get(poi_type, 'IconFrameName')!r}\n",
        )

    real = [poi_type for poi_type in poi_types if not _is_cdo(poi_type)]
    if real:
        dump_object(real[0], out)


def _section_tracker(_world_path: str, out: TextIO) -> None:
    for tracker in unrealsdk.find_all("OakMinimapIconTracker"):
        tracked = _get(tracker, "TrackedComponents")
        count = len(tracked) if isinstance(tracked, WrappedArray) else tracked
        out.write(f"minimap icon tracker {_path(tracker)} | tracked: {count}\n")
        dump_object(tracker, out)


SECTIONS: tuple[tuple[str, Callable[[str, TextIO], None]], ...] = (
    ("Lootable actors and red chests", _section_chests),
    ("Minimap icon components", _section_minimap_icons),
    ("Zone map viewer and its icon arrays", _section_zone_map_viewer),
    ("Zone map POI types", _section_poi_types),
    ("Minimap icon tracker", _section_tracker),
)


def _with_report(prefix: str, body: Callable[[UObject | None, TextIO], None]) -> None:
    """Writes a timestamped report file for the current level and prints its path."""
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    world = _current_world()
    level = str(_get(world, "Name")) if world is not None else "no_world"
    path = REPORT_DIR / f"{prefix}_{level}_{datetime.now():%Y%m%d_%H%M%S}.txt"
    with open(path, "w", encoding="utf-8") as out:
        out.write(f"time: {datetime.now():%Y-%m-%d %H:%M:%S}\nworld: {_path(world)}\n")
        body(world, out)
    print(f"Chest Radar: wrote {path}")


def _section_status(world: UObject | None, out: TextIO) -> None:
    """What the radar has done and what the game says about it."""
    out.write(f"hooks: {[hook.hook_funcs for hook in HOOKS]}\n")
    # What the radar believes before anything here asks the game again
    out.write(f"world known to the radar: {_world_path} | the game is in: {_where()[1]}\n")
    out.write(f"red chest icon type: {_fmt(_red_chest_type())}\n")
    viewer = _viewer_now()
    out.write(f"zone map viewer: {_fmt(viewer)}\n")
    if viewer is not None:
        for entry in _get(viewer, "DynamicMapPOITypes"):
            if _get(entry, "POIType") is _poi:
                out.write(f"  the viewer lists the red chest type: mini {_get(entry, 'bShowInMiniMap')!r}"
                          f" | zone {_get(entry, 'bShowInZoneMap')!r}\n")
        for name in ("MapStaticIcons", "MapDynamicIcons"):
            icons = _get(viewer, name)
            total = len(icons) if isinstance(icons, WrappedArray) else icons
            ours = [
                info for info in (icons if isinstance(icons, WrappedArray) else [])
                if "POI_RedChest" in _path(_get(_get(info, "POIEntry"), "PointOfInterestType"))
                or any(_get(info, "TargetActor") is chest for chest, _icon in _marked.values())
                or any(
                    str(_get(_get(info, "POIEntry"), "PointOfInterestObjectName")).endswith("." + str(_get(chest, "Name")))
                    for chest, _icon in _marked.values()
                )
            ]
            out.write(f"  {name}: {total} entries, {len(ours)} red chest entr{'y' if len(ours) == 1 else 'ies'}\n")
            for info in ours[:MAX_LISTED]:
                _describe_icon_info(info, out, "      ")

    running = _timer_running()
    running_text = {True: "set", False: "not set", None: "the game will not say"}[running]
    out.write(f"the game's timer: {running_text} | looks round in this world: {_looks}"
              f" | the component it calls: {_fmt(_timer_target)}\n")
    told = ", ".join(f"{name.removeprefix('OnMinimapIconComponent')} {_told[name]}" for name in WATCHED)
    out.write(f"the map was told in this world: {told or 'nothing'} | watching: {' | '.join(_watching) or 'nothing yet'}"
              f" | last count (in the tracker, on the map, dead): {_score}\n")

    # Every tracker the game has going: the class's default object turns up first and lists nothing
    for tracker in _trackers():
        components = _get(tracker, "TrackedComponents")
        count = len(components) if isinstance(components, WrappedArray) else components
        out.write(f"tracker {_path(tracker)} lists {count}\n")
    tracked, dead = _tracked_paths()
    out.write(f"in all {len(tracked)} components listed, {dead} dead\n")

    out.write(f"\n{len(_marked)} chests marked:\n")
    library = _library
    for path, (chest, icon) in _marked.items():
        there = _alive(chest)
        props = _get(icon, "MinimapIconProperties")
        data = _get(props, "ZoneMapPOIData")
        try:
            owned = icon in chest.InstanceComponents
        except Exception:  # noqa: BLE001
            owned = "?"
        try:
            retry = library.K2_TimerExists(icon, CLOCK_FUNCTION) if library is not None else "?"
        except Exception as ex:  # noqa: BLE001
            retry = f"<unreadable {type(ex).__name__}>"
        on_map = _on_map(viewer, chest) if viewer is not None else "?"
        out.write(
            f"  {path}\n"
            f"      loc: {_location(chest) if there else '<gone>'}"
            f" | opened: {_is_opened(chest) if there else '?'}\n"
            f"      icon: {_path(icon)} | outer: {_path(_get(icon, 'Outer'))}"
            f" | owned by the chest: {owned}\n"
            f"      tracking: {_get(icon, 'bIsTracking')!r} | internal: {_get(icon, 'bIsTrackingInternal')!r}"
            f" | in control: {_get(icon, 'bIsInControl')!r} | in the tracker: {_path(icon) in tracked} | on the map: {on_map} | its retry timer: {retry!r}\n"
            f"      poiType: {_fmt(_get(data, 'PointOfInterestType'))}"
            f" | target: {_fmt(_get(props, 'TargetActor'))}\n",
        )

    if world is None:
        return
    world_path = _path(world)
    lootables = _map_list("LootableObject", world_path)
    red = [actor for actor in lootables if _is_red_chest(actor)]
    out.write(f"\n{len(lootables)} lootable actors loaded in the map {_map_folder(world_path)} "
              f"(the world and its layers), {len(red)} red chests:\n")
    for actor in red:
        out.write(
            f"  {_path(actor)}\n"
            f"      loc: {_location(actor)} | opened: {_is_opened(actor)}"
            f" | marked: {_path(actor) in _marked} | put back: {_drops[_path(actor)]}\n"
            f"      state: {_get(actor, 'CurrentInteractiveState')!r} | usable: {_get(actor, 'CurrentState')!r}\n",
        )


@command()
def cr_status(args: Namespace) -> None:  # noqa: ARG001
    """Writes what the chest radar has marked and what the map makes of it."""
    _with_report("status", _section_status)


@command()
def cr_scan(args: Namespace) -> None:  # noqa: ARG001
    """Gives every red chest in reach its map icon."""
    try:
        added = _scan("asked for")
        print(f"Chest Radar: gave icons to {added} red chest(s), {len(_marked)} marked in all")
    except Exception as ex:  # noqa: BLE001
        print(f"Chest Radar: the scan went wrong: {ex!r}")


@command()
def cr_probe(args: Namespace) -> None:  # noqa: ARG001
    """Scans the current level and writes a report of its chests and map icon objects."""

    def body(world: UObject | None, out: TextIO) -> None:
        world_path = _path(world)
        for title, section in SECTIONS:
            out.write(f"\n\n######## {title}\n")
            try:
                section(world_path, out)
            except Exception as ex:  # noqa: BLE001
                out.write(f"<section failed: {type(ex).__name__}: {ex}>\n")

    _with_report("probe", body)


@command()
def cr_dump(args: Namespace) -> None:
    """Writes a property dump of the given objects to a new report file."""

    def body(_world: UObject | None, out: TextIO) -> None:
        for path in args.objects:
            try:
                dump_object(unrealsdk.find_object("Object", path), out)
            except Exception as ex:  # noqa: BLE001
                out.write(f"\n==== {path}\n     <not dumped: {type(ex).__name__}: {ex}>\n")

    _with_report("dump", body)


cr_dump.add_argument("objects", nargs="+", help="Full paths of the objects to dump.")

mod = build_mod(hooks=HOOKS, on_enable=_on_enable, on_disable=_on_disable)
_log(f"loaded; hooks: {[hook.hook_funcs for hook in HOOKS]}")
