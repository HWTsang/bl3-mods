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

"""
This file implements the low level transmission between players.

To start with, we need to go over how unreal's replication works, at least wrt. to how we use it.

The current World points to the current GameState, which has an array of PlayerState objects. These
contain the minimal required info to replicate the remote players - importantly for us, the array is
synced between all players, entries are added/removed as they join/leave. We use each player's
PlayerState::PlayerId to tell them apart (object names are NOT stable).

Now another set of objects we're interested in are the PlayerControllers, which are replicated a
little differently. The host can see every player controller in the current game, but each client
can only see their own.

The networking module the willow sdk ships with relies on PlayerController:ServerSpeech, which oak
games don't have. Instead we use the two closest functions, as proposed in bl-sdk/oak-mod-manager#58:

// Engine.PlayerController:ServerChangeName
reliable server function ServerChangeName(string S)

// Engine.PlayerController:ClientMessage
reliable client function ClientMessage(string S, name Type, float MsgLifeTime)

Firstly, since both of these functions are reliable, we don't need to implement any sequencing or
ack mechanisms, the engine takes care of it for us.

Since ServerChangeName is a server function, when anyone calls it, it runs on the host, on the host's
copy of the player controller that triggered it. When the host itself calls it, it just runs there.
This gives us a client -> server message.

Conversely ClientMessage is a client function, so when called it runs on the relevant client. This
covers server -> client messages.

The one case we're still missing is client -> client messages, which we implement with a jump
through the server.

ServerChangeName only takes a single string, so who the message is for and which function it belongs
to are serialized into it. ClientMessage has a spare name and float, so they carry the function
identifier and the sender's player id:

ServerChangeName  | ClientMessage | Usage
:-----------------|:--------------|:------------------------------------------------
(none)            | Type          | The message identifier.
S                 | S             | The user defined string being transmitted.
encoded in S      | MsgLifeTime   | A player id - see the table below.

Player ID Usage
Function         | Broadcast Message | Targeted Message
:----------------|:------------------|:----------------
ServerChangeName | Unused            | Target's, encoded in S
ClientMessage    | Original Sender's | Original Sender's

Since MsgLifeTime is a float, while player ids are ints, there's the possibility of losing
precision. In practice the ids stay low, so we just throw when this happens.

Unlike ServerSpeech, ServerChangeName has a real job - renaming the player. A message which reached
a host that doesn't run this module would be carried out, renaming the sender to a lump of json. So
a client only ever sends one after the host has said that it runs this module too - in a client
message, which only a host can send it. The host says so when asked, the client asking with a
message which is harmless either way: ServerChangeName(<the sender's current name>), see
`_send_hello`. And it says so on its own initiative, since a game need not tell a player the name
its host knows it by, see `_offer_connection`. Either way the client then says that it got the
word, see `_become_ready`.

"""

from __future__ import annotations

import time
import traceback
import zlib
from typing import TYPE_CHECKING, Any

import unrealsdk
from unrealsdk import logging
from unrealsdk.hooks import Block, Type, has_hook
from unrealsdk.unreal import UObject, WrappedStruct

from mods_base import ENGINE, get_pc, hook

from . import diagnostics
from .registration import add_network_callback, handle_received_message, remove_network_callback

if TYPE_CHECKING:
    from unrealsdk.unreal import BoundFunction

# Since we have a limited amount of bandwidth, and since we're transmitting them, try keep the
# message types a bit shorter
CUSTOM_MESSAGE = "!oak_nw:"
TO_HOST = "h"
BROADCAST = "b"
TARGETED = "t"
# Client -> host messages pack everything into a single string, this keeps the pieces apart. Json
# never contains a raw control character, and identifiers are python module paths
SEPARATOR = "\x1f"

# The range where float32s still have integer precision
VALID_SENDER_ID_RANGE = range(-0x1000000, 0x1000000)

CLIENT_MESSAGE_FUNC = "/Script/Engine.PlayerController:ClientMessage"
SERVER_CHANGE_NAME_FUNC = "/Script/Engine.PlayerController:ServerChangeName"
# The hud is drawn once per frame whenever a level is being played, which is exactly when there is
# anyone to send messages to. Oak games have no PlayerController:PlayerTick to hook instead
TICK_FUNC = "/Script/Engine.HUD:ReceiveDrawHUD"

# ENetMode: standalone, dedicated server, listen server, client
NM_CLIENT = 3

FUNC_NET_FLAGS = (
    (0x00000040, "Net"),
    (0x00000080, "Reliable"),
    (0x00000200, "Exec"),
    (0x00000400, "Native"),
    (0x00004000, "Multicast"),
    (0x00200000, "Server"),
    (0x01000000, "Client"),
)

# The reply to the handshake described in the module docstring
HELLO_REPLY_ID = "networking.transmission:_hello"
# Bumped whenever the message format changes in a way the other side has to know about
PROTOCOL = "1"
# Seconds to wait before giving up on a hello and sending another
HELLO_RETRY_DELAYS = (2.0, 3.0, 5.0, 8.0)
SELF_TEST_ID = "networking.transmission:_self_test"
# The other way round: the host tells each client it can see that it runs this module, and the
# client says when it got that - see the module docstring
OFFER_ID = "networking.transmission:_offer"
CONFIRM_ID = "networking.transmission:_here"
# Seconds before telling somebody again when they have not said they got it, until it settles into a
# slow repetition
OFFER_DELAYS = (2.0, 4.0, 8.0, 16.0, 32.0, 60.0)
# How often to look at who else is in the session
PLAYERS_CHECK_INTERVAL = 0.5
HOST_MISSING_NOTICE = (
    "主机没有可用的 Networking 模组（没装，或版本早于 0.1.3），客机的请求发不过去 / "
    "The host has no working Networking mod (missing, or older than 0.1.3), client requests cannot be"
    " sent"
)



# ==================================================================================================
# The world, and the players in it


def get_world() -> UObject | None:
    """Gets the world currently being played, or None while on a menu or loading screen."""
    try:
        return ENGINE.GameViewport.World
    except Exception:  # noqa: BLE001 - not in a level
        return None


def get_players() -> list[UObject]:
    """Gets a PlayerState for each player in the session."""
    world = get_world()
    if world is None:
        return []
    try:
        return list(world.GameState.PlayerArray)
    except Exception:  # noqa: BLE001
        return []


def get_host_state() -> UObject | None:
    """Gets the host's PlayerState, or None when not in a level."""
    world = get_world()
    if world is None:
        return None
    try:
        return world.GameState.HostPlayerState
    except Exception:  # noqa: BLE001
        return None


def get_local_state() -> UObject | None:
    """Gets the local player's PlayerState, or None when not in a level."""
    pc = get_pc(possibly_loading=True)
    if pc is None:
        return None
    try:
        return pc.PlayerState
    except Exception:  # noqa: BLE001
        return None


def checked_get_pc() -> UObject:
    """
    Gets the current local player controller, while validating it's not null due to thread trickery.

    Returns:
        The player controller.
    """
    pc = get_pc(possibly_loading=True)
    if pc is None:
        raise RuntimeError("Unable to transmit message since player controller could not be found!")
    return pc


def get_player_name(player_state: UObject) -> str:
    """Gets a player's name, or a placeholder if it cannot be read."""
    try:
        return str(player_state.PlayerName)
    except Exception:  # noqa: BLE001
        return "?"


def get_player_pc(player_state: UObject) -> UObject | None:
    """
    Gets the player controller belonging to a player state.

    Only the host has controllers for players other than themselves.

    Returns:
        The player controller, or None if this machine doesn't have it.
    """
    for attribute in ("Owner", "PlayerOwner"):
        try:
            pc = getattr(player_state, attribute)
        except Exception:  # noqa: BLE001
            continue
        if pc is not None and hasattr(pc, "ClientMessage"):
            return pc
    return None


def _unique_id_text(raw: Any) -> str | None:
    """Gets a stable text form of a player's unique id, whatever shape the game stores it in."""
    if isinstance(raw, str):
        return raw
    for attribute in ("cachedStr", "CachedStr"):
        try:
            text = getattr(raw, attribute)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(text, str) and text:
            return text
    for step in ("ToString", "UniqueNetId"):
        try:
            value = getattr(raw, step)
            text = value() if callable(value) else str(value)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(text, str) and text and not text.startswith(("(", "<")):
            return text
    return None


_id_source = "unset"


def get_player_id(player_state: UObject) -> int:
    """
    Helper to get a stable number identifying a player, whichever machine asks for it.

    Args:
        player_state: The player state to get the id of.
    Returns:
        The player id.
    """
    global _id_source
    try:
        raw = player_state.PlayerId
    except Exception:  # noqa: BLE001
        raw = None

    if isinstance(raw, int) and not isinstance(raw, bool):
        if raw not in VALID_SENDER_ID_RANGE:
            raise RuntimeError("Unable to transmit message due to out of range player id!", raw)
        _id_source = "PlayerId"
        return raw

    # Otherwise derive one from text which is replicated to every machine, so that everyone agrees
    unique_id = _unique_id_text(raw)
    if unique_id is not None:
        _id_source = "unique id"
    else:
        unique_id = get_player_name(player_state)
        _id_source = "player name"
    return zlib.crc32(unique_id.encode("utf-8")) & 0xFFFFFF


def find_player_by_id(player_id: int) -> UObject | None:
    """Gets the player state with the given id, or None if they have left."""
    for player_state in get_players():
        try:
            if get_player_id(player_state) == player_id:
                return player_state
        except Exception:  # noqa: BLE001
            continue
    return None


def _as_int(value: Any) -> int | None:
    if isinstance(value, int):
        return int(value)
    for attribute in ("value", "_value", "value_"):
        inner = getattr(value, attribute, None)
        if isinstance(inner, int) and not isinstance(inner, bool):
            return inner
    try:
        return int(value)  # pyright: ignore[reportArgumentType]
    except Exception:  # noqa: BLE001
        return None


_MISSING = object()
_net_mode_note = "not looked at yet"


def get_net_mode() -> int | None:
    """
    Gets how this machine is taking part in the session.

    Returns:
        0 for standalone, 1 for a dedicated server, 2 for a listen server, 3 for a client - or None
        if the game's net mode could not be read. Why not is kept in `_net_mode_note` for the log.
    """
    global _net_mode_note
    world = get_world()
    if world is None:
        return None
    mode = _arg(world, "NetMode", _MISSING)
    if mode is _MISSING:
        _net_mode_note = "this game's world has no NetMode"
        return None

    as_int = _as_int(mode)
    if as_int is not None and 0 <= as_int <= 3:
        _net_mode_note = f"NetMode={as_int}"
        return as_int
    # An enum object: get the game's own enum to tell us which member it is
    for value in range(4):
        try:
            if mode == unrealsdk.find_enum("ENetMode")(value):  # pyright: ignore[reportCallIssue]
                _net_mode_note = f"NetMode={value}"
                return value
        except Exception:  # noqa: BLE001
            break
    _net_mode_note = f"NetMode is {mode!r} ({type(mode).__name__}), which means nothing here"
    return None


def has_authority() -> bool | None:
    """
    Checks whether this machine is the one which decides what happens.

    A game mode only exists on the host, so this is the engine's own answer. None if it won't say.
    """
    world = get_world()
    if world is None:
        return None
    game_mode = _arg(world, "AuthorityGameMode", _MISSING)
    if game_mode is _MISSING:
        return None
    return game_mode is not None


def _role_evidence() -> tuple[bool | None, bool | None]:
    """
    Asks the game's own two clues whether this machine is a client in somebody else's game.

    Returns:
        What the game mode says, and what the host player state says. Either is None if it has
        nothing to say yet.
    """
    # A game mode only exists on the host
    authority = has_authority()
    by_game_mode = None if authority is None else not authority

    # The game names the host the same way on every machine in the session
    by_host_state = None
    local_state = get_local_state()
    host_state = get_host_state()
    if local_state is not None and host_state is not None:
        by_host_state = local_state != host_state
    return by_game_mode, by_host_state


def is_client() -> bool:
    """Checks whether the local player is a client in someone else's game."""
    world = get_world()
    if world is None:
        return False

    # The engine always knows. Getting this wrong is expensive - a host which thinks it is a client
    # would let a rename through - so only fall back if it genuinely cannot be read
    net_mode = get_net_mode()
    if net_mode is not None:
        return net_mode == NM_CLIENT

    by_game_mode, by_host_state = _role_evidence()
    if by_host_state is None:
        # Nobody has been named yet - the front end, or a player who is still joining
        return by_game_mode is True
    if by_game_mode is not None and by_game_mode != by_host_state:
        # The clues contradict each other. Only a client lets renames through, so don't claim to be
        # one on a coin toss. _describe_session reports the disagreement
        return False
    return by_host_state


def in_menu() -> bool:
    """Checks whether no game is being played. There is nobody to talk to in the front end."""
    return _text(_arg(get_world(), "Name", "")).startswith("Menu")


# ==================================================================================================
# Handshake - see the module docstring for why nothing is sent before this succeeds

_host_ready = False
_hello_attempts = 0
_next_hello_at = 0.0
_hello_unsendable = False
_session_key: tuple[str, str, bool] | None = None
_host_reported_missing = False
# What the host has said about running this module since this session began, for the tick to act on
_host_news = ""
# Why messages for the host are being dropped, once that is what happens
_give_up_notice = ""
# Host side: when each player was last told that we run this module, and how many times
_offered: dict[int, tuple[float, int]] = {}
# Host side: the players who have shown that they run this module too
_confirmed: set[int] = set()
# Who else is in the session, as last recorded in the log
_known_others: tuple[str, ...] | None = None
_others_checked_at = 0.0
_others_broken = False
_offers_broken = False


def host_ready() -> bool:
    """Whether it is safe for this machine to send messages which need the host's help."""
    if not is_client():
        return True
    # Only a "yes" which was given while this machine already knew it was a client counts. One given
    # a moment before that could outlive the change of heart by a frame
    return _host_ready and _session_key is not None and _session_key[2]


def goes_to_host(player_id: int | None) -> bool:
    """
    Checks whether a message would have to be carried by the host to get where it is going.

    Args:
        player_id: The id of the player it is for, or None for a broadcast.
    """
    if not is_client():
        return False
    local_state = get_local_state()
    return player_id is None or local_state is None or get_player_id(local_state) != player_id


_hello_unsendable = False


def _send_hello() -> None:
    """Asks the host whether it also runs this module, in a way which is harmless if it doesn't."""
    global _hello_attempts, _next_hello_at, _hello_unsendable
    local_state = get_local_state()
    if local_state is None:
        return

    _hello_attempts += 1
    name = get_player_name(local_state)
    if not name or name == "?":
        # Only the name the host already knows this player by is harmless to "rename" to, so there
        # is nothing else which could go instead. This game gives a client no names at all - seen
        # on a real one - which is why the host also says so unasked, see _offer_connection. Counted
        # as an attempt all the same, so that waiting comes to an end with a reason
        if not _hello_unsendable:
            _hello_unsendable = True
            diagnostics.log(
                "no hello of this machine's own can go out - it cannot read its own player name"
                f" ({name!r}), which is normal for a client in this game: the host has to say first"
                " that it runs this module",
            )
    else:
        diagnostics.log(f"tx hello #{_hello_attempts} to the host (as {name!r})")
        try:
            checked_get_pc().ServerChangeName(name)
        except Exception:  # noqa: BLE001
            diagnostics.log("   hello could not be sent:\n" + traceback.format_exc())
    _next_hello_at = time.monotonic() + HELLO_RETRY_DELAYS[
        min(_hello_attempts - 1, len(HELLO_RETRY_DELAYS) - 1)
    ]


def _answer_hello(sender_state: UObject) -> None:
    """Tells a client that we run this module too, so that it may start sending real messages."""
    diagnostics.log(f"rx hello from {get_player_name(sender_state)} - answering")
    try:
        player_id = get_player_id(sender_state)
    except Exception:  # noqa: BLE001
        player_id = None
    if player_id is not None:
        # It has found us by itself, there is no need to keep telling it where we are
        _confirmed.add(player_id)
    try:
        # Also tell it the number we know it by, so both logs can show if the two machines disagree
        transmit(sender_state, HELLO_REPLY_ID, f"{PROTOCOL} {get_player_id(sender_state)}")
    except Exception:  # noqa: BLE001
        diagnostics.log("   could not answer:\n" + traceback.format_exc())


def _on_hello_reply(sender: UObject, msg: str) -> None:
    """Called once the host has confirmed that it runs this module."""
    global _host_news
    if not is_client() or _host_ready:
        return
    # Messages from the host name us by this number, so it has to match the one we use ourselves
    seen_as = _as_int(msg.partition(" ")[2])
    local_state = get_local_state()
    local_id = get_player_id(local_state) if local_state is not None else None
    if seen_as is None or local_id is None or seen_as != local_id:
        diagnostics.log(
            f"   WARNING: the host knows this player as {seen_as}, this machine uses {local_id} -"
            f" messages from the host cannot be traced back",
        )
    # It is the tick which knows whether this is still the same session, so it does the rest
    _host_news = (
        f"the host answered hello #{_hello_attempts} - it runs this module too (protocol"
        f" {msg.partition(' ')[0]}), messages can be sent"
    )


def _on_offer(sender: UObject, msg: str) -> None:  # noqa: ARG001
    """Called when the host told us, unasked, that it runs this module."""
    global _host_news
    if not is_client() or _host_ready:
        return
    _host_news = (
        f"the host offered a connection, unasked - it runs this module too (protocol {PROTOCOL}),"
        " messages can be sent"
    )


def _on_confirmed(sender: UObject, msg: str) -> None:
    """Called on the host when a client says it got the word: the line works both ways."""
    try:
        _confirmed.add(get_player_id(sender))
    except Exception:  # noqa: BLE001
        pass
    diagnostics.log(
        f"{get_player_name(sender)} confirmed it runs this module too (protocol"
        f" {msg.partition(' ')[0]}) - messages get through in both directions",
    )


add_network_callback(HELLO_REPLY_ID, _on_hello_reply)
add_network_callback(OFFER_ID, _on_offer)
add_network_callback(CONFIRM_ID, _on_confirmed)


def _become_ready(news: str) -> None:
    """The host has said it runs this module - messages for it may be sent from now on."""
    global _host_ready, _host_news
    _host_news = ""
    if _host_ready:
        return
    _host_ready = True
    diagnostics.log(news)
    # Say so: it closes the loop in the host's log, and stops it asking again
    try:
        _send_server_message(checked_get_pc(), TO_HOST, CONFIRM_ID, PROTOCOL)
    except Exception:  # noqa: BLE001
        diagnostics.log("   could not tell the host:\n" + traceback.format_exc())
    from . import message_queue  # noqa: PLC0415 - it imports us, so only now is it safe

    message_queue.release_held()


def give_up_reason() -> str:
    """Why messages for the host are being dropped, or "" while waiting for it still makes sense."""
    return _give_up_notice


def _offer_connection() -> None:
    """
    Tells every other player which has not answered yet that we run this module.

    A client can only ask first if it can read the name its host knows it by - see _send_hello - so
    the host says so instead, as often as it takes. The message carries no text: should it reach
    somebody without this module, who would see it, they see nothing.
    """
    global _offered, _confirmed
    local_state = get_local_state()
    if local_state is None:
        return
    now = time.monotonic()
    still_here: set[int] = set()
    for player_state in get_players():
        if player_state == local_state:
            continue
        try:
            player_id = get_player_id(player_state)
            remote_pc = get_player_pc(player_state)
            if remote_pc is None:
                continue
            still_here.add(player_id)
            if player_id in _confirmed:
                continue
            last, times = _offered.get(player_id, (None, 0))
            if last is not None and now - last < OFFER_DELAYS[min(times - 1, len(OFFER_DELAYS) - 1)]:
                continue
            try:
                remote_pc.ClientMessage(
                    "",
                    f"{CUSTOM_MESSAGE}{TARGETED}{OFFER_ID}",
                    float(get_player_id(local_state)),
                )
            except Exception:  # noqa: BLE001
                # Counted like an offer, so that a player who cannot be reached is not retried
                # every half second
                _offered[player_id] = (now, times + 1)
                diagnostics.log(
                    f"   could not offer a connection to {get_player_name(player_state)}:\n"
                    + traceback.format_exc()
                )
                continue
        except Exception:  # noqa: BLE001 - one unreachable player must not stop the others
            diagnostics.log(
                f"   could not offer a connection to {get_player_name(player_state)}:\n"
                + traceback.format_exc()
            )
            continue
        _offered[player_id] = (now, times + 1)
        diagnostics.log(
            f"offered a connection to {get_player_name(player_state)}"
            + ("" if times == 0 else " again, no answer yet"),
        )
    _offered = {player_id: entry for player_id, entry in _offered.items() if player_id in still_here}
    # A player who leaves and rejoins keeps the same id, but on their side it is a new session which
    # has forgotten us - tell them again instead of staying silent
    _confirmed = {player_id for player_id in _confirmed if player_id in still_here}


def _is_hello(text: str, sender_state: UObject | None) -> bool:
    return sender_state is not None and bool(text) and text == get_player_name(sender_state)


# ==================================================================================================
# Transmission


def _send_client_message(pc: UObject, kind: str, identifier: str, msg: str, sender_id: int) -> None:
    """Carries a message to one player. It runs there, on their own player controller."""
    diagnostics.log(f"   sent {kind} {identifier} -> {get_player_name(_arg(pc, 'PlayerState'))}")
    pc.ClientMessage(msg, f"{CUSTOM_MESSAGE}{kind}{identifier}", float(sender_id))


def _send_server_message(
    pc: UObject,
    kind: str,
    identifier: str,
    msg: str,
    target_id: int | None = None,
) -> None:
    """Carries a message to the host. It runs there, on the host's copy of this player's controller."""
    target = "" if target_id is None else f"{target_id}:"
    diagnostics.log(f"   sent {kind} {identifier} -> host")
    pc.ServerChangeName(f"{CUSTOM_MESSAGE}{kind}{target}{identifier}{SEPARATOR}{msg}")


def _split_type(text: str) -> tuple[str, str] | None:
    """Splits the type of a ClientMessage into which player it is for and the message identifier."""
    if not text.startswith(CUSTOM_MESSAGE) or len(text) <= len(CUSTOM_MESSAGE):
        return None
    kind, identifier = text[len(CUSTOM_MESSAGE)], text[len(CUSTOM_MESSAGE) + 1 :]
    if kind not in (BROADCAST, TARGETED) or not identifier:
        return None
    return kind, identifier


def _split_payload(text: str) -> tuple[str, int | None, str, str] | None:
    """Splits a ServerChangeName into who it is for, the message identifier, and the message."""
    if not text.startswith(CUSTOM_MESSAGE) or len(text) <= len(CUSTOM_MESSAGE):
        return None
    kind = text[len(CUSTOM_MESSAGE)]
    rest = text[len(CUSTOM_MESSAGE) + 1 :]
    if kind not in (TO_HOST, BROADCAST, TARGETED):
        return None

    target_id = None
    if kind == TARGETED:
        target, colon, rest = rest.partition(":")
        if not colon or not target.isdigit():
            return None
        target_id = int(target)

    identifier, separator, msg = rest.partition(SEPARATOR)
    if not separator or not identifier:
        return None
    return kind, target_id, identifier, msg


def _text(value: Any) -> str:
    return value if isinstance(value, str) else str(value)


def _arg(obj: Any, name: str, fallback: Any = None) -> Any:
    """Reads an unreal property, giving the fallback if this build of the game doesn't have it."""
    try:
        return getattr(obj, name)
    except Exception:  # noqa: BLE001
        return fallback


def _message_arg(args: WrappedStruct, other: Any) -> str:
    """Gets the string a message was carried in, even if the game calls the parameter something else."""
    value = _arg(args, "S")
    if isinstance(value, str):
        return value
    for name in dir(args):
        if name.startswith("_"):
            continue
        candidate = _arg(args, name)
        if isinstance(candidate, str) and candidate != other:
            return candidate
    return ""


def broadcast(identifier: str, msg: str) -> None:
    """
    Broadcasts a message to all players.

    Args:
        identifier: The message identifier.
        msg: The message to broadcast.
    """
    local_state = get_local_state()
    if local_state is None:
        raise RuntimeError("Unable to transmit message since local player state could not be found!")
    sender_id = get_player_id(local_state)

    if is_client():
        # If we're a client, tell the server to broadcast this message
        _send_server_message(checked_get_pc(), BROADCAST, identifier, msg)
        # And handle it ourselves immediately
        handle_received_message(local_state, identifier, msg)
    else:
        # If we're the server, broadcast the message to all players, including ourselves
        for player_state in get_players():
            if player_state == local_state:
                handle_received_message(local_state, identifier, msg)
                continue
            remote_pc = get_player_pc(player_state)
            if remote_pc is not None:
                _send_client_message(remote_pc, BROADCAST, identifier, msg, sender_id)


def transmit(player_state: UObject, identifier: str, msg: str) -> None:
    """
    Transmits a message to a player.

    Args:
        player_state: The PlayerState of the player to transmit to.
        identifier: The message identifier.
        msg: The message to transmit.
    """
    local_state = get_local_state()
    if local_state is None:
        raise RuntimeError("Unable to transmit message since local player state could not be found!")

    if player_state == local_state:
        # If we're sending a message to ourselves, just process it immediately
        handle_received_message(local_state, identifier, msg)
        return

    if is_client():
        # If we're a client, tell the server we want to send to this target
        _send_server_message(
            checked_get_pc(),
            TARGETED,
            identifier,
            msg,
            get_player_id(player_state),
        )
    else:
        remote_pc = get_player_pc(player_state)
        if remote_pc is not None:
            # If we're the server, send a message from ourselves
            _send_client_message(
                remote_pc,
                TARGETED,
                identifier,
                msg,
                get_player_id(local_state),
            )


@hook(CLIENT_MESSAGE_FUNC, Type.PRE, immediately_enable=True)
def client_message_hook(  # noqa: D103
    calling_pc: UObject,
    args: WrappedStruct,
    _3: Any,
    _4: BoundFunction,
) -> type[Block] | None:
    # We only care if this is a message for the local PC, not one the host is sending off
    if calling_pc != get_pc():
        return None

    message_type = _arg(args, "Type")
    # No matter how we receive the message, if it gets here it's always something we want to process
    parsed = _split_type(_text(message_type)) if message_type is not None else None
    if parsed is None:
        return None
    _, identifier = parsed

    # Recover the sender's PlayerState
    sender_id = int(round(float(_arg(args, "MsgLifeTime", 0.0))))
    sender = find_player_by_id(sender_id)
    if sender is None:
        logging.warning(
            f"Got network message from unknown sender player id {sender_id}."
            f" Message type: {message_type}",
        )
        diagnostics.log(f"rx {identifier} from unknown player id {sender_id} - dropped")
        return Block

    handle_received_message(sender, identifier, _message_arg(args, message_type))
    return Block


@hook(SERVER_CHANGE_NAME_FUNC, Type.PRE, immediately_enable=True)
def server_change_name_hook(  # noqa: D103
    sender_pc: UObject,
    args: WrappedStruct,
    _3: Any,
    _4: BoundFunction,
) -> type[Block] | None:
    # If we're a client, this is one of our own messages on its way out, let it through so the host
    # actually gets it
    if is_client():
        return None

    text = _message_arg(args, None)
    sender_state: UObject | None = _arg(sender_pc, "PlayerState")

    # No matter how we receive the message, if it gets here it's always something we want to process
    parsed = _split_payload(text)
    if parsed is None:
        if _is_hello(text, sender_state):
            _answer_hello(sender_state)  # pyright: ignore[reportArgumentType]
            return Block
        # Anything else is the game's own business. Renames are rare enough to be worth a line, in
        # case a hello from somebody isn't being recognised: that is what the two names being
        # different would mean
        diagnostics.log(
            f"   a rename request from {get_player_name(sender_state)} went past: {text[:48]!r}"
            f" - that player's name here is {get_player_name(sender_state)!r}, so it was not a hello"
        )
        return None
    kind, target_id, identifier, msg = parsed

    try:
        if kind == TO_HOST:
            handle_received_message(sender_state, identifier, msg)  # pyright: ignore[reportArgumentType]
            return Block

        sender_id = get_player_id(sender_state)  # pyright: ignore[reportArgumentType]

        if kind == BROADCAST:
            # Rebroadcast it to all players but the sender
            for player_state in get_players():
                if player_state == sender_state:
                    continue
                if player_state == get_local_state():
                    handle_received_message(sender_state, identifier, msg)  # pyright: ignore[reportArgumentType]
                    continue
                remote_pc = get_player_pc(player_state)
                if remote_pc is not None:
                    _send_client_message(remote_pc, BROADCAST, identifier, msg, sender_id)

        else:
            # Find the target and forward it to them
            target_state = find_player_by_id(target_id)  # pyright: ignore[reportArgumentType]
            if target_state is None:
                logging.warning(
                    f"Got network message targeting player id {target_id}, which does not exist."
                    f" Message type: {identifier}",
                )
                diagnostics.log(f"rx {identifier} for missing player {target_id} - dropped")
            elif target_state == get_local_state():
                handle_received_message(sender_state, identifier, msg)  # pyright: ignore[reportArgumentType]
            else:
                remote_pc = get_player_pc(target_state)
                if remote_pc is not None:
                    _send_client_message(remote_pc, TARGETED, identifier, msg, sender_id)

    except Exception:  # noqa: BLE001
        diagnostics.log("   could not process:\n" + traceback.format_exc())
        traceback.print_exc()

    return Block


# ==================================================================================================
# Startup checks. Nobody can test this module alone, so it works out and records what it was given


def _describe_function(path: str) -> str:
    try:
        func = unrealsdk.find_object("Function", path)
    except Exception:  # noqa: BLE001
        return f"{path} - MISSING"
    try:
        params = ", ".join(prop.Name for prop in func._properties())
    except Exception:  # noqa: BLE001
        params = "?"
    try:
        flags = int(func.FunctionFlags)
    except Exception:  # noqa: BLE001
        return f"{path}({params})"
    marks = [name for bit, name in FUNC_NET_FLAGS if flags & bit]
    return f"{path}({params}) - {', '.join(marks) or 'NO NET FLAGS'}"


def _describe_session() -> None:
    global _id_source
    client = is_client()  # also works out what the net mode is
    diagnostics.log(
        f"session: map={_arg(get_world(), 'Name')} is_client={client}"
        f" | {_net_mode_note} | decides things here={has_authority()}",
    )
    players = []
    for player_state in get_players():
        try:
            player_id = get_player_id(player_state)
            source = _id_source
        except Exception:  # noqa: BLE001
            player_id, source = "?", "failed"
        players.append(f"{get_player_name(player_state)}={player_id} ({source}, pc={get_player_pc(player_state) is not None})")
    diagnostics.log(f"   players: {'; '.join(players) or 'none'}")

    host_state = get_host_state()
    diagnostics.log(f"   host player state: {get_player_name(host_state) if host_state is not None else None}")

    by_game_mode, by_host_state = _role_evidence()
    diagnostics.log(f"   is a client by the game mode={by_game_mode}, by the host player state={by_host_state}")
    if by_game_mode is not None and by_host_state is not None and by_game_mode != by_host_state:
        diagnostics.log(
            "   WARNING: the game mode and the host player state disagree on whether this machine is a"
            " client - treated as a host, so that no rename can slip through",
        )

    pc = get_pc(possibly_loading=True)
    if pc is not None:
        diagnostics.log(f"   player controller class: {_arg(_arg(pc, 'Class'), 'Name')}")

    registered = has_hook(CLIENT_MESSAGE_FUNC, Type.PRE, client_message_hook.hook_identifier)
    diagnostics.log(f"   {_describe_function(CLIENT_MESSAGE_FUNC)} hooked={registered}")
    diagnostics.log(f"   {_describe_function(SERVER_CHANGE_NAME_FUNC)}")

    _describe_mods()


def _describe_mods() -> None:
    """Records whether the mods which use this module actually found it."""
    import sys  # noqa: PLC0415

    from .decorators import NetworkFunction  # noqa: PLC0415 - it imports us, so only now is it safe
    from .registration import registered_callbacks  # noqa: PLC0415

    listening = sorted(name for name in registered_callbacks if not name.startswith("networking."))
    diagnostics.log(f"   network functions listening: {listening or 'none'}")

    commander = sys.modules.get("Commander")
    if commander is None:
        diagnostics.log("   Commander is not installed")
    elif getattr(commander, "NetworkFunction", None) is not NetworkFunction:
        diagnostics.log("   Commander did NOT pick up this module")
    else:
        diagnostics.log("   Commander uses this module")


def run_self_test() -> None:
    """
    Checks that both of the engine functions we ride on are caught before the game sees them.

    Only ever talks to this machine, and both messages are harmless if they do get through. The
    result goes to the diagnostic log, since there is nobody to report it to.
    """
    pc = get_pc(possibly_loading=True)
    local_state = get_local_state()
    if pc is None or local_state is None:
        diagnostics.log("self test: not in a level")
        return

    hits: list[tuple[Any, str]] = []

    # Host -> client, delivered to ourselves
    add_network_callback(SELF_TEST_ID, lambda sender, msg: hits.append((sender, msg)))
    try:
        pc.ClientMessage("[1]", f"{CUSTOM_MESSAGE}{TARGETED}{SELF_TEST_ID}", float(get_player_id(local_state)))
        if hits == [(local_state, "[1]")]:
            diagnostics.log("self test: ClientMessage caught - ok")
        else:
            diagnostics.log(
                f"self test: ClientMessage NOT caught (got {hits!r}) - client side features will not work",
            )
    except Exception:  # noqa: BLE001
        diagnostics.log("self test: ClientMessage could not be called:\n" + traceback.format_exc())
    finally:
        remove_network_callback(SELF_TEST_ID)

    # Client -> host, as a hello to ourselves. As a client this would genuinely leave the machine,
    # the handshake covers that case instead
    if is_client():
        return
    name = get_player_name(local_state)
    if not name or name == "?":
        # There is nothing harmless to send instead. Only a host gets here, and a host can read names
        diagnostics.log("self test: ServerChangeName skipped - this machine cannot read its own player name")
        return
    add_network_callback(HELLO_REPLY_ID, lambda sender, msg: hits.append((sender, msg)))
    try:
        hits.clear()
        pc.ServerChangeName(name)
        replied = [(sender, msg.partition(" ")[0]) for sender, msg in hits]
        if replied == [(local_state, PROTOCOL)]:
            diagnostics.log("self test: ServerChangeName caught - ok")
        else:
            diagnostics.log(
                f"self test: ServerChangeName NOT caught (got {hits!r}) - host side features will not work",
            )
    except Exception:  # noqa: BLE001
        diagnostics.log("self test: ServerChangeName could not be called:\n" + traceback.format_exc())
    finally:
        add_network_callback(HELLO_REPLY_ID, _on_hello_reply)


def _describe_others() -> None:
    """
    Records everybody else in the session, as soon as that changes.

    A player joining is the only sign on the host that anybody might be about to send something, so
    without this line "nobody joined" and "they joined but nothing arrived" look the same.
    """
    global _known_others
    local_state = get_local_state()
    others = []
    for player_state in get_players():
        if player_state == local_state:
            continue
        try:
            player_id, source = get_player_id(player_state), _id_source
        except Exception:  # noqa: BLE001
            player_id, source = "?", "failed"
        others.append(f"{get_player_name(player_state)}={player_id} ({source}, pc={get_player_pc(player_state) is not None})")
    current = tuple(sorted(others))
    if _known_others is not None and current != _known_others:
        diagnostics.log(
            f"players changed: joined {[item for item in current if item not in _known_others] or 'nobody'}"
            f" left {[item for item in _known_others if item not in current] or 'nobody'}"
            f" | in the session now: {'; '.join(current) or 'nobody else'}",
        )
    _known_others = current


_self_test_done = False


def _update_session() -> None:
    """Keeps track of the session, of who else is in it, and of whether the host said it runs this module."""
    global _session_key, _host_ready, _hello_attempts, _next_hello_at, _hello_unsendable
    global _host_reported_missing
    global _known_others, _others_checked_at, _others_broken, _offers_broken
    global _host_news, _give_up_notice, _offered, _confirmed

    world = get_world()
    local_state = get_local_state()
    if world is None or local_state is None:
        return

    client = is_client()
    # A new player state means a new session, even on a map which was already visited
    key = (_text(_arg(world, "Name")), _text(_arg(local_state, "Name")), client)
    if key != _session_key:
        _session_key = key  # type: ignore[assignment]
        _host_ready = not client
        _host_news = ""
        _give_up_notice = ""
        _hello_attempts = 0
        _next_hello_at = 0.0
        _hello_unsendable = False
        _host_reported_missing = False
        _known_others = None
        _offered = {}
        _confirmed = set()
        _describe_session()
        # Cheap, and harmless if it fails, so every new session gets checked
        run_self_test()
        from . import message_queue  # noqa: PLC0415 - it imports us, so only now is it safe

        if client and in_menu():
            diagnostics.log("this is the front end, there is no host to ask")
        elif client:
            diagnostics.log("joined as a client - waiting for the host to say whether it runs this module too")
        else:
            # Anything left waiting for a host is no longer waiting for one
            message_queue.release_held()

    if client and not _host_ready and _host_news:
        # The host has spoken since this session began. That may have been a moment before the
        # session was recognised, which is why the tick acts on it rather than the hook
        _become_ready(_host_news)

    if not in_menu():
        # Not every frame, reading a name is not free
        now = time.monotonic()
        if now >= _others_checked_at:
            _others_checked_at = now + PLAYERS_CHECK_INTERVAL
            if not _others_broken:
                try:
                    _describe_others()
                except Exception:  # noqa: BLE001 - this would repeat every frame, so say it once
                    _others_broken = True
                    diagnostics.log("could not keep track of the other players:\n" + traceback.format_exc())
            if not client and not _offers_broken:
                try:
                    _offer_connection()
                except Exception:  # noqa: BLE001 - likewise
                    _offers_broken = True
                    diagnostics.log("could not offer connections:\n" + traceback.format_exc())

    if not client or _host_ready or in_menu():
        return
    if time.monotonic() < _next_hello_at:
        return
    if _hello_attempts < len(HELLO_RETRY_DELAYS) + 1:
        _send_hello()
        return

    if not _host_reported_missing:
        _host_reported_missing = True
        _give_up_notice = HOST_MISSING_NOTICE
        from . import message_queue  # noqa: PLC0415 - it imports us, so only now is it safe

        diagnostics.log(
            "the host never said that it runs this module - it probably does not have the Networking"
            " mod, or has one from before 0.1.3, messages for it will be dropped",
        )
        # Should the host speak up after all, anything asked for from then on still gets through
        message_queue.drop_held(_give_up_notice)


@hook(TICK_FUNC, Type.POST, immediately_enable=True)
def session_check_hook(*_1: Any) -> None:  # noqa: D103
    try:
        _update_session()
    except Exception:  # noqa: BLE001
        diagnostics.log("session check raised:\n" + traceback.format_exc())
