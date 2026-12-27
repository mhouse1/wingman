# ADR 272 — A Machine With Nobody Logged In Flies on a Headless Desktop

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-26 | 1.10.0          |

The nested display ([ADR 099](099-nested-display-lane-for-unattended-operation.md)) is a window of a desktop,
and a desktop with no monitor does not draw it. The game then runs at about one frame a second. The fleet's
third machine flew five rounds that way on 2026-12-26.
[Research 021](../research/021-a-virtual-desktop-for-machines-with-nobody-logged-in.md) has the evidence. The
operator wants the machine to fly with nobody at it.

## Decision

- **D1. A machine can fly on a desktop of wingman's own.** With `nested.headless_desktop` on, the nested
  display opens on a headless GNOME Shell that has a virtual monitor of 2560x1440. The setting is off by
  default and goes in that machine's `config.local.yaml`. VEDA does not use it.
- **D2. The session starts it, and systemd owns it.** `scripts/nested-display.py` starts the user unit
  `wingman-desktop` when it does not answer, waits until it does, and goes on. Nothing is installed: the unit
  comes with the code that VEDA pushes. systemd starts it again after a crash. It keeps running after the
  session, for the next one.
- **D3. It is kept apart from any logged-in desktop,** with a runtime folder and a message bus of its own.
- **D4. Wingman refuses a desktop with no monitor.** The start fails and says why, and so does a team's check,
  before any seat starts. When the desktop does not say how many monitors it has, the start goes on.
- **D5. `scripts/nested-display.py` reads `config.local.yaml` as well,** as a live run already did. Without
  this it would not see D1's setting.
- **D6. A session does without the login's X files.** python-xlib opens no display when there is no
  `~/.Xauthority`, so the start makes an empty one when the machine has none. The hotkey listener leaves out
  `:0` when no server has it.
- **D7. The nested display has no title bar there.** Drawing one loads GTK, which asks the login's settings
  portal for the theme. With nobody logged in the portal never answers, and Xwayland hangs at its start and again
  whenever its last client leaves.
- **D8. Two settings on such a machine need `sudo`, once**
  ([Job Aid 015](../job-aids/015-provision-a-wingman-machine.md), Part D): user services that run without a
  login, and membership of the `render` group for the GPU.

## Consequences

- Nobody has to log in at the machine or leave its screen on.
- The game cannot be seen on that machine's own screen. A screenshot of `:3` over ssh shows it.
- The unit stays up between sessions. `systemctl --user stop wingman-desktop` ends it, and any game on it.
- `gnome-shell` must know `--headless` and `--virtual-monitor`. Version 50.1 does.
- The machine's heat is a separate problem, and this does not change it.

## Validation

1. **Tests.** `tests/test_headless_desktop.py`, `tests/test_nested_display.py`, `tests/test_team_cli.py`,
   `tests/test_input_linux.py`.
2. **Frame rate, prototype (met for one round).** On the same machine, GPU and driver, 2026-12-26:

   ```
   04:58:39,069 [INFO] GAME STATS: last match avg_fps=2.0 bad_frames=1.0000 ping_ms=30
   05:48:48,981 [INFO] GAME STATS: last match avg_fps=34.2 bad_frames=0.0313 ping_ms=20
   ```

3. **This code (met for one round, 2026-12-26).** The session started at 05:56:10 with no desktop named in its
   environment, which is as near to an empty machine as a test comes without a restart:

   ```
   06:03:52,348 [INFO] GAME STATS: last match avg_fps=39.9 bad_frames=0.0463 ping_ms=19
   06:04:02,400 [INFO] Clicking FINAL_CONTINUE at (1680, 1116)
   06:04:10,354 [INFO] Game state: GAME_END_B → GAME_LOBBY
   ```

   The lobby came 8.0 s after the click, against 83.9 to 86.5 s before. The round scored 680, against 0, 5, 0, 5
   and 0. Before the setting was on, the same machine's check refused its desktop for want of a monitor.
4. **Live, open.** A session with a relaunch
   ([ADR 202](202-restart-the-game-every-30-rounds.md)) keeps its frame rate.
5. **After a restart, with nobody logged in (met for one round, 2026-12-26).** The machine restarted at 08:55 and
   showed its login screen. It had no X server, no desktop and no rights to the GPUs but the `render` group's.
   - The first start failed. The nested display took 54 s to answer, and the game window did not appear within its
     limit. The cause was the title bar, and D7 is the fix. Item 3 could not show it, because the services of a
     logged-in desktop still ran then.
   - Three connections in a row to a nested display on that machine, each closed before the next. With the title bar,
     they had not all been answered after more than a minute. Without it, they took 1.6, 0.1 and 0.1 s.
   - With D7, `session-ctl.py start r3` on VEDA had it in the lobby 27 s after the unit started. The round
     averaged 38.3 frames a second, scored 655 and was back in the lobby 6.5 s after the last CONTINUE click:

     ```
     09:09:24,168 [INFO] GAME STATS: last match avg_fps=38.3 bad_frames=0.0231 ping_ms=30
     09:09:31,257 [INFO] Clicking FINAL_CONTINUE at (1680, 1116)
     09:09:37,733 [INFO] Game state: GAME_END_B → GAME_LOBBY
     ```

6. **Team delta (met, 2026-12-26 06:14 to 06:53).** Six rounds, all paired by `make team-report TEAM=delta`. From
   round 2 on, the third machine entered each battle within 1.3 s of the leader, against 127 to 162 s in the
   session before:

   | Six rounds | Third machine | Impulse |
   |---|---|---|
   | Game's own frame rate, by match | 34.1 to 49.2, mean 41.4 | 23.8 to 49.8, mean 33.8 |
   | Last CONTINUE click to the lobby | 7.7 to 11.2 s | 6.1 to 13.3 s |
   | Score a round, both on the same jet | 381 | 373 |
   | Tick, median | 2.01 s | 1.89 s |

   One session shows that the seat keeps up. It does not rank the two machines.
