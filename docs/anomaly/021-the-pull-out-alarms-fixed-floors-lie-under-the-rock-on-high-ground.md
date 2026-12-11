# Anomaly 021 — The Pull-Out Alarm's Fixed Floors Lie Under the Rock on High Ground

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-10 | 1.10.0          |

## Summary

The pull-out alarm (HLDD 001 part 2, Code Review 019 cycle 32) predicts the lowest point of a
pull-out started 2 s from now. It forces a climb when that point is under 600 m. Below 300 m,
[ADR 192](../adr/192-a-predicted-impact-pulls-up-through-the-chase-hold.md) lets it break the chase
hold ([ADR 181](../adr/181-the-chase-stays-on-its-target-through-missile-and-terrain-warnings.md)). Both floors are fixed HUD altitudes, "one
floor for every map" (`behavior_tree.py`). The HUD altitude is mesh y, the frame the terrain service
reads its ground in.

In December, 57% of crashes came over rock higher than 300 m, and 48% over rock higher than 600 m.
There the floors lie under the rock, so the alarm and the bypass fire late or not at all. 77% of
crashes had the chase hold in force in their last 10 s. Over rock above 300 m, the fixed bypass
fired 3 s or more before 11% of those crashes. A floor of 150 m above the rock, kept at 300 m where
the rock is lower, would have fired that early before 39% of them. That floor also starts more than
twice as many alarm episodes a round, and each one breaks the chase.

Measured unless marked. Nothing is changed; see "What it suggests".

## How it was found

The 19:04:59 crash on Crucible, in the operator's `make r3` session (Anomaly 018), was a chase-held
dive:

```
2026-12-09 19:04:52,831 [INFO] PADLOCK: OFF | Altitude: 1196 | Speed: 806 | Nose: -22° (dive)
2026-12-09 19:04:52,848 [DEBUG] TERRAIN: map=CRUCIBLE fix=1104,780 score=0.94/0.43 ground=1101 speed=207(fix 155) ttc_y=0.6s ttc_m=0.1s way_out=climb [hold=1.1s climb=clear left=1.1s right=1.1s left+climb=1.1s right+climb=1.1s] arm=control WARN act=- ms=15
2026-12-09 19:04:52,859 [INFO] Controller: climb suppressed — the pursuit owns the airframe (pursuit_mode.dive_safety off)
2026-12-09 19:04:53,740 [WARNING] TERRAIN WARNINGS AGREE: ESCAPE and LOOM within 1.0 s — the emergency climb starts (Code Review 019 cycle 25)
2026-12-09 19:04:54,481 [INFO] PURSUIT HOLD: crash recovery (two terrain warnings agree) withheld — the chase stays on its target (ADR 181)
2026-12-09 19:04:54,481 [INFO] Controller: crash recovery held off — the pursuit has the target in view
2026-12-09 19:04:55,963 [WARNING] BT: PULL-OUT WOULD NOT CLEAR — lowest point 540m under the 600m floor (alt=876m 571KPH path -43deg ttg=10s) — climb forced (HLDD 001 part 2)
2026-12-09 19:04:57,297 [INFO] ⬆️  CLIMB — holding nose up + afterburner (EMERGENCY, airbrake only in a steep dive) (target alt 5000, cap 90s)
2026-12-09 19:04:57,549 [INFO] Controller: climb — hard emergency inside a pursuit: flying through GAME_BATTLE_EJECT and the chase yields (ADR 148, cap 30s)
```

- At 19:04:52.8 the aircraft was 95 m above the rock under its fix. By the alarm's floor it had
  596 m of room, and by the bypass's floor 896 m.
- The agreeing warnings do not break the chase in a hold round. The first line says "the emergency
  climb starts", and the next second withholds it.
- At 19:04:55.96 the alarm predicted a lowest point of 540 m, which is above the 300 m bypass. The
  rock under the next fix stood at 1,004 m.
- The "held off" line is logged at most once every 10 s, so the hold-off went on unlogged until ADR
  148's climb started, at 19:04:57.3. That was 1.7 s before the death.

## The measurement

`pullout_ground.py` and `pullout_ground2.py` in the session's scratchpad cover the 98 logs from
2026-12-01 to 21:47 on 2026-12-09: 1,436 rounds and 1,430 crashes. 1,304 of those crashes have rock
under the last fix of their last 6 s.

- **The rock under the aircraft** is the cell's top, or the gap's floor when the HUD altitude lies
  under the overhang's underside (ADR 215). Crucible's opening has none (Anomaly 020).
- **The lowest point** is `wingman/pullout.py`'s `lowest_point_m` on each PADLOCK reading, with a 2 s
  reaction. It uses the same inputs as the tree, and gives 544 m for the 19:04:55.96 alarm, which
  logged 540 m.
- **The chase hold is in force** when a hold-off or withheld line comes in the 10 s before the
  death.
- A death is the respawn edge less 6 s. A crash is a `DEATH CARD: no kill card`.

### How high the rock was

| Map | Crashes | Median rock under the last fix | Rock above 300 m |
|---|---|---|---|
| Crucible | 262 | 1,036 m | 65% |
| Stone Forest | 243 | 822 m | 83% |
| Stormbreak | 169 | 706 m | 80% |
| Icebound | 160 | 28 m | 29% |
| Crimson Canyon | 155 | -55 m | 35% |
| Countdown | 119 | 340 m | 58% |
| Crimson Canyon Sunrise | 92 | -51 m | 35% |
| Icebound Snow | 89 | 13 m | 27% |

Over all 1,304 crashes, the rock stood above 300 m under 57%, above 600 m under 48%, and above
1,000 m under 27%.

### When each floor would have fired before a held crash

1,006 of the 1,304 crashes (77%) had the chase hold in force in their last 10 s. Each cell gives
the share in which the floor held at some point in the last 10 s, then the share in which it held 3 s
or more ahead.

| Floor for the lowest point | Rock up to 300 m (420) | Rock above 300 m (586) | All held (1,006) |
|---|---|---|---|
| 300 m: ADR 192's bypass today | 28%, 14% | 27%, 11% | 28%, 12% |
| 600 m: the alarm today | 42%, 26% | 36%, 17% | 39%, 21% |
| The higher of 300 m and the rock plus 100 m | 37%, 26% | 61%, 35% | 51%, 32% |
| The higher of 300 m and the rock plus 150 m | 40%, 28% | 64%, 39% | 54%, 34% |
| The higher of 300 m and the rock plus 300 m | 45%, 35% | 74%, 48% | 62%, 42% |

In 678 of the held crashes, a climb started in the last 10 s, at a median of 2.2 s before the
death.

### What each floor would cost

Each row counts rising edges over every reading with rock under it.

| Floor | Episodes | A round | Followed by a crash within 10 s |
|---|---|---|---|
| 300 m | 2,579 | 1.80 | 14.9% |
| 600 m | 3,567 | 2.48 | 13.9% |
| The higher of 300 m and the rock plus 100 m | 5,379 | 3.75 | 12.9% |
| The higher of 300 m and the rock plus 150 m | 5,747 | 4.00 | 12.6% |
| The higher of 300 m and the rock plus 300 m | 7,094 | 4.94 | 11.4% |

The 3,168 episodes that the rock-plus-150 m floor adds to the 300 m one are followed by a crash
10.7% of the time.

## Reading

- **Measured.** Over high rock, ADR 192's bypass seldom fires early enough before a held crash. A
  floor tied to the rock would fire 3 s or more ahead in more than three times as many.
- **Inferred.** Earlier would help. The climbs that did start, a median of 2.2 s before the death,
  failed. Whether 3 s or more saves the aircraft is not shown.
- **The cost.** More than twice the alarm episodes, and each breaks the chase the operator ordered
  held (ADR 181), so the trade is score against crashes. That is a question for a per-round trial.
- **Limits.**
  - The rock is the cell under the aircraft, not the ground along the pull-out ahead.
  - The hold is inferred from log lines in the last 10 s.
  - The terrain service's own way-out climb does simulate the pull ahead, at 22 deg/s.
    Performance 012 found the measured climb rate inconclusive, because of the instrument.

## What it suggests

- **A per-round trial of a floor tied to the rock**, built on 2026-12-10 as
  [ADR 222](../adr/222-in-half-the-rounds-the-chase-hold-bypass-measures-the-pull-out-from-the-rock.md)
  (Draft), in Design 022's shape. It changes only ADR 192's bypass, with a 150 m margin. Arm `rock`: the alarm
  and ADR 192's bypass compare the lowest point with the higher of the fixed floor and the rock under
  the fix plus a margin. Arm `fixed`: as today. Judge it on score a round within sessions (ADR 216),
  with crash deaths a round beside it. It changes the input of a rule the operator set ("a predicted
  impact pulls up even with the target in view", ADR 192), not the rule. So it is not a new
  per-feature guard; the operator's rejection of guard clutter (2026-10-02, a nose-down limit on
  [ADR 152](../adr/152-pursuit-resupply-priority.md)'s marker steering) was about those.
- **An open question.** On Countdown at 19:43:06.5, the map's climb was held off for the control
  point. The PADLOCK reading 0.05 s earlier (509 m, 891 KPH, -16 degrees) puts the lowest point at
  294 m, under the bypass. The tick order is not the cause: `update_emergency` computes the lowest
  point, `set_pullout_lowest_m` hands it over, and only then does the tree start the climb. With the
  previous reading's path, -12 degrees, the point is 362 m. So the tree's path may lag the PADLOCK
  line's.

  **Checked 2026-12-10: no lag, a rounding edge.** Measured over the 12 logs from 2026-12-09 01:16
  to 2026-12-10 00:43 (scratchpad `path_lag.py` and `held_vs_padlock.py`):
  - Of 398 pull-out alarm lines, the path matched the latest PADLOCK line's nose in 396 (41 where the
    two latest readings agree) and the one before it in 2. The altitude matched the latest in 392.
  - That tick decided on its own reading: no `the tree decides without this tick's telemetry` line
    came between the PADLOCK line and the hold-off.
  - The PADLOCK line rounds the nose to a degree. Between -15.5 and -16.5 degrees, `lowest_point_m`
    gives 303 to 285 m, and it is over 300 m above -15.66 degrees. So the tree's unrounded path could
    have put the point just over the bypass (inferred).
  - Of 197 `map climb held off` lines with a descending PADLOCK reading within 1.6 s, 9 implied a
    lowest point under 300 m. Eight of those had readings the tree does not use: a -90 degree path,
    which its 85-degree clamp skips, or a speed of 3,964 or 744,506 KPH. The Countdown tick is the
    only clean one.
