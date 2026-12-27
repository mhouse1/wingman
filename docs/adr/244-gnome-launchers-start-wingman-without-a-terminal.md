# ADR 244 — GNOME Launchers Start Wingman Without a Terminal

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-19 | 1.10.0          |

**D1 and D4 are superseded by [ADR 268](268-one-window-starts-every-team-and-pilot-in-place-of-nine-icons.md)** (2026-12-25): one icon opens a window that starts
every target. The launchers below, their templates and their pins are gone. D2, D3 and D5 still hold.

## Context

On Veda, Wingman has five GNOME launchers: `R`, `R1`, `R2`, `R3`, and `R4`
(R4 added 2026-12-20 with the acct4 run target), and since 2026-12-25 one for
each [ADR 256](256-each-teams-leader-invites-its-member-from-each-solo-lobby.md)
team: `Alpha`, `Bravo`, `Charlie` and `Delta`. The
operator needs to choose the account's existing `make` target from the desktop
or dash, without opening a terminal. Only one Wingman instance may control the
game at a time.

The sibling `pinfire` reference project on Veda was used as the implementation
helper for the freedesktop desktop entries, hicolor icons, and GNOME launcher
installation. Its README and Linux Job Aid 003 distinguish registering an
application in the menu from adding a desktop shortcut or pinning it to the
dash.

## Decision

- **D1. Ship one launcher per run target.** `R`, `R1`, `R2`, `R3`, and `R4` each have
  their own desktop-entry ID and icon and invoke the corresponding existing
  `make` target through `scripts/wingman-desktop-launcher.sh`. `Alpha`, `Bravo`,
  `Charlie` and `Delta` do the same for `make alpha`, `make bravo`, `make charlie`
  and `make delta`, which also start each member on its fleet peer. Their icons
  show a jet for each seat and the team's letter.
- **D2. Launch without a terminal.** Every desktop entry sets
  `Terminal=false`. Wingman keeps its existing `wingman.log` session log.
  GNOME Shell keeps the app it built for an entry while the entry's name,
  Exec, comment and icon stay the same, so rewriting only `Terminal=` did not
  reach the dash. The icon launches at 06:51 and 06:52 on 2026-12-19 still ran
  `gnome-terminal --`, after the 06:40 reinstall (user journal). The installer
  now removes the existing entries and waits eight seconds
  (`WINGMAN_LAUNCHER_RELOAD_WAIT`), so the shell drops those apps before the
  new entries are written. The shell's app cache rescans 5 s after the last
  change (`shell-app-cache.c`), and its stale check (`app_is_stale` in
  `shell-app-system.c`) does not compare `Terminal=`. A two-second wait merged
  the removal and the reinstall into one rescan, and the r3 launch at 07:42
  still opened a terminal.
- **D3. Permit only one instance.** The desktop wrapper holds one shared
  `flock` for the duration of a launch and refuses competing launcher clicks.
  Wingman's existing single-instance guard remains authoritative for starts
  from other paths as well.
- **D4. Install for the GNOME desktop.** `make install-launchers` adds the
  entries and icons to the user's application menu, adds trusted shortcuts to
  the Desktop, and appends the entries to GNOME favorites without replacing
  existing favorites. `make uninstall-launchers` removes those entries and
  pins.
- **D5. A launch does not depend on the shell's environment.** A GNOME launcher
  starts `make` from gnome-shell's environment, which never reads `~/.bashrc`.
  On Impulse, `~/.bashrc` exported `PROTON_ROOT` to `Proton-CachyOS-latest`,
  the only Proton build Heroic installed there. `make r2` worked from a terminal,
  but the R2 icon fell back to the Makefile default, `GE-Proton-latest`. umu-run
  exited at once (`PROTONPATH '…/GE-Proton-latest' is not valid,
  toolmanifest.vdf not found`), and the operator saw only the black nested
  display until `wait-game` gave up 21 s later (user journal, 2026-12-21 06:38
  and 06:39). Three changes:
  - **D5a.** `PROTON_ROOT` defaults to the first build in `PROTON_CANDIDATES`
    (`GE-Proton-latest`, then `Proton-CachyOS-latest`) that has a
    `toolmanifest.vdf` under `HEROIC_PROTON_DIR`. With none installed it is
    `GE-Proton-latest`, so the error names the default. An explicit
    `PROTON_ROOT` from the environment or the command line still wins.
  - **D5b.** `launch-game` refuses a `PROTON_ROOT` without a
    `toolmanifest.vdf` before starting umu-run. It lists the builds that are
    installed and closes the nested display (ADR 105).
  - **D5c.** `wait-game` finds the game by process name (`pgrep -x`), as
    `wingman/game_shutdown.py` does, not by command line. `pgrep -f
    Metalstorm.exe` matched umu-run itself, whose arguments name the exe, so it
    logged `Metalstorm.exe detected` for a launch that never started. It also
    fails at once if umu-run exits first (its PID is in
    `/tmp/wingman-game-launch.pid`), and it prints the tail of the launch log,
    since a launcher's output goes only to the user journal.

## Files and Installation

The launchers are checked in. Every file is named for its entry ID,
`org.wingman.Wingman<TARGET>`, where `<TARGET>` is `R`, `R1`, `R2`, `R3`, `R4`, `Alpha`, `Bravo`, `Charlie`, or `Delta`.

| File | Purpose |
|------|---------|
| `examples/linux/org.wingman.Wingman*.desktop` | Desktop-entry templates, one per run target |
| `examples/icon/org.wingman.Wingman*.svg` | Launcher icons |
| `scripts/install-launchers.sh` | Installer, run by `make install-launchers` and `make uninstall-launchers` |
| `scripts/wingman-desktop-launcher.sh` | Wrapper that holds the one-instance lock and runs the `make` target |

The installer leaves the templates unchanged. It writes a copy of each entry
whose `Exec=`, `TryExec=`, and `Path=` lines hold the absolute path of the
checkout it was run from, and installs it to:

- `~/.local/share/applications/` (honors `XDG_DATA_HOME`), for the entries
- `~/.local/share/icons/hicolor/scalable/apps/`, for the icons
- the Desktop folder (`xdg-user-dir DESKTOP`), as trusted shortcuts
- the GNOME `org.gnome.shell favorite-apps` key, for the dash pins

The launch lock is `~/.cache/wingman/desktop-launchers.lock`.

To set up the launchers on another PC, such as Impulse:

1. Clone the repository and run `uv sync --all-groups`. Check that `make r`
   works from a terminal first. A variable that `make r` needs and that only
   `~/.bashrc` sets does not reach the launchers (D5). Put it in
   `~/.config/environment.d/` instead. `PROTON_ROOT` no longer needs setting
   for the GE-Proton or CachyOS builds Heroic installs.
2. Run `make install-launchers` from the checkout. It needs `gio` for the
   trusted Desktop shortcuts and GNOME's `gsettings` for the dash pins. It
   stops with an error if either is missing. `desktop-file-validate` and
   `gtk-update-icon-cache` are used if they are present.
3. Re-run `make install-launchers` whenever the checkout moves or a template
   changes, because the installed entries point at the checkout's path. A
   reinstall waits about eight seconds (D2).
4. `R1` to `R4` run `make r1` to `make r4`, which use the account prefixes
   `ACCT1_PREFIX` to `ACCT4_PREFIX` (by default
   `~/Games/Heroic/Prefixes/Metalstorm-acct<N>`). All nine icons are always
   installed, but each of `R1` to `R4` needs its account prefix on that PC, and
   a team's icon works only where `make <team>` does: on a PC with a fleet peer
   for each member and the team in `teams.roster` (ADR 256 D10, ADR 267 D1).

`make uninstall-launchers` removes the installed entries, icons, Desktop
shortcuts, and dash pins. It leaves the checked-in files unchanged.

## Consequences

- The operator can launch the desired account directly from the desktop or
  dash without a terminal window.
- A second launcher click does not start another game or Wingman process.
- The launcher's diagnostic text is not shown in a terminal; consult
  `wingman.log` for the session. Output from before Wingman starts, such as a
  failed game launch, is in the user journal under the entry's identifier
  (`journalctl --user -t org.wingman.WingmanR2.desktop`), with the tail of
  `/tmp/wingman-game-launch.log` when umu-run fails (D5c). A team that does not
  start (a session running on any of its PCs, or a peer that does not answer) shows
  nothing on screen: its reason is the `team: not started:` line there
  (`journalctl --user -t org.wingman.WingmanAlpha.desktop`).
- The GNOME favorites integration is specific to GNOME; the application-menu
  desktop entries follow the freedesktop format.

## Validation

1. **V1, launcher routing and concurrency (met).** The focused launcher tests
   verify every Make target and refusal of a second concurrent launcher.
2. **V2, terminal-free entries (met for the files).** A regression test requires every
   source entry to specify `Terminal=false`; the installed application-menu
   and Desktop entries on Veda were checked after reinstalling. A second test
   requires the reinstall to remove the old entries before the wait. The
   files alone were not enough: see D2.
3. **V3, desktop-entry validity (met).** `desktop-file-validate` succeeds for
   the installed application-menu entries (R4 installed 2026-12-20, the teams
   2026-12-25).
4. **V4, launch from the GNOME desktop without a terminal (open).** Confirm a
   live launch from each icon and that Wingman writes to `wingman.log`, and
   that the user journal shows no `org.gnome.Terminal` activation under the
   launch's `app-gnome-org.wingman.*` scope.
5. **V5, the memory VS Code gives back (open).** Over a session launched from
   an icon with VS Code closed, every `RESOURCE` line reads
   `vscode_anon_mb=0`, and the system used line on the Memory per sample panel
   ([Design 018](../hldd/018-score-per-round-in-grafana-hldd.md)) sits below
   that of sessions run with VS Code open by about their vs code line. With three
   windows open on 2026-12-19, VS Code held 2,511 MB of anonymous memory.
6. **V6, a launch without the shell's environment (met for the files; live
   launch open).** `tests/test_desktop_launchers.py` resolves `PROTON_ROOT`
   with no override for CachyOS only, both builds, and neither. On Impulse with
   `PROTON_ROOT` unset, `make` resolves `Proton-CachyOS-latest`. On 2026-12-21,
   `launch-game` with an invalid `PROTON_ROOT` stopped and listed the installed
   builds, and `wait-game` with umu-run already exited failed in 0.4 s and
   printed the launch log's traceback. Open: an R2 icon launch on Impulse
   reaches the lobby.
