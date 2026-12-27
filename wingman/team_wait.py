"""The alarm a team's seat raises when it has waited alone too long (ADR 262).

No seat of a team flies alone (ADR 256 D9), so a seat whose partner has stopped
waits in its lobby for as long as the partner stays away. That wait used to be
silent on every side: a lobby kept on purpose counts as progress for the liveness
guard, the startup stall does not count it, and nothing said that both machines
had stopped flying (Code Review 024 CR-024-02).

The seat still waits, and still does not fly. It says so once per wait: an ERROR,
the operator's sound cue, and an entry in the run file's ``alarms`` that keeps
counting until the wait is over.
"""

from __future__ import annotations

import logging
import time

from .state import BATTLE_STATES, GameState

logger = logging.getLogger(__name__)

# The wait is over once a match is on its way: a seat alone never clicks PLAY.
_MATCH_STATES = BATTLE_STATES | {GameState.GAME_WAITING, GameState.GAME_STARTING}
# Holding PLAY is not one unbroken state. A lobby can be covered, and after one of the
# leader's tries (up to a few minutes) PLAY has to be read again before the seat holds it.
# A gap up to this long is the same wait. A longer one means the seat is in a party or has
# let PLAY go.
SAME_WAIT_GAP_S = 300.0


class TeamWaitAlarm:
    """Feed it the FSM state every tick. ``holding`` answers whether the seat keeps the
    lobby for its partner now (`Team.holds_lobby`), and ``notify`` sounds the cue.
    ``alarms`` is the run file's list. ``after_s`` 0 turns it off."""

    def __init__(self, tag: str, holding, after_s: float, notify, alarms: list,
                 clock=time.time):
        self._tag = tag
        self._holding = holding
        self._after_s = float(after_s)
        self._notify = notify
        self._alarms = alarms
        self._clock = clock
        self._since: "float | None" = None      # when this wait began
        self._held_at = 0.0                     # when the seat was last seen holding
        self._entry: "dict | None" = None       # this wait's alarm, once raised

    def tick(self, state) -> None:
        now = self._clock()
        matched = state in _MATCH_STATES
        holding = not matched and self._holding()
        if holding:
            self._held_at = now
            if self._since is None:
                self._since = now
        if self._since is None:
            return
        if matched or now - self._held_at > SAME_WAIT_GAP_S:
            self._over()
            return
        waited = now - self._since
        if self._entry is not None:
            self._entry["waited_s"] = round(waited)
        elif holding and 0 < self._after_s <= waited:
            self._raise(now, waited)

    def _raise(self, now: float, waited: float) -> None:
        self._entry = {"kind": "team_wait", "team": self._tag, "at": round(now, 3),
                       "waited_s": round(waited)}
        self._alarms.append(self._entry)
        logger.error("%s: %.0f min in the lobby, and the party is not complete. This seat "
                     "keeps waiting and does not fly without its team. Check that every "
                     "other seat's session is running (ADR 262)", self._tag, waited / 60)
        self._notify()

    def _over(self) -> None:
        if self._entry is not None:
            logger.info("%s: the wait for the team is over after %.0f min (ADR 262)",
                        self._tag, self._entry["waited_s"] / 60)
        self._since = self._entry = None
