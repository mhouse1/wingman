"""Every way out of main(), taken by the real main() (ADR 260, ADR 261).

Each test runs a short replay of a blank screen, with the real controller, analyzer and
run file, and ends it one way. Nothing outside the temporary folder is touched: no game
or display is closed, no key is sent (a replay simulates its input), and the lock, the
signal handlers and the count of recoveries are the test's own.
"""

import json
import logging
import os
import signal
import sys
import types
from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

import wingman.main as wingman_main
from constants import CONFIG_PATH
from session_fakes import a_cycle
from wingman import lobby_errands, session_cycle, session_end, shutdown
from wingman.liveness_guard import LivenessGuard
from wingman.replay import ScreenshotReplayCapture
from wingman.resource_monitor import ResourceSampler
from wingman.state import GameEvent, GameState


@pytest.fixture
def run_main(tmp_path, monkeypatch):
    """`run_main(script, cycle=...)` calls `script(session)` once, in the main loop, after
    the first frame has been read. Returns the session: its exit `code`, what was `closed`,
    its `run_file` and why the keys were `released`, each time."""
    config = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    config["loop_interval_sec"] = 0.05
    config["hud"]["enabled"] = False
    (tmp_path / "config.yaml").write_text(yaml.dump(config, allow_unicode=True))
    region = config["region"]
    (tmp_path / "BLANK.png").write_bytes(cv2.imencode(".png", np.zeros(
        (region["height"], region["width"], 3), np.uint8))[1].tobytes())
    (tmp_path / "replay.yaml").write_text(yaml.dump(
        {"BLANK": [{"screenshot_name": "BLANK.png", "injection_time_s": 0.0}]}))
    monkeypatch.chdir(tmp_path)

    def _run_files():
        return sorted((tmp_path / "docs/performance/current").glob("run_*.json"))

    session = types.SimpleNamespace(code=None, closed=[], released=[], frames=0, at_close={})
    monkeypatch.setattr(wingman_main, "_claim_single_instance", lambda: object())
    monkeypatch.setattr(shutdown, "_last_release", None)
    for name in ("arm_shutdown_watchdog", "arm_signal_ack_watchdog"):
        monkeypatch.setattr(shutdown, name, lambda *a, **k: None)
    monkeypatch.setattr(session_end, "STATE_FILE", str(tmp_path / "recovery.json"))
    monkeypatch.setattr(session_end, "ingest_scores", lambda _log: False)

    def _close_game(**_how):
        session.closed.append("game")
        session.at_close.update(released=list(session.released), run_files=len(_run_files()))

    monkeypatch.setattr(session_end, "close_game", _close_game)
    # A replay flies on DISPLAY. The decision is told of the nested one a live session has.
    decide = session_end.decide
    monkeypatch.setattr(session_end, "decide", lambda reason, **facts: decide(
        reason, **{**facts, "nested_display": ":3"}))

    def _keep(name, build):
        def built(*args, **kwargs):
            setattr(session, name, build(*args, **kwargs))
            return getattr(session, name)
        return built

    monkeypatch.setattr(wingman_main, "GameStateAnalyzer",
                        _keep("analyzer", wingman_main.GameStateAnalyzer))

    def _controller(*args, _build=wingman_main.Controller, **kwargs):
        session.ctrl = ctrl = _build(*args, **kwargs)
        release = ctrl.release_every_key
        ctrl.release_every_key = lambda why: (session.released.append(why), release(why))
        return ctrl

    monkeypatch.setattr(wingman_main, "Controller", _controller)

    def _run(script=lambda s: None, *, cycle=None):
        session.cycle = cycle or a_cycle(enabled=False)
        monkeypatch.setattr(session_cycle.SessionCycle, "from_config",
                            classmethod(lambda cls, _section, live: session.cycle))
        grab = ScreenshotReplayCapture.get_frame

        def _get_frame(self):
            session.frames += 1
            if session.frames == 2:
                script(session)
            return grab(self)

        monkeypatch.setattr(ScreenshotReplayCapture, "get_frame", _get_frame)
        monkeypatch.setattr(sys, "argv", [
            "wingman", "--config", str(tmp_path / "config.yaml"),
            "--replay-config", str(tmp_path / "replay.yaml"), "--replay-path", "BLANK",
            "--replay-screenshot-dir", str(tmp_path), "--replay-exit-after", "0.3"])
        try:
            session.code = wingman_main.main()
        except SystemExit as e:
            session.code = e.code
        assert len(_run_files()) == 1, "every end writes the run file"
        session.run_file = json.loads(_run_files()[0].read_text())
        session.end = session.run_file["end"]
        return session

    kept = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    _run.session = session
    yield _run
    for s, handler in kept.items():
        signal.signal(s, handler)
    root.handlers[:] = handlers
    root.setLevel(level)


def _ended(session):
    return session.end["reason"], session.code, session.closed


# --- the ends that leave everything open ---------------------------------------------

def test_a_finished_replay(run_main):
    session = run_main()
    assert _ended(session) == ("replay_finished", None, [])
    assert session.released == ["cleanup", "shutdown"]
    # 2026-08-26: the closing load was taken after the run file was written, and was lost.
    assert len(session.run_file["host"]["load_end"]) == 3
    # What a watchdog runs before it forces an exit is this session's own release.
    shutdown._last_release()
    assert session.released[-1] == "forced exit"
    for name, key in (("assertions", "assertions"), ("action_intents", "action_intents")):
        written = json.loads(Path(f"tests/test-output/replay_{name}.json").read_text())
        assert written["replay_path"] == "BLANK" and key in written


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_a_signal(run_main, sig):
    session = run_main(lambda s: os.kill(os.getpid(), sig), cycle=a_cycle())
    assert _ended(session) == ("exit_requested", None, [])
    assert "cleanup" in session.released


def test_ctrl_c(run_main):
    def press(_session):
        raise KeyboardInterrupt

    session = run_main(press, cycle=a_cycle())
    assert _ended(session) == ("interrupted", None, [])
    assert "cleanup" in session.released


# --- the operator's two stops ----------------------------------------------------------

def test_z_closes_the_game_and_ends_the_loop(run_main):
    session = run_main(lambda s: s.ctrl.request_finish_round(True), cycle=a_cycle())
    assert _ended(session) == ("finish_round", None, ["game"])
    # ADR 094: the game goes last. A close that hangs must not cost the session's data.
    assert session.at_close == {"released": ["cleanup", "shutdown"], "run_files": 1}


def test_backspace_hands_the_game_over_until_a_second_one(run_main):
    seen = {}

    def press(session):
        session.ctrl._operator_stop_event.set()
        session.ctrl._exit_event.set()

        put_away = session.ctrl.cleanup

        def cleanup(**how):
            seen.update(how)
            put_away(**how)

        def second(timeout):
            # By now the session has been put away, and the game still runs.
            seen.update(released=list(session.released), closed=list(session.closed))
            return True

        session.ctrl.cleanup = cleanup
        session.ctrl.wait_for_close_all = second

    session = run_main(press)
    assert _ended(session) == ("standby", None, ["game"])
    assert seen == {"keep_hotkeys": True, "released": ["cleanup", "shutdown"], "closed": []}


# --- the planned restarts ------------------------------------------------------------------

def _end_of_the_last_round(session):
    session.cycle.note_state(GameState.GAME_BATTLE, False)
    assert session.cycle.note_state(GameState.GAME_END_B, False)
    session.ctrl.request_finish_round(True)


def test_the_cycles_last_round_relaunches(run_main):
    session = run_main(_end_of_the_last_round, cycle=a_cycle())
    assert _ended(session) == ("session_cycle", session_cycle.EXIT_CODE, ["game"])


def _dialog(crop):
    return lambda session: session.analyzer.emit(GameEvent.STALL_RECOVERY_ACTION, crop)


def test_an_update_only_the_operator_can_install_ends_the_loop(run_main):
    session = run_main(_dialog("STALL_UPDATE_REQUIRED"), cycle=a_cycle())
    assert _ended(session) == ("update_required", None, ["game"])


@pytest.mark.parametrize("rounds, reason, code", [
    (1, "update_reload", session_cycle.EXIT_CODE),
    (0, "update_required", None),               # it came back after a relaunch: do not loop
])
def test_an_update_a_fresh_launch_loads(run_main, rounds, reason, code):
    cycle = a_cycle()
    cycle.finished = rounds
    session = run_main(_dialog("STALL_UPDATE_RELOAD"), cycle=cycle)
    assert _ended(session) == (reason, code, ["game"])


# --- the failures ------------------------------------------------------------------------------

def _crash(_session):
    raise RuntimeError("the picture is gone")


def _stalled(monkeypatch, session):
    monkeypatch.setattr(LivenessGuard, "should_stop", lambda self: session.frames >= 2)
    monkeypatch.setattr(LivenessGuard, "reason", "no progress for 900s")


def _out_of_memory(monkeypatch, session):
    monkeypatch.setattr(ResourceSampler, "should_stop", lambda self, safe: session.frames >= 2)
    monkeypatch.setattr(ResourceSampler, "guard_reason", lambda self: "hard limit 1 MB")


@pytest.mark.parametrize("name, guard, script, detail", [
    ("liveness_guard", _stalled, None, "no progress for 900s"),
    ("memory_guard", _out_of_memory, None, "hard limit 1 MB"),
    ("crash", None, _crash, "RuntimeError: the picture is gone"),
])
def test_a_failure_closes_the_game_and_relaunches(run_main, monkeypatch, name, guard, script,
                                                  detail):
    """Each used to leave the game open and end make r's loop (CR-024-01)."""
    if guard is not None:
        guard(monkeypatch, run_main.session)
    session = run_main(*([script] if script else []), cycle=a_cycle())
    assert _ended(session) == (name, session_cycle.EXIT_CODE, ["game"])
    assert session.end["detail"] == detail and session.end["relaunch"] is True
    assert session.released == ["cleanup", "shutdown"]


def test_a_failure_with_no_loop_waiting_leaves_the_game_open(run_main, monkeypatch):
    _stalled(monkeypatch, run_main.session)
    session = run_main()
    assert _ended(session) == ("liveness_guard", None, [])
    assert session.end["why"] == "the session cycle is off"


def test_a_stop_that_arrives_during_the_shutdown_wins(run_main):
    """The decision is made first, so a signal after it has to be able to undo it."""
    def crash(session):
        put_away = session.ctrl.cleanup

        def cleanup(**how):
            os.kill(os.getpid(), signal.SIGTERM)
            put_away(**how)

        session.ctrl.cleanup = cleanup
        raise RuntimeError("the picture is gone")

    session = run_main(crash, cycle=a_cycle())
    assert _ended(session) == ("crash", None, [])


def test_a_shutdown_step_that_fails_still_ends_the_session_properly(run_main):
    """The end of the block used to be out of reach once any statement in it raised."""
    def crash(session):
        def broken():
            raise RuntimeError("no summary")
        session.analyzer.health_dropout_summary = broken
        raise RuntimeError("the picture is gone")

    session = run_main(crash, cycle=a_cycle())
    assert _ended(session) == ("crash", session_cycle.EXIT_CODE, ["game"])
    assert session.released == ["cleanup", "shutdown"]


# --- ADR 262: the team seat's alarm -------------------------------------------------------------

def test_the_loop_feeds_the_team_alarm_and_the_run_file_keeps_it(run_main, monkeypatch):
    watched = []

    class _Alarm:
        def __init__(self, alarms):
            self.alarms = alarms

        def tick(self, state):
            if not watched:
                self.alarms.append({"kind": "team_wait"})
            watched.append(state)

    monkeypatch.setattr(lobby_errands, "_wait_alarm", lambda _cfg, _team, alarms: _Alarm(alarms))
    session = run_main()
    assert len(watched) >= 2 and all(isinstance(s, GameState) for s in watched)
    assert session.run_file["alarms"] == [{"kind": "team_wait"}]
