"""A desktop for the nested display on a machine with nobody logged in (ADR 272).

The nested display is a window of a desktop, and the desktop has to draw it. One with no
monitor does not: Xwayland then waits a second for every frame, and the game runs at one
frame a second (Research 021). This module starts a GNOME Shell of its own with a virtual
monitor, in a systemd user unit, and says whether the logged-in desktop has a monitor.

It stays up between sessions, and it can stop drawing while it still answers. Each start
therefore asks it to draw first, and replaces it when it does not (ADR 274).

`scripts/nested-display.py` is the only caller. Standard library only, and it presses no key.
"""

import os
import re
import socket
import subprocess
import time
from pathlib import Path

from .frame_probe import count_frames

# Outside the `wingman-r*` and `wingman-<team>*` names that count as a running session.
UNIT = "wingman-desktop"
SOCKET_NAME = "wayland-wingman"
# Larger than the nested display, so its whole window fits.
MONITOR = (2560, 1440)
START_WAIT_S = 20.0
# A desktop that draws needs 0.2 s for this many frames, and one that had stopped drew two in
# 8 s (Anomaly 034).
FRAMES_WANTED, FRAMES_WITHIN_S = 10, 3.0
DRAW_TRIES = 3                  # of a desktop that has only just started

# The logged-in desktop's own, which would put the new shell on it instead of apart from it.
_DESKTOP_VARS = "DISPLAY WAYLAND_DISPLAY XAUTHORITY DBUS_SESSION_BUS_ADDRESS"

NO_MONITOR = ("its desktop has no monitor, so the game would run at one frame a second: set "
              "nested.headless_desktop in its config.local.yaml, or log in at the machine "
              "(Job Aid 015, Part D)")
NO_DESKTOP = ("nobody is logged in to its desktop, and nested.headless_desktop is off in its "
              "config.local.yaml (Job Aid 015, Part D)")


class DesktopError(RuntimeError):
    """The headless desktop did not start; the message says what to look at."""


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(base) / UNIT


def socket_path() -> str:
    """What WAYLAND_DISPLAY must be for a window to open on the headless desktop."""
    return str(runtime_dir() / SOCKET_NAME)


def start_command() -> "list[str]":
    """systemd-run for the desktop. It has a runtime folder and a message bus of its own, so
    a desktop somebody is logged in to is not touched. The bus starts a document portal that
    mounts `doc` in that folder, and a dead mount would stop systemd from removing it."""
    folder = runtime_dir()
    width, height = MONITOR
    return ["systemd-run", "--user", "--quiet", "--collect", f"--unit={UNIT}",
            "--property=Restart=on-failure", "--property=RestartSec=2",
            f"--property=RuntimeDirectory={UNIT}", "--property=RuntimeDirectoryMode=0700",
            f"--property=UnsetEnvironment={_DESKTOP_VARS}",
            f"--property=ExecStopPost=-/usr/bin/fusermount3 -uz {folder}/doc",
            f"--setenv=XDG_RUNTIME_DIR={folder}", "--setenv=GSETTINGS_BACKEND=memory",
            "dbus-run-session", "--", "gnome-shell", "--headless", "--no-x11",
            "--virtual-monitor", f"{width}x{height}", "--wayland-display", SOCKET_NAME]


def answers(path: str) -> bool:
    """True when a compositor accepts connections on `path`. A socket file can outlive one."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(2.0)
        try:
            sock.connect(path)
        except OSError:
            return False
    return True


def draws(path: str) -> bool:
    """False when the desktop on `path` answers but does not draw. One that cannot be asked
    counts as drawing: that is no reason to refuse it."""
    frames = count_frames(path, FRAMES_WANTED, FRAMES_WITHIN_S)
    return frames is None or frames >= FRAMES_WANTED


def _stop(runner) -> None:
    try:
        runner(["systemctl", "--user", "stop", UNIT], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DesktopError(f"the headless desktop no longer draws and could not be stopped: "
                           f"{exc}") from exc


def ensure_running(*, runner=subprocess.run, up=answers, drawing=draws, sleep=time.sleep,
                   wait_s: float = START_WAIT_S) -> str:
    """Start the headless desktop unless one is up that draws, and return its socket's path.
    One that no longer draws is stopped first, with whatever is still open on it."""
    path = socket_path()
    if up(path):
        if drawing(path):
            return path
        print("the headless desktop answers but no longer draws - starting a fresh one (ADR 274)",
              flush=True)
        _stop(runner)
    try:
        proc = runner(start_command(), capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DesktopError(f"the headless desktop could not be started: {exc}") from exc
    # A failure can mean that the unit is already there and still coming up, so wait anyway.
    for _ in range(int(wait_s / 0.5)):
        if up(path):
            if any(drawing(path) for _try in range(DRAW_TRIES)):
                return path
            raise DesktopError("a fresh headless desktop answers but does not draw, so the game "
                               f"would run at one frame a second: see journalctl --user -u {UNIT}")
        sleep(0.5)
    said = f" ({proc.stderr.strip()})" if proc.stderr and proc.stderr.strip() else ""
    raise DesktopError(f"the headless desktop did not answer within {wait_s:.0f} s{said}: "
                       f"see journalctl --user -u {UNIT}")


def ensure_authority_file(environ=None) -> None:
    """python-xlib cannot open any display when no authority file exists, and it is a login
    that makes one. The nested display asks for no cookie, so an empty file will do
    (measured 2026-12-26)."""
    environ = os.environ if environ is None else environ
    if environ.get("XAUTHORITY"):
        return
    path = Path(environ.get("HOME") or Path.home()) / ".Xauthority"
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        pass
    except OSError as exc:
        raise DesktopError(f"no X authority file, and {path} could not be made: {exc}") from exc


def has_monitor(runner=subprocess.run) -> "bool | None":
    """Whether the logged-in GNOME desktop has a monitor. None when it does not say, which is
    no reason to refuse: another desktop, or no message bus."""
    ask = ["gdbus", "call", "--session", "--timeout", "5",
           "--dest", "org.gnome.Mutter.DisplayConfig",
           "--object-path", "/org/gnome/Mutter/DisplayConfig",
           "--method", "org.gnome.Mutter.DisplayConfig.GetCurrentState"]
    try:
        proc = runner(ask, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    # (serial, monitors, ...): an empty list of monitors is printed with its type before it.
    monitors = re.match(r"\(uint32 \d+, (?:@\S+ )?\[(.)", proc.stdout or "")
    if proc.returncode != 0 or monitors is None:
        return None
    return monitors.group(1) != "]"


def trouble(headless: bool, environ=None, monitor=has_monitor) -> "str | None":
    """Why the nested display cannot be drawn on this machine now, or None."""
    if headless:
        return None                  # started when it is needed
    environ = os.environ if environ is None else environ
    if not environ.get("WAYLAND_DISPLAY"):
        return NO_DESKTOP
    return NO_MONITOR if monitor() is False else None
