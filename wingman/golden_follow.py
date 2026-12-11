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

ADR 206 (2026-11-30) changes three things after ADR 205's follow arm cost re-arms once it moved the
aircraft (11 in 111 follow rounds against 23 in 99, p 0.034), mostly on the detour to the entry point:

- it engages only when the path is nearly on the way: flying via the entry point and along the path
  to its re-arm point is at most `max_detour_m` longer than flying straight at the re-arm point;
  It lets go once the aim is `behind_deg` or more off the nose: the path is no longer on the way;
- it hands back within `rearm_handback_m` of the path's own re-arm point, measured along the path.
  That point is the fix 3 to 6 s before the confirmed re-arm, often short of the ring site's centre,
  and the ADR 205 follower turned back toward it once past (`steering-rear-commit`);
- it hands the path's altitude at the aim point to `PathAltitude`, which pulses the nose toward it:
  on the path leg up or down, on the entry leg up only, and never down toward a path, or from a
  reading, under `alt_floor_m` (the HUD drops the minus sign below 0 m).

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
from .round_trial import RoundTrial

FOLLOW, CONTROL = "follow", "control"
ON_FINAL_DEG = 45.0     # on the final stretch: the heading within this of the path's own
# The compass is trusted only while it agrees with the track between consecutive fixes. Near
# vertical it flips: on 2026-11-29 05:01:51, pulling out of a -205 m/s dive, it read 51 deg on a
# 265 deg track, and the follower let go of a ring 18 deg off the nose as "169 deg off".
COMPASS_TRACK_MAX_DEG = 90.0
TRACK_MIN_M = 100.0     # a track needs this much movement between fixes (1.5 s apart)...
TRACK_MAX_M = 1500.0    # ...and no more (a gap or a jump in the fix is not a track)
RING_RETURN_LET_GO = 1.5   # D8 lets go of a ring this many times ring_return_max_m away
RING_RETURN_HARD_TURN = 0.5   # D8: at this roll error (45 deg off the nose) or more, no nose-down


def _d(key: str):
    return schema_default(f"terrain_service.golden_paths.follow.{key}")


class GoldenFollowTrial(RoundTrial):
    """This round's arm (ADR 205 D3), drawn at the round start on the main loop."""

    def __init__(self, share: float, rng: "random.Random | None" = None) -> None:
        super().__init__(share, FOLLOW, CONTROL, label="golden_paths.follow.share", rng=rng)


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


def remaining_m(pts: np.ndarray, k: int, u: float, k_end: int) -> float:
    """Distance along the path from the place (segment k, fraction u) to waypoint k_end."""
    if k >= k_end:
        return 0.0
    seg = math.hypot(pts[k + 1, 1] - pts[k, 1], pts[k + 1, 2] - pts[k, 2])
    left = seg * (1.0 - u)
    for j in range(k + 1, k_end):
        left += math.hypot(pts[j + 1, 1] - pts[j, 1], pts[j + 1, 2] - pts[j, 2])
    return left


def alt_at(pts: np.ndarray, k: int, u: float) -> float:
    """The path's altitude at the place (segment k, fraction u)."""
    if k + 1 >= len(pts):
        return float(pts[k, 3])
    return float(pts[k, 3] + (pts[k + 1, 3] - pts[k, 3]) * u)


def ring_altitude(paths) -> "float | None":
    """ADR 206 D8: a ring's height, the median altitude at its golden paths' re-arm points; None
    for a ring with no golden path."""
    alts = []
    for path in paths:
        pts = path.get("pts") if path is not None else None
        if pts is None or len(pts) == 0:
            continue
        alts.append(float(pts[approach_end(pts, path.get("rearm")), 3]))
    return float(np.median(alts)) if alts else None


def reading_ring_alt(reading) -> "float | None":
    """The height of the reading's ring: its site's own re-arm height, else its golden paths'
    median (ADR 206 D8, revised 2026-12-03); None with neither."""
    alt = getattr(reading, "ring_alt", None)
    if alt is not None:
        return float(alt)
    paths = reading.ring_paths or ((reading.best,) if reading.best is not None else ())
    return ring_altitude(paths)


def descent_ring(arena, x: float, z: float, reach_m: "float | None") -> "tuple | None":
    """ADR 210, revised 2026-12-07: the ring the descent aims for, as (ring, height, distance m):
    the lowest ring with a known height within `reach_m` of (x, z), whatever the heading. None
    when no ring qualifies.

    The ring a resupply run heads for (`GoldenPaths.observe`) is the nearest within 45 deg of the
    heading, and an empty-rack search circles, so it changed every few seconds. On Crucible at
    2026-12-07 03:37 it switched between ring 0 (642 m, 4 km off) and ring 1 (about 1,700 m,
    2.2 km off), and each switch to ring 1 ended the descent (Anomaly 017)."""
    if arena is None or not reach_m:
        return None
    best = None
    for i, site in enumerate(arena.sites):
        if math.isnan(site[0]):
            continue
        dist = math.hypot(site[0] - x, site[1] - z)
        if dist > reach_m:
            continue
        alt = arena.site_alt(i)
        if alt is None:
            alt = ring_altitude(tuple(p for p in arena.paths if p["site"] == i))
        if alt is not None and (best is None or alt < best[1]):
            best = (i, float(alt), dist)
    return best


def closing_side_guard(cmd: MapSteer, way_out: "dict | None") -> MapSteer:
    """ADR 206 D8, revised 2026-12-03: no roll toward the side the map says meets the ground first.

    `way_out` is the terrain reading's seconds to impact by manoeuvre, None for clear. Its table
    is filled only while the path ahead meets the ground within the decide window. A roll toward
    a side that closes, while the other side is clear or closes later, becomes no roll. Twice on
    2026-12-03 the ring return held 1 s left rolls toward the side that closed first, with right
    clear: 07:43:06 (left 3.0 s, Icebound Snow) and 08:58:07 (left 3.2 s, Stone Forest); both
    aircraft hit the ground. It only withholds a roll; it never climbs, so the terrain trial's
    control arm still flies without the map's own action (ADR 172)."""
    if not way_out or cmd.kind != "steer" or not cmd.error_norm:
        return cmd
    side, other = ("right", "left") if cmd.error_norm > 0 else ("left", "right")
    if side not in way_out or other not in way_out:
        return cmd
    t_side, t_other = way_out.get(side), way_out.get(other)
    if t_side is None or (t_other is not None and t_other <= t_side):
        return cmd
    return MapSteer("none", None, cmd.relative_deg, cmd.distance_m, f"terrain-{side}")


def segment_m(px: float, pz: float, ax: float, az: float, bx: float, bz: float) -> float:
    """Distance from (px, pz) to the segment from (ax, az) to (bx, bz)."""
    dx, dz = bx - ax, bz - az
    length2 = dx * dx + dz * dz
    t = 0.0 if length2 <= 0 else max(0.0, min(1.0, ((px - ax) * dx + (pz - az) * dz) / length2))
    return math.hypot(px - (ax + t * dx), pz - (az + t * dz))


def detour_m(pts: np.ndarray, k_entry: int, k_end: int, entry, x: float, z: float) -> float:
    """How much longer it is from (x, z) via the entry point and along the path to its re-arm
    point (waypoint k_end) than straight to that point (ADR 206 D1)."""
    _d, k, u = project(pts, k_entry, k_end, entry[0], entry[1])
    via = math.hypot(entry[0] - x, entry[1] - z) + remaining_m(pts, k, u, k_end)
    return via - math.hypot(pts[k_end, 1] - x, pts[k_end, 2] - z)


ALT_MIN_RANGE_M = 300.0     # the wanted climb or dive angle is taken over at least this far


class PathAltitude:
    """ADR 206 D3: the path's altitude, flown as ADR 171's descent flies its target. The
    flight-path angle lands about every 3 s and lags, so one nose pulse per new sample, no
    sooner than `min_gap_s` after the last, and never a hold. The wanted angle points at the
    path's altitude at the aim point, clamped to `max_up_deg` and `max_down_deg`.

    `update` returns ("up" or "down", wanted) for a pulse; ("hold", wanted) while it owns the
    pitch with nothing to press: on the path leg, and on the entry leg below the path's
    altitude, where the marker seek given the pitch between pulses dived the jet away from the
    path (2026-11-30 12:02); (None, wanted) while it has no say, and the run's own pitch
    flies: on the entry leg (`down_ok` False) at or above the path's altitude. No I/O, no
    clock."""

    def __init__(self, tolerance_deg: float, max_up_deg: float, max_down_deg: float,
                 min_gap_s: float, floor_m: float) -> None:
        self.tolerance_deg = float(tolerance_deg)
        self.max_up_deg = float(max_up_deg)
        self.max_down_deg = float(max_down_deg)
        self.min_gap_s = float(min_gap_s)
        self.floor_m = float(floor_m)
        self.reset()

    def reset(self) -> None:
        self._sample_ts = None
        self._last_pulse_at: "float | None" = None

    def wanted_deg(self, alt: float, target_alt: float, aim_m: "float | None") -> float:
        rng = max(float(aim_m or 0.0), ALT_MIN_RANGE_M)
        want = math.degrees(math.atan2(float(target_alt) - float(alt), rng))
        return max(-self.max_down_deg, min(self.max_up_deg, want))

    def update(self, now: float, alt: "float | None", angle: "float | None", sample_ts,
               target_alt: "float | None", aim_m: "float | None", down_ok: bool):
        if target_alt is None or alt is None:
            return None, None
        down_ok = down_ok and target_alt >= self.floor_m and alt >= self.floor_m
        want = self.wanted_deg(alt, target_alt, aim_m)
        owns = down_ok or alt < target_alt
        idle = "hold" if owns else None
        if not owns or angle is None:
            return idle, want
        if self._last_pulse_at is not None and now - self._last_pulse_at < self.min_gap_s:
            return idle, want
        if sample_ts == self._sample_ts:
            return idle, want
        self._sample_ts = sample_ts
        if angle < want - self.tolerance_deg:
            self._last_pulse_at = now
            return "up", want
        if down_ok and angle > want + self.tolerance_deg:
            self._last_pulse_at = now
            return "down", want
        return idle, want


class RingDescent:
    """ADR 210: bring an empty-rack search down to a ring's height.

    Anomaly 017: with every rack empty and no marker on screen, the search circles far above the
    ring, and the marker stays under the camera's view. Over 26 searches of 20 s or more from
    2026-12-04 19:11 to 12-06 09:40 the aircraft sat a median of about 1,100 m above the ring's
    height. 22 had an emergency climb in the 40 s before them, and 18 of those handed back with the
    path still climbing, so the aircraft zoomed on with nothing to bring it down (measured).

    The ring is the lowest within reach, whatever the heading (`descent_ring`, revised 2026-12-07).
    It starts once the altitude is `start_above_m` over the target, which is the ring's height plus
    `margin_m`. While it flies the target never rises: a higher ring fed on the way down does not
    end it. It ends at the target, or after `max_s`. Each decision uses a new flight-path
    sample, no sooner than `min_gap_s` after the last pulse:

    - "down" while the path is shallower than `-max_down_deg` and the descent is under half the
      fastest allowed;
    - "up" when the descent is faster than the fastest allowed, unless the speed is under
      `min_pull_kph` (a pull at a stalling speed steepens the path, ADR 171);
    - otherwise "hold": still descending, nothing to press.

    The fastest descent allowed is the altitude over `ttg_s`. The tree's hard recovery fires at 30 s
    to ground (`recover_below_time_s`), so a fixed -20 deg at 600 KPH (57 m/s) would trip it under
    about 1,700 m and climb the aircraft away again. With `ttg_s` at 45 the descent eases as it
    comes down: 56 m/s at 2,500 m, 16 m/s at 700 m.

    `closing` (the map says the path ahead meets the ground within its decide window) turns a
    "down" into a "hold". It never climbs: the terrain avoidance does that.

    `ground` (CR-020-05) is the highest ground under the aircraft and along its track, from the
    terrain service; None when the map cannot say. The HUD altitude is the map's height, not the
    height over the ground. Without it, Crucible's ring 0 (642 m, 4 km off) sets a target of
    942 m wherever the aircraft is, under any higher ground on the way, and 1,900 m over a
    1,700 m plateau is paced as 1,900 m of room. With it, the descent stops at the ground plus
    `margin_m` whatever the ring, and the fastest descent allowed is the height over that ground
    over `ttg_s` (ADR 218).

    `update` returns None while no descent is flying. `started` and `ended` say why it began and
    why it stopped, for the log."""

    def __init__(self, *, margin_m: float, start_above_m: float, ttg_s: float,
                 max_down_deg: float, min_gap_s: float, min_pull_kph: float,
                 max_s: float, max_ring_m: float) -> None:
        self.margin_m = float(margin_m)
        self.start_above_m = float(start_above_m)
        self.ttg_s = float(ttg_s)
        self.max_down_deg = float(max_down_deg)
        self.min_gap_s = float(min_gap_s)
        self.min_pull_kph = float(min_pull_kph)
        self.max_s = float(max_s)
        self.max_ring_m = float(max_ring_m)
        self.reset()

    def reset(self) -> None:
        self.active = False
        self.target_m: "float | None" = None
        self.started: "str | None" = None
        self.ended: "str | None" = None
        self._since: "float | None" = None
        self._sample_ts = None
        self._last_pulse_at: "float | None" = None

    def stop(self, why: str) -> None:
        """End a flying descent from outside (a marker in view, the run over)."""
        if self.active:
            self.active = False
            self.ended = why

    def fastest_mps(self, alt: float) -> float:
        """The fastest descent allowed at this height (m/s, positive): the height over the ground
        when it is known (CR-020-05), else the altitude."""
        return max(0.0, float(alt)) / self.ttg_s

    def update(self, now: float, alt: "float | None", rate: "float | None",
               angle: "float | None", sample_ts, speed_kph: "float | None",
               ring_alt: "float | None", closing: bool = False,
               ground: "float | None" = None) -> "str | None":
        if ring_alt is None:
            self.stop("no ring height")
            return None
        target = float(ring_alt) + self.margin_m
        if self.active:
            # Revised 2026-12-07: the ring fed can change on the way down, and a higher one ended
            # every descent that logged "at the target" from 2026-12-06 13:51 to 12-07 07:05, at
            # 1,338 to 1,949 m, none at its own ring (Anomaly 017). The ring's target only falls.
            target = min(target, self.target_m)
        # CR-020-05: the ground under the aircraft and ahead, plus the margin, is a floor the
        # ring's target never goes under. It moves with the ground, so it may rise.
        floor = None if ground is None else float(ground) + self.margin_m
        goal = target if floor is None or floor <= target else floor
        if not self.active:
            if alt is None or alt <= goal + self.start_above_m:
                return None
            # The last pulse and sample are kept across a restart: a marker flickering in and
            # out of view stops and restarts the descent, and must not reopen the pulse gap.
            self.active, self._since = True, now
            self.ended = None
            self.started = (f"{alt:.0f} m, the ring {ring_alt:.0f} m, down to {goal:.0f} m"
                            + ("" if goal == target else f" (the ground {ground:.0f} m)"))
        self.target_m = target
        if now - self._since >= self.max_s:
            self.stop(f"time limit at {alt:.0f} m" if alt is not None else "time limit")
            return None
        if alt is None or angle is None or rate is None:
            return "hold"
        if alt <= goal:
            self.stop(f"at {alt:.0f} m, the target {goal:.0f} m"
                      + ("" if goal == target else f" (the ground {ground:.0f} m)"))
            return None
        # A sample read inside the gap is spent there: it predates the last pulse's effect.
        if sample_ts == self._sample_ts:
            return "hold"
        self._sample_ts = sample_ts
        if self._last_pulse_at is not None and now - self._last_pulse_at < self.min_gap_s:
            return "hold"
        # CR-020-05: time to the ground below, not to the map's zero height.
        fastest = self.fastest_mps(alt if ground is None else alt - float(ground))
        descent = -float(rate)
        if descent > fastest:
            if speed_kph is not None and speed_kph < self.min_pull_kph:
                return "hold"
            self._last_pulse_at = now
            return "up"
        if angle > -self.max_down_deg and descent < 0.5 * fastest:
            if closing:
                return "hold"
            self._last_pulse_at = now
            return "down"
        return "hold"


@dataclass(frozen=True)
class FollowStep:
    """One fix's outcome while the follower has, or has just let go of, a run."""

    state: str                      # "engage", "follow" or "release"; D8: "return-start",
                                    # "return" or "return-end"
    ring: int
    path_id: object                 # None for the ring return (D8)
    reason: str
    leg: "str | None" = None        # "entry" or "path"; "ring" for the ring return (D8)
    aim: "tuple[float, float] | None" = None
    steer: "MapSteer | None" = None
    target_alt: "float | None" = None   # the path's altitude at the aim (ADR 206 D3)
    down_ok: bool = False               # the altitude may be followed down: the path leg
    detour: "float | None" = None       # at the engage: the extra distance via the path (D1)
    best_id: object = None              # at the engage: the ring's best path, when not the one taken (D7)

    def log_text(self) -> str:
        head = f"state={self.state} ring={self.ring}" + (
            "" if self.path_id is None else f" path=#{self.path_id}")
        if self.steer is None:
            return f"{head} ({self.reason})"
        s = self.steer
        rel = "-" if s.relative_deg is None else f"{s.relative_deg:+.0f}"
        err = "-" if s.error_norm is None else f"{s.error_norm:+.2f}"
        extra = "" if self.detour is None else f"detour={self.detour:.0f} "
        if self.best_id is not None:
            extra += f"best=#{self.best_id} "
        if self.target_alt is not None:
            extra += f"talt={self.target_alt:.0f}{'' if self.down_ok else '^'} "
        return (f"{head} leg={self.leg} aim={self.aim[0]:.0f},{self.aim[1]:.0f} aim_m={s.distance_m:.0f} "
                f"{extra}rel={rel} err={err} ({s.reason})")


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
        self.max_detour_m = float(cfg.get("max_detour_m", _d("max_detour_m")))
        self.rearm_handback_m = float(cfg.get("rearm_handback_m", _d("rearm_handback_m")))
        self.behind_deg = float(cfg.get("behind_deg", _d("behind_deg")))
        self.capture_between_fixes = bool(cfg.get("capture_between_fixes",
                                                  _d("capture_between_fixes")))
        self.closest_path = bool(cfg.get("closest_path", _d("closest_path")))
        # ADR 206 verdict (2026-12-04): golden paths off, the ring return stays. False keeps
        # every path engage out (D1 to D7), so only the ring return flies.
        self.follow_paths = bool(cfg.get("follow_paths", _d("follow_paths")))
        self.ring_return = bool(cfg.get("ring_return", _d("ring_return")))
        self.ring_return_max_m = float(cfg.get("ring_return_max_m", _d("ring_return_max_m")))
        self.ring_return_descend_m = float(cfg.get("ring_return_descend_m",
                                                   _d("ring_return_descend_m")))
        self._ring_return: "tuple[int, tuple[float, float], float | None] | None" = None
        self._ring_steer = MapPointSteer()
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

    def _offered(self, reading) -> tuple:
        """The paths this follower may take at the reading's ring: the best one only, or with
        ADR 206 D7 every path there (the best first)."""
        if self.closest_path and reading.ring_paths:
            return tuple(reading.ring_paths)
        return (reading.best,) if reading.best is not None else ()

    def _choose(self, reading, x: float, z: float) -> "tuple[dict, float] | None":
        """The offered path with the smallest detour (ADR 206 D1) that the follower may engage,
        and that detour; None when none qualifies. Ties keep the file order: pinned, then score."""
        chosen = None
        for path in self._offered(reading):
            if path.get("side") is None or reading.heading == path["side"]:
                continue        # no heading of its own, or already on it
            pts = path["pts"]
            k_end = approach_end(pts, path.get("rearm"))
            entry, k_entry = point_back(pts, k_end, self.entry_m)
            detour = detour_m(pts, k_entry, k_end, entry, x, z)
            d_path, k, u = project(pts, k_entry, k_end, x, z)
            if detour > self.max_detour_m or (
                    self.rearm_handback_m > 0 and d_path <= self.capture_m
                    and remaining_m(pts, k, u, k_end) <= self.rearm_handback_m):
                continue
            if chosen is None or detour < chosen[1]:
                chosen = (path, detour)
        return chosen

    def _still_offered(self, reading, pid) -> bool:
        """Whether the engaged path is still one this follower would take at its ring: the best
        path, or with D7 any path there (a rebuilt golden file can drop it)."""
        return any(p["id"] == pid for p in self._offered(reading))

    def reset(self) -> "FollowStep | None":
        """End the run (a re-arm, a death, the run over): a release step if one was engaged."""
        held, self._engaged = self._engaged, None
        self._best = self._ring_xz = self._prev_fix = None
        self._steer.reset()
        if self._ring_return is not None:
            return self._end_ring_return("the resupply run is over")
        if held is None:
            return None
        return FollowStep("release", held[0], held[1], "the resupply run is over")

    def step(self, reading, x: float, z: float, heading: "float | None",
             way_out: "dict | None" = None) -> "FollowStep | None":
        """`reading` is the fix's GoldenReading (golden_path.GoldenPaths.observe); None with no
        golden file. Returns None while nothing is followed. `way_out` is the terrain reading's
        table of seconds to impact by manoeuvre, None while the path ahead is clear.

        A golden path comes first. With D8 on and no path engaged, the ring return steers for
        the ring site instead; a path that engages takes over from it."""
        prev = self._prev_fix
        compass_ok = self._compass_ok(x, z, heading)
        out = (self._step_path(reading, x, z, heading, prev, compass_ok)
               if self.follow_paths else None)
        if out is not None or self._engaged is not None:
            if self._engaged is not None:
                self._ring_return = None        # a path engaged: it has the run
                self._ring_steer.reset()
            return out
        if not self.ring_return:
            return None
        return self._step_ring(reading, x, z, heading, compass_ok, way_out)

    def _step_ring(self, reading, x: float, z: float, heading: "float | None",
                   compass_ok: bool, way_out: "dict | None" = None) -> "FollowStep | None":
        """ADR 206 D8: steer for the ring site, at the ring's height. The controller applies it
        only while no marker is on screen (Anomaly 017: an empty-rack search circled 80 s about
        1,850 m above a ring it could not see).

        The height is the median altitude of the ring's own re-arms, from the golden file's site
        (revised 2026-12-03). A golden path's re-arm point lies 3 to 6 s before the confirmation,
        up to 2.7 km from the ring: their median put Crucible's ring 4 at 1,940 m against re-arms at
        1,164 m, and Crimson Canyon's ring 2 at 1,516 m against 444 m. The paths' median is the
        fallback for a file without site heights."""
        held = self._ring_return
        if held is None:
            if (reading is None or reading.ring_xz is None or heading is None or not compass_ok
                    or reading.ring_m > self.ring_return_max_m):
                return None
            alt = reading_ring_alt(reading)
            held = self._ring_return = (reading.ring, reading.ring_xz, alt)
            self._ring_steer.reset()
            state = "return-start"
        else:
            state = "return"
        ring, (rx, rz), alt = held
        ring_m = math.hypot(rx - x, rz - z)
        if ring_m > RING_RETURN_LET_GO * self.ring_return_max_m:
            return self._end_ring_return(f"{ring_m:.0f} m from the ring")
        if heading is None:
            return None         # the command goes stale; the ring is held for the next heading
        if compass_ok:
            cmd = closing_side_guard(self._ring_steer.command(x, z, heading, rx, rz), way_out)
        else:
            cmd = MapSteer("none", None, None, ring_m, "compass-off-track")
        # Revised 2026-12-03: no nose-down while turning hard. A down pulse with a hard roll
        # tumbled the aircraft twice (08:58:04, -6 to -53 deg; 09:29:53, +54 to -42 deg in 1.3 s).
        # Over the D8 sessions, 40 down pulses at a roll error of 0.5 or more were followed by
        # 2 dives past -40 deg and 6 deaths within 12 s, against 0 and 1 after 34 at less.
        turning_hard = (cmd.kind == "steer" and cmd.error_norm is not None
                        and abs(cmd.error_norm) >= RING_RETURN_HARD_TURN)
        down_ok = ring_m <= self.ring_return_descend_m and not turning_hard
        return FollowStep(state, ring, None, "ring return", "ring", (float(rx), float(rz)), cmd,
                          target_alt=alt, down_ok=down_ok)

    def _end_ring_return(self, why: str) -> FollowStep:
        ring = self._ring_return[0]
        self._ring_return = None
        self._ring_steer.reset()
        return FollowStep("return-end", ring, None, why)

    def _step_path(self, reading, x: float, z: float, heading: "float | None", prev,
                   compass_ok: bool) -> "FollowStep | None":
        """D1 to D7: engage, follow and release a golden path."""
        best = None if reading is None else reading.best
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
                elif not self._still_offered(reading, pid):
                    why = self._gone_why()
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
                elif reading.ring == ring and not self._still_offered(reading, pid):
                    why = self._gone_why()
                elif compass_ok and ring_off > self.keep_ring_deg:
                    why = f"the ring is {ring_off:.0f} deg off the nose"
            if why is not None:
                return self._release(why)
            best = self._best
            state = "follow"
            detour = None
            best_id = None
        else:
            if (reading is None or heading is None or not compass_ok
                    or reading.ring_off_deg is None or reading.ring_off_deg > self.ring_ahead_deg
                    or not self.entry_m < reading.ring_m <= self.follow_start_m):
                return None
            # ADR 206 D1: only a path that is nearly on the way. The ADR 205 follower's loss was
            # the detour to the entry point (4 re-arms in 40 runs that never reached the path).
            # D7: every path at the ring is offered, not only the best one, and the one with the
            # smallest detour is taken. Replayed over 819 runs, the best path alone engaged 160 at a
            # median detour of 275 m; the closest engaged 459 at 117 m.
            choice = self._choose(reading, x, z)
            if choice is None:
                return None
            best, detour = choice
            best_id = (reading.best["id"] if reading.best is not None
                       and reading.best["id"] != best["id"] else None)
            self._engaged = (reading.ring, best["id"])
            self._best = best
            self._ring_xz = reading.ring_xz
            self._leg = "entry"
            self._steer.reset()
            state = "engage"
        pts = best["pts"]
        k_end = approach_end(pts, best.get("rearm"))
        entry, k_entry = point_back(pts, k_end, self.entry_m)
        d_path, k, u = project(pts, k_entry, k_end, x, z)
        if self._leg == "entry":
            path_hdg = (heading_deg(pts[k, 1], pts[k, 2], pts[k + 1, 1], pts[k + 1, 2])
                        if k + 1 < len(pts) else heading)
            on_final = d_path <= self.capture_m and abs(relative_bearing(heading, path_hdg)) <= ON_FINAL_DEG
            # ADR 206 D5: fixes land 1.5 s apart, 375 m at 250 m/s, so a pass beside the entry
            # point can fall between two of them (2026-12-01 21:50:22, 403 m, then 108 deg behind).
            passed = (self.capture_between_fixes and state == "follow" and prev is not None
                      and math.hypot(x - prev[0], z - prev[1]) <= TRACK_MAX_M
                      and segment_m(entry[0], entry[1], prev[0], prev[1], x, z) <= self.capture_m)
            if math.hypot(entry[0] - x, entry[1] - z) <= self.capture_m or on_final or passed:
                self._leg = "path"
                self._steer.reset()
        # ADR 206 D2: the path's own re-arm point hands back, measured along the path. Past it the
        # ADR 205 follower aimed behind the aircraft and turned it back (5 of 57 runs, none re-armed).
        left = remaining_m(pts, k, u, k_end)
        if (self.rearm_handback_m > 0 and (self._leg == "path" or d_path <= self.capture_m)
                and left <= self.rearm_handback_m):
            return self._release(f"{left:.0f} m from the path's re-arm point: the marker seek has it")
        aim = entry if self._leg == "entry" else point_ahead(pts, k, u, k_end, self.lookahead_m)
        _da, ka, ua = project(pts, k_entry, k_end, aim[0], aim[1])
        if compass_ok:
            cmd = self._steer.command(x, z, heading, aim[0], aim[1])
        else:
            # Hold the engagement, steer nothing: a flipped compass would turn the wrong way.
            cmd = MapSteer("none", None, None, math.hypot(aim[0] - x, aim[1] - z), "compass-off-track")
        # ADR 206 D1, held: a path whose aim has fallen behind is no longer on the way. Replayed over
        # the trial's logs, 4 runs drifted 400 to 1,100 m off the path after the capture and would
        # have been turned back toward it.
        if cmd.relative_deg is not None and abs(cmd.relative_deg) >= self.behind_deg:
            if state == "engage":
                self._engaged = None
                self._best = self._ring_xz = None
                self._steer.reset()
                return None
            return self._release(f"the path's aim is {abs(cmd.relative_deg):.0f} deg off the nose: "
                                 "no longer on the way")
        return FollowStep(state, self._engaged[0], self._engaged[1],
                          "engaged" if state == "engage" else "following",
                          self._leg, (float(aim[0]), float(aim[1])), cmd,
                          target_alt=alt_at(pts, ka, ua), down_ok=self._leg == "path", detour=detour,
                          best_id=best_id)

    def _gone_why(self) -> str:
        return ("the path is no longer in the golden file" if self.closest_path
                else "the best path changed")

    def _release(self, why: str) -> FollowStep:
        ring, pid = self._engaged
        self._engaged = None
        self._best = self._ring_xz = None
        self._steer.reset()
        return FollowStep("release", ring, pid, why)
