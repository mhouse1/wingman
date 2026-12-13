# ADR 233 — A Health Restore the Raw Reads Agree On Passes the Spike Ceiling

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-11 | 1.10.0          |

Supersedes [ADR 030](../adr/030-health-ceiling-from-repeated-readings.md)'s spike rule in one case:
a reading over the limit that every recent raw read agrees on. It closes
[Code Review 009](../code-review/009-2026-05.md) R2. The evidence is in
[Anomaly 023](../anomaly/023-the-health-ceiling-refused-restores-and-once-a-respawn.md).

## Decision

- **D1. A restore the raw reads agree on is accepted.** A confirmed health reading more than
  `HEALTH_SPIKE_FACTOR` (1.5) times above the ceiling is accepted when every read in the
  [ADR 063](../adr/063-health-ocr-value-confirmation-filter.md) raw window is also over that limit. The
  raw window holds the last `health.value_confirm_window` reads (3), and it must be full. The
  ceiling then starts again from the accepted reading: the ten-reading window is cleared and
  holds that reading alone.
- **D2. Everything else in ADR 030 stands.** A reading over the limit that the raw window does not
  back is rejected, and the last accepted value is kept. The ceiling still forms over the first ten
  accepted readings, and the respawn, lobby and alive-transition resets are unchanged.
- **D3. The acceptance is logged** at INFO, in place of the rejection warning: `health N read over
  the spike limit 3 times in a row (ceiling=C) — a restore; the ceiling starts again from it (ADR
  233)`.

## Why

ADR 030 promised that restores are accepted, since "a restore from 2 → 224 is `v <= ceiling`".
But it also lets the ceiling fall with its ten-reading window. Once all ten readings are below
two thirds of full health, a restore is over the limit and stays rejected until a reset. In 98
sessions from 2026-12-03 to 2026-12-11 that happened in 26 runs of three reads or more: 549
rejections and 808 s, with the longest run 107 s. Every value in those runs was at most 298, a
jet's full health.

In one case the jet died with the ceiling at 148, and the respawn screen detector missed the
respawn. Only an alive transition could then reset the ceiling, and the ceiling refused the
reading that makes the transition. Wingman read a flying jet as dead for 87 s (2026-12-06 02:21).

## Consequences

- A restore is read on its third raw read, about 3 s after it shows, with one rejection logged
  instead of a run. On the 02:21 sequence the jet reads alive on its third read of 298. Under the
  old rule it still reads dead after thirty (`tests/test_health_ceiling.py`).
- The rule now accepts a misread more than 1.5 times above the ceiling if it repeats on three raw
  reads in a row, stays within 15 of itself (ADR 063) and is under `health.max_plausible` (500).
  None did in the 98 sessions: no rejected value above 400 repeated even three times.
- `_apply_health_ceiling_filter` takes the raw window as an optional last argument. Without it the
  rule is ADR 030's.

## Validation

1. `tests/test_health_ceiling.py` passes in `make test`.
2. In the first ten sessions after the change, no value is rejected three times in a row against
   one ceiling (`Health OCR spike rejected: V (ceiling=C` on three consecutive rejection lines).
3. In the same sessions, no restore is false: no `a restore; the ceiling starts again` line is
   followed within 10 s by an accepted `Health:` line within 15 of the value held before it.
