# ADR 205 — Fly resupply runs onto the best golden path, as a per-round trial

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-11-28 | 1.9.5           |

## Verdict (2026-11-30): the follow arm is off

`terrain_service.golden_paths.follow.share` was 0 from 2026-11-30 05:10 to 07:10, first flown by the
session after the operator's 02:12 `make r1` session. `GOLDENPATH:` kept logging. From 07:10 the
trial flies again with a new follower,
[ADR 206](206-follow-a-golden-path-only-when-it-is-on-the-way.md): only a path nearly on the way,
handed back at the path's own re-arm point, its altitude followed. `tests/test_golden_follow.py`
pins ADR 206's rule in the shipped config.

**Once the follower moved the aircraft, it cost re-arms** (measured, `airspace-shadow.py --by-arm`,
rounds permuted within each session, 20,000 draws):

| Period | Follower | Re-arms in follow rounds | Re-arms in control rounds | p |
|---|---|---|---|---|
| 2026-11-28 11:32 to 11-29 06:16 (8 logs) | moved nothing ("Does the follower move the aircraft?") | 11 in 72 | 8 in 76 | 0.62 |
| 2026-11-29 06:16 to 11-30 04:56 (11 logs) | compass checked against the track: reached the path leg in 25% of stretches with the roll, against 13% on control, and ended 515 m off the path, against 800 m | 11 in 111 | 23 in 99 | 0.034 |

- In the second period the loss is in the runs the follower engaged: 8 re-arms in follow rounds
  against 21 in control rounds (p 0.011). Runs it never engaged re-armed equally (3 of 83 and 2 of 46).
- It is mostly the entry leg, the detour to the point 1.5 km before the path's re-arm end. Follow
  runs with the roll that never reached the path leg re-armed 4 of 40 times, against 17 of 62
  engaged control runs that never reached it.
- Crashes per run did not separate: 39 of 148 against 26 of 119 (Fisher p 0.47).
- The run-level test misleads here. On the first period it read z +2.27, from a follower that moved
  nothing. Rounds are the unit the trial draws, so the script now tests rounds.

**Two defects a new follower must fix** (measured on the 2026-11-30 01:37:37 run, Icebound Snow,
`logs/wingman_20261130_021158.log`):

- **The aim stops at the path's re-arm end.** That point is the fix 3 to 6 s before the confirmed
  re-arm, so it can lie short of the ring. The handback is measured to the ring site's centre (800 m).
  Here the path ended 1.2 km from the site, so the jet passed the aim with no handback. The follower
  then commanded a full turn back (`rel=+151` to `+163`, `steering-rear-commit`) for 6 s, with no
  marker in view, until the terrain warning. It happened in 5 of the 57 follow runs with the roll,
  and none of the 5 re-armed.
- **It follows in plan only.** It flew the path 540 to 830 m above it, and the marker left the view
  at 01:37:46, 9 s after the engage.

## Decision

This is the flown half of [Design 017](../hldd/017-terrain-map-from-flight-footage-hldd.md) phase 5.
The shadow half found that resupply runs almost never arrive on the best path's heading. Phase 5a
found that arriving from the best side of the ring is worth about 9 more clean re-arms per 100 runs.

- **D1 — steer toward a point on the map (built).** `wingman/map_steer.py` turns a point into the
  roll error the engage and seek-center steering already hand to `Controller.orient_nose_to_target`.
  The error is the point's bearing from the position fix, less the compass heading (`hdg=`), scaled
  so that 90 deg is full deflection. It has a 12 deg deadzone, and a point behind (150 deg or more)
  commits the turn to one side until it is within 90 deg of the nose. With no heading it commands
  nothing. Nothing flies on it until D2 is built.
- **D2 — the follower (built 2026-11-28, `wingman/golden_follow.py`).** In a resupply run, it
  takes over the run's own steering when all of these hold:
  - the ring the shadow names (`GOLDENPATH:`) is ahead, at most 45 deg off the heading;
  - the ring is within `follow_start_m` (4 km);
  - the ring has a golden path;
  - the aircraft is not already on that path's heading.

  It steers for the path's entry point, the path point `entry_m` (1.5 km) before its re-arm end.
  Once within `capture_m` (400 m) of the path, it steers for the point `lookahead_m` along the path
  toward the ring. Within `handback_m` (800 m) of the ring it hands back to the marker seek. It also
  hands back when the fix is more than 3 s old or the compass reads nothing.

  Since 2026-11-29 it keeps the ring it engaged, with that ring's path, while the ring is within
  `keep_ring_deg` (120 deg, a starting value) of the nose, even when the shadow names another ring.
  It measures its own distance to the ring for the handback. It still lets go when that same
  ring's best path changes. Before, it let go whenever the shadow's ring changed. The shadow picks
  its ring from the 6 s track, which the follower's own turn moves: 5 of 17 follow releases on
  2026-11-28 were "the ring headed for is now N".

  It trusts the compass only while it is within 90 deg of the track between consecutive fixes.
  Otherwise it holds the engagement and steers nothing (`compass-off-track`), and it does not
  engage. Near vertical the compass flips: on 2026-11-29 at 05:01:51, pulling out of a -205 m/s
  dive, it read 51 deg on a 265 deg track. The follower let go of a ring 18 deg off the nose as
  "169 deg off", and on the follow arm it would have steered the wrong way. The first live
  keep-ring release (04:59:35) was a real turn away (compass 175 to 49 deg, the fixes turning with
  it) and still lets go. Rings without a path are
  left alone. It steers in plan only: the altitude stays the run's own. It replaces only the run's
  marker seek. Terrain and time-to-ground emergencies, climbs and the flare roll still outrank it.

  How it is wired:
  - The tick decides on each fix, from the `GOLDENPATH:` reading and the compass heading, and
    logs `GOLDENFOLLOW[<arm>]:`. It steps after `note_padlock_center_dot`, and gives no heading
    unless this tick's padlock state is confirmed off: the compass reads the camera otherwise.
  - On the `follow` arm it hands the roll error to the controller (`set_golden_follow`). The
    pursuit loop applies each error once, as one tap (`kp` 0.6 x the error, 0.15 to 0.8 s), at
    most `max_fix_age_s` (3 s) after the fix.
  - The roll branch sits after the climb-out and before the marker steering, and only while the
    run steers for resupply: the marker has the steering, or the racks are empty. A yield, the
    descent and the climb-out keep it out.
  - It logs `the golden-path follower has the roll` and `let go of the roll`.
- **D3 — a per-round trial (built).** The arm is drawn per round, `terrain_service.golden_paths.follow.share:
  0.5`, and tagged `golden_follow` (`follow` or `control`) in the round record. A `control` round
  flies as today and logs what the follower would have steered. The schema default is 0 (off), so
  setting the share to 0 is the switch to turn it off. `wingman/config.yaml` set 0.5 until
  2026-11-30, and sets 0 since (Verdict).
- **D4 — the jet sets how often a session re-arms, not the account.** Accounts differ only in
  their jets and jet levels (operator, 2026-11-29), and the jet changes between sessions on the
  same account. On 2026-11-28 the F-16 sessions re-armed 2 times in 59 runs, and the SU-34
  and SU-57 sessions of 11-28 21:57 to 11-29 03:44 re-armed 12 times. The 08:23 session (`JET NAME: F-10O`)
  flew 3 resupply runs in 12 rounds: its jet reads 4 missiles and seldom runs out. Record the jet
  (`JET NAME:`) on each row.

The distances in D2 and the tap are starting values, declared in `wingman/config_schema.py`
(`terrain_service.golden_paths.follow`). They have not been tuned.

## Consequences

- The leg to the entry point is not proven free air. The golden path itself is flown air, but the
  aircraft may cross unknown ground on the way to it. The record's query cannot gate a path yet
  (Design 017, "Phase 2 results"), so crashes per run are the safety measure.
- The follower has 10 to 20 s to work. A run that re-armed lasted a median 27 s, and the ring it
  reached was named 10 s out in 76% of re-arms and 20 s out in 67%. At 20 s the aircraft was a
  median 2,020 m off the best path.
- Stone Forest will carry the trial. It gave 18 of the 25 arrivals. 3 of Crucible's 4 were at
  ring 0, which has no golden path, and Stormbreak has none at either ring. Those rings are not
  followed until someone flies re-arms there by hand.
- The outcome verdict is slow. Telling 9 points apart takes a few hundred runs per arm, and only
  about a third of runs reach a ring.
- The run's own steering is unchanged on `control` rounds and outside D2's conditions.

## Evidence

All measured; the tables are in Design 017.

- **Phase 5a** (737 runs at a ring site, 9 days, held out by day): runs from the best known side
  of their ring re-armed cleanly 41% of the time, against 24% from other sides. Within each ring
  (Mantel-Haenszel over 12 rings) the best side gave z 2.83 and an odds ratio of 1.93.
- **Phase 5b** (`scripts/airspace-shadow.py`, 169 runs, 2026-11-27 17:54 to 11-28 05:32): 2 of 20
  arrivals came in on the best path's heading. 10 s out the aircraft was a median 620 m off the
  best path, and 20 s out 2,020 m.
- **The heading convention.** The compass and the fix share 0 deg along +z, 90 deg along +x,
  clockwise. `hdg=` sat a median 3 to 6 deg from the track between consecutive fixes in 12 arena
  sessions in two logs. The mirrored convention was a median 28 to 67 deg off.
- **D1 against real flight** (`scripts/airspace-steer.py`, 103 logs, 2026-11-20 to 11-28). The
  target is each re-arm point; the fixes are the 15 s before it.

| Point off the nose | Turns of 10 deg or more in the next 3 s | Agreed in sign with D1 |
|---|---|---|
| 12 to 45 deg | 216 | 97% |
| 45 to 90 deg | 60 | 92% |
| 90 to 150 deg | 33 | 94% |
| 150 to 180 deg | 4 | 2 of 4 (either way reaches it) |

  The point was inside the deadzone on 84% of 2,641 fixes (median 2 deg off the nose). This
  checks the geometry, not the gains: wingman flew on its marker seek. Toward the nearest ring
  site instead, the turns agreed only 56% of the time (528 commands), because a run homes on its
  ring only in its last seconds.

## Validation

1. **The mechanism, in a few sessions.** `follow` arrivals come in on the best path's heading more
   often than `control` arrivals (10% at Phase 5b). If they do not after 20 `follow` arrivals,
   the chase cannot follow a point this way, and the trial stops.
2. **Safety.** Crashes per run on `follow` are no higher than on `control`, the 18 approach
   crashes within 1.5 km of a ring among them.
3. **The outcome.** Clean re-arms per run by arm. Hundreds of runs are needed before a difference
   of 9 points means anything.
4. Score per round by arm (`round-scores.py`), randomized within sessions. It is noisy (SD about
   200) and is not the verdict.

| Session | Code | Game UI | follow rounds | control rounds | follow arrivals on the best heading | control | crashes per run, follow vs control |
|---|---|---|---|---|---|---|---|
| not yet flown | follower built 2026-11-28; gate lint clean, 4,995 passed (the first run failed a source-order test: the follower read the padlock state before the tick refreshed it, now stepped after `note_padlock_center_dot`) | content 2026-10-28_08-50 | - | - | - | - | - |
| 2026-11-28 11:32-14:35 (operator), F-16 | as built | content 2026-10-28_08-50 | 15 | 15 | 0 of 1 | 0 arrivals | 9 of 21 vs 2 of 15 |
| 2026-11-28 14:35-16:35 (operator), F-16 | as built | content 2026-10-28_08-50 | 10 | 7 | 0 arrivals | 0 arrivals | 1 of 8 vs 0 of 9 |
| 2026-11-28 16:38-17:29 (operator), F-22 and others | as built | content 2026-10-28_08-50 | 5 | 2 | 0 arrivals | 0 arrivals | 0 runs vs 1 of 5 |
| 2026-11-28 17:29-18:09 (operator), J-10 and SU-47 | as built | content 2026-10-28_08-50 | 5 | 1 | no runs | no runs | no runs |
| 2026-11-28 20:04-21:36, `make r1` (operator, ended on z), A-10 | as built | content 2026-10-28_08-50 | 9 | 6 | 0 arrivals | 0 arrivals | 1 of 8 vs 1 of 1 |
| 2026-11-28 21:57-11-29 00:58, `make r` (30 rounds, ADR 202 cycle), SU-34 | as built | content 2026-10-28_08-50 | 12 | 18 | 0 arrivals (3 re-arms, all 1.8 to 5.7 km from the named ring) | 0 arrivals | 4 of 13 vs 5 of 15 |
| 2026-11-29 00:58-03:44, `make r` session 2, SU-34 and SU-57 (24 rounds; ended by the operator's `z` in GAME_STARTING, `injected=False`) | as built | content 2026-10-28_08-50 | 8 | 16 | 1 of 4 | 3 of 3 | 3 of 13 vs 3 of 21; none within 10 s of the roll |
| 2026-11-29 03:44-06:16, the operator's `make r2`, MIG-31 and others (19 rounds; ended by the operator's `z` in GAME_STARTING) | D2 keeps its engaged ring (`keep_ring_deg` 120) | content 2026-10-28_08-50 | 8 | 11 | 0 of 1 | 0 of 2 | 0 of 7 vs 2 of 11; follow stretches with the roll a median 26 s (11 s before), 0 of 7 reached the path leg, 4 ended with the run |
| 2026-11-29 06:16 to 11-30 04:56, 11 logs: the operator's `make r3`, then their sessions and the `make r1` loop from 19:33. F-4, SU-57, MIG-31, F-10O, Mirage 2000, J35 Draken, JAS39, F-15 | and the compass trusted only within 90 deg of the track | content 2026-10-28_08-50 | 113 | 99 | 2 of 7 | 4 of 19 | 39 of 148 vs 26 of 119; re-armed 11 of 148 vs 23 of 119 (Verdict) |
| from 2026-11-30 05:39, the `make r1` loop's relaunch (pid 2538216) | follow arm off (`share: 0`) | content 2026-10-28_08-50 | - | - | - | - | To 06:10, the first 5 rounds: no `GOLDEN FOLLOW TRIAL:` or `GOLDENFOLLOW` line, 158 `GOLDENPATH:` lines, no error (measured). Round 2's lobby read the map as "JADRON" and the minimap identified Stormbreak (score 0.92) |
| from the first session boundary of the operator's `make r2` loop (started 2026-11-30 06:58) | ADR 206's follower (`share: 0.5`) | content 2026-10-28_08-50 | - | - | - | - | Tracked in ADR 206 |
| **total to 2026-11-29 00:58** | | | 56 | 49 | 0 arrivals | 0 arrivals | 15 of 50 (30%) vs 9 of 45 (20%), Fisher p 0.35 |

**Watch item: the capture checks distance, not heading.** On 2026-11-29 at 06:32:36 (Stormbreak,
follow arm) the aircraft came within `capture_m` of the entry point heading 183 deg. The path
from there runs north-west, so the path leg asked for a 104 deg turn. `Climb` then took the
steering, and the follower let go as "the ring is 133 deg off the nose". Over all 18 captures
in the trial logs to then, 12 needed a turn under 45 deg, 5 needed 45 to 90 deg, and this was
the only one over 90 deg. On the follow arm, 7 of 8 were under 45 deg. If more follow captures
come in over 90 deg, accept a capture only within 90 deg of the path's heading, and steer for a
point further back along the path otherwise. It is not changed yet: one case, and the session
that showed it is the first with the compass check.

Read on 2026-11-28 with `scripts/airspace-shadow.py --by-arm` (added that day). Since 2026-11-29
an arrival must be within `ARRIVE_RING_M` (1 km) of the ring the shadow names. 4 of the 5 follow
re-arms to 00:58 were 1.6 to 5.7 km from it (Icebound Snow, Crimson Canyon, Stormbreak), so they say
nothing about the path; before the trial, re-arms were a median 215 m from it on Stone Forest (18)
and 269 m on Crucible (4). Over all shadow logs the filter drops 7 of 32 re-arms and leaves Phase
5b's verdict as it was: 2 of 18 arrivals on the best heading (11%). Whether the ring sites are
incomplete on those maps or the fix is wrong there is not known; Icebound Snow fixes log
`inside_ground` at ttc 0.1 s for whole stretches.

To 00:58 on 11-29, 3 of the 15 follow-arm crashes came within 10 s of the follower holding the roll
(none in the 21:57 session), and in runs it engaged, 8 of 29 crashed on follow and 4 of 26 on control
(Fisher p 0.34).

**Does the follower move the aircraft?** No, not measurably, as of 2026-11-29 02:40 (all trial
logs, `--by-arm`'s stretch table). Each stretch runs from the follower's engage line to its
release, on both arms. Control stretches are the ones the follower would have steered, flown by
the marker seek.

| Stretch | Count | Reached the path leg | Off its aim point, start and end (deg) | Off the best path, start and end (m) | On the best heading at the end | Ended on a ring change |
|---|---|---|---|---|---|---|
| control | 47 | 15% | 27, 57 | 1,399, 703 | 15% | 13 of 47 |
| follow, had the roll | 32 | 16% | 25, 38 | 1,367, 836 | 16% | 12 of 32 |
| follow, never had it | 16 | 6% | 22, 58 | 1,512, 836 | 6% | 8 of 16 |

With the roll, the follower keeps the nose nearer its aim point (38 deg at the end against 57),
but the aircraft ends no nearer the path and no more often on its heading. Waiting for Validation
1's 20 arrivals will not change that. The next change is D2's authority: keep the roll while the
marker seek drops out (`target_nearer`), and keep the engaged ring while it is within reach of
the nose, rather than re-checking the 45 deg window on every fix.

From the 2026-11-28 read:

- **Validation 1 has no data yet.** 2 of 67 runs re-armed, both on the follow arm, and one of them
  arrived at a ring with a golden path. Most of the day flew the F-16, which seldom re-armed (D4).
- **Validation 2: the follow arm crashed more, but mostly without the follower.** The follower held
  the roll in 14 of the 37 follow runs. 3 of the 11 follow crashes came within 10 s of it holding
  the roll. The other 8 were in runs it had let go of more than 10 s before the crash or never
  steered. Among runs the follower engaged (logged on both arms), 5 of 19 crashed on follow and 2 of
  16 on control (Fisher p 0.42). Watch it, do not act on it yet.
- **It holds the roll in bursts.** The roll branch runs only while the marker seek does, and the
  marker seek drops out whenever a target is nearer (`target_nearer=True`). At 14:14:19 the
  follower took and dropped the roll twice in one second. Its own turn may also move the ring out
  of the 45 deg window it re-checks on every fix: 5 of 17 follow releases were "the ring headed for
  is now N", against 3 of 15 on control (inferred, not shown).
