# Performance 013 — Crashes and Score by Arm in the Per-Round Trials

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-09 | 1.10.0          |

The evidence behind [ADR 221](../adr/221-the-resupply-holdoff-trial-moves-its-share-on-score.md) and the
2026-12-09 revision of [Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md). The
question: can crashes per round stand in for score per round as a trial's outcome? Phase 5's first adaptive
trial ([ADR 211](../adr/211-the-start-climb-trial-moves-its-own-share.md)) moves its share on crashes alone.

## Method

- **Rounds.** Every session stats file (`docs/performance/current/run_*_stats.json` and `release/`; a name
  in both counts once). A round counts if it reached the end-of-round screen (outcome `click_to`) and
  carries the trial's tag.
- **Crashes.** The round's `no_card_deaths`: deaths with no kill card. The arms are compared within each
  session by the Mantel-Haenszel rate ratio ([ADR 216](../adr/216-the-start-climb-trial-compares-its-arms-within-each-session.md),
  `round_trial.rate_ratio_within`).
- **Score.** The round's `performance.score`, read from the end-of-round screen. A round with no score read
  is left out. The arms' mean scores are differenced within each session. Each session weighs
  n1·n2/(n1+n2), and the weighted differences are pooled (ADR 221, `round_trial.mean_difference_within`).
- **Chances.** 4,000 resamples of whole sessions, seed 0 (`p_first_better`, `p_first_higher`). A session
  that drew only one arm says nothing about the difference.
- **Script.** The scratchpad script `trial_tradeoff.py` (2026-12-09 08:52), over the staged
  `round_trial.py`. Its numbers match `scripts/trial-shares.py --dry-run` for the two adaptive trials.

## All sessions

| Trial (ADR) | Arms | Sessions | Rounds | Crashes a round | Crash ratio within | P(first crashes less) | Score a round, pooled | Score difference within | P(first scores more) |
|---|---|---|---|---|---|---|---|---|---|
| start_climb (204) | skip / climb | 155 | 1,392 / 1,214 | 0.94 / 0.99 | 0.926 | 0.947 | 514 / 536 | +4.3 | 0.604 |
| agree_resupply (172) | holdoff / override | 356 | 3,056 / 3,037 | 0.96 / 0.87 | 1.094 | 0.001 | 492 / 485 | +14.2 | 0.939 |
| map_warning (174) | map / control | 325 | 2,826 / 2,873 | 0.89 / 0.94 | 0.939 | 0.982 | 483 / 501 | -20.8 | 0.015 |
| known_air (214) | escape / control | 5 | 36 / 42 | 0.81 / 1.02 | 0.819 | 0.855 | 363 / 471 | -122.3 | 0.149 |

## Since 2026-12-01

| Trial (ADR) | Arms | Sessions | Rounds | Crashes a round | Crash ratio within | P(first crashes less) | Score a round, pooled | Score difference within | P(first scores more) |
|---|---|---|---|---|---|---|---|---|---|
| start_climb (204) | skip / climb | 83 | 786 / 647 | 0.97 / 1.07 | 0.893 | 0.955 | 568 / 598 | +14.2 | 0.726 |
| agree_resupply (172) | holdoff / override | 83 | 731 / 702 | 1.08 / 0.94 | 1.142 | 0.011 | 594 / 568 | +46.8 | 0.989 |
| map_warning (174) | map / control | 83 | 715 / 718 | 0.97 / 1.05 | 0.941 | 0.836 | 579 / 584 | -16.7 | 0.169 |

## Reading

- **The start climb agrees on both outcomes** (measured). The `skip` arm crashes less a round (0.947) and
  scores no less (+4.3 within sessions, 0.604). ADR 211 can keep crashes as its outcome.
- **Two trials disagree** (measured).
  - **ADR 172's holdoff** crashes 9% more a round than `override` (14% in December) and scores 14 more a
    round (47 in December).
  - **ADR 174's map warning** crashes 6% less than `control` and scores 21 less.
  - A share driven by crashes would move both trials toward the arm that scores less.
- **Why an arm can crash more and score more** (inferred, not measured here). The holdoff keeps a resupply
  approach through two agreeing terrain warnings. A run it keeps can end in the ground or in a re-arm. The
  stats files carry no re-arm count, so this table cannot split the two.
- **Score is resolvable within sessions at this size** (measured). Score per round has an SD of about 200
  and swings between sessions. Within sessions, ADR 172's 6,093 rounds still put the chance at 0.939 (0.989
  over December's 1,433).
- **Pooled means lean once a share moves** (measured). ADR 211 has drawn `skip` at up to 0.947 since
  2026-12-08, so `skip` rounds crowd into the newest sessions. Pooled, `skip` scores 22 less a round.
  Within sessions it scores 4 more. ADR 216 corrected the same lean in crashes.
- **The known-air trial is too young to read**: 5 sessions, 78 rounds.

## What it decided

- **ADR 221**: ADR 172's holdoff moves its share on score per round. It was installed at 16:46 on
  2026-12-09. The fourth session of the operator's 07:50 `make r2` loop read the share of 0.60 at
  18:13:36, which the boundary's `trial-shares` run had written at 18:13:29. That session flew no rounds
  (the operator was using the game), so the first rounds at the adaptive share are in the operator's
  `make r3` session from 18:27:27.
- **ADR 174 waits.** ADR 214 Validation 3 compares the known-air escape's acts with ADR 174's map-arm acts
  in `control` rounds. A share moving toward ADR 174's `control` would starve that comparison. ADR 174 goes
  on score after ADR 214's verdict.

## All sessions, read again on 2026-12-10 at 01:15

The same script over 1,503 stats files, to the session that ended at 00:43. `pullout_floor` (ADR 222) has
no tagged rounds yet.

| Trial (ADR) | Arms | Sessions | Rounds | Crashes a round | Crash ratio within | P(first crashes less) | Score a round, pooled | Score difference within | P(first scores more) |
|---|---|---|---|---|---|---|---|---|---|
| start_climb (204) | skip / climb | 160 | 1,534 / 1,222 | 0.93 / 0.99 | 0.925 | 0.950 | 517 / 536 | +5.1 | 0.629 |
| agree_resupply (172) | holdoff / override | 361 | 3,142 / 3,101 | 0.95 / 0.87 | 1.093 | 0.001 | 493 / 486 | +13.4 | 0.933 |
| map_warning (174) | map / control | 330 | 2,895 / 2,954 | 0.89 / 0.94 | 0.935 | 0.990 | 485 / 501 | -19.1 | 0.022 |
| known_air (214) | escape / control | 10 | 107 / 121 | 0.72 / 1.02 | 0.726 | 0.998 | 491 / 503 | -40.0 | 0.229 |

- The known-air escape keeps the pattern of the other two trials that act on more terrain warnings: it
  crashes less and scores less. Its score gap, -40 within sessions, is under one standard error at 228
  rounds, so ADR 214's verdict still waits (Performance 012).
- `trial-shares` reads 359 sessions for ADR 172 and this script 361. The script's count is sessions with
  a tagged round, and two of the 361 have no score read in any of them (measured). Of the 359, 311 scored
  rounds in both arms, the only ones the within-session difference uses.

## All sessions, read again on 2026-12-10 at 06:45

The same script over 1,506 stats files, to the session that ended at 06:03. `pullout_floor`'s two sessions
include ADR 222's first version (01:37:58).

| Trial (ADR) | Arms | Sessions | Rounds | Crashes a round | Crash ratio within | P(first crashes less) | Score a round | Score difference within | P(first scores more) |
|---|---|---|---|---|---|---|---|---|---|
| start_climb (204) | skip / climb | 163 | 1581 / 1223 | 0.93 / 0.99 | 0.925 | 0.953 | 525 / 535 | +5.6 | 0.640 |
| agree_resupply (172) | holdoff / override | 364 | 3185 / 3106 | 0.95 / 0.87 | 1.093 | 0.001 | 497 / 487 | +13.1 | 0.933 |
| map_warning (174) | map / control | 333 | 2916 / 2981 | 0.89 / 0.94 | 0.934 | 0.992 | 487 / 504 | −19.6 | 0.021 |
| known_air (214) | escape / control | 13 | 126 / 150 | 0.75 / 0.97 | 0.805 | 0.970 | 513 / 580 | −86.7 | 0.049 |
| pullout_floor (222) | rock / fixed | 2 | 20 / 20 | 0.80 / 0.75 | 1.043 | 0.251 | 806 / 839 | −8.8 | 0.251 |

- **ADR 214's escape loses on score:** P(escape scores more) 0.049. By shuffles within sessions the gap
  is −88, p 0.022 (Performance 012). Validation 5 turns it off from the session after the 06:47 gate.
- **ADR 174's map arm loses on score too**, and more surely: P(map scores more) 0.021 over 333
  sessions, while it crashes less (P 0.992). Design 022 put ADR 174's adaptive share after ADR 214's
  verdict, which is now in.
- **ADR 172's share has reached its target:** it is 0.933, and P is 0.933.
- **ADR 222 cannot be read yet:** 20 rounds an arm against the 40 its Validation 3 asks for, and one of
  its two sessions flew the first version.

## All sessions, read again on 2026-12-10 at 23:20: ADR 222's Validation 3

The same script over 1,514 stats files, to the session that ended at 23:04:49. Each adaptive share is now at
a bound or at its target: the start climb's at 0.95 (the ceiling), the resupply holdoff's at 0.94 (its P), and
the map warning's at 0.05 (the floor, from 22:32).

| Trial (ADR) | Arms | Sessions | Rounds | Crashes a round | Crash ratio within | P(first crashes less) | Score a round | Score difference within | P(first scores more) |
|---|---|---|---|---|---|---|---|---|---|
| start_climb (204) | skip / climb | 171 | 1,721 / 1,229 | 0.92 / 0.99 | 0.925 | 0.954 | 522 / 535 | +5.8 | 0.648 |
| agree_resupply (172) | holdoff / override | 372 | 3,321 / 3,116 | 0.95 / 0.87 | 1.094 | 0.001 | 497 / 486 | +13.4 | 0.936 |
| map_warning (174) | map / control | 341 | 2,953 / 3,090 | 0.89 / 0.93 | 0.937 | 0.985 | 486 / 504 | −19.1 | 0.019 |
| known_air (214) | escape / control | 14 | 129 / 161 | 0.74 / 1.01 | 0.761 | 0.990 | 513 / 589 | −90.3 | 0.040 |
| pullout_floor (222) | rock / fixed | 10 | 84 / 102 | 0.85 / 0.73 | 1.111 | 0.289 | 560 / 547 | −14.1 | 0.341 |

ADR 222's Validation 3 asks for 40 rounds or more an arm. It compares, by arm, score a round within sessions,
crash deaths a round and breaks a round. The first version flew only the 01:37:58 session, so the amended
sessions are also read on their own:

| ADR 222, sessions read | Sessions | Rounds rock / fixed | Crashes a round | Crash ratio within | P(rock crashes less) | Score a round | Score difference within | P(rock scores more) |
|---|---|---|---|---|---|---|---|---|
| All, from 01:37:58 | 10 | 84 / 102 | 0.85 / 0.73 | 1.111 | 0.289 | 560 / 547 | −14.1 | 0.341 |
| Amended, from 02:44:51 | 9 | 78 / 98 | 0.87 / 0.69 | 1.207 | 0.143 | 553 / 544 | −15.1 | 0.359 |

The session logs give the breaks of the chase hold in the amended sessions. Each break counts for the arm on
its round's `PULL-OUT TRIAL` line (scratchpad script `pullout_breaks.py`, 2026-12-10 23:15):

| Arm | Rounds | By the rock (ADR 222) | By the fixed floor (ADR 192) | All breaks a round |
|---|---|---|---|---|
| rock | 78 | 40 (0.51 a round) | 17 (0.22) | 0.73 |
| fixed | 98 | 0 | 29 (0.30) | 0.30 |

- **No arm wins.** The rock arm breaks the hold 2.4 times as often as the fixed arm. Since the amendment it
  scores 15 a round less within sessions and crashes 1.21 times as often. Neither gap is clear of chance:
  P(rock scores more) is 0.36, and P(rock crashes less) is 0.14.
- **Both outcomes lean against the idea.** The rock floor was meant to cut crashes over high rock (Anomaly
  021). Over 78 and 98 rounds it shows more crashes, not fewer: P(rock crashes more) is 0.86.
- **Score will not settle a gap this size soon.** At an SD of about 200 a round, the difference has a
  standard error of about 30 at these counts. A gap of 15 would need about 1,400 rounds an arm to reach two
  standard errors (both inferred).
- **What it leaves.** ADR 222 names no stop rule, so its share stays at 0.5 until a decision. Design 022 says
  a fixed-share trial is made adaptive only by a later ADR.

## Live sessions under ADR 221

| Session | Account | Share drawn | Rounds holdoff / override | Score within sessions | Crashes a round holdoff / override | Note |
|---|---|---|---|---|---|---|
| The 07:50 loop's fourth session, from 18:13:35 (wingman pid 1274189) | acct2 | 0.60, written by `trial-shares` at 18:13:29: P(holdoff scores more) 0.941 over 357 sessions, holdoff +13.9 a round within sessions | 0 / 0 | | | No rounds: the operator used the game's inbox and Flight Pass on `:3`, and the stall guard exited at 18:23:36, ending the loop. `trial-shares` then held the share at 0.60 ("on 0 new rounds"). Gate: lint clean, 5,391 passed, 1 skipped (17:51) |
| The operator's `make r3` loop, 18:27:27 to 21:47:23 (wingman pid 1317767), `logs/wingman_20261209_214723.log` | acct3 | 0.60, the same file (rewritten at 18:23:38 with no new rounds) | 16 / 14 | Holdoff 708 a round, override 755: holdoff -47 | 0.50 (8 in 16) / 0.79 (11 in 14) | The first rounds at an adaptive share. Every round in the stats file carries `agree_resupply`. `trial-shares` then moved the share 0.60 to 0.70 on 30 new rounds: P(holdoff scores more) 0.936 over 358 sessions, holdoff +13.6 a round within sessions. One session's loss for holdoff does not turn a decision taken over 358 |
| The same loop's next session, 21:47:31 to 00:43:39 (wingman pid 1997587), `logs/wingman_20261210_004600.log` | acct3 | 0.70, written by `trial-shares` at 21:47:26 | 20 / 10 | Holdoff 707 a round, override 734: holdoff -27 | 0.90 (18 in 20) / 0.90 (9 in 10) | The first session at 0.70. Override scored more within the session again: -47, then -27, each under one standard error (round score SD about 200 gives about 75 at these round counts). `trial-shares` then moved the share 0.70 to 0.80 on 30 new rounds: P(holdoff scores more) 0.933 over 359 sessions (down from 0.936), holdoff +13.4 a round within sessions |
| The same loop's next session, 00:46:08 to 01:37:32 (wingman pid 2603464), `logs/wingman_20261210_013732.log` | acct3 | 0.80, written by `trial-shares` at 00:46:02 (startup line: `RESUPPLY HOLDOFF TRIAL: share 0.80 from agree_resupply.json, written 2026-12-10 00:46:02, P(first better) 0.933 (ADR 221)`) | 8 / 0 | Holdoff 682 a round; no override round, so nothing within the session | 1.12 (9 in 8) / – | The first session at 0.80, on the tree from before ADR 222. Ended early by `z` after round 8 to switch to ADR 222. Eight holdoff draws in a row has a chance of 0.17 at 0.80. `trial-shares` then moved the share 0.80 to 0.827 on 8 new rounds, 8/30 of a step: P(holdoff scores more) 0.937 over 360 sessions |
| `make r3` relaunched at 01:37:53 to switch to ADR 222, 01:37:58 to 02:44:30 (wingman pid 2783950), `logs/wingman_20261210_024430.log` | acct3 | 0.83, written by `trial-shares` at 01:37:36 (startup line: `RESUPPLY HOLDOFF TRIAL: share 0.83 from agree_resupply.json, written 2026-12-10 01:37:36, P(first better) 0.937 (ADR 221)`) | 7 / 3 | Holdoff 569 a round, override 807: holdoff -238 | 0.86 (6 in 7) / 1.00 (3 in 3) | The first session with ADR 222. Ended early by `z` in round 10 (02:43:30) to switch to ADR 222's amendment. Override scored more within the session again: it has done so in each of the last three sessions with override rounds. This time the gap is more than one standard error: about 1.7 of them, at about 140 for 7 and 3 rounds. `trial-shares` then moved the share 0.827 to 0.860 on 10 new rounds: P(holdoff scores more) 0.931 over 361 sessions (down from 0.937), holdoff +13.0 a round within sessions |
| `make r3` relaunched at 02:44:46 to switch to ADR 222's amendment, 02:44:51 to 06:03:46 (wingman pid 2979653), `logs/wingman_20261210_060603.log` | acct3 | 0.86, written by `trial-shares` at 02:44:32 (startup line: `RESUPPLY HOLDOFF TRIAL: share 0.86 from agree_resupply.json, written 2026-12-10 02:44:32, P(first better) 0.931 (ADR 221)`) | 28 / 2 | Holdoff 885 a round, override 860: holdoff +25 | 0.75 (21 in 28) / 0.50 (1 in 2) | The first full session at 0.86. Override drew 2 rounds in 30, against 4.2 expected at 0.86. `trial-shares` then moved the share 0.860 to 0.933 on 30 new rounds: P(holdoff scores more) 0.933 over 362 sessions, holdoff +13.1 a round within sessions. The share now equals P, the rule's target |
| The same loop's next session, from 06:06:10 (wingman pid 3551048) | acct3 | 0.93, written by `trial-shares` at 06:06:06 (startup line: `RESUPPLY HOLDOFF TRIAL: share 0.93 from agree_resupply.json, written 2026-12-10 06:06:06, P(first better) 0.933 (ADR 221)`) | 13 / 1 | Holdoff 691 a round, override 410 (one round) | 1.31 (17 in 13) / 0.00 (0 in 1) | Stopped by the operator's `z` in the lobby after round 14 (07:44:19); `logs/wingman_20261210_074430.log`. `trial-shares` then held the share at 0.934 on 14 new rounds: P(holdoff scores more) 0.934 over 363 sessions, holdoff +13.2 a round within sessions |
| The operator's `make r1` loop, 07:45:19 to 08:52:37 (wingman pid 3849615), `logs/wingman_20261210_085237.log` | acct1 | 0.93, the same file (07:44:35) | 9 / 0 | Holdoff 497 a round; no override round | 0.78 (7 in 9) / – | The first session with ADR 214 off. Ended early by `z` after round 9 to switch to ADR 223. `trial-shares` then moved the share 0.934 to 0.935 on 9 new rounds (P 0.935 over 364 sessions) |
| `make r1` relaunched at 08:52:57 to switch to ADR 223, from 08:53:03 (wingman pid 4054246) | acct1 | 0.94, written 08:52:41 | | | | The first session with ADR 223. 1 round, holdoff arm. Ended by the liveness guard's 900 s limit at 09:15:37 after round 1 (930): a jet-parts crate card ("F-35 Lightning, READY TO UPGRADE! +75") stranded the lobby from 09:00:37, because `STALL_PARTS_CRATE` read nothing on it. Fixed by a taller crop that also reads `UPGRADE` (`config.yaml`) |
| `make r1` relaunched on the crate-card fix, 09:48:51 to 13:16:18 (wingman pid 4182701), `logs/wingman_20261210_131818.log` | acct1 (MiG-23) | 0.93 | 27 / 3 | Holdoff 251 a round, override 198: holdoff +53 | 0.48 (13 in 27) / 1.33 (4 in 3) | 30 rounds. `trial-shares` then moved the share 0.932 to 0.930 (P 0.930 over 366 sessions) |
| The same loop's next session, 13:18:26 to 16:24:16 | acct1 (MiG-23) | 0.93 | 28 / 1 | Holdoff 294 a round, override 618 (one round) | 0.57 (16 in 28) / 1.00 (1 in 1) | 29 rounds; stopped by the operator's `z` in matchmaking. `trial-shares` then moved the share 0.930 to 0.933 (P 0.933 over 367 sessions) |
| The operator's `make r3` loop, 16:24:36 to 19:32:05, `logs/wingman_20261210_193405.log` | acct3 (F-14 throughout) | 0.93 | 28 / 2 | Holdoff 574 a round, override 280: holdoff +294 | 0.79 (22 in 28) / 0.50 (1 in 2) | 30 rounds. `trial-shares` then moved the share 0.933 to 0.941 (P(holdoff scores more) 0.941 over 368 sessions, holdoff +13.4 a round within sessions) |
| The same loop's next session, 19:34:13 to 22:32:11, `logs/wingman_20261210_223211.log` | acct3 (F-14) | 0.94 | 26 / 3 | Holdoff 629 a round, override 612: holdoff +17 | 0.96 (25 in 26) / 0.00 (0 in 3) | 29 rounds; stopped by the operator's `z` in matchmaking, who then started `make r1`. `trial-shares` then held the share at 0.940 (P 0.940 over 369 sessions) |

## Live sessions under ADR 222

[ADR 222](../adr/222-in-half-the-rounds-the-chase-hold-bypass-measures-the-pull-out-from-the-rock.md): in a `rock` round the chase-hold bypass also measures the pull-out from the rock (share 0.5).

| Session | Account | Rounds rock / fixed | Score within sessions | Crashes a round rock / fixed | Bypass lines a round rock (by the rock) / fixed | Note |
|---|---|---|---|---|---|---|
| `make r3` relaunched at 01:37:53 to switch to ADR 222 (its previous session ended by `z` after 8 rounds), 01:37:58 to 02:44:30 (wingman pid 2783950), `logs/wingman_20261210_024430.log` | acct3 | 6 / 4 | Rock 642 a round, fixed 638: rock +4 | 0.50 (3 in 6) / 1.50 (6 in 4) | 0.67 (0.50) / 0.50 | The first flown. The tree passed its gate at 01:30: lint clean, 5,405 passed, 1 skipped. ADR 172's share was 0.83. **First version.** A fix inside the rock gave the top as the rock, and the first rock break (02:01:43) was on such a fix. Of the 3 rock breaks, one was on such a fix. The other two were on sound fixes: 02:02:09, about a second before a gun kill, and 02:27:22 on Countdown, 2.5 s before the aircraft broke up in the smoke of a target destroyed in front of it, 400 m over the ground. Three of the fixed arm's 6 crashes came in round 10 on Crimson Canyon. Ended early by `z` in round 10 (02:43:30) to switch to the amendment, so this session is reported apart |
| `make r3` relaunched at 02:44:46 to switch to ADR 222's amendment, 02:44:51 to 06:03:46 (wingman pid 2979653), `logs/wingman_20261210_060603.log` | acct3 | 14 / 16 | Rock 877 a round, fixed 890: rock −13 | 0.93 (13 in 14) / 0.56 (9 in 16) | 1.29 (1.00) / 0.44 | The first with the amendment (ADR 222 D2): a fix inside the rock gives no rock. The tree passed its gate at 02:42: lint clean, 5,407 passed, 1 skipped, run with TMPDIR on the root filesystem because `/tmp` had 9.7 GB free. ADR 172's share was 0.86. No rock break came on a fix inside the rock. There were 14 rock breaks, 9 of them under the hold, and none was followed by a crash within 17 s; the nearest death was a kill 5.3 s after one. The rock arm's extra crashes were spread over all six maps. Nine of its 13 came in the 8 rounds that ADR 214's escape also drew. In ADR 214's control rounds the arms crashed alike: rock 0.67 (4 in 6), fixed 0.60 (6 in 10), with rock scoring 1,164 against 966 |
| The same loop's next session, 06:06:10 to 07:44:30 (wingman pid 3551048), `logs/wingman_20261210_074430.log` | acct3 | 7 / 7 | Rock 659 a round, fixed 683: rock −24 | 1.43 (10 in 7) / 1.00 (7 in 7) | 1.71 (1.43) / 0.29 | The second with the amendment. ADR 172's share 0.93. ADR 214's escape was still drawn. No rock break on an inside_ground fix. Stopped by the operator's `z` in the lobby after round 14 |
| The operator's `make r1` loop, 07:45:19 to 08:52:37 (wingman pid 3849615), `logs/wingman_20261210_085237.log` | acct1 | 4 / 5 | Rock 671 a round, fixed 358: rock +313 | 0.75 (3 in 4) / 0.80 (4 in 5) | 1.25 (1.25) / 0.00 | The first session with ADR 214 off. No rock break on an inside_ground fix. Ended early by `z` after round 9 to switch to ADR 223 |
| `make r1` relaunched at 08:52:57 to switch to ADR 223, from 08:53:03 (wingman pid 4054246) | acct1 | | | | | The first session with ADR 223. 1 round, fixed arm. Ended by the liveness guard's 900 s limit at 09:15:37 after round 1 (930): a jet-parts crate card ("F-35 Lightning, READY TO UPGRADE! +75") stranded the lobby from 09:00:37, because `STALL_PARTS_CRATE` read nothing on it. Fixed by a taller crop that also reads `UPGRADE` (`config.yaml`) |
| `make r1` relaunched on the crate-card fix, 09:48:51 to 13:16:18 (wingman pid 4182701), `logs/wingman_20261210_131818.log` | acct1 (MiG-23) | 12 / 18 | Rock 222 a round, fixed 261: rock −39 | 0.33 (4 in 12) / 0.72 (13 in 18) | – | 30 rounds; the first five drew `fixed` |
| The same loop's next session, 13:18:26 to 16:24:16 | acct1 (MiG-23) | 12 / 17 | Rock 266 a round, fixed 332: rock −66 | 0.50 (6 in 12) / 0.65 (11 in 17) | – | 29 rounds; stopped by the operator's `z` in matchmaking |
| The operator's `make r3` loop, 16:24:36 to 19:32:05, `logs/wingman_20261210_193405.log` | acct3 (F-14) | 15 / 15 | Rock 613 a round, fixed 496: rock +117 | 1.00 (15 in 15) / 0.53 (8 in 15) | – | 30 rounds. Pooled over ADR 222's eight sessions since 01:37 (read 19:36): rock +17.8 a round within sessions, P(rock scores more) 0.675; crash rate ratio 1.05, P(rock crashes less) 0.424. No verdict |
| The same loop's next session, 19:34:13 to 22:32:11, `logs/wingman_20261210_223211.log` | acct3 (F-14) | 11 / 18 | Rock 525 a round, fixed 689: rock −164 | 1.00 (11 in 11) / 0.78 (14 in 18) | – | 29 rounds; stopped by the operator's `z`. Pooled over ADR 222's nine sessions since 01:37 (read 22:34): rock −10.4 a round within sessions, P(rock scores more) 0.391; crash rate ratio 1.09, P(rock crashes less) 0.335. No verdict |
| The operator's `make r1` loop, 22:32:23 to 23:04:49, `logs/wingman_20261210_230513.log` | acct1 (Gripen, Lightning F.53) | 3 / 1 | Rock 1,093 a round (2 of 3 scored), fixed 1,355: rock −262 | 2.00 (6 in 3) / 1.00 (1 in 1) | 0.00 (0.00) / 0.00 | 4 rounds; the operator pressed Backspace at 23:04:48. Validation 3 was read after this session (the 23:20 reading above): no arm wins |

## Live sessions under ADR 223

[ADR 223](../adr/223-the-map-warning-trial-moves-its-share-on-score.md): ADR 174's map warning draws its rounds at the share
`trial-shares` writes from score per round (`test_screenshots/trials/map_warning.json`).

| Session | Account | Share, from | Rounds map / control | Score within the session | Crashes a round map / control | Note |
|---|---|---|---|---|---|---|
| Dry run, 2026-12-10 07:47 | – | 0.50 to 0.40 | 2,902 / 2,964 (332 sessions) | Map −19.9 a round; P(map scores more) 0.018 | Rate ratio 0.934, P(map crashes less) 0.992 (333 sessions) | Built while the operator's `make r1` session from 07:45:19 flew ADR 214 off |
| The operator's `make r1` loop, 07:45:19 to 08:52:37, `logs/wingman_20261210_085237.log` | acct1 | 0.50, the fixed share (before ADR 223) | 1 / 8 | Map 455, control 502 | 2.00 (2 in 1) / 0.62 (5 in 8) | The last session at the fixed 0.5. Ended early by `z` after round 9 to switch to ADR 223. `trial-shares` then wrote the first file: `map warning share 0.500 -> 0.400 on all new rounds; P(map scores more) 0.016 over 333 sessions, map less control -19.9 a round within sessions` |
| `make r1` relaunched at 08:52:57 to switch to ADR 223, from 08:53:03 (wingman pid 4054246) | acct1 | 0.40 from `map_warning.json`, written 08:52:41 (startup line: `MAP TRIAL: share 0.40 from map_warning.json, written 2026-12-10 08:52:41, P(first better) 0.016 (ADR 223)`) | | | | The first session with ADR 223. 1 round, control arm. Ended by the liveness guard's 900 s limit at 09:15:37 after round 1 (930): a jet-parts crate card ("F-35 Lightning, READY TO UPGRADE! +75") stranded the lobby from 09:00:37, because `STALL_PARTS_CRATE` read nothing on it. Fixed by a taller crop that also reads `UPGRADE` (`config.yaml`) |
| `make r1` relaunched at 09:48:45 on the crate-card fix, 09:48:51 to 13:16:18 (wingman pid 4182701), `logs/wingman_20261210_131818.log` | acct1 (MiG-23 throughout) | 0.40 from `map_warning.json`, written 09:15:41 (P 0.017) | 10 / 20 | Map 263 a round, control 237: map +26 | 0.20 (2 in 10) / 0.75 (15 in 20) | The second session with ADR 223, the first with the taller `STALL_PARTS_CRATE` crop. Gate: lint clean, 5,423 passed, 1 skipped (09:48). The restarted game opened on the same card: detected at 09:49:15 (`text='LIGHTNINGREADYTOUPGRADEI+75'`, GAME_UNKNOWN), one click on the '?', the lobby at 09:49:23 and PLAY at 09:49:34, 19 s from detection. 30 rounds, no stall. Validation 2 met: `trial-shares` then moved the share `0.397 -> 0.297 on 30 new rounds; P(map scores more) 0.019 over 335 sessions, map less control -19.7 a round within sessions` |
| The same loop's next session, 13:18:26 to 16:24:16, `logs/` (rotated at the next start) | acct1 (MiG-23 throughout) | 0.30, written 13:18:20 (startup line: `MAP TRIAL: share 0.30 from map_warning.json, written 2026-12-10 13:18:20, P(first better) 0.019 (ADR 223)`) | 11 / 18 | Map 262 a round, control 331: map −69 | 0.55 (6 in 11) / 0.61 (11 in 18) | 29 rounds; the operator stopped it with `z` in matchmaking at 16:24:12, ending the loop. `trial-shares` then moved the share `0.297 -> 0.200 on 29 new rounds; P(map scores more) 0.015 over 336 sessions` |
| The operator's `make r3` loop, 16:24:36 to 19:32:05, `logs/wingman_20261210_193405.log` | acct3 (F-14 throughout) | 0.20, written 16:24:18 (P 0.015) | 7 / 23 | Map 691 a round, control 513: map +178 | 1.14 (8 in 7) / 0.65 (15 in 23) | The third session with ADR 223, the first on acct3. 30 rounds, no stall. The map arm scored more this session (about 2 standard errors on 7 rounds) but crashed more; the pooled estimate held: `trial-shares` then moved the share `0.200 -> 0.100 on 30 new rounds; P(map scores more) 0.019 over 337 sessions, map less control -19.2 a round within sessions`. Its XKey listener died at startup (`BadLength`, a transient seen in 8 earlier logs) and reconnected at 16:24:40 |
| The same loop's next session, 19:34:13 to 22:32:11, `logs/wingman_20261210_223211.log` | acct3 (F-14) | 0.10, written 19:34:08 (startup line: `MAP TRIAL: share 0.10 from map_warning.json, written 2026-12-10 19:34:08, P(first better) 0.019 (ADR 223)`) | 3 / 26 | Map 637 a round, control 626: map +11 | 2.00 (6 in 3) / 0.73 (19 in 26) | The fourth session with ADR 223. 29 rounds; stopped by the operator's `z` in matchmaking. `trial-shares` then moved the share `0.100 -> 0.050 on 29 new rounds; P(map scores more) 0.021 over 338 sessions, map less control -19.1 a round within sessions`: the floor |
| The operator's `make r1` loop, 22:32:23 to 23:04:49 | acct1 (Lightning F, Gripen, MiG-23) | 0.05, written 22:32:15 (startup line: `MAP TRIAL: share 0.05 from map_warning.json, written 2026-12-10 22:32:15, P(first better) 0.021 (ADR 223)`) | 0 / 4 | Control 1,180 a round; no map round | – / 1.75 (7 in 4) | The fifth session with ADR 223, the first at the floor. Four rounds, then the operator pressed Backspace at 23:04:48 (standby: wingman stops, MetalStorm stays up for manual flying) |

## The turn brake by round, backfilled from its log lines (2026-12-12)

The turn brake (operator, 2026-11-21; `turn_brake.share` 0.5) drew its arm every round, but no round
recorded it until [ADR 235](../adr/235-every-per-round-trial-is-one-row-of-a-registry.md). Its arm was
recovered from each `TURNBRAKE TRIAL: round N — <arm> arm` line in `logs/` and `wingman.log`, joined to
the stats round whose `start_ts` was nearest within 120 s. The draw came 0.0 to 1.4 s after the round
start (5th to 95th percentile, median 0.7 s), so the join is unambiguous. The logs before 2026-12-04 are
gone.

| Measure | `brake` | `control` | Within sessions |
|---|---|---|---|
| Draw lines | 765 | 717 | – |
| Finished, scored rounds (90 sessions, 2026-12-04 09:56 to 2026-12-12 16:45) | 749 | 704 | – |
| Score a round | – | – | Brake −25.2 (95% interval −59.3 to +9.2, whole sessions resampled); P(brake scores more) 0.072 |
| No-card deaths a round | – | – | Brake −0.078 |

The arm that crashes less scores less, as in ADR 172, 174 and 214. At P 0.072 it is not a verdict.

## Live sessions under ADR 235

[ADR 235](../adr/235-every-per-round-trial-is-one-row-of-a-registry.md): one registry of per-round trials.
Behaviour does not change. The turn brake's arm is now in each round's `tags`.

| Session | Account | Rounds tagged `turn_brake` brake / control | Startup share lines | Note |
|---|---|---|---|---|
| The operator's `make r` loop, 18:11:43 to 20:44:48 (wingman pid 1564895), `logs/wingman_20261212_204449.log`, `run_20261212_181145_acct1_stats.json` | acct1 (F/A-18F, Gripen, Mirage F1) | 0 of 25 (before ADR 235); its log drew 16 / 9 | `MAP TRIAL` 0.05, `RESUPPLY HOLDOFF TRIAL` 0.94, `START CLIMB TRIAL` 0.95, `PULL-OUT TRIAL` 0.32, all from files written 17:59:16 | The last session without the tag. The operator flew rounds 13 to 16 by hand (four `enter` takeovers, 19:30 to 19:48). Ended early by `z` in round 25 (pressed 20:39:41, stopped in the lobby 20:44:48) to switch to ADR 235. The after-session step then ran on the registry and printed the same four trials in the same order (Validation 3): rock `0.322 -> 0.362 on 25 new rounds; P(rock scores more) 0.362 over 32 sessions` |
| `make r` relaunched at 20:45:09 to switch to ADR 235, 20:45:15 to 23:43:20 (wingman pid 2099194), `run_20261212_204515_acct1_stats.json` | acct1 (Mirage F1 throughout) | 30 of 30 finished rounds: 15 / 15, matching the log's 30 draw lines (Validation 1). Brake 581 a round, control 569: brake +12; crashes 14 in 15 / 16 in 15 | `MAP TRIAL` 0.05, `RESUPPLY HOLDOFF TRIAL` 0.94, `START CLIMB TRIAL` 0.95, `PULL-OUT TRIAL` 0.36, from files written 20:44:52 to 20:44:53, in the same text as before (Validation 2) | The first session with ADR 235. Gate: lint clean; the suite in a scratch worktree had no failure from the change (its only failures were the worktree's symlinks and a full `/tmp`), and the touched files passed again in the main tree (273). 30 rounds, no traceback, error, liveness guard or game-gone line. On this session alone the resampled P(brake scores more) is 1.0: a trial with one tagged session has no spread to resample, so the turn brake's share needs the backfilled rounds |

## Live sessions under ADR 236

[ADR 236](../adr/236-the-turn-brake-share-moves-on-score-from-its-backfilled-rounds.md): the turn brake's share follows
score per round, compared within sessions; untagged rounds take their arm from
`test_screenshots/trials/backfill/turn_brake.json` (1,421 rounds in 89 sessions from 1,453 draw lines, 0 ambiguous,
written 2026-12-12 23:47:55).

| Session | Account | Share, from | Rounds brake / control | Score within the session | Crashes a round brake / control | Note |
|---|---|---|---|---|---|---|
| Dry run, 2026-12-12 23:49 | – | 0.50 to 0.40 | 749 / 695 (88 sessions; one, 20:45 to 23:43, tagged, the rest backfilled) | Brake −26.0 a round; P(brake scores more) 0.072; pooled means 562.4 each | – | Built while the loop's 23:45 session (ADR 235 code) flew round 1 |
| The loop's next session, 23:45:27 to 00:24:20 (2026-12-13), `logs/wingman_20261213_002420.log`, `run_20261212_234527_acct1_stats.json` | acct1 (Mirage F1) | 0.50, the fixed share (ADR 235 code, before ADR 236) | 3 / 4, all 7 tagged | Brake 400 a round, control 480: brake −80 | 1.33 (4 in 3) / 1.00 (4 in 4) | The second tagged session. Ended early by `z` in round 7 (pressed 00:21:03) to switch to ADR 236. Gate before the switch: lint clean; the full suite 5,605 passed, 1 skipped, 1 failed. The failure was `test_reward_crate.py::test_a_failed_read_is_none`, unrelated: `test_host_context` and `test_reaction_segments` call `logging.disable(CRITICAL)` on import, and the test read `caplog.text` without `at_level`. Reproduced with those two files alone, fixed with `caplog.at_level`, then 44 passed beside them. `trial-shares` then wrote the first file: `turn brake share 0.500 -> 0.400 on all new rounds; P(brake scores more) 0.064 over 89 sessions, brake less control -26.3 a round within sessions` |
| `make r` relaunched at 00:24:36 to switch to ADR 236, 00:24:41 to 03:40:09 (wingman pid 2815042), `run_20261213_002441_acct1_stats.json` | acct1 (Mirage F1 throughout) | 0.40 from `turn_brake.json`, written 00:24:23 (startup line: `TURNBRAKE TRIAL: share 0.40 from turn_brake.json, written 2026-12-13 00:24:23, P(first better) 0.064 (ADR 236)`) | 10 / 20, all 30 tagged | Brake 508 a round, control 501: brake +7 | 0.50 (5 in 10) / 1.05 (21 in 20) | The first session with ADR 236. 30 rounds; no traceback, error, liveness guard or game-gone line. 10 brake rounds at share 0.40 (12 expected; P of 10 or fewer 0.29): Validation 1 met. `trial-shares` then moved the share `0.400 -> 0.300 on 30 new rounds; P(brake scores more) 0.068 over 90 sessions, brake less control -25.6 a round within sessions`, a full step: Validation 2 met. The same run moved ADR 231's rock share `0.400 -> 0.500` (P 0.527 over 35 sessions) |
| The same loop's next session, 03:42:16 to 05:49:12, `run_20261213_034216_acct1_stats.json` | acct1 (Mirage F1 14, KF-21 3, one unread) | 0.30, written 03:42:12 (startup line: `TURNBRAKE TRIAL: share 0.30 from turn_brake.json, written 2026-12-13 03:42:12, P(first better) 0.068 (ADR 236)`) | 6 / 12, all 18 tagged | Brake 649 a round, control 692: brake −43 | 1.00 (6 in 6) / 1.25 (15 in 12) | 18 rounds. The operator was at the controls from 05:17: 10 untracked key presses in matchmaking queued an Enter, taken at battle entry at 05:21:46 (`source=unknown`: a queued Enter loses its source), then three more `enter` takeovers from `:3` to 05:24:46; 5 takeovers in the session. Those rounds stay in the trial (Design 022 open question 5). The operator's `z` from `:3` (`injected=False`) at 05:49:08 in `GAME_STARTING` stopped wingman, closed the game and ended the loop. `trial-shares` then moved the share `0.300 -> 0.240 on 18 new rounds` (18/30 of a step; Validation 2), P(brake scores more) 0.060 over 91 sessions, brake less control −25.8 a round within sessions. Not relaunched: the operator stopped it |
| The operator's `make r3`, 05:50:33 to 06:13:10, `logs/wingman_20261213_061311.log`, `run_20261213_055033_acct3_stats.json` | acct3 (F-106 Delta Dart) | 0.24, written 05:49:15 | 1 / 3, all 4 tagged | Brake 455, control 455 a round: 0 | – | 4 rounds, no takeover. The operator's `z` from `:3` (`injected=False`) at 06:13:10 in `GAME_WAITING` stopped it. `trial-shares` then moved the share 0.240 to 0.227 |
| The operator's `make r1`, 06:13:20 to 06:28:16, `logs/wingman_20261213_062818.log`, `run_20261213_061320_stats.json` | main prefix (JAS 39 Gripen) | 0.23, written 06:13:14 | 1 / 1, both tagged | Brake 800, control 1,205 (both rounds flown by the operator) | – | 2 rounds, both taken over (`enter` at 06:18:06 and 06:24:13); flown before ADR 237, so no recording. The operator's `z` from `:3` at 06:28:16 in `GAME_LOBBY` stopped it. `trial-shares` then moved the share `0.227 -> 0.220 on 2 new rounds; P(brake scores more) 0.061 over 93 sessions, brake less control -26.3 a round within sessions` |
| The operator's `make r2`, 06:34:19 to 08:03:57, `logs/wingman_20261213_080357.log`, `run_20261213_063419_acct2_stats.json` | acct2 (F-15 Eagle rounds 1-10, Su-30 Strike Flanker 11-14) | 0.22, written 06:28:21 | 5 / 9, all 14 tagged | Brake 453, control 570 a round: brake −117. Wingman's rounds only: brake 391 (4), control 558 (8) | – | 14 rounds. Rounds 11 (control, 667) and 12 (brake, 700) taken over (`enter` at 07:44:15 and 07:49:46), the first recorded by ADR 237. The operator's `z` at 08:03:55 in `GAME_LOBBY` stopped it |
| The operator's `make r1`, 08:04:29 to 08:25:57, `logs/wingman_20261213_082557.log`, `run_20261213_080429_stats.json` | main prefix (F-111 Aardvark) | 0.17, written 08:04:00 | 0 / 3, all 3 tagged | Control only (515, 1,045, round 3 not read) | – | 3 rounds, no takeover. First live session of ADR 238's popup reader. Ended early by `z` at 08:25:02 to switch to the reader's gated version |
| The operator's `make r1`, 08:26:38 to 08:49:26, `logs/wingman_20261213_082640.log` (lost at 08:58:48, replaced by a rotation; this row was read from it before), `run_20261213_082640_stats.json` | main prefix (F-111 Aardvark, Team Deathmatch on Crucible) | 0.17, written 08:26:00 | 1 / 2, all 3 tagged | Brake 465, control 1,563 a round (1,115 and 2,010): brake −1,098 | – | 3 rounds, no takeover; 1,197 a round, the session's best round 12/1/3. The operator relaunched it by hand at 08:26:28 (ADR 238). The operator's `z` at 08:49:25 in `GAME_LOBBY` stopped it. `trial-shares` then moved the share `0.167 -> 0.157 on 3 new rounds; P(brake scores more) 0.038 over 96 sessions, brake less control -29.2 a round within sessions` |
| `make r` (this conversation), 08:58:48 to 09:05:24, `wingman.log` until the next start, `run_20261213_085850_acct1_stats.json` | acct1 | 0.16, written 08:49:29 | 1 / 0, tagged | – (the round's performance panel was not read) | – | Login showed `Connected on a different device`; at 09:01:46 the game was in a match in progress (79 to 42) and wingman flew its last 3.5 min, the scoreboard giving the account 2,430 and 9/2/2 (ADR 238). Stopped by `z` at 09:03:25 (the first `z` lost to a deaf `:3` listener) because the account was in use on another device |
| Three short starts, 09:13:19 to 09:34:13 (`run_20261213_091320_stats.json`; a start at 09:14:45 with no stats file; `run_20261213_093237_acct2_stats.json`) | main, then acct2 | 0.16, written 09:05:27 and 09:14:14 | 0 / 0 | – | – | No rounds: the operator's `z` in `GAME_LOBBY` ended the first and third |
| 09:15:26 to 09:26:56, `logs/wingman_20261213_092656.log`, no stats file | Su-30 Strike Flanker | 0.16, written 09:14:14 | 0 / 1 | Control 855 | – | One round; the log ends without a summary |
| 09:34:23 to 10:29:01, `logs/wingman_20261213_102901.log`, `run_20261213_093423_acct3_stats.json` | acct3 (F-5 Tiger, one F-111 round) | 0.16, written 09:34:17 | 0 / 9 | Control 491 a round | – | The operator's `z` in `GAME_STARTING` at 10:29:00 stopped it |
| 10:29:17 to 13:33:26, `logs/wingman_20261213_133326.log`, `run_20261213_102917_acct1_stats.json` | acct1 (A-4 Skyhawk) | 0.13, written 10:29:04 | 0 / 30 | Control 262 a round | – | 30 rounds to the session cycle; one round taken over (control, 255) |
| 13:33:31 to 14:10:49, `logs/wingman_20261213_141049.log`, `run_20261213_133332_acct1_stats.json` | acct1 (A-4 Skyhawk) | 0.05, the floor, written 13:33:27 | 0 / 6 | Control 162 a round | – | The operator's `z` in `GAME_STARTING` at 14:10:46 stopped it |
| 14:10:59 to 15:01:46, `logs/wingman_20261213_150146.log`, `run_20261213_141100_stats.json` | main (Su-47 Berkut) | 0.05, written 14:10:52 | 1 / 7 | Brake 1,215, control 401 a round | – | Three rounds taken over (control 355 and 555, brake 1,215). The operator's `z` in `GAME_STARTING` at 15:01:45 stopped it |
| 15:02:02 to 15:18:23, `logs/wingman_20261213_151823.log` (rotated at the next start), `run_20261213_150203_stats.json` | main (Su-47 Berkut) | 0.05, written 15:01:49 | 0 / 3 | Control 175 a round | – | The operator's `z` in `GAME_STARTING` at 15:18:22 stopped it. From 13:33 the share sits at its 0.05 floor: 1 brake round in the 57 since 09:05 |
| `make r3` (this conversation), 15:44:25 to 16:19:37 (wingman pid 1610775), `logs/wingman_20261213_161939.log`, no stats file | acct3 (F-5 Tiger) | 0.06, written 15:18:26, P(brake scores more) 0.056 | 0 / 6 | Control 163 a round (75, 155, 0, 50, 650, 50) | – | First session of ADR 238's fourth popup reader; gate 5,743 passed at 15:44. 19 deaths on the scoreboard; of the 18 death cards read, 17 were shoot-downs and 1 a crash. Ended when the operator started `make r3` from their terminal at 16:19:37, which closed its game and display |
| The operator's `make r3`, 16:19:44 to 18:12:22, `logs/wingman_20261213_181226.log`, `run_20261213_161944_acct3_stats.json` | acct3 (F-5 Tiger 15 rounds, then MiG-23, F-4 Phantom, J35 Draken) | 0.06, written 15:18:26 | 1 / 17 scored (round 1 has no scoreboard) | Brake 200, control 278 a round | – | The same working tree (the fourth popup reader). Rounds 15 to 18 were taken over (497, 885, 805, 505). A `z` in `GAME_LOBBY` at 18:12:21 stopped it |
| `make r2`, 18:12:42 to 18:57:09, `logs/wingman_20261213_185713.log`, `run_20261213_181242_acct2_stats.json` | acct2 (Su-30 Strike Flanker) | 0.05, written 18:12:29, P 0.053 | 0 / 7 | Control 661 a round (350, 400, 770, 880, 880, 550, 800) | – | No takeover. First session of ADR 240's flight state (its first version). A `z` in `GAME_STARTING` at 18:57:08 stopped it |
| `make r`, 18:57:25 to 19:07:01, `logs/wingman_20261213_190702.log`, `run_20261213_185725_stats.json` | main (Lightning F53) | 0.05, written 18:57:16, P 0.05 | 0 / 1 | Control 1,395 | – | Taken over from 19:00:48 to the round's end (K/D/A 7/6/0). A `z` in `GAME_STARTING` at 19:07:01 stopped it |
| `make r2` (this conversation), 19:40:59 to 22:39:10 (wingman pid 2149179), `logs/wingman_20261213_224130.log`, `run_20261213_194059_acct2_stats.json` | acct2 (Su-30 Strike Flanker) | 0.05, written 19:07:05, P 0.048 | 2 / 30 | Brake 488 (425, 550), control 516 a round | – | First session of ADR 241; no takeover, so no pictures. Rounds 5 and 6 drew brake (4 brake in 55 draws at 0.05 to 0.06 today, P of 4 or more about 0.3). ADR 238's popup reader named 68 of 78 kills (87%), within one kill in 28 of 30 rounds. Ended at its 30-round boundary (ADR 202) |
| The same `make r2` loop's next session, 22:41:36 to 23:42:59 (wingman pid 2501431), `logs/wingman_20261213_234302.log`, `run_20261213_224136_acct2_stats.json` | acct2 (Su-30 Strike Flanker) | 0.05, written 22:41:32, P 0.048 | 0 / 10 | Control 670 a round | – | Rounds 7 and 8 taken over (400, 1,700). ADR 241's first pictures: 70 kept, 0 missed, a median 16 ms after the press. The operator's `z` in `GAME_WAITING` at 23:42:59 stopped it. The popup reader named 27 of 37 kills (73%) |
| The operator's `make r3`, 23:43:14 to 00:33:21, `logs/wingman_20261214_003622.log`, `run_20261213_234314_acct3_stats.json` | acct3 (Mirage 2000) | 0.05, written 23:43:05, P 0.051 | 0 / 7 | Control 576 a round. Rounds 1 to 4 taken over (1,095, 640, 835, 1,050: 905 a round); wingman's rounds 5 to 7 scored 110, 50 and 250 (137 a round) | – | The same working tree (ADR 241 on). The XKey listener was deaf from 23:43 to 23:46:19, then restarted. 86 pictures, 0 missed, a median 17 ms after the press. Ended by Backspace (standby) at 00:33:21 |
| The operator's `make r3`, 00:39:07 to 01:08:29, `logs/wingman_20261214_010834.log`, `run_20261214_003908_acct3_stats.json` | acct3 (F-111 Aardvark round 1, F-100 Super Sabre 2 to 4) | 0.05, written 00:36:25, P 0.051 | 0 / 4 | Control 691 a round. Round 1 taken over (990); wingman's rounds 2 to 4 scored 265, 460 and 1,050 (592 a round) | – | 64 pictures, 0 missed. The operator's `z` in `GAME_STARTING` at 01:08:29 stopped it |
| The operator's `make r`, 01:08:45 to 01:36:49, `logs/` after the 01:58 start, `run_20261214_010845_stats.json` | main (JAS 39 Gripen rounds 1 and 2, F-14 Tomcat 3, F/A-18 Hornet 4) | 0.05, written 01:08:37, P 0.047 | 0 / 4 | Control 617 a round (710, 560, 545, 652), all four rounds taken over | – | 118 pictures, 0 missed, a median 17 ms. The operator's `z` in `GAME_WAITING` at 01:36:49 stopped it |
| `make r3` (this conversation), 01:58:59 to 03:01:22 (wingman pid 2926976), `logs/wingman_20261214_030123.log` | acct3 (F-100 Super Sabre) | 0.05 | 0 / 9 | Control 238 a round (50, 100, 0, 50, 720, 820, 155, 50, 200) | – | Meant to be the first session of ADR 242's `LOWAIR:` shadow, but no line was logged: the shadow was wired through ADR 214's escape, which the setter drops while that trial is off. No takeover. Ended early by `z` at 02:58:18 to switch to the fix (gate 5,801 passed) |
| `make r3` (this conversation), 03:01:38 to 06:16:15 (wingman pid 3059045), `logs/wingman_20261214_061836.log` | acct3 (F-100 Super Sabre) | turn brake 0.054, written 03:01:26 | 1 / 29 | Brake 200, control 318 a round | – | First session with ADR 242's shadow logging: 3,705 `LOWAIR:` lines, no suppression. No takeover. 30 rounds to the session cycle |
| The same `make r3` loop's next session, 06:18:42 to 07:10:52 (wingman pid 3438656), `logs/wingman_20261214_071058.log` | acct3 (F-100 Super Sabre) | 0.05, written 06:18:38, P 0.05 | 0 / 7 | Control 296 a round (710, 300, 305, 400, 105, 155, 100) | – | 1,094 `LOWAIR:` lines, no suppression, no takeover. The operator's `z` from `:3` (`injected=False`) in `GAME_STARTING` at 07:10:52 stopped it |
| The operator's `make r2`, 07:15:29 to 07:17:02 (wingman pid 3551713), `logs/wingman_20261214_071733.log` | acct2 (Su-30 Strike Flanker) | – | 0 / 0 | – | – | No round: the operator's `z` from `:3` in `GAME_WAITING` at 07:17:02 stopped it |
| The operator's `make r1`, 07:38:28 to 07:39:39 (wingman pid 3590367), `logs/wingman_20261214_073952.log` | acct1 | – | 0 / 0 | – | – | No round. The lobby read as no known crop for 10 s (`Lobby quick-scan: … stall threshold reached`, `GAME_LOBBY blackout`); the operator's `z` from `:3` at 07:39:39 stopped it |
| The operator's `make r`, 07:40:32 to 07:59:01 (wingman pid 3595738), `logs/wingman_20261214_075914.log` | acct1 (Su-57 Felon; the recorder's folder is `20261214_074033_acct1`) | 0.05, written 07:39:55, P 0.049 | 0 / 2 | Control 1,125 a round (1,131 and 1,118), both rounds taken over | – | The same tree (ADR 241 and 242 on). 74 pictures, 0 missed, a median 14 ms. Ended by Backspace (standby) at 07:59:01 |
| The operator's `make r3`, 08:07:35 to 08:32:38 (wingman pid 3648148), `logs/wingman_20261214_083238.log` | acct3 (F-100 Super Sabre) | 0.05, written 07:59:16, P 0.051 | 0 / 4 | Control 155 a round (50, 0, 115, 455) | – | No takeover; 388 `LOWAIR:` lines, no suppression. The operator's `z` from `:3` in `GAME_STARTING` at 08:32:38 stopped it |
| The operator's `make r1`, 08:32:49 to 09:04:50 (wingman pid 3702988), `logs/wingman_20261214_090455.log` | main prefix (F/A-18 Hornet, then Lightning F53; the recorder's folder `20261214_083249` has no account tag) | 0.05 | 0 / 5 (round 1 unscored) | Control 1,310 a round (550, 1,125, 2,285, 1,280), all five rounds taken over | – | The same tree (ADR 241 and 242 on). 178 pictures, 0 missed, a median 17 ms. The operator's `z` in `GAME_STARTING` at 09:04:50 stopped it |
| `make r3` (this conversation, the operator's `/iterate using 'make r3'`), 09:06:01 to 11:20:52 (wingman pid 3770766), `logs/` (rotated at the next start) | acct3 (F-111 Aardvark; one F-100 reading at start) | turn brake 0.05, written 09:04:58, P 0.046 | 1 / 18 | Brake 230, control 814 a round (781.5 over all 18; K/D/A 74/61/24) | – | The same tree as the 02:58 gate (5,801 passed; nothing changed since). No takeover. 2,370 `LOWAIR:` lines, no suppression. After round 18 (11:05:52) MetalStorm showed "Maintenance in Progress" instead of the lobby; wingman clicked TRY AGAIN until the liveness guard's 900 s hard limit ended the session at 11:20:52. The jet, not the code, is the likely cause of the high score (Score per round by jet) |
| `make r3` (this conversation), 11:21:39 to 11:25:56, `logs/wingman_20261214_112557.log` | acct3 | – | 0 / 0 | No round | – | Relaunched after the maintenance stop. The game came back to "Maintenance in Progress" (wingman clicked TRY AGAIN). At 11:25:56 the operator's launch closed `:3`: the key listener lost its display, and the process aborted on `XIO: fatal IO error` with "corrupted double-linked list" (make exit 134), so no summary or stats were written |
| The operator's `make r1`, 11:38:25 to 11:38:39, `logs/wingman_20261214_113840.log`, `run_20261214_113825_stats.json` | main prefix | – | 0 / 0 | No round | – | The operator's `z` in `GAME_UNKNOWN` at 11:38:38 stopped at once and closed the game and `:3` (server maintenance still on) |
| The operator's `make r1`, 11:40:07 to 11:41:36, `logs/wingman_20261214_114138.log` | main prefix | – | 0 / 0 | No round | – | Maintenance over: `GAME_LOBBY` at 11:40:22, matchmaking at 11:40:23. The operator's `z` in `GAME_STARTING` at 11:41:36 stopped at once and closed the game |
| The operator's `make r3`, from 11:41:49, `wingman.log` | acct3 (F-5 Tiger at round 1) | | | | | The same tree as the 02:58 gate, with ADR 242's shadow. Still running at the pause (2026-12-14 11:50, round 1, control arm); this row was not filled. Its log rotates into `logs/` at the next start, and its stats file is `run_20261214_1141*_acct3_stats.json` |
| `make r3` (this conversation, `/iterate using 'make r3'`), from 02:12:58 on 2026-12-18 (wingman pid 1902070), `wingman.log` | acct3 | | | | | Gated tree (5,824 passed, 1 skipped): the operator's uncommitted work, plus ADR 243's range check moved into `special_weapon.py` for the size ratchet, with no change in behaviour. Watch: the F-5 arrows path and the usual failures |
