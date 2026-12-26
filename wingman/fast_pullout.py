"""ADR 230 (Future 020 item 3b): the pull-out check on every new picture, in shadow.

The live pull-out trigger (`behavior_tree.ClimbCondition.update_emergency`, Code
Review 019 cycle 32) judges the HUD numbers the telemetry OCR read: one reading
a tick (1.5 s), about 0.6 s old when it lands, so it allows 2 s for the
reaction. The glyph reader (ADR 225) reads the same numbers in under a
millisecond, so this monitor reads them on each new picture wingman grabs: the
pursuit's several a second, less those ADR 226's census marks as repeating the
picture before, and the main loop's one a tick. From the readings of about the
last second it fits the vertical rate (Theil-Sen: the median of the pairwise
slopes, so one misread does not move it), takes the flight path from it and the
airspeed, and asks `pullout.lowest_point_m` where a pull-out started after a
short reaction allowance would bottom out, against the live trigger's floor.

Shadow: nothing reads the verdict. The monitor logs a ``FASTPULLOUT:`` line when
the lowest point goes under the floor and when it comes back, a DEBUG estimate
line while the lowest point is near the floor, so other floors and allowances
can be scored offline, and a summary every ten minutes.
`scripts/fast-pullout-lead.py` pairs these lines and the live trigger's with
the crashes.
"""

from __future__ import annotations

import logging
import math
import statistics
import threading
import time
from typing import NamedTuple

import numpy as np

from .config_schema import schema_default
from .crop_region import get_crop
from .pullout import lowest_point_m
from .state import BATTLE_STATES
from .suppressed import log_suppressed

logger = logging.getLogger(__name__)

# The fit takes the readings of the last WINDOW_S. When fewer than MIN_READS
# came in that time (no pursuit grabbing, one picture a tick), it takes the
# newest MIN_READS, which `add` keeps within MAX_WINDOW_S.
WINDOW_S = 1.0
MAX_WINDOW_S = 3.5
MIN_READS = 3
MIN_SPAN_S = 0.25
# No reading for this long starts a new window: two readings either side of a
# respawn or a blind spell are not one descent. Above the main loop's 1.5 s tick.
MAX_GAP_S = 2.0
# The slope leaves out pairs of readings closer together than this.
MIN_PAIR_DT_S = 0.04
# The telemetry filter's vertical-rate ceiling (ADR 097 D2): a reading this far
# from the last accepted one is a misread, until RESEED_AFTER in a row start a
# new window.
MAX_ALT_RATE_MPS = 1000.0
RESEED_AFTER = 3
# ADR 150's dropped digit, as TelemetryProcessor applies it: against an anchor of
# at least this, a read under digit_drop_ratio of it, or under it when reaching it
# would need a fall faster than DIGIT_DROP_MAX_FALL_MPS, is held. Live on
# 2026-12-10 the glyph reader read 1821 as 18, 2537 as 253 and 1715 as 5. Such a
# read never seeds the window, so a run of them cannot become an alarm at 18 m.
DIGIT_DROP_MIN_ANCHOR_M = 1000.0
DIGIT_DROP_MAX_FALL_MPS = 300.0
MAX_SPEED_KPH = 4000.0
# pitch_angle_deg's 10 m/s: under it the ratio means nothing.
MIN_SPEED_KPH = 36.0
# behavior_tree._PULLOUT_CLAMPED_PATH_DEG (cycle 33): a path this steep is a
# misread, and it neither fires nor clears the check.
CLAMPED_PATH_DEG = 85.0
# The DEBUG estimate line is logged while the lowest point lies within this of
# the floor. That band covers floors up to 600 m higher, and reaction
# allowances up to 2 s, in the offline sweep.
RECORD_ABOVE_FLOOR_M = 600.0


class Estimate(NamedTuple):
    """What one fit says."""

    altitude_m: float    # the fitted line at the newest reading
    speed_kph: float     # median airspeed of the fit's readings
    vz_mps: float        # fitted vertical rate
    path_deg: float      # flight path from vz and the airspeed
    lowest_m: float      # bottom of a pull-out started reaction_s after now
    reads: int
    span_s: float
    age_s: float         # how old the newest reading is

    @property
    def clamped(self) -> bool:
        return abs(self.path_deg) >= CLAMPED_PATH_DEG


class FastPulloutCheck:
    """The readings of about the last second and the pull-out they predict. It
    does no I/O and starts no threads. Call `add` for each reading in time
    order, then `estimate`."""

    def __init__(self, *, reaction_s: float, min_altitude_m: float = -1600.0,
                 max_altitude_m: float = 60000.0, digit_drop_ratio: float = 0.0,
                 digit_drop_window_s: float = 0.0):
        self.reaction_s = float(reaction_s)
        self._min_alt = float(min_altitude_m)
        self._max_alt = float(max_altitude_m)
        self._drop_ratio = float(digit_drop_ratio)        # 0: no hold
        self._drop_window_s = float(digit_drop_window_s)
        self._reads: "list[tuple[float, float, float | None]]" = []   # (t, altitude, speed)
        self._anchor: "tuple[float, float] | None" = None              # the newest accepted
        self._rejected = 0
        self.rejected_total = 0
        self.held_total = 0

    def reset(self) -> None:
        """Start over, anchor and all: a respawn or the end of a battle."""
        self._restart()
        self._anchor = None

    def _restart(self) -> None:
        """A new window. The anchor stays for the dropped-digit test (ADR 150 D4)."""
        self._reads = []
        self._rejected = 0

    def _dropped_digit(self, t: float, altitude: float) -> bool:
        if self._anchor is None or self._drop_ratio <= 0:
            return False
        t_a, a = self._anchor
        if a < DIGIT_DROP_MIN_ANCHOR_M or t - t_a > self._drop_window_s:
            return False
        lost_leading = (altitude < DIGIT_DROP_MIN_ANCHOR_M
                        and (a - altitude) / max(t - t_a, 0.1) > DIGIT_DROP_MAX_FALL_MPS)
        return lost_leading or altitude < a * self._drop_ratio

    def add(self, t: float, speed_kph, altitude_m) -> bool:
        """Take one reading made at `t` (monotonic seconds); False when refused."""
        if altitude_m is None or not self._min_alt <= altitude_m <= self._max_alt:
            return False
        if self._anchor is not None and t <= self._anchor[0]:
            return False
        if self._dropped_digit(t, altitude_m):
            self.held_total += 1          # held: never a seed, never toward a reseed
            return False
        speed = (float(speed_kph) if speed_kph is not None and 0 <= speed_kph <= MAX_SPEED_KPH
                 else None)
        if self._reads:
            t_last, a_last, _s = self._reads[-1]
            if t - t_last > MAX_GAP_S:
                self._restart()
            elif abs(altitude_m - a_last) > MAX_ALT_RATE_MPS * (t - t_last):
                self._rejected += 1
                self.rejected_total += 1
                if self._rejected < RESEED_AFTER:
                    return False
                self._restart()
        self._rejected = 0
        self._reads.append((float(t), float(altitude_m), speed))
        self._anchor = (float(t), float(altitude_m))
        while self._reads[0][0] < t - MAX_WINDOW_S:
            self._reads.pop(0)
        return True

    def _fit_reads(self):
        if not self._reads:
            return None
        newest = self._reads[-1][0]
        reads = [r for r in self._reads if r[0] >= newest - WINDOW_S]
        if len(reads) < MIN_READS:
            reads = self._reads[-MIN_READS:]
        if len(reads) < MIN_READS or reads[-1][0] - reads[0][0] < MIN_SPAN_S:
            return None
        return reads

    def estimate(self, now: float) -> "Estimate | None":
        """The fit and its pull-out at `now`; None without enough readings."""
        reads = self._fit_reads()
        if reads is None:
            return None
        slopes = [(a2 - a1) / (t2 - t1)
                  for i, (t1, a1, _s1) in enumerate(reads)
                  for t2, a2, _s2 in reads[i + 1:]
                  if t2 - t1 >= MIN_PAIR_DT_S]
        speeds = [s for _t, _a, s in reads if s is not None]
        if not slopes or not speeds:
            return None
        speed = statistics.median(speeds)
        if speed < MIN_SPEED_KPH:
            return None
        vz = statistics.median(slopes)
        newest = reads[-1][0]
        altitude = statistics.median(a + vz * (newest - t) for t, a, _s in reads)
        path = math.degrees(math.asin(max(-1.0, min(1.0, vz / (speed / 3.6)))))
        age = max(0.0, now - newest)
        lowest = lowest_point_m(altitude, speed, path, self.reaction_s + age)
        return Estimate(altitude, speed, vz, path, lowest, len(reads), newest - reads[0][0], age)


_COUNTS = ("pictures", "repeats", "same", "dropped", "unread", "refused", "estimates", "fires")


class FastPulloutMonitor:
    """Runs `FastPulloutCheck` on each new picture, on its own thread (ADR 230).

    `offer(frame, grabbed_at, repeat)` is the capture's frame observer. It copies
    the HUD crop and returns at once. When the thread has not yet taken the
    previous picture, the newer one replaces it. `active_fn()` says whether the
    check runs now: in a battle state and not respawning. When it does not, the
    window starts over.
    """

    def __init__(self, crop_coords, *, floor_m: float, check: FastPulloutCheck, reader=None,
                 active_fn=None, clock=time.monotonic, log_every_s: float = 600.0):
        if reader is None:
            from .hud_digits import HudDigitReader
            reader = HudDigitReader()
        self._reader = reader
        self._coords = tuple(crop_coords[:4])
        self.floor_m = float(floor_m)
        self._check = check
        self._held_mark = check.held_total
        self._active_fn = active_fn
        self._clock = clock
        self._log_every_s = float(log_every_s)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: "threading.Thread | None" = None
        self._pending = None             # (crop, grabbed_at), newest wins
        self._last_crop = None
        self._firing_since: "float | None" = None
        self._last_active: "float | None" = None
        self._counts = dict.fromkeys(_COUNTS, 0)
        self._active_s = 0.0
        self._ms: "list[float]" = []
        self._since = clock()

    @property
    def ready(self) -> bool:
        return bool(self._reader.ready)

    @property
    def firing(self) -> bool:
        return self._firing_since is not None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="fast-pullout", daemon=True)
        self._thread.start()
        logger.info("FASTPULLOUT: on — the pull-out check on every new picture, floor %.0fm, "
                    "reaction %.2fs [SHADOW - not actuating] (ADR 230)",
                    self.floor_m, self._check.reaction_s)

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
        if repeat:
            with self._lock:
                self._counts["repeats"] += 1
            return
        crop = np.array(get_crop(frame, *self._coords))   # a copy, not a view of the frame
        with self._lock:
            if self._pending is not None:
                self._counts["dropped"] += 1
            self._pending = (crop, float(grabbed_at))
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
                log_suppressed(logger, "fast_pullout_process", exc)

    def process(self, crop, grabbed_at: float) -> "Estimate | None":
        """One picture's HUD crop, grabbed at `grabbed_at` (monotonic seconds)."""
        now = self._clock()
        if self._active_fn is not None and not self._active_fn():
            self._leave(now)
            return None
        if self._last_active is not None:
            self._active_s += min(now - self._last_active, MAX_GAP_S)
        self._last_active = now
        if self._last_crop is not None and np.array_equal(crop, self._last_crop):
            self._bump("same", now)
            return None
        self._last_crop = crop
        t0 = time.perf_counter()
        speed, altitude = self._reader.read(crop)
        self._ms.append(1000.0 * (time.perf_counter() - t0))
        self._bump("pictures", now)
        if altitude is None:
            self._bump("unread", now)
            return None
        if not self._check.add(grabbed_at, speed, altitude):
            self._bump("refused", now)
            return None
        est = self._check.estimate(now)
        if est is not None:
            self._bump("estimates", now)
            self._judge(est, now)
        return est

    def _judge(self, est: Estimate, now: float) -> None:
        if est.clamped:
            return
        if est.lowest_m < self.floor_m + RECORD_ABOVE_FLOOR_M:
            logger.debug("FASTPULLOUT: est alt=%.0f spd=%.0f path=%+.1f vz=%+.1f lowest=%.0f "
                         "reads=%d span=%.2f age=%.2f", est.altitude_m, est.speed_kph,
                         est.path_deg, est.vz_mps, est.lowest_m, est.reads, est.span_s, est.age_s)
        fires = est.lowest_m < self.floor_m
        if fires and self._firing_since is None:
            self._firing_since = now
            self._bump("fires", now)
            logger.info("FASTPULLOUT: would fire — lowest point %.0fm under the %.0fm floor "
                        "(alt=%.0fm %.0fKPH path %+.0fdeg vz %+.0fm/s; %d readings over %.2fs, "
                        "the newest %.2fs old) [SHADOW - not actuating] (ADR 230)",
                        est.lowest_m, self.floor_m, est.altitude_m, est.speed_kph, est.path_deg,
                        est.vz_mps, est.reads, est.span_s, est.age_s)
        elif not fires and self._firing_since is not None:
            logger.info("FASTPULLOUT: clear after %.1fs — lowest point %.0fm (alt=%.0fm %.0fKPH "
                        "path %+.0fdeg) (ADR 230)", now - self._firing_since, est.lowest_m,
                        est.altitude_m, est.speed_kph, est.path_deg)
            self._firing_since = None

    def _leave(self, now: float) -> None:
        """Out of battle or respawning: the readings so far end here."""
        if self._firing_since is not None:
            logger.info("FASTPULLOUT: ended after %.1fs — respawning or out of battle (ADR 230)",
                        now - self._firing_since)
            self._firing_since = None
        self._check.reset()
        self._last_crop = None
        self._last_active = None
        if now - self._since >= self._log_every_s:
            self._summary(now)

    def _bump(self, key: str, now: float) -> None:
        with self._lock:
            self._counts[key] += 1
        if now - self._since >= self._log_every_s:
            self._summary(now)

    def counts(self) -> "dict[str, int]":
        with self._lock:
            return dict(self._counts)

    def _summary(self, now: float) -> None:
        with self._lock:
            c, self._counts = self._counts, dict.fromkeys(_COUNTS, 0)
        ms, self._ms = sorted(self._ms), []
        active_s, self._active_s = self._active_s, 0.0
        span, self._since = now - self._since, now
        held, self._held_mark = self._check.held_total - self._held_mark, self._check.held_total
        if not (c["pictures"] or c["repeats"] or c["same"]):
            return
        p50 = ms[len(ms) // 2] if ms else 0.0
        p99 = ms[min(len(ms) - 1, int(0.99 * len(ms)))] if ms else 0.0
        logger.info("FASTPULLOUT: %.0f s: %d pictures read in battle (%.1f a second), %d repeats "
                    "skipped, %d identical crops, %d dropped behind the reader, %d unread, %d "
                    "refused (%d dropped digits); %d estimates, %d alarms; read p50 %.2f ms "
                    "p99 %.2f ms (ADR 230)",
                    span, c["pictures"], c["pictures"] / active_s if active_s > 0 else 0.0,
                    c["repeats"], c["same"], c["dropped"], c["unread"], c["refused"], held,
                    c["estimates"], c["fires"], p50, p99)


def in_battle_fn(analyzer):
    """`active_fn` for the monitor: a battle state and not respawning, the states
    in which the live trigger judges readings."""
    def active() -> bool:
        try:
            return (analyzer.game_state in BATTLE_STATES
                    and not analyzer.get_respawn_cache_result()[0])
        except Exception:  # noqa: BLE001 - no evidence of a battle
            return False
    return active


def build_check(cfg: dict, reaction_s: float) -> FastPulloutCheck:
    """A check with the telemetry filter's bounds and dropped-digit hold. ADR 240's
    flight state fits its altitude with the same check."""
    tele = (cfg or {}).get("telemetry") or {}
    return FastPulloutCheck(
        reaction_s=float(reaction_s),
        min_altitude_m=float(tele.get("min_altitude_m", schema_default("telemetry.min_altitude_m"))),
        # The telemetry filter's own settings; absent means off, as in TelemetryProcessor.
        digit_drop_ratio=float(tele.get("digit_drop_ratio") or 0.0),
        digit_drop_window_s=float(tele.get("digit_drop_window_s") or 0.0))


def start_fast_pullout(cfg: dict, capture, analyzer) -> "FastPulloutMonitor | None":
    """ADR 230: build the monitor, attach it to the capture and start it, when the
    config turns it on. Returns None when it is off or cannot run: no HUD crop,
    no glyph templates, or a capture without the observer hook (replay)."""
    pull = (((cfg.get("behavior_tree") or {}).get("climb") or {}).get("pullout") or {})
    if not bool(pull.get("fast_shadow", schema_default("behavior_tree.climb.pullout.fast_shadow"))):
        return None
    coords = (getattr(analyzer, "crops", None) or {}).get("ALTITUDE_SPEED")
    if coords is None or not hasattr(capture, "add_frame_observer"):
        return None
    try:
        check = build_check(cfg, float(pull.get(
            "fast_reaction_s", schema_default("behavior_tree.climb.pullout.fast_reaction_s"))))
        monitor = FastPulloutMonitor(
            coords,
            floor_m=float(pull.get("floor_m", schema_default("behavior_tree.climb.pullout.floor_m"))),
            check=check, active_fn=in_battle_fn(analyzer))
    except Exception as exc:  # noqa: BLE001 - shadow: the session runs without it
        log_suppressed(logger, "fast_pullout_init", exc)
        return None
    if not monitor.ready:
        return None
    capture.add_frame_observer(monitor.offer)
    monitor.start()
    return monitor
