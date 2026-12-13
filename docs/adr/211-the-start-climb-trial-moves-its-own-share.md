# ADR 211 — The Start-Climb Trial Moves Its Own Share

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-08 | 1.10.0          |

> Superseded in part by [ADR 216](216-the-start-climb-trial-compares-its-arms-within-each-session.md): D2's resamples
> compare the arms within each session, not by rates pooled across sessions.

The first use of [Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md)
Phase 5: one per-round trial whose share follows its own outcomes. The trial is
[ADR 204](204-skip-the-start-climb-when-the-level-path-is-clear.md)'s start climb (operator, 2026-12-08).
Design 022 had named ADR 210's ring descent first, but that descent has been off since 2026-12-07 09:17
(ADR 210, Validation 4).

## Decision

- **D1. The outcome is crashes per round.** A crash is a death card with no kill card. The data source is
  each session's stats file (`docs/performance/current/run_*_stats.json`, and `release/`): every round
  that reached the end-of-round screen (outcome `click_to`) and carries a `start_climb` tag, with its
  `no_card_deaths`. There is no selection of lives. Lives are not counted by their verdict (D5).
- **D2. After each session, a script sets the next share.**
  - `scripts/trial-shares.py` (`make trial-shares`) draws 4,000 bootstrap resamples of whole sessions,
    rounds kept with their session.
  - The Thompson share is the fraction of resamples in which the `skip` arm crashed less a round
    (`round_trial.p_first_better`). Resampling sessions, not rounds, keeps the jet's and the lobby's
    spread in the posterior. On this trial a plain Poisson posterior is overconfident: crashes per round
    have a variance 1.18 times their mean.
  - It runs as the first step of `make airspace-build`, which the ADR 202 loop runs, detached, after
    every session. So a loop that is already running picks it up at its next boundary. A failure is
    printed and ignored, and the airspace rebuild still runs.
  - The step follows the rounds, not the sessions (Revision). It is `start_skip_max_step` for every
    `start_skip_step_rounds` (30, one ADR 202 session) tagged rounds in sessions newer than the newest
    one the last write counted, in proportion, and never more than one step. Sessions are compared by
    the stats file's name, which starts with the time; a stats file is written when its session ends,
    so pruning old files changes nothing. A run with no new session rewrites the chance but keeps the
    share.
- **D3. Bounds** (`round_trial.next_share`).
  - The share stays inside `start_skip_floor` .. 1 - `start_skip_floor` (0.05), so both arms keep
    flying and each round's probability stays known.
  - It moves at most `start_skip_max_step` (0.10) from the last share, and that only after
    `start_skip_step_rounds` (30) new rounds. One short or bad session cannot swing it.
  - Both are starting values.
- **D4. Where it lives, and who reads it.**
  - The share is written to `test_screenshots/trials/start_climb.json`, which is untracked. It holds the
    share, the last share, the chance, the newest session it counted, the new rounds it stepped on, the
    round and crash totals, and the time.
  - `acs_mission.start_skip_allocation` chooses: `fixed` (the schema default) keeps `start_skip_share`,
    and `thompson` reads the file. `config.yaml` sets `thompson`.
  - Only main's live-only block reads the file (`Controller.set_start_climb_share`), so tests and
    replays always draw at `start_skip_share`. A `start_skip_share` of 0 keeps the trial off whatever
    the file says.
  - At startup one line says which share the session draws with and where it came from:
    `START CLIMB TRIAL: share 0.60 from start_climb.json, written ..., P(first better) 0.942 (ADR 211)`.
    A missing or unreadable file falls back to `start_skip_share` and logs the same line at WARNING.
- **D5. The arm stays per round, through `RoundTrial`** (Design 022 Phase 4). The round line already
  logs the share it drew with (`START CLIMB TRIAL: round N — skip arm (ADR 204, share 0.60)`), so every
  round's probability is in the log.
- **D6. The stop rule stays a person's call.** If the `skip` arm crashes more a round at p under 0.05
  (rounds permuted within sessions), ADR 204 goes off (`start_skip_share: 0`,
  `start_skip_allocation: fixed`). The share alone never reaches 0, by D3.

## Consequences

- **The share heads for the chance.** The session bootstrap put the chance that `skip` crashes less at
  0.942 before the trial (measured, below), and at 0.912 after its first two sessions. From 0.5 the share
  is 0.60 for the first session, and reaches the chance after about four full sessions, by D3's step.
- **Thompson goes further than the test does.** At p 0.091 nobody would turn the climb off. The bandit
  still sends most rounds to the arm that is ahead, and keeps 5% on the other. That is its purpose:
  fewer rounds spent on the arm that is probably worse while the evidence builds.
- **Permutation within sessions stays valid.** The share is fixed within a session, so arms can still be
  permuted among a session's rounds. Pooling sessions with different shares needs no weighting for that
  test. A propensity-weighted estimate is only needed for a policy the trial did not fly.
- **The share can lag a session.** The detached rebuild runs while the loop relaunches the game. If the
  next wingman starts before the file is written, that session draws at the previous share. Each round
  line logs the share it was drawn with, so the record stays right either way.
- **ADR 204's own Validation 1 does not compare like with like.** It compares skipped lives with
  climb-arm lives whose verdict was clear. The `skip` arm waits up to 5 s for a fix (D1, amended
  2026-11-25), and the `climb` arm decides at 2 s. So the climb arm reads "clear" in 41 of 1,573
  decisions, against 482 of 922 on the skip arm. A target that turns up during the skip arm's wait also
  ends the watch with no verdict line. That is why D1 counts per round.
- **Score per round is not the outcome** (Design 018). It stays a report.

## Revision (2026-12-08, before the first full session at a learned share)

D2 first stepped the share once per new session, whatever its length. The operator stopped the 05:29
session after 4 rounds (`z` in `GAME_STARTING`, 05:53:31), and its boundary moved the share from 0.60 to
0.70, as far as a 30-round session would have. That broke D3's promise. The step now follows the rounds
(D2, `start_skip_step_rounds`), so those 4 rounds would have moved it 0.013.

The 0.70 stays in the file. The share was heading for the chance (0.912) anyway, so the extra step only
gets it there one session sooner. Every round line logs the share it was drawn with, so the record and the
within-session test are unaffected. The first boundary under the new rule is the end of the operator's
`make r3` session, which started at 05:53:49.

## Evidence (measured)

The stats files: 142 sessions from 2026-11-25 05:22 to 2026-12-07 17:24, with 2,350 tagged rounds.

| | `skip`, 1,180 rounds | `climb`, 1,170 rounds | |
|---|---|---|---|
| Crashes (no kill card) | 1,089 (0.923 a round) | 1,166 (0.997 a round) | -0.074 a round, p 0.091 |

- p is two-sided, from 5,000 permutations of the arms among each session's rounds.
- Crashes per round: mean 0.960, variance 1.135 (ratio 1.18).
- The chance that `skip` crashes less a round, by D2's session bootstrap: 0.942.
- The logs on hand for the same trial (86 sessions, 2026-11-29 19:37 to 12-07 17:30, 1,459 rounds) agree
  in direction: 0.971 against 1.056 crashes a round, p 0.165, bootstrap 0.910. The arms flew the same
  number of lives (4.73 and 4.74 a round). Older logs were pruned.

Verdict lines per life in those logs, which show why D1 does not count by verdict (scratchpad
`start_climb_outcomes.py`, not kept):

| | clear | not clear | unknown |
|---|---|---|---|
| `skip` arm | 482 lives, 18 crash within 40 s | 302, 19 | 138, 5 |
| `climb` arm | 41, 1 | 10, 1 | 1,522, 38 |

## Validation

1. **The share is written and read.** After a session, `trial-shares.py` writes a share inside the
   bounds, no more than 0.10 × (new rounds ÷ 30) from the last, and never more than 0.10. The next session logs `START CLIMB TRIAL: share` at INFO, and
   its round lines show the same share.
2. **The draws match the share.** Over a session, the `skip` fraction of rounds is within sampling error
   of the logged share.
3. **The outcome.** Crashes per round by arm, rounds permuted within sessions, recorded after each
   session in the table below. D6's rule applies.
4. **Re-arms per round by arm**, as a check that a lower crash count does not come with fewer re-arms.
   It is not a stop rule.

Each session's row, and the re-arm and takeover counts, are in
[Performance 011](../performance/011-the-start-climb-trial-by-round.md).
