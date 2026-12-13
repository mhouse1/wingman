# Anomaly 023 — The Health Ceiling Refused Restores, and Once a Respawn

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-11 | 1.10.0          |

## Summary

[ADR 030](../adr/030-health-ceiling-from-repeated-readings.md)'s spike filter takes the highest of
the last ten accepted health readings as a ceiling. It rejects any reading more than 1.5 times
above that ceiling. The ceiling falls as health drains, and nothing raises it again until a reset:
the respawn screen, the lobby, or an alive transition. A restore to full health then lands above
the limit, and every read of it is rejected.
[Code Review 009](../code-review/009-2026-05.md) R2 predicted this in May. It asked for a look
after two or three sessions, with runs of more than 20 reads as the bar.

The 98 sessions logged from 2026-12-03 11:47 to 2026-12-11 06:23 show:

| Measure | Count |
|---|---|
| Health readings rejected as spikes | 591 |
| Runs: the same value against the same ceiling, rejected read after read | 60 |
| Runs of 3 reads or more | 26: 549 rejections, 808 s |
| Runs of more than 20 reads (R2's bar) | 9 |
| Highest value in a run of 3 or more | 298 |
| Runs of 3 or more that began within 30 s of a confirmed re-arm | 4: 234 rejections |
| Runs of 3 or more after a reading of 0 | 1: 56 rejections, 87 s |

Every value rejected three or more times in a row was at most 298, a full-health value for the
jets flown. No rejected value above 400 repeated even three times. The long runs were restores,
not misreads.

A run ends at the next logged change of the accepted value, a ceiling reset, a `RESPAWN DETECTED`
line, or a different rejected value or ceiling. The accepted value is logged only when it changes,
so these are the runs the log can show.

## The longest runs

| First rejection | Rejected (ceiling) | Reads | Seconds | Accepted value before | Ended by |
|---|---|---|---|---|---|
| 2026-12-06 02:16:29 | 298 (168) | 72 | 107 | 168 | 298 accepted |
| 2026-12-06 04:47:36 | 160 (33) | 71 | 105 | 33 | 160 accepted |
| 2026-12-04 08:34:21 | 180 (30) | 61 | 93 | 30 | a reset |
| 2026-12-06 02:21:56 | 298 (148) | 56 | 87 | **0** | a reset |
| 2026-12-05 06:07:01 | 222 (102) | 31 | 52 | 54 | 222 accepted |
| 2026-12-08 18:32:01 | 218 (105) | 30 | 46 | 105 | 218 accepted |
| 2026-12-04 20:35:44 | 183 (33) | 28 | 41 | 30 | a reset |
| 2026-12-04 07:11:59 | 250 (8) | 27 | 39 | 8 | another value |

The first, second, third and sixth began within 30 s of a confirmed re-arm.

## The respawn the ceiling refused

At 02:21:47 on 2026-12-06 the jet died with the ceiling at 148. The operator was flying it
(GAME_BATTLE_MANUAL). The respawn screen detector did not see the respawn. The jet came back at
298, over the limit of 222, so every read was rejected and the accepted value stayed at 0. Wingman
read the jet as dead.

When the respawn screen is missed, only an alive transition resets the ceiling, and the ceiling
refused the very reading that makes that transition. The jet flew for 87 s, between 563 m and
2,659 m by the behaviour tree's altitude reads, until the next respawn screen reset the filter.

```
2026-12-06 02:21:43,302 [INFO] Health: 12 | alive=True
2026-12-06 02:21:47,938 [INFO] Health: 0 | alive=False
2026-12-06 02:21:56,921 [WARNING] Analyzer: Health OCR spike rejected: 298 (ceiling=148, factor=1.5)
2026-12-06 02:21:57,012 [DEBUG] BT[active]: selected=Idle missiles=4 rings=0/0/3 absent=0s respawn=False alt=1277.0 ...
2026-12-06 02:22:59,984 [DEBUG] BT[active]: selected=Idle missiles=1 rings=0/1/0 absent=0s respawn=False alt=2659.0 ...
                         ... 56 rejections in all, one each read ...
2026-12-06 02:23:23,947 [WARNING] Analyzer: Health OCR spike rejected: 298 (ceiling=148, factor=1.5)
2026-12-06 02:23:24,080 [INFO] ⚠ RESPAWN DETECTED - Cancelling active missions
2026-12-06 02:23:27,398 [INFO] Health: 298 | alive=True
2026-12-06 02:23:27,398 [INFO] Analyzer: health alive transition False→True — resetting health ceiling
```

No mission was lost here, because the state was manual (`HEALTH ALIVE consumed — state
GAME_BATTLE_MANUAL does not auto-restart`). In GAME_BATTLE the mission restarts on the alive
transition, so the same refusal would have held up the restart.

## What changed

[ADR 233](../adr/233-a-health-restore-the-raw-reads-agree-on-passes-the-spike-ceiling.md): a reading
over the limit is accepted when every read in the ADR 063 raw window (the last three) is over the
limit too. The ceiling then starts again from that reading. On the 02:21 sequence, replayed in
`tests/test_health_ceiling.py`, the jet reads alive on its third read of 298. Under the old rule
it still reads dead after thirty.
