# ADR 273 — A Peer Takes the Pushed Code Before It Opens the Game

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-26 | 1.10.0          |

VEDA pushes its working tree to each peer, and the peer switches to it at its next session start
([Design 023](../hldd/023-fleet-link-veda-and-impulse-hldd.md)). Until now that step ran after the game had
opened. On 2026-12-26 a fault in the launch code kept the game from opening on a peer with nobody logged in
([ADR 272](272-a-machine-with-nobody-logged-in-flies-on-a-headless-desktop.md)). The fix was pushed, and the next
start failed the same way, because it never got as far as the step that would have taken the fix.

## Decision

- **D1. The fleet's session-start step runs before the game launch,** at the first start and at every
  [ADR 202](202-restart-the-game-every-30-rounds.md) relaunch. On a peer it takes the pushed code. On VEDA it
  starts the push, detached as before.
- **D2. The first launch goes through a sub-make,** as each relaunch did. The game launch steps then come from the
  `Makefile` that arrived with the push.
- **D3. A failed launch still ends the start.** Wingman does not run, and the start's last error line says why.

## Consequences

- One push repairs a machine whose game does not open. Nobody has to log in to it.
- A push with a fault in the launch code now stops the very next start, where it would have stopped the one after.
  The check that a peer makes before it keeps a tree covers `wingman.main` and the config, not the launch code.
- When the code has changed, the game opens later by the time that check takes, because the two no longer overlap.
- The `r` recipe itself, and the prefix check that `r1` to `r4` run ahead of it, still come from the old tree for one
  start.
- Each peer gets this change through one last start in the old order.

## Validation

1. **Tests.** `tests/test_session_cycle.py` runs the recipe with stand-ins for every command: the order at the first
   start and at a relaunch, and a launch that fails. The recipe before this ADR fails both.
2. **A start on VEDA (met, 2026-12-26).** Session-start's push began at 09:08:45, the nested display came up at
   09:08:46, and the lobby at 09:09:04.
3. **A start on a peer with a changed tree waiting (met, 2026-12-26).** The unit started at 09:10:24. The pushed tree
   was in place at 09:10:28, check included, the nested display opened at 09:10:30, and the lobby came at 09:10:57.
4. **Live, open.** An ADR 202 relaunch, on VEDA and on a peer.
