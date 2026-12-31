"""Everything the player can read, in both languages."""

from __future__ import annotations

import time
from typing import Any

from mods_base import SETTINGS_DIR
from ui_utils import show_hud_message

# The choices of the language option, each written in its own language
ZH = "中文"
EN = "English"

TITLE = "Cheat Kit"

DATA_DIR = SETTINGS_DIR / "CheatKit"
DIAG_LOG = DATA_DIR / "diag.log"

# Messages are in chinese until the player picks otherwise
use_chinese = True

# What can be said to the player: the same thing in chinese and in english
MESSAGES: dict[str, tuple[str, str]] = {
    "not_in_game": (
        "需要先读入角色，进入游戏后才能用。",
        "Load a character first - this only works while in game.",
    ),
    "disabled": (
        "Cheat Kit 是关着的：把本页最上面的 Enabled 打开。",
        "Cheat Kit is switched off - turn on Enabled at the top of this page.",
    ),
    "error": (
        "出错了，详情见 sdk_mods/settings/CheatKit/diag.log。",
        "Something went wrong, see sdk_mods/settings/CheatKit/diag.log.",
    ),
    "ok": ("确定", "OK"),
    "cancel": ("取消", "Cancel"),
    "money_added": ("已加 ${amount:,}", "Added ${amount:,}"),
    "eridium_added": ("已加 {amount:,} 铱金", "Added {amount:,} eridium"),
    "balance": ("现在有 ${balance:,}", "You now have ${balance:,}"),
    "unlock_all": ("解锁全部栏位", "Unlock every slot"),
    "sdus": ("全部 SDU 升到顶级", "Max out every SDU"),
    "nothing_locked": ("所有栏位都已经是解锁状态", "Every slot is already unlocked"),
    "nothing_unlocked": ("没能解锁任何栏位，详情见 diag.log", "No slot could be unlocked, see diag.log"),
    "unlocked": ("已解锁：{names}", "Unlocked: {names}"),
    "unlock_all_question": (
        "要解锁这些栏位吗？\n\n{names}\n\n解锁会存进存档，撤不回来。",
        "Unlock these slots?\n\n{names}\n\nUnlocks are saved with your character and cannot be"
        " taken back.",
    ),
    "confirm_unlock": ("解锁", "Unlock"),
    "sdus_question": (
        "背包、银行、失物招领和各种弹药的容量会直接升到顶级，不花钱也不花铱金。\n\n"
        "它会存进存档，撤不回来。要升吗？",
        "Backpack, bank, lost loot and every ammo capacity go straight to their maximum, for free.\n\n"
        "This is saved with your character and cannot be taken back. Go ahead?",
    ),
    "confirm_sdus": ("升到顶级", "Max out"),
    "every_sdu": ("全部（每个升 1 级）", "Every one (one level each)"),
    "sdu_gone": (
        "上次选的那一项不在了，请在“要升级的项目”里重新选。",
        "The upgrade picked here no longer exists - pick one again under Upgrade to Level.",
    ),
    "sdu_level": ("{name}：{before} 级 → {after} 级", "{name}: level {before} → {after}"),
    "sdu_first": ("{name}：新升到 1 级", "{name}: newly at level 1"),
    "sdu_full": ("{name}已经是顶级了（{after} 级）", "{name} is already maxed out (level {after})"),
    "sdu_step_unknown": (
        "{name}升了 1 级；它本来就是顶级的话就不会变。",
        "{name} went up one level - or stayed put, if it was already maxed out.",
    ),
    "sdu_step_all": ("全部 SDU 各升了 1 级", "Every SDU went up one level"),
    "sdu_step_all_some": (
        "全部 SDU 各升了 1 级，其中 {full} 个本来就是顶级",
        "Every SDU went up one level, though {full} of them were already maxed out",
    ),
    "sdu_step_all_unknown": (
        "已给全部 SDU 各升 1 级，本来就是顶级的不变；等级读不到，没法确认哪些已是顶级。",
        "Asked for one more level on every SDU - any already maxed out stay as they are. The levels"
        " could not be read to tell which were.",
    ),
    "sdus_maxed": ("全部 SDU 已升到顶级，一共升了 {count} 级", "Every SDU is maxed out - {count} levels added"),
    "sdus_filled": ("已把所有 SDU 升到顶级", "Every SDU has been maxed out"),
    "sdus_already": ("所有 SDU 本来就是顶级", "Every SDU was already maxed out"),
    "host_refused": (
        "主机不允许客机解锁栏位和升级 SDU",
        "The host does not let clients unlock slots or max out SDUs",
    ),
    "host_silent": (
        "主机没有回应上次的请求：它也要装上并启用 Cheat Kit",
        "The host did not answer the last request - it needs Cheat Kit as well",
    ),
    "host_failed": ("主机执行时出错，详情见主机的 diag.log", "It failed on the host, see its diag.log"),
    "no_character": ("主机找不到你的角色", "The host could not find your character"),
    "vehicles": ("解锁全部载具和部件", "Unlock Every Vehicle and Part"),
    "vehicles_question": (
        "游戏里的每一种载具、每一个部件都会直接解锁，不花任何东西。\n\n"
        "它会存进存档，撤不回来。要解锁吗？",
        "Every vehicle and every part in the game is unlocked straight away, for free.\n\n"
        "This is saved with your character and cannot be taken back. Go ahead?",
    ),
    "confirm_vehicles": ("解锁", "Unlock"),
    "vehicles_unlocked": (
        "已解锁全部载具和部件：{vehicles} / {total} 种载具，{parts} 个部件",
        "Unlocked every vehicle and part: {vehicles} of {total} vehicles, {parts} parts",
    ),
    "vehicles_already": (
        "载具和部件本来就是全部解锁的（{vehicles} / {total} 种载具，{parts} 个部件）",
        "Every vehicle and part was already unlocked ({vehicles} of {total} vehicles, {parts} parts)",
    ),
    "vehicles_unchanged": (
        "解锁后数量没有变化（{vehicles} / {total} 种载具），详情见 diag.log",
        "Nothing changed by unlocking ({vehicles} of {total} vehicles), see diag.log",
    ),
    "vehicles_unknown": (
        "已发出解锁指令，但读不到解锁状态，详情见 diag.log",
        "Asked for every unlock, but the game would not say what is unlocked, see diag.log",
    ),
}

# The equipment slots, by what their item category is called; the first is also what a weapon
# slot is called when it is the third or fourth of its kind
SLOT_NAMES: dict[str, tuple[str, str]] = {
    "weapon": ("武器栏 {ordinal}", "Weapon slot {ordinal}"),
    "shield": ("护盾栏", "Shield slot"),
    "grenade": ("手雷模组栏", "Grenade mod slot"),
    "classmod": ("职业模组栏", "Class mod slot"),
    "artifact": ("遗物栏", "Artifact slot"),
    "trinket": ("挂饰栏", "Trinket slot"),
}

# The upgrades the game names after these words, and what to call them here. The game's own name
# for an upgrade is used when it has one; these are for when it does not
SDU_NAMES: tuple[tuple[str, tuple[str, str]], ...] = (
    ("Backpack", ("背包", "Backpack")),
    ("Bank", ("银行", "Bank")),
    ("LostLoot", ("失物招领", "Lost Loot")),
    ("Pistol", ("手枪弹药", "Pistol ammo")),
    ("SMG", ("冲锋枪弹药", "SMG ammo")),
    ("Rifle", ("步枪弹药", "Rifle ammo")),
    ("Shotgun", ("霰弹枪弹药", "Shotgun ammo")),
    ("Heavy", ("重型武器弹药", "Heavy ammo")),
    ("Sniper", ("狙击枪弹药", "Sniper ammo")),
    ("Grenade", ("手雷容量", "Grenade capacity")),
)

# Settings and keybinds whose texts switch with the language: (object, attribute, chinese, english)
_labels: list[tuple[Any, str, str, str]] = []


def text(key: str, **values: Any) -> str:
    """One of the messages above, in the language the player picked."""
    chinese, english = MESSAGES[key]
    return (chinese if use_chinese else english).format(**values)


def show(message: str, duration: float = 3) -> None:
    """Show a message on the hud."""
    show_hud_message(TITLE, message, duration)


def say(key: str, duration: float = 3, **values: Any) -> None:
    """Show one of the messages above on the hud."""
    show(text(key, **values), duration)


def slot_name(kind: str, ordinal: int, fallback: str) -> str:
    """Name an equipment slot in the player's language.

    Args:
        kind: What the slot holds, see `SLOT_NAMES`.
        ordinal: Which of its kind it is, counting from one.
        fallback: What to call a slot of a kind which is not known here.
    """
    named = SLOT_NAMES.get(kind)
    if named is None:
        return fallback
    return (named[0] if use_chinese else named[1]).format(ordinal=ordinal)


def list_names(names: list[str]) -> str:
    """Join names the way the language writes lists."""
    if not names:
        return ""
    separator = "、" if use_chinese else ", "
    return separator.join(names)


def plain(value: Any) -> str:
    """Read a piece of text the game wrote, whatever form the sdk hands it over in.

    Empty when there is nothing to read.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    to_string = getattr(value, "ToString", None)
    if to_string is not None:
        return str(to_string())
    text = str(value)
    # Something the sdk had no better form for than its place in memory
    return "" if " object at 0x" in text else text


def sdu_name(game_name: str) -> str:
    """Call an upgrade what the game names it behind the scenes: by what that name says it is."""
    for word, names in SDU_NAMES:
        if word.lower() in game_name.lower():
            return names[0] if use_chinese else names[1]
    return game_name.removeprefix("SDU_").replace("_", " ")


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
    """Append a line to sdk_mods/settings/CheatKit/diag.log. Never raises."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(DIAG_LOG, "a", encoding="utf-8") as file:
            file.write(f"{time.strftime('%H:%M:%S')} {message}\n")
    except OSError:
        pass
