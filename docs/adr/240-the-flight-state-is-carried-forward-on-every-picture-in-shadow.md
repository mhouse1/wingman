# ADR 240 — The Flight State Is Carried Forward on Every Picture, in Shadow

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-13 | 1.10.0          |

Step 1 of [Design 022](../hldd/022-reinforcement-learning-over-wingmans-choices-hldd.md)'s low-flight plan
(revision of 2026-12-13, afternoon), and the position and altitude half of
[Design 020](../hldd/020-terrain-service-from-the-maps-own-geometry-hldd.md) Phase 2. A path planner that
steers along the ground (step 2) needs to know where the aircraft is now, not where the last minimap fix
put it 1.5 s ago. At the operator's 967 KPH that tick is about 400 m flown.

## Decision

- **D1. A monitor brings the state up to every picture.** `wingman/flight_state.py` runs as a capture frame
  observer on its own thread (ADR 230's pattern). On each new picture in battle, not respawning, it reads the
  compass heading from the `MINIMAP` crop and the speed and altitude from the `ALTITUDE_SPEED` glyphs
  (ADR 225). It reads the compass only with the padlock known off, because with it on the compass reads the
  camera. About six pictures a second reach the monitor in battle.
- **D2. Position: the last fix, along the fixes' track as the compass turns it.** Each tick's terrain-service
  fix (Design 020) anchors the state. It is timed by the grab of the picture it was read from, not by the
  time `observe` ran. From the fix the state is carried at the straight carry's speed: ADR 230's HUD
  horizontal speed, while it lies within 0.25 to 2 times the last two fixes' speed, else theirs. It is
  carried along the last two fixes' track, turned by as much as the compass has turned since the middle of
  those two fixes. That middle is the moment the track describes. Each heading turns the carry for 1 s after
  its picture, and the last turn holds after that. Before there are two fixes the speed is the HUD's, and the
  direction is the compass. Two fixes further apart than 700 m/s allows are a jump (a false match or a
  respawn). A jump is not scored, and the fixes start over from it.
- **D3. Altitude, vertical rate and flight path: ADR 230's fit.** The same check
  (`fast_pullout.build_check`) with the telemetry filter's bounds and dropped-digit hold, carried to now at
  its rate.
- **D4. Turn rate from the compass.** The median of the pairwise slopes of the headings of the last second,
  needing three headings over 0.4 s. A heading more than 120 deg/s from the one before is a misread until
  three come in a row.
- **D5. Shadow, with four carries scored on the same fixes.** Nothing reads the state yet. Each fix is scored
  against the state carried from the fix before (about 1.5 s) and the one before that (about 3 s), four
  ways:
  - `carry`: D2.
  - `straight`: the carry the terrain service flies today (`terrain_service.observe`: the last two fixes'
    velocity scaled to the HUD's speed).
  - `nose`: the first version, flown live from 18:12:42 on 2026-12-13. It flies at the last three
    fixes' speed (the chord from the oldest to the newest) along the compass itself, and on the track once
    a heading is stale.
  - `chord`: D2's direction at `nose`'s speed. Against `carry` it isolates the speed; against `nose`, the
    direction.

  The altitude carried from the fix before is scored against the reading nearest the new fix. Each fix logs
  `STATE: <state> miss <horizon> carry=<m> straight=<m> nose=<m> chord=<m> ...` at DEBUG. The monitor logs a
  `FLIGHTSTATE:` summary every 10 minutes: the misses' medians and p90s, how often the compass and altitude
  were read, the cost per picture, and the turn rate judged against a held roll key.
- **D6. Config.** `flight_state.enabled` is on in `config.yaml` and off by default in the schema, with
  `turn_window_s` 1.0, `max_heading_age_s` 1.0, `speed_fixes` 3, `max_fix_gap_s` 3.0, `max_carry_s` 4.0 and
  `log_every_s` 600. Live runs only, started beside the terrain service, so only where it has map data.

**Not in this ADR: the bank from the picture.** Design 020 Phase 2 also wants the bank angle. The turn rate
is what the bank produces under a pull, and the Actuator knows which keys wingman holds. The bank itself, from
the horizon in the picture, is measured on recorded frames before it is built. The planner of step 2 decides
whether it needs more than the turn rate and the keys.

## Why

**Offline, today's carry misses by 200 m at 3 s** (12 sessions of 2026-12-13, 08:26 to 16:19, 5,638 runs of
five fixes 0.8 to 3 s apart, every fix the service accepts). Each method carried the third fix forward and
was scored against the next fix (1.5 s) and the one after (3 s). These logs give one heading a tick, time
each fix by its log line, and carry the tick telemetry's HUD speed, about 0.6 s old. Script:
`test_screenshots/demonstrations/tools/carry_3s.py` (untracked, beside Research 020's).

| Carry | 1.5 s median | p90 | under 150 m | 3 s median | p90 | under 150 m |
|-------|--------------|-----|-------------|------------|-----|-------------|
| Today's: the fixes' velocity, scaled to the HUD's speed | 95 m | 231 m | 72% | 202 m | 495 m | 37% |
| The HUD's speed along the compass | 80 m | 201 m | 79% | 153 m | 383 m | 49% |
| The last three fixes' speed along the compass (`nose`) | 68 m | 175 m | 86% | 125 m | 321 m | 58% |

- The fixes are precise. On straight flight the middle of three fixes lies 18 m (median) from the line through
  the outer two.
- Offline, the fixes travel 0.54 to 1.52 times what the HUD's speed says (p10 to p90). The ratio on one tick
  correlates +0.39 with the next, so it is a persisting offset, not log-time jitter.
- A turn rate from compass readings a tick apart made the carry worse (91 m against 81 m at 1.5 s). Readings
  that far apart do not follow the turn, which is why D1 reads the compass on every picture.

**Live, the first version lost in level flight and overshot in turns** (the `nose` version, the operator's
`make r3`, 2026-12-13 18:12:42 to 18:53, 848 fixes; every window overlapped a full test run). On the
picture-timed fixes, with ADR 230's fresh HUD speed, the straight carry missed by 65 to 84 m at 1.5 s,
better than offline. By the turn rate at the fix:

| Turn rate at the fix | Fixes | `nose`, 1.5 s median | `straight`, 1.5 s median |
|----------------------|-------|----------------------|--------------------------|
| Under 3 deg/s | 540 | 66 m | 59 m |
| 3 to 8 deg/s | 114 | 79 m | 62 m |
| 8 to 15 deg/s | 84 | 102 m | 92 m |
| 15 deg/s and more | 98 | 128 m | 184 m |

- **Level flight.** The compass lay within 2 deg of the track flown (median absolute offset 2.1 deg, p10 −3.0,
  p90 +4.4). The loss there is the speed: the fixes' chord against the fresh HUD speed.
- **Turns.** In turns of 8 deg/s and more, the compass led the track flown into the turn by a median of
  16 deg (from 43 deg ahead to 3.5 deg behind, p10 to p90; 167 fixes). The compass is the nose, and the
  nose points inside the turn. Flying along it overshoots inside; flying the straight chord misses the turn
  altogether.
- That is D2. The fixes give the direction, the compass gives the turn since, and the speed is the HUD's
  while it agrees with the fixes.

**Why four carries are scored.** The offline logs cannot judge D2's direction. With one heading a tick the
carry cannot follow the turn between ticks, and there the nose's lead of about 16 deg roughly stands in for
the 15 deg a 20 deg/s turn adds in 0.75 s. Replayed over the offline logs, `nose` misses by 120 m at 3 s,
`chord` by 133 m, `carry` by 162 m and `straight` by 201 m. The offline logs cannot judge the speed either,
since their HUD speed is the stale one. The live summaries can judge both, on the same fixes.

**The altitude baseline.** The tick telemetry, carried at its own rate to the next tick, misses the next
reading by 31 m (median, p90 166 m) over 8,524 ticks of the offline sessions. Held, it misses by 57 m (p90
234 m). In the first live hour the glyph fit missed by 20 to 26 m (p90 100 to 105 m), after a first window
of 62 m.

## Consequences

- One more reader of each picture: a compass read and a glyph read, on a thread of its own. Its p50 was 4.6
  to 5.7 ms in the first live hour, all under a full test run, with a p99 of 38 to 72 ms. Validation 4 is
  read outside test runs. The main loop adds one call a tick (`add_fix`, under a lock it waits for at most
  0.2 s) after the terrain service's fix.
- The fix reaches the monitor through `relay_fixes`, which `main()` installs on the terrain service: it
  wraps that instance's `observe`, returns the reading unchanged, and passes each fix on with the minimap
  crop. The crop is a view of the tick's frame, so the fix is timed by that frame's grab. The terrain tick
  lives in `BehaviorTreeHandler`, which ADR 229's size ratchet holds at its size, so the tick has no line
  of its own for this. A reader of `_observe_terrain` does not see the relay there.
- The terrain service's own queries (`steer_check`, `level_clear`, `ground_ahead`, `escape_paths`) keep the
  straight carry. Moving them to this state is a later ADR, once Validation 1 holds live.
- `STATE:` adds a DEBUG line a tick in battle on maps with data, beside `TERRAIN:`.
- The ADR 202 session loop picks up the working tree at each relaunch. The `make r3` session started at
  18:12:42 took up the first version (`nose`, wired into `BehaviorTreeHandler`) while its first full test
  run was still going. That run passed everything but the size ratchet, which `relay_fixes` answers. D2 and
  the four scored carries go live at the loop's next relaunch.

## Validation

Read from the `FLIGHTSTATE:` summaries of the first two sessions on D2 with 20 rounds or more, in windows
with no test run. On 2026-12-09 a full `make test` on VEDA lifted the terrain service's `ms=` p90
from about 25 ms to 80 to 160 ms.

1. **Position.** The best of the four carries misses the next fix by a median of 70 m or less (p90 180 m or
   less) from the fix before, and 130 m or less (p90 330 m or less) from two fixes back. It also beats
   `straight` on the same fixes. If the best is not `carry`, the state takes the best one's speed and
   direction, in this ADR while it is Draft.
2. **Altitude.** The altitude carried to the next fix misses by a median under 31 m and a p90 under 166 m,
   the tick telemetry's own carry.
3. **Turn rate.** With one roll key held past the fit's window and 0.5 s, the turn rate is 2 deg/s or more
   the key's way on 90% or more of the judged pictures that turn 2 deg/s or more. (First live hour: 500
   agree, 40 against.)
4. **Cost.** The per-picture p99 is under 10 ms. Fewer than 5% of fixes are timed by the clock instead of
   their picture, and no `estimator busy` warning is logged.

When 1 to 4 hold, step 2 (the planner, offline) starts from the `STATE:` lines, and this ADR moves to
`Accepted`.
