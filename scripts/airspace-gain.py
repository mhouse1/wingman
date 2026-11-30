"""Design 017 phase 5, offline: is choosing a ring and a side by the golden paths' scores worth flying?

Each day of resupply runs (the record's cache, airspace-record.py) is held out in turn, and scored
with side_scores (airspace-golden.py) built from the other days only, so no run vouches for itself.

- Calibration: the held-out runs, binned by the score of the side they came from. If the clean
  re-arm rate does not climb with the score, the scores mean nothing and a follower would not help.
- Gain: per run, the score of its own side against the best known side at its ring, and against
  the best ring within reach (no further from where the run began than its own ring plus
  REACH_EXTRA_M). Only sides and rings with MIN_RUNS runs on the other days count as known, so the
  best of many noisy cells cannot flatter the result. The gain is in expected clean re-arms per run.

Usage:
    uv run --active python scripts/airspace-gain.py
"""

from __future__ import annotations

import collections
import datetime as dt
import glob
import importlib.util
import math
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, ".."))

_spec = importlib.util.spec_from_file_location("airspace_golden", os.path.join(_HERE, "airspace-golden.py"))
gp = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("airspace_golden", gp)
_spec.loader.exec_module(gp)
ar = gp.ar

MIN_RUNS = 5               # a side or ring counts as known with this many runs on the other days
REACH_EXTRA_M = 2000.0     # a ring is within reach when no further than the run's own ring plus this
BINS = (0.0, 0.25, 0.40, 0.55, 1.01)


def day_of(t: float) -> str:
    return dt.datetime.fromtimestamp(t).strftime("%Y-%m-%d")


def known_counts(runs: list) -> "tuple[collections.Counter, collections.Counter]":
    sides = collections.Counter((r["arena"], r["site"], r["sector"]) for r in runs)
    sites = collections.Counter((r["arena"], r["site"]) for r in runs)
    return sides, sites


def _side_score(sc: dict, side_n, arena: str, site: int, sector: int) -> float:
    """A side's held-out score when it is known, else its ring's (or the arena's)."""
    if side_n[(arena, site, sector)] >= MIN_RUNS:
        return sc["side"][(site, sector)]
    return sc["site"].get(site, sc["arena"])


def _best_at(sc: dict, side_n, arena: str, site: int) -> "tuple[float, int | None]":
    """The best known side at a ring and its sector; the ring's score and None when no side is known."""
    known = [(sc["side"][(site, s)], s) for s in range(8) if side_n[(arena, site, s)] >= MIN_RUNS]
    return max(known) if known else (sc["site"].get(site, sc["arena"]), None)


def evaluate(runs: list, sites_of: dict) -> list:
    """Each run with its held-out scores: own side, best known side at its ring, best known ring in
    reach, and whether the run itself came from the best known side (best_side) and ring (best_ring)."""
    out = []
    for day in sorted({day_of(r["t"]) for r in runs}):
        train = [r for r in runs if day_of(r["t"]) != day]
        test = [r for r in runs if day_of(r["t"]) == day]
        side_n, site_n = known_counts(train)
        scores = {arena: gp.side_scores(train, arena) for arena in {r["arena"] for r in test}}
        for r in test:
            arena, sc = r["arena"], scores[r["arena"]]
            own = _side_score(sc, side_n, arena, r["site"], r["sector"])
            here, here_sector = _best_at(sc, side_n, arena, r["site"])
            same = max(own, here)
            reach, reach_site = same, r["site"]
            sites = sites_of.get(arena) or []
            sx, sz = r.get("start", (math.nan, math.nan))
            if sites and not math.isnan(sx):
                d_own = math.hypot(sites[r["site"]][0] - sx, sites[r["site"]][1] - sz)
                for i, s_ in enumerate(sites):
                    if site_n[(arena, i)] < MIN_RUNS or math.hypot(s_[0] - sx, s_[1] - sz) > d_own + REACH_EXTRA_M:
                        continue
                    best_i, _ = _best_at(sc, side_n, arena, i)
                    if best_i > reach:
                        reach, reach_site = best_i, i
            out.append(dict(r, held_out_score=own, same_site_best=same, reach_best=reach, day=day,
                            best_side=here_sector is not None and here_sector == r["sector"],
                            side_known=here_sector is not None,
                            best_ring=reach_site == r["site"]))
    return out


def realised(evaluated: list, key: str, among: str | None = None) -> "tuple[int, float, int, float]":
    """Clean re-arm rate of the held-out runs that did what the scores pick (key true) against the
    rest, optionally only among the runs where a choice was known (among true)."""
    sel = [r for r in evaluated if among is None or r[among]]
    yes = [r["outcome"] == "clean" for r in sel if r[key]]
    no = [r["outcome"] == "clean" for r in sel if not r[key]]
    return len(yes), _rate(yes), len(no), _rate(no)


def within_ring(evaluated: list) -> "tuple[float, float, float, float]":
    """The best-side runs' clean re-arms against what their rings' rates predict (Mantel-Haenszel
    over the rings that had runs from both their best known side and another): observed, expected,
    z and the common odds ratio. A ring that is easy anyway cannot flatter its best side here."""
    strata: dict = collections.defaultdict(lambda: [[0, 0], [0, 0]])
    for r in evaluated:
        if r["side_known"]:
            cell = strata[(r["arena"], r["site"])][int(r["best_side"])]
            cell[0] += r["outcome"] == "clean"
            cell[1] += 1
    obs = exp = var = num = den = 0.0
    for (c0, n0), (c1, n1) in strata.values():
        n, c = n0 + n1, c0 + c1
        if not (n0 and n1):
            continue
        obs += c1
        exp += n1 * c / n
        var += n1 * n0 * c * (n - c) / (n * n * (n - 1))
        num += c1 * (n0 - c0) / n
        den += c0 * (n1 - c1) / n
    z = (obs - exp) / math.sqrt(var) if var else math.nan
    return obs, exp, z, num / den if den else math.nan


def _rate(v: list) -> float:
    return sum(v) / len(v) if v else math.nan


def calibration(evaluated: list) -> list:
    """[(lo, hi, runs, clean rate)] by the held-out score of the run's own side."""
    rows = []
    for lo, hi in zip(BINS, BINS[1:], strict=False):
        sel = [r for r in evaluated if lo <= r["held_out_score"] < hi]
        clean = sum(r["outcome"] == "clean" for r in sel)
        rows.append((lo, hi, len(sel), clean / len(sel) if sel else math.nan))
    return rows


def main() -> int:
    arena_of, height_of, _ = ar.arenas_from_config("wingman/config.yaml")
    entries, _notes = ar.collect(sorted(glob.glob("logs/*.log")), arena_of,
                                 alias=ar.arena_aliases("wingman/config.yaml"))
    sites_of = {arena: gp.confirmed_sites(arena, entries) for arena in height_of}
    runs = gp.runs_from_entries(entries, sites_of)
    ev = evaluate(runs, sites_of)
    print(f"{len(ev)} resupply runs at a ring site on {len({r['day'] for r in ev})} days, each day scored from the others")
    print("calibration (held-out score of the run's own side -> clean re-arm rate):")
    for lo, hi, n, rate in calibration(ev):
        print(f"  {lo:.2f}-{min(hi, 1.0):.2f}: {n:4d} runs, clean {rate:.0%}" if n else f"  {lo:.2f}-{min(hi, 1.0):.2f}:    0 runs")
    n, y, m, x = realised(ev, "best_side", among="side_known")
    print(f"realised: runs from the best known side at their ring {n} clean {y:.0%}, from another side {m} clean {x:.0%}")
    obs, exp, z, odds = within_ring(ev)
    print(f"  within each ring: {obs:.0f} clean best-side runs against {exp:.1f} expected, z {z:.2f}, odds ratio {odds:.2f}")
    n, y, m, x = realised(ev, "best_ring")
    print(f"realised: runs to the best known ring in reach {n} clean {y:.0%}, to another ring {m} clean {x:.0%}")
    for arena in sorted({r["arena"] for r in ev}) + [None]:
        sel = [r for r in ev if arena is None or r["arena"] == arena]
        if not sel:
            continue
        clean = np.mean([r["outcome"] == "clean" for r in sel])
        own = np.mean([r["held_out_score"] for r in sel])
        same = np.mean([r["same_site_best"] for r in sel])
        reach = np.mean([r["reach_best"] for r in sel])
        print(f"{arena or 'ALL':15s} {len(sel):4d} runs  clean {clean:.0%}  | expected clean: own side {own:.2f}, "
              f"best side at its ring {same:.2f} (+{same - own:.2f}), best ring in reach {reach:.2f} (+{reach - own:.2f})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
