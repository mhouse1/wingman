# ADR 213 — The End-of-Round Watcher Clicks What It Sees

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-08 | 1.10.0          |

> Superseded in part by [ADR 217](217-the-end-of-round-guard-waits-for-the-click-through-and-the-summary-click-needs-a-reading.md): D1's
> summary click needs two successful empty reads in a row, and the stall guard waits for the watcher.

[ADR 209](209-leave-the-end-screens-when-the-lobby-is-seen.md)'s watcher reads the frames after the
"Click to Continue" pages. It clicks the prompt (within the page budget) and CONTINUE, and waits up to
`LOBBY_WAIT_S` (12 s) for the lobby. Any other screen sits there for the full 12 s. Then the FSM is
forced to `GAME_LOBBY` and the lobby scan takes over. On 2026-12-08 that wait ran out at 20 of 133 end
screens (Evidence). This ADR has the watcher click those screens itself.

## Decision

- **D1. REVEAL ALL and TAP HERE TO CONTINUE are clicked when seen.**
  - Both join the watcher's reads (`AFTER_ROUND_CROPS`). The crops are the ones the lobby scan already
    uses.
  - REVEAL ALL is clicked when seen, and again if it still shows `REVEAL_SECOND_CLICK_S` (3 s) later.
  - Each REVEAL ALL click leaves one click owed to the reward summary it brings up. That click goes to
    the same spot 3 s after the REVEAL ALL click, as the lobby scan's blind second click does
    ([ADR 196](196-an-accepted-invite-gets-its-own-squad-clock-and-one-ready-click.md) D10). It is made
    only on a frame that shows none of the end-screen buttons (`END_SCREEN_BUTTONS`) and no lobby button.
  - At most `REVEAL_ALL_MAX_CLICKS` (3) clicks go to that spot.
  - TAP HERE TO CONTINUE is clicked when seen, again only 3 s after its last click, at most 3 times.
- **D2. A prompt still up after the page clicks is clicked again, with the host pointer detached.**
  - Once the page budget (`GAME_END_MAX_CLICKS`, 7) is spent, a frame that still shows the prompt gets
    a click `PROMPT_RECLICK_S` (1 s) after the last, at most `PROMPT_RECLICK_MAX` (7) more times.
  - Each of these clicks goes out with `click_crop(detach_pointer=True)`, which calls
    `_linux_click(detach=True)`. The host pointer devices are detached for the click even with the
    operator's mouse at rest over the nested window, the one case
    [ADR 156](156-detach-the-host-pointer-while-a-click-is-sent.md) leaves alone.
  - The frame of the first re-click is kept as `<stamp>_prompt_still_up` in `test_screenshots/end_screens/`.
- **D3. The wait for the lobby runs from the last of these clicks.** `LOBBY_WAIT_S` counts from the
  later of the end of the pages and the last D1 or D2 click, so a screen that comes up late is not
  handed to the lobby scan halfway through. CONTINUE's re-clicks keep ADR 209's timing.
- **D4. Out of scope.** The invite popup stays with the lobby scan, which owns the accept/decline
  policy. So does a lobby slow to light its PLAY button (ADR 209 D5).

## Consequences

- **REVEAL ALL rounds should reach PLAY about 12 s sooner,** and the FSM no longer says `GAME_LOBBY`
  over a reward screen.
- **The 17:02 case is a test of one lead, not a known cause.** Why the game took none of those seven
  clicks is not known. D2 changes the one thing that was different about them: the pointer was left
  attached. If a detached re-click also leaves the page where it was, the kept frame and the log will
  show it, and the cause lies elsewhere.
- **The summary click still cannot see what it hits.** No crop identifies the reward summary. The click
  now needs a frame with no lobby button, which the lobby scan's never did. A lobby whose buttons have
  not drawn yet could still take it, as the lobby's mode tile did on 2026-12-04 at 15:57.
- **Two more OCR crops per watcher read,** every 0.3 s and only in `GAME_END_B`.

## Evidence (measured, 2026-12-08)

The logs of the day's sessions, 01:46 to 17:08: 133 end screens with an `End-of-round:` outcome line.

| End screens | Rounds | Prompt to PLAY |
|---|---|---|
| Lobby seen by the watcher | 113 | mean 15.4 s (110 timed) |
| Wait ran out (`no lobby 12s after the pages`) | 20 | mean 29.7 s, max 36.3 s (19 timed) |

What the lobby scan clicked first after each of the 20 handovers: REVEAL_ALL 13, PLAY 3 (a lobby slow
to light), INVITED 2, TAP_HERE_TO_CONTINUE 1, and FINAL_CONTINUE 1 (the 17:02 round).

The 17:02 round, from `wingman.log` and the frames in `test_screenshots/round_performance/`:

- 17:02:26.7: the prompt is read and the state goes to `GAME_END_B`.
- 17:02:27.5 to 17:02:37.9: seven clicks at (939, 1094), each logged
  `pointer at each click: (939,1094)` with nothing detached. The server reported the pointer over a
  window and on target. The frames saved after the first click and before the sixth show the same
  podium page.
- 17:02:51.8: `no lobby 12s after the pages (0 CONTINUE clicks)`, and the state is forced to `GAME_LOBBY`
  with the prompt still on screen.
- 17:02:57.3: ADR 087's check reads the prompt again. A second click-through, every click logged
  `host pointer detached for this click: pointer over no window`, clicks through the pages. CONTINUE
  at 17:03:04.7, PLAY at 17:03:14.5: 47 s after the prompt.

Of the five end screens whose first click went out with nothing detached that day, four went through.
The pointer alone does not explain the 17:02 round.

## Validation

1. **REVEAL ALL.** A round that shows it logs `End-of-round: REVEAL ALL showing, clicking it`, then
   `REVEAL ALL's second click, on the reward summary`, then `lobby seen`, with no `no lobby` line. Its
   time from the prompt to PLAY is compared with the 29.7 s mean above.
2. **A prompt still up.** The WARNING `still up after the page clicks` is followed by clicks logged
   `host pointer detached for this click: asked for`. The kept frame and the pages after it show whether
   the detached click moved the page.
3. **The rate.** Over the next 100 end screens, the share whose wait runs out, against 20 of 133.
