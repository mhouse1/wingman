"""Nested display lane helper (scripts/nested-display.py, ADR 099).

The X access cannot be tested here — there is no nested display in CI — so what
is under test is the logic that decides *which* window to focus, the idempotence
that makes `start` safe as a Makefile prerequisite on every run, and the
refusal that keeps a misconfigured environment from producing a silently
useless server.
"""

import importlib.util
import sys
import unittest.mock as mock
from pathlib import Path

import pytest

import wingman.headless_desktop as headless_desktop
import wingman.move_game_window as game_window
import wingman.focus_guard as focus_guard

_spec = importlib.util.spec_from_file_location(
    "nested_display", Path(__file__).parent.parent / "scripts" / "nested-display.py")
nd = importlib.util.module_from_spec(_spec)
sys.modules["nested_display"] = nd
_spec.loader.exec_module(nd)

SESSION = {4242, 4243}


@pytest.fixture(autouse=True)
def _no_real_desktop(monkeypatch):
    """No test asks this machine's own desktop for its monitors, or starts one."""
    def refuse(*_a, **_k):
        raise AssertionError("a test reached the real desktop")
    monkeypatch.setattr(headless_desktop, "has_monitor", lambda *_a, **_k: True)
    monkeypatch.setattr(headless_desktop, "ensure_running", refuse)
    monkeypatch.setattr(headless_desktop, "draws", refuse)
    monkeypatch.setattr(headless_desktop, "ensure_authority_file", lambda *_a: None)


class _FakeProp:
    def __init__(self, pid):
        self.value = [pid]


class _FakeGeom:
    def __init__(self, w, h):
        self.width, self.height = w, h


class _FakeWindow:
    """Minimal python-xlib window stand-in."""

    def __init__(self, wid, pid, w, h, name=None, raises=False):
        self.id = wid
        self._pid = pid
        self._geom = _FakeGeom(w, h)
        self._name = name
        self._raises = raises

    def get_full_property(self, *_a, **_k):
        if self._raises:
            raise RuntimeError("no property")
        return _FakeProp(self._pid) if self._pid is not None else None

    def get_geometry(self):
        return self._geom

    def get_wm_name(self):
        return self._name


def _display_with(windows):
    d = mock.MagicMock()
    d.intern_atom.return_value = 42
    d.screen.return_value.root.query_tree.return_value.children = windows
    return d


# --- which window gets the focus ---------------------------------------------

def test_the_virtual_desktop_wins_over_helper_windows():
    """Wine maps a 1x1 "Default IME" window and a small tool window alongside
    the virtual desktop. Focus must land on the desktop, not on a helper — the
    game reads keys from the desktop window."""
    ime = _FakeWindow(0x2A00002, 4242, 1, 1, "Default IME")
    tool = _FakeWindow(0x2A00001, 4242, 119, 34)
    desktop = _FakeWindow(0x400004, 4242, 1920, 1200, "Wine Desktop")
    got = nd._game_windows(_display_with([ime, tool, desktop]), SESSION)
    assert [w.id for w in got] == [0x400004, 0x2A00001, 0x2A00002]


def test_game_session_windows_uses_live_session_by_default(monkeypatch):
    desktop = _FakeWindow(0x400004, 4242, 1920, 1200, "Wine Desktop")
    monkeypatch.setattr(focus_guard, "game_session_pids", lambda: SESSION)

    assert focus_guard.game_session_windows(_display_with([desktop])) == [desktop]


def test_move_game_window_finds_wine_desktop_by_session_pid(monkeypatch):
    desktop = _FakeWindow(0x400004, 4242, 1920, 1200, "Wine Desktop")
    display = _display_with([desktop])
    monkeypatch.setattr(game_window, "_connect", lambda: display)
    monkeypatch.setattr(game_window, "game_session_pids", lambda: SESSION)

    assert game_window._find_game_window_id() == ("0x400004", "Wine Desktop")
    display.close.assert_called_once()


def test_windows_outside_the_game_session_are_ignored():
    """ADR 098 D2: identity is the Wine session, never the title. A window
    titled like the game but owned by another process is not the game."""
    impostor = _FakeWindow(0x900001, 999999, 1920, 1200, "Wine Desktop")
    assert nd._game_windows(_display_with([impostor]), SESSION) == []


def test_a_window_with_no_pid_property_is_ignored():
    assert nd._game_windows(_display_with([_FakeWindow(0x1, None, 800, 600)]), SESSION) == []


def test_a_window_that_raises_does_not_take_the_scan_down():
    good = _FakeWindow(0x400004, 4243, 1920, 1200, "Wine Desktop")
    bad = _FakeWindow(0x2, 4242, 100, 100, raises=True)
    assert [w.id for w in nd._game_windows(_display_with([bad, good]), SESSION)] == [0x400004]


def test_an_unreadable_window_tree_returns_empty_rather_than_raising():
    d = mock.MagicMock()
    d.intern_atom.return_value = 42
    d.screen.return_value.root.query_tree.side_effect = RuntimeError("no tree")
    assert nd._game_windows(d, SESSION) == []


# --- start is idempotent, and refuses the one env that cannot work ------------

def test_start_leaves_an_idle_running_display_alone():
    """Safe as a Makefile prerequisite: a second `make r` must not spawn a
    second server on the same display when nothing is using the existing one.

    ADR 119 moved the seam from `display_is_up` to `probe_display`, which
    distinguishes a wedged server from an absent one. The guarantee is
    unchanged; only the function that decides it moved.
    """
    with mock.patch.object(nd, "probe_display", return_value="up"), \
         mock.patch("wingman.game_shutdown.find_game_pids", return_value=[]), \
         mock.patch("wingman.game_shutdown.find_nested_display_pids", return_value=[4242]), \
         mock.patch("subprocess.Popen") as popen:
        assert nd.start(":3", "1920x1200") == 0
    popen.assert_not_called()


def test_start_refuses_to_reuse_a_server_that_is_not_the_nested_xwayland(capsys):
    """2026-10-25, twice: a pytest Xvfb left on :3 answered, no game
    was attached, and `make r2` reused it. The game could not start on it and
    wingman captured an all-black frame for the whole session."""
    with mock.patch.object(nd, "probe_display", return_value="up"), \
         mock.patch("wingman.game_shutdown.find_game_pids", return_value=[]), \
         mock.patch("wingman.game_shutdown.find_nested_display_pids", return_value=[]), \
         mock.patch.object(nd, "_x_socket_owner_pids", return_value=[2142480]), \
         mock.patch.object(nd, "_describe_pids", return_value="Xvfb pid 2142480"), \
         mock.patch("subprocess.Popen") as popen:
        assert nd.start(":3", "1920x1200") == 1
    popen.assert_not_called()
    assert "Xvfb pid 2142480" in capsys.readouterr().err


def test_the_socket_owner_is_found_by_its_listening_inode(tmp_path):
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    (proc / "net" / "unix").write_text(
        "Num RefCount Protocol Flags Type St Inode Path\n"
        "0000: 00000002 00000000 00010000 0001 01 111 @/tmp/.X11-unix/X3\n"
        "0000: 00000002 00000000 00010000 0001 01 222 /tmp/.X11-unix/X30\n")
    for pid, target in ((500, "socket:[111]"), (600, "socket:[222]"), (700, "/dev/null")):
        (proc / str(pid) / "fd").mkdir(parents=True)
        (proc / str(pid) / "fd" / "3").symlink_to(target)
        (proc / str(pid) / "comm").write_text("Xvfb\n")
    assert nd._x_socket_owner_pids(":3", proc=str(proc)) == [500]
    assert nd._describe_pids([500], proc=str(proc)) == "Xvfb pid 500"


def test_start_restarts_a_display_with_a_game_still_attached():
    """2026-09-13, 7 min (wingman.log): a display left up by STANDBY (or
    a Ctrl-C that deliberately 'leaves everything up') still had a live
    MetalStorm attached when a fresh `make rd` began. launch-game kills and
    relaunches the game into the SAME, unrestarted Xwayland regardless — that
    combination left hotkey observation dead for the whole session: matchmaking
    stalled with 'Good Luck' never detected, and neither backspace nor 'z' was
    ever even observed as pressed, forcing a Ctrl-C. The old idempotent-always
    behaviour must not reuse a display with a game still on it — both must be
    torn down, game first, and restarted fresh."""
    calls = []
    with mock.patch.object(nd, "probe_display", return_value="up"), \
         mock.patch("wingman.game_shutdown.find_game_pids", return_value=[9999]), \
         mock.patch("wingman.game_shutdown.find_nested_display_pids", return_value=[]), \
         mock.patch("wingman.game_shutdown.close_game",
                    side_effect=lambda *a, **k: calls.append("close_game")), \
         mock.patch("wingman.game_shutdown.close_nested_display",
                    side_effect=lambda *a, **k: calls.append("close_nested_display")), \
         mock.patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-0"}), \
         mock.patch("subprocess.Popen") as popen, \
         mock.patch.object(nd, "display_is_up", return_value=True), \
         mock.patch("time.sleep"):
        assert nd.start(":3", "1920x1200") == 0
    assert calls == ["close_game", "close_nested_display"], \
        "the game must be closed before the display it depends on (ADR 099 ordering)"
    popen.assert_called_once()


def test_start_reports_failure_when_the_stale_teardown_raises():
    """close_game/close_nested_display are documented never to raise, but
    start() must still fail loudly rather than plough on into spawning a
    second server if that contract is ever broken."""
    with mock.patch.object(nd, "probe_display", return_value="up"), \
         mock.patch("wingman.game_shutdown.find_game_pids", return_value=[9999]), \
         mock.patch("wingman.game_shutdown.close_game",
                    side_effect=RuntimeError("boom")), \
         mock.patch("subprocess.Popen") as popen:
        assert nd.start(":3", "1920x1200") == 1
    popen.assert_not_called()


def test_start_refuses_a_wedged_display_instead_of_starting_a_second_one():
    """ADR 119. A server that accepts connections without answering cannot be
    used AND cannot be replaced by starting another on the same display.
    Measured 2026-09-05: this state hung `make rd` indefinitely with no
    output. Fail fast and non-zero instead."""
    with mock.patch.object(nd, "probe_display", return_value="wedged"), \
         mock.patch("subprocess.Popen") as popen:
        assert nd.start(":3", "1920x1200") == 1
    popen.assert_not_called()


def test_start_refuses_when_there_is_no_host_compositor():
    """Xwayland is itself a Wayland client. Under the game's own env — which
    strips WAYLAND_DISPLAY so Wine cannot pick winewayland.drv and bypass the
    nested display — it has nothing to attach to. Better to say so than to
    spawn a server that never comes up."""
    with mock.patch.object(nd, "probe_display", return_value="down"), \
         mock.patch.dict("os.environ", {}, clear=True), \
         mock.patch("subprocess.Popen") as popen:
        assert nd.start(":3", "1920x1200") == 1
    popen.assert_not_called()


def test_start_reports_failure_when_the_server_never_answers():
    with mock.patch.object(nd, "probe_display", return_value="down"), \
         mock.patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-0"}), \
         mock.patch("subprocess.Popen"), \
         mock.patch("time.sleep"):
        assert nd.start(":3", "1920x1200") == 1


def test_start_survives_xwayland_missing_from_path():
    with mock.patch.object(nd, "probe_display", return_value="down"), \
         mock.patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-0"}), \
         mock.patch("subprocess.Popen", side_effect=FileNotFoundError):
        assert nd.start(":3", "1920x1200") == 1


# --- ADR 272: a desktop that draws, or a refusal ------------------------------

def test_start_refuses_a_desktop_with_no_monitor(monkeypatch, capsys):
    """2026-12-26: five rounds at two frames a second on a remote login nobody had open."""
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(headless_desktop, "has_monitor", lambda *_a: False)
    with mock.patch.object(nd, "probe_display") as probe, mock.patch("subprocess.Popen") as popen:
        assert nd.start(":3", "1920x1200") == 1
    probe.assert_not_called()                    # an idle server on it is refused as well
    popen.assert_not_called()
    assert "no monitor" in capsys.readouterr().err


@pytest.mark.parametrize("answer", [True, None])
def test_start_goes_on_when_there_is_a_monitor_or_no_answer(monkeypatch, answer):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(headless_desktop, "has_monitor", lambda *_a: answer)
    with mock.patch.object(nd, "probe_display", return_value="down"), \
         mock.patch.object(nd, "display_is_up", return_value=True), \
         mock.patch.object(nd.os.path, "exists", return_value=False), \
         mock.patch("subprocess.Popen") as popen, mock.patch("time.sleep"):
        assert nd.start(":3", "1920x1200") == 0
    assert popen.call_args.kwargs["env"]["WAYLAND_DISPLAY"] == "wayland-0"


def test_the_headless_desktop_hosts_the_server_with_nobody_logged_in(monkeypatch):
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(headless_desktop, "ensure_running", lambda: "/run/x/wayland-wingman")
    with mock.patch.object(nd, "probe_display", return_value="down"), \
         mock.patch.object(nd, "display_is_up", return_value=True), \
         mock.patch.object(nd, "host_output_size", return_value=(1920, 1080)), \
         mock.patch.object(nd.os.path, "exists", return_value=False), \
         mock.patch("subprocess.Popen") as popen, mock.patch("time.sleep"):
        assert nd.start(":3", "1920x1200", True) == 0
    assert popen.call_args.kwargs["env"]["WAYLAND_DISPLAY"] == "/run/x/wayland-wingman"
    # Neither the panel's -fullscreen nor a title bar, whose GTK waits for a login's portal.
    assert popen.call_args.args[0] == ["Xwayland", ":3", "-geometry", "1920x1200"]


def test_a_headless_desktop_that_does_not_start_stops_the_launch(monkeypatch, capsys):
    def fail():
        raise headless_desktop.DesktopError("no answer")
    monkeypatch.setattr(headless_desktop, "ensure_running", fail)
    with mock.patch.object(nd, "probe_display", return_value="down"), \
         mock.patch("subprocess.Popen") as popen:
        assert nd.start(":3", "1920x1200", True) == 1
    popen.assert_not_called()
    assert "no answer" in capsys.readouterr().err


@pytest.mark.parametrize("on_it, draws, closed", [(True, True, 0), (False, True, 1),
                                                  (True, False, 1)])
def test_an_idle_server_is_kept_only_on_a_headless_desktop_that_draws(monkeypatch, on_it, draws,
                                                                      closed):
    monkeypatch.setattr(headless_desktop, "draws", lambda _path: draws)
    monkeypatch.setattr(headless_desktop, "ensure_running", lambda: "/run/x/wayland-wingman")
    with mock.patch.object(nd, "probe_display", return_value="up"), \
         mock.patch("wingman.game_shutdown.find_game_pids", return_value=[]), \
         mock.patch("wingman.game_shutdown.find_nested_display_pids", return_value=[7]), \
         mock.patch("wingman.game_shutdown.close_game"), \
         mock.patch("wingman.game_shutdown.close_nested_display") as close, \
         mock.patch.object(nd, "_on_desktop", return_value=on_it), \
         mock.patch.object(nd, "display_is_up", return_value=True), \
         mock.patch.object(nd.os.path, "exists", return_value=False), \
         mock.patch("subprocess.Popen") as popen, mock.patch("time.sleep"):
        assert nd.start(":3", "1920x1200", True) == 0
    assert close.call_count == popen.call_count == closed


def test_a_servers_desktop_is_read_from_its_environment(tmp_path):
    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "environ").write_bytes(b"A=1\0WAYLAND_DISPLAY=/run/x/w\0B=2\0")
    assert nd._on_desktop(7, "/run/x/w", str(tmp_path))
    assert not nd._on_desktop(7, "/run/x", str(tmp_path))
    assert not nd._on_desktop(8, "/run/x/w", str(tmp_path))


def test_check_prints_a_refusal_the_team_check_reads(monkeypatch, capsys):
    monkeypatch.setattr(headless_desktop, "trouble", lambda headless: None if headless else "why")
    assert nd.cmd_check({"enabled": True, "headless_desktop": False}) == 1
    assert capsys.readouterr().out == "refuse why\n"
    assert nd.cmd_check({"enabled": True, "headless_desktop": True}) == 0
    assert nd.cmd_check({"enabled": False, "headless_desktop": False}) == 0
    assert capsys.readouterr().out == ""


# --- a snap terminal's toolkit must not reach Xwayland -----------------------

_SNAP_TERMINAL_ENV = {
    "WAYLAND_DISPLAY": "wayland-0",
    "GSETTINGS_SCHEMA_DIR": "/home/op/snap/code/271/.local/share/glib-2.0/schemas",
    "GTK_PATH": "/snap/code/271/usr/lib/x86_64-linux-gnu/gtk-3.0",
    "GIO_MODULE_DIR": "/home/op/snap/code/common/.cache/gio-modules",
    "XDG_DATA_DIRS": "/snap/code/271/usr/share:/usr/share",
    "XDG_DATA_DIRS_VSCODE_SNAP_ORIG": "/usr/share/ubuntu:/usr/share",
    "XDG_CONFIG_DIRS": "/snap/code/271/etc/xdg",
    "XDG_CONFIG_DIRS_VSCODE_SNAP_ORIG": "",
}


def test_snap_toolkit_overrides_are_undone():
    """2026-10-15: the code snap refresh shipped GSettings schemas that GTK
    could not read, and Xwayland -decorate aborted before :3 answered."""
    env = nd.host_session_env(_SNAP_TERMINAL_ENV)
    assert "GSETTINGS_SCHEMA_DIR" not in env
    assert "GTK_PATH" not in env
    assert "GIO_MODULE_DIR" not in env
    assert env["XDG_DATA_DIRS"] == "/usr/share/ubuntu:/usr/share"
    assert env["WAYLAND_DISPLAY"] == "wayland-0"
    assert not any(k.endswith("_VSCODE_SNAP_ORIG") for k in env)


def test_snap_entries_in_a_saved_path_list_are_dropped():
    """2026-11-06: the snap refresh to rev 276 restarted the editor inside rev
    271's environment, so the saved XDG_DATA_DIRS led with rev 271's schema
    directories and Xwayland aborted on the missing font-antialiasing key."""
    env = nd.host_session_env({
        "XDG_DATA_DIRS": "/snap/code/276/usr/share:/usr/share",
        "XDG_DATA_DIRS_VSCODE_SNAP_ORIG": (
            "/home/op/snap/code/271/.local/share:/home/op/snap/code/271:"
            "/snap/code/271/usr/share:/usr/share/ubuntu:/usr/share/:"
            "/var/lib/snapd/desktop"),
        "XDG_CONFIG_DIRS": "/snap/code/276/etc/xdg",
    })
    assert env["XDG_DATA_DIRS"] == (
        "/usr/share/ubuntu:/usr/share/:/var/lib/snapd/desktop")
    assert "XDG_CONFIG_DIRS" not in env


def test_an_empty_saved_value_means_the_variable_was_unset():
    assert "XDG_CONFIG_DIRS" not in nd.host_session_env(_SNAP_TERMINAL_ENV)


def test_a_toolkit_variable_outside_a_snap_is_left_alone():
    env = nd.host_session_env({"GSETTINGS_SCHEMA_DIR": "/opt/schemas"})
    assert env["GSETTINGS_SCHEMA_DIR"] == "/opt/schemas"


def test_start_spawns_xwayland_without_the_snap_toolkit():
    with mock.patch.object(nd, "probe_display", return_value="down"), \
         mock.patch.dict("os.environ", _SNAP_TERMINAL_ENV, clear=True), \
         mock.patch.object(nd, "display_is_up", return_value=True), \
         mock.patch.object(nd, "host_output_size", return_value=None), \
         mock.patch("os.path.exists", return_value=False), \
         mock.patch("builtins.open", mock.mock_open()), \
         mock.patch("subprocess.Popen") as popen, \
         mock.patch("time.sleep"):
        assert nd.start(":3", "1920x1200") == 0
    env = popen.call_args.kwargs["env"]
    assert "GSETTINGS_SCHEMA_DIR" not in env
    assert env["WAYLAND_DISPLAY"] == "wayland-0"


# --- focus reports rather than hangs -----------------------------------------

def test_focus_fails_cleanly_when_the_display_is_down():
    with mock.patch.object(nd, "probe_display", return_value="down"):
        assert nd.focus(":3", timeout=0.0) == 1


# --- config is the source of truth (ADR 099) ---------------------------------

def _cfg(tmp_path, body):
    p = tmp_path / "config.yaml"
    p.write_text(body)
    return str(p)


def test_config_drives_the_lane(tmp_path):
    with mock.patch.object(nd, "CONFIG_PATH",
                           _cfg(tmp_path, "nested:\n  enabled: true\n  display: ':7'\n  size: '800x600'\n")):
        nc = nd.load_nested_config()
    assert nc == {"enabled": True, "display": ":7", "size": "800x600",
                  "headless_desktop": False}


def test_a_machines_own_file_goes_over_the_shipped_one(tmp_path):
    """A live run merges config.local.yaml, so the lane must read it too (ADR 272)."""
    config = _cfg(tmp_path, "nested:\n  enabled: true\n  headless_desktop: false\n")
    (tmp_path / "config.local.yaml").write_text("nested:\n  headless_desktop: true\n")
    with mock.patch.object(nd, "CONFIG_PATH", config):
        nc = nd.load_nested_config()
    assert nc["headless_desktop"] is True and nc["enabled"] is True


def test_override_forces_the_lane_off():
    """`make r NESTED=0` must escape a global config flag — otherwise two
    simultaneous accounts are forced into the same lane."""
    with mock.patch.object(nd, "read_overlay", return_value={}):
        with mock.patch("builtins.open", mock.mock_open(
                read_data="nested:\n  enabled: true\n")):
            assert nd.load_nested_config("0")["enabled"] is False
            assert nd.load_nested_config("1")["enabled"] is True
            # An empty override (make invoked without NESTED=) keeps config.
            assert nd.load_nested_config("")["enabled"] is True


def test_a_missing_or_broken_config_disables_the_lane(tmp_path):
    """Failing closed matters: a half-applied lane would capture the nested
    display while injecting into the operator's, which is the ADR 098
    corruption reintroduced."""
    with mock.patch.object(nd, "CONFIG_PATH", str(tmp_path / "nope.yaml")):
        assert nd.load_nested_config()["enabled"] is False
    with mock.patch.object(nd, "CONFIG_PATH", _cfg(tmp_path, "{{{ not yaml")):
        assert nd.load_nested_config()["enabled"] is False


# --- the Makefile contract ---------------------------------------------------

def test_env_prints_nothing_when_the_lane_is_off(capsys):
    assert nd.cmd_env({"enabled": False, "display": ":3", "size": "x"}) == 0
    assert capsys.readouterr().out == ""


def test_env_strips_wayland_display_so_wine_cannot_bypass_the_lane(capsys):
    assert nd.cmd_env({"enabled": True, "display": ":3", "size": "x"}) == 0
    out = capsys.readouterr().out.strip()
    assert out == "env -u WAYLAND_DISPLAY DISPLAY=:3"


def test_setup_is_a_no_op_when_the_lane_is_off():
    with mock.patch.object(nd, "start") as start:
        assert nd.cmd_setup({"enabled": False, "display": ":3", "size": "x"}) == 0
    start.assert_not_called()


# --- ADR 104 rev 2: placement is chosen from the host, not hardcoded ----------

def test_a_desktop_larger_than_the_framebuffer_stays_windowed():
    """VEDA: a 3840x1600 desktop has room to put the nested window beside the
    operator's work. Going fullscreen there covers the screen they are using,
    which is the thing ADR 099 exists to prevent."""
    assert nd.should_fullscreen("1920x1200", (3840, 1600)) is False


def test_a_panel_no_bigger_than_the_framebuffer_goes_fullscreen():
    """Impulse: a 1920x1080 laptop panel has no room. Left to the compositor's
    default placement the window floated and was visibly cut off (2026-09-01)."""
    assert nd.should_fullscreen("1920x1200", (1920, 1080)) is True


def test_an_exact_match_goes_fullscreen():
    assert nd.should_fullscreen("1920x1200", (1920, 1200)) is True


def test_a_host_wider_but_shorter_is_not_fullscreen():
    """Both axes must fit. An ultrawide that is shorter than the framebuffer
    still has horizontal room for a window."""
    assert nd.should_fullscreen("1920x1200", (3440, 1080)) is False


def test_an_unknown_host_never_goes_fullscreen():
    """The costs are asymmetric: a missed fullscreen is a mispositioned window
    on a machine nobody is watching; a wrong fullscreen takes over the screen of
    someone who is working."""
    assert nd.should_fullscreen("1920x1200", None) is False


def test_an_unparseable_geometry_never_goes_fullscreen():
    for size in ("", "banana", "1920", "1920x", "1920X1200"):
        assert nd.should_fullscreen(size, (800, 600)) is False, size


def test_the_host_size_comes_from_a_connected_output(tmp_path):
    """sysfs rather than X: this runs from a make recipe that has no XAUTHORITY,
    where querying the operator's display fails outright."""
    for name, status, modes in (("card1-DP-1", "connected", "3840x1600\n2560x1440\n"),
                                ("card1-HDMI-A-1", "disconnected", "1920x1080\n")):
        d = tmp_path / name
        d.mkdir()
        (d / "status").write_text(status)
        (d / "modes").write_text(modes)
    with mock.patch.object(nd, "glob") as g:
        g.glob.return_value = [str(tmp_path / "card1-DP-1" / "modes"),
                               str(tmp_path / "card1-HDMI-A-1" / "modes")]
        assert nd.host_output_size() == (3840, 1600)


def test_the_largest_connected_output_wins(tmp_path):
    """A docked laptop: the question is whether ANY screen has room, and the
    external monitor is the one that does."""
    for name, modes in (("card1-eDP-1", "1920x1080\n"), ("card1-DP-1", "3840x2160\n")):
        d = tmp_path / name
        d.mkdir()
        (d / "status").write_text("connected")
        (d / "modes").write_text(modes)
    with mock.patch.object(nd, "glob") as g:
        g.glob.return_value = [str(tmp_path / n / "modes")
                               for n in ("card1-eDP-1", "card1-DP-1")]
        assert nd.host_output_size() == (3840, 2160)


def test_unreadable_sysfs_reports_unknown_rather_than_raising():
    with mock.patch.object(nd, "glob") as g:
        g.glob.return_value = ["/nonexistent/card9-DP-9/modes"]
        assert nd.host_output_size() is None


# --- the capture lane must launch the game where it is watching ---------------

def _makefile():
    from pathlib import Path
    return Path(__file__).parent.parent.joinpath("Makefile").read_text()


def test_the_capture_lane_launches_the_game_on_the_real_display():
    """wingman.main disables the nested lane for --capture-path-config, because
    that lane grabs the monitor through PipeWire. The Makefile has to agree:
    launching the game into :3 while wingman looks at :0 produced

        PipeWireBackend: game window not found in 3840x1600 frame

    on every cycle of a whole run (2026-09-02), with all nine PATH1 screenshots
    left uncaptured. NESTED=0 makes nested-setup and nested-focus no-ops and
    empties NESTED_ENV, so all four launch deps agree with wingman."""
    mk = _makefile()
    assert "newpaths: NESTED := 0" in mk, \
        "the capture lane must pin the game to the real display"
    body = mk.split("newpaths: NESTED := 0")[1]
    assert body.lstrip().startswith("newpaths: $(GAME_LAUNCH_DEPS)"), \
        "the override must sit immediately before the target it applies to"


def test_the_nested_lane_is_still_the_default_for_ordinary_runs():
    """Only the real-screen lane opts out. `make r` keeps the ADR 099 default,
    which is what lets the operator use the machine."""
    mk = _makefile()
    assert "\ng: $(GAME_LAUNCH_DEPS)\n" in mk
    recipe = mk.split("\nr:\n", 1)[1].split("\n\n", 1)[0]
    assert "$(CYCLE_MAKE) --no-print-directory $(GAME_LAUNCH_DEPS)" in recipe    # ADR 273
    assert "r: NESTED" not in mk
