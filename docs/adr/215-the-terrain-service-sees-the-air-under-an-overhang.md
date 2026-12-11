# ADR 215 — The Terrain Service Sees the Air Under an Overhang

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-09 | 1.10.0          |

## Decision

- **D1. The collision test uses the overhang layer.** A point is in the ground when it lies under
  the top surface and outside an overhang's free gap, between the gap's floor and its underside.
  Design 020 specified this ("a path under an arch is not called blocked and one into it is").
  Every map's height file already holds the gap, and the airspace record already uses it, but the
  live service loaded only the top. The test applies wherever the service projects a path: the
  straight-path warnings (`ttc_y`, `ttc_m`), the way-out candidates, ADR 214's escape paths, the
  steering guard (ADR 176) and ADR 204's level-path check.
- **D2. The clearance margin applies on both sides of a gap.** `ttc_m` and the level-path check
  count a path within the margin of the floor or of the underside as meeting the ground.
- **D3. `inside_ground` agrees with the airspace record.** It means 30 m or more under the top and
  not in a gap. A reading in a gap logs `under_overhang`.
- **D4. Not a trial, but it can be turned off.** The old reading was wrong: the aircraft flew on
  for seconds at fixes the service called rock. The change applies in every round and to both
  arms of ADR 214. ADR 214's climb-start fix had the 2026-12-09 01:14 boundary to itself, so this
  change first flies in the session after that one. `terrain_service.overhangs: false` restores
  the top-only test.

## Consequences

- Under an overhang the map warns of the floor and the underside, where it warned of nothing.
  A climb toward the underside reads as an impact, so the way out there is to hold course or turn
  out. No candidate pushes the nose down, so the map cannot level a climb already under way. That
  is left for a later change.
- Within the margin of the underside, every candidate reads blocked at once. The map arm's act is
  then still the climb on the warning (`way_out_act`'s default), and ADR 214 falls back to it. It
  was seen twice in the first session with the change, on Countdown, and ADR 086's dive recovery
  was forcing a climb both times as well
  ([Performance 012](../performance/012-the-known-air-trial-by-round.md)). Validation 3 watches
  it.
- An aircraft approaching an overhang below its top no longer reads every way out as blocked at
  the edge. Round 27 on 2026-12-09 read all six at 0.2 s.
- The HUD altitude's dropped minus is untouched: under 0 m wingman logs |y|.
- Each loaded map holds two more 1,600 by 1,600 float32 arrays, about 20 MB.

## Evidence

Measured; details and method in
[Anomaly 018](../anomaly/018-the-terrain-service-reads-the-air-under-an-overhang-as-rock.md).

- In the logs of 2026-12-04 to 09, 49 of 871 crashes (5.6%) came within 6 s of a fix in an
  overhang's gap. On Crucible it was 33 of 183 (18%), and Stormbreak had 6 of 119.
- On Crucible a fix in a gap was followed by a crash at 33 in 487, against 183 in 23,252 for the
  map as a whole, about 9 times as often (a rough rate).
- On 2026-12-09, round 27 climbed toward an underside 727 to 903 m up while the service read
  `inside_ground`, and died about 00:52:05. Round 28 flew 6 s under an overhang with no warning.

## Code

- `terrain_service.py`: `_MapData` loads `floor` and `ceil`; `blocked` and `inside` replace the
  top-only comparisons in `time_to_impact`, `fly_candidate`, `fly_path`, `level_clear` and
  `observe`; `TerrainReading.under_overhang`. `config_schema.py` and `config.yaml`:
  `terrain_service.overhangs` (default true).
- `tests/test_terrain_service.py`: a path under an overhang, one into its underside, the margin
  under the underside, and the reading in a gap.

## Validation

1. **The reading changes where it should.** `TERRAIN:` lines carry `under_overhang` on Crucible
   and Stormbreak. The share of Crucible readings that are `inside_ground` falls from 8.3% (1,929
   of 23,252, 2026-12-04 to 09) toward the 6.3% that lay outside any gap.
2. **No cost.** The `ms=` of `TERRAIN:` lines stays within its spread before the change.

   **Read on 2026-12-09 over six sessions** ([Anomaly 018](../anomaly/018-the-terrain-service-reads-the-air-under-an-overhang-as-rock.md)):
   the median is unchanged at 17 ms, and the lines that test every way out moved from 24 to 27 ms at
   p90. The session p90 rose from 28 to 49 ms, in the plain lines. That rise follows full `make test`
   runs on the same machine (p90 up to 161 ms in their windows, 19 to 34 ms in most windows without one),
   so it is load, not the reading (inferred). Met for the reading.
3. **Fewer crashes under overhangs.** Crashes within 6 s of a fix in a gap, per Crucible and
   Stormbreak round, against 2026-12-04 to 09. It is a small count (49 in six days), so it is read
   over a week. A rise in crashes after `under_overhang` readings sets `overhangs` to false.

   **So far, 2026-12-09 03:27 to 18:13** ([Anomaly 018](../anomaly/018-the-terrain-service-reads-the-air-under-an-overhang-as-rock.md)):
   3 crashes in a gap in 32 Crucible and Stormbreak rounds (0.094 a round), against 40 in 304 before
   (0.132). There is no rise, so `overhangs` stays on. Two of the seven crashes near an overhang reading
   climbed into the underside with every way out blocked, the case the Consequences leave for later.
   Neither climb was the map's own clear way out: one was the behaviour tree's climb in a `control` round,
   the other ADR 214's fallback climb under the dive recovery.

   **With the operator's `make r3` session, 18:27 to 21:47:** that session had 1 crash in a gap in 12
   Crucible and Stormbreak rounds. The total is 4 in 44 rounds (0.091 a round), against 0.132 before,
   so `overhangs` stays on. Of the session's three crashes near an `under_overhang` reading, one more
   climbed into the underside (21:40:08, Crucible), one was boxed in under the overhang (19:43:10,
   Countdown), and one was a chase-held dive that passed under it at the end (19:04:59, Crucible).

   **With the same loop's next session, 21:47 to 00:43:** 2 crashes in a gap in 10 Crucible and
   Stormbreak rounds (0.200 a round). The total is 6 in 54 rounds (0.111 a round), against 0.132
   before, so `overhangs` stays on. Both were on Crucible and began as chase-held descents under the
   overhang ([Anomaly 018](../anomaly/018-the-terrain-service-reads-the-air-under-an-overhang-as-rock.md)),
   the class [ADR 222](222-in-half-the-rounds-the-chase-hold-bypass-measures-the-pull-out-from-the-rock.md)
   tests.
