"""A small diagnostic log, since the only real test of this module is two people in a co-op session.

Everything notable - what the game gave us to work with, every message sent or received, the result
of the startup self test - gets a line in `sdk_mods/settings/networking/diag.log`, so a session
which didn't work can still be understood afterwards.
"""

import time
from pathlib import Path

from mods_base import SETTINGS_DIR

LOG_DIR = SETTINGS_DIR / "networking"
LOG_FILE = LOG_DIR / "diag.log"
# Enough for a long session, but it should not grow without bound
MAX_LOG_BYTES = 1_000_000

_written_this_launch = 0


def log(message: str) -> None:
    """Append a timestamped line to the diagnostic log. Never raises."""
    global _written_this_launch
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        if _written_this_launch == 0 and LOG_FILE.exists() and LOG_FILE.stat().st_size > MAX_LOG_BYTES:
            # Keep a single old log rather than piling rotations up
            LOG_FILE.replace(LOG_DIR / "diag.old.log")
        with open(LOG_FILE, "a", encoding="utf-8") as file:
            file.write(f"{time.strftime('%H:%M:%S')} {message}\n")
    except OSError:
        pass
    _written_this_launch += 1
