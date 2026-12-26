# ADR 261 — The Shutdown Runs in Guarded Steps, and a Forced Exit Tries the Key Release

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-24 | 1.10.0          |

Recommendation R3 of [Code Review 024](../code-review/024-2026-12.md) (CR-024-03), accepted by the
operator on 2026-12-24. It serves [SAF-007](../requirements/001-safety.md): no key wingman pressed may
stay down after it exits. The watchdogs of [ADR 121](121-a-hung-shutdown-must-leave-evidence.md) and
[ADR 124](124-the-watchdog-must-not-bound-a-deliberate-wait.md) keep their rules and move to the same module.

## Decision

- **D1. The shutdown is a list of named steps.** `wingman/shutdown.py` builds the list
  (`SessionShutdown`) and runs it (`run_steps`). A step that fails is logged by its name, and the
  rest still run. A Ctrl-C during a step does not skip the rest either, and it cancels a relaunch.
- **D2. The order puts the keys first:**
  1. The threads that press keys by themselves stop. Then the controller stops its writers and
     releases every key.
  2. The readers and the recordings stop. Each of these steps has a limit of its own.
  3. The OCR pool is joined, which has no limit of its own. This writes the run file.
  4. The mission statistics are written.
  5. The rest stops, and every key is released once more.

  Closing the game comes after all of it, once the session's records are on disk
  ([ADR 094](094-finish-round-then-exit-hotkey.md),
  [ADR 260](260-a-guard-a-stall-or-a-crash-closes-the-game-and-relaunches-within-a-limit.md)).
- **D3. Nothing presses after the release.** `Controller.release_every_key` first installs a veto on
  every press, then releases every key wingman can inject. A thread that outlives its stop cannot put
  a key back down.
- **D4. A forced exit tries the release first.** When a watchdog ends a stalled shutdown, it writes
  the thread stacks, then tries the release on a thread of its own for one second at most, and then
  exits with code 2 as before. What hung may hold a lock the release needs, so it is never waited out.
- **D5. `main()` names every part it hands over.** No part has a default, so a new one cannot be left
  running unnoticed.

## Why

The key release sat behind 26 other statements in one `finally` block, and only 3 of them caught
their own errors. Any other failure would have skipped the release, the run file, the statistics and
the game's close together. The forced exit never tried the release at all. No log on either machine
shows either case happening, so this closes a hole that has not yet cost anything.

## Consequences

- The keys go up as soon as the writers have stopped. The replay files, the summaries and the
  recordings used to come first.
- A part that fails to stop is now one ERROR line, `SHUTDOWN: '<step>' failed`, with its traceback.
- A forced exit can take one second longer.
- A SIGKILL and a crash of the interpreter itself still run none of this.

## Validation

1. `tests/test_session_shutdown.py`: every step made to fail in turn, a Ctrl-C in every step, the
   rules of D2, and a forced exit whose release works, hangs, fails or does not exist yet.
2. `tests/test_flight_writers.py`: the release covers every injectable key, refuses the next press,
   and survives an interrupted wait for the writers.
3. `tests/test_main_exits.py`: the real `main()`, with a step that fails, still releases the keys,
   writes the run file and closes the game.
4. Live, outstanding: the first session to end on this code logs `all injectable keys released
   (cleanup)` and `(shutdown)`, and no `SHUTDOWN:` error.
