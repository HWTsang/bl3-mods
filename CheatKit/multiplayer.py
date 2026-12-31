"""Who may unlock things when playing with other people, and remembering what the host still owes
an answer to."""

from __future__ import annotations

import time
from collections.abc import Callable

from mods_base import BaseOption, BoolOption, GroupedOption, KeybindType

from . import feedback, lang

_client_unlocking = BoolOption(
    identifier="Client Unlocks",
    value=True,
    true_text="允许",
    false_text="禁止",
)
lang.label(_client_unlocking, "true_text", "允许", "Allow")
lang.label(_client_unlocking, "false_text", "禁止", "Disallow")
lang.describe(
    _client_unlocking,
    "联机时当主机的一方：客机能不能解锁栏位、升级 SDU。"
    "加钱和解锁载具不归这里管，谁装了本模组谁就能加自己的钱、解锁自己的载具。",
    "In multiplayer, when you are the host: should clients be allowed to unlock slots and max out"
    " SDUs. Money and vehicle unlocks are not covered by this - anyone with this mod can add to"
    " their own wallet and unlock vehicles for themselves.",
)

group = GroupedOption("Multiplayer", [_client_unlocking])
lang.name(group, "联机", "Multiplayer")

# What the mod's entry lists: the settings to remember, and the keys to offer for rebinding
options: list[BaseOption] = [_client_unlocking]
keybinds: list[KeybindType] = []
network_functions: list = []

# What can be asked of the host. Each doubles as the label which matches an answer up with the
# place the player is waiting for it
NEXT_SLOT = "next slot"
EVERY_SLOT = "every slot"
ONE_SDU_LEVEL = "one sdu level"
EVERY_SDU = "every sdu"

# Seconds after which a request which the host has not answered is not going to be
HOST_ANSWER_TIMEOUT = 5.0

_clock = time.monotonic
# When the last request went to the host, if it is still waiting for an answer
_unanswered: float | None = None
# Where each request which is still waiting was made from, so the answer arrives the same way
_waiting: dict[str, feedback.Report] = {}


def allows_clients() -> bool:
    """Whether the host lets clients unlock things."""
    return bool(_client_unlocking.value)


def ask_host(action: str, report: feedback.Report, send: Callable[[], None]) -> None:
    """Send the host a request, remembering where the player is waiting to hear how it went.

    Args:
        action: What is being asked for, to match the answer up with.
        report: Where the player asked from.
        send: The message which carries the request to the host.
    """
    global _unanswered

    if _unanswered is not None and _clock() - _unanswered > HOST_ANSWER_TIMEOUT:
        # Nothing ever came back, so the host has no way to take this request
        lang.log("   the host never answered an earlier request")
        report(lang.text("host_silent"))
    _unanswered = _clock()
    _waiting[action] = report
    lang.log(f"joined somebody else's game: asking the host for {action}")
    send()


def host_answered(action: str) -> feedback.Report:
    """Where the player is waiting to hear about the answer to their request.

    Falls back to the hud, for an answer which nobody here is waiting for.
    """
    global _unanswered
    _unanswered = None
    return _waiting.pop(action, feedback.on_hud)
