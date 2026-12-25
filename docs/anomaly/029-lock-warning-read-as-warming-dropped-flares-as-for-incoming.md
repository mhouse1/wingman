# Anomaly 029 — LOCK WARNING Read as WARMING Dropped Flares as for INCOMING

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

## Summary

[ADR 201](../adr/201-lock-warning-rolls-but-drops-no-flares.md) holds the flares on LOCK WARNING
and drops them on INCOMING. Its OCR fallback counted a read as INCOMING whenever the text held
`MING`. OCR often reads LOCK WARNING's N as M, and `WARMING` holds `MING`, so those reads were
classed INCOMING and dropped a burst on a lock.

Since ADR 201 went live on 2026-11-20, 202 of 9,729 LOCK WARNING reads (2.1%) were classed
INCOMING, and 185 bursts went out on them (1.0% of all bursts). INCOMING has no R, so the fix
counts `MING` only when no R comes right before it.

## The detection that showed it (measured, Impulse, 2026-12-23)

Impulse's `make r2` session from 11:30, read while checking the flare trigger's dispatch
([Performance 016](../performance/016-the-flare-dispatch-delay-and-what-the-main-loop-waits-for.md)):

```
11:43:49,203 INCOMING MISSILE DETECTED (source=ocr_fallback template=None score=-1.000 text=LUCKWAARMING)
11:43:49,396 INCOMING MISSILE DETECTED - Deploying flares
11:43:49,418 Controller: deploy_flares - pressing 'space' key for 0.05 seconds
```

VEDA's `make r3` session from 10:57 the same morning:

```
11:17:47,668 INCOMING MISSILE DETECTED (source=ocr_fallback template=INCOMING_s100 score=-0.094 text=LUCKWARMING)
11:17:47,691 INCOMING MISSILE DETECTED - Deploying flares
```

## How widespread (measured)

Every OCR-fallback detection from 2026-11-20 to 2026-12-23: 28,651 in VEDA's 95 logs and
Impulse's 3 sessions. Each burst or hold is counted against the newest detection before it,
within 5 s. That detection is the one the cache held when the flares were decided.

| Read | Detections | Burst | Held as LOCK WARNING | Held by ADR 198 |
|---|---:|---:|---:|---:|
| INCOMING: `MING`, no R before it | 18,922 | 17,448 | 0 | 1,137 |
| LOCK WARNING: no `MING` | 9,527 | 0 | 9,308 | 0 |
| LOCK WARNING read as `WARMING`: R before `MING` | 202 | 185 | 0 | 8 |

- The remaining detections answered nothing. They fell in the post-respawn grace or the
  500 ms debounce.
- The 202 reads take 28 forms: `LUCKWARMING` 92, `LOCKWARMING` 46, `LCKWARMING` 13,
  `LUCKWRMING` 10, `L@CKWARMING` 8, `LUCKWAARMING` 6, `LOCKWAARMING` 5, `LOCKWA4RMING` 2,
  and 20 more read once each, such as `LOEK-WARRMING` and `LUEHW/RMINGG`.
- VEDA: 196 of 9,510 lock warnings (2.1%). Impulse: 6 of 219.
- ADR 201's own live check is met. No burst followed a LOCK WARNING read without `MING`, against
  9,308 holds.

## Fix

- `wingman/analyzer.py`: `INCOMING_TEXT = re.compile(r"(?<!R)MING")`. `is_lock_warning_only` is
  True for an OCR-fallback read with no `MING` that lacks an R right before it.
- Replayed over every logged fallback text, the rule moves exactly the 202 reads with R before
  `MING` from INCOMING to LOCK WARNING. Nothing moves the other way.
- Left as INCOMING on purpose: three lock-like reads with something else before `MING`
  (`LOCKWAARMMING`, `LOCKWAAR?MING`, `L@CKWAI:MING`). A doubled M (`INCOMMING`) is a plausible
  INCOMING misread, and flares held on a real missile cost more than a burst on a lock.
- Tests in `tests/test_lock_warning_no_flares.py`:
  - The `WARMING` reads from these logs are LOCK WARNING only.
  - INCOMING's misreads from the same logs (`INC@MING`, `ICCOMING`, `INCOMINGILAC`,
    `INCOMINGKIN`), and `INCOMMING`, stay INCOMING.

## What the next sessions should show

- No `Deploying flares` line after a detection whose text has an R before `MING`, and
  `flares held: LOCK WARNING, not INCOMING (ADR 201)` in its place.
- About 2% more holds as LOCK WARNING, and about 1% fewer bursts.

## First live case (measured, VEDA, 2026-12-23)

VEDA's `make r3` session from 12:23, the first with the fix:

```
13:01:48,309 INCOMING MISSILE DETECTED - flares held: LOCK WARNING, not INCOMING (ADR 201)
13:01:48,312 FLARE ROLL — holding the barrel roll until 2.0s after the flares
13:01:51,247 INCOMING MISSILE DETECTED (source=ocr_fallback template=INCOMING_s100 score=-0.088 text=LOCKWARMING)
13:01:51,253 INCOMING MISSILE DETECTED - flares held: LOCK WARNING, not INCOMING (ADR 201)
13:01:52,877 INCOMING MISSILE DETECTED (source=ocr_fallback template=INCOMING_s100 score=0.224 text=INCOMING)
13:01:52,892 INCOMING MISSILE DETECTED - Deploying flares
13:02:00,277 Controller: flare roll released (flares done, 12.0s)
```

- The `LOCKWARMING` read held its flares. The real INCOMING read 1.6 s later dropped them.
- The read joined the roll a clean LOCK WARNING had started at 13:01:48, so ADR 201 D2 still
  holds. A join logs no line of its own.

## Sessions

| Host | Session | Code | `WARMING` reads | Bursts on them | Held as LOCK WARNING |
|---|---|---|---:|---:|---:|
| VEDA | `make r3` from 10:57, 8 rounds | before the fix | 2 | 2 | 0 |
| Impulse | `make r2` from 10:24, 9 rounds | before the fix | 3 | 1 | 0 |
| Impulse | `make r2` from 11:30, 8 rounds | before the fix | 1 | 1 | 0 |
| VEDA | `make r3` from 11:56, 3 rounds, ended by `z` to switch to the fix | before the fix | 0 | 0 | 0 |
| Impulse | `make r2` from 12:23, 8 rounds | the fix, tree 7e290fac72cf | 2 | 0 | 1 |
| VEDA | `make r3` from 12:23, 8 rounds | the fix, tree 7e290fac72cf | 1 | 0 | 1 |
| Impulse | `make r2` from 13:23, 8 rounds | the fix, one torch thread a reader (ADR 253 V3) | 1 | 0 | 0 |
| VEDA | `make r3` from 13:23, 8 rounds | the fix | 3 | 0 | 3 |
| Impulse | `make r2` from 14:21, ended by the operator's `z` at 14:43, then powered down | the fix, two torch threads again | not read yet: the log is on Impulse | | |
| VEDA | `make r3` from 14:18, 3 rounds, ended by the operator's `z` at 14:44 | the fix | 2 | 0 | 2 |
| VEDA | the operator's `make r1` from 14:44 | the fix | running: 1 after 4 rounds | 0 | 1 |

- In the first sessions with the fix, both `WARMING` reads that reached a decision were held,
  and none dropped a burst. Impulse's other read (13:04:50) fell in the post-respawn grace,
  which holds every alert.
- Every alert edge in both sessions reached the roll, the held ones included: 154 on VEDA and
  94 on Impulse, none missed.
- Over the five finished sessions with the fix that have been read: 9 `WARMING` reads, no burst
  on any. Seven were held as LOCK WARNING, and two fell in the grace (Impulse, 13:04:50 and
  13:29:08). VEDA's two reads from 14:18 came as `LUCKWARMING`, and the fix held them too.
