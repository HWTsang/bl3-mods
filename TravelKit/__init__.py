"""Travel Kit - teleport to the waypoint on your map, and summon a vehicle at your feet."""

from __future__ import annotations

from collections.abc import Iterator

from mods_base import BaseOption, DropdownOption, GroupedOption, KeybindOption, Mod, build_mod
from unrealsdk import logging

try:
    import networking  # pyright: ignore[reportMissingImports]
except ImportError:
    # Without it everything still works, just not for players who joined somebody else's game
    networking = None

from . import lang, map_teleport, vehicles

# Each thing the mod can do is a module like these: its settings, its keys, its host side
FEATURES = (map_teleport, vehicles)

# Named both ways round, so that whoever picks the wrong one can still find their way back
_language = DropdownOption(
    identifier="Language",
    value=lang.ZH,
    choices=[lang.ZH, lang.EN],
    display_name="语言 / Language",
    description="提示和设置名称用哪种语言显示。 Which language to show messages and setting names in.",
    on_change_anytime=lambda option, choice: lang.set_language(choice),
)


class TravelKitMod(Mod):
    """One entry in the mods menu, with a titled section of settings for each thing it does."""

    def iter_display_options(self) -> Iterator[BaseOption]:
        yield _language
        for feature in FEATURES:
            if any(not option.is_hidden for option in feature.options):
                yield feature.group
        if any(not bind.is_hidden for bind in self.keybinds):
            yield GroupedOption(
                "Keybinds",
                [KeybindOption.from_keybind(bind) for bind in self.keybinds],
            )


mod = build_mod(
    cls=TravelKitMod,
    options=[_language, *(option for feature in FEATURES for option in feature.options)],
    keybinds=[*(bind for feature in FEATURES for bind in feature.keybinds)],
    on_enable=map_teleport.on_enable,
    on_disable=map_teleport.on_disable,
)

# The saved settings have been read by now, so everything is already in the player's language
lang.describe(
    mod,
    "把两样赶路工具放在一处：传送到地图上放的图钉；在脚下召唤载具。"
    "联机当客机时也能用，由主机代做，所以主机也要装本模组和 Networking 模组。",
    "Two ways to get around, in one place: teleport to the waypoint on your map, and summon a "
    "vehicle at your feet. Both also work when you have joined somebody else's game - the host "
    "does it for you, so the host needs this mod and the Networking mod as well.",
)

if networking is not None:
    networking.add_network_functions(
        mod,
        [*(func for feature in FEATURES for func in feature.network_functions)],
    )

lang.log(
    f"loaded version {mod.version}; networking "
    + ("not installed" if networking is None else ".".join(str(part) for part in networking.__version_info__)),
)
logging.info(f"Travel Kit {mod.version} loaded")
