# Performance 014 — Rounds the Operator Flies Score Twice Wingman's

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-13 | 1.10.0          |

Operator, 2026-12-13: "the grafana dashboard shows flights with 'manual takeover' averages about 1000
score per round while wingman is at around 500, the goal is to bring wingman performance to better than
human level". This document measures that gap and says where it comes from.
[Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md) takes it as its target.

## Method

- **Rounds:** every finished, scored round in `docs/performance/current` and `release` stats files,
  2026-10-27 05:46 to 2026-12-13 05:43. A round with `manual_takeover_count` above 0 is an operator
  round, as the Grafana Score per round panel charts it ([Design 018](../hldd/018-score-per-round-in-grafana-hldd.md)).
- **How much of a taken-over round the operator flew:** from the `Game state:` lines of the 1,444
  rounds still in `logs/` (2026-12-04 on), the time in `GAME_BATTLE_MANUAL` over the round's time.
- **Flight behaviour:** from the same logs, rounds with no manual time against rounds 80% or more
  manual. Each measure comes from a line wingman writes in both cases, read the same way:
  - missiles fired: falls of 1 or 2 in `Ammo missiles:`;
  - gun: rises of 0.02 or more in `GUNHEAT: fill=`;
  - afterburner: falls in `Afterburner fuel:`;
  - speed and altitude: `HUDDIGITS: glyph spd= alt=`, the median of each round's medians.
- Scripts: `takeover_gap.py`, `manual_time.py` and `manual_behaviour.py` in the session scratchpad (not
  kept). Their logic is the description above.

## The gap (measured)

| Rounds | Count | Score a round (median) | Kills | Deaths | Assists | Length |
|---|---|---|---|---|---|---|
| Wingman alone | 7,416 | 445 (370) | 2.30 | 3.50 | 1.49 | 262 s |
| With a takeover | 619 | 1,033 (1,000) | 4.54 | 3.28 | 2.06 | 274 s |
| Wingman alone, since 2026-12-01 | 1,955 | 548 (460) | 2.90 | 3.43 | 1.65 | 265 s |
| With a takeover, since 2026-12-01 | 176 | 982 (965) | 4.27 | 3.53 | 2.10 | 276 s |

- **Within sessions:** 171 sessions had both kinds of round. The operator's rounds scored 529 a round
  more (568 weighted by their rounds), and more in 154 of the 171.
- **By jet:** the gap holds in every jet with 25 or more operator rounds. For example, the MiG-23 scored
  309 against 945, the F-14 576 against 1,099 and the Tornado 666 against 1,176.
- **The operator flies most of a taken-over round:** median 96% of the round (quartiles 70% and 99%),
  a median 220 s, over 142 rounds. 95 of the 142 were 80% or more manual. The takeover line in Grafana is
  close to a human-only line.
- **Selection:** the operator chooses which rounds to take over (assumed: not at random). The within-session
  and same-jet comparisons rule out session and jet. They do not rule out choosing rounds that would have
  gone well.

## Where the points come from

A least-squares fit over all 8,035 rounds: score ≈ 157 × kills + 62 × assists − 44 × deaths + 161
(R² 0.85).

| Part of the score | Wingman alone | With a takeover | Gap |
|---|---|---|---|
| Kills | 360 | 711 | +351 |
| Assists | 92 | 128 | +36 |
| Deaths | −153 | −144 | +9 |
| Not explained by kills, deaths and assists | −15 | +177 | +192 |

- **Kills are 60% of the gap.** Deaths are not part of it: the operator dies as often as wingman.
- **A third is outside kills, deaths and assists** (inferred: objective points such as control-point
  captures, which sit low among terrain, [Research 020](../research/020-the-operators-flying-as-the-terrain-reference.md)).

## How the operator flies differently (measured, 2026-12-04 to 2026-12-13)

| Measure | Wingman (1,299 rounds, 5,706 min) | Operator (95 rounds, 430 min) |
|---|---|---|
| Missiles fired a minute | 3.33 | 3.36 |
| Kills a minute (from the stats) | 0.52 | 0.99 |
| Gun heat rises a minute | 0.8 | 2.6 |
| Afterburner: fuel readings falling | 59% | 58% |
| Median speed | 685 KPH | 967 KPH |
| Median altitude (HUD) | 1,770 m | 898 m |
| Incoming-missile warnings a minute | 4.11 | 4.98 |

- **The same missile rate, twice the kills** (inferred: the operator's launches hit about twice as often,
  gun kills included, at 0.29 kills a missile against 0.16).
- **Three times the gun.**
- **Faster and lower with the same afterburner.** Wingman's speed is not lost to less burner. Candidates
  (not measured): the airbrake holds (approach brake, dive dose, closing brake, turn brake) and the climbs
  to a safe height.
- The operator draws more incoming warnings and does not die more.

## What this does not show

- Which situations the operator fires in. Wingman logs the target (`TRACKPICK`, `PADLOCK`) through a
  takeover but not the operator's keys, only a count of presses a minute (`XKey[:3]`). The 2026-11-04
  recording (Research 020) has keys for about 14 minutes.
- What the 192 points outside kills, deaths and assists are. The stats file keeps no objective points.
