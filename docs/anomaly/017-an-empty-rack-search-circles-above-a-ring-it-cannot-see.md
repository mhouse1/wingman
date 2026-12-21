# Anomaly 017 — An Empty-Rack Search Circles Above a Ring It Cannot See

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-03 | 1.10.0          |

> **Cause found 2026-12-20:** [Anomaly 027](027-the-resupply-pin-moved-out-and-the-search-went-blind.md).
> From about 2026-12-02 the game draws the resupply pin on a larger ring, and the pin detector
> stopped reading it. The search circled with the pin on screen, so it had no direction to fly.

## Summary

With every rack empty, the resupply search steers only by what is on screen. When the ring is close
but far below the aircraft, its marker is under the camera's view. The search then rolls in a
continuous turn and never descends far enough to see it.

On 2026-12-03 at 02:44 on Crimson Canyon (SU-35, the operator's `make r` session from 01:14), it
circled 500 to 750 m from ring 5 for 80 s. It was about 1,850 m above the ring and sank only from
3,300 to 2,800 m. The round ended at 02:46:10 with no re-arm. The operator's 'v' screenshot at
02:45:14 (`tests/test-output/screenshot_20261203_024514.png`) shows it: 3,023 m, 630 KPH, both
racks 0, and two resupply markers on the minimap.

Wingman knew where the ring was and how high it lay (the ring site and its golden paths). Nothing
steers by that once the marker is out of sight near a ring.

## Evidence (measured, from the session's log)

| Time | Event |
|---|---|
| 02:43:56 | `RESUPPLY: missiles exhausted ... searching for resupply`; both racks empty (`search=True`). |
| 02:44:19.6 | The follower (ADR 206 D7) engaged path #112 into ring 5 (detour 91 m; the ring's best is #110). |
| 02:44:20.1 | `TERRAIN WARNINGS AGREE: LOOM and ESCAPE` (a wall behind the resupply). The emergency climb started at 02:44:21.2. |
| 02:44:23.2 | The climb handed back for the marker in view. `STALL PREVENTION` then held the afterburner. |
| 02:44:23 to 02:44:33 | The aircraft rose from about 1,700 m to 3,300 m, the nose at +42 deg. The follower's two altitude down pulses (02:44:28.5 and 02:44:31.6, path at 1,383 and 1,414 m) did not turn it. |
| 02:44:33.0 | `GOLDENFOLLOW[follow]: state=release ring=5 path=#112 (750 m from the ring: the marker seek has it)`. The aircraft was at about 3,250 m, against the path's 1,414 m. |
| 02:44:33 to 02:45:55 | `search=True marker=-` on every tick. The heading swung 110 to 130 deg every 4.5 s (184, 70, 298, 175, 34, 250, ...): a full turn about every 14 s. |
| 02:44:33 to 02:45:55 | 49 `LOOKDOWN: nose-down pulse 0.15s` taps. The flight path stayed at -1 to -6 deg against the -20 deg they aim for. |
| 02:46:10 | `GAME_BATTLE → GAME_END_B`, with no re-arm. |

**Why the search cannot recover** (measured from the config and code):

- **No map steering.** The search roll (`roll_on_miss`) circles wherever the aircraft is. It does not
  steer toward the ring site the map knows.
- **The follower does not take over.** It engages only between `entry_m` (1,500 m) and
  `follow_start_m` (4,000 m) from the ring, and it had already handed back.
- **The look-down taps are too weak.** They are 0.15 s, one per altitude reading. In a continuous bank
  they held the path at -1 to -6 deg.
- **The look-down stops at 2,300 m.** It runs only above `search_floor_m: 2300`, and this ring lay at
  about 1,400 m.

**How the aircraft got there** (not addressed here): the emergency climb and the stall prevention's
afterburner carried it 1,600 m above the path in 10 s. The follower's altitude law pulses once per
flight-path sample, no sooner than 3 s apart, and cannot turn a +42 deg climb.

## How often (measured)

These are searches with every rack empty and no marker on screen for 20 s or more. There are 33
logs, from the first ADR 206 session (2026-11-30 09:xx) to 02:46 on 2026-12-03 (scratchpad
`blind_search.py`).

| Ended | Follow rounds | Control rounds |
|---|---|---|
| marker seen | 7 | 9 |
| died | 4 | 2 |
| round over | 5 | 0 |
| search ended | 4 | 1 |
| re-armed | 0 | 1 |
| total | 20 | 13 |

- They lasted 20 to 126 s.
- Only 2 of the 33 began within 10 s of a follower handback. This is mainly a gap in the search
  itself, on both arms.
- The 5 that ran out the round were all on the follow arm. That is suggestive, but the counts are
  small (inferred).

## Fix

[ADR 206](../adr/206-follow-a-golden-path-only-when-it-is-on-the-way.md) D8, the ring return by the map.
On the follow arm, when the run is seeking with no marker on screen and no golden path engaged, the
follower steers for the ring site and pulses the nose toward the ring's height. That height is the
median re-arm altitude of its golden paths. It hands back the moment the marker is on screen. The
control arm logs what it would have steered.

The fix was built and gated in a worktree (lint clean; 5,126 passed). It was copied into the main
tree at 03:37:42 on 2026-12-03, in round 6 of the 03:01 session. The first session with it is the
next launch. To check it there, look for `state=return-start` and
`the ring return has the roll (ADR 206 D8)` on the follow arm. Then rerun the blind-search count
(`blind_search.py`): the 20 s searches with no marker on screen should fall on the follow arm and
stay as they were on the control arm.

**First session with D8** (measured): 2026-12-03 04:20 to 04:57, the operator's `make r2`, 4 rounds
(3 follow, 1 control).

- No blind search of 20 s or more, against 4 in the 03:01 session without D8 (3 control,
  1 follow).
- 11 ring returns.
- 4 re-arms came during a ring return or 2 s after one. At 04:36 on Crucible, ring 4, the ring
  return had the roll 28 s and came within 47 m of the ring.

Three follow rounds are far too few for a verdict. The watch on the next `make r3` session
(04:58) alarms on any blind search of 20 s or more.

**Second session with D8** (measured): 2026-12-03 04:58 to 08:11, `make r3`, 30 rounds (13
follow, 17 control).

- Searches with every rack empty and no marker on screen for 20 s or more, with neither the
  follower nor the ring return steering: **0 on the follow arm, 3 on the control arm** (06:04,
  and twice at 08:10).
- The watch's first version also counted 20 s searches the follower or the ring return was
  steering by the map. At 05:33 the two passed the roll between them toward ring 0 for about
  50 s, with no circling, so those are no longer counted.

Over both D8 sessions it is 0 on the follow arm against 3 on the control arm, in 16 and 18 rounds.
Re-arms per round, 15 in 16 against 13 in 18, are not separated (p 0.63). The ring heights
were rebuilt from the rings' own re-arms at 08:13 (ADR 206 D8, revised).

## Outcome (2026-12-04, measured)

These are 218 rounds over eight sessions, from 2026-12-03 04:20 to 12-04 06:06. The count is of
searches of 20 s or more with every rack empty, no marker on screen, and neither the follower nor
the ring return steering by the map:

| Arm | Rounds | Blind searches |
|---|---|---|
| Follow (the ring return on) | 111 | 1 |
| Control (logged only) | 107 | 14 |

- **The circling is fixed where the ring return flies.** The one follow-arm case was on Icebound,
  with the nearest ring 4.5 km off, beyond the ring return's `ring_return_max_m` (4 km).
- In the runs no golden path engaged, where the ring return acts, the follow arm re-armed
  25 times against 17.
- The same data shows the golden-path following that shares the arm costs re-arms (p 0.012). So
  from 2026-12-04 the follow arm flies the ring return without golden paths (ADR 206 Verdict).
- The fix covers only the follow arm's half of the rounds. The control arm still circles,
  14 times in 107 rounds. Putting the ring return in every round is the next decision once its
  own trial reads.

## Open

- The climb that put the aircraft 1,600 m above the path in 10 s.
- Rings with no golden path have no recorded height, so D8 steers for them in plan only.
- **Rings beyond the ring return's reach (4 km).** At 16:22:54 on 2026-12-04 (follow round 6
  of the 15:51 `make r3` session, Icebound) the racks emptied 4,365 m from ring 0, so the ring
  return did not start, by design. It is the second follow-arm blind search since D8, and both
  began 4.4 to 4.5 km from the ring. A wider `ring_return_max_m` is not worth it yet (measured,
  302 rounds from 2026-12-03 04:57 to 16:36 on 12-04, scratchpad `blind_by_reach.py`):
  - No-marker stretches that began 4 to 6 km from a ring: 16 on the follow arm and 11 on the
    control arm. Their medians were 7.6 s and 5.1 s.
  - Only 2 of those 27 ran 20 s or more, one on each arm.
  - No stretch that began beyond 6 km ran 20 s or more.

  Reaching 6 km would steer about 27 stretches by the map to cover 2. Revisit it if the
  4 to 6 km band keeps producing long searches.

## Not resolved (2026-12-06, measured)

The operator's 'v' screenshot at 09:39:44 (`tests/test-output/screenshot_20261206_093944.png`)
shows it again. Crimson Canyon, F-14, Phoenix 0/6, control arm. The emergency climb at 09:39:05
lifted the aircraft from 1,750 to 2,650 m. It then circled at about 2,450 m for 59 s above ring
heights near 410 m, and the round ended at 09:40:11 with no re-arm.

Over the 325 rounds from 2026-12-04 19:11 to 12-06 09:40, the ring return did not fix it either:

| Arm | Rounds | Re-arms | Searches of 20 s or more, no marker | Of them steered by the ring return | Ended by a death or the round's end |
|---|---|---|---|---|---|
| Follow (ring return) | 167 | 41 | 16 | 16 | 10 |
| Control | 158 | 64 | 10 | 0 | 7 |

- The follow arm re-armed less (p 0.032), so the ring return is off
  ([ADR 206](../adr/206-follow-a-golden-path-only-when-it-is-on-the-way.md), verdict of 2026-12-06).
- On both arms the aircraft sat a median of about 1,100 m above the ring. The longest
  follow-arm searches were 1,800 to 3,300 m above it. Steering toward the ring by the map does not
  help while the aircraft is that high.
- The "Open" climb is the cause. 22 of the 26 searches had an emergency climb in the 40 s before
  or during them, and 18 of those handed back with the path still climbing. The aircraft zoomed
  on by 1,000 to 1,500 m, and nothing brought it down.

The next fix is [ADR 210](../adr/210-an-empty-rack-search-comes-down-to-the-rings-height.md):
a descent to the ring's height, paced by time to ground, on the trial's follow arm.

| Session | Code | Follow rounds | Control rounds | Searches of 20 s or more (follow / control) | Median height above the ring (follow / control) | Re-arms (follow / control) |
|---|---|---|---|---|---|---|
| 2026-12-06 13:51 to 15:14, the operator's `make r2` (acct2); the operator's `z` in GAME_UNKNOWN after 12 rounds | ADR 210 | 5 | 7 | 0 / 1 | - / ring unknown (no fix) | 0 in 5 / 2 in 7 |

**First session with ADR 210** (measured, 12 rounds). The descent never flew on the follow arm:
in its 5 rounds the racks emptied in only one (round 7), and that search had no position fix.
The control arm logged 3 descent starts. Nothing about the descent can be judged yet. The 3
crashes in 6 follow-arm runs came with no descent flying.

- The trial line names ADR 210, and the control arm logs the descent. At 14:01:59 it started at
  1,110 m for ring 5 (385 m, target 685 m) and asked for a down pulse on a +50 deg zoom. It ended
  3 s later when the nearest ring changed to one about 1,773 m high (target 2,073 m) and the
  aircraft was already under it. Following the nearest ring can end a descent early. Aiming
  for the lowest ring within reach is a candidate if this recurs.
- Rounds 4 and 6 (follow) never emptied the racks. Round 7 (follow, Stone Forest) searched 22 s
  with no marker at 650 to 1,340 m, with no position fix at all (`fix=none(weak-match)` on every
  reading). With no fix there is no ring height, and the descent cannot act. It re-armed at
  14:35:10.
- **No fix is rare in long searches.** All 28 searches of 20 s or more since 2026-12-04 19:11
  had a fix on 63 to 100% of their terrain readings, each with a ring reading (scratchpad
  `fix_cover.py`). So no fallback for a missing fix is needed yet.

## The ring changed under the descent (2026-12-07, measured)

Six logs, from the 13:51 session on 2026-12-06 to the session that ended at 05:34 on 12-07, with
ADR 210 as shipped. The descent took the ring the run heads for, which is the nearest ring within
45 deg of the heading.

| | Follow arm | Control arm |
|---|---|---|
| Rounds | 68 | 73 |
| Re-arms | 25 | 29 |
| Times every rack emptied (`missiles exhausted`) | 21 | 40 |
| Rounds in which the descent started | 3 | 17 |
| Down or up pulses logged | 9 | not counted |

- **No descent reached its own ring.** All 10 descents that ended "at the target" ended because
  the ring fed had switched to a higher one. The target jumped to 2,000 to 2,110 m while the
  aircraft was at 1,338 to 1,949 m.
- **The switch follows the heading.** A search circles, so the ring ahead changes with it. On
  Crucible at 03:37 (control arm, SU-25) the ring switched between ring 0 (642 m, 4 km off) and
  ring 1 (about 1,700 m, 2.2 km off). The descent started and ended five times in 31 s.
- **The follow arm has almost no descents to judge.** Its rounds emptied the racks about half as
  often. Nothing else differs between the arms, so that is taken as chance (inferred).
- Re-arms per round do not separate: p 0.783, rounds permuted within sessions
  (`airspace-shadow.py --by-arm`).
- The 05:34 session (15 rounds, 5 follow and 10 control, ended by the operator's Backspace at
  07:05) had no descent start.

**Fix:** ADR 210's 2026-12-07 revision. The descent aims for the lowest ring with a known height
within 6 km, whatever the heading, and its target never rises while it flies.

| Session | Code | Follow rounds | Control rounds | Descents started (follow / control) | Ended "at the target" by a ring switch | Re-arms (follow / control) |
|---|---|---|---|---|---|---|
| 2026-12-07 07:59, `make r2` (acct2; /iterate) | ADR 210 revised 2026-12-07: the lowest ring within 6 km, the target never rises. Gate: lint clean; 5,246 passed, 1 failed (`test_main_wires_the_path_perception_for_live_runs_only`, a source-layout check on the unchanged `main.py`, failing on HEAD since the 2026-12-06 20:36 commit). Ended by `z` in round 12 at 09:23:57, after the crash below | 6 | 6 | 1 / 6 | 0 | 3 / 8 |

- **First live check of the revision (measured, 07:59 session, rounds 7 and 8, control arm, SU-33,
  Stone Forest).** Over 08:43:41 to 08:50:49 the ring the run headed for (`GOLDENPATH:`) went
  2, 3, 0, 2, 6 and 5. Each of the three descent starts aimed for ring 5 (853 m, down to
  1,153 m). All three ended within 4 s with a marker or a target in view, none by a ring switch.
- The SU-33 seldom empties every rack: to round 8, 15 resupply runs began on low missiles and
  one round emptied every rack (measured). The descent acts only with every rack empty, so this
  account's sessions will add few descents.
- **The descent is off from 09:17 (ADR 210 Validation 4, measured).** The first follow-arm descent
  of the session, round 11 on Crucible, started for ring 0 at 2,296 m at the top of a zoom. It sent
  a down pulse at 09:17:07.9 and an up pulse at 09:17:10.9, when the map predicted contact in
  2.7 s and the emergency climb began. The aircraft crashed about 09:17:17 with no kill card.
  Whether the descent caused it is not shown (ADR 210 Revisions has the timeline).
| 2026-12-07 09:38, `make r2` (acct2; /iterate) | The ring descent off (`ring_descent: false`, ADR 210 Validation 4), the ring choice revision kept. Gate: lint clean; 5,246 passed, the same 1 pre-existing failure. The trial line no longer names ADR 210 and no `RINGDESCENT` line was logged; ended by `z` in round 6 at 10:14:00 | 3 | 3 | 0 / 0 | 0 | 0 / 1 |
