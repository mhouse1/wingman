# Anomaly 031 — Team Alpha's First Launch Read No Names, and Its Member Never Stopped Waiting

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-23 | 1.10.0          |

## Summary

Team alpha ([ADR 256](../adr/256-each-teams-leader-invites-its-member-from-each-solo-lobby.md))
first flew on 2026-12-23 at 17:12. VEDA ran `make r` (acct1, the leader) and Impulse ran
`make r3` (acct3, the member). No party formed.

The launch found eight defects: one in the fleet link
([Design 023](../hldd/023-fleet-link-veda-and-impulse-hldd.md)) and seven in the team code.
The unit tests had passed. The first six sit where a fixture or a fake differs from the live
game or from the slower machine. The last two are the game's own state, which no fixture held:
a status that lags, and the member account's own invite setting.

| # | Where | Defect | Measured | Fix |
|---|-------|--------|----------|-----|
| 1 | fleet link | A peer's overlay used a key that only the pushed tree declares, so the tree was never applied | `teams: unknown key`; exit 2 at 17:12:33 | `session-start` and `apply` check only the fleet section |
| 2 | leader | The names' column was calibrated on a page drawn at a larger scale | 5 tries, 12 rows each, no name read | `TEAM_INVITE_NAMES` x 0.26 to 0.495 |
| 3 | member | Its wait restarted every time the quick-scan saw PLAY | 7 waits in 5 min; 3 ESC presses into Exit to Desktop | `NEW_LOBBY_GAP_S` 10 s to 120 s |
| 4 | member | The liveness guard took the wait for a stall | ERROR at 300 s (17:22:15) | a lobby kept on purpose counts as progress |
| 5 | leader | The read of the rows outran `run_ocr`'s 10 s | 3 timeouts, 0 rows (17:29:36 to 17:29:57) | `READ_ROWS_TIMEOUT_S` 30 s |
| 6 | member | The startup watchdog counted the member's wait | exit at 600 s in GAME_STARTING (18:07:40); the relaunch dropped into the match | the watchdog does not count a lobby kept on purpose |
| 7 | leader | The member's row said In Match with the member back in its lobby, so no invite went | 18:17:29, three minutes after the member's lobby began (18:14:32) | the leader invites whatever the status says |
| 8 | member | The member's account allowed party invites from no one (DON'T ALLOW INVITES) | INVITE clicked at 18:18:49 and 18:21:55: CANCEL INVITE never read, and the waiting member read no invite | each account turns its ALLOW PARTY INVITES FROM to ALL PLAYERS |

## Timeline (measured)

| Time | Host | What happened |
|------|------|---------------|
| 17:12:27 | Impulse | `make r3` started; `session-start` refused the overlay; `wingman.main` stopped with `ConfigError` |
| 17:15 | Impulse | Tree applied by hand: overlay without `teams`, `fleet.py apply`, then `teams` restored |
| 17:16:47 | Impulse | `make r3` started again; GAME_LOBBY at 17:17:14 |
| 17:17:02 | VEDA | `make r` started; leader seat logged at 17:17:07 |
| 17:17:16 to 17:17:48 | VEDA | First try: 12 rows, no name, `not listed`; then a round flown alone |
| 17:17:36 to 17:22:07 | Impulse | `waiting up to 480s` logged 7 times |
| 17:19:29 | Impulse | Escape loop pressed ESC; Exit to Desktop; stall recovery clicked CANCEL at 17:20:17 |
| 17:22:14 | Impulse | Stopped with `z` in GAME_LOBBY (no round, no matchmaking) |
| 17:22:15 | Impulse | `LIVENESS GUARD: no FSM state change and no OCR for 300s` |
| 17:29:23 to 17:29:58 | VEDA | Third try: `run_ocr(read_rows)` timed out three times; 0 rows |
| 17:57:30 | Impulse | `make r3` on the fixed tree; one wait from 17:58:22, no ESC, no guard line |
| 18:06:27 | Impulse | `no invite in 480s — flying this round alone`; matchmaking at 18:06:31 |
| 18:07:40 | Impulse | `STALL: GAME_BATTLE not reached within 600s of startup` in GAME_STARTING; wingman exits |
| 18:09:22 | Impulse | `make r3` again, the watchdog at 1200 s in its overlay; in a live round at 18:10:25 |
| 18:11:30 to 18:11:43 | VEDA | First try on the fixed tree reads the member's row: `in a match` |
| 18:14:32 | Impulse | Back in the lobby after that round; `waiting up to 480s` at 18:14:34 |
| 18:17:17 to 18:17:29 | VEDA | The member's row reads `In Match 1/5 Closed`; the try ends `in a match`, no invite (defect 7) |
| 18:18:38 to 18:20:29 | VEDA | The row reads `Online 1/5 Closed`; INVITE clicked at 18:18:49; CANCEL INVITE never read; `not joined in 90s` (defect 8) |
| 18:19:00 to 18:22:36 | VEDA | The operator's screenshots of INVITE PLAYERS: ALLOW PARTY INVITES FROM goes between ALL PLAYERS and DON'T ALLOW INVITES on its right arrow |
| 18:21:44 to 18:23:36 | VEDA | The same again: INVITE clicked at 18:21:55; not joined |
| 18:22:44 | Impulse | `no invite in 480s — flying this round alone`; no INVITED popup read in the whole wait |
| 18:23:44 | both | Stopped by the operator with `z`, both in GAME_STARTING |

## 1. The pushed tree could not be applied (fleet link)

The `teams` block went into Impulse's `config.local.yaml` before the tree that declares `teams`
was applied. At session start the tree on disk checked the overlay against its own schema, refused
it, and so never applied the pushed tree:

```
17:12:30 fleet: the fleet config does not load: … failed schema validation (1 problem):
  - teams: unknown key
17:12:32 wingman.config_schema.ConfigError: wingman/config.yaml + wingman/config.local.yaml
  failed schema validation (1 problem):
  - teams: unknown key
```

**Fix.** `scripts/fleet.py` `session-start` and `apply` (`APPLY_COMMANDS`) refuse the overlay
only for a problem in its `fleet` section. The pushed tree's own start check (`START_CHECK`, in
`wingman/fleet.py`) then loads the whole overlay with the pushed tree's schema. If that check fails,
the apply rolls back as before. A live start still refuses an unknown key.

## 2. The leader read no names

INVITE PLAYERS comes at two scales. The page the crop was calibrated on
(`test_screenshots/STALL_INVITE_PLAYERS.png`, 2026-10-11) puts the name on two lines at
x 778 to 910 px. The live page of 2026-12-23 puts `[ISAF] 🄼🄾🄱🄸🅄🅂3` on one line at x 545 to
770 px. The names' column (x 0.395 to 0.505, so 758 to 970 px) covered the trophies instead:

```
17:17:48 TEAM ALPHA: not listed — 🄼🄾🄱🄸🅄🅂3 is not on INVITE PLAYERS (12 rows read).
  Rows: '' online status 'Online 1/5 Closed' INVITE; '' online status 'In Match 1/5 Closed' INVITE; …
```

The member's row was the first row, Online 1/5, with its INVITE button. The trophies sit at
955 px at both scales.

**Fix.** The column is now x 0.26 to 0.495, covering the names at both scales and stopping short of
the trophies. Checked with the real `_row_name`: the old column finds 0 squares on the live page,
the new one finds all 6 on both pages. The new fixture is the live frame with every other
player's row blacked out.

## 3. The member's wait restarted every time it saw PLAY

A gap of more than `NEW_LOBBY_GAP_S` (10 s) since PLAY was last seen began a new wait. Impulse's
quick-scan sees PLAY far less often than that: its cycles took 18.9 to 30.5 s ("slow cycle"
lines), and PLAY was held at 17:17:36, 17:17:48, 17:18:02, 17:19:18, 17:19:32, 17:20:49 and
17:22:07. So:

- every sighting began a new 480 s wait, and the member would never have flown;
- between sightings `holds_lobby()` was false, so the 45 s escape loop pressed ESC 3 times, and
  stall recovery cancelled Exit to Desktop 3 times. The 76 to 78 s gaps are those three.

```
17:19:29,943 GAME_LOBBY escape loop: pressing ESC
17:20:17,653 🔧 Stall recovery: 'STALL_EXIT_TO_DESKTOP' detected (text='CANCEL', state=GAME_LOBBY)
```

**Fix.** `NEW_LOBBY_GAP_S` is 120 s. That is four times the quick-scan's slowest cycle, and well
below the gap between two lobbies with a round flown (about 300 to 350 s on VEDA the same
evening).

## 4. The liveness guard took the wait for a stall

ADR 093's guard counts as progress a state change or OCR recorded by the performance tracker.
The lobby quick-scan's reads are not recorded there. A member waiting in its lobby therefore
looks stalled: an ERROR at 300 s, and the session would end at the hard limit (900 s) at the next
safe point.

```
17:22:15,099 [ERROR] LIVENESS GUARD: no FSM state change and no OCR for 300s — wingman is not
  making progress (ADR 093)
```

The member had been in GAME_LOBBY since 17:17:14. The `z` that stopped it came half a second
before the guard, so this session ended through FINISH ROUND, not the guard.

**Fix.** `LivenessGuard(holds=errands.holds_lobby)`: a lobby kept on purpose counts as progress.
The errand bounds its own wait, and the stall clock starts again when the wait ends.

## 5. The rows' read outran `run_ocr`'s timeout

`read_rows` OCRs the whole list. Measured on VEDA after the launch, on a reader with two torch
threads as the pool's readers have
([ADR 253](../adr/253-each-ocr-reader-runs-on-two-threads-not-on-the-whole-machine.md)), with a
battle running in the session: 10.4 to 11.2 s on the fixture and 11.8 to 12.6 s on the full live
frame. That is over `run_ocr`'s 10 s default. The first two tries stayed under it in a quiet lobby.
The third, while a real-OCR test run shared the machine, did not:

```
17:29:36,382 [DEBUG] Analyzer: run_ocr(read_rows) failed … TimeoutError
17:29:46,804 [DEBUG] Analyzer: run_ocr(read_rows) failed … TimeoutError
17:29:57,218 [DEBUG] Analyzer: run_ocr(read_rows) failed … TimeoutError
17:29:58,719 TEAM ALPHA: not listed — 🄼🄾🄱🄸🅄🅂3 is not on INVITE PLAYERS (0 rows read).
```

The test load was mine. It made the timeout visible, but the margin was already gone without it.

**Fix.** The rows' read gets `READ_ROWS_TIMEOUT_S` (30 s). The errand runs on its own thread, so
a longer read delays only the try. The same family as
[Anomaly 030](030-impulse-lost-round-scores-once-each-ocr-reader-had-two-threads.md). Running the
read under `ocr_pool.whole_machine()`, as ADR 253 D5 does for the round's panel, would shorten
the try. That is not done here: it needs a measurement on a machine with nothing else running.

## 6. The startup watchdog counted the member's wait

`mission.startup_stall_exit_after_s` (600 s) ends a session that has not reached GAME_BATTLE that
long after startup. The member's first wait took 480 s of it, and matchmaking the rest:

```
17:57:38 Configuration loaded from wingman/config.yaml
18:06:27 TEAM ALPHA: no invite in 480s — flying this round alone (ADR 256)
18:06:31 Game state: GAME_WAITING → GAME_STARTING
18:07:40 [ERROR] STALL: GAME_BATTLE not reached within 600s of startup (last state
  GAME_STARTING) — exiting wingman.
```

Wingman left during matchmaking, which is the one moment it must not leave: the server formed
the match anyway, and the next launch (18:09:22) was in a live round at 18:10:25. Wingman flew
it, so no round went unflown this time.

**Stopgap.** Impulse's overlay sets the window to 1200 s until the fix is deployed.

**Fix.** `LobbyErrands.unheld_for(startup_time)`: the watchdog counts from startup or from the
last moment a lobby was kept on purpose, whichever is later, as the liveness guard does (4).

## 7. The member's status lagged

ADR 256 D4 skipped a member whose status read "In Match". At 18:11:43 that was true: the
member had dropped into a formed match (6). At 18:17:29 it was not. The member had been back in
its lobby since 18:14:32, holding PLAY, and the row still said so:

```
18:17:29 TEAM ALPHA: in a match — 🄼🄾🄱🄸🅄🅂3 is in a match (In Match 1/5 Closed).
  Rows: 6 boxed + '3' online status 'In Match 1/5 Closed' INVITE; …
```

The next try, 70 s later, read `Online 1/5 Closed`. The operator: "veda should invite mobius3".

**Fix.** The leader clicks INVITE on an online member's row whatever its status says. Offline
is still not invited. A member still flying costs the try only its join wait.

## 8. The member allowed party invites from no one

Each account has its own ALLOW PARTY INVITES FROM, top left of INVITE PLAYERS: ALL PLAYERS or
DON'T ALLOW INVITES, stepped by an arrow at each end of the bar. Both of the leader's invites went
out while the member waited in its lobby, and neither arrived:

```
18:18:49 📋 Clicking TEAM_INVITE_LIST at (1802, 140)
18:20:29 TEAM ALPHA: not joined — INVITE clicked; CANCEL INVITE never read; not joined in 90s.
  Rows: 6 boxed + '3' online status 'Online 1/5 Closed' INVITE; …
18:21:55 📋 Clicking TEAM_INVITE_LIST at (1802, 140)
18:23:36 TEAM ALPHA: not joined — INVITE clicked; CANCEL INVITE never read; not joined in 90s.
```

On Impulse, the quick-scan read no INVITED popup between 18:14:34 and 18:22:44. The operator:
"mobius3 shows dont allow invites, on the top left area, we need to click the arrow to toggle
into ALLOW PARTY INVITES from ALL PLAYERS". Then: "if any account shows dont allow invites it
click the arrow until it shows allow invites from 'ALL PLAYERS'".

The operator's screenshots of 18:19:00 to 18:22:36 (VEDA's own page) give the bar's look:

| Screen | Bar, 1920 by 1200 | Choice read | Right arrow |
|--------|-------------------|-------------|-------------|
| 18:19:00 | 257 by 33 px at 46,165 | ALL PLAYERS | black |
| 18:19:24, 18:22:36 | the same | DON'T ALLOW INVITES | grey (113,115,115), under the pointer |
| 18:22:33, 18:22:34 | the same | ALL PLAYERS | grey |
| 2026-10-11 (`STALL_INVITE_PLAYERS.png`) | 367 by 47 px at 65,209 | ALL PLAYERS | black |

The bar is black (0,0,0) with 1 px rules (53,38,38) between its cells, on a blue panel. Counted
in black alone, a bar whose right arrow is under the pointer ends 31 px short, and its right
arrow would be looked for on the words.

**Fix.** [ADR 256](../adr/256-each-teams-leader-invites-its-member-from-each-solo-lobby.md) D8.
Each account turns its own setting to ALL PLAYERS: the leader on every try, before it reads the
rows, and the member on a visit of its own from its first solo lobby of each session. The bar is
found by its shape, the hover grey counted in. EasyOCR read the choice correctly on all four
screens (11 to 18 s a read on a machine at load 48, nice 19).

## Sessions

| Start | Host, target, seat | Code | Rounds | How it ended |
|-------|--------------------|------|--------|--------------|
| 17:12:27 | Impulse, `make r3`, member | dd2b524 (defect 1) | 0 | `ConfigError`, exit 2, at 17:12:33 |
| 17:16:47 | Impulse, `make r3`, member | tree 5b03061ddad4, applied by hand | 0 | `z` in GAME_LOBBY, 17:22:14 |
| 17:17:02 | VEDA, `make r`, leader | working tree before the fixes | 8, all alone | ADR 202 boundary |
| 17:57:30 | Impulse, `make r3`, member | tree c67b17eb7339 (fixes 1 to 5), applied by session-start | 0 | startup watchdog, in GAME_STARTING (defect 6) |
| 18:09:22 | Impulse, `make r3`, member | tree c67b17eb7339, watchdog at 1200 s | 1, the formed match it dropped into | the operator's `z` in GAME_STARTING, 18:23:45 |
| 18:11:12 | VEDA, `make r`, leader | fixes 1 to 5 (tree 154bb4fb38f8: c67b17eb7339 and these notes) | 1, alone | the operator's `z` in GAME_STARTING, 18:23:44 |
| 19:07:50 | VEDA, `make r3`, member (the operator's test) | fixes 1 to 8, working tree | 0 | the operator's `z` in GAME_LOBBY, 19:08:27 |
| 19:09:04 | VEDA, `make r2`, no seat (bravo not in the roster) | the same | 0 | the operator's `z` in GAME_WAITING, 19:09:32 |
| 19:09:49 | VEDA, `make r`, leader (the operator's test) | the same | 0 | the operator's `z` in GAME_WAITING, 19:10:38 |
| 19:19:32 | Impulse, `make r3`, member | tree 781d6464e39a (fixes 1 to 8, gated: 6,354 passed), applied by session-start; stopgap removed | 4, all in the party; no PLAY click | `z` at 19:49:42, in the lobby at 19:54:40: ended early to switch to ADR 256 D9 |
| 19:19:32 | VEDA, `make r`, leader | the same tree; bravo added to both rosters | 5: the first alone (its one PLAY click), then 4 in the party | `z` at 19:49:41, in the lobby at 19:54:18: ended early to switch to D9 |
| 19:58:39 | Impulse, `make r3`, member | tree 3182be18ec65: ADR 256 D9, no seat flies alone (gated: 6,358 passed) | 1, in the party; READY once, PLAY never | `z` at 20:01:49, in the lobby at 20:05:23: ended to switch to team bravo |
| 19:58:39 | VEDA, `make r GAME_LAUNCH_DEPS=`, leader | the same tree, attached to acct1's game, whose setting read DON'T ALLOW INVITES | 1, in the party; READY once, PLAY never | `z` at 20:01:48, in the lobby at 20:04:56: ended to switch to team bravo |
| 20:10:21 | Impulse, `make r2`, team bravo's member | tree 3182be18ec65 (D9) | running; 7 rounds in the party by 20:55 | |
| 20:10:21 | VEDA, `make r1 GAME_LAUNCH_DEPS=`, team bravo's leader | the same tree, attached to the main account's game, its setting turned by hand from ALL PLAYERS to DON'T ALLOW INVITES | 7, all in the party: READY 7 times, PLAY never; no LIVENESS GUARD, no ESC | `z` at 20:50:31, in the lobby at 20:55:47, so its relaunch could bring up its own game |
| 20:56:04 | VEDA, `make r1`, team bravo's leader | the same tree | | |

## Validation

Recorded from the sessions on the fixed tree (the last two rows above):

- **V1.** Each leader try reads 🄼🄾🄱🄸🅄🅂3's row: 6 squares, tail 3. While the member runs,
  no try ends `not listed`.
- **V2.** The member logs `waiting up to 480s` once per lobby. While it waits, nothing logs
  `GAME_LOBBY escape loop: pressing ESC`.
- **V3.** No LIVENESS GUARD line during a member's wait.
- **V4.** No `run_ocr(read_rows) failed` in a try.
- **V5.** The next deploy that adds a config key the peer's overlay already uses is applied at the
  peer's session start. Only that deploy can show it.
- **V6.** The member's first visit of a session logs `invites allowed`. One that found DON'T
  ALLOW INVITES logs `invites from DON'T ALLOW INVITES > ALL PLAYERS`. The leader's next INVITE
  reads CANCEL INVITE, and the member reads the INVITED popup.
- **V7.** A leader whose own setting reads anything but ALL PLAYERS turns it in its try. A member
  read as In Match is sent the INVITE.

### Results

- **V2 and V3, met for the member's first wait** (Impulse, from 17:57:59; leader still on
  the old code, so no invite came). One `waiting up to 480s` (17:58:22) over 24 reads of PLAY.
  No ESC, no Exit to Desktop, and no LIVENESS GUARD line past the 300 s mark. At 18:06:27 it
  logged `no invite in 480s — flying this round alone`, and matchmaking began at 18:06:31.
- **V1, met on the first try on the fixed tree** (VEDA 18:11:43): `6 boxed + '3' online status
  'In Match 1/5 Closed'`, so the try ended `in a match`, and the leader flew the round alone.
- **Fix 2 on a second live frame** (VEDA 18:04:12, the old code's last try, with the member
  online). The old column finds 0 squares in every row. The new column finds 6 in the member's
  row and 6 in 🄼🄾🄱🄸🅄🅂1's row.
- **The operator's two tests of fixes 7 and 8 on VEDA** (19:07:50 and 19:09:49, both stopped
  within a minute by the operator, who was at :3 throughout):
  - Leader, acct1 (measured): INVITE TO PARTY clicked at 19:10:00. Its own setting was read
    as ALL PLAYERS, so no arrow was clicked (the first half of V7). The rows were then read
    on a HANGAR frame, so 0 rows were read and the try ended `not listed` at 19:10:31.
    Wingman logged no click between those two reads, so the HANGAR was not its doing. That
    it was the operator's hand is inferred.
  - Member, acct3 (measured): INVITE TO PARTY clicked at 19:08:01, 2.5 s after GAME_LOBBY;
    `INVITE PLAYERS did not open` at 19:08:24. The frame it kept shows the lobby, with
    INVITE TO PARTY still in the party panel, so the page did not open. Why is not known:
    either the click was lost or something closed the page. The visit is tried again 60 s
    later (`retry_after_s`), so one lost click costs a minute.
- **V6, first half, met** (Impulse 19:20:00 to 19:20:28, acct3). The member's first visit
  found DON'T ALLOW INVITES and turned it with one click of the right arrow:
  `invites allowed — invites from DON'T ALLOW INVITES > ALL PLAYERS in 1 arrow click`. From
  INVITE TO PARTY to back in the lobby took 6.8 s; the 19 s before the click went on the
  session-start OCR. The party-size read timed out at 19:20:11 (`run_ocr(party_size) failed`,
  TimeoutError) while Impulse's readers were still being built, until 19:20:19 (measured).
  The visit went on regardless.
- **The two seats started their lobbies at the same moment.** The leader clicked the member's
  INVITE at 19:20:00, 21 s before the member's arrow click, so that invite went to an
  account that still allowed no invites. At 19:21:42 the try ended `not joined — invites from
  ALL PLAYERS; INVITE clicked; CANCEL INVITE never read; not joined in 90s`. The member's row
  read `Online 1/5 Closed`, and the leader went to matchmaking alone at 19:21:43. Whether
  CANCEL INVITE ever shows for an invite that is delivered is still open. The leader's next
  try is the first INVITE to a member that allows invites.
- **V2 (ADR 256), met: the first party** (measured):

  | Time | Seat | What happened |
  |------|------|---------------|
  | 19:25:42 | VEDA | The leader's second try opens INVITE PLAYERS |
  | 19:25:54 | VEDA | INVITE clicked; CANCEL INVITE read (`invite sent`) |
  | 19:26:09 | Impulse | INVITED read; ACCEPT clicked |
  | 19:26:11 | VEDA | `joined after 15s` |
  | 19:26:13 | VEDA | READY clicked |
  | 19:26:22 | Impulse | READY clicked |
  | 19:29:11 | VEDA | GAME_BATTLE |
  | 19:29:14 | Impulse | GAME_BATTLE |
  | 19:32:50 | VEDA | GAME_END_B |
  | 19:32:52 | Impulse | GAME_END_B |

  Both seats entered the round within 3 s of each other and left it within 3 s, so they
  flew the same match (inferred from the matching times; no scoreboard was read). Once in
  the party, both lobbies showed READY, not PLAY. ADR 256 D9 builds on that: a seat that
  sees PLAY is alone. The leader's first round (19:21:43) was flown alone after its 90 s
  join wait. The operator's answer was "do not click play if in team mode until team member
  joins", now D9.
- **V7 (ADR 256), met: a leader set to DON'T ALLOW INVITES** (measured, VEDA 19:58:48 to
  20:00:16). Brought up alone by `make g` at 19:56, acct1's INVITE PLAYERS read DON'T ALLOW
  INVITES, though its previous game's try read ALL PLAYERS at 19:25. Before that, its lobby
  still showed PARTY (2/5) with the member, whose game had closed at 19:55, and READY; LEAVE
  on the panel's red X made it PLAY again. Then:
  - Wingman attached at 19:58:41. The leader's first try clicked the right arrow at 19:58:52.
  - The member's INVITE was clicked at 19:59:02.
  - The try logged `joined — invites from DON'T ALLOW INVITES > ALL PLAYERS in 1 arrow click;
    invite sent; joined after 72s`.
  - READY at 20:00:17; no PLAY click.
- **The member's visit lost a race with the invite** (measured, Impulse 19:59:07 to 20:00:10).
  The visit opened at 19:59:07, 5 s after the leader's INVITE, and clicked INVITE TO PARTY at
  19:59:27 under the INVITED popup. It ended `failed — INVITE PLAYERS did not open; NOT back in
  the lobby` at 20:00:04; the frame it kept is the popup. The quick-scan read the popup at
  20:00:10, ACCEPT made the party, and READY followed at 20:00:23. The member's own setting
  let the invite through without the visit: it read ALL PLAYERS from 19:20 and kept that
  across the game's relaunch (inferred). acct1's read DON'T ALLOW after its relaunch, so
  whether the setting survives a relaunch is open.
- **A first click on INVITE TO PARTY can be lost** (measured, VEDA 19:57, by hand, wingman not
  running). Just after LEAVE closed, the first click left the lobby as it was and the second
  opened INVITE PLAYERS. The operator's 19:08 member test lost its first click the same way.
  A try or visit whose page does not open is repeated 60 s later.
- **V7 on team bravo's leader, and the first bravo party** (measured, 20:06 to 20:11:41).
  Brought up alone by `make g1`, the main account was in no party, and its setting read ALL
  PLAYERS. Two clicks of the right arrow, by hand, turned it to PLAYERS I KNOW, a third choice
  not seen before, and then DON'T ALLOW INVITES. Then:
  - Wingman attached at 20:10:23. The first try clicked the right arrow once (20:10:33),
    clicked 🄼🄾🄱🄸🅄🅂2's INVITE (20:10:43) and logged `joined — invites from DON'T ALLOW
    INVITES > ALL PLAYERS in 1 arrow click; invite sent; joined after 44s` at 20:11:29. So
    the list wraps: ALL PLAYERS, PLAYERS I KNOW, DON'T ALLOW INVITES, then round again.
  - The member's visit opened at 20:10:53, read no PLAY under the leader's INVITED popup,
    and stopped without a click (`the solo lobby is not on screen`).
  - The quick-scan accepted the invite at 20:11:22. READY followed on both seats, at 20:11:30
    and 20:11:34, and both reached GAME_STARTING at 20:11:41. No PLAY click on either seat.
  - **V3 (ADR 256), met:** GAME_BATTLE at 20:12:23 on VEDA and 20:12:26 on Impulse; GAME_END_B
    at 20:16:13 and 20:16:16. That is the same match (inferred from the times). The leader
    clicked READY for the next round at 20:16:23.
  - **A READY ahead of the member bounces once** (measured). The leader's READY came at
    20:16:23, while Impulse was still on its end screens: it reached its lobby at 20:16:55.
    The leader went GAME_STARTING at 20:16:35, back to GAME_LOBBY at 20:16:44, and
    GAME_WAITING again at 20:16:47 with no click of its own. The member's READY at 20:16:55
    put both in GAME_STARTING by 20:16:59. It cost nothing, but VEDA should not read a
    STARTING to LOBBY bounce as a failed match while the member is slower.
- **V4 (ADR 256), met: the party outlived the leader's relaunch** (measured, 20:55:47 to
  20:57:22). Main's game closed at 20:55:47. The member, back in its lobby at 20:56:05, saw
  READY, still in the party, and clicked it at 20:56:06. The relaunched leader, in its lobby
  at 20:56:19, saw READY too, clicked it at 20:56:21, and was in battle at 20:57:22. No try
  was needed: a party survives its leader's game closing and reopening within a minute.
- **V8 (ADR 256), met on bravo's first session:** 7 rounds on each seat, every one from
  READY; no PLAY click, no LIVENESS GUARD, no ESC loop.
- **The party also outlived the member's session cycle** (measured, 21:01:53 to 21:05:30).
  Impulse's ADR 202 cycle ended its 8th round at 21:01:53. It closed the game at 21:02:32 and
  relaunched at 21:04:32. Meanwhile the leader readied and cycled between GAME_WAITING,
  GAME_STARTING and GAME_LOBBY. It logged `READY crop reads UNREADY … already ready, squad
  not ready yet` and `READY still visible after 6 reads … the match never started`, with no
  LIVENESS GUARD and no STALL. The relaunched member's first lobby showed READY, still in the
  party; it clicked READY at 21:05:26. Both reached GAME_STARTING by 21:05:30.
- **V5 (ADR 256), met on team bravo** (measured, 20:10 to 21:25). Each seat flew 12 rounds over
  two sessions:
  - VEDA: 7 rounds, then 5 after its relaunch.
  - Impulse: 8 rounds, then 4 after its ADR 202 cycle.

  Neither seat logged a PLAY click, a LIVENESS GUARD, a `STALL:` line or Exit to Desktop. Each
  log's one `LOBBY_STALL` match is the event registry's subscription at start.

