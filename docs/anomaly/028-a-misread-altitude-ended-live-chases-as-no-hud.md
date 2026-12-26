# Anomaly 028 — A Misread Altitude Ended Live Chases as "No HUD"

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-21 | 1.10.0          |

## Summary

[ADR 200](../adr/200-no-hud-no-start-key-and-no-pursuit.md) D2 stops a pursuit after
`pursuit_mode.no_hud_stop_s` (15 s) with no HUD. It asked the plausibility filter's altitude
signal how long ago it last accepted a reading. Sometimes the altitude OCR misread several times in
a row, and the third bad reading in the streak was above the filter's 60,000 cap. The filter then
cleared the signal to empty, and its age became None. The stop took None for "no altitude since the
pursuit began" and ended a live chase, with the HUD on screen, as `end=no_hud`. With every rack
empty nothing restarts the chase (`HEALTH ALIVE — missiles empty, skipping restart`).

## The round that showed it (measured, `wingman.log`, 2026-12-21)

The operator's `make r1` session from 04:31, round 4, MiG-31 (R-33 Amos).

| Time | Event |
|---|---|
| 04:46:43 | The pursuit starts and steers on the enemy's icon (`ICONPTS: rung=icon`) |
| 04:47:02 to 04:47:09 | Both racks empty: R-33 4 to 0, then the secondary 2 to 0 |
| 04:47:06 to 04:47:13 | Six rejected altitude reads in a row, diving at about 2,200 down to 1,200 m: raw 19861, 18370, 47648, 1462, 1269, 71067. 47648 became the new seed (the tick line shows `alt=47648.0` at 04:47:14), so the real 1462 and 1269 were rejected against it |
| 04:47:12.302 | The dive recovery takes the airframe from the chase (ADR 148) |
| 04:47:13.631 | Misread 71067 m: over the cap, the third rejection in a row, so the filter clears its altitude |
| 04:47:13.658 | `pursue_and_engage — no HUD altitude for 30s, this is no battle: pursuit stopped`. The 30 s is the pursuit's own age. The last plausible raw read was 1269 m at 04:47:12.041 |
| 04:47:14.321 | `HEALTH ALIVE — missiles empty, skipping restart` |
| 04:47:14 to 04:48:14 | The enemy's icon sits on screen at about (1110-1155, 500-724) on every tick. Outside a pursuit the tracker locks only on a nameplate, so `TRACKPICK: gate=reject` throughout. The aircraft flies straight, heading 302 |
| 04:48:05 | Map boundary crossed, RETURN TO BATTLE. The operator's `v` screenshots at 04:48:08 and 04:48:12 (`tests/test-output/screenshot_20261221_044808.png`, `_044812.png`) show the icon beside the tail fin and both racks at 0 |
| about 04:48:16 | Died outside the boundary. The pursuit restarted only after the respawn, at 04:48:24 |

The same session's 04:36:20 pursuit ended the same way: `for 50s`, after a misread of 76291 m.

## How widespread (measured)

Every log from 2026-12-14 to the live session at 05:05 on 12-21 (125 archived logs and
`wingman.log`): 1,319 rounds, 5,743 pursuits, 1,056 `end=no_hud` stops.

- **39 stops had the HUD up**: a plausible raw speed or altitude (ADR 195's ranges, speed 100 to
  4,000 KPH, altitude -500 to 15,000 m) under 10 s before the stop and again within 5 s after it.
  That is 3.0% of rounds, about one a 30-round session. About half said exactly 15 s (the clear
  came in the pursuit's first 15 s), the rest 16 to 109 s.
- **The other 1,017 are round ends.** Their last plausible read is about 14.3 s before the stop,
  where the 0.7 s is the gap between a frame's capture and its log line.

The classification reads the log's PADLOCK lines before and after each stop, not the frames, so
the 39 are inferred from those reads. The method, so it can be repeated (the script was a
scratchpad file and is not kept): for each `pursue_and_engage — no HUD ... for` line, find the
`PADLOCK: ... | Altitude: A | Speed: S` lines whose speed is 100 to 4,000 or altitude -500 to
15,000; the stop had the HUD up if one is under 10 s before it and one within 5 s after it.
Rounds are `Game state: .*→ GAME_END_B` lines. What a false stop costs
depends on the racks and is not counted: with missiles left the mission restarts at once; with
every rack empty nothing does, as at 04:47:13.

## Fix

`Controller.hud_seen_age_s()` reads the analyzer's `hud_telemetry_age_s()`: ADR 195's time of the
last plausible raw speed or altitude, stamped before the plausibility filter, which a clear does
not reset. The pursuit's stop uses it, and its line now reads `no HUD speed or altitude for Ns`.
`hud_telemetry_age_s` joins the `Perception` port and its test fake. The start keys (ADR 200 D1)
still read the filtered altitude.

`tests/test_no_hud_no_pursuit.py::test_a_cleared_altitude_with_the_hud_up_keeps_going` holds a
pursuit with the filtered altitude cleared and the raw read fresh. It fails on the old guard.

A round-end stop now fires about 0.7 s later than before, because the raw stamp is the time the
reading arrived, not the time its frame was captured.

## What the next session should show

- `no HUD speed or altitude for` (the new text) and no `no HUD altitude for`: the session runs the
  fix.
- No stop with plausible reads before and after it (the method above). At the old 3.0% a round,
  a 30-round session has a 40% chance of none by luck, so one clean session proves little. About
  100 rounds bring that chance under 5%.
- Round-end stops, about one a round, as before.

## Open

- The filter takes a misread under its 60,000 cap as a new seed (47648 at 04:47:09), and then
  rejects the real altitude against it. The HUD reads metres, and no map is above about 8,000 m.
- With every rack empty no mission restarts, even on a jet with a gun (the 04:36 pursuit shows
  `gun=3.3s`).
- Outside a pursuit the tracker locks only on a nameplate, never on the icon alone.

## Sessions

| Session | Code | Rounds | `end=no_hud` stops | With the HUD up | Notes |
|---|---|---|---|---|---|
| 2026-12-14 to 12-21 04:31, 125 archived logs | before the fix | 1,316 | 1,052 | 37 | Baseline |
| 2026-12-21 04:31, `make r1` (operator's) | before the fix | 7 | 6 | 2 | 04:36:20 (`50s`) and 04:47:13 (`30s`). The operator ended it with Backspace (standby 05:26:41, closed 05:27:00); log `logs/wingman_20261221_052700.log` |
| 2026-12-21 05:27, `make r1` (operator's, desktop launcher) | the fix | 0 | 0 | 0 | The operator took standby at 05:27:33, 20 s in, flew by hand and closed it at 05:37:01 |
| 2026-12-21 05:37, `make r4` (operator's, acct4, desktop launcher) | the fix | 0 by 05:41 | 0 | 0 | The first session wingman flies with the fix. Watching stopped at 05:41 at the operator's word, before its first round; the session runs on |

**Where this stands (2026-12-21 05:41).** The fix is in the working tree, uncommitted, and the
05:37 session runs it; no round has been judged yet. To close it: apply the method above to the
logs from 05:37 on, and look for any `no HUD altitude for` line (the old text, meaning old code).
After about 100 rounds with no stop that had the HUD up, tick ADR 200's live validation for D2.

The gate on 2026-12-21 05:32: lint clean; `make test` 5,970 passed, 1 skipped, 4 failed, none from
this fix. `test_round_scores` fails at HEAD (the script names `acct4` `mobius4`; the test still
expects `acct4`). Three `test_weapon_panel_ocr` cases fail on the uncommitted ADR 246 `radar`
names (Meteor, AIM-4, Falcon), which the test still expects to have no class.
