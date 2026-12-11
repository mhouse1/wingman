# ADR 227 — The Closed In-Pursuit Evade Trial Is Removed, and Closed Trials Are Retired

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-10 | 1.10.0          |

Supersedes the trial of [ADR 163](163-the-missile-evade-flies-through-a-pursuit.md) and
[ADR 165](165-the-evade-trial-draws-its-arm-per-round.md). [Future 020](../FUTURE/020-architecture-assessment-third-pass.md)
item 6.

ADR 165 D4 closed the in-pursuit evade at share 0 on 2026-11-04. The evidence was 848 read rounds
across 76 sessions, and the evade arm trailed on every per-round measure:

| Measure | Evade arm | Control arm |
|---|---|---|
| Score per round | 382 | 398 |
| Engagement survival | 64% | 69% (z 3.5) |
| Kills, deaths, assists | trailed | |

Since then, every missile alert has gone through the trial on the main loop: through
`EvadeTrial.on_alert`, the controller's `pursuit_evade_on_alert` and the flare handler's
`_pursuit_evade`. At share 0 that path never draws an arm and never starts an evade. The session
summary still carried the trial's engagement arms, its per-round tallies and its summary lines,
all of them empty.

## Decision

- **D1. The trial's code is removed.** The following go:
  - `wingman/evade_trial.py` and `tests/test_evade_trial.py`;
  - `Controller.pursuit_evade_on_alert` and `pursuit_evade_new_round`;
  - the flare handler's `_pursuit_evade` and its round-start call;
  - `behavior_tree.missile_evade.pursuit_share`, from both `config.yaml` and the schema;
  - in `mission_stats.py`: the `evade_trial_*` events, each engagement's `trial_arm`, each round's
    `trial_arm`, `evade_trial_rounds`, `trial_round_lines`, and the `trial_evade_*` and
    `trial_control_*` fields of `missile_engagements`.

  An alert now opens its engagement, rolls and deploys flares as before, and starts no evade
  inside a pursuit, which is what share 0 did.
- **D2. The pursuit still yields to a flying evade.** An evade the behavior tree started in
  GAME_BATTLE (ADR 070) can still be flying when a pursuit begins. The pursuit loop's yield of
  pitch and roll stays (ADR 163's "yielding pitch and roll to the missile evade"), as do:
  - the roll lease;
  - the hard-emergency rule that ends an evade (ADR 163 D5).

  `tests/test_pursuit_missile_evade.py` now starts that evade directly and pins the same contract.
- **D3. The sunset rule.** When a per-round trial's share is set to 0 or 1 as its verdict, the next
  review cycle removes the losing arm's code and the trial's draw, in an ADR that supersedes the
  trial's. A share pinned at 1 keeps its winning arm as plain code. A trial parked at 0 or 1 for
  another reason, such as waiting on another trial, says so in its config comment. Without that
  comment it is a candidate.

## Consequences

- About 400 fewer lines:
  - `evade_trial.py` (67) and its test (98);
  - in `controller.py`, `tick_handlers.py` and `mission_stats.py`, about 170 lines of code;
  - the trial's tests in `test_pursuit_missile_evade.py`, `test_mission_stats.py`,
    `test_tick_handlers.py` and `test_round_trial.py`.

  Each missile alert makes one fewer controller call and log path.
- The session JSON loses `evade_trial_rounds` and the `trial_*` engagement fields. No script,
  report or dashboard reads them. Older run files keep them.
- To fly the evade inside a pursuit again, write a new ADR and a new trial on `RoundTrial`. This
  one is in git history at the commit before this ADR.

Candidates under D3, listed and not removed here, because each is live behaviour or an operator's
choice:

- trials at share 1: `j20_mission.acs_share`, `pursuit_mode.gun_lead.steer_share`,
  `pursuit_mode.hold_target.share`, `pursuit_mode.closing_brake.share`;
- shadow or dormant readers nothing reads: `target_projection.py`, `gun_damage.py`, `depth_view.py`
  (off), and `full_map.py` (dormant; Design 017 keeps it).

## Validation

1. `make test` passes with the trial removed.
2. In one live session, missile alerts in a pursuit show the flare burst and roll and no
   `MISSILE EVADE[pursuit]` line, and the session summary prints its missile engagements without
   a trial line.
