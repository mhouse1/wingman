"""The shutdown's guarded steps, and the key release every end owes (ADR 261, SAF-007)."""

import logging
import threading
import time
import unittest.mock as mock

import pytest

from session_fakes import built_parts
from wingman import shutdown
from wingman.shutdown import SessionParts, SessionShutdown, run_steps


@pytest.fixture(autouse=True)
def _logging_on(caplog):
    # test_host_context.py calls logging.disable(CRITICAL) when it is imported.
    caplog.set_level(logging.INFO)


@pytest.fixture(autouse=True)
def _no_release_left_behind(monkeypatch):
    monkeypatch.setattr(shutdown, "_last_release", None)


def _run(parts, **how):
    return run_steps(SessionShutdown(parts, **how).steps())


def _calls(m):
    """What was called on the parts, in order: "ctrl.cleanup", "kill_card.stop"..."""
    return [c[0] for c in m.mock_calls if not c[0].startswith("__")]


def _names(parts):
    return [name for name, _step in SessionShutdown(parts).steps()]


STEPS = _names(built_parts()[0])


# --- the steps --------------------------------------------------------------------

def test_every_part_a_session_built_is_put_away():
    parts, m = built_parts()
    assert _run(parts).failed == []
    calls = _calls(m)
    for name in SessionParts.__dataclass_fields__:
        if name not in ("pointer_isolated_display", "outputs", "stop_lobby_escape"):
            assert any(c.startswith(f"{name}.") for c in calls), f"{name} was left running"
    assert "stop_lobby_escape" in calls and "an_output" in calls


def test_a_part_that_was_never_built_has_no_step():
    parts = SessionParts(**{**dict.fromkeys(SessionParts.__dataclass_fields__), "outputs": ()})
    names = _names(parts)
    for name in ("score popup reader", "video recorder", "HUD window", "nested-size guard",
                 "host pointer", "session stats", "capture"):
        assert name in STEPS or name == "host pointer"
        assert name not in names


def test_a_replays_capture_holds_nothing_to_close():
    parts, _m = built_parts(capture=mock.Mock(spec=["get_frame"]))
    assert "capture" not in _names(parts)
    assert _run(parts).failed == []


@pytest.mark.parametrize("broken", range(len(STEPS)), ids=STEPS)
def test_a_step_that_fails_costs_only_itself(broken, caplog):
    """An error in any of 26 statements used to skip every one after it: the key release,
    the run file, the stats and the game's close (CR-024-03)."""
    parts, _m = built_parts()
    steps = SessionShutdown(parts).steps()
    ran = []

    def fail():
        raise RuntimeError("broken")

    report = run_steps([(name, fail if i == broken else lambda name=name: ran.append(name))
                        for i, (name, _step) in enumerate(steps)])
    assert ran == STEPS[:broken] + STEPS[broken + 1:]
    assert report.failed == [STEPS[broken]] and not report.interrupted
    assert f"'{STEPS[broken]}' failed" in caplog.text and "RuntimeError: broken" in caplog.text


def test_the_keys_go_up_with_every_other_part_broken(caplog):
    """SAF-007, with parts that have none of the methods the steps call."""
    parts, _m = built_parts(**{
        name: object() for name in SessionParts.__dataclass_fields__
        if name not in ("ctrl", "outputs", "pointer_isolated_display", "stop_lobby_escape")})
    report = _run(parts)
    assert "analyzer" in report.failed
    parts.ctrl.cleanup.assert_called_once_with(keep_hotkeys=False)
    parts.ctrl.release_every_key.assert_called_once_with("shutdown")


@pytest.mark.parametrize("pressed_in", STEPS)
def test_a_second_ctrl_c_does_not_skip_the_rest(pressed_in):
    """An impatient second Ctrl-C raised out of the whole block, the release included."""
    parts, m = built_parts()
    steps = SessionShutdown(parts).steps()

    def interrupted():
        raise KeyboardInterrupt

    report = run_steps([(n, interrupted if n == pressed_in else s) for n, s in steps])
    assert report.interrupted and report.failed == []
    released = [c for c in _calls(m) if c in ("ctrl.cleanup", "ctrl.release_every_key")]
    assert released, "no key release ran"


# --- the order --------------------------------------------------------------------

def _order(**over):
    parts, m = built_parts(**over)
    _run(parts)
    calls = _calls(m)
    return lambda *names: [n for n in calls if n in names]


def test_what_presses_keys_by_itself_stops_before_the_controller():
    """A thread still pressing would put a key back down behind the release. The lobby's ESC
    loop did worse: standby keeps the process alive, and on 2026-10-25 it pressed ESC into
    the operator's game 33 times (Anomaly 014)."""
    order = _order()
    assert order("ammo_events.flare_trigger.stop", "stop_lobby_escape", "stuck_modifier_guard.stop",
                 "window_frame_guard.stop", "ctrl.cleanup")[-1] == "ctrl.cleanup"


def test_the_keys_go_up_before_anything_that_can_block():
    """The analyzer's step joins the OCR pool and has no limit of its own."""
    parts, m = built_parts()
    _run(parts)
    calls = _calls(m)
    first = calls.index("ctrl.cleanup")
    allowed = {"ammo_events.flare_trigger.stop", "stop_lobby_escape", "stuck_modifier_guard.stop",
               "window_frame_guard.stop"}
    assert set(calls[:first]) == allowed
    assert calls.index("session_control.stop_after_shutdown") > first
    assert calls[-1] == "ctrl.release_every_key", "and once more for a writer that outlived it"


def test_the_run_file_is_written_after_everything_it_records():
    """analyzer.cleanup() writes it. On 2026-08-26 the closing load was taken after that, so
    the record has a load_start and no load_end."""
    parts, m = built_parts()
    end = {"reason": "session_cycle"}
    seen = {}
    parts.analyzer.cleanup.side_effect = lambda: seen.update(
        end=parts.tracker.session_end, load=parts.tracker.set_host_context.call_args)
    _run(parts, end=end)
    assert seen["end"] is end
    assert "load_end" in seen["load"].kwargs


def test_the_stats_are_final_only_once_the_ocr_pool_has_stopped():
    """The pool may still be reading the last round's score."""
    order = _order()
    assert order("analyzer.cleanup", "stats_tracker.finalize", "resource_sampler.summarize") == [
        "analyzer.cleanup", "stats_tracker.finalize", "resource_sampler.summarize"]


def test_the_recordings_close_before_the_join_that_can_block():
    """The 2026-08-01 session ended in that join and lost its summaries."""
    parts, m = built_parts()
    _run(parts)
    calls = _calls(m)
    join = calls.index("analyzer.cleanup")
    for name in ("analyzer.shadow_respawn_summary", "analyzer.health_dropout_summary",
                 "kill_card.stop", "score_popup.stop", "video_recorder.stop",
                 "bt_trace_writer.close", "takeover_recorder.stop"):
        assert calls.index(name) < join, name


def test_standby_keeps_the_listener_and_still_releases_the_keys():
    """ADR 099: the second Backspace needs a listener; the operator flying needs no key held."""
    parts, _m = built_parts()
    _run(parts, keep_hotkeys=True)
    parts.ctrl.cleanup.assert_called_once_with(keep_hotkeys=True)


# --- what the steps pass on --------------------------------------------------------

def test_the_stats_get_the_summaries_and_the_objectives():
    parts, _m = built_parts()
    parts.analyzer.shadow_respawn_summary.return_value = {"agree": 3}
    parts.analyzer.health_dropout_summary.return_value = {"1s": 2}
    parts.tracker.run_id = "20261224_000000"
    parts.ctrl.objective_session_counts.return_value = {"resupply": 4}
    _run(parts)
    given = parts.stats_tracker.finalize.call_args.kwargs
    assert given["run_id"] == "20261224_000000"
    assert given["extra"]["respawn_shadow"] == {"agree": 3}
    assert given["extra"]["health_dropouts"] == {"1s": 2}
    assert "suppressed_failures" in given["extra"]
    parts.stats_tracker.print_summary.assert_called_once_with(objectives={"resupply": 4})


def test_a_failing_objective_count_still_prints_the_summary():
    parts, _m = built_parts()
    parts.ctrl.objective_session_counts.side_effect = RuntimeError("no counts")
    assert _run(parts).failed == []
    parts.stats_tracker.print_summary.assert_called_once_with(objectives=None)


def test_the_operators_mouse_is_given_back(monkeypatch):
    """ADR 156: a click cut short by the exit would leave it detached from the game."""
    from wingman import input_linux, pointer_isolation
    calls = []
    monkeypatch.setattr(input_linux, "set_pointer_isolation_display", calls.append)
    monkeypatch.setattr(pointer_isolation, "set_host_pointer_isolated",
                        lambda display, on: calls.append((display, on)) or [])
    parts, _m = built_parts(pointer_isolated_display=":3")
    assert _run(parts).failed == []
    assert calls == [None, (":3", False)]


# --- the forced exit ---------------------------------------------------------------

@pytest.fixture
def forced(monkeypatch, caplog):
    """Run the forced exit with `release` as the session's own. Returns what happened, in
    order, and how long it took."""
    monkeypatch.setattr(shutdown, "LAST_RELEASE_S", 0.2)
    monkeypatch.setattr("faulthandler.dump_traceback", lambda **k: None)

    def run(release):
        happened = []
        monkeypatch.setattr(shutdown.os, "_exit", lambda code: happened.append(f"exit {code}"))
        shutdown.set_last_release(release and (lambda: release(happened)))
        t0 = time.monotonic()
        with caplog.at_level(logging.INFO):
            shutdown._dump_stacks_and_force_exit("STALLED")
        return happened, time.monotonic() - t0

    return run


def test_a_forced_exit_releases_the_keys_first(forced):
    """os._exit runs no finally block, and a key held in the X server outlives the process."""
    happened, _took = forced(lambda h: h.append("released"))
    assert happened == ["released", "exit 2"]


def test_a_release_that_hangs_does_not_hold_the_exit(forced, caplog):
    """Whatever hung may hold the lock the release needs."""
    gate = threading.Event()
    try:
        happened, took = forced(lambda h: gate.wait(30))
    finally:
        gate.set()
    assert happened == ["exit 2"] and took < 5.0
    assert "did not finish" in caplog.text


def test_a_release_that_fails_does_not_stop_the_exit(forced, caplog):
    def broken(_happened):
        raise RuntimeError("no display")

    happened, _took = forced(broken)
    assert happened == ["exit 2"]
    assert "no display" in caplog.text


def test_a_forced_exit_before_the_controller_is_built_still_exits(forced):
    assert forced(None)[0] == ["exit 2"]
