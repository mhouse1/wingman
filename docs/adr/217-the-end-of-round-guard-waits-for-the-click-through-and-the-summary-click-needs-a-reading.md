# ADR 217 — The End-of-Round Guard Waits for the Click-Through, and the Summary Click Needs a Reading

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-09 | 1.10.0          |

Supersedes the condition on the reward-summary click in
[ADR 213](213-the-end-of-round-watcher-clicks-what-it-sees.md) D1. It also changes the 30 s
`GAME_END_B` stall guard, which no ADR set, and the lobby scan's second REVEAL ALL click
([ADR 196](196-an-accepted-invite-gets-its-own-squad-clock-and-one-ready-click.md) D10). The
changes come from [code review 020](../code-review/020-2026-12.md), items CR-020-02 and CR-020-03.

## Decision

- **D1. The stall guard waits for a running click-through.** 30 s after `GAME_END_B` was entered
  (`GAME_END_B_STALL_S`), the guard forces `GAME_LOBBY` only if no end-of-round click-through is
  running (`_OneAtATime.alive`). If one is running, the guard waits until 120 s
  (`GAME_END_B_HARD_LIMIT_S`), which still frees a click-through that hangs. The first wait past
  30 s logs one INFO line (`the stall guard waits for it`). A forced `GAME_LOBBY` with the
  click-through still running says so in its WARNING.
- **D2. A failed read is not a reading.** `read_after_round` returns None when it cannot read the
  frame: no OCR pool, no frame, or a read that raised or timed out. An empty set means the frame
  was read and showed none of the crops. The watcher clicks nothing on a failed read.
- **D3. The reward summary's click needs two successful empty reads in a row**
  (`SUMMARY_EMPTY_READS`). Both reads must show no end-screen button and no lobby button. A failed
  read, or anything on screen, starts the count again. ADR 213 D1 asked for one frame that showed
  nothing, so a failed OCR batch qualified. The frame the click is made on is kept as
  `<stamp>_reward_summary` in `test_screenshots/end_screens/`.
- **D4. The lobby scan's second REVEAL ALL click looks first.** 3 s after its first click, the
  lobby scan reads a fresh frame. If the frame shows PLAY, READY or UNREADY, the click is skipped.
  If the frame or its read fails, the click goes out as before, because a reward summary left up
  strands the session (ADR 196 D10).
- **D5. Not adopted: an unlit PLAY button as summary evidence.** The review suggested it. On
  `test_screenshots/REVEAL_ALL.png` the PLAY crop covers part of the white REVEAL ALL button, so
  a grey-level test cannot tell the two screens apart.

## Consequences

- **One clicker at a time again.** Before this change, a click-through that outlasted the guard
  had the lobby scan clicking beside it. That is the fault `_OneAtATime` was added to stop
  ([ADR 209](209-leave-the-end-screens-when-the-lobby-is-seen.md)). ADR 213 made the overrun
  likelier, because the watcher's wait restarts after each new click.
- **A hung click-through holds `GAME_END_B` for up to 120 s instead of 30 s.** A finish-round `z`
  pressed in `GAME_END_B` waits that long too.
- **The summary click can come one poll (0.3 s) later.** The 3 s wait after REVEAL ALL is usually
  the longer one. A summary that keeps reading as some other crop gets no click. The watcher then
  runs out its `LOBBY_WAIT_S`, and the lobby scan takes over, as it did before ADR 213.
- **The kept summary frames are the material for a summary crop.** No crop identifies the
  summary yet (ADR 213, Consequences). One would replace D3's indirect evidence.

## Evidence (measured)

From review 020, CR-020-02 and CR-020-03, unless dated otherwise.

- **The guard fired with the click-through running in 2 of the 197 rounds before ADR 213.** At
  2026-12-08 07:11 it fired 5.7 s before the watcher saw the lobby. At 17:52 it fired 0.6 s before
  the watcher gave up. Both times the watcher's `continue_clicked` was refused in `GAME_LOBBY`. At
  17:03 ADR 087's rescue started a watcher in `GAME_LOBBY`, and the lobby scan clicked
  FINAL_CONTINUE while it ran.
- **The click-through's running time.** In the 104 rounds from 2026-12-08 16:27 to 2026-12-09
  03:47 it ran at most 31 s from `GAME_END_B` (17:52, ended by the guard). Every other round ended
  within 25 s.
- **The first REVEAL ALL round the watcher clicked** (2026-12-09 03:47): REVEAL ALL was clicked
  at :00.9 and again at :04.7. The summary click came at :07.9, and the
  lobby showed at :10.7, 14.5 s after the pages and 21.9 s after `GAME_END_B`.
- **The summary click on nothing read.** In the review's probe, REVEAL ALL was read once and every
  later read came back empty. The second click went out at 3.3 s. A failed OCR batch returned the
  same empty set.
- **The blind second click.** On 2026-12-04 at 15:57 the lobby scan's second click landed on the
  lobby's mode tile above PLAY and opened SELECT GAME MODE.

## Code

- `wingman/main.py`: `_OneAtATime.alive`, `GAME_END_B_STALL_S`, `GAME_END_B_HARD_LIMIT_S`,
  `_game_end_b_overdue` and the guard; `SUMMARY_EMPTY_READS` and the run of empty reads in
  `_watch_for_the_lobby`; `_lobby_on_screen` before the lobby scan's second click.
- `wingman/analyzer.py`: `read_after_round` returns None for a failed read; the port in
  `wingman/perception.py` says so.
- Tests: `tests/test_main_game_end.py` (failed reads, the run of empty reads, the kept frame, the
  runner, the guard), `tests/test_lobby_popup_coverage.py` (the lobby check),
  `tests/test_click_to_poll.py` (None against an empty set).

## Validation

1. **No overlap.** Over the next 100 end screens there is no `GAME_END_B timeout` WARNING while a
   click-through runs, unless 120 s have passed. No `ignored invalid trigger 'continue_clicked'
   from state GAME_LOBBY` line appears either. Count the `the stall guard waits for it` lines.
2. **The summary click lands on the summary.** Every `REVEAL ALL's second click, on the reward
   summary after N empty reads` has a `_reward_summary` frame. A sample of them shows the summary.
   No SELECT GAME MODE stall follows a REVEAL ALL round.
3. **The lobby check.** Each `REVEAL_ALL second click suppressed — the lobby is up` line is
   followed by PLAY or READY, with no stall.
