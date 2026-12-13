"""Steering toward a point on the map (Design 017 phase 5, ADR 205: the follower's first piece).

The chase has only ever steered at things it can see: a target on screen, a ring of contacts on
the minimap. A golden path's entry point is usually beyond both. This turns a point on the map
into the same roll error the engage and seek-center steering hand to
`Controller.orient_nose_to_target`: the bearing to the point relative to the nose, scaled so that
90 deg is full deflection, with a deadzone and a rear-sector commitment.

- **The bearing** is from the position fix (Design 020) to the point: 0 deg along +z, 90 deg along
  +x, clockwise, as `golden_path.heading_deg`.
- **The heading** is the compass (`wingman/compass.py`, `hdg=` on the BT line). It shares that
  convention. Measured 2026-11-28 on 12 arena sessions in two logs, `hdg=` sat a median 3 to 6 deg
  from the track between consecutive fixes (75 to 94% within 30 deg). The mirrored convention was a
  median 28 to 67 deg off. With the padlock camera on, the compass reads the camera, not the nose,
  so the caller passes no heading then (acs never presses it).
- **The rear-sector commitment** is EngageNavigator._steer_intent's mechanism, in its own state. A
  point near +/-180 deg has an unstable bearing sign, and flipping the roll each tick restarts the
  turn and never brings the point forward (live finding 2026-08-08 15:01).

Pure: no I/O, no threads, no game access. Nothing flies on it until ADR 205's follower is wired.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .golden_path import heading_deg

# Starting values, the engage navigator's own defaults (j20 config). ADR 205 moves them to
# config with the follower.
DEADZONE_DEG = 12.0
REAR_COMMIT_DEG = 150.0
REAR_RELEASE_DEG = 90.0    # release only in the forward semicircle (live 2026-08-08 18:21)


def relative_bearing(heading: float, bearing: float) -> float:
    """The bearing relative to the nose, in [-180, 180): positive is right of the nose."""
    return (bearing - heading + 180.0) % 360.0 - 180.0


@dataclass(frozen=True)
class MapSteer:
    """One tick's command toward a map point."""

    kind: str                       # "steer" (error_norm set) or "none"
    error_norm: "float | None"      # orient_nose_to_target units: -1 full left, +1 full right
    relative_deg: "float | None"    # the point's bearing relative to the nose; None with no heading
    distance_m: float
    reason: str                     # steering, steering-rear-commit, on-course, no-heading


class MapPointSteer:
    """The roll error toward a point on the map, from the fix and the compass heading."""

    def __init__(self, deadzone_deg: float = DEADZONE_DEG, rear_commit_deg: float = REAR_COMMIT_DEG,
                 rear_release_deg: float = REAR_RELEASE_DEG):
        self.deadzone_deg = float(deadzone_deg)
        self.rear_commit_deg = float(rear_commit_deg)
        self.rear_release_deg = float(rear_release_deg)
        self._committed_sign: "float | None" = None

    def reset(self) -> None:
        """Forget a rear-sector commitment (a new point, a new run or a new life)."""
        self._committed_sign = None

    def command(self, x: float, z: float, heading: "float | None", tx: float, tz: float) -> MapSteer:
        distance = math.hypot(tx - x, tz - z)
        if heading is None:
            return MapSteer("none", None, None, distance, "no-heading")
        rel = relative_bearing(heading, heading_deg(x, z, tx, tz))
        off = abs(rel)
        if self._committed_sign is not None:
            if off < self.rear_release_deg:
                self._committed_sign = None
            else:
                return MapSteer("steer", self._committed_sign, rel, distance, "steering-rear-commit")
        if off >= self.rear_commit_deg:
            self._committed_sign = 1.0 if rel >= 0 else -1.0
            return MapSteer("steer", self._committed_sign, rel, distance, "steering-rear-commit")
        if off <= self.deadzone_deg:
            return MapSteer("none", None, rel, distance, "on-course")
        return MapSteer("steer", max(-1.0, min(1.0, rel / 90.0)), rel, distance, "steering")
