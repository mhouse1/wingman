# Research 021 — A Virtual Desktop for Machines With Nobody Logged In

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-26 | 1.10.0          |

Operator, 2026-12-26, after the third fleet machine held up team delta: "i need this to be automated so we
should find a solution without needing me to manually be at the laptop".

## Summary

- **Problem.** The third machine drew the game at about one frame a second. It loaded slowly, joined rounds
  over two minutes late and scored 0 to 5.
- **Likely cause.** The game's display is a window on the GNOME desktop. That desktop was a remote login
  session with no client connected, so it had no monitor and drew nothing.
- **Candidate solution.** Run a second, headless GNOME Shell with a virtual monitor as a systemd user
  service, and open the game's display on it. In a prototype the same machine, with the same graphics driver,
  went from 1.0 to at least 30.7 new pictures a second, and one full round averaged 34.2 frames a second.
- **Built the same day** as
  [ADR 272](../adr/272-a-machine-with-nobody-logged-in-flies-on-a-headless-desktop.md). Its Validation section
  has the live checks from here on. Its first round, from the finished code, averaged 39.9 frames a second,
  scored 680 and was back in the lobby in 8.0 s.

## What was seen

Five team delta rounds, 2026-12-26 04:37 to 05:29, all three machines at the same resolution and quality:

| | VEDA | Impulse | Third machine |
|---|---|---|---|
| Game's own frame rate, by match | 19.7 to 59.2 | 18.6 to 38.1 | 2.0 (four of five matches read) |
| Last CONTINUE click to the lobby | 5.0 to 6.8 s | 5.5 to 17.3 s | 83.9 to 86.5 s |
| Behind VEDA into battle, rounds 2 to 5 | - | 1 to 4 s | 127 to 162 s |
| Score | 595 to 1,555 | 65 to 595 | 0, 5, 0, 5, 0 |

```
04:58:39,069 [INFO] GAME STATS: last match avg_fps=2.0 bad_frames=1.0000 ping_ms=30
```

Wingman was not the slow part. Its median text read took about 0.6 s there, against 1.1 to 1.3 s on Impulse.
That lead came from the stall: a game at two frames a second leaves the processor free. At full speed on the
headless desktop, the first five minutes of a session gave a median of 1.21 s, the same as Impulse.
Memory, disk and network showed no shortage.

## Why it happens

[ADR 099](../adr/099-nested-display-lane-for-unattended-operation.md) V3 has the mechanism, read from the
source of Xwayland 24.1.10 and mutter 50.1:

- The nested display `:3` is an Xwayland window on the desktop. After each frame, Xwayland waits for the
  desktop to say that it showed the window.
- When no answer comes, Xwayland waits 1,000 ms and goes on. That is one frame a second.

ADR 099 met this with a covered window, and version 4 of the desktop extension fixed that case
([ADR 155](../adr/155-window-left-extension-for-the-nested-display.md)). The extension was loaded on the third
machine and did not help. It keeps a copy of the window on the desktop, and a desktop with no monitor does not
draw the copy either (inferred).

```mermaid
flowchart LR
    G[Game] --> X[Xwayland display 3]
    X --> D[Desktop compositor]
    D -->|has a monitor| F[Frame shown and answered]
    D -->|has no monitor| T[No answer, one frame a second]
```

Evidence on the third machine:

| Check | Third machine | Impulse |
|---|---|---|
| `loginctl show-session`, the desktop session | `Remote=yes` | `Remote=no` |
| Mutter `DisplayConfig.GetCurrentState` | no monitors | its own screen |
| Remote desktop connections | 0 | 0 |

## What was tried

New pictures a second were counted by grabbing `:3` as fast as possible and comparing each grab with the one
before. The count cannot exceed the grab rate, so a figure close to it is a lower bound.

| Trial, 2026-12-26 | New pictures a second | Grabs a second | Result |
|---|---|---|---|
| Remote session, game moved to the machine's other GPU | 1.0 | 36 | No change. The GPU was 1% busy |
| The same, with one pixel held over the game (`nested.block_page_flips`) | 1.0 | 36 to 38 | No change |
| **Headless desktop with a virtual monitor, usual GPU** | **30.7 and 35.7** | 31 and 36 | Limited by the grab rate |

- **The graphics driver was the first suspect, and that was wrong.** The first trial ruled it out: the stall
  followed the desktop, not the GPU.
- **The first load.** From wingman's first reading to the lobby took 77 s in the team session. The first trial
  had not got there after 5 min 30 s. On the virtual desktop it took 6 s.
- **Not a controlled comparison.** Each trial is one launch, in this order, so caches filled by an earlier
  launch could account for part of the faster load. They do not explain a steady 1.0 a second.

### A round on the virtual desktop

One solo round, in a session started 05:44:40. The battle ran from 05:46:29 to 05:48:55, on the same GPU and
driver as the team session.

| | Remote session | Virtual desktop |
|---|---|---|
| Game's own frame rate for the match | 2.0 | **34.2** |
| Last CONTINUE click to the lobby | 83.9 to 86.5 s | **12.1 s** |
| Score | 0, 5, 0, 5, 0 | 75 |

```
05:48:48,981 [INFO] GAME STATS: last match avg_fps=34.2 bad_frames=0.0313 ping_ms=20
05:49:05,450 [INFO] Clicking FINAL_CONTINUE at (1680, 1116)
05:49:17,504 [INFO] Game state: GAME_END_B → GAME_LOBBY
```

Both figures are within Impulse's range for the same night. This is one round, so it shows that the stall is
gone, not how well the machine scores.

## ssh or systemd

Neither decides the frame rate. The first two trials were systemd units started over ssh, and they ran at one
frame a second. The launcher already uses both, and should go on doing so:

- **ssh** carries the start command from VEDA.
- **systemd** owns the session, so it outlives the ssh connection
  ([ADR 268](../adr/268-one-window-starts-every-team-and-pilot-in-place-of-nine-icons.md)).
- **The virtual desktop** is the missing piece, and fits in a systemd user service of its own.

## The prototype

```bash
R=$XDG_RUNTIME_DIR/wingman-headless; mkdir -m 700 "$R"
systemd-run --user --collect --unit=wingman-headless-test \
  --setenv=XDG_RUNTIME_DIR="$R" --setenv=GSETTINGS_BACKEND=memory \
  --property=UnsetEnvironment="DISPLAY WAYLAND_DISPLAY XAUTHORITY DBUS_SESSION_BUS_ADDRESS" \
  dbus-run-session -- gnome-shell --headless --no-x11 \
  --virtual-monitor 2560x1440 --wayland-display wayland-wingman
```

The session's unit then gets one more variable, `WAYLAND_DISPLAY="$R/wayland-wingman"`. No code changed:
`scripts/nested-display.py` opens Xwayland on whatever desktop that variable names.

- **Its own runtime folder and message bus** keep it apart from the desktop already running, whose shell stayed
  active throughout.
- **The monitor is larger than the 1920x1200 game**, so the whole window fits with its title bar.
- **Cost:** about 5% of one CPU core and 240 MB, measured once with the game running.
- **Nothing to install.** GNOME Shell 50.1 has both options.

## Other ways considered

| Way | For | Against |
|---|---|---|
| **Headless GNOME Shell in a service** | Nobody logs in, the screen can be off, nothing to install | New code; two one-time settings that need `sudo` |
| Automatic login at the machine | Simple, and the same kind of session as Impulse | An unlocked desktop at every start; the screen and lid must stay on and open |
| A remote desktop client left connected | Nothing to build | A second machine must hold the connection; the game slows whenever it drops |
| `gnome-headless-session@` from GDM | Supplied by the distribution | Not tested. It may still need a monitor added |
| gamescope | Made for this | Not installed, and not in Ubuntu's archive when ADR 099 checked |

**Recommendation:** the headless GNOME Shell, on fleet peers only. VEDA is the operator's own desktop and does
not need it.

## What is left

**To make it permanent** (built as
[ADR 272](../adr/272-a-machine-with-nobody-logged-in-flies-on-a-headless-desktop.md), which starts the desktop
with the session, not at boot)

1. A user service that starts the virtual desktop, restarts it if it fails, and is ready before the game
   launches. On stopping it must unmount `doc` in its runtime folder: the prototype left a dead document-portal
   mount there.
2. A per-machine setting in `config.local.yaml`, off by default, that opens the nested display on it.
3. A start check that refuses a desktop with no monitor and says why, so that a session is never flown at one
   frame a second unnoticed.
4. Two one-time settings on the machine, in
   [Job Aid 015](../job-aids/015-provision-a-wingman-machine.md): `loginctl enable-linger`, so user services
   run with nobody logged in, and membership of the `render` group. The user's access to the GPU came from the
   desktop session, so it is expected to go when nobody is logged in (inferred). The headless shell opens
   only the GPUs' render devices, which that group covers (measured with ADR 272's code).
5. An ADR for the decision, before the code goes live.

**To check** (V2 goes on as item 4 of ADR 272's Validation)

- **V1.** A full round on the virtual desktop: the game's own frame rate is in Impulse's range and the lobby
  appears within 20 s of the last CONTINUE click. **Met for one round**, 2026-12-26: 34.2 and 12.1 s.
- **V2.** A 30-round session, with its relaunch
  ([ADR 202](../adr/202-restart-the-game-every-30-rounds.md)), holds that frame rate.
- **V3.** After a restart of the machine, with nobody logged in, a start from the launcher flies. **Met for one
  round**, 2026-12-26, once the nested display had lost its title bar (ADR 272, D7).
- **V4.** Clicks, keys and hotkeys work as they do on a normal desktop.
- **V5.** Team delta: the third machine enters each battle within 10 s of the leader. **Met**, 2026-12-26: within
  1.3 s in rounds 2 to 6 of six.

**Open questions**

- How does the operator look at the game on a virtual desktop? A screenshot of `:3` over ssh works today.
- Does anything else on the machine depend on a logged-in desktop, such as sound or the keyring?
- The machine also runs hot enough to slow its processor. That is separate, and this does not fix it.
