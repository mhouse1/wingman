# ADR 271 — The Launcher Finishes Sessions, Follows Logs and Shows Each Setting as It Stands

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-26 | 1.10.0          |

This is Phases 2 to 4 of [Design 024](../hldd/024-wingman-launcher-hldd.md), with the look the operator asked
for on 2026-12-26. It extends
[ADR 268](268-one-window-starts-every-team-and-pilot-in-place-of-nine-icons.md) and ends two of its
consequences: the window can now finish a session, and it shows the rounds.

## Decision

- **D1. A session takes a finish from a socket.** `wingman/session_control.py` listens in the login's own
  runtime folder and answers four requests: `status`, `finish`, `carry-on` and `stop-now`. It checks the
  caller's user id, presses no key and opens no network port (SAF-016,
  [safety requirements](../requirements/001-safety.md)).
- **D2. `finish` and `carry-on` are two requests.** `z` toggles, so a repeated click over a slow link would undo
  itself. A finish asked for while no session listens is left as a note, and the next start reads it.
- **D3. A finish reaches a pilot, one seat or a whole team**, on every machine at once: the window's Finish round,
  or `make finish` with `TEAM=` or `HOST=`. Stop now asks first, because it abandons the aircraft.
- **D4. The log, the terminal, the checks and the reports open from the window**, for the chosen machine. What
  needs this desktop is off for a peer.
- **D5. A setting shows its present value on its button**: the rounds, and On or Off for the invites and the HUD
  picture. The value is read from that machine's own files. It is what the machine's next session will use.
- **D6. R4 flies on every machine** (operator, 2026-12-28), as the other pilots do. It was VEDA only, then
  also Impulse from later on 2026-12-26, for team epsilon. The window, `session-ctl.py` and a team's roster
  still refuse a pilot that `ONLY_ON` (`wingman/machine_state.py`) keeps elsewhere. It names none now.
- **D7. A colour says what a button is**, in the palette of the operator's anacondaapp. No pilot shares a colour
  with a tool or an action, and a word or an icon always says the same as the colour.
- **D8. A button keeps its place.** What changes stands on the left, and the buttons on the right.
- **D9. Each machine shows how far its code is from the code here**: the same, or so many commits or files
  behind or ahead. The version number does not do. On 2026-12-26 all three machines had 1.10.0, each with
  different code.
  - Commits alone do not do either. A peer flies a snapshot of VEDA's working tree
    ([Design 023](../hldd/023-fleet-link-veda-and-impulse-hldd.md)), with what is not committed. After a commit it
    would count as behind with the same code, and after a squash merge as ahead by a whole branch.
  - So the files say whether the code is the same. VEDA still holds the snapshot it sent, and that says which side
    has changed since. A commit counts only when it changed code that the other machine lacks.
  - When the snapshot is gone, the window says "other code" and claims no direction.
- **D10. A session that flies older code than its machine's disk holds says so** in its row. Only what a session
  loads counts, so a change to the launcher does not.

## Consequences

- One click can finish a team, where each machine needed a key press.
- A session started before the socket existed offers no finish. Its row says to press `z` in that game.
- A setting's button can differ from what a session already in the air uses.
- A machine that is ahead has work that a start from the window replaces. `git` there keeps it as
  `refs/fleet/previous` until the next start that brings other code.
- A pilot kept to named machines again would need a check in the Makefile too, as `make rN` does not read
  `ONLY_ON`.
- The window runs the code it was opened with. After a change to the launcher, close it and open it again.

## Validation

1. **Tests (met).** `tests/test_launcher_model.py`, `tests/test_launcher_theme.py`, `tests/test_session_ctl.py`,
   `tests/test_code_version.py`, which compares two real checkouts through the fleet link's own steps, and
   `tests/test_launcher_window.py`, which presses the buttons in the real window on a private display.
2. **The cost (measured on a private display on VEDA, 2026-12-26, before D5 was added).** 55 MB and no processor
   time with nothing changing. A session that changed five times a second took 1% of a core.
3. **A finish from the window (met for one pilot).** R4 on VEDA, 2026-12-25 21:02:25: `SESSION CONTROL: finish
   requested from the launcher (Design 024)`. It closed the game with the account still queued, which
   [ADR 270](270-a-stop-in-matchmaking-leaves-the-queue-before-it-closes-the-game.md) changed.
4. **R4's rule (met).** `session-ctl.py start r4 --host impulse` printed `not started: R4 flies on veda only`,
   before Impulse was allowed. The tests hold the rule as it is now, in the Makefile and in Python.
5. **The settings and the code (met).** `session-ctl.py settings` read all three machines on 2026-12-26, each with
   its own values. At 04:44, with Team Delta in the air, `make sessions` printed `952df88 + 31 files` for VEDA and
   `5 files behind` for both peers: the five files changed on VEDA since it sent its code at 04:22. A commit
   behind, and a machine that is ahead, have been seen in tests only.
6. **Live, open.** A finish during a round, one on a peer and one for a whole team. Carry on. Stop now. A finish
   during a game start, and one in the wait between two sessions.
7. **Live, open.** A session's tick time with the window open against closed, and with a peer's log followed.
