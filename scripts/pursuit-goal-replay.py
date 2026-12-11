#!/usr/bin/env python3
"""Replay a session's pursuit decisions through `wingman.pursuit_goal.goal` (ADR 228).

    pursuit-goal-replay.py [LOG ...]     default: wingman.log

Each ``PURSUITGOAL:`` line holds one change of the pursuit's goal inputs and the
goals chosen from them. Between two lines every cycle had the earlier line's
inputs, so replaying the lines replays every decision of the session. Prints how
many decisions there were, each goal pair's count, and every line the function
would now decide differently. Exit 1 if any differ: a refactor of the pursuit's
choice must reproduce the recorded session.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from wingman.pursuit_goal import GoalInputs, goal  # noqa: E402

_LINE = re.compile(r"PURSUITGOAL: roll=(\w+) ([01]{8}) pitch=(\w+) ([01]{8})")


def replay(lines):
    """(decisions, Counter of goal pairs, [(line number, message)])."""
    decisions, pairs, differ = 0, Counter(), []
    for n, line in enumerate(lines, 1):
        m = _LINE.search(line)
        if m is None:
            continue
        decisions += 1
        roll_goal, roll_code, pitch_goal, pitch_code = m.groups()
        pairs[(roll_goal, pitch_goal)] += 1
        for axis, recorded, code in (("roll", roll_goal, roll_code),
                                     ("pitch", pitch_goal, pitch_code)):
            now = goal(axis, GoalInputs.from_code(code))
            if now != recorded:
                differ.append((n, f"{axis} recorded {recorded}, now {now} (inputs {code})"))
    return decisions, pairs, differ


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("logs", nargs="*", default=["wingman.log"])
    args = p.parse_args(argv)
    total_differ = 0
    for path in args.logs:
        with open(path, encoding="utf-8", errors="replace") as fh:
            decisions, pairs, differ = replay(fh)
        print(f"{path}: {decisions} decisions, {len(differ)} differ")
        for (r, ptc), count in pairs.most_common():
            print(f"  roll={r:<9} pitch={ptc:<9} {count}")
        for n, msg in differ[:50]:
            print(f"  line {n}: {msg}")
        total_differ += len(differ)
    return 1 if total_differ else 0


if __name__ == "__main__":
    sys.exit(main())
