"""The chase aims ahead of a moving target, with every weapon (ADR 247).

Operator, 2026-12-21, on a screenshot of their own flying (03:47:57, an F-15 at
3.4 km crossing to the right, the R-77M Adder selected): "F-15 was moving to the
right, so cursor should be positioned to the right of it, this will increase
chance of a hit. we need to implement this concept for all weapons".

Design 021 Phase 5's TargetProjection says where the tracked target is going.
Until ADR 247 nothing flew on it. In a `lead` round the chase steers the
crosshair onto the projected point whenever no lead the game draws itself (the
ability's or the rocket's diamond, the gun's ring) has the aim, whatever weapon
is selected: missiles of every guidance, the rocket pod without its diamond, the
gun past the ring's range.

Two steps turn the projection into a point to steer on. Both were measured on the
TARGETPROJ lines of eight logs of 2026-12-20 and 21 (27,790 pictures):

- The lead is cut to `max_px` (px at 1200 high), its direction kept. The raw lead
  was a median 98 px, over 120 px on 44% of pictures and at the projection's own
  600 px cap at the p90 beyond 6 km, where the range multiplies the noise. The
  lock circle measured 190 to 350 px in radius on six of the operator's fire
  pictures, so a longer lead would take a missile's target out of it.
- The cut lead is smoothed over `smooth_s` of picture time. Unsmoothed, it moved
  a median 26 px a picture (p90 109), and a lead over half the cut changed side
  on 8% of pictures; smoothed over 0.3 s, 15 px (p90 58) and 0.5%.

`TargetLead` also runs the projection's shadow: its log line, its point on the
HUD and its misses against the game's ring (moved here from controller.py, ADR
229).
"""

from __future__ import annotations

import logging
import math
import time
from collections import deque

from .config_schema import schema_default
from .lead_ring import crosshair
from .round_trial import RoundTrial
from .suppressed import log_suppressed
from .target_projection import Projection, TargetProjection

logger = logging.getLogger(__name__)

_REF_H = 1200.0
# Two pictures further apart than this are two looks: the smoothing starts again
# (TargetProjection's own limit).
_MAX_GAP_S = 0.6
LEAD_ARM, MARKER_ARM = "lead", "marker"


class LeadAimTrial(RoundTrial):
    """ADR 247: this round's arm. `lead` (with probability `share`) steers the
    crosshair onto the projected point; `marker` steers at the tracked marker, as
    before. Drawn once a round at the round start (main loop); read on the
    pursuit thread."""

    def __init__(self, share: float, rng=None) -> None:
        super().__init__(share, LEAD_ARM, MARKER_ARM, label="aim_share", rng=rng)


class LeadSmoother:
    """The projection's lead cut to `max_px` (px at 1200 high) with its direction
    kept, then smoothed over `smooth_s` of picture time. No I/O and no clock."""

    def __init__(self, max_px: float, smooth_s: float) -> None:
        self.max_px = max(0.0, float(max_px))
        self.smooth_s = max(0.0, float(smooth_s))
        self._lead: "tuple[float, float] | None" = None     # px at 1200 high
        self._ts: "float | None" = None
        self._last: "tuple | None" = None                  # ts, then point()'s answer

    def reset(self) -> None:
        self._lead = self._ts = self._last = None

    def point(self, proj: Projection, ts: float, frame_height: float
              ) -> "tuple[float, float, float, bool]":
        """(x, y) to steer on for the picture first grabbed at `ts`, px; the
        projection's lead before the cut, px at 1200 high; and whether it was cut.
        A repeated picture gives the same answer."""
        if self._last is not None and ts == self._last[0]:
            return self._last[1:]
        scale = frame_height / _REF_H
        lx, ly = proj.lx / scale, proj.ly / scale
        raw = math.hypot(lx, ly)
        cut = raw > self.max_px
        if cut:
            lx, ly = lx * self.max_px / raw, ly * self.max_px / raw
        prev, prev_ts = self._lead, self._ts
        if (prev is not None and prev_ts is not None and self.smooth_s > 0
                and 0.0 < ts - prev_ts <= _MAX_GAP_S):
            w = 1.0 - math.exp(-(ts - prev_ts) / self.smooth_s)
            lx, ly = prev[0] + w * (lx - prev[0]), prev[1] + w * (ly - prev[1])
        self._lead, self._ts = (lx, ly), ts
        # The projected point less its lead is the marker plus the offset.
        out = (proj.x - proj.lx + lx * scale, proj.y - proj.ly + ly * scale, raw, cut)
        self._last = (ts,) + out
        return out


class TargetLead:
    """The projection's shadow and ADR 247's lead aim, for the chase. `shadow` and
    `aim` run on the pursuit's steering thread, `new_round` on the main loop.
    Presses no key."""

    def __init__(self, projection: "TargetProjection | None", share: float,
                 max_px: float, smooth_s: float, rng=None) -> None:
        self.projection = projection
        self.trial = LeadAimTrial(share if projection is not None else 0.0, rng=rng)
        self._smoother = LeadSmoother(max_px, smooth_s)
        # The projection's misses against the game's own ring, px at 1200 high,
        # for the shutdown line; the newest 5,000.
        self.misses: "deque[float]" = deque(maxlen=5000)
        self._logged_ts: "float | None" = None
        # What the chase aims at on the picture in hand: LEAD_ARM or MARKER_ARM.
        self.source = MARKER_ARM
        self._aiming = False
        # By arm, new pictures where the lead could have had the aim: their
        # count, how many were cut, and the newest 5,000 raw lead lengths.
        self._tally: "dict[str, list]" = {}
        self._tally_ts: "float | None" = None

    @classmethod
    def from_pursuit_mode(cls, pursuit_mode: dict, ranged: bool) -> "TargetLead":
        """From `pursuit_mode.target_projection`. Without a range reader
        (`ranged` False) there is no projection, and the trial is off."""
        cfg = (pursuit_mode or {}).get("target_projection") or {}

        def get(key):
            return cfg.get(key, schema_default("pursuit_mode.target_projection." + key))
        projection = None
        if ranged and bool(get("enabled")):
            projection = TargetProjection(get("lead_s_per_km"), get("offset_px"),
                                          get("smooth_s"))
        return cls(projection, float(get("aim_share")), float(get("aim_max_px")),
                   float(get("aim_smooth_s")))

    # -- the shadow (Design 021 Phase 5) ---------------------------------------

    def shadow(self, frame_height: float, obs: dict, picture_ts: float, tracked: bool,
               km: "float | None", ring, own_travel) -> None:
        """Project where the tracked target is going, put the point on the
        observation (`projection`) and log it, with its miss against the game's
        `ring` when the ring was found on this picture. `tracked` is False with no
        target in view or no nameplate cluster; `km` is its fresh range or None."""
        tp = self.projection
        if tp is None:
            return
        if not tracked:
            tp.reset()
            self._smoother.reset()
            return
        proj = tp.update((obs["centroid_x"], obs["centroid_y"]), picture_ts, km,
                         frame_height, own_travel)
        if proj is None:
            return
        obs["projection"] = proj
        if picture_ts == self._logged_ts:
            return                              # the same picture again
        self._logged_ts = picture_ts
        miss = None
        if ring is not None:
            miss = math.hypot(ring.x - proj.x, ring.y - proj.y) * _REF_H / frame_height
            self.misses.append(miss)
        logger.debug(
            "TARGETPROJ: at=(%.0f,%.0f) marker=(%.0f,%.0f) v=(%+.0f,%+.0f)px/s "
            "km=%.2f ring_miss=%s", proj.x, proj.y, obs["centroid_x"],
            obs["centroid_y"], proj.vx, proj.vy, proj.km,
            "-" if miss is None else "%.0f" % miss)

    # -- the lead aim (ADR 247) ------------------------------------------------

    def aim(self, frame, obs: dict, picture_ts: float, crosshair_pct,
            outranked: bool) -> "tuple[float, float] | None":
        """In a `lead` round, the steering error of the cut, smoothed lead point
        against the crosshair, in the tracker's half-frame units. None in a
        `marker` round, with no projection on this picture, and while a lead the
        game draws has the aim (`outranked`). The smoothing sees every picture
        with a projection, in either arm. While it aims, sets `source` to
        LEAD_ARM and obs["lead_aim"] to the point, for the HUD. Its failure must
        not cost the steering tick."""
        self.source = MARKER_ARM
        aim = raw = cut = None
        proj = obs.get("projection")
        if proj is not None:
            try:
                h, w = frame.shape[:2]
                x, y, raw, cut = self._smoother.point(proj, picture_ts, h)
                arm = self.trial.arm
                if arm is not None and not outranked:
                    self._count(arm, picture_ts, raw, cut)
                    if arm == LEAD_ARM:
                        cx, cy = crosshair(frame.shape, crosshair_pct)
                        aim = (max(-1.0, min(1.0, (x - cx) / (w / 2.0))),
                               max(-1.0, min(1.0, (y - cy) / (h / 2.0))))
                        obs["lead_aim"] = (x, y)
                        self.source = LEAD_ARM
            except Exception as exc:
                log_suppressed(logger, "lead_aim", exc)
                aim = None
        if (aim is not None) != self._aiming:
            self._aiming = aim is not None
            logger.debug("LEADAIM: %s", "lead (lead_px=%.0f%s)" % (
                raw, " cut to %.0f" % self._smoother.max_px if cut else "")
                if aim is not None else "marker")
        return aim

    def _count(self, arm: str, picture_ts: float, raw: float, cut: bool) -> None:
        if picture_ts == self._tally_ts:
            return
        self._tally_ts = picture_ts
        t = self._tally.setdefault(arm, [0, 0, deque(maxlen=5000)])
        t[0] += 1
        t[1] += bool(cut)
        t[2].append(raw)

    def new_round(self, note) -> None:
        """A round has started: draw ADR 247's arm, log it, and tag the round
        through `note(event, ts)` (None: no tag)."""
        arm = self.trial.new_round()
        if arm is None:
            return
        logger.info("LEADAIM TRIAL: round %d — %s arm (ADR 247, share %.2f)",
                    self.trial.rounds, arm, self.trial.share)
        if note is not None:
            try:
                note("lead_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "lead_aim_note", exc)

    def summary_lines(self) -> "list[str]":
        """The shutdown lines: the projection against the ring, and the lead aim by arm."""
        lines = []
        if self.misses:
            m = sorted(self.misses)
            lines.append(
                "TARGETPROJ: %d pictures with the ring: miss median %.0f px, %d within "
                "40 px, %d within 80 px" % (len(m), m[len(m) // 2],
                                            sum(1 for v in m if v <= 40),
                                            sum(1 for v in m if v <= 80)))
        if self.trial.rounds:
            parts = []
            for arm in (LEAD_ARM, MARKER_ARM):
                n, cut, raw = self._tally.get(arm, (0, 0, ()))
                med = sorted(raw)[len(raw) // 2] if raw else 0.0
                parts.append("%s arm %d pictures with a lead (median %.0f px, cut on %d)"
                             % (arm, n, med, cut))
            lines.append("LEADAIM: %d rounds drawn; %s; cut at %.0f px" % (
                self.trial.rounds, "; ".join(parts), self._smoother.max_px))
        return lines
