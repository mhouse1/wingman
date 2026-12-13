# ADR 236 — The Turn Brake's Share Moves on Score, From Its Backfilled Rounds

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-12 | 1.10.0          |

The fifth use of [Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md) Phase 5,
and the fourth on score. The trial is the turn brake (operator, 2026-11-21: in a share of rounds the
airbrake turns the jet tighter onto an aim point far off the crosshair), drawn at a fixed 0.5 since then.

## Decision

- **D1. The share follows score per round, compared within sessions**, as
  [ADR 221](221-the-resupply-holdoff-trial-moves-its-share-on-score.md) does. The turn brake's row in
  `TRIAL_SPECS` ([ADR 235](235-every-per-round-trial-is-one-row-of-a-registry.md)) gains its adaptive
  part. Its settings are `pursuit_mode.turn_brake.allocation` (`thompson`), `floor` (0.05),
  `max_step` (0.10) and `step_rounds` (30), and `share` (0.5) is the fallback. `scripts/trial-shares.py`
  writes `test_screenshots/trials/turn_brake.json` after each session. A live run reads it through
  `main._learned_share` and logs `TURNBRAKE TRIAL: share ...`. `Controller.set_turn_brake_share` leaves
  a trial that is off (no target-range reader) off.
- **D2. Rounds from before ADR 235 count, by their draw lines.** No round recorded the turn brake's arm
  until 2026-12-12 20:45. `scripts/trial-backfill.py turn_brake` joins each `TURNBRAKE TRIAL: round N —
  <arm> arm` line to the stats round whose `start_ts` is nearest, within 15 s. It writes the arms of
  untagged rounds to `test_screenshots/trials/backfill/turn_brake.json`. `trial-shares` takes a round's
  arm from that file only when the round has no tag. Stats files are not rewritten.
- **D3. The backfill is written once and kept.** A rerun keeps the rounds an earlier file listed. The
  capture budget prunes the oldest logs at each start: 114 logs at 20:00, 112 at 23:45, with the 12-04
  morning gone.

## Why

- **Measured** ([Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md),
  "The turn brake by round"). Over 89 sessions of backfilled rounds and the first tagged one, `brake`
  scored 26.0 a round less than `control` within sessions, with P(brake scores more) 0.072. Pooled across
  sessions both arms average 562.4, so the brake arm's rounds fell more often in high-scoring sessions
  (inferred from the two figures).
  It crashes 0.08 a round less. A fixed share of 0.5 keeps paying for the arm that scores less.
- **Without D2 the share would move the wrong way.** The only tagged session (20:45 to 23:43, 30 rounds on
  the Mirage F1) had `brake` 12 a round ahead. Resampling one session always returns that session, so
  P(brake scores more) is exactly 1.0. The first step would raise the share toward `brake`, against 89
  sessions that say otherwise.
- **One share moves at a time.** ADR 231's rock share reached its target at 20:44:53 (0.362 against
  P 0.362). The start climb, holdoff and map-warning shares sit at their targets or bounds.

## Consequences

- The first file moves the share from 0.50 to 0.40 (dry run, 23:49). It then follows P by at most 0.10 per
  30 rounds, inside 0.05 to 0.95.
- The trial's own measure, the share of near pictures on target by arm (`TURNBRAKE` summary line), is
  unchanged. Score now decides the share.
- A trial that gains an adaptive share after drawing untagged rounds can use the same backfill by adding
  its draw line to `DRAW_LINES` in `scripts/trial-backfill.py`.

## Validation

1. The first session with this ADR logs `TURNBRAKE TRIAL: share 0.40 from turn_brake.json` at startup.
   Its rounds draw `brake` at about that share.
2. After each session `trial-shares` prints a `turn brake` line naming the backfill file, and the share
   moves toward P by no more than 0.10 per 30 new rounds.
3. After 10 sessions on the moved share, the within-session estimate and P are read again, with the
   backfilled and the tagged rounds reported apart. If the tagged rounds alone point the other way at
   P 0.9 or more, the backfill is dropped by a later ADR.

Session rows: [Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md),
"Live sessions under ADR 236".

**Read 2026-12-13 00:25:** the first file was written at 00:24:23 (`0.500 -> 0.400`, P 0.064 over 89 sessions,
naming the backfill: Validation 2's first step). The first session with this ADR, `make r` from 00:24:41,
logged `TURNBRAKE TRIAL: share 0.40 from turn_brake.json` (Validation 1's startup line); its draws at that
share wait for its stats file.

**Read 2026-12-13 03:42:** the first session at 0.40 (00:24:41 to 03:40:09, 30 rounds) drew `brake` in 10
(12 expected): Validation 1 met. `trial-shares` then stepped the share `0.400 -> 0.300 on 30 new rounds`
(P 0.068 over 90 sessions), the full step allowed: Validation 2 met for a second write. Validation 3 waits
for 10 sessions on the moved share.
