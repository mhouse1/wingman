"""The headless desktop for a machine with nobody logged in (ADR 272)."""

import socket
import subprocess

import pytest

from wingman import headless_desktop as hd

# As `gdbus call` printed them on 2026-12-26: a remote login with no client, and a desktop.
NO_MONITORS = ("(uint32 11, @a((ssss)a(siiddada{sv})a{sv}) [], @a(iiduba(ssss)a{sv}) [], "
               "{'layout-mode': <uint32 1>})\n")
ONE_MONITOR = ("(uint32 1, [(('DP-1', 'AAA', 'BBB', 'CCC'), [('1920x1080@60', 1920, 1080, 60.0, "
               "1.0, [1.0], {'is-current': <true>})], {})], [(0, 0, 1.0, uint32 0, true, "
               "[('DP-1', 'AAA', 'BBB', 'CCC')], {})], {})\n")


def _says(stdout, code=0):
    return lambda *_a, **_k: subprocess.CompletedProcess([], code, stdout, "")


@pytest.mark.parametrize("stdout, code, expected", [
    (NO_MONITORS, 0, False), (ONE_MONITOR, 0, True), ("", 1, None), ("nonsense", 0, None)])
def test_the_monitors_are_read_from_mutters_answer(stdout, code, expected):
    assert hd.has_monitor(_says(stdout, code)) is expected


def test_no_answer_is_no_verdict():
    for error in (FileNotFoundError(), subprocess.TimeoutExpired("gdbus", 10)):
        def runner(*_a, _error=error, **_k):
            raise _error
        assert hd.has_monitor(runner) is None


def test_what_is_refused():
    here = {"WAYLAND_DISPLAY": "wayland-0"}
    assert hd.trouble(False, here, lambda: True) is None
    assert hd.trouble(False, here, lambda: None) is None
    assert hd.trouble(False, here, lambda: False) == hd.NO_MONITOR
    assert hd.trouble(False, {}, lambda: True) == hd.NO_DESKTOP
    assert hd.trouble(True, {}, lambda: False) is None


def test_a_running_desktop_that_draws_is_used_again(monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/7")

    def runner(*_a, **_k):
        raise AssertionError("started a second one")
    assert hd.ensure_running(runner=runner, up=lambda _p: True, drawing=lambda _p: True) == \
        "/run/user/7/wingman-desktop/wayland-wingman"


def test_it_starts_in_a_unit_apart_from_the_logged_in_desktop(monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/7")
    calls, states = [], iter([False, False, True])

    def runner(cmd, **_k):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    hd.ensure_running(runner=runner, up=lambda _p: next(states), drawing=lambda _p: True,
                      sleep=lambda _s: None)
    (cmd,) = calls
    assert "--unit=wingman-desktop" in cmd and "--property=Restart=on-failure" in cmd
    assert "--setenv=XDG_RUNTIME_DIR=/run/user/7/wingman-desktop" in cmd
    unset = next(arg for arg in cmd if "UnsetEnvironment" in arg)
    assert "WAYLAND_DISPLAY" in unset and "DBUS_SESSION_BUS_ADDRESS" in unset
    assert "--property=ExecStopPost=-/usr/bin/fusermount3 -uz /run/user/7/wingman-desktop/doc" in cmd
    assert cmd[cmd.index("--virtual-monitor") + 1] == "2560x1440"


def test_a_desktop_that_no_longer_draws_is_replaced(capsys):
    """2026-12-26 17:42 (Anomaly 034): it answered on its socket and drew nothing, and four
    sessions ran at one frame a second."""
    calls, drawing = [], iter([False, False, True])       # the old one, then the fresh one

    def runner(cmd, **_k):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    path = hd.ensure_running(runner=runner, up=lambda _p: True, drawing=lambda _p: next(drawing),
                             sleep=lambda _s: None)
    assert path == hd.socket_path()
    assert calls == [["systemctl", "--user", "stop", hd.UNIT], hd.start_command()]
    assert "no longer draws" in capsys.readouterr().out


def test_a_fresh_desktop_that_does_not_draw_stops_the_start():
    with pytest.raises(hd.DesktopError, match="does not draw"):
        hd.ensure_running(runner=_says(""), up=lambda _p: True, drawing=lambda _p: False,
                          sleep=lambda _s: None)

    def cannot_stop(*_a, **_k):
        raise subprocess.TimeoutExpired("systemctl", 30)
    with pytest.raises(hd.DesktopError, match="could not be stopped"):
        hd.ensure_running(runner=cannot_stop, up=lambda _p: True, drawing=lambda _p: False)


@pytest.mark.parametrize("frames, draws", [(10, True), (2, False), (0, False), (None, True)])
def test_one_that_cannot_be_asked_counts_as_drawing(monkeypatch, frames, draws):
    monkeypatch.setattr(hd, "count_frames", lambda *_a: frames)
    assert hd.draws("/run/x") is draws


def test_a_desktop_that_never_answers_says_where_to_look():
    runner = _says("", 1)
    with pytest.raises(hd.DesktopError, match="journalctl --user -u wingman-desktop"):
        hd.ensure_running(runner=runner, up=lambda _p: False, sleep=lambda _s: None)
    with pytest.raises(hd.DesktopError, match="could not be started"):
        hd.ensure_running(runner=lambda *_a, **_k: (_ for _ in ()).throw(FileNotFoundError("x")),
                          up=lambda _p: False)


def test_an_authority_file_is_made_only_when_there_is_none(tmp_path):
    home, path = {"HOME": str(tmp_path)}, tmp_path / ".Xauthority"
    hd.ensure_authority_file({**home, "XAUTHORITY": "/run/x/auth"})
    assert not path.exists()
    hd.ensure_authority_file(home)
    assert path.read_bytes() == b"" and path.stat().st_mode & 0o777 == 0o600
    path.write_bytes(b"cookie")
    hd.ensure_authority_file(home)
    assert path.read_bytes() == b"cookie"
    with pytest.raises(hd.DesktopError):
        hd.ensure_authority_file({"HOME": str(tmp_path / "missing")})


def test_a_socket_file_nobody_listens_on_does_not_count(tmp_path):
    path = str(tmp_path / "s")
    assert not hd.answers(path)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(path)
        server.listen(1)
        assert hd.answers(path)
    assert not hd.answers(path)


def test_its_unit_does_not_count_as_a_session():
    """A session's check lists `wingman-r*` and `wingman-<team>*` units."""
    from fnmatch import fnmatch
    from wingman.machine_state import TEAM_TARGETS
    assert not any(fnmatch(f"{hd.UNIT}.service", f"wingman-{t}*.service")
                   for t in ("r", *TEAM_TARGETS))
