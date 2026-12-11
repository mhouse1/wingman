# ADR 222 — In Half the Rounds, the Chase-Hold Bypass Measures the Pull-Out From the Rock

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-10 | 1.10.0          |

## Decision

[ADR 192](192-a-predicted-impact-pulls-up-through-the-chase-hold.md) breaks
[ADR 181](181-the-chase-stays-on-its-target-through-missile-and-terrain-warnings.md)'s chase hold
when the pull-out alarm predicts a lowest point under 300 m. That is a HUD altitude, and the HUD
altitude is mesh y. In December, 57% of crashes came over rock higher than 300 m. Over that rock,
the bypass fired 3 s or more before 11% of the crashes the chase held
([Anomaly 021](../anomaly/021-the-pull-out-alarms-fixed-floors-lie-under-the-rock-on-high-ground.md)).

- **D1. A per-round trial, `pullout_floor`.** The arm is `rock` with probability
  `behavior_tree.climb.pullout.rock_share` (0.5), else `fixed`. It is drawn at the round start with
  ADR 181's arm and logged as `PULL-OUT TRIAL: round N — rock arm (ADR 222, share 0.50)`. The stats
  file tags the round `pullout_floor`.
- **D2. In a `rock` round, the bypass also measures from the rock.** The hold breaks when the tree's
  predicted lowest point on that tick lies under the rock plus `rock_margin_m` (150 m), whether or
  not the 600 m alarm fires.
  - The rock is the terrain service's reading under its latest fix: the top, or the gap's floor
    when the aircraft is under an overhang's underside (ADR 215).
  - A rock read more than `rock_max_age_s` (3 s) ago leaves only the fixed floor.
  - A fix that puts the aircraft inside the rock gives no rock, so that tick has only the fixed
    floor. Such a fix lies 30 m or more under the top and outside any overhang's gap
    (`inside_ground`). The terrain service neither warns from it nor plans a way out from it.
    Amended on 2026-12-10 at 02:10. It flies from the session that started at 02:44:51; see Consequences.
- **D3. Nothing else changes.** Where the rock plus the margin is 300 m or lower, a `rock` round
  acts as a `fixed` one. The bypass still only lets through an emergency climb that something else
  requested. These all stay as they are: the 600 m alarm and the climbs it forces, the agreement
  rule, ADR 148's hard emergency, and the terrain turn and missile evade under the hold.
- **D4. The log names the floor:**

  ```
  Controller: crash recovery breaks the chase hold — a pull-out would bottom out at 669 m, under the rock (1101 m) plus 150 m (ADR 222)
  ```

  A break by the fixed floor logs as before, naming ADR 192.

## Consequences

- **More breaks on high ground**, mostly Crucible, Stone Forest and Stormbreak, where the chase loses
  its target more often. Offline, the condition starts 4.00 episodes a round instead of 1.80 (Anomaly
  021). A break also needs an emergency climb request with the target in view, so live breaks come
  fewer than that.
- **The judgement** is score a round within sessions (ADR 216), with crash deaths a round by arm
  beside it, as for ADR 214 and ADR 221. The share stays fixed until a verdict: Design 022 Phase 5
  moves one trial's share at a time.
- **A `rock` round keeps the climb longer.** The hand-back to the chase uses the same test, so in a
  `rock` round the climb is not handed back while the aircraft is within the margin of the rock.
- **The rock is the cell under the fix**, not the ground along the pull-out's path. A pull-out
  toward a wall ahead is still the terrain service's warning to catch.
- **As first shipped, a fix inside the rock gave the top as the rock (amended 2026-12-10).** On such
  a fix (`inside_ground`) the top lies above the aircraft. Every pull-out then bottoms out under the
  floor, and the hold breaks.
  - **Measured:** over 13 logs (2026-12-08 21:49 to 2026-12-10 02:07, run through the real
    `rock_under()` and `lowest_point_m()`), these fixes were 1.5% of the readings under the hold
    (312 of 20,298) but 23% of the readings that met the rock floor (239 of 1,060).
  - **The first live break by the rock was one of them.** At 02:01:43 on Icebound Snow the HUD read
    1,200 m over a top at 1,233 m. The fix gave 148 m/s against the HUD's 241 m/s, and the next fix
    read the ground at 61 m. The break ended a hold on a resupply approach, with the marker 34 px
    wide in view. During the 3.3 s climb the marker slid off the bottom of the screen (y 908 to
    1,036 px). It was not seen again before a gun kill 30 s later.
  - Since the amendment, `rock_under()` returns None on such a fix. The 01:37:58 session flew the
    first version, so Performance 013 reports it apart.

## Validation

1. **Tests.** `tests/test_pullout_rock.py`:
   - the shipped share and the default (off);
   - the draw, its log line and the tag;
   - the 19:04:54 Crucible reading breaks the hold in a `rock` round and is held in a `fixed` one;
   - over low rock both arms agree;
   - a stale rock, or a tick with no lowest point, changes nothing;
   - the rock is the top or the gap's floor;
   - a fix inside the rock gives no rock. The 02:01:43 Icebound Snow reading no longer breaks the
     hold, while a fix within the tolerance of the top still does;
   - the tree hands over its lowest point every tick, firing or not;
   - each fix hands its rock to the controller, and a failing lookup never costs the terrain act.

   `tests/test_pullout.py` pins the shipped block and the hand-over on the real tick.

   **Met on 2026-12-10.** `make lint` clean, then `make test`: 5,405 passed, 1 skipped, in 36:55
   (00:53 to 01:30).
2. **The first live session.**
   - A `PULL-OUT TRIAL` line each round.
   - `pullout_floor` on every round in the stats file.
   - In `rock` rounds on high maps, bypass lines naming the rock. In `fixed` rounds, none.

   **The 01:37:58 session (first version, 10 rounds, ended by `z` at 02:43:30 to switch to the amendment):**
   - A `PULL-OUT TRIAL` line in each round (6 `rock`, 4 `fixed`), and `pullout_floor` on all 10 rounds
     in the stats file.
   - The `rock` rounds broke the hold 3 times by the rock and once by the fixed floor (round 1, at
     59 m, naming ADR 192, as D3 says). The `fixed` rounds logged no ADR 222 line.
   - Of the 3 rock breaks:
     - 02:01:43 was on a fix inside the rock (see Consequences).
     - 02:02:09: the pull-out would have bottomed out at 963 m, under rock at 962 m plus 150 m. About a
       second later the aircraft was killed by a gun, too soon for the break to have changed it
       (inferred).
     - 02:27:22 on Countdown: HUD 838 m over rock at 738 m, diving at -18°, with fix and HUD speeds
       agreeing. A crash with no kill card followed 2.5 s later. The black box shows the aircraft
       breaking up in the smoke of a target destroyed in front of it. The last fix put it 400 m over
       the ground with the path clear, so the cause was not the rock it measured (inferred).
   - The session's 4 crashes under the hold, offline (`pullout_ground2.py`, both arms):
     - The fixed floor reached none of them in their last 10 s.
     - The rock floor reached 3 of them, but only 1 at 3 s or more ahead (median lead 0.9 s).
     - Its alarm episodes came 2.90 a round against 0.90, followed by a crash within 10 s 20.7% of the
       time against 11.1%.
     - Four crashes is not a sample. Anomaly 021's December pool is the reference.
3. **The verdict.** By arm: score a round within sessions, crash deaths a round, and breaks a round.
   Read over 40 or more rounds an arm. The rows go in Performance 013.

## Code

- `wingman/controller.py`:
  - `PULLOUT_ROCK` and `PULLOUT_FIXED`, and `_pullout_rock_trial`;
  - `pullout_rock_new_round()`, `set_pullout_fresh_m()` and `set_rock_under_m()`;
  - `_pullout_breaks_holdoff()` and `_pullout_rock_floor_m()`.
- `wingman/behavior_tree.py`: `fresh_pullout_lowest` and `climb_pullout_fresh_fn`.
- `wingman/terrain_service.py`: `TerrainService.rock_under()`.
- `wingman/tick_handlers.py`: it hands over the rock under each fix and the tick's lowest point, and
  draws the arm at the round start.
- `wingman/mission_stats.py`: the `pullout_floor` tag.
- `wingman/config_schema.py` and `wingman/config.yaml`: `rock_share` (default 0, shipped 0.5),
  `rock_margin_m` (150) and `rock_max_age_s` (3.0).
