# ADR 231 — The Pull-Out Rock Trial Moves Its Share on Score

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-11 | 1.10.0          |

The fourth use of [Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md) Phase 5,
and the third on score. The trial is
[ADR 222](222-in-half-the-rounds-the-chase-hold-bypass-measures-the-pull-out-from-the-rock.md)'s rock floor
(`behavior_tree.climb.pullout.rock_share`), drawn at 0.5 since 2026-12-10 01:37:58. ADR 222's Validation 3
was read on 2026-12-10 at 23:20
([Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md)). Neither arm
won, and both outcomes leaned against `rock`. ADR 222 names no stop rule, and Design 022 makes a
fixed-share trial adaptive only by an ADR of its own. Operator, 2026-12-11: `/proceed` on that
recommendation.

The other three adaptive shares sit at a bound or at their target (start climb 0.95, resupply holdoff 0.93,
map warning 0.05), so this is the only share that moves. Design 022 moves one share at a time.

## Decision

- **D1. ADR 221's machinery, on ADR 222's trial.** Everything in
  [ADR 221](221-the-resupply-holdoff-trial-moves-its-share-on-score.md) D1 to D4 holds, with these names:
  - outcome: score per round, from finished rounds (`click_to`) tagged `pullout_floor`;
  - first arm `rock`, second `fixed`: the share is the chance a round draws `rock`;
  - settings in `behavior_tree.climb.pullout`: `rock_share` (0.5, the fallback), `rock_allocation`,
    `rock_floor` (0.05, the share's floor, not a height), `rock_max_step` (0.10), `rock_step_rounds`
    (30). `fixed` is the schema default; `config.yaml` sets `thompson`;
  - file: `test_screenshots/trials/pullout_floor.json`, written by `scripts/trial-shares.py` after each
    session;
  - startup line: `PULL-OUT TRIAL: share 0.40 from pullout_floor.json, written ..., P(first better) 0.215 (ADR 231)`,
    at WARNING when the file is missing or unreadable;
  - round line, unchanged: `PULL-OUT TRIAL: round N — rock arm (ADR 222, share 0.40)`.
- **D2. Every ADR 222 session counts, the first version's included.** The 01:37:58 session (10 rounds)
  flew ADR 222 before its D2 amendment. Leaving it out moved P(rock scores more) by 0.02 at 23:20 (0.341
  with it, 0.359 without), so the script needs no cut-off date.
- **D3. Main sets the share on the Controller's trial.** `Controller.pullout_rock_trial` is public (it
  was `_pullout_rock_trial`). Main's live block sets its `share`, as it sets `terrain.trial_share` for ADR
  223. No Controller method is added, because [ADR 229](229-the-largest-functions-and-classes-may-shrink-and-may-not-grow.md)
  leaves the Controller no room to grow.
- **D4. The stop rule stays a person's call.** ADR 222 goes off (`rock_share: 0`, allocation `fixed`)
  when `rock` scores less at p under 0.05, by rounds within sessions. Until then the share's floor keeps
  about 5% of rounds on `rock`.

## Consequences

- **Fewer `rock` rounds.** Dry run on 2026-12-11 at 05:00, over 11 sessions with the operator's
  23:08:51 session added:

  ```
  trial-shares: pull-out rock share 0.500 -> 0.400 on all new rounds; P(rock scores more) 0.215 over 11 sessions, rock less fixed -29.1 a round within sessions; rock 89 rounds (mean 554.3), fixed 105 (mean 555.9) (ADR 231)
  ```

  If P stays near 0.2, the share reaches it in about three steps of 30 rounds: 0.50, 0.40, 0.30, then
  about 0.2 (inferred).
- **Fewer breaks of the chase hold.** A `rock` round broke the hold 0.73 times a round, against 0.30 in
  a `fixed` round (Performance 013, 23:20).
- **The evidence is thin, and the share follows it.** Over the 11 sessions the crash rate ratio is 1.046
  (P(rock crashes less) 0.414). Score's standard error at these counts is about 30 a round (inferred). A
  share near P keeps drawing both arms, so the reading keeps sharpening, and a later reversal would
  move the share back.
- **The Controller's rock trial is a public attribute.** The tests that read `_pullout_rock_trial` now
  read `pullout_rock_trial`.
- **It flies from a session boundary.** The ADR 202 loop picks up working-tree code at each new
  session. `trial-shares` writes the first file at the boundary just before.

## Validation

1. **Tests.**
   - `tests/test_round_trial.py`: the pull-out trial is in `TRIALS` and reads `pullout_floor` scores; its
     settings are schema leaves; its file is read inside main's live block.
   - `tests/test_pullout_rock.py`: the share main sets is the share the round line names.
   - `tests/test_pullout.py`: pins the shipped block with `rock_allocation: thompson`.
   - `make lint && make test` green.
2. **The first live session with the switch.**
   - One `PULL-OUT TRIAL: share` startup line at INFO.
   - Its round lines show that share.
   - `test_screenshots/terrain/airspace-after-session.txt` holds a `trial-shares: pull-out rock share`
     line.
3. **The verdict.** After 10 sessions under this ADR: `rock` against `fixed` by rounds within sessions,
   on score, on crash deaths and on hold breaks a round. Recorded in Performance 013.

## Code

- `scripts/trial-shares.py`: `PULLOUT_FLOOR` in `TRIALS`.
- `wingman/config_schema.py`: `rock_allocation`, `rock_floor`, `rock_max_step`, `rock_step_rounds`.
- `wingman/config.yaml`: `rock_allocation: thompson`.
- `wingman/main.py`: the share file is read in the live block, in 7 lines. That leaves `main` at its ADR
  229 size, 2,223.
- `wingman/controller.py`: `pullout_rock_trial` made public.
