# Anomaly 032 — Wingman Flew Out of the Arena While the Chase Searched

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-25 | 1.10.0          |

## Summary

The operator reported that wingman still flies out of the arena at times. From 2026-12-14 to 2026-12-25 it did so
44 times in 1,403 rounds, about 3 in 100. wingman's own counter saw 5, because it does not look during a
chase. Three causes, answered by
[ADR 266](../adr/266-wingman-turns-back-from-the-arenas-edge-and-flies-to-the-centre-when-nothing-guides-it.md):

1. **Nothing watched the edge in the chase.** The tree's `BoundaryTurn` acts only in `GAME_BATTLE`. The chase
   flies in `GAME_BATTLE_EJECT`, about 84% of the battle, where the tree selects Idle.
2. **With nothing in view, the chase flew straight on.** The search climb holds the wings level up to 7,000 m on
   whatever heading the last fight left.
3. **One respawn in eight began facing out of the arena.** The game spawns the aircraft facing the centre. Too
   much nose-up at the spawn flew it over the top.

## Who was flying

A crossing is a position fix, or one carried forward, past the edge. Of 48 found, 44 have a clean run-up; the rest
rest on a doubtful fix.

| What was flying | Crossings |
|---|---:|
| The search | 31 |
| A target chase | 10 |
| A control point | 2 |
| The tree's Climb | 1 |

Of all 48, 20 came within 15 s of a respawn. In the search, 24% of ticks were more than 3 km from the centre and pointing more than 90
degrees away from it.

## The edge of each map

The edge is a circle about the map's centre. It was measured two ways: from averaged minimap frames, and from the
logs, as the position fix's distance from the centre plus the orange arc's distance read on the same tick.

| Map | Radius | Evidence |
|---|---:|---|
| Countdown | 10,000 m | frames and logs |
| Crimson Canyon | 9,990 m | 203 frames, one clear peak |
| Stone Forest | 8,965 m | frames and logs |
| Colossus | 8,965 m | logs, 98% within 300 m |
| Icebound, Icebound Snow, Stormbreak | 7,090 m | logs, 96 to 99% within 300 m |
| Crucible | 6,940 m | few frames: the least certain |

## The spawn

A life counts as reversed when it began more than 135 degrees off the centre.

| Nose-up pressed by | Respawns | Reversed |
|---|---:|---:|
| All | 2,779 | 12.1% |
| The last life's climb, still pulsing | 581 | 21.5% |
| No climb during the guard, one within 2.5 s after it | 226 | 22.6% |
| The spawn guard alone | 1,790 | 7.4% |

- The last life's climb ran on through the respawn screen, reading the dead aircraft's altitude.
- The tree's floor climb started on the tick that ended the guard, up to 0.1 s after the guard's thread opened the
  target watch that should have refused it: 286 times in 4,825 respawns.

```
02:11:36,458 [INFO] Controller: target watch — level for 2.0s looking for a target before any climb
02:11:36,530 [INFO] CLIMB — holding nose up + afterburner (target alt 1000, cap 22s)
02:11:36,782 [DEBUG] Controller: climb pitch pulse (up, rate=None, angle=None)
```

Deaths within 20 s of the hand-off were the same for the three groups (4.3%, 4.6% and 4.3% of 4,773 lives), so taking the extra
nose-up away should not cost crashes.

## The turns

| Turn | Rate | Turned the wrong way |
|---|---:|---:|
| The bank key alone, held 2 s or more | 27 to 31 deg/s | 2 to 13% |
| Bank and nose-up | 12 to 15 deg/s | 18 to 24% |
| `BoundaryTurn` as flown | 9 deg/s | 24% |

`BoundaryTurn` also turned for edges that were not there. Of 68 turns with a known position, 8 began within 2 km
of the edge and 34 more than 3.5 km from it.
[ADR 107](../adr/107-boundary-turn-tactic.md) found the bank alone inert, but there a climb was holding the nose
up at the same time.
