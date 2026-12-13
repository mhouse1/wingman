# ADR 235 — Every Per-Round Trial Is One Row of a Registry

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Accepted | 2026-12-12 | 1.10.0          |

Part of [Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md) Phases 4 and 5.
Operator, 2026-12-12: "develop hldd22, make architectural changes if necessary".

## Decision

- **D1. One registry.** `wingman/round_trial.py` holds `TRIAL_SPECS`, one `TrialSpec` per per-round trial:
  its round tag, the prefix of the event that tags a round (`<event>_arm_<arm>`), its two arms, the
  document that set it up, and its name. A trial whose share follows its outcome also carries an
  `Adaptive` row: the ADR that made it adaptive, its config section and settings prefix, its outcome
  (`crashes` or `score`) and the label of its startup line. `trial_spec(tag)` looks a row up.
- **D2. Every consumer reads it.**
  - The stats tracker's tag table (`mission_stats._ROUND_ARMS`) is `round_arm_events()`.
  - `scripts/trial-shares.py` runs the rows with an `Adaptive` part, in ADR order.
  - The live run reads every learned share through one helper, `main._learned_share(section, tag,
    share)`, in place of four hand-written blocks. Their startup lines and off rules are unchanged.
- **D3. The turn brake's rounds are tagged.** The new row `turn_brake` (`turn_arm_brake`,
  `turn_arm_control`) puts its arm in each round's `tags`. Nothing else changes: no share moves and no
  flight decision changes.
- **D4. The test that would have caught it.** `tests/test_round_trial.py` scans the package for every
  `<prefix>_arm_` string it sends and fails on one with no row, or on a row nothing sends. It also checks
  that each trial class draws the arms its row names.

## Why

- **Measured:** the turn brake (operator, 2026-11-21; `turn_brake.share` 0.5) drew its arm every
  round and sent `turn_arm_<arm>`, but `turn` was missing from the hand-kept tag table. None of the 373
  rounds in the last 30 stats files carried it, so its effect on score and crashes could not be read. The
  same trials were listed three times: the tag table, the script's `TRIALS`, and four blocks in `main`.
- **Measured, backfilled from its log lines** ([Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md),
  "The turn brake by round"): over 1,461 rounds in 90 sessions (2026-12-04 to 12-12), the `brake` arm
  scored 25.2 a round less than `control` within sessions (95% interval −59.3 to +9.2, P(brake scores
  more) 0.072). It had 0.078 fewer no-card deaths a round. That is the pattern of ADR 172, 174 and 214:
  the arm that crashes less scores less.

## Consequences

- A new per-round trial is one row. Making a trial's share adaptive is its `Adaptive` part, its schema
  leaves, and one `_learned_share` call where its trial object is built.
- Stats files from the first session with this change carry `turn_brake`. Older rounds can be judged only
  from the log lines, as the backfill was.
- **Next:** the turn brake as Phase 5's fifth trial, on score, by its own ADR, once Validation 1 holds.
  ADR 231's rock share has reached its target (0.322 against P 0.320, 2026-12-12 17:59), so one share may
  move.

## Validation

1. In the first session with this change, every finished round's `tags` has `turn_brake`, with `brake`
   and `control` in about equal numbers (share 0.5).
2. The session's startup prints the same four share lines as before (`START CLIMB TRIAL`, `RESUPPLY
   HOLDOFF TRIAL`, `MAP TRIAL`, `PULL-OUT TRIAL`), with the shares `trial-shares` wrote.
3. After that session, `trial-shares` prints the same four trials, in the same order.

**Read 2026-12-12 20:45:** 3 met by the after-session run at 20:44:53, which ran on the registry. 2 met by the
first session with the change (`make r` from 20:45:15). 1 met at 23:43: all 30 finished rounds carry
`turn_brake`, 15 `brake` and 15 `control`, as the log's draw lines say. All three checks are recorded, so
the ADR is Accepted.

Session rows: [Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md),
"Live sessions under ADR 235".
