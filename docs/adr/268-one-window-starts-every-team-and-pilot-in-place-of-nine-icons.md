# ADR 268 — One Window Starts Every Team and Pilot, in Place of Nine Icons

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-25 | 1.10.0          |

Operator, 2026-12-25: "replace the wingman related desktop icons with wingman launcher".

This is Phase 1 of [Design 024](../hldd/024-wingman-launcher-hldd.md). It supersedes D1 and D4 of
[ADR 244](244-gnome-launchers-start-wingman-without-a-terminal.md), one launcher for each make target and
all of them in the dash. ADR 244's D2, D3 and D5 still hold.

## Decision

- **D1. One icon, `org.wingman.Launcher`.** `make install-launchers` puts it in the applications menu, on the
  Desktop and in the dash, and removes the nine entries, shortcuts, icons and pins it replaces. A right click
  lists the four teams. `make launcher` opens the same window.
- **D2. The window decides nothing.** `scripts/launcher.py` draws, `wingman/launcher_model.py` says what to
  show, and `scripts/session-ctl.py` does the work. The window never holds a peer's address: the script reads
  the hosts and runs ssh.
- **D3. A peer is asked with this machine's own probe.** `wingman/machine_state.py` is sent over the ssh
  connection to the peer's python3, so a peer with an older tree answers too. It finds a session by its
  processes, and its account and team by the environment the Makefile gave it.
- **D4. Every start has a systemd unit of its own**, `wingman-<target>-<time>`, with `KillMode=process`. The
  members' units that `team.py` starts have the same. The time in the name is needed: a game or an airspace
  build that outlives its unit keeps the unit loaded, and systemd then refuses a second start under that name.
- **D5. A refusal is shown where it was clicked.** The window asks every machine of every team before a click,
  and shows all the reasons. A start that fails leaves its reason in the team's row, or under the pilots.
- **D6. An account flies on one machine.** R3 is refused here while R3 flies on a peer. The game would sign the
  other one out.

## Consequences

- A new team in `teams.roster` gets a row by itself. It can start once the Makefile has a target for it, and it
  is in the icon's right-click menu once the desktop entry lists it.
- This phase neither finishes a session nor shows its rounds.
  [ADR 271](271-the-launcher-finishes-sessions-follows-logs-and-shows-each-setting-as-it-stands.md) adds both.
- `make <target>` in a terminal works as before, and the window shows a session started that way.
- Each machine keeps its old icons until `make install-launchers` runs there. They still work.

## Validation

1. **Tests (met).** `tests/test_launcher_model.py` (each state's rows and buttons, both silent refusals of
   2026-12-25), `tests/test_machine_state.py`, `tests/test_session_ctl.py` (no address in any output),
   `tests/test_desktop_launchers.py` (the nine give way to the one) and `tests/test_team_cli.py` (the units).
2. **The unit's name (met).** On 2026-12-25 a unit with `KillMode=process` whose child outlived it stayed
   `loaded inactive`, and a second `systemd-run` under its name failed: `was already loaded or has a fragment
   file`.
3. **The budget (measured on a private display on VEDA, 2026-12-25, watching two peers, nothing flying).**

   | | Limit | Measured |
   |---|---|---|
   | Start of the program to the window | 1 s | 0.15 s |
   | Memory, proportional set size | 80 MB | 78 MB: 63 for the window, 15 for the watch. The two ssh clients are not in it |
   | Processor, nothing changing | 1% of a core | 0.2% for the window, 0.4% for the watch |

   Open: the same beside a flying session.
4. **The icon (met on VEDA).** The nine are gone from the menu, the Desktop and the dash. The entry opened the
   window from the desktop session, and a second launch of it brought no second window.
5. **Live, open.** Start each target from the window, a pilot on a peer included. `session-ctl.py start r3`, the
   command the window's button runs, started a session on VEDA on 2026-12-25 that reached a round. The user
   journal has more such units since, for R1 and R4 on VEDA. A team and a pilot on a peer are still to be
   tried, and none for R or R2.
6. **Impulse, open.** `make install-launchers` there removes its five icons.
