# ADR 241 — The Picture at Each of the Operator's Fire Presses Is Kept

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-13 | 1.10.0          |

The second build of [Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md) Phase 7,
after [ADR 237](237-every-takeover-records-the-operators-keys.md)'s key recording. Kills are 351 points of
the 588-point gap between the operator's rounds and wingman's
([Performance 014](../performance/014-rounds-the-operator-flies-score-twice-wingmans.md)). Design 022 orders
missile launches first and says to measure the operator before copying them.

## Decision

- **D1. During a takeover, the operator's press of a fire key saves the picture.** When the ADR 237
  recorder writes a `kdown` of a key in `demonstration.shot_keys` (`[f]`) that wingman did not press, it
  asks a worker thread of its own for the picture. The worker grabs it through `Capture.grab_from_thread`
  and writes it whole, as PNG, to `<demonstration.dir>/<session>/shots/<press time>_<key>.png`. The press
  time is the Unix time of the `input.csv` row, so each picture joins its row exactly.
- **D2. At most one a `shot_gap_s` (1.0 s).** The operator taps `f` two or three times within 0.3 s for one
  launch. The first tap of a burst takes the picture.
- **D3. Lossless, under the capture budget.** A picture is about 3 MB. `shots/` alone is under the capture
  budget (1,000 files or 2,048 MB a folder, and the 10 GB free-space floor). `input.csv`, beside it, stays
  outside the budget as ADR 237 D4 decided.
- **D4. Config.** `demonstration.shot_keys` is `[]` in the schema and `[f]` in `config.yaml`.
  `demonstration.shot_gap_s` is 1.0. The recorder logs at stop how many pictures it kept and missed, and
  the median time from press to grab.

## Why

**The operator's launches hit twice as often, in every guidance class** (measured, logs of 2026-12-05 to
2026-12-13; a launch is a fall of 1 or 2 in `Ammo missiles:`, its weapon the last `wpn=`; a round counts
when one guidance has 80% or more of its launches; kills are the scoreboard's, gun kills included):

| Guidance | Operator rounds | Launches | Kills a launch | Wingman rounds | Launches | Kills a launch |
|---|---|---|---|---|---|---|
| Active radar (AIM-54, AIM-120, R-77, Meteor) | 10 | 126 | 0.38 | 216 | 3,181 | 0.19 |
| Heat-seeking (AIM-9, R-73, R-60, Magic, Red Top) | 7 | 132 | 0.31 | 117 | 886 | 0.19 |
| Semi-active radar (Sparrow, Skyflash, R-27R, R-24R) | 9 | 144 | 0.33 | 165 | 2,226 | 0.21 |

Scripts (untracked, beside Research 020's): `launch_by_weapon.py`, `launch_compare.py` and, for the
pictures, `operator_shots.py`, in `test_screenshots/demonstrations/tools/`.

Semi-active missiles need the launcher to hold the lock until impact (`MAINTAIN LOCK` under the
crosshair). If wingman lost them by turning away, its semi-active kills a launch would fall below the
others. They do not, so the gap is in where and when the launches are made, not in one kind of missile.
Where the score popup reader ran (ADR 238, 2026-12-13), a `DESTROYED` step followed within 15 s of 46% of
the operator's active-radar launches and 25% of wingman's. The figures were 50% and 31% for heat-seeking.

**Wingman launches wherever the game first lets it.** The chase presses `f` on every engage cycle (about
0.3 s) while it has missiles (`controller.py`, "Design 021: a missile left the rail"). A press with no lock
launches nothing (ADR 144), so each launch goes out at the first moment a missile and a lock coincide.
At wingman's 9,079 launches from 2026-12-10 to 2026-12-13, the tracked target was at a median 4.4 km
(p10 1.1, p90 8.3) and 39 px from the frame's centre. Where the popup reader ran, a kill followed 27 to
32% of launches under 6 km, 20% at 6 to 8 km and 15% beyond 8 km.

**Range alone does not close it** (measured, 687 of wingman's launches on 2026-12-13 with the popup
reader and a tracked target). By range and the target's speed across the screen (`TARGETPROJ` `v=`), the
best cell, under 3 km and under 40 px/s, was followed by a kill 37% of the time (22 of 60). Beyond 6 km it
was 16 to 20%, and for targets crossing at 150 px/s or more 20%. The operator's launches were followed by
a kill 41% of the time over all ranges (40 of 98). So the pictures are read for more than the range: the
lock text under the crosshair, which target is in the lock circle, and how far it lies inside it.

**The operator's launch range cannot be read from what is recorded.** During a takeover the pursuit does
not run, so no `TARGETPROJ` or `GUNRANGE` line is written. `TRACKPICK` comes once a tick, without a
range. The 2026-11-04 recording (Research 020) kept 7,889 takeover frames at up to 4 a second, with 1,044
operator `f` presses. Those frames are 960 x 600 JPEGs, and on them, upscaled, wingman's `TargetTracker`
found no nameplate (108 red pixels where a nameplate gives about 2,000). On the 1920 x 1200 fixture
`tests/fixtures/gun_range/f106_1p3km_full.png` it finds the target and `TargetRangeReader` reads 1.3 km.
A quality-95 JPEG of the same frame loses the target. Hence whole, lossless pictures.

**Why save pictures, not run the readers live in a takeover.** The readers then run offline on the same
pictures with any later reader, such as the lock text, the target's aspect or a second target, at no cost
to the session. A shot is one grab and one PNG write on a worker thread. A burst a second is at most about
3 MB a second of takeover.

## Consequences

- The capture adds one grab per kept picture, on the shot worker. The frame observers (ADR 230's) see it as
  one more picture.
- Disk: the operator pressed `f` 1,080 times in the takeovers of 2026-12-13. With D2's gap that is a few
  hundred pictures a day, about 1 GB. The budget caps each session's `shots/`.
- `main()` grows by one line, the `grab_fn` argument (ADR 229's ratchet).
- Nothing reads the pictures live. The offline analysis runs `TargetTracker` and `TargetRangeReader` on
  each one, and sets the operator's range and aim at the press against wingman's `TARGETPROJ` at its
  launches.

## Validation

1. **Pictures are kept.** Over the next session with a takeover, the `TAKEOVER RECORD:` stop line counts
   pictures for 90% or more of the operator's `f` bursts in `input.csv`, a median under 100 ms after the
   press.
2. **The readers read them.** On 80% or more of the pictures with a red nameplate in the lock circle,
   `TargetTracker` finds a target and `TargetRangeReader` reads its range.
3. **The analysis.** Once 100 or more operator launches (falls in `Ammo missiles:` during a takeover) have a picture within 2 s before them, the operator's range and aim at the
   press are set against wingman's at its launches in a `docs/performance/` document. If they differ, the
   launch rule that copies the operator becomes a per-round trial on score (Design 022, revision of
   2026-12-13, item 2).

## First takeover (2026-12-13 23:26:44, the `make r2` loop's session from 22:41, measured)

- **Pictures are kept.** In the first 90 s the operator pressed `f` 96 times and 19 pictures were kept, about
  3.3 MB each, with no error. The operator presses `f` through a whole attack run, every 0.2 to 0.3 s, as
  wingman does. So the pictures are a once-a-second film of each run, not the launch itself. The launch is
  the fall in `Ammo missiles:`. All 9 launches by 23:30:22 had a picture within 2 s before the fall, which
  lags the launch by up to about 1.5 s (one OCR tick).
- **The tracker's acquisition gate is the wrong test for a picture read cold.** With the live settings,
  `TargetTracker` found a target in 9 of the 19 pictures. Two of the misses held a red nameplate in the lock
  circle (`[] Col / 2.4km / F-15`, `5.7km`) that counted 16 and 18 glyphs. A new lock needs 20
  (`red_mass_nameplate_min_glyphs`), and a held one 8. Live, a pilot with a short name is only ever kept,
  never acquired. Over the 30 rounds before, wingman's pursuit rejected a cluster of 12 to 19 glyphs on 292
  ticks against 11,213 accepted, so that costs it about 2.5% of its sightings. `operator_shots.py` reads
  cold pictures at 12 glyphs, which stands in for "acquired earlier, kept now". The tracker's own comment
  measures junk at 7 glyphs or fewer, with 8 to 9 on two frames. At 12 it found a target in 18 of 19 and read
  the range in 15 (Validation 2's bar is 80%).
- **The first launches.** The nearest picture before each of the first six launches shows the target at
  1.4, 0.81, 1.2, 6.3, 5.0 and 4.6 km. Too few to set against wingman's median of 4.4 km. Validation 3
  counts launches joined to a picture, not bursts.

**Validation 1 at the session's stop** (23:43:00): `70 picture(s) at the operator's fire presses, 0 missed,
grabbed a median 16 ms after the press`, over two takeovers (rounds 7 and 8, scoring 400 and 1,700). Met for
this session.

## Early look (2026-12-14 00:10, 64 operator launches, measured)

Two sessions with pictures: the `make r2` session from 22:41 (Su-30, 24 launches) and the operator's
`make r3` from 23:43 (Mirage 2000, 40 so far). For each launch, the newest picture in the 3 s before the
`Ammo missiles:` fall with a readable range (a median 1.6 s before the fall, which itself lags the launch by
up to about 1.5 s), read at 12 glyphs. Script: `operator_launch_ranges.py` beside `operator_shots.py`.

| | Operator (49 of 64 launches read) | Wingman (639 launches, the sessions of 2026-12-13 from 16:19 to 23:43, `TARGETPROJ`) |
|---|---|---|
| Median range | 1.9 km | 3.3 km |
| p25 to p75 | 1.2 to 5.0 km | 1.8 to 5.1 km |
| Under 3 km | 30 (61%) | 45% |
| Beyond 6 km | 5 (10%) | 9% |

- The operator's ranges fall in two groups: 30 from 0.5 to 2.6 km, and 19 from 4.2 to 6.4 km, with none
  between 2.6 and 4.2 km.
- 61% against 45% under 3 km is about two standard errors at n = 49. The jets differ too: the operator's
  launches are Su-30 and Mirage 2000, wingman's mostly Su-30 and F-5. Not yet the analysis Validation 3 asks
  for.
- 15 launches have no reading: 11 with a garbled range (`589150kkm`, `045475kmkm9`, likely the lock circle or a
  second nameplate across the digits), 3 with no picture and 1 with no target.

### By weapon: the early look's difference was the missile mix (2026-12-14 00:40, measured)

The early look pooled every missile. The game grants a heat-seeking lock only close in, so the launch range
follows the weapon. Split by the `wpn=` before each launch:

| Weapon | Operator: launches read, median range, under 3 km | Wingman (2026-12-13 16:19 to 23:43): launches, median, under 3 km |
|---|---|---|
| R-77 Adder (active radar, Su-30) | 18, 4.7 km, 7 | 491, 4.2 km, 25% |
| R-73 Archer (heat-seeking, Su-30) | 4, 0.7 to 1.7 km | 129, 1.6 km, 98% |
| R.550 Magic (heat-seeking, Mirage 2000) | 8, about 1.3 km | none |
| Super 530D (semi-active radar, Mirage 2000) | 19, 2.4 km, 11 | none read |

With the same missile the operator launches at about wingman's range. The two groups of the early look are
the Mirage's close Magic and Super 530D shots against the Su-30's R-77 shots. **The launch range is not the
difference.**

**The same missile hits more often for the operator.** In the same session and jet (the `make r2` session
from 22:41, Su-30), a `DESTROYED` step followed within 15 s of 13 of the operator's 20 R-77 launches (65%)
and of 44 of wingman's 99 (44%). In the operator's `make r3` (Mirage 2000), it followed 6 of the operator's
27 Super 530D launches and none of wingman's 22. Semi-active missiles need the target held in the lock
circle until impact. The analysis now runs per weapon, and the next measurement is what each pilot does
after the launch. Per-launch rows: `operator_launches_20261214.csv` beside the scripts.

**What wingman does after a launch** (`after_launch.py`, wingman's launches of 2026-12-10 to 2026-12-14,
measured): the share of the 8 s after a launch with the tracked target within 150 px of the frame's centre.
It was 61% for active radar (4,629 launches), 44% for semi-active radar (1,167) and 25% for heat-seeking
(1,971). Where the popup reader ran, active-radar launches followed by a kill held 53%, those without 48%.
Whether 150 px is inside the lock circle is not measured (the circle's size changes with the weapon), so
this does not yet say that wingman drops semi-active missiles. The operator's side is in the pictures taken
after each launch, which is the next measurement.

### After the launch, like for like (2026-12-14 00:45, measured)

`TARGETPROJ:` is logged only in pursuit, so the operator has none. `TRACKPICK:` is logged on every tick, in a
takeover too. `after_launch_both.py` counts a tick as held when the tracker passed or kept a target and its
`sel=` lies within 150 px of the frame's centre. It then takes the share of held ticks in the 8 s after each
launch. The logs are those of 2026-12-10 to 2026-12-14. The kill column counts launches followed within 15 s
by a `DESTROYED` step, in the sessions where the popup reader ran.

| Pilot, guidance | Launches | Target held near centre, mean (median) | Kill within 15 s |
|---|---|---|---|
| Operator, active radar | 285 | 42% (40%) | 25/46 (54%) |
| Wingman, active radar | 5,424 | 62% (71%) | 305/795 (38%) |
| Operator, heat-seeking | 328 | 31% (20%) | 17/32 (53%) |
| Wingman, heat-seeking | 2,404 | 25% (15%) | 141/433 (33%) |
| Operator, semi-active radar | 167 | 41% (40%) | 13/47 (28%) |
| Wingman, semi-active radar | 1,191 | 60% (68%) | 0/24 (0%) |

- **Wingman keeps the target nearer the centre after a radar launch than the operator does**, and kills
  less. Keeping the target centred is not the operator's edge.
- **Wingman's semi-active launches followed by no kill: 0 of 24** (R-24R, R.530 and Super 530D). The
  operator's were followed by 13 of 47. If wingman's rate were the operator's 28%, 0 of 24 would happen
  about 4 times in 10,000. Of all the per-guidance numbers, this is the one that is far from chance. It is
  also the smallest sample, so it is a lead, not a verdict.
- The 15 s window counts a kill once for every launch in the 15 s before it, so a pilot who fires in quick
  succession gets more launches counted per kill. The round-level kills per launch (operator 0.33 to 0.38
  against wingman 0.19 to 0.21 in every class) does not have this overlap.
- `TRACKPICK` misses short pilot names (acquisition needs 20 glyphs). Whether 150 px lies inside the lock
  circle is not measured.

**Before the launch, and the next one** (`before_launch_both.py`, same logs, measured):

| Pilot, guidance | Two missiles in one fall | Next launch within 4 s | Median gap to the next launch | Target off centre at launch, median |
|---|---|---|---|---|
| Operator, active radar | 2% | 50% | 4 s | 42 px |
| Wingman, active radar | 0% | 60% | 3 s | 33 px |
| Operator, heat-seeking | 8% | 43% | 6 s | 62 px |
| Wingman, heat-seeking | 1% | 49% | 4 s | 79 px |
| Operator, semi-active radar | 1% | 31% | 9 s | 74 px |
| Wingman, semi-active radar | 1% | 20% | 8 s | 41 px |

- Neither pilot fires pairs, and both refire at about the same pace: wingman is a second sooner.
- The target's speed across the screen before the launch can be measured only for wingman. A takeover's
  `TRACKPICK` ticks are too far apart for the operator. Wingman's active-radar launches with the marker
  moving under 150 px/s were followed by a kill 39% of the time (290/738). Above 400 px/s, 1 of 7 were.
- `sarh_after.py`: the selected weapon's name changes within 8 s of about 55% to 75% of launches, for both
  pilots and every guidance. Much of that is OCR spelling (`AIM-gM_Sidewinder`, `R,53o`), so the name
  changing is not a difference between the pilots. Wingman launches semi-active missiles at a median
  4.9 km (`TARGETPROJ`, 1,083 launches) and active-radar ones at 5.5 km.

So with the same missile, the operator launches at about the same range and refires at about the same
pace, yet keeps the target less centred afterwards, and still kills more. Range, pace and centring do
not explain the gap. What these logs cannot show is which target each pilot shoots at: its aspect, whether
it is already engaged, and whether it is turning. Those are in the pictures. Wingman's semi-active launches
are the sharpest lead.

### Super 530D, the operator's against wingman's in one session (2026-12-14 01:00, measured)

All 24 of wingman's semi-active launches with the popup reader running come from one session: the
operator's `make r3` on the Mirage 2000 from 23:43 (`logs/wingman_20261214_003622.log`), between 00:12 and
00:29. They are all Super 530D, at a median 5.2 km (`TARGETPROJ`), and only one is under 3 km. Most come in
pairs: one at about 6 km, then another 4 to 7 s later at about 3.6 km. None was followed by a kill
(`sarh_detail.py`).

The operator's 29 Super 530D launches in the same session (`sarh_operator_kills.py`, range from the newest
readable picture within 3 s before the launch), and those followed by a `DESTROYED` step within 15 s:

| Operator's range at launch | Launches | Followed by a kill |
|---|---|---|
| Under 2.5 km | 10 | 3 (at 2.0, 0.6 and 0.73 km) |
| 2.5 km and over | 9 | 1 (at 5.5 km) |
| Not read | 10 | 3 |

There are five distinct kills: two of them followed two launches each.

- **For this missile, the range may be the difference after all.** The operator's long shots killed about
  as rarely as wingman's (1 in 9, against 0 in 24). Their close shots killed 3 in 10. A kill within 15 s of
  a launch at 0.6 km may also be the gun's or a Magic's. The samples are 10 and 9 launches in one session, so
  this is a lead for semi-active missiles only. It does not reopen range for active radar, where the ranges
  match.
- Inferred, not measured: wingman's second launch 4 to 7 s after the first means the first missile missed
  and the lock came back. A semi-active missile fired at 6 km needs the lock held all the way out.
