# ADR 232 — Under an Overhang, the Climb Flies the Way Out in Half the Rounds

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-11 | 1.10.0          |

Operator, 2026-12-11, on three `v` screenshots from 04:55:31 to 04:55:47 on Crucible: "why did it nose
up into the mountain". Then `/proceed` on the recommendation that followed the count below.

## Decision

- **D1. A per-round trial, `overhang`.** The arm is `way_out` with probability
  `terrain_service.overhang_way_out.share` (0.5), else `climb`. It is drawn at the terrain service's
  round edge and logged as `OVERHANG TRIAL: round N — way_out arm (ADR 232, share 0.50)`. The stats
  file tags the round `overhang`.
- **D2. In a `way_out` round, a climb's start under an overhang flies the way out instead.** "Under an
  overhang" means the latest terrain reading with a fix, at most `max_age_s` (2 s) old, puts the
  aircraft in an overhang's gap ([ADR 215](215-the-terrain-service-sees-the-air-under-an-overhang.md),
  the `under_overhang` reading). A fix inside the rock does not count. The way out is that reading's
  best Design 020 candidate:
  - a turn (`left`, `right`, or either with the climb) flies the terrain turn to that side. It
    honours [ADR 181](181-the-chase-stays-on-its-target-through-missile-and-terrain-warnings.md)'s
    chase hold, as the map arm's turn does;
  - holding course, or no table because holding course is clear for `decide_s`, flies nothing and
    withholds the climb;
  - `climb`, when climbing is itself the best way out, lets the climb fly.

  The climb leaf starts again on each tick it stays selected, so the decision is taken again each
  tick. Out from under the rock, the climb flies.
- **D3. Both arms log the decision, once an episode.**

  ```
  OVERHANG: a climb asked for under the overhang, way_out arm: the way out is right, flown instead (ground 1390 m) (ADR 232)
  OVERHANG: a climb asked for under the overhang, climb arm: the way out is right, the climb flies (ground 1390 m) (ADR 232)
  ```

- **D4. The judgement is crashes after these lines, by arm.** The outcome is a death with no kill card
  within 10 s of an `OVERHANG:` line. Score a round within sessions and crash deaths a round go beside
  it. This departs from Design 022's rule that a new trial is judged on score. Score a round cannot
  resolve the trial's effect: 52 such climbs came in 1,786 finished December rounds, about one round in
  34 (a lower bound, measured).
- **D5. Only the start of a climb.** A climb that starts in open air and then flies under the rim is
  not changed. Neither is the chase's own pitch-up, which flew the 04:55 aircraft into the rim after
  the climb had handed back.

## Consequences

- **The case** (measured over 96 logs, 2026-12-01 to 2026-12-11 05:40). Each emergency climb start
  was located from its last fix, no older than 2 s, and the HUD altitude. The height map's `in_gap`
  test is the one the service runs live.

  | Emergency climb starts… | Climbs | Crash within 10 s | Killed within 10 s |
  |---|---|---|---|
  | under an overhang | 52 | 22 (42%) | 2 (4%) |
  | in open air | 3,182 | 370 (11.6%) | 272 (8.5%) |
  | inside the rock (a bad fix) | 139 | 43 (31%) | 8 (6%) |
  | with no fix within 2 s | 2,726 | 368 (13.5%) | 201 (7.4%) |

  Fisher's exact test puts the overhang row against open air at p 3×10⁻⁸. 44 of the 52 were on
  Crucible, with 20 of the 22 crashes; the rest were on Countdown, Stormbreak and Icebound. 52 is a
  lower bound: 44% of climb starts had no fix, nearly all for want of a compass reading.
- **The 04:55 crash, 2026-12-11.** The pull-out alarm's fixed 600 m floor asked for the climb at
  04:55:37. The rock under the fix was 9 to 63 m below; the danger was the rim above. ADR 181 held
  the climb off while the crown was in view. The jet flew through the crown at 04:55:44.15, the hold
  lapsed, and the climb started at 04:55:44.7 with the rock's top 1,390 m above a HUD altitude of
  462 m. After the climb handed back at 04:55:47.98, the chase pitched up for an enemy icon. The
  terrain service saw the underside within its margin, 0.8 s out, and the jet crashed at about
  04:55:53.7.
- **The sample is slow.** With about five overhang climbs a day split between the arms, a fall from
  42% to 20% needs about 70 climbs an arm, or about four weeks (inferred).
- **Withholding the climb is not doing nothing.** Holding course is chosen only when the service's own
  projection, gap-aware since ADR 215, finds it clear or the latest to meet rock.
- **Room under ADR 229.** `BehaviorTreeHandler` and `MissionStatsTracker` were at their ceilings, so
  this change made room by moving code without changing what it does:
  - ADR 214's `_escape_act` moved to `known_air.escape_act`.
  - The ten round-tag branches of `MissionStatsTracker._on_event_locked` became one table,
    `_ROUND_ARMS`.
  - `make size-ratchet` lowered both classes, and dropped `_on_event_locked` (85 lines, under 120).

## Validation

1. **Tests.**
   - `tests/test_overhang_way_out.py`:
     - the way out from a reading;
     - the default (off) and the shipped share;
     - freshness, a fix-less reading, open air, a fix inside the rock;
     - the turn, a running turn not restarted, holding course, the climb kept where it is the way
       out and in the `climb` arm;
     - one line an episode;
     - the round draw and tag;
     - the handler's climb start.
   - `tests/test_known_air.py` and `tests/test_mission_stats.py` pass unchanged in what they check.
   - `make lint && make test` green.
2. **The first live session.** An `OVERHANG TRIAL` line each round; `overhang` on every round in the
   stats file; `OVERHANG:` lines on Crucible in both arms.
3. **The verdict.** After 40 or more `OVERHANG:` episodes an arm: crash within 10 s by arm, with score
   a round within sessions and crash deaths a round beside it. Recorded in a performance document.
   The trial stays at 0.5 until then.

## Code

- `wingman/overhang_way_out.py`: `OverhangWayOut` (on `RoundTrial`), `way_out_side`.
- `wingman/tick_handlers.py`:
  - `set_terrain_service(..., overhang)`;
  - the draw at `_terrain_round_edge`;
  - each reading noted in `_observe_terrain`;
  - the check at `_start_climb`;
  - `_start_terrain_turn(side)`.
- `wingman/main.py`: the trial passed on the existing `set_terrain_service` line.
- `wingman/config_schema.py`: `terrain_service.overhang_way_out` (`share` 0.0, `max_age_s` 2.0);
  `wingman/config.yaml`: `share: 0.5`.
- `wingman/mission_stats.py`: `_ROUND_ARMS`, with the `overhang` row.
- `wingman/known_air.py`: `escape_act`, moved from the handler.
- `tests/size_ratchet.json`: lowered.
