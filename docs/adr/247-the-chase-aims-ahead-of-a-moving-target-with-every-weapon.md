# ADR 247 — The Chase Aims Ahead of a Moving Target, with Every Weapon

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-21 | 1.10.0          |

Operator, 2026-12-21, on `tests/test-output/screenshot_20261221_034757.png`, a picture of their own
flying (a takeover from 03:47:20): "in this case F-15 was moving to the right, so cursor should be
positioned to the right of it, this will increase chance of a hit. we need to implement this concept for
all weapons". In the picture the F-15 is 3.4 km out, the R-77M Adder is selected, and the crosshair sits
right of the target, inside the lock circle.

## Decision

- **D1. A fourth aim source, `lead`, last in ADR 186's chain.** The order is the ability's diamond, the
  rocket's diamond, the gun's ring, then the lead. When none of the game's own lead marks has the aim, a
  `lead` round steers the crosshair onto
  [Design 021](../hldd/021-gun-aim-on-the-lead-ring-hldd.md)'s projected point instead of the marker. This
  holds whatever weapon is selected: missiles of every guidance, the rocket pod with no diamond in view,
  and the gun past the ring's range. A ring of the tracked target in use stands the lead aside in any
  round, so it does not mix into the gun ring trial's arms.
- **D2. The lead is cut to `aim_max_px`, 120 px at 1200 high, with its direction kept.** Then it is
  smoothed over `aim_smooth_s`, 0.3 s of picture time. A picture more than 0.6 s after the last, or a
  lost target, starts the smoothing again.
- **D3. The rules that read the chase's aim error act on the lead point as they do on the ring.** The
  gun's centre rule holds the gun with the crosshair on the lead point, inside `gun_max_range_km`
  (Design 021's plan, step 3). The turn brake's off-axis test uses the same error. The missile tap is
  not gated on the aim and does not change. The moving-to emote still reads the marker's own error.
- **D4. A per-round trial, `lead_aim`, one row of ADR 235's registry.** The arms are `lead`, drawn with
  probability `pursuit_mode.target_projection.aim_share` (0.5), and `marker`, which flies as before.
  Each round is tagged `lead_arm_<arm>`. The share is fixed. Making it follow score is a later ADR, as
  ADR 236 did for the turn brake.
- **D5. Logged and drawn.** The round start logs `LEADAIM TRIAL: round N — <arm> arm (ADR 247, share
  0.50)`. The switch to and from the lead logs `LEADAIM: lead (lead_px=N[ cut to 120])` and `LEADAIM:
  marker`. A gun burst's `GUNHIT` line names `aim=lead`. At shutdown, `LEADAIM: N rounds drawn; lead arm
  … pictures with a lead (median … px, cut on …); marker arm …` gives each arm's exposure. On
  `live_hud.png` the projection's diamond moves to the cut point the chase steers on, labelled `LEAD`
  instead of `PROJ`.
- **D6. Code.** The new module is `wingman/lead_aim.py`: `LeadSmoother`, `LeadAimTrial`, and
  `TargetLead`. `TargetLead` now also runs the projection's shadow, which moved out of `controller.py`
  under ADR 229's size ratchet. `Projection` carries its lead (`lx`, `ly`). The round-start draws in
  `tick_handlers.py` became one loop over `_ROUND_START_DRAWS`.

## Why

**The operator leads; wingman does not.** Wingman's chase aims at the marker unless the game draws a
lead (the gun ring under about 1.1 km, the rocket diamond, an ability diamond). So with a missile
selected it always flies pure pursuit. [ADR 241](241-the-picture-at-each-operator-fire-press-is-kept.md)
measured that after an active-radar launch the operator keeps the target near the centre less than
wingman does (42% against 62% of ticks) but kills more (54% against 38%), and "keeping the target
centred is not the operator's edge". A pilot who holds the crosshair ahead of a crossing target keeps it
off centre, so the two fit together (inferred).

**The projection knows which way the target is going.** Design 021 Phase 5 named the side 89% of the
time, with wingman's own turning taken out, scored against the game's ring. It runs live on every
pursuit picture that has a range reading. In eight logs of 2026-12-20 and 21 there were 27,790 `TARGETPROJ`
pictures against 40,102 tracked ones (69%).

**Why the cut** (measured, the same 27,790 pictures; scripts in the session's scratchpad, method in the
module's docstring). This is the length of the projection's lead, in px at 1200 high:

| Range | Pictures | Median | p90 | Over 120 px |
|---|---|---|---|---|
| Under 1.2 km | 782 | 82 | 205 | 34% |
| 1.2 to 2 km | 1,564 | 88 | 228 | 36% |
| 2 to 4 km | 5,681 | 97 | 285 | 42% |
| 4 to 6 km | 5,833 | 94 | 397 | 42% |
| Over 6 km | 13,930 | 105 | 600 (the projection's cap) | 47% |

The lock circle was 190 to 350 px in radius on six of the operator's fire pictures (AIM-4, RB 27, R-77M,
AIM-7), and its size changes with the missile. A 120 px lead, plus the chase's deadband of about 25 to
50 px either way, keeps the target inside the smallest circle measured. Beyond about 4 km the cut binds
on nearly half the pictures, so there the lead says only the side the target is going and holds a fixed
120 px. That is the operator's statement as it stands.

**Why the smoothing.** Unsmoothed, the cut lead moved a median 26 px from one picture to the next (p90
109 px). A lead over half the cut changed side on 734 of 8,979 pictures (8%). Smoothing over picture time
gave:

| Smoothing | Change per picture, median (p90) | Side changes of a lead over 60 px |
|---|---|---|
| none | 26 px (109) | 734 of 8,979 |
| 0.2 s | 18 px (72) | 126 of 8,678 |
| 0.3 s | 15 px (58) | 46 of 8,609 |
| 0.5 s | 12 px (41) | 0 of 8,548 |

0.3 s takes most of the jitter out and adds the least lag. These are named values from these measures,
not fits to hits.

**Why a trial and not every round.** The operator's statement fixes the direction. The cut and the
smoothing are guesses, and so is the gain, which is the gun's ballistic fit used for missiles too.
Design 021 records a 2-second window at gun range and a projection the chase's own turning can corrupt.
[Performance 013](../performance/013-crashes-and-score-by-arm-in-the-per-round-trials.md) shows that
only arms drawn within sessions can show a change on score. `aim_share: 1.0` makes it every round.

## Consequences

- In a `lead` round the target sits up to 120 px off the crosshair, on the side it came from, while the
  nose points where it is going.
- The gun opens on the lead point, not the marker, between the ring's range and `gun_max_range_km`. The
  marker rule had no lead, and Design 021 measured it 134 px off the ring's point against the
  projection's 71 px.
- **Risk: feedback through the chase's own turning.** The projection adds back the travel the chase's
  keys account for. If that estimate is too large, steering toward the lead makes the target look faster
  toward it, which pushes the lead further. The cut bounds this at 120 px. The by-arm count of
  `HOLD[...]` reversals per pursuit minute watches for it (Validation 4).
- **Risk: the lock.** If a missile's circle is smaller than 190 px, the lead could take the target out of
  it, and launches would come less often in `lead` rounds (Validation 3).
- The emote's `aim_err` 0.2 is on the marker's error. With a large vertical lead (120 of 600 px is 0.2)
  the emote may wait longer in `lead` rounds.
- Settings: `pursuit_mode.target_projection.aim_share` (schema 0.0, `config.yaml` 0.5), `aim_max_px`
  (120) and `aim_smooth_s` (0.3).
- Tests: `tests/test_lead_aim.py`; the aim chain in `tests/test_aimed_ability.py`; the registry in
  `tests/test_round_trial.py`; the round start in `tests/test_tick_handlers.py`.

## Validation

1. **It runs.** Every round logs a `LEADAIM TRIAL:` line and both arms are drawn. The stats files carry
   `lead_arm_*` tags. There are no `lead_aim` or `target_projection_shadow` suppressed errors.
2. **It steers.** In `lead` rounds the chase is on the lead on at least half of the pictures with a
   projection (`LEADAIM:` shutdown line). `live_hud.png` shows `LEAD` at the cut point, checked by eye.
3. **The lock holds.** Launches per pursuit minute (`Ammo missiles:` falls) in `lead` rounds are no lower
   than in `marker` rounds, within sessions.
4. **It does not wobble.** Direct `HOLD[roll]` and `HOLD[pitch]` reversals per pursuit minute in `lead`
   rounds are within 1.2 times the `marker` rounds', within sessions.
5. **It pays.** After 100 or more rounds in each arm: score a round within sessions (Performance 013's
   method, `scripts/trial-shares.py`), and kills a launch by guidance (ADR 241's method).

## Related

- [Design 021](../hldd/021-gun-aim-on-the-lead-ring-hldd.md): the projection (Phase 5) and the gun ring
  trial.
- [ADR 186](186-an-ability-aimed-on-its-lead-diamond-the-nuke.md): the aim chain.
- [ADR 229](229-the-largest-functions-and-classes-may-shrink-and-may-not-grow.md): the size ratchet.
- [ADR 235](235-every-per-round-trial-is-one-row-of-a-registry.md): the trial registry.
- [ADR 241](241-the-picture-at-each-operator-fire-press-is-kept.md): the operator's launches and pictures.
