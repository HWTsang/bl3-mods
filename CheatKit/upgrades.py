"""Backpack upgrades - backpack, bank, lost loot and all the ammo capacities - one level at a
time, or every one of them straight to the top."""

from __future__ import annotations

import traceback
from collections.abc import Callable
from typing import Any, NamedTuple

import unrealsdk
from mods_base import (
    BaseOption,
    ButtonOption,
    DropdownOption,
    GroupedOption,
    HiddenOption,
    KeybindType,
    keybind,
)
from unrealsdk import logging

try:
    import networking  # pyright: ignore[reportMissingImports]
except ImportError:
    # Without it this still works when hosting or playing alone
    networking = None

from . import feedback, game, lang, multiplayer

# The game does nothing for an upgrade which is already full, so going round more times than any
# upgrade has levels costs nothing but a moment. 28 is what other cheat mods go round
PASSES = 28
# What is given back when the levels could not be read to count what was added
UNCOUNTED = -1
# The choice which means every upgrade at once. The game's name for an upgrade is never empty
ALL = ""
# Where the game keeps the name it shows an upgrade under
DISPLAY_NAME = "SDUDisplayName"

# Ways the level of an upgrade may be read back, each tried until one works, named by where it
# looks for the log. The first is the game's own: it goes down the character's list of upgrades
# and gives the level it finds, or 0 when the character has none of it. The other is a guess, kept
# only in case the game will not let the first be called
_READERS: tuple[tuple[str, Callable[[Any, Any], Any]], ...] = (
    ("GetSDULevel", lambda character, sdu: int(character.GetSDULevel(sdu))),
    ("PlayerSDUs", lambda character, sdu: next(
        (int(entry.SDULevel) for entry in character.PlayerSDUs if entry.SDUData == sdu),
        None,
    )),
)
# Whether the reasons the levels could not be read were written to diag.log this run
_explained = False


class Outcome(NamedTuple):
    """How getting at the upgrades went, in a form which can be sent to another machine."""

    key: str
    """Which message to show."""
    about: str
    """The game's name of the upgrade it is about, or `ALL`. Whoever shows the message names it"""
    before: int
    after: int
    full: int
    """How many of them were already at the top."""
    added: int
    """Levels added in all, when that could be counted."""


NOT_ALLOWED = Outcome("host_refused", ALL, 0, 0, 0, 0)
NO_CHARACTER = Outcome("no_character", ALL, 0, 0, 0, 0)
WENT_WRONG = Outcome("host_failed", ALL, 0, 0, 0, 0)


# Whether the upgrades the game has defined were written to diag.log this run
_listed = False


def _upgrades() -> list[Any]:
    """Every upgrade the game has defined right now."""
    global _listed
    found = [sdu for sdu in unrealsdk.find_all("OakSDUData") if sdu != sdu.Class.ClassDefaultObject]
    if found and not _listed:
        # Written the first time any are there to see, for this is the only way to see, away from
        # the game, which ones were found. Before a character is loaded the game may have none
        _listed = True
        lang.log(f"upgrades the game has defined: {len(found)}")
        for sdu in found:
            try:
                named = f"{sdu!s} called {_label(sdu)!r}"
            except Exception:  # noqa: BLE001 - nothing written to the log may get in the way
                named = "?"
            lang.log(f"   {named}")
    return found


def _level_reader(character: Any, upgrades: list[Any]) -> Callable[[Any], int | None] | None:
    """Find a way to read the level of every upgrade, or None if the game offers none."""
    global _explained
    refusals: list[str] = []
    for name, reader in _READERS:
        try:
            levels = [reader(character, sdu) for sdu in upgrades]
        except Exception as error:  # noqa: BLE001
            refusals.append(f"{name}: {error!r}")
            continue
        if all(level is None or (isinstance(level, int) and level >= 0) for level in levels):
            return lambda sdu, reader=reader: reader(character, sdu)
        refusals.append(f"{name}: gave {levels!r}")
    if not _explained:
        # Written once, for this is the only way to see, away from the game, why none worked
        _explained = True
        lang.log("upgrade levels could not be read: " + "; ".join(refusals))
    return None


def _read(reader: Callable[[Any], int | None] | None, sdu: Any) -> int | None:
    """The level of one upgrade, or None when the game will not say."""
    return (reader(sdu) or 0) if reader is not None else None


def max_out(character: Any) -> int:
    """Fill every upgrade the character can have.

    Returns how many levels that added, 0 when they were all full already, or `UNCOUNTED` when
    the levels could not be read to count them.
    """
    upgrades = _upgrades()
    if not upgrades:
        return 0
    reader = _level_reader(character, upgrades)

    added = 0
    moved = False
    for _ in range(PASSES):
        grew = False
        for sdu in upgrades:
            before = _read(reader, sdu)
            character.AddSDU(sdu)
            after = _read(reader, sdu)
            if before is None or after is None:
                continue
            added += after - before
            grew = grew or after != before
        # Only stop early once the levels have shown that they really move
        moved = moved or grew
        if reader is not None and moved and not grew:
            break

    if reader is None:
        return UNCOUNTED
    # A filled in set reads at least level one everywhere; anything less means these numbers
    # are not the levels at all
    final = [_read(reader, sdu) or 0 for sdu in upgrades]
    if any(level < 1 for level in final):
        return UNCOUNTED
    return added


def _outcome(added: int) -> tuple[str, int]:
    """Which message filling everything amounts to, and how many levels it should name."""
    if added == UNCOUNTED:
        return "sdus_filled", 0
    if added == 0:
        return "sdus_already", 0
    return "sdus_maxed", added


def level_up(character: Any, chosen: str) -> Outcome:
    """Take one upgrade, or every one of them, up one level.

    The game leaves an upgrade which is already full alone, so this cannot overshoot. The levels
    are 0 in what comes back when the game would not let them be read.
    """
    upgrades = _upgrades()
    wanted = upgrades if chosen == ALL else [sdu for sdu in upgrades if _key(sdu) == chosen]
    if not wanted:
        return Outcome("sdu_gone", chosen, 0, 0, 0, 0)
    reader = _level_reader(character, wanted)

    # The level of the first of them before and after, for the player is told about that one
    before = after = None
    full = 0
    believable = reader is not None
    for sdu in wanted:
        was = _read(reader, sdu)
        character.AddSDU(sdu)
        now = _read(reader, sdu)
        if not believable or was is None or now is None:
            continue
        if now < 1:
            # Having just added one, it cannot be at nothing: these numbers are not the levels
            believable = False
            continue
        if before is None:
            before, after = was, now
        full += now == was

    if not believable:
        return Outcome("sdu_step_all_unknown" if chosen == ALL else "sdu_step_unknown", chosen, 0, 0, 0, 0)
    if chosen == ALL:
        if full == len(wanted):
            return Outcome("sdus_already", ALL, 0, 0, full, 0)
        return Outcome("sdu_step_all_some" if full else "sdu_step_all", ALL, 0, 0, full, 0)
    if full:
        return Outcome("sdu_full", chosen, 0, after, 0, 0)
    return Outcome("sdu_first" if before == 0 else "sdu_level", chosen, before, after, 0, 0)


def _key(sdu: Any) -> str:
    """What tells one upgrade from another, and what the saved choice goes by: its name in the game."""
    name = _text(_field(sdu, "Name"))
    if name:
        return name
    # Without a name, the last stretch of where it sits in the game's files has to do
    return _text(sdu).rsplit(".", 1)[-1].rstrip("'")


def _label(sdu: Any) -> str:
    """What to call an upgrade on the screen."""
    for attribute in (DISPLAY_NAME, "DisplayName"):
        try:
            own = lang.plain(_field(sdu, attribute)).strip()
        except Exception:  # noqa: BLE001 - a name the game cannot put into words is no name
            continue
        if own:
            return own
    return lang.sdu_name(_key(sdu))


def _worded(key: str, about: str, before: int = 0, after: int = 0, full: int = 0, added: int = 0) -> str:
    """Put an outcome into words, calling the upgrade what this machine's game calls it."""
    name = next((_label(sdu) for sdu in _upgrades() if _key(sdu) == about), lang.sdu_name(about))
    return lang.text(key, name=name, before=before, after=after, full=full, count=added)


def _text(value: Any) -> str:
    """What the sdk itself says a game object is."""
    if value is None:
        return ""
    try:
        return str(value)
    except Exception:  # noqa: BLE001
        return ""


def _field(obj: Any, name: str) -> Any:
    """A field of a game object, or None should the game not give it."""
    try:
        return getattr(obj, name)
    except Exception:  # noqa: BLE001
        return None


# What the player picked: the game's name of one upgrade, or `ALL`. Kept apart from the list on
# screen, for that is worded afresh every time it is shown
_chosen = HiddenOption(identifier="Upgrade to Level", value=ALL)
_target = DropdownOption(identifier="Upgrade to Level (as shown)", value="", choices=[])
# The upgrades offered in the list last time it was brought up to date
_offered: list[Any] = []
# Whether the list is being brought up to date, so that writing to it is not mistaken for a pick
_showing = False


def _picked(_option: BaseOption, shown: str) -> None:
    """Note down what the player picked in the list, by the game's name of it."""
    if _showing:
        return
    index = _target.choices.index(shown) if shown in _target.choices else 0
    _chosen.value = ALL if index == 0 else _key(_offered[index - 1])


_target.on_change_anytime = _picked


def _refresh() -> None:
    """Bring the list of upgrades up to date with what the game has, and with the language."""
    global _offered
    _offered = _upgrades()
    keys = [_key(sdu) for sdu in _offered]
    labels = [lang.text("every_sdu")]
    for sdu in _offered:
        label = _label(sdu)
        if label in labels:
            # Two upgrades called the same thing could not be told apart in the list
            label = f"{label} ({_key(sdu)})"
        labels.append(label)
    chosen = str(_chosen.value)
    # A pick which is not there - the game has not loaded its upgrades yet, or has dropped one -
    # is shown as the first entry, and kept in case it turns up later
    index = keys.index(chosen) + 1 if chosen in keys else 0
    _show(labels, index)


def _show(labels: list[str], index: int) -> None:
    """Put a list on screen, with the given entry chosen."""
    global _showing
    _showing = True
    try:
        if _target.choices != labels:
            _target.choices = labels
        if _target.value != labels[index]:
            _target.value = labels[index]
    finally:
        _showing = False


def refresh() -> None:
    """Bring the list of upgrades up to date, whichever way the game takes it.

    Which upgrades there are is only known once in game, so this runs every time the mods menu is
    about to show the list. It never raises, for it runs while that menu is being drawn.
    """
    every = lang.text("every_sdu")
    try:
        _refresh()
    except Exception:  # noqa: BLE001 - nothing here may keep the mods menu from coming up
        lang.log(f"could not list the upgrades: {traceback.format_exc()}")
        _show([every], 0)


def _joined() -> bool:
    """Whether the local player is a client in somebody else's game."""
    return networking is not None and networking.transmission.is_client()


def _level_up(_pc: Any, character: Any, report: feedback.Report) -> None:
    """Take the chosen upgrade, or every one of them, up one level."""
    chosen = str(_chosen.value)
    if _joined():
        # The game ignores a client raising an upgrade, so the host has to be the one to do it
        multiplayer.ask_host(multiplayer.ONE_SDU_LEVEL, report, lambda: _host_level_up(chosen))
        return
    told = _worded(*level_up(character, chosen))
    lang.log(f"one level: {told}")
    report(told)


def _level_up_keybind() -> None:
    """Take an upgrade up one level while playing."""
    feedback.run(feedback.on_hud, _level_up)


def _max_out(_pc: Any, character: Any, report: feedback.Report) -> None:
    """Ask first, then fill every upgrade."""

    def confirmed() -> None:
        if _joined():
            # The game ignores a client filling upgrades, so the host has to be the one to do it
            multiplayer.ask_host(multiplayer.EVERY_SDU, report, _host_sdus)
            return
        key, count = _outcome(max_out(character))
        lang.log(f"sdus: {key}, {count} levels")
        report(_worded(key, ALL, added=count))

    feedback.ask(lang.text("sdus"), lang.text("sdus_question"), lang.text("confirm_sdus"), confirmed, report)


_level_up_button = ButtonOption(
    identifier="Level Up SDU",
    on_press=lambda _option: feedback.run(feedback.in_menu, _level_up),
)
lang.name(_level_up_button, "升 1 级", "Level Up")
lang.describe(
    _level_up_button,
    "每按一次，给“要升级的项目”里选中的那一个升 1 级，不用确认。已经是顶级的话不会变。"
    "它会存进存档。",
    "Each press takes whatever is picked under Upgrade to Level up by one level, without asking."
    " Nothing changes if it is already maxed out. This is saved with your character.",
)

kb_level_up = keybind("Level Up SDU", None, _level_up_keybind)
lang.name(kb_level_up, "SDU 升 1 级", "Level Up SDU")
lang.describe(
    kb_level_up,
    "游戏中每按一次，给“要升级的项目”里选中的那一个升 1 级。默认没有按键，想用就在这里绑。",
    "While playing, each press takes whatever is picked under Upgrade to Level up by one level."
    " No key by default - bind one here to use it.",
)

_max_out_button = ButtonOption(
    identifier="Max Out SDUs",
    on_press=lambda _option: feedback.run(feedback.in_menu, _max_out),
)
lang.name(_max_out_button, "全部 SDU 升到顶级", "Max Out Every SDU")
lang.describe(
    _max_out_button,
    "背包、银行、失物招领和各种弹药的容量一次升到顶级，不花钱也不花铱金，会先问你一次。"
    "它会存进存档，撤不回来。",
    "Backpack, bank, lost loot and every ammo capacity go to their maximum in one go, for free,"
    " after asking first. This is saved with your character and cannot be taken back.",
)

lang.name(_target, "要升级的项目", "Upgrade to Level")
lang.describe(
    _target,
    "按“升 1 级”时升哪一个。选第一项就是每个 SDU 各升 1 级。清单来自游戏，进了游戏才是齐的。",
    "What goes up a level each time Level Up is pressed. The first entry raises every SDU by one"
    " level each. The list is the game's own, and is only complete once in game.",
)

group = GroupedOption("Backpack Upgrades", [_target, _level_up_button, _max_out_button])
lang.name(group, "背包升级", "Backpack Upgrades")

# What the mod's entry lists: the setting to remember, the key to offer for rebinding, and what
# it asks of the host when the local player is a client
options: list[BaseOption] = [_chosen]
keybinds: list[KeybindType] = [kb_level_up]

if networking is not None:

    def _do_for_asker(action: str, doing: str, sender: Any, on_character: Callable[[Any], Outcome]) -> None:
        """Do something with the upgrades for whoever asked on a client, and tell them how it went.

        Only the host's copy of a character is saved, and the game ignores a client doing either
        of these, so the host is the one who has to.
        """
        transmission = networking.transmission
        name = transmission.get_player_name(sender)

        if not multiplayer.allows_clients():
            lang.log(f"refused to {doing} for {name}: client unlocks are off")
            outcome = NOT_ALLOWED
        else:
            character = game.character_of(transmission.get_player_pc(sender))
            if character is None:
                lang.log(f"cannot {doing} for {name}: no character of theirs is known here")
                outcome = NO_CHARACTER
            else:
                try:
                    outcome = on_character(character)
                except Exception:  # noqa: BLE001
                    lang.log(f"failed to {doing} for {name}: {traceback.format_exc()}")
                    logging.error(f"Cheat Kit could not {doing} for a client: {traceback.format_exc()}")
                    outcome = WENT_WRONG
        lang.log(f"told {name}: {_worded(*outcome)}")
        # The upgrade goes by its name in the game and the message by its name here, so whoever
        # asked reads it in their own language
        _sdu_note(sender, action, list(outcome))

    @networking.host.json_message
    def _host_level_up(about: str) -> None:
        """Runs on the host: raises an upgrade for whoever asked on a client."""
        _do_for_asker(
            multiplayer.ONE_SDU_LEVEL,
            "raise an upgrade",
            _host_level_up.sender,
            lambda character: level_up(character, about),
        )

    @networking.host.message
    def _host_sdus() -> None:
        """Runs on the host: fills every upgrade for whoever asked on a client."""

        def fill(character: Any) -> Outcome:
            key, count = _outcome(max_out(character))
            return Outcome(key, ALL, 0, 0, 0, count)

        _do_for_asker(multiplayer.EVERY_SDU, "fill upgrades", _host_sdus.sender, fill)

    @networking.targeted.json_message
    def _sdu_note(action: str, outcome: list) -> None:
        """Runs on whoever asked: told how the host got on."""
        multiplayer.host_answered(action)(_worded(*outcome))

    # The mod switches these on and off together with its keybinds
    network_functions: list[networking.NetworkFunction] = [_host_level_up, _host_sdus, _sdu_note]

else:
    network_functions = []
