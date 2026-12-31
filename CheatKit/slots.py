"""Open the equipment slots the story would otherwise open one by one: the third and fourth
weapon slots, the class mod, the artifact."""

from __future__ import annotations

import traceback
from dataclasses import dataclass
from typing import Any

from mods_base import BaseOption, ButtonOption, GroupedOption, KeybindType
from unrealsdk import logging

try:
    import networking  # pyright: ignore[reportMissingImports]
except ImportError:
    # Without it this still works when hosting or playing alone
    networking = None

from . import feedback, game, lang, multiplayer

# What a slot holds, by the word its item category is named after in the game's files
KINDS = ("weapon", "shield", "grenade", "classmod", "artifact", "trinket")
UNKNOWN = "other"


@dataclass
class Slot:
    """One equipment slot of a character."""

    index: int
    """Where it sits in the character's list."""
    data: Any
    """The game's definition of the slot, which is what unlocks it."""
    kind: str
    """What it holds, one of `KINDS`, or `UNKNOWN`."""
    ordinal: int
    """Which of its kind it is, counting from one."""
    enabled: bool
    own_name: str
    """What the game itself calls it, for kinds this mod does not know."""

    @property
    def name(self) -> str:
        """What to call it in the player's language."""
        return lang.slot_name(self.kind, self.ordinal, self.own_name)

    @property
    def as_message(self) -> list:
        """Enough for another machine to name it in its own player's language."""
        return [self.kind, self.ordinal, self.own_name]


def _field(obj: Any, name: str) -> Any:
    """A field of a game object, or None should the game not give it."""
    try:
        return getattr(obj, name)
    except Exception:  # noqa: BLE001
        return None


def _own_name(data: Any) -> str:
    """What the game calls a slot, falling back to the name of its definition."""
    for attribute in ("DisplayName", "Name"):
        try:
            text = lang.plain(_field(data, attribute)).strip()
        except Exception:  # noqa: BLE001 - a definition need not have either
            continue
        if text:
            return text
    return "?"


def _kind_of(data: Any) -> str:
    """Work out what a slot holds from its item category."""
    try:
        squashed = lang.plain(_field(data, "InventoryCategory")).lower().replace("_", "").replace(" ", "")
    except Exception:  # noqa: BLE001 - a definition need not have one
        return UNKNOWN
    return next((kind for kind in KINDS if kind in squashed), UNKNOWN)


def _text(value: Any) -> str:
    """What the sdk itself says a game object is, for the log."""
    if value is None:
        return "?"
    try:
        return str(value)
    except Exception:  # noqa: BLE001 - nothing written to the log may get in the way
        return "?"


# What was last written to diag.log about a character's slots, so that each state of them is
# written once
_described: tuple[object, ...] | None = None


def _describe(character: Any, slots: list[Slot]) -> None:
    """Write to diag.log what the game says about each of a character's slots.

    This is the only way to see, away from the game, whether the slots are being read right: what
    their definitions are called, what item category each has, and which are open.
    """
    global _described
    state = (id(character), tuple((_text(slot.data), slot.enabled) for slot in slots))
    if state == _described:
        return
    _described = state
    lang.log(f"slots of {_text(character)}: {len(slots)}")
    for slot in slots:
        kind = _text(_field(_field(slot.data, "Class"), "Name"))
        category = _text(_field(slot.data, "InventoryCategory"))
        lang.log(
            f"   #{slot.index} {_text(slot.data)} [{kind}] category {category}"
            f" called {slot.own_name!r} -> {slot.kind} #{slot.ordinal},"
            f" {'open' if slot.enabled else 'locked'}"
        )


def read(character: Any) -> list[Slot]:
    """List the character's equipment slots, locked and unlocked alike."""
    slots = []
    seen: dict[str, int] = {}
    for index, entry in enumerate(character.EquippedInventory.InventorySlots):
        data = entry.SlotData
        if data is None:
            continue
        kind = _kind_of(data)
        seen[kind] = seen.get(kind, 0) + 1
        slots.append(Slot(index, data, kind, seen[kind], bool(entry.Enabled), _own_name(data)))
    _describe(character, slots)
    return slots


def locked(character: Any) -> list[Slot]:
    """The character's slots which the story has not opened yet."""
    return [slot for slot in read(character) if not slot.enabled]


def unlock(character: Any, wanted: list[Slot]) -> list[Slot]:
    """Unlock the given slots. Returns which of them are unlocked afterwards.

    This is the same thing the game does when a mission rewards a slot, and again when it loads
    a save. A slot which the character does not have is ignored, so this cannot open anything the
    character was never meant to have.
    """
    for slot in wanted:
        character.EnableInventorySlot(slot.data, True)
    now_open = {slot.index for slot in read(character) if slot.enabled}
    opened = [slot for slot in wanted if slot.index in now_open]
    if len(opened) < len(wanted):
        # read() has just written what the game says about every one of them
        lang.log(f"{len(wanted) - len(opened)} of the slots asked for did not unlock")
    if opened:
        lang.log(f"unlocked: {lang.list_names([slot.name for slot in opened])}")
    return opened


def _names(slots: list[list]) -> list[str]:
    """Name slots which arrived as messages, on whichever machine is doing the telling."""
    return [lang.slot_name(kind, ordinal, own_name) for kind, ordinal, own_name in slots]


def _outcome(was_locked: list[Slot], opened: list[Slot]) -> tuple[str, list[list]]:
    """Which message an unlock amounts to, and the slots it should name."""
    if not was_locked:
        return "nothing_locked", []
    if not opened:
        return "nothing_unlocked", []
    return "unlocked", [slot.as_message for slot in opened]


def _message(key: str, slots: list[list]) -> str:
    return lang.text(key, names=lang.list_names(_names(slots)))


def _joined() -> bool:
    """Whether the local player is a client in somebody else's game."""
    return networking is not None and networking.transmission.is_client()


def _ask_host(action: str, report: feedback.Report) -> None:
    """Ask the host to unlock, since only the host's copy of a character is saved."""
    multiplayer.ask_host(action, report, lambda: _host_unlock(action))


def _unlock_next(_pc: Any, character: Any, report: feedback.Report) -> None:
    """Unlock whichever locked slot comes first."""
    if _joined():
        _ask_host(multiplayer.NEXT_SLOT, report)
        return
    was_locked = locked(character)
    report(_message(*_outcome(was_locked, unlock(character, was_locked[:1]))))


def _unlock_all(_pc: Any, character: Any, report: feedback.Report) -> None:
    """Ask first, then unlock every locked slot."""
    was_locked = locked(character)
    if not was_locked:
        report(lang.text("nothing_locked"))
        return

    def confirmed() -> None:
        if _joined():
            _ask_host(multiplayer.EVERY_SLOT, report)
            return
        report(_message(*_outcome(was_locked, unlock(character, was_locked))))

    names = lang.list_names([slot.name for slot in was_locked])
    feedback.ask(
        lang.text("unlock_all"),
        lang.text("unlock_all_question", names=names),
        lang.text("confirm_unlock"),
        confirmed,
        report,
    )


_unlock_next_button = ButtonOption(
    identifier="Unlock Next Slot",
    on_press=lambda _option: feedback.run(feedback.in_menu, _unlock_next),
)
lang.name(_unlock_next_button, "解锁下一个栏位", "Unlock Next Slot")
lang.describe(
    _unlock_next_button,
    "解锁第一个还锁着的栏位。剧情锁着的是武器栏 3、武器栏 4、职业模组栏和遗物栏。解锁会存进存档。",
    "Unlocks the first slot which is still locked. The story locks weapon slots 3 and 4, the class"
    " mod slot and the artifact slot. Unlocks are saved with your character.",
)

_unlock_all_button = ButtonOption(
    identifier="Unlock All Slots",
    on_press=lambda _option: feedback.run(feedback.in_menu, _unlock_all),
)
lang.name(_unlock_all_button, "解锁全部栏位", "Unlock Every Slot")
lang.describe(
    _unlock_all_button,
    "一次解锁所有还锁着的栏位，会先列出来问你一次。解锁会存进存档，撤不回来。",
    "Unlocks every slot which is still locked, listing them and asking first. Unlocks are saved"
    " with your character and cannot be taken back.",
)

group = GroupedOption("Slots", [_unlock_next_button, _unlock_all_button])
lang.name(group, "栏位", "Slots")

# What the mod's entry lists: the settings to remember, and the keys to offer for rebinding
options: list[BaseOption] = []
keybinds: list[KeybindType] = []

if networking is not None:

    def _unlock_on_host(action: str, character: Any) -> tuple[str, list[list]]:
        """The outcome of doing whichever unlock was asked for on the given character."""
        was_locked = locked(character)
        wanted = was_locked if action == multiplayer.EVERY_SLOT else was_locked[:1]
        return _outcome(was_locked, unlock(character, wanted))

    @networking.host.json_message
    def _host_unlock(action: str) -> None:
        """Runs on the host: unlocks for whoever asked on a client."""
        sender = _host_unlock.sender
        transmission = networking.transmission
        name = transmission.get_player_name(sender)

        if not multiplayer.allows_clients():
            lang.log(f"refused to unlock for {name}: client unlocks are off")
            _unlock_note(sender, action, "host_refused", [])
            return

        character = game.character_of(transmission.get_player_pc(sender))
        if character is None:
            lang.log(f"cannot unlock for {name}: no character of theirs is known here")
            _unlock_note(sender, action, "no_character", [])
            return

        try:
            key, slots = _unlock_on_host(action, character)
        except Exception:  # noqa: BLE001
            lang.log(f"unlocking for {name} went wrong: {traceback.format_exc()}")
            logging.error(f"Cheat Kit could not unlock for a client: {traceback.format_exc()}")
            _unlock_note(sender, action, "host_failed", [])
            return

        lang.log(f"unlocked for {name}: {_message(key, slots)}")
        # The message is named, not worded: whoever asked reads it in their own language
        _unlock_note(sender, action, key, slots)

    @networking.targeted.json_message
    def _unlock_note(action: str, key: str, slots: list[list]) -> None:
        """Runs on whoever asked: told how the host got on."""
        multiplayer.host_answered(action)(_message(key, slots))

    # The mod switches these on and off together with its keybinds
    network_functions: list[networking.NetworkFunction] = [_host_unlock, _unlock_note]

else:
    network_functions = []
