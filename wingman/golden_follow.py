"""ADR 205 D2 and D3: fly a resupply run onto the best golden path, as a per-round trial.

Design 017's shadow (`GOLDENPATH:`) names the ring a resupply run heads for and the best golden
path into it. On 2026-11-28 only 2 of 20 arrivals came in on that path's heading, and arriving from
the best side was worth about 9 more clean re-arms per 100 runs (Design 017, phases 5a and 5b).

The follower takes a run's roll when the ring it names is ahead (within `ring_ahead_deg` of the
heading), between `entry_m` and `follow_start_m` away, has a golden path, and the aircraft is not
already on that path's heading. It steers for the entry point, the path point `entry_m` before the
re-arm, until it is within `capture_m` of that point, or of the path's final stretch on the path's
own heading. Then it steers for the point `lookahead_m` ahead along the path. It lets go within
`handback_m` of the ring, when the ring's best path changes, or with no heading. It keeps the
ring it engaged while that ring is within `keep_ring_deg` of the nose, even when the shadow names
another: its own turn moves the track the shadow picks the ring from (on 2026-11-28, 5 of 17
follow releases were "the ring headed for is now N"). Steering is
`wingman.map_steer`'s roll error. The altitude stays the run's own.

Drawn per round: `follow` (probability `share`) flies it; `control` flies as before and logs what it
would have steered. Pure: no I/O, no threads. The tick handler decides on each fix and hands the
error to the controller, which applies it in the pursuit loop.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

import numpy as np

from .config_schema import schema_default
from .golden_path import heading_deg
from .map_steer import MapPointSteer, MapSteer, relative_bearing

FOLLOW, CONTROL = "follow", "control"
ON_FINAL_DEG = 45.0     # on the final stretch: the heading within this of the path's own
# The compass is trusted only while it agrees with the track between consecutive fixes. Near
# vertical it flips: on 2026-11-29 05:01:51, pulling out of a -205 m/s dive, it read 51 deg on a
# 265 deg track, and the follower let go of a ring 18 deg off the nose as "169 deg off".
COMPASS_TRACK_MAX_DEG = 90.0
TRACK_MIN_M = 100.0     # a track needs this much movement between fixes (1.5 s apart)...
TRACK_MAX_M = 1500.0    # ...and no more (a gap or a jump in the fix is not a track)


def _d(key: str):
    return schema_default(f"terrain_service.golden_paths.follow.{key}")


class GoldenFollowTrial:
    """This round's arm (ADR 205 D3), drawn at the round start on the main loop."""

    def __init__(self, share: float, rng: "random.Random | None" = None) -> None:
        if not 0.0 <= share <= 1.0:
            raise ValueError(f"golden_paths.follow.share {share!r} is outside 0 to 1")
        self.share = float(share)
        self._rng = rng if rng is not None else random.Random()
        self.arm: "str | None" = None
        self.rounds = 0

    @property
    def enabled(self) -> bool:
        return self.share > 0.0

    def new_round(self) -> "str | None":
        """Draw this round's arm, or None while the trial is off."""
        if not self.enabled:
            self.arm = None
            return None
        self.arm = FOLLOW if self._rng.random() < self.share else CONTROL
        self.rounds += 1
        return self.arm


def approach_end(pts: np.ndarray, rearm_xz) -> int:
    """The waypoint nearest the path's re-arm point: the paths run on past it (the climb-out)."""
    if rearm_xz is None:
        return len(pts) - 1
    d = np.hypot(pts[:, 1] - rearm_xz[0], pts[:, 2] - rearm_xz[1])
    return int(np.argmin(d))


def point_back(pts: np.ndarray, k_end: int, dist: float) -> "tuple[tuple[float, float], int]":
    """The point `dist` along the path before waypoint k_end, and the index of the waypoint that
    starts its segment. A path shorter than that gives its first point."""
    left = float(dist)
    for k in range(k_end, 0, -1):
        ax, az, bx, bz = pts[k - 1, 1], pts[k - 1, 2], pts[k, 1], pts[k, 2]
        seg = math.hypot(bx - ax, bz - az)
        if seg >= left and seg > 0.0:
            u = left / seg
            return (bx + (ax - bx) * u, bz + (az - bz) * u), k - 1
        left -= seg
    return (float(pts[0, 1]), float(pts[0, 2])), 0


def project(pts: np.ndarray, k_lo: int, k_hi: int, x: float, z: float) -> "tuple[float, int, float]":
    """(distance, segment index, fraction along it) of the nearest place to (x, z) on the path
    between waypoints k_lo and k_hi."""
    best = (math.inf, k_lo, 0.0)
    for k in range(k_lo, max(k_lo + 1, k_hi)):
        if k + 1 >= len(pts):
            d = math.hypot(x - pts[k, 1], z - pts[k, 2])
            return min(best, (d, k, 0.0))
        ax, az, bx, bz = pts[k, 1], pts[k, 2], pts[k + 1, 1], pts[k + 1, 2]
        sx, sz = bx - ax, bz - az
        seg2 = sx * sx + sz * sz
        u = 0.0 if seg2 <= 0.0 else min(1.0, max(0.0, ((x - ax) * sx + (z - az) * sz) / seg2))
        d = math.hypot(ax + sx * u - x, az + sz * u - z)
        if d < best[0]:
            best = (d, k, u)
    return best


def point_ahead(pts: np.ndarray, k: int, u: float, k_end: int, dist: float) -> "tuple[float, float]":
    """The point `dist` along the path ahead of the place (segment k, fraction u), at most the
    waypoint k_end."""
    x = pts[k, 1] + (pts[k + 1, 1] - pts[k, 1]) * u if k + 1 < len(pts) else pts[k, 1]
    z = pts[k, 2] + (pts[k + 1, 2] - pts[k, 2]) * u if k + 1 < len(pts) else pts[k, 2]
    left = float(dist)
    j = k + 1
    while j <= k_end:
        seg = math.hypot(pts[j, 1] - x, pts[j, 2] - z)
        if seg >= left and seg > 0.0:
            f = left / seg
            return (x + (pts[j, 1] - x) * f, z + (pts[j, 2] - z) * f)
        left -= seg
        x, z = pts[j, 1], pts[j, 2]
        j += 1
    return (float(pts[k_end, 1]), float(pts[k_end, 2]))


@dataclass(frozen=True)
class FollowStep:
    """One fix's outcome while the follower has, or has just let go of, a run."""

    state: str                      # "engage", "follow" or "release"
    ring: int
    path_id: object
    reason: str
    leg: "str | None" = None        # "entry" or "path"
    aim: "tuple[float, float] | None" = None
    steer: "MapSteer | None" = None

    def log_text(self) -> str:
        head = f"state={self.state} ring={self.ring} path=#{self.path_id}"
        if self.steer is None:
            return f"{head} ({self.reason})"
        s = self.steer
        rel = "-" if s.relative_deg is None else f"{s.relative_deg:+.0f}"
        err = "-" if s.error_norm is None else f"{s.error_norm:+.2f}"
        return (f"{head} leg={self.leg} aim={self.aim[0]:.0f},{self.aim[1]:.0f} aim_m={s.distance_m:.0f} "
                f"rel={rel} err={err} ({s.reason})")


class GoldenFollower:
    """Decides, fix by fix, whether a resupply run is on the golden path and where to steer."""

    def __init__(self, cfg: "dict | None" = None):
        cfg = cfg or {}
        self.follow_start_m = float(cfg.get("follow_start_m", _d("follow_start_m")))
        self.entry_m = float(cfg.get("entry_m", _d("entry_m")))
        self.capture_m = float(cfg.get("capture_m", _d("capture_m")))
        self.lookahead_m = float(cfg.get("lookahead_m", _d("lookahead_m")))
        self.handback_m = float(cfg.get("handback_m", _d("handback_m")))
        self.ring_ahead_deg = float(cfg.get("ring_ahead_deg", _d("ring_ahead_deg")))
        self.keep_ring_deg = float(cfg.get("keep_ring_deg", _d("keep_ring_deg")))
        self._steer = MapPointSteer()
        self._engaged: "tuple[int, object] | None" = None
        self._best: "dict | None" = None                       # the engaged ring's path, kept
        self._ring_xz: "tuple[float, float] | None" = None     # the engaged ring's site
        self._prev_fix: "tuple[float, float] | None" = None
        self._leg = "entry"

    def _compass_ok(self, x: float, z: float, heading: "float | None") -> bool:
        """False while the compass is more than COMPASS_TRACK_MAX_DEG off the track from the
        previous fix. No heading, or no usable track, is not a disagreement."""
        prev, self._prev_fix = self._prev_fix, (x, z)
        if heading is None or prev is None:
            return True
        moved = math.hypot(x - prev[0], z - prev[1])
        if not TRACK_MIN_M <= moved <= TRACK_MAX_M:
            return True
        track = heading_deg(prev[0], prev[1], x, z)
        return abs(relative_bearing(track, heading)) <= COMPASS_TRACK_MAX_DEG

    @property
    def engaged(self) -> bool:
        return self._engaged is not None

    def reset(self) -> "FollowStep | None":
        """End the run (a re-arm, a death, the run over): a release step if one was engaged."""
        held, self._engaged = self._engaged, None
        self._best = self._ring_xz = self._prev_fix = None
        self._steer.reset()
        if held is None:
            return None
        return FollowStep("release", held[0], held[1], "the resupply run is over")

    def step(self, reading, x: float, z: float, heading: "float | None") -> "FollowStep | None":
        """`reading` is the fix's GoldenReading (golden_path.GoldenPaths.observe); None with no
        golden file. Returns None while nothing is followed."""
        best = None if reading is None else reading.best
        compass_ok = self._compass_ok(x, z, heading)
        if self._engaged is not None:
            ring, pid = self._engaged
            why = None
            if reading is None:
                why = "no golden reading"
            elif heading is None:
                why = "no compass heading"
            elif self._ring_xz is None:
                # No site position: hold the ring only while the shadow names it.
                if reading.ring != ring:
                    why = f"the ring headed for is now {reading.ring}"
                elif best is None or best["id"] != pid:
                    why = "the best path changed"
                elif reading.ring_m <= self.handback_m:
                    why = f"{reading.ring_m:.0f} m from the ring: the marker seek has it"
            else:
                # The engaged ring is kept through the shadow naming another: the follower's own
                # turn moves the track, and with it the ring the shadow says is ahead.
                rx, rz = self._ring_xz
                ring_m = math.hypot(rx - x, rz - z)
                ring_off = abs(relative_bearing(heading, heading_deg(x, z, rx, rz)))
                if ring_m <= self.handback_m:
                    why = f"{ring_m:.0f} m from the ring: the marker seek has it"
                elif reading.ring == ring and (best is None or best["id"] != pid):
                    why = "the best path changed"
                elif compass_ok and ring_off > self.keep_ring_deg:
                    why = f"the ring is {ring_off:.0f} deg off the nose"
            if why is not None:
                self._engaged = None
                self._best = self._ring_xz = None
                self._steer.reset()
                return FollowStep("release", ring, pid, why)
            best = self._best
            state = "follow"
        else:
            if (best is None or heading is None or not compass_ok or best.get("side") is None
                    or reading.ring_off_deg is None or reading.ring_off_deg > self.ring_ahead_deg
                    or not self.entry_m < reading.ring_m <= self.follow_start_m
                    or reading.heading == best["side"]):
                return None
            self._engaged = (reading.ring, best["id"])
            self._best = best
            self._ring_xz = reading.ring_xz
            self._leg = "entry"
            self._steer.reset()
            state = "engage"
        pts = best["pts"]
        k_end = approach_end(pts, best.get("rearm"))
        entry, k_entry = point_back(pts, k_end, self.entry_m)
        if self._leg == "entry":
            d, k, _u = project(pts, k_entry, k_end, x, z)
            path_hdg = (heading_deg(pts[k, 1], pts[k, 2], pts[k + 1, 1], pts[k + 1, 2])
                        if k + 1 < len(pts) else heading)
            on_final = d <= self.capture_m and abs(relative_bearing(heading, path_hdg)) <= ON_FINAL_DEG
            if math.hypot(entry[0] - x, entry[1] - z) <= self.capture_m or on_final:
                self._leg = "path"
                self._steer.reset()
        if self._leg == "entry":
            aim = entry
        else:
            _d_, k, u = project(pts, k_entry, k_end, x, z)
            aim = point_ahead(pts, k, u, k_end, self.lookahead_m)
        if compass_ok:
            cmd = self._steer.command(x, z, heading, aim[0], aim[1])
        else:
            # Hold the engagement, steer nothing: a flipped compass would turn the wrong way.
            cmd = MapSteer("none", None, None, math.hypot(aim[0] - x, aim[1] - z), "compass-off-track")
        return FollowStep(state, self._engaged[0], self._engaged[1],
                          "engaged" if state == "engage" else "following",
                          self._leg, (float(aim[0]), float(aim[1])), cmd)
