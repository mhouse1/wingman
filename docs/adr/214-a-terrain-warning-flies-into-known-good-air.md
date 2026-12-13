# ADR 214 — A Terrain Warning Flies into Known-Good Air

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-08 | 1.10.0          |

## Decision

**Verdict, 2026-12-10: the arm is off (`terrain_service.known_air.share` 0), by Validation 5.**

Over 13 sessions (276 rounds, 2026-12-08 21:49 to 2026-12-10 06:03), escape rounds scored 88 a round
less than control rounds within sessions (p 0.022, two-sided, from shuffles of the arm labels among
each session's rounds). Crash deaths were 0.18 a round fewer, and that is not significant (p 0.135).
The rows are in [Performance 012](../performance/012-the-known-air-trial-by-round.md). The decision
below is kept as the record of what flew.

Operator, 2026-12-08: the next high-value item is terrain avoidance, by flying the golden paths
and known-good air. The operator then chose, with `/proceed`, to let the escape break
[ADR 181](181-the-chase-stays-on-its-target-through-missile-and-terrain-warnings.md)'s target
hold while it flies. ADR 181's config note leaves that hold "to be revisited when Design 017
gives a way out that can be trusted". This ADR is that way out, for the escape's hold only.

- **D1. The trigger.** The escape decides on the terrain service's measured warning: `ttc_y` or
  `ttc_m` at or under `warn_s` (3 s). It also decides wherever the map arm of
  [ADR 174](174-the-map-warning-starts-the-emergency-climb-in-half-the-rounds.md) would fly its
  way out, so its rounds are never protected less than that arm's.
- **D2. The choice.** It scores holding course and the five way-out manoeuvres the terrain
  service already projects (climb, left, right, left with climb, right with climb). The score is
  the seconds of each projected path, over the 5 s way-out horizon, that lie in **known-good
  air**. Known-good air is either of:
  - a point the free-airspace record calls free, at least 50 m above a floor that two separate
    passes flew ([Design 017](../hldd/017-terrain-map-from-flight-footage-hldd.md));
  - a point in a golden path's corridor (150 m either side), at least 50 m above the lowest
    altitude any pass flew in that cell.

  Neither counts a point the map's mesh puts inside the ground. Among the paths the mesh calls
  clear for the whole horizon, it flies the one with the most known-good air. Ties go to the
  one that reaches known-good air first, then to the earlier in the map arm's order: holding
  course, climb, left, right, then the climbing turns. If holding course wins, it flies nothing.
- **D3. The fallback.** If no clear path has at least `min_known_s` (1 s) of known-good air, it
  flies what ADR 174's map arm flies for that tick. That is nothing while holding course is clear
  of the mesh. Otherwise it is the side or the climb the mesh projects as the best way out, or the
  climb on the warning when none beats holding course.
- **D4. The hold.** Any act the escape flies, the fallback's included, holds the airframe for
  `hold_s` (4 s) from the last tick that chose one. Meanwhile ADR 181's hold (every round, share
  1.0) does not withhold the terrain turn, and ADR 174's hold-off for an objective in view does
  not refuse the escape's climb at its start. Neither ADR 181 nor the 2026-10-08 hand-back to an
  objective in view takes the climb back once started. After that, the chase takes the airframe
  back as before.

  2026-12-08, first session: the climb-start hold-off was missed. In rounds 1 to 8 it held off 35
  of the escape's first 47 climbs, and one round's escape climbs went unflown before a crash
  ([Performance 012](../performance/012-the-known-air-trial-by-round.md)). It is fixed from the
  next session; that session's escape rounds are counted apart.
- **D5. A per-round trial.** Each round draws `escape` with probability `share` (0.5) or
  `control`, tagged `known_air`. In `escape` rounds the escape replaces ADR 174's way out. ADR 174
  still draws and tags its own arm, but that arm flies nothing in those rounds. In `control` rounds
  wingman flies exactly as before.
- **D6. The record is read, not written.** Each arena's `<arena>-airspace.npz` and
  `<arena>-golden.json`, beside its height map, are loaded on that arena's first escape decision
  and kept. The load takes 58 to 90 ms, a decision over 300 projected points 0.08 ms.
  `make airspace-build` rewrites both files after each session, and the next session reads them.
  A map with no record has no known-good air, so it always takes the fallback.

Code: `wingman/known_air.py` (new), plus:
- `terrain_service.py`: `escape_paths`, `map_act`, `note_act`, `fly_path`, `way_out_act`;
- `tick_handlers.py`: `_escape_act`, the round edge and the terrain turn;
- `controller.py`: `hold_terrain_escape` and `terrain_escape_active`, and both objective hold-offs
  (the climb's start and its hand-back);
- `mission_stats.py` (the tag) and `main.py`.

Config: `terrain_service.known_air`. Tests: `tests/test_known_air.py`, plus a tagging test in
`tests/test_mission_stats.py`.

## Consequences

- Crashes are expected to fall in the `escape` arm. Where they happen is measured: resupply runs
  and chases. The ADR 181 override reaches the chases, where 48% of crashes happen.
- The escape decides more often than the map arm. Its 3 s warning stands on 13.7% of ticks with a
  fix, where the map arm warns at 2 s. Each manoeuvre takes the airframe from a chase or a
  resupply approach for at least 4 s. That can cost kills or re-arms. The trial measures that
  cost; it is not assumed away.
- The golden paths are used as places to escape to, not as routes. ADR 205 and
  [ADR 206](206-follow-a-golden-path-only-when-it-is-on-the-way.md) flew them as routes into the
  rings. Both cost re-arms, and with ADR 206's follower 76 of 220 resupply runs (35%) ended in a
  crash, against 61 of 249 (24%) in control. Route following has been off since 2026-12-04
  (`follow_paths: false`), and this ADR does not turn it on.
- ADR 174's own comparison is muddied from now on. Its arms keep being drawn, but only
  `control`-arm rounds of this trial show what ADR 174 does.

## Evidence (measured unless marked)

Worked out on 2026-12-08 from the logs and stats files:

- **What crashes cost.** A crash is a death with no kill card. Crashes were 31% of two weeks'
  death cards, against 52% enemy missiles and 16% enemy guns. Over December's 1,188 rounds with a
  stats record they were 1.00 of 3.24 respawns a round. Across 7,209 read rounds a death costs
  about 41 points of score: score ≈ 171 + 143 per kill + 61 per assist − 41 per death.
- **Where crashes happen.** The sample is December's 83 h of live time, with 1,116 crashes and
  2,755 shoot-downs among 3,957 deaths at a respawn edge. Each death is classified by the 8 s
  before it, which end 6 s before the respawn edge:

  | Activity | Live time | Crashes | Crashes an hour | Warned before |
  |---|---|---|---|---|
  | First 12 s of a life | 20.0% | 28 (2.5%) | 1.7 | — |
  | Resupply run | 23.0% | 439 (39.3%) | 23.0 | 88% |
  | Target in view | 38.5% | 531 (47.6%) | 16.7 | 83% |
  | Pursuit, no target | 16.5% | 110 (9.9%) | 8.0 | 75% |
  | Climb or other | 1.8% | 8 (0.7%) | 5.3 | — |

- **The warning comes in time.** There is a position fix before 1,051 crashes (94%). The
  service's time to impact fell to 3 s or less before 928 (88%), against 27% of shoot-downs with
  a fix and 13.7% of all 175,992 battle ticks with a fix.
- **The current responses are weak.**
  - ADR 174's map arm, with both trials' arms drawn in the same sessions, about 2,500 rounds an
    arm:

    | | Crash deaths a round | Score |
    |---|---|---|
    | Map arm | 0.89 ±0.02 | 439 ±7 |
    | Control | 0.96 ±0.02 | 456 ±7 |

  - ADR 181 logged 81 withheld terrain turns in December, at most one line per 5 s. With a target
    in view, the pursuit's climb hands the airframe back.
- **There is known-good air to fly to.** In the two newest sessions (2026-12-08, 12:23 and 15:56),
  the record and the golden corridors called 65.8% (STORMBREAK) to 82.4% (STONE FOREST) of
  wingman's own flown ticks known-good. That includes ticks the record was built from.
- **What an avoided crash is worth (inferred).** Halving the warned crashes (0.88 a round) saves
  about 0.44 deaths a round. At 41 points a death that is about 18 points a round. It is more if
  the time not spent respawning turns into kills, because the model's 41 holds kills fixed.

## Validation

Sessions and an offline preview are tracked in
[Performance 012](../performance/012-the-known-air-trial-by-round.md).

1. **The escape flies.** In the first session with the change, `KNOWN AIR TRIAL:` lines draw
   both arms. `escape` rounds log `ESCAPE: act=…` lines, and some of them show a known-air choice,
   not only `choice=fallback`. A held chase logs `kept climbing: the known-air escape holds`.
2. **It costs nothing to run.** No tick-time regression shows, and no `KNOWN AIR:` load warning
   appears in the log.
3. **Manoeuvres do not end in the ground.** Compare the share of `escape`-arm acts followed by a
   crash within 8 s with the map arm's acts in `control` rounds. If the escape's share is higher,
   set `share` to 0. From 2026-12-09 the two are compared within ADR 174's draw. The escape acts
   whatever ADR 174 drew, but a `control` round has map acts only where ADR 174 drew `map`, so
   the overall shares count different acts
   ([Performance 012](../performance/012-the-known-air-trial-by-round.md)).
4. **Crash deaths a round by arm.** Compare the two arms inside sessions that drew both, from the
   `known_air` tag and the missions' `no_card_deaths`. The standard deviation is about 1.0 a
   round (ADR 174's ±0.02 over 2,500 rounds). At that, about 400 rounds an arm show a 0.2
   difference (80% power, two-sided 5%). That is about five days at December's pace of about 180
   rounds a day.
5. **Score and re-arms by arm.** The arm goes off if it lowers score or re-arms at p under 0.05.
   Like ADR 206, it is judged by rounds within sessions.

   **Met on 2026-12-10 for score: the arm goes off.** The read was by rounds within sessions over 13
   sessions (276 rounds: 126 escape, 150 control), to 06:03:

   | Per round | escape | control | Escape minus control, within sessions | p |
   |---|---|---|---|---|
   | Score | 513 | 580 | −88 | 0.022 |
   | Re-arms | 0.27 | 0.37 | −0.11 | 0.117 |
   | Kills | 2.92 | 3.16 | −0.34 | 0.098 |
   | Deaths | 3.64 | 3.63 | +0.10 | 0.587 |
   | Crash deaths | 0.75 | 0.97 | −0.18 | 0.135 |

   - **Not one session.** Escape lost on score in 8 of the 13 sessions. The ten-session read to
     00:43 gave −40 (p 0.323). The three sessions since, all `make r3` (acct3, F-14), lost by 202,
     336 and 335.
   - **The crash advantage faded.** Validation 4's 0.27 fewer crash deaths a round (p 0.040) became
     0.18 (p 0.135).
   - **The config is `known_air: {share: 0.0}`.** `tests/test_known_air.py` pins it: no round is drawn
     or tagged, and ADR 174's way out flies in every round.
