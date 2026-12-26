"""ADR 214: on a terrain warning, fly the way out that stays in known-good air, as a per-round trial.

The terrain service (Design 020) projects five manoeuvres through the map's own ground on a
warning tick, and ADR 174's `map` arm flies the one that stays clear longest. This module scores
the same manoeuvres, and holding course, by how much of each projected path lies in **known-good
air** (Design 017):

- **the free-airspace record**: a point its `AirspaceQuery` calls FREE, above a floor that two
  separate passes flew (`<arena>-airspace.npz`, built offline by `scripts/airspace-record.py`);
- **a golden path's corridor**: a cell within `golden_halfwidth_m` of a golden path (a flown run
  that re-armed cleanly, `<arena>-golden.json`), at or above the lowest altitude any pass flew in
  that cell. One pass is enough there: the path survived it.

Neither counts a point the map's mesh puts inside the ground.

Among the paths the mesh calls clear for the way-out horizon, holding course among them, the one
with the most seconds in known-good air is flown (ADR 214 D2). Ties go to the one that reaches
known-good air first, then to the earlier in the map arm's order: holding course, climb, left,
right, then the climbing turns. So a manoeuvre with as much known-good air as holding course, but
reached sooner, is flown. When holding course wins, nothing is flown. When no clear path reaches
`min_known_s` of known-good air, the escape flies what the map arm flies today (ADR 174): the
mesh's own way out, which is the climb when nothing beats holding course.

The escape is triggered by the measured warning (`ttc_y` or `ttc_m` at or under `warn_s`; before
88% of December's crashes, on about 14% of ticks with a fix) or by whatever would start the map
arm's own way out, so its arm never flies less than the map arm does. A manoeuvre holds the
airframe for `hold_s`: ADR 181's target hold and the operator's 2026-10-08 hand-back to an
objective in view both wait meanwhile (operator, 2026-12-08), then the chase takes it back.

Drawn per round: `escape` (probability `share`) flies it; `control` flies as before, ADR 174's
own draw included. Pure apart from loading each arena's two files once; no threads.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import time
from dataclasses import dataclass

import numpy as np

from .airspace import FREE, AirspaceQuery, AirspaceRecord, HeightMap, arena_keys
from .config_schema import schema_default
from .golden_path import GoldenArena, golden_files
from .terrain_service import hold_path
from .round_trial import RoundTrial
from .suppressed import log_suppressed

logger = logging.getLogger(__name__)

ESCAPE, CONTROL = "escape", "control"
HOLD = "hold"
# The way-out candidates as the map arm flies them (terrain_service._decide).
ACT_OF = {"climb": "climb", "left": "left", "left+climb": "left",
          "right": "right", "right+climb": "right"}


def _d(key: str):
    return schema_default(f"terrain_service.known_air.{key}")


class KnownAirTrial(RoundTrial):
    """ADR 214: `escape` flies the known-air way out this round, `control` flies as before."""

    def __init__(self, share: float, rng: "random.Random | None" = None) -> None:
        super().__init__(share, ESCAPE, CONTROL, label="terrain_service.known_air.share", rng=rng)


def corridor_mask(paths, origin: float, cell: float, n: int, halfwidth_m: float) -> np.ndarray:
    """Cells of an n x n grid within `halfwidth_m` of any golden path's polyline (rows t, x, z, alt)."""
    hit = np.zeros((n, n), dtype=bool)
    step = cell / 2.0
    for p in paths:
        pts = np.asarray(p["pts"], dtype=np.float64)
        if not len(pts):
            continue
        xs, zs = [pts[:1, 1]], [pts[:1, 2]]
        for a, b in zip(pts[:-1], pts[1:], strict=False):
            k = max(1, int(math.ceil(math.hypot(b[1] - a[1], b[2] - a[2]) / step)))
            u = np.arange(1, k + 1) / k
            xs.append(a[1] + (b[1] - a[1]) * u)
            zs.append(a[2] + (b[2] - a[2]) * u)
        x, z = np.concatenate(xs), np.concatenate(zs)
        i = np.floor((z - origin) / cell).astype(np.int64)
        j = np.floor((x - origin) / cell).astype(np.int64)
        on = (i >= 0) & (i < n) & (j >= 0) & (j < n)
        hit[i[on], j[on]] = True
    r = int(math.ceil(halfwidth_m / cell)) if halfwidth_m > 0 else 0
    if r == 0:
        return hit
    pad = np.pad(hit, r)
    out = np.zeros_like(hit)
    for di in range(-r, r + 1):
        for dj in range(-r, r + 1):
            if math.hypot(max(abs(di) - 0.5, 0.0), max(abs(dj) - 0.5, 0.0)) * cell > halfwidth_m:
                continue
            out |= pad[r + di:r + di + n, r + dj:r + dj + n]
    return out


@dataclass
class _Arena:
    query: "AirspaceQuery | None"
    floor: "np.ndarray | None"       # the record's one-pass floor
    corridor: "np.ndarray | None"    # golden-path corridor cells
    height: "HeightMap | None"
    origin: float = 0.0
    cell: float = 64.0
    n: int = 0


class KnownAir:
    """Which points of a projected path lie in known-good air, per arena (loaded on first use)."""

    def __init__(self, maps: "dict | None", golden_halfwidth_m: float, margin_up_m: float = 50.0):
        self._maps = dict(maps or {})
        self._halfwidth = float(golden_halfwidth_m)
        self._margin_up = float(margin_up_m)
        self._arena_of, self._height_of, _, _ = arena_keys(self._maps)
        self._golden_of = golden_files(self._maps)
        self._arenas: dict = {}

    def _load(self, map_name: str) -> "_Arena | None":
        key = self._arena_of.get(map_name)
        if key is None:
            return None
        if key in self._arenas:
            return self._arenas[key]
        arena = None
        try:
            height_path = self._height_of[key]
            record_path = os.path.join(os.path.dirname(height_path), f"{key}-airspace.npz")
            height = HeightMap.load(height_path) if os.path.exists(height_path) else None
            record = AirspaceRecord.load(record_path) if os.path.exists(record_path) else None
            golden = None
            gpath = self._golden_of.get(map_name)
            if gpath and os.path.exists(gpath):
                with open(gpath, encoding="utf-8") as fh:
                    golden = GoldenArena.from_json(json.load(fh))
            if record is not None:
                corridor = (corridor_mask(golden.paths, record.origin, record.cell, record.n,
                                          self._halfwidth) if golden is not None else None)
                arena = _Arena(AirspaceQuery(record, height, margin_up=self._margin_up),
                               np.asarray(record.floor, dtype=np.float64), corridor, height,
                               record.origin, record.cell, record.n)
            logger.info("KNOWN AIR: %s (%s): record %s, %d golden paths (ADR 214)", map_name, key,
                        "loaded" if record is not None else "missing",
                        0 if golden is None else len(golden.paths))
        except Exception as exc:     # a bad file leaves the arena with no known air
            logger.warning("KNOWN AIR: %s: could not load the record or golden paths: %s",
                           map_name, exc)
            arena = None
        self._arenas[key] = arena
        return arena

    def known(self, map_name: str, pts: np.ndarray) -> np.ndarray:
        """For each row (s, x, z, height): whether the point is in known-good air."""
        pts = np.asarray(pts, dtype=np.float64).reshape(-1, 4)
        if not len(pts):
            return np.zeros(0, dtype=bool)
        arena = self._load(map_name)
        if arena is None or arena.query is None:
            return np.zeros(len(pts), dtype=bool)
        x, z, h = pts[:, 1], pts[:, 2], pts[:, 3]
        good = arena.query.points(x, z, h) == FREE
        if arena.corridor is not None:
            i = np.floor((z - arena.origin) / arena.cell).astype(np.int64)
            j = np.floor((x - arena.origin) / arena.cell).astype(np.int64)
            on = (i >= 0) & (i < arena.n) & (j >= 0) & (j < arena.n)
            ii, jj = np.where(on, i, 0), np.where(on, j, 0)
            floor = np.where(on, arena.floor[ii, jj], np.nan)
            with np.errstate(invalid="ignore"):
                lane = on & arena.corridor[ii, jj] & np.isfinite(floor) & (h >= floor + self._margin_up)
            if arena.height is not None:
                lane &= ~arena.height.inside(x, z, h, tol=0.0)
            good |= lane
        return good

    def path_check(self, map_name: str, pts: np.ndarray) -> "PathCheck | None":
        """ADR 242: how much of a projected path is known-good air, where it first leaves it, and
        its lowest height above the height map's top surface. None with no record for the map or
        no points."""
        pts = np.asarray(pts, dtype=np.float64).reshape(-1, 4)
        arena = self._load(map_name)
        if arena is None or arena.query is None or not len(pts):
            return None
        good = self.known(map_name, pts)
        step = float(pts[0, 0]) if pts[0, 0] > 0 else 0.1
        out = np.flatnonzero(~good)
        low = None
        if arena.height is not None:
            low = float(np.min(pts[:, 3] - arena.height.ground(pts[:, 1], pts[:, 2])))
        return PathCheck(float(good.sum()) * step, float(len(pts)) * step,
                         float(pts[int(out[0]), 0]) if len(out) else None, low)

    def seconds(self, map_name: str, pts: np.ndarray) -> "tuple[float, float | None]":
        """(seconds of the path in known-good air, seconds until its first known-good point)."""
        pts = np.asarray(pts, dtype=np.float64).reshape(-1, 4)
        good = self.known(map_name, pts)
        if not good.any():
            return 0.0, None
        step = float(pts[0, 0]) if len(pts) and pts[0, 0] > 0 else 0.1
        return float(good.sum()) * step, float(pts[int(np.argmax(good)), 0])


@dataclass(frozen=True)
class PathCheck:
    """ADR 242: one projected path against known-good air."""
    known_s: float
    total_s: float
    leaves_s: "float | None"       # the first point outside known-good air; None = all known
    low_agl_m: "float | None"      # lowest height over the height map's top; None = no map

    def log_text(self, impact: "float | None") -> str:
        return "hold=%s known=%.1f/%.1fs leaves=%s low_agl=%s" % (
            "clear" if impact is None else f"{impact:.1f}s", self.known_s, self.total_s,
            "-" if self.leaves_s is None else f"{self.leaves_s:.1f}s",
            "-" if self.low_agl_m is None else f"{self.low_agl_m:.0f}")


@dataclass(frozen=True)
class Candidate:
    name: str
    impact: "float | None"      # seconds until the mesh's ground, None when clear
    known_s: float
    first_s: "float | None"

    def text(self) -> str:
        imp = "clear" if self.impact is None else f"{self.impact:.1f}s"
        first = "-" if self.first_s is None else f"{self.first_s:.1f}s"
        return f"{self.name}={imp}/{self.known_s:.1f}s/{first}"


@dataclass(frozen=True)
class EscapeDecision:
    act: "str | None"            # "climb", "left", "right", or None (fly nothing)
    choice: str                  # the candidate chosen, or "fallback"
    why: str
    candidates: tuple = ()

    def log_text(self) -> str:
        return (f"act={self.act or '-'} choice={self.choice} why={self.why} "
                + " ".join(c.text() for c in self.candidates))


def choose(cands, fallback: "str | None", min_known_s: float) -> EscapeDecision:
    """The way out into known-good air (module docstring). `cands` in the map arm's order, holding
    course first; `fallback` is the map arm's own act for this tick."""
    cands = tuple(cands)
    eligible = [(k, c) for k, c in enumerate(cands)
                if c.impact is None and c.known_s >= min_known_s]
    if not eligible:
        return EscapeDecision(fallback, "fallback",
                              "no clear way out reaches known-good air", cands)
    k, best = max(eligible, key=lambda kc: (kc[1].known_s,
                                            -(kc[1].first_s if kc[1].first_s is not None else 1e9),
                                            -kc[0]))
    if best.name == HOLD:
        return EscapeDecision(None, HOLD, "holding course stays in known-good air", cands)
    return EscapeDecision(ACT_OF.get(best.name), best.name,
                          f"{best.known_s:.1f}s in known-good air", cands)


class TerrainEscape:
    """ADR 214: the trial, the warning, the choice and the airframe hold."""

    def __init__(self, cfg: "dict | None", maps: "dict | None",
                 rng: "random.Random | None" = None):
        cfg = cfg or {}

        def get(key):
            return cfg.get(key, _d(key))
        self.trial = KnownAirTrial(float(get("share")), rng=rng)
        self.warn_s = float(get("warn_s"))
        self.min_known_s = float(get("min_known_s"))
        self.hold_s = float(get("hold_s"))
        self.known = KnownAir(maps, float(get("golden_halfwidth_m")))
        self.shadow_hold = bool(get("shadow_hold"))
        self.decisions = 0

    @property
    def enabled(self) -> bool:
        return self.trial.enabled

    @property
    def arm(self) -> "str | None":
        return self.trial.arm

    def new_round(self) -> "str | None":
        return self.trial.new_round()

    def flies(self) -> bool:
        return self.trial.arm == ESCAPE

    def warning(self, reading) -> bool:
        """The measured warning: either time to impact at or under warn_s, outside the ground."""
        if reading is None or getattr(reading, "inside_ground", False):
            return False
        return any(v is not None and v <= self.warn_s
                   for v in (getattr(reading, "ttc_y", None), getattr(reading, "ttc_m", None)))

    def decide(self, map_name: str, paths: "dict | None", fallback: "str | None") -> EscapeDecision:
        """`paths`: the terrain service's projected manoeuvres, name -> (impact, rows s, x, z,
        height), holding course first. None (no fresh fix with a ground speed) flies the fallback."""
        if not paths:
            return EscapeDecision(fallback, "fallback", "no projected paths", ())
        cands = []
        for name, (impact, pts) in paths.items():
            known_s, first_s = self.known.seconds(map_name, pts)
            cands.append(Candidate(name, impact, known_s, first_s))
        self.decisions += 1
        return choose(cands, fallback, self.min_known_s)


def log_low_air(terrain, escape, map_name, altitude, altitude_rate) -> None:
    """ADR 242 (shadow): holding course for the way-out horizon from this fix, scored against
    known-good air, as a `LOWAIR:` line after the tick's TERRAIN: line. Steers nothing. Joined
    offline to the chase's emergency climbs and to crashes. Never costs the tick its act."""
    if escape is None or not getattr(escape, "shadow_hold", False):
        return
    try:
        hold = hold_path(terrain, altitude, altitude_rate, time.time())
        if hold is None:
            return
        impact, pts = hold
        check = escape.known.path_check(map_name, pts)
        if check is not None:
            logger.debug("LOWAIR: %s", check.log_text(impact))
    except Exception as exc:
        log_suppressed(logger, "low_air_shadow", exc)


def escape_act(ctrl, terrain, escape, map_name, reading, altitude, altitude_rate) -> "str | None":
    """ADR 214: in an `escape` round the known-air way out replaces the map arm's own. It
    decides on the measured warning, or wherever the map arm would act, and falls back to the
    map arm's act. A manoeuvre holds the airframe from the chase for `hold_s`. Moved out of
    BehaviorTreeHandler on 2026-12-11 to make ADR 229 room for ADR 232."""
    fallback = terrain.map_act(reading)
    if not escape.warning(reading) and fallback is None:
        return None
    now = time.time()
    try:
        decision = escape.decide(map_name, terrain.escape_paths(altitude, altitude_rate, now),
                                 fallback)
    except Exception as exc:
        # CR-020-06: D1, the escape never flies less than the map arm. A scoring that fails
        # (a record whose arrays disagree in shape) flies the map arm's act, with its hold.
        log_suppressed(logger, "terrain_escape", exc)
        decision = EscapeDecision(fallback, "fallback", f"scoring failed ({exc!r})")
    act = decision.act
    # The hold before the climb request: the pursuit's thread starts the climb on
    # climb_wanted, and the objective hold-off reads the hold at that moment.
    if act is not None:
        hold = getattr(ctrl, "hold_terrain_escape", None)
        if hold is not None:
            hold(now + escape.hold_s)
    terrain.note_act(act)
    (logger.info if act is not None else logger.debug)("ESCAPE: %s (ADR 214)",
                                                      decision.log_text())
    return act
