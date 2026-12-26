"""ADR 263: in half of the Air Superiority rounds, wingman flies low through a control point
its team does not hold, checks that the point is captured, and comes round again when it is
not.

The operator captures 2.6 points a round and wingman 0.28 (Performance 019). Of 625
approaches wingman steered at a point's marker, 13% were credited: something ended most of
them first, and none was tried again.

In a `run` round, while the score bar shows A, B and C, a marker within `start_within_m`
starts a run at that point, red or neutral. While the run is on:

1. **Low.** The marker has the steering, whatever target is in view, and the resupply waits
   while weapons remain. Height decides a capture: of the passes within 250 m of a point on
   the map, 43 of 49 less than 100 m over it were credited, and none of 40 more than 300 m
   over it. So the nose goes a little below the marker (`max_below_deg` at most), the
   aircraft is down to `above_m` over the point `level_m` before it, and flies the rest at
   the marker.
2. **Through.** A marker goes about 3 s before the aircraft is at its point. Lost within
   `pass_within_m`, the aircraft flies straight on and pulls up into a climb of `climb_deg`
   just before the point, by the seconds the nose needs. 20 of 88 captures ended in a crash at
   the point itself, the aircraft still diving.
3. **Captured?** The score bar shows the point in the team's color.
4. **Again.** While it does not: straight on for `away_m`, up to `over_m` over the point, then
   a flat turn to the side of the point's pin until its marker is in view, and the approach
   starts over: `max_passes` times, `max_s` in all. After that the point is flown at as any
   other for `rest_s`. The turn is the operator's, the bank key alone (15 deg/s, level, in
   13,210 windows of their flying); a bank and pull climbed at 50 m/s, and the climb-out that
   follows a resupply is half a loop, over which the aircraft was too high and too near to
   come back.

The run also ends when a teammate takes the point, when neither its marker nor its pin has
been seen for `lost_s`, and when every rack is empty. A point behind terrain is not flown at
(operator, 2026-10-16): the run lets go until its marker is clear again. The crash recovery
and the missile evade outrank the run as they outrank any objective, and it goes on after
them. In a `pass` round, in the other game modes and with the trial off, everything flies as
before.

`new_round` runs on the main loop, the rest on the pursuit's thread. Nothing here presses a
key: the pursuit loop steers at what `steer` returns, and by `pitch` and `take_pull`.
"""

from __future__ import annotations

import logging
import math
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from statistics import median
from typing import Callable, NamedTuple

from .air_superiority import (
    ControlPointMarker,
    find_control_point_markers,
    find_control_point_pins,
    read_letter,
    read_score_bar,
)
from .config_schema import schema_default
from .golden_follow import PathAltitude
from .icon_steering import RingIcon
from .resupply import INDICATOR_RADIUS_PX
from .round_trial import RoundTrial
from .suppressed import log_suppressed

logger = logging.getLogger(__name__)

RUN_ARM, PASS_ARM = "run", "pass"
KIND = "air_superiority"            # the pursuit's name for this objective
_SECTION = "pursuit_mode.air_superiority.point_run."
# The settings `PointRun` takes by name, all but the trial's share.
_SETTINGS = ("start_within_m", "level_m", "above_m", "max_dive_deg", "max_below_deg",
             "pass_within_m", "climb_deg", "over_m", "away_m", "max_passes", "max_s", "lost_s",
             "rest_s")

# The camera, at 1200 px of frame height: a thing this many px off the centre is
# atan(px / FOCAL_PX) off the flight path. Fitted on 418 markers 8 deg or more off the nose,
# against the points' known places; the centre is the flight path itself (median error 5 px).
FOCAL_PX = 1150.0
# A marker's size says how far off its point is: with q the px it lacks to 80 (at 1200 px of
# frame height), _NEAR_M + _M_PER_PX * q + _M_PER_PX2 * q * q. Fitted on 4,421 sightings of
# points placed by their markers' bearings: in the sessions left out of a fit, the median
# distance is 0.98 of what it says, and half are 0.78 to 1.09 of it.
_NEAR_PX, _NEAR_M, _M_PER_PX, _M_PER_PX2 = 80.0, 550.0, 23.0, 1.23
# The last sight of a marker is this much nearer than its size says (the median of 36 passes;
# eight in ten are within 300 m of it).
LAST_SIGHT_M = 190.0
# The pull starts this far before the point.
PULL_M = 300.0
# A point that turns the team's within this of when the aircraft is reckoned over it is this
# pilot's capture: the color changes up to 3 s before the closest point, and the reckoning is
# within 1.3 s in eight passes of ten.
CAPTURE_S = 4.0
# A scan that misses the marker for this long is no loss of it; a pin, which an aircraft's icon
# or another pin can cover, for this long.
FLICKER_S = 0.4
PIN_HOLD_S = 1.5
# No scan for this long: the pursuit that flew the run has ended (a death, a takeover).
GAP_S = 3.0
# The airspeed taken when the HUD's has no fresh reading (the approach brake's 850 KPH), and
# the least one believed.
_SPEED_MPS, _MIN_SPEED_MPS = 236.0, 150.0
# A held pitch key turns the flight path this fast: the median of the hold model's own
# estimate over 2,733 holds, 18 to 20 at any airspeed under 300 m/s.
_PITCH_DPS = 20.0
_MAX_PULL_S = 2.5
_APPROACH_PATH_DEG = -10.0      # the flight path taken when the HUD's has no fresh reading
# On the way round the altitude is ADR 206's law, one nose pulse a reading: this far from the
# path wanted before one, this long after the last, down at most this steeply, and the wanted
# height this far ahead. The first waits until a reading shows what the pull did.
_LEVEL_TOLERANCE_DEG, _LEVEL_GAP_S, _LEVEL_DOWN_DEG, _LEVEL_AHEAD_M = 6.0, 2.5, 10.0, 1500.0
_PULL_SHOWS_S = 1.5
# Steeper than this on the way round is pulled level at once, not a pulse at a time.
_DIVE_DEG = -20.0
# The point's own height on the HUD's altimeter is the median of its last sights: one alone is
# hundreds of metres out while the late flight path has yet to show a turn of the nose.
_ALT_SIGHTS = 15
# A flat turn longer than this has the point inside its circle, about 900 m in radius, where
# the nose never comes to it: straight on again first.
_TURN_S = 18.0
# A pin this near the bottom or the top of the ring gives no side.
_SIDE_MIN = 0.17
_LOG_EVERY_S = 0.5

APPROACH, THROUGH, AWAY, TURN = "approach", "through", "away", "turn"


def marker_distance_m(size_px: float) -> float:
    """How far off a point is whose marker is `size_px` across at 1200 px of frame height."""
    lacks = max(0.0, _NEAR_PX - float(size_px))
    return _NEAR_M + _M_PER_PX * lacks + _M_PER_PX2 * lacks * lacks


def drop_deg(distance_m: float, up_deg: float, *, level_m: float, above_m: float,
             max_dive_deg: float, max_below_deg: float) -> float:
    """How many degrees below the point the nose goes, for the aircraft to be down to `above_m`
    over it `level_m` before it. `up_deg` is the point's direction from the horizon, negative
    below. 0 with the aircraft no higher than that over the point, and inside `level_m`."""
    height = -distance_m * math.sin(math.radians(up_deg)) - above_m
    left = distance_m * math.cos(math.radians(up_deg)) - level_m
    if height <= 0.0 or left <= 0.0:
        return 0.0
    wanted = -math.degrees(math.atan2(height, left))
    return max(0.0, up_deg - max(wanted, -max_dive_deg, up_deg - max_below_deg))


class Own(NamedTuple):
    """What the HUD says of our own flight; None for what has no fresh reading."""
    speed_mps: float = _SPEED_MPS
    path_deg: "float | None" = None
    alt_m: "float | None" = None
    alt_ts: "float | None" = None


def own_flight(snap) -> Own:
    """Our own flight from one telemetry snapshot, None when there is none."""
    if snap is None:
        return Own()
    speed = snap.speed.value if snap.speed_fresh() else None
    return Own(max(float(speed) / 3.6, _MIN_SPEED_MPS) if speed else _SPEED_MPS,
               snap.pitch_angle_deg(), snap.altitude_ahead(0.0), snap.altitude.ts)


def _height_text(height_m: "float | None") -> str:
    if height_m is None:
        return "height over it unknown"
    return f"{abs(height_m):.0f} m {'above' if height_m >= 0 else 'below'} it"


class PointRunTrial(RoundTrial):
    """This round's arm: `run` (with probability `share`) or `pass`, today's flying. Drawn at
    the round start (main loop); read on the pursuit's thread."""

    def __init__(self, share: float, rng=None) -> None:
        super().__init__(share, RUN_ARM, PASS_ARM, label="point_run.share", rng=rng)


@dataclass
class _Run:
    letter: str
    started: float
    seen: float                         # when its marker was last in view
    guided: float                       # when its marker or its pin last was
    size_px: float = 0.0                # the marker at that last sight, and what it said
    distance_m: float = 0.0
    side: int = 1                       # the side it was on, the side to turn to: 1 right
    speed_mps: float = _SPEED_MPS
    height_m: "float | None" = None     # ours over the point; None without a flight path
    pass_m: "float | None" = None       # and by that path, over it
    alts: deque = field(default_factory=lambda: deque(maxlen=_ALT_SIGHTS))
    drop_px: float = 0.0                # how far below it the nose goes
    phase: str = APPROACH
    passes: int = 0
    past_at: float = 0.0                # when the aircraft is over the point, by its last sight
    away_until: float = 0.0             # the straight leg after it
    level_from: float = 0.0             # when the first nose pulse may come
    turning: "float | None" = None      # since when it turns back


class PointRun:
    """The runs of one session. `scan` and `steer` are the pursuit's, once a steering cycle."""

    def __init__(self, share: float, *, start_within_m: float, level_m: float,
                 above_m: float, max_dive_deg: float, max_below_deg: float,
                 pass_within_m: float, climb_deg: float, over_m: float, away_m: float,
                 max_passes: int, max_s: float, lost_s: float, rest_s: float,
                 rng=None) -> None:
        self.trial = PointRunTrial(share, rng=rng)
        self.start_within_m = float(start_within_m)
        self.level_m = float(level_m)
        self.above_m = float(above_m)
        self.max_dive_deg = float(max_dive_deg)
        self.max_below_deg = float(max_below_deg)
        self.pass_within_m = float(pass_within_m)
        self.climb_deg = float(climb_deg)
        self.over_m = float(over_m)
        self.away_m = float(away_m)
        self.max_passes = int(max_passes)
        self.max_s = float(max_s)
        self.lost_s = float(lost_s)
        self.rest_s = float(rest_s)
        self._altitude = PathAltitude(_LEVEL_TOLERANCE_DEG, self.climb_deg, _LEVEL_DOWN_DEG,
                                      _LEVEL_GAP_S, floor_m=-math.inf)
        self.ends: "Counter[str]" = Counter()
        self._fresh = False             # a round has started since the last scan
        self._run: "_Run | None" = None
        self._bar: "dict[str, str]" = {}        # who holds each point
        self._rest: "dict[str, float]" = {}     # a point given up, and until when
        self._scanned = False           # this cycle's scan was the run's own
        self._scan_ts: "float | None" = None
        self._letter: "str | None" = None       # which point the scan's marker is
        self._hidden = False            # the run's own point is behind terrain
        self._centre, self._scale = (960.0, 600.0), 1.0
        # What this cycle flies beside the marker: the nose's move on the way round ("up" or
        # "down" one pulse, "hold", None off it), the aim below a marker, the pull at a pass.
        self.pitch: "str | None" = None
        self._drop_px = 0.0
        self._pull: "tuple[str, float] | None" = None
        self._log_ts = 0.0

    @classmethod
    def from_config(cls, air_superiority: dict) -> "PointRun":
        """From `pursuit_mode.air_superiority`, its `point_run` section. Off with the control
        points themselves off or in shadow: a run holds the resupply off and pulls the nose
        up."""
        points = air_superiority or {}
        cfg = points.get("point_run") or {}

        def get(key):
            return cfg.get(key, schema_default(_SECTION + key))
        flown_at = points.get("enabled", True) and points.get("actuate", True)
        return cls(float(get("share")) if flown_at else 0.0,
                   **{key: get(key) for key in _SETTINGS})

    # --- the round start (main loop) ----------------------------------------------------

    def new_round(self, note: "Callable[[str, float], None] | None") -> None:
        """A round has started: draw its arm, log it, and tag the round through
        `note(event, ts)` (None: no tag)."""
        arm = self.trial.new_round()
        self._fresh = True
        if arm is None:
            return
        logger.info("POINTRUN TRIAL: round %d — %s arm (ADR 263, share %.2f)",
                    self.trial.rounds, arm, self.trial.share)
        if note is not None:
            try:
                note("point_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "point_run_note", exc)

    # --- each steering cycle (the pursuit's thread) ---------------------------------------

    def scan(self, frame, region_pct, racks_empty: bool,
             note_hidden: "Callable[[list], None] | None" = None, now: "float | None" = None):
        """This cycle's marked objective, (kind, marker, pins), as the pursuit's own scan
        returns it: the run's point alone while a run is on, else the nearest open point.
        `note_hidden` is told of the points behind terrain while none is in view. None when
        the pursuit's own scan is to be used: the trial is off, a `pass` round, no A, B and C
        on the score bar, or every rack empty (the rearm comes first)."""
        self._scanned = False
        if not self.trial.enabled:
            return None
        now = time.monotonic() if now is None else now
        self._settle(now)
        bar = read_score_bar(frame) if self.trial.arm == RUN_ARM else None
        if bar is None:
            return None
        self._bar = bar
        if racks_empty:
            self._end("broken off, every rack empty", now)
            return None
        self._scanned = True
        height, width = frame.shape[:2]
        self._centre, self._scale = (width / 2.0, height / 2.0), height / 1200.0
        run = self._run
        owners = tuple(owner for owner in ("red", "white") if owner in bar.values())
        hidden: list = []
        markers = self._markers(frame, region_pct, owners, hidden)
        if run is not None:
            markers = {run.letter: markers[run.letter]} if run.letter in markers else {}
        self._hidden = (run is not None and not markers
                        and any(self._letter_of(frame, disc) in (None, run.letter)
                                for disc in hidden))
        if markers:
            self._letter = next((letter for letter in markers
                                 if self._rest.get(letter, 0.0) <= now), next(iter(markers)))
            return KIND, markers[self._letter], []
        if hidden and note_hidden is not None:
            note_hidden(hidden)
        pins = find_control_point_pins(frame, owners)
        if run is not None:
            return KIND, None, [pins[run.letter]] if run.letter in pins else []
        return KIND, None, sorted(pins.values(), key=lambda pin: pin.area, reverse=True)

    def _markers(self, frame, region_pct, owners, hidden: list
                 ) -> "dict[str | None, ControlPointMarker]":
        """The open points' markers in view by letter, the nearest first; None is one whose
        letter was not read. The ones behind terrain are added to `hidden`."""
        found: "dict[str | None, ControlPointMarker]" = {}
        for marker in sorted(find_control_point_markers(frame, region_pct, hidden, owners),
                             key=lambda disc: disc.width * disc.height, reverse=True):
            found.setdefault(self._letter_of(frame, marker), marker)
        return found

    def _letter_of(self, frame, marker) -> "str | None":
        """Which point a marker is, or None when it cannot be read or the score bar gives the
        point read to someone else."""
        letter = read_letter(frame, marker.x, marker.y, max(marker.width, marker.height))
        fits = letter is not None and self._bar[letter] == marker.owner
        return letter if fits else None

    def steer(self, marker, stale: bool, pins: list, telemetry: Callable, *, free: bool,
              now: "float | None" = None
              ) -> "tuple[ControlPointMarker | None, bool, list, bool]":
        """(marker, stale, pins, held): what the pursuit steers at this cycle.

        `marker`, `stale` and `pins` are the pursuit's: this scan's marker or one held in
        memory, and the pins. `telemetry()` is the HUD's snapshot or None. `free` is False
        while a recovery, an evade, a climb-out or a descent flies: no run starts then.
        `held`: the run has the steering over a target and the resupply, by the marker
        returned or, without one, by the pin returned and `pitch`."""
        self._drop_px, self._pull, self.pitch = 0.0, None, None
        if not self._scanned:
            return marker, stale, pins, False
        now = time.monotonic() if now is None else now
        fresh = marker is not None and not stale
        run = self._run
        if run is None:
            if not (fresh and free and self._may_start(marker, now)):
                return marker, stale, pins, False
            run = self._run = _Run(self._letter, now, now, now)
        elif self._over(run, telemetry, now):
            return (marker if fresh else None), False, pins, False
        if fresh:
            self._sight(run, marker, own_flight(telemetry()), now)
            result = marker, False, pins, True
        else:
            result = self._without_marker(run, marker, pins, telemetry, now)
        self._log(run, pins, now)
        return result

    def aim_y(self, y: float) -> float:
        """Where the nose goes for a marker at `y`, px: below it on the way down to a point."""
        return y + self._drop_px

    def take_pull(self) -> "tuple[str, float] | None":
        """The pull that starts this cycle, once: (why, seconds of nose-up), or None."""
        pull, self._pull = self._pull, None
        return pull

    # --- one run --------------------------------------------------------------------------

    def _may_start(self, marker, now: float) -> bool:
        return (self._letter is not None and self._rest.get(self._letter, 0.0) <= now
                and marker_distance_m(self._size_px(marker)) <= self.start_within_m)

    def _size_px(self, marker) -> float:
        return max(marker.width, marker.height) / self._scale

    def _over(self, run: _Run, telemetry: Callable, now: float) -> bool:
        """End the run when it is over; True when it is."""
        if self._bar[run.letter] == "blue":
            if abs(now - run.past_at) > CAPTURE_S:
                self._end("taken by a teammate", now)
            else:
                if run.phase in (APPROACH, THROUGH):        # before the pull
                    run.passes += 1
                    self._pull_up(run, "captured", own_flight(telemetry()), self.climb_deg, now)
                self._end("captured", now)
        elif run.passes >= self.max_passes and now - run.past_at > CAPTURE_S:
            self._end("given up, not captured", now, rest=True)
        elif now - run.started > self.max_s:
            self._end("given up, out of time", now, rest=True)
        elif now - run.guided > self.lost_s:
            self._end("lost from sight", now)
        return self._run is None

    def _sight(self, run: _Run, marker, own: Own, now: float) -> None:
        """The run's marker is in view: how far, how high over it, how far below it to aim."""
        started = run.size_px == 0.0
        run.phase, run.turning = APPROACH, None
        run.seen = run.guided = now
        run.size_px = self._size_px(marker)
        run.distance_m = marker_distance_m(run.size_px)
        run.side = 1 if marker.x >= self._centre[0] else -1
        run.speed_mps = own.speed_mps
        run.past_at = now + max(0.0, run.distance_m - LAST_SIGHT_M) / run.speed_mps
        run.height_m, run.pass_m, run.drop_px = None, None, 0.0
        if own.path_deg is not None:
            focal = FOCAL_PX * self._scale
            up = own.path_deg + math.degrees(math.atan((self._centre[1] - marker.y) / focal))
            run.height_m = -run.distance_m * math.sin(math.radians(up))
            run.pass_m = run.height_m + run.distance_m * math.sin(math.radians(own.path_deg))
            if own.alt_m is not None:
                run.alts.append(own.alt_m - run.height_m)
            below = drop_deg(run.distance_m, up, level_m=self.level_m, above_m=self.above_m,
                             max_dive_deg=self.max_dive_deg, max_below_deg=self.max_below_deg)
            aim = self._centre[1] - focal * math.tan(math.radians(up - below - own.path_deg))
            run.drop_px = max(0.0, aim - marker.y)
        self._drop_px = run.drop_px
        if started:
            logger.info("POINTRUN: run at %s (%s) starts, its marker %.0f px across: about "
                        "%.1f km out, %s (ADR 263)", run.letter,
                        "neutral" if self._bar[run.letter] == "white" else "the enemy's",
                        run.size_px, run.distance_m / 1000.0, _height_text(run.height_m))

    def _without_marker(self, run: _Run, marker, pins: list, telemetry: Callable, now: float):
        """What `steer` returns while the run's marker is not in view."""
        if self._hidden and run.phase != AWAY:      # there it is behind the aircraft
            run.phase, run.turning = TURN, None     # no pass; its marker starts a new approach
            return None, False, pins, False
        if pins:
            run.guided = now
        if run.phase == APPROACH:
            self._drop_px = run.drop_px     # for the marker in the pursuit's memory
            if now - run.seen < FLICKER_S:
                return marker, marker is not None, pins, marker is not None
            if run.distance_m <= self.pass_within_m:
                run.phase = THROUGH
            elif marker is not None:
                return self._straight_on(pins)
            else:
                run.phase = TURN
        if run.phase == THROUGH:
            run.guided = now
            if now < run.past_at - PULL_M / run.speed_mps:
                return self._straight_on(pins)
            self._passed(run, own_flight(telemetry()), now)
        return self._way_round(run, pins, own_flight(telemetry()), now)

    def _straight_on(self, pins: list):
        """What `steer` returns to keep the flight path: a marker dead ahead. The one in the
        pursuit's memory is where the point was before the nose moved, and steering at it
        turned a missed scan into a dive."""
        self._drop_px = 0.0
        x, y = self._centre
        return ControlPointMarker(x, y, 0, 0, 0, 0.0), True, pins, True

    def _passed(self, run: _Run, own: Own, now: float) -> None:
        run.passes += 1
        run.phase = AWAY
        run.away_until = run.past_at + self.away_m / run.speed_mps
        self._altitude.reset()
        high = run.pass_m is not None and run.pass_m > self.over_m
        if not high:
            self._pull_up(run, "passed", own, self.climb_deg, now)
        logger.info("POINTRUN: %s passed (%d of %d), its marker last %.0f px across, %s: %s",
                    run.letter, run.passes, self.max_passes, run.size_px,
                    _height_text(run.pass_m), "coming down" if high else "climbing away")

    def _pull_up(self, run: _Run, how: str, own: Own, to_deg: float, now: float) -> None:
        """Start a pull to a flight path of `to_deg`, for the seconds the nose needs."""
        path = _APPROACH_PATH_DEG if own.path_deg is None else own.path_deg
        seconds = min(_MAX_PULL_S, (to_deg - path) / _PITCH_DPS)
        if seconds > 0.0:
            self._pull = f"control point {run.letter} {how}", seconds
            run.level_from = now + seconds + _PULL_SHOWS_S

    def _way_round(self, run: _Run, pins: list, own: Own, now: float):
        """What `steer` returns on the way back to a point: straight away from it, then a
        flat turn to its side, at `over_m` over it."""
        if run.phase == AWAY and now >= run.away_until:
            run.phase, run.turning = TURN, None
        if run.phase == TURN:
            if now - run.guided >= PIN_HOLD_S:
                return None, False, pins, False
            if run.turning is None:
                run.turning = now
                across = math.cos(math.radians(pins[0].angle_deg)) if pins else 0.0
                if abs(across) >= _SIDE_MIN:
                    run.side = 1 if across > 0 else -1
            elif now - run.turning > _TURN_S:
                run.phase, run.away_until = AWAY, now + self.away_m / run.speed_mps
        self.pitch = "hold"
        if now < run.level_from:
            pass                            # the last pull does not show yet
        elif own.path_deg is not None and own.path_deg < _DIVE_DEG:
            self._pull_up(run, "coming round in a dive", own, 0.0, now)
        elif run.alts:
            self.pitch = self._altitude.update(
                now, own.alt_m, own.path_deg, own.alt_ts, median(run.alts) + self.over_m,
                _LEVEL_AHEAD_M, True)[0] or "hold"
        return None, False, [self._side_pin(run.side)] if run.phase == TURN else [], True

    def _side_pin(self, side: int) -> RingIcon:
        """A pin on the horizon on the side the aircraft turns to: the bank is its whole law."""
        x, y = self._centre
        return RingIcon(x + side * INDICATOR_RADIUS_PX * self._scale, y, 0, 0, 0,
                        0.0 if side > 0 else 180.0, 0)

    def _end(self, how: str, now: float, rest: bool = False) -> None:
        """The run, if one is on, is over. `rest`: its point starts no other for `rest_s`."""
        run, self._run = self._run, None
        if run is None:
            return
        self.ends[how.split(",")[0]] += 1
        if rest:
            self._rest[run.letter] = now + self.rest_s
        logger.info("POINTRUN: run at %s %s after %.1fs and %d pass%s (ADR 263)", run.letter, how,
                    now - run.started, run.passes, "" if run.passes == 1 else "es")

    def _settle(self, now: float) -> None:
        """A new round forgets the last one's points; a gap in the scans ends the run."""
        last, self._scan_ts = self._scan_ts, now
        if self._fresh:
            self._fresh = False
            self._rest = {}
            self._end("broken off, the round is over", now)
        elif last is not None and now - last > GAP_S:
            self._end("broken off, the pursuit ended", now)

    # --- what is logged -------------------------------------------------------------------

    def _log(self, run: _Run, pins: list, now: float) -> None:
        if now - self._log_ts < _LOG_EVERY_S:
            return
        self._log_ts = now
        logger.debug("POINTRUN: at=%s phase=%s t=%.1f px=%.0f dist=%.0f over=%s drop=%.0f "
                     "pin=%s side=%+d pitch=%s hidden=%s pass=%d", run.letter, run.phase,
                     now - run.started, run.size_px, run.distance_m,
                     "n/a" if run.height_m is None else f"{run.height_m:.0f}", self._drop_px,
                     f"{pins[0].angle_deg:+.0f}" if pins else "-", run.side, self.pitch or "-",
                     self._hidden, run.passes)

    def summary_lines(self) -> "list[str]":
        """The shutdown line: how the runs ended."""
        if not self.trial.rounds:
            return []
        ends = ", ".join(f"{how} {n}" for how, n in self.ends.most_common()) or "none"
        return [f"POINTRUN: rounds drawn {self.trial.rounds}; runs: {ends}"]
