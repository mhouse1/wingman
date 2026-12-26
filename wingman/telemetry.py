"""Pure telemetry signal processing for ADR 038.

Filter, smoothing, rate derivation, and pitch-band estimation for the
altitude/speed signals read from the combined ALTITUDE_SPEED crop. Follows the
crop_region.py precedent: no internal imports, no threads, no OCR — every rule
is unit-testable with plain numbers. GameStateAnalyzer owns an instance and
serializes access with its telemetry lock; this module itself is not
thread-safe.

The plausibility filter adopts the ADR 030 pattern (cheap reader plus a
rejection gate in front of decision logic) with bounds derived from physics
rather than a rolling ceiling:

- speed is filtered first against an acceleration envelope, so one bogus
  speed read cannot inflate the altitude gate on the same tick
- a fall in speed faster than the airbrake brakes is a lost digit until a second
  reading agrees with it (ADR 264)
- the altitude gate bounds climb/descent by the last accepted speed (vertical
  speed can never exceed total speed), falling back to max_speed_mph when the
  speed signal is stale
- rejected readings keep the last accepted value; after
  reseed_after_rejections consecutive rejections the signal re-seeds, so one
  bogus seed cannot lock out all subsequent real values
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .config_schema import schema_default

MPH_TO_FPS = 5280.0 / 3600.0
# CR-018-16: telemetry.steep_dive_min_sin's one default lives in the config schema.
# The eject controller (0.8) and TelemetryProcessor (0.5) used to disagree; the
# shipped 0.8 hid it, and any run without the key split the two components.
STEEP_DIVE_MIN_SIN_DEFAULT = schema_default("telemetry.steep_dive_min_sin")
# The HUD telemetry block is actually metric (speed "KPH", altitude "m") —
# see pitch_angle_deg(). The mph/ft naming across this module and its config
# keys predates that discovery; the filter envelopes are tuned in raw display
# units, so only ratio-based consumers care about the distinction.
KPH_TO_MPS = 1000.0 / 3600.0

# Pitch bands returned by pitch_band(). Sine is symmetric about vertical, so a
# shallow band cannot distinguish under-rotation from over-rotation past
# vertical — callers must correct with measure-correct-measure, not blind
# re-issue (ADR 038).
BAND_STEEP_DIVE = "steep_dive"
BAND_DIVE = "dive"
BAND_LEVEL = "level"
BAND_CLIMB = "climb"
BAND_STEEP_CLIMB = "steep_climb"

TREND_RISING = "rising"
TREND_FALLING = "falling"
TREND_FLAT = "flat"
TREND_UNKNOWN = "unknown"


@dataclass(frozen=True)
class TelemetrySignal:
    """Immutable per-signal state: last accepted reading plus derived values."""

    value: int | None = None          # last accepted raw reading
    ts: float | None = None           # when it was accepted (caller clock)
    stable_value: float | None = None # mean of the last smoothing_window accepted readings
    rate: float | None = None         # units/s between the last two accepted readings
    trend: str = TREND_UNKNOWN
    rejected_streak: int = 0          # consecutive rejections since last accept
    last_rejected_raw: float | None = None  # ADR 097 D3: previous rejected reading

    def age_s(self, now_s: float) -> float | None:
        if self.ts is None:
            return None
        return max(0.0, now_s - self.ts)

    def is_fresh(self, now_s: float, stale_after_s: float) -> bool:
        age = self.age_s(now_s)
        return age is not None and age <= stale_after_s


@dataclass(frozen=True)
class TelemetrySnapshot:
    """Atomic pairing of both signals from the same processor state.

    Consumers must take speed and altitude from one snapshot — nose-direction
    estimation divides altitude rate by speed, so a torn pair from different
    cycles produces a wrong pitch estimate.
    """

    speed: TelemetrySignal = field(default_factory=TelemetrySignal)
    altitude: TelemetrySignal = field(default_factory=TelemetrySignal)
    taken_at_s: float = 0.0
    stale_after_s: float = 6.0

    def speed_fresh(self) -> bool:
        return self.speed.is_fresh(self.taken_at_s, self.stale_after_s)

    def altitude_fresh(self) -> bool:
        return self.altitude.is_fresh(self.taken_at_s, self.stale_after_s)

    def altitude_ahead(self, ahead_s: float) -> float | None:
        """The last accepted altitude reading, carried to `ahead_s` past this
        snapshot at the last measured rate, descending only; None when stale.

        Not ``stable_value``: the mean of the last readings trails a fast dive
        by hundreds of metres (2026-09-27 20:19:28, HUD 1403 m against a mean of
        1873 m), and a climb the other way. The rate is only ever applied
        downward, so a climb never raises the result above the last reading.
        """
        if not self.altitude_fresh() or self.altitude.value is None:
            return None
        age = self.altitude.age_s(self.taken_at_s) or 0.0
        return float(self.altitude.value) + min(0.0, self.altitude.rate or 0.0) * (
            age + max(0.0, ahead_s))

    def _ratio_speed(self) -> "float | None":
        """Speed for the flight-path ratio: the LAST ACCEPTED reading, not the
        smoothed mean (ADR 069 d6).

        ``stable_value`` averages the last smoothing_window accepted readings
        (~9 s). In a dive the aircraft accelerates faster than that window
        tracks, so the ratio alt_rate/speed inflates and saturates at 1.0 —
        reported as 90 degrees. Measured 2026-08-10 06:21:24: rate -110 m/s at
        469 KPH is -58 degrees, but the smoothed 313 KPH gave ratio -1.26 and
        a bogus -90. The smoothed value stays the right choice for the
        plausibility filter, whose job is noise immunity; it is the wrong
        denominator for a ratio whose denominator is changing fast.
        """
        return None if self.speed.value is None else float(self.speed.value)

    def pitch_band(
        self,
        *,
        steep_min_sin: float = 0.8,
        level_max_sin: float = 0.15,
    ) -> str | None:
        """Classify nose attitude, or None when either signal is missing/stale."""
        if not (self.speed_fresh() and self.altitude_fresh()):
            return None
        return pitch_band(
            self._ratio_speed(),
            self.altitude.rate,
            steep_min_sin=steep_min_sin,
            level_max_sin=level_max_sin,
        )

    def pitch_angle_deg(self) -> float | None:
        """Flight-path angle in degrees, or None when either signal is missing/stale."""
        if not (self.speed_fresh() and self.altitude_fresh()):
            return None
        return pitch_angle_deg(self._ratio_speed(), self.altitude.rate)


def pitch_band(
    speed_kph: float | None,
    alt_rate_mps: float | None,
    *,
    steep_min_sin: float = 0.8,
    level_max_sin: float = 0.15,
    min_speed_mps: float = 10.0,
) -> str | None:
    """Estimate the flight-path-angle band from altitude rate and speed.

    Altitude rate is approximately speed times the sine of the flight-path
    angle, so the ratio alt_rate / speed bounds the attitude without extra
    HUD parsing. Units are METRIC (HUD shows KPH and meters — ADR 067);
    speed converts at KPH_TO_MPS. Returns None when inputs are missing or
    speed is too small for the ratio to be meaningful.

    Physical caveats: this measures the velocity-vector angle, not nose
    attitude — they differ by angle of attack, most at low speed. And the
    displayed speed under-represents actual motion during hard maneuvers
    (ADR 067 replay: eject descents sustain ratios of 1.2 to 2.9), so past
    the clamp the ratio is an ordinal steepness signal, not a sine. The
    steep_min_sin default of 0.8 (approx 53 degrees) separated 83 percent
    of 495 archived eject windows from normal flight in the ADR 067 replay.
    """
    if speed_kph is None or alt_rate_mps is None:
        return None
    speed_mps = speed_kph * KPH_TO_MPS
    if speed_mps < min_speed_mps:
        return None
    ratio = alt_rate_mps / speed_mps
    ratio = max(-1.5, min(1.5, ratio))  # displayed speed can undershoot real motion
    if ratio <= -steep_min_sin:
        return BAND_STEEP_DIVE
    if ratio < -level_max_sin:
        return BAND_DIVE
    if ratio <= level_max_sin:
        return BAND_LEVEL
    if ratio < steep_min_sin:
        return BAND_CLIMB
    return BAND_STEEP_CLIMB


def pitch_angle_deg(
    speed_kph: float | None,
    alt_rate_mps: float | None,
    *,
    min_speed_mps: float = 10.0,
) -> float | None:
    """Flight-path angle in degrees from altitude rate and speed.

    The HUD units are METRIC — the telemetry block reads "NNNN KPH" over
    "NNNN m" (verified against the integration screenshots, e.g.
    P1_030_BATTLE_HUD_MISSILES_4.png: "1022 KPH / 554 m"), so the altitude
    rate is m/s and speed converts at 1/3.6, not the mph-to-fps factor the
    legacy naming elsewhere in this module assumes. Using MPH_TO_FPS here
    compresses the ratio by 3.6 x 1.4667 = 5.3x — the "systematically
    compressed by a units mismatch" case ADR 058 anticipated.

    Same physics and caveats as pitch_band(): angle = asin(alt_rate / speed)
    is the velocity-vector angle averaged over the OCR cadence, not
    instantaneous nose attitude, and it compresses near vertical. The ratio
    is clamped to plus/minus 1 before asin so a stalled or falling aircraft
    (vertical rate exceeding displayed forward speed) saturates at 90
    degrees instead of raising ValueError.
    """
    if speed_kph is None or alt_rate_mps is None:
        return None
    speed_mps = speed_kph * KPH_TO_MPS
    if speed_mps < min_speed_mps:
        return None
    ratio = max(-1.0, min(1.0, alt_rate_mps / speed_mps))
    return math.degrees(math.asin(ratio))


# Code Review 019 cycle 35: a flight path that clamps (the altitude rate outran
# the airspeed, which only a misread does) or turns faster than an airframe can
# is a misread. Over 62,265 pairs of consecutive HUD readings of 2026-10-17/18,
# changes faster than 40 deg/s were 4.1% of the pairs and 88% of them involved a
# clamped reading; the emergency climb's nose comes up at most about 21 deg/s
# (cycle 21). Only at flying speed: near a stall the path is the direction of
# a slow velocity and swings fast for real, and a climb rate over the airspeed
# clamps it at once (live 21:32:32.7: +90 deg at 18 KPH, tests/
# test_pursuit_recovery.py). 44 of the 45 clamped +90 deg nose-down pulses in
# the climbs of 2026-10-18 came at 300 KPH or more.
PATH_CLAMPED_DEG = 89.5
PATH_MAX_RATE_DEG_S = 40.0
PATH_MISREAD_MIN_SPEED_KPH = 300.0


def path_is_misread(angle_deg: float, prev_angle_deg: "float | None" = None,
                    dt_s: "float | None" = None,
                    speed_kph: "float | None" = None) -> bool:
    """True for a flight-path reading no airframe can produce at `speed_kph`:
    clamped at vertical, or turned from `prev_angle_deg` faster than
    PATH_MAX_RATE_DEG_S over `dt_s` seconds. Never below
    PATH_MISREAD_MIN_SPEED_KPH, or with no speed."""
    if speed_kph is None or speed_kph < PATH_MISREAD_MIN_SPEED_KPH:
        return False
    if abs(angle_deg) >= PATH_CLAMPED_DEG:
        return True
    if prev_angle_deg is None or dt_s is None or dt_s <= 0:
        return False
    return abs(angle_deg - prev_angle_deg) / dt_s > PATH_MAX_RATE_DEG_S


def pitch_band_from_angle_deg(
    angle_deg: float | None,
    *,
    steep_min_sin: float = 0.8,
    level_max_sin: float = 0.15,
) -> str | None:
    """Band label for a corrected flight-path angle.

    pitch_band() itself still computes its ratio with the legacy MPH_TO_FPS
    conversion that the eject thresholds were flight-tuned against, so it
    cannot be reused for display next to the corrected angle without the two
    disagreeing. This maps the corrected angle onto the same documented band
    boundaries (level_max_sin 0.15 approx 8.6 deg, steep_min_sin 0.8 approx
    53 deg).
    """
    if angle_deg is None:
        return None
    sin_angle = math.sin(math.radians(angle_deg))
    if sin_angle <= -steep_min_sin:
        return BAND_STEEP_DIVE
    if sin_angle < -level_max_sin:
        return BAND_DIVE
    if sin_angle <= level_max_sin:
        return BAND_LEVEL
    if sin_angle < steep_min_sin:
        return BAND_CLIMB
    return BAND_STEEP_CLIMB


class TelemetryProcessor:
    """Filter + smoothing + rate state for both telemetry signals.

    Feed accepted-or-not raw readings via update(); read one atomic
    TelemetrySnapshot via snapshot(). Not thread-safe — the caller serializes.
    """

    def __init__(self, config: dict | None = None):
        cfg = config or {}
        self.max_speed_mph = float(cfg.get("max_speed_mph", 2000.0))
        self.max_altitude_ft = float(cfg.get("max_altitude_ft", 60000.0))
        # Design 020: the HUD altitude is the map mesh's height, signed, so it goes
        # below zero in canyons and over Crimson Canyon's water (-232 m).
        self.min_altitude_m = float(cfg.get("min_altitude_m", schema_default("telemetry.min_altitude_m")))
        self.max_speed_change_mph_s = float(cfg.get("max_speed_change_mph_s", 300.0))
        # ADR 264: the fastest fall one speed reading may claim on its own. 0 = off.
        self.max_speed_fall_kph_s = float(cfg.get(
            "max_speed_fall_kph_s", schema_default("telemetry.max_speed_fall_kph_s")))
        self.plausibility_margin = float(cfg.get("plausibility_margin", 1.5))
        # Upper bound on the dt multiplier in the delta gates — the design tick
        # the envelopes were tuned against, not the (possibly throttled) real
        # sample interval. See _gate().
        self.max_gate_dt_s = float(cfg.get("max_gate_dt_s", 1.5))
        self.reseed_after_rejections = max(1, int(cfg.get("reseed_after_rejections", 3)))
        # ADR 097 D2: the altitude gate — an absolute vertical-rate ceiling,
        # independent of speed. See _altitude_bound_mps() for the calibration.
        self.max_alt_rate_mps = float(cfg.get("max_alt_rate_mps", 1000.0))
        # ADR 097 D3: consecutive rejections that agree with each other to
        # within this many metres are a poisoned anchor, not a noisy sensor.
        self.reseed_agreement_m = float(cfg.get("reseed_agreement_m", 150.0))
        # ADR 150: an altitude read below this fraction of a fresh anchor of at
        # least _DIGIT_DROP_MIN_ANCHOR is a dropped digit, not a dive. 0 = off.
        self.digit_drop_ratio = float(cfg.get("digit_drop_ratio", 0.0))
        # ADR 150 D4: how long an anchor that went stale only through
        # rejections still counts for the digit-drop test.
        self.digit_drop_window_s = float(cfg.get("digit_drop_window_s", 0.0))
        self.smoothing_window = max(1, int(cfg.get("smoothing_window", 3)))
        self.stale_after_s = float(cfg.get("stale_after_s", 6.0))
        self.trend_min_alt_rate_fps = float(cfg.get("trend_min_alt_rate_fps", 20.0))
        self.trend_min_speed_rate_mph_s = float(cfg.get("trend_min_speed_rate_mph_s", 15.0))
        self.steep_min_sin = float(cfg.get("steep_dive_min_sin", STEEP_DIVE_MIN_SIN_DEFAULT))
        self.level_max_sin = float(cfg.get("level_max_sin", 0.15))

        self._speed = TelemetrySignal()
        self._altitude = TelemetrySignal()
        # Accepted (ts, value) history, newest last, capped at smoothing_window.
        self._speed_hist: list[tuple[float, float]] = []
        self._alt_hist: list[tuple[float, float]] = []
        self.rejected_total = 0

    def reset(self) -> None:
        self._speed = TelemetrySignal()
        self._altitude = TelemetrySignal()
        self._speed_hist = []
        self._alt_hist = []

    def update(
        self,
        speed_raw: int | None,
        altitude_raw: int | None,
        now_s: float,
    ) -> None:
        """Apply the plausibility filter to one tick's raw OCR readings.

        Speed is filtered first: the altitude gate uses the last accepted
        speed, never the raw speed from the same tick (ADR 038 filter
        ordering).
        """
        if speed_raw is not None:
            self._speed = self._update_signal(
                signal=self._speed,
                hist=self._speed_hist,
                raw=float(speed_raw),
                now_s=now_s,
                absolute_max=self.max_speed_mph * self.plausibility_margin,
                max_delta_per_s=self.max_speed_change_mph_s * self.plausibility_margin,
                trend_min_rate=self.trend_min_speed_rate_mph_s,
                # The speed bound is an ACCELERATION envelope tuned at the 1.5s
                # design tick (ADR 038); clamping dt keeps a throttled sampler
                # from widening it (the 1114 -> 8 mph collapse this caught).
                gate_dt_cap_s=self.max_gate_dt_s,
                max_fall_per_s=self.max_speed_fall_kph_s,
            )
        if altitude_raw is not None:
            self._altitude = self._update_signal(
                signal=self._altitude,
                hist=self._alt_hist,
                raw=float(altitude_raw),
                now_s=now_s,
                absolute_max=self.max_altitude_ft,
                absolute_min=self.min_altitude_m,
                digit_drop_ratio=self.digit_drop_ratio,
                digit_drop_window_s=self.digit_drop_window_s,
                max_delta_per_s=self._altitude_bound_mps(),
                trend_min_rate=self.trend_min_alt_rate_fps,
                # The altitude bound is PHYSICS (vertical speed cannot exceed
                # total speed), so it scales correctly with the real gap and
                # must NOT be clamped below the actual sample cadence: with
                # ocr_every_n_ticks=2 (~3.0s gap), a 1.5s clamp shrank the
                # allowance to margin x clamp / gap = 0.75 x speed — rejecting
                # every dive steeper than sin 0.75 while the confirm band
                # starts at 0.8. Verified against the 2026-07-30 18:51 session:
                # this one mechanism produced 0 dive confirmations, froze
                # altitude.ts (starving the confirm dedup), and fed the eject
                # loop stale level bands that drove 50 blind nose-down
                # re-issues. Freshness is still bounded: the seed_usable check
                # below skips the gate entirely past stale_after_s.
                gate_dt_cap_s=self.stale_after_s,
            )

    def snapshot(self, now_s: float) -> TelemetrySnapshot:
        return TelemetrySnapshot(
            speed=self._speed,
            altitude=self._altitude,
            taken_at_s=now_s,
            stale_after_s=self.stale_after_s,
        )

    def _altitude_bound_mps(self) -> float:
        """Max plausible climb/descent rate, in m/s — an absolute ceiling, NOT
        derived from speed.

        The gate this replaces bounded altitude change by "vertical speed
        cannot exceed total speed", computed as speed_kph * MPH_TO_FPS. Two
        things were wrong with it (ADR 097).

        The arithmetic: the HUD is metric — speed reads KPH, altitude reads
        metres (ADR 067) — so multiplying a KPH figure by 1.4667 and comparing
        the result against a delta in metres left the gate 3.6 x 1.4667 =
        5.28x looser than its own premise. On 2026-08-27 21:35:38 it admitted a
        5513 m single-sample drop (6700 -> 1187) while the aircraft was above
        6 km and climbing, which ADR 086 d2 read as "3s to ground".

        The premise: correcting the units alone rejects 7 of that session's 31
        REAL dives, because a stalled or falling aircraft descends faster than
        its forward airspeed — the same case pitch_angle_deg() handles by
        clamping its ratio to plus or minus 1. Vertical rate is simply not
        bounded by displayed speed in the regime where dives matter.

        So the bound is an absolute ceiling instead, and speed does not enter
        it at all. That also severs a coupling worth losing: the old gate
        widened with the last accepted speed, so a misread on one OCR crop
        (this session accepted speeds of 1999 and 2652) licensed a misread on
        the other.

        The ceiling is calibrated on the 2026-08-27 session's 9020 accepted
        rate samples, which separate cleanly: 97.3 percent of descents fall
        below 1000 m/s and decay smoothly (p97 is 871), then the population
        breaks — p98 is 1505 — into a distinct artefact cluster. Measured
        against the dive events themselves, the plausible ones top out at
        919 m/s and the impossible ones start at 1036 m/s.
        """
        return self.max_alt_rate_mps

    # ADR 150: below this anchor a real descent can cross the ratio quickly.
    _DIGIT_DROP_MIN_ANCHOR = 1000.0
    # ADR 150 D5: above the top airspeed read on 2026-09-26 (1057 KPH, 294 m/s).
    _DIGIT_DROP_MAX_FALL_MPS = 300.0

    def _update_signal(
        self,
        *,
        signal: TelemetrySignal,
        hist: list[tuple[float, float]],
        raw: float,
        now_s: float,
        absolute_max: float,
        max_delta_per_s: float,
        trend_min_rate: float,
        gate_dt_cap_s: float,
        digit_drop_ratio: float = 0.0,
        digit_drop_window_s: float = 0.0,
        absolute_min: float = 0.0,
        max_fall_per_s: float = 0.0,
    ) -> TelemetrySignal:
        if raw < absolute_min or raw > absolute_max:
            # Out-of-envelope readings are never seedable — a consistent
            # stream of absolute-bound garbage must not become the new seed.
            return self._reject(signal, hist, raw, now_s, seedable=False)

        # The delta gate only means anything while the seed is still a
        # trustworthy description of the aircraft. Past stale_after_s the seed
        # says nothing about the present, so gating against it would reject the
        # first good reading after any telemetry gap (respawn, OCR downtime,
        # a rejection streak) and force a slow reseed — during an eject that is
        # exactly when the dive confirmation needs the signal back.
        seed_age = None if signal.ts is None else (now_s - signal.ts)
        seed_usable = (
            signal.value is not None
            and seed_age is not None
            and seed_age <= self.stale_after_s
        )
        # ADR 150 D4: an anchor aged out only by rejections still counts here, so
        # a run of misreads cannot outlast it (03:18:47, 03:50:22 on 2026-09-26).
        drop_anchor_usable = seed_usable or (
            signal.value is not None and seed_age is not None
            and signal.rejected_streak > 0 and seed_age <= digit_drop_window_s)
        lost_leading_digit = (
            drop_anchor_usable and raw < self._DIGIT_DROP_MIN_ANCHOR
            and (float(signal.value) - raw) / max(seed_age, 0.1) > self._DIGIT_DROP_MAX_FALL_MPS)
        if (drop_anchor_usable and digit_drop_ratio > 0
                and float(signal.value) >= self._DIGIT_DROP_MIN_ANCHOR
                and (lost_leading_digit
                     or raw < float(signal.value) * digit_drop_ratio)):
            # ADR 150: the true value with a digit lost (3078 read as 312, 2817
            # as 2), which the 1000 m/s ceiling admits across a 3 s gap. D5: any
            # read under four digits against a four-digit anchor, which also
            # covers a lost leading digit (783 for about 2400) when reaching it
            # would need a fall faster than _DIGIT_DROP_MAX_FALL_MPS; a real
            # 1198 -> 910 in 3 s (03:25:24) stays accepted. Held, not counted
            # toward a reseed or a clear: two such reads agree with each other
            # (ADR 097 D3), and clearing would make the next misread the seed.
            # digit_drop_window_s bounds the hold.
            return self._reject(signal, hist, raw, now_s, seedable=False, hold=True)
        # The same anchor gates the next read too (ADR 148 amendment, 2026-10-02): at the
        # 3 s cadence one rejected read makes the next good one 6 s old, past
        # stale_after_s, and the bypass below cleared the history, so a dive lost its rate
        # for two reads. 22:18:36.9: 14210 rejected, 1162 then accepted with no rate and
        # no time to ground until 455 m. A gap with no rejections still reseeds.
        if seed_usable or drop_anchor_usable:
            gap = max(seed_age, 0.1)  # guard duplicate timestamps
            # Cap the dt multiplier per-gate (see the two call sites above):
            # acceleration-envelope gates must not widen when the sampler is
            # throttled; physics gates must not shrink below the real cadence.
            dt = min(gap, gate_dt_cap_s)
            change = raw - float(signal.value)
            # ADR 264: a fall no airbrake makes is a lost digit (763 -> 163,
            # 2026-12-25 05:58:55), and letting it in rejects the true readings
            # after it. It is turned away like any other jump, so a second
            # reading that agrees with it is taken (ADR 097 D3). By the real gap,
            # not the capped one: a host that reads every 3 s sees longer falls.
            too_fast_a_fall = 0 < max_fall_per_s * gap < -change
            if too_fast_a_fall or abs(change) > max_delta_per_s * dt:
                return self._reject(signal, hist, raw, now_s, seedable=True)
        elif signal.value is not None:
            # Stale-seed bypass: the reading is accepted unconditionally, but
            # the rate history still holds PRE-GAP entries. Pairing the first
            # post-gap reading with one of those fabricates a rate spanning the
            # whole gap — a single bogus post-gap read (e.g. 3950 vs true 8900
            # after an 8s outage) manufactured a confirm-grade -625 ft/s
            # "steep dive" sample and then delta-blocked the true series for
            # ~9s. Clear the history so the post-gap reading seeds fresh with
            # rate=None; the next real sample restores the rate honestly.
            hist.clear()

        return self._accept(hist, raw, now_s, trend_min_rate)

    def _reject(
        self,
        signal: TelemetrySignal,
        hist: list[tuple[float, float]],
        raw: float,
        now_s: float,
        *,
        seedable: bool,
        hold: bool = False,
    ) -> TelemetrySignal:
        self.rejected_total += 1
        streak = signal.rejected_streak + 1
        if hold:
            return TelemetrySignal(
                value=signal.value, ts=signal.ts, stable_value=signal.stable_value,
                rate=signal.rate, trend=signal.trend, rejected_streak=streak,
                last_rejected_raw=signal.last_rejected_raw)
        # ADR 097 D3: consecutive rejections that agree with EACH OTHER while
        # disagreeing with the anchor mean the anchor is the wrong value, not
        # the readings. The count-only rule below needs three rejections to
        # notice; agreement is the stronger signal and needs two. On
        # 2026-08-27 21:35 the anchor was a bogus 1187 m and the filter spent
        # three rejections turning away 7394 and 7498 — readings 104 m apart
        # and both correct — while publishing the error.
        agrees = (
            seedable
            and signal.last_rejected_raw is not None
            and abs(raw - signal.last_rejected_raw) <= self.reseed_agreement_m
        )
        if agrees or streak >= self.reseed_after_rejections:
            # The seed itself is suspect — recalibrate. A delta-rejected
            # stream is usually the consistent real value blocked by a bogus
            # seed, so seed from it; out-of-envelope streams clear to empty
            # and the next in-bounds reading seeds instead.
            hist.clear()
            if seedable:
                return TelemetrySignal(
                    value=int(raw),
                    ts=now_s,
                    stable_value=raw,
                )
            return TelemetrySignal()
        # Keep the last accepted value; age keeps growing (ts unchanged).
        return TelemetrySignal(
            value=signal.value,
            ts=signal.ts,
            stable_value=signal.stable_value,
            rate=signal.rate,
            trend=signal.trend,
            rejected_streak=streak,
            last_rejected_raw=raw,
        )

    def _accept(
        self,
        hist: list[tuple[float, float]],
        raw: float,
        now_s: float,
        trend_min_rate: float,
    ) -> TelemetrySignal:
        hist.append((now_s, raw))
        del hist[:-self.smoothing_window]

        stable = sum(v for _, v in hist) / len(hist)

        # Rate from post-filter accepted readings with real timestamp deltas —
        # deliberately not from stable_value, whose smoothing lag is too slow
        # for dive verification (ADR 038 data model).
        rate = None
        if len(hist) >= 2:
            (t_prev, v_prev), (t_new, v_new) = hist[-2], hist[-1]
            dt = t_new - t_prev
            if dt > 0.0:
                rate = (v_new - v_prev) / dt

        if rate is None:
            trend = TREND_UNKNOWN
        elif rate > trend_min_rate:
            trend = TREND_RISING
        elif rate < -trend_min_rate:
            trend = TREND_FALLING
        else:
            trend = TREND_FLAT

        return TelemetrySignal(
            value=int(raw),
            ts=now_s,
            stable_value=stable,
            rate=rate,
            trend=trend,
        )
