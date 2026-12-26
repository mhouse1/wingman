# Performance 020 — How Often Wingman Flies Too Slowly to Fight

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-25 | 1.10.0          |

The operator suspected that stalls cost score: the aircraft is open to attack, takes time to recover, and
has its nose up, so it cannot fire. This measures it on 93 VEDA sessions, 2026-12-17 to 12-25.

A *slow spell* here is a flight under 300 KPH, the speed at which wingman's own guard steps in
([ADR 141](../adr/141-phase1-altitude-floor-stall-prevention-and-emergency-yields.md)). The speed at which
the game's aircraft really stall is not known.

## 1. What was found

| | Wingman (67.2 h) | Operator (3.3 h) |
|---|---:|---:|
| Battle time under 300 KPH | 4.4% | 0.1% |
| Battle time at 300 to 500 KPH | 12.8% | 1.7% |
| Missiles a minute under 300 KPH | 0.09 | 0 |
| Missiles a minute at 300 to 500 KPH | 0.83 | 2.43 |
| Missiles a minute above 500 KPH | 3.98 | 4.21 |

- **It happens often.** 1.5 spells a round, and 72% of 1,322 rounds had at least one. Getting back to 500 KPH takes
  a median 10 s, and 23 s in the slowest tenth.
- **The nose is usually up.** In the 5 s before, the flight path climbs at a median 43 degrees. It is over
  30 degrees in 61% of spells.
- **Wingman hardly fires.** In the 10 s after a spell starts it launches 0.11 missiles, against 0.55 at
  other moments.
- **It is not shot down more often.** It died within 15 s of 7.1% of spells, against 10.2% of other
  moments (difference -3.1 points, -4.7 to -1.6). At 30 and 45 s no difference is shown. Only deaths
  the log records with weapons aboard are counted, about half of all deaths.
- **The cost in score is small, if there is one.** Within a session, each extra spell goes with 12 points less in
  the round (-25 to +1). At 1.5 spells a round that is about 18 points, against a gap to the operator of
  650 to 760 ([Performance 019](019-where-the-operator-outscores-wingman.md)).
- **What could be won.** If wingman fired at its fast rate during all the time under 300 KPH, it would
  launch 5% more missiles. With the time under 500 KPH as well, 17% more. Both are upper limits: some
  of those climbs have no target to fire at.

These are comparisons, not a trial. They do not show that preventing a spell would gain the points.

## 2. One in three alarms is false

The guard fired 3,024 times while wingman flew. Of the 2,800 with a speed reading nearby, 1,036 (37%) were a
misread speed. Each one releases the airbrake and burns fuel on the afterburner. One case, 2026-12-25:

```
05:58:54,107 ocr spd=763 alt=1899
05:58:55,552 ocr spd=163 alt=1770
05:58:57,135 telemetry plausibility filter rejected reading (speed_raw=1006 altitude_raw=1594)
05:58:57,160 STALL PREVENTION — speed 163 KPH below 300 KPH
05:58:58,942 telemetry plausibility filter rejected reading (speed_raw=1298 altitude_raw=1374)
```

- One reading lost a digit, and the filter let the drop through. It then rejected the two correct readings
  that followed, as too large a jump.
- The guard asks for two readings in a row, but it counts its own ticks, so it counted the same reading twice.
- The wrong speed reaches everything that uses it. In this case a control point run
  ([ADR 263](../adr/263-in-half-the-rounds-wingman-flies-low-through-a-control-point-until-it-is-captured.md))
  took itself to be far from the point as it captured it. It logged "taken by a teammate" and skipped
  its pull-up. The other two runs of that round (05:57:36 and 06:00:41) logged the same, but rightly: the
  point had already turned the team's color.

## 3. Recommendation

The operator accepted these on 2026-12-25. Items 1 and 2 are built
([ADR 264](../adr/264-a-sudden-fall-in-speed-waits-for-a-second-reading.md)). Item 3 waits.

1. **Fix the misread first.** A sudden drop in speed should need a second, separate reading, and the guard
   should count readings, not ticks.
2. **Then count real slow spells per round**, with the seconds spent in them, in the run file, so any
   later change can be judged.
3. **Leave a change to the climb itself until after the control point trial.** The likely one is easing
   the nose down before the speed is gone. It is worth less than the control points or the kills.

## 4. The count a later change is judged against

Each round's entry in the run file now has `slow_spells`, a count and the seconds. Run over the logged
readings of 2026-12-17 to 12-25, it would have held:

| | VEDA | Impulse |
|---|---:|---:|
| Rounds | 1,408 | 293 |
| Slow spells a round | 1.29 | 1.25 |
| Rounds with at least one | 64% | 68% |
| Seconds in slow spells a round | 7.5 | 8.4 |

- This is lower than section 1's 1.5 a round and 72%, because a spell now needs two readings in a row.
- Against the readings that can be trusted, the count is the same in 92% of VEDA's rounds and 89% of
  Impulse's. Impulse's seconds come out about 10% low, because its readings are further apart.
- Compare rounds within one machine and within sessions, never a session before with a session after.

## 5. The first session with the change

VEDA, 2026-12-25 08:31 to 10:56: 21 rounds, of which wingman flew 1.48 h. The old code is replayed on the
same readings:

| | Old code | New code |
|---|---:|---:|
| Alarms on a misread speed | 22 | 3 |
| Alarms on a real speed | 23 | 20 |
| Alarms that cannot be judged | 2 | 0 |
| Wrong speed in use, seconds an hour of battle | 81.0 | 35.3 |
| Real spells missed, of 20 | 0 | 0 |

- **The record.** The 21 rounds hold 23 spells and 136 s, which is 1.1 spells and 6.5 s a round. In 18 of them
  the count and the seconds equal the ones from the readings that can be trusted. The other three each hold
  one false alarm.
- **The three false alarms** are the cases ADR 264 leaves. Two are misreads in a row that agree: 58 and 58 at
  08:42:47, 9 and 9 at 10:04:38. The third is a misread first reading after a respawn at 09:42:11, 98 for 898.
- The session before it, 07:01, was flown by hand, and its five rounds rightly hold zero.
- Impulse has not flown the change yet.

## 6. How it was measured

Speeds are the ones both HUD readers agreed on, less any that no neighbouring reading supports. The
operator's rounds are left out of the figures per round. Intervals are 95% and resample whole sessions.

Sections 4 and 5 and ADR 264's table feed every logged reading to the filter at the time it was read, and tick the
guard when wingman ticked. Replayed this way, the old filter makes the choice it made live for 99.97% of
VEDA's readings and 99.2% of Impulse's. Each alarm is judged by the reading behind it, so the replay's 979 false
alarms differ a little from section 2's 1,036.

The scripts are in `test_screenshots/demonstrations/tools/slow_flight/` on VEDA, untracked.
