# ADR 250 — In Half the Rounds, a Flare Roll Begun in a Chase Lets Go at the Operator's Length

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-22 | 1.10.0          |

Operator, 2026-12-22: go-ahead for step 3 of
[Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md)'s 2026-12-18 list. The
step was "a flare roll capped near the operator's length (about 1.5 s) in a chase, with the chase steering
through it as now", run as a per-round trial judged on score within sessions. In half the rounds it
changes the operator's order of 2026-11-16
([ADR 184](184-the-roll-holds-until-the-lock-warning-has-been-gone-2-s.md)): the roll holds until the
warning has been gone 2 s, with a target in view too.

## Decision

- **D1. A per-round trial, `chase_roll`, one row of
  [ADR 235](235-every-per-round-trial-is-one-row-of-a-registry.md)'s registry.** The arm `short` is drawn
  with probability `behavior_tree.missile_evade.chase_roll.share` (0.5). The arm `full` holds the roll as
  before. Each round is tagged `roll_arm_<arm>`. The share is fixed. Making it follow score is a later
  ADR, as [ADR 236](236-the-turn-brake-share-moves-on-score-from-its-backfilled-rounds.md) did for the
  turn brake.
- **D2. In a `short` round, a roll begun in a chase lets go of `;` at `chase_roll.max_s` (1.5 s).** In a
  chase means that the pursuit's steering had a target (as ADR 181 counts one: not a resupply marker, a
  control point or a priority target) within `chase_roll.view_s` (2 s) of the roll's start. That is how
  Design 022 counted a warning in a chase: a target held in the 2 s before. A roll begun with no target in
  view, and every roll in a `full` round, holds as FR-011 says.
- **D3. One roll per warning.** After the key goes up, the roll's wait goes on as if the key were still
  held: until `flare_roll_after_s` past the last flare and the last sight of the warning. The alerts in
  that time extend the wait and start no second roll. A warning that comes back after the wait has ended
  rolls again, capped the same way if the chase still has its target. Without this rule a capped roll
  would just start again: while a warning shows, the game's detections arrive every second or two, and 78%
  of the 4,613 rolls of 2026-12-18 to 22 saw at least one more alert while held (median 2, p90 5).
- **D4. Nothing else changes.** The chase steers through the roll
  ([ADR 193](193-the-chase-steers-through-the-flare-roll.md)). Each alert still drops its flares and
  holds the afterburner ([ADR 128](128-afterburner-during-an-incoming-alert.md)). The roll still ends on
  takeover, exit, an eject or a hard-emergency climb.
- **D5. Logged.** The round start logs `CHASEROLL TRIAL: round N — <arm> arm (ADR 250, share 0.50)`. A roll
  begun in a chase logs `CHASEROLL: a roll in a chase, <arm> arm — the key goes up at 1.5s` or `— held as
  before`. The cap logs `Controller: flare roll released (chase cap, 1.5s)`, the same line every roll's
  release writes, so the existing roll-length counts still work. The end of a capped roll's wait logs
  `CHASEROLL: the warning's wait over (<reason>, N.Ns), the key up since the chase cap`. At shutdown,
  `CHASEROLL: N rounds drawn; rolls begun in a chase: short arm K (key down median …), full arm M (…)`
  gives each arm's exposure.
- **D6. FR-011 is amended** with the `short` arm's exception (`docs/requirements/002-functional.sdoc`).
- **D7. Code.** The new module is `wingman/flare_roll.py`. `RollWait` holds the roll's wait, which moved
  out of `Controller._run_flare_roll` unchanged under
  [ADR 229](229-the-largest-functions-and-classes-may-shrink-and-may-not-grow.md)'s size ratchet.
  `ChaseRollTrial` draws the arm. `FlareRollTiming` holds the roll's settings, the trial and the chase test.
  The controller still presses and releases the key, and `_run_flare_roll` shrank from 71 lines to 48.

## Consequences

- In `short` rounds, a roll after a warning in a chase lasts at most 1.5 s instead of a median 4.9 s. The
  jet spends less time rolling while the missile closes. The trial measures whether that costs more
  survival than it gains in kills, and the arms are judged on score.
- The operator's 2026-11-16 order no longer holds in `short` rounds, for rolls begun in a chase only.
  `full` rounds and every other roll keep it.
- `Controller.is_flare_rolling()` is False once the key is up, though the wait goes on. A
  `flare_roll()` call during that wait returns False.
- Each round draws its arm, so both arms meet the same lobbies. Design 022 could not separate the opponents
  that sessions meet from the AIM-54 Phoenix's share of wingman's deaths, but the opponent mix cannot bias
  this comparison.

## Why

These are measured over the logs of 2026-12-12 to 18. The tables are in
[Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md), in its revision of
2026-12-13 (evening), "Resumed (2026-12-18)" and "Step 1 done".

- **The gap is what follows a warning in a chase.** Within 10 s of a missile warning in a chase, wingman
  died after 52% of 4,198 warnings and the operator after 29% of 313. Wingman holds targets as long as the
  operator, and longer, so time on target is not the gap.
- **The operator does not evade.** In the 4 s after a warning in a chase, they bank, burn and fire about
  as often as in a chase without one. What they add is a barrel roll in 33% of warnings (7% with no
  warning), about 1.4 s when they roll.
- **Wingman's roll is long.** It rolls on 77% of warnings in a chase. Over 5,396 rolls the hold was p25
  2.8 s, median 4.9 s, p75 7.3 s and p90 9.2 s, because a volley keeps it held (ADR 184). 22% of rolls
  ended in an emergency climb.
- **Wingman's own logs cannot settle it.** A death followed 50% of rolled warnings and 59% of unrolled
  ones. But the roll is refused in an emergency climb and in a takeover, so the unrolled warnings are no
  control. Only a randomized comparison can say what the roll's length costs.
- **This is not [ADR 163](163-the-missile-evade-flies-through-a-pursuit.md)'s evade.** That trial broke
  the chase to fly an evade until the warning went quiet, and it lost: 61% survival against 85% with
  [ADR 164](164-roll-right-through-the-flares.md)'s roll in both arms. Here the chase keeps steering, and
  only the roll's length changes.
- **Range does not split the 52%.** By the target's range at the warning it is 52% to 53% in every band.
  The Phoenix killed wingman in 18% of the deaths within 10 s, and the operator in under 3%.

## Validation

1. **It runs.** Every round logs `CHASEROLL TRIAL:`, and both arms are drawn. The stats files carry
   `chase_roll` tags. There are no `chase_roll_chase` or `chase_roll_note` suppressed errors.
2. **It caps.** In `short` rounds, every `CHASEROLL: a roll in a chase` is followed by `flare roll
   released (chase cap, 1.5s)` within a tick of the cap. No second roll starts before its wait's end line.
   In `full` rounds, the rolls in a chase hold a median near 4.9 s, as before (the shutdown line).
3. **The mechanism.** Deaths within 10 s of a warning in a chase, by arm, within sessions, with Design
   022's method (`death_time.py` and `reaction_to_incoming.py`).
4. **It pays.** After 100 or more rounds in each arm: score a round within sessions
   ([Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md)'s method,
   `scripts/trial-shares.py`), with no-card deaths a round beside it.

## Related

- [Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md): the gap after a warning
  in a chase, and this trial as its step 3.
- [ADR 164](164-roll-right-through-the-flares.md), [ADR 184](184-the-roll-holds-until-the-lock-warning-has-been-gone-2-s.md),
  [ADR 185](185-the-flare-roll-holds-the-roll-key-not-the-turn-key.md) and
  [ADR 193](193-the-chase-steers-through-the-flare-roll.md): the roll this trial shortens, and FR-011.
- [ADR 163](163-the-missile-evade-flies-through-a-pursuit.md): the evade that lost by breaking the chase.
- [ADR 235](235-every-per-round-trial-is-one-row-of-a-registry.md): the trial registry.
- [ADR 247](247-the-chase-aims-ahead-of-a-moving-target-with-every-weapon.md): the other trial that copies
  how the operator flies a chase, running at the same time with its own draw.
