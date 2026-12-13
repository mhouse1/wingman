"""ADR 232: under an overhang, a climb's start flies the terrain service's way out instead.

The climb holds the nose up with the afterburner. Under an overhang the rock is above as well
as below. In December, 22 of 52 emergency climbs that started with the aircraft in an
overhang's gap were followed by a crash within 10 s, against 370 of 3,182 that started in open
air (Fisher p 3e-8). 44 of the 52 were on Crucible, under its rim.

In a `way_out` round, a climb asked for while the latest terrain reading with a fix puts the
aircraft in an overhang's gap flies that reading's way out instead: the turn to the best side,
or holding course. Where climbing is itself the best way out, the climb flies. The `climb` arm
climbs as before. Both arms log the decision (`OVERHANG:`), so crashes after it can be counted
by arm.

Standard library only.
"""

from __future__ import annotations

import logging
import time

from .config_schema import schema_default
from .round_trial import RoundTrial
from .suppressed import log_suppressed

logger = logging.getLogger(__name__)

WAY_OUT, CLIMB = "way_out", "climb"
LOG_EVERY_S = 5.0                  # one OVERHANG: line per episode, both arms alike


def way_out_side(reading) -> str:
    """The way out for a reading: "left", "right", "climb" or "hold". With no table, holding
    course is clear for the service's decide_s, so the way out is to hold it."""
    outs = getattr(reading, "way_out", None)
    best = getattr(reading, "way_out_best", None) if outs else "hold"
    if best in ("left", "left+climb"):
        return "left"
    if best in ("right", "right+climb"):
        return "right"
    return CLIMB if best == CLIMB else "hold"


class OverhangWayOut(RoundTrial):
    """The per-round trial: `way_out` with probability `share`, else `climb`."""

    def __init__(self, share: float, max_age_s: float = 2.0, rng=None) -> None:
        super().__init__(share, WAY_OUT, CLIMB, label="terrain_service.overhang_way_out share",
                         rng=rng)
        self.max_age_s = float(max_age_s)
        self._reading = None
        self._reading_ts = 0.0
        self._log_ts = float("-inf")

    @classmethod
    def from_cfg(cls, cfg: "dict | None") -> "OverhangWayOut | None":
        """The trial from `terrain_service.overhang_way_out`, or None while its share is 0."""
        cfg = (cfg or {}).get("overhang_way_out") or {}

        def get(key):
            return cfg.get(key, schema_default("terrain_service.overhang_way_out." + key))
        trial = cls(float(get("share")), float(get("max_age_s")))
        return trial if trial.enabled else None

    def start_round(self, note=None) -> "str | None":
        """Draw the round's arm at the terrain service's round edge, log it and tag the round."""
        arm = self.new_round()
        if arm is None:
            return None
        logger.info("OVERHANG TRIAL: round %d — %s arm (ADR 232, share %.2f)",
                    self.rounds, arm, self.share)
        if note is not None:
            try:
                note("overhang_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "overhang_trial_note", exc)
        return arm

    def note(self, reading, now: float) -> None:
        """The latest terrain reading with a fix. A reading without one (no compass, a weak
        match) says nothing about where the aircraft is, so it leaves the last."""
        if getattr(reading, "fix", None) is not None:
            self._reading, self._reading_ts = reading, now

    def under_overhang(self, now: float):
        """The latest reading when it is fresh and puts the aircraft in an overhang's gap."""
        r = self._reading
        if r is None or now - self._reading_ts > self.max_age_s:
            return None
        if getattr(r, "inside_ground", False) or not getattr(r, "under_overhang", False):
            return None
        return r

    def replaces_climb(self, ctrl, turn, now: float) -> bool:
        """At a climb's start: True when this round flies the way out in its place. `turn(side)`
        starts the terrain turn (it honours ADR 181's chase hold); holding course flies nothing."""
        reading = self.under_overhang(now)
        if reading is None or self.arm is None:
            return False
        out = way_out_side(reading)
        flies = self.arm == WAY_OUT and out != CLIMB
        if now - self._log_ts >= LOG_EVERY_S:
            self._log_ts = now
            logger.info("OVERHANG: a climb asked for under the overhang, %s arm: the way out is %s, "
                        "%s (ground %.0f m) (ADR 232)", self.arm, out,
                        "flown instead" if flies else "the climb flies",
                        getattr(reading, "ground", float("nan")))
        if not flies:
            return False
        if out in ("left", "right") and not ctrl.is_boundary_turning():
            turn(out)
        return True
