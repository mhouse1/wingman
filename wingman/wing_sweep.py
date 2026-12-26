"""ADR 248: the swing-wing jets sweep their wings back to run and spread them to turn.

Operator, 2026-12-22: swept for a far pursuit and a climb; spread when a lock warning
appears and in a pursuit under 2 km. The HUD draws the wing state as the jet's own
silhouette in the slot above the W key cap: a cross with the wings spread, a delta
with them swept.

Four parts:

- `read_glyph` / `WingSweepReader`: the wing state from the slot. The silhouette's
  width over its length is under 0.67 swept and from 0.896 spread on the F-14,
  Tornado ADV, F-111, Su-22 and MiG-23 alike (1,537 demonstration frames, ADR 248
  Evidence), so one ratio serves every airframe and a new swing-wing jet needs only
  its profile flag.
- `RangeBand` and `wanted_state`: what the wings should be (ADR 248 D3).
- `WingSweepPresser`: when `w` goes out (D4). `w` is a toggle and the game ignores a
  press inside the ~3 s after the last one, so the presser spaces its presses,
  presses again when the reading did not flip, and gives up after `max_presses`.
- `WingSweepHandler`: the tick. `main()` builds it beside AmmoEventsHandler and ticks it
  with the loop's frame. It lives here, not in the Controller, the analyzer or
  AmmoEventsHandler, which the size ratchet keeps from growing (ADR 229). It reads the
  controller's pursuit and jet state through module functions, as ADR 243's
  `pursuit_target_km` does.
"""

from __future__ import annotations

import logging
import threading
import time

import cv2
import numpy as np

from .config_schema import schema_default
from .jet_name import profile_for_jet
from .special_weapon import IncomingClearWatch
from .state import BATTLE_STATES, GameState
from .suppressed import log_suppressed

logger = logging.getLogger(__name__)

SWEPT, SPREAD = "swept", "spread"


def _setting(cfg: "dict | None", key: str):
    value = (cfg or {}).get(key)
    return schema_default(f"wing_sweep.{key}") if value is None else value


def read_glyph(crop, *, min_value: float = 235, max_saturation: float = 30,
               split_ratio: float = 0.78, min_ratio: float = 0.40,
               max_ratio: float = 1.15) -> "tuple[str | None, float | None]":
    """(state, ratio) of the wing glyph in `crop`, the W slot in BGR.

    The glyph is the largest white component that does not touch the crop's edge
    (a bright cloud or a flash behind the slot does). Its width over its length is
    the ratio. No reading, (None, ratio or None), when:

    - no such component is at least 45% of the crop tall and 5% of its area;
    - the ratio is under `min_ratio` (the Lightning's slot draws a missile at 0.23)
      or over `max_ratio`.

    The KF-21 draws its drone in the same slot at the same widths as wings. Only the
    jet profile tells them apart (ADR 248 D1): a colour test for its red or blue badge
    also rejected the red canyon rock behind the slot on 17 of 41 Tornado frames.
    """
    if crop is None or getattr(crop, "ndim", 0) != 3 or crop.size == 0:
        return None, None
    h, w = crop.shape[:2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    sat, val = hsv[..., 1], hsv[..., 2]
    mask = ((val >= min_value) & (sat <= max_saturation)).astype(np.uint8)
    n, _labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    best = None
    for i in range(1, n):
        x, y, cw, ch, area = (int(v) for v in stats[i])
        if x == 0 or y == 0 or x + cw >= w or y + ch >= h:
            continue
        if best is None or area > best[4]:
            best = (x, y, cw, ch, area)
    if best is None:
        return None, None
    _x, _y, cw, ch, area = best
    if ch < 0.45 * h or area < 0.05 * h * w:
        return None, None
    ratio = cw / float(ch)
    if ratio < min_ratio or ratio > max_ratio:
        return None, round(ratio, 3)
    return (SWEPT if ratio < split_ratio else SPREAD), round(ratio, 3)


class WingSweepReader:
    """The wing state, read each battle tick, for the tick handler to ask.

    `state()` is the confirmed state: `confirm_reads` reads in a row agreeing.
    `latest()` is the newest read, confirmed or not. Both answer None when the read
    is older than `stale_after_s` or was no reading."""

    def __init__(self, crop_box, cfg: "dict | None" = None, clock=time.time):
        self._box = crop_box
        self._confirm = max(1, int(_setting(cfg, "confirm_reads")))
        self._stale_after_s = float(_setting(cfg, "stale_after_s"))
        self._split = float(_setting(cfg, "split_ratio"))
        self._clock = clock
        self._lock = threading.Lock()
        self._latest = None
        self._latest_ts = 0.0
        self._ratio = None
        self._state = None
        self._candidate = None
        self._streak = 0

    def update(self, frame) -> None:
        """Read the slot in this frame. Never raises."""
        if self._box is None or frame is None or getattr(frame, "ndim", 0) != 3:
            return
        try:
            fh, fw = frame.shape[:2]
            x1, y1, x2, y2 = (float(v) for v in tuple(self._box)[:4])
            crop = frame[int(y1 * fh):int(y2 * fh), int(x1 * fw):int(x2 * fw)]
            state, ratio = read_glyph(crop, split_ratio=self._split)
        except Exception as exc:
            logger.debug("Wing sweep: slot unread: %s", exc)
            return
        self.note(state, ratio)

    def note(self, state: "str | None", ratio: "float | None" = None) -> None:
        """One read: the state it found (None: no reading)."""
        with self._lock:
            self._latest = state
            self._ratio = ratio
            self._latest_ts = self._clock()
            if state is None:
                self._candidate, self._streak = None, 0
                return
            if state == self._candidate:
                self._streak += 1
            else:
                self._candidate, self._streak = state, 1
            if self._streak >= self._confirm:
                self._state = state

    def _fresh(self) -> bool:
        return self._clock() - self._latest_ts <= self._stale_after_s

    def state(self) -> "str | None":
        with self._lock:
            if not self._fresh() or self._latest is None:
                return None
            return self._state

    def latest(self) -> "str | None":
        with self._lock:
            return self._latest if self._fresh() else None

    def ratio(self) -> "float | None":
        with self._lock:
            return self._ratio if self._fresh() else None

    def reset(self) -> None:
        """A new life or round: forget the confirmed state."""
        with self._lock:
            self._latest = self._state = self._candidate = None
            self._streak = 0
            self._latest_ts = 0.0


class RangeBand:
    """Which side of the 2 km band the pursued target is on, counted per reading.

    `observe(km, ts)` with the newest nameplate reading (None when there is none, or
    no pursuit). A reading counts once, by its time. Near (under `spread_under_km`)
    takes one reading: spreading is the safe side. Far (`swept_from_km` or more)
    takes `far_reads` readings in a row, because a misread ("1.3km" as "13km", target
    _range.py) would otherwise sweep the wings in a close fight. In the band between,
    the last answer stands, so a target near 2 km does not toggle the wings. Far also
    waits `near_hold_s` after the last near reading: on 2026-12-22 at 11:37:27 a
    target read 1.5, then 2.5 km or more twice, then 2.4 and 1.9 km, and the wings
    went spread, swept, spread in 9.2 s."""

    def __init__(self, spread_under_km: float, swept_from_km: float, far_reads: int = 2,
                 near_hold_s: float = 0.0):
        self._near_km = float(spread_under_km)
        self._far_km = float(swept_from_km)
        self._far_reads = max(1, int(far_reads))
        self._near_hold_s = float(near_hold_s)
        self._near_ts = None
        self._last_ts = None
        self._far_streak = 0
        self._side = None
        self.km = None

    def observe(self, km: "float | None", ts: "float | None") -> "str | None":
        """'near', 'far' or None (no pursuit reading yet, or in the band from the start)."""
        if km is None:
            return self._side
        if ts != self._last_ts:
            self._last_ts = ts
            self.km = float(km)
            if km < self._near_km:
                self._far_streak = 0
                self._near_ts = ts
                self._side = "near"
            elif km >= self._far_km:
                self._far_streak += 1
                held = self._near_ts is not None and ts - self._near_ts < self._near_hold_s
                if self._far_streak >= self._far_reads and not held:
                    self._side = "far"
            else:
                self._far_streak = 0
        return self._side

    def reset(self) -> None:
        """A pursuit ended, or a new target: no side until a reading says so."""
        self._last_ts = None
        self._near_ts = None
        self._far_streak = 0
        self._side = None
        self.km = None


def wanted_state(*, alert: bool, pursuing: bool, side: "str | None",
                 climbing: bool, fast: bool) -> "tuple[str | None, str]":
    """(wanted state, why) by ADR 248 D3, the first rule that matches.

    1. a LOCK WARNING or INCOMING alert: spread, to turn hard;
    2. a pursuit with the target near: spread;
    3. a climb that is not a dive recovery, going fast (`speed_fast`): swept;
    4. a pursuit with the target far, going fast: swept;
    5. anything else: None, no press. Under the speed line, or with no fresh
       speed, nothing sweeps back; nothing spreads for speed alone."""
    if alert:
        return SPREAD, "LOCK WARNING or INCOMING"
    if pursuing and side == "near":
        return SPREAD, "pursuit, target near"
    if not fast:
        return None, "no rule"
    if climbing:
        return SWEPT, "climb"
    if pursuing and side == "far":
        return SWEPT, "pursuit, target far"
    return None, "no rule"


class WingSweepPresser:
    """When `w` goes out (ADR 248 D4).

    `decide(now, confirmed, latest, wanted)` -> 'press', 'retry', 'give_up' or None.
    A press needs a confirmed reading that differs from `wanted`, a latest reading
    that does too (a flip seen once is not pressed over), and `min_interval_s`
    since the last press. A press the reading has not answered after `retry_s` is
    repeated, up to `max_presses` for one wanted state; then 'give_up' once and
    nothing more until the wanted state changes."""

    def __init__(self, *, min_interval_s: float, retry_s: float, max_presses: int):
        self._min_interval_s = float(min_interval_s)
        self._retry_s = float(retry_s)
        self._max_presses = max(1, int(max_presses))
        self._target = None
        self._presses = 0
        self._last_press = None
        self._gave_up = False
        self.unanswered = 0

    def decide(self, now: float, confirmed: "str | None", latest: "str | None",
               wanted: "str | None") -> "str | None":
        if wanted != self._target:
            self._target = wanted
            self._presses = 0
            self._gave_up = False
        if wanted is None or confirmed is None or latest is None:
            return None
        if confirmed == wanted or latest == wanted:
            self._presses = 0
            return None
        if self._last_press is not None and now - self._last_press < self._min_interval_s:
            return None
        if self._presses == 0:
            return "press"
        if now - self._last_press < self._retry_s:
            return None
        if self._presses < self._max_presses:
            return "retry"
        if not self._gave_up:
            self._gave_up = True
            self.unanswered += 1
            return "give_up"
        return None

    def note_press(self, now: float) -> None:
        self._presses += 1
        self._last_press = now

    @property
    def presses(self) -> int:
        return self._presses

    @property
    def max_presses(self) -> int:
        return self._max_presses

    def reset(self) -> None:
        """A new life: no press is pending."""
        self._target = None
        self._presses = 0
        self._gave_up = False


# --- what the tick reads off the controller (outside the class, ADR 229) ------------

def sweep_jet(ctrl) -> bool:
    """ADR 248 D1: the jet on record's profile sets `wing_sweep`. A profile that also
    sets `auxiliary_feature` is refused, since both press `w`; a round whose jet was
    not read never sweeps."""
    profile = profile_for_jet(ctrl._jet_on_record(), ctrl._jet_profiles) or {}
    return bool(profile.get("wing_sweep")) and not profile.get("auxiliary_feature")


def sweep_climb(ctrl) -> bool:
    """ADR 248 D3 rule 3: a climb_mode hold is running and is not a dive recovery
    (the tree's emergency verdict, ADR 137 D9). The handler also needs the altitude
    rising (`altitude_rising`)."""
    return bool(ctrl.is_climbing()) and not ctrl._climb_emergency_requested


def altitude_rising(snapshot) -> bool:
    """A fresh altitude rate of 0 or more. The tree's Climb starts as a pull-up while
    the altitude still falls: 996 of 1,929 Climb ticks with a rate fell in the
    2026-12-22 02:39 session, and the first live sweep-back went out at -61 m/s,
    8 s before a terrain death (04:11:04). Sweeping back is for the climb itself,
    not the pull-out. No reading, or a stale one, is not rising."""
    if snapshot is None or not snapshot.altitude_fresh():
        return False
    rate = snapshot.altitude.rate
    return rate is not None and rate >= 0.0


def speed_fast(snapshot, sweep_from_kph: float) -> bool:
    """ADR 248 D3 rules 3 and 4: a fresh HUD speed of `sweep_from_kph` or more. In the
    hand-flown recordings (ADR 237) the operator swept back only from about 620 kph
    (10th percentile 624); the first build sent a quarter of its sweep-backs under
    554 kph, in climbs and far pursuits that had bled their speed. No reading, or a
    stale one, is not fast."""
    if snapshot is None or not snapshot.speed_fresh() or snapshot.speed.value is None:
        return False
    return snapshot.speed.value >= sweep_from_kph


def pursued_target_range(ctrl) -> "tuple[float, float] | None":
    """(km, picture time) of the pursued target's newest fresh nameplate reading,
    the gun gate's own (target_range.py), as ADR 243's pursuit_target_km reads it;
    None outside a pursuit, with no target in view or no fresh reading."""
    if not ctrl._pursuing.is_set() or ctrl._target_range is None or ctrl._gun_cluster is None:
        return None
    reading = ctrl._target_range.latest(ctrl._gun_cluster, ctrl._gun_range_max_age_s)
    if reading is None or reading.km is None:
        return None
    return float(reading.km), float(reading.ts)


def crop_box(cfg: dict) -> "tuple[float, float, float, float] | None":
    """The WING_SWEEP crop's (x1, y1, x2, y2) from config's `crops:`, or None."""
    coords = (((cfg or {}).get("crops") or {}).get("WING_SWEEP") or {}).get("coords")
    if not coords:
        return None
    (x1, y1), (x2, y2) = coords
    return float(x1), float(y1), float(x2), float(y2)


# --- the tick ---------------------------------------------------------------------

class WingSweepHandler:
    """ADR 248: on a swing-wing jet, in battle or a pursuit, press `w` when the glyph's
    confirmed state is not the one `wanted_state` asks for.

    `tick(frame)` once a main-loop tick with its frame, and `tick()` after each flare
    burst (the loop's incoming wake), so a LOCK WARNING spreads the wings without
    waiting for the next tick. The glyph is read on every battle frame (takeovers
    too, so the state is known at the hand-back). A run of `_LIFE_GAP` reads without
    the glyph (death, the respawn screen) starts a new life: no press pending, no
    range side, the life's first state logged. Leaving the battle states ends the
    round and logs its line. Never raises."""

    _LIFE_GAP = 3

    def __init__(self, analyzer, ctrl, cfg: "dict | None", clock=time.time):
        cfg = cfg or {}
        ws = cfg.get("wing_sweep") or {}
        self._analyzer = analyzer
        self._ctrl = ctrl
        self._clock = clock
        self._enabled = bool(_setting(ws, "enabled"))
        self.reader = WingSweepReader(crop_box(cfg), ws, clock=clock)
        self._band = RangeBand(float(_setting(ws, "spread_under_km")),
                               float(_setting(ws, "swept_from_km")),
                               int(_setting(ws, "far_reads")),
                               near_hold_s=float(_setting(ws, "near_hold_s")))
        self._fast_kph = float(_setting(ws, "sweep_from_kph"))
        self._presser = WingSweepPresser(min_interval_s=float(_setting(ws, "min_interval_s")),
                                         retry_s=float(_setting(ws, "retry_s")),
                                         max_presses=int(_setting(ws, "max_presses")))
        passes = (cfg.get("special_weapon") or {}).get("incoming_clear_passes")
        self._alert_watch = IncomingClearWatch(
            schema_default("special_weapon.incoming_clear_passes") if passes is None else passes)
        self._in_battle = False
        self._gap = 0
        self._life_logged = False
        self._last_ts = None
        self._answer = None
        self._round = {SWEPT: 0.0, SPREAD: 0.0, "presses": 0, "unanswered": 0}

    def tick(self, frame=None) -> bool:
        """Returns True when `w` went out."""
        try:
            return self._tick(frame)
        except Exception as exc:
            log_suppressed(logger, "wing_sweep.tick", exc)
            return False

    def _tick(self, frame) -> bool:
        state = self._analyzer.game_state
        if state not in BATTLE_STATES:
            if self._in_battle:
                self._end_round()
            self._in_battle = False
            return False
        self._in_battle = True
        if not sweep_jet(self._ctrl):
            return False
        if frame is not None:
            self.reader.update(frame)
            self._note_life()
            self._note_answer()
        if state not in (GameState.GAME_BATTLE, GameState.GAME_BATTLE_EJECT):
            self._last_ts = None
            return False
        confirmed, latest = self.reader.state(), self.reader.latest()
        now = self._clock()
        if confirmed is not None and self._last_ts is not None:
            self._round[confirmed] += min(now - self._last_ts, 3.0)
        self._last_ts = now
        pursuing = bool(self._ctrl.is_pursuing())
        if not pursuing:
            self._band.reset()
        side = self._band.observe(*((pursued_target_range(self._ctrl) if pursuing else None)
                                    or (None, None)))
        snapshot = self._analyzer.get_telemetry()
        climbing = sweep_climb(self._ctrl) and altitude_rising(snapshot)
        wanted, why = wanted_state(alert=self._alert(), pursuing=pursuing, side=side,
                                   climbing=climbing, fast=speed_fast(snapshot, self._fast_kph))
        decision = self._presser.decide(now, confirmed, latest, wanted)
        if decision is None or not self._enabled:
            return False
        if decision == "give_up":
            self._answer = None
            self._round["unanswered"] += 1
            logger.warning("WINGSWEEP: the glyph still reads %s after %d presses for %s; "
                           "no more until the wanted state changes",
                           latest, self._presser.presses, wanted)
            return False
        if pursuing and self._band.km is not None and "target" in why:
            why = "%s, %.1f km" % (why, self._band.km)
        if decision == "press":
            logger.info("\033[96mWINGSWEEP: %s (%s; the glyph reads %s)\033[0m",
                        "sweeping back" if wanted == SWEPT else "spreading", why, confirmed)
        else:
            logger.info("WINGSWEEP: the glyph still reads %s after the press, pressing "
                        "again (%d/%d, %s)", latest, self._presser.presses + 1,
                        self._presser.max_presses, why)
        self._presser.note_press(now)
        self._answer = [now, wanted, 0]
        self._round["presses"] += 1
        # The jet's `w` tap: the same 0.1 s press, `ignore_cancel` and SAF-001
        # suppression as the KF-21's feature (ADR 183), whose helper it is.
        self._ctrl.activate_auxiliary_feature()
        return True

    def _note_answer(self) -> None:
        """After a press, count the glyph reads until one shows the wanted state, and
        log it once: ADR 248's check that a press flips the reading by the next tick.
        A life's or a round's end drops the press unanswered, because the next life
        spawns spread whatever was pressed. On 2026-12-22/23, 27 presses whose jet died
        within a tick were "answered" 7 to 129 s late by the next life's first read."""
        if self._answer is None:
            return
        self._answer[2] += 1
        if self.reader.latest() == self._answer[1]:
            logger.debug("WINGSWEEP: answered on read %d, %.1f s after the press",
                         self._answer[2], self._clock() - self._answer[0])
            self._answer = None

    def _note_life(self) -> None:
        latest = self.reader.latest()
        if latest is None:
            self._gap += 1
            if self._gap == self._LIFE_GAP:
                # The last life's confirmed state is not this one's: the jet
                # respawns spread whatever it died in (04:11:22, read "swept").
                self.reader.reset()
                self._presser.reset()
                self._band.reset()
                self._answer = None
                self._life_logged = False
            return
        self._gap = 0
        confirmed = self.reader.state()
        if confirmed is not None and not self._life_logged:
            self._life_logged = True
            ratio = self.reader.ratio()
            logger.info("WINGSWEEP: this life reads the wings %s (ratio %.2f)", confirmed,
                        ratio if ratio is not None else float("nan"))

    def _alert(self) -> bool:
        """LOCK WARNING or INCOMING seen, until `incoming_clear_passes` detection
        passes have gone by without it (ADR 234's clear watch)."""
        seen = float(self._analyzer.incoming_last_seen_ts() or 0.0)
        if seen <= 0.0:
            return False
        return not self._alert_watch.observe(
            self._analyzer.get_incoming_cache_timestamp(), seen)

    def _end_round(self) -> None:
        """One line a round on a swing-wing jet, then a clean slate."""
        r = self._round
        read_s = r[SWEPT] + r[SPREAD]
        if read_s > 0 or r["presses"]:
            logger.info("WINGSWEEP: round - swept %.0f%% of %.0f s read, %d presses, "
                        "%d unanswered", 100.0 * r[SWEPT] / read_s if read_s else 0.0,
                        read_s, r["presses"], r["unanswered"])
        self._round = {SWEPT: 0.0, SPREAD: 0.0, "presses": 0, "unanswered": 0}
        self._presser.reset()
        self._band.reset()
        self._answer = None
        self._life_logged = False
        self._last_ts = None
