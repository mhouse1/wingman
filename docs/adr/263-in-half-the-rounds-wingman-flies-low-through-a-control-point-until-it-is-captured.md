# ADR 263 — In Half the Rounds, Wingman Flies Low Through a Control Point Until It Is Captured

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-25 | 1.10.0          |

In Air Superiority the operator captures 2.6 control points a round and wingman 0.28
([Performance 019](../performance/019-where-the-operator-outscores-wingman.md), section 2). Most of
wingman's approaches are cut short before the point, and most of the rest pass too high over it.

Operator, 2026-12-24: go-ahead for a per-round trial that flies low through the point, checks the
capture and comes round again. It was built switched off while Impulse's power-profile test
([Performance 018](../performance/018-why-impulse-kills-half-as-often-as-veda.md), section 5) ran, so
that the two changes could be told apart. That test was judged on 2026-12-25, and the operator had the
trial switched on the same day, from the next session of each host. Nothing is judged yet.

## Decision

- **D1. A per-round trial, `point_run`, one row of
  [ADR 235](235-every-per-round-trial-is-one-row-of-a-registry.md)'s registry.** The arm `run` is drawn
  with probability `pursuit_mode.air_superiority.point_run.share`. The arm `pass` flies as before. Each
  round is tagged `point_arm_<arm>`. **The share is 0.5 since 2026-12-25** (operator). At 0 the trial is
  off.
- **D2. What starts a run.** The score bar shows A, B and C, weapons remain, and the marker of a point
  the team does not hold is within `start_within_m` (4,500 m, reckoned from the marker's size). Neutral
  points count too. Until now wingman looked for the enemy's alone. One run flies at one point.
- **D3. Low.** The run's marker has the steering, whatever target is in view, and the resupply waits
  while weapons remain. The nose goes below the marker, at most 8 degrees, so that the aircraft is 200 m
  over the point 1,000 m before it. From there it flies at the marker.
- **D4. Through, and up.** The marker goes out about 3 s before the point. The aircraft flies straight
  on, then pulls up into a 15-degree climb 300 m before the point.
- **D5. Captured, or again.** The run ends when the score bar shows the point in the team's color. While
  it does not, the aircraft flies straight on for 1,400 m, climbs to 400 m over the point, and makes the
  operator's flat turn, by the bank key alone, toward the point's pin until the marker is back in view.
  After three passes or 90 s the point starts no run for 30 s.
- **D6. What outranks it.** The crash recovery, the missile evade and every climb come first, as over any
  objective, and the run goes on after them. A point behind terrain is not flown at (operator,
  2026-10-16). Empty racks end the run.
- **D7. Logged.** `POINTRUN TRIAL: round N — <arm> arm` at the round start, then a line for each run's
  start, each pass (with the height over the point) and each end: `captured`, `taken by a teammate`,
  `given up`, `lost from sight` or `broken off`. `POINTRUN: at=…` follows a run twice a second at DEBUG.
  The shutdown line counts the ends.
- **D8. Code.** The run is `wingman/point_run.py`, and the pursuit loop asks it what to steer at.
  `air_superiority.py` learned to read the letter, the neutral color and the score bar. The two log lines
  of the marked objective moved out of the loop, unchanged, to `wingman/objective_log.py`, to stay under
  the size ratchet ([ADR 251](251-the-ratchet-counts-code-and-branches-and-only-the-controller-touches-its-private-state.md)).

## Consequences

- With the share at 0 nothing changes: no picture is read for the run, and the loop steers as before.
- The loop does not get slower. In a `run` round the run's scan replaces the pursuit's own search for
  marked objectives and takes about half as long: a median 27 ms against 55 ms on 58 pictures of the
  mode, on one thread of a busy VEDA. A `pass` round adds 0.01 ms.
- In a `run` round, wingman flies past nearer targets while a run is on, for up to 90 s. That costs
  shots. The trial measures whether the points are worth more.
- It flies low more often, which is where it dies: 20 of 88 captures ended in a crash at the point
  itself. D4 is there for that. The way round is clear of rock on only 41 to 49% of headings, so there it
  depends on the terrain avoidance.
- Only Air Superiority is touched, 31 to 54 of VEDA's rounds a day. A difference of 200 points a round
  takes about 26 rounds an arm to show, and one of 150 about 46.

## Why

Measured on VEDA's sessions of 2026-12-15 to 23. The method and the tables are in Performance 019.

- **Height decides a capture.** Of 112 passes within 250 m of a point on the map:

  | Height over the point | Captured |
  |---|---:|
  | Under 100 m, or below it | 43 of 49 |
  | 100 to 200 m | 8 of 13 |
  | 200 to 300 m | 3 of 10 |
  | Over 300 m | 0 of 40 |

  The operator's 24 were a median 31 m over the point, all under 200 m. Wingman's 58 without a capture
  were a median 520 m over it.
- **Most approaches never get there.** Of 625, the marker was lost and something else took over in 34%,
  the crash recovery took over in 17%, a nearer target in 14%, and 13% ended in a capture. Wingman never
  goes back for a second try.
- **The operator comes in level.** They are level with the point 1.4 km out, 6 s before the capture, and
  turn away after it with the bank key alone, at 15 degrees a second and without losing height.
- **The numbers in D3 and D4 fit both the rock and the zone.** Coming down early, as D3 does, meets rock
  on 4 to 6% of the headings the point is in sight from, as many as flying straight at it. In a
  simulation of the run without terrain, it passes a median 75 m over the point, and over 90% of passes
  are under 200 m.

## Validation

1. **It runs.** Every Air Superiority round logs its arm, both arms are drawn, and
   no `point_run_note` error is suppressed.
2. **It flies low.** In `run` rounds, most passes are logged under 200 m over the point.
3. **It captures.** `CAPTURED` popups a round ([ADR 238](238-the-score-popup-is-read-as-events-in-shadow.md)),
   by arm, within sessions. The `pass` arm should stay near 0.28.
4. **It pays.** Score a round by arm within sessions, from four sessions or more, with deaths a round
   beside it. If the run does not score more, the share goes back to 0.

## Related

- [Performance 019](../performance/019-where-the-operator-outscores-wingman.md): the gap to the operator,
  and why control points come first.
- [Design 015](../hldd/015-target-tracking-pursuit-mode-hldd.md): the pursuit, and how it flies at a
  control point outside a run.
- [ADR 171](171-the-jet-picks-the-mission-and-j20-comes-back-from-a-rearm.md) and
  [ADR 206](206-follow-a-golden-path-only-when-it-is-on-the-way.md): the flat
  turn and the altitude law the way round reuses.
