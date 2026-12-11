"""What steers each axis of the pursuit this cycle (Future 020 item 4, ADR 228).

The pursuit loop in `Controller.pursue_and_engage` runs two ladders each cycle,
one for the roll and one for the pitch. Each picks the first rung that applies
and steers by it. `goal` is that choice, made once for both axes from the same
inputs, so the shell only acts on its answer. The rungs, in order:

1. ``climb_out``: the rearm climb-out holds the nose up, wings level.
2. ``follow``: the golden-path follower (ADR 205/206). For the roll, its command
   is fresh. For the pitch, the path's altitude asks for a pitch.
3. ``resupply``: the resupply marker is being flown at (not while yielding).
4. ``priority``: a marked objective (the crown, a control point), not while yielding.
5. ``target``: the chase, with the axis's error known. The roll takes this rung
   while yielding too, for its bookkeeping, and presses nothing then. The pitch
   does not take it while a descent holds the steering (`steering_held`).
6. ``search``: nothing to steer at, sustained holds on, not yielding.
7. ``none``: nothing steers this axis.

`PursuitGoalRecord` logs a ``PURSUITGOAL:`` DEBUG line whenever the inputs or the
goals change, so a session can be replayed through `goal` offline
(`scripts/pursuit-goal-replay.py`). Standard library only; no I/O but the log.
"""

from __future__ import annotations

import logging
from typing import NamedTuple

logger = logging.getLogger(__name__)

AXES = ("roll", "pitch")
GOALS = ("climb_out", "follow", "resupply", "priority", "target", "search", "none")


class GoalInputs(NamedTuple):
    """One axis's inputs. `code()` writes them as 0/1 in this order."""

    climbing_out: bool
    follow: bool
    resupply: bool
    priority: bool
    target: bool
    yielding: bool
    steering_held: bool
    sustained: bool

    def code(self) -> str:
        return "".join("1" if v else "0" for v in self)

    @classmethod
    def from_code(cls, code: str) -> "GoalInputs":
        if len(code) != len(cls._fields) or set(code) - {"0", "1"}:
            raise ValueError(f"not a GoalInputs code: {code!r}")
        return cls(*(c == "1" for c in code))


def goal(axis: str, i: GoalInputs) -> str:
    """The rung that steers `axis` ("roll" or "pitch") this cycle."""
    if axis not in AXES:
        raise ValueError(f"axis must be one of {AXES}, not {axis!r}")
    if i.climbing_out:
        return "climb_out"
    if i.follow:
        return "follow"
    if i.resupply and not i.yielding:
        return "resupply"
    if i.priority and not i.yielding:
        return "priority"
    if i.target and not (axis == "pitch" and i.steering_held):
        return "target"
    if i.sustained and not i.yielding:
        return "search"
    return "none"


class PursuitGoalRecord:
    """Logs each change of the pursuit's goal inputs or goals; one per pursuit.

    Line: ``PURSUITGOAL: roll=<goal> <code> pitch=<goal> <code>``, where the code
    is `GoalInputs.code()`. Between two lines every cycle had the earlier line's
    inputs, so the lines are the whole session's decisions."""

    def __init__(self) -> None:
        self._last = None

    def note(self, roll_in: GoalInputs, roll_goal: str,
             pitch_in: GoalInputs, pitch_goal: str) -> bool:
        """Log the cycle if anything changed; True when a line was written."""
        key = (roll_in, roll_goal, pitch_in, pitch_goal)
        if key == self._last:
            return False
        self._last = key
        logger.debug("PURSUITGOAL: roll=%s %s pitch=%s %s",
                     roll_goal, roll_in.code(), pitch_goal, pitch_in.code())
        return True
