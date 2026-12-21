# ADR 245 — The "Moving to" emote when the chase takes a target

| Status   | Date       | Wingman Version |
|----------|------------|-----------------|
| Draft    | 2026-12-20 | 1.10.0          |

## Decision

Operator, 2026-12-20: "when engaging a target wingman should press the '1' key to emote
'moving to'; this lets others know where it's going".

- **D1. The key: the top-row `1`.** `MOVING_TO_EMOTE_KEY = '1'` in
  `wingman/keybindings.py`, the game's EMOTE1 ("Moving to"). It is listed in
  `INJECTABLE_KEYS` (SAF-007), so it is released if the process dies, and the hotkey
  listener on the injection display ignores it as wingman's own key.
  - Every account prefix (main and acct1 to acct4) saves `Communication/emote1` as
    `<Keyboard>/numpad1`. So for one session (15:49 to 16:23) wingman pressed numpad 1,
    through a `KP_1` alias in `input_linux`. It logged 24 emotes and the operator saw
    none in the game.
  - With the top-row `1` (15:31 to 15:35) the operator saw the emote at the start of the
    round. The saved bindings are not the game's whole story, so the key follows what
    the game shows.
- **D2. When: the pursuit's goal names an objective (revised 17:25).** The emote hangs
  on the pursuit's own goal: `pursuit_goal.goal`, logged as `PURSUITGOAL: roll=`. Right
  after the loop decides it, `_emote_tick` passes it to `MovingToEmote.tick`
  (`wingman/moving_to_emote.py`), with the resupply and priority markers.
  - `target`, `resupply` and `priority` are objectives to mark. A change from one to
    another is a new objective.
  - `follow`, `climb_out` and `search` mark nothing.
  - The operator, 2026-12-20: "in the state machine that is determining which target
    we can just put the emote there". At 17:18 the chase flew to resupply with no
    emote, because the first versions counted only an enemy, and through a side call
    (`_note_pursuit_objective`) rather than the goal itself.
- **D3. One emote per new target.** A target the chase steers at is new after either
  of these:
  - the tracker forgot its last target since the chase last steered at one. Its
    `mode` went to `ACQUIRING`, so the lock now is a fresh pick. The hook reads
    `TargetTracker.mode` each cycle; during a pursuit only the pursuit loop updates
    the tracker.
  - `gap_s` (10 s) with no target steering. This covers the pursuit's first target
    when the tracker was still locked from the battle tick.

  A lock that flickers inside the tracker's grace is the same target.

  The first version had the gap rule only. The operator saw an emote at the start of
  each round and none for the next target. Over the 19 pursuits from 15:49 to 16:23 the
  tracker forgot its target and locked afresh 45 times (2.4 a pursuit), a median 7 s
  after forgetting. Under the gap rule most of those were the same engagement.
- **D4. At most one per `cooldown_s` (10 s, was 30 s),** so the team chat does not fill
  up. A new target makes the emote pending, and a pending emote waits out the
  cooldown. (Until D11 a new target inside the cooldown got none.)
- **D5. Safety.** The press goes through `Actuator.press` and `Actuator.release` with
  owner `moving_to_emote`, so the takeover veto (ADR 224, SAF-001) refuses it in
  `GAME_BATTLE_MANUAL`. A failed press is logged once by `log_suppressed` and the
  steering cycle goes on. Takeover and cleanup release `1` with the other
  `INJECTABLE_KEYS`.
- **D6. The log line:** `EMOTE: 'Moving to' — the chase took a new target (ADR 245, #N)`
  from the `wingman.moving_to_emote` logger, where N counts emotes since the
  controller was constructed.
- **D7. Config:** `pursuit_mode.moving_to_emote` with `enabled` (true), `gap_s` and
  `cooldown_s`, with defaults declared in `wingman/config_schema.py`.
- **D8. The size ratchet (ADR 229).** The decision, the press-and-log hook and the
  config reading live in `moving_to_emote.py`. The tap and the tracker-mode read are
  module-level helpers in `controller.py` (`_tap_emote`, `_emote_tick`). `Controller` gains two lines: the construction in
  `__init__` and the call in `_note_pursuit_objective`. The size ratchet does not allow
  any growth, so `tests/size_ratchet.json` raises `Controller.__init__` by 1 line
  (1238 to 1239) and `Controller` by 2 lines (11646 to 11648), by hand. Those two lines
  are the least that wiring the feature into the controller can add. Moving the hook
  onto the goal (D2, revised) moved one of them into the loop. So
  `pursue_and_engage` and its `_run` each rise by 1 (1322 to 1323, 1213 to 1214), and
  `Controller` does not grow again.

- **D9. Held, not tapped: `hold_s` (0.15 s).** The first versions tapped the key with
  the backend's 50 ms press-and-release. On 2026-12-20 the operator saw some emotes and
  not others. Under Wine, a press and a release can reach the game inside one frame,
  and then the game never sees the key down. That is a likely cause, not a proven one.
  The hold runs on a thread of its own (`hold_then_picture`, started by `_tap_emote`),
  so the steering cycle does not wait. `tests/test_flight_writers.py` exempts the thread
  with that reason.
- **D10. A picture after each press (17:00 to 17:20 only; replaced by D12).** The
  thread saved the screen 1 s after each press. Those 11 pictures settled two things:
  - every held press showed the bubble (11 of 11);
  - the game pins the bubble to an enemy. In 5 of the first 9, 1 s after the press, it
    sat 160 to 175 px straight above wingman's target. The other 4 came with wingman's
    target at the bottom edge, over 490 px below the crosshair, at the press, and their
    bubble was 58 to 385 px from it. One of those bubbles was pinned at the bottom edge,
    behind the health number.
- **D11. Press once the target is near the crosshair: `aim_err` (0.2).** A new target
  makes the emote pending, and `1` goes down once the target's marker is within 0.2 of
  the crosshair on both axes. That is the larger of `TargetTracker.last_observation()`'s
  `error_norm` and `error_norm_y`, about 190 px across or 120 px up and down. The aim is
  for the game to pin the bubble on the enemy wingman is chasing. It is inferred from
  D10, not measured, that the game picks the enemy nearest the crosshair. A pending
  emote carries over to the next target if this one is lost first.
- **D12. Look for the bubble, and press again without one: `check_after_s` (1.0 s),
  `retries` (1).** Operator, 2026-12-20: "we can even have fall back where if no moving
  to alert was detected issue it again".
  - 1 s after the press, the thread grabs the screen and looks for the bubble
    (`wingman/emote_bubble.py`). The bubble is a 150 x 45 yellow-outlined box with a
    dark fill.
  - It found the bubble in 11 of 11 D10 pictures. It found none in 335 full-frame PNG
    captures without an emote, nor in 1,000 black-box frames. A JPEG copy loses the
    yellow, so the check reads the raw frame.
  - With a bubble it logs `EMOTE: bubble at (x, y)`. With none it saves
    `tests/test-output/emote_none_<time>.png`, logs `pressing again`, and presses once
    more, then logs `giving up` if there is still none.
  - Amended 18:10, from the 17:39 session's one miss (17:50:26): the bubble was on
    screen in both saved pictures. It was pinned over the resupply ring, and its
    pointer joined the ring's yellow, making one component 81 px high, over the 65 px
    cap. A component of the right width that is too tall is now cut at its bottom
    edge: the last row within the cap spanning half its width, provided its first row
    is such an edge and its middle rows are narrow (a hollow box). Without the hollow
    rule the cut also took the top of two solid terrain-warning arrows. Over 4,561
    full-size PNGs the detector now differs from before only on the two 17:50
    pictures. Both versions fire on 116 frames: 110 are real bubbles in the
    operator's demonstration shots (the operator emotes on their targets by hand),
    6 are lobby buttons, a minimap crop and a test grid, none a battle picture.
  - The 18:00 session confirmed it: 3 of its 6 first-press misses were bubbles over the
    resupply ring (18:04:11, 18:16:28, 18:35:26). At
    18:04:11 the ring hid part of the bottom edge, which spanned 62 of 150 px, so an
    edge row counts from 35% of the width, not 50%; the hollow rule is what keeps
    solid shapes out. Over 4,607 full-size PNGs the detector now fires on exactly the
    6 real bubbles in those `emote_none` pictures beyond what it found before.
  - 2 (18:02:40, 18:22:29) were presses just before wingman was shot down:
    the picture is the death screen, and the second press went to a dead aircraft.
    Harmless, left as is. The sixth (18:23:45) was a press the game did not show; the
    second press showed the bubble, as D12 intends.
  - At 19:37:20 the ring's top marker joined the bubble from above: the box began 12
    rows down a 177 px wide component. A component too tall is now searched for the
    box anywhere in it: the first pair of edge rows 30-65 px apart with a hollow
    middle, as wide as the yellow in its rows. Over 4,656 full-size PNGs it fires on
    the 7 real bubbles in the `emote_none` pictures beyond what the first detector
    found, and on nothing else new. 19:40:08 was a third press just before a death.
  - Known limit, left as is: at 19:51:03 the bubble stood against sun glare, which
    washed its outline to saturation 121-182 (median 157) against the 150 floor; only
    its letters passed, so the first picture shows none. The detector finds it in the
    second picture, so the cost is one extra press. Loosening the floor for 1 case in
    about 110 presses would let in more other yellow.
  - Known limit, left as is: at 20:44:00 the "LOCK WARNING" banner's dark box covered
    the bubble's top edge, so the outline had only its bottom edge. The retry's
    picture, after the banner went, found it: one extra press.
  - Open, inferred: another player's bubble on screen 1 s after wingman's press would
    pass the check. No such case is known.
  - Open lead: the game may limit how often an emote shows. Of the 4 presses it did not
    show in the 18:00 session, 2 came within 12 s of the previous `1` (2 of 27 such
    presses) and 2 later (2 of 126); one-sided Fisher p about 0.12. If it holds, the
    10 s cooldown should count from the last key press, retries included.

- **D13. A new goal holds `dwell_s` (1.0 s) first; one objective is marked again every
  `refresh_s` (20 s).**
  - From 17:19:14 the goal flipped between resupply and target 8 times in 9 s. Only a
    goal held for 1 s gets its emote.
  - At 17:19:08 the operator's `v` showed the chase 25 s into one target, and the only
    bubble had been at 17:18:43. Pressing again every 20 s keeps the team told. The
    20 s is assumed, not measured: how long a bubble stays on screen has not been
    measured.
- **D14. A change of goal is new against the objective last marked, not the one last
  chased.** At 18:22:03 the resupply was marked; the goal then went target (0.7 s),
  resupply, target (1 s), resupply, and the resupply was marked again at 18:22:14.
  Neither target spell was held for `dwell_s`, so neither was marked, yet each return
  counted as a new goal. 3 of 60 emotes in the 17:39 and 18:00 sessions were such
  repeats, 10-12 s apart. Now a return to the kind last marked is not new, and a
  pending emote from the short spell lapses; `refresh_s` marks it again.
- **D15. The range reader seeing another aircraft is a new target.** Operator, 23:30:46:
  "it switched to new target but didnt emote". The chased target went at 23:30:40 (an
  assist popped at 23:30:43). The tracker keeps the nameplate nearest its last one
  (`_probe_by_cluster`), so it moved to another aircraft 205 px away without dropping
  the lock. No rule fired: the goal stayed `target`, the tracker never went to
  ACQUIRING and there was no 10 s gap. The next emote was the 20 s refresh at
  23:30:54, logged as "still on the target". The range read on the nameplate went
  5.7 km (23:30:39.7), 10.1 km (40.4, held back as a jump), 9.8 km (41.2). No jet
  closes 4 km in 1.5 s. On-screen movement cannot tell a switch from a turn: of 1,418
  consecutive picks in that session, 118 moved more than 160 px.

  `target_range.RangeIdentity` follows the range read off each picture. A switch is
  two readings from different pictures, at most 1.5 s apart, that agree with each
  other and both disagree with the range followed (0.3 km plus 1 km/s, the reader's
  own jump bounds). Readings of 20 km or more are junk digits and are skipped, and a
  gap of over 5 s starts a new range. `TargetRangeReader.identity.switches` counts the
  switches, and each one is logged: `GUNRANGE: range 5.7 -> 9.8 km at (x,y): another
  aircraft (ADR 245 D15, switch N)`. A rise in the count reaches `MovingToEmote.note`
  as `switches` and makes the next target a new one, as a fresh lock does. That emote
  logs "the chase switched to another target".

  Replayed on the logs (measured): 19 switches in the 23:10 session to 23:32,
  including 23:30:41; 208 in the 30 rounds of the 20:20 session, about 7 a round. Most
  come with the nameplate jumping across the screen. A few have it barely moving
  (23:31:16, 9.2 -> 11.3 km), which is either two jets close together on screen or two
  agreeing misreads. A false switch costs at most one extra emote, since the 10 s
  cooldown still holds. A switch between two aircraft at about the same range is not
  seen. Nor is a switch across a lost lock, where the readings are over 5 s apart or
  far enough apart in time to fit the 1 km/s bound (23:30:51, 5.2 -> 8.3 km over
  3.5 s). Without a range reader (the gun's range gate off), `switches` is None and
  the rules are as before.

- **D16. `cooldown_s` 5 s, from 10.** Operator, 2026-12-21 (r4 from 00:42, the first
  session with D15): "when it switches target it isnt emoting". D15 worked: 87 of the
  128 switches by 03:03 got an emote within 15 s (measured). The cooldown held the
  rest back. A switch usually came within 10 s of the previous emote, often the
  previous lock's own (02:51:54 emote, 02:51:56 switch). It then waited a median
  4 s, three quarters of switches 8.5 s or less, and in 43 of the 131 the chase ended first.
  The game shows no sign of the rate limit D12 left open: the first press got no bubble
  7% of the time at gaps under 11 s (76 presses), 8% at 11-13 s (24) and 10% at 20-60 s
  (312), over the 20:20, 23:10 and 00:42 sessions. Replaying `MovingToEmote` and
  `RangeIdentity` over the 00:42 log reproduces its emotes (216 against 218 logged).
  At 5 s the replay gives a median delay of 1.7 s (three quarters within 3.5 s) and 28
  switches with no emote, for 250 emotes instead of 216, 16% more. 4 s and 3 s gain
  little beyond that (30 and 27 with none). Restarting the range on each fresh lock
  removed no switch in the replay, so it was not built.

This is not a trial. It sends a message to other players and steers nothing, so it
ships on for every round.

## Consequences

- Each tap costs the pursuit cycle the backend's 50 ms press-to-release wait, at most
  once in 10 s.
- Emotes come later: a new target waits until the chase has it near the crosshair. A
  target that never gets there gets no emote.
- More emotes. The 15:49 to 16:23 session would have had up to 64 (19 pursuit starts
  and 45 fresh locks), less any the cooldown drops, against the 24 it logged.
- Only the pursuit loop (`pursue_and_engage`, flown inside `GAME_BATTLE_EJECT`) emotes.
  Boresight engagement and the j20 mission's own attack do not emote.
- Open: what the game does with "Moving to". If it marks the point the crosshair
  points at, rather than only sending a chat line, a tap when the target first takes
  the steering may mark a point beside the target. In that case, the next step is to
  wait until the target is near the crosshair before tapping.

## Validation

1. In a live session, `grep "EMOTE: 'Moving to'" wingman.log` shows a line soon after a
   pursuit's first steering at a target. It also shows one after each `TargetTracker:
   grace timeout` that a lock follows, and no two lines less than 10 s apart.
2. The operator sees the "Moving to" emote in the game at those times, on new targets
   within a pursuit as well as at its start.
3. No `Actuator: refused moving_to_emote` line appears outside a takeover.
4. D11: over 20 or more emotes, the share of `EMOTE: bubble at (x, y)` lines with the
   bubble within 60 px across of the tracked marker, and 100 to 250 px above it, beats
   D10's 5 of 9.
5. D12: `pressing again` is rare, and when it happens the second press shows the
   bubble. Each `emote_none_*.png` shows why the first did not.
6. D15: each `another aircraft (ADR 245 D15` line during a chase is followed, within the
   10 s cooldown plus the dwell, by "the chase switched to another target", unless
   the chase left the target first.

## Live record

| Session | Code | Emotes | Result |
|---|---|---|---|
| r4 15:31 | tap top-row `1`, 10 s gap, 30 s cooldown | 3 | The operator saw them at round start only |
| r4 15:49 | tap numpad 1 | 24 | None shown in the game: the numpad key does nothing |
| r4 16:40 | tap `1`, fresh-lock rule, 10 s cooldown | ~8 | Shown sometimes (operator) |
| r4 17:00 | held 0.15 s, picture after each press | 11 by 17:14 | Bubble in 11 of 11 pictures; 5 of 9 on wingman's target |
| r4 17:39 (3 rounds, ended early by `z` at 17:59, unneeded: it already ran this code) | D11-D13: pursuit goal, aim gate 0.2, dwell 1 s, refresh 20 s, check and retry | 27 (18 new target, 1 refresh, 7 resupply, 1 priority) | Bubble after 26 of 27 first presses; the 27th was a detector miss (D12 amendment). Target emotes on wingman's target 14 of 19 (Validation 4 scorer), 3 more directly above it but only 20-66 px up. Of 29 goal episodes of 3 s or more, 21 got an emote; 6 of the 8 others were inside the 10 s cooldown, 1 had the target 0.25-0.39 off the crosshair vertically (aim gate, inferred), 1 unexplained |
| r4 18:00 (24 rounds, ended early by `z` at 20:15 to switch to D12's box search and D14; operator takeovers 18:49, 18:54, 19:09) | as 17:39 | 154 (101 new target, 19 resupply, 12 priority, 22 refresh) | Bubble after 147. 13 first presses with none: 5 bubbles over the resupply ring that the D12 box search finds, 1 in sun glare, 3 presses just before a death, 4 presses the game did not show (3 shown by the retry). No refused press |
| r4 20:20 (8 rounds by 21:13) | D12 box search, D14 marked-objective rule | 90 (57 new target, 6 resupply, 17 priority, 10 refresh) | Bubble after 87 of 90 first presses (97%, against 147 of 154, 95%, at 18:00); the 3 without: a death (20:29), the banner covering the top edge (20:44), a press the game did not show while wingman was being hit (21:01), the last two shown by the retry. No resupply marked twice within 20 s (3 of 60 before D14). No refused press, no error |
| r4 00:42 (the first session with D15) | D15 range switch | 218 by 03:03 | 128 switches; 87 emoted within 15 s, a median 4 s late (cooldown). Led to D16 |
