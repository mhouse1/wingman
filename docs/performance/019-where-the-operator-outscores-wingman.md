# Performance 019 — Where the Operator Outscores Wingman

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-24 | 1.10.0          |

On VEDA the operator scores 650 to 760 points a round more than wingman, in every game mode. None of
the per-round trials of wingman's own switches has shown a gain in score. So better flying decisions
should come from copying what the operator does, one decision at a time, each flown as a per-round
trial. Control points come first: they are the only large difference with a clear rule.

This follows [Performance 014](014-rounds-the-operator-flies-score-twice-wingmans.md) and Phase 7 of
[Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md), on newer code and with
the score popups, which name what each point was for.

## 1. The gap, by game mode

Rounds flown by one pilot throughout (for the operator, 80% or more), 2026-12-15 to 12-23, from the
scoreboard. Intervals resample whole sessions.

| Mode | Operator | Wingman | Gap, 95% |
|---|---|---|---|
| Team Deathmatch | 1,194 (43 rounds) | 547 (703) | +647 (483 to 819) |
| Priority Target | 1,290 (10) | 629 (272) | +662 (346 to 1,021) |
| Air Superiority | 1,200 (24) | 438 (314) | +762 (533 to 960) |

In the same session and jet the gap is +760 (591 to 923), over 29 and 100 rounds. So neither the jet
nor the choice of session explains it.

What each gap is made of, from a fit of score on kills, assists and deaths in each mode:

| Part of the gap | Team Deathmatch | Priority Target | Air Superiority |
|---|---:|---:|---:|
| Kills | +439 | +148 | +426 |
| Assists | +24 | −20 | +61 |
| Deaths | +93 | +7 | +11 |
| Everything else | +91 | +527 | +264 |

In wingman's own mix of modes, kills are 55% of the gap and everything else is 33%. In Air Superiority
everything else is mostly control points. The Priority Target figure rests on 10 operator rounds.

## 2. Control points: wingman stops short of them, or passes too high

| Air Superiority | Operator | Wingman |
|---|---:|---:|
| Points captured a round | 2.6 | 0.28 |
| Rounds with a capture | 92% | 23% |
| First capture, median time into the round | 45 s | 142 s |

**Most of wingman's approaches never reach the point.** In 314 rounds it steered at a point's marker 625
times. Each approach ended in one of these ways:

| What ended it | Share |
|---|---:|
| The point was captured | 13% |
| The marker was lost, and the search or a target took over | 34% |
| The crash recovery took over | 17% |
| A target nearer than the point took over | 14% |
| Wingman was shot down or crashed | 8% |
| Terrain came between | 4% |
| The resupply took over | 4% |
| It passed within 300 m without a capture | 3% |
| Something else | 3% |

**Where wingman does pass over a point, it is usually too high.** These are the 112 passes, in 46
sessions, within 250 m of a point on the map soon after its red marker was in view, whatever had the
steering by then:

| Height over the point | Captured |
|---|---:|
| Under 100 m, or below it | 43 of 49 |
| 100 to 200 m | 8 of 13 |
| 200 to 300 m | 3 of 10 |
| Over 300 m | 0 of 40 |

The operator's 24 were a median 31 m over the point, and none was over 200 m. Wingman's 58 without a
capture were a median 520 m over it, and 40 of them over 300 m.

- **Height is from the point, not the ground.** Some points float and others lie under an overhang.
  Each point's place is where the bearings of its marker cross, and its height comes from the marker's
  angle to the horizon. That places 15 points on 7 maps, 60 to 260 m from where the capture popups put
  them.
- **The operator comes in level.** Six seconds before a capture they are about 1.4 km out, level with
  the point and flying level. After it they turn away with the bank key alone, at 15 degrees a second and
  without losing height.
- **The capture comes before the closest point.** In all 6 captures with a picture from the last 2 s
  before it, the score bar already showed the point in the team's color. In the 2 that show the change, it
  came 1 to 3 s before. The marker goes out a median 2.6 s before the closest point when the point was
  captured (22 passes) and 3.7 s before it when not (14).
- **Low passes are where wingman dies.** 20 of its 88 captures ended in a crash at the point itself.
- **Wingman looks for the enemy's points only.** A neutral one goes unseen, as B is for the first half
  minute of a round.
- **Holding points go to the team (inferred).** 128 of wingman's 241 rounds without a capture earned
  some. They are paid more often near a point (8% of moments under 750 m, 1% beyond 6 km) with no sharp
  limit. The white ring the score bar draws around a point goes with this pay, not with a capture: 146 of
  149 pictures within 5 s of a HOLDING popup show it on that point, and 11 of 43 at 15 to 20 s from one.

The fix of the off-screen pins ([Anomaly 027](../anomaly/027-the-resupply-pin-moved-out-and-the-search-went-blind.md),
2026-12-21) did not change the captures: 0.05 to 0.12 a minute before it, and 0.05 to 0.11 after.

*Corrected 2026-12-25.* The first version measured height above the ground, which blurred the effect. It
also said that wingman counts a point as done too early, because a marker last seen at 40 to 60 px was
almost never credited. Those are approaches broken off 1.5 to 3.4 km short.

## 3. Missile warnings: the largest gap in any decision, cause unknown

Within 12 s of a missile warning, wingman is shot down 41% of the time (6,283 cases) and the operator
19% (507). Both are warned about equally often. The gap holds in every mode and in every band of speed and height.

What each pilot does in the next 3 s explains little of it. The difference is 22 points (18 to 28), and
still 17 (10 to 23) after allowing for speed, height, a target in view, the turn, and the changes of
speed and height. So "turn harder" is not the rule. Two leads, neither tested:

- **The operator reacts first.** In 24% of warnings they had already dropped flares in the 4 s before
  wingman read the warning. In quiet flying they do that 1% of the time or less.
- **The operator rolls by hand in 52% of warnings**, against 7% in quiet flying.

## 4. What the trials have moved

Arm against arm within each VEDA session, sessions resampled, to 2026-12-24:

| Trial | Rounds an arm | Score a round, 95% |
|---|---|---|
| Resupply holdoff | 4,870 and 3,317 | +6 (−11 to +22) |
| Map warning | 3,020 and 4,382 | −21 (−40 to −3) |
| Start climb skipped | 2,952 and 1,314 | +6 (−22 to +30) |
| Golden-path follower | 2,227 and 2,164 | −9 (−29 to +13) |
| Overhang way out | 1,034 and 1,101 | +15 (−18 to +45) |
| Pull-out rock floor | 569 and 1,687 | −11 (−46 to +25) |
| Turn brake | 220 and 1,316 | −1 (−49 to +55) |
| Lead aim ([ADR 247](../adr/247-the-chase-aims-ahead-of-a-moving-target-with-every-weapon.md)) | 198 and 188 | +14 (−36 to +74) |
| Short chase roll ([ADR 250](../adr/250-in-half-the-rounds-a-flare-roll-begun-in-a-chase-lets-go-at-the-operators-length.md)) | 105 and 122 | −21 (−80 to +38) |

No switch has shown a gain. The last two copy the operator and still need more rounds. Three trials are
smaller. The escape into known-good air ([ADR 214](../adr/214-a-terrain-warning-flies-into-known-good-air.md))
was switched off after costing 88 points a round. The closing brake and the gun's lead ring show nothing
either way.

## 5. The order to work in

1. **Control points, as a per-round trial.** In half the Air Superiority rounds, fly down through the
   nearest point the team does not hold, and go round again until the game shows the capture. Built as
   [ADR 263](../adr/263-in-half-the-rounds-wingman-flies-low-through-a-control-point-until-it-is-captured.md),
   and on in half the rounds since 2026-12-25, once Impulse's power-profile test
   ([Performance 018](018-why-impulse-kills-half-as-often-as-veda.md), section 5) had been judged.
   Judge it first on captures a round, then on deaths, then on score. Matching the operator is worth
   at most about +260 a round in this mode, or +60 over all rounds. Showing +200 takes about 26 rounds
   an arm and +150 about 46. VEDA flies 31 to 54 such rounds a day.
2. **Warnings, by measurement first.** Find what the operator does differently before changing any
   flying. Reading the warning earlier is the first thing to test.
3. **Kills, through the pursuit path**, as the operator decided on 2026-12-14 (Design 022). Shot
   selection stays parked.

Not recommended now: more trials of existing switches (section 4), or learning stick inputs. The
recordings hold about 7 hours of the operator's flying, which is little to learn from (a judgement).

## 6. How it was measured, and its limits

- 107 VEDA logs with score popups: 6.7 hours flown by the operator and 96.6 by wingman. The scripts are
  in `test_screenshots/demonstrations/tools/pilot_gap/` on VEDA, untracked.
- Section 2's captures are `CAPTURED` popups within 7 s of a pass. A point's height is good to about
  100 m, so the bands around 200 m are softer than they look.
- The popup reader ([ADR 238](../adr/238-the-score-popup-is-read-as-events-in-shadow.md)) misses some
  events, for both pilots. Section 1 uses only the scoreboard.
- These are comparisons, not trials. They show where to look, and only a per-round trial shows a gain.
