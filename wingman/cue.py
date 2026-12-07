"""Operator sound cues: a ping when manual mode starts (operator, 2026-12-06).

Nothing on screen says whether a key took. At 10:05 and 10:06 on 2026-12-06 the
operator pressed Enter twice before a battle; the second press turned lobby
manual off again, and wingman flew the round. Only the log said so. A sound the
moment manual mode starts answers "did that take?" without the log.

Playback is a short external process (`pw-play` reads MP3 through libsndfile
1.1 and later), started on its own thread so the key handler never waits on it.
An unset path, a missing file or no player is logged once and costs nothing
else: the cue is a courtesy and never stands in the way of the takeover.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parent.parent
# Half volume (operator, 2026-12-06): the ping marks a state change and should
# not drown out the game.
VOLUME = 0.5
# First found wins. paplay also reads through libsndfile; ffplay decodes anything.
# Each one is given VOLUME in its own units.
_PLAYERS = (
    ("pw-play", f"--volume={VOLUME}"),
    ("paplay", f"--volume={round(VOLUME * 65536)}"),
    ("ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-volume", f"{round(VOLUME * 100)}"),
)
# A cue is a second or two; this only bounds a player that hangs.
PLAY_TIMEOUT_S = 10.0

_warned: set[str] = set()


def resolve(path: str) -> Path:
    """A relative path is taken from the repository root, where make runs."""
    p = Path(path)
    return p if p.is_absolute() else _REPO / p


def _player() -> tuple[str, ...] | None:
    for argv in _PLAYERS:
        if shutil.which(argv[0]):
            return argv
    return None


def _warn_once(key: str, msg: str, *args) -> None:
    if key not in _warned:
        _warned.add(key)
        logger.warning(msg, *args)


def _run(cmd: list[str]) -> None:
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=PLAY_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.debug("Sound cue: %s failed: %s", cmd[0], exc)


def play_cue(path: str, why: str) -> bool:
    """Start playing `path` without waiting for it. True when playback started."""
    if not path:
        return False
    file = resolve(path)
    if not file.is_file():
        _warn_once(f"missing:{file}", "Sound cue: %s not found — no sound for %s", file, why)
        return False
    argv = _player()
    if argv is None:
        _warn_once("no-player", "Sound cue: no player found (pw-play, paplay or "
                   "ffplay) — no sound for %s", why)
        return False
    threading.Thread(target=_run, args=([*argv, str(file)],),
                     name="sound-cue", daemon=True).start()
    logger.info("🔊 Sound cue: %s", why)
    return True
