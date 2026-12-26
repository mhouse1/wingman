"""ADR 254: the flare burst goes out when the incoming warning is read.

The trigger thread drops the flares; the main loop's pickup answers the same edge with
the roll, the special weapon and the drone. One detection is one burst and one roll,
whoever gets to it first.
"""

import threading
import time
from pathlib import Path

from tests.test_tick_handlers import _AmmoAnalyzerStub, _AmmoCtrlStub, _StatsStub

REPO = Path(__file__).resolve().parent.parent


class _Analyzer(_AmmoAnalyzerStub):
    """A cache a detection can land in while the trigger watches it."""

    def __init__(self):
        super().__init__()
        self.lock_warning = False
        self.marks = (0.0, 0.0, 0.0)

    def land(self, ts: float) -> None:
        self.marks = (ts - 0.2, ts - 0.1, time.time())
        self._incoming = True
        self._incoming_ts = ts

    def incoming_is_lock_warning(self):
        return self.lock_warning

    def get_incoming_latency_marks(self):
        return self.marks


class _Ctrl(_AmmoCtrlStub):
    def __init__(self):
        super().__init__()
        self._count_lock = threading.Lock()
        self.flares_deployed = 0

    def deploy_flares(self, **kw):
        with self._count_lock:
            self.flares_deployed += 1


class _Perf:
    def __init__(self):
        self.reactions, self.segments = [], []

    def record_reaction(self, seconds):
        self.reactions.append(seconds)

    def record_reaction_segments(self, **segments):
        self.segments.append(segments)


def _handler(analyzer, ctrl, perf=None, stats=None):
    from wingman.tick_handlers import AmmoEventsHandler
    return AmmoEventsHandler(analyzer, ctrl, {"no_missiles_abort_grace_s": 0.0},
                             perf_tracker=perf, stats_tracker=stats)


def _wait(cond, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.005)
    return bool(cond())


def test_the_burst_goes_out_without_waiting_for_the_main_loop():
    a, c = _Analyzer(), _Ctrl()
    h = _handler(a, c)
    h.flare_trigger.start({})
    try:
        a.land(100.0)
        assert _wait(lambda: c.flares_deployed >= 1, timeout=1.0), "the trigger dropped no flare"
        assert not getattr(c, "flare_rolls", []), "the roll is the main loop's to start"
    finally:
        h.flare_trigger.stop()
    assert h.deploy_flares_on_new_incoming() is True         # the main loop answers the edge
    assert len(c.flare_rolls) == 1
    assert c.flare_rolls[0].wait(timeout=3.0), "the burst never reported its last flare"
    assert c.flares_deployed == 3
    assert h.deploy_flares_on_new_incoming() is False        # and only once


def test_one_detection_drops_one_burst_however_the_callers_race():
    a, c, stats = _Analyzer(), _Ctrl(), _StatsStub()
    h = _handler(a, c, stats=stats)
    a.land(100.0)
    barrier = threading.Barrier(8)

    def call():
        barrier.wait()
        h.flare_trigger.fire()

    callers = [threading.Thread(target=call) for _ in range(8)]
    for t in callers:
        t.start()
    for t in callers:
        t.join()
    assert h.deploy_flares_on_new_incoming() is True
    assert h.deploy_flares_on_new_incoming() is False
    assert len(c.flare_rolls) == 1
    assert c.flare_rolls[0].wait(timeout=3.0)
    assert c.flares_deployed == 3
    assert stats.events == ["flare_burst_deployed"]


def test_a_lock_warning_drops_no_flares_and_the_main_loop_still_rolls():
    a, c = _Analyzer(), _Ctrl()
    a.lock_warning = True
    h = _handler(a, c)
    a.land(100.0)
    assert h.flare_trigger.fire() is True
    assert h.deploy_flares_on_new_incoming() is True
    assert c.flare_rolls[0].is_set(), "a held alert's roll waits for no flares"
    time.sleep(0.1)
    assert c.flares_deployed == 0


def test_the_respawn_grace_takes_the_edge_and_answers_nothing():
    a, c = _Analyzer(), _Ctrl()
    h = _handler(a, c)
    h.suppress_after_respawn(60.0)
    a.land(100.0)
    assert h.flare_trigger.fire() is False
    assert h.deploy_flares_on_new_incoming() is False
    assert h.last_incoming_alert_ts == 100.0, "ADR 143 still sees the alert"
    assert c.flares_deployed == 0
    assert not getattr(c, "flare_rolls", [])


def test_the_dispatch_is_timed_where_the_flares_go_out():
    """ADR 096's dispatch ends at the trigger, not at the main loop's later pickup."""
    a, c, perf = _Analyzer(), _Ctrl(), _Perf()
    h = _handler(a, c, perf=perf)
    h.flare_trigger.start({})
    try:
        a.land(time.time())
        assert _wait(lambda: perf.segments, timeout=1.0)
        time.sleep(0.5)                                      # the main loop comes round later
        assert h.deploy_flares_on_new_incoming() is True
    finally:
        h.flare_trigger.stop()
    assert len(perf.segments) == 1
    assert perf.segments[0]["dispatch"] < 0.4


def test_a_zero_poll_starts_no_thread_and_stop_ends_the_thread():
    a, c = _Analyzer(), _Ctrl()
    off = _handler(a, c).flare_trigger
    off.start({"incoming_detection": {"flare_trigger_poll_s": 0}})
    assert off._thread is None
    on = _handler(a, c).flare_trigger
    on.start({})
    thread = on._thread
    assert thread is not None and thread.is_alive()
    on.stop()
    assert not thread.is_alive()


def test_the_main_loop_never_waits_long_for_the_trigger():
    """CLAUDE.md: a lock a background thread holds is taken with a timeout on the main loop;
    the edge is answered at the next pickup."""
    a, c = _Analyzer(), _Ctrl()
    h = _handler(a, c)
    a.land(100.0)
    lock = h.flare_trigger._lock
    lock.acquire()
    try:
        started = time.monotonic()
        assert h.deploy_flares_on_new_incoming() is False
        assert time.monotonic() - started < 2.0
    finally:
        lock.release()
    assert h.deploy_flares_on_new_incoming() is True


def test_main_starts_the_trigger():
    """Its stop, before the controller's cleanup, is in test_session_shutdown.py."""
    src = (REPO / "wingman" / "main.py").read_text(encoding="utf-8")
    assert "ammo_events.flare_trigger.start(cfg)" in src
