# Performance 018 — Why Impulse Kills Half as Often as VEDA

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

Impulse launches far fewer missiles than VEDA, because its chase loop takes 3.8 times as long to come
round. Its missiles hit as often, and it dies as often. The game's frame rate is not the main cause.
The likely cause is a sustained power limit that holds Impulse's processor well below its rated clock
in battle. With that limit raised, the chase loop takes a quarter less time and Impulse launches about a
third more missiles. Over 27 sessions that has not shown a gain in kills or score, and Impulse still
scores about 60% of what VEDA does in the same jet and mode (section 5).

This document leaves out team play and the hosts' hardware. The repository is public, and
[Design 023](../hldd/023-fleet-link-veda-and-impulse-hldd.md) keeps the hardware out of it. It
follows on from [ADR 252](../adr/252-each-host-reports-its-own-session-figures-and-veda-compares-them.md),
which showed that the gap is kills and not the jets, the hours or the code.

## 1. Where the kills are lost

Wingman's own rounds, without manual takeovers: 454 on Impulse since 2026-12-04, and 1,242 on VEDA
since 2026-12-15, when its oldest kept log begins. VEDA's means are weighted to Impulse's mix of the
nine jets both hosts flew.

| A round | VEDA | Impulse |
|---|---:|---:|
| Time in a chase | 213 s | 217 s |
| Target marker in view, while chasing | 91 s | 60 s |
| Missiles launched | 13.9 | 5.4 |
| Kills per missile launched | 0.20 | 0.22 |
| Kills | 2.83 | 1.18 |
| Deaths | 3.86 | 3.91 |
| Score | 538 | 229 |

- **The lost kills are missiles never launched (measured).** Impulse launched fewer in each of the
  nine jets.
- **The gap in launches has two parts (measured):** 1.5 times less time with the target in view,
  and 1.7 times fewer launches for each minute it is in view.
- **The first sight of a target comes later:** 11.9 s into a chase against 5.8 s, p50.

How it was counted: a launch is a fall in the missile count that wingman reads off the HUD, and the
other chase figures come from the `PURSUIT SUMMARY` lines. Impulse reads the count less often, but a
missed reading does not lose a launch unless a rearm falls in between.

## 2. The game's frame rate is not the main cause

Each group of rounds against VEDA's mean for the same jet, with a 95% interval that resamples whole
sessions:

| Rounds | n | Kills | Missiles launched |
|---|---:|---:|---:|
| VEDA, 33 fps or less | 185 | 0.91 (0.83 to 1.00) | 0.93 (0.87 to 1.00) |
| VEDA, 18% bad frames or more | 22 | 1.12 (0.79 to 1.37) | 1.02 (0.83 to 1.19) |
| Impulse, all | 458 | 0.42 (0.34 to 0.49) | 0.39 (0.34 to 0.44) |
| Impulse, 33 fps or more | 151 | 0.38 (0.27 to 0.46) | 0.35 (0.29 to 0.40) |

VEDA keeps nine tenths of its kills when its game runs as slowly as Impulse's, and Impulse gains none
when its game runs faster. The rounds were not randomized. The frame rates are the game's own
(`GAME STATS`).

### Nor is it the terrain and airspace data

VEDA learns the airspace record, and Impulse had neither the maps nor the record until the fleet
deploy brought VEDA's copy. So Impulse's own rounds before and after are the test (against VEDA's
mean for the same jet, sessions resampled):

| Impulse's rounds | n | Kills | Missiles launched | Deaths |
|---|---:|---:|---:|---:|
| No terrain or airspace data (2026-12-04 to 12-21) | 374 | 0.42 (0.33 to 0.49) | 0.40 (0.34 to 0.44) | 1.00 (0.94 to 1.06) |
| VEDA's data (from 2026-12-23) | 84 | 0.40 (0.32 to 0.54) | 0.35 (0.27 to 0.49) | 1.04 (0.93 to 1.23) |

- **The gap is the same size with the data as without it (measured).**
- **It may have helped a little in some jets.** In the three jets flown both before and after, kills
  went from 0.26 (0.15 to 0.33, 78 rounds) to 0.40 (0.32 to 0.54, 84). The OCR and flare changes
  ([ADR 253](../adr/253-each-ocr-reader-runs-on-two-threads-not-on-the-whole-machine.md),
  [ADR 254](../adr/254-flares-go-out-when-the-warning-is-read-not-when-the-main-loop-comes-round.md))
  came the same day, so the data cannot be credited with it.
- Impulse has the data but reads it slowly: a terrain query takes 18 times as long (section 3).

## 3. The chase loop

From two sessions a host on 2026-12-23, on the same code, p50:

| Figure | VEDA | Impulse | Ratio |
|---|---:|---:|---:|
| One chase cycle | 196 ms | 745 ms | 3.8 |
| Lead ring | 29 ms | 194 ms | 7 |
| Path view | 63 ms | 588 ms | 9 |
| Range reading | 28 ms | 407 ms | 15 |
| Terrain query | 21 ms | 376 ms | 18 |

```
VEDA     PURSUIT SUMMARY: end=external:respawn_detected dur=62.7s scans=142 locked=70 (49%) first_lock=5.0s ammo=4->119 switched=yes
Impulse  PURSUIT SUMMARY: end=external:respawn_detected dur=49.2s scans=59 locked=18 (31%) first_lock=14.6s ammo=6->6 switched=no
```

- **Every stage is slower**, so no single stage explains the gap. That points at the machine.
- **The slow loop explains the launches (inferred).** Each cycle finds the target, steers to it and
  taps fire. At a quarter of the rate, the nose follows an older picture and the taps come less often.
- **The loop's speed cannot be judged by comparing rounds on one host.** Pictures with a target in
  view cost more, so good rounds have slower loops.

## 4. Causes

| Cause | State |
|---|---|
| Impulse's clock falls by more than half early in every session, and stays there | Measured, 9 of 9 sessions |
| A sustained power limit on its balanced profile holds it down | Supported in part: with the limit raised, the clock rose and the chase loop sped up. The effect on score is not shown yet (section 5) |
| The target projection resets when two pictures are more than 0.6 s apart (`_MAX_GAP_S` in `wingman/target_projection.py` and `wingman/lead_aim.py`) | Measured: Impulse's median gap is 0.74 s, so [ADR 247](../adr/247-the-chase-aims-ahead-of-a-moving-target-with-every-weapon.md)'s lead aim almost never runs there. The gap in kills is older than the lead aim, so this is a small part at most |

## 5. The test: Impulse on its performance profile

One change, made between two sessions, with the same code. It is judged in this order:

1. **The clock in battle.** If it does not rise, the power limit is not the cause.
2. **The chase cycle**, p50, against 745 ms. Both of these show within a round or two.
3. **Missiles launched and kills a round**, for the same jet. These need several sessions.

The projection's 0.6 s limit is left alone until then, because a faster loop may bring the gap
under it.

| Session on Impulse | Profile | Rounds | Clock | Chase cycle p50 | Warning detect p50 | Launched a round | Kills a round |
|---|---|---:|---|---:|---:|---:|---:|
| 2026-12-23 23:12, F-5 | Balanced (before) | 7 | 1.00 | 742 ms | 2.00 s | 1.1 | 0.43 |
| 2026-12-24 00:18, F-14 | Performance | 8 | 1.13 | 577 ms | 1.66 s | 14.8 | 4.38 |
| 2026-12-24 01:11, F-14, stopped by hand | Performance | 2 | Too few readings | 540 ms | 1.52 s | 11.5 | 2.50 |
| 2026-12-24 02:40 to 12-25 05:13, 25 sessions, six jets | Performance | 192 | 1.22 | 546 ms | 1.47 s | 5.7 | 0.90 |

*Clock* is the session's median in battle, relative to this first row. The last row's clock and timings
are the medians of its 25 sessions. VEDA's session in the same
hour, for scale, in an SU-34: chase cycle 192 ms, detect 0.27 s, 7.8 launched and 1.33 kills over 6
rounds without a takeover. Different jets, so only the timings compare.

A first flight on the performance profile, 2026-12-23 23:59, was stopped by hand in matchmaking
after under a minute on both hosts. It flew no round, so it has no row.

### The verdict, 2026-12-25

Twenty-seven sessions and 202 rounds, all on the performance profile. The jets changed from session to
session, so each round is compared only with rounds of the same jet and game mode. Wingman's own rounds,
without a takeover. Intervals are 95% and resample whole sessions.

| Impulse, a round | Launched | Kills | Score |
|---|---|---|---|
| Now against itself before, in December (74 rounds) | 6.1 and 4.5: 1.37 times (1.04 to 1.70) | 1.39 and 1.24: 1.12 times (0.71 to 1.70) | 239 and 267: 0.89 times (0.59 to 1.64) |
| Now against VEDA (103 rounds) | 0.59 times (0.49 to 0.73) | 0.61 times (0.41 to 0.88) | 0.59 times (0.44 to 0.83) |
| Before against VEDA, for scale (334 rounds) | 0.44 times (0.38 to 0.50) | 0.50 times (0.41 to 0.57) | 0.49 times (0.42 to 0.57) |

- **The power limit was a brake on the loop (measured).** The clock in battle rose by about a fifth. The
  chase cycle fell from 742 ms to between 507 and 577 ms in every session, and warnings are detected half
  a second sooner. The loop still takes 2.8 times as long as VEDA's 195 ms.
- **Impulse launches more (measured).** About a third more missiles a round, in the same jet and mode.
- **No gain in kills or score is shown.** Team Deathmatch is flat in both jets with enough rounds on
  each side: the F-14 scored 338 against 371 before (10 and 94 rounds), the MiG-21 103 against 114 (16
  and 40). In Priority Target the F-14 scored 833 against 432, as much as VEDA's 830, but over 8 rounds
  in 2 sessions, and the MiG-21 went the other way (70 against 218, 5 and 13 rounds).
- **Those two days may have been harder.** VEDA's own rounds scored 0.79 times (0.58 to 0.93) what they
  had before, in the same jets and modes. That would hide part of a gain.
- **Keep the profile on.** The loop is faster, and nothing got worse that can be told from noise.

Next, still leaving team play out: find what takes the processor's time on Impulse in battle, feature by
feature, since the loop is what separates the two hosts. Then try the projection's 0.6 s limit.
