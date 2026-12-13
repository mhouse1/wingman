# ADR 230 — The Pull-Out Check Runs on Every New Picture, in Shadow

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-10 | 1.10.0          |

This is [Future 020](../FUTURE/020-architecture-assessment-third-pass.md) item 3b.

The live pull-out trigger judges the altitude and speed the telemetry OCR reads. It was scored in
Code Review 019 cycle 32 and has flown since cycle 34. It gets one reading per 1.5 s tick, and that
reading is 0.62 s old at p50 when it lands ([ADR 225](225-the-hud-numbers-are-read-by-glyph-templates-in-shadow.md)).
Its 2 s reaction allowance covers the reading's age as well as the time the climb takes to start.
Cycle 32 scored a 600 m floor over 373 missions:

- it fired 2 s or more ahead of 55% of the kill-card crashes;
- it raised 4.7 alarms a mission;
- 17% of its alarms were followed by a crash.

ADR 225's glyph reader reads the same crop in about 1 ms. The pursuit flies 78 to 89% of battle
time and grabs about six pictures a second (Future 020). [ADR 226](226-thread-grabs-are-counted-and-can-share-one-x-connection.md)'s
census marks which of those pictures repeat the one before.

## Decision

- **D1. A check on every new picture.** `wingman/fast_pullout.py`:
  - **Feeding it.** `Capture.add_frame_observer` hands the monitor every picture the capture grabs.
    These are the threads' grabs (the pursuit's, mostly), each with the census's repeat verdict,
    and the main loop's one a tick. The observer copies the `ALTITUDE_SPEED` crop and returns.
    The monitor's own thread, `fast-pullout`, reads the copy by glyph. It skips:
    - a picture the census marks as a repeat;
    - a crop identical to the last one.
  - **The fit.** `FastPulloutCheck` fits the vertical rate to the readings of the last second.
    It needs at least three readings spanning 0.25 s. With only one picture a tick, it takes the
    newest three, if they lie within 3.5 s. The fit is Theil-Sen (the median of the pairwise
    slopes), so one misread does not move it.
  - **The pull-out.** The flight path comes from the fitted rate and the median airspeed.
    `pullout.lowest_point_m` then gives the bottom of a pull-out started after `fast_reaction_s`
    (0.75 s) plus the newest reading's age. The floor is the live trigger's `floor_m` (600 m).
  - **What it refuses.** It refuses the readings the telemetry filter would refuse:
    - readings outside the altitude bounds;
    - a jump past the 1,000 m/s ceiling (ADR 097). Three such jumps in a row start a new window.
    - a dropped digit against an anchor of 1,000 m or more (ADR 150). A dropped digit never
      seeds a window, not even after a gap or a run of rejections.
  - **Restarts.** With no reading for 2 s, a new window starts and the anchor is kept. A respawn
    or leaving the battle starts everything over, the anchor included. A path of 85 degrees or
    more neither fires nor clears the check, as in the live trigger (cycle 33).
- **D2. Shadow.** `behavior_tree.climb.pullout.fast_shadow` (default on) runs the check in live
  sessions only, never in a replay or capture run. It judges in every battle state, manual
  included, as the live trigger does. Nothing reads its verdict. It logs:
  - `FASTPULLOUT: would fire` (INFO) when the lowest point goes under the floor, and
    `FASTPULLOUT: clear after` (INFO) when it comes back;
  - `FASTPULLOUT: est` (DEBUG) for each fit whose lowest point lies within 600 m of the floor, so
    other floors and reaction allowances can be scored offline;
  - a summary every 10 minutes. It gives the pictures read and the rate per second in battle,
    the repeats skipped, the readings refused (dropped digits among them), the alarms, and the
    read time at p50 and p99.
- **D3. The comparison.** `make fast-pullout-lead` (`scripts/fast-pullout-lead.py`) scores both
  checks over the same stretch of each log written with the fast check on. A crash is a death
  with no kill card. For each check it reports:
  - alarms per round and per battle hour;
  - the share of crashes warned 0, 1, 2 and 4 s or more ahead, and the median lead;
  - precision: the share of alarms followed by a crash within 10 s;
  - for the crashes both checks warned, how much earlier the fast check warned.

  It then re-scores the `est` lines at floors of 500 to 800 m and reaction allowances of 0.25 to
  2 s. It names the setting with the fewest alarms that still warns as many crashes 2 s ahead as
  the live trigger.
- **D4. Not in this ADR.** Letting the fast check start a climb would be a per-round trial on
  score (Design 022), under its own ADR. That ADR waits for three conditions:
  - this ADR's Validation is met;
  - ADR 225's Validation is met;
  - D3 shows the live trigger's 2 s coverage at 25% fewer alarms a round or better.

## Consequences

- The flight code sees no change. The live trigger still decides.
- One more thread runs. It reads a small crop four or five times a second while the pursuit
  flies. The grabbing thread pays only for copying that crop.
- `main()` hands the kill-card reader's setup to `_start_shadow_readers`, which also starts this
  monitor, so `main()` is 7 lines shorter ([ADR 229](229-the-largest-functions-and-classes-may-shrink-and-may-not-grow.md)).
- While the aircraft flies near the floor, the `est` lines add up to one DEBUG line per new
  picture.

## Evidence (offline, 2026-12-10)

- **Synthetic dives** (`tests/test_fast_pullout.py`). A steady dive at -100 m/s and 720 KPH fits
  -30 degrees, and the check gives the lowest point `lowest_point_m` gives. One misread among
  six readings leaves the fitted rate unchanged.
- **Archived frames.** On 40 full frames from `test_screenshots/corpus`, the crop the monitor cut
  read the same 35 altitudes as the reader builder's own crop.
- **The glyph reader live** (22:32 to 22:53, 561 passes, `HUDDIGITS:`). The altitude agreed with
  EasyOCR on 447 rows and differed on 11, against 1 in 300 offline.
  - Several of the 11 are the glyph reader's errors: 1821 read as 18, 2537 as 253 and 1715 as 5.
    D1's dropped-digit hold is for these: none of them can seed the fit.
  - Others are EasyOCR's errors: 31530 for 1530 and 71230 for 1230.
- **The live trigger** in the session that ended at 22:32: 46 alarms in 29 rounds.

## Validation

1. In one live session, the summaries show at least 3 pictures read a second in battle while the
   pursuit flies, and a read p99 under 10 ms.
2. `make fast-pullout-lead` reports both checks over sessions with at least 30 kill-card
   crashes, and D4's question is answered either way.
3. Ten fast alarms that no crash followed are checked against their `est` lines. Any alarm a
   misread caused is fixed, with a test.
4. `tests/test_fast_pullout.py` and `tests/test_fast_pullout_lead.py` pass in `make test`.

## Alternatives considered

- **Feed the fast readings into `TelemetryProcessor`.** Its rate comes from the last two
  accepted readings. Those would be 0.2 s apart, so a 1 m step moves the rate by 5 m/s, and a
  50 m misread moves it by 250 m/s. A Theil-Sen fit over the window does not move. This ADR
  reuses the filter's gates instead (D1).
- **Read only the threads' grabs.** The check would be blind whenever the pursuit does not run,
  11 to 22% of battle time, which biases the comparison against it. With the main loop's picture
  as well, the fast check always has at least the frames the live trigger reads.
- **Wait for ADR 225's Validation before building.** The shadow changes nothing in flight, and
  D3's data takes sessions to gather. D4 still waits for that Validation.
