# Anomaly 030 — Impulse Lost Round Scores Once Each OCR Reader Had Two Threads

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

## Summary

From its 07:43 session on 2026-12-23, the first with
[ADR 253](../adr/253-each-ocr-reader-runs-on-two-threads-not-on-the-whole-machine.md)'s two torch
threads a reader, Impulse lost the score of 6 of 58 rounds. In its 263 rounds from 2026-12-17 up to
then it lost none, and VEDA lost none of its 75 rounds on 2026-12-23.

Each lost round went the same way. The end-of-round reader's first OCR job outran `run_ocr`'s
10 s timeout, and the click-through then waited out ADR 208's 15 s (`PANEL_WAIT_S`) and clicked on
past the PERFORMANCE panel. The read slowed because a reader's job now runs on two threads; before,
it ran on the whole machine.

Found while building [ADR 255](../adr/255-each-hosts-moving-average-score-is-adjusted-for-the-jet-it-flew.md)'s
panel, which leaves unread rounds out. Three of the four lost rounds checked had a frame that read
0 kills and a score of 0, so while this lasts the panel flatters Impulse.

## One lost round (measured, Impulse, 2026-12-23)

```
12:59:09,041 [INFO] 🎮 Game state: GAME_BATTLE → GAME_END_B
12:59:18,650 [DEBUG] Analyzer: run_ocr(read_panel) failed
12:59:23,570 [WARNING] ROUND PERFORMANCE: the reader still had no frames after 15s; clicking on (ADR 208)
12:59:24,302 [INFO] 📋 Clicking click_to_continue at (939, 1094) [game offset 0,0] x1
12:59:41,924 [INFO] ROUND PERFORMANCE: not read — no two of 4 frames read alike: no OCR; kda '0/4/0' score '0'; …
```

The first job went in at about 12:59:08.6 and timed out at 12:59:18.65. By the time a second frame
read, the clicks had moved the game to its later pages.

## How widespread (measured)

Impulse's logs, each line a session; the seconds are from each round's end to its
`ROUND PERFORMANCE` line.

| Sessions | Threads a reader | Rounds | Unread | No frames after 15 s | `read_panel` timeouts | Median | Longest |
|---|---|---:|---:|---:|---:|---|---|
| 17, from 2026-12-17 to 2026-12-23 06:21 | whole machine | 263 | 0 | 0 | 0 | 9.3 to 13.4 s | 17.7 s |
| 07:43 | two | 25 | 2 | 3 | 4 | 15.3 s | 33.7 s |
| 10:24 | two | 9 | 0 | 0 | 0 | 16.2 s | 23.1 s |
| 11:30 | two | 8 | 0 | 0 | 0 | 17.0 s | 21.2 s |
| 12:23 | two | 8 | 2 | 2 | 4 | 17.3 s | 32.9 s |
| 13:23 | one (ADR 253 V3) | 8 | 2 | 2 | 7 | 15.7 s | 52.3 s |

- The medians and longest times of the first row cover its 13 sessions from 2026-12-20.
- VEDA reads a round's score a median 2.3 to 4.6 s after the round ends, before and after ADR 253,
  and never took more than 7.5 s from 2026-12-21 to 2026-12-23. It is far from the 15 s limit.
- Impulse's margin was thin before: its median was within 2 to 6 s of the limit. The two-thread
  reader took 3 to 5 s more, and its slowest rounds crossed it.

## Fix

[ADR 253](../adr/253-each-ocr-reader-runs-on-two-threads-not-on-the-whole-machine.md) D5: the
end-of-round PERFORMANCE read runs on torch's own thread count (`ocr_pool.whole_machine`), as
every reader did before ADR 253.

- `configure()` reads torch's own count before any pool thread limits its own.
- `read_panel` sets that count for its OCR, then sets the pool's count again.
- No battle pass runs on the end screen, so no other job waits for those threads.

`tests/test_ocr_pool.py` checks four things:

- the count is lent and given back, after an error too;
- nothing changes where the count cannot be widened;
- the panel's OCR runs inside the block;
- a real pool thread's torch runs on the lent count, then on the configured one.

Gate, VEDA, 14:48: `make lint` clean; `make test` 6,238 passed, 1 failed, 2 skipped. The
failure was not in the fix: a HUD test (`tests/test_target_projection.py`) compared two renders
whose status strips stamped different seconds. Its clock is now held for both renders, and
the file passes.

## Validation (open)

The operator ended Impulse's 14:21 session with `z` at 14:43 on 2026-12-23 and powered it
down, so V1 and V2 wait for its return. The last push it received is VEDA's from 14:18, before the fix; the 14:44 push failed.
So the fix has to be deployed first.

- **V1.** Impulse's first sessions with the fix log no `the reader still had no frames after 15s`
  line and no `read_panel` timeout.
- **V2.** Over them, the median from a round's end to its score falls back toward the 9 to 13 s
  of before ADR 253.
- **V3.** VEDA's median stays at 2 to 5 s. Met on a small sample: the operator's `make r1`
  session from 16:25 on 2026-12-23, the first full VEDA session with the fix, read all 6 of
  its scores, a median 3.0 s after the round ended (1.6 to 9.2 s). The 9.2 s round, at 16:43,
  probably overlapped a test run started at wingman's own priority (inferred from the
  timing).
