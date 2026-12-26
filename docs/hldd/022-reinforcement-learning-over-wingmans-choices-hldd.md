# Design 022 — Reinforcement Learning Over Wingman's Choices

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-11-29 | 1.9.5           |

Operator, 2026-11-29: "create an HLDD doc for implementing RL". This came after asking whether
[Design 017](017-terrain-map-from-flight-footage-hldd.md) had become reinforcement learning, and whether RL
should come after Design 017's refinement.

## Revision (2026-12-13, evening, version 1.10.0): the launch gap is in every missile, and needs the picture

Operator, 2026-12-13: "develope hldd22, make architectural changes if necessary". Item 4 of the revision
below puts missile launches first (kills, 351 points of the gap). Measured on the logs of 2026-12-05 to
2026-12-13 (`Ammo missiles:` falls as launches, the scoreboard's kills, gun kills included):

- **The operator's launches kill twice as often in every guidance class.** Kills a launch: active radar
  0.38 against wingman's 0.19, heat-seeking 0.31 against 0.19, semi-active radar 0.33 against 0.21. So it
  is not semi-active missiles losing the lock that wingman fails to hold (`MAINTAIN LOCK`).
- **Wingman launches as soon as the game lets it.** The chase presses `f` every engage cycle while it has
  missiles, and a press with no lock launches nothing (ADR 144). Its launches went out at a median 4.4 km
  (p90 8.3). Where ADR 238's popup reader ran, a kill followed within 15 s of 27 to 32% of those under
  6 km, 20% at 6 to 8 km and 15% beyond.
- **What wingman records cannot give the operator's range at a launch.** The pursuit, and with it
  `TARGETPROJ` and `GUNRANGE`, does not run in a takeover. The 2026-11-04 recording's 960 x 600 JPEG
  frames lose the nameplate: wingman's tracker finds no target on them, and none on a quality-95 JPEG of a
  full-size frame it reads at 1.3 km.

What changes: [ADR 241](../adr/241-the-picture-at-each-operator-fire-press-is-kept.md) extends ADR 237's
recorder. At the operator's first `f` press of each burst it keeps the whole picture, lossless. The
offline analysis runs wingman's `TargetTracker` and `TargetRangeReader` on those pictures and sets the
operator's range and aim against wingman's `TARGETPROJ` at its launches. A difference becomes Design 022's
first launch-rule trial, an arm that holds `f` until the operator's conditions are met, judged on score
within sessions. The score popup reader stays in shadow at 73% of kills named (ADR 238): it times a kill
after a launch, which the analysis needs, and a burst of kills counts once there whatever its size.

**First pictures, split by weapon (2026-12-14, measured; ADR 241's sections from "Early look").** Ten
takeovers produced 156 pictures, with none missed. Pooled over all missiles, the operator seemed to launch
closer (median 1.9 km against 3.3). That difference was the missile mix. With the same missile the range is
about the same: R-77 at 4.7 km for the operator and 4.2 km for wingman, R-73 about 1.2 km against 1.6.
The same missile still hits more often for the operator: in one Su-30 session, 13 of 20 R-77 launches were
followed by a kill within 15 s, against 44 of 99 of wingman's.

The logs of 2026-12-10 to 2026-12-14 compare the two pilots on the same terms (`TRACKPICK`). Wingman keeps
the target nearer the centre after a radar launch than the operator does: 62% of ticks against 42%. It also
refires a second sooner. Neither pilot fires pairs. So range, pace and centring do not explain the gap
for active-radar and heat-seeking missiles, and for those the trial "hold `f` until the operator's range" is dropped. Two leads remain:

- **Target choice:** the target's aspect, whether it is turning, whether another player is engaging it.
  These are in the pictures, not the log.
- **Wingman's semi-active launches:** 0 of 24 were followed by a kill within 15 s, against 13 of 47 for the
  operator. That is far from chance, but it is the smallest sample.
  All 24 are Super 530D launches from one Mirage session, at a median 5.2 km. In that session the
  operator's 530D launches under 2.5 km were followed by a kill 3 times in 10, and those from 2.5 km
  only once in 9. For semi-active missiles, the range at launch is still a candidate.

**Decision (operator, 2026-12-14 01:10): shot selection is parked, and the pursuit path comes next.** The
operator: "we are trying to determine if theres an optimal distance the missiles should fire at? improving
this is dependent on determining from visuals if an enemy is going to fly into cover and if we should save
missiles when … target is moving off screen too quickly … i'd think this is a more difficult problem to
solve than improving flight paths to pursuit while avoiding crashes". The logs of 2026-12-10 to 2026-12-14
agree (measured):

- Saving missiles can change few lives. Wingman ran out of missiles in 469 of 2,930 lives (16%). In the
  other 84% it died with missiles left. Fast-crossing shots, with the marker moving above 150 px/s, are 6%
  of its active-radar launches.
- Wingman launches at the first lock, so the pursuit decides the shot. The operator launches lower: a
  median 935 m above the ground (HUD altitude minus the terrain service's ground) against wingman's
  1,659 m, and 31% of launches under 600 m against 10%. Height alone does not make a missile hit, though:
  wingman's kill rate within 15 s is 31% to 38% at every height. What matters is where the low path puts
  the jet relative to the target.
- Crashes are the same share of deaths for both (24%: 53 of 225 of the operator's lives, 544 of 2,269 of
  wingman's), even though the operator flies much lower. Research 020 measured 6.3 crashes a low hour for
  the operator against 47.2 for wingman.

**Golden paths as the way to fly low (operator, 2026-12-14 01:15).** The operator asked: "wouldnt it make
more sense to follow the golden paths? following a path can help wingman avoid terrain". Three trials have
flown the record already, and all three lost on their own measure:

- ADR 205 and ADR 206 flew golden paths as routes into the re-arm rings. They cost re-arms (49 against 79,
  p 0.012), and 35% of resupply runs crashed against 24% in control.
- ADR 214 flew into known-good air on a terrain warning. That pulled the jet off its target and cost 88
  points a round (p 0.022). A kill is worth about 143 points; a death costs about 41.

ADR 214's query (`KnownAir.known`, the free-airspace record and the golden corridors) was run over the logs
of 2026-12-10 to 2026-12-14 (`low_known_air.py`, measured, in-sample: the record was built from these
logs). Low means under 600 m above the terrain service's ground.

| Ticks with a fix | Low | High |
|---|---|---|
| Operator's takeovers | 3,275, 33% in known-good air | 4,160, 68% |
| Wingman, target tracked | 2,905, 68% | 21,040, 90% |
| Wingman's last fix before a crash | 36, 28% | 53, 60% |

- The record vouches for the air wingman already flies. It covers only a third of the air the operator
  flies low, because one pass makes no FREE cell and few passes go that low. The takeovers do feed it.
- Most of wingman's low crashes (72%) come outside known-good air.

So the record works as permission, not as a route. The chase keeps steering at its target. Inside
known-good air it may follow the target below today's floor; outside it, the floor stays as it is. The
record grows as more passes fly low, the operator's included.

**What a chase climb costs, and why "in known-good air now" is not enough** (`chase_climbs.py`, the same
logs, measured). An emergency climb counts as starting in a chase when the tracker held a target in the 3 s
before it:

- There were 1,672 emergency climbs in chases, about 40 an hour of pursuit. They had four starts: the
  pull-out alarm (306), two terrain warnings agreeing (142), the hard emergency (25), and other emergency
  starts (1,199).
- After 82% to 100% of them, the target was out of the tracker for 5 s or more within 10 s.
- A crash followed within 20 s more often when the jet was in known-good air at the climb's start: after
  21% of pull-out alarms there, against 13% outside it. That held even though the climb was flown.

So the jet's present position says little about the low point that the alarm projects. A rule that lets
the chase go low must check the projected path against known-good air, as ADR 214 scored its way-outs, not
the jet's current position. [ADR 242](../adr/242-the-held-path-is-scored-against-known-good-air-in-shadow.md)
logs that check on every fix in shadow, to be joined to the chase climbs before anything flies.

So the work moves to the low-flight item: a pursuit that follows a target low without crashing. It builds
on ADR 240's flight state and the terrain service (Design 020). ADR 241's pictures keep accumulating at no
cost. The semi-active range lead stays a note until more Mirage sessions have run.

**Where the pursuit work stands at the pause (2026-12-14 noon; resumes the week after).** Measured unless
marked.

- **Chase climbs are too few to close the gap.** ADR 242's shadow joined to 147 chase-breaking climbs over
  59 rounds: 2.5 a round, about 1.4 with a path clear on the mesh. A held path that leaves known-good air
  does so by going below the two-pass floor (26 of 26 rebuilt paths, a median 322 m below). Known-good air
  cannot cover a chase that dives until flights that low have survived. ADR 242's "Where this stands at the
  pause" has the tables. Its Validation 2 is not met (12% against 15%, 6% against under 5%).
- **The larger gap is time on target.** Over the logs of 2026-12-12 to 14, a target was held (`TRACKPICK`
  pass or keep within the last 2 s) on 39% of the operator's battle HUD reads and 15% of wingman's.
  The operator's holds were fewer and longer: 433 holds with a mean of 9.4 s, against wingman's 587 holds
  with a mean of 5.9 s. The jets differ between the operator's sessions and wingman's (`make r1` and `make r`
  carry other jets than `make r3`), so this is not yet like for like. In wingman's own sessions a target is
  held on 16% to 20% of HUD reads, and its median height while not chasing is 1,392 to 1,480 m.
- **Speed is not yet a measured gap.** The operator's 08:32 session flew at a median 1,120 KPH, but in the
  Lightning F.53. Wingman's F-111 session flew at 626 to 654 KPH. The jet confounds the comparison.
- **First step next week: what ends wingman's target holds**, by jet and within sessions that have both kinds
  of round. Candidate causes are a kill, a death, an emergency climb, a resupply run, an evade, and the target
  leaving the view. The first cut (`test_screenshots/demonstrations/tools/hold_ends.py`) is void: its incoming-missile pattern matched
  the analyzer's `incoming_template` debug line on every tick, so it blamed 76% to 95% of the hold ends on
  incoming missiles. Match only the `INCOMING` state change and the evade start. The biggest cause found is
  the next trial's target, judged on score within sessions as Phase 5 does.

**Resumed (2026-12-18): the chase through a missile warning.** Measured over the 101 logs of 2026-12-12 to 18
(1,079 rounds read) with the tools in `test_screenshots/demonstrations/tools/`. A hold is a run of `TRACKPICK`
pass or keep ticks, ended by 5 s or more without a target.

**Two measurement traps, both fixed in the tools.** Every figure here was first computed wrong and is withdrawn
in its earlier form:

1. **Wingman's pursuit runs in `GAME_BATTLE_EJECT`** (HLDD 015 D1: `_scripted_activate_pursuit` fires
   `eject_started`). Over these logs wingman spent 63.1 h in that state against 12.1 h in `GAME_BATTLE`, and the
   operator 6.0 h in `GAME_BATTLE_MANUAL`. Tools that took only `GAME_BATTLE` as wingman's flying counted the
   sixth of it outside the pursuit. That gave "a target on screen 15% of the time against the operator's
   39%", "wingman's holds end in a death 22%", "86 warnings in a chase" and a nose-down asymmetry. None of
   these holds.
2. **A death is timed by `death_time.py`.** It takes the last real HUD reading (`alt=<digits>`) before the HUD
   goes dark for 3 s or more ahead of the `DEATH CARD`. `alt=None` lines go on after a death, and the kill
   camera shows real readings before the card. Both had timed deaths late.

| Over 2026-12-12 to 18 | Operator | Wingman |
|---|---|---|
| Battle HUD reads with a target held in the 2 s before (`target_share.py`) | 40% | 51% |
| Holds, mean length (`hold_ends.py`) | 723, 10.0 s | 7,408, 14.6 s |
| Incoming warnings with a target held in the 2 s before (`reaction_to_incoming.py`) | 313 | 4,198 |
| Target still held 2 s after the warning | 53% | 76% |
| Target still held 8 s after the warning | 17% | 31% |
| A death within 10 s of the warning | 29% | 52% |
| Shot-down deaths with a target held in the 3 s before (`deaths_while_chasing.py`) | 44% of 153 | 65% of 2,404 |
| Missile deaths with a warning in the 10 s before (`chase_death_weapons.py`) | 93% to 97% | 97% in a chase |

- **Wingman holds targets as long as the operator, and longer.** Time on target is not the gap.
- **The gap is what follows a missile warning in a chase** (measured). Wingman keeps the chase, as ADR 181
  orders: it still holds the target 2 s later in 76% against the operator's 53%. A death follows within 10 s
  after 52% of those warnings, against 29%. The commonest killer in wingman's chases is the AIM-54 Phoenix
  (330 of 1,554 missile deaths in a chase).
- **The operator's reaction is not one manoeuvre** (ADR 237 key records, 313 warnings). In the 4 s after the
  warning they held the afterburner 1.45 s, the bank keys 0.92 s (j) and 0.84 s (l), nose down 0.49 s and
  nose up 0.37 s, and kept firing (f 0.53 s, gun 0.60 s). They rolled in 65%, toward the target's side in
  half of those.
- **ADR 163's evade is the precedent.** Breaking the chase to fly ADR 070's evade lost in 2026-10: 61% survival
  against 85% with ADR 164's flare roll in both arms. A new arm must differ from it. The operator's keys
  suggest a hard afterburner turn that keeps shooting, not a fixed evade (inferred).
- **What ended the holds** (`hold_ends.py`): the target left the view 61% for the operator and 55% for
  wingman, an incoming warning 34% and 30%, an emergency climb 0% and 7%, a death 2% and 3%, a kill 3% and 3%.
- **Lost targets leave by the screen's edge more for wingman** (`hold_exit_side.py`): 32% at the edge, 44% of
  those at the bottom, against the operator's 18% and 23%. Nose-down and nose-up steer alike for targets far
  below or above (0.45 s and 0.34 s of key a second, `pitch_duty_by_target.py`).
- `mission=` on the `BT[active]` line is the ACS mission's lock. It is False through a normal pursuit.

**Next:**
1. Set wingman's reaction to a warning in a chase against the operator's, warning by warning: the flare roll
   and the afterburner hold (ADR 184, ADR 128), the turn, and whether it keeps firing.
2. Split the 52% by weapon and range, if the log has them.
3. If the operator's turn is consistent, write a per-round trial arm, unlike ADR 163's evade, judged on score
   within sessions.

**Step 1 done (2026-12-18, 02:30): the reaction, warning by warning** (measured, the same 102 logs). Wingman's
actions come from its own lines (`FLARE ROLL`, `INCOMING — afterburner held`, a drop in `Ammo missiles:`); the
operator's from ADR 237's key records. A key counts when held over 0.2 s in the 4 s after the warning. The
operator's baseline is 811 moments of their chases with no warning within 10 s.

| In the 4 s after | Operator, warning in a chase (313) | Operator, chase, no warning (811) | Wingman, warning in a chase (4,126) |
|---|---|---|---|
| Barrel roll `;` | 33%, about 1.4 s when used | 7% | 77%: the flare roll, held a median 4.9 s |
| Bank `j` or `l` | 53% and 49%, median 2.7 s when banked | 50% and 52%, median 1.9 s | the chase's own steering (ADR 193) |
| Afterburner `e` | 59% | 60% | 73% (`INCOMING` hold) |
| Missile launched | 56% (an ammo drop) | 36% (`f` held) | 45% (an ammo drop) |
| Gun `a` | 37% | 21% | not in the log |

- **The operator does not evade.** A warning hardly changes their flying: they bank, burn and fire about as
  often as in any chase. What changes is a short barrel roll in a third of warnings and more gun.
- **Wingman's flare roll is long** (`flare roll released (…, N s)`, 5,396 rolls over these logs): p25 2.8 s,
  median 4.9 s, p75 7.3 s, p90 9.2 s. It holds until 2 s after the last flare and 2 s after the warning was
  last seen (operator, 2026-11-16, ADR 184), so a volley keeps it held. 1,177 rolls (22%) ended in an
  emergency climb.
- **Within wingman, rolled and unrolled warnings do not separate the cause.** A death within 10 s followed 50%
  with the roll and 59% without, but the roll is refused in an emergency climb and in a takeover, so the
  unrolled warnings are not a control (inferred).
- **Step 3's candidate arm** is a flare roll capped near the operator's length (about 1.5 s) in a chase, with
  the chase steering through it as now. It is unlike ADR 163, which held the chase's axes for an evade until
  the alert was quiet. It changes the operator's 2026-11-16 order for half the rounds, so it waits for the
  operator. The operator agreed on 2026-12-22:
  [ADR 250](../adr/250-in-half-the-rounds-a-flare-roll-begun-in-a-chase-lets-go-at-the-operators-length.md)
  flies it as a per-round trial (`chase_roll`, share 0.5), one roll per warning, judged on score within
  sessions.
- **Step 2 done (02:35): range does not split the 52%; the AIM-54 Phoenix does** (measured, the same logs).
  By the target's range at the warning (`GUNRANGE: km=` within 3 s before): under 1.5 km 52% (748
  warnings), 1.5 to 3 km 52% (892), 3 to 6 km 53% (1,406), 6 km and over 53% (903). The reader runs only in
  wingman's pursuit, so the operator's warnings have no range. Of the deaths within 10 s, the Phoenix killed
  wingman in 18% and the operator in under 3% (not in their ten commonest killers); a crash ended 14% of
  wingman's and 25% of the operator's. Whether the Phoenix gap is wingman's flying or the opponents its
  sessions met is not separated (inferred: the operator's 313 warnings come from fewer sessions).

## Revision (2026-12-13, afternoon, version 1.10.0): low flight needs a path, not a warning

Operator, 2026-12-13: "manual flights mostly fly low to the ground, but currently wingman mainly avoids
terrain by keeping altitude high; for achieving low altitude flight without crashes how can we get to this
point?"

**Height above the ground, measured.** Below, clearance is the HUD altitude minus the terrain service's
ground under the fix; both are mesh y. It covers 106 logs, 2026-12-05 to 12-13: 4.9 h of the operator's
takeovers and 68.2 h of wingman's own flying with a fix. Scripts: `clearance.py` and `crash_warned.py` in
`test_screenshots/demonstrations/tools/` (untracked, beside Research 020's). A crash is a `DEATH CARD: no kill card` line, placed in
the band of the last fix before it. That fix can come seconds before the impact, so a dive from height
counts high.

| Clearance | Operator's time | Wingman's time | Operator's crashes an hour | Wingman's crashes an hour |
|-----------|-----------------|----------------|----------------------------|---------------------------|
| Below 400 m | 22% | 6% | 13 (14 in 1.1 h) | 67 (268 in 4.0 h) |
| 400 to 700 m | 19% | 8% | 20 | 33 |
| 700 to 1,500 m | 36% | 33% | 24 | 22 |
| Above 1,500 m | 23% | 53% | 16 | 7 |

The median clearance is 840 m for the operator and 1,578 m for wingman. Overall both crash about 18 times
an hour, and both are shot down about 47 times an hour. Wingman crashes five times as often an hour below
400 m, so it stays high, and its crashes come at the same rate as the operator's.

**The service sees the ground, and warning is not the use for it** (measured, `crash_warned.py`). A
warning here is a time to impact on the straight-line path (`ttc_y` or `ttc_m`) of 3 s or less, or
`inside_ground`, at any fix in the 6 s before the last one:

| Clearance | Wingman's crashes it warned before | Wingman's ticks warned | Operator's ticks warned |
|-----------|------------------------------------|------------------------|-------------------------|
| Below 400 m | 74% (198 of 268) | 55% | 70% |
| 400 to 700 m | 58% | 26% | 45% |
| Above 700 m | 16 to 23% | 2 to 8% | 15 to 25% |

Down low, terrain is always somewhere ahead on a straight line. The operator flies through a warning on
70% of low ticks and does not crash: they steer along the ground. Every terrain trial so far used the
service as a warning that starts an escape. ADR 174's map warning has sat at its share floor since
2026-12-10, and ADR 214's escape is off. Both crashed less and scored less, because the escape leaves
the fight. On warned ticks the service's `way_out` offers `climb` 45% of the time in the operator's
flying and 58% in wingman's, `hold` 44% and 36%, and a turn 8% and 6%. It chooses among a few fixed
5 s manoeuvres, and none of them follows a valley.

**What wingman needs: a path through the terrain, chosen at every picture** (recommended). It replaces
"warn, then escape" with steering that keeps the clearance in a band while heading for the goal (the
target, a control point, the ring), along the ground as the operator does. In order, each its own ADR:

1. **State at picture rate** (Design 020 Phase 2, not started). At the operator's 967 KPH, telemetry
   every 1.5 to 3 s leaves 400 to 800 m flown blind. ADR 230's glyph reads already give altitude and its
   rate on every picture. Still missing: the position carried between minimap fixes, and the bank from
   the picture. [ADR 240](../adr/240-the-flight-state-is-carried-forward-on-every-picture-in-shadow.md)
   (2026-12-13, shadow) carries the position on every picture. The first live hour showed that the compass
   is the nose, which leads the track flown by about 16 deg in a turn. So the carry takes the fixes' track,
   turned by the compass, and four carries are scored live on the same fixes. The bank is measured on
   recorded frames before it is built.
2. **A path planner over the height map, scored offline.** Over the next 3 to 5 s it samples bank and
   pitch sequences, not five fixed manoeuvres, and scores each on staying in the clearance band,
   progress toward the goal and the turn it costs. Pass marks:
   - on the operator's low flying (ADR 237's keys), it finds a clear path on nearly every tick and
     steers the way the operator did;
   - on wingman's low crashes, it finds a clear path where the flown one hit, in most of them.
3. **Shadow live.** The planner logs its choice every picture against what wingman flew.
4. **It flies as a per-round trial** (Phase 5's machinery). The arm holds a clearance band from the
   operator's (p25 438 m, median 840 m) through cruise and objective approaches. The chase keeps ADR
   181's hold until a later trial. The arm is judged on score within sessions, with crashes an hour
   below 400 m as its safety check (operator 13, wingman 67).
5. **The fixed HUD floors go where the service knows the ground.** The 600 m alarm and the 300 m bypass
   are mesh heights, not clearance. ADR 222 and 231 already put the rock floor in place of the bypass in
   their trial rounds.

The 192 objective points are why this comes second after launches: control points sit low among the
terrain (Research 020). ADR 238's `CAPTURED`, `HOLDING` and `DEFENDED` steps now count those points by
round, so the trial in step 4 can be judged on them as well as on score.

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
| Adaptive trial shares (Phase 5) | Five trials, each by its own ADR. `scripts/trial-shares.py` runs after each session and writes `test_screenshots/trials/<trial>.json`, which only a live run reads (`round_trial.p_first_better`, `p_first_higher`, `next_share`, `read_share`). Shares as of 2026-12-22 04:08, from those files. P is the chance that the first-named arm does better, compared within sessions:<br>- [ADR 211](../adr/211-the-start-climb-trial-moves-its-own-share.md), ADR 204's start climb, on crashes per round, from 2026-12-08: `skip` at 0.94 (P 0.935). `skip` rounds crash 0.94 times as often as `climb` rounds (3,589 rounds against 1,330).<br>- [ADR 221](../adr/221-the-resupply-holdoff-trial-moves-its-share-on-score.md), ADR 172's resupply holdoff, on score per round, from 2026-12-09 18:27: `holdoff` at 0.79 (P 0.794, down from 0.936 on 2026-12-10). It scores 6.7 a round more (5,032 rounds against 3,324).<br>- [ADR 223](../adr/223-the-map-warning-trial-moves-its-share-on-score.md), ADR 174's map warning, on score per round, from 2026-12-10 08:53: `map` at 0.05, the floor (P 0.009). It scores 21.3 a round less (3,044 rounds against 4,918).<br>- [ADR 231](../adr/231-the-pull-out-rock-trial-moves-its-share-on-score.md), ADR 222's rock floor, on score per round, from the first session after 2026-12-11: `rock` at 0.23 (P 0.235). It scores 13.8 a round less (515 rounds against 1,635).<br>- [ADR 236](../adr/236-the-turn-brake-share-moves-on-score-from-its-backfilled-rounds.md) (2026-12-12), the turn brake, on score per round, from the first session after 23:49. Its rounds before ADR 235 count by their draw lines (`scripts/trial-backfill.py`). `brake` is at 0.09 (P 0.092) and scores 19.9 a round less (932 rounds against 2,172).<br>The holdoff's P has fallen the furthest since 2026-12-10. Session-by-session history: [Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md) |
| Per-round trials on the shared class, fixed share | [ADR 222](../adr/222-in-half-the-rounds-the-chase-hold-bypass-measures-the-pull-out-from-the-rock.md) (2026-12-10): in `rock` rounds the chase-hold bypass measures the pull-out from the rock (share 0.5, `pullout_floor` tag). First flown from 01:37:58. D2 was amended from 02:44:51 so that a fix inside the rock gives no rock. **Validation 3 read on 2026-12-10 at 23:20** (Performance 013): over the amended sessions (78 `rock` rounds, 98 `fixed`), `rock` breaks the hold 0.73 times a round against 0.30. It scores 15 a round less within sessions (P(rock scores more) 0.36) and crashes 1.21 times as often (P(rock crashes less) 0.14). No arm wins. Both outcomes lean against the rock floor. Its share follows score from [ADR 231](../adr/231-the-pull-out-rock-trial-moves-its-share-on-score.md) (2026-12-11).<br>[ADR 247](../adr/247-the-chase-aims-ahead-of-a-moving-target-with-every-weapon.md) (2026-12-21): in `lead` rounds the chase steers on the projected lead point with every weapon (`lead_aim`, share 0.5, `lead_arm_*` tags). It copies the operator's aim (ADR 241). It had 81 rounds in each arm by the morning of 2026-12-22, and its score check (Validation 5) needs 100 in each.<br>[ADR 250](../adr/250-in-half-the-rounds-a-flare-roll-begun-in-a-chase-lets-go-at-the-operators-length.md) (2026-12-22): in `short` rounds a flare roll begun in a chase lets go at 1.5 s, the operator's length, and the same warning rolls once (`chase_roll`, share 0.5, `roll_arm_*` tags). It is step 3 of the 2026-12-18 list, and FR-011 is amended for it. Not yet flown |
| Trial registry | Built 2026-12-12 ([ADR 235](../adr/235-every-per-round-trial-is-one-row-of-a-registry.md)): `TRIAL_SPECS` in `wingman/round_trial.py`, one row per per-round trial (12, the turn brake's added). The stats tracker's tag table, `trial-shares.py` and the live run's share files read it. `tests/test_round_trial.py` fails on an arm event with no row |
| Context by jet (Phase 6) | Blocked: it splits Phase 3's posteriors. For the per-round trials, measured not to help (revision of 2026-12-12) |
| Operator benchmark (Goal 0) | Measured 2026-12-13 ([Performance 014](../performance/014-rounds-the-operator-flies-score-twice-wingmans.md)): takeover rounds 1,033 a round, wingman 445; within sessions 529 below |
| Low flight (Phase 7, second gap) | Measured 2026-12-13 (revision of that afternoon): below 400 m above the ground the operator flies 22% of the time and crashes 13 times an hour, wingman 6% and 67. The terrain service warned before 74% of wingman's low crashes, but also on 70% of the operator's low ticks, so a warning cannot gate low flight. Step 1, state at picture rate (Design 020 Phase 2), built 2026-12-13 in shadow: [ADR 240](../adr/240-the-flight-state-is-carried-forward-on-every-picture-in-shadow.md), `wingman/flight_state.py`, `STATE:` and `FLIGHTSTATE:` lines. Next: its live Validation, then a path planner over the height map scored offline on ADR 237's demonstrations |
| Operator demonstrations (Phase 7) | Recording built 2026-12-13 ([ADR 237](../adr/237-every-takeover-records-the-operators-keys.md)): `wingman/takeover_record.py` writes the operator's keys and buttons through each takeover to `test_screenshots/demonstrations/<session>/input.csv`. On from the operator's `make r2` session (acct2) started 06:34:19. Wingman logs no kill as it happens, only the scoreboard's count a round, so [ADR 238](../adr/238-the-score-popup-is-read-as-events-in-shadow.md) (2026-12-13, shadow) reads the game's score popup as time-stamped events (`SCOREPOP:` steps: `DESTROYED`, `CAPTURED`, `HOLDING`, `DEFENDED`). Its first version read only the line under the total. A kill's popup stacks bonus lines (`KILL STREAK x2`, `Savior`) over `DESTROYED`, so it named 2 of a round's 7 kills (08:26 session). The second reads the whole stack and saves each step's crop. Its first live round (09:01) read an enemy's `F-14` label and the end-of-round scoreboard as steps, so the third takes the total and its lines only where the popup puts them, and reads all six of those crops right. Next: once its kills match the scoreboard, the launches before each `DESTROYED`, the operator's against wingman's The fourth version (live from 15:44) named 38 of 52 kills over 25 rounds (73%); its total is the life's running score, and a burst of kills reads as one step. Launch analysis, first part (revision of the evening): kills a launch trail by half in every guidance class, and the operator's launch range is not recorded. [ADR 241](../adr/241-the-picture-at-each-operator-fire-press-is-kept.md) (2026-12-13) keeps the picture at each of the operator's `f` bursts, lossless, under `<session>/shots/`. Next: 100 bursts read with wingman's tracker and range reader, against its launches |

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
- [ADR 247](../adr/247-the-chase-aims-ahead-of-a-moving-target-with-every-weapon.md): a per-round trial
  that copies the operator's aim. The chase leads a moving target with every weapon.
- [ADR 250](../adr/250-in-half-the-rounds-a-flare-roll-begun-in-a-chase-lets-go-at-the-operators-length.md):
  step 3 of the 2026-12-18 list. In half the rounds, a flare roll in a chase stops at the operator's length.
- [Design 020](020-terrain-service-from-the-maps-own-geometry-hldd.md): the position fix every decision rests
  on.
- [Design 018](018-score-per-round-in-grafana-hldd.md): score per round. It is a report, and since the
  2026-12-09 revision it is also a per-round trial's outcome, compared within sessions. It is never a
  reward for decisions inside a round.
- [Performance 014](../performance/014-rounds-the-operator-flies-score-twice-wingmans.md): the operator's rounds
  against wingman's, Goal 0's benchmark, and how the operator flies differently.
- [Research 020](../research/020-the-operators-flying-as-the-terrain-reference.md): the 2026-11-04 recording of
  the operator's keys and its recorder, which Phase 7 builds into every takeover.
