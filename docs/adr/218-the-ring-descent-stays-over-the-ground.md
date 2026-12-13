# ADR 218 — The Ring Descent Stays Over the Ground

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-09 | 1.10.0          |

Supersedes the target in [ADR 210](210-an-empty-rack-search-comes-down-to-the-rings-height.md)
D2 and the pace in D3. The descent has been off since 2026-12-07 09:17 (`ring_descent: false`,
ADR 210 Revisions), so nothing flies differently until it is turned back on. The change comes from
[code review 020](../code-review/020-2026-12.md), item CR-020-05, which asked for it before the
descent flies again.

## Decision

- **D1. The descent never aims under the ground.** The ground is the higher of two heights: the
  height map's top under the fix (the reading's `ground`), and the highest top along the track
  for the terrain service's `decide_s` (5 s), carried forward from the last fix
  (`TerrainService.ground_ahead`). The descent's goal is the higher of the ring's target (its
  height plus `ring_descent_margin_m`) and that ground plus the same margin. The descent starts
  only `ring_descent_start_above_m` over the goal, and it ends at the goal. The ring's own target
  still only falls (ADR 210, revised 2026-12-07). The ground's floor moves with the ground, so
  rising ground can end a descent.
- **D2. The pace is the height over the ground.** The fastest descent allowed is the height over
  that ground over `ring_descent_ttg_s` (45 s). ADR 210 D3 used the HUD altitude, which is the
  map's height (mesh y), not the height over the ground.
- **D3. With no ground, ADR 210's law.** With no fix within 2 s, or no map data, the ground is
  unknown, and the target and pace are ADR 210's.
- **D4. The log names the ground when it sets the goal:**
  `RINGDESCENT[arm]: start ring=0 at 2500 m, the ring 410 m, down to 2000 m (the ground 1700 m)`.

## Consequences

- Over ground higher than the ring, a descent starts later and flies slower. It does not start
  when the aircraft is within `ring_descent_start_above_m` of the ground plus the margin.
- **The 09:17 crash is not explained by this.** ADR 210 leaves its cause open, and whether the
  ground would have set the goal there has not been worked out (Validation). This change removes
  one candidate cause. Turning the descent back on remains a separate decision, with ADR 210's
  validation run again.
- During a resupply run in a round the ADR 206 trial draws, each fix costs one more pass along
  the track: 51 height-map lookups, one every 0.1 s. It runs with the descent off as well.

## Code

- `wingman/terrain_service.py`: `ground_ahead`.
- `wingman/tick_handlers.py`: `_descent_ground`, handed to `set_ring_height(..., ground=)`.
- `wingman/controller.py`: the ring height carries the ground; `_ring_descent_step` passes it on.
- `wingman/golden_follow.py`: `RingDescent.update(..., ground=)`.
- Tests: `tests/test_ring_descent.py` (the floor, the pace, rising ground, the tick's hand-off, a
  pursuit over high ground), `tests/test_terrain_service.py` (`ground_ahead`).

## Validation

Before `ring_descent` is turned back on: a replay of the 2026-12-07 09:17 round's fixes through
`ground_ahead` shows the goal the descent would have taken there. Once it is on, ADR 210's
validation applies, and every `start` line over high ground names the ground.
