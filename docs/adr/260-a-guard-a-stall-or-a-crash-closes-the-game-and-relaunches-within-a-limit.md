# ADR 260 — A Guard, a Stall or a Crash Closes the Game and Relaunches, Within a Limit

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-24 | 1.10.0          |

Operator, 2026-12-24: "a guard may close and relaunch". This is recommendation R1 of
[Code Review 024](../code-review/024-2026-12.md) (CR-024-01 and CR-024-06). It supersedes
[ADR 090](090-memory-guard-bounded-session.md) d3, "the guard stops; it does not restart", and adds
four exits to the loop of [ADR 202](202-restart-the-game-every-30-rounds.md).

## Decision

- **D1. Every way out of the main loop names a reason.** `wingman/session_end.py` holds the table. A
  reason says what is closed and whether `make r` starts another session. `decide` applies it to the
  facts of the moment, and `carry_out` does what was decided. No other code closes the game at the
  end of a session.

  | Reason | Closes | Relaunches |
  |---|---|---|
  | `liveness_guard`, `memory_guard`, `startup_stall`, `crash` | game and nested display | **yes, within D2 and D3** |
  | `session_cycle` (ADR 202), `update_reload` ([ADR 093](093-lobby-blackout-livelock.md)) | game and nested display | yes |
  | `finish_round` (`z`), `update_required` | game and nested display | no |
  | `game_gone` ([ADR 105](105-close-the-nested-display-when-the-game-exits.md)) | the empty nested display | no |
  | `exit_requested` (SIGTERM, SIGHUP), `interrupted` (Ctrl-C) | nothing | no |
  | `standby` (Backspace, [ADR 099](099-nested-display-lane-for-unattended-operation.md)) | nothing, until the second press | no |
  | `replay_finished`, `capture_finished`, `eject_stuck` | nothing | no |

- **D2. At most three relaunches in two hours.** After that a failure stops the session as it always
  did, with the game left open. The settings are `session_cycle.recovery.max_relaunches` and
  `window_s`, and 0 relaunches turns recovery off. Each relaunch ends the process that made it, so
  the count is kept in `~/.config/wingman/recovery_relaunches.json`, one per machine for every
  account. A relaunch that cannot be counted is refused.
- **D3. Never over the operator.** A failure also leaves the game open and does not relaunch:
  - while the operator holds the lobby or the round (SAF-001.4, SAF-001.5);
  - once they have asked to stop;
  - within `operator_quiet_s` (15 minutes) of a key or a click of theirs on the game's window;
  - when the session cycle is off, `finish_round_then_exit.close_game` is false, or the game is on
    the operator's own display.
- **D4. The operator's input is told from wingman's by what wingman never does.** The nested
  display records both. A key counts as the operator's when wingman never presses it and Alt is not
  held (wingman's window toggle is Alt and Enter). A click counts when it comes more than 15 s after
  wingman's last one. The key listener now records mouse clicks as well as keys. Only the time of
  the last one is kept, in memory.
- **D5. The ending is on record.** The log gets one `SESSION END:` line, and the run file an `end`
  block: the reason, its detail, what was closed, and whether it relaunches and why.

## Why

These four exits happen when nobody is watching, and each one ended `make r`'s loop. Code Review 024
found 11 of them on the two machines. The peer's six from before the loop existed left it idle for
3 minutes to 14 hours. VEDA's four came after it, and the longest cost 46 minutes. ADR 090 d3 gave the
machinery a self-restart would need as its reason. The relaunch now happens in a new process, from a
loop that already runs several times a day.

D3 has two cases behind it, both on 2026-12-09 with the operator using the game's menus by hand. A
liveness guard ended one session at 03:08:56, six minutes after they had typed there, and a startup
stall ended another at 18:23:36, eight minutes after their last key. Counting presses cannot find such
a person. X repeats a held key, so on `:3` the listener heard more presses than wingman sent in 5,907
of the 9,450 minutes measured.

## Consequences

- An unattended run comes back about three minutes after a failure: the close, the cycle's 120 s
  wait and the launch. A team's seat comes back the same way, which ends its partner's wait
  ([ADR 262](262-a-teams-seat-that-waits-alone-for-15-minutes-raises-an-alarm.md)).
- **The screen that stopped the session is closed with the game.** The unknown-state archive keeps
  the screens of a `GAME_UNKNOWN`. A failure in any other state leaves only its log and run file.
- The memory guard's hard limit can close the game during a battle. It used to leave the aircraft
  flying with nobody at the controls.
- An operator who flies only with keys wingman also uses is not noticed by D4. A takeover sets the
  hold in D3, which covers it.
- **Three exits still end the loop with nobody there.** One is a shutdown that hangs, which the
  watchdog ends with code 2. One is `game_gone`: it looks the same as the operator quitting the
  game, and it ended 11 of 365 sessions. The last is a relaunch that fails before the main loop
  starts, in the game's launch or in wingman's own start.
- The run file's `end` is what was decided. A stop that arrives later, during the shutdown or the
  wait, still cancels the relaunch, and only the log says so.

## Validation

1. `tests/test_session_end.py`: the table, every refusal in D3, the limit across sessions, a damaged
   or unwritable count, standby, and the wait before a relaunch.
2. `tests/test_main_exits.py`: the real `main()` run once for each way out, checking the exit code,
   what was closed and the run file.
3. `tests/test_operator_input.py`: D4, including keys and clicks through the listener on a real X
   server.
4. Live, outstanding: with `mission.startup_stall_exit_after_s: 30` in `config.local.yaml`, `make r`
   closes the game and relaunches three times, and the fourth stall leaves it open. Each run file
   names `startup_stall`.
5. Live, outstanding: a key pressed in the game's window within 15 minutes of such a stall leaves the
   game open.
