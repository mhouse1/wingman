"""ADR 240 (Design 022 low flight, step 1; Design 020 Phase 2): the aircraft's state on every
picture, in shadow.

The terrain service fixes the position once a tick (1.5 s), and its queries carry the last fix
forward in a straight line, at the fixes' velocity scaled to the HUD's speed
(`terrain_service.observe`). At 967 KPH a tick is about 400 m flown, and in a turn the straight
line leaves the track. Offline, from log times and the tick's own telemetry, that carry missed the next
fix by a median of 95 m at 1.5 s and 202 m at 3 s. Live, timed by each fix's picture and flown at
ADR 230's fresher HUD speed, it missed by 65 to 84 m at 1.5 s, but by 184 m in turns of 15 deg/s and
more (2026-12-13, 18:12 to 18:53). The fixes themselves agree to about 18 m (median) on straight
flight.

This module brings the state up to each picture wingman grabs (about five a second in battle):

- **Position**: the last fix, carried at the straight carry's speed (the HUD's horizontal speed from
  ADR 230's fit, while it lies within HUD_RATIO of the last two fixes'), along the last two fixes'
  track turned by as much as the compass has turned since the middle of those fixes. The compass is
  read only with the padlock camera known off (with it on, the compass reads the camera).
  The first live hour (2026-12-13, 18:12 to 18:53) carried at the last three fixes' speed along the
  compass itself. That lost to the straight carry in level flight (66 m against 59 m at 1.5 s) and
  overshot inside turns, because in a turn the nose leads the track flown. It is still scored, as
  `nose`.
- **Altitude, vertical rate and flight path**: ADR 230's glyph reads and robust fit.
- **Turn rate**: the median of the pairwise slopes of the compass headings over `turn_window_s`.

Shadow: nothing steers on it. Each fix is scored against the state carried from the fix before
it (about 1.5 s) and the one before that (about 3 s), and against the straight carry the terrain
service flies today, on the same fixes. The ``STATE:`` lines carry both, so the Phase 2 pass mark is
read from the live log. The bank from the picture is not read here: ADR 240 measures it on recorded
frames first.
"""

from __future__ import annotations

import collections
import logging
import math
import statistics
import threading
import time
from dataclasses import dataclass

import numpy as np

from .config_schema import schema_default
from .crop_region import get_crop
from .keybindings import ROLL_LEFT_KEY, ROLL_RIGHT_KEY
from .suppressed import log_suppressed

logger = logging.getLogger(__name__)

# terrain_service.observe's bounds on a ground speed, m/s. Two fixes further apart than the
# upper bound allows are a jump (a false match or a respawn), not flight.
MIN_SPEED_MPS = 30.0
MAX_SPEED_MPS = 700.0
# The straight carry takes the HUD's speed within this factor of the fixes' (ADR 174 rev 3).
HUD_RATIO = (0.25, 2.0)
# Headings are kept this long: the older anchor's carry integrates those since it.
KEEP_HEADINGS_S = 8.0
# The turn rate needs this many headings over this span; pairs closer than MIN_PAIR_DT_S are
# left out of the slopes, as in ADR 230's fit.
MIN_TURN_READS = 3
MIN_TURN_SPAN_S = 0.4
MIN_PAIR_DT_S = 0.04
# A heading this far round from the one before, faster than MAX_TURN_DEG_S, is a misread, until
# RESEED_AFTER in a row. Flown terrain turns came round at 1 to 43 deg/s (Design 020).
MAX_TURN_DEG_S = 120.0
RESEED_AFTER = 3
# The turn rate is judged against a held roll key once the key has been down for the fit's
# window and this long besides (the bank comes before the turn), and only from this rate.
ROLL_SETTLE_S = 0.5
MIN_JUDGED_TURN_DEG_S = 2.0
# The altitude miss compares against a reading within this of the fix.
ALT_READ_MATCH_S = 0.5


def _d(key: str):
    return schema_default(f"flight_state.{key}")


def _wrap(deg: float) -> float:
    return (deg + 180.0) % 360.0 - 180.0


def _quantile(values, q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


@dataclass(frozen=True)
class FlightState:
    """The aircraft's state brought up to `t` (monotonic seconds)."""

    t: float
    x: float                     # arena metres, +x east
    z: float                     # arena metres, +z north
    fix_age_s: float
    ground_speed_mps: float
    speed_source: str            # "hud" or "fixes"
    heading_deg: float           # the direction carried at t
    heading_source: str          # "turned" (the track, turned by the compass), "track" or "compass"
    turn_deg_s: "float | None"   # from the compass; positive is to the right
    altitude_m: "float | None"   # mesh y, carried to t at vz
    vz_mps: "float | None"
    path_deg: "float | None"

    def log_text(self) -> str:
        def num(v, fmt):
            return "n/a" if v is None else format(v, fmt)
        return (f"pos={self.x:.0f},{self.z:.0f} fix_age={self.fix_age_s:.2f}s "
                f"gs={self.ground_speed_mps:.0f}({self.speed_source}) "
                f"hdg={self.heading_deg:.0f}({self.heading_source}) turn={num(self.turn_deg_s, '+.1f')} "
                f"alt={num(self.altitude_m, '.0f')} vz={num(self.vz_mps, '+.0f')} "
                f"path={num(self.path_deg, '+.1f')}")


@dataclass(frozen=True)
class FixMiss:
    """How far a carried state missed a fix: `back` 1 is the fix before (about 1.5 s), 2 the one
    before that (about 3 s)."""

    back: int
    horizon_s: float
    carry_m: "float | None"      # this module's carry: the track, turned as the compass turns
    straight_m: "float | None"   # the terrain service's straight carry from the same fix
    nose_m: "float | None" = None   # the first version's: the fixes' speed along the compass
    chord_m: "float | None" = None  # the fixes' speed along the turned track: speed apart from aim


@dataclass(frozen=True)
class FixResult:
    misses: "tuple[FixMiss, ...]"
    alt_miss_m: "float | None"   # the altitude carried from the fix before, against a reading
    jump: bool                   # too far from the fix before to be flight: not scored

    def log_text(self) -> str:
        if self.jump:
            return "jump"
        parts = []
        for m in self.misses:
            def num(v):
                return "n/a" if v is None else f"{v:.0f}"
            parts.append(f"{m.horizon_s:.1f}s carry={num(m.carry_m)} straight={num(m.straight_m)} "
                         f"nose={num(m.nose_m)} chord={num(m.chord_m)}")
        if self.alt_miss_m is not None:
            parts.append(f"alt={self.alt_miss_m:.0f}")
        return " ".join(parts) if parts else "-"


@dataclass(frozen=True)
class _Anchor:
    t: float
    x: float
    z: float
    speed: "float | None"                # the straight carry's: the HUD's, within HUD_RATIO
    speed_source: str
    track_deg: "float | None"            # the last two fixes' track
    ref_heading: "float | None"          # the compass at the middle of those two fixes
    straight: "tuple[float, float] | None"   # the terrain service's carry velocity, m/s
    nose_speed: "float | None"           # the first version's: the last speed_fixes fixes' chord
    altitude: "float | None"             # at t
    vz: "float | None"


class FlightStateEstimator:
    """The state at any moment from fixes, compass headings and HUD readings. It does no I/O and
    starts no threads: the caller serialises the calls and passes times in one clock."""

    def __init__(self, *, vertical, turn_window_s: float = 1.0, max_heading_age_s: float = 1.0,
                 speed_fixes: int = 3, max_fix_gap_s: float = 3.0, max_carry_s: float = 4.0):
        self._vertical = vertical            # fast_pullout.FastPulloutCheck
        self._turn_window_s = float(turn_window_s)
        self._max_heading_age_s = float(max_heading_age_s)
        self._speed_fixes = max(2, int(speed_fixes))
        self._max_fix_gap_s = float(max_fix_gap_s)
        self._max_carry_s = float(max_carry_s)
        self._headings: "collections.deque[tuple[float, float]]" = collections.deque()
        self._heading_rejects = 0
        self._fixes: "collections.deque[tuple[float, float, float]]" = collections.deque()
        self._anchors: "collections.deque[_Anchor]" = collections.deque(maxlen=2)
        self._last_read: "tuple[float, float] | None" = None
        self.jumps = 0

    @property
    def turn_window_s(self) -> float:
        return self._turn_window_s

    def reset(self) -> None:
        """Start over: a respawn or the end of a battle."""
        self.reset_position()
        self._headings.clear()
        self._heading_rejects = 0
        self._vertical.reset()
        self._last_read = None

    def reset_position(self) -> None:
        """Forget the fixes (a new map): the headings and readings stay."""
        self._fixes.clear()
        self._anchors.clear()

    # --- inputs ---------------------------------------------------------------------------

    def add_heading(self, t: float, heading_deg: float) -> bool:
        """A compass heading read from the picture grabbed at `t`; False when refused."""
        if self._headings:
            t_last, h_last = self._headings[-1]
            if t <= t_last:
                return False
            if abs(_wrap(heading_deg - h_last)) > MAX_TURN_DEG_S * (t - t_last):
                self._heading_rejects += 1
                if self._heading_rejects < RESEED_AFTER:
                    return False
                self._headings.clear()
        self._heading_rejects = 0
        self._headings.append((float(t), float(heading_deg) % 360.0))
        while self._headings and self._headings[0][0] < t - KEEP_HEADINGS_S:
            self._headings.popleft()
        return True

    def add_hud(self, t: float, speed_kph, altitude_m) -> bool:
        """A glyph reading of the HUD from the picture grabbed at `t`; False when refused."""
        ok = self._vertical.add(t, speed_kph, altitude_m)
        if ok:
            self._last_read = (float(t), float(altitude_m))
        return ok

    def add_fix(self, t: float, x: float, z: float) -> FixResult:
        """A minimap fix from the picture grabbed at `t`. Scores the states carried to it, then
        makes it the anchor that later states are carried from."""
        prev = self._fixes[-1] if self._fixes else None
        if prev is not None and not 0.0 < t - prev[0] <= self._max_fix_gap_s:
            self._fixes.clear()
            prev = None
        if prev is not None and math.hypot(x - prev[1], z - prev[2]) / (t - prev[0]) > MAX_SPEED_MPS:
            self.jumps += 1
            self.reset_position()
            self._fixes.append((float(t), float(x), float(z)))
            self._anchors.append(self._anchor(t, x, z))
            return FixResult((), None, True)
        misses = []
        anchors = list(self._anchors)
        for back, anchor in zip(range(len(anchors), 0, -1), anchors, strict=True):
            age = t - anchor.t
            if not 0.0 < age <= self._max_carry_s:
                continue
            def miss(carried):
                return None if carried is None else math.hypot(carried[0] - x, carried[1] - z)
            carry_m = miss(self._carry(anchor, t))
            nose_m = miss(self._carry(anchor, t, chord_speed=True, compass=True))
            chord_m = miss(self._carry(anchor, t, chord_speed=True))
            straight_m = None
            if anchor.straight is not None:
                vx, vz = anchor.straight
                straight_m = math.hypot(anchor.x + vx * age - x, anchor.z + vz * age - z)
            misses.append(FixMiss(back, age, carry_m, straight_m, nose_m, chord_m))
        misses.sort(key=lambda m: m.back)
        alt_miss = None
        if anchors and self._last_read is not None:
            last = anchors[-1]
            t_r, a_r = self._last_read
            if (last.altitude is not None and last.vz is not None and t_r > last.t
                    and abs(t_r - t) <= ALT_READ_MATCH_S):
                alt_miss = abs(last.altitude + last.vz * (t_r - last.t) - a_r)
        self._fixes.append((float(t), float(x), float(z)))
        while len(self._fixes) > self._speed_fixes:
            self._fixes.popleft()
        self._anchors.append(self._anchor(t, x, z))
        return FixResult(tuple(misses), alt_miss, False)

    def _anchor(self, t: float, x: float, z: float) -> _Anchor:
        speed, source, track, ref, straight, nose_speed = None, "none", None, None, None, None
        est = self.vertical(t)
        hud = None
        if est is not None:
            hud = est.speed_kph / 3.6 * math.cos(math.radians(est.path_deg))
            if not MIN_SPEED_MPS <= hud <= MAX_SPEED_MPS:
                hud = None
        if len(self._fixes) >= 2:
            t0, x0, z0 = self._fixes[0]
            tp, xp, zp = self._fixes[-2]
            t1, x1, z1 = self._fixes[-1]
            chord = math.hypot(x1 - x0, z1 - z0) / (t1 - t0)
            if MIN_SPEED_MPS <= chord <= MAX_SPEED_MPS:
                nose_speed = chord
            vx, vz = (x1 - xp) / (t1 - tp), (z1 - zp) / (t1 - tp)
            pair = math.hypot(vx, vz)
            if pair > 0:
                track = math.degrees(math.atan2(vx, vz)) % 360.0
                # The chord's direction is the track at the middle of the two fixes.
                ref = self._heading_at((tp + t1) / 2.0)
            if MIN_SPEED_MPS <= pair <= MAX_SPEED_MPS:
                speed, source = pair, "fixes"
                if hud is not None and HUD_RATIO[0] <= hud / pair <= HUD_RATIO[1]:
                    vx, vz = vx * hud / pair, vz * hud / pair
                    speed, source = hud, "hud"
                straight = (vx, vz)
        if speed is None and hud is not None:
            speed, source = hud, "hud"
        if nose_speed is None:
            nose_speed = speed
        altitude = vz_mps = None
        if est is not None:
            altitude, vz_mps = est.altitude_m + est.vz_mps * est.age_s, est.vz_mps
        return _Anchor(float(t), float(x), float(z), speed, source, track, ref, straight, nose_speed,
                       altitude, vz_mps)

    def _heading_at(self, t: float) -> "float | None":
        """The compass at `t`: between the readings either side of it when both lie within
        max_heading_age_s of it, else the one that does; None when neither does."""
        before = after = None
        for ts, hs in self._headings:
            if ts <= t:
                before = (ts, hs)
            else:
                after = (ts, hs)
                break
        near = [p for p in (before, after) if p is not None and abs(p[0] - t) <= self._max_heading_age_s]
        if len(near) == 2 and after[0] > before[0]:
            share = (t - before[0]) / (after[0] - before[0])
            return (before[1] + share * _wrap(after[1] - before[1])) % 360.0
        return min(near, key=lambda p: abs(p[0] - t))[1] if near else None

    # --- the state ------------------------------------------------------------------------

    def vertical(self, now: float):
        """ADR 230's fit at `now`, or None (too few readings, or a path steep enough to be a
        misread)."""
        est = self._vertical.estimate(now)
        return None if est is None or est.clamped else est

    def turn_rate(self, now: float) -> "float | None":
        """Degrees a second, positive to the right, from the headings of the last turn_window_s;
        None without enough of them."""
        recent = [(t, h) for t, h in self._headings if now - self._turn_window_s <= t <= now]
        if len(recent) < MIN_TURN_READS or recent[-1][0] - recent[0][0] < MIN_TURN_SPAN_S:
            return None
        unwrapped = [recent[0][1]]
        for (_t0, h0), (_t1, h1) in zip(recent, recent[1:], strict=False):
            unwrapped.append(unwrapped[-1] + _wrap(h1 - h0))
        slopes = [(unwrapped[j] - unwrapped[i]) / (recent[j][0] - recent[i][0])
                  for i in range(len(recent)) for j in range(i + 1, len(recent))
                  if recent[j][0] - recent[i][0] >= MIN_PAIR_DT_S]
        return statistics.median(slopes) if slopes else None

    def _carry(self, anchor: _Anchor, now: float, *, chord_speed: bool = False,
               compass: bool = False) -> "tuple[float, float, float, str] | None":
        """(x, z, direction, its source) carried from `anchor` to `now`, step by step through the
        compass headings read since, or None without a speed or a direction.

        The carry flies at the anchor's speed along the last two fixes' track, turned by as much as
        the compass has turned since the middle of those two fixes. A heading turns it for
        max_heading_age_s after its picture, and the last turn holds after that. The compass is the
        nose, and in a turn the nose leads the track flown (2026-12-13, live: by a median of 16 deg
        at 8 deg/s and more), so the compass gives the turn, not the direction.

        The variants scored beside it: `chord_speed` flies at the last speed_fixes fixes' chord
        instead; `compass` flies along the compass itself, and on the track once a heading is
        stale. Both together are the first version (`nose`)."""
        nose = compass
        speed = anchor.nose_speed if chord_speed else anchor.speed
        if speed is None:
            return None
        track, ref = anchor.track_deg, anchor.ref_heading

        def aim(h):
            """Where a compass heading points this carry."""
            if nose or track is None:
                return h
            return track if ref is None else (track + _wrap(h - ref)) % 360.0

        x, z, t = anchor.x, anchor.z, anchor.t
        heading = heading_t = None
        for ts, hs in self._headings:
            if ts > anchor.t:
                break
            heading, heading_t = hs, ts

        def fly(x, z, t0, t1, heading, heading_t):
            """Advance from t0 to t1: on `heading` while it is fresh, then as the carry says."""
            if t1 <= t0:
                return x, z
            if heading is None:
                legs = ((t0, t1, track),)
            else:
                fresh_until = max(t0, min(t1, heading_t + self._max_heading_age_s))
                legs = ((t0, fresh_until, aim(heading)),
                        (fresh_until, t1, track if nose and track is not None else aim(heading)))
            for a, b, direction in legs:
                if b <= a:
                    continue
                if direction is None:
                    return None
                step = speed * (b - a)
                x += step * math.sin(math.radians(direction))
                z += step * math.cos(math.radians(direction))
            return x, z

        for ts, hs in self._headings:
            if ts <= anchor.t:
                continue
            if ts > now:
                break
            moved = fly(x, z, t, ts, heading, heading_t)
            if moved is None:
                return None
            (x, z), t, heading, heading_t = moved, ts, hs, ts
        moved = fly(x, z, t, now, heading, heading_t)
        if moved is None:
            return None
        x, z = moved
        fresh = heading is not None and now - heading_t <= self._max_heading_age_s
        if heading is not None and (fresh or not nose):
            if nose or track is None:
                return x, z, heading, "compass"
            return x, z, aim(heading), "turned" if ref is not None else "track"
        if track is not None:
            return x, z, track, "track"
        return None

    def state(self, now: float) -> "FlightState | None":
        """The state brought up to `now`; None without a fix within max_carry_s or a speed."""
        if not self._anchors:
            return None
        anchor = self._anchors[-1]
        age = now - anchor.t
        if not 0.0 <= age <= self._max_carry_s:
            return None
        carried = self._carry(anchor, now)
        if carried is None:
            return None
        x, z, heading, source = carried
        est = self.vertical(now)
        altitude = vz = path = None
        if est is not None:
            altitude, vz, path = est.altitude_m + est.vz_mps * est.age_s, est.vz_mps, est.path_deg
        return FlightState(float(now), x, z, age, anchor.speed, anchor.speed_source, heading,
                           source, self.turn_rate(now), altitude, vz, path)


_COUNTS = ("pictures", "repeats", "dropped", "compass", "padlock", "altitude", "fixes",
           "untimed", "jumps", "skipped")


class FlightStateMonitor:
    """Runs a `FlightStateEstimator` on each new picture, on its own thread (ADR 240).

    `offer(frame, grabbed_at, repeat)` is the capture's frame observer: it copies the minimap and
    HUD crops and returns at once, the newest picture replacing one not yet taken. It also notes
    the main loop's own grab (`repeat` None), which is the tick's frame, so that `add_fix` can time
    a fix by the picture it was read from. `add_fix` (through `relay_fixes`) and `current` run on
    the main loop.
    """

    def __init__(self, minimap_coords, hud_coords, *, estimator: FlightStateEstimator, compass,
                 reader=None, active_fn=None, padlock_fn=None, keys_fn=None,
                 clock=time.monotonic, log_every_s: float = 600.0, lock_timeout_s: float = 0.2):
        if reader is None:
            from .hud_digits import HudDigitReader
            reader = HudDigitReader()
        self._reader = reader
        self._compass = compass
        self._minimap = tuple(minimap_coords[:4])
        self._hud = tuple(hud_coords[:4])
        self._est = estimator
        self._active_fn = active_fn
        self._padlock_fn = padlock_fn
        self._keys_fn = keys_fn
        self._clock = clock
        self._log_every_s = float(log_every_s)
        self._lock_timeout_s = float(lock_timeout_s)
        self._est_lock = threading.Lock()     # the estimator: this thread and the main loop
        self._lock = threading.Lock()         # the pending picture and the counts
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: "threading.Thread | None" = None
        self._pending = None                  # (minimap, hud, grabbed_at), newest wins
        self._main: "tuple[object, float] | None" = None   # the main loop's last grab
        self._map: "str | None" = None
        self._roll: "tuple[str, float] | None" = None      # the roll key held, since when
        self._counts = dict.fromkeys(_COUNTS, 0)
        self._misses: "dict[str, list[float]]" = collections.defaultdict(list)
        self._roll_judged = {"agree": 0, "against": 0, "small": 0}
        self._ms: "list[float]" = []
        self._active_s = 0.0
        self._last_active: "float | None" = None
        self._since = clock()

    @property
    def ready(self) -> bool:
        return bool(self._reader.ready)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="flight-state", daemon=True)
        self._thread.start()
        logger.info("FLIGHTSTATE: on — position, altitude and turn rate on every new picture "
                    "[SHADOW - not actuating] (ADR 240)")

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the thread and log the last window's summary."""
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None
            self._summary(self._clock())

    def offer(self, frame, grabbed_at: float, repeat=None) -> None:
        """One grabbed picture. Cheap: it runs on the grabbing thread."""
        if self._thread is None or frame is None or getattr(frame, "ndim", 0) != 3:
            return
        if repeat is None:
            self._main = (frame, float(grabbed_at))
        if repeat:
            with self._lock:
                self._counts["repeats"] += 1
            return
        item = (np.array(get_crop(frame, *self._minimap)), np.array(get_crop(frame, *self._hud)),
                float(grabbed_at))
        with self._lock:
            if self._pending is not None:
                self._counts["dropped"] += 1
            self._pending = item
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            if not self._wake.wait(timeout=0.5):
                continue
            self._wake.clear()
            with self._lock:
                item, self._pending = self._pending, None
            if item is None:
                continue
            try:
                self.process(*item)
            except Exception as exc:  # noqa: BLE001 - shadow: never ends the thread
                log_suppressed(logger, "flight_state_process", exc)

    def process(self, minimap, hud, grabbed_at: float) -> None:
        """One picture's crops, grabbed at `grabbed_at` (monotonic seconds)."""
        now = self._clock()
        if self._active_fn is not None and not self._active_fn():
            self._leave(now)
            return
        if self._last_active is not None:
            self._active_s += min(now - self._last_active, 2.0)
        self._last_active = now
        t0 = time.perf_counter()
        padlock = self._padlock_fn() if self._padlock_fn is not None else False
        heading = self._compass.heading(minimap) if padlock is False else None
        speed, altitude = self._reader.read(hud)
        with self._est_lock:
            if heading is not None:
                self._est.add_heading(grabbed_at, heading)
            if altitude is not None:
                self._est.add_hud(grabbed_at, speed, altitude)
            turn = self._est.turn_rate(grabbed_at)
        self._ms.append(1000.0 * (time.perf_counter() - t0))
        self._judge_roll(grabbed_at, turn)
        with self._lock:
            self._counts["pictures"] += 1
            self._counts["compass"] += heading is not None
            self._counts["padlock"] += padlock is not False
            self._counts["altitude"] += altitude is not None
        if now - self._since >= self._log_every_s:
            self._summary(now)

    def _judge_roll(self, t: float, turn: "float | None") -> None:
        """Phase 2's check on the turn rate: with one roll key held long enough, the heading
        should turn that way."""
        if self._keys_fn is None:
            return
        try:
            held = set(self._keys_fn())
        except Exception as exc:  # noqa: BLE001 - no keys, no judgement
            log_suppressed(logger, "flight_state_keys", exc)
            return
        rolls = [k for k in (ROLL_LEFT_KEY, ROLL_RIGHT_KEY) if k in held]
        if len(rolls) != 1:
            self._roll = None
            return
        key = rolls[0]
        if self._roll is None or self._roll[0] != key:
            self._roll = (key, t)
            return
        if turn is None or t - self._roll[1] < self._est.turn_window_s + ROLL_SETTLE_S:
            return
        if abs(turn) < MIN_JUDGED_TURN_DEG_S:
            verdict = "small"
        else:
            verdict = "agree" if (turn < 0) == (key == ROLL_LEFT_KEY) else "against"
        with self._lock:
            self._roll_judged[verdict] += 1

    def _leave(self, now: float) -> None:
        """Out of battle or respawning: the state so far ends here."""
        with self._est_lock:
            self._est.reset()
        self._roll = None
        self._last_active = None
        if now - self._since >= self._log_every_s:
            self._summary(now)

    # --- the main loop ----------------------------------------------------------------------

    def add_fix(self, picture, x: float, z: float, map_name: "str | None") -> "FixResult | None":
        """A fix read from `picture` (the tick's frame or a crop of it, which `get_crop` gives as
        a view), scored and logged. None when the estimator was busy for lock_timeout_s."""
        main = self._main
        if (main is not None and isinstance(picture, np.ndarray)
                and (picture is main[0] or np.may_share_memory(picture, main[0]))):
            t = main[1]
        else:
            t = self._clock()
            with self._lock:
                self._counts["untimed"] += 1
        if not self._est_lock.acquire(timeout=self._lock_timeout_s):
            with self._lock:
                self._counts["skipped"] += 1
            logger.warning("FLIGHTSTATE: estimator busy for %.1fs - fix not taken (ADR 240)",
                           self._lock_timeout_s)
            return None
        try:
            if map_name != self._map:
                self._est.reset_position()
                self._map = map_name
            result = self._est.add_fix(t, x, z)
            state = self._est.state(t)
        finally:
            self._est_lock.release()
        with self._lock:
            self._counts["fixes"] += 1
            self._counts["jumps"] += result.jump
            for m in result.misses:
                if m.carry_m is not None and m.straight_m is not None:
                    self._misses[f"carry{m.back}"].append(m.carry_m)
                    self._misses[f"straight{m.back}"].append(m.straight_m)
                    self._misses[f"horizon{m.back}"].append(m.horizon_s)
                    for name, value in (("nose", m.nose_m), ("chord", m.chord_m)):
                        if value is not None:
                            self._misses[f"{name}{m.back}"].append(value)
            if result.alt_miss_m is not None:
                self._misses["alt"].append(result.alt_miss_m)
        logger.debug("STATE: %s miss %s", state.log_text() if state is not None else "none",
                     result.log_text())
        return result

    @property
    def map_name(self) -> "str | None":
        """The map the fixes are on, as `terrain_service.maps` names it."""
        return self._map

    def current(self, now: "float | None" = None) -> "FlightState | None":
        """The state brought up to `now` (the clock's now when None); None when unknown or the
        estimator is busy."""
        if not self._est_lock.acquire(timeout=self._lock_timeout_s):
            return None
        try:
            return self._est.state(self._clock() if now is None else now)
        finally:
            self._est_lock.release()

    # --- the summary ------------------------------------------------------------------------

    def counts(self) -> "dict[str, int]":
        with self._lock:
            return dict(self._counts)

    def _summary(self, now: float) -> None:
        with self._lock:
            c, self._counts = self._counts, dict.fromkeys(_COUNTS, 0)
            misses, self._misses = self._misses, collections.defaultdict(list)
            rolls, self._roll_judged = self._roll_judged, {"agree": 0, "against": 0, "small": 0}
        ms, self._ms = sorted(self._ms), []
        active_s, self._active_s = self._active_s, 0.0
        span, self._since = now - self._since, now
        if not (c["pictures"] or c["fixes"] or c["repeats"]):
            return
        pictures = max(c["pictures"], 1)

        def pair(back: int) -> str:
            carry, straight = misses.get(f"carry{back}"), misses.get(f"straight{back}")
            if not carry:
                return f"{back} back: none"
            horizon = statistics.median(misses[f"horizon{back}"])
            others = "".join(f", {name} {_quantile(v, 0.5):.0f} m p90 {_quantile(v, 0.9):.0f}"
                             for name, v in (("nose", misses.get(f"nose{back}")),
                                             ("chord", misses.get(f"chord{back}"))) if v)
            return (f"{back} back ({horizon:.1f} s, {len(carry)}): carried {_quantile(carry, 0.5):.0f} m "
                    f"p90 {_quantile(carry, 0.9):.0f}, straight {_quantile(straight, 0.5):.0f} m "
                    f"p90 {_quantile(straight, 0.9):.0f}{others}")
        alt = misses.get("alt")
        alt_text = (f"altitude carried to the next fix misses by {_quantile(alt, 0.5):.0f} m "
                    f"p90 {_quantile(alt, 0.9):.0f}" if alt else "no altitude misses")
        p50 = ms[len(ms) // 2] if ms else 0.0
        p99 = ms[min(len(ms) - 1, int(0.99 * len(ms)))] if ms else 0.0
        logger.info("FLIGHTSTATE: %.0f s: %d pictures in battle (%.1f a second), compass on %.0f%%, "
                    "altitude on %.0f%%, padlock on %d, %d repeats, %d dropped; %d fixes (%d timed by "
                    "the clock, %d jumps, %d skipped); the next fix missed by: %s; %s; %s; turn rate "
                    "under a held roll key: %d agree, %d against, %d under %.0f deg/s; process p50 "
                    "%.2f ms p99 %.2f ms (ADR 240)",
                    span, c["pictures"], c["pictures"] / active_s if active_s > 0 else 0.0,
                    100.0 * c["compass"] / pictures, 100.0 * c["altitude"] / pictures, c["padlock"],
                    c["repeats"], c["dropped"], c["fixes"], c["untimed"], c["jumps"], c["skipped"],
                    pair(1), pair(2), alt_text, rolls["agree"], rolls["against"], rolls["small"],
                    MIN_JUDGED_TURN_DEG_S, p50, p99)


def relay_fixes(terrain, monitor: "FlightStateMonitor | None") -> None:
    """ADR 240: every fix `terrain.observe` makes also goes to `monitor`, which anchors the state
    on it and scores the states carried to it. Its picture is the minimap crop `observe` was given,
    a view of the tick's frame, so the fix is timed by that frame's grab.

    The relay wraps `observe` on this one instance, so the tick needs no line of its own: the
    terrain tick lives in `BehaviorTreeHandler`, which ADR 229's size ratchet holds at its size.
    The reading is returned unchanged, and a failure in the monitor never costs the tick its
    reading."""
    if monitor is None or terrain is None:
        return
    observe = terrain.observe

    def observe_and_relay(map_name, crop, *args, **kwargs):
        reading = observe(map_name, crop, *args, **kwargs)
        fix = getattr(reading, "fix", None)
        if fix is not None:
            try:
                monitor.add_fix(crop, fix.x, fix.z, map_name)
            except Exception as exc:  # noqa: BLE001 - shadow: the reading stands
                log_suppressed(logger, "flight_state_fix", exc)
        return reading

    terrain.observe = observe_and_relay


def start_flight_state(cfg: dict, capture, analyzer, *, padlock_fn=None,
                       keys_fn=None) -> "FlightStateMonitor | None":
    """ADR 240: build the monitor, attach it to the capture and start it, when
    ``flight_state.enabled``. None when it is off or cannot run: no MINIMAP or ALTITUDE_SPEED crop,
    no glyph templates, or a capture without the observer hook (replay)."""
    from .compass import CompassReader
    from .fast_pullout import build_check, in_battle_fn

    section = (cfg or {}).get("flight_state") or {}

    def get(key):
        return section.get(key, _d(key))

    if not bool(get("enabled")) or not hasattr(capture, "add_frame_observer"):
        return None
    crops = getattr(analyzer, "crops", None) or {}
    if "MINIMAP" not in crops or "ALTITUDE_SPEED" not in crops:
        return None
    try:
        estimator = FlightStateEstimator(
            vertical=build_check(cfg, 0.0),
            turn_window_s=float(get("turn_window_s")),
            max_heading_age_s=float(get("max_heading_age_s")),
            speed_fixes=int(get("speed_fixes")),
            max_fix_gap_s=float(get("max_fix_gap_s")),
            max_carry_s=float(get("max_carry_s")))
        monitor = FlightStateMonitor(
            crops["MINIMAP"], crops["ALTITUDE_SPEED"], estimator=estimator,
            compass=CompassReader(((cfg or {}).get("minimap") or {}).get("compass")),
            active_fn=in_battle_fn(analyzer), padlock_fn=padlock_fn, keys_fn=keys_fn,
            log_every_s=float(get("log_every_s")))
    except Exception as exc:  # noqa: BLE001 - shadow: the session runs without it
        log_suppressed(logger, "flight_state_init", exc)
        return None
    if not monitor.ready:
        return None
    capture.add_frame_observer(monitor.offer)
    monitor.start()
    return monitor
