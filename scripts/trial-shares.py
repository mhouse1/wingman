#!/usr/bin/env python3
"""ADR 211: after a session, set the next share of the start-climb trial (ADR 204).

    trial-shares.py              write test_screenshots/trials/start_climb.json
    trial-shares.py --dry-run    print what it would write

The outcome is crashes per round: `no_card_deaths` (a death card with no kill
card) in each round that reached the end-of-round screen, by its `start_climb`
tag, from every session stats file (docs/performance/current and release). The
share is the chance that the `skip` arm crashes less a round, with whole
sessions resampled (`wingman.round_trial.p_first_better`), kept inside
start_skip_floor (`next_share`). It moves at most start_skip_max_step for every
start_skip_step_rounds rounds in sessions newer than the last write counted, in
proportion and never more than one step: a 4-round session moves it 4/30 of a
step, and a run with no new session keeps it. (It stepped once per session
until 2026-12-08, and a session the operator stopped after 4 rounds moved it a
whole step.)

Nothing is written while acs_mission.start_skip_allocation is `fixed` or the
trial is off (start_skip_share 0). The config is the one a live run reads:
config.yaml with the untracked config.local.yaml over it.

The Makefile runs it before the airspace rebuild, which the ADR 202 loop runs
after every session. Standard library and PyYAML only.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from wingman.config_local import merge, read_overlay  # noqa: E402
from wingman.config_schema import schema_default  # noqa: E402
from wingman.round_trial import TRIALS_DIR, next_share, p_first_better  # noqa: E402

CONFIG = REPO / "wingman" / "config.yaml"
STATS_DIRS = (REPO / "docs" / "performance" / "current", REPO / "docs" / "performance" / "release")
TAG, FIRST, SECOND = "start_climb", "skip", "climb"
OUT = TRIALS_DIR / "start_climb.json"
DRAWS = 4000


def session_rows(stats: dict) -> "tuple[int, int, int, int]":
    """(skip rounds, skip crashes, climb rounds, climb crashes) of one session's
    stats: its rounds (outcome click_to) that carry the trial's tag."""
    counts = {FIRST: [0, 0], SECOND: [0, 0]}
    for m in stats.get("missions") or []:
        arm = (m.get("tags") or {}).get(TAG)
        if arm in counts and m.get("outcome") == "click_to":
            counts[arm][0] += 1
            counts[arm][1] += int(m.get("no_card_deaths") or 0)
    return counts[FIRST][0], counts[FIRST][1], counts[SECOND][0], counts[SECOND][1]


def read_sessions(dirs=STATS_DIRS) -> "list[tuple[str, tuple[int, int, int, int]]]":
    """Each session with rounds in the trial, oldest first, by stats file name;
    a name in both directories counts once."""
    seen = {}
    for d in dirs:
        for path in sorted(Path(d).glob("run_*_stats.json")):
            if path.name in seen:
                continue
            try:
                rows = session_rows(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
            if rows[0] + rows[2]:
                seen[path.name] = rows
    return sorted(seen.items())


def decide(sessions, previous: "dict | None", fixed_share: float, floor: float,
           max_step: float, step_rounds: float, draws: int = DRAWS) -> dict:
    """The file's content. The share may move max_step for every step_rounds
    rounds in sessions newer than the newest one the previous file counted, in
    proportion and at most one step; with no previous file, one whole step from
    the fixed share. Sessions are compared by name, which starts with the time:
    a stats file is written when its session ends, and old files may be pruned."""
    p = p_first_better([rows for _name, rows in sessions], lower_is_better=True, draws=draws)
    newest = sessions[-1][0] if sessions else None
    totals = [sum(rows[i] for _n, rows in sessions) for i in range(4)]
    last, new_rounds = fixed_share, None
    if previous is not None:
        try:
            last = float(previous["share"])
        except (KeyError, TypeError, ValueError):
            previous = None
    if previous is not None:
        counted = previous.get("last_session")
        counted = counted if isinstance(counted, str) else ""
        new_rounds = sum(rows[0] + rows[2] for name, rows in sessions if name > counted)
    fraction = 1.0 if new_rounds is None else min(1.0, new_rounds / step_rounds)
    share = next_share(p, last, floor, max_step * fraction)
    return {
        "trial": TAG, "adr": 211, "first": FIRST, "second": SECOND,
        "outcome": "crashes per round (no kill card), lower is better",
        "share": share, "last_share": last, "p_first_better": round(p, 3),
        "floor": floor, "max_step": max_step, "step_rounds": step_rounds,
        "new_rounds": new_rounds, "draws": draws,
        "sessions": len(sessions), "last_session": newest,
        "rounds": {FIRST: totals[0], SECOND: totals[2]},
        "crashes": {FIRST: totals[1], SECOND: totals[3]},
        "written": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def live_config(path=CONFIG) -> dict:
    cfg = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    overlay = read_overlay(path)
    return merge(cfg, overlay) if overlay else cfg


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="print, do not write")
    args = ap.parse_args(argv)

    acs = live_config().get("acs_mission") or {}

    def get(key):
        return acs.get(key, schema_default("acs_mission." + key))
    fixed_share = float(get("start_skip_share"))
    if get("start_skip_allocation") != "thompson" or fixed_share <= 0.0:
        print(f"trial-shares: start climb allocation {get('start_skip_allocation')}, "
              f"share {fixed_share:.2f}: nothing written (ADR 211)")
        return 0
    previous = None
    if OUT.exists():
        try:
            previous = json.loads(OUT.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
    sessions = read_sessions()
    data = decide(sessions, previous, fixed_share, float(get("start_skip_floor")),
                  float(get("start_skip_max_step")), float(get("start_skip_step_rounds")))
    new = "all" if data["new_rounds"] is None else data["new_rounds"]
    line = (f"trial-shares: start climb share {data['last_share']:.3f} -> {data['share']:.3f} "
            f"on {new} new rounds; "
            f"P(skip crashes less) {data['p_first_better']:.3f} over {data['sessions']} sessions, "
            f"skip {data['crashes'][FIRST]} crashes in {data['rounds'][FIRST]} rounds, "
            f"climb {data['crashes'][SECOND]} in {data['rounds'][SECOND]} (ADR 211)")
    if args.dry_run:
        print(line + " [dry run]")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(OUT)
    print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
