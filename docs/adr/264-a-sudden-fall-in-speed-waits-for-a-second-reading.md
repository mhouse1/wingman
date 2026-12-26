# ADR 264 — A Sudden Fall in Speed Waits for a Second Reading, and Each Round Records Its Slow Spells

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Accepted | 2026-12-25 | 1.10.0          |

Recommendations 1 and 2 of
[Performance 020](../performance/020-how-often-wingman-flies-too-slowly-to-fight.md), accepted by the
operator on 2026-12-25. It changes how
[ADR 141](141-phase1-altitude-floor-stall-prevention-and-emergency-yields.md) D4 counts. The operator's
directive there stands: under 300 KPH the airbrake is released and the afterburner is held.

## Decision

- **D1. A fall in speed faster than 300 KPH a second waits for a second reading.** A lost digit looks like
  such a fall (763, then 163), and the airbrake takes off 100 to 300 KPH a second
  ([Design 001](../hldd/001-terrain-avoidance-hldd.md)). The second reading is judged by the rule the filter
  already had ([ADR 097](097-altitude-gate-units-and-anchor-poisoning.md) D3): two readings in a row that are
  turned away and lie within 150 KPH of each other are believed. The limit is
  `telemetry.max_speed_fall_kph_s`; 0 turns it off. It applies to the real time between two readings, so a
  machine that reads less often is allowed a larger fall. The older limit, 675 KPH between two readings in
  either direction, still applies.
- **D2. The stall guard counts separate HUD readings, not its own ticks.** Two different readings under
  300 KPH engage it. The first one back at 300 releases it, as before. The count starts again after 6 s
  with no readable speed.
- **D3. Each round's entry in the run file has `slow_spells`: a `count` and the `seconds`.** A spell is two
  or more separate readings in a row under 300 KPH while wingman flies. It runs from the first of them to
  the first reading back at 300, or to its last low reading when a death, a takeover or the round's end cuts
  it short. It is counted with the guard switched off too, so a later trial can be judged on it.

## Consequences

The new code was run over every speed reading in 94 VEDA and 36 Impulse logs, 2026-12-17 to 12-25, beside
the old code:

| | VEDA before | VEDA after | Impulse before | Impulse after |
|---|---:|---:|---:|---:|
| Alarms on a misread speed | 979 | 78 | 54 | 5 |
| Alarms on a real speed | 1,959 | 1,723 | 421 | 351 |
| Alarms that cannot be judged | 191 | 19 | 22 | 6 |
| Wrong speed in use, seconds an hour of battle | 56.0 | 24.7 | 21.5 | 20.8 |
| Real spells over before the guard acted | 10 of 1,738 | 21 of 1,738 | 15 of 368 | 29 of 368 |
| Median time from the first low reading to the guard | 2.1 s | 2.1 s | 3.2 s | 3.3 s |

- Fewer alarms on real speeds is intended: the ones that went were dips of a single reading.
- A real near-stall that begins with a sudden fall is seen one reading later. That is 18 of VEDA's 1,738
  real spells.
- Both halves are needed. With D1 alone 389 false alarms are left on VEDA, and with D2 alone the wrong
  speed is in use as long as before.
- **What is left.** Most of the 78 are two misreads in a row that agree ("8", then "50") or a misread first
  reading after a respawn. Four more rules were tried on the same readings. The best left 49 alarms, too
  small a gain for another rule.
- D1 changes little on Impulse. Its readings are about 3 s apart, and from 2.25 s on the older limit is the
  stricter one. The fewer false alarms there come from D2.
- The guard is now a class of its own, `wingman/stall_guard.py`, given its keys and its speed reading
  ([ADR 251](251-the-ratchet-counts-code-and-branches-and-only-the-controller-touches-its-private-state.md)).
- How wingman climbs has not changed. That waits for the verdict on the control point trial
  ([ADR 263](263-in-half-the-rounds-wingman-flies-low-through-a-control-point-until-it-is-captured.md)).

## Why

2026-12-25, a dive at a control point. The speed was about 900 KPH, and one digit was lost:

```
05:58:54,107 HUDDIGITS: ocr spd=763 alt=1899
05:58:55,552 HUDDIGITS: ocr spd=163 alt=1770
05:58:57,135 telemetry plausibility filter rejected reading (speed_raw=1006 altitude_raw=1594)
05:58:57,160 STALL PREVENTION — speed 163 KPH below 300 KPH — airbrake released, afterburner held
05:58:58,942 telemetry plausibility filter rejected reading (speed_raw=1298 altitude_raw=1374)
05:59:06,179 stall prevention — speed recovered to 1420 KPH — afterburner released
```

The filter let the fall of 600 KPH through and then turned away the true readings after it, so every part
of wingman that uses the speed had a wrong one, or none, for 10.6 s. The guard engaged on one reading, which
it saw on two of its ticks. With D1 the speed stays at 763 for one reading and is then 1,006 and 1,298.

The old filter let 1,204 falls faster than 300 KPH a second through on VEDA: 927 were misreads, 196 were true
and 81 cannot be judged. Real ones are rare. Of 157,797 pairs of readings that both HUD readers agreed on,
136 fell that fast.

## Validation

1. `tests/test_speed_fall_adr264.py`: the live sequence above, a real near-stall from 907 to 192 KPH, the
   airbrake, and a machine that reads less often.
2. `tests/test_stall_prevention.py`: the guard by separate readings, the same two sequences through the real
   filter, each way a spell can end, and the wiring in `Controller`. `tests/test_mission_stats.py`: the
   record reaches the run file.
3. The table above, by the scripts in `test_screenshots/demonstrations/tools/slow_flight/` on VEDA
   (untracked).
4. Live, met: the first session wingman flew with it, VEDA 2026-12-25 08:31, 21 rounds. Every round has
   `slow_spells`. There were 23 alarms, 3 of them false, and none followed a single reading. On the same
   readings the old code raises 47, 22 of them false. Section 5 of
   [Performance 020](../performance/020-how-often-wingman-flies-too-slowly-to-fight.md) has the details.
