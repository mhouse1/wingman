"""How a session ends: the table, the refusals, the limit and the acting (ADR 260)."""

import json
import logging
import threading
import time

import pytest

from session_fakes import FakeCloser, FakeController, a_cycle, facts
from wingman import input_linux, session_end
from wingman.session_end import (
    CAPTURE_FINISHED, CRASH, DISPLAY, EJECT_STUCK, EXIT_REQUESTED, FINISH_ROUND, GAME,
    GAME_GONE, INTERRUPTED, LIVENESS_GUARD, MEMORY_GUARD, NOTHING, RECOVERY, REASONS,
    REPLAY_FINISHED, SESSION_CYCLE, STANDBY, STARTUP_STALL, UPDATE_RELOAD, UPDATE_REQUIRED,
    STOP_NOW, Ending, RecoveryLimit, SessionCloser, carry_out, decide, finish_round_reason,
    stand_by, wait_for_relaunch,
)

FAILURES = (LIVENESS_GUARD, MEMORY_GUARD, STARTUP_STALL, CRASH)
QUIET_S = 900.0                             # session_cycle.recovery.operator_quiet_s


@pytest.fixture(autouse=True)
def _logging_on(caplog):
    # test_host_context.py calls logging.disable(CRITICAL) when it is imported.
    caplog.set_level(logging.INFO)


@pytest.fixture(autouse=True)
def limit_file(tmp_path, monkeypatch):
    """The count of recoveries, and the last operator input: never the machine's own."""
    path = tmp_path / "recovery" / "recovery_relaunches.json"
    monkeypatch.setattr(session_end, "STATE_FILE", str(path))
    monkeypatch.setattr(input_linux, "_operator_input_ts", {})
    return path


# --- the table ---------------------------------------------------------------

UNATTENDED = {
    FINISH_ROUND: (GAME, False), STOP_NOW: (GAME, False),
    EXIT_REQUESTED: (NOTHING, False), INTERRUPTED: (NOTHING, False),
    SESSION_CYCLE: (GAME, True), UPDATE_RELOAD: (GAME, True),
    GAME_GONE: (DISPLAY, False), UPDATE_REQUIRED: (GAME, False),
    LIVENESS_GUARD: (GAME, True), MEMORY_GUARD: (GAME, True), STARTUP_STALL: (GAME, True),
    CRASH: (GAME, True),
    EJECT_STUCK: (NOTHING, False), REPLAY_FINISHED: (NOTHING, False),
    CAPTURE_FINISHED: (NOTHING, False),
}


@pytest.mark.parametrize("reason", UNATTENDED, ids=lambda r: r.name)
def test_what_each_end_does_with_nobody_at_the_machine(reason):
    ending = decide(reason, **facts())
    assert (ending.closes, ending.relaunch) == UNATTENDED[reason]


def test_every_reason_is_in_the_table_above():
    assert set(REASONS) == set(UNATTENDED) | {STANDBY}
    assert len({r.name for r in REASONS}) == len(REASONS), "two reasons share a name"


def test_the_finish_round_stop_is_the_cycles_or_the_operators():
    cycle = a_cycle(pending=True)
    assert finish_round_reason(cycle) is SESSION_CYCLE
    assert cycle.note_stop_flag(False)                  # 'z' cancels the cycle's own stop
    assert finish_round_reason(cycle) is FINISH_ROUND   # and the next 'z' is theirs
    assert finish_round_reason(a_cycle()) is FINISH_ROUND


# --- a failure never relaunches over the operator ----------------------------

def _set():
    event = threading.Event()
    event.set()
    return event


REFUSED = {
    "the cycle is off": {"cycle": a_cycle(enabled=False)},
    "a signal came": {"exit_requested": _set()},
    "z was pressed": {"ctrl": FakeController(finish_round=True)},
    "the operator holds the lobby": {"ctrl": FakeController(holds="a manual lobby")},
    "the game is on their display": {"nested_display": None},
    "close_game is off": {"cfg": {"finish_round_then_exit": {"close_game": False}}},
    "recovery is off": {"cfg": {"session_cycle": {"recovery": {"max_relaunches": 0}}}},
}


@pytest.mark.parametrize("over", REFUSED.values(), ids=REFUSED)
@pytest.mark.parametrize("reason", FAILURES, ids=lambda r: r.name)
def test_a_refused_recovery_leaves_everything_open(reason, over, limit_file, caplog):
    """What every failure did before ADR 260: the game stays up, and make r's loop ends."""
    with caplog.at_level(logging.INFO):
        ending = decide(reason.because("why it failed"), **facts(**over))
    assert (ending.closes, ending.relaunch) == (NOTHING, False)
    assert ending.why, "a refusal says why"
    said = [r for r in caplog.records if "SESSION END" in r.getMessage()]
    assert len(said) == 1 and said[0].levelno == logging.ERROR
    assert ending.why in said[0].getMessage() and "why it failed" in said[0].getMessage()
    assert not limit_file.exists(), "a refusal counts as no relaunch"


def test_the_operator_using_the_games_menus_is_not_relaunched_over(monkeypatch):
    """2026-12-09: a startup stall ended the session at 18:23:36, eight minutes after the
    operator's last key in the game's menus."""
    monkeypatch.setitem(input_linux._operator_input_ts, ":3", time.time() - 8 * 60)
    ending = decide(STARTUP_STALL, **facts())
    assert (ending.closes, ending.relaunch) == (NOTHING, False)
    assert "8 min ago" in ending.why


def test_an_operator_long_gone_does_not_stop_a_recovery(monkeypatch):
    monkeypatch.setitem(input_linux._operator_input_ts, ":3", time.time() - QUIET_S - 60)
    assert decide(STARTUP_STALL, **facts()).relaunch


def test_input_on_another_display_is_not_the_games(monkeypatch):
    """The operator's own work on :0 is what the nested display is for (ADR 099)."""
    monkeypatch.setitem(input_linux._operator_input_ts, ":0", time.time())
    assert decide(LIVENESS_GUARD, **facts()).relaunch


def test_the_cycles_own_pending_stop_does_not_stop_a_recovery():
    """The cycle asks for its stop through the operator's flag (ADR 202)."""
    given = facts(cycle=a_cycle(pending=True), ctrl=FakeController(finish_round=True))
    assert decide(LIVENESS_GUARD, **given).relaunch


# --- Backspace ----------------------------------------------------------------

@pytest.mark.parametrize("reason", [EXIT_REQUESTED, INTERRUPTED, *FAILURES], ids=lambda r: r.name)
def test_backspace_hands_the_game_over_whatever_ended_the_session(reason):
    ending = decide(reason, **facts(ctrl=FakeController(operator_stop=True)))
    assert ending.standby and (ending.closes, ending.relaunch) == (NOTHING, False)
    assert ending.reason.detail == reason.name


@pytest.mark.parametrize("reason", [FINISH_ROUND, SESSION_CYCLE, GAME_GONE, UPDATE_REQUIRED],
                         ids=lambda r: r.name)
def test_an_end_that_closes_something_does_not_wait_for_a_second_press(reason):
    """'z' means done, and a game that has gone leaves nothing to hand over."""
    ending = decide(reason, **facts(ctrl=FakeController(operator_stop=True)))
    assert not ending.standby and ending.closes == reason.closes


def test_standby_needs_a_close_to_wait_for():
    """close_game: false means leave MetalStorm running, so a second press could do nothing."""
    given = facts(ctrl=FakeController(operator_stop=True),
                  cfg={"finish_round_then_exit": {"close_game": False}})
    ending = decide(EXIT_REQUESTED, **given)
    assert not ending.standby and ending.closes == NOTHING


# --- finish_round_then_exit.close_game -----------------------------------------

@pytest.mark.parametrize("reason", [r for r in REASONS if r.closes == GAME], ids=lambda r: r.name)
def test_close_game_off_closes_nothing_and_so_relaunches_nothing(reason):
    """A relaunch runs nested-setup, which kills the game it was told to leave."""
    ending = decide(reason, **facts(cfg={"finish_round_then_exit": {"close_game": False}}))
    assert (ending.closes, ending.relaunch) == (NOTHING, False)


def test_close_game_off_still_closes_an_empty_display():
    """It protects a running game. When the game has gone, honouring it would leave the
    black window ADR 105 removed."""
    given = facts(cfg={"finish_round_then_exit": {"close_game": False}})
    assert decide(GAME_GONE, **given).closes == DISPLAY


# --- the limit -----------------------------------------------------------------

def test_the_limit_holds_across_sessions(limit_file):
    """Each relaunch ends the process that made it, so the count has to be on disk."""
    endings = [decide(LIVENESS_GUARD, **facts(run_id=f"run{i}")) for i in range(4)]
    assert [e.relaunch for e in endings] == [True, True, True, False]
    assert [e.closes for e in endings] == [GAME, GAME, GAME, NOTHING]
    assert "recovery 2 of 3 in 2 h" in endings[1].why
    assert "3 times in the last 2 h" in endings[3].why
    booked = json.loads(limit_file.read_text())
    assert [e["run_id"] for e in booked] == ["run0", "run1", "run2"]
    assert {e["reason"] for e in booked} == {"liveness_guard"}


def _limit(path, now, n=2, window_s=100.0):
    return RecoveryLimit(n, window_s, path=str(path), clock=lambda: now[0])


def test_an_old_relaunch_stops_counting(tmp_path):
    now, path = [1000.0], tmp_path / "limit.json"
    assert _limit(path, now).take(CRASH)[0] and _limit(path, now).take(CRASH)[0]
    assert not _limit(path, now).take(CRASH)[0]
    now[0] += 99
    assert not _limit(path, now).take(CRASH)[0]
    now[0] += 2
    assert _limit(path, now).take(CRASH)[0]


def test_a_clock_set_back_does_not_lock_the_limit(tmp_path):
    """Entries from the future would otherwise count until the clock caught up."""
    now, path = [1_000_000.0], tmp_path / "limit.json"
    assert _limit(path, now, n=1).take(CRASH)[0]
    now[0] = 1000.0
    assert _limit(path, now, n=1).take(CRASH)[0]


@pytest.mark.parametrize("text", ["", "{", "{}", "[1, 2]", '["at"]', '[{"reason": "crash"}]',
                                  '[{"at": "yesterday"}]', "null"])
def test_a_damaged_count_starts_again(text, tmp_path, caplog):
    path = tmp_path / "limit.json"
    path.write_text(text)
    now = [1000.0]
    assert _limit(path, now, n=1).take(CRASH)[0]
    assert not _limit(path, now, n=1).take(CRASH)[0], "and it counts from there"


def test_a_relaunch_that_cannot_be_counted_is_refused(tmp_path):
    """Uncounted, a fault that repeats would relaunch for ever."""
    (tmp_path / "a-file").write_text("")
    allowed, why = _limit(tmp_path / "a-file" / "limit.json", [1000.0]).take(CRASH)
    assert not allowed and "cannot be counted" in why


# --- a decision that fails -------------------------------------------------------

@pytest.mark.parametrize("error", [RuntimeError("no state"), KeyboardInterrupt()],
                         ids=["error", "ctrl-c"])
def test_a_decision_that_fails_leaves_everything_open(error, caplog):
    """The key release comes after the decision, so it must not be able to skip it (SAF-007)."""
    ctrl = FakeController()

    def broken():
        raise error

    ctrl.operator_stop_requested = broken
    ending = decide(LIVENESS_GUARD, **facts(ctrl=ctrl))
    assert (ending.closes, ending.relaunch, ending.why) == (NOTHING, False, "the decision failed")


# --- what the run file and the log get -------------------------------------------

def test_the_record_and_the_line_say_the_same():
    ending = decide(LIVENESS_GUARD.because("no progress for 900s"), **facts())
    assert ending.record() == {"reason": "liveness_guard", "detail": "no progress for 900s",
                               "closes": "game", "relaunch": True,
                               "why": "recovery 1 of 3 in 2 h"}
    assert ending.line() == ("SESSION END: liveness_guard (no progress for 900s) - closing "
                             "MetalStorm, then relaunching: recovery 1 of 3 in 2 h (ADR 260)")
    assert decide(EXIT_REQUESTED, **facts()).line() == (
        "SESSION END: exit_requested - leaving everything open (ADR 260)")


def test_a_stop_during_the_shutdown_cancels_the_relaunch(caplog):
    with caplog.at_level(logging.INFO):
        failed = decide(LIVENESS_GUARD, **facts()).cancelled("a stop")
        cycled = decide(SESSION_CYCLE, **facts()).cancelled("a stop")
    # A failure leaves the game up whenever it does not relaunch; the cycle always closes it.
    assert (failed.closes, failed.relaunch) == (NOTHING, False)
    assert (cycled.closes, cycled.relaunch) == (GAME, False)
    assert caplog.messages[-1].endswith("closing MetalStorm, no relaunch: a stop (ADR 260)")


def test_there_is_nothing_to_cancel_on_an_end_that_does_not_relaunch():
    ending = decide(FINISH_ROUND, **facts())
    assert ending.cancelled("a stop") is ending


# --- acting on it ----------------------------------------------------------------

def _carry_out(ending, monkeypatch, wait=True):
    closer, waited = FakeCloser(), []
    monkeypatch.setattr(session_end, "wait_for_relaunch",
                        lambda *a: waited.append(list(closer.closed)) or wait)
    given = facts()
    relaunch = carry_out(ending, closer, cycle=given["cycle"], ctrl=given["ctrl"],
                         game_watch=None, exit_requested=given["exit_requested"])
    return relaunch, closer.closed, waited


@pytest.mark.parametrize("closes, closed", [(GAME, ["game", "display"]), (DISPLAY, ["display"]),
                                            (NOTHING, [])])
def test_an_ending_closes_what_it_says(closes, closed, monkeypatch):
    assert _carry_out(Ending(FINISH_ROUND, closes), monkeypatch) == (False, closed, [])


def test_a_relaunch_waits_only_after_the_game_is_closed(monkeypatch):
    ending = Ending(LIVENESS_GUARD, GAME, True)
    assert _carry_out(ending, monkeypatch) == (True, ["game", "display"], [["game", "display"]])
    assert _carry_out(ending, monkeypatch, wait=False)[0] is False, "a stop during the wait"


@pytest.fixture
def closes(monkeypatch):
    """The real closer's calls, without a process to close."""
    calls = []
    monkeypatch.setattr(session_end, "close_game",
                        lambda process_name, grace_s: calls.append((process_name, grace_s)))
    monkeypatch.setattr(session_end, "close_nested_display",
                        lambda display, grace_s: calls.append((display, grace_s)))
    return calls


def test_the_game_is_closed_before_the_display_it_runs_on(closes):
    """Killing the server first yanks the game's display out from under it mid-shutdown."""
    cfg = {"finish_round_then_exit": {"game_term_grace_s": 2.0},
           "resource_monitor": {"game_process_name": "Other.exe"}}
    SessionCloser(cfg, ":3").close_session()
    assert closes == [("Other.exe", 2.0), (":3", 2.0)]


def test_without_a_nested_display_only_the_game_is_closed(closes):
    closer = SessionCloser({}, None)
    closer.close_session()
    closer.close_display()
    assert closes == [("Metalstorm.exe", 5.0)]


# --- the wait before a relaunch (ADR 202) -------------------------------------------

@pytest.fixture
def watchdogs(monkeypatch):
    """The two watchdogs and the ingest, by name and in order. The real ingest loads VEDA's
    dashboard when the stack is up: never from a test."""
    calls = []
    for name in ("arm_shutdown_watchdog", "cancel_shutdown_watchdog",
                 "cancel_signal_ack_watchdog"):
        monkeypatch.setattr(session_end.shutdown, name,
                            lambda name=name: calls.append(name.split("_watchdog")[0]))
    monkeypatch.setattr(session_end, "ingest_scores", lambda _log: calls.append("ingest") or False)
    return calls


def test_the_wait_runs_out_and_rearms_the_watchdog(watchdogs):
    given = facts(cycle=a_cycle(wait_s=0.01))
    assert wait_for_relaunch(given["cycle"], given["exit_requested"]) is True
    assert watchdogs == ["cancel_shutdown", "ingest", "arm_shutdown"]   # the ingest comes first


def test_a_signal_during_the_wait_ends_the_loop(watchdogs):
    assert wait_for_relaunch(a_cycle(wait_s=60), _set()) is False
    assert "ingest" in watchdogs, "the rounds were loaded anyway"


def test_ctrl_c_during_the_wait_ends_the_loop(watchdogs):
    class _Interrupted:
        def wait(self, timeout):
            raise KeyboardInterrupt

    assert wait_for_relaunch(a_cycle(wait_s=60), _Interrupted()) is False


def test_ctrl_c_during_the_ingest_skips_the_wait(watchdogs, monkeypatch):
    monkeypatch.setattr(session_end, "ingest_scores", lambda _log: True)
    given = facts(cycle=a_cycle(wait_s=60))         # a wait would time the test out
    assert wait_for_relaunch(given["cycle"], given["exit_requested"]) is False


# --- standby (ADR 099) -----------------------------------------------------------------

class _Watch:
    armed = True


def _stand_by(close_all, *, running=(True,), asked=False, armed=True):
    ctrl = FakeController(close_all=close_all)
    ctrl.close_all_asked = asked
    closer, watch = FakeCloser(running), _Watch()
    watch.armed = armed
    stand_by(closer, ctrl=ctrl, game_watch=watch, confirm_s=0.0)
    assert ctrl.hotkeys_released == 1, "the listener for the second press goes at the end"
    return closer


def test_the_second_backspace_closes_the_game_and_the_display(watchdogs):
    closer = _stand_by([False, False, True])
    assert closer.closed == ["game", "display"]
    # ADR 124: the wait has no limit by design, so neither watchdog may run during it.
    assert watchdogs == ["cancel_shutdown", "cancel_signal_ack", "arm_shutdown"]


def test_a_game_that_leaves_during_standby_takes_only_the_display_down(watchdogs):
    """2026-09-12: an operator who quit MetalStorm by hand in standby was left with the
    black window until a second Backspace. Nothing runs for close_game to close."""
    closer = _stand_by([False, False], running=(True, False, False))
    assert closer.closed == ["display"]


def test_one_look_that_misses_the_game_closes_nothing(watchdogs):
    """A look can race a crash or a relaunch, and a false "gone" would pull the display
    from under a game that is still there."""
    closer = _stand_by([False, False, True], running=(False, True, True))
    assert closer.closed == ["game", "display"], "closed by the second press, not by the look"


def test_a_game_never_seen_has_not_left(watchdogs):
    closer = _stand_by([False, True], running=(False,), armed=False)
    assert closer.closed == ["game", "display"] and closer.looks == 0


def test_ctrl_c_in_standby_leaves_the_game_running(watchdogs):
    assert _stand_by([KeyboardInterrupt()]).closed == []


def test_ctrl_c_does_not_swallow_a_second_backspace(watchdogs):
    """2026-09-08: Ctrl-C won the wait by a millisecond, with the close already asked for."""
    assert _stand_by([KeyboardInterrupt()], asked=True).closed == ["game", "display"]


def test_ctrl_c_after_the_game_left_closes_the_display_after_one_look(watchdogs, monkeypatch):
    """No confirming look: a second Ctrl-C landing in its sleep would escape the handler."""
    monkeypatch.setattr(session_end.time, "sleep", lambda s: pytest.fail("it slept"))
    closer = _stand_by([KeyboardInterrupt()], running=(False,))
    assert closer.closed == ["display"] and closer.looks == 1


def test_carry_out_stands_by_after_a_backspace(watchdogs):
    ending = decide(EXIT_REQUESTED, **facts(ctrl=FakeController(operator_stop=True)))
    closer = FakeCloser()
    assert carry_out(ending, closer, cycle=a_cycle(), ctrl=FakeController(close_all=[True]),
                     game_watch=_Watch(), exit_requested=_set()) is False
    assert closer.closed == ["game", "display"]
    assert RECOVERY not in ending.line()
