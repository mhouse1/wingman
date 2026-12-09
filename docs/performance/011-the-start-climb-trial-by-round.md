# Performance 011 — The Start-Climb Trial by Round

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-08 | 1.10.0          |

## Summary

The sessions of [ADR 204](../adr/204-skip-the-start-climb-when-the-level-path-is-clear.md)'s start-climb
trial since its share began to follow its own outcomes
([ADR 211](../adr/211-the-start-climb-trial-moves-its-own-share.md)). In `skip` rounds the start climb is
skipped when the level path is clear; in `climb` rounds it is flown. The outcome is crashes per round (a
death card with no kill card) in rounds that reached the end-of-round screen, from each session's stats
file. ADR 211's stop rule (D6) is a person's call.

## Sessions

| Session | Code | Share drawn with | skip rounds | climb rounds | Crashes a round, skip vs climb | Share written after |
|---|---|---|---|---|---|---|
| 2026-12-08 02:02, the operator's `make r` loop (acct1) | Design 022 Phase 4 (`round_trial.py`), before ADR 211 | 0.50 (fixed) | 17 | 13 | 1.82 vs 1.15 (31 and 15 crashes) | 0.60 (05:28:59, P 0.917; first file, one step) |
| 05:29, the same loop's next session | plus ADR 211, stepping once per session. Gate: lint clean, 5,262 passed, 1 skipped | 0.60 (read at startup, INFO) | 3 | 1 | 1.00 vs 1.00 (3 and 1). The operator stopped it after 4 rounds (`z` in `GAME_STARTING`, 05:53:31) | 0.70 (05:53:40, P 0.912): a whole step on 4 rounds, the flaw in Revision |
| 05:53:49, the operator's `make r3` loop (acct3) | the same; its boundary is the first to run the per-rounds step (ADR 211, Revision). Gate: lint clean, 5,262 passed, 1 skipped | 0.70 (read at startup, INFO). Drew 20 skip, 10 climb (0.67, binomial p 0.69) | 20 | 9 | 0.95 vs 1.33 (19 and 12) | 0.7967 (09:13:24, P 0.919): 29 new rounds, 29/30 of a step |
| 09:13:30, the same loop's next session | the same | 0.80 (read at startup, INFO, 6 s after the file was written). Drew 20 skip, 10 climb (0.67, binomial p 0.11) | 20 | 10 | 1.00 vs 0.90 (20 and 9) | 0.8967 (12:23:44, P 0.915): 30 new rounds, one whole step |
| 12:23:49, the same loop's next session | the same | 0.90 (read at startup, INFO, 5 s after the file was written). Drew 28 skip, 2 climb (0.93, binomial p 0.76) | 28 | 2 | 0.86 vs 0.50 (24 and 1) | 0.9235 (15:56:35, P 0.923): 30 new rounds; the step stopped at the chance |
| 15:56:40, the same loop's next session | the same | 0.92 (read at startup, INFO, 5 s after the file was written). Drew 9 skip, 1 climb by round 10 | 9 | 1 | 0.67 vs 0.00 (6 and 0). The operator stopped it after 10 rounds (`z` in `GAME_LOBBY`, 17:07:59), after a matchmaking stall | 0.922 (17:08, P 0.922): 10 new rounds allowed a third of a step; the share moved to the chance |

- Crashes and rounds come from each session's stats file (`docs/performance/current/run_*_stats.json`).
  The share written after a session comes from `test_screenshots/trials/start_climb.json`, and the share
  drawn with comes from the session's `START CLIMB TRIAL: share` startup line.
- The file is written by the detached rebuild after each session, and the next wingman reads it at
  startup: 6 s apart at 09:13 and 9 s at 05:53. The script takes 0.34 s, so the lag ADR 211 allows for
  (a session drawing at the previous share) has not happened.
- The 05:29 session's step was a whole step on 4 rounds (ADR 211, Revision). From the `make r3`
  session's boundary on, a session moves the share 0.10 for each 30 rounds it flew.

## Re-arms and takeovers by arm (ADR 211 Validation 4)

From the logs on hand: 87 sessions (`logs/wingman_*.log`, 2026-11-29 to 2026-12-08 05:53), 1,463 rounds
that reached `GAME_END_B`. A round runs from its `START CLIMB TRIAL: round N` line to the end-of-round
screen. It counts `RESUPPLY: confirmed` lines (wingman's and `by hand`) and entries into
`GAME_BATTLE_MANUAL`. The script is scratchpad `start_climb_rearms.py`, not kept.

| | rounds | Re-arms (wingman's) | a round | Re-arms by hand | Rounds with an operator takeover |
|---|---|---|---|---|---|
| `skip` | 726 | 264 | 0.364 | 41 | 84 (11.6%) |
| `climb` | 737 | 256 | 0.347 | 34 | 89 (12.1%) |

- Skip minus climb: +0.016 re-arms a round, p 0.69 (two-sided, 5,000 permutations of the arms among each
  session's rounds). Skipping the climb does not cost re-arms.
- Takeovers are balanced between the arms. A round the operator flew by hand still counts (D1 selects no
  rounds), so takeovers dilute the crash outcome without biasing it.
- On 2026-12-08 the operator took over in 13 of the 43 rounds flown by 06:46 (3 sessions), against 12% a
  round before.
