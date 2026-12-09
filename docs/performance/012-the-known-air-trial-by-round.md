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
| The next session started, the first after 01:16's (the loop ended at 03:10:53) | Plus [ADR 215](../adr/215-the-terrain-service-sees-the-air-under-an-overhang.md): the terrain service's collision test uses the overhang layer, in both arms. Gate: lint clean, 5,327 passed, 1 skipped (01:49); its six new tests fail under the top-only test | The same | | | | | |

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

How each column is counted:

- **Rounds:** from a `KNOWN AIR TRIAL: round N` line to `GAME_END_B`.
- **Crash deaths:** `DEATH CARD: no kill card` lines.
- **Acts:** `ESCAPE:` lines at INFO. `choice=fallback` is a fallback; any other choice is a
  known-air act.
- **A crash within 8 s of an act:** the death is taken as 6 s before its `RESPAWN DETECTED` edge.
