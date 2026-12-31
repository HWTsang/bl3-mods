"""Cheat Kit - money, eridium, every equipment slot, every backpack upgrade and every vehicle, on
demand."""

from __future__ import annotations

from collections.abc import Iterator

from mods_base import BaseOption, DropdownOption, GroupedOption, KeybindOption, Mod, build_mod
from unrealsdk import logging

try:
    import networking  # pyright: ignore[reportMissingImports]
except ImportError:
    # Without it everything still works, just not for players who joined somebody else's game
    networking = None

from . import feedback, lang, multiplayer, slots, upgrades, vehicles, wallet

# Each thing the mod can do is a module like these: its settings, its keys, and what it asks of
# the host when the local player is a client
FEATURES = (wallet, slots, upgrades, vehicles, multiplayer)

# Named both ways round, so that whoever picks the wrong one can still find their way back
_language = DropdownOption(
    identifier="Language",
    value=lang.ZH,
    choices=[lang.ZH, lang.EN],
    display_name="语言 / Language",
    description="提示和设置名称用哪种语言显示。 Which language to show messages and setting names in.",
    on_change_anytime=lambda option, choice: lang.set_language(choice),
)


class CheatKitMod(Mod):
    """One entry in the mods menu, with a titled section of settings for each thing it does."""

    def iter_display_options(self) -> Iterator[BaseOption]:
        yield _language
        # The upgrades to choose from are only known once in game, so the list is brought up to
        # date every time it is about to be shown
        upgrades.refresh()
        for feature in FEATURES:
            # A section with nothing but buttons in it has no setting to remember, yet is still
            # the whole point of the section
            if any(not option.is_hidden for option in feature.group.children):
                yield feature.group
        if any(not bind.is_hidden for bind in self.keybinds):
            yield GroupedOption(
                "Keybinds",
                [KeybindOption.from_keybind(bind) for bind in self.keybinds],
            )


mod = build_mod(
    cls=CheatKitMod,
    options=[_language, *(option for feature in FEATURES for option in feature.options)],
    keybinds=[*(bind for feature in FEATURES for bind in feature.keybinds)],
)

# The saved settings have been read by now, so everything is already in the player's language
lang.describe(
    mod,
    "想加就加：钱和铱金按一下就到账，数额自己选；武器栏 3、武器栏 4、职业模组栏和遗物栏不用等剧情；"
    "背包、银行、失物招领和弹药的 SDU 可以一级一级升，也可以一键升满；载具和部件全部解锁。"
    "联机当客机时，栏位和 SDU 由主机代做，所以主机也要装上并启用本模组；加钱和解锁载具不用。",
    "On demand: money and eridium at the press of a button, in amounts you pick; weapon slots 3 and"
    " 4, the class mod and artifact slots without waiting for the story; backpack, bank, lost loot"
    " and ammo SDUs a level at a time, or all at once; every vehicle and part unlocked. When you"
    " have joined somebody else's game, slots and SDUs are done by the host, so the host needs this"
    " mod as well - money and vehicle unlocks do not.",
)

# A disabled mod says so, rather than doing anything
feedback.is_enabled = lambda: mod.is_enabled

if networking is not None:
    networking.add_network_functions(
        mod,
        [*(func for feature in FEATURES for func in feature.network_functions)],
    )

# Switched on from the first launch, so that it works straight away. The menu remembers the
# choice made there afterwards
if not mod.settings_file.exists():
    mod.enable()

lang.log(
    f"loaded version {mod.version}; networking "
    + ("not installed" if networking is None else ".".join(str(part) for part in networking.__version_info__)),
)
logging.info(f"Cheat Kit {mod.version} loaded")
