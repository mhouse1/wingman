"""Design 017 phase 5b: the golden paths in shadow.

On each tick of a resupply run with a position fix (Design 020), one `GOLDENPATH:` line names the
ring site the aircraft is heading for, the best golden path into it (pinned first, then by score;
`scripts/airspace-golden.py` writes them sorted), and how far the aircraft is from that path.
Nothing steers by it. It measures how often wingman already arrives on the best path's heading, and
how far off it flies when it does not, before a follower is built (Design 017, "Phase 5a").

A path's `side` is the sector of its heading over the 6 s before its re-arm (the direction of
travel, not where it came from): a path with side SW arrives from the north-east.

The golden-path file sits beside the arena's height map: `<key>-golden.json`, under the record's
arena key (`wingman.airspace.arena_keys`: variants that share a minimap texture share it, so Icebound
Snow reads Icebound's).
Standard library and numpy only: loaded once per arena, checked for a rebuild at most once a minute.
"""

from __future__ import annotations

import collections
import json
import logging
import math
import os
import time
from dataclasses import dataclass

import numpy as np

from .airspace import arena_keys

logger = logging.getLogger(__name__)

SECTORS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
APPROACH_S = 6.0            # the heading is the track over this long, as the paths' sides are
MIN_TRACK_M = 50.0          # a shorter track gives no heading
MAX_GAP_S = 4.5             # a longer gap between fixes starts the track again
HEADED_MAX_DEG = 45.0       # a ring is headed for when it lies within this of the heading
DALT_NEAR_M = 500.0         # dalt only this close to the path: farther off, the nearest point in plan
                            # flips between the path's low re-arm end and its high transit climb
                            # (2026-11-27 18:12, 1.4 to 2.1 km off: dalt -1529, -347, -1542, +343)
RELOAD_CHECK_S = 60.0       # how often a loaded file is checked for a rebuild


def heading_deg(x0: float, z0: float, x1: float, z1: float) -> float:
    """Compass heading of a step: 0 north (+z), 90 east (+x)."""
    return math.degrees(math.atan2(x1 - x0, z1 - z0)) % 360.0


def sector_of(heading: float) -> int:
    return int(((heading + 22.5) % 360.0) // 45.0)


def _angle_off(a: float, b: float) -> float:
    return abs((a - b + 180.0) % 360.0 - 180.0)


def golden_files(maps: "dict | None") -> dict:
    """Map name -> its arena's golden-path file, written beside the arena's own height map."""
    arena_of, height_of, _, _ = arena_keys(maps)
    return {name: os.path.join(os.path.dirname(height_of[key]), f"{key}-golden.json")
            for name, key in arena_of.items()}


def distance_to_path(x: float, z: float, pts: np.ndarray) -> "tuple[float, int]":
    """Horizontal distance from (x, z) to the polyline through pts (rows t, x, z, alt), and the
    index of the path point nearest the closest place on it."""
    if len(pts) == 1:
        return math.hypot(x - pts[0, 1], z - pts[0, 2]), 0
    a, b = pts[:-1, 1:3], pts[1:, 1:3]
    ab = b - a
    seg2 = np.maximum((ab ** 2).sum(axis=1), 1e-9)
    u = np.clip(((np.array([x, z]) - a) * ab).sum(axis=1) / seg2, 0.0, 1.0)
    near = a + ab * u[:, None]
    d = np.hypot(near[:, 0] - x, near[:, 1] - z)
    k = int(np.argmin(d))
    return float(d[k]), k + (1 if u[k] > 0.5 else 0)


@dataclass(frozen=True)
class GoldenArena:
    sites: tuple            # ((x, z), ...) by site index
    paths: tuple            # dicts: id, site, side, score, pinned, pts (rows t, x, z, alt)
    site_alts: tuple = ()   # by site index: the median altitude of its re-arms, None when the file
                            # predates it (ADR 206 D8, revised 2026-12-03)

    @classmethod
    def from_json(cls, data: dict) -> "GoldenArena":
        paths = []
        for p in data.get("paths") or []:
            wp = np.asarray(p.get("waypoints") or [], dtype=np.float64).reshape(-1, 4)
            if not len(wp) or p.get("site") is None:
                continue
            rearm = p.get("rearm")
            paths.append({"id": p.get("id"), "site": int(p["site"]), "side": p.get("side"),
                          "score": p.get("score"), "pinned": bool(p.get("pinned")), "pts": wp,
                          "rearm": (float(rearm[0]), float(rearm[1])) if rearm else None})
        raw = data.get("sites") or []
        sites = [(float(s[0]), float(s[1])) for s in raw]
        site_alts = tuple(float(s[2]) if len(s) > 2 and s[2] is not None else None for s in raw)
        if not sites:
            # A file written before the sites were saved in it: each site where its paths re-armed.
            at = collections.defaultdict(list)
            for p in data.get("paths") or []:
                if p.get("site") is not None and p.get("rearm"):
                    at[int(p["site"])].append(p["rearm"][:2])
            sites = [tuple(np.median(np.asarray(at[i], dtype=np.float64), axis=0)) if at.get(i)
                     else (math.nan, math.nan) for i in range(max(at, default=-1) + 1)]
        return cls(sites=tuple(sites), paths=tuple(paths), site_alts=site_alts)

    def site_alt(self, site: int) -> "float | None":
        """The ring's height from its own re-arms, None when the file does not carry it."""
        return self.site_alts[site] if 0 <= site < len(self.site_alts) else None

    def best_at(self, site: int) -> "dict | None":
        """The first path at this site in file order: pinned first, then the best score."""
        return next((p for p in self.paths if p["site"] == site), None)


@dataclass
class GoldenReading:
    ring: int
    ring_m: float
    ring_off_deg: "float | None"     # how far the ring lies off the heading; None with no heading
    heading: "str | None"            # the aircraft's own heading sector
    best: "dict | None"
    off_m: "float | None" = None     # horizontal distance from the best path
    dalt_m: "float | None" = None    # altitude above (+) or below the best path's nearest point,
                                     # within DALT_NEAR_M of the path only
    paths_at_ring: int = 0
    ring_xz: "tuple[float, float] | None" = None   # the ring site's position; not logged
    ring_paths: tuple = ()           # every path at the ring, best first (ADR 206 D7); not logged
    ring_alt: "float | None" = None  # the ring's height from its re-arms (ADR 206 D8); not logged

    def log_text(self, map_name: str) -> str:
        head = (f"map={map_name} ring={self.ring} ring_m={self.ring_m:.0f} "
                f"ring_off={'-' if self.ring_off_deg is None else f'{self.ring_off_deg:.0f}'} "
                f"heading={self.heading or '-'}")
        if self.best is None:
            return head + " best=none"
        b = self.best
        same = "-" if self.heading is None or b["side"] is None else ("yes" if self.heading == b["side"] else "no")
        score = "-" if b["score"] is None else f"{b['score']:.2f}"
        dalt = "-" if self.dalt_m is None else f"{self.dalt_m:+.0f}"
        return (head + f" best=#{b['id']} side={b['side'] or '-'} score={score}"
                + (" pinned" if b["pinned"] else "")
                + f" on_side={same} off_m={self.off_m:.0f} dalt={dalt} paths={self.paths_at_ring}")


class GoldenPaths:
    """The arenas' golden paths, looked up live (Design 017 phase 5b, shadow)."""

    def __init__(self, maps: "dict | None", enabled: bool = True):
        self.enabled = bool(enabled)
        self._file_of = golden_files(maps)
        self._loaded: dict = {}            # file -> (mtime, GoldenArena | None, checked at)
        self._track: collections.deque = collections.deque()
        self._track_map: "str | None" = None

    def arena(self, map_name: "str | None") -> "GoldenArena | None":
        path = self._file_of.get(map_name)
        if path is None:
            return None
        now = time.monotonic()
        held = self._loaded.get(path)
        if held is not None and now - held[2] < RELOAD_CHECK_S:
            return held[1]
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            self._loaded[path] = (None, None, now)
            return None
        if held is not None and held[0] == mtime:
            self._loaded[path] = (mtime, held[1], now)
            return held[1]
        try:
            with open(path) as fh:
                arena = GoldenArena.from_json(json.load(fh))
            logger.info("GOLDENPATH: loaded %d paths at %d ring sites for %s (Design 017)",
                        len(arena.paths), len(arena.sites), map_name)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("GOLDENPATH: could not read %s: %s", path, exc)
            arena = None
        self._loaded[path] = (mtime, arena, now)
        return arena

    def note_fix(self, map_name: str, t: float, x: float, z: float) -> None:
        """Keep the track that gives the heading. Fed on every fix, not only in resupply runs, so
        a run's first tick already has one."""
        if map_name != self._track_map or (self._track and t - self._track[-1][0] > MAX_GAP_S):
            self._track.clear()
            self._track_map = map_name
        self._track.append((t, x, z))
        while self._track and t - self._track[0][0] > APPROACH_S:
            self._track.popleft()

    def heading(self) -> "float | None":
        if len(self._track) < 2:
            return None
        (_, x0, z0), (_, x1, z1) = self._track[0], self._track[-1]
        if math.hypot(x1 - x0, z1 - z0) < MIN_TRACK_M:
            return None
        return heading_deg(x0, z0, x1, z1)

    def observe(self, map_name: str, x: float, z: float, alt: "float | None") -> "GoldenReading | None":
        """The ring headed for and the best path into it, from the fix just noted."""
        arena = self.arena(map_name)
        if arena is None or not arena.sites:
            return None
        hdg = self.heading()
        known = [(i, s) for i, s in enumerate(arena.sites) if not math.isnan(s[0])]
        if not known:
            return None
        dist = {i: math.hypot(s[0] - x, s[1] - z) for i, s in known}
        off = {} if hdg is None else {i: _angle_off(heading_deg(x, z, s[0], s[1]), hdg) for i, s in known}
        ahead = [i for i in dist if off.get(i, math.inf) <= HEADED_MAX_DEG]
        ring = min(ahead or dist, key=dist.get)
        best = arena.best_at(ring)
        ring_paths = tuple(p for p in arena.paths if p["site"] == ring)
        reading = GoldenReading(ring=ring, ring_m=dist[ring], ring_off_deg=off.get(ring),
                                heading=None if hdg is None else SECTORS[sector_of(hdg)], best=best,
                                paths_at_ring=len(ring_paths),
                                ring_xz=(float(arena.sites[ring][0]), float(arena.sites[ring][1])),
                                ring_paths=ring_paths, ring_alt=arena.site_alt(ring))
        if best is not None:
            reading.off_m, k = distance_to_path(x, z, best["pts"])
            if alt is not None and reading.off_m <= DALT_NEAR_M:
                reading.dalt_m = float(alt) - float(best["pts"][k, 3])
        return reading
