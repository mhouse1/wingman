"""Cleanup must not be able to hang silently. ADR 121.

Observed 2026-09-05 08:02:03: wingman took SIGTERM, stopped logging on the same
second, never wrote "Exit requested, shutting down", and was still alive five
minutes later. It had to be SIGKILLed, so no session summary and no stats JSON
were written, and the next start rotated its log away. The overnight 01:10
session left exactly that signature — no archive, no stats, nothing to review.
"""

import logging
import threading
import time
import unittest.mock as mock

import pytest

from wingman import shutdown
from wingman.shutdown import arm_shutdown_watchdog


@pytest.fixture(autouse=True)
def _no_keys_to_release(monkeypatch):
    """A forced exit releases the session's keys first (ADR 261, test_session_shutdown.py).
    Here there is no session, and one another test built must not be used."""
    monkeypatch.setattr(shutdown, "_last_release", None)


@pytest.fixture(autouse=True)
def _disarm_after_each_test():
    """No watchdog outlives its test (CR-021-04).

    Each test patches os._exit only while it runs. A timer left armed fires
    after the patch is gone and calls the real os._exit(2), which ends the whole
    pytest run. test_a_healthy_shutdown_is_not_forced left a 30 s one armed, and
    only the next test's re-arm cancelled it, so `-k healthy` or `--lf` with a
    slow test after it lost the run."""
    yield
    from wingman.shutdown import cancel_shutdown_watchdog, cancel_signal_ack_watchdog
    cancel_shutdown_watchdog()
    cancel_signal_ack_watchdog()


def test_a_healthy_shutdown_is_not_forced():
    """The timer must not fire when cleanup finishes normally — a watchdog that
    kills healthy exits is worse than the hang it guards."""
    with mock.patch("os._exit") as exit_:
        arm_shutdown_watchdog(timeout_s=30.0)
        time.sleep(0.2)
        exit_.assert_not_called()


def test_a_stalled_shutdown_is_forced():
    with mock.patch("os._exit") as exit_:
        arm_shutdown_watchdog(timeout_s=0.1)
        time.sleep(0.6)
        exit_.assert_called_once_with(2)


def test_the_stall_dumps_thread_stacks_before_exiting():
    """The dump is the whole point: the live hang left NO record of where it
    stuck, which is why it could not be diagnosed."""
    with mock.patch("os._exit"), \
         mock.patch("faulthandler.dump_traceback") as dump:
        arm_shutdown_watchdog(timeout_s=0.1)
        time.sleep(0.6)
        assert dump.called, "forced exit without recording where it hung"
        assert dump.call_args.kwargs.get("all_threads") is True, \
            "dumped one thread — the hang is in whichever thread is stuck"


def test_the_timer_is_a_daemon():
    """It must not itself keep a healthy interpreter alive."""
    others = set(_watchdog_timers())
    with mock.patch("os._exit"):
        arm_shutdown_watchdog(timeout_s=30.0)
    timers = _watchdog_timers(others)
    assert timers, "no watchdog timer was armed"
    assert all(t.daemon for t in timers), "a non-daemon watchdog blocks exit"


def test_the_dump_goes_to_the_log_file_not_only_stderr(tmp_path):
    """An unattended soak has no terminal. If the dump only reached stderr it
    would be lost exactly when it matters."""
    log_file = tmp_path / "w.log"
    handler = logging.FileHandler(log_file, encoding="utf-8")
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        with mock.patch("os._exit"), \
             mock.patch("faulthandler.dump_traceback") as dump:
            arm_shutdown_watchdog(timeout_s=0.1)
            time.sleep(0.6)
        streams = [c.kwargs.get("file") for c in dump.call_args_list]
        assert any(getattr(s, "name", None) == str(log_file) for s in streams), \
            "the dump never reached the log file"
    finally:
        root.removeHandler(handler)
        handler.close()


def test_the_watchdog_can_be_cancelled():
    """ADR 124. STANDBY is an unbounded wait BY DESIGN — the operator flies for
    as long as they like — and it sits inside the same `finally` block the
    watchdog is armed in. On 2026-09-05 10:45:17 the watchdog fired on a live
    standby and force-exited it, taking the SAF-010 handback with it."""
    from wingman.shutdown import cancel_shutdown_watchdog
    with mock.patch("os._exit") as exit_:
        arm_shutdown_watchdog(timeout_s=0.1)
        cancel_shutdown_watchdog()
        time.sleep(0.6)
        exit_.assert_not_called()


def test_cancelling_twice_is_harmless():
    from wingman.shutdown import cancel_shutdown_watchdog
    cancel_shutdown_watchdog()
    cancel_shutdown_watchdog()


def test_arming_replaces_a_previous_watchdog():
    """The standby path re-arms for the bounded close that follows the second
    Backspace. A second timer must not leave the first one running."""
    from wingman.shutdown import cancel_shutdown_watchdog
    others = set(_watchdog_timers())
    with mock.patch("os._exit"):
        arm_shutdown_watchdog(timeout_s=30.0)
        first = _watchdog_timers(others)
        arm_shutdown_watchdog(timeout_s=30.0)
        second = _timers_after_replacing(first, others)
    assert len(first) == 1 and len(second) == 1, \
        f"timers leaked: {len(first)} then {len(second)}"
    cancel_shutdown_watchdog()


def _watchdog_timers(others=frozenset()):
    """Live timers, less `others`: those alive before the test armed anything.

    The count is process-wide, so a timer another test left running inflated it
    ("timers leaked: 2 then 1" in a full make test, 2026-11-28; CR-021-04).
    """
    return [t for t in threading.enumerate()
            if isinstance(t, threading.Timer) and t.is_alive() and t not in others]


def _timers_after_replacing(previous, others=frozenset()):
    """Live timers once the replaced ones have had time to exit.

    cancel() only sets the timer's event; its thread exits a moment later, so
    counting straight after a re-arm can still see the replaced timer alive
    (measured in a full `make test` run: "timers leaked: 1 then 2"). A timer
    that really was cancelled exits well inside the join. One that was not,
    the leak these tests exist to catch, is still waiting out its 30 s, stays
    alive, and still fails the count.
    """
    for t in previous:
        t.join(timeout=2.0)
    return _watchdog_timers(others)


# ADR 121, 2026-09-11 addendum: a SIGTERM produced no break out of the main
# loop for 75+ seconds despite the loop ticking normally throughout, and
# `arm_shutdown_watchdog` never got a chance to fire because the code that
# arms it (the `finally:` block) was never reached. `arm_signal_ack_watchdog`
# closes the narrower case — the handler runs and sets exit_requested, and
# something downstream still fails to act on it in time — by arming from
# inside the handler itself rather than waiting for the loop to react.

from wingman.shutdown import (  # noqa: E402
    arm_signal_ack_watchdog,
    cancel_shutdown_watchdog,
    cancel_signal_ack_watchdog,
)


def test_signal_ack_watchdog_fires_when_nothing_cancels_it():
    """The exact failure mode observed 2026-09-11: the handler ran, but
    cleanup never started to cancel this timer."""
    with mock.patch("os._exit") as exit_:
        arm_signal_ack_watchdog("SIGTERM", timeout_s=0.1)
        time.sleep(0.6)
        exit_.assert_called_once_with(2)


def test_signal_ack_watchdog_names_the_signal_and_bound_in_the_log(caplog):
    with mock.patch("os._exit"):
        with caplog.at_level(logging.ERROR):
            arm_signal_ack_watchdog("SIGTERM", timeout_s=0.1)
            time.sleep(0.6)
    assert any("SIGTERM" in r.message for r in caplog.records)


def test_signal_ack_watchdog_dumps_thread_stacks_before_exiting():
    with mock.patch("os._exit"), \
         mock.patch("faulthandler.dump_traceback") as dump:
        arm_signal_ack_watchdog("SIGTERM", timeout_s=0.1)
        time.sleep(0.6)
        assert dump.called
        assert dump.call_args.kwargs.get("all_threads") is True


def test_signal_ack_watchdog_is_a_daemon():
    others = set(_watchdog_timers())
    with mock.patch("os._exit"):
        arm_signal_ack_watchdog("SIGTERM", timeout_s=30.0)
    timers = _watchdog_timers(others)
    assert timers, "no signal-ack watchdog timer was armed"
    assert all(t.daemon for t in timers)
    cancel_signal_ack_watchdog()


def test_signal_ack_watchdog_can_be_cancelled_directly():
    with mock.patch("os._exit") as exit_:
        arm_signal_ack_watchdog("SIGTERM", timeout_s=0.1)
        cancel_signal_ack_watchdog()
        time.sleep(0.6)
        exit_.assert_not_called()


def test_cancelling_signal_ack_watchdog_twice_is_harmless():
    cancel_signal_ack_watchdog()
    cancel_signal_ack_watchdog()


def test_arming_the_shutdown_watchdog_cancels_a_pending_signal_ack_watchdog():
    """The moment cleanup legitimately begins — for any reason — the narrower
    signal-ack guard has nothing left to guard. If it stayed armed it would
    force-exit a session that was already shutting down normally, just more
    slowly than SIGNAL_ACK_WATCHDOG_S allows."""
    with mock.patch("os._exit") as exit_:
        arm_signal_ack_watchdog("SIGTERM", timeout_s=0.1)
        arm_shutdown_watchdog(timeout_s=30.0)
        time.sleep(0.6)
        exit_.assert_not_called()
    cancel_shutdown_watchdog()


def test_arming_signal_ack_watchdog_replaces_a_previous_one():
    """Mirrors test_arming_replaces_a_previous_watchdog for the older
    watchdog: a repeat signal must not leave a first timer running
    alongside a second — found alongside the STANDBY gap below, since both
    stem from the same 'who cancels this' question."""
    others = set(_watchdog_timers())
    with mock.patch("os._exit"):
        arm_signal_ack_watchdog("SIGTERM", timeout_s=30.0)
        first = _watchdog_timers(others)
        arm_signal_ack_watchdog("SIGTERM", timeout_s=30.0)
        second = _timers_after_replacing(first, others)
    assert len(first) == 1 and len(second) == 1, \
        f"timers leaked: {len(first)} then {len(second)}"
    cancel_signal_ack_watchdog()


def test_signal_ack_watchdog_does_not_fire_after_cleanup_supersedes_it():
    """Same as above, phrased as the regression this exists to prevent: a
    healthy shutdown that merely takes longer than 10s to notice the signal
    must not be killed by the narrower watchdog once the wider one is active."""
    with mock.patch("os._exit") as exit_:
        arm_signal_ack_watchdog("SIGTERM", timeout_s=0.2)
        time.sleep(0.1)
        arm_shutdown_watchdog(timeout_s=30.0)
        time.sleep(0.4)
        exit_.assert_not_called()
    cancel_shutdown_watchdog()
