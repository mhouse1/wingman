# ADR 221 — The Resupply Holdoff Trial Moves Its Share on Score

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-09 | 1.10.0          |

The second use of [Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md) Phase 5,
and the first on score. The trial is [ADR 172](172-agreeing-terrain-warnings-leave-the-resupply-run-in-half-the-rounds.md)'s
resupply holdoff, drawn at 0.5 since 2026-11-04. Operator, 2026-12-09: `/iterate` "using 'make r2' and
develop hldd22".

## Decision

- **D1. The outcome is score per round.**
  - Source: each session's stats file. A round counts if it reached the end-of-round screen (outcome
    `click_to`) and carries an `agree_resupply` tag. Its outcome is `performance.score`, from that
    screen. A round with no score read is left out.
  - Crashes per round are still reported, but they do not move the share. On this trial they point the
    other way (Consequences).
- **D2. The chance that `holdoff` scores more moves the share.**
  - `round_trial.p_first_higher` takes 4,000 resamples of whole sessions.
  - Inside each session it differences the arms' mean scores. Each session weighs n1·n2/(n1+n2), and the
    weighted differences are pooled (`mean_difference_within`).
  - The chance is the share of resamples in which `holdoff` scores more. The comparison is within
    sessions for the reason [ADR 216](216-the-start-climb-trial-compares-its-arms-within-each-session.md)
    gives: once a share moves, pooled means lean toward the sessions that drew an arm most.
- **D3. Steps and bounds are ADR 211's.**
  - The share heads for the chance and stays inside `resupply_holdoff_floor` .. 1 - floor (0.05).
  - It moves at most `resupply_holdoff_max_step` (0.10) for every `resupply_holdoff_step_rounds` (30)
    new tagged rounds, in proportion. With no file yet it moves one step from `resupply_holdoff_share`.
- **D4. Where it lives, and who reads it.**
  - `scripts/trial-shares.py` keeps a table of the adaptive trials (`TRIALS`) and writes one file each.
    This one is `test_screenshots/trials/agree_resupply.json` (untracked). A trial that fails is printed
    and leaves the other trials' files.
  - `behavior_tree.climb.warning_agreement.resupply_holdoff_allocation` chooses. `fixed` is the schema
    default and keeps `resupply_holdoff_share`; `thompson` reads the file. `config.yaml` sets `thompson`.
  - Only main's live-only block reads the file, so tests and replays draw at `resupply_holdoff_share`.
    A share of 0 keeps the trial off, whatever the file says.
  - At startup one line names the share and its source:
    `RESUPPLY HOLDOFF TRIAL: share 0.60 from agree_resupply.json, written ..., P(first better) 0.939 (ADR 221)`.
    A missing or unreadable file falls back to `resupply_holdoff_share` and logs that line at WARNING.
  - The round line already logs the share each round was drawn with:
    `TERRAIN TRIAL: round N — holdoff arm (ADR 172, share 0.60)`.
- **D5. The stop rule stays a person's call.** ADR 172 goes off (`resupply_holdoff_share: 0`, allocation
  `fixed`) on either of two readings:
  - `holdoff` scores less, at p under 0.05, by rounds within sessions;
  - ADR 172 Validation 3's early stop is met.

## Consequences

- **More crashes, for more score** (measured over 356 sessions,
  [Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md)).
  - `holdoff` crashes 9% more a round than `override` within sessions (rate ratio 1.094, P 0.999).
  - It scores 14.2 more a round (P 0.939). Over December's 83 sessions: 14% more crashes, 46.8 more
    score (P 0.989).
  - At a share of about 0.94 against 0.5 (inferred from those differences):
    - about 0.04 more crashes a round;
    - about 6 more score a round on the all-session difference, or about 21 on December's.
- **The share reaches the chance in about four full sessions.** From 0.5 it is 0.60 for the first session
  (the dry run on 2026-12-09 08:51: P 0.939 over 354 sessions with scores).
- **Design 022's "never score per round" rule is revised** (its 2026-12-09 revision). Score compared
  within sessions can drive a per-round trial. Crashes stay the outcome for a trial whose arms agree on
  both: ADR 211's start climb crashes less and scores no less.
- **ADR 174 waits.** Its map warning conflicts the same way: the map arm crashes 6% less and scores 21
  less a round. But ADR 214 Validation 3 compares the known-air escape with ADR 174's map arm in `control`
  rounds, so ADR 174's share stays at 0.5 until ADR 214's verdict.
- **ADR 172 Validation 3 is read by rounds within sessions from now on**, not pooled. The arms are drawn
  at the same share inside each session, so permuting arms among a session's rounds stays valid.
- **The share can lag a session**, as in ADR 211. The rebuild that writes the file runs detached while
  the loop relaunches the game.

## Validation

1. **Tests.** `tests/test_round_trial.py`:
   - the mean difference is taken within sessions, and a Simpson split reads 0;
   - each session's weight;
   - `p_first_higher` follows the scores;
   - `p_first_better` resamples as before;
   - the script reads scores only from finished tagged rounds;
   - a score trial heads for the arm that scores more, stepping by its new rounds;
   - every adaptive trial's settings are schema leaves;
   - the file is written only under `thompson`;
   - one trial's failure leaves the others;
   - every share file is read inside main's live block.

   **Met on 2026-12-09 at 17:51:** `make lint` clean; `make test` 5,391 passed, 1 skipped.
2. **The first live session.**
   - One `RESUPPLY HOLDOFF TRIAL: share 0.60 from agree_resupply.json` line at INFO.
   - The round lines show `share 0.60`.
   - The stats file's rounds carry `agree_resupply`.
   - `airspace-after-session.txt` holds a `trial-shares: resupply holdoff share` line for each later
     session.

   **The first share file and the startup line, met on 2026-12-09.** At the third session's boundary,
   `trial-shares` wrote `test_screenshots/trials/agree_resupply.json` at 18:13:29:

   ```
   trial-shares: resupply holdoff share 0.500 -> 0.600 on all new rounds; P(holdoff scores more) 0.941 over 357 sessions, holdoff less override +13.9 a round within sessions; holdoff 3083 rounds (mean 490.5), override 3055 (mean 484.1) (ADR 221)
   ```

   The session that started at 18:13:35 logged, at INFO:

   ```
   2026-12-09 18:13:36 [INFO] RESUPPLY HOLDOFF TRIAL: share 0.60 from agree_resupply.json, written 2026-12-09 18:13:29, P(first better) 0.941 (ADR 221)
   ```

   That session flew no rounds: the operator used the game's inbox and Flight Pass on `:3`, and the
   stall guard ended it at 18:23:36. `trial-shares` then held the share (`0.600 -> 0.600 on 0 new
   rounds`), as it should with no new rounds. The operator's `make r3` session from 18:27:27 read the
   same share at startup, and its first round line meets the second check:

   ```
   2026-12-09 18:29:26 [INFO] TERRAIN TRIAL: round 1 — override arm (ADR 172, share 0.60)
   ```

   **The stats file and the first moved share, met on 2026-12-09.** That session flew its 30 rounds and
   stopped at 21:45:01. All 30 rounds in `run_20261209_182728_acct3_stats.json` carry
   `agree_resupply`: 16 `holdoff` and 14 `override`, every one a scored `click_to` round. At the
   boundary, `airspace-after-session.txt` held:

   ```
   trial-shares: resupply holdoff share 0.600 -> 0.700 on 30 new rounds; P(holdoff scores more) 0.936 over 358 sessions, holdoff less override +13.6 a round within sessions; holdoff 3099 rounds (mean 491.7), override 3069 (mean 485.3) (ADR 221)
   ```

   Within that session, override scored more (755 a round against 708). The share still rose by its
   full step, because the decision is taken over every session (D2), not over the newest one. The next
   session read the new share:

   ```
   2026-12-09 21:47:32 [INFO] RESUPPLY HOLDOFF TRIAL: share 0.70 from agree_resupply.json, written 2026-12-09 21:47:26, P(first better) 0.936 (ADR 221)
   ```

   All four checks are met.
3. **The verdict.** Score a round by arm, within sessions, with the crash rate ratio beside it. Rows go in
   Performance 013's live table.

## Evidence

The dry run of the staged script on 2026-12-09 at 08:51, over every stats file:

```
trial-shares: resupply holdoff share 0.500 -> 0.600 on all new rounds; P(holdoff scores more) 0.939 over 354 sessions, holdoff less override +14.2 a round within sessions; holdoff 3033 rounds (mean 491.8), override 3015 (mean 485.0) (ADR 221) [dry run]
```

The full tables, ADR 174's and ADR 214's rows included, are in
[Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md).

## Code

| Piece | File |
|---|---|
| `mean_difference_within`, `p_first_higher`; `p_first_better` shares their resampling | `wingman/round_trial.py` |
| The trial table, the score outcome, one line per trial | `scripts/trial-shares.py` |
| `resupply_holdoff_allocation`, `_floor`, `_max_step`, `_step_rounds` | `wingman/config_schema.py` |
| The live read and its startup line | `wingman/main.py` |
| `resupply_holdoff_allocation: thompson` | `wingman/config.yaml` |
| Tests | `tests/test_round_trial.py` |
