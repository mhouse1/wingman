# ADR 209 — Leave the end screens when the lobby is seen

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-06 | 1.10.0          |

Supersedes [ADR 208](208-get-from-the-end-screens-to-the-lobby-faster.md) D1. ADR 208's D2
and D3 stand. [ADR 213](213-the-end-of-round-watcher-clicks-what-it-sees.md) extends the watcher
after the pages: it clicks REVEAL ALL, TAP HERE TO CONTINUE and a prompt still up.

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

- **D6. The operator's 'n' reads the screen.** Outside a battle state the key reads fresh
  frames every 0.3 s for up to 5 s (`Controller._scan_for_lobby_button`). When one shows a lit
  PLAY or READY (D5), it moves the FSM to GAME_LOBBY if needed and hands that frame to the lobby
  scan with its 10 s retry hold lifted (`offer_lobby_frame(clear_retry=True)`). The scan clicks
  within one OCR batch, under all its rules. UNREADY on screen needs no click. With no lobby
  button, GAME_WAITING and GAME_STARTING are left alone. Before this, the key clicked the PLAY
  position without reading anything in GAME_LOBBY, then held the lobby scan's own click off for
  10 s (`note_lobby_click`, now removed). It did nothing at all in GAME_WAITING and
  GAME_STARTING. At 08:25:30 on 2026-12-06 the FSM said GAME_STARTING while the lobby showed
  READY: QUEUE_FALLBACK had taken a READY click on a greyed button for a match search. The
  operator's 'n' did nothing, and READY was clicked 19 s later, after ADR 102's walk-back.
  Battle states keep their guards: a single press is refused, a double press forces the
  lobby, and in GAME_BATTLE_MANUAL it hands the aircraft back.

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

Update at round 11 (07:33:44): a second first click did not take, 0.30 s after the lobby was
seen and 4.5 s after the CONTINUE click. That makes 2 of 11 (measured). For comparison, the
2026-12-05/06 rounds grouped by time from the last CONTINUE click to the PLAY click (measured,
206 rounds, ADR 208 code):

| CONTINUE to PLAY | Rounds | First click missed |
|---|---|---|
| under 4 s | 75 | 16 (21%) |
| 4 to 12 s | 120 | 2 (2%) |
| 12 s or more | 11 | 0 |

The under-4 s group before ADR 209 is mostly the lobby scan's late CONTINUE re-click. That
click lands on PLAY (inside the PLAY crop) and the PLAY click that follows cancels the search
(inferred). ADR 209 sends no such re-click, so it does not explain its two misses. Two causes
remain: PLAY shows before the lobby takes input, so a click 0.3 s after it appears is lost
(inferred), or the 2% seen before (2 of 11 against 2% has p about 0.02). They cannot be told
apart from the log. So from the first session after round 30 of the 06:22 session, each round
keeps the frame that showed the lobby and three more 0.3 s apart (`_keep_the_lobby_frames`,
`test_screenshots/end_screens/*_lobby_seen*.jpg`). The frames of a round that logs "re-clicking
(click missed)" show the lobby as the click landed. A missed click costs about 13 s, so at 2 in
11 it would take back most of ADR 209's gain.

Round 12 (07:42:06, a squad lobby): READY was clicked 0.26 s after the lobby showed, and the
GAME_WAITING fallback re-clicked it 15 s later. That makes 3 of 12 (measured). Three or more
misses in 12 rounds at the earlier 2% rate has p about 0.002, so the early click is the cause
(the mechanism, a lobby not yet taking input, is inferred). Round 13 (07:48:25, squad READY)
missed too: 4 of 13. In all four the re-click, 10.5 to 12 s later, took: the match search
started 2 to 7 s after it (measured), so a later click on the same lobby works.
Round 14 (07:53:26, squad READY) missed as well: 5 of 14, and 3 of 3 squad READY lobbies.
Before ADR 209 (2026-12-04 to 06, measured) first clicks missed in 39 of 414 PLAY lobbies
(9%, most of them the CONTINUE re-click case above) and 9 of 63 READY lobbies (14%).

- **D5. The lobby is handed over only once its button is lit.** Revision 1 (live in the r1
  session from 08:06) waited a fixed 1.0 s after the lobby first showed. Its first two rounds
  kept the frames, and they show the cause: while the lobby loads, the PLAY/READY button is
  greyed (90th-percentile grey level 188) and OCR reads its text all the same. Lit, it reads
  255, as in every archived lobby; UNREADY reads 172. At 08:13 the button lit within the 1.0 s.
  At 08:19 it was still greyed 2.4 s after it first showed and lit about 0.6 s after the hand-
  over, just before the click: that click took by luck. Revision 2 hands over the first frame
  whose PLAY or READY crop has a 90th-percentile grey level of at least
  `LOBBY_BUTTON_LIT_P90` (230), or that shows UNREADY (`lobby_button_lit`), with no fixed
  wait. Nothing is clicked on a frame showing a greyed button. A lobby that never lights is
  handed over after `LOBBY_WAIT_S`, as before. Each round keeps `*_lobby_first_seen.jpg` and
  the frames around the click. Revision 2 takes effect at the first session after round 30
  of the r1 session started 08:06. Check: "re-clicking (click missed)" back to about 2% of
  rounds.

  Revision 1 over the r1 session's first five rounds (button p90 grey level at the click,
  from the kept frames; measured):

  | Round | At the click | Result |
  |---|---|---|
  | 08:13 | lit (255) | took |
  | 08:19 | lit about 0.6 s after the hand-over, just before the click | took |
  | 08:25 | greyed (188) | missed; QUEUE_FALLBACK then took it for a search, ADR 102 walked it back |
  | 08:31 | greyed at the hand-over, lit at +0.6 s, around the click | took |
  | 08:41 | greyed (188) in every frame | missed |

  Every miss was a click on a greyed button. Revision 2 waits for exactly that.

  Revision 2 and D6 first fly in the `make r3` session started 2026-12-06 09:06 (acct3),
  log `wingman_<end>.log` after it rotates. The r1 session before it (08:06 to 09:05, 9 rounds,
  revision 1) is `logs/wingman_20261206_090518.log`: 2 first clicks missed, both on greyed
  buttons.

  Revision 3. The r3 session's first lobby (09:06:19) came from start-up classification, not
  from the click-through, so revision 2's check never ran. The lobby scan clicked READY 1.3 s
  later on a greyed button. The click was lost, QUEUE_FALLBACK took it for a match search at
  09:06:31, and ADR 102 walked it back at 09:07:10, 50 s lost. The check belongs where every
  click is sent: the lobby scan now clicks PLAY or READY only when `lobby_button_lit` says the
  button is lit. A greyed button is read again on the next cycle and is not counted as a lobby
  stall. That covers start-up, ADR 102's walk-back, the end screens and the 'n' key (D6) alike.
  Revision 2's hand-over check stays: it saves the round a cycle. Revision 3 takes effect at
  the first session after round 30 of the 09:06 r3 session.

  A miss with the button lit (09:51:25, squad READY, p90 255 in all five frames around the
  click). The round had ended in GAME_BATTLE_MANUAL, and the click's pointer line reads "host
  pointer detached for this click: operator's mouse had it at (1441,778)". QUEUE_FALLBACK took
  the lost click for a search and ADR 102 walked it back 39 s later. Over today's PLAY/READY
  clicks (measured, pointer note against a missed first click): operator's mouse over the
  window, 3 missed of 5; pointer over no window, 10 of 34 (most of them the greyed clicks
  above); other notes, 2 of 9. Five clicks are too few to call it, but a click sent while the
  operator's mouse is in the game window may be lost even with ADR 156's detach (inferred).
  Open: watch the pointer note on each miss.

  A fourth miss under the operator's mouse (10:03:57, squad READY "0/2 READY", p90 255 at the
  click and in the three frames after it). The mouse was at (1650,288). That point is in the
  open party panel, just above the leave-party X. Six seconds later the button read PLAY,
  which means the party had been left. The screen then changed twice more (diff 0.50 and
  0.57), and QUEUE_FALLBACK took those changes for a search. At 10:05 the operator pressed 'n'
  and then Enter (lobby manual). So this miss came while the operator was handling the party
  by hand (measured from the frames and the key log). A faster automatic re-click was
  considered and rejected: here it would have clicked READY against the operator. It would
  also clash with a click that works but answers slowly. At 10:04:53 a click with the pointer
  over no window still read READY 7 s later, and CANCEL showed at 9.6 s. The count is 4 of 6
  operator-mouse clicks missed, with at least one of the four during the operator's own lobby
  work. No change. Revisit if a miss comes with the operator's mouse in the window and no
  operator input around it.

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
