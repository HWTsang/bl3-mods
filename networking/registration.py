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

import traceback
from collections.abc import Callable

from unrealsdk import logging
from unrealsdk.unreal import UObject

from . import diagnostics

type NetworkCallback = Callable[[UObject, str], None]

registered_callbacks: dict[str, NetworkCallback] = {}
warned_unknown_identifiers: set[str] = set()


def add_network_callback(identifier: str, callback: NetworkCallback) -> None:
    """
    Registers a callback to run when a network message with the given identifier is received.

    Network callbacks take two positional arguments:
        sender: The PlayerState of the player who sent the message.
        msg: The message which was sent.

    Args:
        identifier: The message identifier to look for.
        callback: The callback to run on messages matching the given identifier.
    """
    registered_callbacks[identifier] = callback

    # On adding the callback, allow warning about it again, in case someone goes from having the mod
    # disabled -> enabled -> disabled
    warned_unknown_identifiers.discard(identifier)


def remove_network_callback(identifier: str) -> None:
    """
    Removes a previously registered network callback.

    Args:
        identifier: The message identifier it was registered under.
    """
    registered_callbacks.pop(identifier, None)


def handle_received_message(sender: UObject, identifier: str, msg: str) -> None:
    """
    Handles a message being received on the game instance it's intended for.

    Args:
        sender: The PlayerState of the player who sent it.
        identifier: The message identifier.
        msg: The received message.
    """
    callback = registered_callbacks.get(identifier)
    if callback is None:
        if identifier not in warned_unknown_identifiers:
            logging.warning(f"Received a network message with unknown identifier: {identifier}")
            logging.warning("Are you sure you have all the same mods enabled as the other players?")
            diagnostics.log(f"rx unknown identifier {identifier} - is the other player missing a mod?")
            warned_unknown_identifiers.add(identifier)
        return

    diagnostics.log(f"rx {identifier} ({len(msg)} chars)")
    try:
        callback(sender, msg)
    except Exception:  # noqa: BLE001
        diagnostics.log("   handler raised:\n" + traceback.format_exc())
        traceback.print_exc()
