"""Everything the player can read, in both languages."""

from __future__ import annotations

import re
import time
from typing import Any

from mods_base import SETTINGS_DIR
from ui_utils import show_hud_message

# The choices of the language option, each written in its own language
ZH = "中文"
EN = "English"

TITLE = "Travel Kit"

DATA_DIR = SETTINGS_DIR / "TravelKit"
DIAG_LOG = DATA_DIR / "diag.log"

# Messages are in chinese until the player picks otherwise
use_chinese = True

# What can be said on the hud: the same thing in chinese and in english
MESSAGES: dict[str, tuple[str, str]] = {
    "not_in_game": ("需要先进入游戏", "Not in game yet"),
    "no_waypoint": ("地图上没有图钉，先在地图上放一个", "No waypoint on the map - place one first"),
    "no_floor": ("图钉下方没有可以落脚的地面", "No floor to land on under the waypoint"),
    "teleport_refused": ("主机不允许客机传送到图钉", "The host does not let clients teleport to their waypoint"),
    "no_character": ("主机找不到你的角色", "The host could not find your character"),
    "error": ("出错了，详情见 diag.log", "Something went wrong, see diag.log"),
    "teleported": ("已传送到图钉 ({x:.0f}, {y:.0f})", "Teleported to the waypoint ({x:.0f}, {y:.0f})"),
    "host_silent_teleport": (
        "主机没有回应上次的传送：它也要装上并启用 Travel Kit",
        "The host did not answer the last teleport - it needs Travel Kit as well",
    ),
    "summoned": ("已召唤载具（预设 {index}）", "Vehicle summoned (preset {index})"),
    "summoned_old_host": (
        "主机说已召唤，但它的 Travel Kit 是旧版：第一次召唤不出来的问题，要主机也换上 1.1.0 以上才修得好",
        "The host says summoned, but its Travel Kit is out of date: the first-summon fix needs the host "
        "updated to 1.1.0 or later",
    ),
    "summon_refused": ("主机不允许客机召唤载具", "The host does not let clients summon vehicles"),
    "summon_fallback": (
        "预设 {wanted} 加载不了，已改用预设 {index} 召唤载具",
        "Preset {wanted} could not be loaded - summoned preset {index} instead",
    ),
    "summon_unloadable": (
        "你的载具预设一个都加载不了（可能是缺 DLC 资源），没召唤",
        "None of your vehicle presets can be loaded (missing DLC?) - nothing summoned",
    ),
    "summon_unverified": (
        "已发出召唤，但没检测到载具生成；没看到车就再按一次",
        "Summon sent, but no vehicle appeared - press again if nothing shows up",
    ),
    "summon_failed": (
        "主机生成载具时出错，详情见主机的 diag.log",
        "Summoning failed on the host, see its diag.log",
    ),
    "host_silent_summon": (
        "主机没有回应上次的召唤：它也要装上并启用 Travel Kit",
        "The host did not answer the last summon - it needs Travel Kit as well",
    ),
}

# Settings and keybinds whose texts switch with the language: (object, attribute, chinese, english)
_labels: list[tuple[Any, str, str, str]] = []


def text(key: str, **values: float) -> str:
    """One of the messages above, in the language the player picked.

    A value the text asks for but was not given shows as "?", and is written to the log: a
    message from another machine may come from an older Travel Kit. The message is still
    shown, for a message lost is the player told nothing at all.
    """
    chinese, english = MESSAGES[key]
    return _fill(chinese if use_chinese else english, values)


def _fill(template: str, values: dict[str, float]) -> str:
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError) as ex:
        log(f"a message came without a value it wanted ({ex!r}): {template!r} given {values}")

        def given(match: re.Match[str]) -> str:
            return str(values[match.group(1)]) if match.group(1) in values else "?"

        return re.sub(r"\{(\w+)(?::[^}]*)?\}", given, template)


def say(key: str, duration: float = 3, **values: float) -> None:
    """Show one of the messages above on the hud."""
    show_hud_message(TITLE, text(key, **values), duration)


def label(target: Any, attribute: str, chinese: str, english: str) -> None:
    """Gives one text of a setting or keybind both languages, and shows the current one."""
    _labels.append((target, attribute, chinese, english))
    setattr(target, attribute, chinese if use_chinese else english)


def name(target: Any, chinese: str, english: str) -> None:
    """Names a setting or keybind in both languages."""
    label(target, "display_name", chinese, english)
    label(target, "description_title", chinese, english)


def describe(target: Any, chinese: str, english: str) -> None:
    """Describes a setting or keybind in both languages."""
    label(target, "description", chinese, english)


def set_language(choice: str) -> None:
    """Switches every text to the chosen language."""
    global use_chinese
    use_chinese = choice == ZH
    for target, attribute, chinese, english in _labels:
        setattr(target, attribute, chinese if use_chinese else english)


def log(message: str) -> None:
    """Append a line to sdk_mods/settings/TravelKit/diag.log. Never raises."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(DIAG_LOG, "a", encoding="utf-8") as file:
            file.write(f"{time.strftime('%H:%M:%S')} {message}\n")
    except OSError:
        pass
