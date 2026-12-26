# ADR 262 — A Team's Seat That Waits Alone for 15 Minutes Raises an Alarm

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-24 | 1.10.0          |

Recommendation R2 of [Code Review 024](../code-review/024-2026-12.md) (CR-024-02), accepted by the
operator on 2026-12-24. It adds to
[ADR 256](256-each-teams-leader-invites-its-member-from-each-solo-lobby.md) D9, which stands: no seat
of a team flies alone.

## Decision

- **D1. The seat reports, and goes on waiting.** After `teams.alone_alarm_s` (900 s) alone it logs one
  ERROR, plays the operator's cue (`sound.manual_cue`), and adds an entry to the run file's `alarms`,
  which keeps counting how long the wait became. PLAY stays held. 0 turns the alarm off.
- **D2. One wait runs from the first lobby in which the seat holds PLAY to the next match.** Lobbies
  covered by another screen and the leader's own tries are part of it. The count also ends once the
  seat has held nothing for five minutes: it is then in a party, or it has let PLAY go after five
  failed tries.
- **D3. The liveness guard still takes a held lobby for progress.** Relaunching the seat that waits
  would not bring its partner back.
  [ADR 260](260-a-guard-a-stall-or-a-crash-closes-the-game-and-relaunches-within-a-limit.md) relaunches
  the seat that failed.

## Why

D9 removed the 480 s limit on the wait, and with it the only thing that ended it. A held lobby counts
as progress for the liveness guard and is left out of the startup stall. So when one seat stops for
good, the other stands still with every guard quiet, and nothing says that both machines have stopped
flying. On 2026-12-23 team bravo's member waited from 21:37:26 until it was stopped by hand five
minutes later.

## Consequences

- Each seat reports on its own machine. Nobody is told who is not at one of them or reading its log.
- A session started by a plain `make rN` has no seat (ADR 256 D13), and so no alarm.
- With ADR 260 a partner that failed is normally back in about three minutes, long before the alarm.

## Validation

1. `tests/test_team_wait.py`: the real seat with a partner that never comes, for the leader and the
   member, and the wait's edges in D2.
2. `tests/test_main_exits.py`: the main loop feeds the alarm, and the run file keeps it.
3. Live, outstanding: start `make alpha` with `teams.alone_alarm_s: 120` in VEDA's
   `config.local.yaml`, then stop the member. The leader logs the ERROR once, plays the cue, and keeps
   holding PLAY.
