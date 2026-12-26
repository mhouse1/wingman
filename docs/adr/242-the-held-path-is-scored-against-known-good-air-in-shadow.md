# ADR 242 — The held path is scored against known-good air on every fix, in shadow

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-14 | 1.10.0          |

## Decision

On every terrain fix in battle, wingman projects holding course over the way-out horizon (5 s). It scores
that path against known-good air and logs one line after the tick's `TERRAIN:` line:

```
LOWAIR: hold=clear known=4.2/5.0s leaves=4.3s low_agl=212
```

- `hold`: the mesh's time to impact on the held path, or `clear`.
- `known`: the seconds of the path in known-good air, out of the seconds projected.
- `leaves`: when the path first leaves known-good air (`-` if it never does).
- `low_agl`: the path's lowest height over the height map's top surface, in metres.

- **D1.** Known-good air is [ADR 214](214-a-terrain-warning-flies-into-known-good-air.md)'s own query
  (`KnownAir.known`): the free-airspace record where two passes flew, and the golden paths' corridors.
  The held path is `terrain_service.hold_path`, which is `escape_paths`'s `hold` path computed alone.
- **D2.** Steers nothing. It runs whether or not ADR 214's trial is drawn (its share stays 0).
  `terrain_service.known_air.shadow_hold: false` stops the line. A failure is logged through
  `log_suppressed` and never costs the tick its terrain act.
- **D3.** The analysis joins `LOWAIR:` lines to the chase's emergency climbs (`CLIMB — … EMERGENCY` and
  `hard emergency inside a pursuit`, with the tracker holding a target in the 3 s before) and to crashes
  (death card, no kill card). Its question: when a climb broke off a chase, was the path ahead clear on the
  mesh and in known-good air?

## Why

Design 022's revision of 2026-12-14 holds the operator's decision: shot selection is parked, and the
pursuit path comes next. The operator, 2026-12-14: "wouldnt it make more sense to follow the golden
paths? following a path can help wingman avoid terrain". The measurements below are from the logs of
2026-12-10 to 2026-12-14, the operator's takeovers included (scripts beside ADR 241's, in
`test_screenshots/demonstrations/tools/`):

- **The operator launches lower.** Height above the ground at launch has a median of 935 m for the
  operator and 1,659 m for wingman. 31% of the operator's launches are under 600 m, against 10% of
  wingman's (`launch_height.py`).
- **A chase climb almost always loses the target.** There were 1,672 emergency climbs during chases, about
  40 an hour of pursuit. After 82% to 100% of them, depending on what started the climb, the tracker lost
  the target for 5 s or more within 10 s (`chase_climbs.py`).
- **Golden paths flown as routes, or as places to escape to, lost three trials.** ADR 205 and ADR 206
  cost re-arms, and 35% of resupply runs crashed against 24% in control. ADR 214 cost 88 points a round:
  each escape took the jet off its target.
- **The jet's present position is not enough.** A crash followed within 20 s of 21% of the pull-out
  alarms raised while the jet was in known-good air, against 13% outside it, with the climb flown. The
  alarm is about where the dive bottoms out, so the check has to run along the projected path
  (`chase_climbs.py`, `low_known_air.py`).

Holding course is the same path ADR 214 scored. A chase turns toward its target, so over 5 s the held
path only approximates the chase's own. The shadow measures how often the climbs that break chases start
with a clear, known path ahead. It does not change when they start.

## Consequences

- About one more line per fix, about 4,300 a 30-round session (`TERRAIN:` has the same count). The
  projection is one path of 50 steps and one `known` query on its points.
- Nothing flies differently. The next decision, a trial that lets a chase keep its target through an
  emergency climb when the held path is clear and known, waits for Validation 2.
- `escape_paths` now shares its projection start with `hold_path` (`projection_start`). Its paths are
  unchanged (`test_hold_path_is_the_escape_paths_holding_course`). Both helpers are module functions,
  outside `TerrainService`, because the size ratchet (ADR 229) failed the first gate at 01:41: the class had
  grown 19 lines past its ceiling, and `BehaviorTreeHandler` 1 line. The tick's choice between the escape
  and the map arm now takes 2 lines instead of 4, with the same behaviour.

## Validation

1. **The line appears.** In the first session with the change, `LOWAIR:` follows `TERRAIN:` on battle
   ticks with a fix, and no `low_air_shadow` suppression is logged.
2. **The count that decides the trial.** Over at least 10 sessions, of the emergency climbs that break a
   chase:
   - the share with `hold=clear` and the whole path known (`leaves=-`);
   - for those, the share followed by a crash within 20 s, with the climb flown.

   If at least 15% of chase climbs start with a clear, known path, and fewer than 5% of those are followed
   by a crash, a per-round trial follows. That trial keeps the chase on its target through such climbs,
   and it is judged on score within sessions. Otherwise the record does not yet cover the air that chases
   fly low in, and the shadow is recorded as such.

## First session: no line (2026-12-14 02:24, measured)

The first session with the change, `make r3` from 01:58:59, logged 537 `TERRAIN:` lines in 25 minutes and
no `LOWAIR:` line. It logged no suppression and no `KNOWN AIR:` load line. `BehaviorTreeHandler.set_terrain_escape`
keeps the escape only while ADR 214's trial is on, and its share has been 0 since the verdict, so the tick
handed the shadow `None`. Offline, the same objects scored that session's maps (COUNTDOWN: the record loaded
with 158 golden paths).

The setter now also keeps the escape as `_low_air` whenever `shadow_hold` is true, and the tick passes
`_low_air`, so the trial stays off (`_escape` is still `None`). The tick test had set `handler._escape`
directly, bypassing the setter. Its replacement goes through the setter at the shipped share
(`test_the_terrain_tick_logs_lowair_with_the_escape_trial_off`). The 01:59 session is switched to the fixed
tree once the gate passes.

## Validation 1, met (2026-12-14 03:05, the `make r3` relaunched at 03:01:38 on the fix, measured)

- The first fix of the first battle (STONE FOREST, 03:03:56) loaded the record (`KNOWN AIR: … record loaded,
  256 golden paths`), and `LOWAIR:` followed `TERRAIN:` about 1 ms later.
- In the first 44 `TERRAIN:` lines there were 39 `LOWAIR:` lines. The five without one had no ground speed
  carried (`hold_path` returns None, as `escape_paths` does). No `low_air_shadow` suppression was logged.
- `TERRAIN:` `ms=` had a p50 of 14 ms and a p90 of 21 ms over 46 lines, within the usual p90 of about 25 ms.
- First lines: `hold=clear known=0.6/5.0s leaves=0.1s low_agl=576`, then `known=2.3/5.0s`, then
  `known=5.0/5.0s leaves=- low_agl=853`.

**The Validation 2 join** is `lowair_climbs.py`, beside ADR 241's scripts. Its first run, on the first 35
minutes of the 03:01 session (618 `LOWAIR:` lines), is a smoke test, not a result. Of 10 emergency climbs
that broke a chase:

- 1 had a held path that was clear and wholly known;
- 7 had a held path the mesh called clear for 5 s that still left known-good air;
- 2 had a mesh impact ahead.

None was followed by a crash. If later sessions keep that split, the record's coverage limits the trial
more than the mesh does.

**Running count, 04:32** (the 03:01 session alone, 1,791 lines, measured; too few for Validation 2). Of 41
emergency climbs that broke a chase:

| Held path at the climb's start | Climbs | Crash within 20 s |
|---|---|---|
| Clear and wholly known | 5 (12%) | 0 |
| Clear on the mesh, leaving known-good air | 20 (49%) | 0 |
| Mesh impact within 5 s | 16 (39%) | 3 |

So far the mesh alone separates the climbs: 0 crashes after 25 climbs with a clear held path, against 3 of
16 with an impact ahead. Each climb was flown, so this is no counterfactual. Validation 2 needs the full
sample of 10 sessions before it can say whether the gate should be the mesh's clear path rather than known
air.

**The mesh alone, on the larger sample (2026-12-14 05:05, measured).** The logs of 2026-12-10 to 2026-12-14
have no `LOWAIR:` lines, but their `TERRAIN:` lines carry the mesh's time to impact on the straight path:
`ttc_y` over the service's 3 s horizon, and `ttc_m` with the clearance margin. `mesh_clear_climbs.py` uses
the newest `TERRAIN:` line within 2 s before each chase-breaking emergency climb:

| Mesh reading before the climb | Climbs | Crash within 20 s |
|---|---|---|
| Both clear | 937 (55%) | 56 (6.0%) |
| `ttc_y` clear, the margin hit | 182 (11%) | 10 (5.5%) |
| Impact on the straight path | 493 (29%) | 76 (15.4%) |
| No fix within 2 s | 91 (5%) | 4 (4.4%) |

The mesh separates the climbs: 6.0% against 15.4%. Its clear reading still misses Validation 2's bar of
under 5%, and that is with the climb flown. So the early 0 of 25 was a small sample, and a 3 s mesh-clear
reading alone is not a safe gate. The `LOWAIR:` path is longer (5 s) and also asks for known-good air.
Validation 2 still decides on it.

**The first full session** (03:01 to 06:16, 30 rounds, 3,705 `LOWAIR:` lines, measured; session 1 of the 10
for Validation 2). Of 79 emergency climbs that broke a chase:

| Held path at the climb's start | Climbs | Crash within 20 s |
|---|---|---|
| Clear and wholly known | 9 (11%) | 1 |
| Clear on the mesh, leaving known-good air | 37 (47%) | 1 |
| Mesh impact within 5 s | 32 (41%) | 7 |
| No `LOWAIR:` line within 2 s | 1 | 0 |

So far both of Validation 2's bars are missed: the share is 11% against the 15% needed, and the crash rate
is 1 of 9 against under 5%. Nine climbs are too few for a verdict.

**After two sessions** (03:01 to 06:16, and 06:18 to 07:10 with 7 rounds; 4,799 `LOWAIR:` lines, measured). Of
103 chase-breaking emergency climbs:

| Held path at the climb's start | Climbs | Target lost 5 s or more | Crash within 20 s |
|---|---|---|---|
| Clear and wholly known | 13 (13%) | 69% | 1 (8%) |
| Clear on the mesh, leaving known-good air | 47 (46%) | 96% | 7 (15%) |
| Mesh impact within 5 s | 41 (40%) | 88% | 12 (29%) |

Known-good air adds to the mesh's separation: a crash followed 8% of the climbs with a clear and wholly known
path, against 15% of those with a clear path that left known air. Both of Validation 2's bars are still
missed (13% against 15%, and 8% against under 5%).

**Running count, 10:00 on 2026-12-14** (the two sessions above, the operator's 08:07 `make r3` with 4 rounds,
and the 09:06 `make r3` to its fifth round; 6,227 `LOWAIR:` lines, measured). Of 132 chase-breaking emergency
climbs:

| Held path at the climb's start | Climbs | Target lost 5 s or more | Crash within 20 s |
|---|---|---|---|
| Clear and wholly known | 17 (13%) | 71% | 1 (6%) |
| Clear on the mesh, leaving known-good air | 57 (43%) | 93% | 7 (12%) |
| Mesh impact within 5 s | 54 (41%) | 91% | 15 (28%) |
| No `LOWAIR:` line within 2 s | 4 (3%) | 100% | 0 |

The ordering holds as the sample grows, and both bars are still missed (13% against 15%, 6% against under 5%).

**After the 09:06 session's 18 rounds** (ended at 11:20:52 by the liveness guard during MetalStorm's server
maintenance; 7,557 `LOWAIR:` lines over the four logs, measured). Of 147 chase-breaking emergency climbs: clear
and wholly known 17 (12%, a crash after 1, 6%), clear and leaving known-good air 63 (43%, 7 crashes, 11%), mesh
impact 63 (43%, 17 crashes, 27%), no line 4. The 09:06 session's 15 climbs added none to the clear-and-known
group. Its jet was the F-111 Aardvark, where the sessions before flew the F-100 Super Sabre. Both bars are still
missed (12% against 15%, 6% against under 5%).

## Where this stands at the pause (2026-12-14 noon, measured unless marked)

Work paused for a week (operator, 2026-12-14 11:50). The shadow stays on: it costs nothing measurable
(`TERRAIN ms=` p50 14, p90 21) and keeps adding to the count. No trial follows from this ADR yet, and these
findings make one unlikely on its present terms.

**Why a held path leaves known-good air: it goes lower than two passes have flown.** `why_leaves_known_air.py`
(`test_screenshots/demonstrations/tools/`) rebuilds the held path of each chase climb whose path was clear
on the mesh but left known-good air (63 climbs, four logs). Each path is rebuilt from the `TERRAIN:` fix's
track at the line's `speed=`, the HUD height and the `STATE:` line's `vz`. It rebuilt 34; 21 of those come
within 0.5 s of the logged known seconds, so the rebuild is approximate. At the first point outside
known-good air:

| Reason | Paths |
|---|---|
| The cell has a two-pass floor, and the path is below it plus 50 m | 26 |
| The cell was never flown twice | 0 |
| Off the grid | 0 |

The path was below the two-pass floor by a median 322 m (p75 554 m). One pass's floor would have covered
only 3 of the 26. So known-good air means "no lower than two passes have flown here". A chase that dives
leaves it by going lower, not by going somewhere new. The record's floors come down only after flights that
low have survived. More sessions of today's flying will not lift the share of climbs with a clear, wholly
known path toward Validation 2's 15% (inferred).

**Height above the ground does not separate the crashes either.** Among the 78 mesh-clear chase climbs with a
`low_agl`, a crash followed within 20 s after:

| Lowest point of the held path above the height map | Climbs | Crash within 20 s |
|---|---|---|
| Under 100 m | 14 | 1 (7%) |
| 100 to 200 m | 13 | 2 (15%) |
| 200 to 400 m | 14 | 1 (7%) |
| 400 m or more | 37 | 2 (5%) |

**The prize is small.** There were 147 chase-breaking climbs in 59 rounds: 2.5 a round, about 1.4 of them
with a path clear on the mesh. Even if a trial kept every one of those chases without a crash, it reaches a
small part of the 550-point gap to the operator (HLDD 22 Goal 0; inferred). Design 022 records where the
pursuit work goes next.

## Validation 2: failed (2026-12-18, measured)

The shadow ran in every session from 2026-12-14 to 18: 41 logs and 73,133 `LOWAIR:` lines. `lowair_climbs.py`
times a death by the last real HUD reading. Before 2026-12-18 it took any `HUDDIGITS: glyph` line, and those
go on with `alt=None` after a death, so deaths were timed late and the counts above are slightly off. With
that fixed, of 1,737 emergency climbs that broke a chase:

| Held path at the climb's start | Climbs | Target lost 5 s or more | Crash within 20 s |
|---|---|---|---|
| Clear and wholly known | 248 (14%) | 79% | 28 (11%) |
| Clear on the mesh, leaving known-good air | 593 (34%) | 87% | 71 (12%) |
| Mesh impact within 5 s | 589 (34%) | 88% | 153 (26%) |
| No `LOWAIR:` line within 2 s | 307 (18%) | 85% | 69 (22%) |

Both bars are missed: the share is 14% (15% needed), and a crash followed 11% (under 5% needed). On the larger
sample, known-good air separates nothing beyond the mesh: 11% against 12%. The early 6% against 11% was a
small sample. No trial follows from this ADR. The mesh's own split (12% against 26%) stands, and so does the
"Where this stands at the pause" finding that chase climbs are too few to close the gap. Turning the shadow off
is left to the operator. It costs nothing measurable.

Caveat (same day): the last real HUD reading can be the kill camera's, seconds after a death. HLDD 22's
"Resumed" section describes this, and `death_time.py` handles it. The table above may count a crash up to
several seconds late, which barely changes a 20 s window. The two known-air rows stay too close (11% against 12%)
for that to separate them.
