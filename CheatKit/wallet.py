"""Money and eridium, for whoever asks for them. Works the same hosting a game or having joined
one: the game takes a request for money from whichever player made it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import unrealsdk
from mods_base import (
    BaseOption,
    ButtonOption,
    DropdownOption,
    GroupedOption,
    KeybindType,
    keybind,
)

from . import feedback, lang

# Where the game keeps its definitions of the currencies
CATEGORIES = "/Game/Gear/_Shared/_Design/InventoryCategories/"
MONEY = "InventoryCategory_Money"
ERIDIUM = "InventoryCategory_Eridium"

# The choices are written the same way in both languages, so they double as what gets saved.
# Each press adds the one chosen, so the steps are close together at the bottom, where control
# matters, and far apart at the top. The largest is kept well within what one request can carry
MONEY_AMOUNTS = (
    "$1,000", "$5,000", "$10,000", "$50,000", "$100,000", "$500,000",
    "$1,000,000", "$5,000,000", "$10,000,000", "$50,000,000", "$100,000,000",
)
ERIDIUM_AMOUNTS = ("100", "500", "1,000", "5,000")
# What a fresh install adds per press
DEFAULT_MONEY = "$1,000,000"
DEFAULT_ERIDIUM = "500"

# Ways the wallet may be read back, each tried until one gives a number.
# They are only guesses at where the game keeps the total, so none of them is relied upon.
# Each is named by where it looks, for the log
_READERS: tuple[tuple[str, Callable[[Any, Any], Any]], ...] = (
    (
        "InventoryComponent.GetCategoryItemQuantity",
        lambda pc, money: pc.OakCharacter.GetInventoryComponent().GetCategoryItemQuantity(money),
    ),
    (
        "OakCharacterInventory.GetCategoryItemQuantity",
        lambda pc, money: pc.OakCharacter.OakCharacterInventory.GetCategoryItemQuantity(money),
    ),
)
# Which of the above worked, once one has
_reader: int | None = None
# Whether a reading was ever seen to move after money was added, which is what shows a reading
# is really the wallet and not some other number
_trusted = False
# Whether the reasons the wallet could not be read were written to diag.log this run
_explained = False


def _number(choice: str) -> int:
    """Read one of the choices above as a plain number."""
    return int(choice.replace("$", "").replace(",", ""))


def _category(name: str) -> Any:
    """The game's definition of one of the currencies."""
    return unrealsdk.find_object("InventoryCategoryData", f"{CATEGORIES}{name}.{name}")


def _balance(pc: Any) -> int | None:
    """How much money the player has, or None if the game will not say."""
    global _reader, _explained
    money = _category(MONEY)
    # The way which worked last time is tried first
    order = sorted(range(len(_READERS)), key=lambda index: index != _reader)
    refusals: list[str] = []
    for index in order:
        name, reader = _READERS[index]
        try:
            value = int(reader(pc, money))
        except Exception as error:  # noqa: BLE001
            refusals.append(f"{name}: {error!r}")
            continue
        _reader = index
        return value
    _reader = None
    if not _explained:
        # Written once, for this is the only way to see, away from the game, why none worked
        _explained = True
        lang.log("the wallet could not be read: " + "; ".join(refusals))
    return None


def _give(pc: Any, name: str, amount: int, added_text: str) -> str:
    """Put one currency in the player's wallet.

    Returns what to tell them, with the new balance when the game let its wallet be read.
    """
    global _trusted

    before = _balance(pc) if name == MONEY else None
    pc.ServerAddCurrency(amount, _category(name))
    after = _balance(pc) if before is not None else None

    if before is not None and after is not None and after > before:
        _trusted = True
    log = f"{name}: added {amount}"
    if after is not None:
        log += f", balance {before} -> {after}"
    lang.log(log)

    if _trusted and after is not None:
        return f"{added_text}\n{lang.text('balance', balance=after)}"
    return added_text


def _money(pc: Any, _character: Any, report: feedback.Report) -> None:
    """Add money to the player's own wallet."""
    amount = _number(_money_amount.value)
    report(_give(pc, MONEY, amount, lang.text("money_added", amount=amount)))


def _eridium(pc: Any, _character: Any, report: feedback.Report) -> None:
    """Add eridium to the player's own wallet."""
    amount = _number(_eridium_amount.value)
    report(_give(pc, ERIDIUM, amount, lang.text("eridium_added", amount=amount)))


def _money_keybind() -> None:
    """Add money while playing."""
    feedback.run(feedback.on_hud, _money)


_money_amount = DropdownOption(
    identifier="Money Amount",
    value=DEFAULT_MONEY,
    choices=list(MONEY_AMOUNTS),
)
lang.name(_money_amount, "每次加钱数额", "Money per Press")
lang.describe(
    _money_amount,
    "每按一次“加钱”加多少。想加得准就选小一点，多按几次。",
    "How much money one press of Add Money gives you. Pick a smaller amount and press more"
    " times to land on an exact figure.",
)

_add_money = ButtonOption(
    identifier="Add Money",
    on_press=lambda _option: feedback.run(feedback.in_menu, _money),
)
lang.name(_add_money, "加钱", "Add Money")
lang.describe(
    _add_money,
    "每按一次加一笔钱，数额在“每次加钱数额”里选。钱加了就减不掉。",
    "Each press adds money - see Money per Press. Money added cannot be taken back out.",
)

_eridium_amount = DropdownOption(
    identifier="Eridium Amount",
    value=DEFAULT_ERIDIUM,
    choices=list(ERIDIUM_AMOUNTS),
)
lang.name(_eridium_amount, "每次加铱金数额", "Eridium per Press")
lang.describe(
    _eridium_amount,
    "每按一次“加铱金”加多少。",
    "How much eridium one press of Add Eridium gives you.",
)

_add_eridium = ButtonOption(
    identifier="Add Eridium",
    on_press=lambda _option: feedback.run(feedback.in_menu, _eridium),
)
lang.name(_add_eridium, "加铱金", "Add Eridium")
lang.describe(
    _add_eridium,
    "每按一次加一笔铱金，数额在“每次加铱金数额”里选。",
    "Each press adds eridium - see Eridium per Press.",
)

kb_add_money = keybind("Add Money", None, _money_keybind)
lang.name(kb_add_money, "加钱", "Add Money")
lang.describe(
    kb_add_money,
    "游戏中每按一下就加一笔钱，数额在“每次加钱数额”里选。默认没有按键，免得误触。",
    "While playing, each press adds money - see Money per Press. No key by default, so it"
    " cannot go off by accident.",
)

group = GroupedOption("Wallet", [_money_amount, _add_money, _eridium_amount, _add_eridium])
lang.name(group, "钱包", "Wallet")

# What the mod's entry lists: the settings to remember, and the keys to offer for rebinding
options: list[BaseOption] = [_money_amount, _eridium_amount]
keybinds: list[KeybindType] = [kb_add_money]
network_functions: list = []
