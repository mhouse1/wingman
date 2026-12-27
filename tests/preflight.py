#!/usr/bin/env python3
"""Host environment pre-flight check — ADR 047.

Run via: make preflight
Exits 0 if all hard checks pass; exits with the count of failures otherwise.
Warnings do not affect the exit code: on Linux they name what a launch of the game
still lacks, which a machine that only runs the tests does not need (Job Aid 015).
"""

import importlib.metadata
import importlib.util
import os
import shutil
import subprocess
import sys

PASS = "PASS"
FAIL = "FAIL"
WARN = "WARN"


def _line(status, name, detail):
    return status, f"[{status}] {name:<14} {detail}"


def check_python():
    v = sys.version_info
    ver = f"{v.major}.{v.minor}.{v.micro}"
    if v >= (3, 10):
        return _line(PASS, "python", f"{ver} >= 3.10")
    return _line(FAIL, "python", f"{ver} < 3.10  (need >= 3.10; upgrade Python)")


def check_tool(name):
    if not shutil.which(name):
        return _line(FAIL, name, "not found on PATH")
    try:
        raw = subprocess.check_output(
            [name, "--version"], stderr=subprocess.STDOUT, text=True
        ).splitlines()[0].strip()
    except Exception:
        raw = "(version unknown)"
    return _line(PASS, name, raw)


def _pkg_version(import_name, pkg_name=None):
    """Return version string for an importable package, or None."""
    try:
        mod = __import__(import_name)
        ver = getattr(mod, "__version__", None)
        if ver:
            return ver
    except Exception:
        pass
    try:
        return importlib.metadata.version(pkg_name or import_name)
    except Exception:
        return None


def check_package(import_name, label=None, pkg_name=None):
    name = label or import_name
    if importlib.util.find_spec(import_name) is None:
        return _line(FAIL, name, "not importable — run: uv sync")
    ver = _pkg_version(import_name, pkg_name) or "(installed)"
    if import_name == "yaml":
        pyyaml_ver = _pkg_version("yaml", "pyyaml") or ver
        return _line(PASS, name, f"(pyyaml {pyyaml_ver})")
    return _line(PASS, name, ver)


def check_xwd_tools():
    """Check xwd and xwininfo are available on Linux/Wayland (ADR 050)."""
    if sys.platform == "win32":
        return []
    if os.environ.get("XDG_SESSION_TYPE", "").lower() != "wayland":
        return []
    results = []
    for tool, pkg in [("gst-launch-1.0", "gstreamer1.0-tools"), ("xwininfo", "x11-utils")]:
        if not shutil.which(tool):
            results.append(_line(FAIL, tool, f"not found — sudo apt install {pkg}"))
        else:
            results.append(_line(PASS, tool, "(XWayland capture)"))
    return results


def check_gi():
    """Check PyGObject imports from the venv and finds Gst (ADR 154, Linux only).

    Imports rather than only finding the spec: the Ubuntu 26.04 failure was a
    gi package that was found (through the old system_gi_bridge.pth) but built
    for another Python, so it broke on import.
    """
    if sys.platform != "linux":
        return []
    try:
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst  # noqa: F401
    except Exception as e:
        return [_line(FAIL, "gi", f"{type(e).__name__}: {e} — run: make upgrade-linux")]
    return [_line(PASS, "gi", f"{gi.__version__} (Gst 1.0, PipeWire capture)")]


def check_launcher():
    """Check GTK 4 and libadwaita load for the launcher window (Design 024, Linux only). A
    warning: every make target works without the window."""
    if sys.platform != "linux":
        return []
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gtk  # noqa: F401
    except (ImportError, ValueError) as e:
        return [_line(WARN, "launcher", f"{e} — sudo apt install gir1.2-gtk-4.0 gir1.2-adw-1")]
    return [_line(PASS, "launcher", "(GTK 4, libadwaita: make launcher)")]


def check_xvfb():
    """Check Xvfb is on PATH for the make tp gate lanes (ADR 153, Linux only)."""
    if sys.platform != "linux":
        return []
    if not shutil.which("Xvfb"):
        return [_line(FAIL, "Xvfb", "not found — run: make upgrade-linux")]
    return [_line(PASS, "Xvfb", "(gate lanes, ADR 153)")]


def _foreign_architectures():
    try:
        return subprocess.check_output(["dpkg", "--print-foreign-architectures"],
                                       text=True).split()
    except (OSError, subprocess.SubprocessError):
        return []


def check_game_host(environ=None):
    """What `make rN` needs beside Python to launch the game on Linux, each a warning with
    the step of Job Aid 010 that puts it there. The Makefile passes its own UMU_RUN,
    PROTON_ROOT and GAME_EXE, so a check and a launch look in the same place; run without
    them, there is nothing to check."""
    environ = os.environ if environ is None else environ
    umu, proton, game = (environ.get(k) for k in ("UMU_RUN", "PROTON_ROOT", "GAME_EXE"))
    if sys.platform != "linux" or not (umu and proton and game):
        return []
    checks = [
        ("umu-run", os.access(umu, os.X_OK), "launches the game",
         "not installed — Job Aid 010, Step 7"),
        ("proton", os.path.isfile(os.path.join(proton, "toolmanifest.vdf")),
         os.path.basename(proton),
         "no build where the Makefile looks — start the game once in Heroic, or set "
         "PROTON_ROOT (Job Aid 010, Step 4)"),
        ("MetalStorm", os.path.isfile(game), "installed",
         "not installed where the Makefile looks — Job Aid 010, Step 3, or set GAME_EXE"),
        ("i386", "i386" in _foreign_architectures(), "32-bit graphics libraries can install",
         "architecture not enabled — Job Aid 010, Prerequisites"),
        ("Xwayland", shutil.which("Xwayland") is not None, "the nested display (ADR 099)",
         "not found — sudo apt install xwayland"),
        ("rrsync", shutil.which("rrsync") is not None, "a fleet peer's outbox (Job Aid 015)",
         "not found, needed on a fleet peer — sudo apt install rsync"),
    ]
    return [_line(PASS, name, good) if ok else _line(WARN, name, bad)
            for name, ok, good, bad in checks]


def main():
    results = [
        check_python(),
        check_tool("uv"),
        check_tool("make"),
        check_tool("git"),
        check_package("cv2"),
        check_package("easyocr"),
        check_package("mss"),
        check_package("keyboard"),
        check_package("numpy"),
        check_package("yaml", pkg_name="pyyaml"),
        check_package("transitions"),
        check_package("plotly"),
        check_package("pandas"),
        *check_xwd_tools(),
        *check_gi(),
        *check_xvfb(),
        *check_launcher(),
        *check_game_host(),
    ]

    for _, line in results:
        print(line)

    passed  = sum(1 for s, _ in results if s == PASS)
    failed  = sum(1 for s, _ in results if s == FAIL)
    warned  = sum(1 for s, _ in results if s == WARN)
    w_label = f"{warned} warning{'s' if warned != 1 else ''}"

    print()
    print(f"Pre-flight: {passed} passed, {failed} failed, {w_label}.")

    if failed:
        print()
        for s, line in results:
            if s == FAIL:
                print(f"  {line.strip()}")

    sys.exit(failed)


if __name__ == "__main__":
    main()
