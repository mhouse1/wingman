# ADR 216 — The Start-Climb Trial Compares Its Arms Within Each Session

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-09 | 1.10.0          |

Supersedes the comparison in [ADR 211](211-the-start-climb-trial-moves-its-own-share.md) D2. The
rest of ADR 211 stands: the outcome, the bounds, the file, the per-round draw and the stop rule.
The change comes from [code review 020](../code-review/020-2026-12.md), item CR-020-04.

## Decision

- **D1. Each resample compares the arms inside each session, then pools the comparisons.**
  `round_trial.p_first_better` still draws 4,000 resamples of whole sessions. In each resample it
  takes the Mantel–Haenszel rate ratio of the `skip` arm's crashes per round over the `climb` arm's
  (`round_trial.rate_ratio_within`). Rounds are the exposure, and each session is one stratum. A
  ratio under 1 counts as a win for `skip`. A ratio of 1, or no ratio, counts as half a win.
  ADR 211 summed each arm's rounds and crashes across the resampled sessions and compared the
  pooled rates.
- **D2. A session that flew one arm does not count.** It says nothing about the difference between
  the arms. When no session in a resample flew both arms, or no round in them crashed, there is no
  ratio.
- **D3. The file and the line say how the arms were compared.** `start_climb.json` gains `compared`
  (`within sessions (ADR 216)`) and `rate_ratio_within`. The script's line reports the ratio as
  `skip to climb crash rate R within sessions`.

## Consequences

- **The share no longer depends on which sessions drew which arm.** Under ADR 211 the share moves
  between 0.05 and 0.95, so each arm's pooled rate leaned toward the sessions that drew that arm
  most. A few sessions on a crash-prone jet, flown mostly on one arm, moved the pooled answer
  although the arms did not differ in them (Evidence).
- **The share moves up a little at the next write.** Over the 152 sessions the 03:10 write on
  2026-12-09 counted, the within-session chance is 0.948, against the 0.909 that write took
  pooled. The share it wrote, 0.909, heads for 0.948 within ADR 211 D3's step.
- **Sessions with one arm will become more common** as the share nears its bound. ADR 211 D3's
  floor of 0.05 keeps them uncommon: a 30-round session at 0.95 flies no `climb` round about one
  time in five.
- **ADR 211 D6's stop rule is unchanged.** It already permutes arms within sessions.
- **Not done: weighting by the share each round was drawn at.** The round line logs the share, so
  inverse-probability weighting stays possible for a policy the trial did not fly.

## Evidence (measured)

From review 020. The five sessions after 2026-12-08 12:23 drew 83 to 100% `skip`. The 17:09
session flew no `climb` round. Over the 151 sessions to 2026-12-09 01:16:

| Estimate | Skip to climb crash-rate ratio | P(skip better) |
|---|---|---|
| Pooled (ADR 211), as written at 01:16:32 | 0.942 | 0.904 |
| Within session (this ADR) | 0.927 | 0.947 |

To test sensitivity, three sessions at share 0.9 were added. The arms do not differ in them:

| Added sessions | Pooled P | Within-session P |
|---|---|---|
| Crash-prone (1.4 crashes a round, both arms) | 0.736 | 0.940 |
| Quiet (0.3 crashes a round, both arms) | 0.971 | 0.947 |

A dry run of the script at 03:47 on 2026-12-09, with this ADR's estimator, gave 0.948 over the
same 152 sessions the 03:10 write had counted (0.909 pooled), and a ratio of 0.927.

## Code

- `wingman/round_trial.py`: `rate_ratio_within`; `p_first_better` compares within sessions.
- `scripts/trial-shares.py`: `compared` and `rate_ratio_within` in the file and the line.
- `tests/test_round_trial.py`: the ratio, sessions with one arm, and two sessions whose arms are
  equal but that drew different shares (P exactly 0.5; pooled, `skip` looks 2.5 times worse).

## Validation

1. **The next write.** After the first session that ends with this code, `start_climb.json`
   carries `"compared": "within sessions (ADR 216)"`. Its `p_first_better` matches
   `scripts/trial-shares.py --dry-run` over the same sessions (the resampling is seeded).
2. **The share tracks the within-session chance.** Over the next five sessions, no step moves the
   share away from `p_first_better`.
