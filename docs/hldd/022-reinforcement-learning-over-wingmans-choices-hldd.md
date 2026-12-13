# Design 022 — Reinforcement Learning Over Wingman's Choices

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-11-29 | 1.9.5           |

Operator, 2026-11-29: "create an HLDD doc for implementing RL". This came after asking whether
[Design 017](017-terrain-map-from-flight-footage-hldd.md) had become reinforcement learning, and whether RL
should come after Design 017's refinement.

## Revision (2026-12-13, version 1.10.0): the target is the operator's score

Operator, 2026-12-13: "the grafana dashboard shows flights with 'manual takeover' averages about 1000
score per round while wingman is at around 500, the goal is to bring wingman performance to better than
human level". Measured in [Performance 014](../performance/014-rounds-the-operator-flies-score-twice-wingmans.md):

- **The gap is real** (measured). Rounds with a takeover score 1,033 a round, and wingman alone scores 445.
  Since 2026-12-01 the figures are 982 and 548. Within the 171 sessions that had both kinds of round,
  the operator's rounds scored 529 more, and more in 154 of them. The gap holds in every jet. The
  operator flies a median 96% of a taken-over round, so the Grafana takeover line is close to a
  human-only line.
- **It is kills and objectives, not survival** (measured). The operator dies as often as wingman (3.28
  deaths a round against 3.50) and kills twice as often (4.54 against 2.30). By a fit of score on kills,
  assists and deaths (R² 0.85), kills are 351 points of the 588 gap. Another 192 points lie outside kills,
  deaths and assists (inferred: objective points).
- **The operator fires as often, hits more, uses the gun more, and flies faster and lower** (measured,
  2026-12-04 on). Both fire 3.3 missiles a minute, but the operator kills 0.99 a minute against 0.52.
  The operator raises gun heat three times as often, and flies at a median 967 KPH and 898 m against
  wingman's 685 KPH and 1,770 m, with the same afterburner use.
- **Today's trials cannot close it** (inferred). Every per-round trial measured so far moves score by
  tens of points a round, and the five adaptive ones gain about 20 together (revision of 2026-12-12).
  The gap is about 550. Choosing better between the arms wingman already has does not reach the
  operator.

What changes in this design:

1. **A goal above the others** (Goals, item 0): wingman's score per round, within sessions, above that of
   the rounds the operator flies.
2. **The arms must reach how the jet is flown.** Each measured difference from the operator becomes a
   per-round trial whose new arm copies the operator, judged on score within sessions with Phase 5's
   machinery: one ADR per trial. The arms stay discrete, such as a launch rule, a cruise height band,
   a speed band or a gun rule. This needs no learned stick inputs, so the "no learning to fly" non-goal
   stands for now (open question 7).
3. **Measure the operator before copying them** (Phase 7). [Research 020](../research/020-the-operators-flying-as-the-terrain-reference.md)
   recommended recording every takeover as a demonstration. It was never built. Wingman logs the target
   through a takeover but not the operator's keys, so it cannot yet say what the operator fires at. The
   first build records the operator's keys and buttons with the FSM state during each takeover, into a
   folder the capture budget does not prune. The first analysis sets the operator's launch conditions
   (range, aim error, aspect) against wingman's, since kills are the largest part of the gap.
4. **Order by size of the gap.** First missile launches (kills, 351 points). Then low flight and
   objectives (192). Then the gun.


Operator, 2026-12-12: "develop hldd22, make architectural changes if necessary".

- **The architecture had three copies of the trial list** (measured). They were the stats tracker's tag
  table, `trial-shares.py`'s `TRIALS`, and four hand-written share blocks in `main`. The turn brake
  (operator, 2026-11-21, share 0.5) was missing from the tag table. It drew its arm every round, and none
  of the 373 rounds in the last 30 stats files recorded it.
  [ADR 235](../adr/235-every-per-round-trial-is-one-row-of-a-registry.md) makes `TRIAL_SPECS` in
  `wingman/round_trial.py` the one list. Every consumer reads it, and a test fails on an arm event with no
  row. Behaviour does not change.
- **The turn brake, backfilled from its log lines** (measured,
  [Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md)): over 1,461
  rounds in 90 sessions, `brake` scored 25.2 a round less than `control` within sessions (95% interval
  −59.3 to +9.2, P(brake scores more) 0.072). It had 0.078 fewer no-card deaths a round. It is the fourth
  trial where the arm that crashes less scores less. It is Phase 5's fifth trial,
  [ADR 236](../adr/236-the-turn-brake-share-moves-on-score-from-its-backfilled-rounds.md), from 23:49, after
  the first tagged session (30 of 30 rounds tagged). A trial adaptive from one tagged session would have
  P exactly 0 or 1, so ADR 236 counts the earlier rounds by their draw lines.
- **Context by jet does not help the per-round trials** (measured over 485 sessions, 7,925 scored rounds).
  - The jet changes within 159 of 455 sessions. Within sessions and jets, the score's SD is 318, against
    334 within sessions alone: a 9% cut in variance.
  - No trial's effect differs by jet. Heterogeneity p is 0.14 (ADR 172, 25 jets), 0.73 (ADR 174, 26
    jets), 0.30 (ADR 204, 17 jets) and 0.85 (ADR 205, 11 jets).
  - Shares by jet would split the data for no measured gain. Phase 6 stays a golden-path phase only.
- **What Phase 5 has gained so far** (inferred from the within-session estimates, all 485 sessions). At the
  shares written 2026-12-12 17:59, the four adaptive trials score about 20.6 a round more than all four at
  0.5 would (95% interval −2.4 to +43.5, sessions resampled jointly). The map warning gives 8.6 of that,
  the holdoff 6.1, the rock floor 3.0 and the start climb 2.9. The figure leans high, because the shares
  moved toward the arms these same estimates favour.

## Revision (2026-12-10, version 1.10.0): ADR 214's verdict is in, so ADR 174 is next

- **ADR 214's escape is off, by its Validation 5** (Performance 012). Over 13 sessions (276 rounds) it
  scored 88 a round less than its control within sessions (p 0.022). Its crash advantage had shrunk
  to 0.18 a round (p 0.135).
- **Three terrain trials, one pattern** (measured, Performance 013). In each, the arm that crashes
  less scores less:
  - ADR 172: the `override` arm crashes less.
  - ADR 174: the `map` arm crashes less, and P(map scores more) is 0.021 over 333 sessions.
  - ADR 214: the `escape` arm crashes less.
- **Why, inferred:** a manoeuvre that keeps the aircraft off the ground also keeps it off its target.
  ADR 214's evidence prices a death at about 41 points and a kill at about 143. So 0.34 fewer kills a
  round outweigh 0.18 fewer crashes. Crashes alone would have picked the losing arm three times.
- **ADR 174 is unblocked.** Its share can move on score by its own ADR, as ADR 221 does for ADR 172.
  That ADR is [ADR 223](../adr/223-the-map-warning-trial-moves-its-share-on-score.md) (2026-12-10), Phase 5's third trial;
  the dry run moves the map arm's share 0.50 to 0.40 (P(map scores more) 0.018 over 332 sessions).
  One share moves at a time, and ADR 172's has reached its target: 0.933, equal to its P.

## Revision (2026-12-09, version 1.10.0): score per round, compared within sessions, can be a trial's outcome

- **What was measured** ([Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md),
  over every session stats file). In two of the four per-round trials, crashes and score point opposite
  ways:
  - [ADR 172](../adr/172-agreeing-terrain-warnings-leave-the-resupply-run-in-half-the-rounds.md)'s
    resupply holdoff crashes 9% more a round than its `override` arm. It also scores 14 more a round (47
    in December), over 356 sessions.
  - [ADR 174](../adr/174-the-map-warning-starts-the-emergency-climb-in-half-the-rounds.md)'s map warning
    crashes 6% less than its `control` arm and scores 21 less.
  - A share moved by crashes alone would send both trials toward the arm that scores less.
  - ADR 204's start climb agrees on both outcomes, so [ADR 211](../adr/211-the-start-climb-trial-moves-its-own-share.md)
    keeps crashes as its outcome.
- **What changes.**
  - The rule "never score per round" (Non-goals, and Phase 5 below) came from score's noise. Score has an
    SD of about 200 a round and swings between sessions on unchanged code
    ([Design 018](018-score-per-round-in-grafana-hldd.md)).
  - Comparing the arms within sessions takes out the swings between sessions. A trial with thousands of
    rounds then resolves differences of 15 to 50 a round. ADR 172's 6,093 rounds put the chance that its
    holdoff scores more at 0.939.
  - So score per round, compared within sessions, can be a per-round trial's outcome. It is also the
    measure the operator judges wingman by.
- **The second Phase 5 trial** is ADR 172's holdoff, on score
  ([ADR 221](../adr/221-the-resupply-holdoff-trial-moves-its-share-on-score.md)).
- **ADR 174 is next, after ADR 214's verdict.** ADR 214 Validation 3 compares within ADR 174's draw, so
  ADR 174's share must stay at 0.5 until then.
- **Still out: score as the golden-path bandit's reward** (Phases 1 to 3). Its decisions are parts of a
  round, and a round's score cannot be split among them.

## Revision (2026-12-08, version 1.10.0): the golden-path decision point is blocked

Both golden-path followers lost their trials after this design was written. Phases 1 to 3 and 6 are blocked,
and the per-round trials (Phases 4 and 5) become the first use.

- **ADR 205** ([Verdict](../adr/205-fly-resupply-runs-onto-the-best-golden-path-as-a-trial.md), 2026-11-30):
  once the follower really moved the jet, re-arms fell to 11 in 111 follow rounds against 23 in 99 control
  rounds (p 0.034, rounds permuted within sessions). The follow arm went off.
- **ADR 206** ([Verdict](../adr/206-follow-a-golden-path-only-when-it-is-on-the-way.md), 2026-12-04): its
  replacement, which followed a path only when it was on the way, re-armed 49 times in 111 rounds against
  79 in 107 (-0.30 a round, p 0.012). In runs a golden path engaged it was 24 against 62 (p < 0.001), and
  crashes per resupply run were 35% against 24%. Golden paths went off (`follow_paths: false`). The ring
  return went off on 2026-12-06 by the same rule (`ring_return: false`).
- **What that does to this design.** Phases 1 to 3 choose which side's golden path to fly. Two trials say
  flying a golden path costs re-arms, whichever path was taken. A bandit there would mostly learn that
  `seek` wins and spend its floor share proving it. The design below for that decision point is kept as
  written, in case a later follower passes its own trial. It is not built until one does.
- **What the verdicts show for Phase 5.** Each follower ran at a fixed share of 0.5 for days while it lost
  re-arms, until a person applied the "p under 0.05, the arm goes off" rule. An adaptive share would have
  moved rounds off the losing arm as the evidence came in. That is the case for Phases 4 and 5, and they are
  next.

## Summary

Wingman already measures what its choices are worth. Design 017 scores every side of every resupply ring by
its chance of a clean re-arm, and ten per-round trial draws compare arms. Nothing feeds those measurements
back into what wingman does, except a person reading them and editing a share or an ADR. This design closes
that loop for **choices**, not for flying:

- **What learns.** Which of a few discrete options to take at a decision point, from the outcomes of past
  decisions. The method is Thompson sampling (a multi-armed bandit).
- **First use: the per-round trials.** Their arm is drawn at a fixed share today. They get one shared
  class (Phase 4), then an optional adaptive share, one ADR per trial (Phase 5).
- **Blocked use: the golden-path follower.** When the follower would engage a ring
  ([ADR 205](../adr/205-fly-resupply-runs-onto-the-best-golden-path-as-a-trial.md) D2), it would draw one
  arm: the marker seek, or the golden path into one side of the ring. Blocked by the 2026-12-08 revision
  above.
- **Learning happens offline.** It runs after the session. Wingman reads probabilities and draws from them.
  Nothing is learned in flight.

## Status

| Part | State |
|---|---|
| Gate: a golden-path follower passes its trial | Failed twice. ADR 205 cost re-arms once it moved the jet (p 0.034), and ADR 206 did too (p 0.012). Golden paths are off (`follow_paths: false`) |
| Decisions logged with their probability | Fixed-share trials only: the share is the probability. Not logged per decision |
| Arm probabilities in the golden file (Phase 1) | Blocked |
| Shadow draws (Phase 2) | Blocked |
| Flown bandit (Phase 3) | Blocked |
| Shared round-trial class (Phase 4) | Built 2026-12-08: `wingman/round_trial.py`. The eight classes inherit `RoundTrial`, the two inline draws call its `draw`, and each trial reports its arm's `probability`. `tests/test_round_trial.py` checks each trial draws the same sequence as before and fails on a new copied draw. No log line changed |
| Adaptive trial shares (Phase 5) | Four trials, each by its own ADR. `scripts/trial-shares.py` runs after each session and writes `test_screenshots/trials/<trial>.json`, which only a live run reads (`round_trial.p_first_better`, `p_first_higher`, `next_share`, `read_share`). Shares as of 2026-12-10 23:05:<br>- [ADR 211](../adr/211-the-start-climb-trial-moves-its-own-share.md), ADR 204's start climb, on crashes per round, from 2026-12-08: `skip` at 0.95, the ceiling (P 0.954 over 171 sessions).<br>- [ADR 221](../adr/221-the-resupply-holdoff-trial-moves-its-share-on-score.md), ADR 172's resupply holdoff, on score per round, from 2026-12-09 18:27: `holdoff` at 0.94, its target, since the share equals P (0.936 over 370 sessions).<br>- [ADR 223](../adr/223-the-map-warning-trial-moves-its-share-on-score.md), ADR 174's map warning, on score per round, from 2026-12-10 08:53: `map` at 0.05, the floor, from 22:32 (P 0.019 over 339 sessions).<br>- [ADR 231](../adr/231-the-pull-out-rock-trial-moves-its-share-on-score.md), ADR 222's rock floor, on score per round, from the first session after 2026-12-11: `rock` at 0.5, and the dry run moves it to 0.40 (P 0.215 over 11 sessions).<br>The first three shares had stopped moving, so ADR 231's is the one that moves.<br>- [ADR 236](../adr/236-the-turn-brake-share-moves-on-score-from-its-backfilled-rounds.md) (2026-12-12), the turn brake, on score per round, from the first session after 23:49. Its rounds before ADR 235 count by their draw lines (`scripts/trial-backfill.py`); the dry run moves `brake` 0.50 to 0.40 (P 0.072 over 88 sessions). ADR 231's rock share had reached its target (0.362, P 0.362). Session-by-session history: [Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md) |
| Per-round trials on the shared class, fixed share | [ADR 222](../adr/222-in-half-the-rounds-the-chase-hold-bypass-measures-the-pull-out-from-the-rock.md) (2026-12-10): in `rock` rounds the chase-hold bypass measures the pull-out from the rock (share 0.5, `pullout_floor` tag). First flown from 01:37:58. D2 was amended from 02:44:51 so that a fix inside the rock gives no rock. **Validation 3 read on 2026-12-10 at 23:20** (Performance 013): over the amended sessions (78 `rock` rounds, 98 `fixed`), `rock` breaks the hold 0.73 times a round against 0.30. It scores 15 a round less within sessions (P(rock scores more) 0.36) and crashes 1.21 times as often (P(rock crashes less) 0.14). No arm wins. Both outcomes lean against the rock floor. Its share follows score from [ADR 231](../adr/231-the-pull-out-rock-trial-moves-its-share-on-score.md) (2026-12-11) |
| Trial registry | Built 2026-12-12 ([ADR 235](../adr/235-every-per-round-trial-is-one-row-of-a-registry.md)): `TRIAL_SPECS` in `wingman/round_trial.py`, one row per per-round trial (12, the turn brake's added). The stats tracker's tag table, `trial-shares.py` and the live run's share files read it. `tests/test_round_trial.py` fails on an arm event with no row |
| Context by jet (Phase 6) | Blocked: it splits Phase 3's posteriors. For the per-round trials, measured not to help (revision of 2026-12-12) |
| Operator benchmark (Goal 0) | Measured 2026-12-13 ([Performance 014](../performance/014-rounds-the-operator-flies-score-twice-wingmans.md)): takeover rounds 1,033 a round, wingman 445; within sessions 529 below |
| Operator demonstrations (Phase 7) | Recording built 2026-12-13 ([ADR 237](../adr/237-every-takeover-records-the-operators-keys.md)): `wingman/takeover_record.py` writes the operator's keys and buttons through each takeover to `test_screenshots/demonstrations/<session>/input.csv`. On from the operator's `make r2` session (acct2) started 06:34:19. Wingman logs no kill as it happens, only the scoreboard's count a round, so [ADR 238](../adr/238-the-score-popup-is-read-as-events-in-shadow.md) (2026-12-13, shadow) reads the game's score popup as time-stamped events (`SCOREPOP:` steps: `DESTROYED`, `CAPTURED`, `HOLDING`, `DEFENDED`). Its first version read only the line under the total. A kill's popup stacks bonus lines (`KILL STREAK x2`, `Savior`) over `DESTROYED`, so it named 2 of a round's 7 kills (08:26 session). The second reads the whole stack and saves each step's crop. Its first live round (09:01) read an enemy's `F-14` label and the end-of-round scoreboard as steps, so the third takes the total and its lines only where the popup puts them, and reads all six of those crops right. Next: once its kills match the scoreboard, the launches before each `DESTROYED`, the operator's against wingman's |

## Why

- **The side of the ring matters, and greedy choice locks in early luck.** Runs from the best known side of
  their ring re-armed cleanly 41% of the time against 24% from other sides. Within each ring that is z 2.83,
  about 9 more clean re-arms per 100 runs (Design 017, "Phase 5a", measured over 737 runs). The follower
  always takes the top score. A side with three runs and one unlucky crash is never tried again, and a side
  never flown has no score of its own.
- **A fixed trial keeps paying for its worse arm.** A trial at share 0.5 spends half its rounds on the
  losing arm until someone reads the result and edits the config. ADR 206's follow arm ran 111 rounds at
  -0.30 re-arms a round before its verdict (measured), about 33 re-arms lost (inferred). The same
  per-round draw is copied into eight classes (`agreement_trial`, `lead_ring`, `closing_brake`,
  `evade_trial`, `start_climb`, `turn_brake`, `golden_follow`, `pursuit_hold`) and two inline draws:
  `TerrainService` (`trial_share`) and ADR 171's mission draw in `Controller` (`acs_share`).
- **The measuring half is built.** The run outcomes (`run_outcome` in `scripts/airspace-record.py`), the
  layered scores (`side_scores` in `scripts/airspace-golden.py`), held-out checks (`airspace-gain.py`) and
  the round tags (`MissionStatsTracker._tag_round`) are already there. Only the acting half is missing.
- **Why no more than this.** There is no simulator. The tick is 1.5 s. Score per round has an SD of about
  200 and swings that much between sessions on unchanged code. Only about a third of resupply runs reach a
  ring (ADR 205). Learning control inputs from outcomes would need far more episodes than live play
  produces (inferred). A bandit over a handful of options is the most RL these data can feed.

## Goals

0. Wingman scores more per round than the operator (operator, 2026-12-13). Measured as the within-session
   difference between wingman's own rounds and the rounds with a takeover: 529 below on 2026-12-13
   ([Performance 014](../performance/014-rounds-the-operator-flies-score-twice-wingmans.md)). The Grafana
   Score per round panel draws both lines. The goals below serve this one.
1. At each decision point with arms, wingman picks by Thompson sampling, from posteriors built on that
   point's own past outcomes.
2. Every randomized decision logs the probability it was taken with. Any arm's value, and any fixed
   policy's, can then be estimated afterwards without bias (inverse propensity weighting), from the
   bandit's own data. Two limits: an arm the safety rule set to 0 has no estimate while it is out, and
   the variance must be taken within each session's fixed probabilities ("Evaluation" below).
3. Safety outranks learning. Terrain and time-to-ground emergencies, climbs and the flare roll still
   outrank the follower (ADR 205 D2). An arm that crashes more than the marker seek is taken out of the draw.
4. Learning happens in the after-session rebuild, never in flight.
5. Each phase is checked offline against recorded runs before it flies, as Design 017's phases are.

## Non-goals

- **No learning to fly.** Design 017's non-goal stands: no learned stick, roll or pitch inputs.
- **No neural networks, no deep RL, no new dependencies.** The standard library's `random` is enough.
- **No simulator.** Design 020's meshes give the terrain, not the flight model.
- **No learning in flight.** Wingman reads the golden file and checks it for a rebuild once a minute, as now.
- **No tuning of continuous gains** (`kp`, `entry_m`, `capture_m`). See open question 3.
- **Score per round is never a reward for decisions inside a round** (Phases 1 to 3). It is too noisy
  ([Design 018](018-score-per-round-in-grafana-hldd.md)), and a round's score cannot be split among its
  decisions. A per-round trial may use it, compared within sessions (revision of 2026-12-09).
- **No choosing the ring.** Phase 5a found no gain from choosing the ring by score (26% against 28%).

## Terms

| Term | Meaning |
|---|---|
| Decision | One draw at a decision point: here, the follower's first engage at a ring in one resupply run |
| Arm | One option at a decision: `seek`, or the golden path into one side of the ring |
| Outcome | What followed the decision: a clean re-arm, a crash or a kill |
| Posterior | Each arm's Beta distribution over its chance of a clean outcome |
| Propensity | The probability the drawn arm had when it was drawn |

## Design

```mermaid
graph LR
    F[Resupply runs in battle] --> L[Session log]
    L --> RB[After session rebuild]
    RB --> PO[Posterior per ring and arm]
    PO --> SR[Safety rule]
    SR --> TP[Arm probabilities in the golden file]
    TP --> D[Follower draws an arm at engage]
    D --> F
    L --> EV[Offline evaluation by propensity]
```

In words: each session's log carries every decision and its outcome. The after-session rebuild turns them
into a posterior for each arm at each ring. It applies the safety rule and writes each arm's probability
into the golden file. Next session, the follower draws from those probabilities and logs the draw. The
same logs feed an offline evaluation that weights each decision by its propensity.

### The decision

The follower engages when it does today: ADR 205 D2's conditions are unchanged, except the heading check
below. At its first engage at a ring in a resupply run, it makes one decision for that run and that ring.

- **Arms.** `seek` (the marker seek, today's control arm), plus one arm for each side of the ring that has a
  golden path. A side's path is its best one: pinned first, then by score, as the golden file is sorted.
- **Few arms.** At most `max_arms` (3, counting `seek`; a starting value). Fewer arms learn faster ("Sample
  budget" below). The sides that get in are chosen by the 90th percentile of their posterior, not its mean,
  so a side with little evidence can still enter. A pinned path's side is always an arm.
- **The heading check is per arm.** Today the follower does not engage when the aircraft already heads on
  the best path's side ([golden_follow.py](../../wingman/golden_follow.py), `step`). Here a side the
  aircraft already heads on is left out of this decision's arms, and the rest stay. With no side arm left,
  there is no decision. Without this, a drawn side that matches the heading would fly as `seek` while the
  log says otherwise, and its probability would be wrong.
- **The draw.** Wingman draws an arm from the probabilities the rebuild wrote for this ring. It does no
  sampling of its own. Drawing from Thompson's probabilities is the same as Thompson sampling while the
  posteriors stay fixed, and in flight they do. Because the heading check can remove one side, the rebuild
  writes a set of probabilities for the full arm set and one for each set with one side removed: Thompson
  over a smaller set is not the full set renormalized. The tick costs a lookup and one `random()` call.
- **Held for the run.** The drawn arm is kept until the run ends. When the follower releases, for any of
  ADR 205's reasons, and engages the same ring again in the same run, it takes the same arm without a new
  draw. ADR 205 logged 5 of 17 releases as ring changes, so a draw at every engage would give one approach
  several arms and one outcome. The release "the best path changed" becomes "the drawn path left the
  golden file".
- **Another ring in the same run.** It gets a decision of its own. The run's outcome counts only for the
  run's last decision, the ring it was heading for when it ended. Earlier decisions in the run are logged
  and not counted. Phase 2 counts how often that happens.
- **`seek`.** The follower steers nothing and logs what it would have steered, as on today's control rounds.

One line a decision:

```
GOLDENBANDIT: map=STONE FOREST ring=0 arm=SW path=#3 p=0.41 arms=seek:0.24,SW:0.41,W:0.35 build=2026-11-29T06:10
```

`build` names the golden file the probabilities came from, so an offline pass can tie each decision to
the posterior it was drawn from.

### The outcome

**The outcome counts from the decision, not from arriving near the ring.** The arm acts from the engage,
up to `follow_start_m` (4 km) out. Design 017's side scores count a run once its track comes within
`SITE_REACH_M` (1.5 km) of a ring site ([airspace-golden.py](../../scripts/airspace-golden.py),
`runs_from_entries`), with the run's whole outcome. So they hold the crashes inside 1.5 km, and miss
those on the leg from 4 km in to 1.5 km. Phase 5b counted 37 runs that died farther than 1.5 km from the
ring they were heading for. An arm that leads into those must carry them.

| What followed the decision | Counts as | Weight |
|---|---|---|
| Re-armed, no death within 30 s | clean | 1 |
| Crashed before re-arming, or within 30 s after | not clean | 1 |
| Killed before re-arming, or within 30 s after | not clean | 0.5 (as `KILLED_WEIGHT`) |
| The round ended, or the operator took over | not counted (censored) | - |

- **Intent to treat.** A decision keeps its outcome whatever the follower did after it: a release, a
  compass hold or a yield to a climb. Letting go is part of what the arm does.
- The run's end and its outcome come from `run_outcome`, the record's own rule.

### The posterior

- **Per arena key, ring site and arm.** It is keyed by the record's arena key, as the golden file is
  (`wingman.airspace.arena_keys`).
- **Prior, measured over the same window as the outcome.** Each prior is worth `PRIOR_RUNS` (4) runs.
  - `seek`: the outcomes of ADR 205's control stretches at the ring, from their engage line, one per run
    and ring. They are pulled toward the arena's control rate by `PRIOR_RUNS`, as `side_scores` layers.
  - The best side: the outcomes of ADR 205's follow stretches at the ring, the same way, where there are
    any.
  - Any other side, or a side with no follow stretch: its Design 017 score. That score is optimistic by
    the leg from 4 km to 1.5 km. Phase 1 measures how much, by comparing control stretches' outcomes with
    the side scores of the sides they arrived on, and takes the gap off.
  - So the bandit starts near where the greedy follower stands, and the evidence from before decisions were
    logged still counts.
- **Discount.** A decision's weight halves every `half_life_days` (14, a starting value). The jet changes
  between sessions (ADR 205 D4), and a game update can change a map. A new content build also starts the
  decision counts again, as the record is keyed by build.
- **Probabilities.** The rebuild draws 20,000 samples from the posteriors at each ring, with a seed taken
  from the logs it read, so the same logs give the same file. It counts how often each arm is the highest.
  Each arm then gets at least `floor` (0.05, a starting value): `p = floor + (1 - K x floor) x p_thompson`
  for `K` live arms. Live means not dropped by the safety rule and not removed by the heading check. The
  floor keeps every live arm in the data and caps the evaluation weights at `1 / floor`.

### The safety rule

**Safety rests mostly on the prior and the small floor.** An arm the prior rates badly gets about the
floor's share of draws, so it flies seldom. Two rules take an arm out of the draw. Each sets its
probability to 0, with no floor. The rebuild prints which arms it dropped and why. `seek` is never
dropped. If every side arm is dropped at a ring, the follower leaves that ring alone, as it does a ring
without a path.

- **The fast rule.** A side arm with 3 crashes in its first 5 decisions at a ring is dropped (starting
  values). It stays out until the next content build, or until the operator clears it.
- **The slow rule.** A side arm whose crash share (crashes only, not kills) exceeds `seek`'s by
  `crash_margin` (0.10, a starting value), with posterior probability 0.9 or more, is dropped. This rule
  is slow. At the 0.05 floor a trailing arm gets about one decision in 20 hours of play (inferred from the
  sample budget), so it can take months to trip. It is the long-run check, not the guard.

ADR 205's follow arm crashed on 15 of 50 runs against 9 of 45 on control (Fisher p 0.35, to 2026-11-29
00:58). Whether either rule would trip at any one ring is not computed. Phase 1 computes it.

### Evaluation

- **Every decision has a known probability.** So the clean-outcome rate of any one arm, or of a fixed
  policy such as "always the best side", is estimated from the bandit's own decisions by inverse propensity
  weighting. No control arm has to be held back.
- **The probabilities change between sessions.** The bandit chooses them from earlier outcomes, so the
  usual variance formulas for propensity weighting do not hold across sessions. Within one session they are
  fixed. Each session is estimated on its own, and the sessions are combined by their decision counts.
- **Decisions in one round are not independent.** They share a jet, a lobby and a life. Within a session,
  standard errors are clustered by round.
- **The verdict.** Clean outcomes per decision under the bandit, against the weighted estimates for `seek`
  alone and for the greedy best side. Crashes per decision are read first, as ADR 205 Validation 2 does.
- `scripts/airspace-shadow.py` gains a `--bandit` table, beside `--by-arm`.

### The per-round trials (Phases 4 and 5)

- **One class first.** `wingman/round_trial.py` holds the draw the eight classes and the two inline draws
  copy: the share, the seeded `random.Random`, the arm, the round count, and a log of the arm and its
  probability. Each trial keeps its own arm names and wiring. This step changes no behaviour.
- **Then an adaptive share, one trial at a time, each by its own ADR.** The trial's config gains
  `allocation: fixed` (the default) or `thompson`. The share stays inside `[floor, 1 - floor]`.
- **Only for a trial with a clean outcome counted per round or per event.** Examples: re-arms per round
  (the outcome ADR 205 and 206 were judged on), terrain deaths per life (ADR 204's start climb) or crashes
  per run. Score per round counts too, compared within sessions, where crashes and score disagree
  (revision of 2026-12-09, ADR 221).
- **Judged by rounds within sessions.** The arm is drawn per round, and runs within a round cluster: a
  run-level test read z +2.27 over a period with no change. A count per round (re-arms) takes a Gamma
  posterior on its rate; a share per event (a crash per run) takes a Beta. The share is set once per
  session, so each session's propensities are fixed, as "Evaluation" requires. How far it moves follows
  the rounds the new sessions flew, not their count: ADR 211 first stepped once per session, and a
  session stopped after 4 rounds moved the share as far as a 30-round one.
- **The first trial** is ADR 204's start climb, judged on crashes per round
  ([ADR 211](../adr/211-the-start-climb-trial-moves-its-own-share.md), operator's choice, 2026-12-08). The
  ring descent named here first ([ADR 210](../adr/210-an-empty-rack-search-comes-down-to-the-rings-height.md))
  has been off since 2026-12-07 09:17, by its Validation 4.
- **The second** is ADR 172's resupply holdoff, judged on score per round within sessions
  ([ADR 221](../adr/221-the-resupply-holdoff-trial-moves-its-share-on-score.md), 2026-12-09). Its
  holdoff arm crashes more and scores more. ADR 174's map warning follows after ADR 214's verdict. That verdict came on 2026-12-10: ADR 214 is off.
- The after-session step writes the shares to an untracked file, `test_screenshots/trials/<trial>.json`
  (ADR 211; open question 4). Tests and replay runs read the shipped default, so `config.yaml` never holds
  learned state (CR-018-16).
- **A new per-round trial starts on the shared class with a fixed share**, as ADR 222 did (2026-12-10). It
  is judged on score within sessions, with crash deaths beside it, and is made adaptive only by a later ADR.
- **An arm takes a perception value on its producer's terms.** If the producer will not act on a reading,
  the arm does not act on it either. The terrain service never warns from a fix that puts the aircraft
  inside the rock. ADR 222's first version still read a rock from such fixes. They were 1.5% of the
  readings under the chase hold but 23% of those where its rock floor broke the hold, and the first live
  break was one. An arm that adds breaks on bad readings loses on score for a reason that has nothing to
  do with its idea. Before a trial flies, count how often its condition holds on readings the producer
  rejects.

### Context by jet (Phase 6)

The jet moves score by 2x or more and sets how often a session re-arms (ADR 205 D4). Once Phase 3 has enough
decisions, the posteriors split by jet (`JET NAME:`). Each jet's posterior is pulled toward the all-jet one
by `PRIOR_RUNS`, the same layering `side_scores` uses. This is a contextual bandit by stratification. It
is not a model.

### Where it lives

| Piece | File | State |
|---|---|---|
| Thompson probabilities, the floor, the safety rule (pure, standard library) | `wingman/bandit.py` | New |
| Decision outcomes from `GOLDENBANDIT:` lines, posteriors, the `arms` block per ring site | `scripts/airspace-golden.py` | Extended |
| The draw at engage, the per-arm heading check, the line, the arm held for the run | `wingman/golden_follow.py` | Extended |
| Decisions per arm in the round record, in place of the per-round `golden_follow` tag (`_tag_round`) | `wingman/mission_stats.py` | Extended |
| Reading the `arms` block | `wingman/golden_path.py` | Extended |
| The evaluation table | `scripts/airspace-shadow.py` | Extended |
| The shared trial class and the trial registry (ADR 235) | `wingman/round_trial.py` | Built |
| `terrain_service.golden_paths.bandit`: `enabled` (false), `floor`, `max_arms`, `half_life_days`, `crash_margin` | `wingman/config_schema.py` | New leaves, defaults declared once |

## Sample budget

The bandit learns slowly. That is the main reason to keep the arms few.

- **Engage rate.** ADR 205's stretch table counts 95 stretches (47 control, 48 follow) in about 13 h of
  sessions from 2026-11-28 11:32 to 11-29 02:40. That is about 7 an hour (inferred). One run can engage
  more than once, and a run makes one decision per ring, so decisions are somewhat fewer.
- **Spread.** Stone Forest gave 18 of Phase 5b's 25 arrivals. It has five ring sites, and three carry 190
  of its 231 runs (Design 017). At about 40% of decisions on Stone Forest, over its three busy sites with
  three arms each, one arm at one site would see about 0.3 decisions an hour if the draws were even
  (inferred; the spread over sites is assumed).
- **The draws are not even.** Thompson with a prior near the greedy choice gives the trailing arms perhaps
  10 to 20% of the draws (assumed), not a third each.
- **When it moves.** With a prior worth 4 runs, an arm's probability moves on its own evidence after about
  10 decisions. For the leading arm at a busy Stone Forest site that is about 30 to 40 hours of play. For a
  trailing arm it is 2 to 3 times that, and much longer on the other arenas (inferred).
- **So the prior does most of the work for a long time.** The first sessions fly close to the greedy
  follower, with the floor spread over the other arms. That is safe, and it is why the bandit is unlikely
  to show a gain over greedy within weeks. Its value is that it keeps learning after nobody is reading the
  tables.

## Phases

```mermaid
graph TD
    P4[Phase 4 shared round trial] --> P5[Phase 5 adaptive trial shares]
    P7[Phase 7 operator demonstrations] --> P5
    G[A golden path follower passes its trial] --> P1[Phase 1 offline probabilities]
    P1 --> P2[Phase 2 shadow draws]
    P2 --> P3[Phase 3 flown bandit]
    P3 --> P6[Phase 6 context by jet]
```

Phases 4 and 5 come first. Phases 1, 2, 3 and 6 wait for a golden-path follower that passes its own trial
(revision of 2026-12-08).

| Phase | What | Starts after | Validation |
|---|---|---|---|
| 4 | `round_trial.py`, no change in behaviour | Now: next | The suite passes. Trial log lines and round tags are unchanged |
| 5 | Adaptive share, one trial and one ADR at a time | 4, and a trial with a clean outcome per round or per event | The trial's ADR names its outcome and checks it by rounds within sessions, weighted by propensity |
| 1 | Offline. `bandit.py`, and the rebuild writes `arms` per ring site. No wingman change | Blocked: a follower passes its trial | Probabilities sum to 1 and the floor holds. The same logs give the same file. A replay against true rates drawn from the posteriors, and against the scores with noise added, gives the regret against greedy and sets `floor` and `half_life_days`. Taking the scores themselves as the truth would make greedy right by construction. Measures the side scores' optimism on the 4 km to 1.5 km leg. Says which arms either safety rule would drop today |
| 2 | Shadow. Wingman draws and logs `GOLDENBANDIT:`. The follower still flies ADR 205's arm | 1 | Over 100 or more draws, each arm's share of draws matches its probability within sampling error. Counts the runs with decisions at more than one ring |
| 3 | Flown. The draw replaces the follower's per-round follow or control | 2 | Crashes per decision under the bandit no higher than the weighted estimate for `seek`. Then clean outcomes per decision against `seek` and greedy |
| 6 | Posteriors by jet | 3 has decisions on more than one jet | Per-jet probabilities differ from the pooled ones only where a jet has 10 or more decisions at a ring |
| 7 | Operator demonstrations. Every takeover records the operator's keys and buttons with the FSM state; offline tools set what the operator does against what wingman does in the same situation; each difference becomes a Phase 5 trial with an arm that copies the operator | Now (revision of 2026-12-13) | Every takeover round in a session has its recording. The first analysis names the operator's missile launch conditions against wingman's, from at least 30 operator rounds |

**The gate failed.** ADR 205's follower first moved nothing, then cost re-arms once it moved the jet. ADR
206's did too. Phases 1 to 3 and 6 do not happen until a follower passes its own trial. Phases 4 and 5
stand without them.

## Open questions

1. **Does the follower move the aircraft at all?** Answered (2026-12-08 revision): yes, from 2026-11-29
   06:16, and re-arms fell when it did (ADR 205, then ADR 206). Whether any follower can gain re-arms is
   open, and is the condition for Phases 1 to 3.
2. **Should the operator's pin force the arm?** A pin is "preferred whatever its score" (Design 017). Here
   it is always an arm but not always drawn. If the operator wants a pin flown every time, the pinned
   path's arm gets probability 1 at its ring, and nothing is learned there.
3. **Continuous gains.** `kp`, `entry_m`, `capture_m` and `lookahead_m` are untuned starting values. Bayesian
   optimisation across sessions could tune them, but each point costs tens of hours of play (inferred from
   the sample budget). Not designed.
4. **Where learned trial shares live.** Answered by ADR 211 (2026-12-08): one untracked file per trial,
   `test_screenshots/trials/<trial>.json`, written after each session by `scripts/trial-shares.py`. Never
   `config.yaml` or `config.local.yaml`, which hold the operator's settings.
5. **Takeover censoring.** An operator takeover mid-run drops the decision. If the operator takes over
   because an arm is flying badly, that hides the arm's failures. Count takeovers per arm and look before
   choosing.
6. **Discount or build key.** Whether a 14-day half-life adds anything once the counts already restart at
   each content build.
7. **Learning to fly from the operator.** If copying the operator one discrete rule at a time stalls
   below Goal 0, the next step is a model from the picture and telemetry to the operator's keys, trained
   on Phase 7's recordings (imitation, not reward). That would end two non-goals, "no learning to fly"
   and "no neural networks", and would need its own design. Not before Phase 7 has recordings.

## Relationship to other documents

- [Design 017](017-terrain-map-from-flight-footage-hldd.md): the golden paths, their side scores (the
  prior) and the "no learning to fly" non-goal, which this design keeps.
- [ADR 205](../adr/205-fly-resupply-runs-onto-the-best-golden-path-as-a-trial.md): the first follower and
  its trial. Its verdict (follow arm off, 2026-11-30) is half of what blocks Phases 1 to 3.
- [ADR 206](../adr/206-follow-a-golden-path-only-when-it-is-on-the-way.md): the second follower. Its
  verdict (golden paths off, 2026-12-04) is the other half.
- [ADR 210](../adr/210-an-empty-rack-search-comes-down-to-the-rings-height.md): the ring descent, first
  named for Phase 5 and off since 2026-12-07.
- [ADR 211](../adr/211-the-start-climb-trial-moves-its-own-share.md): Phase 5's first trial.
- [ADR 221](../adr/221-the-resupply-holdoff-trial-moves-its-share-on-score.md): Phase 5's second trial,
  the first on score. Its evidence is
  [Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md).
- [ADR 222](../adr/222-in-half-the-rounds-the-chase-hold-bypass-measures-the-pull-out-from-the-rock.md): a
  per-round trial on the shared class with a fixed share, judged the same way (Performance 013).
- [ADR 223](../adr/223-the-map-warning-trial-moves-its-share-on-score.md): Phase 5's third trial, ADR 174's
  map warning on score (Performance 013).
- [ADR 231](../adr/231-the-pull-out-rock-trial-moves-its-share-on-score.md): Phase 5's fourth trial, ADR
  222's rock floor on score, after ADR 222's Validation 3 (Performance 013).
- [ADR 235](../adr/235-every-per-round-trial-is-one-row-of-a-registry.md): one registry of per-round trials,
  read by the stats tracker, `trial-shares.py` and the live run; it tags the turn brake's rounds.
- [ADR 236](../adr/236-the-turn-brake-share-moves-on-score-from-its-backfilled-rounds.md): Phase 5's fifth trial,
  the turn brake on score, with its rounds from before ADR 235 recovered from their draw lines.
- [Design 020](020-terrain-service-from-the-maps-own-geometry-hldd.md): the position fix every decision rests
  on.
- [Design 018](018-score-per-round-in-grafana-hldd.md): score per round. It is a report, and since the
  2026-12-09 revision it is also a per-round trial's outcome, compared within sessions. It is never a
  reward for decisions inside a round.
- [Performance 014](../performance/014-rounds-the-operator-flies-score-twice-wingmans.md): the operator's rounds
  against wingman's, Goal 0's benchmark, and how the operator flies differently.
- [Research 020](../research/020-the-operators-flying-as-the-terrain-reference.md): the 2026-11-04 recording of
  the operator's keys and its recorder, which Phase 7 builds into every takeover.
