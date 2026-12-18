# This file is part of the BL3/WL Oak Mod Manager's networking module, adapted from the Willow SDK.
# <https://github.com/bl-sdk/oak-mod-manager>
#
# The Oak Mod Manager is free software: you can redistribute it and/or modify it under the terms of
# the GNU Lesser General Public License Version 3 as published by the Free Software Foundation.
#
# The Oak Mod Manager is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
# without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Lesser General Public License for more details.
#
# You should have received a copy of the GNU General Public License along with the Oak Mod Manager.
# If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

import time
import traceback
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from unrealsdk.hooks import Type

from mods_base import hook

from . import diagnostics, transmission

if TYPE_CHECKING:
    from unrealsdk.unreal import UObject

# The engine imposes some sort of bandwidth cap on messages between players. This file implements a
# message queue, and only transmits a handful of messages per tick, to try avoid running into it.

MAX_MESSAGES_PER_TICK = 1
# How long the "waiting for the host" notice stays out of the way before it may be shown again
NOTICE_COOLDOWN = 8.0

type Message = BroadcastMessage | TargetedMessage


def broadcast(identifier: str, msg: str) -> None:
    """
    Queues up a message to broadcasts to all players.

    Args:
        identifier: The message identifier.
        msg: The message to broadcast.
    """
    message_queue.append(BroadcastMessage(identifier, msg))
    diagnostics.log(f"tx broadcast {identifier} ({len(msg)} chars)")
    tick_hook.enable()


def transmit(player_state: UObject, identifier: str, msg: str) -> None:
    """
    Queues up a message to be transmitted to a player.

    Args:
        player_state: The PlayerState of the player to transmit to.
        identifier: The message identifier.
        msg: The message to transmit.
    """
    message_queue.append(
        TargetedMessage(transmission.get_player_id(player_state), identifier, msg),
    )
    diagnostics.log(
        f"tx targeted {identifier} -> {transmission.get_player_name(player_state)}"
        f" ({len(msg)} chars)",
    )
    tick_hook.enable()


@dataclass
class BroadcastMessage:
    identifier: str
    msg: str

    def send(self) -> None:
        """Transmits this message."""
        transmission.broadcast(self.identifier, self.msg)


@dataclass
class TargetedMessage:
    player_id: int
    identifier: str
    msg: str

    def send(self) -> None:
        """Transmits this message."""
        # Find the relevant PlayerState object again
        # Every level change creates a new object, so we can't just store a weak pointer, have to
        # look it up using the player id
        player_state = transmission.find_player_by_id(self.player_id)
        if player_state is None:
            # If we failed to find it, the player must have left, just silently drop it
            diagnostics.log(f"   dropped {self.identifier}, player {self.player_id} is gone")
            return

        transmission.transmit(player_state, self.identifier, self.msg)


message_queue: deque[Message] = deque()

# Messages a client wants to send before the host has confirmed it also runs this module. See the
# docstring in transmission.py for why they must wait
held_for_host: deque[Message] = deque()
_last_notice_at = float("-inf")


def _notice(message: str) -> None:
    """Tells the player why nothing is happening. At most once in a while, this is easy to trigger."""
    global _last_notice_at
    now = time.monotonic()
    if now - _last_notice_at < NOTICE_COOLDOWN:
        return
    _last_notice_at = now
    try:
        from ui_utils import show_hud_message, show_modal_tutorial_message  # noqa: PLC0415

        # A large message in the middle of the screen, which can actually be read; the small hud one
        # as well, since the game may hold a tutorial message back while a menu is open
        show_modal_tutorial_message("Networking", message)
        show_hud_message("Networking", message, 5)
    except Exception:  # noqa: BLE001
        diagnostics.log("   could not show a notice:\n" + traceback.format_exc())


def hold(message: Message) -> None:
    """Puts a message aside until the host has said that it also runs this module."""
    reason = transmission.give_up_reason()
    if reason:
        # Waiting was given up on before this arrived. Holding it would leave the player looking at
        # "connecting" forever
        diagnostics.log(f"   dropped {message.identifier}: done waiting for the host")
        _notice(reason)
        return
    if not held_for_host:
        _notice("正在连接主机… / Connecting to the host")
        diagnostics.log("   asked for the host, messages are waiting")
    held_for_host.append(message)
    diagnostics.log(f"   holding {message.identifier} until the host answers")


def release_held() -> None:
    """Called once the host has answered - anything waiting for it may now be sent."""
    if not held_for_host:
        return
    waiting = len(held_for_host)
    while held_for_host:
        message_queue.appendleft(held_for_host.pop())
    diagnostics.log(f"   {waiting} message(s) no longer waiting for the host")
    tick_hook.enable()


def drop_held(reason: str) -> None:
    """Called when it has become clear the host will never answer."""
    for message in held_for_host:
        diagnostics.log(f"   dropped {message.identifier}: {reason}")
    if held_for_host:
        _notice(reason)
    held_for_host.clear()


@hook(transmission.TICK_FUNC, Type.POST, immediately_enable=True)
def tick_hook(*_1: Any) -> None:  # noqa: D103
    for _2 in range(MAX_MESSAGES_PER_TICK):
        if len(message_queue) == 0:
            tick_hook.disable()
            return

        message = message_queue.popleft()
        if not transmission.host_ready() and transmission.goes_to_host(
            getattr(message, "player_id", None),
        ):
            # A client can only reach the host through a function which renames them if the host
            # does not run this module too - wait until the host has said it does
            hold(message)
            continue

        try:
            message.send()
        except Exception:  # noqa: BLE001 - a level change can pull the rug out mid send
            diagnostics.log("   could not send:\n" + traceback.format_exc())
