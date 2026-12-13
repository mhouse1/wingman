# Performance 012 — The Known-Air Trial by Round

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-08 | 1.10.0          |

## Summary

This tracks the sessions of
[ADR 214](../adr/214-a-terrain-warning-flies-into-known-good-air.md)'s trial. In `escape` rounds,
a terrain warning flies the way out that stays longest in known-good air: the free-airspace
record or a golden path's corridor. When no way out reaches it, the escape falls back to ADR 174's
map arm. In `control` rounds wingman flies as before.

- **Outcome:** crash deaths a round (a death card with no kill card), by arm, within sessions that
  drew both.
- **Stop rule (ADR 214 Validation 3):** the share of the escape's acts followed by a crash within
  8 s, against the map arm's acts in `control` rounds.
- **Verdict, 2026-12-10 06:45: off, by Validation 5 (score).** Over 13 sessions (276 rounds) the escape
  scored 88 a round less within sessions (p 0.022), and its crash advantage was no longer significant
  (0.18 a round, p 0.135). See "Thirteen sessions pooled" below.

## Before the first session: an offline preview

This is diagnosis, not a verdict. The replay fed the terrain ticks of 2026-12-08 15:56 to 20:04
(three sessions, 39 rounds, before ADR 214 flew) through the real escape code:
`TerrainService.escape_paths`, `TerrainEscape.decide` and `map_act`. Each tick's velocity came
from consecutive fixes, scaled to the logged speed. The script is not kept in the repository.

- **It runs.** 4,068 ticks had a fix and a velocity. The escape would decide on 655 of them (16%):
  582 on the 3 s warning, and 73 only where the map arm acts. No exception.
- **What it would choose:**

  | Choice | Ticks | Share |
  |---|---|---|
  | A manoeuvre into known-good air | 340 | 52% |
  | — of which the climb | 276 | |
  | — of which a turn | 64 | |
  | Hold course | 129 | 20% |
  | The fallback, with an act | 76 | 12% |
  | The fallback, with no act | 110 | 17% |

  It would fly the same act as the map arm on 412 ticks and a different one on 243.
- **Every arena seen that day has known-good air.** Countdown, Crimson Canyon (day and sunrise),
  Crucible, Icebound, Icebound Snow, Stone Forest and Stormbreak all loaded a record. Icebound
  Snow fell back most often, on 109 of its 216 decisions.
- **The mix is only indicative (measured).** The replay cannot rebuild the altitude the service
  flies. The BT line logs the smoothed altitude, while the service takes the freshest reading
  carried to now. Where the live reading's holding-course path met the ground within 5 s, the
  replay called it clear on 173 of 349 ticks. The replay therefore leans toward holding course.
  Its 59 ticks where the map arm climbs and the escape flies nothing cannot happen live, because
  the escape's own holding-course path uses the reading's inputs. The live `ESCAPE:` lines give
  the real mix.

## Sessions

| Session | Code | Game | escape rounds | control rounds | Crash deaths a round, escape vs control | Escape acts, known-air vs fallback | Acts followed by a crash within 8 s |
|---|---|---|---|---|---|---|---|
| 2026-12-08 21:49:22 to 2026-12-09 01:14: the operator's `make r2` loop (acct2), its second session (pid 1505967) | ADR 214 first flown (share 0.5), with ADR 211 to 213, all uncommitted. Gate: lint clean, 5,319 passed, 1 skipped. The escape's climbs were mostly held off at their start (D4), so its rounds are counted apart | Files of 2026-12-01 17:38 (`GameAssembly.dll`) | 14 | 16 | 0.71 vs 0.69 (10 in 14, 11 in 16) | 115 vs 69 | 9 of 184 (4.9%) vs 4 of 74 (5.4%); where ADR 174 drew `map`, 2 of 74 vs 4 of 74 |
| The same loop's next session (2026-12-09 01:16:37 to 03:10:53, pid 2049154). It ended after 15 rounds on the operator's `z`, which also ended the loop (below) | Plus the climb-start fix: the escape's climb starts with an objective in view (ADR 214 D4). Gate: lint clean, 5,321 passed, 1 skipped (23:07) | The same | 7 | 8 | 0.43 vs 1.25 (3 in 7, 10 in 8) | 45 vs 14 | 2 of 59 (3.4%) vs 3 of 34 (8.8%); where ADR 174 drew `map`, 1 of 16 vs 3 of 34 |
| 2026-12-09 03:27:40: the operator's new loop, `make r1` (the main prefix, account 1, which differs from acct2 only in its jets), pid 2391850 | Plus [ADR 215](../adr/215-the-terrain-service-sees-the-air-under-an-overhang.md): the terrain service's collision test uses the overhang layer, in both arms. Gate: lint clean, 5,327 passed, 1 skipped (01:49); its six new tests fail under the top-only test | The same | 4 | 5 | 1.50 vs 1.60 (6 in 4, 8 in 5) | 35 vs 13 | 2 of 48 (4.2%) vs 4 of 28 (14.3%); where ADR 174 drew `map`, 0 of 30 vs 4 of 28. Ended at 04:40:32 after 9 rounds: a blueprint crate card stalled the lobby until the liveness guard ended the session, which ends the loop |
| 2026-12-09 04:56:32 to 06:02:22: the operator's relaunch on the main prefix (RAFALE F3-R), `logs/wingman_20261209_060225.log` | The same. ADR 219's code, wherever it was in the tree, was off (`reidentify_after_weak` 0) | The same | 6 | 5 | 0.83 vs 0.40 (5 in 6, 2 in 5) | 39 vs 20 | 4 of 59 (6.8%) vs 0 of 62; where ADR 174 drew `map`, 2 of 32 vs 0 of 62. Ended after 11 rounds by the operator's `z` in GAME_STARTING |
| 2026-12-09 06:02:44 to 06:10:56, the main prefix | The same | The same | | | | | No round finished. A `z` at 06:09:06 was cancelled at 06:10:43, and the game was gone at 06:10:55 |
| 2026-12-09 06:23:21 to 07:49:23: acct1 (F-20 TIGERSHARK), `logs/wingman_20261209_074927.log` | The same | The same | 5 | 8 | 1.00 vs 1.50 (5 in 5, 12 in 8) | 52 vs 25 | 3 of 77 (3.9%) vs 3 of 41 (7.3%); where ADR 174 drew `map`, 1 of 57 vs 3 of 41. Ended after 13 rounds by the operator's `z` in GAME_STARTING |
| 2026-12-09 07:49:38: acct3 | The same | The same | | | | | No round: the operator's `z` in the lobby at 07:50:16 |
| 2026-12-09 07:50:30 to 11:29:26: the operator's `make r2` loop (acct2, make pid 3309020), its first session, `logs/wingman_20261209_112926.log` | The same | The same | 15 | 15 | 0.60 vs 1.33 (9 in 15, 20 in 15) | 96 vs 38 | 8 of 134 (6.0%) vs 7 of 54 (13.0%); where ADR 174 drew `map`, 7 of 66 vs 7 of 54. Round 8 (Icebound) had 4 of the 8, each 0.6 to 1.9 s after the act, with no weak-match fix that round (0 of 265): not a stale map |
| 11:29 to 14:54:35, the loop's second session, `logs/wingman_20261209_145435.log` | The same, with the other session's CR-020 edits as they stood at 11:29 | The same | 8 | 22 | 0.88 vs 1.09 (7 in 8, 24 in 22) | 66 vs 21 | 6 of 87 (6.9%) vs 6 of 44 (13.6%); where ADR 174 drew `map`, 3 of 36 vs 6 of 44. 8 escape rounds in 30 at share 0.50 is a draw of p about 0.016, not a change: every round line says `share 0.50` |
| 14:54:43 to 18:11:06, the loop's third session (wingman pid 584220), `logs/wingman_20261209_181325.log` | The same, with the CR-020 edits as they stood at 14:54 | The same | 16 | 14 | 0.69 vs 0.79 (11 in 16, 11 in 14) | 64 vs 51 | 7 of 115 (6.1%) vs 4 of 32 (12.5%); where ADR 174 drew `map`, 2 of 64 vs 4 of 32. To round 17 (read at 16:50) it stood at 7 and 10 rounds, 0.29 vs 0.90 |
| The loop's fourth session, from 18:13:35 (wingman pid 1274189) | Plus [ADR 219](../adr/219-the-terrain-service-reads-the-map-the-minimap-shows.md) (`reidentify_after_weak: 8`) and [ADR 221](../adr/221-the-resupply-holdoff-trial-moves-its-share-on-score.md) (ADR 172's holdoff share follows score, 0.60 first), and the other session's CR-020 edits (ADR 216 to 218 and 220) as they stand in the tree. Gate: lint clean, 5,391 passed, 1 skipped (17:51), after the construction-site guard approved ADR 220's display (`tests/test_handle_construction_sites.py`) | The same | 0 | 0 | No rounds: the operator used the game's inbox and Flight Pass on `:3` from about 18:14 (70 key presses from 18:14:36 to 18:15:36), so `GAME_STARTING` timed out at 18:16:23 and the 600 s stall guard exited at 18:23:36. That exit ended the 07:50 loop | | |
| The operator's `make r3` loop, 18:27:27 to 21:47:23 (acct3, F-14, wingman pid 1317767), `logs/wingman_20261209_214723.log` | The same tree | The same | 14 | 16 | 0.50 vs 0.75 (7 in 14, 12 in 16) | 85 vs 38 | 5 of 123 (4.1%) vs 4 of 71 (5.6%); where ADR 174 drew `map`, 0 of 36 vs 4 of 71. Three crashes came within 6 s of an `under_overhang` reading, all in control rounds (Anomaly 018) |
| The same loop's next session, 21:47:31 to 00:43:39 (wingman pid 1997587), `logs/wingman_20261210_004600.log` | The same tree; ADR 172's share 0.70 (ADR 221) | The same | 18 | 12 | 0.78 vs 1.08 (14 in 18, 13 in 12) | 125 vs 36 | 10 of 161 (6.2%) vs 4 of 58 (6.9%); where ADR 174 drew `map`, 0 of 60 vs 4 of 58. All ten escape cases came in rounds where ADR 174 drew `control`, six of them in three Crimson Canyon rounds (11 to 13, four in round 11). Three crashes came within 6 s of an `under_overhang` reading, all in control rounds again (Anomaly 018) |
| The same loop's next session, 00:46:08 to 01:37:32 (wingman pid 2603464), `logs/wingman_20261210_013732.log` | The same tree; ADR 172's share 0.80 (ADR 221). ADR 222's edits began at 00:46:49, after this session loaded; it logs no `PULL-OUT TRIAL` line | The same | 2 | 6 | 1.50 vs 1.00 (3 in 2, 6 in 6) | 32 vs 5 | 0 of 37 vs 2 of 12; where ADR 174 drew `map`, 0 of 0 vs 2 of 12. Ended early by `z` after round 8 to switch to ADR 222 |
| `make r3` relaunched at 01:37:53, 01:37:58 to 02:44:30 (wingman pid 2783950), `logs/wingman_20261210_024430.log` | Plus [ADR 222](../adr/222-in-half-the-rounds-the-chase-hold-bypass-measures-the-pull-out-from-the-rock.md) (`pullout_floor`, rock share 0.5); ADR 172's share 0.83. Gate: lint clean, 5,405 passed, 1 skipped (01:30) | The same | 3 | 7 | 1.00 vs 0.86 (3 in 3, 6 in 7) | 7 vs 6 | 2 of 13 (15.4%) vs 0 of 3; where ADR 174 drew `map`, 0 of 0 vs 0 of 3. Both of round 9's escape-arm crashes, on Crimson Canyon, came on slow climbs (354 and 370 KPH, +16° and +20°). The second was the escape's fallback (`no clear way out reaches known-good air`) toward ground rising faster than the climb. Ended early by `z` in round 10 (02:43:30) to switch to ADR 222's amendment |
| `make r3` relaunched at 02:44:46, 02:44:51 to 06:03:46 (wingman pid 2979653), `logs/wingman_20261210_060603.log` | Plus ADR 222's amendment: a fix inside the rock gives no rock. ADR 172's share 0.86. Gate: lint clean, 5,407 passed, 1 skipped (02:42) | The same | 14 | 16 | 0.86 vs 0.62 (12 in 14, 10 in 16) | 127 vs 51 | 11 of 178 (6.2%) vs 2 of 77 (2.6%); where ADR 174 drew `map`, 7 of 105 (6.7%) vs 2 of 77 (2.6%). The escape scored 705 a round, control 1,040: −335 within the session, as in the session before (−336). It lost on crashes too |
| The same loop's next session, 06:06:10 to 07:44:30 (wingman pid 3551048), `logs/wingman_20261210_074430.log` | The same; ADR 172's share 0.93. The last session with the escape drawn: Validation 5 was met at 06:45 (below), and the arm goes off | The same | 3 | 11 | 0.00 vs 1.55 (0 in 3, 17 in 11) | – | – . The escape scored 520 a round, control 712: −192 within the session, the fourth loss in a row. The operator stopped the session with `z` in the lobby after round 14 (07:44:19) and launched `make r1` (acct1) at 07:45:12, the first session with the escape off |
| The operator's `make r1` loop, 07:45:19 to 08:52:37 (acct1, Rafale and MiG-23, wingman pid 3849615), `logs/wingman_20261210_085237.log` | `known_air.share` 0 (Validation 5), plus another session's party-invite fix (`input_linux.py`, `analyzer.py`, `main.py`; its suite: 24 capture-budget flakes, the file green alone) | The same | 0 | 9 | – | – | – . No `KNOWN AIR TRIAL` line, as expected: the first session with the escape off. Mean score 497 a round over 9 rounds, acct1's jets. Ended early by `z` after round 9 to switch to ADR 223 |

The loop's first session (18:50:34 to 21:47, `logs/wingman_20261208_214912.log`) ran before ADR 214 and
had no `known_air` arm. It is a baseline for the same loop and account, not an arm comparison:

- 30 rounds, all read, no takeovers.
- Score 289 a round; 1.7 kills, 3.5 deaths and 1.0 assists a round.
- 26 crash death cards, 0.87 a round.

The first ADR 214 session by arm (`ROUND PERFORMANCE:` lines; every round scored):

| Arm | Rounds | Score a round (SD) | Kills | Deaths | Assists | Crash deaths a round | Re-arms |
|---|---|---|---|---|---|---|---|
| escape | 14 | 218 (249) | 1.14 | 3.36 | 0.64 | 0.71 | 3 |
| control | 16 | 237 (348) | 1.00 | 3.44 | 0.88 | 0.69 | 0 |

With a score SD of 250 to 350 a round, 14 and 16 rounds separate nothing.

### The first session, as it flew

- **Rounds 1 and 2 (`control`, Stone Forest).** ADR 174 drew its own arm beside it (`map`
  in round 1). Round 1 flew 3 map-arm acts and round 2 none; there were 8 deaths and no crashes.
- **Round 3 (`escape`, Crucible), the first escape round.** The record loaded on the first
  decision: `KNOWN AIR: CRUCIBLE (crucible): record loaded, 47 golden paths` (22:03:55).
  - The first two decisions found no clear way out (every path met the ground in 1.8 to 3.1 s),
    so they flew the map arm's climb (`choice=fallback`).
  - The third (22:03:57) chose by known-good air: `act=climb choice=climb why=5.0s in known-good
    air`. Holding course met the ground at 3.7 s; the climb was clear and stayed in known-good
    air for the whole 5 s horizon.
  - The climb began with a target in view and was not handed back: `kept climbing: the known-air
    escape holds`.
  - The round flew 11 acts, 5 chosen by known-good air and 6 fallbacks. It had 5 deaths, none of
    them a crash.
- **Tick time (Validation 2), measured on Crucible in round 3.** A tick that decided took a median
  of 21 ms (p90 31 ms, n 11); one that did not took 19 ms (n 100). The first decision, which loaded
  the record, took 90 ms. Control rounds on Stone Forest took a median of 13 ms; that difference
  is the map, not the escape.

### The first session's escape climbs were held off (rounds 1 to 8)

All counts measured from the session log:

- **Held off.** The escape rounds (3, 5, 6 and 8) logged 47 escape climbs. 35 were followed,
  before the next one, by `Controller: map climb held off — the pursuit has the target in view
  (ADR 174)` (or the control point). ADR 174's hold-off refuses a map climb at its start while
  the chase has an objective in view. ADR 214 overrode the hand-back after a climb had started,
  and the terrain turn's ADR 181 withholding, but not this.
- **Turns were not affected.** In escape rounds 3 terrain turns flew and none was withheld; in
  control rounds 2 turns were withheld by ADR 181. The hand-back override fired once.
- **The crash, round 8, Crucible, 22:32.**
  - From 22:32:16 to 22:32:24 the escape asked for six climbs with the target in view. The first
    was a fallback (every path met the ground in 0.9 s), the next three were known-air climbs
    (3.4 to 5.0 s of known-good air), and the last two were fallbacks.
  - Each was held off for the target. The chase pitched down at its target, 2 km out, firing
    rockets.
  - The aircraft went from −73 m/s to level at about 1,045 m and flew into ground rising from
    1,009 to 1,338 m under its fixes. The reading turned `inside_ground` at 22:32:25.8, which
    warns of nothing. The respawn edge came at 22:32:35, so the death was about 22:32:29, 5.1 s
    after the last escape climb.
  - ADR 174 drew `control` in that round, so without ADR 214 nothing would have flown there either.
- **The control side, round 9, Crimson Canyon Sunrise, 22:39.**
  - 22:39:00.5: two agreeing terrain warnings started an emergency climb.
  - 22:39:02.5: the climb was handed back to the chase after 1.8 s, the target being in view.
    This is the 2026-10-08 hand-back, which ADR 214 overrides only in escape rounds.
  - The map arm's climb (22:39:01.9) and a left terrain turn (22:39:03.6) followed. The respawn
    edge puts the death at about 22:39:02.
- **Every crash within 8 s of an act, rounds 1 to 28.** The controller lines run from 1 s
  before the act to 1 s after the death (the respawn edge less 6 s):

  | Round | Arm | Death | After | What the controller did |
  |---|---|---|---|---|
  | 8 | escape | 22:32:29 | a climb, 5.1 s | Climb held off at its start (fixed below) |
  | 9 | control | 22:39:02 | a climb, 0.8 s | Climb handed back to the chase for the target; turn flown |
  | 11 | control | 22:50:37 | a climb, 2.3 s | Climb flown, out of a −41° dive at −125 m/s, too late |
  | 11 | control | 22:52:06 | a climb, 0.7 s | Climb flown |
  | 16 | escape | 23:20:28 | a climb, 0.8 s | Climb flown, a fallback (every path met the ground in 1.2 s), out of a −50° dive at −230 m/s from 484 m, too late |
  | 25 | escape | 00:40:28 | a climb, 6.7 s | Climb held off at its start for the target (00:40:21.7 and 23.2) through a −43° to −68° dive from 1,854 m. It began only at 00:40:28 under ADR 148's hard emergency |
  | 26 | escape | 00:47:03 | a climb, 2.2 s | Climb flown (ADR 148 from 00:46:59.5). The escape's fallback climb (every path 0.4 s) held it, the hand-back for the target overridden (`kept climbing`). It pulled from −42° to −13° by 00:47:02.5 at 1,071 m, too late |
  | 26 | escape | 00:49:21 | a climb, 0.9 s | Climb flown: a fallback at 00:49:19.0 (every path met the ground in 3.4 to 3.7 s, in known-good air until then), and ADR 148's climb from 19.3. The nose went only from −20° to −18° by 20.6 at 711 to 923 KPH, too late |
  | 27 | escape | 00:52:05 | a climb, 3.8 s | Climb held off at its start for the target (00:51:55.4 and 56.9). Both were known-air climbs (3.6 and 3.9 s of known-good air, warning 2.3 and 1.8 s ahead). Two fallback right turns followed, and the climb began only at 00:52:01.5, when two warnings agreed, with every path 0.2 s from the ground. It was held through the hand-back (`kept climbing`). From 00:52:02.9 the map put the aircraft inside ground rising to 1,670 m while it climbed through about 600 m. That ground is an overhang: its underside lies 727 to 903 m up, over open air (below) |
  | 28 | escape | 00:57:59 | a left turn, 2.3 s | From 00:57:47.8 to 52.3 the aircraft flew at about 515 to 560 m under the same kind of overhang (underside 743 to 981 m), read as `inside_ground`, so nothing warned. Then it came out over open water at −1,481 m. ADR 174 had drawn `control`. At 00:57:55.2 the escape's fallback left turn (no clear way out had 1 s of known-good air) cut ADR 148's climb short after 1.3 s, falling at 90 to 104 m/s. It pulled to +32° and died about 00:57:59; what it hit is not known |
  | 28 | escape | 00:59:02 | a climb, 0.7 s | Climb held off at its start for the target (00:58:58.5, a known-air climb with 5.0 s of known-good air and no warning yet). The next escape climb and ADR 148's climb began at 00:59:01.5 to 01.7, diving at −72 m/s from about 1,300 m, too late |
  | 28 | escape | 01:01:41 | a climb, 5.4 s | Climbs held off at their start for the target (01:01:32.8, a fallback; 35.8, a known-air climb with 3.2 s of known-good air), then the pull-out climb (37.4). At 38.9 ADR 181 withheld the recovery that two agreeing warnings called for. ADR 148's climb began at 01:01:40.7 in a −63° dive at −146 m/s, too late |

- **Fixed for the next session.** `climb_mode` now lets the escape's own climb start with an
  objective in view while its hold stands (ADR 214 D4). The test
  `test_a_known_air_escape_climb_starts_with_the_target_in_view` fails without the change. Five
  of the session's nine escape crashes after an act (rounds 8, 25, 27 and two in 28) had an
  escape climb held off this way. This session's escape rounds measure an escape whose climbs mostly did not fly in chases, so they
  are counted apart from later sessions.

### The stop rule in the first session

Validation 3, as written, sets `share` to 0 when the escape's acts end in a crash more often than
the control rounds' acts. At round 28, by its letter, they did: 9 of 184 escape acts were
followed by a crash within 8 s (4.9%), against 3 of 68 (4.4%). The share stayed at 0.5, for two
reasons, and by the session's end (round 30) the control share was 4 of 74 (5.4%):

- This session's escape rounds are counted apart (D4). Five of the nine had an escape climb held
  off at its start.
- The two shares count different acts. The escape acts whatever ADR 174 drew, but a control
  round has map acts only where ADR 174 drew `map`. Matched on ADR 174's draw, all 30 rounds:

  | ADR 214 arm | ADR 174 arm | Rounds | Acts | Crashes | Crashes within 8 s of an act |
  |---|---|---|---|---|---|
  | control | control | 4 | 0 | 3 | 0 |
  | control | map | 12 | 74 | 8 | 4 (5.4% of acts) |
  | escape | control | 8 | 110 | 8 | 7 (6.4% of acts) |
  | escape | map | 6 | 74 | 2 | 2 (2.7% of acts) |

Where both arms act (ADR 174's `map` rounds), the escape's share is the lower. From the next
session, Validation 3 is read within ADR 174's draw, with the overall share beside it. The
escape-with-ADR-174-`control` cell holds the escape's acts where nothing else would act. It had
8 crashes in 8 rounds against 3 in 4, too few rounds to read, and it is watched.

### The second session (from 2026-12-09 01:16:37, pid 2049154): the climb starts

The first session with the climb-start fix. Round 2, an escape round with ADR 174's `map` draw:

- 01:27:31.063: the escape chose a climb (a fallback: no clear way out had 1 s of known-good air).
- 01:27:31.135: `climb starts with the target in view — the known-air escape holds the airframe
  (ADR 214)`, 72 ms later. In the first session that climb would have been held off.
- 01:27:31.386: ADR 148's hard emergency carried it on, and at 31.637 the hand-back to the target
  was overridden (`kept climbing`).

The round held off no climbs (16 in round 28 of the first session). Three seconds before the
escape acted, at 01:27:28.2, ADR 181 withheld the recovery that two agreeing terrain warnings
called for. The escape's hold does not cover that path (round 28 of the first session, 01:01:38.9,
was the same), and it is watched.

Every crash within 8 s of an act, second session (counted as in the first):

| Round | Arm | Death | After | What the controller did |
|---|---|---|---|---|
| 4 | control | 01:39:05 | a climb, 0.7 s | Climb flown |
| 5 | escape | 01:48:53 | a climb, 2.3 s | Climb flown at once. The escape's known-air climb (5.0 s of known-good air, warning 2.0 s ahead) started at 01:48:49.8 with the control point in view, the fix working. ADR 148 carried it, and the hand-back was overridden. The aircraft was already diving at −30° to −36° and −133 to −161 m/s from about 1,100 m (Icebound Snow). It read above every top along its track, so what it hit is not known |
| 12 | control | 02:31:52 | a climb, 1.0 s | Climb flown (3 climbs held off for the objective that round, as control does) |
| 13 | escape | 02:40:08 | a climb, 2.2 s | Climb flown (Crucible, not under the rim). From a −52° to −80° dive at up to −176 m/s from about 1,770 m, ADR 148's climb flew 6 s. The escape's known-air right turn (02:40:04.3) and climb (05.99) followed. The controller handed back to the chase at 02:40:08.0 with the path at +18°, about 1,020 m and the map clear. The death came about half a second later; what it hit is not known |
| 14 | control | 02:47:18 | a climb, 3.5 s | Climb held off at its start for the objective (as control does), then flown |

The second session by arm (every round scored):

| Arm | Rounds | Score a round (SD) | Kills | Deaths | Assists | Crash deaths a round | Re-arms |
|---|---|---|---|---|---|---|---|
| escape | 7 | 154 (105) | 1.00 | 4.00 | 0.57 | 0.43 | 1 |
| control | 8 | 361 (286) | 2.38 | 2.75 | 0.50 | 1.25 | 1 |

Its stop rule, matched on ADR 174's draw:

| ADR 214 arm | ADR 174 arm | Rounds | Acts | Crashes | Crashes within 8 s of an act |
|---|---|---|---|---|---|
| control | control | 5 | 0 | 6 | 0 |
| control | map | 3 | 34 | 4 | 3 (8.8% of acts) |
| escape | control | 4 | 43 | 1 | 1 (2.3% of acts) |
| escape | map | 3 | 16 | 2 | 1 (6.2% of acts) |

### Both sessions pooled (45 rounds)

The first session's escape climbs were mostly held off (D4), so the pool mixes two versions of the
escape. It shows the direction only. p is two-sided, from 20,000 shuffles of the arm labels
across the rounds. Other deaths are a round's deaths less its crash deaths.

| Per round | escape (21 rounds) | control (24 rounds) | Escape minus control | p |
|---|---|---|---|---|
| Score | 197 (SD 211) | 278 (SD 328) | −81 | 0.36 |
| Kills | 1.10 | 1.46 | −0.36 | 0.43 |
| Deaths | 3.57 | 3.21 | +0.36 | 0.45 |
| Crash deaths | 0.62 | 0.88 | −0.26 | 0.44 |
| Other deaths | 2.95 | 2.33 | +0.62 | 0.32 |

- No difference is outside noise, and Validation 5 (score or re-arms lower at p under 0.05) is
  not met.
- The escape rounds crash less but die more in other ways. That is the cost Validation 5 watches
  for: the escape overrides ADR 181's target hold, and flying away from the ground can also mean
  flying away from the fight.

### How the second session ended (03:00 to 03:11)

- **Round 16 never flew (measured).** PLAY was clicked at 03:00:26.95 (Team Deathmatch,
  Countdown). For 150 s the HEALTH crop read `7`, with no speed or altitude, on 206 probes. That
  is the intro and loading screens' signature (ADR 189 D6). `game_starting timed out after 150s
  without the HUD` at 03:02:59, then GAME_UNKNOWN. At 03:03:28 wingman clicked a real
  `CONTINUE`. From 03:03:49 the screen was the game's inbox
  (`unknown_20261209_030349_stuck41s.png`).
- **The operator was replying in the inbox (inferred).** The account's message "lol what was
  he even doing" is stamped 3:03 AM. Wingman read, in order, the letters of that sentence that
  are its hotkeys, at 03:03:53 to 56:
  - `o`, ignored under ADR 200;
  - `v`, which took a screenshot;
  - `n`, which forced GAME_LOBBY;
  - `o` again.

  It read the Enters at 03:03:31 and 03:03:58 as a manual claim and then lobby manual
  (SAF-001.5), and from then on it clicked nothing in the lobby.
- **The liveness guard fired at 03:08:56** (300 s without progress). At 03:10:53 the operator's
  `z` (from `:3`, not injected) stopped wingman in the lobby. Any exit other than 75 ends the
  loop (ADR 202). At 03:11:04 the operator started the acct2 game on `:3` again, without wingman.
- **Not changed.** Keys typed into the game's chat reach the hotkeys; ADR 200 guards `o` only.
  Here nothing unsafe followed, because lobby manual is the safe state while the operator uses
  the game.

### The third session (from 2026-12-09 03:27:40, `make r1`): ADR 215 flies

The first two `under_overhang` readings came in the first round, on Countdown, not on Crucible or
Stormbreak. The gaps are from the real `_MapData`; altitudes are from the BT line nearest the
reading:

| Time | Fix | Top, floor, underside | Aircraft | Reading | What happened |
|---|---|---|---|---|---|
| 03:30:13.871 | −894, −2005 | 678, 12, 673.5 (a 5 m slab) | 605 m, −198 m/s | Every candidate 0.1 s, `act=climb`; the escape fell back to it | ADR 086 was already forcing a climb; out at 143 m at 03:30:15, alive |
| 03:32:31.080 | 387, 889 | 742, 230, 482.6 | 447 m, +35 m/s, 36 m under the underside | The same | ADR 086 was forcing a climb as well; at 503 m and clear of the overhang by 03:32:32.5, alive |

- **The climb under an underside (measured).** Within the 150 m clearance margin of an underside
  (`clearance_margin_m`), every candidate reads blocked at once, and the act is then the climb on the warning. Before ADR 215 these
  readings were `inside_ground`, and nothing acted on them. In both events here, ADR 086's dive
  recovery was forcing a climb too, so the map's act changed nothing. The watcher now reports
  each crash within 6 s of an `under_overhang` reading (Validation 3).
- **How often (measured, before the change).** Over the 45 rounds of 2026-12-08 21:49 to
  2026-12-09 03:10, 22 of 5,449 fix readings lay in a gap: 10 mid-gap on Crucible, and 12 within
  150 m of an underside (11 on Crucible, 1 on Stormbreak).
- **Baseline for Validation 1 and 2 (the same 45 rounds).** The median `ms=` was 17 (p75 22,
  p95 100). `inside_ground` was 5.9% of Crucible's readings (110 of 1,853) and 0.8% of
  Stormbreak's (10 of 1,231).

Every crash within 8 s of an act, third session (counted as in the first):

| Round | Arm | Map | Death | After | What the controller did |
|---|---|---|---|---|---|
| 3 | control (ADR 174 `map`) | Stone Forest | 03:42:15 | a left turn, 0.8 s | The first warning, 3.0 s, came at 03:42:07 in a −13° dive from 2,070 m, and control flies nothing on it. At 09.96 ADR 181 withheld the recovery that two agreeing warnings called for. At 11.5 the map climb was held off for the target. ADR 148's climb flew from 13.3 until the map arm's left turn replaced it at 14.6, when every way out met the ground within 2.3 to 2.7 s. An escape round would have acted on the 03:42:07 warning, overriding the target hold |
| 3 | control (ADR 174 `map`) | Stone Forest | 03:45:19 | a climb, 3.6 s | At 03:45:13.6 the warning (2.6 s) found the climb clear, and the map climb was held off for the control point. At 15.3 it was held off again, with every way out at 0.6 s. ADR 148's climb started at 16.96, at −13° and 1,006 kph, too fast to pull out of. An escape round would have flown the clear climb at 13.6 |
| 5 | control (ADR 174 `map`) | Stone Forest | 03:57:34 | a climb, 2.0 s | At 03:57:24.3 the warning (1.8 s) found the climb clear, and the map climb was held off for the control point. It was held off again at 25.7 and 27.6, and the crash recovery at 28.9. ADR 148's climb started at 30.54 with the climb still reading clear, but the nose went from −17° to −25° and the speed rose to 1,171 kph by 31.85. Then the airbrake came on, too fast to pull out of. Why the pull did not raise the nose is not in the log (a steep bank, perhaps) |
| 5 | control (ADR 174 `map`) | Stone Forest | 03:59:10 | a right turn, 0.7 s | The first warning, 2.5 s, came at 03:59:04.9 with every way out clear, so the map arm flew nothing. At 06.6 the crash recovery was held off for the target. At 09.5 the chase had the nose at −37° at 1,499 m, every way out met the ground within 2.1 to 3.1 s, and the map arm turned right. An escape round would have acted on the 04.9 warning |
| 7 | escape (ADR 174 `control`) | Crimson Canyon | 04:08:07 | a climb, 0.6 s | The first warning came at 04:08:05.2 at 1,775 m, nose −7°, 935 kph, with holding course meeting the ground in 3.4 s. The escape chose a known-air climb that read clear, with 5.0 s of known-good air, and it started at 05.27 with the resupply marker in view (the fix working). ADR 148 carried it, but the nose rose only from −7° to −3° by 06.6, when every way out met the ground within 1.7 s. At 07.0 the airbrake came on, too fast to pull out of. The climb was flown at once, and it pulled far less than the model's climb |
| 9 | escape (ADR 174 `control`) | Crimson Canyon | 04:21:37 | a climb, 1.7 s | The first warning, at 04:21:35.7, gave 1.5 s at 173 m/s. The escape chose a known-air climb (5.0 s of known-good air), and ADR 148's hard emergency took it at 36.0. From 36.7 the fix was lost (`fix=none(no-compass)`), and at 36.76 the emergency cleared mid-hold (ADR 137 D9). The death came about 0.7 s later. A warning 1.5 s out at that speed leaves less time than the climb needs |

### Eight sessions pooled, by rounds within sessions (155 rounds, to 2026-12-09 16:50)

The sessions from 2026-12-08 21:49 to the 14:54 session's round 17. p is two-sided, from 20,000 shuffles
of the arm labels among each session's own rounds (scratchpad `arm_within.py`). The first session's
escape climbs were mostly held off (D4), so this pool mixes two versions of the escape. (At 08:58, over
the first 88 rounds, every p was 0.30 or more.)

| Per round | escape (66 rounds) | control (89 rounds) | Escape minus control, within sessions | p |
|---|---|---|---|---|
| Score | 388 | 448 | −73 | 0.145 |
| Re-arms | 0.21 | 0.25 | −0.02 | 0.82 |
| Kills | 2.18 | 2.53 | −0.39 | 0.16 |
| Deaths | 4.11 | 4.21 | −0.01 | 0.97 |
| Crash deaths | 0.71 | 1.08 | −0.34 | 0.041 |

- **The escape crashes less** (measured): a third fewer crash deaths a round, the first difference
  under p 0.05 in this trial, on its primary outcome (Validation 4).
- **It does not die less.** Deaths a round are the same in both arms (−0.01). The crashes it saves
  are replaced by deaths to the enemy, and it kills 0.39 less a round and scores 73 less. Neither is
  under p 0.05, so Validation 5 (score or re-arms lower) is not met.
- **The direction is ADR 174's and ADR 172's** (measured over their 325 and 356 sessions in
  [Performance 013](013-crashes-and-score-by-arm-in-the-per-round-trials.md)). The arm that acts on more
  terrain warnings crashes less and scores less. ADR 221 moves ADR 172's share on score for that
  reason.
- **What it means for the verdict** (inferred). By Validation 4 alone the escape is ahead. Validation
  5's score and kills lean the other way, short of its p 0.05. Adopting the escape on crash deaths
  alone could cost points, so the verdict waits for score (Design 022's 2026-12-09 revision).
- **Validation 3, within ADR 174's `map` draw, all eight sessions.** 16 of 328 escape acts were followed
  by a crash within 8 s (4.9%), against 31 of 369 map-arm acts in `control` rounds (8.4%). Unmatched, it
  is 36 of 683 (5.3%) against 31 of 369 (8.4%). The rule is not met.

### Ten sessions pooled, by rounds within sessions (228 rounds, to 2026-12-10 00:43)

The same method and script, with the 14:54 session read to its end (`logs/wingman_20261209_181325.log`)
and the operator's two `make r3` sessions (acct3, F-14) added: `logs/wingman_20261209_214723.log` and
`logs/wingman_20261210_004600.log`.

| Per round | escape (107 rounds) | control (121 rounds) | Escape minus control, within sessions | p |
|---|---|---|---|---|
| Score | 491 | 503 | −40 | 0.323 |
| Re-arms | 0.26 | 0.26 | −0.01 | 0.84 |
| Kills | 2.73 | 2.83 | −0.25 | 0.27 |
| Deaths | 3.78 | 3.94 | −0.02 | 0.94 |
| Crash deaths | 0.72 | 1.02 | −0.27 | 0.040 |

- **The escape still crashes less** (measured): 0.27 fewer crash deaths a round, p 0.040, with 73
  more rounds than the eight-session pool.
- **It still does not die less.** Deaths a round are the same (−0.02). The score gap narrowed from −73 to
  −40 and kills from −0.39 to −0.25, neither near p 0.05, so Validation 5 is still not met.
- **Validation 3, within ADR 174's `map` draw, ten sessions.** 18 of 471 escape acts were followed by a
  crash within 8 s (3.8%), against 39 of 498 map-arm acts in `control` rounds (7.8%). Unmatched, it is 56
  of 1,047 (5.3%) against 39 of 498 (7.8%). The rule is not met. In the two `make r3` sessions, 0 of 96
  escape acts in ADR 174's `map` draw were followed by a crash, against 8 of 129.
- **The verdict still waits for score** (inferred). The escape trades crashes for deaths to the enemy
  at about the same score, and 228 rounds cannot tell a 40-point loss from none.

### Thirteen sessions pooled: Validation 5 is met and the arm goes off (276 rounds, to 2026-12-10 06:03)

The same method and script (`arm_within.py`: per round, by rounds within sessions, p two-sided from
20,000 shuffles of the arm labels among each session's own rounds), with the three `make r3` sessions
since 00:46 added: `logs/wingman_20261210_013732.log`, `logs/wingman_20261210_024430.log` and
`logs/wingman_20261210_060603.log`.

| Per round | escape (126 rounds) | control (150 rounds) | Escape minus control, within sessions | p |
|---|---|---|---|---|
| Score | 513 | 580 | −88 | 0.022 |
| Re-arms | 0.27 | 0.37 | −0.11 | 0.117 |
| Kills | 2.92 | 3.16 | −0.34 | 0.098 |
| Deaths | 3.64 | 3.63 | +0.10 | 0.587 |
| Crash deaths | 0.75 | 0.97 | −0.18 | 0.135 |

Score a round, escape minus control, session by session (`arm_by_session.py`):

| Session log | Rounds escape / control | Escape minus control |
|---|---|---|
| `wingman_20261209_011629` | 14 / 16 | −18 |
| `wingman_20261209_031054` | 7 / 8 | −206 |
| `wingman_20261209_044040` | 4 / 5 | +166 |
| `wingman_20261209_060225` | 6 / 5 | −778 |
| `wingman_20261209_074927` | 5 / 8 | +99 |
| `wingman_20261209_112926` | 15 / 15 | +110 |
| `wingman_20261209_145435` | 8 / 22 | −62 |
| `wingman_20261209_181325` | 16 / 14 | −167 |
| `wingman_20261209_214723` | 14 / 16 | +105 |
| `wingman_20261210_004600` | 18 / 12 | +23 |
| `wingman_20261210_013732` | 2 / 6 | −202 |
| `wingman_20261210_024430` | 3 / 7 | −336 |
| `wingman_20261210_060603` | 14 / 16 | −335 |

- **Validation 5 is met for score** (measured): the escape scores 88 a round less within sessions,
  p 0.022. By the ADR's own rule the arm goes off: `known_air: {share: 0.0}` from the next session
  after the 06:47 gate.
- **It is not one session.** The escape lost in 8 of 13 sessions. The ten-session read gave −40
  (p 0.323). The last three sessions, all acct3 with the F-14, lost by 202, 336 and 335.
- **The crash advantage faded** from 0.27 fewer crash deaths a round (p 0.040) to 0.18 (p 0.135). In the
  last session the escape's acts were followed by a crash within 8 s more often than the map arm's,
  within ADR 174's `map` draw: 7 of 105 against 2 of 77. That is Validation 3's stop condition in that
  session alone.
- **What the escape traded** (inferred): fewer crashes against fewer kills (−0.34) and re-arms (−0.11),
  at the same deaths. Holding the airframe from the chase for `hold_s` costs the chase its target.

### How much warning the crashes got (2026-12-08 and 09, four sessions, 64 crashes)

This bounds what any way out can save. For each crash (no kill card), it records when the first
terrain warning (ttc_y or ttc_m at 3 s or less) came before the death, taken as the respawn edge
less 6 s, so ±1 to 2 s:

| First warning before the death | Crashes | Share |
|---|---|---|
| 3 s or more | 31 | 48% |
| 1.5 to 3 s | 18 | 28% |
| Under 1.5 s | 8 | 12% |
| Fixes, but no warning | 7 | 11% |

- Of the 57 warned crashes, the first warning already gave a median of 1.9 s to impact, and
  under 1.0 s for 13.
- With about 1.5 s between fixes, a steep chase dive goes from no warning to about a second left
  in one tick. Rounds 11, 16 and 26 above are that case.
- About half the crashes leave time for a manoeuvre. The rest need the danger seen earlier in
  steep dives, which is a change for a later trial, not ADR 214's choice of way out.

### Does switching from a climb to a turn cause crashes? (checked 2026-12-09 18:45, rejected)

A crash in the `make r3` session prompted the question. At 18:39:24, on Crimson Canyon, the
escape turned `right` instead of continuing its climb: the right turn had 4.5 s in known-good air,
against 4.4 s for the climb. That climb had brought the sink rate from -70 to -4 m/s, and
`ttc_m` on the current path read 1.2 s. The aircraft crashed about 0.8 s later.

Counted over every `ESCAPE:` act in the eleven logs from 2026-12-08 18:50 to 18:45 on 2026-12-09
(`escape_switch.py` in the session's scratchpad). A switch is an act that differs from the act
logged within the 2 s before it.

| Act | Acts | Crash within 8 s | Crash within 2.5 s | With `ttc_m` under 2 s: crash within 2.5 s |
|---|---|---|---|---|
| First act of a warning | 410 | 41 (10.0%) | 19 (4.6%) | 9 of 152 (5.9%) |
| The same act again | 325 | 32 (9.8%) | 23 (7.1%) | 21 of 263 (8.0%) |
| A climb switched to a turn | 34 | 7 (20.6%) | 3 (8.8%) | 1 of 19 (5.3%) |
| Any other switch | 123 | 15 (12.2%) | 4 (3.3%) | 4 of 93 (4.3%) |

- Within 2.5 s, the window in which a switch could cause the crash, a switch to a turn does no
  worse than the escape's other acts. The 8 s window doubles only because of crashes 5 to 7 s later,
  which the switch did not cause (inferred).
- The known-air margin of the chosen turn over the climb ranged from -2.4 to +2.5 s, with no
  pattern among the crashes.
- So no hysteresis is added to the escape while ADR 214's trial runs. A change to the escape arm
  mid-trial would also split its sample.

### How fast the emergency climb raises the path (checked 2026-12-09 19:05, inconclusive)

Round 4 of the `make r3` session crashed at about 18:55:58 on Crimson Canyon, at 1,055 KPH. The
escape's fallback climb started at 18:55:54.9 with the path at -38 deg. The next two readings
showed -48 and -43 deg.

Over 808 emergency climbs in nine logs (`climb_nose_curve.py` in the session's scratchpad), the
logged path angle changed by:

- a median +0 to +4 deg in readings logged 1.0 to 2.0 s after the climb started;
- a median +11 to +17 deg in readings logged 2.5 to 3.0 s after.

The way-out model's climb (Design 020: 22 deg/s of path after 0.5 s) gives +16 to +28 and +50 deg
at those times.

The logged angle cannot time the onset, though. It is asin(altitude rate / speed). The rate is
taken between two HUD readings about 1.5 s apart, and each reading is logged after about 0.5 s of
OCR (`telemetry._accept`). So a reading describes the path about 1.25 s before its log line
(inferred from the code). Shifted by that, the climb raised the path about 11 to 17 deg in its
first 1.5 s, against the model's 22 (inferred).

Earlier measures disagree on how the climb's rate depends on speed:

- whole-climb medians fell with speed: 21 deg/s at 400 to 599 KPH, 7 at 800 to 999, 5 at 1,000 to
  1,199 (Code Review 019 cycle 21);
- Research 020's fastest per-pull rates did not: about 20 to 25 deg/s at every speed.

Timing the onset needs a faster signal than the HUD reading, such as the 3 Hz black-box frames.
Until then, the way-out model's climb stays as it is.

How each column is counted:

- **Rounds:** from a `KNOWN AIR TRIAL: round N` line to `GAME_END_B`.
- **Crash deaths:** `DEATH CARD: no kill card` lines.
- **Acts:** `ESCAPE:` lines at INFO. `choice=fallback` is a fallback; any other choice is a
  known-air act.
- **A crash within 8 s of an act:** the death is taken as 6 s before its `RESPAWN DETECTED` edge.
