# ADR 208 — Get from the end screens to the lobby faster

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-05 | 1.10.0          |

D1 is superseded by [ADR 209](209-leave-the-end-screens-when-the-lobby-is-seen.md): the
frames it saved showed the scoreboard fading, not a second CONTINUE screen.

## Decision

The end of a round now loses time in three places. This ADR changes each of them. The
FSM's states and transition table do not change.

- **D1. CONTINUE is clicked while it shows.** After the last "Click to Continue" page,
  the click-through clicks the lower-right CONTINUE. It reads CONTINUE again
  `FINAL_CONTINUE_RECHECK_S` (1.0 s) after each click and clicks it again while a fresh
  frame shows it, at most `FINAL_CONTINUE_MAX_CLICKS` (3) times (`_press_final_continue`
  in `wingman/main.py`). Before, it sent one click and left the rest to the lobby scan,
  whose popup batch runs every 5 s. Each frame that still shows CONTINUE after a click
  is saved to `test_screenshots/end_screens/`. Those frames will show whether the first
  click came too early or a second CONTINUE screen follows.
- **D2. The second click waits for the PERFORMANCE frames, not for their reads.** The
  panel is read on a thread of its own (`_PanelReading`). Frames are read 0.3 s apart
  until one shows the panel. Then `SPARE_FRAMES` (2) more are grabbed 0.1 s apart, and
  the clicking goes on while they are read (`read_round`'s `on_ready`). The reading is
  still booked before the state leaves GAME_END_B. AI-005-1's shadow look at later pages
  runs after the lobby transition.
- **D3. "Click to Continue" is looked for every second once the battle HUD is blank.**
  The poller wakes every `CLICK_TO_FAST_INTERVAL_S` (1 s). It scans every
  `CLICK_TO_INTERVAL_S` (5 s) as before. It also scans on every wake-up in a battle state
  whose health readout has shown no digits for `CLICK_TO_FAST_AFTER_BLANK_S` (1 s)
  (`GameStateAnalyzer._click_to_scan_due`).

## Why

The baseline is 149 rounds from the four sessions of 2026-12-05. Times are medians,
from `wingman_20261205_*.log`.

| Phase | Median | Cause |
|---|---|---|
| Prompt on screen to detected | about 2.5 s (estimated) | The poller looked every 5 s |
| First click to second click | 2.66 s | The click-through waited for two panel reads of about 0.9 s each |
| CONTINUE click to its second click | 3.01 s (127 of 149 rounds) | The lobby scan's popup batch clicked it |
| Detected to PLAY click | 16.6 s | All of the above, plus the other pages and the lobby |

A typical round, 2026-12-05 17:06, from `wingman_20261205_165057.log`:

```
17:06:04,332 Analyzer: CONTINUE button detected (text='CONTINUE')
17:06:04,332 Clicking FINAL_CONTINUE at (1680, 1116)
17:06:05,164 Lobby quick-scan: no lobby crops detected (stalled 0.0s)
17:06:07,247 Lobby quick-scan: popup 'FINAL_CONTINUE' detected (text='CONTINUE')
17:06:07,247 Lobby quick-scan: popup batch completed in 2.08s (detected)
17:06:07,247 Clicking FINAL_CONTINUE at (1680, 1116)
17:06:09,932 Lobby quick-scan: PLAY detected (text='PLAY') — clicking
```

The pages turn by themselves. On 2026-12-05 at 07:15, the frame after a good panel read
(`kda '1/4/2' score '250'`) already showed PILOT RANK, and that round went unread. D2
grabs the second frame before reading the first, so it is both faster and more likely to
catch the panel while it is up.

The expected saving is about 2.5 s from D1, 1 s from D2 and 2 s from D3. A round takes
about 5.3 minutes, so the gain is about 2% more time flying.

## Consequences

- Every round's lobby transition comes `FINAL_CONTINUE_RECHECK_S` after its last CONTINUE
  click, not straight after it. The ADR 094 settle is timed from the same point.
- Every click still needs a fresh frame showing its target. CONTINUE's crop is close to
  PLAY's (1680, 1116 against 1709, 1100), so a click is sent only on a frame that reads
  CONTINUE, and there are never more than three.
- A round whose two spare frames do not read alike is not read. Before, it could read up
  to six frames. The unread rate is the check on this: 9 of 897 rounds (1.0%) in the
  saved corpus.
- During a respawn the health readout is blank too, so the poller scans every second
  then. That adds one small OCR crop per second on the 13-worker pool.
- D3 is the only part that changes how long the battle OCR runs. GAME_END_B already
  schedules none (`analyze_frame` returns early there; 0 battle OCR batches in GAME_END_B
  in `wingman_20261205_180846.log`). Before D3, the full battle batch ran on a screen with
  no HUD from the round's end until the next 5 s poll.
- Not changed here: the 0.5 s and 0.8 s fixed waits between pages, and the lobby scan's
  serial popup batch. Both are candidates for a later ADR.

## Validation

Over one full session, time these log lines and record the results here. The phases
run from "detected 'Click to' text" through "Clicking click_to_continue",
"ROUND PERFORMANCE", "Clicking FINAL_CONTINUE" and "Final continue click complete" to
"Clicking PLAY".

1. CONTINUE to PLAY: rounds that still show "Lobby quick-scan: popup 'FINAL_CONTINUE'
   detected" after the click-through, down from 127 of 149.
2. First click to second click, down from 2.66 s.
3. Last HUD read to detection, down from a median of 6.6 s.
4. "ROUND PERFORMANCE: not read" rate no worse than about 1%.
5. Respawn OCR timings in the per-round crop table unchanged.
6. The frames in `test_screenshots/end_screens/` say which case D1 met.
