# Anomaly 018 — The Terrain Service Reads the Air Under an Overhang as Rock

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-09 | 1.10.0          |

## Summary

Every map's height file holds two layers: the top surface, and, under an overhang, the free gap
between its floor and its underside (Design 020). The airspace record uses both
(`airspace.HeightMap.inside`). The live terrain service (`terrain_service._MapData`) loads only the
top. Under an overhang it therefore reads the aircraft as inside the rock (`inside_ground`), which
warns of nothing. Approaching one below its top, it reads every way out as meeting the ground at
the overhang's edge. [ADR 215](../adr/215-the-terrain-service-sees-the-air-under-an-overhang.md)
makes the collision test use the gap.

Measured unless marked.

## Two crashes on Crucible, 2026-12-09

The operator's `make r2` loop, session from 2026-12-08 21:49:22, rounds 27 and 28 (both in ADR 214's
`escape` arm; [Performance 012](../performance/012-the-known-air-trial-by-round.md) has their full
rows). The height file's layers at the fixes the service logged:

| Time | Fix (x, z) | Top | Floor | Underside | HUD altitude, the BT line before | Reading |
|---|---|---|---|---|---|---|
| 00:52:01.4 | 159, 1637 | −536 | none | none | 575 | every way out 0.2 s |
| 00:52:02.9 | 75, 1275 | 1,238 | −650 | 884 | 566 | `inside_ground` |
| 00:52:04.5 | 17, 994 | 1,476 | −1,481 | 903 | 585 | `inside_ground` |
| 00:52:05.9 | −27, 834 | 1,670 | −1,481 | 727 | 657 | `inside_ground` |
| 00:57:47.8 | −78, −1011 | 1,443 | −1,481 | 915 | 583 | `inside_ground` |
| 00:57:49.3 | −82, −815 | 1,612 | −1,481 | 743 | 560 | `inside_ground` |
| 00:57:50.8 | −86, −699 | 1,755 | −1,481 | 789 | 536 | `inside_ground` |
| 00:57:52.3 | −41, −508 | 1,836 | −1,481 | 981 | 515 | `inside_ground` |

- Round 27: the aircraft flew on for about 3 s at fixes the service called rock, climbing at
  +12 to +94 m/s toward an underside 727 to 903 m up. It died about 00:52:05 (the respawn edge
  less 6 s, ±1 to 2 s). A climb into the underside fits (inferred). The service could not warn of
  it, and at 00:52:01.4 every way out read 0.2 s, because the overhang's top (1,238 m) lay just
  ahead.
- Round 28: the aircraft flew under the overhang, at about 515 to 583 m, for 6 s (00:57:47.8 to 52.3) and came out over
  the water plane at −1,481 m. Nothing warned in that time. It died about 00:57:59 after the
  escape's left turn; what it hit is not known.

## How often, 2026-12-04 to 09

All archived logs of 2026-12-04 to 09 and the live session to 01:02 on 2026-12-09. A fix is
**in a gap** when its cell has an overhang and the smoothed HUD altitude of the latest BT line
(within 2 s) lies from the floor less 30 m to the underside. A death is tagged when a fix from 6 s
before it to 1 s after it was in a gap. A crash is a `DEATH CARD: no kill card`. The death is the
respawn edge less 6 s.

| Map | Fixes | In a gap | `inside_ground` | Of those, in a gap | Crashes | Crashes in a gap | Killed | Killed in a gap |
|---|---|---|---|---|---|---|---|---|
| Countdown | 14,460 | 71 | 178 | 63 | 75 | 4 | 339 | 1 |
| Crimson Canyon | 11,570 | 64 | 236 | 48 | 97 | 2 | 165 | 0 |
| Crimson Canyon Sunrise | 7,007 | 9 | 73 | 8 | 65 | 1 | 84 | 0 |
| Crucible | 23,252 | 487 | 1,929 | 463 | 183 | 33 | 325 | 20 |
| Icebound | 14,334 | 5 | 202 | 5 | 121 | 2 | 247 | 0 |
| Icebound Snow | 5,995 | 13 | 157 | 13 | 48 | 0 | 109 | 0 |
| Stone Forest | 23,610 | 9 | 177 | 7 | 163 | 1 | 392 | 0 |
| Stormbreak | 15,525 | 168 | 504 | 156 | 119 | 6 | 303 | 8 |
| All | 115,753 | 826 | 3,456 | 763 | 871 | 49 | 1,964 | 29 |

- 49 of 871 crashes (5.6%) came with a fix in a gap. On Crucible it was 33 of 183 (18%).
- On Crucible, a fix in a gap was followed by a crash at 33 in 487, against 183 in 23,252 for the
  map as a whole: about 9 times as often. Both counts use the 6 s window, so this is a rough rate
  (inferred).
- Under an overhang, crashes outnumber kills (Crucible 33 to 20); on Crucible as a whole kills
  outnumber crashes (325 to 183).
- 763 of the 3,456 `inside_ground` readings (22%) were in a gap. The other 2,693, 1,466 of them on
  Crucible, are not explained here. Fixes off at a cliff, a stale altitude, and the dropped minus
  of a HUD altitude under 0 m are candidates (assumed).

The script is `overhang_crashes.py` in the session's scratchpad; its method is the paragraph above.

## With ADR 215 live, 2026-12-09 03:27 to 18:13

Measured unless marked. The method is the one above, run by `overhang_by_round.py` in the session's
scratchpad over the six sessions that flew
[ADR 215](../adr/215-the-terrain-service-sees-the-air-under-an-overhang.md) (logs from 03:27:40 to
18:13:25, 119 rounds). The comparison is every session from 2026-12-03 22:33 to 2026-12-09 03:10
(905 rounds). That set is a little wider than the table above, so its counts differ slightly. A
round is the stretch up to a `Game state: … → GAME_END_B` line, counted on the map that most of its
fixes name. A crash counts only when a fix lies in its 6 s window.

| Map | Rounds before | Crashes in a gap before | Rounds with | Crashes in a gap with |
|---|---|---|---|---|
| Crucible | 166 | 34 | 19 | 3 |
| Stormbreak | 138 | 6 | 13 | 0 |
| Countdown | 136 | 4 | 20 | 2 |
| The other five maps | 465 | 6 | 67 | 0 |
| All | 905 | 50 | 119 | 5 |

- On Crucible and Stormbreak, there were 3 crashes in a gap in 32 rounds (0.094 a round), against
  40 in 304 before (0.132). At the old rate, 32 rounds would give 4.2. There is no rise, so
  `overhangs` stays on. 32 rounds is far from the week Validation 3 asks for.
- The live service tagged `under_overhang` within the window of 6 crashes.

### What the seven crashes near an overhang were

These are the 5 crashes in a gap and 2 more that only the live tag caught, each read from its last
6 s. The time is the respawn edge less 6 s.

| Time | Map | ADR 174 arm | Last seconds | Reading |
|---|---|---|---|---|
| 05:57:42 | Countdown | control | The behaviour tree's climb, +4 to +47 m/s at 833 to 891 m. At 05:57:40, under the overhang (top 1,093 m), every way out read 0.5 s. The map does not act in `control` | Climbed into the underside |
| 07:28:37 | Crucible | map | Diving at -57 to -188 m/s from 1,804 m, under the map's climb from 07:28:31. One `under_overhang` reading, then `inside_ground` at 983 m | Dived into the ground |
| 11:40:03 | Countdown | map | Diving at -101 m/s from 1,193 m. The altitude then stayed at 1,358 m for 3 s, and the last three readings were clear | Unclear: a stale altitude |
| 12:52:35 | Crimson Canyon | control | Diving from 4,598 m at -239 to -468 m/s. Every way out read 0.2 s from 12:52:33 | Dived into the ground |
| 16:33:20 | Crucible | control | Diving at -27 to -110 m/s from 605 m, nose -14 to -24 degrees, with the dive recovery on from 16:33:15. It left the overhang (top 1,735 m) and stopped near 196 m, where the map's ground reads -1,481 m | Dived; the map holds no ground where it stopped (inferred) |
| 16:40:24 | Crucible | control | Climbing at +19 to +3 m/s at 453 to 510 m, heading 354. Under the overhang (top 1,618 m, then 1,321 m), every way out read 1.8 to 3.1 s | Perhaps climbed into the underside |
| 16:52:00 | Crucible | map | ADR 214 fell back to `left`, then to `climb` ("no clear way out reaches known-good air"). The dive recovery held the nose up: +29 to +93 m/s at 443 to 578 m. Under the overhang (top 1,762 m), every way out read 0.1 s, then `inside_ground` | Climbed into the underside |

- Two climbed into the underside with every way out blocked, and a third may have. ADR 215's
  Consequences left this case for later. In neither clear case did the climb come from a way out
  the map found clear. One was the behaviour tree's climb in a `control` round, where the map does
  not act. The other was ADR 214's fallback climb, with the dive recovery holding the nose up. A
  nose-down way out in the terrain service alone would reach only the second (inferred).
- Three were dives that passed under an overhang in their last seconds. The 6 s window counts them
  as overhang crashes, so it overstates the overhang's part (inferred).

### The operator's `make r3` session, 2026-12-09 18:27 to 21:47

`overhang_by_round.py` over `logs/wingman_20261209_214723.log` (30 rounds, acct3) gives 12 Crucible
and Stormbreak rounds, with 8 crashes (0.667 a round), 1 of them in a gap (0.083 a round).
`under_overhang` was logged 32 times, 27 of them on Crucible. Three crashes came within 6 s of one,
all in ADR 214 control rounds. The times below are the respawn edge less 6 s.

| Time | Map | ADR 174 arm | Last seconds | Reading |
|---|---|---|---|---|
| 19:04:59 | Crucible | control | The chase held its target (ADR 181). The behaviour tree's climb was suppressed at 19:04:52.9, with the aircraft at 1,196 m over ground at 1,101 m, at 806 KPH and -22 degrees. The warnings agreed at 19:04:53.7, but in a hold round that does not break the chase, so crash recovery was held off for the target. The pull-out alarm fired at 19:04:55.96 with its lowest point at 540 m, above ADR 192's 300 m bypass, while the rock under the aircraft stood at about 1,000 m. ADR 148's climb started at 19:04:57.3, at 680 m in a -42 degree dive, under the overhang, with every way out at 0.4 s | A chase-held dive. The pull-out's fixed floors lay under the rock (Anomaly 021) |
| 19:43:10 | Countdown | map | It accelerated from 731 to 891 KPH at -12 to -16 degrees, from 609 to 509 m. From 19:43:06.4 every way out read 0.1 s, and the map's climb was held off for the control point (ADR 174). Under the overhang (top 740 m) at 406 m, ADR 148's climb started at 19:43:07.97 | Boxed in under the overhang |
| 21:40:08 | Crucible | map | An emergency climb started at 21:40:01.3 under the rim (top 1,408 m), at 436 m and -5 degrees. The path stayed at -5 to -7 degrees for 3 s while the speed rose to 773 KPH, then reached +27 and +79 degrees. The last fix, at 769 m, was at the opening's edge | Climbed into the underside (inferred: the rim's underside lies at a median 778 m, Anomaly 020) |

### The same loop's next session, 2026-12-09 21:47 to 2026-12-10 00:43

`overhang_by_round.py` over `logs/wingman_20261210_004600.log` (30 rounds, acct3, ADR 172's share
0.70) gives 10 Crucible and Stormbreak rounds, with 7 crashes (0.700 a round), 2 of them in a gap
(0.200 a round). `under_overhang` was logged 15 times, 11 of them on Crucible. Three crashes came
within 6 s of one, all in ADR 214 control rounds again; the two below were in a gap, and the third
(23:30:45, Stormbreak) was tagged live only.

| Time | Map | ADR 174 arm | Last seconds | Reading |
|---|---|---|---|---|
| 21:48:57 | Crucible | map | In a chase, firing, descending under the overhang (tops 1,273 to 1,820 m) from 672 m. The pull-out alarm fired at 21:48:48.1 at 606 m, 813 KPH and -7 degrees, lowest point 532 m: above ADR 192's 300 m, so crash recovery was held off for the target. The warnings agreed at 21:48:51.1 and a terrain turn was withheld at 21:48:54.1 (ADR 181). ADR 174's climb started at 21:48:55.5 at 311 m. The last fix (21:48:57.0, top 1,310 m) read `under_overhang` with the path meeting the rock in 0.1 s while climbing at 160 m/s | A chase-held descent, then a climb into the underside (inferred from that fix) |
| 00:39:58 | Crucible | control | In a chase, firing, descending from 585 m at 7 to 40 m/s under the overhang (tops 1,268 to 1,883 m). The recovery was withheld at 00:39:47.4 (warnings agree) and at 00:39:55.2 (the target in view). The last fixes, at 00:39:56.5 and 00:39:57.9, were over the central opening (`ground=-1481`, Anomaly 020), the second with 1.2 s to the ground and every way out but `hold` closed | A chase-held descent. No pull-out alarm line in its last 11 s |

Both began as chase-held descents under the overhang, the class
[ADR 222](../adr/222-in-half-the-rounds-the-chase-hold-bypass-measures-the-pull-out-from-the-rock.md)
tests: a hold that the fixed floors do not break over high rock (Anomaly 021).

### The cost of a reading (ADR 215 Validation 2)

`ms=` of the `TERRAIN:` fix lines, from the seven sessions before ADR 215 (19,342 lines) and the
six with it (13,888):

| Lines | Share before, with | Before: median, p90, p99 ms | With: median, p90, p99 ms |
|---|---|---|---|
| All | | 17, 28, 162 | 17, 49, 194 |
| Lines that test the ways out (`way_out=`) | 8.2%, 8.0% | 17, 24, 51 | 18, 27, 96 |
| Plain lines | 89.4%, 90.7% | 16, 31, 166 | 17, 54, 198 |

The tail grew in the plain lines, which do the least overhang work. The lines that test every way
out moved 3 ms at p90. The p90 of plain lines in 15-minute windows follows the load on the machine:

| A full `make test` on the same machine (31 to 33 minutes) | p90 of plain lines in its windows, ms |
|---|---|
| Ended 01:49, before ADR 215 | 80, 67, 104 |
| Ended 04:22 | 49, 22, 70 |
| Ended 05:28 | 79, 112 |
| Ended 07:20 | 45, 149 |
| Ended 09:07 | 137, 98, 129 |
| Ended 17:19 and 17:51 | 161, 94, 113, 79, 55 |

- With no run of mine, most windows read 19 to 34 ms with ADR 215 and 18 to 29 ms before. A few
  read 58 to 110 ms with nothing of mine running (06:30, 09:45, 13:00 to 14:00, 15:15). The other
  session's tests and the after-session `airspace-build` are candidates (assumed).
- So the reading itself costs about what it did, and the session tail grew with the load on the
  machine (inferred). A timing check (ADR 215 Validation 2, ADR 219 Validation 4) is read in windows
  with no test run.
