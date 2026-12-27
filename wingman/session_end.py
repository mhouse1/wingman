"""How a session ends (ADR 260): the reasons, the decision, and the one function that acts on it.

Every way out of the main loop names a reason from the table below. A reason says
what is closed and whether ``make r`` starts another session; ``decide`` turns it
into an ``Ending`` with the facts of the moment, and ``carry_out`` does what the
ending says. The ending goes in the log as one SESSION END line and in the run
file as ``end``.

Four reasons are failures nobody asked for: the liveness guard, the memory guard,
the startup stall and an unhandled exception. They used to leave the game open and
end ``make r``'s loop, which cost an unattended run the rest of its night (Code
Review 024 CR-024-01). They now close the game and relaunch, within a limit, and
never over the operator:

- not while the operator holds the lobby or the round, nor soon after a key or a
  click of theirs on the game's window. On 2026-12-09 two such exits came while
  the operator was using the game's menus by hand;
- not past ``RecoveryLimit``, so a fault that repeats cannot loop;
- not when the operator asked to stop, or no ``make r`` loop is waiting.

When one of these holds, the session stops as it always did: the game stays open.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, replace

from . import session_cycle, shutdown
from .config_schema import schema_default
from .game_shutdown import GamePresenceWatch, close_game, close_nested_display, find_game_pids
from .keybindings import FINISH_ROUND_THEN_EXIT
from .score_ingest import ingest_scores

logger = logging.getLogger(__name__)

# What an ending closes.
GAME = "game"               # MetalStorm, then the nested display that hosts it
DISPLAY = "display"         # the nested display alone: the game has already gone
NOTHING = "nothing"

# Whether make r starts another session.
NEVER = "never"
ALWAYS = "always"
RECOVERY = "recovery"       # a failure: within the limit, and never over the operator


@dataclass(frozen=True)
class EndReason:
    """One row of the table: why a session ends, and what that calls for."""

    name: str
    closes: str
    relaunch: str = NEVER
    detail: str = ""        # this session's own particulars, for the log and the run file

    def because(self, detail: object) -> "EndReason":
        """This reason, with what happened this time."""
        return replace(self, detail=str(detail))


# The operator's stops. 'z' closes everything (ADR 094); Backspace leaves the game
# up for them to fly until a second press (ADR 099); a signal or Ctrl-C leaves all up.
FINISH_ROUND = EndReason("finish_round", GAME)
STOP_NOW = EndReason("stop_now", GAME)
STANDBY = EndReason("standby", NOTHING)
EXIT_REQUESTED = EndReason("exit_requested", NOTHING)
INTERRUPTED = EndReason("interrupted", NOTHING)
# Planned restarts: ADR 202's cycle, and the update a fresh launch loads (ADR 093).
SESSION_CYCLE = EndReason("session_cycle", GAME, ALWAYS)
UPDATE_RELOAD = EndReason("update_reload", GAME, ALWAYS)
# The game cannot play on: it left by itself (ADR 105), or needs an update (ADR 093).
GAME_GONE = EndReason("game_gone", DISPLAY)
UPDATE_REQUIRED = EndReason("update_required", GAME)
# Failures (ADR 260).
LIVENESS_GUARD = EndReason("liveness_guard", GAME, RECOVERY)
MEMORY_GUARD = EndReason("memory_guard", GAME, RECOVERY)
STARTUP_STALL = EndReason("startup_stall", GAME, RECOVERY)
CRASH = EndReason("crash", GAME, RECOVERY)
# Diagnostic and test runs.
EJECT_STUCK = EndReason("eject_stuck", NOTHING)             # Anomaly 003, --record-session
REPLAY_FINISHED = EndReason("replay_finished", NOTHING)
CAPTURE_FINISHED = EndReason("capture_finished", NOTHING)

REASONS = (FINISH_ROUND, STOP_NOW, STANDBY, EXIT_REQUESTED, INTERRUPTED, SESSION_CYCLE, UPDATE_RELOAD,
           GAME_GONE, UPDATE_REQUIRED, LIVENESS_GUARD, MEMORY_GUARD, STARTUP_STALL, CRASH,
           EJECT_STUCK, REPLAY_FINISHED, CAPTURE_FINISHED)


def finish_round_reason(cycle) -> EndReason:
    """The finish-round stop is the cycle's own or the operator's 'z' (ADR 202)."""
    return SESSION_CYCLE if cycle.should_restart(True) else FINISH_ROUND


@dataclass(frozen=True)
class Ending:
    """What one session's end does. ``why`` says why it relaunches, or why it does not."""

    reason: EndReason
    closes: str = NOTHING
    relaunch: bool = False
    why: str = ""

    @property
    def standby(self) -> bool:
        return self.reason.name == STANDBY.name

    def cancelled(self, why: str) -> "Ending":
        """This ending once the operator has said stop: no relaunch, and a failure
        leaves the game open, as it does whenever it does not relaunch."""
        if not self.relaunch:
            return self
        closes = NOTHING if self.reason.relaunch == RECOVERY else self.closes
        ending = replace(self, relaunch=False, closes=closes, why=why)
        logger.info("%s", ending.line())
        return ending

    def record(self) -> dict:
        """The run file's ``end`` block: what was decided. A stop asked for later, during
        the shutdown or the wait, still cancels the relaunch, and only the log says so."""
        return {"reason": self.reason.name, "detail": self.reason.detail or None,
                "closes": self.closes, "relaunch": self.relaunch, "why": self.why or None}

    def line(self) -> str:
        what = f"SESSION END: {self.reason.name}"
        if self.reason.detail:
            what += f" ({self.reason.detail})"
        done = {GAME: "closing MetalStorm", DISPLAY: "closing the empty nested display",
                NOTHING: "leaving everything open"}[self.closes]
        if self.relaunch:
            done += ", then relaunching"
        elif self.reason.relaunch != NEVER:
            done += ", no relaunch"
        return f"{what} - {done}" + (f": {self.why}" if self.why else "") + " (ADR 260)"

    def log(self) -> None:
        if self.reason.relaunch != RECOVERY:
            logger.info("%s", self.line())
        elif self.relaunch:
            logger.warning("\033[93m🔁 %s\033[0m", self.line())
        else:
            logger.error("%s", self.line())


def prepare_session(cfg, *, live: bool):
    """Build the cycle and game watcher that carry a session through shutdown."""
    cycle = session_cycle.SessionCycle.from_config(cfg.get("session_cycle"), live=live)
    if cycle.enabled:
        logger.info("SESSION CYCLE: stopping after %d rounds, then relaunching in "
                    "%.0f s (ADR 202)", cycle.rounds, cycle.wait_s)
    game_watch = GamePresenceWatch(process_name=(cfg.get("resource_monitor") or {}).get(
        "game_process_name", "Metalstorm.exe"))
    return cycle, game_watch


# --- the limit on recoveries -------------------------------------------------

# Per machine and for every account: one wingman runs at a time (SAF-014), and a fault
# of the game or the machine does not care which account met it. Beside ADR 170's.
STATE_FILE = os.path.expanduser("~/.config/wingman/recovery_relaunches.json")


class RecoveryLimit:
    """How many recovery relaunches this machine has made lately.

    Kept in a file, because each one ends the process that made it. ``take`` books a
    relaunch and refuses when it cannot: a count that does not survive the process
    would let a fault that repeats relaunch for ever.
    """

    def __init__(self, max_relaunches: int, window_s: float, path=None, clock=time.time):
        self.max_relaunches = int(max_relaunches)
        self.window_s = float(window_s)
        self._path = path or STATE_FILE
        self._clock = clock

    def _recent(self) -> "list[dict]":
        try:
            with open(self._path, encoding="utf-8") as fh:
                entries = json.load(fh)
            now = self._clock()
            # abs(): a clock set back leaves entries in the future, which must not count for ever.
            return [e for e in entries if abs(now - float(e["at"])) < self.window_s]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError, KeyError) as exc:
            logger.warning("RECOVERY: %s cannot be read (%s) - starting a new count",
                           self._path, exc)
            return []

    def take(self, reason: EndReason, run_id: str = "") -> "tuple[bool, str]":
        """Book one relaunch. (allowed, which one it is or why not)."""
        window = f"{self.window_s / 3600:g} h"
        if self.max_relaunches <= 0:
            return False, "recovery is off (session_cycle.recovery.max_relaunches)"
        recent = self._recent()
        if len(recent) >= self.max_relaunches:
            return False, f"it has relaunched {len(recent)} times in the last {window}"
        recent.append({"at": round(self._clock(), 3), "reason": reason.name, "run_id": run_id})
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            tmp = f"{self._path}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(recent, fh, indent=2)
            os.replace(tmp, self._path)
        except OSError as exc:
            return False, f"the relaunch cannot be counted ({exc})"
        return True, f"recovery {len(recent)} of {self.max_relaunches} in {window}"


# --- the decision ------------------------------------------------------------

def decide(reason: EndReason, **facts) -> Ending:
    """What this session's end does, logged. Never raises: the key release comes after
    it (SAF-007), so a decision that fails leaves everything open instead."""
    try:
        ending = _decide(reason, **facts)
    except (Exception, KeyboardInterrupt):
        logger.exception("SESSION END: deciding on %s failed", reason.name)
        ending = Ending(reason, why="the decision failed")
    ending.log()
    return ending


def _decide(reason: EndReason, *, cfg, cycle, ctrl, exit_requested, nested_display=None,
            run_id: str = "", limit: "RecoveryLimit | None" = None) -> Ending:
    """The table's row, and the facts of the moment."""
    close_enabled = bool((cfg.get("finish_round_then_exit") or {}).get("close_game", True))
    # Backspace is the operator's word on any ending that would leave the game up anyway,
    # or that nobody asked for.
    if (ctrl.operator_stop_requested() and close_enabled
            and (reason.closes == NOTHING or reason.relaunch == RECOVERY)):
        return Ending(STANDBY.because(reason.name))
    if reason.closes == DISPLAY:
        # Not gated on close_game: that protects a running game, and there is none (ADR 105).
        return Ending(reason, DISPLAY)
    if reason.closes == NOTHING:
        return Ending(reason)
    if not close_enabled:
        return Ending(reason, why="finish_round_then_exit.close_game is off")
    if reason.relaunch != RECOVERY:
        return Ending(reason, GAME, reason.relaunch == ALWAYS)
    recovery = (cfg.get("session_cycle") or {}).get("recovery") or {}

    def _setting(key):
        return recovery.get(key, schema_default(f"session_cycle.recovery.{key}"))

    refused = _recovery_refused(cycle, ctrl, exit_requested, nested_display,
                                float(_setting("operator_quiet_s")))
    if refused:
        return Ending(reason, why=refused)
    limit = limit or RecoveryLimit(_setting("max_relaunches"), _setting("window_s"))
    allowed, why = limit.take(reason, run_id)
    return Ending(reason, GAME, True, why) if allowed else Ending(reason, why=why)


def _recovery_refused(cycle, ctrl, exit_requested, nested_display, quiet_s) -> "str | None":
    """Why a failure must not close the game and relaunch now, or None."""
    if not cycle.enabled:
        # Off in the config or by the operator's own cancel (ADR 202), or a replay or
        # capture run. Nothing waits on the exit code, so a relaunch would only close the game.
        return "the session cycle is off"
    if exit_requested.is_set() or (ctrl.finish_round_requested() and not cycle.pending):
        return "a stop was already asked for"
    held = ctrl.operator_holds()
    if held:
        return f"the operator has the game ({held})"
    if not nested_display:
        return "the game is on the operator's own display"
    from .input_linux import operator_input_age_s
    age = operator_input_age_s(nested_display)
    if age is not None and age < quiet_s:
        return f"the operator used the game's window {age / 60:.0f} min ago"
    return None


# --- acting on it ------------------------------------------------------------

class SessionCloser:
    """Closes what a session hosts: the game, and the nested display it runs on."""

    def __init__(self, cfg, nested_display):
        self.nested_display = nested_display
        self.process_name = (cfg.get("resource_monitor") or {}).get(
            "game_process_name", "Metalstorm.exe")
        self._grace_s = float((cfg.get("finish_round_then_exit") or {}).get(
            "game_term_grace_s", 5.0))

    def game_running(self) -> bool:
        return bool(find_game_pids(self.process_name))

    def close_display(self) -> None:
        if self.nested_display:
            close_nested_display(self.nested_display, grace_s=self._grace_s)

    def close_session(self) -> None:
        """The game first: a display torn down under it takes it down mid-shutdown."""
        close_game(process_name=self.process_name, grace_s=self._grace_s)
        self.close_display()


def carry_out(ending: Ending, closer: SessionCloser, *, cycle, ctrl, game_watch,
              exit_requested, session_control=None) -> bool:
    """Close what the ending closes. True when the process should exit for a relaunch.

    Runs after every other shutdown step: a close that hangs or fails must not cost
    the session's records (ADR 094).
    """
    if session_control is not None:
        session_control.prepare_relaunch_wait(ending.relaunch)
    try:
        if ending.standby:
            stand_by(closer, ctrl=ctrl, game_watch=game_watch)
            return False
        if ending.closes == GAME:
            closer.close_session()
        elif ending.closes == DISPLAY:
            # An empty server is the black window the operator reported (ADR 105).
            logger.info("Game gone: closing the nested display it was hosted on")
            closer.close_display()
        return ending.relaunch and wait_for_relaunch(cycle, exit_requested)
    finally:
        if session_control is not None:
            session_control.stop()


def wait_for_relaunch(cycle, exit_requested) -> bool:
    """ADR 202: the wait between a session's close and its relaunch.

    True when it ran out, so the session exits for the relaunch. A SIGTERM or
    Ctrl-C during it means stop, and the make loop ends on exit 0. The shutdown
    watchdog bounds a stalled cleanup and cannot tell this wait from one, so it
    is stood down for the wait and armed again for the exit that follows. The
    score ingest runs first, so the session's rounds are loaded even if the
    wait is cut short (Design 018 Phase 2).
    """
    shutdown.cancel_shutdown_watchdog()
    interrupted = ingest_scores(logger)
    if not interrupted:
        logger.info("\033[93m🔁 SESSION CYCLE: MetalStorm closed after %d rounds — "
                    "relaunching in %.0f s (ADR 202). Ctrl-C or SIGTERM now ends the "
                    "loop.\033[0m", cycle.finished, cycle.wait_s)
        try:
            interrupted = exit_requested.wait(timeout=cycle.wait_s)
        except KeyboardInterrupt:
            interrupted = True
    shutdown.arm_shutdown_watchdog()
    if interrupted:
        logger.info("SESSION CYCLE: stop requested during the wait — not relaunching")
        return False
    logger.info("SESSION CYCLE: exiting %d for make r to relaunch (ADR 202)",
                session_cycle.EXIT_CODE)
    return True


def _rss_mb() -> float:
    """Resident set size in MB, or 0.0 if unavailable. Never raises."""
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except Exception:
        pass
    return 0.0


def _return_freed_memory() -> None:
    """Hand freed arenas back to the OS before a long standby.

    glibc keeps them by default (the reason for MALLOC_ARENA_MAX=2, ADR 090), and the
    OCR pool has just been joined, so there is a lot to return. Best-effort: a failure
    here costs memory, not correctness.
    """
    try:
        import ctypes
        before = _rss_mb()
        ctypes.CDLL("libc.so.6").malloc_trim(0)
        logger.info("STANDBY: malloc_trim released %.0f MB (rss %.0f -> %.0f MB)",
                    max(0.0, before - _rss_mb()), before, _rss_mb())
    except Exception as e:
        logger.debug("STANDBY: malloc_trim unavailable: %s", e)


def stand_by(closer: SessionCloser, *, ctrl, game_watch, confirm_s: float = 0.3) -> None:
    """ADR 099: the wait after the first Backspace, for the second.

    The session is over and every artifact is on disk; the game keeps running so
    the operator can fly it by hand, uninterrupted, including mid-battle. Wingman
    only watches for a second Backspace or 'z', and for the game going away.

    ADR 124: this wait is unbounded by design. The shutdown watchdog exists to
    bound a stall and cannot tell the two apart from inside, so it is disarmed
    here and re-armed for the close that follows the second press. The signal-ack
    watchdog (ADR 121, 2026-09-11 addendum) gets the same treatment: the loop
    below watches only `wait_for_close_all`, so a SIGTERM arriving while parked
    would otherwise force an exit 20 s later with no cleanup.
    """
    _return_freed_memory()
    logger.warning(
        "\033[93m🖐  STANDBY: wingman has stopped — MetalStorm is still "
        "running and is yours to fly. Press Backspace again or '%s' to "
        "close MetalStorm%s and exit. Ctrl-C leaves everything up.\033[0m",
        FINISH_ROUND_THEN_EXIT, " and the nested display" if closer.nested_display else "")
    shutdown.cancel_shutdown_watchdog()
    shutdown.cancel_signal_ack_watchdog()

    def _game_gone() -> bool:
        """Two fast scans, not GamePresenceWatch.game_has_gone(): that one is debounced
        for the main loop's cadence, and a Ctrl-C 3.7 s into a standby read "still
        running" after the game had gone (2026-09-12). Two, because one scan can race a
        crash or a relaunch, and a false "gone" would pull the display from under a game."""
        if not game_watch.armed or closer.game_running():
            return False
        time.sleep(confirm_s)
        return not closer.game_running()

    try:
        while not ctrl.wait_for_close_all(timeout=1.0):
            if _game_gone():
                logger.info("STANDBY: MetalStorm exited on its own — closing the "
                            "nested display it was hosted on (ADR 105)")
                closer.close_display()
                return
        logger.info("STANDBY: close requested — closing down")
        shutdown.arm_shutdown_watchdog()
        closer.close_session()
    except KeyboardInterrupt:
        # A Ctrl-C racing the second Backspace can win the wait by a millisecond and land
        # here with the close already asked for (2026-09-08). Honour the close either way.
        if ctrl.close_all_requested():
            logger.info("STANDBY: interrupted, but the second Backspace "
                        "had already arrived — closing down anyway")
            shutdown.arm_shutdown_watchdog()
            closer.close_session()
        elif game_watch.armed and not closer.game_running():
            # One scan: the operator has already said stop, and a second Ctrl-C landing in
            # a confirmation sleep would escape this handler.
            logger.info("STANDBY: interrupted, but MetalStorm had already exited on its "
                        "own — closing the nested display it was hosted on (ADR 105)")
            closer.close_display()
        else:
            logger.info("STANDBY: interrupted — leaving MetalStorm running")
    finally:
        ctrl.release_hotkeys()
