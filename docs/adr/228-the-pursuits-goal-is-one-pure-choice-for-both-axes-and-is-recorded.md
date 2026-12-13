# ADR 228 — The Pursuit's Goal Is One Pure Choice for Both Axes, and Is Recorded

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-10 | 1.10.0          |

[Future 020](../FUTURE/020-architecture-assessment-third-pass.md) item 4. Each cycle,
`Controller.pursue_and_engage` ran two `if`/`elif` ladders, one for the roll and one for the pitch.
Each picked what steers its axis from the same conditions, spelled out twice in a loop of over
1,000 lines. The two had drifted: only the pitch's target rung checked `steering_held`, and only
the roll's search rung re-tested the resupply and priority conditions. Nothing recorded which rung
steered, so a refactor of the loop could be judged only by flying it.

## Decision

- **D1. One pure function chooses the rung.** `wingman/pursuit_goal.py` `goal(axis, GoalInputs)`
  returns one of `climb_out`, `follow`, `resupply`, `priority`, `target`, `search` or `none`. The
  eight inputs are booleans the loop already computed:
  - `climbing_out`, `follow`, `resupply` and `priority`;
  - `target`: the axis's error is known;
  - `yielding`, `steering_held` and `sustained`.

  Both ladders now branch on its answer. What each rung does is unchanged and stays in the loop.
- **D2. The choice is what the ladders chose.** `tests/test_pursuit_goal.py` holds the two old
  ladders, copied verbatim, and checks the function against them on all 256 input combinations
  for both axes. The axes still differ in one place: a descent's `steering_held` keeps the pitch
  off the target rung and not the roll. The roll's re-tests on its search rung were implied by the
  rungs above it and are gone.
- **D3. A decision record.** `PursuitGoalRecord` logs one DEBUG line,
  `PURSUITGOAL: roll=<goal> <inputs> pitch=<goal> <inputs>`, each time the inputs or the goals
  change. The inputs are written as eight 0/1 digits in `GoalInputs` order. Between two lines every
  cycle had the earlier line's inputs, so the lines are the session's decisions.
  `scripts/pursuit-goal-replay.py LOG` replays them through `goal`, prints the goal pairs, and
  exits 1 if any decision would now differ.

## Consequences

- A change to the pursuit's precedence is a change to one function and its table test. A recorded
  session shows whether it changes any decision, before it flies.
- The log gains one DEBUG line per change of goal, not per cycle.
- Not in this ADR:
  - computing the inputs: `resupply_control`, `priority_control` and the follower's freshness are
    still worked out inline;
  - the rung actions;
  - the brake and burner choice above the ladders.

  Each can move behind the same kind of function, with the record extended, as the next steps of
  item 4.

## Validation

1. `tests/test_pursuit_goal.py` and the pursuit tests pass. 1,232 passed on 2026-12-10 across the
   29 pursuit, resupply, golden-path, icon, mission and actuator test files.
2. One live session's log replays with `scripts/pursuit-goal-replay.py` to 0 differing decisions,
   and its goal pairs cover at least `target`, `search` and `resupply`.
3. That session's `TRACKPICK` interval median is no slower than the session before it. The
   function adds one tuple and a few comparisons a cycle.
