# ADR 266 — Wingman Turns Back From the Arena's Edge, and Flies to the Centre When Nothing Guides It

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-25 | 1.10.0          |

Operator, 2026-12-25: "wingman still files out of arena sometimes, we need to fix this by having it fly
towards center of map when nothing is providing navigation guidance and fix cases where the behavior tree
locks it and flies it out of arena". The measurements are in
[Anomaly 032](../anomaly/032-wingman-flew-out-of-the-arena-while-the-chase-searched.md).

## Decision

- **D1. The edge is a circle on the map, and the position says how far it is.** Each map in
  `terrain_service.maps` has its `arena_radius_m`. The aircraft's position, track and speed are
  [ADR 240](240-the-flight-state-is-carried-forward-on-every-picture-in-shadow.md)'s state on every picture.
  This is the first thing that flies on that state.
- **D2. Seven seconds from the edge, the aircraft turns back, whatever it is flying at.** The time is along
  the track it flies. The turn ends when the centre is within 60 degrees of the nose, and is given up after
  20 s.
  - In the chase it takes the pitch and the roll as the dive recovery does. Only the dive recovery and a
    missile evade outrank it. It breaks the target hold of
    [ADR 181](181-the-chase-stays-on-its-target-through-missile-and-terrain-warnings.md).
  - In the tree, `BoundaryTurn` flies on the position's verdict while the position is known. The orange arc on
    the minimap decides only when it is not.
- **D3. The turn is the bank key alone**, on the side the centre is on. It replaces the bank and pull of
  [ADR 107](107-boundary-turn-tactic.md) for these turns.
- **D4. With nothing to fly at, the chase flies toward the centre.** This is the blind search: no target, no
  marker, no icon on the ring, and the wait after a lost lock over. More than 3,000 m from the centre and more
  than 25 degrees off it, the aircraft banks toward it until it is within 10 degrees, then flies there with
  its wings level, climbing as the search climb did. Nearer than that it searches as before. The tree's
  fallback, AttackSupport, steers to the centre too; it replaces the shadow of
  [Design 013](../hldd/013-minimap-center-seeking-navigation-hldd.md).
- **D5. At a respawn only the spawn guard holds the nose up.** The last life's climb ends when the guard
  starts, and an ordinary climb waits until the guard has handed off. An emergency climb does not wait.

This supersedes [ADR 132](132-fly-the-spawn-heading-first.md) for a turn the position asks for: its guard holds off
false readings of the arc at a spawn, and no longer holds such a turn. For every other turn it stands.

## Consequences

- **No trial.** The operator asked for a fix, and a round that leaves the arena is lost time. Its effect is
  counted in crossings, not in score.
- **A chase is sometimes broken off.** Replayed over 1,403 rounds, D2 would have interrupted a target chase
  about 5 times, and 4 of those chases did leave the arena. All its trips come to about 20 in 100 rounds, nearly
  all in the search.
- **It needs the position.** On a map without data, or with no fix for 4 s, wingman flies as before. A turn
  under way goes on without a fix.
- **It rests on ADR 240's state, still Draft.** That state misses the next fix by about 70 to 120 m (median) at
  1.5 s; a 7 s warning is 1 to 2 km.
- **The spawn is not fully mended.** With the guard's pulses alone, 7% of lives still began facing out. D2 and
  D4 bring those back.
- The search climb moved from `Controller` into `wingman/blind_search.py` unchanged, which made the room
  [ADR 251](251-the-ratchet-counts-code-and-branches-and-only-the-controller-touches-its-private-state.md)
  asks for.

## Config

`pursuit_mode.arena`: `enabled`, `edge_turn_s` 7, `edge_release_deg` 60, `edge_max_s` 20, `centre_beyond_m`
3000, `centre_off_deg` 25, `centre_on_deg` 10. `enabled: false` restores the flying before this ADR, all but D5.

## Validation

Offline: an aircraft flown straight out, at three speeds and six headings, at the turn rates measured in the
chase, never crosses in 180 s (`tests/test_arena.py`).

Live, read from the `ARENA:` lines and the summary at shutdown:

1. Over the first 100 rounds, at most one crossing (`ARENA: crossed the edge`). Before: 44 in 1,403 rounds, about 3 in
   100.
2. At least 9 in 10 turns end with `turned back`, not `given up`.
3. Fewer than 10% of respawns begin facing out of the arena. Before: 12.1%.
4. Deaths within 20 s of a respawn stay at or under 5%. Before: 4.3 to 4.6%, whoever held the nose up.
