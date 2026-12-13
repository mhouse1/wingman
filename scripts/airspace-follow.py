"""ADR 206, offline: what the golden-path follower would do on recorded resupply runs, by rule.

Replays the real `wingman.golden_follow.GoldenFollower` over each log's resupply runs: every
`TERRAIN:` fix feeds the golden paths' track (`GoldenPaths.note_fix`), and inside a run each fix is
observed and stepped, with the compass heading of the `BT[active]` line nearest it. The golden files
are today's, so the best path at a ring may differ from the one live code had.

The rules: ADR 205's (no detour limit, no handback at the path's re-arm point) and ADR 206's at each
`--detours` limit. For each rule it counts the runs the follower would engage, the detour at the
engage (the extra distance via the entry point and along the path, against straight to the path's
re-arm point), how many reached the path leg, and how many would have aimed behind the aircraft on
the path leg (the turn-back of 2026-11-30 01:37:55). The replay of ADR 205's rule is checked against
the engagements logged at the time (`GOLDENFOLLOW[...]: state=engage`, on both arms).

This says how often a rule would fly and what it would avoid. It cannot say what the follower would
have done to the outcome: the aircraft flew the marker seek on control rounds, and ADR 205's follower
on follow rounds.

Usage:
    uv run --active python scripts/airspace-follow.py [LOG ...] [--detours 250,500,750,1000]

With no LOG, the logs airspace-shadow.py reads by default.
"""

from __future__ import annotations

import argparse
import bisect
import collections
import importlib.util
import math
import os
import re
import statistics
import sys

import yaml

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, ".."))

_spec = importlib.util.spec_from_file_location("airspace_shadow", os.path.join(_HERE, "airspace-shadow.py"))
sh = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("airspace_shadow", sh)
_spec.loader.exec_module(sh)
ar = sh.ar

from wingman.golden_follow import GoldenFollower  # noqa: E402
from wingman.golden_path import GoldenPaths  # noqa: E402

HDG_NEAR_S = 0.8        # a heading counts for a fix this close to it
BEHIND_DEG = 90.0       # on the path leg, an aim this far off the nose is behind the aircraft

_RE_FIX = re.compile(r"TERRAIN: map=(.+?) fix=(-?\d+),(-?\d+)")
_RE_HDG = re.compile(r"BT\[active\]: selected=.* hdg=(\d+(?:\.\d+)?)")

RULE_205 = {"max_detour_m": math.inf, "rearm_handback_m": 0.0, "behind_deg": 360.0}


def rules(detours: list) -> dict:
    out = {"ADR 205": RULE_205}
    for d in detours:
        out[f"ADR 206, detour {d:.0f} m"] = {"max_detour_m": float(d), "capture_between_fixes": False}
    # D5: the shipped detour, with the entry point reached when the way between two fixes passes it
    out["ADR 206 D5, detour 500 m"] = {"capture_between_fixes": True}
    # D7, as shipped: every path at the ring offered, the one with the smallest detour taken
    out["ADR 206 D7, closest path, detour 500 m"] = {"capture_between_fixes": True, "closest_path": True}
    return out


def read_log(path: str) -> "tuple[list, list]":
    """(fixes [(t, map, x, z)], headings [(t, hdg)]), in time order."""
    fixes, hdgs = [], []
    with open(path, errors="replace") as fh:
        for line in fh:
            if "TERRAIN: map=" in line:
                m = _RE_FIX.search(line)
                if m and ar._is_line(line):
                    fixes.append((ar._epoch(line), m.group(1), float(m.group(2)), float(m.group(3))))
            elif "BT[active]" in line and " hdg=" in line:
                m = _RE_HDG.search(line)
                if m and ar._is_line(line):
                    hdgs.append((ar._epoch(line), float(m.group(1))))
    return fixes, hdgs


def heading_at(hdgs: list, ht: list, t: float) -> "float | None":
    k = bisect.bisect_left(ht, t)
    near = [hdgs[j] for j in (k - 1, k) if 0 <= j < len(hdgs) and abs(hdgs[j][0] - t) <= HDG_NEAR_S]
    return min(near, key=lambda h: abs(h[0] - t))[1] if near else None


def replay(path: str, maps: dict, rule_cfgs: dict) -> list:
    """Per resupply run with at least one golden reading: its log outcome, and per rule what the
    follower did."""
    fixes, hdgs = read_log(path)
    ht = [h[0] for h in hdgs]
    runs = [r for r in sh.shadow_runs(path) if r["arm"] is not None]
    starts = [r["t0"] for r in runs]
    golden = GoldenPaths(maps)
    out = []
    current, followers, rec = None, None, None
    for t, name, x, z in fixes:
        golden.note_fix(name, t, x, z)
        k = bisect.bisect_right(starts, t) - 1
        run = runs[k] if k >= 0 and t <= runs[k]["stop"] else None
        if run is not current:
            if rec is not None and rec["readings"]:
                out.append(rec)
            current = run
            followers = {n: GoldenFollower(c) for n, c in rule_cfgs.items()} if run else None
            rec = ({"arm": run["arm"], "rearmed": run["rearmed"], "outcome": run["outcome"],
                    "logged_engage": run["engaged"], "readings": 0,
                    "rules": {n: {"engaged": False, "detour": None, "path_leg": False, "behind": 0,
                                  "ends": collections.Counter()} for n in rule_cfgs}}
                   if run else None)
        if run is None:
            continue
        reading = golden.observe(name, x, z, None)
        if reading is None or reading.best is None:
            continue
        rec["readings"] += 1
        hdg = heading_at(hdgs, ht, t)
        for n, f in followers.items():
            step = f.step(reading, x, z, hdg)
            if step is None:
                continue
            r = rec["rules"][n]
            if step.state == "engage" and not r["engaged"]:
                r["engaged"], r["detour"] = True, step.detour
            if step.state == "release":
                r["ends"][sh._end_kind(step.reason)] += 1
                continue
            if step.leg == "path":
                r["path_leg"] = True
                rel = step.steer.relative_deg if step.steer is not None else None
                if rel is not None and abs(rel) >= BEHIND_DEG:
                    r["behind"] += 1
    if rec is not None and rec["readings"]:
        out.append(rec)
    return out


def _q(values: list) -> str:
    if not values:
        return "-"
    if len(values) < 4:
        return " / ".join(f"{v:.0f}" for v in sorted(values))
    q = statistics.quantiles(values, n=4)
    return f"{q[0]:.0f} / {statistics.median(values):.0f} / {q[2]:.0f}"


def summarise(recs: list, names: list) -> dict:
    out = {}
    for n in names:
        eng = [r for r in recs if r["rules"][n]["engaged"]]
        ctrl = [r for r in eng if r["arm"] == "control"]
        ends = collections.Counter()
        for r in eng:
            ends.update(r["rules"][n]["ends"])
        out[n] = {"runs": len(recs), "engaged": len(eng),
                  "detours": [r["rules"][n]["detour"] for r in eng if r["rules"][n]["detour"] is not None],
                  "path_leg": sum(1 for r in eng if r["rules"][n]["path_leg"]),
                  "behind": sum(1 for r in eng if r["rules"][n]["behind"]),
                  "control_engaged": len(ctrl), "control_rearmed": sum(1 for r in ctrl if r["rearmed"]),
                  "ends": dict(ends)}
    first = names[0]
    both = sum(1 for r in recs if r["logged_engage"] and r["rules"][first]["engaged"])
    out["check"] = {"logged": sum(1 for r in recs if r["logged_engage"]),
                    "replayed": out[first]["engaged"], "both": both}
    return out


def report(s: dict, names: list) -> str:
    lines = ["| Rule | Runs engaged | Detour at the engage, m (quartiles) | Reached the path leg "
             "| Aimed behind on the path leg | Handbacks | Control runs engaged, re-armed |",
             "|---|---|---|---|---|---|---|"]
    for n in names:
        a = s[n]
        lines.append(f"| {n} | {a['engaged']} of {a['runs']} | {_q(a['detours'])} | {a['path_leg']} | "
                     f"{a['behind']} | {a['ends'].get('handback', 0)} | "
                     f"{a['control_rearmed']} of {a['control_engaged']} |")
    c = s["check"]
    lines.append(f"\nReplay check, {names[0]}: {c['replayed']} runs engaged in the replay, {c['logged']} "
                 f"logged at the time, {c['both']} in both (today's golden files, not those flown).")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("logs", nargs="*")
    parser.add_argument("--config", default="wingman/config.yaml")
    parser.add_argument("--detours", default="250,500,750,1000")
    args = parser.parse_args()
    logs = args.logs or sh.default_logs()
    with open(args.config) as fh:
        maps = ((yaml.safe_load(fh).get("terrain_service") or {}).get("maps")) or {}
    rule_cfgs = rules([float(d) for d in args.detours.split(",") if d])
    recs = [r for log in logs for r in replay(log, maps, rule_cfgs)]
    names = list(rule_cfgs)
    print(f"{len(logs)} logs, {len(recs)} resupply runs with a golden reading")
    print(report(summarise(recs, names), names))
    return 0


if __name__ == "__main__":
    sys.exit(main())
