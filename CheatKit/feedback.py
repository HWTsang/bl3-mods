"""Telling the player how something went: in a dialog when they used the mods menu, on the hud
when they pressed a key while playing. Also the checks every action starts with."""

from __future__ import annotations

import traceback
from collections.abc import Callable
from typing import Any

from bl3_mod_menu import DialogBox, DialogBoxChoice
from unrealsdk import logging

from . import game, lang

# Shows the player one already translated message
Report = Callable[[str], None]

# Says whether the mod is switched on. Set by the mod itself once it exists.
is_enabled: Callable[[], bool] = lambda: True


def on_hud(message: str) -> None:
    """Report on the hud, for something asked for with a key while playing."""
    lang.show(message, 4)


def in_menu(message: str) -> None:
    """Report in a dialog, for something asked for from the mods menu, which covers the hud."""
    DialogBox(lang.TITLE, (DialogBoxChoice(lang.text("ok"), action="ok"),), message)


def guarded(action: Callable[[], None], report: Report) -> None:
    """Do something which only reports back when it goes wrong."""
    try:
        action()
    except Exception:  # noqa: BLE001 - never let a wrong guess about the game take the menu down
        lang.log(traceback.format_exc())
        logging.error(f"Cheat Kit: {traceback.format_exc()}")
        report(lang.text("error"))


def ask(header: str, body: str, confirm_label: str, on_confirm: Callable[[], None], report: Report) -> None:
    """Ask before doing something which cannot be taken back.

    Args:
        header: Title of the question.
        body: The question itself.
        confirm_label: What the button which goes ahead says.
        on_confirm: What going ahead does.
        report: Where to tell the player how it went.
    """
    yes = DialogBoxChoice(confirm_label, action="confirm", controller_default=True)
    no = DialogBoxChoice(lang.text("cancel"), action="cancel")

    def chosen(choice: DialogBoxChoice) -> None:
        if choice is yes:
            guarded(on_confirm, report)

    DialogBox(header, (yes, no), body, on_press=chosen)


def run(report: Report, action: Callable[[Any, Any, Report], None]) -> None:
    """Do something the local player asked for, saying why nothing happened if it could not.

    Args:
        report: Where the player is waiting to hear how it went.
        action: What to do. Given the player's controller, their character, and the report.
    """
    try:
        if not is_enabled():
            report(lang.text("disabled"))
            return
        character = game.local_character()
        if character is None:
            lang.log("not in game yet")
            report(lang.text("not_in_game"))
            return
        action(game.local_pc(), character, report)
    except Exception:  # noqa: BLE001 - never let a wrong guess about the game take the menu down
        lang.log(traceback.format_exc())
        logging.error(f"Cheat Kit: {traceback.format_exc()}")
        report(lang.text("error"))
