#!/usr/bin/env python3
"""ADR 236: recover the arms of rounds whose trial drew an arm before its round tag
reached the stats file, from the trial's draw lines in the logs.

    trial-backfill.py turn_brake             write test_screenshots/trials/backfill/turn_brake.json
    trial-backfill.py turn_brake --dry-run   print what it would write

The turn brake drew its arm every round from 2026-11-21, but no round recorded it
until ADR 235. Each draw line in logs/*.log and wingman.log is joined to the round
of a session stats file (docs/performance/current and release) whose start_ts is
nearest, within MAX_GAP_S. The draw comes 0.0 to 1.4 s after the round start (5th
to 95th percentile over 1,461 rounds, Performance 013), so the join is unambiguous.

- A round that already carries the tag is left out: its tag stands.
- A round two draw lines would claim is left out, and counted.
- Rounds an earlier file listed are kept, so a log deleted since still counts.

scripts/trial-shares.py reads the file and takes a round's arm from it only when
the round has no tag. Standard library only.
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
import sys
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from wingman.round_trial import BACKFILL_DIR, round_key, trial_spec  # noqa: E402

LOG_GLOBS = (REPO / "logs", "wingman_*.log")
LIVE_LOG = REPO / "wingman.log"
STATS_DIRS = (REPO / "docs" / "performance" / "current", REPO / "docs" / "performance" / "release")
MAX_GAP_S = 15.0
STAMP = r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) \[INFO\] "
# The text each trial's draw line carries, and the line; group 2 is the arm.
DRAW_LINES = {
    "turn_brake": ("TURNBRAKE TRIAL: round",
                   re.compile(STAMP + r"TURNBRAKE TRIAL: round \d+ — (\w+) arm")),
}


def read_draws(logs, marker: str, pattern: "re.Pattern[str]", arms) -> "list[tuple[float, str]]":
    """Every (epoch seconds, arm) draw line in `logs`, oldest first. Only lines with
    `marker` are matched; a line with an arm that is not one of `arms` is skipped."""
    draws = set()
    for log in logs:
        try:
            with open(log, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if marker not in line:
                        continue
                    m = pattern.match(line)
                    if m and m.group(2) in arms:
                        ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S,%f").timestamp()
                        draws.add((ts, m.group(2)))
        except OSError:
            continue
    return sorted(draws)


def join(draws, stats_files, tag: str, max_gap_s: float = MAX_GAP_S):
    """{stats file name: {round key: arm}} for the untagged rounds a draw line is
    nearest to, within max_gap_s; and how many rounds two draws claimed.
    `stats_files` holds (name, stats) pairs."""
    times = [t for t, _arm in draws]
    claimed: "dict[int, list[tuple[str, str]]]" = {}
    for name, stats in stats_files:
        for position, mission in enumerate(stats.get("missions") or []):
            start = mission.get("start_ts")
            if not isinstance(start, (int, float)) or (mission.get("tags") or {}).get(tag):
                continue
            lo = bisect.bisect_left(times, start - max_gap_s)
            hi = bisect.bisect_right(times, start + max_gap_s)
            if lo == hi:
                continue
            nearest = min(range(lo, hi), key=lambda i: abs(times[i] - start))
            claimed.setdefault(nearest, []).append((name, round_key(position, mission)))
    rounds: "dict[str, dict[str, str]]" = {}
    ambiguous = 0
    for index, claims in claimed.items():
        if len(claims) > 1:
            ambiguous += len(claims)
            continue
        name, key = claims[0]
        rounds.setdefault(name, {})[key] = draws[index][1]
    return rounds, ambiguous


def read_stats(dirs=STATS_DIRS):
    """(name, stats) for every session stats file, a name in both directories once."""
    seen = {}
    for d in dirs:
        for path in sorted(Path(d).glob("run_*_stats.json")):
            if path.name not in seen:
                try:
                    seen[path.name] = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
    return sorted(seen.items())


def merge(previous: "dict | None", fresh: "dict[str, dict[str, str]]") -> "dict[str, dict[str, str]]":
    """The earlier file's rounds, with this run's over them."""
    rounds = {name: dict(keys) for name, keys in ((previous or {}).get("rounds") or {}).items()}
    for name, keys in fresh.items():
        rounds.setdefault(name, {}).update(keys)
    return rounds


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tag", choices=sorted(DRAW_LINES), help="the trial's round tag")
    ap.add_argument("--dry-run", action="store_true", help="print, do not write")
    args = ap.parse_args(argv)
    spec = trial_spec(args.tag)
    logs = sorted(LOG_GLOBS[0].glob(LOG_GLOBS[1])) + [LIVE_LOG]
    draws = read_draws(logs, *DRAW_LINES[args.tag], spec.arms)
    fresh, ambiguous = join(draws, read_stats(), args.tag)
    out = BACKFILL_DIR / f"{args.tag}.json"
    previous = None
    if out.exists():
        try:
            previous = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
    rounds = merge(previous, fresh)
    listed = sum(len(keys) for keys in rounds.values())
    data = {
        "trial": args.tag, "adr": 236, "source": "draw lines joined to stats rounds by start_ts",
        "max_gap_s": MAX_GAP_S, "draw_lines": len(draws), "ambiguous_rounds": ambiguous,
        "sessions": len(rounds), "rounds_listed": listed,
        "written": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "rounds": rounds,
    }
    line = (f"trial-backfill: {spec.name}: {len(draws)} draw lines, {listed} untagged rounds in "
            f"{len(rounds)} sessions, {ambiguous} rounds left out as ambiguous (ADR 236)")
    if args.dry_run:
        print(line + " [dry run]")
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    tmp.replace(out)
    print(line + f" -> {out.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
