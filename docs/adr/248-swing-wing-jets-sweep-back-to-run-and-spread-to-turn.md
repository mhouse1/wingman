# ADR 248 — Swing-wing jets sweep back to run and spread to turn

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-22 | 1.10.0          |

## Decision

Operator, 2026-12-22: "implementing wingsweep for supported jets such as adv, su22, ardvark etc.
... wings should be folded back when pursuing targets far away and climbing wings should be
expanded when lock warning appears in anticipation of target avoidance required to turn fast,
wings should be expanded when pursuing targets that are within 2km".

Read as: swept for a far pursuit and for a climb (the fast phases); spread when a lock warning
appears, ahead of the missile evade's hard turns; spread in a pursuit under 2 km. The HUD shows
the wing state as a glyph above the W key cap (`tests/test-output/screenshot_20261220_233046.png`,
an F-14 with its wings spread).

- **D1. The jet profile says which jets sweep.** `jet_profile.profiles.<jet>.wing_sweep: true`
  on the F-14 Tomcat, Tornado ADV, F-111 Aardvark, Su-22 Fitter and MiG-23 Flogger: every
  airframe whose W slot showed both wing states in the demonstrations (Evidence). The glyph
  alone cannot decide: the KF-21 draws its drone in the same slot at the same widths, and its
  `w` sends the drone into defense mode (ADR 183). A profile that sets both `wing_sweep` and
  `auxiliary_feature` never sweeps (`sweep_jet()` refuses it), because both press `w`, and a
  test fails the shipped config if any profile does. A round whose jet was
  not read never sweeps.
- **D2. The wing state is read, not counted.** New crop `WING_SWEEP`: the slot above the W key
  cap (x 1446-1501, y 1088-1143 on 1920x1200), boxed with a margin at x 1440-1506,
  y 1086-1152 so the glyph never touches the box's edge (calibrate with
  `make calibrate-crop CROP=WING_SWEEP`). `WingSweepHandler` reads it on every battle tick of a
  swing-wing jet. The reader takes the largest white component (V at least 235,
  S at most 30) that does not touch the box's edge, and divides its width by its length:
  - under 0.78 is swept; 0.78 or more is spread;
  - under 0.40 (the Lightning's glyph) or over 1.15, or a component under 45% of the box tall,
    is no reading. A flash or bright cloud behind the slot touches the edge and is skipped.

  No colour test: one for the KF-21's red or blue badge also rejected the red canyon rock
  showing through the slot on 17 of 41 Tornado frames, and still passed 16 KF-21 frames. The
  profile (D1) keeps the KF-21 out.

  A new state counts only after `confirm_reads` (2) reads in a row agree. Because the state is
  read, nothing assumes the spawn state or tracks the operator's presses during a takeover, as
  ADR 149 D3 had to.
- **D3. The wanted state: the first rule that matches wins.**

  | # | When | Wings |
  |---|------|-------|
  | 1 | LOCK WARNING or INCOMING on screen, and until `incoming_clear_passes` (2) passes without it (ADR 201's detection, ADR 234's clear watch) | spread |
  | 2 | In a pursuit, the tracked target reads under `spread_under_km` (2.0) | spread |
  | 3 | A `climb_mode` hold that is not a dive recovery (`emergency=False`), once a fresh altitude rate reads 0 or more, at a fresh HUD speed of `sweep_from_kph` (650) or more | swept |
  | 4 | In a pursuit, the tracked target reads `swept_from_km` (2.5) or more on `far_reads` (2) readings in a row, at a fresh HUD speed of `sweep_from_kph` (650) or more | swept |
  | 5 | Anything else | no press |

  The range is the nameplate reading the gun gate and ADR 246 use (`target_range.py`). A
  reading older than the gun gate's max age does not count. One reading under 2.0 km spreads
  (the safe side); sweeping back takes two at 2.5 km or more, because a misread ("1.3km" as
  "13km", `target_range.py`) must not sweep the wings in a close fight. From 2.0 to 2.5 km the
  last side stands, so a target near 2 km does not toggle the wings inside the 3 s cooldown.
  Far also waits `near_hold_s` (10 s) after the last near reading. On 2026-12-22 at 11:37:27 a
  target read 1.5 km, then 2.5 km or more twice, then 2.4 and 1.9 km, and the wings went
  spread, swept, spread in 9.2 s. A new pursuit carries no hold over.
  Dive recoveries and terrain pull-outs match no rule and keep whatever wing state they find.
  Rule 3 waits for the altitude to rise because the tree's Climb starts as a pull-up. On
  2026-12-22, 996 of 1,929 Climb ticks with a rate were falling. The first live sweep-back
  (04:11:04) went out at -61 m/s, 8 s before a terrain death, while the dive-recovery flag
  was still off.

  The speed line on rules 3 and 4 comes from the operator's own flying, not from the request
  (Evidence, "The operator sweeps by speed"). In the demonstrations the operator pressed to
  sweep back only from about 620 kph (10th percentile 624). Wingman as first built sent a
  quarter of its sweep-backs under 554 kph, mostly in climbs and far pursuits that had bled
  speed. With no fresh speed reading, nothing sweeps back.

  Nothing spreads for speed alone. A first version of this rule (08:30) also spread the wings
  under 600 kph, because the operator flew swept only 7% of the time there. But the operator
  never pressed to spread when slow: the spread presses came at 786, 838 and 961 kph (10th,
  25th and 50th percentiles). The operator is spread when slow because they spread to turn,
  which bleeds speed, and do not sweep back until fast again. Live, on the F-111 at
  11:17:47, that rule spread on a single 593 kph read between reads of 728 and 725, and swept
  back 4.5 s later. HUD speed crosses 600-650 kph 3 to 5 times a battle minute (Evidence), so
  the rule toggled. It is removed.
- **D4. The press.** `Controller.activate_auxiliary_feature()` (ADR 183's helper) taps
  `AUXILIARY_FEATURE_KEY` for 0.1 s through `_execute_key_press`, with `ignore_cancel` (a
  pursuit runs with the mission cancelled, as ADR 183 D1). SAF-001 suppresses it during a
  takeover. It is pressed when the confirmed reading and the latest reading both differ from the wanted state
  (a flip seen once is not pressed over), and not within `min_interval_s` (3.5 s) of the last
  press: the slot's grey fill, the ~3 s the game ignores `w`.

  If the reading has not flipped `retry_s` (4.5 s, two reads past the cooldown) after a press,
  it presses again, at most `max_presses` (2) times for one wanted change. After that it logs
  a warning and presses nothing until the wanted state changes. On a new incoming alert the
  press goes after the flare burst has started: the loop's incoming wake ticks the sweep right
  after `deploy_flares_on_new_incoming` and `tick_events`.

  A new life is three reads in a row without the glyph (death, the respawn screen): no press
  pending, no range side. There is no separate post-respawn grace, because the glyph must
  read twice before anything is pressed.
- **D5. Config and log.** A top-level `wing_sweep:` section (`enabled`, `confirm_reads`,
  `spread_under_km`, `swept_from_km`, `far_reads`, `near_hold_s`, `sweep_from_kph`,
  `min_interval_s`, `retry_s`, `max_presses`, the reader's thresholds), each default declared once in `config_schema.py`. Lines:
  - `WINGSWEEP: sweeping back (pursuit, target far, 3.1 km; the glyph reads spread)`;
  - `WINGSWEEP: spreading (LOCK WARNING or INCOMING; the glyph reads swept)`;
  - `WINGSWEEP: the glyph still reads swept after the press, pressing again (2/2, climb)`;
  - the warning `WINGSWEEP: the glyph still reads swept after 2 presses for spread; no more
    until the wanted state changes`;
  - at DEBUG, once a press, `WINGSWEEP: answered on read 1, 1.4 s after the press`: the glyph
    reads counted from the press until one shows the wanted state. A press whose life or round
    ends first gets no answer line, because the next life spawns spread whatever was pressed;
  - once a life, `WINGSWEEP: this life reads the wings spread (ratio 1.00)`;
  - once a round, `WINGSWEEP: round - swept 41% of 212 s read, 6 presses, 0 unanswered`.

No A/B trial: the operator asked for this rule, as with ADR 246. `wing_sweep.enabled: false`
turns the presses off and keeps the reading and the round line.

## Consequences

- Swing-wing jets were 544 of 1,744 lobby jet reads in `logs/` (31%): F-14 222, Tornado ADV
  148, F-111 139, Su-22 22, MiG-23 13. Until now wingman flew them all with the wings in
  whatever state they spawned in.
- `w` has two meanings, chosen per jet by the profile: the auxiliary feature (ADR 183) or the
  wing sweep. A jet has at most one of them.
- The flight-model premise (swept is faster and climbs better, spread turns tighter) is the
  operator's and is not yet measured in this game. The operator's own flying backs speed as
  the cue (swept 7% under 600 kph, 78% from 1,200 kph) but not the climb: swept 47% of the
  time climbing at over 10 m/s, 41% when level. Validation measures it, and a superseding
  ADR drops a rule that does not hold.
- A dive recovery or terrain pull-out that starts swept stays swept. This ADR does not add a
  terrain rule. Validation counts terrain deaths by wing state.
- The F-111 mission's blind toggle (ADR 149, removed with the mission by ADR 160) is not
  restored. Reading the glyph replaces counting presses.

## Evidence

Offline, on the operator's demonstrations (2026-12-13 to 12-21, `test_screenshots/demonstrations/`).
These are the picture at each of the operator's `f` presses (ADR 241) and the operator's
keys from `input.csv` (ADR 237): 3,583 full frames, 1,537 with a white glyph in the W slot.

**Two states, one width threshold for every swing-wing airframe.** The ratio is the
silhouette's width over its length:

| Session (jet) | Swept | Spread | Other |
|---------------|-------|--------|-------|
| 20261220_143800_acct4 (F-14) | 17 at 0.59-0.60 | 18 at 1.00 | |
| 20261221_083600_acct4 (Tornado ADV) | 28 at 0.59-0.60 | 13 at 1.00 | |
| 20261215_140203_acct3 (F-111) | 11 at 0.55-0.56 | 5 at 0.90 | |
| 20261217_170450 (MiG-23, some F/A-18F) | 4 at 0.45 | 5 at 0.92 | |
| 20261221_224912_acct4 (Su-22, some F-100) | 3 at 0.60 | none seen | |
| 20261219_013622 (KF-21) | 45 at 0.58-0.67 | 21 at 1.00-1.03 | drone glyph with a red or blue badge, not wings (D1) |
| 20261214_083249, 20261215_023844 (Lightning) | | | 267 at 0.23-0.26 |

Across all 1,537 glyphs nothing falls between 0.67 and 0.896 (the F-111's spread) except one
frame whitened by a flash, at 0.82. The edge rule rejects it.

**The live Su-22, 2026-12-22.** 16 grabs of `:3` from 02:42:02 to 02:42:40, during a pursuit in
the r4 session, all read spread at 1.00. This is the first Su-22 spread glyph seen.

**The shipped reader on the same frames** (`read_glyph` at the `WING_SWEEP` box): every frame
of the F-111, Tornado, MiG-23 and Su-22 sessions reads, and 1 of 35 F-14 frames does not. The
Lightning's glyph is no reading on 269 of 269 frames. Its states agree with the operator's
presses in 958 of 1,007 consecutive pairs (95.1%). The slot
sits in the same place on every airframe, including the Tornado and MiG-23, which also carry
a `q` special.

**`w` toggles what the glyph shows, at once.** In 958 of 1,010 consecutive shot pairs (95%)
less than 30 s apart, the glyph changed exactly when the operator had pressed `w` an odd
number of times between the two shots. Of the 52 misses:
- 17 are one press with no change (a press lost to the cooldown);
- 13 are a change with no press (a respawn, or a misread).

19 of 22 shots taken within 1 s of a single press already show the new state. The grey fill
shows only in the first 3 s after a press (35% of shots at 0-1 s, 6% at 3 s, none from 4 s).
That is the cooldown behind D4's 3.5 s.

**The operator's own spacing.** 278 `w` presses in the swing-wing sessions, with a median of
7.3 s between them (p10 2.4 s, p90 22.7 s). 46 of 268 gaps were under 3 s.

### The operator sweeps by speed (2026-12-22)

Measured. Script: `operator_sweep.py` in the session scratchpad, not kept.
- **Operator's state.** Rebuilt from the ADR 237 demonstrations since 2026-12-20 on the five
  swing-wing jets. The glyph read on each f-press picture (ADR 241) anchors it, and each `w`
  press flips it.
- **Stretches kept.** Only stretches between two anchors at most 60 s apart whose press count
  matches the change: 296 kept, 18 broken, 52 with a press within 0.7 s of an anchor.
- **Context.** The nearest `STATE` line (vertical speed), `HUDDIGITS` speed, and a warning
  detected in the last 3 s.
- **Wingman.** The 04:09-07:12 session's presses and life lines, in GAME_BATTLE and
  GAME_BATTLE_EJECT.

| Share of time swept | Operator (839 samples) | Wingman, first build (2,881) |
|---|---|---|
| overall | 46% | 47% |
| under 600 kph | 7% (48 samples, 42 of them F-14) | 33% (715) |
| 600-1,000 kph | 37-43% | 38-61% |
| 1,200 kph or more | 78% | 66% |
| warning in the last 3 s | 35% | 15% |
| climbing at over 10 m/s | 47% | 38% |
| falling at over 10 m/s | 48% | 56% |

- **Press speeds.** The operator's sweep-back presses came at 624/752/885 kph (10th, 25th and
  50th percentiles); wingman's at 419/554/685.
- **Slow and swept.** Of wingman's 233 slow, swept samples, the climb rule had swept 114 and the
  far-pursuit rule 119.
- **The operator's spread presses** came at 786/838/961 kph (10th, 25th and 50th percentiles):
  none for speed.
- **Speed crossings.** On the swing-wing jets in the 04:09-07:12 session, the slow and fast
  sides of 600/650 kph swapped 5.4 times a battle minute on single reads, 3.9 on a mean of
  three, and 3.2 on two reads in a row (97 battle minutes, 3,321 reads).
- **Strength.** The operator's slow bin is small, so the 600 kph line is inferred from it, not
  settled.

### Wing state, speed and crashes (2026-12-22)

Inferred, from the autonomous sessions 04:09 to 15:07 (five logs, F-14, Su-22, F-111, MiG-23).
Script: `validate_248c.py` in the session scratchpad, not kept.
- **Method.** Wing state is rebuilt from the life lines and presses, as in Validation.
- **Speed.** Straight flight only (turn rate within 10 degrees a second), matched on starting
  speed (200 kph bins) and flight path (climb, level, dive). Swept gained more speed over 3 s
  than spread in 9 of 11 bins: a weighted median of +100 kph per 3 s over 143 matched pairs.
  In climbs swept gained 54 to 148 kph while spread lost up to 111 (bins 200 to 800 kph).
  The two bins against it (800 level, 1,200 dive) hold 5 and 7 spread samples. Afterburner use
  is not controlled.
- **Deaths.** Weighted by 49 minutes swept and 68 minutes spread (state 4 s before each
  `DEATH CARD`):
  - crashes (no kill card): 0.37 a minute swept (18) against 0.66 spread (45);
  - killed by an enemy: 0.06 a minute swept (3) against 1.11 spread (76).

  The kill rates follow from the rules: a lock warning spreads the wings, so kills land in
  spread time.

## Implementation

The size ratchet (ADR 229) leaves no room in the Controller, the analyzer or
AmmoEventsHandler, so none of them changes. Everything lives in its own module:

- `wingman/wing_sweep.py` (new):
  - `read_glyph` and `WingSweepReader`: the frame to `swept`, `spread` or None;
  - `RangeBand` (with the near hold), `altitude_rising()`, `speed_fast()` and `wanted_state()`:
    D3;
  - `WingSweepPresser`: D4's interval and retry;
  - `WingSweepHandler`: the tick, which reads the glyph off the loop's frame, and D5's answer
    line, whose pending press a life's or round's end drops;
  - `sweep_jet`, `sweep_climb` and `pursued_target_range`: the controller's jet, climb and
    pursuit state, read from outside the class as ADR 243's `pursuit_target_km` reads it.
- `wingman/main.py`: builds the handler beside `ammo_events` and ticks it after
  `tick_events`, with the frame on each main tick and without one on each incoming wake.
  `main()` grows by 3 lines, inside its ratchet ceiling.
- `wingman/keybindings.py`: the `AUXILIARY_FEATURE_KEY` comment names the wing sweep too.
- `wingman/config.yaml`: the `WING_SWEEP` crop; the `wing_sweep:` section; new `f14`, `f111` and
  `su22` profiles; `wing_sweep: true` on `tornado` and `mig23`.
- `wingman/config_schema.py`: the `wing_sweep` jet-profile leaf and the section.
  `sweep_jet()` refuses a profile that also sets `auxiliary_feature`, and a test fails the
  shipped config if any profile has both.
- `tests/test_wing_sweep.py`: glyph fixtures cropped from the demonstration shots (both
  states for the F-14, Tornado, F-111 and MiG-23; the Su-22 swept; the KF-21 drone, the
  Lightning glyph and the flash frame as no reading), the rule order, the speed line, the near
  hold on the 11:37:27 readings, the presser's interval and retry, and the handler on frames
  built from the fixtures, including the answer line and its drop at a death or a round's
  end. The private controller names the handler reads are checked against `controller.py`'s
  source, so a rename fails the test. The Su-22's spread fixture is the live grab of
  2026-12-22 02:42:02.

## Validation

Checked 2026-12-22 against the four autonomous sessions since the change, 04:09 to 12:30
(`logs/wingman_20261222_{071221,100749,115654}.log` and the live `wingman.log`). Script:
`validate_248.py` in the session scratchpad, not kept. Wing state is rebuilt from the life
lines (by ratio) and the presses, in GAME_BATTLE and GAME_BATTLE_EJECT only.

The press answer and the near-2 km check were measured on 2026-12-23 over the two r3
sessions on the near-hold tree, 22:22 to 05:36 (`logs/wingman_20261223_{014505,053655}.log`;
the MiG-23 for 56 rounds and the F-111 for 3; 210 minutes of glyph read time). Script:
`validate_248e.py` in the session scratchpad, not kept.

- [x] Live, a swing-wing jet: in at least 9 of 10 `WINGSWEEP:` presses the reading flips by
      the next tick (95% offline). Measured over 694 presses with 0 retries and 0 give-ups.
      Of the 658 presses the jet lived through, 650 (98.8%) were answered within 2.0 s (one
      1.5 s tick and its jitter), and all 658 within 3.0 s. The median was 1.5 s.
      - **First or second read.** 267 presses were answered on the first read after the press
        and 391 on the second, both a median 1.5 s after it. The loop's frameless tick at the
        end of each sleep (the incoming wake, D4) often sends the press a few milliseconds
        before the next frame is grabbed (press 01:49:10.364, grab 01:49:10.372). That frame
        cannot show the press; the next one, a tick later, does.
      - **Presses that did not outlive the life.** There were 36:
        - In 35 the jet died before a frame could show the press (inferred: no answer within
          the tick, then the respawn screen or a new life within 17 s). 26 of these were LOCK
          WARNING spreads (22 shot down by an enemy, 3 crashes, 1 just before the round ended)
          and 9 were far sweep-backs.
        - In 1 the glyph went unread for three reads.

        The answer line credited the next life's spawn state to 27 of these presses, 7 to
        129 s late. A life's end or a round's end now drops the pending answer (D5).
- [x] At each LOCK WARNING on a swing-wing jet, the wings read spread within two ticks.
      Measured over 180 warning onsets:
      - 82 found the wings already spread.
      - Of the 98 that found them swept, 97 spread within 3 s and one in 4.2 s.
      - Three more were single-pass warnings followed by a death or respawn within 10 s.
      - One more was a spread already sent 0.5 s before the warning.
- [x] A pursuit that stays near 2 km makes no more than one press pair in any 10 s.
      - **Before the near hold**, three 10 s windows held three pursuit presses in about four
        hours of swing-wing flying. Two were target switches (1.2 to 5.2 km; 1.1 to 5.6 to
        0.3 km). One was a target near 2 km (1.5, 2.4, 1.9 km, 11:37:27). The near hold (D3,
        from 15:12) keeps a far sweep-back 10 s clear of the last near reading, and
        `test_wing_sweep.py` replays the 11:37:27 readings.
      - **With the near hold**, in the r3 sessions, no 10 s window held three pursuit presses.
        There were 440 pursuit presses: 116 near spreads and 324 far sweep-backs.
      - **Warnings toggle the wings instead.** 47 windows of 10 s held three presses, 0.22 a
        minute of read time. In each, a LOCK WARNING spread and a far sweep-back alternate
        4.5 s apart (the 3.5 s cooldown, at the 1.5 s tick). Rule 1 does this as written.
        Whether the toggling costs anything is not measured. A hold after a warning clears,
        like the near hold, would need a superseding ADR.
- [x] From the round logs, by wing state: climb rate from `alt=` in climbs, and speed in
      pursuits over 2.5 km. If swept is not faster, rules 3 and 4 go in a superseding ADR.
      Swept is faster (inferred): matched on starting speed and flight path in straight
      flight, swept gained a weighted median of +100 kph per 3 s more than spread over 143
      matched pairs, and in climbs gained where spread lost (Evidence, "Wing state, speed and
      crashes"). Afterburner use is not controlled. The first pass, unmatched:
      - **Far pursuit speed.** Over 2.5 km the median speed was 934 kph swept (933 samples)
        against 708 spread (528).
      - **After each press.** The speed rose by a median 223 kph in the 6 s after a sweep-back
        (159 presses), against 9 after a spread (127).
      - **Why it is confounded.** Wingman sweeps back while running straight at a far target
        (and, since the speed line, only at 650 kph or more), and spreads on warnings and near
        targets, where it turns.
      - **Climb rate.** In Climb the median was -20 m/s swept against +2 spread, but the first
        build swept back during pull-ups, so that comparison says nothing about the wings.
      - **Open.** A randomized trial (wing sweep on in half the rounds) would settle it.
- [x] Terrain deaths by wing state at the death. If swept lives crash more on pull-outs,
      a superseding ADR decides. Swept lives do not crash more (measured): 0.37 crashes a
      minute swept (18 in 49 min) against 0.66 spread (45 in 68 min). The swept time is mostly
      far pursuits and climbs, so this does not show swept is safer.
- [x] The Su-22's spread glyph reads spread: 16 of 16 live grabs at 1.00, 2026-12-22 02:42.
- [x] The first reading of each life is recorded per jet, giving the spawn state. Every
      autonomous life spawned spread: F-14 104, F-111 49, Su-22 30, MiG-23 1. In the r3
      sessions, 297 of 298 life lines read spread. The one that read swept (05:31:45) came
      during a takeover: the operator swept back 4 s after the respawn, at 650 kph.
- [x] Speed line (rules 3 and 4): no sweep-back press goes out under 650 kph (first build: 25%
      of sweep-backs under 554 kph), and the share of time swept under 600 kph falls from the
      first build's 33% toward the operator's 7%. Measured in the speed-line session (from
      11:57, F-111): 0 of 24 sweep-backs under 650 kph, and swept in 9 of 160 samples under
      600 kph (6%). The first build was swept in 256 of 772 (33%). In the r3 sessions, none of
      374 sweep-backs went out under 650 kph. The logged speed was under 650 before 3 of them,
      but those were misreads (27, 104 and 117 kph, between reads of 856 to 1,116) that the
      telemetry filter set aside.

## Trials

| Session (target, account) | Code | Rounds | Result |
|---------------------|------|--------|--------|
| r4, acct4, 02:39-04:08, `logs/wingman_20261222_040809.log` | before ADR 248 | 15 | Su-22 flown with the wings spread the whole time (16 of 16 live grabs at 1.00). Ended early with `z` to switch to ADR 248. |
| r4, acct4, 04:09:34-07:12, `logs/wingman_20261222_071221.log` | ADR 248 as first built, uncommitted on bcc9df8 | 26 | First jet Su-22 Fitter. In the first 4 minutes the rules fired as written: spread on LOCK WARNING, spread at 1.8 km, swept at 4.5 to 6.1 km, swept in a climb. Two findings:<br>1. 04:11:04: a climb sweep-back at -61 m/s during a pull-up, then a terrain death at 04:11:19. Rule 3 now waits for a rising altitude.<br>2. 04:11:22: the new life was logged "swept (ratio 1.00)". The reader carried the dead life's confirmed state over, so a new life now resets it.<br>Whole session, measured: 290 presses, 0 retries, 0 give-ups, 0 `wing_sweep.tick` failures. By rule: 106 far-pursuit sweeps, 92 warning spreads, 50 climb sweeps, 42 near spreads. Round lines show 25 to 74% of read time swept. On the BT line before each climb sweep, the altitude was falling 5 times, level or rising 9 times, and had no rate 36 times (21 of those at spawn, before the HUD read an altitude). The fixed rule sweeps only on a fresh rate of 0 or more. 35 of 134 life lines carried the dead life's state. The session ended outside wingman: from 06:57 the game showed "Connected on a different device" (acct4 signed in elsewhere). No crop matches that screen, so GAME_UNKNOWN lasted from 06:59 until the operator relaunched at 07:12. |
| r1/r2/r3, acct1-3, 07:12-07:48, three logs `logs/wingman_20261222_07{2329,3614,4810}.log` | both fixes, in the working tree | 3 | The operator flew the F-111 and F-14 by hand (ADR 237 demonstrations). Wing sweep pressed nothing during the takeovers (SAF-001). Its life lines matched the glyph's ratio on 12 of 12, the first live check of fix 2. |
| r1, acct1, 07:51:33-10:07, `logs/wingman_20261222_100749.log` | both fixes; the tree as gated at 07:53 | 21 | The lobby jet was the Typhoon FGR4, then from 08:42 the JA37 Viggen; neither has swing wings. During the 10:00 wait the lobby jet changed to the MiG-23, the operator's pick. In that round's first climb, the sweep-back went out at an altitude rate of +0 m/s and 883 kph (10:01:50): fix 1 as designed, and the speed gate would also have let it through. At 10:01:59 `z` went out to switch to the speed gate. The operator took over 2 s later and flew the round by hand, pressing `w` 37 times in 5 minutes. Each of the six life lines followed a respawn, and each reading's state matched its ratio. Ended by that `z`; the round ran to its end. |
| r1, acct1, 10:08:09-11:56, `logs/wingman_20261222_115654.log` (the operator's relaunch) | speed gate, first version (spread under 600 kph, no sweep-back under 650); the tree as gated at 08:30-09:04 | 17 | The operator relaunched 20 s after the 10:07 `z` stop; the launcher lock refused a second launch at 10:08:22. Lobby jets: JA37 Viggen, Mirage MIII, then from 11:14 the F-111 (7 rounds). F-111 rounds: 5 to 12 presses, 0 unanswered, swept 14 to 37% of read time (first build: 25 to 74%). Of 56 presses, 11 were slow spreads: 593, 599, 595, 526, 593, 11, 54, 556, 447, 468 and 141 kph. Three of those reads (11, 54, 141) are misreads, impossible in flight. 30 far-pursuit and 2 climb sweep-backs. At 11:17:47 a slow spread on a single 593 kph read between 728 and 725 was undone 4.5 s later; at 11:35:21 a climb sweep-back was undone 7 s later. The slow rule is removed (D3). Ended early by `z` at 11:55:43 to switch. |
| r1, acct1, 11:57:12-14:43, `logs/wingman_20261222_144342.log` | speed line only (D3 rules 3 and 4); the tree as gated at 11:20-11:55 | 30 | First lobby jet the F-111. Round 1: 7 presses, 0 unanswered, swept 33% of 217 s read. Its four sweep-backs came at 715 to 918 kph (one climb, three far pursuits), and its three spreads were LOCK WARNING or INCOMING. No slow spreads. Rounds 1 to 5 (to 12:24): swept 20 to 33% of read time, 37 presses, 0 unanswered. All 20 sweep-backs came at 656 kph or more. The 17 spreads were 10 LOCK WARNING or INCOMING and 7 near targets. Once (12:05:04-12:05:16) a warning spread was swept back and spread again within 15 s. The F-111 flew 6 rounds (44 presses, 0 retries, swept 20 to 44%), then the lobby went to the F-15 and the Mirage MIII. The operator took over three times at 14:26-14:37. The session ran to its 30-round boundary. |
| r1, acct1, 14:43:51-15:07, `logs/wingman_20261222_150709.log` | the same | 4 | Mirage MII and MIII only: no wing sweep. |
| r2, acct2, 15:07:23-15:10:35, `logs/wingman_20261222_151035.log` (the operator's launch) | the same | 0 | Lobby jet the F-14, then the Su-22 (the operator's pick, 15:08:21). Stopped by a `z` in matchmaking at 15:10:34. The operator's r3 launch at 15:11:05 also flew no round: its log, `logs/wingman_20261222_151338.log`, stops in matchmaking at 15:13:38. |
| r3, acct3, 22:22:56-01:45:05, `logs/wingman_20261223_014505.log` (the operator's launch, 22:22:46) | near hold and the answer line: the tree at 15:12, first gated in full on 2026-12-23 (below) | 30 | MiG-23 Flogger every round. 374 presses, 0 retries, 0 give-ups, 0 `wing_sweep.tick` failures. By rule: 124 LOCK WARNING spreads, 48 near spreads, 173 far sweep-backs, 29 climb sweep-backs. Round lines show 9 to 56% of read time swept (105 min read). No 10 s window held three pursuit presses. Ran to its 30-round boundary. |
| r3, acct3, 01:45:12-05:36:55, `logs/wingman_20261223_053655.log` | the same | 29 | MiG-23 for 26 rounds, F-111 for 3. 320 presses, 0 retries, 0 give-ups. By rule: 80 LOCK WARNING spreads, 68 near spreads, 151 far sweep-backs, 21 climb sweep-backs. Swept 15 to 59% of read time (105 min read). The operator took over at 05:29:40, flew round 29, then stopped the loop with `z` in matchmaking at 05:36:48. |
| r4, acct4, from 05:38:04 (the operator's launch) | the same | | Lobby jet the F-14, then the A-4 Skyhawk (the operator's pick, 05:38:53), which has no swing wings. |

Gate at 04:06: 6,081 passed, 5 failed, none from this change. One is the fleet session's
unwired `wingman/fleet.py` (an undeclared `fleet` key). Four predate this ADR in HEAD:
`test_round_scores` (acct4 now maps to mobius4, 8580e48) and three of `test_weapon_panel_ocr`
(Meteor and AIM-4 now classify as radar, 1a24605).

Gate at 04:48-05:21 on the tree with the fleet link wired in: 6,124 passed, 12 failed. Nine of the
failures were in files other sessions were editing during the run (round scores, round trial, tick
handlers, resupply, squadron ranking, replay overrides), and all nine pass on the tree at 07:52.
The other three are the `test_weapon_panel_ocr` failures above.

Gate at 07:53-08:30 on the tree r1 flies (both fixes): 6,161 passed, 1 skipped, 3 failed. The
three are the `test_weapon_panel_ocr` failures above.

Gate at 08:30-09:04 with the speed gate: 6,167 passed, 1 skipped, 4 failed. Three are the
`test_weapon_panel_ocr` failures. The fourth was this change's:
`test_takeover_record` forbids the word "demonstrations" in any module but the recorder's, so
nothing else can prune the recordings, and `speed_side`'s docstring used it. Reworded; that
file and `test_wing_sweep` pass (112).

Gate at 11:20-11:55 with the slow rule removed: 6,168 passed, 1 skipped, 3 failed (the
`test_weapon_panel_ocr` failures).

A gate on the near hold and the answer line started at 15:12 and was stopped a minute in,
when another session's test run began. The r3 sessions flew that tree with only lint and the
wing-sweep, takeover-record, size-ratchet and config tests behind it (137 passed).

Gate at 2026-12-23 05:31-06:06 on the tree r3 flew: 6,205 passed, 2 skipped, 3 failed (the
`test_weapon_panel_ocr` failures).

## Related

- ADR 149 (the F-111 mission's counted wing toggle), ADR 160 (that mission removed)
- ADR 183 (`w` is the auxiliary feature; the KF-21's drone)
- ADR 201 (LOCK WARNING told apart from INCOMING), ADR 234 (the incoming clear watch)
- ADR 246 (the 2 km nameplate range), ADR 073 (`climb_mode`)
- ADR 237 and ADR 241 (the demonstration keys and pictures used as evidence)
