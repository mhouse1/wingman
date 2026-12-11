"""Design 017 phase 4: golden paths from the re-arms on record, accepted automatically and scored.

A candidate is one life's flight through a ring site: its accepted samples from 30 s before the
re-arm point to 15 s after. The re-arm point is the last fix 3 to 6 s before ``RESUPPLY: confirmed
ammo`` (airspace-record.py), or a hand-flown re-arm found from the missile count. It is kept when:

- no crash (a death with no kill card) came within 30 s after the re-arm;
- every waypoint leaves a way out: from it, Design 020's climb (a 22 deg/s pull to 50 deg after
  0.5 s, terrain_service.fly_candidate), flown at the waypoint's speed and heading, reaches the
  arena's transit altitude without meeting the mesh;
- it is a path to follow: at least MIN_WAYPOINTS waypoints and no gap over MAX_GAP_S (4.5 s, two
  missed ticks);
- a hand-flown re-arm away from any ring site wingman confirmed is kept but marked `unconfirmed`
  (a rack switch moves the missile count too), unless it is `held`: confirmed on one rack by
  HandRearmWatch (wingman/resupply.py, logs from 2026-12-01). A held one counts toward ring sites
  as wingman's own does.

Operator, 2026-11-27: every candidate is accepted automatically, and "paths with more likely deaths
are less golden". Each gets a score: the chance of a clean re-arm when its ring site is approached
from its side (one of eight 45 deg sectors), over every resupply run on record that reached the
site. A crash counts whole against a side, an enemy's kill half. The arena anchors each site and a
site each side (PRIOR_RUNS), so a thin side takes its site's score (side_scores). The follower takes
the best-scoring path into a ring; the operator's accept now pins a path, preferred whatever its
score.

Not applied yet: "no terrain warning within 30 s" (the record's cache does not hold warnings). The
transit altitude is the arena's highest mesh ground within the 10 km ring plus 50 m.

Writes ``<arena>-golden-candidates.json`` (every cut, with its verdict) and ``<arena>-golden.json``
(the golden paths, pinned first, then best score first) beside the record; export_scene.py draws them.

Usage:
    uv run --active python scripts/airspace-golden.py
    uv run --active python scripts/airspace-golden.py --accept crimson-canyon:3     # pin a path
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import glob
import importlib.util
import json
import math
import os
import sys

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, ".."))

from wingman.airspace import HeightMap  # noqa: E402
from wingman.terrain_service import WAY_OUT_CANDIDATES, fly_candidate  # noqa: E402
from wingman.config_schema import schema_default  # noqa: E402

_spec = importlib.util.spec_from_file_location("airspace_record", os.path.join(_HERE, "airspace-record.py"))
ar = importlib.util.module_from_spec(_spec)
sys.modules["airspace_record"] = ar
_spec.loader.exec_module(ar)

BEFORE_S, AFTER_S = 30.0, 15.0     # the cut around the re-arm point
CRASH_AFTER_S = 30.0               # no crash this soon after
MIN_WAYPOINTS = 8
MAX_GAP_S = 4.5                    # two missed ticks; a follower bridges that
TRANSIT_MARGIN_M = 50.0
CLIMB_PULL_DEG_S, CLIMB_MAX_DEG, CLIMB_REACTION_S = 22.0, 50.0, 0.5   # Design 020's "climb" way out
SITE_WITHIN_M = 1200.0             # re-arms this close are one ring site (resupply_runs.py)


def transit_altitude(height: HeightMap, radius_m: float = 10000.0) -> float:
    c = height.origin + (np.arange(height.n) + 0.5) * height.cell
    xx, zz = np.meshgrid(c, c)
    inside = np.hypot(xx, zz) <= radius_m
    return float(height.top[inside].max()) + TRANSIT_MARGIN_M


def ring_sites(rearms: list) -> list:
    """[(x, z, alt, count)] clustered within SITE_WITHIN_M, two re-arms at least."""
    clusters = []
    for r in rearms:
        for c in clusters:
            if math.hypot(r[1] - c[0][1], r[2] - c[0][2]) < SITE_WITHIN_M:
                c.append(r)
                break
        else:
            clusters.append([r])
    return [(float(np.median([r[1] for r in c])), float(np.median([r[2] for r in c])),
             float(np.median([r[3] for r in c])), len(c)) for c in clusters if len(c) >= 2]


# ---- how a ring site's approaches have ended, by the side they came in on --------------------
# A side is the sector of the approach's heading (its direction of travel), so side SW arrives from
# the north-east.
# Operator, 2026-11-27: "accept golden paths automatically ... rejecting those that result in a
# crash and assign points: paths with more likely deaths are less golden". A path's score is the
# chance of a clean re-arm when a ring site is approached from its side, counted over every
# resupply run on record (2026-11-26: the Stormbreak stack's ring was a wall from the north and an
# easy pass from the east).
SECTORS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
APPROACH_S = 6.0          # the approach's heading: the track over this long before its closest point
SITE_REACH_M = 1500.0     # a run counts at a site when it came this close
AFTER_REARM_S = 30.0      # a re-arm is clean when no death follows within this
KILLED_WEIGHT = 0.5       # an enemy's kill counts half against a side; a crash counts whole


def heading_deg(x0: float, z0: float, x1: float, z1: float) -> float:
    """Compass heading of a step: 0 north (+z), 90 east (+x)."""
    return math.degrees(math.atan2(x1 - x0, z1 - z0)) % 360.0


def sector_of(heading: float) -> int:
    return int(((heading + 22.5) % 360.0) // 45.0)


def approach_sector(points: np.ndarray, t_end: float) -> "int | None":
    """The sector of the track over APPROACH_S up to t_end; points are rows of t, x, z."""
    sel = points[(points[:, 0] >= t_end - APPROACH_S) & (points[:, 0] <= t_end)]
    if len(sel) < 2 or math.hypot(sel[-1, 1] - sel[0, 1], sel[-1, 2] - sel[0, 2]) < 50.0:
        return None
    return sector_of(heading_deg(sel[0, 1], sel[0, 2], sel[-1, 1], sel[-1, 2]))


def runs_from_entries(entries: list, sites_of: dict) -> list:
    """Each cached resupply run that reached a ring site: its arena, site, approach sector and
    outcome (airspace-record.py caches the runs with their log, so a pruned log's still count)."""
    out = []
    for name, entry in entries:
        for arena, d in entry["arenas"].items():
            sites = sites_of.get(arena) or []
            runs, track = d.get("runs", np.zeros((0, 3))), d.get("run_track", np.zeros((0, 4)))
            if not sites or not len(runs):
                continue
            for k, (t0, _t_stop, code) in enumerate(runs):
                pts = track[track[:, 0] == k][:, 1:4]
                if not len(pts):
                    continue
                dist = np.array([[math.hypot(p[1] - s_[0], p[2] - s_[1]) for s_ in sites] for p in pts])
                i, site = np.unravel_index(np.argmin(dist), dist.shape)
                if dist[i, site] > SITE_REACH_M:
                    continue
                sector = approach_sector(pts, pts[i, 0])
                if sector is None:
                    continue
                out.append({"arena": arena, "site": int(site), "sector": sector,
                            "outcome": ar.RUN_OUTCOMES[int(code)], "t": float(t0), "log": name,
                            "start": (float(pts[0, 1]), float(pts[0, 2]))})
    return out


def run_outcomes(log: str, arena_of: dict, sites_of: dict) -> list:
    """runs_from_entries for one log read now (no cache)."""
    entry = ar.extract_log(log, arena_of)
    return runs_from_entries([(os.path.basename(log), entry)], sites_of) if entry else []


PRIOR_RUNS = 4.0          # a level's evidence is pulled toward the level above by this many runs


def _tally(runs: list) -> "tuple[float, float]":
    good = sum(1.0 for r in runs if r["outcome"] == "clean")
    bad = sum(1.0 if r["outcome"] == "crash" else KILLED_WEIGHT for r in runs if r["outcome"] != "clean")
    return good, good + bad


def side_scores(runs: list, arena: str) -> dict:
    """The chance of a clean re-arm, in layers: the arena's runs anchor each site's, a site's anchor
    each of its sides' (PRIOR_RUNS of weight each time), so a side with few runs takes its site's
    score. Measured 2026-11-27 over 734 runs: sites differ most (crashes 7% to 58%); the side changed
    the crash rate beyond chance at 3 of 14 sites, not at the three busiest."""
    mine = [r for r in runs if r["arena"] == arena]
    g, n = _tally(mine)
    arena_p = (g + 1.0) / (n + 2.0)
    site_p, side_p, counts = {}, {}, {}
    for site in {r["site"] for r in mine}:
        at = [r for r in mine if r["site"] == site]
        g, n = _tally(at)
        site_p[site] = (g + PRIOR_RUNS * arena_p) / (n + PRIOR_RUNS)
        for sector in {r["sector"] for r in at}:
            side = [r for r in at if r["sector"] == sector]
            g, n = _tally(side)
            side_p[(site, sector)] = (g + PRIOR_RUNS * site_p[site]) / (n + PRIOR_RUNS)
            counts[(site, sector)] = {k: sum(1 for r in side if r["outcome"] == k) for k in ("clean", "crash", "killed")}
    return {"arena": arena_p, "site": site_p, "side": side_p, "counts": counts}


def score_path(row: dict, scores: dict) -> None:
    """Give a candidate its side of its ring site and the score of that side."""
    wp = np.array(row["waypoints"], dtype=np.float64).reshape(-1, 4)
    sector = approach_sector(wp[:, :3], row["t"]) if len(wp) else None
    site = row.get("site") if row.get("site_m", math.inf) <= SITE_REACH_M else None
    row["side"] = SECTORS[sector] if sector is not None else None
    if site is not None and sector is not None and (site, sector) in scores["side"]:
        row["score"] = round(scores["side"][(site, sector)], 3)
        row["evidence"] = scores["counts"][(site, sector)]
    elif site is not None and site in scores["site"]:
        row["score"] = round(scores["site"][site], 3)
    else:
        row["score"] = round(scores["arena"], 3)
    row["site_score"] = round(scores["site"].get(site, scores["arena"]), 3)


def confirmed_sites(arena: str, entries: list) -> list:
    """Ring sites from the re-arms wingman confirmed itself, and the hand-flown ones its hand re-arm
    watch confirmed. Any other hand-flown one may be a rack switch (2026-12-01 03:46, Crimson Canyon: the
    operator's two re-arms at a ring wingman had confirmed once never made it a site)."""
    rearms = [r for _, e in entries for r in e["arenas"].get(arena, {}).get("rearms", [])]
    return ring_sites([r for r in rearms if len(r) < 5 or not r[4] or (len(r) > 5 and r[5])])


def write_golden(path: str, arena: str, rows: list, sites: "list | None" = None) -> list:
    """Every candidate is a golden path, best score first (operator, 2026-11-27: accept them
    automatically). A path the operator pinned stays pinned across rebuilds. The ring sites go
    with them, so wingman's GOLDENPATH: shadow (wingman/golden_path.py) can tell which ring a run
    heads for, each as [x, z, alt]: alt is the median altitude of the site's re-arms, the ring's
    height for the ADR 206 D8 ring return (revised 2026-12-03).

    The file is written whole to a temporary file, then renamed over `path` (CR-020-07): the
    ADR 202 loop rebuilds it while the next session starts, and that session reads it."""
    pinned = set()
    if os.path.exists(path):
        with open(path) as fh:
            pinned = {(p["log"], p["t"]) for p in json.load(fh)["paths"] if p.get("pinned") or p.get("accepted")}
    paths = [dict(r, pinned=(r["log"], r["t"]) in pinned) for r in rows if r["verdict"] == "candidate"]
    paths.sort(key=lambda p: (not p["pinned"], -p.get("score", 0.0)))
    tmp = f"{path}.tmp"
    with open(tmp, "w") as fh:
        json.dump({"arena": arena, "auto": True, "updated": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
                   "sites": [list(s_[:3]) for s_ in sites or []], "paths": paths}, fh)
    os.replace(tmp, path)
    return paths


def sector_test(runs: list, trials: int = 2000, seed: int = 0) -> "float | None":
    """Permutation p-value that crash rates differ by sector at one site (a chi-square statistic,
    outcomes shuffled across the site's runs). None with fewer than two sectors."""
    secs = np.array([r["sector"] for r in runs])
    bad = np.array([r["outcome"] == "crash" for r in runs], dtype=float)
    if len(set(secs.tolist())) < 2 or bad.sum() == 0 or bad.sum() == len(bad):
        return None

    def stat(b):
        p = b.mean()
        return sum((secs == s).sum() * (b[secs == s].mean() - p) ** 2 for s in set(secs.tolist())) / (p * (1 - p))
    observed = stat(bad)
    rng = np.random.default_rng(seed)
    return float(np.mean([stat(rng.permutation(bad)) >= observed for _ in range(trials)]))


def way_out(height: HeightMap, wp: np.ndarray, transit: float) -> "list[int]":
    """Indexes of the waypoints whose climb meets the mesh before the transit altitude."""
    bad = []
    for k in range(len(wp)):
        a, b = max(k - 1, 0), min(k + 1, len(wp) - 1)
        dt_ = wp[b, 0] - wp[a, 0]
        if dt_ <= 0:
            continue
        vx, vz = (wp[b, 1] - wp[a, 1]) / dt_, (wp[b, 2] - wp[a, 2]) / dt_
        vy = (wp[b, 3] - wp[a, 3]) / dt_
        speed = max(math.hypot(vx, vz, vy), 60.0)
        if math.hypot(vx, vz) < 1.0:
            continue
        climb_needed = max(transit - wp[k, 3], 0.0)
        horizon = min(30.0, CLIMB_REACTION_S + 2.5 + climb_needed / (speed * math.sin(math.radians(CLIMB_MAX_DEG))))
        hit = fly_candidate(height, wp[k, 1], wp[k, 2], vx, vz, wp[k, 3], vy, 0.0, CLIMB_PULL_DEG_S, horizon,
                            reaction_s=CLIMB_REACTION_S, max_path_deg=CLIMB_MAX_DEG)
        if hit is not None:
            bad.append(k)
    return bad


def way_out_any(height: HeightMap, wp: np.ndarray, horizon: "float | None" = None) -> "list[int]":
    """Indexes of the waypoints from which none of Design 020's way-out manoeuvres (climb, a turn
    either way, or a turn with a climb: WAY_OUT_CANDIDATES) stays off the mesh for `horizon`
    (terrain_service.way_out_horizon_s, 5 s). Low in a canyon the way out is often a turn; the
    climb-only rule rejects such a pass however it was flown."""
    horizon = float(schema_default("terrain_service.way_out_horizon_s")) if horizon is None else horizon
    bad = []
    for k in range(len(wp)):
        a, b = max(k - 1, 0), min(k + 1, len(wp) - 1)
        dt_ = wp[b, 0] - wp[a, 0]
        if dt_ <= 0:
            continue
        vx, vz = (wp[b, 1] - wp[a, 1]) / dt_, (wp[b, 2] - wp[a, 2]) / dt_
        vy = (wp[b, 3] - wp[a, 3]) / dt_
        if math.hypot(vx, vz) < 1.0:
            continue
        clear = any(fly_candidate(height, wp[k, 1], wp[k, 2], vx, vz, wp[k, 3], vy, turn, pull, horizon,
                                  reaction_s=react, level_deg_s=level) is None
                    for _, turn, pull, level, react in WAY_OUT_CANDIDATES)
        if not clear:
            bad.append(k)
    return bad


def cut(d: dict, rearm: np.ndarray):
    """The waypoints (t, x, z, alt) of the re-arm's life around it, or None without a life."""
    s = d["samples"]
    if not len(s):
        return None
    near = np.argmin(np.abs(s[:, 0] - rearm[0]))
    if abs(s[near, 0] - rearm[0]) > 2.0:
        return None
    life = s[near, 4]
    sel = (s[:, 4] == life) & (s[:, 0] >= rearm[0] - BEFORE_S) & (s[:, 0] <= rearm[0] + AFTER_S)
    wp = s[sel][:, :4]
    return wp[np.argsort(wp[:, 0])], bool(s[sel][:, 5].any())


def candidates_for(arena: str, entries: list, height: HeightMap, rule: str = "climb",
                   sites: "list | None" = None) -> "tuple[list, float, list]":
    transit = transit_altitude(height)
    # Ring sites from re-arms wingman confirmed itself. A re-arm found by hand from the missile
    # count can be a rack switch, so it counts only at a site those mark (rings sit at fixed sites).
    if sites is None:
        sites = confirmed_sites(arena, entries)
    out = []
    for name, e in entries:
        d = e["arenas"].get(arena)
        if not d:
            continue
        for r in d["rearms"]:
            got = cut(d, r)
            row = {"log": name, "t": float(r[0]), "when": dt.datetime.fromtimestamp(r[0]).strftime("%Y-%m-%d %H:%M:%S"),
                   "rearm": [float(r[1]), float(r[2]), float(r[3])]}
            if sites:
                site = min(range(len(sites)), key=lambda i: math.hypot(sites[i][0] - r[1], sites[i][1] - r[2]))
                row["site"] = site
                row["site_m"] = round(math.hypot(sites[site][0] - r[1], sites[site][1] - r[2]))
            reasons = []          # (category, detail)
            by_hand = len(r) > 4 and bool(r[4])
            held = len(r) > 5 and bool(r[5])
            # A re-arm found by hand from the missile count can be a rack switch. Away from any site
            # wingman confirmed, it stays a candidate but is marked: the operator accepts every
            # golden path, and checks the replay first. On a map with no confirmed site yet the
            # operator's pass is the only way to learn the ring (Stormbreak, 2026-11-26 21:20: the
            # operator's level pass across the stack re-armed where wingman's dive met the wall).
            row["unconfirmed"] = bool(by_hand and not held
                                      and (not sites or row.get("site_m", math.inf) > SITE_WITHIN_M))
            if got is None:
                reasons.append(("no life", "no accepted sample within 2 s of the re-arm"))
                wp, manual = np.zeros((0, 4)), False
            else:
                wp, manual = got
                # The record's own rule: a waypoint more than 30 m inside the mesh is a fault in the
                # fix or the altitude, not flown air.
                if len(wp):
                    inside = height.inside(wp[:, 1], wp[:, 2], wp[:, 3])
                    row["dropped_inside"] = int(inside.sum())
                    wp = wp[~inside]
            row["manual"] = manual or by_hand
            crashes = d["crashes"]
            if len(crashes) and np.any((crashes[:, 0] > r[0]) & (crashes[:, 0] <= r[0] + CRASH_AFTER_S)):
                reasons.append(("crash", "a crash within 30 s"))
            if got is not None and len(wp) < MIN_WAYPOINTS:
                reasons.append(("too short", f"{len(wp)} waypoints"))
            elif len(wp) >= 2 and np.diff(wp[:, 0]).max() > MAX_GAP_S:
                reasons.append(("gap", f"a {np.diff(wp[:, 0]).max():.1f} s gap"))
            if len(wp) >= 2:
                bad = way_out(height, wp, transit) if rule == "climb" else way_out_any(height, wp)
                if bad:
                    reasons.append(("no way out", f"no way out from {len(bad)} of {len(wp)} waypoints"))
                over = wp[:, 3] - height.ground(wp[:, 1], wp[:, 2])
                row["lowest_over_ground_m"] = round(float(over.min()))
                row["lowest_alt_m"] = round(float(wp[:, 3].min()))
            row["waypoints"] = [[round(float(v), 2) for v in w] for w in wp]
            row["verdict"] = "candidate" if not reasons else "rejected"
            row["reasons"] = [detail for _, detail in reasons]
            row["reject"] = [category for category, _ in reasons]
            out.append(row)
    out.sort(key=lambda r: r["t"])
    for i, row in enumerate(out):
        row["id"] = i
    return out, transit, sites


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", default="wingman/config.yaml")
    ap.add_argument("--accept", nargs="*", default=[], help="ARENA:ID of golden paths to pin (preferred whatever their score)")
    ap.add_argument("--show", type=int, default=12, help="candidates to list per arena")
    args = ap.parse_args(argv)
    arena_of, height_of, _ = ar.arenas_from_config(args.config)
    entries, _ = ar.collect(sorted(glob.glob("logs/*.log")) + (["wingman.log"] if os.path.exists("wingman.log") else []),
                            arena_of, alias=ar.arena_aliases(args.config))
    accept = collections.defaultdict(set)
    for item in args.accept:
        arena, _, ident = item.partition(":")
        accept[arena].add(int(ident))
    sites_of = {arena: confirmed_sites(arena, entries) for arena in height_of}
    runs = runs_from_entries(entries, sites_of)          # from the cache: pruned logs' runs count
    for arena in sorted(height_of):
        height = HeightMap.load(height_of[arena])
        rows, transit, sites = candidates_for(arena, entries, height, sites=sites_of[arena])
        scores = side_scores(runs, arena)
        for r in rows:
            if r["verdict"] == "candidate":
                score_path(r, scores)
        folder = os.path.dirname(height_of[arena])
        with open(os.path.join(folder, f"{arena}-golden-candidates.json"), "w") as fh:
            json.dump({"arena": arena, "transit_alt_m": transit, "sites": sites, "paths": rows,
                       "site_scores": {str(k): round(v, 3) for k, v in scores["site"].items()}}, fh)
        golden = write_golden(os.path.join(folder, f"{arena}-golden.json"), arena, rows, sites)
        kept = [r for r in rows if r["verdict"] == "candidate"]
        why = collections.Counter(c for r in rows for c in r["reject"])
        unconfirmed = sum(1 for r in kept if r.get("unconfirmed"))
        print(f"== {arena}: {len(rows)} re-arms, {len(kept)} candidates, transit altitude {transit:.0f} m, "
              f"{len(sites)} ring sites" + (f", {unconfirmed} of them unconfirmed hand-flown" if unconfirmed else "")
              + (f"; rejected for: {dict(why)}" if why else ""))
        for site in sorted(scores["site"]):
            best = next((p for p in golden if p.get("site") == site and p.get("site_m", math.inf) <= SITE_REACH_M), None)
            n_site = sum(1 for r in runs if r["arena"] == arena and r["site"] == site)
            line = f"  site {site}: clean re-arm chance {scores['site'][site]:.2f} over {n_site} runs"
            if best:
                line += f"; best path {arena}:{best['id']} heading {best['side']} ({best['score']:.2f})"
            print(line)
        for r in golden[:args.show]:
            site = f"site {r['site']} ({r['site_m']} m off)" if "site" in r else "no site"
            print(f"  {arena}:{r['id']:<4} score {r['score']:.2f} heading {r['side'] or '?'}, {r['when']}  {site}, "
                  f"lowest {r['lowest_alt_m']} m ({r['lowest_over_ground_m']} m over the ground)"
                  + (", PINNED" if r["pinned"] else "") + (", flown by hand" if r["manual"] else "")
                  + (", UNCONFIRMED: check the replay" if r.get("unconfirmed") else ""))
        if accept.get(arena):
            for line in accept_paths(os.path.join(folder, f"{arena}-golden.json"), arena, rows, accept[arena]):
                print("  " + line)
    return 0


def accept_paths(path: str, arena: str, rows: list, ids) -> list:
    """Pin the candidates named by `ids` in the golden-path file at `path`: the operator's choice,
    preferred whatever its score and kept across rebuilds. A candidate is known by its log and
    re-arm time, since ids renumber as logs are added. Returns what happened to each id."""
    golden = {"arena": arena, "paths": []}
    if os.path.exists(path):
        with open(path) as fh:
            golden = json.load(fh)
    have = {(p["log"], p["t"]) for p in golden["paths"]}
    said = []
    for r in rows:
        if r["id"] not in ids:
            continue
        if r["verdict"] != "candidate":
            said.append(f"{arena}:{r['id']} not accepted: {', '.join(r['reasons'])}")
        elif any(p["log"] == r["log"] and p["t"] == r["t"] and (p.get("pinned") or p.get("accepted"))
                 for p in golden["paths"]):
            said.append(f"{arena}:{r['id']} already pinned")
        else:
            now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
            for p in golden["paths"]:
                if p["log"] == r["log"] and p["t"] == r["t"]:
                    p.update(pinned=True, accepted=now)
                    break
            else:
                golden["paths"].insert(0, dict(r, pinned=True, accepted=now))
            have.add((r["log"], r["t"]))
            said.append(f"{arena}:{r['id']} pinned as a golden path")
    with open(path, "w") as fh:
        json.dump(golden, fh)
    return said


if __name__ == "__main__":
    sys.exit(main())
