# ADR 209 — Leave the end screens when the lobby is seen

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-06 | 1.10.0          |

Supersedes [ADR 208](208-get-from-the-end-screens-to-the-lobby-faster.md) D1. ADR 208's D2
and D3 stand.

## Decision

The click-through now leaves GAME_END_B only when it sees the lobby, and it hands the lobby
scan the frame that shows it. The FSM's states and transition table do not change.

- **D1. The FSM says GAME_LOBBY only with the lobby on screen.** After the last "Click to
  Continue" page, the click-through reads fresh frames `LOBBY_POLL_S` (0.3 s) apart. Each
  frame is read in one parallel batch of PLAY, READY, UNREADY, click_to and FINAL_CONTINUE
  (`GameStateAnalyzer.read_after_round`). When a lobby button reads, it fires
  `continue_clicked`. It then passes that frame to the lobby scan and wakes the scan
  (`offer_lobby_frame`). The PLAY click and every rule that can hold it back stay in the
  lobby scan: ADR 094 finish round, ADR 166 squadron errand, ADR 196 join refused and the
  squad leave. If no lobby shows within `LOBBY_WAIT_S` (12 s), the state moves to
  GAME_LOBBY anyway, and the lobby scan's popup batch takes over, as it did before.
- **D2. One click-through at a time.** The main loop starts a click-through through
  `_OneAtATime`, which refuses while the last one runs.
- **D3. Two prompt misses end the pages, not one.** A missed "Click to Continue" read is read
  again `PROMPT_RECHECK_S` (0.3 s) later. The re-read comes out of the settle before
  CONTINUE, so a normal round waits no longer. A prompt that comes back while D1 watches is
  clicked, within the same 7-click cap.
- **D4. CONTINUE is clicked again only after 3 s.** It is clicked when first seen. It is
  clicked again only if it still shows `FINAL_CONTINUE_RECLICK_S` (3 s) after the last
  click, at most 3 clicks. No click goes out on a frame that shows a lobby button, because
  CONTINUE's click point (1680, 1116) lies inside the PLAY and READY crops.

## Why

The baseline is 57 rounds from `wingman_20261205_232608.log` and
`wingman_20261206_023549.log`. These ran ADR 208. Times are medians.

| Phase | Median | Cause |
|---|---|---|
| First CONTINUE click to PLAY readable | about 5 s | The game fades the scoreboard and loads the lobby |
| PLAY readable to PLAY seen by wingman | 1.37 s | The lobby scan read the main loop's frame, up to 1.5 s old, on a 1 s tick, and a 1.6 s popup batch held it in 15 of 31 rounds |
| PLAY click to GAME_WAITING | 0 s | `play_clicked` fires at the click |
| Prompt detected to PLAY click | 16.1 s | |

ADR 208's D1 gained nothing. All 25 frames it saved a second after a CONTINUE click showed
the same scoreboard, fading out. No second CONTINUE screen exists. From the first
CONTINUE click, PLAY was seen after a median of 7.6 s with one click and 7.1 s when the
click-through clicked again.

The tail costs more. In 3 of the 57 rounds a single missed prompt read ended the pages
with the end screens still up. The FSM then said GAME_LOBBY, ADR 087's blackout rescue
found the prompt again, and a second click-through started over the first. Those rounds
took 26, 62 and 81 s from the prompt to PLAY. 2026-12-05 20:13:

```
20:13:50,939 Analyzer: detected 'Click to' text (matched: 'CLICKTOCONTINUE') → GAME_END_B
20:13:51,102 Clicking click_to_continue at (939, 1094) x1
20:13:58,634 Final continue click complete → GAME_LOBBY
20:13:59,943 Click-to OCR re-enabled: GAME_LOBBY blackout — the forced state may be wrong (ADR 087)
20:14:13,476 Clicking FINAL_CONTINUE at (1680, 1116) x1
20:14:13,491 Clicking FINAL_CONTINUE at (1680, 1116) x1
20:14:15,753 Final continue click complete → GAME_LOBBY
20:14:16,457 Final continue click complete → GAME_LOBBY
20:15:12,329 Clicking PLAY at (1709, 1100) x1
```

The expected saving is about 1 s on a median round, because PLAY is seen within one
0.3 s poll and not 1.37 s later. The 26–81 s rounds should become ordinary ones. The
game's 5 s load remains.

## Consequences

- GAME_END_B now lasts until the lobby shows, a median of about 5 s longer than before. In
  GAME_END_B, `analyze_frame` schedules no battle OCR and the lobby scan does nothing, as
  before.
- The click-through runs a five-crop OCR batch every 0.3 s for about 5 s per round on the
  13-worker pool.
- The ADR 094 settle is timed from `on_complete`, which now fires when the lobby is seen,
  later than before.
- ADR 087's lobby blackout rescue stays. It should find nothing in a round D1 handled.
- A squad lobby whose leader starts the match before PLAY reads falls back after 12 s, as
  before.
- The 30 s GAME_END_B guard in `main()` stays. Pages (about 5 s) plus the 12 s watch end
  well inside it.

## Validation

Over one full session, from the log:

1. "End-of-round: lobby seen (PLAY) … after the pages (ADR 209)" in most rounds, and
   "no lobby 12s after the pages" rare.
2. Prompt detected to "Clicking PLAY": median below 16.1 s.
3. No round with two "Final continue click complete" lines. "a click-through is already
   running" counts the overlaps D2 refused.
4. "'Click to Continue' read again after a miss" counts the rounds D3 kept.
5. "ROUND PERFORMANCE: not read" rate no worse than about 1%.

## Live results

| Session | Code | Rounds | Prompt to PLAY click, median | Lobby seen to PLAY click | Notes |
|---|---|---|---|---|---|
| Baseline: `wingman_20261205_232608.log`, `wingman_20261206_023549.log` | ADR 208 | 57 | 16.1 s | 1.37 s (PLAY readable to seen) | 3 overlapping click-throughs, 26–81 s |
| `make r3` from 2026-12-06 06:22 (acct3, MiG-23) | ADR 209, working tree | 6 | 13.5 s (12.5–14.4) | 0.27–0.31 s | 0 timeouts, 0 overlaps, 0 re-reads, 0 CONTINUE re-clicks, 0 lobby blackouts |

All six rounds took the "lobby seen" path. CONTINUE's click to the lobby seen took 3.6–4.4 s,
so the game's load is the rest. Six rounds are a small sample.

One of the six first PLAY clicks did not take (06:39:28, 0.29 s after the lobby was seen).
The GAME_WAITING fallback clicked it again 13 s later. Before ADR 209, 23 of about 256 rounds
on 2026-12-05/06 logged "re-clicking (click missed)" (about 9%), so 1 in 6 is not yet a change.
Watch this rate: a click sent too soon after the lobby appears would raise it.

### Lobby popups (for the navigator question)

Over 227 rounds on 2026-12-05/06 (ADR 208 code), counted from "Final continue click
complete" to the PLAY click:

- 161 rounds (71%) logged a lobby "popup". It was FINAL_CONTINUE, the end screen that ADR
  209 now handles in the click-through.
- 15 rounds (7%) had a real lobby popup: SILVER 10, REVEAL_ALL 2, INVITED 2,
  TAP_HERE_TO_CONTINUE 1. Their median was about 15 s, against 6.5 s with no popup.

A navigator that read popups every tick, not every 5 s, would save at most about 4 s in those
rounds. That is about 0.3 s a round on average. Its case rests on reliability and simpler
code, not speed.
