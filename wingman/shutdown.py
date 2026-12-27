"""Shutdown in guarded steps (ADR 261), and the watchdogs that bound it (ADR 121, ADR 124).

A key wingman pressed stays down in the X server after wingman exits, so the release
has to run however a session ends (SAF-007). It used to sit behind 26 other statements
in one `finally` block, where an error in any of them skipped it together with the run
file, the stats and the game's close (Code Review 024 CR-024-03).

- ``run_steps`` runs a list of named steps. One that fails is logged, and the rest run.
- ``SessionShutdown`` is that list for a session. ``main()`` hands it what it built.
- The two watchdogs force an exit when a shutdown stalls or never starts. A forced exit
  tries the key release too, on a thread of its own and for one second at most.
"""

from __future__ import annotations

import contextlib
import faulthandler
import json
import logging
import os
import threading
from dataclasses import dataclass, field

from . import machine_card                     # Design 023
from .resource_monitor import read_loadavg
from .suppressed import suppressed_counts

logger = logging.getLogger(__name__)

SHUTDOWN_WATCHDOG_S = 90.0
# 2x the rough worst-case a single tick can legitimately cost under
# starvation, not just "much less than 90s" — analyzer.py's per-tick lock
# acquires (background_ocr 5.0s; ammo/fuel/telemetry/health at 1.0s each) sum
# to roughly 9s in a pathological single tick, and this watchdog must not
# force-exit a merely-slow-but-healthy tick before it ever reaches the
# exit_requested check. Found during code review of the first cut (10.0s,
# no headroom above that ~9s figure) — see ADR 121's 2026-09-11 addendum.
SIGNAL_ACK_WATCHDOG_S = 20.0
# How long a forced exit waits for the key release (ADR 261). The hang that forced the
# exit may hold a lock the release needs, so it is tried and never waited out.
LAST_RELEASE_S = 1.0


# --- the steps ---------------------------------------------------------------

@dataclass
class StepReport:
    """What a run of steps met: the names of those that failed, and a Ctrl-C."""

    failed: "list[str]" = field(default_factory=list)
    interrupted: bool = False


def run_steps(steps) -> StepReport:
    """Run every ``(name, callable)`` in order. A failure costs that step only.

    @relation(SAF-007, scope=function)
    """
    report = StepReport()
    for name, step in steps:
        try:
            step()
        except KeyboardInterrupt:
            # A second, impatient Ctrl-C used to skip all that was left, the key
            # release included.
            report.interrupted = True
            logger.warning("SHUTDOWN: Ctrl-C during '%s' — the rest of the shutdown "
                           "still runs (ADR 261)", name)
        except Exception:
            report.failed.append(name)
            logger.exception("SHUTDOWN: '%s' failed — going on with the rest (ADR 261)", name)
    return report


@dataclass
class SessionParts:
    """What `main()` built that a session's end must put away. None: never built.
    None has a default, so that main() cannot leave one out unnoticed."""

    ctrl: object
    analyzer: object
    tracker: object
    stats_tracker: object
    capture: object
    ammo_events: object
    kill_card: object
    resource_sampler: object
    heap_census: object
    stop_lobby_escape: object                   # a callable: the loop is main()'s
    fast_pullout: object
    score_popup: object
    flight_state: object
    video_recorder: object
    bt_trace_writer: object
    hud_renderer: object
    stuck_modifier_guard: object
    window_frame_guard: object
    takeover_recorder: object
    present_copy_guard: object
    nested_size_guard: object
    pointer_isolated_display: "str | None"
    outputs: tuple      # a replay's or a capture's own files: (name, callable) each
    session_control: object = None


class SessionShutdown:
    """The steps that put one session away, in order.

    The order carries rules, so a new step goes where they put it:

    1. Whatever presses keys outside the controller's writers stops first. Then the
       controller stops its writers and releases every key.
    2. Bounded steps follow: what reads the OCR pool, and the recordings.
    3. Joining the OCR pool is the one step with no limit of its own. It writes the run
       file, so everything that file records is in place before it.
    4. The stats come after it, because the pool may still read the last round's score.
    5. Then the rest, and one more key release for a writer that outlived its stop.

    Closing the game is not here. It comes last of all, once the session's records are on
    disk (`session_end.carry_out`).
    """

    def __init__(self, parts: SessionParts, *, end: "dict | None" = None,
                 keep_hotkeys: bool = False):
        self._p = parts
        self._end = end
        self._keep_hotkeys = keep_hotkeys
        self._stats_extra: dict = {}

    def steps(self) -> "list[tuple[str, object]]":
        p = self._p
        steps: "list[tuple[str, object]]" = []

        def add(name, step):
            steps.append((name, step))

        def put_away(name, part, how="stop"):
            """The part's own method, looked up only when its step runs."""
            if part is not None:
                steps.append((name, lambda: getattr(part, how)()))

        # 1. The keys (SAF-007).
        add("flare trigger", lambda: p.ammo_events.flare_trigger.stop())       # ADR 254
        # Anomaly 014: a thread that only a state change stops, and none comes once the main
        # loop has ended. Standby keeps the process alive, so on 2026-10-25 it pressed ESC
        # into the operator's game 33 times.
        add("lobby escape loop", p.stop_lobby_escape)
        # These two send keys to the game's display themselves (ADR 157, ADR 220).
        put_away("stuck-modifier guard", p.stuck_modifier_guard)
        put_away("window-frame guard", p.window_frame_guard)
        # ADR 099: on a first Backspace the hooks outlive the session, or nothing would be
        # listening for the second. The writers stop and the keys go up all the same.
        add("controller", lambda: p.ctrl.cleanup(keep_hotkeys=self._keep_hotkeys))
        put_away("session control", p.session_control, "stop_after_shutdown")
        if p.pointer_isolated_display is not None:
            add("host pointer", self._give_the_mouse_back)
        # 2. Bounded steps.
        steps.extend(p.outputs)
        # Before the pool's join, which can block: the 2026-08-01 session ended there and
        # lost both of these.
        add("respawn shadow summary", self._respawn_shadow)
        add("health dropout summary", self._health_dropouts)
        put_away("kill card reader", p.kill_card)       # Code Review 019 cycle 19
        put_away("fast pull-out monitor", p.fast_pullout)                      # ADR 230
        put_away("score popup reader", p.score_popup)                          # ADR 238
        put_away("flight state monitor", p.flight_state)                       # ADR 240
        put_away("video recorder", p.video_recorder)                           # Design 012
        put_away("behavior tree trace", p.bt_trace_writer, "close")
        put_away("takeover recorder", p.takeover_recorder)                     # ADR 237
        add("session end record", self._record_the_end)
        add("host readings", self._host_readings)
        # 3. The run file.
        put_away("analyzer", p.analyzer, "cleanup")
        # 4. The stats.
        if p.stats_tracker is not None:
            add("session stats", self._session_stats)
        # 5. The rest. Performance 008's verdict follows the stats, so that a long session
        # ends on the line the leak investigation reads.
        put_away("resource summary", p.resource_sampler, "summarize")
        put_away("heap census", p.heap_census)
        put_away("present-copy guard", p.present_copy_guard)
        put_away("nested-size guard", p.nested_size_guard)
        # The feh window that shows live_hud.png used to survive wingman (2026-09-23).
        put_away("HUD window", p.hud_renderer, "close")
        if hasattr(p.capture, "cleanup"):       # a replay's capture holds nothing open
            put_away("capture", p.capture, "cleanup")
        add("last key release", lambda: p.ctrl.release_every_key("shutdown"))
        return steps

    def _give_the_mouse_back(self) -> None:
        """ADR 156: a click reattaches the operator's mouse itself. This covers one
        that the exit cut short."""
        from .input_linux import set_pointer_isolation_display
        from .pointer_isolation import set_host_pointer_isolated
        display = self._p.pointer_isolated_display
        set_pointer_isolation_display(None)
        restored = set_host_pointer_isolated(display, False)
        if restored:
            logger.info("ADR 156: host pointer reattached on %s (%s)",
                        display, ", ".join(restored))

    def _respawn_shadow(self) -> None:
        """ADR 062 Phase A: how the shadow respawn detector agreed this session."""
        summary = self._p.analyzer.shadow_respawn_summary()
        if summary is not None:
            self._stats_extra["respawn_shadow"] = summary
            logger.info("Shadow respawn detector (ADR 062 Phase A): %s", json.dumps(summary))

    def _health_dropouts(self) -> None:
        """ADR 080: the live-flight health-dropout histogram."""
        summary = self._p.analyzer.health_dropout_summary()
        self._stats_extra["health_dropouts"] = summary
        logger.info("Health dropout histogram (ADR 080): %s", json.dumps(summary))

    def _record_the_end(self) -> None:
        """ADR 260: why the session ended, for the run file."""
        self._p.tracker.session_end = self._end

    def _host_readings(self) -> None:
        """ADR 095, Design 023: the load and the machine card's readings at the end.

        The 2026-08-26 session took them after the run file was written, and its
        record has a load_start and no load_end.
        """
        load = read_loadavg()
        self._p.tracker.set_host_context(load_end=list(load) if load else None,
                                         **machine_card.end_readings())

    def _session_stats(self) -> None:
        p = self._p
        extra = {**self._stats_extra, "suppressed_failures": suppressed_counts()}  # CR-018-17
        p.stats_tracker.finalize(run_id=p.tracker.run_id, extra=extra)
        # Operator, 2026-10-09: the objectives flown through are printed here, as the
        # session's totals, and nowhere else.
        objectives = None
        try:
            objectives = p.ctrl.objective_session_counts()
        except Exception as e:
            logger.warning("Controller: objective_session_counts failed: %s", e)
        p.stats_tracker.print_summary(objectives=objectives)


# --- the forced exit ---------------------------------------------------------

_last_release = None
_shutdown_timer: "threading.Timer | None" = None
_signal_ack_timer: "threading.Timer | None" = None


def set_last_release(release) -> None:
    """Name what releases every key when an exit is forced (SAF-007), or None."""
    global _last_release
    _last_release = release


def _try_last_release() -> None:
    """Release every key before a forced exit, without waiting on whatever hung.

    @relation(SAF-007, scope=function)
    """
    release = _last_release
    if release is None:
        return
    done = threading.Event()

    def _run():
        try:
            release()
            done.set()
        except Exception:
            logger.exception("SHUTDOWN: the key release failed (SAF-007)")

    threading.Thread(target=_run, name="last-key-release", daemon=True).start()
    if done.wait(LAST_RELEASE_S):
        logger.info("SHUTDOWN: every key released before the forced exit (SAF-007)")
    else:
        logger.error("SHUTDOWN: the key release did not finish in %.0f s — a key may stay "
                     "down in the game's display (SAF-007)", LAST_RELEASE_S)


def _dump_stacks_and_force_exit(banner: str) -> None:
    """Shared tail for both watchdogs below: log, dump every thread to the
    log FILE (not just stderr — an unattended soak has no terminal), release
    the keys, then os._exit(2). ADR 121 D2/D3: the dump is the only record of
    where a hang stuck, and os._exit (not sys.exit) is deliberate — normal
    shutdown is by definition not happening, so anything that runs atexit
    handlers or joins threads would stick in the same place this is guarding
    against. ADR 261: the release has a thread and a limit of its own for the
    same reason.
    """
    try:
        logger.error(banner)
        for h in list(logger.handlers) + list(logging.getLogger().handlers):
            with contextlib.suppress(Exception):
                h.flush()
        for h in logging.getLogger().handlers:
            stream = getattr(h, "stream", None)
            if stream is not None and not stream.closed:
                with contextlib.suppress(Exception):
                    faulthandler.dump_traceback(file=stream, all_threads=True)
                    stream.flush()
        _try_last_release()
    finally:
        os._exit(2)


def arm_shutdown_watchdog(timeout_s: float = SHUTDOWN_WATCHDOG_S) -> None:
    """Force an exit if cleanup stalls, dumping every thread first. ADR 121.

    Observed 2026-09-05: wingman took SIGTERM, stopped logging on the
    same second, never wrote "Exit requested, shutting down", and was still
    alive five minutes later. It had to be SIGKILLed, so no session summary and
    no stats JSON were written — and the next start rotated its log away. The
    overnight session left exactly that signature: no archive, no stats.

    A hung shutdown is worse than a crash. A crash leaves a traceback; this
    leaves nothing at all, and silently destroys the soak data ADR 106 needs.

    Not reproducible on demand — a fresh session SIGTERMs cleanly in about 3 s
    — so this captures evidence rather than guessing at a cause. The daemon
    timer does not hold up a healthy exit.
    """
    global _shutdown_timer
    cancel_shutdown_watchdog()
    # Cleanup has legitimately begun by definition of being called — whatever
    # was guarding against the signal never being noticed has nothing left to
    # guard. See arm_signal_ack_watchdog. This is the ONLY place that cancels
    # it on the normal path; every call site of THIS function (main's
    # finally:, STANDBY's second Backspace, the Ctrl-C race handler) inherits
    # the cancellation for free.
    cancel_signal_ack_watchdog()
    _shutdown_timer = _start_timer(
        timeout_s, f"SHUTDOWN WATCHDOG: cleanup still running after {timeout_s:.0f}s — "
        "dumping all thread stacks and forcing exit")


def cancel_shutdown_watchdog() -> None:
    """Disarm the watchdog. ADR 124.

    STANDBY parks the process for as long as the operator wants to fly, so it
    is an unbounded wait BY DESIGN — not a stalled cleanup. The watchdog was
    armed at the top of the same `finally` block and killed a live standby
    after 90 s on 2026-09-05, taking the SAF-010 handback with it.
    """
    global _shutdown_timer
    timer, _shutdown_timer = _shutdown_timer, None
    if timer is not None:
        timer.cancel()


def arm_signal_ack_watchdog(signal_name: str, timeout_s: float = SIGNAL_ACK_WATCHDOG_S) -> None:
    """Force an exit if a termination signal ran its handler but nothing
    downstream ever noticed. ADR 121 (2026-09-11 addendum).

    `arm_shutdown_watchdog` bounds cleanup once the main loop has already
    broken out of `while True:` — it is armed from the `finally:` block that
    only runs after that break happens. On 2026-09-11 a SIGTERM produced no
    such break for 75+ seconds: the loop kept ticking normally, once a
    second, and `exit_requested.is_set()` — checked unconditionally at the
    top of every tick, before anything else — never once returned True. The
    90 s watchdog could not help, because the code that arms it was never
    reached.

    This is armed from INSIDE the SIGTERM/SIGHUP handler itself, the instant
    `exit_requested.set()` runs, instead of waiting for the loop to react to
    it. If `arm_shutdown_watchdog` fires first for any reason — the loop DID
    break, or STANDBY's own close path ran — it cancels this timer there,
    because that is exactly the signal that cleanup has legitimately begun.

    CALLERS MUST STAND THIS DOWN before entering any state where
    exit_requested is deliberately not honored — STANDBY's parked wait for a
    second Backspace does not check exit_requested at all, and does not run
    through `arm_shutdown_watchdog` until that second Backspace arrives. A
    code-review pass on the first cut of this function found exactly that
    gap: a signal arriving while parked in STANDBY force-killed the session
    10s later with no cleanup, reproducing the ADR 124 incident on a 9x
    shorter fuse. STANDBY's entry now calls cancel_signal_ack_watchdog
    explicitly, immediately after its existing cancel_shutdown_watchdog call.

    Still much shorter than the 90 s cleanup watchdog, deliberately: noticing
    a flag at the top of a roughly 1.5 s tick loop should cost about one tick,
    not most of a minute. Reusing SHUTDOWN_WATCHDOG_S here would let this
    watchdog sleep through the exact failure it exists to catch.

    This does NOT cover a signal that never reaches this handler at all — a
    check that only runs once the handler has already run cannot detect the
    handler not running. Per the 2026-09-11 log (no "Exit requested" line for
    75+ seconds against a ~1 s tick cadence), that non-delivery case is the
    more likely explanation for the incident that motivated this, and it
    stays open. This closes the narrower case — the handler runs, the flag is
    set, and something downstream still fails to act on it in time — which is
    strictly worth closing regardless of which one actually happened.
    """
    global _signal_ack_timer
    cancel_signal_ack_watchdog()
    _signal_ack_timer = _start_timer(
        timeout_s, f"SIGNAL ACK WATCHDOG: {signal_name} was handled {timeout_s:.0f}s ago "
        "but cleanup never started — dumping all thread stacks and forcing exit")


def cancel_signal_ack_watchdog() -> None:
    """Stand the signal-ack watchdog down. Safe to call whether or not one is armed."""
    global _signal_ack_timer
    timer, _signal_ack_timer = _signal_ack_timer, None
    if timer is not None:
        timer.cancel()


def _start_timer(timeout_s: float, banner: str) -> threading.Timer:
    timer = threading.Timer(timeout_s, lambda: _dump_stacks_and_force_exit(banner))
    timer.daemon = True
    timer.start()
    return timer
