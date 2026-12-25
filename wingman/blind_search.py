"""What the chase flies with nothing in view: no target, no marker and no icon on the ring.

- Toward the centre of the map, by the bank key alone, until the aircraft is near it
  (ADR 266; operator, 2026-12-25: "fly towards center of map when nothing is providing
  navigation guidance").
- Up, wings level, to `search_climb_alt_m` (operator, 2026-10-02). Alone, the climb flew
  straight on whatever heading the last fight left: 31 of 44 crossings of the arena's edge.
- With both done, or no position and no altitude, the roll search as before.

The search climb moved here from `Controller` unchanged. `BlindSearch.step` decides, the
pursuit's thread presses.
"""

from __future__ import annotations

import logging
import time
from typing import NamedTuple

from .config_schema import schema_default

logger = logging.getLogger(__name__)

# A step this long after the last one starts a new climb, for the log.
_CLIMB_GAP_S = 1.0


class Blind(NamedTuple):
    """One cycle: `roll` is "left", "right", None (wings level) or "search" (the roll search);
    `climb` holds the nose up as far as `BlindSearch.max_deg`."""

    roll: "str | None"
    why: str
    climb: bool = False


class BlindSearch:
    def __init__(self, pursuit_cfg: dict, centre, telemetry, delay) -> None:
        """`centre` is an `arena.CentreSteer`. `telemetry()` gives a snapshot with a fresh
        altitude, or None. `delay(err)` is how long after a lock at `err` the roll stays
        neutral."""
        def get(key):
            return float(pursuit_cfg.get(key, schema_default("pursuit_mode." + key)))
        self.alt_m = get("search_climb_alt_m")
        self.max_deg = get("search_climb_max_deg")
        self._centre = centre
        self._telemetry = telemetry
        self._delay = delay
        self._reached = False
        self._climbed_ts = 0.0

    def target_seen(self) -> None:
        """A target, or a new pursuit: the next blind search may climb again."""
        self._reached = False

    def step(self, seen_ts: "float | None", seen_err: "float | None", *, descending: bool,
             may_climb: bool, may_turn: bool = True) -> Blind:
        """`seen_ts` and `seen_err` are the last lock's. `descending`: a controlled descent has
        the pitch. `may_climb` is off in the search for a resupply, `may_turn` while a point run
        flies its own way round."""
        waiting = seen_ts is not None and time.time() - seen_ts < self._delay(seen_err)
        turn = self._centre.turn() if may_turn and not waiting else None
        if turn in ("left", "right"):
            return Blind(turn, "toward the centre (ADR 266)")
        if descending:
            return Blind(None, "descent")
        if may_climb and not waiting and self._climbs():
            return Blind(None, "search climb", True)
        if turn == "level":
            return Blind(None, "on course for the centre (ADR 266)")
        return Blind("search", "")

    def _climbs(self) -> bool:
        """Not once `alt_m` has been reached since a target was last seen, and not without a
        fresh altitude. Logs the start of a climb and reaching the altitude."""
        if self.alt_m <= 0 or self._reached:
            return False
        snap = self._telemetry()
        alt = None if snap is None else snap.altitude.stable_value
        if alt is None:
            return False
        if alt >= self.alt_m:
            self._reached = True
            logger.info("Controller: SEARCH CLIMB — %.0f m reached, the roll search resumes", alt)
            return False
        now = time.time()
        if now - self._climbed_ts > _CLIMB_GAP_S:
            logger.info("Controller: SEARCH CLIMB — no target, climbing from %.0f m to %.0f m",
                        alt, self.alt_m)
        self._climbed_ts = now
        return True
