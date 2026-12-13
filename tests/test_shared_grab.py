"""Future 020 item 5: one connection for thread grabs, and frame identity."""

import logging
import threading

import numpy as np

from wingman.capture import Capture, GrabCensus, _MssBackend, _SharedGrabber
from wingman.config_schema import schema_default

RECT = {"left": 0, "top": 0, "width": 64, "height": 48}


class _FakeSct:
    """Stands in for an mss context: one per 'connection'."""

    opened = 0

    def __init__(self, frames, fail_first=0, threads=None):
        type(self).opened += 1
        self._frames = frames
        self._fail = fail_first
        self.threads = threads if threads is not None else set()
        self.closed = False

    def grab(self, _rect):
        self.threads.add(threading.current_thread().name)
        if self._fail:
            self._fail -= 1
            raise OSError("lost connection")
        return self._frames.pop(0) if self._frames else np.zeros((48, 64, 4), np.uint8)

    def close(self):
        self.closed = True


def _frame(v):
    return np.full((48, 64, 4), v, np.uint8)


def test_grabs_share_one_connection_and_run_on_the_grabbers_thread():
    threads = set()
    made = []

    def factory():
        made.append(_FakeSct([_frame(i) for i in range(10)], threads=threads))
        return made[-1]

    g = _SharedGrabber(":3", lambda: RECT, mss_factory=factory)
    g.start()
    try:
        frames = [g.grab() for _ in range(10)]
    finally:
        g.stop()
    assert [int(f[0, 0, 0]) for f in frames] == list(range(10))
    assert frames[0].shape == (48, 64, 3), "BGR, as the per-call grab returns"
    assert g.connections_opened == 1
    assert threads == {"shared-grabber"}
    assert made[0].closed, "the grabber closes its connection when it stops"


def test_a_failed_grab_returns_none_and_reconnects_next_time():
    made = []

    def factory():
        made.append(_FakeSct([_frame(7)], fail_first=1 if not made else 0))
        return made[-1]

    g = _SharedGrabber(":3", lambda: RECT, mss_factory=factory)
    g.start()
    try:
        assert g.grab() is None
        assert int(g.grab()[0, 0, 0]) == 7
    finally:
        g.stop()
    assert g.connections_opened == 2
    assert made[0].closed


def test_a_stopped_grabber_is_unavailable():
    g = _SharedGrabber(":3", lambda: RECT, mss_factory=lambda: _FakeSct([]))
    g.start()
    g.stop()
    assert g.grab() is _SharedGrabber.UNAVAILABLE


def test_a_grabber_that_does_not_answer_times_out(caplog):
    release = threading.Event()

    class _Stuck(_FakeSct):
        def grab(self, _rect):
            release.wait(5)
            return _frame(1)

    g = _SharedGrabber(":3", lambda: RECT, timeout_s=0.05, mss_factory=lambda: _Stuck([]))
    g.start()
    try:
        with caplog.at_level(logging.WARNING, logger="wingman.capture"):
            assert g.grab() is _SharedGrabber.UNAVAILABLE
        assert "did not answer within 0.1 s" in caplog.text
    finally:
        release.set()
        g.stop()


def test_the_backend_falls_back_to_its_own_connection(monkeypatch):
    """With the grabber unavailable, grab_from_thread opens a connection for the
    call, as before Future 020."""
    import wingman.capture as capture
    backend = _MssBackend.__new__(_MssBackend)
    backend._display = ":3"
    backend.connections_opened = 0
    backend.get_monitor_rect = lambda: RECT

    class _Ctx(_FakeSct):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.close()

    monkeypatch.setattr(capture, "mss", lambda display=None: _Ctx([_frame(3)]))
    backend._grabber = _SharedGrabber(":3", lambda: RECT, mss_factory=lambda: _FakeSct([]))
    # never started: unavailable
    assert int(backend.grab_from_thread()[0, 0, 0]) == 3
    assert backend.connections_opened == 1


def test_shared_grab_ships_off():
    assert schema_default("nested.shared_grab") is False


# --- the census --------------------------------------------------------------

def test_the_census_numbers_grabs_and_spots_repeats():
    now = [10.0]
    c = GrabCensus(clock=lambda: now[0])
    a, b = _frame(1)[:, :, :3], _frame(2)[:, :, :3]
    i1 = c.note(a)
    now[0] += 0.01
    i2 = c.note(a.copy())
    now[0] += 0.2
    i3 = c.note(a.copy())
    now[0] += 0.1
    i4 = c.note(b)
    assert [i.seq for i in (i1, i2, i3, i4)] == [1, 2, 3, 4]
    assert [i.repeat for i in (i1, i2, i3, i4)] == [False, True, True, False]
    assert round(i3.gap_s, 3) == 0.2
    assert c.last() is i4


def test_last_grab_is_per_thread():
    c = GrabCensus()
    c.note(_frame(1)[:, :, :3])
    seen = []
    t = threading.Thread(target=lambda: seen.append(c.last()))
    t.start()
    t.join()
    assert seen == [None]
    assert c.last().seq == 1


def test_the_census_logs_a_window_and_splits_stale_repeats(caplog):
    now = [0.0]
    c = GrabCensus(clock=lambda: now[0], log_every_s=60.0)
    f = _frame(5)[:, :, :3]
    with caplog.at_level(logging.INFO, logger="wingman.capture"):
        c.note(f)
        now[0] += 0.01
        c.note(f)          # a repeat inside one game frame
        now[0] += 0.3
        c.note(f)          # a stale repeat
        c.note(None)       # a failed grab
        now[0] += 60.0
        c.note(_frame(6)[:, :, :3])
    line = [r.getMessage() for r in caplog.records if r.getMessage().startswith("CAPTURE:")]
    assert len(line) == 1
    assert "5 thread grabs, 1 failed, 2 (40%) repeat the grab before, 1 of them more than 50 ms" in line[0]


def test_capture_records_every_thread_grab():
    cap = Capture.__new__(Capture)
    cap.grab_census = GrabCensus()

    class _B:
        def grab_from_thread(self):
            return _frame(9)[:, :, :3]

    cap._backend = _B()
    cap.grab_from_thread()
    assert cap.last_grab().seq == 1
