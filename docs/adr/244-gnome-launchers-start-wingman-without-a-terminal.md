# ADR 244 — GNOME Launchers Start Wingman Without a Terminal

| Status | Date       | Wingman Version |
|--------|------------|-----------------|
| Draft  | 2026-12-19 | 1.10.0          |

## Context

On Veda, Wingman has five GNOME launchers: `R`, `R1`, `R2`, `R3`, and `R4`
(R4 added 2026-12-20 with the acct4 run target). The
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
  `make` target through `scripts/wingman-desktop-launcher.sh`.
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

## Files and Installation

The launchers are checked in. Every file is named for its entry ID,
`org.wingman.Wingman<TARGET>`, where `<TARGET>` is `R`, `R1`, `R2`, `R3`, or `R4`.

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
   works from a terminal first.
2. Run `make install-launchers` from the checkout. It needs `gio` for the
   trusted Desktop shortcuts and GNOME's `gsettings` for the dash pins. It
   stops with an error if either is missing. `desktop-file-validate` and
   `gtk-update-icon-cache` are used if they are present.
3. Re-run `make install-launchers` whenever the checkout moves or a template
   changes, because the installed entries point at the checkout's path. A
   reinstall waits about eight seconds (D2).
4. `R1` to `R4` run `make r1` to `make r4`, which use the account prefixes
   `ACCT1_PREFIX` to `ACCT4_PREFIX` (by default
   `~/Games/Heroic/Prefixes/Metalstorm-acct<N>`). All five icons are always
   installed, but each of `R1` to `R4` needs its account prefix on that PC.

`make uninstall-launchers` removes the installed entries, icons, Desktop
shortcuts, and dash pins. It leaves the checked-in files unchanged.

## Consequences

- The operator can launch the desired account directly from the desktop or
  dash without a terminal window.
- A second launcher click does not start another game or Wingman process.
- The launcher's diagnostic text is not shown in a terminal; consult
  `wingman.log` for the session.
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
   all five installed application-menu entries (R4 installed 2026-12-20).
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
