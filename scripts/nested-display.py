#!/usr/bin/env python3
"""Start and focus the nested display lane (ADR 099).

Wingman injects at the X server's *focus* and captures the *screen*, so both
paths are positional: whatever the operator is looking at is what wingman types
into and reads from. ADR 098 removed the resulting corruption by suppressing
injection on alt-tab, which protects the operator's files at the cost of the
session. The nested lane removes the shared channel instead — the game gets its
own X display, where it is the only client and therefore always focused, and
whose root window is a real framebuffer that XGetImage can read.

The server must be a *rootful Xwayland*, and the choice is not stylistic:

  Xephyr    provides glamor for 2D but implements no DRI3, and DXVK requires
            DRI3 to present. The game does not start at all - it exits with
            "vulkan: No DRI3 support detected". There is no flag for this.
  Xwayland  has DRI3, because it is what already serves every X11 game on this
            machine. Run *rootful* rather than rootless it also keeps a real
            root framebuffer, which is the half Xephyr would have got right.

Usage:
    nested-display.py start   [--display :3] [--size 1920x1200]
    nested-display.py focus   [--display :3] [--timeout 30]
    nested-display.py status  [--display :3]
    nested-display.py stop    [--display :3]
    nested-display.py check                    # "refuse <why>" when nothing would draw it

`start` is idempotent: a display that already answers is left alone, so it is
safe as a Makefile prerequisite on every run.
"""

from __future__ import annotations

import argparse
import glob
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ADR 098 D2: identify the game by its Wine session, never by window title. A
# title test is not merely weaker here, it is the specific trap that ADR's probe
# caught - an editor window titled "...Metalstorm..." satisfies a substring test
# with the game shut down. Reused rather than reimplemented.
from wingman import headless_desktop  # noqa: E402
from wingman.config_local import merge, read_overlay  # noqa: E402
from wingman.focus_guard import game_session_pids, game_session_windows  # noqa: E402

DEFAULT_DISPLAY = ":3"
DEFAULT_SIZE = "1920x1200"
SERVER_LOG = "/tmp/wingman-nested-display.log"
CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "wingman", "config.yaml")


def load_nested_config(override=None) -> dict:
    """The `nested:` section of config.yaml, with an optional override.

    config.yaml, with this machine's config.local.yaml over it as in a live run,
    is the source of truth so that `make r` and wingman itself
    agree on the lane without a second switch to keep in sync. `override`
    is the per-run escape hatch (`make r NESTED=0`) - needed because a single
    global flag would otherwise force two simultaneous accounts into one lane.
    """
    cfg = {}
    try:
        import yaml
        with open(CONFIG_PATH) as fh:
            shipped = yaml.safe_load(fh) or {}
        cfg = merge(shipped, read_overlay(CONFIG_PATH)).get("nested", {}) or {}
    except Exception:
        cfg = {}
    enabled = bool(cfg.get("enabled", False))
    if override is not None and str(override).strip() != "":
        enabled = str(override).strip().lower() in ("1", "true", "yes", "on")
    return {
        "enabled": enabled,
        "display": str(cfg.get("display") or DEFAULT_DISPLAY).strip(),
        "size": str(cfg.get("size") or DEFAULT_SIZE).strip(),
        "headless_desktop": bool(cfg.get("headless_desktop", False)),
    }


def host_output_size() -> "tuple[int, int] | None":
    """Largest connected output's mode, read from sysfs. None if unreadable.

    ADR 104 rev 2. Read from /sys/class/drm rather than by asking X, because
    this runs from a make recipe where the operator's X display needs an
    XAUTHORITY the recipe does not have — the direct query fails with
    "Authorization required, but no authorization protocol specified". sysfs
    needs no auth and does not care whether the session is X or Wayland.

    Largest output, not primary: on a docked laptop the question is whether ANY
    screen has room for a window, and the external monitor is the one that does.

    The first line of `modes` is the preferred mode, which is the active one on
    every normal setup but not guaranteed if the resolution was changed by hand.
    A wrong answer here costs window placement, never capture — `-geometry`
    fixes the framebuffer independently.
    """
    best = None
    for modes_path in glob.glob("/sys/class/drm/card*-*/modes"):
        status_path = os.path.join(os.path.dirname(modes_path), "status")
        try:
            with open(status_path) as fh:
                if fh.read().strip() != "connected":
                    continue
            with open(modes_path) as fh:
                first = fh.readline().strip()
        except OSError:
            continue
        m = re.match(r"^(\d+)x(\d+)", first)
        if not m:
            continue
        w, h = int(m.group(1)), int(m.group(2))
        if best is None or w * h > best[0] * best[1]:
            best = (w, h)
    return best


def should_fullscreen(size: str, host: "tuple[int, int] | None") -> bool:
    """True when the nested geometry is at least as large as the host output.

    The question is not "how big is the monitor" but "is there room to put this
    window beside the operator's work". A laptop panel the same size as the
    nested framebuffer has none, and the un-fullscreened window there floats and
    is visibly cut off (Impulse, 2026-09-01). A 3840x1600 desktop has plenty,
    and going fullscreen would cover the screen the operator is using — which is
    the whole thing ADR 099 exists to avoid.

    Unknown host means windowed. The costs are not symmetric: a missed
    fullscreen is a mispositioned window on a machine nobody is watching, while
    a wrong fullscreen takes over the screen of someone who is working.
    """
    if host is None:
        return False
    m = re.match(r"^(\d+)x(\d+)$", size.strip())
    if not m:
        return False
    geom_w, geom_h = int(m.group(1)), int(m.group(2))
    return host[0] <= geom_w and host[1] <= geom_h


DISPLAY_PROBE_TIMEOUT_S = 5.0


def _x_socket_owner_pids(display: str, proc: str = "/proc") -> "list[int]":
    """PIDs holding the listening X socket for `display`, abstract or on disk.

    Names whatever answers on the display, Xwayland or not, so a refusal can say
    which process to stop. Never raises; an unreadable /proc gives [].
    """
    num = display.lstrip(":")
    paths = {f"/tmp/.X11-unix/X{num}", f"@/tmp/.X11-unix/X{num}"}
    inodes = set()
    try:
        with open(f"{proc}/net/unix", "r", encoding="utf-8") as fh:
            next(fh, None)
            for line in fh:
                parts = line.split()
                if len(parts) >= 8 and parts[7] in paths:
                    inodes.add(f"socket:[{parts[6]}]")
    except OSError:
        return []
    pids = []
    for entry in os.listdir(proc) if inodes else ():
        if not entry.isdigit():
            continue
        try:
            fds = os.listdir(f"{proc}/{entry}/fd")
        except OSError:
            continue
        for fd in fds:
            try:
                if os.readlink(f"{proc}/{entry}/fd/{fd}") in inodes:
                    pids.append(int(entry))
                    break
            except OSError:
                continue
    return pids


def _describe_pids(pids: "list[int]", proc: str = "/proc") -> str:
    """'Xvfb pid 2142480' for each pid, or 'unknown'."""
    names = []
    for pid in pids:
        try:
            with open(f"{proc}/{pid}/comm", "r", encoding="utf-8") as fh:
                names.append(f"{fh.read().strip()} pid {pid}")
        except OSError:
            names.append(f"pid {pid}")
    return ", ".join(names) or "unknown"


def probe_display(display: str, timeout_s: float = DISPLAY_PROBE_TIMEOUT_S) -> str:
    """Probe `display`: "up", "down", or "wedged". ADR 119.

    `Xlib.display.Display()` has NO timeout. A server that accepts the
    connection and never completes the handshake blocks the caller forever —
    measured 2026-09-05, where `make rd` hung with no output at all
    because this probe never returned. The X server was alive (pid 324709, the
    game still on it) and simply did not answer.

    The connect therefore runs on a daemon thread that is allowed to leak. It
    is stuck in a syscall and cannot be cancelled; daemon=True means it does
    not hold up interpreter exit, and this runs in a short-lived CLI process.
    """
    import threading
    result = []

    def _connect():
        try:
            from Xlib import display as xdisplay
            d = xdisplay.Display(display)
            d.close()
            result.append("up")
        except Exception:
            result.append("down")

    t = threading.Thread(target=_connect, daemon=True)
    t.start()
    t.join(timeout=timeout_s)
    if not result:
        return "wedged"
    return result[0]


def display_is_up(display: str) -> bool:
    """True when an X server answers on `display`.

    A wedged server is NOT up: it cannot be used, and treating it as usable is
    what produced the hang. Callers that need to tell the two apart use
    `probe_display` directly.
    """
    return probe_display(display) == "up"


# A snap app (VS Code installed as a snap) launches its terminals with the snap's
# own GTK and GIO runtime in these variables. They are harmless to the shell and
# fatal to Xwayland: -decorate loads libdecor's GTK plugin, which reads settings
# through whatever schemas GSETTINGS_SCHEMA_DIR names. The code snap refresh of
# 2026-10-15 (rev 271) shipped schemas without org.gnome.desktop.interface
# font-antialiasing, so GTK fell back to the xsettings `antialiasing` key that
# GNOME 50 removed, and GLib aborted the server before :3 ever answered.
SNAP_TOOLKIT_VARS = (
    "GSETTINGS_SCHEMA_DIR", "GTK_PATH", "GTK_EXE_PREFIX", "GTK_IM_MODULE_FILE",
    "GIO_MODULE_DIR", "GDK_PIXBUF_MODULE_FILE", "GDK_PIXBUF_MODULEDIR", "LOCPATH",
)
SNAP_ORIG_SUFFIX = "_VSCODE_SNAP_ORIG"

# The saved `_VSCODE_SNAP_ORIG` values are not always clean. When the code snap
# refreshed to rev 276 on 2026-11-06, the editor restarted from inside rev 271's
# environment and saved rev 271's paths as the "originals". Restored as is,
# XDG_DATA_DIRS put ~/snap/code/271/.local/share ahead of /usr/share, so GLib
# found that copy's compiled schemas (no font-antialiasing key) and aborted
# Xwayland again. GLib also searches these path lists for schemas, so the code
# removes every snap entry from them after the restore.
SNAP_PATH_LIST_VARS = ("XDG_DATA_DIRS", "XDG_CONFIG_DIRS")


def host_session_env(environ=None) -> dict:
    """The operator's desktop env with a snap terminal's toolkit overrides undone.

    Each `X_VSCODE_SNAP_ORIG` holds the value X had before the snap rewrote it
    (empty means X was unset), so it is restored rather than guessed. A toolkit
    variable is dropped only when it points into a snap: one the operator set on
    purpose is left alone.
    """
    env = dict(os.environ if environ is None else environ)
    for key in [k for k in env if k.endswith(SNAP_ORIG_SUFFIX)]:
        base = key[:-len(SNAP_ORIG_SUFFIX)]
        orig = env.pop(key)
        if orig:
            env[base] = orig
        else:
            env.pop(base, None)
    for key in SNAP_TOOLKIT_VARS:
        if "/snap/" in env.get(key, ""):
            del env[key]
    for key in SNAP_PATH_LIST_VARS:
        if key not in env:
            continue
        kept = [p for p in env[key].split(":") if p and "/snap/" not in p]
        if kept:
            env[key] = ":".join(kept)
        else:
            del env[key]
    return env


def _on_desktop(pid: int, wayland_display: str, proc: str = "/proc") -> bool:
    """True when process `pid` was started for the desktop `wayland_display` names."""
    try:
        with open(f"{proc}/{pid}/environ", "rb") as fh:
            return f"WAYLAND_DISPLAY={wayland_display}".encode() in fh.read().split(b"\0")
    except OSError:
        return False


def _attach_env(headless: bool) -> "dict | None":
    """Xwayland's environment, naming a desktop that draws, or None with the reason printed
    (ADR 272)."""
    env = host_session_env()
    if headless:
        try:
            env["WAYLAND_DISPLAY"] = headless_desktop.ensure_running()
        except headless_desktop.DesktopError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return None
        return env
    if not env.get("WAYLAND_DISPLAY"):
        # Xwayland is a Wayland client: it needs the operator's compositor to
        # attach its root window to. Stripping WAYLAND_DISPLAY is correct for
        # the *game* (it stops Wine choosing winewayland.drv and bypassing the
        # nested display) but fatal here, so the two must not share an env.
        print("ERROR: WAYLAND_DISPLAY is unset - Xwayland has no compositor to "
              "attach to. Run this target without the nested env, or set "
              "nested.headless_desktop on a machine nobody is logged in to.",
              file=sys.stderr)
        return None
    return env


def cmd_check(nc: dict) -> int:
    """Print `refuse <why>` when this machine could not draw the nested display. A team's
    check runs it on every machine before any seat starts (scripts/team.py)."""
    why = headless_desktop.trouble(nc["headless_desktop"]) if nc["enabled"] else None
    if why:
        print(f"refuse {why}")
    return 1 if why else 0


def start(display: str, size: str, headless: bool = False) -> int:
    """Bring up a rootful Xwayland on `display`. Idempotent for an IDLE server.

    A server that already answers but still has a game attached is NOT left
    alone — see the "up" branch below. That used to be unconditional, and it
    was wrong: STANDBY (ADR 099) or a Ctrl-C that deliberately "leaves
    everything up" can leave both MetalStorm and its Xwayland running when a
    fresh `make r` starts. launch-game kills and relaunches the game
    unconditionally regardless — but reusing the SAME Xwayland underneath
    that kill-and-relaunch left hotkey observation dead for an entire
    session (2026-09-13, 7 min, wingman.log): matchmaking stalled with
    "Good Luck" never detected, and neither backspace nor 'z' was ever even
    observed as pressed, forcing a Ctrl-C to get out. A stale server left the
    operator's compositor with an old, no-longer-relevant window in the mix
    instead of one unambiguous new one.
    """
    if (not headless and os.environ.get("WAYLAND_DISPLAY")
            and headless_desktop.has_monitor() is False):
        print(f"ERROR: not starting {display}: {headless_desktop.NO_MONITOR}", file=sys.stderr)
        return 1
    if headless:
        try:
            headless_desktop.ensure_authority_file()      # before the first probe needs it
        except headless_desktop.DesktopError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
    state = probe_display(display)
    if state == "up":
        try:
            from wingman.game_shutdown import find_game_pids
            stale_game = bool(find_game_pids())
        except Exception:
            stale_game = False
        if not stale_game:
            # Reuse only our own server. 2026-10-25, twice: a pytest
            # Xvfb (-displayfd picked :3 while the nested display was down) was
            # left behind on :3, `make r2` reused it, the game could not start
            # on a GPU-less Xvfb, and wingman captured an all-black frame.
            try:
                from wingman.game_shutdown import find_nested_display_pids
                servers = find_nested_display_pids(display)
                ours = bool(servers)
            except Exception:
                servers, ours = [], True
            if not ours:
                owners = _x_socket_owner_pids(display)
                print(f"ERROR: an X server answers on {display} but it is not the "
                      f"nested Xwayland (owner: {_describe_pids(owners)}). Stop it "
                      f"before starting a session.", file=sys.stderr)
                return 1
            desktop = headless_desktop.socket_path()
            if not headless or (all(_on_desktop(pid, desktop) for pid in servers)
                                and headless_desktop.draws(desktop)):
                print(f"nested display {display} already running (idle) — reusing")
                return 0
            print(f"nested display {display} is not on a headless desktop that draws "
                  f"— closing it and starting fresh")
        else:
            print(f"nested display {display} already running with a game still "
                  f"attached — closing both and starting fresh")
        try:
            from wingman.game_shutdown import close_game, close_nested_display
            # Game first, same ordering as every other teardown here (ADR 099):
            # close_nested_display assumes the game is already gone, and
            # killing the display out from under a live game is the abrupt
            # yank this project has specifically avoided everywhere else.
            close_game()
            close_nested_display(display)
        except Exception as e:
            print(f"ERROR: could not close the stale display/game: {e}",
                  file=sys.stderr)
            return 1
        state = "down"
    if state == "wedged":
        # Distinguished deliberately. "Down" means start a server; "wedged"
        # means one exists and must be cleared first, and starting a second one
        # on the same display cannot work. Fail fast and say what to do — the
        # previous behaviour was an unbounded hang with no output.
        try:
            from wingman.game_shutdown import find_nested_display_pids
            owners = find_nested_display_pids(display)
        except Exception:
            owners = []
        print(f"ERROR: {display} accepted a connection but did not answer within "
              f"{DISPLAY_PROBE_TIMEOUT_S:.0f}s (owner pid(s): {owners or 'unknown'}). "
              f"Kill it before starting a session.", file=sys.stderr)
        return 1

    env = _attach_env(headless)
    if env is None:
        return 1

    # A server killed with SIGKILL, or one that crashed, leaves /tmp/.XN-lock
    # behind and every later start fails with "Server is already active for
    # display N" — reported here only as a 15 s timeout, which hides the cause.
    # For an unattended soak that is fatal: one crash and no session starts
    # again. Remove the lock only when no live Xwayland owns the display, so a
    # genuinely running server is never disturbed.
    lock = f"/tmp/.X{display.lstrip(':')}-lock"
    if os.path.exists(lock):
        try:
            from wingman.game_shutdown import find_nested_display_pids
            owners = find_nested_display_pids(display)
        except Exception:
            owners = []
        if owners:
            print(f"ERROR: {display} is owned by pid(s) {owners} but does not "
                  f"answer — not removing {lock}", file=sys.stderr)
            return 1
        try:
            os.unlink(lock)
            print(f"removed stale {lock} (no server owns {display})")
        except OSError as e:
            print(f"ERROR: cannot remove stale {lock}: {e}", file=sys.stderr)
            return 1

    # The handle only has to live until Popen dups the fd into the child, so a
    # context manager is safe: the detached server keeps writing through its own
    # copy after this closes.
    # ADR 104 rev 2: choose placement from the host, not from a hardcoded flag.
    # ADR 272: no title bar on the headless desktop. Nobody moves that window, and
    # drawing one loads GTK, which asks the login's settings portal for the theme.
    # With nobody logged in the portal never answers, and the server hung for a
    # minute at its start and at every reset (measured 2026-12-26).
    host = headless_desktop.MONITOR if headless else host_output_size()
    placement = ([] if headless else
                 ["-fullscreen"] if should_fullscreen(size, host) else ["-decorate"])
    print(f"nested display {display}: host output "
          f"{'unknown' if host is None else f'{host[0]}x{host[1]}'}, "
          f"geometry {size} — starting "
          f"{placement[0].lstrip('-') if placement else 'without a title bar'}")

    try:
        with open(SERVER_LOG, "ab", buffering=0) as log:
            subprocess.Popen(
                # -fullscreen asks the host compositor to place this window
                # fullscreen instead of leaving it a floating toplevel with no
                # placement request at all — on VEDA's external KVM monitor a
                # freshly-opened window happened to read as filling the
                # screen, but on Impulse's laptop panel the same un-requested
                # placement left it windowed and visibly cut off (observed
                # 2026-09-01). -geometry still sets the SERVER's own internal
                # framebuffer size, independent of how the compositor displays
                # it, so captured pixels and calibrated crops are unaffected
                # regardless of the physical panel's actual resolution.
                #
                # -decorate is NOT compatible with -fullscreen — Xwayland
                # refuses to start at all ("cannot use the decorate option
                # when running fullscreen") — and is moot anyway: a fullscreen
                # window has no decorations to draw.
                ["Xwayland", display, "-geometry", size, *placement],
                stdout=log, stderr=log, env=env,
                start_new_session=True,   # outlive the make recipe that spawned us
            )
    except FileNotFoundError:
        print("ERROR: Xwayland not found on PATH", file=sys.stderr)
        return 1

    for _ in range(30):
        time.sleep(0.5)
        if display_is_up(display):
            print(f"nested display {display} up ({size}, log: {SERVER_LOG})")
            return 0
    print(f"ERROR: {display} did not come up within 15 s - see {SERVER_LOG}",
          file=sys.stderr)
    return 1


def _game_windows(d, session: "set[int]") -> list:
    """Top-level windows on `d` owned by a process in the game's Wine session."""
    return game_session_windows(d, session)


def focus(display: str, timeout: float) -> int:
    """Point X input focus at the game window.

    There is no window manager on the nested display, so focus defaults to
    PointerRoot and keys route to whatever sits under the nested pointer. That
    is not a stable target, so focus is set explicitly.
    """
    from Xlib import X, display as xdisplay

    if not display_is_up(display):
        print(f"ERROR: {display} is not running", file=sys.stderr)
        return 1

    try:
        d = xdisplay.Display(display)
    except Exception as e:
        print(f"ERROR: cannot connect to {display}: {e}", file=sys.stderr)
        return 1
    deadline = time.monotonic() + timeout
    while True:
        session = game_session_pids()
        wins = _game_windows(d, session) if session else []
        if wins:
            win = wins[0]
            d.set_input_focus(win, X.RevertToParent, X.CurrentTime)
            d.sync()
            try:
                name = win.get_wm_name()
            except Exception:
                name = None
            print(f"nested focus set to {hex(win.id)} ({name!r}) on {display}")
            return 0
        if time.monotonic() >= deadline:
            break
        time.sleep(1.0)

    print(f"ERROR: no game window found on {display} within {timeout:.0f} s",
          file=sys.stderr)
    return 1


def status(display: str) -> int:
    """Report whether the lane is up and what currently holds focus."""
    if not display_is_up(display):
        print(f"nested display {display}: DOWN")
        return 1
    from Xlib import display as xdisplay
    try:
        d = xdisplay.Display(display)
    except Exception as e:
        # The server can die between the probe above and this connect. Report
        # it as DOWN rather than spilling an Xlib traceback at the operator.
        print(f"nested display {display}: DOWN ({type(e).__name__})")
        return 1
    session = game_session_pids()
    wins = _game_windows(d, session) if session else []
    try:
        focused = d.get_input_focus().focus
        fname = focused.get_wm_name() if hasattr(focused, "get_wm_name") else None
    except Exception:
        fname = None
    print(f"nested display {display}: UP")
    print(f"  game session pids : {len(session)}")
    print(f"  game windows      : {len(wins)}")
    print(f"  input focus       : {fname!r}")
    return 0


def stop(display: str) -> int:
    """Kill the Xwayland serving `display`.

    Delegates to wingman so the teardown has ONE definition and one matching
    rule. This previously ran `pkill -f "Xwayland :N"`, a substring match over
    the whole command line — which would also have matched the operator's own
    `Xwayland :0` session, and `:3` matches inside `:30`.
    """
    from wingman.game_shutdown import close_nested_display
    result = close_nested_display(display)
    if not result["found"]:
        print(f"nested display {display}: not running")
    else:
        print(f"nested display {display}: "
              f"{'stopped' if result['ok'] else 'FAILED to stop cleanly'}")
    return 0 if result["ok"] else 1


def cmd_env(nc: dict) -> int:
    """Print the env prefix the game must be launched under, or nothing.

    Consumed by the Makefile. WAYLAND_DISPLAY is stripped so Wine cannot pick
    winewayland.drv and bypass the nested display; XDG_SESSION_TYPE is NOT set
    here, because wingman now selects its capture backend from config rather
    than by inferring it from the session type.
    """
    if not nc["enabled"]:
        return 0
    print(f'env -u WAYLAND_DISPLAY DISPLAY={nc["display"]}')
    return 0


def cmd_setup(nc: dict) -> int:
    """Start the server iff the lane is enabled. A no-op otherwise."""
    if not nc["enabled"]:
        return 0
    return start(nc["display"], nc["size"], nc["headless_desktop"])


def main(argv) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command",
                    choices=["start", "focus", "status", "stop", "env", "setup", "check"])
    ap.add_argument("--nested", default=None,
                    help="override config: 1 enables the lane, 0 disables it")
    ap.add_argument("--display", default=None)
    ap.add_argument("--size", default=None)
    ap.add_argument("--timeout", type=float, default=30.0,
                    help="focus: seconds to wait for the game window to appear")
    a = ap.parse_args(argv[1:])
    nc = load_nested_config(a.nested)
    # An explicit --display/--size still wins over config.
    display = a.display or nc["display"]
    size = a.size or nc["size"]

    if a.command == "env":
        return cmd_env(nc)
    if a.command == "setup":
        return cmd_setup(nc)
    if a.command == "start":
        return start(display, size, nc["headless_desktop"])
    if a.command == "check":
        return cmd_check(nc)
    if a.command == "focus":
        # A no-op when the lane is off, so it is safe as an unconditional
        # prerequisite of the on-screen run targets. Keyed on the RESOLVED
        # state, so `--nested 0` is a no-op too rather than an error.
        if not nc["enabled"]:
            return 0
        return focus(display, a.timeout)
    if a.command == "status":
        return status(display)
    return stop(display)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
