# Anomaly 018 — The Terrain Service Reads the Air Under an Overhang as Rock

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-09 | 1.10.0          |

## Summary

Every map's height file holds two layers: the top surface, and, under an overhang, the free gap
between its floor and its underside (Design 020). The airspace record uses both
(`airspace.HeightMap.inside`). The live terrain service (`terrain_service._MapData`) loads only the
top. Under an overhang it therefore reads the aircraft as inside the rock (`inside_ground`), which
warns of nothing. Approaching one below its top, it reads every way out as meeting the ground at
the overhang's edge. [ADR 215](../adr/215-the-terrain-service-sees-the-air-under-an-overhang.md)
makes the collision test use the gap.

Measured unless marked.

## Two crashes on Crucible, 2026-12-09

The operator's `make r2` loop, session from 2026-12-08 21:49:22, rounds 27 and 28 (both in ADR 214's
`escape` arm; [Performance 012](../performance/012-the-known-air-trial-by-round.md) has their full
rows). The height file's layers at the fixes the service logged:

| Time | Fix (x, z) | Top | Floor | Underside | HUD altitude, the BT line before | Reading |
|---|---|---|---|---|---|---|
| 00:52:01.4 | 159, 1637 | −536 | none | none | 575 | every way out 0.2 s |
| 00:52:02.9 | 75, 1275 | 1,238 | −650 | 884 | 566 | `inside_ground` |
| 00:52:04.5 | 17, 994 | 1,476 | −1,481 | 903 | 585 | `inside_ground` |
| 00:52:05.9 | −27, 834 | 1,670 | −1,481 | 727 | 657 | `inside_ground` |
| 00:57:47.8 | −78, −1011 | 1,443 | −1,481 | 915 | 583 | `inside_ground` |
| 00:57:49.3 | −82, −815 | 1,612 | −1,481 | 743 | 560 | `inside_ground` |
| 00:57:50.8 | −86, −699 | 1,755 | −1,481 | 789 | 536 | `inside_ground` |
| 00:57:52.3 | −41, −508 | 1,836 | −1,481 | 981 | 515 | `inside_ground` |

- Round 27: the aircraft flew on for about 3 s at fixes the service called rock, climbing at
  +12 to +94 m/s toward an underside 727 to 903 m up. It died about 00:52:05 (the respawn edge
  less 6 s, ±1 to 2 s). A climb into the underside fits (inferred). The service could not warn of
  it, and at 00:52:01.4 every way out read 0.2 s, because the overhang's top (1,238 m) lay just
  ahead.
- Round 28: the aircraft flew under the overhang, at about 515 to 583 m, for 6 s (00:57:47.8 to 52.3) and came out over
  the water plane at −1,481 m. Nothing warned in that time. It died about 00:57:59 after the
  escape's left turn; what it hit is not known.

## How often, 2026-12-04 to 09

All archived logs of 2026-12-04 to 09 and the live session to 01:02 on 2026-12-09. A fix is
**in a gap** when its cell has an overhang and the smoothed HUD altitude of the latest BT line
(within 2 s) lies from the floor less 30 m to the underside. A death is tagged when a fix from 6 s
before it to 1 s after it was in a gap. A crash is a `DEATH CARD: no kill card`. The death is the
respawn edge less 6 s.

| Map | Fixes | In a gap | `inside_ground` | Of those, in a gap | Crashes | Crashes in a gap | Killed | Killed in a gap |
|---|---|---|---|---|---|---|---|---|
| Countdown | 14,460 | 71 | 178 | 63 | 75 | 4 | 339 | 1 |
| Crimson Canyon | 11,570 | 64 | 236 | 48 | 97 | 2 | 165 | 0 |
| Crimson Canyon Sunrise | 7,007 | 9 | 73 | 8 | 65 | 1 | 84 | 0 |
| Crucible | 23,252 | 487 | 1,929 | 463 | 183 | 33 | 325 | 20 |
| Icebound | 14,334 | 5 | 202 | 5 | 121 | 2 | 247 | 0 |
| Icebound Snow | 5,995 | 13 | 157 | 13 | 48 | 0 | 109 | 0 |
| Stone Forest | 23,610 | 9 | 177 | 7 | 163 | 1 | 392 | 0 |
| Stormbreak | 15,525 | 168 | 504 | 156 | 119 | 6 | 303 | 8 |
| All | 115,753 | 826 | 3,456 | 763 | 871 | 49 | 1,964 | 29 |

- 49 of 871 crashes (5.6%) came with a fix in a gap. On Crucible it was 33 of 183 (18%).
- On Crucible, a fix in a gap was followed by a crash at 33 in 487, against 183 in 23,252 for the
  map as a whole: about 9 times as often. Both counts use the 6 s window, so this is a rough rate
  (inferred).
- Under an overhang, crashes outnumber kills (Crucible 33 to 20); on Crucible as a whole kills
  outnumber crashes (325 to 183).
- 763 of the 3,456 `inside_ground` readings (22%) were in a gap. The other 2,693, 1,466 of them on
  Crucible, are not explained here. Fixes off at a cliff, a stale altitude, and the dropped minus
  of a HUD altitude under 0 m are candidates (assumed).

The script is `overhang_crashes.py` in the session's scratchpad; its method is the paragraph above.
