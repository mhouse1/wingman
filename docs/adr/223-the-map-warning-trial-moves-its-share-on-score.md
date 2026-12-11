# ADR 223 — The Map Warning Trial Moves Its Share on Score

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-10 | 1.10.0          |

The third use of [Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md) Phase 5,
and the second on score. The trial is [ADR 174](174-the-map-warning-starts-the-emergency-climb-in-half-the-rounds.md)'s
map warning (`terrain_service.trial_share`), drawn at 0.5 since 2026-11-07. It waited for
[ADR 214](214-a-terrain-warning-flies-into-known-good-air.md)'s verdict, because ADR 214 compared its escape
with ADR 174's map arm; that verdict came on 2026-12-10 and ADR 214 is off. Operator, 2026-12-10:
`/iterate` "using 'make r3' and develop hldd22".

## Decision

- **D1. ADR 221's machinery, on ADR 174's trial.** Everything in
  [ADR 221](221-the-resupply-holdoff-trial-moves-its-share-on-score.md) D1 to D4 holds, with these names:
  - outcome: score per round, from finished rounds (`click_to`) tagged `map_warning`;
  - first arm `map`, second `control`: the share is the chance a round draws `map`;
  - settings in `terrain_service`: `trial_share` (0.5, the fallback), `trial_allocation`, `trial_floor`
    (0.05), `trial_max_step` (0.10), `trial_step_rounds` (30). `fixed` is the schema default;
    `config.yaml` sets `thompson`;
  - file: `test_screenshots/trials/map_warning.json`, written by `scripts/trial-shares.py` after each
    session;
  - startup line: `MAP TRIAL: share 0.40 from map_warning.json, written ..., P(first better) 0.018 (ADR 223)`,
    at WARNING when the file is missing or unreadable;
  - round line, unchanged: `MAP TRIAL: round N — control arm (ADR 174, share 0.40)`.
- **D2. One change per session boundary.** The config switch flies from the first session after ADR 214
  is off flying, not with it.
- **D3. The stop rule stays a person's call.** ADR 174 goes off (`trial_share: 0`, allocation `fixed`) when
  `map` scores less at p under 0.05 by rounds within sessions over the sessions drawn by this ADR. The
  share's floor keeps about 5% of rounds on `map` until then.

## Consequences

- **Fewer map climbs, more crashes, more score** (measured over 331 sessions with scores, 333 with crash
  counts, read on 2026-12-10, [Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md)):
  - `map` scores 19.6 less a round than `control` within sessions; P(map scores more) 0.021.
  - `map` crashes 6.6% less a round (rate ratio 0.934, P(map crashes less) 0.992).
  - Inferred from those: at the 0.05 floor against 0.5, about 9 more score a round and about 0.04 more
    crash deaths a round.
- **Third trial in which the arm that crashes less scores less** (ADR 172, ADR 214, ADR 174; Design 022's
  2026-12-10 revision). A crash costs about 41 points; a climb that saves one also spends time the chase
  would have scored in (inferred).
- **The share reaches the floor in about five sessions:** 0.5, 0.4, 0.3, 0.2, 0.1, 0.05, one step of 0.10
  per 30 rounds.
- **The map warning's way out still flies in `map` rounds**, and the terrain service still logs
  `TERRAIN:` lines in every round. Design 017's record does not change.

## Validation

1. **Tests.** `tests/test_round_trial.py`: the map trial is in `TRIALS` and reads `map_warning` scores;
   its settings are schema leaves; its file is read inside main's live block and sets the terrain
   service's share. `make lint && make test` green.

   **Met on 2026-12-10 at 08:43:** `make lint` clean; `make test` 5,422 passed, 1 skipped (run with
   `TMPDIR` on the root filesystem). Dry run of `trial-shares`: `map warning share 0.500 -> 0.400 on all new
   rounds; P(map scores more) 0.018 over 332 sessions, map less control -19.9 a round within sessions`.
2. **The first live session with the switch.** One `MAP TRIAL: share` startup line at INFO; the round
   lines show that share; `airspace-after-session.txt` holds a `trial-shares: map warning share` line.
   **The first share file and the startup line, met on 2026-12-10.** The operator's `make r1` session from
   07:45:19 was ended by `z` after round 9 (08:46:50) to switch to this ADR. At its end `trial-shares` wrote
   `map_warning.json` at 08:52:41 (`share 0.500 -> 0.400`, P(map scores more) 0.016 over 333 sessions), and
   `make r1`, relaunched at 08:52:57, logged at INFO:

   ```
   2026-12-10 08:53:03,819 [INFO] MAP TRIAL: share 0.40 from map_warning.json, written 2026-12-10 08:52:41, P(first better) 0.016 (ADR 223)
   ```

   The first round line shows the share, meeting the second check:

   ```
   2026-12-10 08:54:34,908 [INFO] MAP TRIAL: round 1 — control arm (ADR 174, share 0.40)
   ```

   **The share line, met on 2026-12-10 at 13:18.** After 30 rounds (09:48:51 to 13:16:18) `airspace-after-session.txt`
   held `trial-shares: map warning share 0.397 -> 0.297 on 30 new rounds; P(map scores more) 0.019 over 335 sessions`,
   and the next session started at `MAP TRIAL: share 0.30`. Validation 2 is met.

3. **The verdict.** After 10 sessions under this ADR, `map` against `control` by rounds within sessions,
   on score and on crash deaths. Recorded in Performance 013.


   **The floor, reached on 2026-12-10 at 22:32** after five steps (0.50, 0.40, 0.30, 0.20, 0.10, 0.05). At the floor a
   30-round session draws about 1.5 `map` rounds, so a comparison over only the sessions drawn by this ADR will have little
   power: over its first four full sessions `map` drew 31 rounds against 87. The all-session reading (P(map scores more)
   0.021 over 338 sessions) is the stronger evidence for the stop rule in D3.