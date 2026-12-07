# ADR 210 — An Empty-Rack Search Comes Down to the Ring's Height

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-06 | 1.10.0          |

Ends the ring return of [ADR 206](206-follow-a-golden-path-only-when-it-is-on-the-way.md) D8
by that ADR's Validation 3 rule. Follows up
[Anomaly 017](../anomaly/017-an-empty-rack-search-circles-above-a-ring-it-cannot-see.md).

## Decision

- **D1. The ring return is off** (`ring_return: false`). Over 325 rounds from 2026-12-04 19:11
  to 12-06 09:40, with no config change in that span, its arm re-armed 41 times in 167 rounds
  against 64 in 158. That is -0.16 a round, p 0.032, with rounds permuted within sessions
  (`airspace-shadow.py --by-arm`). ADR 206 Validation 3: "If the follow arm re-arms less at
  p under 0.05, the arm goes off." With the 10:38 to 13:50 session added (30 rounds, the last
  with the ring return), it is 58 in 186 against 73 in 174, p 0.144. So the re-arm loss is not
  established. The ring return stays off because it did not bring the searches down: its 16 long
  searches all had it steering and sat a median of about 1,400 m above the ring.
- **D2. The ring descent flies on the trial's follow arm** (`ring_descent: true`; the per-round
  draw and its `share: 0.5` are ADR 206's, so the by-arm scripts read it unchanged). With every
  rack empty and nothing on screen to steer at (no marker, no target, no marked objective), it
  brings the aircraft down to the nearest ring's height plus `ring_descent_margin_m` (300 m).
  It starts once the aircraft is `ring_descent_start_above_m` (200 m) over that, with the ring
  within `ring_descent_max_ring_m` (6 km). The control arm runs the same law, logs it and
  presses nothing. Logged as `RINGDESCENT[arm]:`, and the trial line now names ADR 210.
- **D3. It is paced by time to ground, not by an angle.** The fastest descent allowed is the
  altitude over `ring_descent_ttg_s` (45 s). A "down" pulse goes while the path is shallower
  than -20 deg and the descent is under half that rate. An "up" pulse goes when the descent is
  faster than that rate. At most one pulse (0.6 s) per flight-path sample, and at most one every
  2.5 s. There is no pull under 450 KPH (ADR 171), no push while the map says the path ahead
  meets the ground, and a limit of 90 s. The wings stay level and the pitch runs through
  ADR 171's descent branch, so a turn is a bank alone. A recovery, an evade or the climb-out
  after a re-arm comes first.
- **D4. Nothing caps the climbs.** The recommendation was to cap the `Climb` tactic and the
  stall prevention's afterburner while the racks are empty. The logs show neither is the cause:
  - During a pursuit the tree's `Climb` selection does not fly ("climb suppressed — the pursuit
    owns the airframe").
  - The climbs are the terrain avoidance's emergency climbs and the crash recovery. Both are
    safety holds.
  - The descent catches the zoom that follows them instead: a nose still above -20 deg at a
    high altitude gets a down pulse on the next sample.

## Why (measured)

These are the searches of 20 s or more with every rack empty and no marker on screen, from the
same 325 rounds (scratchpad `blind_search2.py`, `climb_causes.py`):

- **The count:** 16 on the follow arm and 10 on the control arm. All 16 follow-arm searches had
  the ring return steering, and 10 of them ended in a death or at the round's end.
- **Height above the ring:** a median of about +1,100 m. The longest follow-arm searches (101 to
  158 s) sat at 3,500 to 4,200 m, 1,800 to 3,300 m above the ring's height. 18 of the 26 had
  a median altitude more than 500 m above the ring, which is where D2 starts.
- **The climbs before them:**
  - 22 of the 26 had an emergency climb in the 40 s before or during the search.
  - 18 of those handed back with the path still climbing ("crash no longer predicted ... path
    +22 deg" or "+46 deg"), and the aircraft zoomed on by 1,000 to 1,500 m.
  - Stall prevention's afterburner was in 10 of them. A tree climb flew in only 2.
- **Today's case** (the operator's 'v' screenshot at 09:39:44,
  `tests/test-output/screenshot_20261206_093944.png`): Crimson Canyon, F-14, control arm. The
  emergency climb at 09:39:05 lifted the aircraft from 1,750 to 2,650 m. It then circled at
  about 2,450 m for 59 s above ring heights near 410 m. The look-down taps held the path at -4 to
  -8 deg. The round ended at 09:40:11 with no re-arm.

**Why time to ground:** the tree's hard recovery fires under 30 s to ground
(`recover_below_time_s`). A fixed -20 deg at 600 KPH (57 m/s) would trip it under about
1,700 m and start the climb this ADR undoes. At 45 s the descent eases as it comes down:
56 m/s at 2,500 m, and 16 m/s at 700 m.

## Consequences

- The follow arm no longer steers toward a ring by the map. With nothing on screen the search
  roll, the resupply pin's icon law and the look-down fly as on the control arm, except while
  the descent holds the wings level.
- A wings-level descent can carry the aircraft away from the ring. That is accepted: the marker
  has been seen 3 to 4 km out from near the ring's height (`TARGETPROJ ... km=4.00`), so the
  height matters more than the distance (inferred).
- The margins, the pacing and the pulse are named guesses.

## Validation

1. **The descent flies.** On the follow arm, `RINGDESCENT[follow]: start` precedes down pulses,
   and the altitude falls toward the target. The control arm logs `start` and presses nothing.
2. **The searches come down.** Rerun `blind_search2.py` by arm. On the follow arm the searches of
   20 s or more should sit near the ring's height (median under +500 m against the control arm).
3. **Re-arms do not fall.** Re-arms per round by arm (`airspace-shadow.py --by-arm`). If the
   follow arm re-arms less at p under 0.05, the descent goes off, as D1 did.
4. **No new crashes.** Deaths within 15 s of a `RINGDESCENT` pulse, by death card. A crash
   there is a reason to stop the trial at once.

## Revisions

- **2026-12-06 15:17: a restart keeps the pulse gap.** On the control arm at 14:50:44 the
  descent started and stopped 0.2 s apart as the run left its blind search. Each start cleared
  the last pulse and sample, so a marker flickering in and out of view could send a down pulse
  inside `ring_descent_min_gap_s`. They are now kept across a restart
  (`test_a_restart_does_not_reopen_the_pulse_gap`). First flown in the next session after 15:17.

## Evidence

Sessions with the descent are recorded in Anomaly 017.
