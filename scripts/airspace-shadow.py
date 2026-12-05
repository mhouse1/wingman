"""Design 017 phase 5b, offline: do resupply runs already arrive on the best golden path?

Reads the `GOLDENPATH:` shadow lines (wingman/golden_path.py) of each resupply run, cut and ended
as the record cuts them (airspace-record.py: from 'missiles exhausted' to the confirmed re-arm, a
death card or the next MATCH). For each run that re-armed it takes:

- the arrival: the last line at least ARRIVE_LEAD_S before the confirmed re-arm, the moment the
  record takes as the re-arm's place (REARM_LEAD_S). Its ring is the ring the run re-armed at;
- the lines LOOK_S before the re-arm: did they already name that ring, was the aircraft on the
  best path's heading (`on_side`), and how far off that path it flew (`off_m`).

If most runs already arrive on the best path's heading, a follower has nothing to add. If the
ring is named only in the last seconds, a follower has no time to change the approach.

`--by-arm` splits the runs by the ADR 205 trial arm of their round (`GOLDEN FOLLOW TRIAL:`), for
the ADR's Validation 1 and 2: arrivals on the best heading, and crashes per run. It also counts
the runs the follower engaged (`GOLDENFOLLOW[<arm>]: state=engage`, logged on both arms), the runs
where it had the roll (`the golden-path follower has the roll`, the follow arm only), and the
crashes no more than FOLLOW_NEAR_S after it last held the roll. A crash in a run where it never
had the roll cannot be the follower's.

It then takes each stretch the follower was engaged (engage line to release line), on both arms:
did it reach the path leg, how far off its aim point the nose was (`rel`) and how far off the best
path the aircraft flew (`off_m`) at each end, and why it ended. The control stretches are what the
follower would have steered, flown by the marker seek: if the follow stretches with the roll end no
nearer the path, the follower is not moving the aircraft.

Usage:
    uv run --active python scripts/airspace-shadow.py [LOG ...] [--by-arm] [--json REPORT.json]

With no LOG, every `logs/*.log` and `wingman.log` changed since SHADOW_SINCE, the first session
that logged the lines.
"""

from __future__ import annotations

import argparse
import bisect
import collections
import datetime as dt
import glob
import importlib.util
import json
import os
import re
import statistics
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, ".."))

_spec = importlib.util.spec_from_file_location("airspace_record", os.path.join(_HERE, "airspace-record.py"))
ar = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("airspace_record", ar)
_spec.loader.exec_module(ar)

SHADOW_SINCE = "2026-11-27 17:54"   # the first session with GOLDENPATH lines (Design 017, Runs)
ARRIVE_LEAD_S = ar.REARM_LEAD_S     # the arrival line: this long before the confirmed re-arm
LOOK_S = (30.0, 20.0, 10.0)         # how far before the re-arm the run is looked at
NEAR_S = 2.0                        # a line counts for a moment no older than this (ticks are 1.5 s)
ARRIVE_RING_M = 1000.0              # an arrival this far or less from its named ring; a re-arm further out was
                                    # not at a known ring site (2026-11-28: 1.6 to 5.7 km on Icebound Snow,
                                    # Crimson Canyon and Stormbreak, against a median 215 m on Stone Forest)
FOLLOW_NEAR_S = 10.0                # a crash this soon after the follower held the roll is counted against it
ARMS = ("follow", "control")

_TRIAL_RE = re.compile(r"GOLDEN FOLLOW TRIAL: round \d+ \S+ (follow|control) arm")
_ENGAGE_RE = re.compile(r"GOLDENFOLLOW\[(follow|control)\]: state=engage")
_STEP_RE = re.compile(r"GOLDENFOLLOW\[(?P<arm>follow|control)\]: state=(?P<state>engage|follow|release) "
                      r"ring=(?P<ring>\d+) path=#(?P<path>\d+)(?: leg=(?P<leg>\w+) .*? rel=(?P<rel>[-+]?\d+))?"
                      r"(?: \((?P<reason>[^)]*)\))?")
_HAS_ROLL = "the golden-path follower has the roll"
_LET_GO = "the golden-path follower let go of the roll"

_RE = re.compile(r"GOLDENPATH: map=(?P<map>.+?) ring=(?P<ring>\d+) ring_m=(?P<ring_m>\d+) "
                 r"ring_off=(?P<ring_off>\S+) heading=(?P<heading>\S+) "
                 r"(?:best=none|best=#(?P<best>\d+) side=(?P<side>\S+) score=(?P<score>\S+)(?: pinned)? "
                 r"on_side=(?P<on_side>\S+) off_m=(?P<off_m>\d+) dalt=(?P<dalt>\S+) paths=(?P<paths>\d+))")


def _num(s: "str | None") -> "float | None":
    return None if s in (None, "-") else float(s)


def parse_line(line: str) -> "dict | None":
    """One GOLDENPATH line as a dict, or None."""
    m = _RE.search(line)
    if not m:
        return None
    g = m.groupdict()
    return {"t": ar._epoch(line), "map": g["map"], "ring": int(g["ring"]), "ring_m": float(g["ring_m"]),
            "ring_off": _num(g["ring_off"]), "heading": None if g["heading"] == "-" else g["heading"],
            "best": None if g["best"] is None else int(g["best"]),
            "on_side": {"yes": True, "no": False}.get(g["on_side"]),
            "off_m": _num(g["off_m"]), "paths": int(g["paths"] or 0)}


def parse_shadow(path: str) -> list:
    out = []
    with open(path, errors="replace") as fh:
        for line in fh:
            if "GOLDENPATH: map=" in line and ar._is_line(line):
                p = parse_line(line)
                if p is not None:
                    out.append(p)
    return out


def parse_follow(path: str) -> dict:
    """The ADR 205 lines of one log: the arm drawn each round, the follower's engages and its
    roll events, each as (t, value) in time order. The trial line's dash is not ASCII."""
    out = {"arms": [], "engages": [], "roll": [], "steps": []}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if ("GOLDEN" not in line and "golden-path follower" not in line) or not ar._is_line(line):
                continue
            m = _TRIAL_RE.search(line)
            if m:
                out["arms"].append((ar._epoch(line), m.group(1)))
                continue
            m = _STEP_RE.search(line)
            if m:
                g = m.groupdict()
                out["steps"].append({"t": ar._epoch(line), "arm": g["arm"], "state": g["state"],
                                     "ring": int(g["ring"]), "path": int(g["path"]), "leg": g["leg"],
                                     "rel": None if g["rel"] is None else int(g["rel"]),
                                     "reason": g["reason"]})
            if _ENGAGE_RE.search(line):
                out["engages"].append((ar._epoch(line), True))
            elif _HAS_ROLL in line:
                out["roll"].append((ar._epoch(line), True))
            elif _LET_GO in line:
                out["roll"].append((ar._epoch(line), False))
    return out


def arm_at(arms: list, t: float) -> "str | None":
    """The arm of the round in progress at t: the last trial line at or before it."""
    k = bisect.bisect_right([a for a, _ in arms], t) - 1
    return arms[k][1] if k >= 0 else None


def roll_held(roll: list, t0: float, stop: float) -> "float | None":
    """Seconds from the follower last holding the roll to `stop`, for a run from t0: 0 if it held
    the roll at the stop, None if it never held it in the run."""
    held, last = False, None
    for t, has in roll:
        if t > stop:
            break
        if t < t0:
            held = has          # a hold carried in from before the run
            continue
        if has:
            held, last = True, t
        elif held:
            held, last = False, t
    if held:
        return 0.0
    return None if last is None else stop - last


def shadow_runs(path: str) -> list:
    """Each resupply run in one log, with its outcome, the shadow lines up to where it stopped,
    and its ADR 205 trial arm and follower activity."""
    ev = ar.parse_log(path)
    deaths, rearm_t = ar.run_deaths(ev), sorted(ev.rearms)
    lines = parse_shadow(path)
    lt = [p["t"] for p in lines]
    fol = parse_follow(path)
    et = [t for t, _ in fol["engages"]]
    runs = []
    for t0, t1 in ar.resupply_runs(path):
        code, stop, rearmed = ar.run_outcome(t0, t1, rearm_t, deaths)
        mine = lines[bisect.bisect_left(lt, t0):bisect.bisect_right(lt, stop)]
        runs.append({"log": os.path.basename(path), "t0": t0, "stop": stop, "rearmed": rearmed,
                     "outcome": "ended" if code is None else ar.RUN_OUTCOMES[code], "lines": mine,
                     "arm": arm_at(fol["arms"], t0),
                     "engaged": bisect.bisect_right(et, stop) > bisect.bisect_left(et, t0),
                     "roll_gap_s": roll_held(fol["roll"], t0, stop)})
    return runs


def rounds_by_arm(paths: list) -> collections.Counter:
    """Rounds drawn per arm in these logs."""
    return collections.Counter(a for p in paths for _, a in parse_follow(p)["arms"])


def _end_kind(reason: "str | None") -> str:
    if reason is None:
        return "open"
    if "m from the ring" in reason or "re-arm point" in reason:
        return "handback"           # the ring site's centre, or (ADR 206) the path's own re-arm point
    if "no longer on the way" in reason:
        return "off_way"            # ADR 206: the path's aim fell behind the aircraft
    if "ring headed for is now" in reason or "deg off the nose" in reason:
        return "ring_changed"       # the shadow named another ring, or (since keep_ring_deg) the ring fell behind
    if "resupply run is over" in reason:
        return "run_over"
    return "other"


def _path_line(lines: list, lt: list, t: float, ring: int, path_id: int) -> "dict | None":
    """The last GOLDENPATH line at or before t, no older than NEAR_S, naming this ring and best path."""
    k = bisect.bisect_right(lt, t) - 1
    if k < 0 or t - lines[k]["t"] > NEAR_S:
        return None
    p = lines[k]
    return p if p["ring"] == ring and p["best"] == path_id else None


def follow_episodes(path: str) -> list:
    """Each stretch the follower was engaged, on either arm: from its engage line to its release
    (or the next engage, or the log's end). With what the follower's own lines and the shadow say
    at each end, whether it reached the path leg, and whether it held the roll in the stretch."""
    fol = parse_follow(path)
    lines = parse_shadow(path)
    lt = [p["t"] for p in lines]
    out, cur = [], None

    def close(end_t, reason, last):
        first = cur["steps"][0]
        p0 = _path_line(lines, lt, first["t"], first["ring"], first["path"])
        p1 = _path_line(lines, lt, last["t"], first["ring"], first["path"])
        rels = [s["rel"] for s in cur["steps"] if s["rel"] is not None]
        out.append({"log": os.path.basename(path), "arm": first["arm"], "t0": first["t"], "t1": end_t,
                    "end": _end_kind(reason), "path_leg": any(s["leg"] == "path" for s in cur["steps"]),
                    "rel0": abs(rels[0]) if rels else None, "rel1": abs(rels[-1]) if rels else None,
                    "off0": None if p0 is None else p0["off_m"], "off1": None if p1 is None else p1["off_m"],
                    "on_side1": None if p1 is None else p1["on_side"],
                    "had_roll": roll_held(fol["roll"], first["t"], end_t) is not None})

    round_starts = [t for t, _ in fol["arms"]]

    def round_ended_since(t0: float, t1: float) -> bool:
        k = bisect.bisect_right(round_starts, t0)
        return k < len(round_starts) and round_starts[k] <= t1

    for s in fol["steps"]:
        # A run cut short by the round's end logs its release only when the next run starts
        # (02:38 on 2026-12-02: 23 s of steering read as 242 s). A new round's draw between two
        # lines ends the stretch at its last step.
        if cur is not None and round_ended_since(cur["steps"][-1]["t"], s["t"]):
            close(cur["steps"][-1]["t"], "the round ended: the resupply run is over", cur["steps"][-1])
            cur = None
            if s["state"] == "release":
                continue
        if s["state"] == "engage":
            if cur is not None:
                close(s["t"], None, cur["steps"][-1])
            cur = {"steps": [s]}
        elif cur is not None and s["state"] == "release":
            # Whatever arm the release names: a line carries the arm of the round it is logged
            # in, and a run's release can land after the next round's draw (2026-12-01 18:47:34).
            close(s["t"], s["reason"], cur["steps"][-1])
            cur = None
        elif cur is not None and s["arm"] == cur["steps"][0]["arm"]:
            cur["steps"].append(s)
    if cur is not None:
        close(cur["steps"][-1]["t"], None, cur["steps"][-1])
    return out


def _median(values: list) -> "float | None":
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def summarise_episodes(eps: list) -> dict:
    """Per group (control; follow with and without the roll): how far the follower's stretches
    went toward the path. Control is what the follower would have steered, flown by the marker seek."""
    groups = {"control": [e for e in eps if e["arm"] == "control"],
              "follow, had the roll": [e for e in eps if e["arm"] == "follow" and e["had_roll"]],
              "follow, never had it": [e for e in eps if e["arm"] == "follow" and not e["had_roll"]]}
    out = {}
    for name, g in groups.items():
        both = [e for e in g if e["off0"] is not None and e["off1"] is not None]
        out[name] = {"episodes": len(g),
                     "median_s": _median([e["t1"] - e["t0"] for e in g]),
                     "path_leg": sum(1 for e in g if e["path_leg"]),
                     "rel0": _median([e["rel0"] for e in g]), "rel1": _median([e["rel1"] for e in g]),
                     "with_off": len(both),
                     "off0": _median([e["off0"] for e in both]), "off1": _median([e["off1"] for e in both]),
                     "closed": _median([e["off0"] - e["off1"] for e in both]),
                     "on_side1": sum(1 for e in both if e["on_side1"] is True),
                     "ends": dict(collections.Counter(e["end"] for e in g))}
    return out


def summarise_by_arm(runs: list, rounds: "collections.Counter | None" = None) -> dict:
    """ADR 205 Validation 1 and 2 per arm (see the module docstring)."""
    rounds = rounds or collections.Counter()
    out = {}
    for arm in ARMS:
        mine = [r for r in runs if r["arm"] == arm]
        arrivals = [line_before(r["lines"], r["stop"] - ARRIVE_LEAD_S) for r in mine if r["rearmed"]]
        arrivals = [a for a in arrivals if a is not None]
        far = sum(1 for a in arrivals if a["ring_m"] > ARRIVE_RING_M)
        with_path = [a for a in arrivals if a["ring_m"] <= ARRIVE_RING_M and a["best"] is not None]
        crashed = [r for r in mine if r["outcome"] == "crash"]
        engaged = [r for r in mine if r["engaged"]]
        out[arm] = {"rounds": rounds.get(arm, 0), "runs": len(mine),
                    "rearmed": sum(1 for r in mine if r["rearmed"]),
                    "clean": sum(1 for r in mine if r["outcome"] == "clean"),
                    "crash": len(crashed),
                    "arrivals_with_path": len(with_path), "far_rearms": far,
                    "on_best": sum(1 for a in with_path if a["on_side"] is True),
                    "engaged": len(engaged),
                    "engaged_crash": sum(1 for r in engaged if r["outcome"] == "crash"),
                    "had_roll": sum(1 for r in mine if r["roll_gap_s"] is not None),
                    "crash_near_roll": sum(1 for r in crashed
                                           if r["roll_gap_s"] is not None and r["roll_gap_s"] <= FOLLOW_NEAR_S)}
    out["unassigned_runs"] = sum(1 for r in runs if r["arm"] is None)
    return out


def rounds_of(logs: list, runs: list) -> dict:
    """Each log's trial rounds in order, as [arm, re-arms, re-arms in runs the follower engaged].
    A round with no resupply run counts, with none: the arm is drawn per round, runs or not."""
    out = {}
    for log in logs:
        arms = parse_follow(log)["arms"]
        out[os.path.basename(log)] = (arms, [[a, 0, 0] for _, a in arms])
    for r in runs:
        arms, rounds = out.get(r["log"], ([], []))
        k = bisect.bisect_right([t for t, _ in arms], r["t0"]) - 1
        if k >= 0 and r["rearmed"]:
            rounds[k][1] += 1
            rounds[k][2] += 1 if r["engaged"] else 0
    return {log: rounds for log, (_, rounds) in out.items() if rounds}


def rearm_within_sessions(sessions: dict, n_perm: int = 20000, seed: int = 1) -> dict:
    """ADR 205 Validation 3: re-arms per round on each arm, for all runs and for the runs the
    follower engaged. The arm is drawn per round, and a round's runs are not independent, so the
    test permutes the arm labels across each session's rounds (the jet and the account change
    between sessions) and gives a two-sided p. A run-level test read z +2.27 on 2026-11-28/29 when
    the follower moved nothing; by rounds that was p 0.62. This read stopped the follow arm on
    2026-11-30: 11 re-arms in 113 follow rounds against 23 in 99, p 0.030 (from 2026-11-29 06:16)."""
    import random
    rng = random.Random(seed)
    sess = [rounds for rounds in sessions.values()
            if {r[0] for r in rounds} >= set(ARMS)]          # a one-arm session says nothing
    out = {}
    for name, col in (("all", 1), ("engaged", 2)):
        def diff(labelled):
            tot = {a: [0, 0] for a in ARMS}
            for arm, n in labelled:
                if arm in tot:
                    tot[arm][0] += n
                    tot[arm][1] += 1
            return tot, tot["follow"][0] / tot["follow"][1] - tot["control"][0] / tot["control"][1]
        if not sess:
            out[name] = None
            continue
        tot, obs = diff((r[0], r[col]) for rounds in sess for r in rounds)
        hits = 0
        for _ in range(n_perm):
            labelled = []
            for rounds in sess:
                arms = [r[0] for r in rounds]
                rng.shuffle(arms)
                labelled += [(a, r[col]) for a, r in zip(arms, rounds, strict=True)]
            hits += abs(diff(labelled)[1]) >= abs(obs) - 1e-12
        out[name] = {"follow": tot["follow"][0], "follow_rounds": tot["follow"][1],
                     "control": tot["control"][0], "control_rounds": tot["control"][1],
                     "per_round_diff": round(obs, 3), "p": round(hits / n_perm, 3)}
    return out


def line_before(lines: list, t: float) -> "dict | None":
    """The last line at or before t, if it is no older than NEAR_S."""
    k = bisect.bisect_right([p["t"] for p in lines], t) - 1
    return lines[k] if k >= 0 and t - lines[k]["t"] <= NEAR_S else None


def _quartiles(values: list) -> "tuple | None":
    if not values:
        return None
    if len(values) == 1:
        return values[0], values[0], values[0]
    q = statistics.quantiles(values, n=4, method="inclusive")
    return q[0], q[1], q[2]


def summarise(runs: list, arena_of: "dict | None" = None) -> dict:
    """The counts the report prints (see the module docstring)."""
    arena_of = arena_of or {}
    outcomes = collections.Counter((r["outcome"], r["rearmed"], bool(r["lines"])) for r in runs)
    arrivals = []
    for r in runs:
        if not r["rearmed"]:
            continue
        a = line_before(r["lines"], r["stop"] - ARRIVE_LEAD_S)
        if a is not None:
            arrivals.append((r, a))
    far = sum(1 for _, a in arrivals if a["ring_m"] > ARRIVE_RING_M)
    arrivals = [(r, a) for r, a in arrivals if a["ring_m"] <= ARRIVE_RING_M]
    with_path = [(r, a) for r, a in arrivals if a["best"] is not None]
    arrive = {"rearmed": sum(1 for r in runs if r["rearmed"]), "arrivals": len(arrivals), "far": far,
              "with_path": len(with_path),
              "on_side": sum(1 for _, a in with_path if a["on_side"] is True),
              "off_side": sum(1 for _, a in with_path if a["on_side"] is False),
              "off_m": _quartiles(sorted(a["off_m"] for _, a in with_path))}
    clean_by_side = {side: (sum(1 for r, a in with_path if a["on_side"] is side and r["outcome"] == "clean"),
                            sum(1 for _, a in with_path if a["on_side"] is side))
                     for side in (True, False)}
    look = {}
    for s in LOOK_S:
        seen = [(r, a, line_before(r["lines"], r["stop"] - s)) for r, a in with_path]
        seen = [(r, a, p) for r, a, p in seen if p is not None]
        same = [(r, a, p) for r, a, p in seen if p["ring"] == a["ring"] and p["best"] is not None]
        look[s] = {"seen": len(seen), "same_ring": len(same),
                   "on_side": sum(1 for *_, p in same if p["on_side"] is True),
                   "off_m": _quartiles(sorted(p["off_m"] for *_, p in same))}
    per_arena = collections.defaultdict(lambda: collections.Counter())
    for r, a in arrivals:
        c = per_arena[arena_of.get(a["map"], a["map"])]
        c["arrivals"] += 1
        c["no_path"] += int(a["best"] is None)
        c["on_side"] += int(a["on_side"] is True)
        c["clean"] += int(r["outcome"] == "clean")
    return {"runs": len(runs), "with_lines": sum(1 for r in runs if r["lines"]),
            "outcomes": outcomes, "arrive": arrive, "clean_by_side": clean_by_side, "look": look,
            "per_arena": {k: dict(v) for k, v in sorted(per_arena.items())}}


def default_logs(since: str = SHADOW_SINCE) -> list:
    cutoff = dt.datetime.strptime(since, "%Y-%m-%d %H:%M").timestamp()
    logs = sorted(glob.glob("logs/*.log")) + (["wingman.log"] if os.path.exists("wingman.log") else [])
    return [p for p in logs if os.path.getmtime(p) >= cutoff]


def _q(q) -> str:
    return "-" if q is None else f"{q[0]:.0f} / {q[1]:.0f} / {q[2]:.0f}"


def _pct(a: int, b: int) -> str:
    return "-" if not b else f"{a} of {b} ({100.0 * a / b:.0f}%)"


def report(s: dict) -> str:
    out = [f"{s['runs']} resupply runs, {s['with_lines']} with GOLDENPATH lines", "",
           "| Outcome | Re-armed | Runs | With lines |", "|---|---|---|---|"]
    keys = sorted({(o, ra) for o, ra, _ in s["outcomes"]}, key=lambda k: (not k[1], k[0]))
    for o, ra in keys:
        n = s["outcomes"][(o, ra, True)] + s["outcomes"][(o, ra, False)]
        out.append(f"| {o} | {'yes' if ra else 'no'} | {n} | {s['outcomes'][(o, ra, True)]} |")
    a = s["arrive"]
    out += ["", f"Arrivals (the line {ARRIVE_LEAD_S:.0f} s before the re-arm): {a['arrivals']} of "
            f"{a['rearmed']} re-arms; {a['with_path']} at a ring with a golden path; {a['far']} re-armed more "
            f"than {ARRIVE_RING_M:.0f} m from the named ring, left out.",
            f"On the best path's heading at arrival: {_pct(a['on_side'], a['on_side'] + a['off_side'])}. "
            f"Off the best path (m, quartiles): {_q(a['off_m'])}.", ""]
    for side, label in ((True, "on the best heading"), (False, "on another heading")):
        good, n = s["clean_by_side"][side]
        out.append(f"Clean re-arms arriving {label}: {_pct(good, n)}")
    out += ["", "| Before the re-arm | Line | Names the ring it re-armed at | On the best heading | Off the best path, m (quartiles) |",
            "|---|---|---|---|---|"]
    for t, v in s["look"].items():
        out.append(f"| {t:.0f} s | {v['seen']} of {a['with_path']} | {_pct(v['same_ring'], v['seen'])} | "
                   f"{_pct(v['on_side'], v['same_ring'])} | {_q(v['off_m'])} |")
    out += ["", "| Arena | Arrivals | No golden path at the ring | On the best heading | Clean |",
            "|---|---|---|---|---|"]
    for arena, c in s["per_arena"].items():
        out.append(f"| {arena} | {c.get('arrivals', 0)} | {c.get('no_path', 0)} | {c.get('on_side', 0)} | "
                   f"{c.get('clean', 0)} |")
    return "\n".join(out)


def report_by_arm(s: dict) -> str:
    out = ["| Arm | Rounds | Runs | Re-armed | Clean | Arrivals at a ring with a path | On the best heading "
           "| Crashes per run | Runs the follower engaged | Crashes in them | Runs it had the roll "
           f"| Crashes within {FOLLOW_NEAR_S:.0f} s of its roll |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for arm in ARMS:
        a = s[arm]
        out.append(f"| {arm} | {a['rounds']} | {a['runs']} | {a['rearmed']} | {a['clean']} | "
                   f"{a['arrivals_with_path']} | {_pct(a['on_best'], a['arrivals_with_path'])} | "
                   f"{_pct(a['crash'], a['runs'])} | {a['engaged']} | {_pct(a['engaged_crash'], a['engaged'])} | "
                   f"{a['had_roll']} | {a['crash_near_roll']} |")
    far = {arm: s[arm]["far_rearms"] for arm in ARMS if s[arm]["far_rearms"]}
    if far:
        out.append(f"\nRe-arms more than {ARRIVE_RING_M:.0f} m from the named ring, not counted as arrivals: "
                   + ", ".join(f"{arm} {n}" for arm, n in far.items()) + ".")
    if s["unassigned_runs"]:
        out.append(f"\n{s['unassigned_runs']} runs before any trial line (no arm).")
    for name, w in (s.get("within_sessions") or {}).items():
        if w is not None:
            out.append(f"\nRe-arms per round, {name} runs: follow {w['follow']} in {w['follow_rounds']} rounds, "
                       f"control {w['control']} in {w['control_rounds']} ({w['per_round_diff']:+.3f} a round; "
                       f"p {w['p']:.3f}, arms permuted across rounds within each session).")
    return "\n".join(out)


def _m(v, unit="") -> str:
    return "-" if v is None else f"{v:.0f}{unit}"


def report_episodes(s: dict) -> str:
    out = ["| Stretches the follower engaged | Count | Median length, s | Reached the path leg "
           "| Off its aim point at the start, end (deg, medians) | Off the best path at the start, end (m, medians) "
           "| Median closed, m | On the best heading at the end | Ended: handback / ring changed / off the way / run over / open |",
           "|---|---|---|---|---|---|---|---|---|"]
    for name, g in s.items():
        e = g["ends"]
        out.append(f"| {name} | {g['episodes']} | {_m(g['median_s'])} | {_pct(g['path_leg'], g['episodes'])} | "
                   f"{_m(g['rel0'])}, {_m(g['rel1'])} | {_m(g['off0'])}, {_m(g['off1'])} (of {g['with_off']}) | "
                   f"{_m(g['closed'])} | {_pct(g['on_side1'], g['with_off'])} | "
                   f"{e.get('handback', 0)} / {e.get('ring_changed', 0)} / {e.get('off_way', 0)} / "
                   f"{e.get('run_over', 0)} / "
                   f"{e.get('open', 0) + e.get('other', 0)} |")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("logs", nargs="*")
    parser.add_argument("--config", default="wingman/config.yaml")
    parser.add_argument("--by-arm", action="store_true", help="split by the ADR 205 trial arm")
    parser.add_argument("--json")
    args = parser.parse_args()
    logs = args.logs or default_logs()
    arena_of, _, _ = ar.arenas_from_config(args.config)
    runs = [r for log in logs for r in shadow_runs(log)]
    s = summarise(runs, arena_of)
    print(f"{len(logs)} logs")
    print(report(s))
    by_arm = None
    if args.by_arm:
        by_arm = summarise_by_arm(runs, rounds_by_arm(logs))
        by_arm["within_sessions"] = rearm_within_sessions(rounds_of(logs, runs))
        by_arm["episodes"] = summarise_episodes([e for log in logs for e in follow_episodes(log)])
        print("\n" + report_by_arm(by_arm))
        print("\n" + report_episodes(by_arm["episodes"]))
    if args.json:
        doc = ({k: v for k, v in s.items() if k != "outcomes"}
               | {"outcomes": [[*k, n] for k, n in s["outcomes"].items()]})
        if by_arm is not None:
            doc["by_arm"] = by_arm
        with open(args.json, "w") as fh:
            json.dump(doc, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
