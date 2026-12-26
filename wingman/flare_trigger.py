"""ADR 254: the flare burst goes out when the incoming warning is read, not when the
main loop next comes round.

The main loop noticed a new detection only at the top of a tick, in its wait for
telemetry and in the end-of-tick wait. On a host whose battle ticks run past the loop
interval there is no end-of-tick wait, and a detection that lands after the telemetry
wait waited for the next tick: ADR 096's `dispatch`, 1.3 to 1.7 s at the median on
Impulse (Performance 016).

`FlareTrigger` owns the flare half of an alert edge: one burst a detection, the
post-respawn grace, the holds (LOCK WARNING, ADR 201; a KF-21's lit special, ADR 198),
the reaction records and the burst itself. It is safe from any thread. Its own thread
polls the cached detection every `incoming_detection.flare_trigger_poll_s`; 0 leaves
the flares to the main loop's pickup, as before. The steering half of the edge (the
flare roll, the special weapon, the drone) stays on the main loop, which takes the
edge with `take_edge()`.
"""

from __future__ import annotations

import logging
import threading
import time

from .config_schema import schema_default
from .suppressed import log_suppressed

logger = logging.getLogger(__name__)

# A main-loop caller waits no longer than this for the trigger thread to finish an edge
# (CLAUDE.md, lock acquire timeout on main-loop paths); the edge is taken next pickup.
_LOCK_TIMEOUT_S = 0.5


class FlareTrigger:
    """The flare half of an alert edge, from the trigger thread or the main loop.

    `held_why()` names why this alert drops no flares, or returns None;
    `ignore_until()` is when the post-respawn grace ends (`time.time()`).
    """

    def __init__(self, analyzer, ctrl, *, held_why, ignore_until, perf=None, stats=None):
        self._analyzer = analyzer
        self._ctrl = ctrl
        self._held_why = held_why
        self._ignore_until = ignore_until
        self._perf = perf
        self._stats = stats
        self._lock = threading.Lock()
        self._last_ts = 0.0             # the newest detection taken, flares or not
        self._edge = None               # the burst's done event, until the main loop takes it
        self._stop = threading.Event()
        self._thread: "threading.Thread | None" = None

    @property
    def last_alert_ts(self) -> float:
        """The cache timestamp of the newest alert edge taken (ADR 143 reads it)."""
        return self._last_ts

    def fire(self) -> bool:
        """Take a new alert edge if there is one and drop its flares unless they are held.
        True when an edge was taken for the main loop to answer."""
        if not self._lock.acquire(timeout=_LOCK_TIMEOUT_S):
            logger.warning("FlareTrigger: lock timeout - the other caller has the edge")
            return False
        try:
            detected, _, _ = self._analyzer.get_incoming_cache_result()
            incoming_ts = self._analyzer.get_incoming_cache_timestamp()
            if not (detected and incoming_ts > self._last_ts):
                return False
            self._last_ts = incoming_ts
            grace_s = self._ignore_until() - time.time()
            if grace_s > 0:
                logger.debug("Missile alert suppressed — post-respawn grace period (%.1fs remaining)",
                             grace_s)
                return False
            held_why = self._held_why()
            done = threading.Event()
            if held_why:
                # ADR 198/200: no flares. The roll, the evade and the jet's own
                # presses still answer the alert.
                logger.info("\033[95m🚀 INCOMING MISSILE DETECTED - flares held: "
                            "%s\033[0m", held_why)
                done.set()
            else:
                logger.info("\033[95m🚀 INCOMING MISSILE DETECTED - Deploying flares\033[0m")
                self._record(incoming_ts)
                threading.Thread(target=self._burst, args=(done,), name="FlareBurst",
                                 daemon=True).start()
            self._edge = done
            return True
        finally:
            self._lock.release()

    def take_edge(self) -> "threading.Event | None":
        """The edge the main loop has not answered yet: the event its burst sets once the
        last flare is out (already set when the flares were held), or None."""
        if not self._lock.acquire(timeout=_LOCK_TIMEOUT_S):
            return None
        try:
            edge, self._edge = self._edge, None
            return edge
        finally:
            self._lock.release()

    def _record(self, incoming_ts: float) -> None:
        """The reaction, its ADR 096 split, and the session's burst count."""
        if self._perf is not None:
            now = time.time()
            try:
                self._perf.record_reaction(now - incoming_ts)
            except Exception as e:
                logger.warning("PerformanceTracker: record_reaction failed: %s", e)
            # ADR 096: split that total into detector versus dispatch. Guarded
            # separately so a diagnostic failure cannot cost the flare burst,
            # and skipped when the marks are absent (pre-instrumentation logs).
            try:
                frame_ts, pass_ts, detect_done_ts = self._analyzer.get_incoming_latency_marks()
                if frame_ts and detect_done_ts and detect_done_ts >= pass_ts:
                    self._perf.record_reaction_segments(
                        capture_to_pass=max(0.0, pass_ts - frame_ts),
                        detect=max(0.0, detect_done_ts - pass_ts),
                        dispatch=max(0.0, now - detect_done_ts))
                    logger.debug(
                        "ADR096 reaction split: capture->pass %.3fs, detect %.3fs, "
                        "dispatch %.3fs (total %.3fs)",
                        pass_ts - frame_ts, detect_done_ts - pass_ts,
                        now - detect_done_ts, now - frame_ts)
            except Exception as e:
                logger.debug("ADR096: reaction split unavailable: %s", e)
        if self._stats is not None:
            self._stats.on_event("flare_burst_deployed", time.time())

    def _burst(self, done: threading.Event) -> None:
        """Three flares 0.3 s apart; `done` is set once the last is out (FR-011)."""
        try:
            for n in range(3):
                if n:
                    time.sleep(0.3)
                self._ctrl.deploy_flares(hold_seconds=0.05, block=True, ignore_cancel=True)
        finally:
            # FR-011: the roll holds flare_roll_after_s from the last flare.
            done.set()
        time.sleep(0.3)
        logger.info("\033[95m🚀 Flare burst complete\033[0m")

    # -- the trigger thread ---------------------------------------------------

    def start(self, cfg: "dict | None" = None) -> None:
        """Poll for new edges on a thread of its own, every
        `incoming_detection.flare_trigger_poll_s` of `cfg`; 0 starts nothing."""
        section = (cfg or {}).get("incoming_detection") or {}
        poll_s = float(section.get("flare_trigger_poll_s",
                                   schema_default("incoming_detection.flare_trigger_poll_s")))
        if poll_s <= 0 or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, args=(poll_s,), name="FlareTrigger",
                                        daemon=True)
        self._thread.start()
        logger.info("Flare trigger: the burst goes out when the warning is read, polled every "
                    "%.0f ms (ADR 254)", poll_s * 1000.0)

    def _run(self, poll_s: float) -> None:
        while not self._stop.wait(timeout=poll_s):
            try:
                self.fire()
            except Exception as exc:
                log_suppressed(logger, "flare_trigger", exc)

    def stop(self) -> None:
        """Stop the trigger thread (cleanup); a burst already under way finishes."""
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=1.0)
