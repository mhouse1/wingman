import argparse
import json
import sys
import yaml
import time
import warnings
import contextlib
import faulthandler
import logging
import threading
import socket
import os
from datetime import datetime
from enum import Enum, auto
from pathlib import Path

try:
    import colorama
    colorama.init()
except ImportError:
    colorama = None

WINGMAN_VERSION = "1.10.0"
WINGMAN_VERSION_DETAILS = "airspace mapping and golden paths"

from . import capture_budget
from .capture import Capture
from .config_schema import assert_valid_config, schema_default
from .icon_steering import IconSteeringConfig
from .controller_config import ControllerConfig
from .controller import Controller, REGION_CLICK_TO_CONTINUE, flight_keys_held, set_focus_guard
from .close_button import GenericCloseRecovery, click_region
from .crop_region import CropCoords
from .analyzer import GameStateAnalyzer, LOBBY_BUTTONS, POPUP_DISMISS_STATES
from .state import GameState, GameEvent, BATTLE_STATES
from .config_local import (local_path as local_config_path, merge as merge_config,
                           overlay_keys, read_overlay)
from .suppressed import log_suppressed, suppressed_counts
from .transition_queue import TransitionQueue
from .starting_backstop import StartingBackstop
from .hud import HudRenderer
from .clear_path import PathPerception
from .depth_view import DepthPerception
from .kill_card import KillCardReader, read_card
from .fast_pullout import start_fast_pullout
from .flight_state import relay_fixes, start_flight_state
from .warning_agreement import WarningAgreement
from .agreement_trial import AgreementTrial
from .terrain_loom import TerrainLoom
from .golden_follow import GoldenFollower
from .known_air import TerrainEscape
from .overhang_way_out import OverhangWayOut
from .score_ingest import ingest_scores
from .golden_path import GoldenPaths
from .terrain_service import TerrainService
from .mission_stats import MissionStatsTracker
from .round_performance import (CAPTURE_DIR as ROUND_PERFORMANCE_DIR, KDA_CROP, SCORE_CROP,
                                describe_read, frame_tag, read_panel, read_round,
                                save_frame as save_round_frame, unread_reason)
from .round_trial import read_share, trial_spec
from .takeover_record import start_takeover_recorder
from .score_popup import start_score_popup
from . import jet_name
from .jet_name import JetRecheck, read_jet
from . import squadron_ranking
from .squadron_ranking import Navigation as SquadronNavigation, SquadronRanking
from .performance import PerformanceTracker
from .resource_monitor import ResourceSampler, read_loadavg
from .game_stats import GameStatsWatcher
from .heap_census import HeapCensus
from .eject_stuck_detector import EjectStuckDetector
from .liveness_guard import LivenessGuard
from .focus_guard import FocusGuard, config_for_display
from .host_mode import log_host_mode
from .keybindings import FINISH_ROUND_THEN_EXIT
from . import session_cycle
from .game_shutdown import (GamePresenceWatch, close_game,
                            close_nested_display, find_game_pids)
from .tick_handlers import (
    AmmoEventsHandler,
    BehaviorTreeHandler,
    EnemyPresenceHandler,
    RespawnHandler,
    RespawnHealthStallRecorder,
    TrackingHudHandler,
    HealthDropoutRecorder,
    UnknownAnomalyRecorder,
    WaitingFallbackHandler,
)
from .tracker import TargetTracker
from .replay import (
    LivePathCaptureEngine,
    ReplayAssertionEngine,
    ScreenshotReplayCapture,
    build_required_screenshot_dictionary,
    find_missing_screenshots,
    load_replay_config_overrides,
    load_replay_paths,
    select_replay_path,
    write_required_screenshot_report,
)


class RespawnState(Enum):
    IDLE = auto()            # Normal gameplay
    RESPAWNING = auto()      # Respawn screen active; restart fires on health return


def load_config(path, *, validate: bool = True, local_overlay: bool = False):
    """Load config.yaml and validate it against the declared schema.

    Validation is fail-fast by design (Future 002 A-03): an unknown or
    mistyped key means the program would otherwise run on a silent code
    default, which has already shipped a wrong value to production once.
    Pass validate=False only for tooling that intentionally works on a
    partial config.

    `local_overlay=True` merges the operator's untracked config.local.yaml
    over the shipped file first (CR-018-16), and the merged result is what is
    validated. Only a live run asks for it.
    """
    with open(path, "r") as f:
        cfg = yaml.safe_load(f)
    source = str(path)
    if local_overlay:
        overlay = read_overlay(path)
        if overlay:
            cfg = merge_config(cfg, overlay)
            source = f"{path} + {local_config_path(path)}"
    if validate:
        assert_valid_config(cfg, source=source)
    return cfg


def _terrain_service_config(cfg, hostname):
    service_cfg = dict(cfg or {})
    if hostname != "veda":
        service_cfg["enabled"] = False
    return service_cfg


def _learned_share(section, tag: str, share: float) -> float:
    """Design 022 Phase 5 (ADR 211, 221, 223, 231; one helper since ADR 235): the share a
    trial whose `allocation` is `thompson` draws with, from the file scripts/trial-shares.py
    wrote after the last session, else `share`. `section` is the trial's config section and
    `tag` its row in TRIAL_SPECS. A share of 0 keeps the trial off. Live only: tests and
    replays draw at the configured share."""
    adaptive = trial_spec(tag).adaptive
    allocation = (section or {}).get(adaptive.prefix + "allocation",
                                     schema_default(adaptive.schema_key("allocation")))
    if share <= 0.0 or allocation != "thompson":
        return share
    share, from_file, note = read_share(trial_spec(tag).share_file, share)
    logger = logging.getLogger("wingman")       # main's own logger, as the lines it replaced
    (logger.info if from_file else logger.warning)(
        "%s: share %.2f from %s (ADR %d)", adaptive.log_label, share, note, adaptive.adr)
    return share


# ADR 094 revision: hold this long after the final continue click before a
# deferred 'z' exit actually leaves. Exiting the instant the click landed left
# MetalStorm on the end-of-round screen, so the next session started outside the
# lobby and had to recover before it could play.
FINISH_ROUND_SETTLE_S = 3.0


# The end-of-round prompt takes up to this many clicks, this far apart. Until
# 2026-10-11 they went out as one blind burst, followed by a blind click at the
# PLAY position. Once the lobby was up, the burst's point (939, 1094) was a party
# slot's "+", which opens INVITE PLAYERS, and the PLAY position there is the
# bottom row's INVITE button: wingman invited whoever was listed last.
GAME_END_MAX_CLICKS = 7
GAME_END_CLICK_INTERVAL_S = 0.5

# ADR 209 (supersedes ADR 208 D1): after the last "Click to Continue" page the
# click-through watches fresh frames every LOBBY_POLL_S until one shows the
# lobby, at most LOBBY_WAIT_S. CONTINUE is clicked when first seen and again only
# if it still shows FINAL_CONTINUE_RECLICK_S after the last click, at most
# FINAL_CONTINUE_MAX_CLICKS times. ADR 208 clicked again after 1 s: on
# 2026-12-05/06 every frame it saved showed the scoreboard fading out, and PLAY
# came no sooner (median 7.1 s re-clicked against 7.6 s with one click).
LOBBY_POLL_S = 0.3
LOBBY_WAIT_S = 12.0
FINAL_CONTINUE_RECLICK_S = 3.0
FINAL_CONTINUE_MAX_CLICKS = 3
# ADR 213: a "Click to Continue" prompt still up once the page clicks are spent
# is clicked again with the host pointer detached, this far apart, at most this
# many more times. On 2026-12-08 at 17:02 seven clicks did not move the podium
# page, and the watcher waited out LOBBY_WAIT_S with the prompt on screen. A
# re-click that takes brings up the next page, which shows the prompt too, so
# the budget covers a full set of pages.
PROMPT_RECLICK_S = 1.0
PROMPT_RECLICK_MAX = GAME_END_MAX_CLICKS
# ADR 213: REVEAL ALL after CONTINUE (13 of the 20 waits that ran out on
# 2026-12-08) is clicked when seen. The reward summary it brings up takes a second
# click on the same spot REVEAL_SECOND_CLICK_S later, as the lobby scan makes it
# (ADR 026, ADR 196 D10). ADR 217 (CR-020-03): only once SUMMARY_EMPTY_READS
# reads in a row have succeeded and shown nothing, neither an end-screen button
# nor a lobby button. A failed read is no evidence: `read_after_round` returned
# an empty set for one, and on the lobby that spot is the mode tile above PLAY
# (2026-12-04 15:57). REVEAL_ALL_MAX_CLICKS bounds the clicks on that spot.
REVEAL_SECOND_CLICK_S = 3.0
REVEAL_ALL_MAX_CLICKS = 3
SUMMARY_EMPTY_READS = 2
# ADR 213: TAP HERE TO CONTINUE is clicked when seen, again only this long after
# the last click, at most this many times.
TAP_HERE_RECLICK_S = 3.0
TAP_HERE_MAX_CLICKS = 3
# The end screens the watcher reads, as against the lobby's buttons. A frame that
# shows none of them, nor the lobby, is the reward summary REVEAL ALL leaves.
END_SCREEN_BUTTONS = frozenset(("click_to", "FINAL_CONTINUE", "REVEAL_ALL",
                                "TAP_HERE_TO_CONTINUE"))
# ADR 209: a prompt read that misses is read again this long later before the
# pages are taken as done. One miss ended them on 2026-12-05/06 while the end
# screens were still up, in 3 of 57 rounds; those took 26, 62 and 81 s from the
# prompt to PLAY, against a median of 16 s.
PROMPT_RECHECK_S = 0.3
# Where the frames of a CONTINUE clicked again are kept.
END_SCREEN_DIR = "test_screenshots/end_screens"
# ADR 209: after the lobby is seen, this many more frames are kept, LOBBY_POLL_S
# apart, around the lobby scan's PLAY click. On 2026-12-06 two of the first 11
# first PLAY clicks, each 0.3 s after the lobby was seen, did not take; the
# frames say whether the lobby was still coming up when the click landed.
LOBBY_AFTER_FRAMES = 3
# ADR 209 D5: the lobby goes to the lobby scan only once its PLAY or READY button
# is lit (`GameStateAnalyzer.lobby_button_lit`). The first click, 0.3 s after the
# lobby first showed, did not take in 3 of the first 12 rounds on 2026-12-06: the
# frames show the button greyed while the lobby loads, for up to 3 s.

# ADR 208: the longest the clicking waits for the PERFORMANCE reader to have its
# frames, and for its reading to be booked before the lobby.
PANEL_WAIT_S = 15.0
PANEL_BOOK_WAIT_S = 10.0


def _note_round_performance(read_performance, grab_frame, sleep_fn, on_performance, logger,
                            save_frame=None, stamp="", on_ready=None):
    """Read the PERFORMANCE panel the first click brings up, log the round's
    figures and hand them to `on_performance` (None when they were not read).
    Returns them. `on_ready()` fires once the reader no longer needs the screen
    (ADR 208, `read_round`).

    AI-005-1: an unread round's line says why, with what OCR returned on each
    frame. With `save_frame`, a read round keeps the first frame that read its
    figures (the corpus's check on accuracy) and an unread one every frame read."""
    try:
        reading, reads = read_round(read_performance, grab_frame, sleep_fn, on_ready=on_ready)
    except Exception:
        logger.exception("ROUND PERFORMANCE: read failed")
        reading, reads = None, []
    if reading is None:
        logger.info("ROUND PERFORMANCE: not read — %s",
                    unread_reason([panel for _frame, panel in reads]))
    else:
        logger.info("\033[93m📋 ROUND PERFORMANCE: score %d, K/D/A %d/%d/%d\033[0m",
                    reading.score, reading.kills, reading.deaths, reading.assists)
    if save_frame is not None:
        # A read round keeps the first frame that read its figures: frame 1 was
        # still the podium page in 5 of the first 10 rounds of 2026-10-29.
        keep = range(len(reads)) if reading is None else [next(
            (k for k, (_frame, panel) in enumerate(reads)
             if panel is not None and panel.reading == reading), 0)]
        for k in keep:
            frame, panel = reads[k]
            save_frame(frame, f"{stamp}_p1_f{k + 1}_{frame_tag(panel)}")
    if on_performance is not None:
        try:
            on_performance(reading)
        except Exception:
            logger.exception("_click_through_game_end: on_performance failed")
    return reading


def _look_for_the_panel(read_performance, frame, page, save_frame, stamp, logger):
    """AI-005-1, shadow: after a first click whose panel was not read, look for
    the KDA on the page each later click brought up. Logged and saved, never
    booked: the round's reading stays the first click's."""
    try:
        panel = read_performance(frame)
    except Exception:
        logger.debug("ROUND PERFORMANCE: page %d not looked at", page, exc_info=True)
        return
    if panel is not None and panel.score_text is not None:
        logger.info("ROUND PERFORMANCE: shadow — page %d shows a KDA: %s",
                    page, describe_read(panel))
    else:
        logger.debug("ROUND PERFORMANCE: shadow — page %d: %s", page, describe_read(panel))
    if save_frame is not None:
        save_frame(frame, f"{stamp}_p{page}_{frame_tag(panel)}")


# ADR 166: the navigation starts only while the quick-scan's PLAY read is this
# fresh; the quick-scan reads every second.
SQUADRON_PLAY_SEEN_S = 3.0


def _squadron_ranking(cfg, analyzer, live: bool, logger) -> SquadronRanking:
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


def _save_jet_frame(frame, name: str) -> bool:
    return save_round_frame(jet_name.CAPTURE_DIR, frame, name)


def _note_jet(read, frame, logger, record, save_frame, stamp=None) -> None:
    """Log and book the jet read off the lobby (ADR 167), and keep what it was
    read from: the label, or the whole frame when no name came of it."""
    stamp = stamp or time.strftime("%Y%m%d_%H%M%S")
    name = None if read is None else read.name
    if name is not None:
        logger.info("\033[93m✈️ JET NAME: %s\033[0m", name)
        record(name)
    else:
        logger.warning("JET NAME: not read — %s", "no OCR" if read is None else (
            f"OCR read {read.text!r}" if read.text else "no trophy icon on the label"))
    if not save_frame:
        return
    if name is not None:
        save_frame(read.band, f"{stamp}_{jet_name.file_stem(name)}")
    else:
        save_frame(frame, f"{stamp}_unread")


def _save_squadron_frame(frame, name: str) -> bool:
    return save_round_frame(squadron_ranking.CAPTURE_DIR, frame, name)


def _note_squadron_ranking(reading, why: str, navigation, logger, record, save_frame,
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


class _PanelReading:
    """ADR 208: the round's PERFORMANCE panel, read on a thread of its own. The
    clicking waits only until the reader has its frames (`wait_for_frames`);
    the reading is booked before the lobby (`wait_for_booking`), and later
    pages are looked at in shadow only once it is known to have failed."""

    def __init__(self, read_performance, grab_frame, sleep_fn, on_performance, logger,
                 save_frame, stamp):
        self._args = (read_performance, grab_frame, sleep_fn, on_performance, logger)
        self._read_performance = read_performance
        self._save_frame = save_frame
        self._stamp = stamp
        self._logger = logger
        self._frames_taken = threading.Event()
        self._booked = threading.Event()
        self._unread = False
        self._thread = threading.Thread(target=self._run, name="round-performance",
                                        daemon=True)

    def start(self) -> "_PanelReading":
        self._thread.start()
        return self

    def _run(self):
        try:
            self._unread = _note_round_performance(
                *self._args, save_frame=self._save_frame, stamp=self._stamp,
                on_ready=self._frames_taken.set) is None
        finally:
            self._frames_taken.set()
            self._booked.set()

    def wait_for_frames(self, timeout: float) -> None:
        if not self._frames_taken.wait(timeout):
            self._logger.warning("ROUND PERFORMANCE: the reader still had no frames after "
                                 "%.0fs; clicking on (ADR 208)", timeout)

    def wait_for_booking(self, timeout: float) -> None:
        if not self._booked.wait(timeout):
            self._logger.warning("ROUND PERFORMANCE: not booked %.0fs after the last click "
                                 "(ADR 208)", timeout)

    def known_read(self) -> bool:
        return self._booked.is_set() and not self._unread

    def look_at_later_pages(self, pages) -> None:
        """AI-005-1's shadow look, for a round whose panel was not read."""
        if not (self._booked.is_set() and self._unread):
            return
        for page, frame in pages:
            _look_for_the_panel(self._read_performance, frame, page, self._save_frame,
                                self._stamp, self._logger)


def _watch_for_the_lobby(ctrl, analyzer, logger, grab_frame, sleep_fn, clock,
                         prompt_clicks_left, save_frame, stamp):
    """ADR 209: after the pages, read fresh frames `LOBBY_POLL_S` apart until one
    shows a lit PLAY or READY button, or UNREADY, and return that frame; None
    after `LOBBY_WAIT_S`. A lobby still loading shows its button greyed (D5).
    The first frame that showed a lobby button is kept with `save_frame`.

    Meanwhile a "Click to Continue" prompt that comes back is clicked (up to
    `prompt_clicks_left`), and CONTINUE is clicked when first seen and again
    only once `FINAL_CONTINUE_RECLICK_S` has passed since its last click, at most
    `FINAL_CONTINUE_MAX_CLICKS`. A frame showing CONTINUE when it is clicked
    again is kept with `save_frame`. Every click is on a frame that does not
    show the lobby: CONTINUE's click point lies inside the PLAY and READY crops.

    ADR 213: once `prompt_clicks_left` is spent, a prompt still showing is
    clicked again with the host pointer detached, `PROMPT_RECLICK_S` apart, at
    most `PROMPT_RECLICK_MAX` times; the frame of the first is kept. REVEAL ALL
    and TAP HERE TO CONTINUE are clicked as the lobby scan clicks them,
    including REVEAL ALL's second click on the reward summary. ADR 217: that
    click needs `SUMMARY_EMPTY_READS` successful reads in a row that showed
    nothing, and its frame is kept. A read that failed (None) clicks nothing and
    breaks the run. The wait for the lobby runs `LOBBY_WAIT_S` from the pages or
    from the last of these clicks, whichever is later.
    """
    started = clock()
    wait_from = started
    continue_clicks = 0
    last_continue = None
    first_seen = None
    reclicks = 0
    last_reclick = None
    reveal_clicks = 0
    last_reveal = None
    summary_owed = False
    tap_clicks = 0
    last_tap = None
    empty_reads = 0
    while True:
        frame = grab_frame()
        if frame is None:
            return None
        seen = analyzer.read_after_round(frame)
        if seen is not None and seen & LOBBY_BUTTONS:
            if first_seen is None:
                first_seen = clock()
                if save_frame is not None:
                    save_frame(frame, f"{stamp}_lobby_first_seen")
            buttons = [b for b in ("PLAY", "READY") if b in seen]
            if "UNREADY" in seen or any(analyzer.lobby_button_lit(frame, b) for b in buttons):
                logger.info("End-of-round: lobby seen (%s) %.1fs after the pages, %.1fs after "
                            "it first showed (ADR 209)", "/".join(sorted(seen & LOBBY_BUTTONS)),
                            clock() - started, clock() - first_seen)
                return frame
        now = clock()
        # ADR 217: successful reads in a row that show nothing are the reward summary's
        # evidence. A failed read (None) breaks the run, as anything on screen does.
        empty_reads = (empty_reads + 1 if seen is not None
                       and not seen & (END_SCREEN_BUTTONS | LOBBY_BUTTONS) else 0)
        if seen is None:
            pass   # a failed read says nothing about the screen: nothing is clicked on it
        elif seen & LOBBY_BUTTONS:
            pass   # a greyed lobby button: nothing is clicked on it (D4, D5)
        elif "click_to" in seen and prompt_clicks_left > 0:
            logger.info("End-of-round: 'Click to Continue' is back, clicking it (ADR 209)")
            ctrl.click_crop(analyzer.crops["click_to"], block=True, count=1,
                            region_name=REGION_CLICK_TO_CONTINUE)
            prompt_clicks_left -= 1
        elif "click_to" in seen and reclicks < PROMPT_RECLICK_MAX and (
                last_reclick is None or now - last_reclick >= PROMPT_RECLICK_S):
            if not reclicks:
                # CR-020-08: asked for, not promised. `_linux_click` detaches only on the
                # nested display with nested.isolate_pointer on, and logs at DEBUG whether it did.
                logger.warning("End-of-round: 'Click to Continue' still up after the page "
                               "clicks; clicking it again, asking to detach the host pointer "
                               "(ADR 213)")
                if save_frame is not None:
                    save_frame(frame, f"{stamp}_prompt_still_up")
            ctrl.click_crop(analyzer.crops["click_to"], block=True, count=1,
                            region_name=REGION_CLICK_TO_CONTINUE, detach_pointer=True)
            reclicks += 1
            last_reclick = wait_from = now
        elif "FINAL_CONTINUE" in seen and continue_clicks < FINAL_CONTINUE_MAX_CLICKS and (
                last_continue is None or now - last_continue >= FINAL_CONTINUE_RECLICK_S):
            if continue_clicks:
                logger.info("End-of-round: CONTINUE still showing %.1fs after click %d, "
                            "clicking again (ADR 209)", now - last_continue, continue_clicks)
                if save_frame is not None:
                    save_frame(frame, f"{stamp}_continue_after_{continue_clicks}")
            ctrl.click_crop(analyzer.crops["FINAL_CONTINUE"], block=True, count=1,
                            region_name="FINAL_CONTINUE")
            continue_clicks += 1
            last_continue = now
        elif "REVEAL_ALL" in seen and reveal_clicks < REVEAL_ALL_MAX_CLICKS and (
                last_reveal is None or now - last_reveal >= REVEAL_SECOND_CLICK_S):
            logger.info("End-of-round: REVEAL ALL showing, clicking it (ADR 213)")
            ctrl.click_crop(analyzer.crops["REVEAL_ALL"], block=True, count=1,
                            region_name="REVEAL_ALL")
            reveal_clicks += 1
            last_reveal = wait_from = now
            summary_owed = True
        elif (summary_owed and reveal_clicks < REVEAL_ALL_MAX_CLICKS
              and now - last_reveal >= REVEAL_SECOND_CLICK_S
              and empty_reads >= SUMMARY_EMPTY_READS):
            logger.info("End-of-round: REVEAL ALL's second click, on the reward summary "
                        "after %d empty reads in a row (ADR 196 D10, ADR 217)", empty_reads)
            if save_frame is not None:
                save_frame(frame, f"{stamp}_reward_summary")
            ctrl.click_crop(analyzer.crops["REVEAL_ALL"], block=True, count=1,
                            region_name="REVEAL_ALL")
            reveal_clicks += 1
            last_reveal = wait_from = now
            summary_owed = False
        elif "TAP_HERE_TO_CONTINUE" in seen and tap_clicks < TAP_HERE_MAX_CLICKS and (
                last_tap is None or now - last_tap >= TAP_HERE_RECLICK_S):
            logger.info("End-of-round: TAP HERE TO CONTINUE showing, clicking it (ADR 213)")
            ctrl.click_crop(analyzer.crops["TAP_HERE_TO_CONTINUE"], block=True, count=1,
                            region_name="TAP_HERE_TO_CONTINUE")
            tap_clicks += 1
            last_tap = wait_from = now
        if now - wait_from >= LOBBY_WAIT_S:
            logger.warning("End-of-round: no lobby %.0fs after %s (%d CONTINUE "
                           "clicks); the lobby scan takes it from here (ADR 209)",
                           LOBBY_WAIT_S, "the pages" if wait_from == started
                           else "the last click (ADR 213)", continue_clicks)
            return None
        sleep_fn(LOBBY_POLL_S)


def _click_through_game_end(ctrl, analyzer, logger, settle_seconds: float = 0.8,
                            sleep_fn=time.sleep, on_complete=None, grab_frame=None,
                            read_performance=None, on_performance=None, save_frame=None,
                            round_awaits=None, save_end_screen=None, clock=time.monotonic):
    """Click through the end screens and take the FSM to GAME_LOBBY once the
    lobby is seen.

    Clicks the center prompt one click at a time. Before every click after the
    first, the prompt is re-read on a fresh frame from `grab_frame`. A miss is
    read again `PROMPT_RECHECK_S` later, and the pages are done only after two
    misses in a row (ADR 209). Without a frame nothing can be re-read, so only
    the first click goes out.

    Then the screen is watched until it shows the lobby (ADR 209,
    `_watch_for_the_lobby`): CONTINUE and a returning prompt are clicked there.
    The state stays GAME_END_B until then, so the FSM says GAME_LOBBY only with
    the lobby on screen, and the lobby scan is handed the frame that shows it
    (`offer_lobby_frame`) and woken to click PLAY. If no lobby shows within
    `LOBBY_WAIT_S`, the state goes to GAME_LOBBY anyway and the lobby scan's
    popup batch takes over, as before ADR 209. `save_end_screen(frame, name)`
    keeps a frame of a CONTINUE clicked again.

    `on_complete` fires once the last click of the sequence has gone out, so a
    caller waiting to exit at the lobby can time its settle from a click rather
    than from the state change.

    The first click brings up the PERFORMANCE panel. With `read_performance`
    (`read_panel` for one frame), the round's score and K/D/A are read off it
    on a thread of its own and handed to `on_performance` (operator,
    2026-10-26) before the state flips. The second click waits only until the
    reader has grabbed its frames, not until it has read them (ADR 208). When
    they were not read, each later page is looked at for the KDA too, in shadow
    (AI-005-1), after the lobby transition. `save_frame(frame, name)` keeps the
    frames. `round_awaits()` says whether a round waits for its reading; when
    it says no (a second click-through of the same end screens), nothing is
    read (AI-005-3).
    """
    clicks = 0
    panel = None
    later_pages = []
    settle_left = settle_seconds
    stamp = time.strftime("%Y%m%d_%H%M%S")
    while clicks < GAME_END_MAX_CLICKS:
        if clicks:
            frame = grab_frame() if grab_frame is not None else None
            if (frame is not None and panel is not None and clicks >= 2
                    and not panel.known_read()):
                later_pages.append((clicks, frame))
            if frame is None:
                break
            if not analyzer.scan_region_for_click_to(frame):
                sleep_fn(PROMPT_RECHECK_S)
                frame = grab_frame()
                if frame is None or not analyzer.scan_region_for_click_to(frame):
                    settle_left = max(0.0, settle_seconds - PROMPT_RECHECK_S)
                    break
                logger.info("End-of-round: 'Click to Continue' read again after a miss "
                            "(ADR 209)")
        ctrl.click_crop(
            analyzer.crops["click_to"],
            block=True,
            count=1,
            region_name=REGION_CLICK_TO_CONTINUE,
        )
        clicks += 1
        sleep_fn(GAME_END_CLICK_INTERVAL_S)
        if clicks == 1 and read_performance is not None and grab_frame is not None:
            if round_awaits is not None and not round_awaits():
                logger.info("End-of-round click-through: no round waits for its PERFORMANCE "
                            "panel, so none is read (a second click-through of the same end "
                            "screens; AI-005-3)")
            else:
                panel = _PanelReading(read_performance, grab_frame, sleep_fn, on_performance,
                                      logger, save_frame, stamp).start()
                panel.wait_for_frames(PANEL_WAIT_S)
    sleep_fn(settle_left)
    lobby_frame = None
    if grab_frame is not None:
        lobby_frame = _watch_for_the_lobby(ctrl, analyzer, logger, grab_frame, sleep_fn, clock,
                                           GAME_END_MAX_CLICKS - clicks, save_end_screen, stamp)
    if panel is not None:
        panel.wait_for_booking(PANEL_BOOK_WAIT_S)
    analyzer.trigger_event("continue_clicked")
    if lobby_frame is not None:
        analyzer.offer_lobby_frame(lobby_frame)
    if on_complete is not None:
        try:
            on_complete()
        except Exception:
            logger.exception("_click_through_game_end: on_complete failed")
    logger.info("\033[93m📋 Final continue click complete → GAME_LOBBY\033[0m")
    if lobby_frame is not None and save_end_screen is not None:
        _keep_the_lobby_frames(lobby_frame, grab_frame, sleep_fn, save_end_screen, stamp)
    if panel is not None:
        panel.look_at_later_pages(later_pages)


def _lobby_on_screen(cap, analyzer, logger) -> frozenset:
    """ADR 217 (CR-020-03): the lobby buttons a fresh frame shows, read the way the
    end-of-round watcher reads them. Empty when none shows, and when the frame or
    its read failed: no evidence of the lobby either way."""
    try:
        frame = cap.grab_from_thread()
        seen = analyzer.read_after_round(frame) if frame is not None else None
    except Exception as exc:
        log_suppressed(logger, "reveal_all_lobby_check", exc)
        return frozenset()
    return frozenset() if seen is None else frozenset(seen & LOBBY_BUTTONS)


def _keep_the_lobby_frames(lobby_frame, grab_frame, sleep_fn, save_frame, stamp) -> None:
    """ADR 209: keep the frame that showed the lobby and `LOBBY_AFTER_FRAMES`
    more, `LOBBY_POLL_S` apart, named by tenths of a second after it."""
    save_frame(lobby_frame, f"{stamp}_lobby_seen")
    for k in range(1, LOBBY_AFTER_FRAMES + 1):
        sleep_fn(LOBBY_POLL_S)
        frame = grab_frame()
        if frame is None:
            return
        save_frame(frame, f"{stamp}_lobby_seen_plus{round(10 * k * LOBBY_POLL_S):02d}")


class _OneAtATime:
    """ADR 209: runs a target on a daemon thread unless the last one it started
    is still running. On 2026-12-05/06 ADR 087's rescue started a second
    click-through over a running one, and CONTINUE was clicked twice 15 ms apart."""

    def __init__(self, name: str):
        self._name = name
        self._thread: "threading.Thread | None" = None

    def start(self, target, args=(), kwargs=None) -> bool:
        if self.alive():
            return False
        self._thread = threading.Thread(target=target, args=args, kwargs=kwargs or {},
                                        name=self._name, daemon=True)
        self._thread.start()
        return True

    def alive(self) -> bool:
        """Whether the last target started is still running (CR-020-02)."""
        return self._thread is not None and self._thread.is_alive()


# ADR 217 (CR-020-02): the GAME_END_B stall guard forces GAME_LOBBY this long after
# GAME_END_B was entered, but not while the end-of-round click-through still runs.
# Since ADR 213 the watcher's wait restarts after each new click, and on 2026-12-08
# at 07:11 and 17:52 the guard fired at 30 s with it still running, so the lobby
# scan clicked beside it. GAME_END_B_HARD_LIMIT_S still frees a click-through that
# hangs (a stuck OCR read or click). In the 104 rounds of 2026-12-08 16:27 to
# 2026-12-09 03:47 the click-through ran at most 31 s from GAME_END_B (17:52, the
# guard's firing above); every other round ended within 25 s.
GAME_END_B_STALL_S = 30.0
GAME_END_B_HARD_LIMIT_S = 120.0


def _game_end_b_overdue(waited_s: float, click_through_alive: bool) -> bool:
    """ADR 217: whether the GAME_END_B stall guard takes the FSM to GAME_LOBBY now:
    past `GAME_END_B_STALL_S` with no click-through running, or past
    `GAME_END_B_HARD_LIMIT_S` whatever runs."""
    if waited_s <= GAME_END_B_STALL_S:
        return False
    return not click_through_alive or waited_s > GAME_END_B_HARD_LIMIT_S


# Popups whose detection crop is not the button to click: the crop the click goes
# to instead. PARTY_ENDED (2026-10-19): the message is read, OK below it is clicked.
_POPUP_CLICK_TARGETS = {
    "event_refresh": "event_refresh_dismiss",
    "PARTY_ENDED": "PARTY_ENDED_OK",
}


def _invite_click_target(accept_invite: bool, crops) -> "str | None":
    """Which crop dismisses a party-invite popup, given the accept/decline policy.

    ACCEPT and REJECT are two buttons in the *same* dialog, and the INVITED crop
    is positioned on ACCEPT — so declining an invite means clicking a different
    crop, not skipping the click. An undismissed invite dialog sits over the
    lobby and strands the FSM.

    Returns None when the crop the policy calls for is not calibrated. The
    caller must then click nothing: falling back to the other button would
    silently invert the operator's decision, which is a worse failure than a
    dialog left up (ADR 084 stall recovery already handles a stranded lobby).
    """
    target = "INVITED" if accept_invite else "REJECT"
    return target if target in crops else None


# Seconds between two clicks on a party-invite dialog, in place of the 30 s
# every other popup waits. On 2026-12-10 an ACCEPT click at 07:11:45 did not take,
# and the dialog then sat for 34 s of cooldown. A second invite at 07:11:29 waited
# out the 07:11:11 click's cooldown for 16 s. The floor: the quick-scan reads
# frames up to 3 s old, and the dialog closes within 1.5 s of a click that takes,
# so a frame read 6 s after a click cannot show the dialog that click closed.
INVITE_RECLICK_S = 6.0
_POPUP_COOLDOWN_S = {"INVITED": INVITE_RECLICK_S}


def _invite_still_up(shown: "bool | None", logger) -> bool:
    """True when the frame grabbed after ACCEPT still shows the invite dialog.

    The caller then neither logs the invite accepted nor readies up: the lobby
    scan clicks ACCEPT again once `INVITE_RECLICK_S` has passed. A failed read
    (None) is not evidence either way, and the accept carries on as before.
    """
    if shown:
        logger.warning("📋 INVITED: ACCEPT did not take — the dialog is still up 1.5 s "
                       "after the click; the lobby scan clicks it again %.0f s after it",
                       INVITE_RECLICK_S)
        return True
    if shown is None:
        logger.info("INVITED: could not read whether the dialog closed — carrying on "
                    "as accepted")
    return False


# An accepted invite puts the aircraft in someone else's squad. The lobby frame
# grabbed after ACCEPT shows that squad, so the operator can see who it was.
INVITE_CAPTURE_DIR = "test_screenshots/invite"


def _save_invite_screenshot(frame, logger, directory=INVITE_CAPTURE_DIR) -> "Path | None":
    """Save the lobby frame after an accepted invite, within the capture budget.

    Returns the path written, or None when nothing was. Never raises: it runs on
    the thread that readies up, and a failed screenshot must not stop that click.
    """
    try:
        import cv2
        out_dir = Path(directory)
        if not capture_budget.admit(out_dir, "Invite capture"):
            return None
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"invite_{time.strftime('%Y%m%d_%H%M%S')}.png"
        if not cv2.imwrite(str(path), frame):
            logger.warning("Invite capture: write failed: %s", path)
            return None
        logger.info("📋 INVITED accepted — squad screenshot saved to %s", path)
        return path
    except Exception as e:
        logger.warning("Invite capture: failed to save frame: %s: %s", type(e).__name__, e)
        return None


# Seconds between choosing a reward card and pressing SELECT ONE: the button
# is inert until the card is chosen. Named guess, not measured.
CHOOSE_REWARDS_ACCEPT_DELAY_S = 1.5
_CHOOSE_REWARDS_STATES = (GameState.GAME_LOBBY, GameState.GAME_UNKNOWN,
                          GameState.GAME_STARTING_STALLED)


def _wait_for_tick_telemetry(analyzer, ammo_events, since_ts: float, wait_s: float,
                             clock=time.time, start_grace_s: float = 0.25) -> bool:
    """Wait for the telemetry reading of this tick's frame (Code Review 019 cycle 38).

    The tree used to decide about 0.1 s into the tick, on the reading of the
    tick before: every climb trigger acted on a frame 1.54 s old. This tick's
    reading lands about 0.45 s in. Returns True once it is in the filter, and
    False at ``since_ts + wait_s``, or once no reading of a frame grabbed since
    ``since_ts`` is on its way ``start_grace_s`` into the tick. The grace is the
    background pass's own start: live, the tree got here 1 to 2 ms after the
    pass was scheduled, before it had submitted the reading (cycle 38).
    A new missile alert still deploys flares while it waits.
    """
    deadline = since_ts + wait_s
    while not analyzer.telemetry_landed_since(since_ts):
        now = clock()
        in_flight = analyzer.telemetry_in_flight_since(since_ts)
        if not in_flight and now - since_ts >= start_grace_s:
            # It may have landed between the two checks.
            return analyzer.telemetry_landed_since(since_ts)
        remaining = deadline - now
        if remaining <= 0:
            return False
        # Nothing wakes the wait when the pass submits, only when it lands.
        analyzer.telemetry_event.wait(timeout=min(remaining, 0.05 if in_flight else 0.02))
        analyzer.telemetry_event.clear()
        if analyzer.incoming_event.is_set():
            analyzer.incoming_event.clear()
            ammo_events.deploy_flares_on_new_incoming()
    return True


def _pick_card_then_commit(ctrl, analyzer, logger, pick_crop: str, commit_crop: str,
                           what: str, delay_s: float = CHOOSE_REWARDS_ACCEPT_DELAY_S):
    """Click a card on a choice overlay, then its commit button `delay_s` later.

    The button is inert until a card is chosen, so the two clicks are ordered.
    The second runs from a thread so the main loop is not held, and is dropped
    if the game has moved on. Returns the thread, or None when a crop is
    missing and nothing was clicked.
    """
    missing = [name for name in (pick_crop, commit_crop) if name not in analyzer.crops]
    if missing:
        logger.warning("Stall recovery: %s not calibrated — the %s is left "
                       "for the operator", " and ".join(missing), what)
        return None
    ctrl.click_crop(analyzer.crops[pick_crop], block=False, count=1, region_name=pick_crop)

    def _commit():
        time.sleep(delay_s)
        if analyzer.game_state not in _CHOOSE_REWARDS_STATES:
            logger.debug("%s suppressed — state is %s", commit_crop, analyzer.game_state)
            return
        ctrl.click_crop(analyzer.crops[commit_crop], block=False, count=1,
                        region_name=commit_crop)

    thread = threading.Thread(target=_commit, daemon=True)
    thread.start()
    return thread


def _choose_middle_reward(ctrl, analyzer, logger,
                          delay_s: float = CHOOSE_REWARDS_ACCEPT_DELAY_S):
    """Anomaly 006: take the middle reward on the CHOOSE REWARDS overlay.

    Operator, 2026-10-02: "it should always choose the reward in the middle of
    the screen then accept".
    """
    return _pick_card_then_commit(ctrl, analyzer, logger, "STALL_CHOOSE_REWARDS_PICK",
                                  "STALL_CHOOSE_REWARDS_ACCEPT", "reward", delay_s)


def _give_parts_to_second_jet(ctrl, analyzer, logger,
                              delay_s: float = CHOOSE_REWARDS_ACCEPT_DELAY_S):
    """Anomaly 004: the SELECT AN AIRCRAFT TO RECEIVE PARTS overlay.

    Operator, 2026-11-10: "select the 2nd jet and click CONFIRM".
    """
    return _pick_card_then_commit(ctrl, analyzer, logger, "STALL_PARTS_PICK",
                                  "STALL_PARTS_CONFIRM", "parts choice", delay_s)


def _alive_transition_disposition(state, alive_after_observed_death: bool) -> str:
    """Classify an alive (dead→alive health) transition by FSM state (ADR 061).

    Returns one of:
      restart_path     — GAME_BATTLE: run the ADR 059 restart flow.
      terminate_eject  — GAME_BATTLE_EJECT after an observed death: the respawn
                         happened but overlay OCR missed it; stop the eject and
                         keep the event armed.
      consume_spurious — GAME_BATTLE_EJECT without an observed death: the
                         synthetic eject-start transition; consume it.
      consume_other    — any other state (manual, lobby, ...): consume it.

    @relation(SAF-002, scope=function)
    """
    if state == GameState.GAME_BATTLE:
        return "restart_path"
    if state == GameState.GAME_BATTLE_EJECT:
        return "terminate_eject" if alive_after_observed_death else "consume_spurious"
    return "consume_other"


def _claim_single_instance(name: str = "wingman-main") -> "socket.socket | None":
    """Refuse to start when another wingman is already flying.

    Two instances inject into the same display and fight each other AND the
    operator. Observed 2026-08-30: two instances ran for over an hour, so a
    manual takeover in one left the other still commanding the aircraft — the
    operator reported "alternate inputs overriding my own", and no log said
    anything, because each instance was behaving correctly on its own.

    An abstract Unix socket rather than a PID file: the kernel releases the name
    when the process dies, however it dies, so there is no stale lock to clean
    up after a SIGKILL — which is exactly the case that would otherwise leave
    wingman unable to start.

    Returns the bound socket, which must be kept alive for the process lifetime.
    `name` is parameterised so tests claim their own name: keying on the
    production one would make the suite fail whenever a real session is running,
    which is exactly when soaks and development overlap.

    @relation(SAF-014, scope=function)
    """
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        sock.bind("\0" + name)
    except OSError:
        sock.close()
        return None
    return sock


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


SHUTDOWN_WATCHDOG_S = 90.0
# 2x the rough worst-case a single tick can legitimately cost under
# starvation, not just "much less than 90s" — analyzer.py's per-tick lock
# acquires (background_ocr 5.0s; ammo/fuel/telemetry/health at 1.0s each) sum
# to roughly 9s in a pathological single tick, and this watchdog must not
# force-exit a merely-slow-but-healthy tick before it ever reaches the
# exit_requested check. Found during code review of the first cut (10.0s,
# no headroom above that ~9s figure) — see ADR 121's 2026-09-11 addendum.
SIGNAL_ACK_WATCHDOG_S = 20.0


def _dump_stacks_and_force_exit(banner: str) -> None:
    """Shared tail for both watchdogs below: log, dump every thread to the
    log FILE (not just stderr — an unattended soak has no terminal), then
    os._exit(2). ADR 121 D2/D3: the dump is the only record of where a hang
    stuck, and os._exit (not sys.exit) is deliberate — normal shutdown is by
    definition not happening, so anything that runs atexit handlers or joins
    threads would stick in the same place this is guarding against.
    """
    _log = logging.getLogger(__name__)
    try:
        _log.error(banner)
        for h in list(_log.handlers) + list(logging.getLogger().handlers):
            with contextlib.suppress(Exception):
                h.flush()
        for h in logging.getLogger().handlers:
            stream = getattr(h, "stream", None)
            if stream is not None and not stream.closed:
                with contextlib.suppress(Exception):
                    faulthandler.dump_traceback(file=stream, all_threads=True)
                    stream.flush()
    finally:
        os._exit(2)


def _arm_shutdown_watchdog(timeout_s: float = SHUTDOWN_WATCHDOG_S) -> None:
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
    _cancel_shutdown_watchdog()
    # Cleanup has legitimately begun by definition of being called — whatever
    # was guarding against the signal never being noticed has nothing left to
    # guard. See _arm_signal_ack_watchdog. This is the ONLY place that cancels
    # it on the normal path; every call site of THIS function (main-loop
    # finally:, STANDBY's second Backspace, the Ctrl-C race handler) inherits
    # the cancellation for free.
    _cancel_signal_ack_watchdog()
    t = threading.Timer(timeout_s, lambda: _dump_stacks_and_force_exit(
        f"SHUTDOWN WATCHDOG: cleanup still running after {timeout_s:.0f}s — "
        "dumping all thread stacks and forcing exit"))
    t.daemon = True
    t.start()
    globals()["_SHUTDOWN_WATCHDOG_TIMER"] = t


def _cancel_shutdown_watchdog() -> None:
    """Disarm the watchdog. ADR 124.

    STANDBY parks the process for as long as the operator wants to fly, so it
    is an unbounded wait BY DESIGN — not a stalled cleanup. The watchdog was
    armed at the top of the same `finally` block and killed a live standby
    after 90 s on 2026-09-05, taking the SAF-010 handback with it.
    """
    t = globals().get("_SHUTDOWN_WATCHDOG_TIMER")
    if t is not None:
        with contextlib.suppress(Exception):
            t.cancel()
        globals()["_SHUTDOWN_WATCHDOG_TIMER"] = None


def _arm_signal_ack_watchdog(signal_name: str, timeout_s: float = SIGNAL_ACK_WATCHDOG_S) -> None:
    """Force an exit if a termination signal ran its handler but nothing
    downstream ever noticed. ADR 121 (2026-09-11 addendum).

    `_arm_shutdown_watchdog` bounds cleanup once the main loop has already
    broken out of `while True:` — it is armed from the `finally:` block that
    only runs after that break happens. On 2026-09-11 a SIGTERM produced no
    such break for 75+ seconds: the loop kept ticking normally, once a
    second, and `exit_requested.is_set()` — checked unconditionally at the
    top of every tick, before anything else — never once returned True. The
    90 s watchdog could not help, because the code that arms it was never
    reached.

    This is armed from INSIDE the SIGTERM/SIGHUP handler itself, the instant
    `exit_requested.set()` runs, instead of waiting for the loop to react to
    it. If `_arm_shutdown_watchdog` fires first for any reason — the loop DID
    break, or STANDBY's own close path ran — it cancels this timer there,
    because that is exactly the signal that cleanup has legitimately begun.

    CALLERS MUST STAND THIS DOWN before entering any state where
    exit_requested is deliberately not honored — STANDBY's parked wait for a
    second Backspace does not check exit_requested at all, and does not run
    through `_arm_shutdown_watchdog` until that second Backspace arrives. A
    code-review pass on the first cut of this function found exactly that
    gap: a signal arriving while parked in STANDBY force-killed the session
    10s later with no cleanup, reproducing the ADR 124 incident on a 9x
    shorter fuse. STANDBY's entry now calls _cancel_signal_ack_watchdog
    explicitly, immediately after its existing _cancel_shutdown_watchdog call.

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
    _cancel_signal_ack_watchdog()
    t = threading.Timer(timeout_s, lambda: _dump_stacks_and_force_exit(
        f"SIGNAL ACK WATCHDOG: {signal_name} was handled {timeout_s:.0f}s ago "
        "but cleanup never started — dumping all thread stacks and forcing exit"))
    t.daemon = True
    t.start()
    globals()["_SIGNAL_ACK_WATCHDOG_TIMER"] = t


def _cancel_signal_ack_watchdog() -> None:
    """Stand the signal-ack watchdog down. Safe to call whether or not one is armed."""
    t = globals().get("_SIGNAL_ACK_WATCHDOG_TIMER")
    if t is not None:
        with contextlib.suppress(Exception):
            t.cancel()
        globals()["_SIGNAL_ACK_WATCHDOG_TIMER"] = None


def _start_shadow_readers(cfg, cap, analyzer, stats_tracker, *, live: bool):
    """The shadow readers that run on threads of their own, started. Live sessions
    only: a replay's respawn screens and pictures are archived screenshots, not
    this session's.

    - Code Review 019 cycle 19: each death's cause from the game's kill card, read
      on the analyzer's OCR pool. ADR 172: each verdict goes to the round's record,
      the terrain trial's crashes.
    - ADR 230: the pull-out check on every new picture; None when it is off.
    """
    kill_card = KillCardReader(
        read_fn=lambda frame: analyzer.run_ocr(read_card, frame),
        enabled=bool((cfg.get("kill_card") or {}).get(
            "enabled", schema_default("kill_card.enabled"))) and live,
        on_verdict=lambda verdict: stats_tracker.on_event(
            "death_card_" + verdict.replace(" ", "_"), time.time()))
    kill_card.start()
    return (kill_card, start_fast_pullout(cfg, cap, analyzer) if live else None,
            start_score_popup(cfg, cap, analyzer) if live else None)   # ADR 238


def _rotate_previous_log(log_path: Path) -> "Path | None":
    """Move the previous log to logs/<stem>_<last-write-time><suffix>; the
    archive's path, or None when there was nothing to move or it failed.

    Rotate, never truncate: mode="w" on a fixed filename destroyed two
    sessions' forensic records (the 2026-07-30 log, 21,541 lines, was
    overwritten before its review could re-verify anything). Rename is atomic,
    and a process still holding the old fd is unaffected.

    Never onto an archive that exists either. On 2026-12-13 a start refused by
    the single-instance guard (SAF-014) rotated the running session's log at
    08:26:40 and left a log of its own with the same last-write second. The
    next start's rename replaced the session's 5.9 MB log with that one. A
    name already taken gets _2, _3 and so on.
    """
    try:
        if not log_path.exists() or log_path.stat().st_size == 0:
            return None
        stamp = datetime.fromtimestamp(log_path.stat().st_mtime).strftime("%Y%m%d_%H%M%S")
        backup_dir = log_path.parent / "logs"
        backup_dir.mkdir(exist_ok=True)
        target, n = backup_dir / f"{log_path.stem}_{stamp}{log_path.suffix}", 1
        while target.exists():
            n += 1
            target = backup_dir / f"{log_path.stem}_{stamp}_{n}{log_path.suffix}"
        log_path.rename(target)
        return target
    except OSError as e:
        print(f"WARNING: could not rotate previous log {log_path}: {e}", file=sys.stderr)
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="wingman/config.yaml")
    parser.add_argument("--log-level", default="INFO", help="Console log level (DEBUG, INFO, WARNING, ERROR)")
    parser.add_argument("--log-file", default=None, metavar="PATH",
                        help="Write DEBUG-level logs to this file (console keeps --log-level)")
    parser.add_argument("--replay-config", default=None,
                        help="Path to replay config mapping PATH names to [SCREENSHOTNAME, TIME_TO_INJECT] steps")
    parser.add_argument("--replay-path", default=None,
                        help="Replay path name to run (defaults to first path in --replay-config)")
    parser.add_argument("--replay-screenshot-dir", default="test_screenshots/integration_test",
                        help="Directory containing replay screenshots")
    parser.add_argument("--replay-exit-after", type=float, default=3.0,
                        help="Seconds to run after the last replay injection before exiting")
    parser.add_argument("--replay-report", default="tests/test-output/replay_required_screenshots.json",
                        help="Where to write required/missing replay screenshot report")
    parser.add_argument("--replay-intents-output", default="tests/test-output/replay_action_intents.json",
                        help="Where to write recorded replay action intents")
    parser.add_argument("--replay-assertions-output", default="tests/test-output/replay_assertions.json",
                        help="Where to write replay assertion results and timing gates")
    parser.add_argument("--capture-path-config", default=None,
                        help="Path to capture config mapping PATH names to replay steps")
    parser.add_argument("--capture-path", default=None,
                        help="Capture path name to run")
    parser.add_argument("--capture-screenshot-dir", default="test_screenshots/integration_test",
                        help="Directory to write captured screenshots")
    parser.add_argument("--capture-overwrite", action="store_true",
                        help="Overwrite existing capture screenshots")
    parser.add_argument("--capture-timeout-s", type=float, default=20.0,
                        help="Seconds to wait per capture step before timing out")
    parser.add_argument("--capture-summary", default="tests/test-output/capture_summary.json",
                        help="Where to write live capture summary")
    parser.add_argument("--capture-allow-inject", action="store_true",
                        help="Allow synthetic inject_trigger use during live capture")
    parser.add_argument("--capture-start-at-step", default=None,
                        help="Optional screenshot_name to resume capture from")
    parser.add_argument("--capture-pin-region", action="store_true",
                        help="Pin capture to the config region instead of auto-detecting the "
                             "game window. Required for the ADR 045 presenter lane (frames are "
                             "drawn AT the region); wrong for real-game capture (make p1/p2/p3), "
                             "where the game window sits at its own desktop offset.")
    parser.add_argument("--record-session", action="store_true",
                        help="Design 012: record a video of this session (logs/session_<run_id>.mp4) "
                             "paired with a JSONL behavior-tree trace (logs/bt_trace_<run_id>.jsonl), "
                             "both keyed to PerformanceTracker.run_id. Opt-in — set via the "
                             "Makefile's 'v' argument (make r v), not the default.")
    args = parser.parse_args()

    console_level = getattr(logging, args.log_level.upper(), logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    console_handler = logging.StreamHandler()
    console_handler.stream.reconfigure(encoding="utf-8", errors="replace")
    console_handler.setFormatter(fmt)
    console_handler.setLevel(console_level)

    handlers = [console_handler]

    if args.log_file:
        # mode="w" is kept for the NEW file so the ADR044/045 replay
        # validators still see only the current run's lines.
        _rotate_previous_log(Path(args.log_file))
        file_handler = logging.FileHandler(args.log_file, mode="w", encoding="utf-8")
        file_handler.setFormatter(fmt)
        file_handler.setLevel(logging.DEBUG)
        handlers.append(file_handler)

    root_level = logging.DEBUG if args.log_file else console_level
    logging.basicConfig(level=root_level, handlers=handlers)

    # EasyOCR builds its DataLoader with pin_memory=True unconditionally
    # (easyocr/recognition.py:203), which torch warns about on a CPU-only host —
    # and this host is CPU-only by design (ADR 020). The warning is correct and
    # says nothing actionable.
    #
    # It repeats because Python's once-per-location dedupe is defeated:
    # heap_census.py uses warnings.catch_warnings(), and LEAVING that block
    # bumps the global filters version, invalidating every module's
    # __warningregistry__. So the next OCR read warns again, indefinitely.
    # Verified 2026-08-30: same call site warns once; warns again after a
    # catch_warnings block.
    #
    # Silenced by message rather than by muting UserWarning or the torch module,
    # so an unrelated warning from the same place still reaches the log. Warnings
    # go to stderr, not through logging, which is why it interleaves unformatted.
    warnings.filterwarnings(
        "ignore",
        message=r".*pin_memory.*no accelerator is found.*",
        category=UserWarning,
    )
    logger = logging.getLogger("wingman")

    # CR-018-16: a live run takes the operator's local overlay; replay and
    # capture runs must not depend on one machine's settings.
    _live_run = not (args.replay_config or args.capture_path_config)
    cfg = load_config(args.config, local_overlay=_live_run)
    logger.info("Configuration loaded from %s", args.config)
    _path_config = args.replay_config or args.capture_path_config
    if _path_config:
        # A replay or live-capture path pins the configuration it models (its
        # config_overrides), validated like any other config. ADR 189 extends this
        # to the capture lane, so the ADR 045 live gate can pin its Good-Luck path.
        _replay_overrides = load_replay_config_overrides(Path(_path_config))
        if _replay_overrides:
            cfg = merge_config(cfg, _replay_overrides)
            assert_valid_config(cfg, source=f"{args.config} + {_path_config}")
            logger.info("Replay: %s overrides %s", _path_config,
                        ", ".join(overlay_keys(_replay_overrides)))
    if _live_run:
        _overlay = read_overlay(args.config)
        if _overlay:
            logger.info("Configuration: local overlay %s sets %s",
                        local_config_path(args.config),
                        ", ".join(overlay_keys(_overlay)))

    # Cross-session disk safety net: capture features cap themselves per
    # session only, and rotated logs were never deleted (2026-09-24: about
    # 19 GB across capture folders and logs/). Rotation above runs before the
    # config exists, so the rotated logs are pruned here.
    capture_budget.configure(cfg)
    if args.log_file:
        _log_path = Path(args.log_file)
        _files, _bytes = capture_budget.section_budget(
            cfg, "rotated_logs", (200, 2048 * 1024 ** 2))
        capture_budget.prune(_log_path.parent / "logs",
                             f"{_log_path.stem}_*{_log_path.suffix}", _files, _bytes)

    # foundry HLDD 001: say which host mode this session is running under.
    # TRIAL latches and nothing restores it, so a session can silently run
    # with Jenkins and Redmine down — worth stating loudly at the top of the
    # log rather than leaving it to be inferred from the machine afterwards.
    host_mode = log_host_mode()
    # Before anything touches the game: two instances would fight each other.
    _instance_lock = _claim_single_instance()
    if _instance_lock is None:
        logger.error(
            "Another wingman instance is already running — refusing to start. "
            "Two instances inject into the same display and fight each other "
            "and the operator. Stop the other one first.")
        return 1

    # ADR 099: the nested display lane. The game runs on its own X server, where
    # it is the only client and so always focused. ONLY capture and injection
    # move there - hotkey observation stays on the operator's DISPLAY, because
    # XRecord must watch the keyboard where their hands actually are. See the
    # note in input_linux.set_injection_display.
    _nested = cfg.get("nested", {}) or {}
    _nested_on = bool(_nested.get("enabled", False))
    # The ADR 037/045 replay and live-capture lanes drive DISPLAY, never the
    # nested server: the live lane presents screenshots there. Under make that
    # is a private Xvfb (scripts/gate-display.sh, ADR 153); `make newpaths`
    # keeps the session display, where the real game runs. Routing injection
    # to a display that does not exist made every keypress fail — 51 "Can't connect to display :3" errors, and the
    # ADR 045 gate red, because the lane inherited nested.enabled from config.
    # Derived from args here rather than the replay_mode/capture_mode locals,
    # which are computed further down — this has to settle before the focus
    # guard and Capture are built.
    _lane_drives_real_screen = bool(args.replay_config or args.capture_path_config)
    if _nested_on and _lane_drives_real_screen:
        logger.info("ADR 099: nested lane disabled for the %s lane — it drives "
                    "DISPLAY %s",
                    "replay" if args.replay_config else "capture",
                    os.environ.get("DISPLAY", "(unset)"))
        _nested_on = False
    _nested_override = os.environ.get("WINGMAN_NESTED", "").strip().lower()
    if _nested_override in ("0", "false", "no"):
        _nested_on = False
    elif _nested_override in ("1", "true", "yes"):
        _nested_on = True
    nested_display = None
    # ADR 156: the display whose host-pointer devices clicks may detach, so the
    # shutdown path can make sure they are attached again.
    pointer_isolated_display = None
    # ADR 157: the guard that releases modifiers left held on the nested display.
    stuck_modifier_guard = None
    # ADR 220: the guard that puts a framed game window back to borderless.
    window_frame_guard = None
    present_copy_guard = None
    nested_size_guard = None
    takeover_recorder = None   # ADR 237
    if _nested_on and sys.platform != "win32":
        nested_display = str(_nested.get("display") or ":3").strip()
        from .input_linux import (set_injection_display, set_injected_keys,
                                  set_takeover_keys, set_handback_keys,
                                  set_echo_safe_keys, set_operator_release_keys)
        from .keybindings import MISSION_J20_KEY, AUTO_MISSION_KEY
        from .controller import INJECTABLE_KEYS, TAKEOVER_KEYS
        set_injection_display(nested_display)
        # ADR 099: on the nested display these are wingman's own keystrokes;
        # on the operator's, hotkeys additionally require ctrl+alt so ordinary
        # typing cannot fly the aircraft.
        set_injected_keys(INJECTABLE_KEYS)
        set_takeover_keys(TAKEOVER_KEYS)
        # SAF-001: the start key hands the aircraft back. Home since ADR 212;
        # wingman never injects it, so these carve-outs no longer matter for
        # it, but they keep it deliverable if it is ever rebound to a key
        # wingman presses.
        set_handback_keys(
            (MISSION_J20_KEY, AUTO_MISSION_KEY),
            manual_state_fn=lambda: analyzer.game_state == GameState.GAME_BATTLE_MANUAL)
        # The start key must ALSO work outside manual takeover — it is the operator's
        # safety valve for forcing GAME_BATTLE out of any wedged state (e.g. a
        # stuck GAME_LOBBY blackout), not just the handback case above.
        # controller.py's own programmatic-key bracket + grace window already
        # discriminates wingman's periodic game_starting_loop presses from a
        # genuine operator press, so it is safe to always deliver.
        set_echo_safe_keys((MISSION_J20_KEY,))
        # ADR 099 D4c: Backspace's second press (close everything) only fires
        # after the first press already stopped wingman's automation, so
        # there is nothing left for a stray keypress to hijack by then — the
        # first press keeps requiring ctrl+alt. `ctrl` is assigned later in
        # this function; the lambda resolves it at call time, same as
        # `manual_state_fn` above resolving `analyzer`.
        set_operator_release_keys(
            ('backspace',), operator_stopped_fn=lambda: ctrl.operator_stop_requested())
        from .input_linux import _observe_display_names
        logger.info("ADR 099: nested lane ACTIVE - capture and injection on %s, "
                    "hotkeys observed on %s", nested_display,
                    ", ".join(_observe_display_names()))
        # ADR 156 / Anomaly 009: Xwayland 24.1.10 delivers XTest clicks to a
        # window only while the operator's mouse is over the nested window. A
        # click detaches the server's host-pointer devices for as long as it
        # takes and reattaches them, so the operator's mouse keeps working in
        # the game window. Reattach here too: a session that was killed
        # mid-click may have left them detached on a server that is still up.
        if bool(_nested.get("isolate_pointer",
                            schema_default("nested.isolate_pointer"))):
            from .input_linux import set_pointer_isolation_display
            from .pointer_isolation import set_host_pointer_isolated
            pointer_isolated_display = nested_display
            set_pointer_isolation_display(nested_display)
            _leftover = set_host_pointer_isolated(nested_display, False)
            logger.info("ADR 156: clicks on %s detach the host pointer only while "
                        "they are sent%s", nested_display,
                        (" (reattached leftover: %s)" % ", ".join(_leftover))
                        if _leftover else "")
        # ADR 157: Alt left held when the operator Alt+Tabs away turns their
        # next Enter into Alt+Enter, and the game drops to a framed window.
        if bool(_nested.get("release_stuck_modifiers",
                            schema_default("nested.release_stuck_modifiers"))):
            from .input_linux import StuckModifierGuard
            stuck_modifier_guard = StuckModifierGuard(nested_display)
            stuck_modifier_guard.start()
            logger.info("ADR 157: releasing modifier keys held on %s for more "
                        "than 1.5s", nested_display)
        # ADR 220: whatever leaves Wine believing Alt is down, the operator's
        # next Enter frames the game window and shifts every crop. Put it back.
        if bool(_nested.get("repair_window_frame",
                            schema_default("nested.repair_window_frame"))):
            from .window_frame_guard import WindowFrameGuard
            window_frame_guard = WindowFrameGuard(nested_display)
            window_frame_guard.start()
        # ADR 237 (Design 022 Phase 7): the operator's keys through each takeover.
        takeover_recorder = start_takeover_recorder(
            cfg, nested_display, lambda: analyzer.game_state == GameState.GAME_BATTLE_MANUAL,
            grab_fn=lambda: cap.grab_from_thread())   # ADR 241: cap is bound below
        # ADR 099 V3: the game falls to one frame a second while its window on
        # the desktop is not shown (measured 2026-10-04). Off by default.
        if bool(_nested.get("block_page_flips", schema_default("nested.block_page_flips"))):
            from .present_copy_guard import PresentCopyGuard
            present_copy_guard = PresentCopyGuard(nested_display)
            present_copy_guard.start()
        # ADR 162 / Anomaly 015: resizing the nested window resizes the nested
        # screen, and a screen smaller than the capture region fails every grab.
        if bool(_nested.get("restore_size", schema_default("nested.restore_size"))):
            from .nested_size_guard import NestedSizeGuard
            nested_size_guard = NestedSizeGuard(nested_display,
                                                str(_nested.get("size") or "1920x1200"))
            nested_size_guard.start()

    # ADR 098: gate injection on the game having focus. Installed process-wide
    # because the injection sites are module-level in controller.
    #
    # ADR 099: the guard must interrogate the display injection actually targets.
    # Left on the operator's display while the game runs nested, it finds no game
    # window, concludes "not the game" and suppresses every key and click - the
    # guard silently disabling the thing it exists to protect. An explicit
    # focus_guard.display in config still wins.
    _fg_cfg = config_for_display(cfg.get("focus_guard", {}), nested_display)
    if nested_display and _fg_cfg.get("display") == nested_display:
        logger.info("ADR 099: focus guard follows injection to display %s",
                    nested_display)
    focus_guard = FocusGuard(_fg_cfg)
    set_focus_guard(focus_guard)
    if focus_guard.enabled:
        logger.info("ADR 098: focus guard ACTIVE - injection suppressed when the "
                    "game does not have focus")


    region = (
        cfg["region"]["left"],
        cfg["region"]["top"],
        cfg["region"]["width"],
        cfg["region"]["height"],
    )
    monitor_index = cfg.get("monitor", 1)

    _gwo = cfg.get("game_window_offset", {}) or {}
    _gwo_x = _gwo.get("x")
    _gwo_y = _gwo.get("y")
    game_window_offset = (int(_gwo_x), int(_gwo_y)) if (_gwo_x is not None and _gwo_y is not None) else None
    if game_window_offset:
        logger.info("game_window_offset from config: (%d, %d)", *game_window_offset)

    exit_requested = threading.Event()
    # SIGTERM must take the same graceful path as Backspace: daemon threads die
    # without their finally blocks, and XTest key state lives in the X SERVER —
    # a hard kill mid-eject leaves NOSE_DOWN/AFTERBURNER pressed for the whole
    # X session. Route it through exit_requested so cleanup() releases keys.
    #
    # SIGHUP gets the same handler. Unhandled, its default action is immediate
    # termination — no exception, no "Exit requested" log, no session summary,
    # no nested-display teardown (ADR 099/105 never get to run). Observed
    # 2026-09-08: the controlling terminal closing killed wingman this
    # way mid-session, and the orphaned Xwayland :3 outlived it. This is a
    # SEPARATE gap from ADR 121's shutdown watchdog, which only arms once
    # exit_requested is already set — SIGHUP previously never set it.
    #
    # Each handler also arms _arm_signal_ack_watchdog immediately, rather than
    # relying solely on the main loop noticing exit_requested on its own next
    # tick. Observed 2026-09-11: a SIGTERM produced no break out of the main
    # loop for 75+ seconds despite the loop ticking normally throughout — see
    # ADR 121's 2026-09-11 addendum.
    #
    # Only arms it on the FIRST signal: exit_requested is one-way (nothing
    # ever clears it), so a repeat SIGTERM/SIGHUP arriving after the first has
    # already been acted on would otherwise re-arm a fresh, uncancelled timer
    # with no later _arm_shutdown_watchdog call left to stand it down — found
    # in the same code-review pass as the STANDBY gap below, e.g. a second
    # signal landing mid-cleanup (systemd's stop-then-kill pattern) could
    # force-exit before _close_session finishes, destroying the very
    # session-summary/stats artifacts ADR 121 exists to protect.
    def _make_terminate_handler(name):
        def _handler(_sig, _frm):
            first_signal = not exit_requested.is_set()
            exit_requested.set()
            if first_signal:
                _arm_signal_ack_watchdog(name)
        return _handler

    try:
        import signal
        signal.signal(signal.SIGTERM, _make_terminate_handler("SIGTERM"))
        signal.signal(signal.SIGHUP, _make_terminate_handler("SIGHUP"))
    except (ValueError, OSError) as e:  # non-main thread or unsupported platform
        print(f"WARNING: SIGTERM/SIGHUP handler not installed ({e}); "
              "a SIGTERM or SIGHUP may leave injected keys held", file=sys.stderr)
    replay_mode = bool(args.replay_config)
    capture_mode = bool(args.capture_path_config)
    replay_capture = None
    replay_assertions = None
    live_capture = None

    # Initialize main components
    if replay_mode and capture_mode:
        raise ValueError("Use either --replay-config or --capture-path-config, not both")

    if replay_mode:
        replay_config_path = Path(args.replay_config)
        replay_screenshot_dir = Path(args.replay_screenshot_dir)
        replay_report_path = Path(args.replay_report)

        replay_path_map = load_replay_paths(replay_config_path)
        required = build_required_screenshot_dictionary(replay_path_map)
        missing = find_missing_screenshots(required, replay_screenshot_dir)
        write_required_screenshot_report(replay_report_path, replay_screenshot_dir, required, missing)

        replay_path = select_replay_path(replay_config_path, args.replay_path)
        replay_assertions = ReplayAssertionEngine(replay_path.path_name, replay_path.steps)
        logger.info("Replay mode enabled: path=%s, screenshots=%s", replay_path.path_name, replay_screenshot_dir)
        if any(missing_names for missing_names in missing.values()):
            logger.warning("Replay screenshot report indicates missing files; see %s", replay_report_path)

        replay_capture = ScreenshotReplayCapture(
            region=region,
            screenshot_dir=replay_screenshot_dir,
            steps=replay_path.steps,
        )
        cap = replay_capture
    elif capture_mode:
        capture_config_path = Path(args.capture_path_config)
        capture_screenshot_dir = Path(args.capture_screenshot_dir)
        live_path = select_replay_path(capture_config_path, args.capture_path)
        live_capture = LivePathCaptureEngine(
            path_name=live_path.path_name,
            steps=live_path.steps,
            screenshot_dir=capture_screenshot_dir,
            region=region,
            overwrite=args.capture_overwrite,
            timeout_s=args.capture_timeout_s,
            allow_inject=args.capture_allow_inject,
            start_at_step=args.capture_start_at_step,
            auto_resume=False,
            timeout_advances=False,
            out_of_order=True,
        )
        # Two capture lanes share this branch and need OPPOSITE offsets:
        # - ADR 045 presenter lane (--capture-pin-region): the presenter draws
        #   the timed screenshots AT the config region, so capture must be
        #   pinned there — auto-detecting the game window is actively wrong
        #   (when capture followed the game window it recorded live gameplay
        #   instead of the presented frames and every step failed — 2026-08-09
        #   run of that day).
        # - Real-game capture (make p1/p2/p3, no flag): the game window sits at
        #   its own desktop offset (observed +66+69), so capture must
        #   auto-detect exactly like a normal run. Pinning here shifts every
        #   crop by that offset, OCR classifies nothing, and the lane dies at
        #   the 90 s startup gate with zero screenshots (two 2026-08-13
        #   runs — the pin was unconditional from 2026-08-09 until now).
        if args.capture_pin_region:
            lane_offset = (int(region[0]), int(region[1]))
            cap = Capture(region, monitor_index, game_window_offset=lane_offset)
            offset_note = f"capture pinned to config region at ({lane_offset[0]}, {lane_offset[1]})"
        else:
            cap = Capture(region, monitor_index, game_window_offset=game_window_offset)
            offset_note = "game-window auto-detect (real-game capture)"
        logger.info(
            "Capture mode enabled: path=%s, screenshots=%s, mode=non-strict, %s",
            live_path.path_name,
            capture_screenshot_dir,
            offset_note,
        )
    else:
        cap = Capture(region, monitor_index, game_window_offset=game_window_offset,
                      display=nested_display,
                      # Future 020 item 5: thread grabs over one X connection.
                      shared_grab=bool(nested_display) and bool(_nested.get(
                          "shared_grab", schema_default("nested.shared_grab"))))

    tracker = PerformanceTracker(cfg, version=WINGMAN_VERSION)
    analyzer = GameStateAnalyzer(cfg, tracker=tracker)  # also usable as a context manager via __enter__/__exit__

    # Design 012: opt-in session video + behavior-tree trace, keyed to the
    # same run_id. Real/live sessions only — replay/capture mode already
    # have their own dedicated capture engines, and filming a replay would
    # just re-record pre-recorded screenshots.
    video_recorder = None
    bt_trace_writer = None
    # Pre-declared for the same reason as the two above: the finally block
    # far below checks `hud_renderer is not None` unconditionally, which
    # would raise NameError instead of running the rest of cleanup if an
    # exception hit before HudRenderer.from_config() runs.
    hud_renderer = None
    if args.record_session and not replay_mode and not capture_mode:
        from .session_recording import BtTraceWriter, VideoRecorder
        Path("logs").mkdir(exist_ok=True)
        _rec_cfg = cfg.get("session_recording", {}) or {}
        _files, _bytes = capture_budget.section_budget(
            cfg, "session_video", (8, 6144 * 1024 ** 2))
        capture_budget.prune("logs", "session_*.mp4", _files, _bytes, reserve=1)
        capture_budget.prune("logs", "session_*.frames.csv", _files, _bytes, reserve=1)
        video_recorder = VideoRecorder(
            region, monitor_index, game_window_offset, nested_display,
            out_path=f"logs/session_{tracker.run_id}.mp4",
            fps=float(_rec_cfg.get("fps", 2.0)),
            scale=float(_rec_cfg.get("scale", 0.5)),
        )
        video_recorder.start()
        bt_trace_writer = BtTraceWriter(f"logs/bt_trace_{tracker.run_id}.jsonl")
        logger.info("Design 012: recording session video to logs/session_%s.mp4 "
                    "(each frame's time in logs/session_%s.frames.csv) "
                    "and behavior-tree trace to logs/bt_trace_%s.jsonl",
                    tracker.run_id, tracker.run_id, tracker.run_id)

    # Party invites are DECLINED by default: accepting drops the aircraft into
    # someone else's squad mid-session, which silently changes what an unattended
    # soak is actually measuring.
    accept_invite = bool(cfg.get("accept_invite", False))
    logger.info("Party invites: %s", "ACCEPT" if accept_invite else "DECLINE (accept_invite=false)")

    unattended_mode = cfg.get("unattended_mode", False)
    unattended_active = threading.Event()
    if unattended_mode:
        unattended_active.set()
        logger.info("Unattended mode enabled from config")

    # Load mission restart timing from config
    mission_cfg = cfg.get("mission", {})
    startup_cfg = cfg.get("startup_state_detection", {})
    weapon_loop_interval = mission_cfg.get("weapon_loop_interval", 0.5)
    starting_stalled_reclassify_after_s = float(mission_cfg.get("starting_stalled_reclassify_after_s", 20.0))
    starting_max_wait_s = float(mission_cfg.get("starting_max_wait_s", 90.0))
    # Startup stall watchdog: exit wingman (never the host) if battle is never reached.
    startup_stall_exit_after_s = float(mission_cfg.get("startup_stall_exit_after_s", 600.0))
    unknown_max_wait_s = float(startup_cfg.get("unknown_max_wait_s", 90.0))
    unknown_state_since = 0.0
    startup_classification_complete = False
    capture_startup_failure_reason: str | None = None

    def _on_auto_mission_key():
        """Called when AUTO_MISSION_KEY is pressed. Activates unattended mode for the session."""
        if unattended_mode and not unattended_active.is_set():
            unattended_active.set()
            logger.info("Unattended mode activated by M key press")

    # Target tracker and HUD renderer
    target_tracker = TargetTracker(cfg)
    hud_renderer = HudRenderer.from_config(cfg, live=not replay_mode and not capture_mode)

    # Initialize controller with config-driven weapon loop interval and exit event
    j20_cfg = cfg.get("j20_mission", {})
    debug_cfg = cfg.get("debug", {})
    target_painting_mode = j20_cfg.get("target_painting_mode", False)
    capture_with_overlay = bool(debug_cfg.get("capture_with_overlay", True))
    # Every tuned value comes from the validated config; only the run-mode flags
    # (which the YAML cannot know) are overridden here. See ControllerConfig.
    ctrl = Controller(
        region,
        config=ControllerConfig.from_config(
            cfg,
            weapon_loop_interval=weapon_loop_interval,
            starting_max_wait_s=starting_max_wait_s,
            target_painting_mode=target_painting_mode,
            capture_with_overlay=capture_with_overlay,
            simulate_os_input=replay_mode,
            disable_hotkeys=(replay_mode or capture_mode),
            manual_cue=("" if (replay_mode or capture_mode) else
                        (cfg.get("sound", {}) or {}).get(
                            "manual_cue", schema_default("sound.manual_cue"))),
        ),
        analyzer=analyzer,
        capture=cap,
        exit_event=exit_requested,
        on_auto_mission_key=_on_auto_mission_key,
        crops=analyzer.crops,
    )
    # CR-018-13: the operator hotkeys, formerly registered inside Controller's
    # constructor. Same moment in startup; the controller skips it in replay and
    # capture modes (disable_hotkeys).
    ctrl.register_hotkeys()
    # ADR 136: give the eject heatdive addition a tracker to call directly —
    # Controller cannot construct its own, TargetTracker is owned/configured
    # alongside HudRenderer above.
    ctrl.set_target_tracker(target_tracker)
    # HLDD 005 fix (2026-09-21): same wiring, same reason, for the renderer —
    # lets the heatdive loop write to live_hud.png too, instead of leaving it
    # frozen for the whole dive (TrackingHudHandler.tick() only renders in
    # GAME_BATTLE/GAME_BATTLE_MANUAL; the dive runs in GAME_BATTLE_EJECT).
    if hud_renderer is not None:
        ctrl.set_hud_renderer(hud_renderer)
    # ADR 140: analyzer needs padlock_state() for the telemetry log line —
    # same late-bound wiring shape, reverse direction.
    analyzer.set_controller(ctrl)

    # Wire FSM entry-hook callbacks (ADR 025) via the analyzer event registry
    # (ADR 060 Phase 1). Every subscriber is named; a duplicate name raises at
    # wiring time rather than silently replacing an earlier subscriber.
    analyzer.subscribe(GameEvent.CANCEL_MISSION, ctrl.cancel_mission, name="controller")
    analyzer.subscribe(GameEvent.START_GAME_STARTING_LOOP,
                       ctrl.start_game_starting_loop, name="controller")
    def _on_lobby_play_click_cb(crop, frame):
        ctrl.click_crop(analyzer.crops[crop], block=False, count=1, region_name=crop)
        if live_capture is not None:
            # PLAY/READY detected while still in GAME_LOBBY: capture P2_070 at
            # this exact frame before the FSM transitions to GAME_WAITING.
            _now = time.time()
            live_capture.on_event("play_clicked", _now)
            live_capture.evaluate(frame, "GAME_LOBBY", _now)
            live_capture.evaluate(frame, "GAME_LOBBY", _now + 1e-6)
    analyzer.subscribe(GameEvent.LOBBY_PLAY_CLICK, _on_lobby_play_click_cb, name="controller")
    # SAF-001: hand the aircraft over the moment the FSM says the operator has it.
    analyzer.subscribe(GameEvent.MANUAL_TAKEOVER, ctrl.release_for_manual_takeover,
                       name="controller")
    # ADR 094: with an exit pending, no automatic path may start another round.
    # Without this the quick-scan clicks PLAY within a second or two of reaching
    # the lobby, so a press made IN the lobby lost the race and cost the
    # operator a further full round.
    analyzer.set_round_start_suppressor(ctrl.finish_round_requested)
    analyzer.set_lobby_manual(ctrl.lobby_manual_active)   # SAF-001.5

    if live_capture is not None:
        def _on_good_luck_frame(gl_frame):
            # Good Luck OCR succeeded: capture immediately with the detected frame
            # before the 13s countdown begins and the main loop moves to GAME_BATTLE.
            _now = time.time()
            live_capture.on_event("good_luck_detected", _now)
            live_capture.evaluate(gl_frame, "GAME_STARTING", _now)
            live_capture.evaluate(gl_frame, "GAME_STARTING", _now + 1e-6)
        ctrl.set_on_good_luck_frame(_on_good_luck_frame)

        def _on_respawn_detected_frame(rs_frame):
            # Respawn OCR succeeded in background thread: capture with the exact OCR
            # frame.  The main loop's `frame` variable is already a newer capture by
            # the time is_respawning=True surfaces from the cache — this is the only
            # reliable way to get the actual respawn-screen frame.
            _now = time.time()
            _state = analyzer.game_state.name
            live_capture.on_event("respawn_detected", _now)
            live_capture.evaluate(rs_frame, _state, _now)
            live_capture.evaluate(rs_frame, _state, _now + 1e-6)
        analyzer.subscribe(GameEvent.RESPAWN_DETECTED, _on_respawn_detected_frame,
                           name="live_capture")

        def _on_manual_takeover_frame(mt_frame):
            # Maneuver key pressed in GAME_BATTLE: frame captured just before the
            # FSM transition so it still shows the GAME_BATTLE HUD.  Evaluate with
            # "GAME_BATTLE" explicitly to match P2_020 expected_state.
            _now = time.time()
            live_capture.on_event("manual_takeover", _now)
            live_capture.evaluate(mt_frame, "GAME_BATTLE", _now)
            live_capture.evaluate(mt_frame, "GAME_BATTLE", _now + 1e-6)
        ctrl.set_on_manual_takeover_frame(_on_manual_takeover_frame)

    # Constructed ahead of _handle_lobby_popup: the handler reports dismissal
    # attempts to it, and the quick-scan thread now starts while still in
    # GAME_UNKNOWN, so the first popup event can arrive early.
    unknown_anomaly = UnknownAnomalyRecorder(cfg.get("unknown_anomaly", {}))
    # ADR 146: click a close button when GAME_UNKNOWN outlasts every known popup remedy.
    close_recovery = GenericCloseRecovery(cfg.get("game_unknown_close", {}))

    def _handle_lobby_popup(popup):
        current = analyzer.game_state
        if current not in POPUP_DISMISS_STATES:
            logger.debug("Lobby popup '%s' suppressed — state is %s", popup, current.name)
            return
        cooldown_s = _POPUP_COOLDOWN_S.get(popup)
        allowed = (ctrl.popup_click_allowed(popup) if cooldown_s is None
                   else ctrl.popup_click_allowed(popup, cooldown=cooldown_s))
        if not allowed:
            logger.debug("Lobby quick-scan: popup '%s' click suppressed by cooldown", popup)
            return
        logger.info("\033[93m📋 Lobby quick-scan: dismissing popup '%s' (state=%s)\033[0m",
                    popup, current.name)
        ctrl.record_popup_click(popup)
        if current == GameState.GAME_UNKNOWN:
            # ADR 074: tell the anomaly recorder handling is underway so it only
            # captures a screenshot if the stall SURVIVES the dismissal attempt.
            unknown_anomaly.note_dismiss_attempt(popup)
        if popup == "NEW_FLIGHT_PASS":
            # Flight-pass promo (ADR 074): no safe click target calibrated —
            # ESC dismisses it. Cooldown above still rate-limits the presses.
            ctrl.press_escape(hold_seconds=0.05, block=False)
            return
        if popup == "EVENT_COLLECT":
            # ADR 196 D9: the button moves with the day; click where it was drawn.
            button = analyzer.collect_crop()
            if button is None:
                logger.warning("EVENT_COLLECT: COLLECT read but its button not found "
                               "— leaving the window to the ESC ceiling")
                return
            ctrl.click_crop(button, block=False, count=1, region_name="EVENT_COLLECT")
            return
        click_target = _POPUP_CLICK_TARGETS.get(popup, popup)
        if popup == "INVITED":
            click_target = _invite_click_target(accept_invite, analyzer.crops)
            if click_target is None:
                logger.error(
                    "INVITED: no '%s' crop calibrated — invite left undismissed rather than "
                    "clicking the opposite button (run 'make calibrate-crop CROP=REJECT')",
                    "INVITED" if accept_invite else "REJECT")
                return
        ctrl.click_crop(analyzer.crops[click_target], block=False, count=1, region_name=click_target)
        if popup == "REVEAL_ALL":
            def _reveal_all_second_click():
                time.sleep(3.0)
                # ADR 196 D10: the first click was made in any popup-dismiss
                # state, so the second may be too. On 2026-11-20 03:20 a crate
                # opened at startup in GAME_UNKNOWN; the second click was
                # suppressed and its reward summary stranded the session.
                if analyzer.game_state not in POPUP_DISMISS_STATES:
                    logger.debug("REVEAL_ALL second click suppressed — state is %s", analyzer.game_state)
                    return
                # ADR 217 (CR-020-03): not on a lobby already up. There the spot is the
                # mode tile above PLAY, and a click opened SELECT GAME MODE (2026-12-04
                # 15:57). A frame or read that failed says nothing: the click goes out.
                lobby = _lobby_on_screen(cap, analyzer, logger)
                if lobby:
                    logger.info("REVEAL_ALL second click suppressed — the lobby is up (%s; "
                                "ADR 217)", "/".join(sorted(lobby)))
                    return
                logger.info("\033[93m📋 REVEAL_ALL second click after 3s delay\033[0m")
                ctrl.click_crop(analyzer.crops["REVEAL_ALL"], block=False, count=1, region_name="REVEAL_ALL")
            threading.Thread(target=_reveal_all_second_click, daemon=True).start()
        elif popup == "INVITED":
            if not accept_invite:
                # REJECT closes the dialog outright — there is no squad to ready up in.
                logger.info("\033[93m📋 INVITED declined — REJECT clicked\033[0m")
                return
            analyzer.note_invite_accepted()
            if replay_mode:
                logger.info("INVITED popup click-through skipped in replay mode")
                return
            def _click_ready_after_invite():
                time.sleep(1.5)
                new_frame = cap.grab_from_thread()
                if new_frame is None:
                    logger.warning("INVITED: frame capture returned None")
                    return
                if _invite_still_up(analyzer.invite_dialog_shown(new_frame), logger):
                    return
                _save_invite_screenshot(new_frame, logger)
                ready = analyzer.scan_region_for_play_button(new_frame)
                if ready and ctrl.finish_round_requested():
                    logger.info("🏁 FINISH ROUND: INVITED accepted but exit is "
                                "pending — not clicking %s", ready)
                elif ready == "PLAY":
                    # The frame still shows the solo lobby (2026-11-19 18:33:41,
                    # 1.5 s after ACCEPT); PLAY there could queue alone. The
                    # quick-scan clicks READY once the squad lobby is drawn.
                    logger.info("📋 INVITED accepted — PLAY still on screen, leaving "
                                "READY to the lobby scan")
                elif ready and not analyzer.claim_lobby_click():
                    # A second click would toggle the first one off.
                    logger.info("📋 INVITED accepted — %s already clicked by the lobby "
                                "scan in the last 10 s, not clicking it again", ready)
                elif ready:
                    logger.info("\033[92m📋 INVITED accepted — clicking %s\033[0m", ready)
                    ctrl.click_crop(analyzer.crops[ready], block=False, count=1, region_name=ready)
            threading.Thread(target=_click_ready_after_invite, daemon=True).start()

    analyzer.subscribe(GameEvent.LOBBY_POPUP_CLICK, _handle_lobby_popup, name="controller")
    analyzer.subscribe(GameEvent.LOBBY_POPUP_ABSENT, unknown_anomaly.note_popup_absent,
                       name="unknown_anomaly")

    stall_cfg = cfg.get("stall_recovery", {}) or {}
    stall_play_delay_s = float(stall_cfg.get("play_click_delay_s", 2.0))
    stall_leave_delay_s = float(stall_cfg.get("leave_click_delay_s", 1.0))
    stall_cooldown_s = float(stall_cfg.get("cooldown_s", 20.0))
    update_required = threading.Event()   # ADR 093 rev 2026-12-01
    update_reload = threading.Event()     # ADR 093 rev 2026-12-04

    def _handle_stall_recovery(crop):
        """ADR 084: act on a screen that has stranded the FSM.

        The analyzer only emits this once its stall gate is open, so no state
        check is repeated here — but the cooldown is, because a screen that does
        not clear would otherwise be re-actioned every scan interval.
        """
        current = analyzer.game_state
        if crop == "STALL_UPDATE_REQUIRED":
            # ADR 093 rev 2026-12-01: only a game update clears this dialog, and
            # updating is the operator's. No click (DOWNLOAD starts the update);
            # the main loop ends the session and closes the game, and does not
            # exit 75, so make r does not relaunch into the same dialog.
            if not update_required.is_set():
                logger.warning(
                    "\033[93m⬇️ UPDATE REQUIRED: MetalStorm wants a game update "
                    "(state=%s) — ending the session\033[0m", current.name)
            update_required.set()
            return
        if crop == "STALL_UPDATE_RELOAD":
            # ADR 093 rev 2026-12-04: "NEW UPDATES AVAILABLE! ... RELOAD NOW" over
            # the lobby. No click (RELOAD NOW applies the update); the main loop
            # closes the game, and make r's relaunch loads the new version.
            if not update_reload.is_set():
                logger.warning(
                    "\033[93m⬇️ UPDATE RELOAD: MetalStorm wants to reload for an update "
                    "(state=%s) — ending the session\033[0m", current.name)
            update_reload.set()
            return
        if not ctrl.popup_click_allowed(crop, cooldown=stall_cooldown_s):
            logger.debug("Stall recovery: '%s' action suppressed by cooldown", crop)
            return
        ctrl.record_popup_click(crop)
        # Recorded as a dismissal attempt so an ADR 074 capture can say whether
        # recovery was tried and failed, rather than blaming an untried screen.
        if current == GameState.GAME_UNKNOWN:
            unknown_anomaly.note_dismiss_attempt(crop)

        if crop == "STALL_EXIT_TO_DESKTOP":
            # ADR 087 supersedes ADR 084's "escape, never a click" for THIS
            # crop. That rule assumed ESC could dismiss the modal; it cannot.
            # On 2026-08-21 the dialog was detected continuously across ESC
            # presses from all three lobby sources for 25 minutes and never
            # cleared — ESC only ever opens it. Clicking Cancel is the only
            # exit, and the crop is calibrated to the Cancel button itself:
            # its centre sits ~130px clear of the Exit button beside it.
            logger.warning("\033[93m🔧 Stall recovery: '%s' — clicking CANCEL (state=%s)\033[0m",
                           crop, current.name)
            ctrl.click_crop(analyzer.crops["STALL_EXIT_TO_DESKTOP"], block=False,
                            count=1, region_name="STALL_EXIT_TO_DESKTOP")
            return

        if crop == "STALL_PROFILE":
            # ADR 093. Detection is the overlay's title; the click target is its
            # close control in the opposite corner, so this is a detect-one /
            # click-another pair like event_refresh and event_refresh_dismiss.
            # Clicking the title itself does nothing — it is a label, not a
            # button — which is why PROFILE_DISMISS exists as its own crop.
            logger.warning(
                "\033[93m🔧 Stall recovery: '%s' — closing the profile overlay "
                "(state=%s)\033[0m", crop, current.name)
            if "STALL_PROFILE_DISMISS" in analyzer.crops:
                ctrl.click_crop(analyzer.crops["STALL_PROFILE_DISMISS"], block=False,
                                count=1, region_name="STALL_PROFILE_DISMISS")
            else:
                # Calibration missing rather than absent by design: ESC is the
                # honest fallback and still beats sitting inert.
                logger.warning("Stall recovery: STALL_PROFILE_DISMISS not calibrated "
                               "— pressing ESC instead")
                ctrl.press_escape(hold_seconds=0.05, block=False)
            return

        if crop == "STALL_PARTS_CRATE":
            # Anomaly 005. Same detect-one/click-another shape as
            # STALL_PROFILE: the '+100 UNIVERSAL PARTS' banner is a label,
            # not a button; the crate's '?' mark elsewhere on screen is what
            # actually opens it. Strictly de-escalating (collects a reward
            # already owned, commits nothing — unlike STALL_PARTS_CONFIRM,
            # deliberately not auto-clicked, see analyzer.py).
            logger.warning(
                "\033[93m🔧 Stall recovery: '%s' — opening the reward crate "
                "(state=%s)\033[0m", crop, current.name)
            if "STALL_PARTS_CRATE_DISMISS" in analyzer.crops:
                ctrl.click_crop(analyzer.crops["STALL_PARTS_CRATE_DISMISS"], block=False,
                                count=1, region_name="STALL_PARTS_CRATE_DISMISS")
            else:
                logger.warning("Stall recovery: STALL_PARTS_CRATE_DISMISS not "
                               "calibrated — pressing ESC instead")
                ctrl.press_escape(hold_seconds=0.05, block=False)
            return

        if crop == "STALL_CHOOSE_REWARDS":
            # Anomaly 006. Not a dismiss: this commits a reward, on the
            # operator's rule of 2026-10-02 (the middle one, then accept).
            logger.warning(
                "\033[93m🔧 Stall recovery: '%s' — choosing the middle reward, "
                "then SELECT ONE (state=%s)\033[0m", crop, current.name)
            _choose_middle_reward(ctrl, analyzer, logger)
            return

        if crop == "STALL_PARTS_SELECT":
            # Anomaly 004. Not a dismiss: this assigns the parts, on the
            # operator's rule of 2026-11-10 (the second jet, then CONFIRM).
            # Only reached once the liveness guard reports a stall.
            logger.warning(
                "\033[93m🔧 Stall recovery: '%s' — giving the parts to the second "
                "jet, then CONFIRM (state=%s)\033[0m", crop, current.name)
            _give_parts_to_second_jet(ctrl, analyzer, logger)
            return

        if crop == "STALL_AIRCRAFT":
            # Unchanged (ADR 084): no adjacent destructive button, ESC works.
            logger.warning("\033[93m🔧 Stall recovery: '%s' — pressing ESC (state=%s)\033[0m",
                           crop, current.name)
            ctrl.press_escape(hold_seconds=0.05, block=False)
            return

        if crop == "STALL_INVITE_PLAYERS":
            # Every button on this screen sends or cancels an invite, so the
            # way out is ESC: it is what closed the screen each time the
            # ADR 093 ceiling fired on it.
            logger.warning("\033[93m🔧 Stall recovery: '%s' — pressing ESC (state=%s)\033[0m",
                           crop, current.name)
            ctrl.press_escape(hold_seconds=0.05, block=False)
            return

        if crop == "STALL_SELECT_GAME_MODE":
            # Its only button, SELECT COMPETITIVE, changes the queued mode;
            # ESC is the screen's own BACK to the lobby (2026-12-04 15:57).
            logger.warning("\033[93m🔧 Stall recovery: '%s' — pressing ESC (state=%s)\033[0m",
                           crop, current.name)
            ctrl.press_escape(hold_seconds=0.05, block=False)
            return

        if crop == "STALL_RETRY":
            logger.warning("\033[93m🔧 Stall recovery: '%s' — clicking RETRY (state=%s)\033[0m",
                           crop, current.name)
            ctrl.click_crop(analyzer.crops["STALL_RETRY"], block=False, count=1,
                            region_name="STALL_RETRY")
            return

        if crop == "STALL_MULTI_PLAYER":
            logger.warning(
                "\033[93m🔧 Stall recovery: '%s' — leaving squad via red X (state=%s)\033[0m",
                crop, current.name)
            ctrl.click_crop(analyzer.red_x_crop(), block=False, count=1,
                            region_name="STALL_MULTI_PLAYER")
            if replay_mode:
                logger.info("STALL_MULTI_PLAYER PLAY click-through skipped in replay mode")
                return

            def _click_play_after_leaving_squad():
                time.sleep(stall_play_delay_s)
                new_frame = cap.grab_from_thread()
                if new_frame is None:
                    logger.warning("STALL_MULTI_PLAYER: frame capture returned None")
                    return
                # LEAVE only ever gets scanned here, after the red X — some
                # squads apparently confirm with a second dialog before the
                # game actually drops you, and clicking only the red X left
                # PLAY/READY never appearing (observed 2026-09-10, fell
                # through to the slower QUEUE_FALLBACK path instead).
                if analyzer.scan_region_for_leave(new_frame):
                    logger.info("\033[92m🔧 Stall recovery: clicking LEAVE "
                                "(squad-leave confirmation)\033[0m")
                    ctrl.click_crop(analyzer.crops["LEAVE"], block=False, count=1,
                                    region_name="LEAVE")
                    time.sleep(stall_leave_delay_s)
                    new_frame = cap.grab_from_thread()
                    if new_frame is None:
                        logger.warning("STALL_MULTI_PLAYER: frame capture "
                                       "returned None after clicking LEAVE")
                        return
                # Re-scans UNREADY too, so a squad we failed to leave suppresses
                # the click instead of firing PLAY into a still-blocked lobby.
                ready = analyzer.scan_region_for_play_button(new_frame)
                if ready is None:
                    logger.warning("STALL_MULTI_PLAYER: no PLAY/READY after leaving squad")
                    return
                if ctrl.finish_round_requested():
                    logger.info("🏁 FINISH ROUND: squad exited but exit is pending "
                                "— not clicking '%s'", ready)
                    return
                if ready == "READY" and analyzer.squad_leave_pending():
                    # A PLAY read would have cleared the pending leave, so
                    # READY here means the red X did not take us out.
                    logger.warning("STALL_MULTI_PLAYER: still in the squad after the "
                                   "red X — not clicking READY")
                    return
                logger.info("\033[92m🔧 Stall recovery: clicking '%s' after squad exit\033[0m", ready)
                ctrl.click_crop(analyzer.crops[ready], block=False, count=1, region_name=ready)
            threading.Thread(target=_click_play_after_leaving_squad, daemon=True).start()

    analyzer.subscribe(GameEvent.STALL_RECOVERY_ACTION, _handle_stall_recovery,
                       name="controller")
    # ADR 087 addendum 3: this beat NO LONGER presses ESC. In the lobby ESC
    # opens the Exit-to-Desktop modal, so the "recovery" was manufacturing the
    # blackout it was responding to — a 23s cycle of cancel-then-reopen
    # (2026-08-21). Recovery for a lobby blackout is the stall-crop scan,
    # which cancels that dialog; the beat's remaining job is to arm the ADR 087
    # capture and the blackout clock.
    # ADR 087: the same beat arms the anomaly capture, so a lobby blackout
    # leaves evidence instead of only ESC presses in the log.
    analyzer.subscribe(GameEvent.LOBBY_STALL, unknown_anomaly.note_lobby_stall,
                       name="unknown_anomaly")

    def _emit_capture_event(event_name: str) -> None:
        if replay_assertions is not None and replay_capture is not None:
            replay_assertions.on_event(event_name, replay_capture.elapsed_s())
        if live_capture is not None:
            live_capture.on_event(event_name, time.time())
        stats_tracker.on_event(event_name, time.time())
        # Code Review 019 (CR-019-09): every death leaves the HUD's last seconds.
        if event_name == "respawn_detected" and hud_renderer is not None:
            try:
                hud_renderer.dump_black_box("death")
            except Exception as exc:
                log_suppressed(logger, "hud_black_box", exc)

    # FSM_TRANSITION subscribers are independent (ADR 060 Phase 1). These were
    # mutually exclusive if/elif/else branches only because the old single-slot
    # setter could hold one callback — so mission stats were silently not
    # recorded during replay and capture runs.
    if replay_assertions is not None:
        def _on_fsm_transition(trigger_name, _prev_state_name, next_state_name, _timestamp_s):
            if replay_capture is None:
                return
            now_s = replay_capture.elapsed_s()
            replay_assertions.on_event(trigger_name, now_s)
            replay_assertions.on_event(f"state_enter:{next_state_name}", now_s)

        analyzer.subscribe(GameEvent.FSM_TRANSITION, _on_fsm_transition, name="replay_assertions")

    if live_capture is not None:
        def _on_capture_fsm_transition(trigger_name, _prev_state_name, next_state_name, _timestamp_s):
            now_s = time.time()
            live_capture.on_event(trigger_name, now_s)
            live_capture.on_event(f"state_enter:{next_state_name}", now_s)

        analyzer.subscribe(GameEvent.FSM_TRANSITION, _on_capture_fsm_transition, name="live_capture")

    # Stats run in every lane now. Replay/capture runs write their JSON to
    # tests/test-output instead of docs/performance: those directories feed the
    # performance-trend and ADR 064 shadow ledgers, which must contain live
    # sessions only.
    _stats_live_lane = replay_assertions is None and live_capture is None
    stats_tracker = MissionStatsTracker(
        version=WINGMAN_VERSION,
        output_dir="docs/performance" if _stats_live_lane else "tests/test-output",
    )

    def _stats_fsm_cb(trigger_name, prev_state_name, next_state_name, timestamp_s):
        stats_tracker.on_fsm_transition(trigger_name, prev_state_name, next_state_name, timestamp_s)

    analyzer.subscribe(GameEvent.FSM_TRANSITION, _stats_fsm_cb, name="mission_stats")

    # ADR 167: each round's jet, off the frame PLAY or READY was clicked on. Live
    # only, as the round's score. The read leaves the quick-scan's thread at once,
    # so the click does not wait for it.
    jet_recheck = None
    if not replay_mode and not capture_mode and jet_name.CROP in analyzer.crops:
        jet_cfg = cfg.get("jet_name") or {}
        jet_capture = bool(jet_cfg.get("capture", schema_default("jet_name.capture")))

        def _ocr_jet(frame):
            return analyzer.run_ocr(read_jet, frame, analyzer.crops[jet_name.CROP])

        def _book_jet(read, frame):
            _note_jet(read, frame, logger, stats_tracker.record_jet,
                      jet_capture and _save_jet_frame)

        def _read_jet(frame):
            _book_jet(_ocr_jet(frame), frame)

        def _on_play_click_read_jet(_crop, frame):
            stats_tracker.record_jet(None)
            threading.Thread(target=_read_jet, args=(frame,), daemon=True,
                             name="jet-name").start()
        analyzer.subscribe(GameEvent.LOBBY_PLAY_CLICK, _on_play_click_read_jet, name="jet_name")

        # ADR 168: the label again through the wait for a match. The ingest takes
        # any line with `JET NAME: ` in it for a reading, so this one must not.
        def _on_jet_changed(read, frame):
            logger.info("Jet recheck: the wait's label changed, was %s", stats_tracker.jet)
            _book_jet(read, frame)

        jet_recheck = JetRecheck(_ocr_jet, lambda: stats_tracker.jet, _on_jet_changed,
                                 float(jet_cfg.get("recheck_s",
                                                   schema_default("jet_name.recheck_s"))))
        # ADR 171: the same record picks the mission at battle entry. Live only, as
        # the read: a replay lane has no jet and flies its configured mission.
        ctrl.set_jet_source(lambda: stats_tracker.jet)
        ctrl.set_round_note(stats_tracker.on_event)   # ADR 171 mission trial

    # Operator, 2026-10-26: each round's score and K/D/A, read off the
    # PERFORMANCE panel during the end-of-round click-through and totalled in
    # the session summary. Live only, as the kill card: a replay's end screens
    # are archived screenshots, and the reads would hold up the gate's clicks.
    read_round_performance = None
    if (not replay_mode and not capture_mode
            and SCORE_CROP in analyzer.crops and KDA_CROP in analyzer.crops):
        def read_round_performance(frame):
            return analyzer.run_ocr(read_panel, frame, analyzer.crops[SCORE_CROP],
                                    analyzer.crops[KDA_CROP])
    # AI-005-1: keep the frames the reader looked at, as a corpus to measure it.
    save_performance_frame = None
    if read_round_performance is not None and bool((cfg.get("round_performance") or {}).get(
            "capture", schema_default("round_performance.capture"))):
        def save_performance_frame(frame, name):
            return save_round_frame(ROUND_PERFORMANCE_DIR, frame, name)

    # ADR 208/209: a CONTINUE still showing when it is clicked again, kept as a
    # check on the 3 s re-click. Live only, as the reads.
    save_end_screen = None
    if not replay_mode and not capture_mode:
        def save_end_screen(frame, name):
            return save_round_frame(END_SCREEN_DIR, frame, name)

    # Design 018 Phase 3, ADR 166: the squadron's rank and trophies, read off the
    # game's squadron leaderboard in the lobby between rounds. Live only: a
    # replay's lobby is archived screenshots with no menu behind them.
    squadron = _squadron_ranking(cfg, analyzer, not replay_mode and not capture_mode, logger)
    analyzer.set_lobby_errand(
        active=squadron.active,
        pending=lambda: (squadron.holds_play() and not ctrl.finish_round_requested()
                         and not ctrl.operator_stop_requested()))
    squadron_capture = bool((cfg.get("squadron_ranking") or {}).get(
        "capture", schema_default("squadron_ranking.capture")))

    def _squadron_navigation():
        return SquadronNavigation(
            analyzer.crops, cap.grab_from_thread,
            lambda fn, *a: analyzer.run_ocr(fn, *a),
            lambda name, coords=None: ctrl.click_crop(
                coords or analyzer.crops[name], block=True, count=1, region_name=name),
            lambda: (exit_requested.is_set() or ctrl.operator_stop_requested()
                     or ctrl.finish_round_requested()),
            str((cfg.get("squadron_ranking") or {}).get(
                "squadron", schema_default("squadron_ranking.squadron"))),
            step_timeout_s=float((cfg.get("squadron_ranking") or {}).get(
                "step_timeout_s", schema_default("squadron_ranking.step_timeout_s"))))

    def _on_squadron_done(reading, why, navigation):
        _note_squadron_ranking(reading, why, navigation, logger,
                               stats_tracker.record_squadron_ranking,
                               squadron_capture and _save_squadron_frame)

    # Load loop interval from config
    loop_interval_sec = cfg.get("loop_interval_sec", 0.5)
    # Code Review 019 cycle 38: live runs only, so replay and capture keep their
    # timing.
    telemetry_bt_wait_s = float((cfg.get("telemetry") or {}).get(
        "bt_wait_s", schema_default("telemetry.bt_wait_s")))
    if replay_mode or live_capture is not None:
        telemetry_bt_wait_s = 0.0

    # Mission restart state machine
    last_click_to_alert_ts = 0.0
    click_through = _OneAtATime("click-through")   # ADR 209
    game_end_b_since = 0.0    # timestamp of GAME_END_B entry; used by stall timeout guard
    game_end_b_wait_noted = False   # the guard logged waiting for the click-through (ADR 217)
    # ADR 094: when the final continue click landed. Written by the click-through
    # daemon thread, read by the deferred-exit check. A one-element list because
    # the writer is a thread and a bare rebind would not be visible here.
    final_continue_ts = [0.0]

    def _note_final_continue():
        final_continue_ts[0] = time.time()
    game_starting_stalled_since = 0.0  # timestamp of GAME_STARTING_STALLED entry; used by reclassify watchdog
    lobby_escape_stop: "threading.Event | None" = None
    lobby_escape_thread: "threading.Thread | None" = None
    bt_active = str(cfg.get("behavior_tree", {}).get("mode", "off")).lower() == "active"
    ammo_events = AmmoEventsHandler(
        analyzer, ctrl, mission_cfg,
        perf_tracker=tracker, stats_tracker=stats_tracker,
        emit_capture_event=_emit_capture_event,
        # ADR 024 3.1b: in active mode the Eject leaf actuates; this handler
        # keeps the debounce and every suppression gate and hands over only
        # the confirmed verdict.
        bt_owns_eject=bt_active,
        special_weapon_cfg=cfg.get("special_weapon", {}),
    )
    enemy_presence = EnemyPresenceHandler(analyzer, ctrl)
    behavior_tree = BehaviorTreeHandler(
        analyzer, ctrl, cfg.get("behavior_tree", {}), j20_cfg, cfg.get("minimap", {}),
        ammo_events=ammo_events, stats_tracker=stats_tracker,
        jet_profile_cfg=cfg.get("jet_profile", {}),
        trace_writer=bt_trace_writer,
    )
    # HLDD 001 Phase 1 overlay: the terrain reading on live_hud.png.
    if hud_renderer is not None:
        behavior_tree.set_hud_renderer(hud_renderer)
    flight_state = None     # ADR 240: live only, started beside the terrain service
    # HLDD 001 Phase 2 (shadow): looming needs a second frame a moment after
    # the first. Live only: a replay capture would hand out its next scripted
    # screenshot, and the capture lane's frames are timed by its presenter.
    if not replay_mode and not capture_mode:
        behavior_tree.set_terrain_loom(
            TerrainLoom((cfg.get("terrain_avoidance") or {}).get("loom")),
            cap.grab_from_thread)
        # Design 020 Phase 4 (shadow): the fix on the map and time to impact,
        # logged as TERRAIN: on battle ticks of a map with data. Live only, like
        # the looming: replay frames carry no map read at matchmaking.
        terrain_hostname = socket.gethostname()
        terrain_cfg = _terrain_service_config(cfg.get("terrain_service"), terrain_hostname)
        if terrain_hostname != "veda":
            logger.info("Terrain mapping disabled on %s; map data is VEDA-only",
                        terrain_hostname)
        terrain = TerrainService(terrain_cfg)
        # ADR 223: ADR 174's map warning draws at its learned share (_learned_share).
        if terrain.enabled:
            terrain.trial_share = _learned_share(terrain_cfg, "map_warning", terrain.trial_share)
        terrain.start_preload()     # ADR 219: identify's maps load off the main loop
        behavior_tree.set_terrain_service(terrain, stats_tracker.on_event, OverhangWayOut.from_cfg(terrain_cfg))  # ADR 174, 232
        # ADR 240 (shadow): the state on every picture, anchored by the terrain service's fixes.
        if terrain.enabled:
            flight_state = start_flight_state(cfg, cap, analyzer, padlock_fn=ctrl.padlock_state,
                                              keys_fn=flight_keys_held)
            relay_fixes(terrain, flight_state)
        # Code Review 019 step 3a: the same measurement on the pursuit's own
        # frames, with its own detector instances. Live only, for the reason
        # above: the pursuit's grabs are scripted screenshots in those lanes.
        path_perception = PathPerception(
            (cfg.get("terrain_avoidance") or {}).get("loom"), cfg.get("clear_path"))
        ctrl.set_path_perception(path_perception)
        # Code Review 019 cycle 25: the planner's ESCAPE and the tick's LOOM and
        # SHAPE noted in one tracker; two agreeing start the emergency climb.
        _agree_cfg = (((cfg.get("behavior_tree") or {}).get("climb") or {})
                      .get("warning_agreement") or {})
        if _agree_cfg.get("enabled", schema_default(
                "behavior_tree.climb.warning_agreement.enabled")):
            warning_agreement = WarningAgreement(
                window_s=_agree_cfg.get("window_s", schema_default(
                    "behavior_tree.climb.warning_agreement.window_s")),
                hold_s=_agree_cfg.get("hold_s", schema_default(
                    "behavior_tree.climb.warning_agreement.hold_s")),
                shadow=_agree_cfg.get("shadow", schema_default(
                    "behavior_tree.climb.warning_agreement.shadow")))
            path_perception.agreement = warning_agreement
            behavior_tree.set_warning_agreement(warning_agreement)
            ctrl.set_warning_agreement(warning_agreement)
            # ADR 172: in a share of rounds the agreement leaves the resupply alone,
            # at its learned share (ADR 221, _learned_share).
            _holdoff_share = float(_agree_cfg.get(
                "resupply_holdoff_share", schema_default(
                    "behavior_tree.climb.warning_agreement.resupply_holdoff_share")))
            ctrl.set_agreement_trial(AgreementTrial(
                _learned_share(_agree_cfg, "agree_resupply", _holdoff_share)))
        # ADR 174 revision 2: the map's climb is not refused on a climbing path.
        ctrl.set_terrain_service(terrain)
        # Cycle 11: relative depth from a monocular model, in a worker process
        # that loads it in the background (shadow; stopped by ctrl.cleanup()).
        depth_view = DepthPerception(cfg.get("depth_view"))
        if depth_view.enabled:
            depth_view.start()
            ctrl.set_depth_perception(depth_view)
        # Design 017 phase 5b (shadow): the ring a resupply run heads for and the best golden
        # path into it, logged as GOLDENPATH: on the run's terrain ticks. Steers nothing.
        _ts_cfg = cfg.get("terrain_service") or {}
        behavior_tree.set_golden_paths(GoldenPaths(
            _ts_cfg.get("maps"),
            enabled=(_ts_cfg.get("golden_paths") or {}).get(
                "enabled", schema_default("terrain_service.golden_paths.enabled"))))
        # ADR 205: the follower flies a run onto that path in the rounds its trial draws.
        _follow_cfg = (_ts_cfg.get("golden_paths") or {}).get("follow") or {}
        ctrl.configure_golden_follow(_follow_cfg)
        behavior_tree.set_golden_follower(GoldenFollower(_follow_cfg))
        # ADR 214: in the rounds its trial draws, a terrain warning flies the way out that stays
        # in known-good air (the free-airspace record and the golden paths). share 0 is off.
        behavior_tree.set_terrain_escape(TerrainEscape(_ts_cfg.get("known_air"), _ts_cfg.get("maps")))
        # ADR 211: the start-climb trial draws at its learned share (_learned_share);
        # the controller built it at start_skip_share.
        _acs_cfg = cfg.get("acs_mission") or {}
        _skip_share = float(_acs_cfg.get(
            "start_skip_share", schema_default("acs_mission.start_skip_share")))
        _share = _learned_share(_acs_cfg, "start_climb", _skip_share)
        if _share != _skip_share:
            ctrl.set_start_climb_share(_share)
        # ADR 231: ADR 222's rock floor draws at its learned share, likewise.
        _rock = ctrl.pullout_rock_trial
        _rock.share = _learned_share(
            ((cfg.get("behavior_tree") or {}).get("climb") or {}).get("pullout"), "pullout_floor",
            _rock.share)
        # ADR 236: the turn brake draws at its learned share, likewise; off stays off.
        _tb_cfg = (cfg.get("pursuit_mode") or {}).get("turn_brake") or {}
        _tb_share = float(_tb_cfg.get("share", schema_default("pursuit_mode.turn_brake.share")))
        _tb_learned = _learned_share(_tb_cfg, "turn_brake", _tb_share)
        if _tb_learned != _tb_share:
            ctrl.set_turn_brake_share(_tb_learned)
    tracking_hud = TrackingHudHandler(
        target_tracker, hud_renderer, analyzer, ctrl, cfg.get("tracking", {}),
        nav_source=behavior_tree,
        icon_cfg=IconSteeringConfig.from_dict(
            (cfg.get("pursuit_mode") or {}).get("icon_steering")),
    )
    # Code Review 019 cycle 19 and ADR 230: the shadow readers on their own threads.
    kill_card, fast_pullout, score_popup = _start_shadow_readers(
        cfg, cap, analyzer, stats_tracker, live=not replay_mode and not capture_mode)
    respawn = RespawnHandler(
        analyzer, ctrl, mission_cfg,
        enemy_presence=enemy_presence, ammo_events=ammo_events,
        behavior_tree=behavior_tree,
        live_capture=live_capture, emit_capture_event=_emit_capture_event,
        disposition_fn=_alive_transition_disposition,
        respawn_state_enum=RespawnState,
        # ADR 137 D5, code-review finding 2026-09-11: rr-path1-gate and the
        # OCR replay integration tests run this real main() against the real
        # config.yaml (crash_capture enabled) — replay is not a live crash,
        # so it must not write real PNGs to disk as a release-gate side effect.
        replay_mode=replay_mode,
        kill_card=kill_card if kill_card.enabled else None,
    )
    waiting_fallback = WaitingFallbackHandler(
        analyzer, ctrl, mission_cfg, live_capture=live_capture,
        lobby_manual=ctrl.lobby_manual_active,
    )
    health_dropout = HealthDropoutRecorder(
        (cfg.get("health", {}) or {}).get("dropout_capture", {}), analyzer)
    respawn_health_stall = RespawnHealthStallRecorder(
        (cfg.get("health", {}) or {}).get("respawn_stall_capture", {}), analyzer, ctrl)
    # Performance 008: periodic RESOURCE line for long-session leak diagnosis.
    resource_sampler = ResourceSampler(
        cfg.get("resource_monitor", {}), perf_tracker=tracker)
    resource_sampler.set_pool_depth_source(analyzer.ocr_queue_depth)
    # Research 017: the game's own frame rate for each match, from its prefix.
    game_stats = GameStatsWatcher.from_env()
    # ADR 095: record the conditions this session ran under, so it can be
    # compared against the archive rather than assumed equivalent to it.
    try:
        _la = read_loadavg()
        tracker.set_host_context(
            hostname=socket.gethostname(),
            cpu_count=os.cpu_count(),
            rd_mode=host_mode,                    # rd | trial | mixed | none | unknown
            load_start=list(_la) if _la else None,
        )
    except Exception as e:
        logger.debug("ADR095: host context unavailable at start: %s", e)
    # Performance 008: off unless explicitly enabled — it walks the whole heap.
    # ADR 093: bound a session that has stopped making progress. The 2026-08-24
    # livelock ran 110 minutes inert because nothing was watching for absence of
    # work — this is the generic backstop, in the shape of ADR 090's guard.
    liveness = LivenessGuard(cfg.get("liveness_guard", {}))
    _liveness_ocr_offsets = None
    # Anomaly 003: diagnostic-only, checked below only when --record-session
    # is active. See docs/anomaly/003-eject-no-telemetry-false-death-leaves-
    # aircraft-unflown.md.
    eject_stuck = EjectStuckDetector(cfg.get("eject_stuck_detector", {}))
    heap_census = HeapCensus(cfg.get("heap_census", {}))
    if heap_census.enabled:
        logger.info(
            "HeapCensus enabled (Performance 008 attribution run). tracemalloc "
            "adds per-allocation overhead, so this session's run_*.json reads "
            "slow — keep it out of the release baseline. If heap_census."
            "gc_census is also on, expect a multi-second tick stall per census."
        )
    startup_time = time.time()
    battle_ever_reached = False
    cycle_restart = False            # ADR 202: exit with session_cycle.EXIT_CODE
    finish_round_exit = False        # ADR 094: set when the operator's deferred stop fires
    # ADR 202: the game's memory grows as long as it runs, so a live session
    # ends after a few rounds and make r relaunches the game and wingman.
    cycle = session_cycle.SessionCycle.from_config(
        cfg.get("session_cycle"), live=not replay_mode and not capture_mode)
    if cycle.enabled:
        logger.info("SESSION CYCLE: stopping after %d rounds, then relaunching in "
                    "%.0f s (ADR 202)", cycle.rounds, cycle.wait_s)
    game_gone_exit = False           # ADR 105: the game exited on its own
    update_required_exit = False     # ADR 093 rev 2026-12-01: the game needs an update
    update_reload_exit = False       # ADR 093 rev 2026-12-04: a relaunch loads the update
    game_watch = GamePresenceWatch(
        process_name=(cfg.get("resource_monitor", {}) or {}).get(
            "game_process_name", "Metalstorm.exe"))

    # CR-018-14: every FSM transition from here on, for the state-change pass in
    # the loop. Created last before the loop, as the first comparison used to run
    # on the first tick; the state at this moment arrives as (None, state).
    state_changes = TransitionQueue(analyzer)
    starting_backstop = StartingBackstop.from_config(analyzer, cfg)   # CR-006 DESIGN-3

    def _stop_lobby_escape_loop():
        nonlocal lobby_escape_stop, lobby_escape_thread
        if lobby_escape_stop is not None:
            lobby_escape_stop.set()
            lobby_escape_stop = None
        lobby_escape_thread = None

    try:
        while True:
            loop_start = time.time()
            if exit_requested.is_set():
                logger.info("Exit requested, shutting down")
                break
            # Self-throttled; a no-op float comparison on ticks that aren't due.
            # Placed before the capture so a stalled capture path still leaves a
            # resource trail — capture stalls are a symptom of the very
            # starvation this samples (Performance 008).
            resource_sampler.maybe_sample()
            game_stats.maybe_poll()
            heap_census.maybe_census(mi_use_mb=resource_sampler.last_mi_use_mb)
            # ADR 093 liveness: OCR happening at all is progress. Own offsets —
            # snapshot_since does not drain, so this cannot starve the sampler.
            if liveness.enabled:
                try:
                    _lv_stats, _liveness_ocr_offsets = tracker.snapshot_since(
                        _liveness_ocr_offsets)
                    if any(_lv_stats.values()) if _lv_stats else False:
                        liveness.note_progress("OCR")
                except Exception:
                    pass
                # Anomaly 004: the parts dialog waits for this stall.
                analyzer.note_liveness_stall(liveness.check())
            # ADR 090: the Performance 008 leak is unfixed and degrades
            # perception continuously — OCR p95 crosses the tick budget at
            # ~hour 3, the median at ~hour 6. A SAFE POINT is the lobby with no
            # mission running: stopping there costs nothing, while stopping
            # mid-mission abandons an aircraft in flight.
            # SAF-001.5: nor while the operator holds the lobby — a guard's exit
            # would end the session under their hands.
            _safe = (analyzer.game_state == GameState.GAME_LOBBY
                     and not ctrl.is_mission_running()
                     and not squadron.active()
                     and not ctrl.lobby_manual_active())
            # ADR 094: the operator's deferred stop. Deliberately BROADER than
            # the guards' safe point above. The guards mean "restart wingman at
            # a clean moment" and should wait for a real lobby; 'z' means "stop
            # unless that would abandon an aircraft in flight".
            #
            # Requiring GAME_LOBBY made the hotkey dead at startup, which is
            # when it is most likely to be pressed: the FSM begins in
            # GAME_UNKNOWN and stays there until the first classification, so
            # the safe point was never true and the press did nothing visible.
            # It was also dead in GAME_WAITING, GAME_STARTING and GAME_END_B —
            # none of which have a round in progress to protect.
            _in_round = analyzer.game_state in BATTLE_STATES
            # GAME_END_B is not a round to protect, but it is not a clean stop
            # either: leaving from the end-of-round screen strands MetalStorm
            # there, and the next session opens outside the lobby and has to
            # recover before it can play. So stay in the loop while the normal
            # click-through runs, then hold FINISH_ROUND_SETTLE_S after the
            # final click so the lobby is actually up before the process goes.
            #
            # Neither wait is unbounded: the GAME_END_B stall guard below forces
            # GAME_LOBBY after 30s if the click-to OCR is stuck, and the settle
            # is a fixed window measured from a click that demonstrably landed.
            _ending_round = analyzer.game_state == GameState.GAME_END_B
            _settling = (final_continue_ts[0] > 0.0
                         and time.time() - final_continue_ts[0] < FINISH_ROUND_SETTLE_S)
            # ADR 202: a 'z' that cancelled the cycle's stop is the operator's
            # decision for the rest of the session.
            if cycle.note_stop_flag(ctrl.finish_round_requested()):
                logger.info("\033[93m🔁 SESSION CYCLE: the operator cancelled the "
                            "restart — no further cycle stop this session\033[0m")
            # ADR 166: nor while the squadron leaderboard is up; the navigation
            # sees the pending stop and comes straight back.
            if ctrl.finish_round_requested() and not (_in_round or _ending_round
                                                      or _settling or squadron.active()):
                logger.warning(
                    "\033[93m🏁 FINISH ROUND: stopping in %s — no round in progress "
                    "(ADR 094)\033[0m", analyzer.game_state.name)
                finish_round_exit = True
                break
            # ADR 105: the game left without us. Everything downstream — OCR,
            # the FSM, the tactics — is reading an empty display, and on the
            # nested lane the leftover is a black window with nothing behind
            # it. Unlike the guards this needs no safe point: there is no
            # aircraft in flight to abandon when there is no game.
            # Not in replay or capture runs: the watch scans every process on
            # the box, so an operator's game quitting mid-run ended a replay of
            # recorded screenshots (2026-10-25, PATH1 stopped at 45 s of 94).
            if (not replay_mode and not capture_mode
                    and game_watch.game_has_gone()):
                logger.warning(
                    "\033[93m🎮 GAME GONE: MetalStorm is no longer running — "
                    "ending the session (ADR 105)\033[0m")
                game_gone_exit = True
                break
            # ADR 093 rev 2026-12-01: MetalStorm's "Update Required" dialog. The
            # stall scan only reads it outside a battle, so no safe point is
            # needed. On 2026-12-01 it was over the login screen by 12:45 and
            # stayed until the operator stopped the session at 17:38.
            if update_required.is_set():
                logger.warning(
                    "\033[93m⬇️ UPDATE REQUIRED: ending the session and closing "
                    "MetalStorm. Update the game, then start wingman again; make r "
                    "does not relaunch (ADR 093)\033[0m")
                update_required_exit = True
                break
            # ADR 093 rev 2026-12-04: the reload prompt ("NEW UPDATES AVAILABLE!").
            # Read only outside a battle, like the dialog above. A fresh launch loads
            # the update, so the session ends for make r's relaunch (ADR 202), unless
            # the cycle says another launch would not help: then it ends as above.
            if update_reload.is_set():
                if cycle.relaunch_for_reload(ctrl.finish_round_requested()):
                    logger.warning(
                        "\033[93m⬇️ UPDATE RELOAD: closing MetalStorm; make r's "
                        "relaunch loads the update (ADR 093)\033[0m")
                    update_reload_exit = True
                else:
                    logger.warning(
                        "\033[93m⬇️ UPDATE RELOAD: ending the session and closing "
                        "MetalStorm without a relaunch (no round since this launch, "
                        "the cycle is off, or a stop is pending). Start wingman again "
                        "once the game is updated (ADR 093)\033[0m")
                    update_required_exit = True
                break
            # ADR 093 rev 2026-12-01: the liveness guard's own safe point is any state but
            # a battle, with no mission running. A stall means no state change for the hard
            # limit, so one that starts outside the lobby never reaches it: on 2026-12-01 the
            # lobby under "Server Maintenance in Progress" read GAME_UNKNOWN, and at 11:28:37
            # the hard limit logged "ending the session" and the session ran on.
            _liveness_safe = _safe or (analyzer.game_state not in BATTLE_STATES
                                       and not ctrl.is_mission_running()
                                       and not squadron.active()
                                       and not ctrl.lobby_manual_active())
            if liveness.should_stop() and _liveness_safe:
                logger.warning(
                    "\033[93m🛑 LIVENESS GUARD: ending session (%s) — wingman "
                    "stopped making progress (ADR 093)\033[0m", liveness.reason)
                break
            if resource_sampler.should_stop(_safe):
                logger.warning(
                    "\033[93m🛑 MEMORY GUARD: ending session (%s) — restart to "
                    "reset perception latency (ADR 090)\033[0m",
                    resource_sampler.guard_reason())
                break
            # Anomaly 003: diagnostic-only, and deliberately NOT gated on
            # _safe like the two guards above — the aircraft is already
            # unflown (that is the anomaly), so waiting for GAME_LOBBY would
            # mean waiting on the same respawn confirmation that never comes.
            if args.record_session and eject_stuck.check(
                    analyzer.game_state, ctrl.eject_flight_active()):
                snap = analyzer.get_telemetry()   # context only, not the trigger
                logger.warning(
                    "\033[93m🛑 ANOMALY 003: ending session — GAME_BATTLE_EJECT "
                    "stuck with no resolution (telemetry fresh=%s at "
                    "termination); recording in progress for review\033[0m",
                    snap.altitude_fresh() if snap else "unavailable")
                break
            # Capture and analyze frame
            frame = cap.get_frame()
            if frame is None:
                logger.warning("Frame capture failed (monitor disconnected or region out of bounds) — skipping cycle")
                time.sleep(loop_interval_sec)
                continue

            if replay_assertions is not None and replay_capture is not None:
                now_s = replay_capture.elapsed_s()
                for step in replay_capture.consume_activated_steps():
                    replay_assertions.on_step_activated(step, now_s)
                    # Report current state before injecting any trigger so that a
                    # state assertion on this step evaluates against the pre-transition state.
                    replay_assertions.on_state(analyzer.game_state.name, now_s)
                    if step.inject_trigger:
                        logger.info(
                            "Replay: injecting FSM trigger '%s' at %.2fs",
                            step.inject_trigger, now_s,
                        )
                        analyzer.trigger_event(step.inject_trigger)
                        # on_event for the fired trigger is called via _on_fsm_transition callback.
                        # Also report state AFTER the transition so that a state assertion on this
                        # step can match the post-transition state (e.g. GAME_END_B after
                        # click_to_detected fires).  If the assertion already passed on the
                        # pre-transition report this call is a no-op.
                        replay_assertions.on_state(analyzer.game_state.name, now_s)

            if live_capture is not None:
                now_s = time.time()
                if live_capture.is_complete():
                    logger.info("Capture finished — exiting main loop")
                    break

            game_state = analyzer.analyze_frame(frame)
            respawn.note_respawn_screen(bool(game_state.get('is_respawning')))

            if live_capture is not None:
                _now = time.time()
                live_capture.evaluate(frame, analyzer.game_state.name, _now)
                live_capture.evaluate(frame, analyzer.game_state.name, _now + 1e-6)
                pending_inject = live_capture.consume_pending_inject_trigger()
                if pending_inject is not None:
                    logger.info("Capture: injecting FSM trigger '%s'", pending_inject)
                    analyzer.trigger_event(pending_inject)
                if live_capture.has_failures():
                    raise RuntimeError(
                        "Capture failure(s): "
                        + json.dumps(live_capture.to_dict(), indent=2)
                    )

            if replay_assertions is not None and replay_capture is not None:
                now_s = replay_capture.elapsed_s()
                replay_assertions.on_state(analyzer.game_state.name, now_s)
                replay_assertions.tick(now_s)
                if replay_assertions.has_failures():
                    raise RuntimeError(
                        "Replay assertion failure(s): " + "; ".join(replay_assertions.failures)
                    )

            # Log game state transitions
            current_game_state = game_state.get('game_state')

            if current_game_state == GameState.GAME_UNKNOWN:
                if unknown_state_since == 0.0:
                    unknown_state_since = time.time()
                unknown_elapsed = time.time() - unknown_state_since
                if not startup_classification_complete and unknown_elapsed >= unknown_max_wait_s:
                    capture_startup_failure_reason = f"unknown_timeout_after_{unknown_max_wait_s:.1f}s"
                    logger.error(
                        "GAME_UNKNOWN startup classification timeout after %.1fs",
                        unknown_elapsed,
                    )
                    if live_capture is not None:
                        raise RuntimeError(
                            "Capture startup classification failure: "
                            + capture_startup_failure_reason
                        )
            else:
                unknown_state_since = 0.0

            # CR-018-14: one pass per FSM transition, in order (TransitionQueue).
            # This compared this tick's state with the last tick's, which merged
            # two transitions in one tick into one: 2 of 260 on 2026-09-27, one an
            # EJECT round trip during a takeover handback. The rest of the tick
            # still acts on the state this tick read.
            for prev_game_state, new_game_state in state_changes.drain():
                liveness.note_progress("state change")
                logger.info("\033[96m🎮 Game state: %s → %s\033[0m",
                            prev_game_state.name if prev_game_state else "UNKNOWN",
                            new_game_state.name)
                if new_game_state != GameState.GAME_UNKNOWN:
                    startup_classification_complete = True
                ctrl.note_round_state(new_game_state)
                if cycle.note_state(new_game_state, ctrl.finish_round_requested()):
                    ctrl.request_finish_round()
                    logger.warning(
                        "\033[93m🔁 SESSION CYCLE: round %d of %d finished — stopping at "
                        "the lobby, closing MetalStorm, relaunching in %.0f s "
                        "(ADR 202). Press '%s' to cancel.\033[0m", cycle.finished,
                        cycle.rounds, cycle.wait_s, FINISH_ROUND_THEN_EXIT)
                if new_game_state == GameState.GAME_END_B:
                    game_end_b_since = time.time()
                    game_end_b_wait_noted = False
                    # GAME_END_B is not a respawn flow; clear the respawn latch
                    # and any pending alive event so the match-end click-through
                    # cannot relaunch a mission.
                    respawn.to_idle()
                    analyzer.alive_event.clear()
                    # A match can end mid-eject with no respawn ever detected —
                    # only respawn stopped the sequence, so the 120s afterburner
                    # hold survived into the NEXT match. That stale _ejecting
                    # flag let a maneuver key trigger "manual takeover" during
                    # the next round's GAME_STARTING wait, wedging the FSM and
                    # locking out the 'u' resume (observed 2026-08-01).
                    ctrl.stop_eject_sequence(reason="match_ended")
                else:
                    game_end_b_since = 0.0
                if new_game_state in (GameState.GAME_END_B, GameState.GAME_LOBBY):
                    # The round is over: close its count of objectives flown
                    # through (operator, 2026-10-09). The lobby is the second
                    # chance for a round whose end screen was never read, and
                    # logs nothing when the end screen already did. The totals
                    # are printed in the session summary at exit.
                    try:
                        ctrl.log_round_objectives()
                    except Exception as e:
                        logger.warning("Controller: log_round_objectives failed: %s", e)
                if (new_game_state == GameState.GAME_UNKNOWN
                        and prev_game_state in BATTLE_STATES):
                    # ADR 195: the battle HUD is gone; nothing flies until
                    # GAME_UNKNOWN has read the screen again.
                    ctrl.cancel_mission()
                if new_game_state == GameState.GAME_LOBBY:   # the FSM cancels the mission (CR-006 DESIGN-1)
                    try:
                        tracker.on_enter_game_lobby()
                    except Exception as e:
                        logger.warning("PerformanceTracker: on_enter_game_lobby failed: %s", e)
                    _stop_lobby_escape_loop()
                    _stop_ev = threading.Event()
                    lobby_escape_stop = _stop_ev
                    def _lobby_escape_loop(_stop=_stop_ev):
                        while not _stop.wait(timeout=45.0):
                            if analyzer.game_state != GameState.GAME_LOBBY:
                                return
                            if squadron.active():
                                # ADR 166: wingman is on the leaderboard by choice.
                                continue
                            if ctrl.lobby_manual_active():
                                # SAF-001.5: the operator's menus are not a stall.
                                continue
                            if (analyzer.blackout_esc_suppressed()
                                    or analyzer.exit_dialog_visible()):
                                # ADR 087: ESC opens the Exit-to-Desktop modal,
                                # so it must not fire into a blackout — that is
                                # how the modal gets re-opened seconds after
                                # recovery cancels it. Gated on the blackout,
                                # not just the dialog flag: a single "not
                                # found" scan clears that flag and the press
                                # immediately re-creates the dialog.
                                logger.info(
                                    "GAME_LOBBY escape loop: ESC suppressed — "
                                    "lobby blackout in progress (%.0fs)",
                                    analyzer.lobby_blackout_age_s())
                                continue
                            if analyzer.lobby_blackout_active():
                                # ADR 093: past the ceiling. Say so loudly —
                                # this is the path that was missing for 110
                                # minutes on 2026-08-24.
                                logger.warning(
                                    "GAME_LOBBY escape loop: blackout %.0fs past the "
                                    "ESC ceiling — pressing ESC anyway (ADR 093)",
                                    analyzer.lobby_blackout_age_s())
                            logger.info("GAME_LOBBY escape loop: pressing ESC")
                            ctrl.press_escape(hold_seconds=0.05, block=False)
                    lobby_escape_thread = threading.Thread(
                        target=_lobby_escape_loop, daemon=True, name="lobby-escape-loop"
                    )
                    lobby_escape_thread.start()
                else:
                    _stop_lobby_escape_loop()
                waiting_fallback.on_state_change(new_game_state, prev_game_state)
                enemy_presence.on_state_change(new_game_state, prev_game_state)
                unknown_anomaly.on_state_change(new_game_state, prev_game_state)
                behavior_tree.on_state_change(new_game_state, prev_game_state)
                ammo_events.on_state_change(new_game_state, prev_game_state)
                tracking_hud.on_state_change(new_game_state, prev_game_state)
                if new_game_state == GameState.GAME_STARTING_STALLED:
                    game_starting_stalled_since = time.time()
                else:
                    game_starting_stalled_since = 0.0
                if new_game_state == GameState.GAME_BATTLE:
                    battle_ever_reached = True

            # Watchdog: if GAME_BATTLE is not entered within the stall window, exit
            # WINGMAN ONLY — never the machine. Skipped in replay/capture modes.
            #
            # This used to run `shutdown -h now` (`shutdown /s /t 0` on Windows),
            # which took the whole host down on any long stall: a game stuck on a
            # login screen, a matchmaking queue that never filled, or a capture
            # backend that came up before the game did. That destroys the session
            # under investigation along with everything else running on the box.
            # The stall is a wingman-level condition and gets a wingman-level
            # response — record why, then leave through the normal exit path so
            # cleanup() releases every held key and the stats/perf artifacts are
            # still written.
            if (not battle_ever_reached
                    and not replay_mode and not capture_mode
                    and time.time() - startup_time > startup_stall_exit_after_s):
                logger.error(
                    "STALL: GAME_BATTLE not reached within %.0fs of startup "
                    "(last state %s) — exiting wingman. The computer is left "
                    "running; check the game window and relaunch.",
                    startup_stall_exit_after_s,
                    getattr(current_game_state, "name", current_game_state),
                )
                exit_requested.set()
                break

            missiles_snapshot = analyzer.get_ammo_missiles()
            ammo_events.tick_missile_count(missiles_snapshot, current_game_state)

            # ADR 166: the squadron leaderboard, once the quick-scan has read PLAY
            # in this lobby (a solo lobby, with nothing over it). The quick-scan
            # holds the PLAY click meanwhile.
            if (current_game_state == GameState.GAME_LOBBY and squadron.due()
                    and analyzer.play_seen_within(SQUADRON_PLAY_SEEN_S)
                    and not ctrl.finish_round_requested()
                    and not ctrl.operator_stop_requested()
                    and not ctrl.lobby_manual_active()):          # SAF-001.5
                logger.info("SQUADRON RANKING: opening the squadron leaderboard (ADR 166)")
                squadron.start(_squadron_navigation(), _on_squadron_done)

            # ADR 168: before the fallback below, which can end the tick.
            if jet_recheck is not None:
                jet_recheck.tick(frame, current_game_state, time.time())

            # GAME_WAITING: scan for CANCEL every 3s to confirm matchmaking.
            # CANCEL visible → matchmaking active → advance to GAME_STARTING.
            # CANCEL absent  → PLAY click missed → re-click PLAY.
            # 180s timeout   → give up, return to GAME_LOBBY.
            if waiting_fallback.tick(frame, current_game_state):
                continue

            # GAME_END_B stall guard: if click-to OCR cache gets stuck, force recovery.
            # ADR 217: not while the end-of-round click-through still runs, up to a hard limit.
            if current_game_state == GameState.GAME_END_B and game_end_b_since > 0:
                waited = time.time() - game_end_b_since
                watching = click_through.alive()
                if _game_end_b_overdue(waited, watching):
                    logger.warning(
                        "GAME_END_B timeout — click-to OCR may be stuck; forcing recovery to "
                        "GAME_LOBBY%s", f" (the click-through still running after {waited:.0f}s, "
                        "ADR 217)" if watching else "")
                    analyzer.trigger_event("manual_reset")
                    game_end_b_since = 0.0
                elif watching and waited > GAME_END_B_STALL_S and not game_end_b_wait_noted:
                    game_end_b_wait_noted = True
                    logger.info("GAME_END_B for %.0fs: the end-of-round click-through is still "
                                "running, so the stall guard waits for it, up to %.0fs (ADR 217)",
                                waited, GAME_END_B_HARD_LIMIT_S)

            starting_backstop.tick()   # GAME_STARTING past the starting loop's own limit
            # GAME_STARTING_STALLED guard: re-enter GAME_UNKNOWN after a short hold so
            # the unknown-state classifier can route to lobby or battle from live screen state.
            if (current_game_state == GameState.GAME_STARTING_STALLED
                    and game_starting_stalled_since > 0
                    and time.time() - game_starting_stalled_since >= starting_stalled_reclassify_after_s):
                logger.warning(
                    "GAME_STARTING_STALLED persisted for %.0fs — reclassifying via GAME_UNKNOWN",
                    starting_stalled_reclassify_after_s,
                )
                analyzer.trigger_event("starting_stalled_reclassify")
                game_starting_stalled_since = 0.0
                continue

            # Deploy flares immediately when a new incoming OCR result arrives.
            # Higher priority than respawn — must run before the respawn continue.
            ammo_events.deploy_flares_on_new_incoming()

            # Restart mission immediately when health transitions dead → alive.
            if analyzer.alive_event.is_set():
                respawn.handle_alive_transition()

            # Ammo events (GAME_BATTLE only).
            ammo_events.tick_events()

            # Legacy ENEMY_CLOSE_BY disengage — retired in active mode
            # (ADR 024 3.1b): the Disengage leaf owns the job there, firing on
            # minimap ring absence with the legacy fire-once-and-reset
            # semantics. Still ticks in off/shadow modes.
            if not behavior_tree.active:
                enemy_presence.tick(frame, current_game_state)

            # Code Review 019 cycle 38: decide on this tick's telemetry, not the
            # last tick's (see _wait_for_tick_telemetry).
            if (telemetry_bt_wait_s > 0 and current_game_state in BATTLE_STATES
                    and not _wait_for_tick_telemetry(analyzer, ammo_events, loop_start,
                                                     telemetry_bt_wait_s)):
                logger.debug("Tick: the tree decides without this tick's telemetry "
                             "(%.2fs in)", time.time() - loop_start)

            # ADR 024 behavior tree: tactic selection every tick; in active
            # mode the Engage selection also drives ring-engage geometry
            # (Design 003, FR-005) — before fine tracking so the shared
            # orient_nose_to_target cooldown lets the terminal loop win.
            behavior_tree.tick(frame, current_game_state, game_state)

            # ADR 074: archive the screen when GAME_UNKNOWN persists — the
            # evidence future stall handling is built from.
            unknown_anomaly.tick(frame, current_game_state)

            # ADR 146: a window no known-popup template matches (a new promotion)
            # leaves the classifier stuck; click its white-cross close button.
            close_hit = close_recovery.tick(
                frame, current_game_state == GameState.GAME_UNKNOWN
                and not ctrl.lobby_manual_active())                    # SAF-001.5
            if close_hit is not None:
                ctrl.click_crop(CropCoords(*click_region(close_hit, frame.shape)),
                                block=False, count=1, region_name="generic_close")
                unknown_anomaly.note_dismiss_attempt("generic_close")

            # ADR 080: archive the screen when health OCR drops out during
            # live flight — the evidence the perception fix is built from.
            health_dropout.tick(frame, current_game_state)

            # ADR 137 D7: archive the screen when health stays unconfirmed
            # after a respawn, long enough that mission_j20 hasn't restarted
            # — the window health_dropout above deliberately excludes.
            respawn_health_stall.tick(frame, current_game_state)

            tracking_hud.tick(frame, current_game_state, game_state)

            # Detect respawn — from overlay OCR, or (ADR 064 dual mode) from the
            # health detector's composite evidence when OCR missed the episode.
            if respawn.tick_detect(frame, game_state, current_game_state):
                time.sleep(1)
                continue

            # Respawn screen cleared. No scheduled restart: the health alive
            # transition restarts the mission the moment health returns — it
            # re-arms itself while respawn OCR is still flapping, so the
            # one-shot event cannot be lost.
            respawn.note_gameplay_resumed()

            # Log "Click to Continue" prompt when newly detected (informational only).
            click_to_detected, _, _ = analyzer.get_click_to_cache_result()
            click_to_ts = analyzer.get_click_to_cache_timestamp()
            if click_to_detected and click_to_ts > last_click_to_alert_ts:
                logger.info("\033[93m📋 CLICK TO CONTINUE detected in CLICK_TO_CONTINUE region\033[0m")
                last_click_to_alert_ts = click_to_ts
                _emit_capture_event("click_to_detected")
                if live_capture is not None:
                    # Capture this exact pre-click frame for click_to steps (for example
                    # P1_070) before click-through advances to later end-screen visuals.
                    now_s = time.time()
                    live_capture.evaluate(frame, analyzer.game_state.name, now_s)
                    live_capture.evaluate(frame, analyzer.game_state.name, now_s + 1e-6)
                ctrl.cancel_mission()
                if not click_through.start(
                        _click_through_game_end,
                        args=(ctrl, analyzer, logger),
                        kwargs={"on_complete": _note_final_continue,
                                "grab_frame": cap.grab_from_thread,
                                "read_performance": read_round_performance,
                                "on_performance": stats_tracker.record_round_performance,
                                "save_frame": save_performance_frame,
                                "round_awaits": stats_tracker.round_awaits_reading,
                                "save_end_screen": save_end_screen}):
                    logger.info("End-of-round: a click-through is already running; not "
                                "starting another (ADR 209)")

            if replay_capture is not None and replay_capture.is_finished(grace_s=args.replay_exit_after):
                logger.info("Replay finished (grace %.1fs) — exiting main loop", args.replay_exit_after)
                break

            # Enforce configurable loop interval.
            # Block on incoming_event so flare deployment wakes immediately on new OCR results
            # rather than spinning at 20 Hz.  The event is set by the background OCR thread
            # whenever a new incoming result is written; we clear it after acting on it.
            elapsed = time.time() - loop_start
            if elapsed < loop_interval_sec:
                sleep_end = loop_start + loop_interval_sec
                while True:
                    now = time.time()
                    remaining = sleep_end - now
                    if remaining <= 0:
                        break
                    analyzer.incoming_event.wait(timeout=remaining)
                    analyzer.incoming_event.clear()
                    ammo_events.deploy_flares_on_new_incoming()
                    if analyzer.alive_event.is_set():
                        respawn.handle_alive_transition()
                    ammo_events.tick_events()
    except KeyboardInterrupt:
        logger.info("Exiting")
    except Exception:
        logger.exception("Unhandled exception in main loop")
    finally:
        _arm_shutdown_watchdog()
        if replay_mode:
            intents_output = Path(args.replay_intents_output)
            intents_output.parent.mkdir(parents=True, exist_ok=True)
            intents_output.write_text(
                json.dumps(
                    {
                        "generated_at": time.time(),
                        "replay_config": args.replay_config,
                        "replay_path": args.replay_path,
                        "action_intents": ctrl.get_action_intents(),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            logger.info("Replay action intents saved to %s", intents_output)

            assertions_output = Path(args.replay_assertions_output)
            assertions_output.parent.mkdir(parents=True, exist_ok=True)
            assertions_output.write_text(
                json.dumps(
                    {
                        "generated_at": time.time(),
                        "replay_config": args.replay_config,
                        "replay_path": args.replay_path,
                        "assertions": replay_assertions.to_dict() if replay_assertions is not None else None,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            logger.info("Replay assertions saved to %s", assertions_output)
        if live_capture is not None:
            summary_output = Path(args.capture_summary)
            summary_output.parent.mkdir(parents=True, exist_ok=True)
            not_updated = live_capture.not_updated_screenshot_names()
            if not_updated:
                logger.warning(
                    "Capture did not update %d screenshot(s): %s",
                    len(not_updated),
                    ", ".join(not_updated),
                )
            else:
                logger.info("Capture updated all requested screenshots")
            summary_output.write_text(
                json.dumps(
                    {
                        "generated_at": time.time(),
                        "capture_config": args.capture_path_config,
                        "capture_path": args.capture_path,
                        "startup_failure_reason": capture_startup_failure_reason,
                        "summary": live_capture.to_dict(),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            logger.info("Capture summary saved to %s", summary_output)
        # ADR 062 Phase A: per-session shadow-detector agreement summary.
        # Emitted BEFORE the cleanups — analyzer.cleanup() can block on stuck
        # OCR futures (the 2026-08-01 session ended there and lost its
        # summary and stats JSON), and this only reads analyzer fields.
        shadow_summary = analyzer.shadow_respawn_summary()
        if shadow_summary is not None:
            logger.info("Shadow respawn detector (ADR 062 Phase A): %s", json.dumps(shadow_summary))
        # ADR 080: live-flight health-dropout histogram — same
        # emit-before-cleanup rule as the shadow summary above.
        dropout_summary = analyzer.health_dropout_summary()
        logger.info("Health dropout histogram (ADR 080): %s", json.dumps(dropout_summary))
        # Code Review 019 cycle 19 and ADR 230: the shadow readers' last lines, before cleanup.
        kill_card.stop()
        if fast_pullout is not None:
            fast_pullout.stop()
        if score_popup is not None:
            score_popup.stop()
        if flight_state is not None:      # ADR 240
            flight_state.stop()
        # ADR 099: a first Backspace ends the session but leaves MetalStorm up so
        # the operator can keep flying by hand. The hotkey hooks must therefore
        # survive cleanup(), or the second press has nothing listening for it.
        # Everything else in cleanup() still runs: the writers stop and every
        # injectable key is released, so nothing wingman was holding carries
        # into manual flight.
        _fr_cfg = cfg.get("finish_round_then_exit", {}) or {}
        _close_enabled = bool(_fr_cfg.get("close_game", True))
        _grace = float(_fr_cfg.get("game_term_grace_s", 5.0))
        standby_armed = (ctrl.operator_stop_requested()
                         and not finish_round_exit
                         and _close_enabled)
        if hasattr(cap, "cleanup"):
            cap.cleanup()
        # Design 012: never let a recording failure block a normal shutdown —
        # same defensive posture as every other cleanup step here.
        if video_recorder is not None:
            try:
                video_recorder.stop()
            except Exception as e:
                logger.warning("Design 012: video recorder stop failed: %s", e)
        if bt_trace_writer is not None:
            try:
                bt_trace_writer.close()
            except Exception as e:
                logger.warning("Design 012: trace writer close failed: %s", e)
        # 2026-09-23: the feh window HudRenderer launches to display
        # live_hud.png used to survive wingman exiting — nothing held a
        # reference to it to close. Same defensive posture as the two
        # cleanup steps above: never let this block a normal shutdown.
        if hud_renderer is not None:
            try:
                hud_renderer.close()
            except Exception as e:
                logger.warning("HudRenderer: close failed: %s", e)
        # ADR 157: stop the guard before the key cleanup below, so it cannot
        # inject a release into a display that is being torn down.
        if stuck_modifier_guard is not None:
            stuck_modifier_guard.stop()
        if window_frame_guard is not None:
            window_frame_guard.stop()
        if takeover_recorder is not None:
            takeover_recorder.stop()
        if present_copy_guard is not None:
            present_copy_guard.stop()
        if nested_size_guard is not None:
            nested_size_guard.stop()
        # Anomaly 014: the GAME_LOBBY escape loop stops only on a state change,
        # and none comes once the loop above has exited. STANDBY keeps the
        # process alive, so it pressed ESC into the operator's game every 45 s
        # (2026-10-21, and 33 times on 2026-10-25).
        _stop_lobby_escape_loop()
        ctrl.cleanup(keep_hotkeys=standby_armed)
        # ADR 156: make sure the operator's mouse is attached. A click normally
        # reattaches it itself; this covers one that was cut short by the exit.
        if pointer_isolated_display is not None:
            try:
                from .input_linux import set_pointer_isolation_display
                from .pointer_isolation import set_host_pointer_isolated
                set_pointer_isolation_display(None)
                _restored = set_host_pointer_isolated(pointer_isolated_display, False)
                if _restored:
                    logger.info("ADR 156: host pointer reattached on %s (%s)",
                                pointer_isolated_display, ", ".join(_restored))
            except Exception as e:
                logger.warning("ADR 156: host pointer restore failed: %s", e)
        # ADR 095: the run file is written from inside analyzer.cleanup(), via
        # on_session_end() once the OCR pool has joined. load_end has to be taken
        # BEFORE that call or it misses the file entirely — the 2026-08-26
        # session recorded load_start and no load_end for exactly this reason.
        try:
            _la_end = read_loadavg()
            tracker.set_host_context(load_end=list(_la_end) if _la_end else None)
        except Exception as e:
            logger.debug("ADR095: host context unavailable at end: %s", e)
        analyzer.cleanup()
        if stats_tracker is not None:
            try:
                extra = {}
                if shadow_summary is not None:
                    extra["respawn_shadow"] = shadow_summary
                extra["health_dropouts"] = dropout_summary
                extra["suppressed_failures"] = suppressed_counts()   # CR-018-17
                stats_tracker.finalize(run_id=tracker.run_id, extra=extra or None)
                # Operator, 2026-10-09: the objectives flown through are
                # printed here, as the session's totals, and nowhere else.
                objectives = None
                try:
                    objectives = ctrl.objective_session_counts()
                except Exception as e:
                    logger.warning("Controller: objective_session_counts failed: %s", e)
                stats_tracker.print_summary(objectives=objectives)
            except Exception as e:
                logger.warning("MissionStatsTracker: finalize failed: %s", e)
        # Performance 008: growth rates and the leak-attribution verdict. Emitted
        # after the stats summary so a long session ends with the one line the
        # investigation actually reads.
        try:
            resource_sampler.summarize()
        except Exception as e:
            logger.warning("ResourceSampler: summarize failed: %s", e)
        heap_census.stop()
        # ADR 094: close MetalStorm LAST — after the session summary, the
        # performance artifacts and the mission stats are on disk, so a hung or
        # failed close cannot cost the session's data.
        #
        # Only an OPERATOR-INITIATED stop tears the session down: the deferred
        # finish-round exit ('z') or Backspace. A guard exit means "restart
        # wingman", and the startup-stall exit says in as many words that the
        # game is left up for inspection — so neither closes anything. Both of
        # those also set exit_requested, which is why Backspace needs its own
        # flag rather than being inferred from it.
        #
        # ADR 099: Backspace closing the GAME is a change of meaning — it used
        # to stop wingman and leave the client running. On the nested lane that
        # is not separable: the black "Xwayland on :3" window the operator wants
        # gone IS the game's display, so the window cannot be closed while the
        # game still needs it. Closing the game first, cleanly, beats yanking
        # the display out from under it. `close_game: false` still opts out of
        # both.
        def _close_session():
            """Close the game, then the nested display that exists to host it.

            Ordered deliberately: tearing the display down first yanks the
            game's display out from under it mid-shutdown. Gated on the same
            close_game flag, since killing the server while the game is
            deliberately left running would close the game anyway.
            """
            close_game(
                process_name=(cfg.get("resource_monitor", {}) or {}).get(
                    "game_process_name", "Metalstorm.exe"),
                grace_s=_grace,
            )
            if nested_display:
                close_nested_display(nested_display, grace_s=_grace)

        if game_gone_exit:
            # ADR 105: there is no game to close, and the nested display exists
            # only to host one — an empty server is the black window the
            # operator reported. Deliberately NOT gated on close_game: that flag
            # protects a RUNNING game from being killed, and there isn't one.
            if nested_display:
                logger.info("Game gone: closing the nested display it was "
                            "hosted on")
                close_nested_display(nested_display, grace_s=_grace)
        elif not _close_enabled:
            logger.info("Operator stop: close_game disabled — leaving "
                        "MetalStorm and the nested display running")
        elif update_required_exit:
            # ADR 093 rev 2026-12-01: the game cannot play until it is updated,
            # so close it and its display like 'z' does, and never cycle.
            _close_session()
        elif finish_round_exit:
            # 'z' means "I am done" — close immediately.
            _close_session()
            if cycle.should_restart(finish_round_exit):
                cycle_restart = _cycle_wait(cycle, exit_requested, logger)
        elif update_reload_exit:
            # ADR 093 rev 2026-12-04: close the game; the relaunch loads the update.
            _close_session()
            cycle_restart = _cycle_wait(cycle, exit_requested, logger)
        elif standby_armed:
            # Standby parks the process for as long as the operator flies, so
            # hand freed arenas back to the OS first. glibc keeps them by
            # default (the reason for MALLOC_ARENA_MAX=2, ADR 090), and the
            # OCR pool has just been joined, so there is a lot to return.
            # Best-effort: a failure here costs memory, not correctness.
            try:
                import ctypes
                _rss_before = _rss_mb()
                ctypes.CDLL("libc.so.6").malloc_trim(0)
                logger.info("STANDBY: malloc_trim released %.0f MB (rss %.0f -> %.0f MB)",
                            max(0.0, _rss_before - _rss_mb()), _rss_before, _rss_mb())
            except Exception as e:
                logger.debug("STANDBY: malloc_trim unavailable: %s", e)
            # ADR 099: first Backspace. The session is over and every artifact
            # is on disk; the game keeps running so the operator can fly it by
            # hand, uninterrupted, including mid-battle. Wingman stays alive
            # doing nothing but watching for a second Backspace.
            logger.warning(
                "\033[93m🖐  STANDBY: wingman has stopped — MetalStorm is still "
                "running and is yours to fly. Press Backspace again or '%s' to "
                "close MetalStorm%s and exit. Ctrl-C leaves everything up.\033[0m",
                FINISH_ROUND_THEN_EXIT, " and the nested display" if nested_display else "")
            # ADR 124: standby is an unbounded wait by DESIGN. The shutdown
            # watchdog exists to bound a STALL, and it cannot tell the two
            # apart from inside — so it is disarmed here and re-armed for the
            # close that follows the second Backspace, which is bounded.
            #
            # The signal-ack watchdog (ADR 121, 2026-09-11 addendum) needs the
            # identical treatment and was missing it in the first cut: the
            # wait loop below only watches ctrl.wait_for_close_all(), never
            # exit_requested, so a SIGTERM/SIGHUP arriving while parked here
            # would otherwise force-exit 20s later with no cleanup — the
            # ADR 124 incident again, on a much shorter fuse, found by code
            # review before it shipped to a live session.
            _cancel_shutdown_watchdog()
            _cancel_signal_ack_watchdog()
            _standby_game_gone = False
            _game_process_name = (cfg.get("resource_monitor", {}) or {}).get(
                "game_process_name", "Metalstorm.exe")

            def _game_pids_now():
                return find_game_pids(_game_process_name)

            def _game_confirmed_gone():
                """Two fast, back-to-back /proc scans, not GamePresenceWatch's
                game_has_gone() — that one is tuned for the main tick loop and
                only actually re-scans every poll_interval_s (default 5.0),
                needing absent_reads (default 2) agreeing reads before it
                reports True. STANDBY never re-enters that loop, so the first
                cut of this fix (2026-09-12 AM) called game_has_gone() here
                too and it read stale: a Ctrl-C landing 3.7s into STANDBY hit
                a scan that was still mid-debounce and reported "still
                running" even though the operator had already quit the game,
                leaving the window up exactly as before. Kept at two reads
                rather than one — a single scan can still race a crash or a
                relaunch mid-flight (the same gap ADR 105 guards against) and
                a false "gone" here would yank the nested display out from
                under a game that is still there.
                """
                if not game_watch.armed or _game_pids_now():
                    return False
                time.sleep(0.3)
                return not _game_pids_now()

            try:
                while not ctrl.wait_for_close_all(timeout=1.0):
                    if _game_confirmed_gone():
                        _standby_game_gone = True
                        break
                if _standby_game_gone:
                    logger.info("STANDBY: MetalStorm exited on its own — "
                                "closing the nested display it was hosted on "
                                "(ADR 105)")
                    if nested_display:
                        close_nested_display(nested_display, grace_s=_grace)
                else:
                    logger.info("STANDBY: close requested — closing down")
                    _arm_shutdown_watchdog()
                    _close_session()
            except KeyboardInterrupt:
                # A SIGINT racing the second Backspace can win the wait loop
                # by a millisecond and land here with the close request
                # already set (observed 2026-09-08: "STANDBY: interrupted"
                # logged one millisecond before "Backspace again — closing").
                # Honor the close either way, or the operator's actual
                # request is silently dropped and the nested display outlives
                # the game once they close it by hand.
                if ctrl.close_all_requested():
                    logger.info("STANDBY: interrupted, but the second Backspace "
                                "had already arrived — closing down anyway")
                    _arm_shutdown_watchdog()
                    _close_session()
                elif game_watch.armed and not _game_pids_now():
                    # A single immediate scan, not the two-read confirmation
                    # helper the passive loop above uses: this branch is
                    # already reacting to the operator's own Ctrl-C, so there
                    # is no idle time to spend on a confirmation read (and a
                    # second Ctrl-C landing inside that read's sleep would
                    # escape this except block uncaught). The operator has
                    # already said "stop" either way — the only question
                    # this check answers is whether MetalStorm is still there
                    # to protect.
                    logger.info("STANDBY: interrupted, but MetalStorm had "
                                "already exited on its own — closing the "
                                "nested display it was hosted on (ADR 105)")
                    if nested_display:
                        close_nested_display(nested_display, grace_s=_grace)
                else:
                    logger.info("STANDBY: interrupted — leaving MetalStorm running")
            finally:
                ctrl.release_hotkeys()
    if cycle_restart:
        sys.exit(session_cycle.EXIT_CODE)
    return None


def _cycle_wait(cycle, exit_requested, logger) -> bool:
    """ADR 202: the wait between a cycle's close and its relaunch.

    True when it ran out, so the session exits for the relaunch. A SIGTERM or
    Ctrl-C during it means stop, and the make loop ends on exit 0. The shutdown
    watchdog bounds a stalled cleanup and cannot tell this wait from one, so it
    is stood down for the wait and armed again for the exit that follows. The
    score ingest runs first, so the session's rounds are loaded even if the
    wait is cut short (Design 018 Phase 2).
    """
    _cancel_shutdown_watchdog()
    interrupted = ingest_scores(logger)
    if not interrupted:
        logger.info("\033[93m🔁 SESSION CYCLE: MetalStorm closed after %d rounds — "
                    "relaunching in %.0f s (ADR 202). Ctrl-C or SIGTERM now ends the "
                    "loop.\033[0m", cycle.finished, cycle.wait_s)
        try:
            interrupted = exit_requested.wait(timeout=cycle.wait_s)
        except KeyboardInterrupt:
            interrupted = True
    _arm_shutdown_watchdog()
    if interrupted:
        logger.info("SESSION CYCLE: stop requested during the wait — not relaunching")
        return False
    logger.info("SESSION CYCLE: exiting %d for make r to relaunch (ADR 202)",
                session_cycle.EXIT_CODE)
    return True


if __name__ == "__main__":
    main()
