# ADR 206 — Follow a golden path only when it is on the way, to its own re-arm point, at its height

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-11-30 | 1.10.0          |

## Verdict (2026-12-04): golden paths off, the ring return stays in the trial

Validation 3's rule applied: "If the follow arm re-arms less at p under 0.05, the arm goes off."
The figures below are measured over the 218 rounds from 2026-12-03 04:20 to 12-04 06:06, with D7
and D8, eight sessions (`airspace-shadow.py --by-arm`, rounds permuted within sessions).

| | Follow, 111 rounds | Control, 107 rounds | |
|---|---|---|---|
| Re-arms | 49 | 79 | -0.30 a round, p 0.012 |
| Re-arms in runs a golden path engaged | 24 | 62 | p < 0.001 |
| Re-arms in runs no path engaged (the ring return's) | 25 | 17 | |
| Crashes per resupply run | 76 of 220 (35%) | 61 of 249 (24%) | |
| Blind searches of 20 s or more with nothing steering by the map (Anomaly 017) | 1 | 14 | |

- The loss is in the runs a golden path engaged, as it was with ADR 205's follower.
- In the runs no path engaged, which is where the ring return acts, the follow arm re-armed more.
  It also searched blind once against 14 times. That one search was on Icebound, with the
  nearest ring 4.5 km off, beyond the ring return's 4 km.
- The two sessions that first favoured the follow arm, p 0.63 over 34 rounds, were small-sample
  noise.
- New key `follow_paths` (schema default true; `false` in `config.yaml`): no golden path engages,
  D1 to D7. The ring return (D8, with its ring heights and its 2026-12-03 safety rules) flies
  alone on the follow arm, at share 0.5. The trial now measures the ring return against the
  marker seek.
- The ring return's safety rules were gated on 2026-12-03 10:02 but copied into the tree only at
  2026-12-04 06:10:43. The sessions above flew without them.
- **Sessions after the verdict:**
  - 2026-12-04 06:17, the operator's `make r` (main prefix), is the first with the safety rules
    and still has golden paths on.
  - `follow_paths: false` was gated in a worktree (lint clean; 5,138 passed, 1 skipped). Of the
    3 failures, 2 were the corpus checks a worktree's symlinked `test_screenshots` fails, and 1
    was `test_session_recording` wall-clock, the known flake (3 of 3 alone). It was copied in at
    06:43:59, in round 3 of that session.
  - The first session with paths off was planned as that loop's relaunch after round 30.
    Instead, the operator's `make r2` (acct2, SU-30) at 07:41:50 ended the 06:17 session after
    10 rounds. The 07:41 session is the first with paths off.
  - Paths off, the first two sessions (measured):
    - The sessions: 07:41 to 08:09 (acct2; the operator's `z` in GAME_STARTING after 4 rounds)
      and 08:09 to 09:23 (acct3; `z` in GAME_STARTING after 10 rounds). 14 rounds, 8 follow and
      6 control.
    - Re-arms: follow 6 in 8 rounds, control 1 in 6 (p 0.31). Crashes per run: 2 of 13 vs
      3 of 7. No golden path engaged.
    - 16 ring returns, and no death within 15 s of their roll.
    - The side guard withheld a roll 5 times, all toward a side the map said closed first, with
      the other side clear.
    - One blind search of 20 s or more on the follow arm (08:35, Stone Forest). The position
      fix was failing then (weak matches, and one fix at 9,992, 9,764, off the map), so there
      was no ring reading to steer by.
    - Far too few rounds for a verdict.
  - The third session with paths off: 2026-12-04 09:56 to 13:17, the operator's `make r1`
    (acct1; 30 rounds, exit 75), 14 follow and 16 control rounds.
    - Few resupply runs (14 per arm): re-arms 1 vs 2. Crashes per run 4 of 14 vs 1 of 14.
    - 24 ring returns. The side guard withheld 12 rolls.
    - The one death within 15 s of a ring-return roll that was a crash came at 12:54:32,
      Crimson Canyon. It was a turn back for ring 0, 1.4 to 1.7 km behind, with 0.6 to 1.2 s
      right rolls at 300 to 770 KPH, into a wall from 40 to 1,632 m. The map read clear on the
      straight path until 0.3 s before. Over all D8 logs, ring-return stretches that turned back
      for a ring 90 deg or more behind and 1 km or more off crashed within 10 s in 3 of 86,
      against 8 of 250 otherwise (measured), so turning back is not the cause.
  - **Paths off, pooled over the three sessions** (44 rounds, 22 and 22): re-arms 7 vs 3
    (+0.18 a round, p 0.37). Crashes per run 6 of 27 (22%) vs 4 of 21 (19%). No blind search on
    the control arm in these sessions. The one on the follow arm came while the fix was failing.
    No verdict yet.
  - The fourth session with paths off: 2026-12-04 13:19 to 15:33, that loop's relaunch (acct1).
    It ended with the operator's Backspace at 15:33 after 22 rounds, 13 follow and 9 control.
    - Re-arms 8 vs 1 (p 0.063). Crashes per run 1 of 18 vs 1 of 3. 19 ring returns. No blind
      search.
    - Three deaths came within 15 s of a ring-return log line. Two were shot down, by their death
      cards: 14:15 by an AIM-54, 15:06 by a Vulcan. The third was a crash at 13:48:25 on
      Stormbreak, 25 s after the ring return had let go of the roll at 13:48:00.
  - The fifth: 2026-12-04 15:51 to 17:39, the operator's `make r3` (acct3). It ended with the
    operator's Backspace at 17:39 after 15 rounds, 5 follow and 10 control.
    - Re-arms 1 vs 6 (p 0.48). Crashes per run 2 of 6 vs 2 of 12. 4 ring returns.
    - The 16:21:56 crash is the swept-turn case under Open.
    - Blind searches: 1 follow and 1 control. The follow one, at 16:22:54 on Icebound, began
      4.4 km from ring 0, beyond the ring return's reach (Anomaly 017, Open). The control one was
      at 16:44:30.
    - From 16:48 to 16:56 the game's reload prompt held the session (ADR 093, revised
      2026-12-04).
  - **Paths off, pooled over the five sessions** (81 rounds, 40 follow and 41 control):
    - Re-arms 16 vs 10, +0.16 a round, p 0.24 (`round_perm.py`, rounds permuted within
      sessions).
    - Crashes per run 9 of 51 (18%) vs 7 of 36 (19%).
    - Blind searches with nothing steering by the map: 2 follow (one while the fix was failing,
      one beyond 4 km) and 1 control.
    - No verdict yet.
  - Two short sessions, both the operator's `make r2` (acct2, SU-30). Each ended with the liveness
    guard's hard limit on a reward crate that the crate crop did not read: "+1 IDEAL MANEUVERING
    TOKEN" at 18:00, then "+225 TOKEN DOUBLERS" at 18:35. The crop now reads any "+N" card
    (`config.yaml`, `STALL_PARTS_CRATE`).
    - 17:44 to 18:14: 2 rounds, both follow. No re-arm in 4 runs; 3 of the runs crashed. 4 ring
      returns, no blind search.
    - 18:20 to 18:50: 2 rounds, both control. 1 re-arm in 2 runs.
  - **Paths off, pooled over the seven sessions** (85 rounds, 42 follow and 43 control): re-arms
    16 vs 11 (+0.13 a round, p 0.33). Crashes per run 12 of 55 (22%) vs 7 of 38 (18%). No verdict
    yet.

## Verdict on the ring return (2026-12-06): off, by Validation 3

Over the 325 rounds from 2026-12-04 19:11 to 12-06 09:40 (`airspace-shadow.py --by-arm`, no
config change), the follow arm re-armed 41 times in 167 rounds against 64 in 158: -0.16 a round,
p 0.032. Validation 3's rule applies, and the ring return goes off (`ring_return: false`). The
long blind searches on both arms sat a median of about 1,100 m above the ring. The trial's
follow arm now flies the ring descent of
[ADR 210](210-an-empty-rack-search-comes-down-to-the-rings-height.md) instead.

**Later data weakens the re-arm half** (measured). The last session with the ring return on,
2026-12-06 10:38 to 13:50 (the operator's `make r2`, 30 rounds), went the other way: follow 17
re-arms in 17 rounds, control 9 in 13. Pooled, from 2026-12-04 19:11 to 12-06 13:50, it is 58 in
186 against 73 in 174 (-0.11 a round, p 0.144). The rule tripped at the 09:40 cutoff, and does not
hold with this session added. The ring return stays off for the other reason: its 16 long blind
searches all had it steering and still sat a median of about 1,400 m above the ring.

## Decision

This replaces the follower of [ADR 205](205-fly-resupply-runs-onto-the-best-golden-path-as-a-trial.md)
(Design 017 phase 5). ADR 205's trial, its arms and its shadow stay. What the follower does on the
follow arm changes in three ways. The control arm logs what the new follower would have steered,
as before.

ADR 205's follower cost re-arms once it moved the aircraft: 11 in 111 follow rounds against 23 in
99 control rounds (p 0.034, rounds permuted within sessions; ADR 205 Verdict). Replayed over the
trial's logs, it engaged at a median detour of 1,166 m.

- **D1: only a path that is nearly on the way.** The follower engages only when flying via the entry
  point and along the path to its re-arm point is at most `max_detour_m` (500 m) longer than flying
  straight at that point. While engaged, it lets go once its aim lies `behind_deg` (90 deg) or more
  off the nose ("no longer on the way").
- **D2: it hands back at the path's own re-arm point.** It lets go within `rearm_handback_m`
  (300 m) of that point, measured along the path, on the path leg or within `capture_m` of the
  path. The handback at 800 m from the ring site's centre stays. The path's re-arm point is the fix
  3 to 6 s before the confirmed re-arm, and it can lie over 1 km short of the site's centre.
- **D3: it follows the path's altitude.** Each fix hands the controller the path's altitude at the
  aim point (`talt=` on the `GOLDENFOLLOW` line). `PathAltitude` pulses the nose toward it, as ADR
  171's descent does: one pulse per new flight-path sample, no sooner than `alt_min_gap_s` (3 s)
  after the last, and never a hold. The wanted angle points at the path's altitude at the aim,
  clamped to +20 and -15 deg.
  - On the path leg it has the pitch, up and down.
  - On the entry leg it only climbs, to the path's altitude. Below the path it has the pitch: up
    pulses, and nothing pressed between them. At or above it, the pitch is the run's, as before.
    Descending toward a path from off it is not proven free air.
  - Revised 2026-11-30 19:52 (Draft): as first flown, the entry leg gave the pitch back between
    pulses. The marker seek then dived the jet away from the path: at 12:02:51 to 12:02:58 it
    pressed nose-down 7 times between 3 up pulses, holding for up to 4.9 s, and the jet fell
    from 1,657 to 1,124 m under a path at 1,800 m (measured). The path leg already held between
    pulses.
  - It never descends toward a path, or from a reading, under `alt_floor_m` (50 m): the HUD drops
    the minus sign below 0 m, and a river path at -200 m would read as 200 m above it.
  - The dive guard turns a down pulse into nothing.
  - It logs `GOLDENFOLLOW: altitude up pulse` and `altitude down pulse`, with the reading, the
    path's altitude, the flight path and the wanted angle.
- **D4: the roll also while the run seeks with nothing on screen** (added 2026-12-01, Draft;
  `roll_without_marker`, schema default off). The follower took the roll only from the run's own
  steering: the marker in view (`resupply_control`) or every rack empty (`resupply_search`). With
  missiles left and the marker off screen, a run that is seeking (`seeking=True`) had no steering
  of its own for the follower to replace. The follower then stayed out, though it had engaged
  from the map. D4 also gives it the roll on those ticks: the run seeking, no target in view and
  no marked objective steered at. A target in view keeps the chase (ADR 181), as before. Yields,
  the descent and the climb-out still keep the follower out.

  Measured over the 13 ADR 206 logs to 2026-12-01 08:22 (`airspace-shadow.py --by-arm`; the
  per-tick count in the session scratchpad, `no_roll2.py`):
  - The follower had the roll in 7 of 15 follow stretches. With it, 4 of the 7 reached the path
    leg and closed a median 556 m on the best path. Without it, 3 of 8 reached it and closed 0 m.
  - The 8 stretches without the roll had 157 run ticks. Nothing was on screen on 66, a target
    alone on 47, and the marker on 44.
  - The stretches with the roll had 88 more ticks with nothing on screen, where it let go.
- **D5: the entry point is reached between fixes too** (added 2026-12-01, Draft;
  `capture_between_fixes`, schema default off). The path leg began only when a fix landed within
  `capture_m` (400 m) of the entry point, or on the final stretch on the path's heading. Fixes land
  about 1.5 s apart, 375 m at 250 m/s, so a pass beside the entry point could fall between two of
  them. The entry then lay behind and D1's hold let go, "no longer on the way", next to the path.
  At 21:50 on 2026-12-01 (Stone Forest, path #3, follow arm, with the roll) the aim read 403 m and
  63 deg, then 108 deg one fix later. The shadow put the aircraft 116 m off the best path. D5 also
  counts the entry point as reached when the way flown between the last two fixes passes within
  `capture_m` of it.

  Measured, replaying the real follower over the 24 ADR 206 logs and the live log to 21:54
  (`scripts/airspace-follow.py`; per-run ends in the session scratchpad, `d5ends.py`): of 64
  engaged runs, D5 changes 2. Both were "no longer on the way" releases on the entry leg that
  become path-leg captures ending in a handback (off-way ends 31 to 29, path leg 22 to 24,
  handbacks 13 to 15). No run ends worse. The near passes counted from the logs (11 of 23 entry-leg
  off-way releases had the entry point within 800 m at the last fix) are mostly crossings of the
  path at more than 45 deg, which D5 does not capture.
- **D6: the roll tap doubled** (added 2026-12-02, Draft; `kp` 0.6 to 1.2 and `max_hold_s` 0.8 to
  1.2 in `config.yaml`, schema defaults unchanged). The follower taps once per fix,
  `kp x |error|` seconds, and the fixes are 1.5 s apart. At 04:15 on 2026-12-02 (Crimson Canyon
  #85, follow arm) it held the roll for 17 s with ten right taps of 0.30 to 0.58 s. The track
  turned right at about 6 deg/s, and the aim, 45 deg off and 2.1 km away at the engage, went to
  87 deg off and opened to 1,846 m.

  Measured over the 131 fix intervals in the ADR 206 logs where the follower held the roll
  (turn = the track's change between fixes; per-interval rows in the session scratchpad,
  `turnrate.py`):

  | Tap seconds in the ~3 s window | Intervals | Turn toward the tap, deg/s (median, quartiles) |
  |---|---|---|
  | under 0.2 | 49 | +0.3 (-1.6 to 1.9) |
  | 0.2 to 0.6 | 43 | +2.1 (0.8 to 4.1) |
  | 0.6 to 1.0 | 25 | +5.3 (1.6 to 9.1) |
  | 1.0 or more | 14 | +8.9 (3.9 to 11.7) |

  The turn grows with the tap up to the longest seen, and depends little on speed (per tap
  second: 6.5, 8.2 and 5.2 deg/s below 150, at 150 to 220, and from 220 m/s). It went the tapped
  way in 71 of 82 intervals. At `kp` 0.6 a fix therefore corrects about 14% of the heading error.
  At 1.2 it corrects about 28%, still well short of the whole error a fix would have to correct to
  overshoot (inferred: the loop's lag is a quarter second of picture and up to 1.5 s between fixes,
  so this is a starting value). The tap stays under the 1.5 s between fixes. The 22:51 overshoot
  on 2026-12-01 (Watch notes) is the case to watch for.
- **D7: the closest golden path at the ring, not only the best** (added 2026-12-02, Draft;
  `closest_path`, schema default off, on in `config.yaml`; operator, 2026-12-02: "follow the
  closest golden path"). D1 checked only the ring's best path, and most runs had no best path
  within 500 m of the way. D7 offers every path at the ring and takes the one with the smallest
  detour, under the same limit and the same per-path checks (a side of its own, not already on
  its heading, not already at its re-arm point). Once engaged, the path is kept while the golden
  file still has it: it need not be the best. The engage line logs `best=#N` when it is not.
  - Every golden path is a re-arm with no crash in the 30 s after it, and with a climb-out from
    each waypoint that clears the mesh (`scripts/airspace-golden.py`). A path that is not the best
    one comes from a side whose clean re-arm score is lower.

  Measured, replaying the real follower (`scripts/airspace-follow.py --detours 500`, which gains
  D7's row) over 67 logs and 832 resupply runs with a golden reading, to 2026-12-02 17:15:

  | Rule | Runs engaged | Detour at the engage, m (quartiles) | Reached the path leg | Aimed behind on the path leg | Handbacks |
  |---|---|---|---|---|---|
  | D5, best path only (as flown to now) | 164 | 129 / 275 / 395 | 47 | 0 | 23 |
  | D7, closest path | 466 | 29 / 118 / 247 | 199 | 0 | 157 |

  - In a scratch replay of the same logs, 68 of D7's 459 engages then took the ring's best path,
    and 300 runs were ones the best path alone never engaged.
  - The gain is largest where rings have many paths: Countdown 28 to 138 runs, Stone Forest 34
    to 119. It is smallest on Stormbreak, 16 to 31 (at most 3 paths at a ring).
  - D7's releases in the scratch replay: 153 handbacks, 214 "no longer on the way", 51 ring
    changes, 135 other.
  - The replay says how often the follower flies and how far out of the way. It cannot say what
    that does to a run. Validation 3 and 4 still decide, now with about three times the engaged
    runs.
- **D8: the ring return** (added 2026-12-03, Draft; `ring_return`, schema default off, on in
  `config.yaml`; [Anomaly 017](../anomaly/017-an-empty-rack-search-circles-above-a-ring-it-cannot-see.md)).
  With every rack empty, the resupply search steered only by the screen. Near a ring far below
  the aircraft it circled with the marker under the camera's view. On 2026-12-03 at 02:44
  (Crimson Canyon) it circled 80 s about 1,850 m above ring 5 and the round ended without a re-arm.
  The logs from 2026-11-30 hold 33 such searches of 20 s or more (20 follow, 13 control).
  - **When it flies.** With no golden path engaged, the follower latches the ring the shadow names,
    once it is within `ring_return_max_m` (4,000 m). It steers for the ring site's centre on every
    fix, with its own `MapPointSteer`. Close in, the rear commit turns that into an orbit of the
    site.
  - **Its height.** The ring's height is the median altitude at the re-arm points of its golden
    paths (`ring_altitude`), followed by D3's `PathAltitude`. It goes down only within
    `ring_return_descend_m` (1,500 m) of the site, where the re-arms proved the air. Farther out it
    only climbs, like the entry leg. A ring with no golden path is steered for in plan only.
  - **Only with no marker on screen.** The command is `blind_only`: the pursuit drops it while it
    flies at a marker (the resupply's, or a marked objective's), so the marker seek keeps its own
    steering.
  - **Ends.** A golden path that engages takes over. It also ends with the run (re-arm, death, run
    over), or 6,000 m from the ring.
  - **Logs.** `state=return-start`, `return` (DEBUG) and `return-end`, without `path=#`, and
    `the ring return has the roll (ADR 206 D8)`. `airspace-shadow.py` reads only `engage`,
    `follow` and `release` and the golden-path follower's roll lines, so the path trial's counts
    do not change.
  - It is part of the follow arm. The control arm logs what it would have steered.
  - **Not addressed:** the climb that put the aircraft 1,600 m above the path in 10 s (Anomaly 017,
    Open).
  - **Revised 2026-12-03 05:10 (Draft): the ring's height comes from its own re-arms.** As first
    flown, the height was the median of the golden paths' re-arm points. Those points are the fix
    3 to 6 s before the confirmation, and they can lie far from the ring: 4 of Crimson Canyon ring
    2's 7 paths re-armed 0.9 to 2.7 km from it, up on the mesa.
    - Compared with the median altitude of the record's re-arms within 1,200 m of each ring, over
      the 26 rings that have golden paths, it was within about 130 m at most rings (median
      difference 99 m). It was badly off at three: Crimson Canyon ring 2 at 1,516 m against
      444 m, Crucible ring 4 at 1,940 m against 1,164 m (one path), and Icebound ring 1 at 854 m
      against 205 m (measured, the arenas' `*-airspace.npz` and `*-golden.json`).
    - Live, the ring return pulsed up toward Crucible ring 4's 1,940 m. The 04:37:02 re-arm there
      read at 1,508 m.
    - Two busy rings had no height at all, because they have no golden path: Crucible ring 0,
      54 re-arms at 646 m, and Crimson Canyon ring 1.
    - `airspace-golden.py` now writes each site as `[x, z, alt]`. `alt` is what `ring_sites`
      already computed: the median altitude of the re-arms it clustered into the site. The
      reading carries it as `ring_alt`. The ring return takes it first, and the paths' median
      only for a file that predates it.
    - Still imperfect: Crimson Canyon ring 3 has re-arms at about 390 m and 2,000 m within 200 m
      of each other, and the HUD drops the minus sign under 0 m (river rings read positive).
  - **Open: the ring return turns back for a latched ring that has fallen far behind**
    (measured, 2026-12-03 07:43:06, Icebound Snow, round in the terrain trial's control arm).
    - Ring 2 lay 3,304 m directly behind (`rel=+178`). The ring return held a 1.2 s left roll at
      664 m and 1,107 KPH, while the map gave `left=3.0s`, with right and the climb clear.
    - A golden path for ring 1 took the roll at 07:43:09. The map then read `ttc_m=1.3s
      way_out=climb`, the warning only logged in that arm, and the aircraft hit the ground about
      07:43:10.
    - Neither D8 nor the path follower checks the map's way out before it rolls.
    - One case: in the two D8 sessions, the 4 ring returns that started with the ring 120 deg or
      more behind had no deaths. Over all 43, 9 re-armed and 6 died within 30 s: 4 to enemy fire,
      and 2 logged as terrain, one of them a gun kill by its death card.
    - Candidates once the counts allow: let go of a ring behind and farther than
      `ring_return_descend_m`, or keep the roll off the side the map says closes first.
    - **Taken 2026-12-03 09:00 (Draft): the side guard.** A second case came at 08:58:04 to
      08:58:09 on Stone Forest, ring 0 (measured).
      - The ring return held left rolls of 1.2, 1.2 and 0.93 s, with a down pulse at the start.
      - The nose went from -6 to -27 to -53 deg.
      - At the third roll the map read `way_out=right [hold=3.8s climb=2.9s left=3.2s
        right=clear]`. No kill card on 2 reads.
      - Now `closing_side_guard` turns a ring-return roll toward a side the map's way-out table
        says meets the ground, while the other side is clear or closes later, into no roll
        (reason `terrain-left` or `terrain-right`). The table travels from the terrain reading
        through the tick (`_golden_follow_pending`).
      - It only withholds a roll. It never climbs, so the terrain trial's control arm still
        flies without the map's own action.
      - The path follower is unchanged: in its two terrain deaths it rolled toward the clear
        side.
      - Over the D8 sessions, 2 of 27 ring-return stretches with two or more rolls of 0.9 s or
        longer reached -40 deg, and so did 2 of 32 with fewer (measured). The knife-edge
        nose-drop (inferred) does not separate, so the roll tap stays as it is.
    - **Taken with it, 2026-12-03 09:32 (Draft): no nose-down while turning hard.** A third case
      came at 09:29:53 on Crimson Canyon Sunrise, ring 1 (measured).
      - The aircraft was at 879 m, +54 deg and 535 KPH. The ring return started 1,393 m out
        with a right roll of 0.98 s and a down pulse (flight path +54 against a wanted +20).
      - 1.3 s later it was at 792 m and -42 deg. Then 513 m at 1,009 KPH, the emergency climb
        started too late, and it was at 34 m and -90 deg at 09:29:58. No kill card.
      - The 08:58:04 case also began with a down pulse under hard rolls.
      - Over the D8 sessions (measured): 40 ring-return down pulses at a roll error of 0.5 or
        more were followed by 2 dives past -40 deg within 4 s and 6 deaths within 12 s. The 34 at
        less were followed by 0 and 1. That is small counts, about p 0.1, but they point the
        same way as the two crashes.
      - Now at a roll error of 0.5 (the ring 45 deg off the nose) or more, `down_ok` is false:
        the ring's height is followed up only, until the turn eases.
      - The two rules ship as one change. Both make the ring return manoeuvre less hard, and the
        trial cannot tell them apart.
  - **Open: the turn onto an entry point crosses unmapped-for terrain** (measured, 2026-12-03
    07:58:17, Icebound Snow, D7's path #30 into ring 1; the ring's best is #76; terrain trial
    control arm).
    - The follower engaged 1,403 m from the entry point, which lay 36 deg right, with the
      aircraft at 1,027 m, below the path's 1,296 m. Its right taps of 0.5 to 0.75 s per fix
      turned the nose slower than the track carried the aircraft WSW, into the ice cliffs south
      of the line.
    - At 07:58:21.8 the map read `ttc_m=1.8s way_out=climb hold=2.7s left=2.7s right=clear`,
      logged only in that arm. No kill card on 5 reads.
    - The straight line from the engage to the entry point is clear on the height map (highest
      ground -8 m), and so is the 07:43:06 one above. The terrain lies off the line, on the
      inside of a slow turn.
    - Both terrain deaths this session in the follower's or the ring return's last 15 s came
      within 900 m of each other, on the way to path #30's entry point, in the terrain trial's
      control arm.
    - Candidates: check the turn's swept track against the height map at the engage, or let the
      follower take the map's way out (a climb) on the entry leg. Either touches how the ADR 172
      trial's control arm flies, which needs the operator's word.
    - **Deferred** (2026-12-03 08:20). Over the whole 04:58 session, crashes per resupply run
      were 13 of 37 on the follow arm against 14 of 40 on the control arm (35% each). The two
      deaths are one spot, not a higher rate.
    - The map's way-out table would not have flagged 07:58 at the engage: `ttc_m=clear`, and the
      table is filled only within its decide window. Later the follower was already rolling
      toward the clear side, too slowly.
    - Revisit when the follow arm's crashes per run separate from the control arm's, or when
      the same path's entry leg kills again.
    - The ring return shows the same limit, with paths off and the side guard in (measured).
      - 2026-12-04 12:54, Crimson Canyon: a turn back for ring 0 ran into a wall the map's
        straight path read clear until 0.3 s before.
      - 16:21:45 to 49, Icebound: gentle right taps of about 0.5 s toward ring 2, at about
        1,100 m, with the map clear. At 16:21:49.96 the map read `right=2.7s left=clear
        climb=clear`. The side guard withheld the right roll (`terrain-right`), and the map arm's
        climb fired in the same tick. The aircraft hit the ground about 2 s later.
      - Both are turns into terrain that the straight-path check sees only about 2 s out. That
        is 2 crashes in about 70 ring-return stretches, against about 3% before the guard. The
        swept-turn check, candidate (a), is the next step if such cases accumulate.

The trial runs at `share: 0.5` from the first session after 2026-11-30 07:10, the `GOLDEN FOLLOW
TRIAL:` lines naming ADR 206. All the values above are starting values in `wingman/config_schema.py`
(`terrain_service.golden_paths.follow`).

## Consequences

- **The follower engages a fifth as often.** Replayed over 341 resupply runs at a ring with a
  golden path (19 logs, 2026-11-28 to 11-30, today's golden files), ADR 205's rule engaged 228 and
  ADR 206's 68 (measured, table below). Validation needs more sessions than ADR 205's.
- It changes fewer approaches by construction: an engaged path differs from the run's own line by
  at most 500 m of flying. Phase 5a's 9 points from the best side cannot all be won that way.
- The pitch is the follower's on the path leg. The marker's pitch returns at the handback.
- The leg to the entry point is still not proven free air (ADR 205). It is now short.

## Evidence

**ADR 205's follower, replayed** (`scripts/airspace-follow.py`, the real `GoldenFollower` over each
log's fixes, compass headings and resupply runs; measured):

| Rule | Runs engaged | Detour at the engage, m (quartiles) | Reached the path leg | Aimed behind on the path leg | Handbacks | Control runs engaged, re-armed |
|---|---|---|---|---|---|---|
| ADR 205 | 228 of 341 | 486 / 1166 / 2102 | 34 | 5 | 92 | 24 of 118 |
| ADR 206, detour 250 m | 36 of 341 | 9 / 55 / 138 | 12 | 0 | 7 | 4 of 14 |
| ADR 206, detour 500 m | 68 of 341 | 70 / 298 / 408 | 25 | 0 | 13 | 6 of 32 |
| ADR 206, detour 1000 m | 104 of 341 | 159 / 431 / 720 | 27 | 0 | 17 | 11 of 50 |

- **The replay matches what flew.** ADR 205's rule engaged 228 runs in the replay and 230 were
  logged at the time, 221 of them the same. The runs aiming behind were not matched one by one
  against the logged ones (8 on both arms in the 11 logs from 2026-11-29 06:16).
- **500 m was chosen for the count it keeps.** 250 m engages 36 runs in 19 logs, too few to learn
  from. Nothing measured separates 500 from 750 m on outcome: the replay cannot say what a follower
  would have done to a run.
- **The turn-backs D1 and D2 remove** (measured):
  - 2026-11-30 01:37:55, Icebound Snow (`logs/wingman_20261130_021158.log`): the path re-armed 1.2 km
    short of the ring site. ADR 205 passed its aim with no handback and commanded a full turn back
    (`rel=+151` to `+163`) for 6 s.
  - Replayed with D1's engage limit and D2 but without D1's hold, 4 runs drifted 400 to 1,100 m off
    the path after the capture, with 470 to 1,500 m of path left, and the path leg aimed behind them
    (14:06:29 on 11-28, 03:00:18, 19:06:09 and 22:14:24 on 11-29, all Stone Forest). The hold
    (`behind_deg`) lets go of those.
- **The altitude D3 follows** (measured, same run): the aircraft flew the path 540 to 830 m above
  it, and the marker left the view 9 s after the engage.

## Validation

1. **The rule flies as replayed.** `GOLDENFOLLOW[...]: state=engage` lines carry `detour=` at most
   500. No `GOLDENFOLLOW` line on the path leg shows `|rel|` of 90 or more.
2. **The altitude pulses.** `altitude up pulse` and `down pulse` lines appear on the follow arm, and
   `dalt` on the `GOLDENPATH:` lines of follow-arm path legs shrinks toward 0 across a stretch.
3. **Re-arms do not fall.** Re-arms per round by arm, rounds permuted within sessions
   (`airspace-shadow.py --by-arm`). If the follow arm re-arms less at p under 0.05, the arm goes
   off, as ADR 205's did.
4. **Safety.** Crashes per run on `follow` no higher than on `control`.
5. The outcome, clean re-arms from the best side, needs hundreds of engaged runs (ADR 205
   Validation 3). At 68 runs in 19 logs that is many sessions.

| Session | Code | Game UI | follow rounds | control rounds | Engaged runs, follow / control | Re-arms per round, follow vs control | Altitude pulses |
|---|---|---|---|---|---|---|---|
| 2026-11-30 07:36 to 09:21, the operator's `make r2` (wingman pid 2849742; ended by the operator's `z` in GAME_STARTING after 15 rounds), Tornado ADV | ADR 206 as above; gate lint clean, 5,022 passed | content 2026-10-28_08-50 | 8 | 7 | 2 (detour 416 and 430 m) / 1 (163 m) | 0 in 8 rounds vs 5 in 7 (p 0.077); in engaged runs 0 vs 0 (p 1.0) | 2 up pulses, both on the entry leg below the path (08:12:07 and 08:12:10) |
| 2026-11-30 10:45 to 11:21, three short operator sessions, F-106 and F-100 | as above | content 2026-10-28_08-50 | 2 | 0 | 0 / 0 | no resupply run | none |
| 2026-11-30 11:21 to 14:08, the operator's loop, 30 rounds (exit 75, ADR 202), Lightning F.53 | as above | content 2026-10-28_08-50 | 18 | 12 | 4 stretches (detour 163 to 311 m) / 3 (274 to 417 m) | 4 in 18 vs 3 in 12 (p 1.0); in engaged runs 0 vs 1 (p 0.40) | 5 up on the entry leg below the path; on the path leg 1 up (12:01:51, 2 m under it) and 1 down (12:16:29) |
| 2026-11-30 14:09 to 17:14, the same loop, 30 rounds, Lightning F.53 | as above | content 2026-10-28_08-50 | 18 | 12 | 2 (36 and 109 m) / 2 (139 and 451 m) | 3 in 18 vs 1 in 12 (p 0.76); in engaged runs 0 vs 0 | 1 up on the path leg (14:41:24, the -15 deg clamp) |
| 2026-11-30 17:14 to 18:09, three short operator sessions (17:40 Backspace standby), Lightning F.53 and F-100 | as above | content 2026-10-28_08-50 | 3 | 2 | 0 / 0 | no resupply run | none |
| 2026-11-30 18:34 to 21:46, the operator's `make r1` loop (wingman pid 531343; 30 rounds, exit 75), Lightning F.53 | ADR 206 with SAF-001.5 (the operator's lobby hold, edited 18:15, not this ADR) | content 2026-10-28_08-50 | 16 | 14 | 1 (21:26:47, 34 m) / 2 (21:06, 222 and 4 m), all Stone Forest late in the session. In the first 20 rounds none: as replayed (`airspace-follow.py`, measured), none of its 15 resupply runs with a golden reading (Crimson Canyon, Crucible, Icebound Snow, Stormbreak) had a path within even 1,000 m of detour; ADR 205's rule would have taken 4, at 1,703 to 2,476 m | 1 in 16 vs 1 in 14 (p 1.0); in engaged runs 0 vs 0 | none. The one follow engage came in a chase, which kept the roll (ADR 181): no "has the roll" line, and D1 let go at 92 deg after 1.5 s |
| 2026-11-30 21:46 to 12-01 00:37, the same loop's first relaunch (wingman pid 1168749; 30 rounds, exit 75), Lightning F.53 | plus D3's entry-leg hold (19:52), and ADR 207's Lightning boost from another session (19:40 to 19:43, not this ADR). Gate on the main tree with both changes: lint clean, 5,056 passed, 1 skipped | content 2026-10-28_08-50 | 16 | 14 | 3 / 3. Only one follow engage had the roll (22:51:54, Crimson Canyon Sunrise, path #112, 348 m). In the other two the dive recovery (23:35:24) and a chase climb (00:17:53) kept the controls, and D1 let go at 96 and 104 deg | 1 in 16 vs 2 in 14 (p 0.58); all 3 re-arms in engaged runs | 2 down pulses on the path leg (22:51:59, 22:52:02): the jet closed from 381 m off the best path to 7 m, and from 286 m above it to 191 m, while the marker pressed no pitch; then the marker went behind terrain and the run changed rings. **The entry-leg hold is not yet exercised**: the one engage with the roll came in above the path, where the run keeps its pitch |
| 2026-12-01 00:38 to 03:10, the same loop's second relaunch (wingman pid 1740919), Lightning F.53. Ended in round 25's matchmaking: the nested display `:3` closed at 03:10:21 after 84 s in GAME_STARTING (Stone Forest, TDM). The operator started a new `make r1` from their terminal at 03:10:33; the logs do not show what closed `:3` | the same | content 2026-10-28_08-50 | 10 | 14 | 2 engages in 1 run / 10 engages in 5 runs. In both follow engages (03:05:37 and 03:06:51) the chase kept the controls (ADR 181): no "has the roll" line. Since the entry-leg hold went in, the follower has had the roll in 1 of 5 follow engages | 0 in 10 vs 1 in 14 (p 1.0); in engaged runs 0 vs 0 | none |
| 2026-12-01 03:10 to 03:26, the operator's new `make r1` loop (wingman pid 2252851). Ended by the operator's `z` in GAME_STARTING at 03:26:55 after 3 rounds; MetalStorm and `:3` closed, loop over | the same | content 2026-10-28_08-50 | 3 rounds in all | | 0 / 2 | too few rounds | none |
| 2026-12-01 03:31 to 06:08, the operator's session (acct1), SU-35 and F-111 | the same | content 2026-10-28_08-50 | 11 | 13 | 1 (05:05:42, 315 m) / 1 (178 m). The follow engage had no roll: no marker on screen and a climb-out, 4 run ticks | 7 in 11 vs 3 in 13 (p 0.22); in engaged runs 1 vs 1 | none |
| 2026-12-01 06:14 to 06:30, the operator's session (acct2), F-4 | the same | content 2026-10-28_08-50 | 2 | 0 | no resupply run | | none |
| 2026-12-01 06:52 to 10:14, the operator's `make r3` loop (acct3; 30 rounds, exit 75), J35 Draken, Mirage III and F-4 | the same | content 2026-10-28_08-50 | 13 | 17 | 1 (09:49, 21 m) / 3 (275 to 326 m). The follow engage had the roll for 8 s and closed 99 m on the path; then the shadow's ring changed | 5 in 13 vs 6 in 17 (p 1.0); in engaged runs 0 vs 1 | 1 |
| 2026-12-01 10:16 to 17:38, the `make r3` loop's relaunch after round 30 (wingman pid 3676005), J35 Draken. 8 rounds; from 11:13 the servers were down for maintenance (GAME_UNKNOWN), and by 12:45 the game showed "Update Required". The liveness hard limit (11:28:37) could not end it (ADR 093 rev 2026-12-01); the operator stopped it at 17:38 | plus D4 (`roll_without_marker: true` in `config.yaml`); gate lint clean, 5,097 passed, 1 skipped | content 2026-10-28_08-50 | 4 | 4 | 3, all with the roll (D4 at 10:48:04 and 11:05:07; the 10:21:35 roll came by empty racks) / 1. 1 of 3 reached the path leg (10:48, path #8, handed back 728 m from the ring); median closed 0 m | 5 in 4 vs 2 in 4 (p 1.0); in engaged runs 0 vs 1 | 2 |
| 2026-12-01 17:41 to 17:46, the operator's `make r3` after the game update | the same | client update of 2026-12-01 17:38 (below) | 0 rounds: one matchmaking stall, then the lobby; ended 17:46:39, and the operator started `make r2` at 17:47 | | | | none |
| 2026-12-01 17:47 to 21:07, the operator's `make r2` loop (acct2; 30 rounds, exit 75), J35 Draken, JA37 Viggen and F-4 | plus ADR 093 rev 2026-12-01 (the liveness guard's safe point; the Update Required exit, edited 17:43 to 17:46, not this ADR) | client update of 2026-12-01 17:38: `GameAssembly.dll` and 534 content bundles rewritten. The 1,875 map bundles the terrain and golden paths came from are unchanged in name, size and time, except two night loading screenshots (measured), so the content-2026-10-28_08-50 files still apply | 8 | 22 (the draw is per round at share 0.5; 8 of 30 or fewer has p 0.016 two-sided) | 2 (18:45:45 detour 109 m, with the roll for 4 s until the compass dropped out at 18:45:48 and the HUD went 5 s later; 19:55:35 detour 423 m, no roll, let go at 92 deg after 9 s) / 2 (279 m, handed back 719 m from the ring; 457 m, let go at 97 deg) | 0 in 8 vs 5 in 22 (p 0.44); in engaged runs 0 vs 1 | none |
| 2026-12-01 21:07 to 12-02 00:27, the same loop's first relaunch (wingman pid 1521791; 30 rounds, exit 75), J35 Draken | the same, plus the Update Required crop's coordinates rewritten as the calibration writer emits them (no change in value) | the same | 13 | 17 | 5, all with the roll, none reached the path leg (Watch notes below) / 3 | 3 in 13 vs 6 in 17 (p 0.81); in engaged runs 2 vs 0 (p 0.44). Crashes per run 9 of 22 vs 3 of 29 (p 0.018, Fisher): 6 of the 9 in runs the follower never engaged, which fly as control does; 1 within 10 s of its roll (22:43, 0.9 s from impact at the engage). Pooled over the 25 logs since 2026-11-30 (the first few with ADR 205's follower): 69 of 247 vs 58 of 241, in engaged runs 16 of 55 vs 14 of 46 | 2 |
| 2026-12-02 00:28 to 02:03, the same loop's second relaunch (wingman pid 1959996), J35 Draken. Ended by a `z` in GAME_STARTING at 02:02:59 after 12 rounds; MetalStorm and `:3` closed, loop over | plus D5 (`capture_between_fixes: true`, set 21:55 in round 8 of the previous session); gate lint clean, 5,107 passed, 1 skipped, then the replay's rule-list test updated (73 passed in the affected files) | the same | 2 | 10 | 0 / 4. D5 not yet flown on the follow arm | 0 in 2 vs 2 in 10 (p 1.0) | none |
| 2026-12-02 02:07 to 04:05, the operator's `make r1` loop (acct1; wingman pid 2167887), F-5 Tiger and Lightning F.53. Ended by a `z` in GAME_LOBBY at 04:05:25 after 16 rounds | the same | the same | 9 | 7 | 1 (02:38:17, Crucible #8, detour 172 m): the roll for 22 s, turning from 64 to 12 deg off the entry's bearing and closing 2,242 to 841 m, until the round ended at 02:38:41; D5 not reached / 0 | 0 in 9 vs 1 in 7 (p 0.44); crashes per run 2 of 6 vs 0 of 3 | none |
| 2026-12-02 04:05 to 05:08, the operator's next `make r1` (wingman pid 2438439), F-5 Tiger. Ended by a `z` in GAME_STARTING at 05:08:01 after 8 rounds; loop over | the same | the same | 3 | 5 | 1 (04:15:12, Crimson Canyon #85, detour 258 m, `rel=+45`): the roll for 17 s, ten right taps of 0.30 to 0.58 s, the track turning about 6 deg/s while the aim went to 87 deg off; shot down by an IRIS-T at 04:15:35. The case for D6 / 0 | 3 in 3 vs 1 in 5 (p 0.73); crashes per run 3 of 5 vs 0 of 4 | none |
| from the first session after 2026-12-02 05:08 | plus D6 (`kp: 1.2`, `max_hold_s: 1.2`, set in round 2 of the 04:05 session); gate lint clean, 5,113 passed, 1 skipped | the same | | | | | |
| 2026-12-02 19:24 to 22:43, the operator's `make r3` loop's relaunch after round 30 (acct3; wingman pid 389344; 30 rounds, exit 75), Tornado ADV | plus D7 (`closest_path: true`), built in a worktree and copied in at 17:42 in round 13 of the operator's 16:20 `make r3` session; gate lint clean, 5,116 passed, 1 skipped, the 2 corpus checks a worktree's symlinked `test_screenshots` fails | the same | 11 | 19 | 16 stretches with the roll (median 13 s, 10 reached the path leg, 8 handbacks) / 24 runs. 17 of the 19 follow engages took a path other than the ring's best (`best=#N`), at detours of 1 to 465 m. The 20:29:58 run (Stone Forest, ring 5, path #146, best #88, detour 80 m) had the roll 13.7 s, handed back 705 m from the ring and re-armed 7.5 s later | 3 in 11 vs 14 in 19 (p 0.19); in engaged runs 2 vs 8 (p 0.42). The same direction as ADR 205's loss, not yet significant. Crashes per run 3 of 22 vs 7 of 40; 1 within 10 s of the follower's roll (22:04:46, Stone Forest #271, cause contested: health 170 to 85 under repeated missile warnings, and the map's 1.5 s ground warning, with the crash recovery held off for the resupply marker since before the engage) | 8 up, 4 down |
| 2026-12-02 22:45 to 12-03 00:36, the same loop's relaunch (acct3). Ended by the operator's `z` in GAME_LOBBY at 00:36:23 after 17 rounds; loop over | the same | the same | 6 | 11 | 6 stretches with the roll (median 17 s, 5 reached the path leg, 5 handbacks) / 6. 7 of the 8 follow engages took a path other than the ring's best | 0 in 6 vs 6 in 11 (p 0.099); in engaged runs 0 vs 1 (p 1.0). Crashes per run 4 of 11 vs 6 of 25; 1 within 10 s of the roll | 5 up, 5 down |
| 2026-12-03 00:37 to 01:13, the operator's next session (main prefix; F-15, F-4, J35). Ended by the operator's `z` in GAME_STARTING at 01:13:59 after 4 rounds | the same | the same | 2 | 2 | 2 / 1 | 2 in 2 vs 2 in 2 (p 1.0) | 1 up, 1 down |
| 2026-12-03 01:14 to 03:00, the operator's `make r` (main prefix) | D7 | the same | | | not analysed separately | | |
| 2026-12-03 03:01 to 04:19, the operator's `make r3` loop (acct3). Ended by the operator's `z` in GAME_STARTING at 04:19:55 after 11 rounds | D7 (D8 was copied into the tree at 03:37, in round 6; this process predates it) | the same | 5 | 6 | 1 / 2 | 2 in 5 vs 1 in 6 (p 0.55). 4 blind searches of 20 s or more (Anomaly 017): 3 control, 1 follow | |
| 2026-12-03 04:20 to 04:57, the operator's `make r2` (acct2; SU-35). Ended by the operator's `z` in GAME_STARTING at 04:57:15 after 4 rounds. **First session with D8** | plus D8 (`ring_return: true`), built in a worktree and copied in at 03:37:42; gate lint clean, 5,126 passed, 1 skipped, the 2 corpus checks a worktree's symlinked `test_screenshots` fails | the same | 3 | 1 | 4 / 1. 11 ring returns: 3 handed to a golden path that came on the way, 8 ended with the run. Median roll time 3 s (0 to 28). Closest approach 47 to 3,344 m. 4 re-arms during a ring return or 2 s after it; on 04:36:05 (Crucible ring 4) the ring return had the roll 28 s and came within 47 m | 5 in 3 vs 0 in 1 (p 0.75): too few rounds. **No blind search of 20 s or more** (0, against 4 in the 03:01 session). Crashes per run 1 of 10 vs 0 of 1; 1 death within 15 s of a roll (04:28:30, enemy fire after a missile evade's flare roll took the aircraft up from 139 m off ring 5) | ring return: down pulses only within 1,500 m. Its up pulses lost to the marker seek's dives on Crucible (04:36, 1,800 to 614 m with the crash recovery held off for the marker) |
| 2026-12-03 04:58 to 08:11, the `make r3` loop launched by this conversation's `/iterate` (acct3; wingman pid 1659753; 30 rounds, exit 75), F-111 and others | D7 and D8 (ring height from the paths' re-arm points) | the same | 13 | 17 | 16 with the roll / 23 | 10 in 13 vs 13 in 17 (+0.005 a round, p 1.0); in engaged runs 3 vs 10 (p 0.18). Crashes per run 13 of 37 vs 14 of 40 (35% each); 4 within 10 s of a roll (07:03 a gun kill by its death card, 07:39 a stall in the climb-out after a confirmed re-arm, 07:43 and 07:58 terrain on the way to Icebound Snow's path #30: Open, above). **Blind searches of 20 s or more with nothing steering by the map: 0 follow, 3 control** | |
| **D8 pooled**, 04:20 and 04:58 sessions, 34 rounds | | | 16 | 18 | 19 with the roll / 24 | **15 in 16 vs 13 in 18 (+0.215 a round, p 0.63)**; in engaged runs 4 vs 10 (p 0.22). D7 alone was 5 in 19 vs 22 in 32 (-0.42, p 0.075). Crashes per run 30% vs 34% | |
| from 2026-12-03 08:13:57, the loop's relaunch after round 30 (acct3; Tornado ADV) | plus D8's ring height from the ring's own re-arms, copied in at 05:42:01; gate lint clean, 5,128 passed. The golden files were rebuilt with the heights at 08:13 to 08:14 by the after-session `make airspace`: Crucible ring 4 1,940 to 1,508 m, ring 0 none to 645 m, Crimson Canyon ring 2 1,516 to 425 m, Icebound ring 1 854 to 342 m | the same | | | | | |
| **D7 pooled**, the three sessions above, 51 rounds | | | 19 | 32 | 24 stretches with the roll (16 reached the path leg, 14 handbacks) / 58 | **5 in 19 vs 22 in 32 (-0.42 a round, p 0.075)**; in engaged runs 2 vs 10 (p 0.29). Half the gap lies in runs the follower never engaged, which fly alike on both arms (3 in 19 vs 12 in 32): round-to-round noise is large. Crashes per run 7 of 37 (19%) vs 15 of 67 (22%) | |

**Next candidate, not changed yet: D1 engages paths whose aim is well off the nose.** It checks
the detour but not where the aim lies, then lets go at `behind_deg` (90 deg). At 10:21:35 on
2026-12-01 it engaged at `rel=+89`, rolled right for 0.6 s and let go 1.5 s later at 93 deg. Over
the 43 engaged stretches in the ADR 206 logs to then (measured): 37 engaged within 45 deg of the
nose and 2 of those ended "no longer on the way" within 4 s; 6 engaged at 45 deg or more and 4 of
those did. An engage limit of 45 deg off the nose would drop those taps. It waits until D4 has
sessions of its own, so the two can be told apart.

The 17:47 to 21:07 session weakens the case (measured): the two stretches that ended "no longer
on the way" there, 19:12:29 (control) and 19:55:35 (follow), engaged at `rel=-17` and `rel=+6`.
Their aims swung past 90 deg in 8 and 9 s while `aim_m` fell from 1,684 and 2,621 m to about
900 m. That reads as the aim point passing abeam, not an engage behind the nose (inferred: there
is no attitude trace). A 45 deg limit would not have stopped either.

**Watch, 2026-12-01 21:07 session, follow-arm stretches** (measured from the live log unless
marked):

- 21:50:07, Stone Forest #3: the entry point passed between two fixes (D5, above).
- 22:24:05, Crucible #8: the chase took the roll twice for a target (ADR 181); shot down by an R-77
  at 22:24:15, 2,284 m over ground at 1,402 m.
- 22:43:16, Crimson Canyon #120, engaged at `rel=-63` with the icon steering (HLDD 015) banking the
  other way: a crash with no kill card. At the engage the terrain service already read 1.2 s and
  0.9 s to impact (`way_out=hold`), so it counts against Validation 4's 10 s window but was set
  before the follower's 0.42 s roll.
- 22:49:14 and 22:49:35, Crimson Canyon #28: both lost to the chase. A target came into view and the
  chase's roll carried the aim from -28 to -98 deg, and from +73 to 123 deg after a compass outage.
  The second engaged at `rel=+81` and was closing (81 to 73 deg in 1.5 s) until then.
- 22:51:08, Crimson Canyon #120, `rel=-69`: the follower's own turn overshot. Two left taps (0.46 s,
  0.33 s) at 101 to 180 km/h, then a `compass-off-track` fix that steered nothing; the track turned
  205, 126, 59, 22 deg while the aim lay near 95. Inferred, not shown: a long tap at low speed
  leaves a bank that keeps turning the jet. At 21:50, 0.15 s taps at similar speeds barely moved
  the nose. Separating the two needs an attitude trace, not a change to `kp`.

`airspace-shadow.py` read the 18:45:45 stretch as an open 1,604 s roll. The follower's release,
"the resupply run is over", came at 18:47:34, 3 s into round 10, and its line carries the new
round's arm (`[control]`). The stretch table matched releases by arm, so the stretch stayed open
until the next engage. A release now closes the open stretch whatever arm it names, and the next
round's draw between two lines ends it at its last step: a run the round cuts short logs its
release only when the next run starts (the 02:38 stretch on 2026-12-02, 23 s of steering, read
242 s). The 18:45:45 stretch reads 2 s, to its last line before the compass dropped out, and "run
over" (`tests/test_airspace_shadow.py`).

**Pooled over the 9 logs from 07:36 to 18:34** (`airspace-shadow.py --by-arm`, measured):

- Re-arms per round: follow 7 in 47 rounds, control 9 in 38 (p 0.55). In engaged runs 0 vs 1
  (p 0.41). Validation 3 does not trip.
- Crashes per run: 11 of 51 on follow, 15 of 43 on control. None came within 10 s of the
  follower's roll (5 runs had it). Validation 4 holds so far.
- Validation 1 holds: the largest detour at an engage was 451 m. No `GOLDENFOLLOW` line on the
  path leg shows `|rel|` of 90 or more.
- Pulses: 9 up, 1 down, none withheld by the dive guard. No error names the follower.
- D2's handback has flown once, at 15:52:21 on Stormbreak ("0 m from the path's re-arm point").
  It reads 0 m because the fixes landed 6 s apart, carrying the jet past the 300 m line between
  them. In that stretch the controller never had the roll (`mission=False` on the BT lines), so
  nothing was handed back. The 3 handbacks with the roll were all the ring site's 800 m.

The session's re-arm gap is not the follower's (measured): all 5 control re-arms came in runs it
would not have engaged, 3 of them in one round, and a follow-round run it does not engage flies
as control does. Crashes per run: 2 of 17 on follow, 5 of 17 on control. Both engaged follow runs
were shot down by enemies, neither at the follower's hand (below). No run reached the path leg, so
D2's handback and the path-leg altitude are not yet seen live.

First follow run, 08:12:05 on Countdown (measured): engaged at 416 m of detour on the entry leg.
The marker seek had already pushed the jet into a 1,211 KPH dive at -18 deg before the engage
(`PULL-OUT WOULD NOT CLEAR` at 08:12:08). The follower pulsed the nose up twice, at 1,143 m and
916 m, and held the roll in two bursts of 1.2 and 0.7 s; the forced climb and the death camera
outranked it. An enemy's R-60 shot the jet down at 08:12:16. No error.

Second follow run, 08:59:29 on Stone Forest, ring 4, path #88 (measured): engaged 3.7 km from the
ring at 430 m of detour, steering 20 to 25 deg left for the entry point. The follower held the roll
in two bursts of 1.6 and 1.3 s. No altitude pulse: the jet was above the entry point's 1,256 m (1,493 to 1,321 m on the BT lines).
An enemy's ADEN gun shot it down; the death camera began about 08:59:33, and the incoming warning
had fired at about 08:59:27, before the engage.
