"""What a machine flies, read from /proc (Design 024): wingman/machine_state.py."""

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from wingman import machine_state as ms
from wingman import session_control

REPO = Path(__file__).resolve().parent.parent
SESSION = ["python", "-m", "wingman.main", "--log-file", "wingman.log"]


@pytest.mark.parametrize("args, env, says", [
    (SESSION, {"WINGMAN_ACCOUNT": "acct3", "WINGMAN_TEAM": "alpha"}, ("flying", "r3", "alpha")),
    (SESSION, {}, ("flying", "r1", None)),                       # make r1 clears the tag
    (["make", "-C", "/x", "alpha"], {}, ("starting", None, "alpha")),
    (["make", "-C", "/x", "epsilon"], {}, ("starting", None, "epsilon")),
    (["make", "-C", "/x", "foxtrot"], {}, ("starting", None, "foxtrot")),
    (["make", "--no-print-directory", "r", "WINGMAN_TEAM=alpha"], {}, ("starting", "r", "alpha")),
    (["/usr/bin/make", "r3"], {"WINGMAN_TEAM": "charlie"}, ("starting", "r3", "charlie")),
    # Not a session: a gate's replay, a dry run, another target, the recipe's own shell.
    ([*SESSION, "--replay-config", "x"], {}, None),
    ([*SESSION, "--capture-path", "PATH1"], {}, None),
    (["make", "-n", "r"], {}, None),
    (["make", "test"], {}, None),
    (["/bin/sh", "-c", "status=75; python -m wingman.main --log-file wingman.log"], {}, None),
])
def test_a_process_is_part_of_a_session_or_not(args, env, says):
    assert ms.classify(args, lambda: env) == says


def test_the_targets_and_accounts_are_the_makefiles():
    text = (REPO / "Makefile").read_text()
    assert re.search(rf"^{' '.join(ms.TEAM_TARGETS)}:$", text, re.M)
    for target in ms.TARGETS:
        assert re.search(rf"^{target}:", text, re.M)
    sys.path.insert(0, str(REPO / "scripts"))
    try:
        import team
    finally:
        sys.path.pop(0)
    assert all(ms.TARGET_OF_ACCOUNT[a] == t for a, t in team.ACCOUNT_TARGETS.items())


def _proc(tmp_path, pid, args, env="", ticks=0):
    d = tmp_path / str(pid)
    d.mkdir()
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in args) + b"\0")
    (d / "environ").write_text(env)
    (d / "stat").write_text(f"{pid} (a) b) S " + " ".join(["0"] * 18) + f" {ticks} 0 0")
    (tmp_path / "stat").write_text("cpu 1 2\nbtime 1000\n")


def test_the_session_wins_over_the_loop_around_it_and_the_oldest_gives_the_time(tmp_path):
    hz = os.sysconf("SC_CLK_TCK")
    _proc(tmp_path, 10, ["make", "r", "WINGMAN_TEAM=alpha"], ticks=5 * hz)
    assert ms.read(tmp_path) == {"state": "starting", "target": "r", "team": "alpha", "since": 1005}
    _proc(tmp_path, 11, SESSION, "WINGMAN_ACCOUNT=acct1\0", ticks=60 * hz)
    assert ms.read(tmp_path) == {"state": "flying", "target": "r", "team": "alpha", "since": 1005}


def test_a_matching_live_snapshot_is_attached_to_the_flying_process(tmp_path, monkeypatch):
    _proc(tmp_path, 11, SESSION, "WINGMAN_ACCOUNT=acct1\0", ticks=60)
    snapshot = {"pid": 11, "round": 3, "state": "GAME_BATTLE", "finish_pending": True}
    monkeypatch.setattr(ms, "_session_status", lambda pids: snapshot if 11 in pids else None)
    assert ms.read(tmp_path)["session"] == snapshot


@pytest.mark.parametrize("wrapper_first", [True, False])
def test_the_session_under_uv_run_answers_on_its_real_socket(tmp_path, monkeypatch, wrapper_first):
    """2026-12-25, R4: `uv run` was found first, its pid was not the socket's, and the window
    said there was no control socket and offered no finish."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    proc = tmp_path / "proc"
    proc.mkdir()
    me, wrapper = os.getpid(), os.getpid() + 1
    _proc(proc, wrapper, ["uv", "run", "--active", *SESSION], "WINGMAN_ACCOUNT=acct4\0")
    _proc(proc, me, SESSION, "WINGMAN_ACCOUNT=acct4\0")
    order = [str(wrapper), str(me)] if wrapper_first else [str(me), str(wrapper)]
    monkeypatch.setattr(ms.os, "listdir", lambda path: order)
    service = session_control.SessionControl(
        {"state": "GAME_BATTLE", "round": 3},
        finish=lambda: None, carry_on=lambda: None, stop_now=lambda: None)
    service.start()
    try:
        reading = ms.read(proc)
        assert reading["target"] == "r4"
        assert reading["session"]["round"] == 3 and reading["session"]["pid"] == me
        assert ms._session_status({wrapper}) is None      # another session's answer is not taken
    finally:
        service.stop()


def test_an_empty_machine_is_free(tmp_path):
    _proc(tmp_path, 10, ["bash"])
    assert ms.read(tmp_path) == {"state": "free"}


def test_the_watch_speaks_on_a_change_and_every_beat():
    now, said = [0.0], []
    readings = [{"state": "free"}] * 4 + [{"state": "flying"}] * 2

    def sleep(seconds):
        now[0] += seconds
    ms.watch(lambda r: said.append((now[0], r["state"])), stopped=lambda: not readings,
             sleep=sleep, clock=lambda: now[0], reader=lambda: readings.pop(0))
    assert said == [(0.0, "free"), (6.0, "free"), (8.0, "flying")]


def test_a_peer_runs_it_from_its_standard_input_alone():
    """It is sent over ssh, to a python3 with no wingman on its path."""
    source = (REPO / "wingman" / "machine_state.py").read_text()
    names = {n.name.split(".")[0] for node in ast.walk(ast.parse(source))
             if isinstance(node, ast.Import) for n in node.names}
    assert names <= sys.stdlib_module_names
    assert not [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.ImportFrom)]
    proc = subprocess.run([sys.executable, "-I", "-", "once"], input=source, text=True,
                          capture_output=True, timeout=30, cwd="/")
    assert json.loads(proc.stdout)["state"] in (ms.FREE, ms.STARTING, ms.FLYING)
