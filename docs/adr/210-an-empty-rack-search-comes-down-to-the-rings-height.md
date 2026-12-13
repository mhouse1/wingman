# ADR 210 — An Empty-Rack Search Comes Down to the Ring's Height

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-06 | 1.10.0          |

> Superseded in part by [ADR 218](218-the-ring-descent-stays-over-the-ground.md): the descent's target and pace (D2, D3)
> count the ground under the aircraft and along its track.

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
  brings the aircraft down to a ring's height plus `ring_descent_margin_m` (300 m). The ring is
  the lowest one with a known height within `ring_descent_max_ring_m` (6 km), whatever the
  heading, and the target never rises while a descent flies (revised 2026-12-07; it was the ring
  ahead, see Revisions). It starts once the aircraft is `ring_descent_start_above_m` (200 m)
  over that. The control arm runs the same law, logs it and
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

- **2026-12-07: the lowest ring within reach, and a target that never rises.** The descent took
  the ring a resupply run heads for, which is the nearest ring within 45 deg of the heading. An
  empty-rack search circles, so that ring changed every few seconds, and a switch to a higher
  ring ended the descent as if it had arrived. Measured over the six logs from 2026-12-06 13:51
  to 12-07 05:34 (both arms; the control arm logs the same law):
  - All 10 descents that ended "at the target" were such a switch. Each ended at 1,338 to
    1,949 m against a target that had jumped to 2,000 to 2,110 m. None reached its own ring.
  - On Crucible at 03:37 the ring switched between ring 0 (642 m, 4 km off) and ring 1 (about
    1,700 m, 2.2 km off). The descent started and ended that way five times in 31 s, between
    2,071 and 1,778 m.

  Now the ring is `descent_ring` in `wingman/golden_follow.py`: the lowest ring with a known
  height within 6 km, whatever the heading. While a descent flies its target only falls.
  Tests: `test_a_higher_ring_on_the_way_down_does_not_end_the_descent`,
  `test_the_tick_hands_the_lowest_ring_in_reach_not_the_ring_ahead`. First flown in the
  `make r2` session launched on 2026-12-07 (Anomaly 017).

  The trial had almost nothing to judge before this. Over the same logs the descent started in
  3 of 68 follow rounds and 17 of 73 control rounds, and sent 9 pulses on the follow arm in all.
  The follow rounds also emptied their racks about half as often (21 against 40 times), which
  looks like chance, since nothing else differed between the arms. Re-arms: 25 in 68 follow
  rounds against 29 in 73 (p 0.783, rounds permuted within sessions).

- **2026-12-07 09:17: the descent off, by Validation 4** (`ring_descent: false`). The first
  follow-arm descent after the revision ended in a crash. Measured, from the 07:59 `make r2`
  session (acct2, SU-33, Crucible, round 11):

  | Time | What the log shows |
  |---|---|
  | 09:17:06 | Every rack empty, climbing through 2,098 m at +132 m/s, 44 m/s across the ground: the top of a zoom |
  | 09:17:07.9 | Descent start for ring 0 (642 m, down to 942 m) at 2,296 m, path +33 deg. Down pulse. The map: no contact ahead |
  | 09:17:10.9 | Path -27 deg, sinking 103 m/s at 2,376 m, 203 m/s across the ground. The map predicts contact in 2.7 s; the emergency climb starts. The descent sends an up pulse in the same tenth of a second |
  | 09:17:11.2 | The pursuit yields pitch and roll to the dive recovery |
  | 09:17:17 | Respawn screen. Death card: no kill card on 4 reads, a crash |

  The crash came about 9 s after the down pulse and 6 s after the up pulse. Whether the
  descent caused it is not shown: the jet was slow at the top of its zoom and would have
  nosed over anyway, and the emergency climb flew the last 6 s (inferred). Validation 4 was
  written before the trial to settle exactly this case, so the descent is off. The 07:59
  session is stopped with `z` in round 12 and relaunched with the descent off (Anomaly 017).

## Evidence

Sessions with the descent are recorded in Anomaly 017.
