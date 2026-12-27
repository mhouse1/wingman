"""The lobby's errands, seen by main and the analyzer as one (ADR 166, ADR 256).

An errand is something wingman does in the lobby between rounds, holding the PLAY
click meanwhile: ADR 166's squadron leaderboard reading and the invite of an
ADR 256 team. Each answers `due()`, `active()`, `holds_play()` and `holds_lobby()`,
and comes with the function that starts it. Only one runs at a time. They start from the
solo lobby, where PLAY shows; `due_in_party()` is an errand due in a party's lobby and
`holds_ready()` one that holds READY there, a team of three or more still short of a seat
(ADR 267). `holds_unready()` keeps a lobby that reads WAITING, CLICK TO UNREADY from being
taken for matchmaking: a party left over from a team's session (ADR 269).

`delays_stop()` is what the operator's deferred stop waits for here: an errand that is running, and
ADR 270's way out of the matchmaking queue.

`build` makes them for a session, with what they navigate by: the capture's frames,
the OCR pool's readers, the controller's clicks, and the stop that ends them.
"""

from __future__ import annotations

import time

from . import leave_queue, old_party, squadron_ranking, team_rounds, teams
from .config_schema import schema_default
from .cue import play_cue
from .round_performance import save_frame as save_round_frame
from .squadron_ranking import Navigation as SquadronNavigation, SquadronRanking
from .state import GameState
from .team_wait import TeamWaitAlarm


class LobbyErrands:
    """`entries` pairs each errand with what starts it, first come first started.
    `wait_alarm` is a team seat's (ADR 262), None without a seat. `operator_holds`
    says whether lobby manual is on (SAF-001.5). `queue_exit` is ADR 270's, None in a run
    with no game behind it; `to_lobby` tells the FSM that the queue was left.
    `stopping` is true once wingman must leave the lobby alone: a stop, or the operator."""

    def __init__(self, *entries, clock=time.time, wait_alarm=None,
                 operator_holds=lambda: False, queue_exit=None, to_lobby=lambda: None,
                 stopping=lambda: False):
        self._entries = entries
        self._stopping = stopping
        self._queue_exit = queue_exit
        self._to_lobby = to_lobby
        self._clock = clock
        self._held_until = 0.0
        self._wait_alarm = wait_alarm
        self._operator_holds = operator_holds

    def active(self) -> bool:
        """An errand is running: the quick-scan, the guards' safe point and the
        deferred stop wait for it."""
        return any(errand.active() for errand, _start in self._entries)

    def leaves_play(self) -> bool:
        """GAME_WAITING must not click a PLAY it finds: it is the operator's (SAF-001.5), or a
        pending stop has just left the queue that the click would join again (ADR 270)."""
        return self._stopping()

    def delays_stop(self, state) -> bool:
        """The deferred stop's own question, asked on each tick on which it could close the
        game: an errand is running, or the account is still queued for a match (ADR 270)."""
        if self.active():
            return True
        if self._queue_exit is None:
            return False
        if self._queue_exit.holds(state):
            return True
        if self._queue_exit.left_a_queue and state != GameState.GAME_LOBBY:
            self._to_lobby()
        return False

    def due(self, solo: bool = True) -> bool:
        """One may start: from the solo lobby, or, not `solo`, from a party's."""
        return not self.active() and any(self._due(errand, solo)
                                         for errand, _start in self._entries)

    @staticmethod
    def _due(errand, solo: bool) -> bool:
        return errand.due() if solo else errand.due_in_party()

    def holds_play(self) -> bool:
        """The quick-scan's PLAY hold. Every errand is asked, not only up to the
        first that holds: the member's wait counts the asks (ADR 256)."""
        return any([errand.holds_play() for errand, _start in self._entries])

    def holds(self, button: "str | None") -> bool:
        """Whether the lobby's button on screen, PLAY, READY or UNREADY, is left alone for
        now. The last two answers read the screen: ask them off the main loop."""
        if button == "PLAY":
            return self.holds_play()
        if button == "UNREADY":
            return any(errand.holds_unready() for errand, _start in self._entries)
        return button == "READY" and any(
            errand.holds_ready() for errand, _start in self._entries)

    def holds_lobby(self) -> bool:
        """The lobby is kept on purpose, by wingman or by the operator: the 45 s ESC
        must not fire, and neither the startup watchdog nor the liveness guard counts
        the wait. Asking changes nothing."""
        return self._operator_holds() or any(
            errand.holds_lobby() for errand, _start in self._entries)

    def unheld_for(self, since: float) -> float:
        """Seconds since `since`, or since the lobby was last kept on purpose if that is
        later. The startup watchdog counts these, not a member's wait (Anomaly 031: its
        600 s from startup ended a session in matchmaking, 72 s after a 480 s wait). Asking
        is what notes the hold, so ask every tick."""
        now = self._clock()
        if self.holds_lobby():
            self._held_until = now
        return now - max(since, self._held_until)

    def watch(self, state) -> None:
        """Every main-loop tick, with the FSM state: a team seat that has waited alone
        too long says so (ADR 262)."""
        if self._wait_alarm is not None:
            self._wait_alarm.tick(state)

    def start_due(self, solo: bool = True) -> None:
        """Start the first errand that is due, unless one is running."""
        if self.active():
            return
        for errand, start in self._entries:
            if self._due(errand, solo):
                start()
                return


def squadron_schedule(cfg, analyzer, live: bool, logger) -> SquadronRanking:
    """ADR 166's schedule: on when the config says so, in a live run, with every
    crop the navigation uses calibrated; otherwise one that is never due."""
    section = cfg.get("squadron_ranking") or {}
    enabled = bool(section.get("enabled", schema_default("squadron_ranking.enabled")))
    missing = [c for c in squadron_ranking.CROPS if c not in analyzer.crops]
    if enabled and missing:
        logger.warning("SQUADRON RANKING: off — crops not calibrated: %s", ", ".join(missing))
    schedule = SquadronRanking(enabled and live and not missing, str(section.get(
        "queue_at", schema_default("squadron_ranking.queue_at"))),
        last_read_file=squadron_ranking.LAST_READ_FILE)
    if schedule.due():
        logger.info("SQUADRON RANKING: today's reading is still owed; the first lobby "
                    "takes it (ADR 170)")
    elif schedule.enabled:
        logger.info("SQUADRON RANKING: next reading queues at %s (ADR 166)", schedule.next_queue)
    return schedule


def save_squadron_frame(frame, name: str) -> bool:
    return save_round_frame(squadron_ranking.CAPTURE_DIR, frame, name)


def note_squadron_ranking(reading, why: str, navigation, logger, record, save_frame,
                          stamp=None) -> None:
    """Log and book one navigation's answer (ADR 166), and keep its frame: the
    one read, or the last one seen when it gave up."""
    stamp = stamp or time.strftime("%Y%m%d_%H%M%S")
    if reading is not None:
        logger.info("\033[93m🏆 SQUADRON RANKING: rank %d, trophies %s\033[0m",
                    reading.rank, f"{reading.trophies:,}")
        record(reading, time.time())
    else:
        logger.warning("SQUADRON RANKING: not read — %s%s", why, "".join(
            f"; {squadron_ranking.describe(row)}" for _frame, row in navigation.reads[-2:]))
    if "NOT back in the lobby" in why:
        logger.warning("SQUADRON RANKING: not back in the lobby after the leaderboard — "
                       "the lobby's own recovery takes over (ADR 166)")
    if not save_frame:
        return
    if reading is not None:
        frame = navigation.reads[-1][0]
        name = f"{stamp}_read-{reading.rank}-{reading.trophies}"
    else:
        frame = navigation.last_frame
        name = f"{stamp}_unread"
    if frame is not None:
        save_frame(frame, name)


def _wait_alarm(cfg, team, alarms) -> "TeamWaitAlarm | None":
    """ADR 262's alarm for a session with a seat, None for any other."""
    if team.role is None:
        return None
    cue = (cfg.get("sound") or {}).get("manual_cue", schema_default("sound.manual_cue"))
    return TeamWaitAlarm(
        team.tag, team.holds_lobby,
        float((cfg.get("teams") or {}).get(
            "alone_alarm_s", schema_default("teams.alone_alarm_s"))),
        lambda: play_cue(cue, "a team seat waiting alone"), alarms)


def build(cfg, analyzer, cap, ctrl, exit_requested, stats, live: bool,
          logger, alarms: "list | None" = None) -> LobbyErrands:
    """The session's errands, each with what starts it: ADR 269's old party, ADR 166's
    squadron leaderboard and ADR 256's team invite. Each navigates on a thread of its
    own, with the OCR pool's readers, and leaves once wingman must, or once the
    operator takes the lobby (SAF-001.5). `stats`, the MissionStatsTracker, books the
    leaderboard's readings and, in a live run, each round's seat and party (ADR 258).
    `alarms` is the run file's list (ADR 262)."""
    squadron = squadron_schedule(cfg, analyzer, live, logger)
    section = cfg.get("squadron_ranking") or {}
    capture = bool(section.get("capture", schema_default("squadron_ranking.capture")))

    def ocr(fn, *args, **kwargs):
        return analyzer.run_ocr(fn, *args, **kwargs)

    def click(name, coords=None):
        ctrl.click_crop(coords or analyzer.crops[name], block=True, count=1, region_name=name)

    def stop():
        return (exit_requested.is_set() or ctrl.operator_stop_requested()
                or ctrl.finish_round_requested() or ctrl.lobby_manual_active())

    def start_squadron():
        logger.info("SQUADRON RANKING: opening the squadron leaderboard (ADR 166)")
        squadron.start(SquadronNavigation(
            analyzer.crops, cap.grab_from_thread, ocr, click, stop,
            str(section.get("squadron", schema_default("squadron_ranking.squadron"))),
            step_timeout_s=float(section.get(
                "step_timeout_s", schema_default("squadron_ranking.step_timeout_s")))),
            lambda reading, why, navigation: note_squadron_ranking(
                reading, why, navigation, logger, stats.record_squadron_ranking,
                capture and save_squadron_frame))

    account = teams.session_account()
    if live:
        team_rounds.record(analyzer, stats, teams.session_seat(cfg, live, account, quiet=True))
    team, start_team = teams.build(cfg, analyzer.crops, cap.grab_from_thread, ocr, click,
                                   stop, live, account)
    leftover, leave_it = old_party.build(cfg, analyzer.crops, cap.grab_from_thread, ocr, click,
                                         stop, analyzer.find_red_x, live, account)
    return LobbyErrands((leftover, leave_it), (squadron, start_squadron), (team, start_team),
                        wait_alarm=_wait_alarm(cfg, team, [] if alarms is None else alarms),
                        operator_holds=ctrl.lobby_manual_active,
                        queue_exit=leave_queue.build(analyzer, cap, ctrl, click, live),
                        to_lobby=lambda: analyzer.trigger_event("manual_reset"), stopping=stop)
