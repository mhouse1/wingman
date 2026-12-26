# Anomaly 025 — The F-22 Ignored Wingman's Steering Keys After Spawn

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-15 | 1.10.0          |

## Summary

On 2026-12-15 from 20:43, in the session started at 20:05:24, the operator saw wingman fly straight
and level until it died, several times, "as if in manual control". Wingman was not in manual control.
The FSM was in `GAME_BATTLE`, pursuit had the aircraft, and wingman sent about 200 key presses a minute
to `:3`. The game did not act on them. For 10 to 33 s at a time the HUD altitude did not move by a
metre and the nose stayed at 0°, while wingman held pitch and roll toward a target.

Every life it flew this way was in the F-22 Raptor. This was the first time wingman had flown the
F-22 in battle. The cause is not known. Tracking only; nothing is changed.

## Evidence

Log: `wingman.log`, session started 2026-12-15 20:05:24. It moves to `logs/` when the next session
starts. Map: Crimson Canyon. Jet in every automated round from 20:42:54: `JET NAME: F-22 RAPTOR`.

### The jet held altitude while wingman steered

From 20:46:49 to 20:47:22 the jet held 2151 m and about 1275 km/h with the nose level for 33 s. It
was then shot down (`killed by ... with 'GSh-30-1'`). Over the same span wingman logged roll and pitch
holds toward the target, for example:

```
20:46:48,540 HOLD[pitch]: None -> down (target err_y=+0.396 pred=+0.396 hold=3.44s rate=0.11)
20:46:51 PADLOCK: OFF | Altitude: 2151 | Speed: 1269 | Nose: +0° (level)
20:47:00 PADLOCK: OFF | Altitude: 2151 | Speed: 1279 | Nose: +0° (level)
20:47:12 PADLOCK: OFF | Altitude: 2151 | Speed: 1279 | Nose: +0° (level)
20:47:22 PADLOCK: OFF | Altitude: 2151 | Speed: 1272 | Nose: +0° (level)
```

The picture was live: speed changed, and the HUD and target marker moved. In the life from 20:45:33,
the jet flew level at 1199 m into a canyon wall. Blackbox frames:
`test_screenshots/path_blackbox/20261215_204556_death_00_204538.410.jpg` (level, wall ahead, target to
the right) and `20261215_204729_death_19_204719.998.jpg` (level at 2151 m after a hit to HP 66). The
capture budget prunes this folder, so these frames may not last.

### Frozen lives, the first 25 minutes of automated F-22 flight

| Life from | HUD altitude | Frozen for | How it ended |
|---|---|---|---|
| 20:43:53 | 550 m | about 12 s, to the crash | crash, no kill card |
| 20:44:13 | 1834 m | about 12 s, then a dive | crash, no kill card |
| 20:44:50 | 1838 m | about 16 s, then a dive | crash, no kill card |
| 20:45:33 | 1199 m | the whole life, about 16 s | flew into a wall |
| 20:46:23 | 550 m | about 12 s, to the death | crash, no kill card |
| 20:46:49 | 2151 m | 33 s | shot down |
| 20:47:31 | 2017 m | 19 s or more | shot down |

The 20:45:58 life responded, though slowly. Rounds from 20:57 to 21:19 show the same freezes after
spawn, at 20:57:48 (17 s), 21:05:24 (15 s) and 21:11:37 (19 s). When a frozen life recovers, it
begins answering 10 to 16 s after the spawn.

### It is new

The method counts stretches in `GAME_BATTLE` or `GAME_BATTLE_EJECT` where consecutive `PADLOCK:` altitudes stay
within 1 m for 9 s or more:

| Session log | Frozen stretches | Jet |
|---|---|---|
| `logs/wingman_20261215_103313.log` | 1 (14 s) | F-111 |
| `logs/wingman_20261215_140157.log` | 0 | F-111 |
| `logs/wingman_20261215_172003.log` | 0 | F-111 |
| `wingman.log` (20:05 session) | 5 or more | F-22 |

The detector restarts its count at each FSM change, so it misses the 33 s stretch at 20:46:49. The
true count is higher.

Across the 126 session logs in `logs/`, the F-22 appears only in short sessions with no battle
(14 lobby reads). The JAS39 Gripen flown by wingman at 20:10:37 in this session answered at once:
from 1142 m it was diving at −9° by 20:10:43.

## Ruled out

- **Keys not reaching `:3`.** The `XKey[:3]` tally counted wingman's presses there (for example
  `216 KeyPress events ... wingman pressed 215` at 20:45:25), and `XKey[:0]` counted none.
- **The Anomaly 024 probe key.** It ran at start-up in the 14:01 and 17:20 sessions too, and those
  flew normally. It presses one unbound keycode once.
- **The game losing X focus on `:3`.** The focus guard (ADR 098/099) never suppressed injection.
- **A modifier left held (ADR 157).** Alt was released at 20:39:28 and 21:00:33, which do not match
  the frozen stretches.
- **The operator's mouse off the game window, alone.** In 88 of this session's 103 clicks, the
  pointer was over no window. In the 14:01 and 17:20 sessions it was never off the window. But the
  10:33 session had pointer-off clicks from 07:09 to 07:18, and its F-111 rounds were not frozen.
  This may still be part of the cause together with something else.
- **Afterburner held.** Two lives began responding just after `e` was released (20:44:20) or the
  afterburner fuel ran out (20:45:07). But at 20:46:49 `e` was released and the jet stayed frozen
  for 33 s.

## Open questions

1. Does the F-22 ignore keyboard input after a spawn when the operator flies it by hand?
2. Was the operator using the desktop, with the mouse away from the game window, during these rounds?
3. What were the held keys, the focus window and the pointer state on `:3` during a frozen stretch?
   Nothing logs them today.

## Next step (proposed, not built)

Add an unresponsive-controls detector. When wingman holds pitch or roll for 3 s and altitude, nose and
compass heading do not change, log a WARNING with the `:3` keymap (`XQueryKeymap`), the focus
window, the pointer's window and the jet name. That captures the cause the next time it happens.
