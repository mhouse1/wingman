"""Per-concern tick-loop handlers (ADR 060 Phase 2).

Each handler owns the state that previously lived as `main()` loop-locals and
`nonlocal` closures, so concerns that must not interact can no longer reach
each other's variables. `main()` keeps setup, wiring, and the loop skeleton and
calls handlers in a fixed, documented order.

Contract shared by every handler:

- `on_state_change(new_state, prev_state)` — called once per FSM state change,
  before the tick body, so a handler can arm or clear its own state.
- `tick(...)` — called once per loop iteration. A handler returns True when the
  tick loop must `continue` (skip the remaining handlers this iteration),
  mirroring the `continue` statements the extracted blocks used.

Handlers never share mutable state. Where two concerns genuinely interact, the
interaction goes through an explicit argument, a return value, or a
`GameEvent` — never a variable both can write (ADR 060 Phase 2 rule 2).
"""

import math
import collections
import json
import logging
import threading
import time

from . import capture_budget
from .compass import fmt_heading
from .crop_region import get_crop
from .config_schema import schema_default
from .special_weapon import (
    AIMED_TRIGGERS,
    HOLD_TRIGGERS,
    FuelEmptyWatch,
    SpecialWeaponPresser,
    resolve_profile,
)
from .state import GameState, BATTLE_STATES
from .suppressed import log_suppressed
from .terrain_loom import fmt_tau, fmt_taus
from .terrain_shapes import TerrainShapes, fmt_middle, fmt_shape
from .behavior_tree import (
    TACTIC_ATTACK_SUPPORT,
    TACTIC_CLIMB,
    TACTIC_DISENGAGE,
    TACTIC_ENGAGE,
    TACTIC_REGROUP,
    TACTIC_EJECT,
    TACTIC_RESPAWN_WAIT,
    TACTIC_MISSILE_EVADE,
    AnalyzerSnapshot,
    boundary_tactic_enabled,
    build_tree,
    climb_tactic_enabled,
    make_climb_condition,
    make_snapshot_writer,
    TACTIC_BOUNDARY_TURN,
    TACTIC_TERRAIN_TURN,
    selected_tactic,
    tree_status_dict,
    tree_status_text,
)
from .engage_nav import RING_LONG, RING_MID, RING_SHORT, EngageNavigator, bin_rings
from .golden_follow import FOLLOW, descent_ring
from .icon_steering import find_ring_icons
from .known_air import EscapeDecision
from .resupply import HandRearmWatch

logger = logging.getLogger(__name__)


def update_waiting_fallback(
    analyzer,
    frame,
    elapsed_waiting: float,
    play_visible: bool,
    score: int,
    consecutive: int,
    *,
    enabled: bool,
    diff_threshold: float,
    score_threshold: int,
    consecutive_required: int,
    min_elapsed_s: float,
    logger=logger,
):
    """Update GAME_WAITING fallback confidence and report if promotion should fire.

    Pure function (moved verbatim from main._update_waiting_fallback): returns
    (score, consecutive, should_trigger, diff).
    """
    if not enabled or "CANCEL" not in analyzer.crops or elapsed_waiting < min_elapsed_s:
        return score, consecutive, False, None

    if play_visible:
        if score > 0 or consecutive > 0:
            logger.debug("GAME_WAITING fallback reset: PLAY/READY visible")
        return 0, 0, False, None

    diff = analyzer.compute_waiting_cancel_diff(frame)
    if diff is None:
        return score, consecutive, False, None

    score_step = 1
    if diff >= diff_threshold:
        score_step += 1

    new_score = score + score_step
    new_consecutive = consecutive + 1
    logger.debug(
        "GAME_WAITING fallback: play_not_visible=%s diff=%.3f score=%d consecutive=%d",
        True,
        diff,
        new_score,
        new_consecutive,
    )

    should_trigger = (
        new_score >= score_threshold
        and new_consecutive >= consecutive_required
    )
    return new_score, new_consecutive, should_trigger, diff


# Single definition lives in analyzer; aliased to keep the local name.
_BATTLE_STATES = BATTLE_STATES

# ADR 173: a low_flares special weapon without its own `flares_at` fires at the
# low-flares reload's count.
_LOW_FLARES_AT = 2



def _fmt_incoming_age(since_incoming: float) -> str:
    """The age of the last incoming-missile alert for the DIED ARMED line
    (ADR 143). An alert that never fired this session is an infinite age, not a
    number: the line used to print `incoming 1790266284.2s ago` (the epoch, from
    subtracting an unset 0.0 timestamp from `time.time()`), which read like data
    and cost an investigation to see through."""
    if since_incoming == float("inf"):
        return "no incoming alert this session"
    return f"incoming {since_incoming:.1f}s ago"


def _fmt_rate(rate) -> str:
    """Altitude rate for the BT log line, or why it is missing (ADR 086 d2)."""
    return "n/a" if rate is None else f"{rate:+.0f}m/s"


def _fmt_sky(sky_frac) -> str:
    """Forward sky fraction for the BT log line (HLDD 001 Phase 1).

    Logged every tick for the same reason as ttg below: TERRAIN AHEAD is
    written only on its rising edge, so the log could not say how often the
    reading sat under the threshold, or at what altitude. "n/a" is a tick
    that took no reading (not in battle, or padlock not confirmed off).
    """
    return "n/a" if sky_frac is None else f"{sky_frac:.2f}"


def _fmt_ttg(alt, rate) -> str:
    """Predicted seconds to ground, for the BT log line (ADR 086 d2).

    Logged EVERY tick, not only when the trigger fires. The 2026-08-21
    review could not tell "the trigger is armed and correctly quiet" from "the
    trigger is dead" because neither state emitted anything — a safety-critical
    condition must be observable while it is silent.
    """
    if alt is None or rate is None or rate >= 0:
        return "n/a"
    return f"{alt / -rate:.0f}s"


class TrackingHudHandler:
    """Target tracking (HSV contour + proportional roll) and the HUD snapshot.

    Owns the TargetTracker and HudRenderer instances and the per-tick tracking
    observation the HUD consumes, so the two are never wired through a shared
    loop variable.

    Ordering note (preserved): runs after enemy presence and before respawn
    detection — the HUD must render before the respawn block's `continue`.
    """

    def __init__(self, target_tracker, hud_renderer, analyzer, ctrl, tracking_cfg,
                 nav_source=None, icon_cfg=None):
        self._tracker = target_tracker
        self._hud = hud_renderer
        self._analyzer = analyzer
        self._ctrl = ctrl
        # HLDD 015 normal-battle priority, shadow stage (operator, 2026-09-26:
        # "its still rotating left past targets"): in GAME_BATTLE the tree's
        # minimap navigation steers and a lock on screen changes nothing. With
        # this on, every navigation roll the tree commanded this tick is logged
        # beside what a lock, else the ring icon, would have steered instead
        # (`BATTLEPRI:`). Presses nothing. `nav_source` is the
        # BehaviorTreeHandler (its `last_nav_roll`), `icon_cfg` the
        # IconSteeringConfig.
        self._battle_priority_shadow = bool(tracking_cfg.get("battle_priority_shadow", False))
        self._nav_source = nav_source
        self._icon_cfg = icon_cfg
        # Design 005's own "Live dry-run logging mode" — off (sensing-only)
        # by default even when tracking itself is enabled, so turning
        # tracking on for the first time can never silently start rolling.
        self._actuate = bool(tracking_cfg.get("actuate", False))
        self._ctl_cfg = {
            "deadband": float(tracking_cfg.get("deadband", 0.05)),
            "kp": float(tracking_cfg.get("kp", 0.30)),
            "min_hold_sec": float(tracking_cfg.get("min_hold_sec", 0.08)),
            "max_hold_sec": float(tracking_cfg.get("max_hold_sec", 0.35)),
            "cooldown_sec": float(tracking_cfg.get("command_cooldown_sec", 0.15)),
        }
        # HLDD 005 pitch axis (2026-09-21): independent gate from roll's
        # tracking.actuate above — deliberately its own flag, not reused,
        # since roll already has a live-validation history (ADR 136) and
        # pitch has none yet (Two-Axis Rollout). Never wired into ADR 136's
        # heatdive consumer — see HLDD 005 Safety and Gating Rules.
        self._actuate_pitch = bool(tracking_cfg.get("actuate_pitch", False))
        self._pitch_cfg = {
            "deadband": float(tracking_cfg.get("pitch_deadband", 0.05)),
            "kp": float(tracking_cfg.get("pitch_kp", 0.30)),
            "min_hold_sec": float(tracking_cfg.get("pitch_min_hold_sec", 0.08)),
            "max_hold_sec": float(tracking_cfg.get("pitch_max_hold_sec", 0.35)),
            "cooldown_sec": float(tracking_cfg.get("pitch_command_cooldown_sec", 0.15)),
        }
        # Two-Axis Rollout Phase 1 shadow counter — same rate-limited shape
        # as every other shadow counter in this codebase (ADR 117 D9 /
        # HLDD 013 Phase 1): log the 1st/10th/100th occurrence, then every
        # 500th, rather than once per qualifying tick.
        self._pitch_shadow_count = 0

    def on_state_change(self, new_state, prev_state=None):
        """Reset tracking when leaving the battle states entirely."""
        if prev_state in _BATTLE_STATES and new_state not in _BATTLE_STATES:
            self._tracker.reset()

    # A navigation roll older than this is not this tick's (the main tick is 1.5 s).
    _NAV_ROLL_MAX_AGE_S = 1.0
    # |cos(angle)| under this: the icon is straight above or below, no side.
    _ICON_SIDE_MIN = 0.1

    def _log_battle_priority(self, frame, tracking_obs) -> None:
        """One `BATTLEPRI:` line per navigation roll: what the tree's minimap
        navigation rolled, and what the lock (first) or the ring icon (second)
        wanted instead. `would` is `track:<left|right|hold>`, `icon:<left|right
        |level>` or `nav:<dir>` when neither is present; `agree` compares it
        with the navigation's roll. Measurement only."""
        nav = getattr(self._nav_source, "last_nav_roll", None) if self._nav_source else None
        if not nav:
            return
        self._nav_source.last_nav_roll = None
        if time.time() - nav["ts"] > self._NAV_ROLL_MAX_AGE_S:
            return
        err = tracking_obs.get("error_norm") if tracking_obs else None
        lock = bool(tracking_obs and tracking_obs.get("visible") and err is not None)
        icon = None
        if self._icon_cfg is not None:
            icons = find_ring_icons(frame, self._icon_cfg)
            icon = icons[0] if icons else None
        if lock:
            if abs(err) <= self._ctl_cfg["deadband"]:
                would = ("track", "hold")
            else:
                would = ("track", "left" if err < 0 else "right")
        elif icon is not None:
            ux = math.cos(math.radians(icon.angle_deg))
            if abs(ux) < self._ICON_SIDE_MIN:
                would = ("icon", "level")
            else:
                would = ("icon", "left" if ux < 0 else "right")
        else:
            would = ("nav", nav["dir"])
        logger.debug(
            "BATTLEPRI: nav=%s:%s err=%s mode=%s lock=%s icon=%s would=%s:%s agree=%s",
            nav["kind"], nav["dir"],
            "-" if nav.get("err") is None else "%+.2f" % nav["err"], nav.get("mode", "-"),
            "%+.2f" % err if lock else "-",
            "-" if icon is None else "%.0fdeg" % icon.angle_deg,
            would[0], would[1], "yes" if would[1] == nav["dir"] else "no")

    def tick(self, frame, current_game_state, game_state) -> bool:
        # Sensing: GAME_BATTLE and GAME_BATTLE_MANUAL alike. This never
        # touches a key — pure detection, fed to the HUD — so it can safely
        # run while the operator flies manually, deliberately pointing at
        # targets to validate detection quality with zero actuation risk
        # (Design 005's own "Live dry-run logging mode").
        tracking_obs = None
        if self._tracker.enabled and current_game_state in (
            GameState.GAME_BATTLE, GameState.GAME_BATTLE_MANUAL
        ):
            tracking_obs = self._tracker.update(frame)
            err = tracking_obs.get("error_norm")
            # Actuation: strictly GAME_BATTLE, a running mission, and the
            # dry-run flag off — unchanged from before this split, and not
            # widened by the sensing gate above (SAF-001).
            if (self._actuate
                    and err is not None and tracking_obs.get("visible")
                    and current_game_state == GameState.GAME_BATTLE
                    and self._ctrl.is_mission_running()):
                cmd = self._ctrl.orient_nose_to_target(err, **self._ctl_cfg)
                if cmd is not None:
                    logger.debug(
                        "Tracker: roll_%s  err=%.2f  mode=%s",
                        cmd, err, tracking_obs["mode"],
                    )

            # Pitch axis (HLDD 005, 2026-09-21): same GAME_BATTLE/mission-
            # running gate roll already requires, plus its own independent
            # tracking.actuate_pitch flag on top of it (never instead of it).
            err_y = tracking_obs.get("error_norm_y")
            if (err_y is not None and tracking_obs.get("visible")
                    and current_game_state == GameState.GAME_BATTLE
                    and self._ctrl.is_mission_running()):
                if self._actuate_pitch:
                    pcmd = self._ctrl.orient_pitch_to_target(err_y, **self._pitch_cfg)
                    if pcmd is not None:
                        logger.debug(
                            "Tracker: pitch_%s  err_y=%.2f  mode=%s",
                            pcmd, err_y, tracking_obs["mode"],
                        )
                elif abs(err_y) > self._pitch_cfg["deadband"]:
                    # Two-Axis Rollout Phase 1: shadow only until
                    # tracking.actuate_pitch flips — log what would fire,
                    # press nothing.
                    pitch_hold = float(min(max(
                        self._pitch_cfg["kp"] * abs(err_y), self._pitch_cfg["min_hold_sec"]),
                        self._pitch_cfg["max_hold_sec"]))
                    self._pitch_shadow_count += 1
                    n = self._pitch_shadow_count
                    if n in (1, 10, 100) or n % 500 == 0:
                        logger.info(
                            "PITCH[shadow]: would %s hold=%.2fs err_y=%.2f (%d so far)",
                            "nose_up" if err_y < 0 else "nose_down", pitch_hold, err_y, n)
            if self._battle_priority_shadow and current_game_state == GameState.GAME_BATTLE:
                try:
                    self._log_battle_priority(frame, tracking_obs)
                except Exception:
                    logger.debug("BATTLEPRI: shadow check failed", exc_info=True)

        # HUD renderer — annotated snapshot; always runs in GAME_BATTLE when enabled.
        if self._hud is not None and current_game_state in (
            GameState.GAME_BATTLE, GameState.GAME_BATTLE_MANUAL
        ):
            self._hud.maybe_render(
                frame,
                tracking_obs,
                current_game_state.name,
                game_state.get("health"),
                self._analyzer.get_ammo_missiles(),
                self._analyzer.get_ammo_flares(),
            )
        return False


class RespawnHandler:
    """Respawn detection, the post-respawn restart flow, and the alive-event disposition.

    Owns: `respawn_state`, `respawn_cooldown_until`, `respawn_clear_since`.

    This is the ADR 059 (health-gated restart) / ADR 061 (eject termination) /
    ADR 064 (dual-sensor fallback) flow. Interactions with other concerns are
    explicit collaborator calls — `enemy_presence.arm()` and
    `ammo_events.suppress_after_respawn()` — rather than shared loop variables;
    coupling the eject interrupt to the restart cooldown by block nesting is
    exactly the CR-013-4 defect this structure prevents.

    Ordering note (preserved): runs after the ammo events and before the
    click-to-continue logging. `tick_detect()` returning True means the tick
    loop must sleep-and-continue while the respawn screen is up.
    """

    def __init__(self, analyzer, ctrl, mission_cfg, *, enemy_presence, ammo_events,
                 behavior_tree=None, live_capture=None, emit_capture_event=None,
                 disposition_fn, respawn_state_enum, cooldown_s: float = 10.0,
                 replay_mode: bool = False, clock=time.time, kill_card=None):
        self._clock = clock
        # Code Review 019 cycle 19: the death's cause from the game's kill card
        # (wingman/kill_card.py), read on the latched respawn screen. Shadow.
        self._kill_card = kill_card
        self._analyzer = analyzer
        self._ctrl = ctrl
        self._enemy_presence = enemy_presence
        self._ammo_events = ammo_events
        self._behavior_tree = behavior_tree
        self._live_capture = live_capture
        self._emit_capture_event = emit_capture_event or (lambda _name: None)
        self._disposition_fn = disposition_fn
        self._RespawnState = respawn_state_enum
        self._cooldown_s = cooldown_s
        self._clear_stability_s = float(mission_cfg.get("respawn_clear_stability_s", 1.5))
        # SAF-001: a respawn does not revoke the operator's takeover.
        self._manual_persists_through_respawn = bool(
            (mission_cfg.get("manual_takeover", {}) or {}).get(
                "persist_through_respawn", False))

        self._state = respawn_state_enum.IDLE
        self._cooldown_until = 0.0
        self._clear_since = 0.0   # timestamp since the respawn cache has been continuously false

        # ADR 137 D5: one frame per crash_with_missiles occurrence, capped
        # per session — see _capture_crash_frame. Defaults to OFF when the
        # section is absent entirely (a caller must opt in explicitly,
        # e.g. via config.yaml) — code-review finding, 2026-09-11: the old
        # default-True-when-absent let any config/test/tool that omits this
        # section start writing real PNGs to disk unasked.
        _cc_cfg = mission_cfg.get("crash_capture", {}) or {}
        _raw_max = _cc_cfg.get("max_per_session", 20)
        self._crash_capture_enabled = (bool(_cc_cfg.get("enabled", False))
                                       and not replay_mode)
        self._crash_capture_max = int(20 if _raw_max is None else _raw_max)
        self._crash_capture_dir = str(_cc_cfg.get("dir", "test_screenshots/crash_with_missiles"))
        self._crash_captures = 0

        # ADR 137 D8: the saved frame is captured when a respawn is DETECTED,
        # which is after the death/KILLED BY overlay has already replaced the
        # in-flight HUD — every crash_with_missiles log line ever recorded
        # read "None missile(s), alt=None rate=None" because there was
        # nothing left on screen to OCR by that point (measured 2026-09-11,
        # all 11 of one session's instances). This rolling buffer keeps the
        # last few seconds of (frame, missiles, alt, rate) samples from
        # WHILE the HUD was still readable, so a crash can save the newest
        # one that still had real data instead of the death screen itself.
        # Pruned by wall-clock age, not a fixed tick count, so it is not
        # coupled to an assumed tick cadence.
        _raw_window = _cc_cfg.get("pre_crash_buffer_s", 8.0)
        self._pre_crash_window_s = float(8.0 if _raw_window is None else _raw_window)
        # How recent an altitude READING must be (not how recent the tick
        # is) to count as "the HUD is showing this now" rather than a
        # held-over value — see _sample_pre_crash_buffer. Deliberately much
        # tighter than TelemetrySnapshot's own 6.0s general-purpose
        # staleness tolerance.
        _raw_fresh = _cc_cfg.get("pre_crash_freshness_s", 2.0)
        self._pre_crash_freshness_s = float(2.0 if _raw_fresh is None else _raw_fresh)
        # ADR 137 D8 (fixed-lookback revision, 2026-09-12): the target age of
        # the frame a crash should save, measured back from the moment the
        # crash is detected. Comfortably past the several-second explosion/
        # respawn-text/KILLED BY sequence this ADR's Open Questions already
        # document as a total-OCR-blackout window of variable, imperfectly
        # known length — see _lookback_pre_crash_sample for why this
        # replaced "pick whichever sample still looked valid."
        _raw_lookback = _cc_cfg.get("pre_crash_lookback_s", 5.0)
        self._pre_crash_lookback_s = float(5.0 if _raw_lookback is None else _raw_lookback)
        self._pre_crash_buffer: "collections.deque" = collections.deque()

        # ADR 143: classifies each crash_with_missiles occurrence as enemy
        # fire or terrain using two signals that don't depend on this tick's
        # (or the pre-crash buffer's) OCR — see _classify_died_armed.
        # Defaults comfortably above the 5.7-7.0s enemy-fire gap measured in
        # the session that motivated this (2026-09-20); terrain_lookback_s
        # has no live example yet to tune against.
        _raw_enemy_fire_lookback = _cc_cfg.get("enemy_fire_lookback_s", 10.0)
        self._enemy_fire_lookback_s = float(
            10.0 if _raw_enemy_fire_lookback is None else _raw_enemy_fire_lookback)
        _raw_terrain_lookback = _cc_cfg.get("terrain_lookback_s", 10.0)
        self._terrain_lookback_s = float(
            10.0 if _raw_terrain_lookback is None else _raw_terrain_lookback)

    # -- state --------------------------------------------------------------

    @property
    def state(self):
        return self._state

    def to_idle(self):
        """Clear the respawn latch (GAME_END_B: a match end is not a respawn flow)."""
        self._state = self._RespawnState.IDLE

    def note_respawn_screen(self, is_respawning: bool):
        """Track how long the respawn screen has been continuously clear."""
        if is_respawning:
            self._clear_since = 0.0
        elif self._clear_since == 0.0:
            self._clear_since = time.time()

    def note_gameplay_resumed(self) -> None:
        """Respawn screen cleared: drop the latch. No scheduled restart —
        the health alive transition restarts the mission when health returns."""
        if self._state == self._RespawnState.RESPAWNING:
            logger.info("\033[92m✓ Gameplay resumed — mission restarts on health return\033[0m")
            self._state = self._RespawnState.IDLE
            if self._kill_card is not None:
                self._kill_card.end()

    # -- alive transition ---------------------------------------------------

    def handle_alive_transition(self) -> None:
        """Restart mission immediately when health transitions dead → alive.

        This is the ONLY post-respawn restart path (the scheduled/delayed
        restart machinery was removed 2026-07-31): as soon as health returns,
        the mission restarts. Because alive_event is one-shot and health often
        returns while respawn OCR is still flapping, deferrals RE-ARM the event
        instead of swallowing it — the handler retries every tick until the
        respawn-clear stability window is met, then restarts.

        @relation(SAF-002, scope=function)
        """
        analyzer, ctrl = self._analyzer, self._ctrl
        analyzer.alive_event.clear()
        self._enemy_presence.arm()  # reset so the idle clock starts fresh after respawn
        if self._behavior_tree is not None:
            self._behavior_tree.arm_absence_clock()  # 3.1b analogue (ADR 024)

        # Only early-restart when respawn has remained clear for a short stability window.
        # This avoids relaunching while respawn OCR/health signals are still flapping.
        if self._clear_since == 0.0:
            logger.debug("HEALTH ALIVE deferred — respawn screen still detected")
            analyzer.alive_event.set()  # retry next tick; do not lose the transition
            return
        clear_elapsed = time.time() - self._clear_since
        if clear_elapsed < self._clear_stability_s:
            logger.debug(
                "HEALTH ALIVE deferred — respawn clear stability %.2fs/%.2fs",
                clear_elapsed,
                self._clear_stability_s,
            )
            analyzer.alive_event.set()  # retry next tick; do not lose the transition
            return

        # Explicit disposition of every case — ADR 061 rule 3: the one-shot
        # event is never consumed silently (the 2026-08-01 incident lost
        # the only restart signal for a life to an unlogged state-gate miss).
        disposition = self._disposition_fn(
            analyzer.game_state, analyzer.alive_after_observed_death
        )
        if disposition == "terminate_eject":
            # Respawn evidence during an eject: health returned after an OCR-
            # observed death, so the respawn happened but the overlay was missed.
            # Stop the eject (releases afterburner; FSM exits GAME_BATTLE_EJECT
            # via eject_complete) and keep the event armed so the restart fires
            # through the normal path once state returns to GAME_BATTLE.
            logger.info(
                "\033[92m💚 HEALTH ALIVE after observed death during eject — "
                "terminating eject (respawn overlay missed), re-arming restart\033[0m"
            )
            ctrl.stop_eject_sequence()
            analyzer.alive_event.set()
            return
        if disposition == "consume_spurious":
            logger.debug("HEALTH ALIVE consumed — spurious eject-start transition (no observed death)")
            return
        if disposition == "consume_other":
            logger.debug(
                "HEALTH ALIVE consumed — state %s does not auto-restart",
                analyzer.game_state.name,
            )
            return

        # ADR 076 d2: the aircraft is alive in battle — start the spawn
        # guard's release-overlap window regardless of which restart branch
        # follows (restart, missiles-empty skip, restart-disabled: the guard
        # must hand off in all of them).
        ctrl.notify_spawn_alive()

        if not ctrl.is_auto_respawn_restart_enabled():
            logger.debug("HEALTH ALIVE consumed — auto-respawn restart disabled")
            return
        if ctrl.is_mission_running():
            if ctrl.is_mission_teardown_in_progress():
                # The lock is held only by the CANCELLED mission thread
                # unwinding (the v1.6.29 teardown race). With the scheduled
                # fallback removed, consuming the event here would lose the
                # only remaining restart path for this life — retry instead.
                logger.debug("HEALTH ALIVE deferred — cancelled mission still tearing down")
                analyzer.alive_event.set()
            else:
                logger.debug("HEALTH ALIVE consumed — mission already running")
            return
        missiles = analyzer.get_ammo_missiles()
        if missiles is not None and missiles == 0:
            logger.info("\033[92m💚 HEALTH ALIVE — missiles empty, skipping restart\033[0m")
            return
        logger.info("\033[92m💚 HEALTH ALIVE — restarting mission immediately\033[0m")
        ctrl.restart_last_mission()
        self._emit_capture_event("restart_last_mission")
        self._state = self._RespawnState.IDLE

    # -- died-armed classification ---------------------------------------------

    def _classify_died_armed(self, now: float) -> "tuple[str, float]":
        """ADR 143: enemy_fire / terrain / contested / unclassified for one
        crash_with_missiles occurrence, plus the incoming-alert age (for the
        per-occurrence log line).

        Deliberately does not use the pre-crash buffer's alt/rate: the
        2026-09-20 investigation that motivated this ADR found 0/5
        occurrences had a readable value there despite good telemetry
        1.5-3.0s earlier via the BT tactic's own log lines — a single-tick
        OCR sample inherits OCR's ordinary miss rate, unlike the two signals
        used here (a confirmed detection event; a computed, already-live-
        validated verdict).

        When both signals are recent the death is `contested`: neither one
        decides it. `terrain` used to win that tie, on the reasoning that a
        hard emergency means "hitting the ground is certain". Measured
        2026-10-03 over five sessions: 5 of 35 terrain-labelled deaths had a
        missile alert active right up to the death, and in 3 of them the
        aircraft had 16 s or more to the ground or was climbing. A dive that
        is being recovered still carries the emergency, so a missile kill
        during the pull-out was being counted as a terrain crash.
        """
        last_incoming_ts = self._ammo_events.last_incoming_alert_ts
        since_incoming = now - last_incoming_ts if last_incoming_ts else float("inf")
        last_hard_emergency_ts = (
            self._behavior_tree.climb_last_hard_emergency_ts()
            if self._behavior_tree is not None else 0.0)
        since_terrain = now - last_hard_emergency_ts
        terrain_recent = since_terrain <= self._terrain_lookback_s
        enemy_fire_recent = since_incoming <= self._enemy_fire_lookback_s
        if terrain_recent and enemy_fire_recent:
            return "contested", since_incoming
        if terrain_recent:
            return "terrain", since_incoming
        if enemy_fire_recent:
            return "enemy_fire", since_incoming
        return "unclassified", since_incoming

    # -- crash capture --------------------------------------------------------

    def _capture_crash_frame(self, frame) -> None:
        """Save the tick's frame to disk at a crash_with_missiles occurrence.

        ADR 137 D5: the log-only instrument (D4) could not tell a genuine
        mid-flight perception gap apart from an ordinary death/explosion
        screen — every OCR channel reads "no digits" either way. A saved
        frame settles it by inspection. Capped per SESSION (`max_per_session`),
        not per episode — unlike UnknownAnomalyRecorder, there is no
        recurring "episode" here to bound captures within.
        """
        if not self._crash_capture_enabled or frame is None:
            return
        if self._crash_captures >= self._crash_capture_max:
            # ADR 137 D5, code-review finding 2026-09-11: a silent return
            # here reintroduces the exact log-only ambiguity D5 exists to
            # remove — an operator seeing captures stop must be able to
            # tell "cap reached" from "no further crashes" at a glance.
            logger.debug("Crash capture: session cap (%d) reached — not saving",
                         self._crash_capture_max)
            return
        try:
            # heavy import kept local — matches _capture_boundary_frame's
            # per-call style; UnknownAnomalyRecorder/HealthDropoutRecorder
            # import once in __init__ instead, a different precedent this
            # method does not follow (code-review finding, 2026-09-11).
            import cv2
            from pathlib import Path
            out_dir = Path(self._crash_capture_dir)
            if not capture_budget.admit(out_dir, "Crash capture"):
                return
            out_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            # The sequence suffix (not just the timestamp) is required, not
            # cosmetic: two crashes in the same wall-clock second — plausible
            # in a fast tick loop — would otherwise silently overwrite one
            # PNG with the other while the counter still claims both were
            # saved (code-review finding, 2026-09-11).
            path = out_dir / f"crash_{stamp}_{self._crash_captures}.png"
            if not cv2.imwrite(str(path), frame):
                logger.warning("Crash capture: write failed: %s", path)
                return
            self._crash_captures += 1
            logger.info("Crash capture: saved %s (%d/%d this session)",
                        path, self._crash_captures, self._crash_capture_max)
        except Exception as e:
            logger.warning("Crash capture: failed to save frame: %s: %s",
                           type(e).__name__, e)

    # -- pre-crash buffer -----------------------------------------------------

    def _sample_pre_crash_buffer(self, frame, game_state, current_game_state) -> None:
        """Record this tick's (frame, missiles, alt, rate, ts) so a crash can
        later pick a frame from a fixed time before detection. ADR 137 D8.

        Buffers EVERY qualifying tick — it does not require missiles or
        altitude to be readable this specific tick. Two earlier cuts of this
        picked "the newest sample where something still looked valid," and
        each one found a new way for something to look valid right up
        against the death sequence: altitude held over past the overlay
        appearing (D8 rev 1), then missiles reading a plausible number
        during it too — likely OCR catching part of the KILLED BY panel's
        own stat digits (rev 2), then a respawn-text color variant the
        detector didn't recognize yet while the explosion was already on
        screen (rev 3). All three are instances of the same problem: no
        per-tick signal reliably marks the exact start of dying, because
        that sequence (explosion, respawn text, KILLED BY panel) spans
        several seconds of its own with inconsistent OCR visibility — the
        "~3s total OCR blackout" this ADR's Open Questions already flag.
        Picking a frame from a fixed distance in the past sidesteps needing
        to detect that boundary at all: `_lookback_pre_crash_sample` takes
        whichever buffered frame is closest to `pre_crash_lookback_s`
        (default 5.0) before now, comfortably past that whole sequence.

        Still excludes a tick already flagged `game_state['is_respawning']`
        — free to check, and keeps an obviously-dying frame out of the
        buffer even if the lookback target were ever misconfigured short.
        """
        if not self._crash_capture_enabled or frame is None:
            return
        if current_game_state != GameState.GAME_BATTLE or not self._ctrl.is_mission_running():
            return
        if game_state.get('is_respawning'):
            return
        missiles = self._analyzer.get_ammo_missiles()
        alt, rate = None, None
        try:
            snap = self._analyzer.get_telemetry()
            if snap is not None:
                # Still worth reporting only a fresh reading: `.value` is a
                # held-over last-known value by design (TelemetrySnapshot.
                # stale_after_s defaults to 6.0s) — a stale number would be
                # actively misleading in the log line even though it no
                # longer decides whether this tick gets buffered at all.
                age = snap.altitude.age_s(snap.taken_at_s)
                if age is not None and age <= self._pre_crash_freshness_s:
                    alt = snap.altitude.value
                    rate = snap.altitude.rate
        except Exception:
            pass
        now = self._clock()
        self._pre_crash_buffer.append((frame.copy(), missiles, alt, rate, now))
        cutoff = now - self._pre_crash_window_s
        while self._pre_crash_buffer and self._pre_crash_buffer[0][4] < cutoff:
            self._pre_crash_buffer.popleft()

    def _lookback_pre_crash_sample(self):
        """The buffered (frame, missiles, alt, rate, ts) closest to
        `pre_crash_lookback_s` seconds before now, or None if the buffer is
        empty. Fixed-age pick, not "the newest one" — see
        _sample_pre_crash_buffer for why that was replaced."""
        if not self._pre_crash_buffer:
            return None
        target = self._clock() - self._pre_crash_lookback_s
        return min(self._pre_crash_buffer, key=lambda entry: abs(entry[4] - target))

    # -- tick ---------------------------------------------------------------

    def tick_detect(self, frame, game_state, current_game_state) -> bool:
        """Detect and handle a respawn. Returns True when the loop must
        sleep-and-continue (respawn screen still up).

        @relation(SAF-001.4, scope=function)
        """
        analyzer, ctrl = self._analyzer, self._ctrl
        self._sample_pre_crash_buffer(frame, game_state, current_game_state)

        # Respawn from overlay OCR, or (ADR 064 dual mode) from the health
        # detector's composite evidence when OCR missed the episode.
        health_fallback = analyzer.health_respawn_event.is_set()
        if health_fallback:
            analyzer.health_respawn_event.clear()
            logger.info("\033[93m💛 HEALTH-FALLBACK RESPAWN accepted by main loop (ADR 064 dual)\033[0m")
        if not (game_state.get('is_respawning') or health_fallback):
            return False

        # ADR 137: captured BEFORE stop_eject_sequence() below changes it — a
        # death mid-eject is the deliberate ADR 069 trade (empty rack for a
        # rearmed one), not the unwanted crash-while-armed this stat tracks.
        was_ejecting = ctrl.is_ejecting()
        # Same reason, same timing requirement: once heatdive (ADR 136) has
        # switched weapons this dive, AMMO_MISSILE reads the secondary
        # (heatseeker) rack, not the primary one — a crash counted from that
        # reading would be counting leftover heatseekers, not unused primary
        # ordnance. stop_eject_sequence() below clears this flag as a side
        # effect, so it must be read first.
        had_secondary_weapon_active = ctrl.is_secondary_weapon_active()

        # Interrupt any in-progress eject_and_dive immediately on any detected respawn,
        # independent of the mission-restart dedup cooldown below — a real respawn screen
        # means afterburner should release now, not hold until the 120s safety timeout.
        ctrl.stop_eject_sequence()
        if self._state == self._RespawnState.IDLE:
            if time.time() < self._cooldown_until:
                logger.debug("RESPAWN seen but suppressed by cooldown (%.1fs remaining)",
                             self._cooldown_until - time.time())
            else:
                logger.info("\033[91m⚠ RESPAWN DETECTED - Cancelling active missions\033[0m")
                self._cooldown_until = time.time() + self._cooldown_s
                self._ammo_events.suppress_after_respawn(self._cooldown_s)
                self._enemy_presence.arm()  # reset so the idle clock starts fresh after respawn
                if self._behavior_tree is not None:
                    self._behavior_tree.arm_absence_clock()  # 3.1b analogue (ADR 024)
                ctrl.cancel_mission()
                analyzer.reset_health_for_respawn()
                # A death invalidates any pending (re-armed) alive event from the
                # previous life — without this, a deferred HEALTH ALIVE could
                # restart the mission after the NEXT respawn clears but before
                # health actually returns.
                analyzer.alive_event.clear()
                # ADR 137: crash-while-armed instrument. Reuses the generic
                # capture-event funnel (already proven harmless for consumers
                # that don't recognize a name, e.g. "missiles_empty") rather
                # than adding a new constructor parameter — MissionStatsTracker
                # is the only consumer that acts on it. Excludes both a
                # death mid-eject (was_ejecting — ADR 069's deliberate trade)
                # and a death while ADR 136 heatdive had switched to the
                # secondary loadout (had_secondary_weapon_active) — in the
                # latter case AMMO_MISSILE reads the heatseeker rack, not
                # the primary one, so "missiles > 0" would be counting
                # leftover secondaries as unused primary ordnance.
                if not was_ejecting and not had_secondary_weapon_active:
                    missiles = analyzer.get_ammo_missiles()
                    if missiles is None or missiles > 0:
                        # ADR 137 D4: this is the only per-occurrence record —
                        # the stats counter alone forced a multi-hour log dig
                        # to characterize the first sample of these. alt/rate
                        # come from the same telemetry the Climb tactic reads,
                        # so a dive-recovery failure is visible directly here.
                        # Guarded (unlike a bare attribute chain would be):
                        # this diagnostic must never be able to take down the
                        # whole respawn-handling tick, the same fail-safe
                        # posture _capture_crash_frame below already has
                        # (code-review finding, 2026-09-11).
                        alt, rate = None, None
                        try:
                            snap = analyzer.get_telemetry()
                            if snap is not None:
                                # .value (raw last-accepted reading), not
                                # .stable_value — the smoothed mean is the
                                # documented lag source D4 itself exists to
                                # work around; a diagnostic line reporting it
                                # would understate exactly the dives it's
                                # meant to characterize (code-review finding).
                                alt = snap.altitude.value
                                rate = snap.altitude.rate
                        except Exception:
                            logger.debug("crash_with_missiles: telemetry read failed", exc_info=True)

                        # ADR 137 D8: by this point the death overlay has
                        # already replaced the in-flight HUD, which is why
                        # `missiles`/`alt`/`rate` above are almost always
                        # None — there is nothing left on screen to read.
                        # Prefer the fixed-lookback pre-crash buffer sample,
                        # taken from comfortably before the death sequence,
                        # for both the frame AND the reported numbers.
                        pre = self._lookback_pre_crash_sample()
                        capture_frame = frame
                        if pre is not None:
                            capture_frame, missiles, alt, rate, pre_ts = pre
                            age_s = self._clock() - pre_ts
                            age_str = f"pre-crash frame, {age_s:.1f}s old"
                        else:
                            age_str = "no pre-crash frame buffered"

                        # ADR 143: enemy-fire vs. terrain classification,
                        # replacing the misleading "CRASH" framing for what
                        # ADR 137's own seventh trial already found was
                        # mostly enemy fire, not terrain.
                        now = self._clock()
                        cause, since_incoming = self._classify_died_armed(now)
                        logger.warning(
                            "\033[91m💥 DIED ARMED — %s missile(s), cause=%s "
                            "(%s), alt=%s rate=%s (%s)\033[0m",
                            missiles, cause, _fmt_incoming_age(since_incoming),
                            alt, rate, age_str)
                        self._capture_crash_frame(capture_frame)
                        self._emit_capture_event("crash_with_missiles")
                        self._emit_capture_event(f"died_armed_{cause}")
                self._emit_capture_event("respawn_detected")
                # Live capture for the respawn frame itself rides the
                # RESPAWN_DETECTED event, which fires from the background OCR
                # thread with the exact respawn-screen frame — the main loop's
                # `frame` has already advanced past the overlay by the time
                # is_respawning surfaces from the cache.
                if current_game_state == GameState.GAME_BATTLE_MANUAL:
                    # Death ends manual takeover. Fire the P2_040 capture BEFORE
                    # the FSM transition so the screenshot still shows the
                    # manual-mode HUD, then return to auto: the mission restarts
                    # as soon as health returns. (An earlier stay-manual-through-
                    # respawn design left the aircraft flying uncommanded after
                    # every death — the scheduled restart was GAME_BATTLE-gated
                    # and the log promised a restart that could never fire,
                    # observed 2026-07-31.)
                    if self._live_capture is not None:
                        _cap_now = time.time()
                        self._live_capture.on_event("respawn_detected", _cap_now)
                        self._live_capture.evaluate(frame, "GAME_BATTLE_MANUAL", _cap_now)
                        self._live_capture.evaluate(frame, "GAME_BATTLE_MANUAL", _cap_now + 1e-6)
                    # SAF-001 / ADR 059: a respawn ends the takeover and the
                    # last mission resumes. The operator took the aircraft to
                    # fly the life they were in; once that life is over there is
                    # nothing left to hold, and requiring a keypress after every
                    # death makes an unattended session need attending.
                    #
                    # Persisting is available (persist_through_respawn) but is
                    # not the default: shipped that way on 2026-08-30 and the
                    # operator hit two deaths in one takeover, each needing 'u'
                    # before wingman would fly again.
                    # SAF-001.4 (operator, 2026-10-30): a takeover by Enter
                    # holds until the round ends, whatever the config says.
                    manual_persists = (self._manual_persists_through_respawn
                                       or ctrl.manual_held_for_round())
                    if manual_persists:
                        logger.info(
                            "SAF-001: respawn while in manual — staying in "
                            "GAME_BATTLE_MANUAL%s. Press the auto-mission key to "
                            "return control to wingman.",
                            " (Enter holds it until the round ends)"
                            if ctrl.manual_held_for_round() else "")
                    else:
                        analyzer.trigger_event("respawn_reset")
                # Only promise an auto restart when wingman will actually own
                # the aircraft; in manual the operator does.
                if not ((self._manual_persists_through_respawn or ctrl.manual_held_for_round())
                        and analyzer.game_state == GameState.GAME_BATTLE_MANUAL):
                    ctrl.set_auto_respawn_restart(True)  # always restart after respawn
                # ADR 076 d1: death is latched — hold nose-up through the
                # respawn screen so the new life's first frames are already
                # pitching up (spawn-into-terrain anomaly). Inert while the
                # screen is up; the alive handoff below releases it.
                ctrl.start_spawn_guard()
                # Wait for the cancelled mission thread to release its lock so the
                # health-alive restart can't be skipped by a teardown race
                # (is_mission_running would read True).
                logger.info("Waiting for mission lock to release before restart...")
                for _ in range(50):
                    if not ctrl.is_mission_running():
                        break
                    time.sleep(0.1)
                else:
                    logger.warning("Timeout waiting for mission lock release; restart may be delayed.")
                # Latch: dedupes re-detection while the screen persists.
                self._state = self._RespawnState.RESPAWNING
                logger.info("Respawn screen active — mission restarts when health returns")

        if self._kill_card is not None and self._state == self._RespawnState.RESPAWNING:
            self._kill_card.submit(frame)
        logger.info("\033[91mRESPAWN ACTIVE (%.0f%% confidence)\033[0m",
                    game_state.get('respawn_confidence', 0) * 100)
        return True


class AmmoEventsHandler:
    """Flares, missiles, and the padlock target-spread counter.

    Owns: `last_flare_reload_ts`, `no_missiles_zero_streak`, `battle_started_ts`,
    `missile_ignore_until`, `last_incoming_alert_ts`, and the padlock
    `missiles_fired_since_padlock` / `last_missile_count_for_padlock` pair.

    The post-respawn suppression window that the respawn flow used to set by
    writing a shared `missile_ignore_until` is now the explicit
    `suppress_after_respawn()` call (ADR 060 Phase 2 rule 2).

    Ordering note (preserved): incoming-flare deployment runs FIRST — it is
    higher priority than respawn and must run before the respawn block's
    `continue` — then low-flares, then no-missiles.
    """

    def __init__(self, analyzer, ctrl, mission_cfg, *, perf_tracker=None,
                 stats_tracker=None, emit_capture_event=None,
                 flare_reload_cooldown_s: float = 30.0,
                 bt_owns_eject: bool = False, special_weapon_cfg=None):
        self._analyzer = analyzer
        self._ctrl = ctrl
        self._perf = perf_tracker
        self._stats = stats_tracker
        self._emit_capture_event = emit_capture_event or (lambda _name: None)
        self._flare_reload_cooldown_s = flare_reload_cooldown_s
        # ADR 024 3.1b: when the behavior tree owns eject actuation, a
        # confirmed no-missiles event raises a sticky flag for the Eject leaf
        # instead of firing eject_and_dive here. The debounce and every
        # suppression gate stay in this handler either way — the BT consumes
        # only the confirmed verdict, never the raw zero read (the 2026-08-08
        # shadow-session gate).
        self._bt_owns_eject = bool(bt_owns_eject)
        self._missiles_empty_confirmed = False

        self._abort_grace_s = float(mission_cfg.get("no_missiles_abort_grace_s", 6.0))
        self._consecutive_required = int(
            mission_cfg.get("no_missiles_consecutive_required", 2))
        self._padlock_spread_missiles = int(mission_cfg.get("padlock_spread_missiles", 2))

        self._last_flare_reload_ts = 0.0
        # ADR 173: one press policy per (ability, trigger); the jet can change
        # between rounds, so the profile is asked each tick.
        self._special_weapon_cfg = special_weapon_cfg or {}
        self._special_pressers = {}
        self._fuel_low_streak = 0
        self._fuel_last_ts = 0.0
        # Operator, 2026-11-16: the jet's auxiliary feature, once a life.
        self._aux_pressed = False
        self._aux_low_streak = 0
        self._aux_last_seq = None
        self._zero_streak = 0
        self._battle_started_ts = 0.0
        self._ignore_until = 0.0
        self._last_incoming_alert_ts = 0.0
        self._fired_since_padlock = 0
        self._last_missile_count = None
        self._in_battle = False

    # -- state --------------------------------------------------------------

    def on_state_change(self, new_state, _prev_state=None):
        if new_state == GameState.GAME_BATTLE:
            self._battle_started_ts = time.time()
            self._fired_since_padlock = 0
            self._last_missile_count = None
        self._zero_streak = 0
        self._missiles_empty_confirmed = False
        # A round opens where the session summary opens a mission, on entering a
        # battle state from outside one. Moves between battle states (an eject, a
        # takeover) do not.
        in_battle = new_state in _BATTLE_STATES
        if in_battle and not self._in_battle:
            self._reset_auxiliary_feature()
            # ADR 172: the terrain trial draws its arm at the round start.
            try:
                self._ctrl.agreement_trial_new_round()
            except Exception as exc:
                log_suppressed(logger, "agreement_trial_new_round", exc)
            # Design 021 Phase 3: and the gun aim trial.
            try:
                self._ctrl.gun_aim_new_round()
            except Exception as exc:
                log_suppressed(logger, "gun_aim_new_round", exc)
            # ADR 179: and the closing brake trial.
            try:
                self._ctrl.closing_brake_new_round()
            except Exception as exc:
                log_suppressed(logger, "closing_brake_new_round", exc)
            # Operator, 2026-11-21: and the turn brake trial.
            try:
                self._ctrl.turn_brake_new_round()
            except Exception as exc:
                log_suppressed(logger, "turn_brake_new_round", exc)
            # ADR 181: and whether the chase stays on its target this round.
            try:
                self._ctrl.pursuit_hold_new_round()
            except Exception as exc:
                log_suppressed(logger, "pursuit_hold_new_round", exc)
            # ADR 222: and whether the chase-hold bypass measures the pull-out from the rock.
            try:
                self._ctrl.pullout_rock_new_round()
            except Exception as exc:
                log_suppressed(logger, "pullout_rock_new_round", exc)
            # ADR 204: and whether this round's lives may skip the start climb.
            try:
                self._ctrl.start_climb_new_round()
            except Exception as exc:
                log_suppressed(logger, "start_climb_new_round", exc)
            # ADR 205: and whether the golden-path follower flies this round's resupply runs.
            try:
                self._ctrl.golden_follow_new_round()
            except Exception as exc:
                log_suppressed(logger, "golden_follow_new_round", exc)
        self._in_battle = in_battle

    def suppress_after_respawn(self, seconds: float = 10.0):
        """Ignore missile/incoming events for `seconds` — called by the respawn flow."""
        self._ignore_until = time.time() + seconds
        self._missiles_empty_confirmed = False
        self._reset_auxiliary_feature()

    def _reset_auxiliary_feature(self) -> None:
        """A new life: the auxiliary feature may go out once more."""
        self._aux_pressed = False
        self._aux_low_streak = 0
        self._aux_last_seq = None

    @property
    def battle_started_ts(self) -> float:
        return self._battle_started_ts

    @property
    def last_incoming_alert_ts(self) -> float:
        """ADR 143: read by RespawnHandler to classify a died-armed death
        as a likely enemy-fire kill — was there a confirmed incoming-missile
        alert recently, not just historically this life."""
        return self._last_incoming_alert_ts

    # -- tick ---------------------------------------------------------------

    def tick_missile_count(self, missiles_snapshot, current_game_state) -> None:
        """Zero-streak reset and padlock target-spread bookkeeping."""
        if missiles_snapshot is not None and missiles_snapshot > 0:
            self._zero_streak = 0

        # Target-spread: after N cumulative missiles fired in GAME_BATTLE, press
        # padlock twice to switch target so missiles spread across enemy jets.
        if current_game_state != GameState.GAME_BATTLE or missiles_snapshot is None:
            return
        if self._last_missile_count is not None and missiles_snapshot < self._last_missile_count:
            self._fired_since_padlock += self._last_missile_count - missiles_snapshot
            if self._fired_since_padlock >= self._padlock_spread_missiles:
                # ADR 144: mission_acs does not use the padlock camera, so there
                # is no target to switch. Switching to the secondary rack also
                # reads as "missiles fired" here (4 -> 2).
                if not self._ctrl.is_padlock_blocked():
                    logger.info("Controller: %d missiles fired — switching padlock target",
                                self._fired_since_padlock)
                    self._ctrl.padlock_target_switch()
                self._fired_since_padlock = 0
        if missiles_snapshot > (self._last_missile_count or 0):
            # Missiles reloaded — reset so a pre-reload partial count isn't carried over
            self._fired_since_padlock = 0
        self._last_missile_count = missiles_snapshot

    def deploy_flares_on_new_incoming(self) -> bool:
        """Deploy flares in a burst when a new incoming OCR detection arrives."""
        incoming_detected, _, _ = self._analyzer.get_incoming_cache_result()
        incoming_ts = self._analyzer.get_incoming_cache_timestamp()

        if not (incoming_detected and incoming_ts > self._last_incoming_alert_ts):
            return False

        if time.time() < self._ignore_until:
            logger.debug("Missile alert suppressed — post-respawn grace period (%.1fs remaining)",
                         self._ignore_until - time.time())
            self._last_incoming_alert_ts = incoming_ts
            return False

        self._last_incoming_alert_ts = incoming_ts
        held_why = ("LOCK WARNING, not INCOMING (ADR 201)" if self._lock_warning_only()
                    else "the special weapon is lit (ADR 198)"
                    if self._flares_held_by_special() else None)
        if held_why:
            # ADR 198/200: no flares. The roll, the evade and the jet's own
            # presses still answer the alert.
            logger.info("\033[95m🚀 INCOMING MISSILE DETECTED - flares held: "
                        "%s\033[0m", held_why)
            flares_done = threading.Event()
            flares_done.set()
            self._flare_roll(flares_done)
            self.tick_special_weapon(incoming_edge=True)
            self.tick_auxiliary_feature(incoming_edge=True)
            return True
        logger.info("\033[95m🚀 INCOMING MISSILE DETECTED - Deploying flares\033[0m")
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
                frame_ts, pass_ts, detect_done_ts = \
                    self._analyzer.get_incoming_latency_marks()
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
        alert_ts = time.time()
        if self._stats is not None:
            self._stats.on_event("flare_burst_deployed", alert_ts)

        flares_done = threading.Event()

        def _flare_burst():
            try:
                for n in range(3):
                    if n:
                        time.sleep(0.3)
                    self._ctrl.deploy_flares(hold_seconds=0.05, block=True, ignore_cancel=True)
            finally:
                # FR-011: the roll holds flare_roll_after_s from the last flare.
                flares_done.set()
            time.sleep(0.3)
            logger.info("\033[95m🚀 Flare burst complete\033[0m")

        threading.Thread(target=_flare_burst, daemon=True).start()
        self._flare_roll(flares_done)
        # ADR 173 D4: a jet whose special weapon answers an incoming missile (the
        # MiG-23's flare burst) spends it here, after the flares are under way.
        self.tick_special_weapon(incoming_edge=True)
        # Operator, 2026-11-16: the KF-21's drone into defense mode on the first
        # incoming missile of a life, if the missile count has not already sent it.
        self.tick_auxiliary_feature(incoming_edge=True)
        return True

    def _lock_warning_only(self) -> bool:
        """ADR 201: the alert is LOCK WARNING, not INCOMING: no flares."""
        try:
            return self._analyzer.incoming_is_lock_warning() is True
        except Exception as exc:
            log_suppressed(logger, "incoming_is_lock_warning", exc)
            return False

    def _flares_held_by_special(self) -> bool:
        """ADR 198: on a jet with `flares_only_when_special_grey` (the KF-21), the
        flares wait while the special weapon's icon reads READY. Greyed out, or no
        fresh read of the icon, and the flares go out as on any jet."""
        try:
            if not self._ctrl.flares_wait_for_special_grey():
                return False
        except Exception as exc:
            log_suppressed(logger, "flares_wait_for_special_grey", exc)
            return False
        return self._special_weapon_ready() is True

    def _flare_roll(self, flares_done: threading.Event) -> None:
        """FR-011 / ADR 164: roll right through the burst and a little past it, on
        every alert. After the flares, so nothing here can delay them."""
        try:
            self._ctrl.flare_roll(flares_done)
        except Exception as exc:
            log_suppressed(logger, "flare_roll", exc)

    def handle_low_flares(self) -> None:
        """Press SPECIAL_ABILITY to reload flares when count reaches 2. A jet with a
        reload point of its own is handled by `handle_jet_flare_reload` instead."""
        self._analyzer.low_flares_event.clear()
        if self._analyzer.game_state != GameState.GAME_BATTLE:
            return
        if self._special_weapon_profile() is not None:
            # ADR 173 D5: a jet with a special weapon of its own spends it on its
            # own trigger; a press here would waste a MiG-23's burst or a JAS39's
            # cloak as a reload.
            return
        elapsed = time.time() - self._last_flare_reload_ts
        if elapsed < self._flare_reload_cooldown_s:
            logger.debug("Low-flares event: reload suppressed by cooldown (%.1fs remaining)",
                         self._flare_reload_cooldown_s - elapsed)
            return
        self._ctrl.reload_flares()
        self._last_flare_reload_ts = time.time()
        if self._stats is not None:
            self._stats.on_event("flare_reload", self._last_flare_reload_ts)

    def handle_no_missiles(self) -> None:
        """End mission and eject when missile count reaches zero."""
        self._analyzer.no_missiles_event.clear()
        if not self._ctrl.is_mission_running():
            self._zero_streak = 0
            return
        if self._analyzer.game_state != GameState.GAME_BATTLE:
            # Ejecting is an auto-mode behavior. Without this gate, the narrow
            # window where a cancelled mission is still tearing down during a
            # manual takeover could inject NOSE_DOWN+AFTERBURNER into the
            # player's manual flight (and fire eject_started from a state
            # where it is invalid).
            self._zero_streak = 0
            return
        currently_respawning, _, _ = self._analyzer.get_respawn_cache_result()
        if currently_respawning:
            logger.debug("No-missiles suppressed — respawn screen active")
            self._zero_streak = 0
            return
        if (self._battle_started_ts > 0
                and (time.time() - self._battle_started_ts) < self._abort_grace_s):
            logger.debug(
                "No-missiles suppressed — post-mission-start grace (%.1fs remaining)",
                self._abort_grace_s - (time.time() - self._battle_started_ts),
            )
            self._zero_streak = 0
            return
        if time.time() < self._ignore_until:
            logger.debug("No-missiles suppressed — post-respawn grace (%.1fs remaining)",
                         self._ignore_until - time.time())
            self._zero_streak = 0
            return

        self._zero_streak += 1
        if self._zero_streak < self._consecutive_required:
            logger.debug(
                "No-missiles event awaiting confirmation (%d/%d)",
                self._zero_streak,
                self._consecutive_required,
            )
            return

        self._zero_streak = 0
        if self._bt_owns_eject:
            # ADR 024 3.1b: hand the confirmed verdict to the Eject leaf. The
            # flag is sticky until consumed (the BT ticks later in the same
            # loop iteration) and cleared by any suppression reset above.
            self._missiles_empty_confirmed = True
            return
        self.fire_eject()

    def consume_missiles_empty_confirmed(self) -> bool:
        """Return-and-clear the confirmed no-missiles verdict (ADR 024 3.1b)."""
        confirmed = self._missiles_empty_confirmed
        self._missiles_empty_confirmed = False
        return confirmed

    def fire_eject(self) -> None:
        """Actuate the missiles-empty response: capture event, FSM transition,
        then either dive (eject_and_dive) or pursue (pursue_and_engage,
        HLDD 015) depending on pursuit_mode.enabled.

        One implementation for both callers — the legacy no-missiles path and
        the behavior tree's Eject leaf (ADR 024 3.1b) — and the single
        branch point both strategies share, so there is exactly one place to
        keep them mutually exclusive rather than two independent triggers
        that could race. Both still transition through the same
        GAME_BATTLE_EJECT state; pursue_and_engage is a different behavior
        inside that state, not a different FSM state (HLDD 015 D1).
        """
        self._emit_capture_event("missiles_empty")
        self._analyzer.trigger_event("eject_started")

        def _on_complete():
            if self._analyzer.game_state == GameState.GAME_BATTLE_EJECT:
                self._analyzer.trigger_event("eject_complete")

        if self._ctrl.pursuit_mode_enabled():
            self._ctrl.pursue_and_engage(on_complete=_on_complete)
        else:
            self._ctrl.eject_and_dive(on_complete=_on_complete)

    def _special_weapon_profile(self) -> "dict | None":
        """The jet's own `special_weapon` profile; failing that, the row of the
        ability its glyph names in `special_weapon.abilities`, on any jet (ADR 186;
        refuel and gun cool-down were ADR 173 D2a/D2b)."""
        try:
            jet = self._ctrl.special_weapon_profile()
        except Exception as exc:
            log_suppressed(logger, "special_weapon_profile", exc)
            jet = None
        glyph = None
        if not jet:
            try:
                glyph = self._analyzer.special_weapon_glyph()
            except Exception as exc:
                log_suppressed(logger, "special_weapon_glyph", exc)
                return None
        return resolve_profile(jet, glyph, self._special_weapon_cfg)

    def _low_fuel(self, at: float) -> bool:
        """True once two fuel readings in a row are at or under `at`. Counted per
        reading, not per call: the fuel OCR misreads now and then (92, 2, 75 % on
        2026-11-11 at 15:06:28-31), and one misread must not spend the refuel."""
        try:
            pct, ts = self._analyzer.get_afterburner_fuel_reading()
        except Exception as exc:
            log_suppressed(logger, "afterburner_fuel_reading", exc)
            return False
        if pct is None:
            self._fuel_low_streak = 0
            return False
        if ts != self._fuel_last_ts:
            self._fuel_last_ts = ts
            self._fuel_low_streak = self._fuel_low_streak + 1 if pct <= at else 0
        return self._fuel_low_streak >= 2

    def _fuel_above(self, at: float) -> bool:
        """ADR 203: a fresh afterburner fuel reading above `at`."""
        try:
            pct, _ts = self._analyzer.get_afterburner_fuel_reading()
        except Exception as exc:
            log_suppressed(logger, "afterburner_fuel_reading", exc)
            return False
        return pct is not None and pct > at

    def _special_hold_active(self) -> bool:
        try:
            return bool(self._ctrl.special_hold_active())
        except Exception as exc:
            log_suppressed(logger, "special_hold_active", exc)
            return False

    def _hold_special_weapon(self, ability: str, at: float) -> bool:
        """ADR 203: hold `q` until two fuel readings in a row are at or under `at`
        (operator, 2026-11-24: "held until fuel reports 0%"), or hold_max_s."""
        watch = FuelEmptyWatch(at)
        analyzer = self._analyzer

        def _until():
            pct, ts = analyzer.get_afterburner_fuel_reading()
            return f"fuel {pct}%" if watch.observe(pct, ts) else None

        max_s = self._special_weapon_cfg.get("hold_max_s")
        if max_s is None:
            max_s = schema_default("special_weapon.hold_max_s")
        try:
            return bool(self._ctrl.hold_special_weapon(_until, float(max_s),
                                                       label=f"special_weapon_{ability}"))
        except Exception as exc:
            log_suppressed(logger, "hold_special_weapon", exc)
            return False

    def _hold_special_weapon_for(self, ability: str, hold_s: float) -> bool:
        """ADR 207: hold `q` for `hold_s` seconds (operator, 2026-11-30, the
        Lightning F.53: "should be held down for 4 seconds"). The controller still
        lets go early on takeover, leaving battle, exit or the writers' stop."""
        try:
            return bool(self._ctrl.hold_special_weapon(
                lambda: None, float(hold_s), label=f"special_weapon_{ability}",
                cap_reason=f"held for {float(hold_s):g} s"))
        except Exception as exc:
            log_suppressed(logger, "hold_special_weapon", exc)
            return False

    def _special_weapon_charged(self, at) -> "bool | None":
        """ADR 199: True while the ring has `at` (default 1) or more lit sectors,
        False with fewer, None with no fresh read."""
        try:
            lit = self._analyzer.special_weapon_charge()
        except Exception as exc:
            log_suppressed(logger, "special_weapon_charge", exc)
            return None
        if lit is None:
            return None
        return lit >= (1 if at is None else int(at))

    def _special_weapon_ready(self) -> "bool | None":
        try:
            return self._analyzer.special_weapon_ready()
        except Exception as exc:
            log_suppressed(logger, "special_weapon_ready", exc)
            return None

    def tick_special_weapon(self, incoming_edge: bool = False) -> bool:
        """ADR 173: press the jet's special weapon on its own trigger, only while its
        HUD icon is lit, in battle or in a pursuit, after the post-respawn grace.

        Triggers: `incoming` (the MiG-23's flare burst) fires on a new incoming
        alert; `low_flares` (the J-20's reload, operator 2026-11-02) while the flare
        count reads `flares_at` or fewer; `ready` (the JAS39's cloak) whenever the
        icon is lit. A jet without a `special_weapon` profile, or with the ability
        not unlocked (no icon), gets no press. Returns True when `q` went out."""
        sw = self._special_weapon_profile()
        if not sw:
            return False
        if self._analyzer.game_state not in (GameState.GAME_BATTLE,
                                             GameState.GAME_BATTLE_EJECT):
            return False
        if time.time() < self._ignore_until:
            return False
        trigger = sw.get("trigger")
        if trigger in AIMED_TRIGGERS:
            # ADR 186: aimed on the pursuit's own pictures (Controller), not here.
            return False
        ability = sw.get("ability") or "special_weapon"
        if trigger in HOLD_TRIGGERS and self._special_hold_active():
            # ADR 203/207: `q` is down already; the controller lets it go.
            return False
        key = (ability, trigger)
        presser = self._special_pressers.get(key)
        if presser is None:
            try:
                presser = SpecialWeaponPresser.from_config(trigger, self._special_weapon_cfg)
            except ValueError as exc:
                log_suppressed(logger, "special_weapon_trigger", exc)
                return False
            self._special_pressers[key] = presser
        if trigger == "incoming":
            fired = incoming_edge
        elif trigger == "low_flares":
            flares = self._analyzer.get_ammo_flares()
            at = sw.get("flares_at")
            at = _LOW_FLARES_AT if at is None else int(at)
            fired = flares is not None and flares <= at
        elif trigger == "gun_heat":
            try:
                fired = self._analyzer.gun_hot() is True
            except Exception as exc:
                log_suppressed(logger, "gun_hot", exc)
                fired = False
        elif trigger == "low_fuel":
            at = sw.get("fuel_at")
            if at is None:
                at = self._special_weapon_cfg.get(
                    "refuel_fuel_at", schema_default("special_weapon.refuel_fuel_at"))
            fired = self._low_fuel(float(at))
        elif trigger == "hold_to_empty":
            # ADR 203: only with fuel to spend, read, so the release can see it run out.
            fired = self._fuel_above(float(sw.get("fuel_at") or 0))
        elif trigger == "hold_for":
            # ADR 207: on READY, for the row's own length; a row without one holds nothing.
            fired = sw.get("hold_s") is not None
        else:
            fired = True
        if trigger == "charged":
            # ADR 199: pressed at any charge level, not only a full ring.
            ready = self._special_weapon_charged(sw.get("charge_at"))
        else:
            ready = self._special_weapon_ready()
        skipped = presser.skipped_not_ready
        press = presser.tick(time.time(), ready, fired)
        if presser.skipped_not_ready != skipped:
            logger.info("Special weapon %s: %s trigger with the icon %s; flares only",
                        ability, trigger, "not lit" if ready is False else "unread")
            if self._stats is not None:
                self._stats.on_event("special_weapon_skipped", time.time())
        if not press:
            return False
        logger.info("\033[93m✨ Special weapon %s: trigger %s, icon %s\033[0m",
                    ability, trigger,
                    "charged" if trigger == "charged" else "READY")
        if trigger == "hold_to_empty":
            if not self._hold_special_weapon(ability, float(sw.get("fuel_at") or 0)):
                return False
        elif trigger == "hold_for":
            if not self._hold_special_weapon_for(ability, float(sw["hold_s"])):
                return False
        else:
            self._ctrl.activate_special_weapon()
        try:
            self._analyzer.note_special_weapon_press()
        except Exception as exc:
            log_suppressed(logger, "note_special_weapon_press", exc)
        now = time.time()
        if self._stats is not None:
            self._stats.on_event("special_weapon_used", now)
            if ability == "flare_reload":
                self._stats.on_event("flare_reload", now)
        if ability == "flare_reload":
            self._last_flare_reload_ts = now
        return True

    def tick_auxiliary_feature(self, incoming_edge: bool = False) -> bool:
        """Press the jet's auxiliary feature (`w`) once a life (operator, 2026-11-16:
        the KF-21's drone into defense mode), on whichever comes first:

        - two missile counts in a row read the profile's `missiles_at` or fewer. Two
          reads, not one, because a single misread must not spend it; a read
          counts once, by its sequence number;
        - a new incoming missile alert (`incoming_edge`), when the profile sets
          `on_incoming`.

        In battle or in a pursuit, after the post-respawn grace. Once a life, not on
        every trigger: a resupply brings the count back up, and a second press
        could switch the feature off again. Returns True when the key went out."""
        if self._aux_pressed:
            return False
        try:
            profile = self._ctrl.auxiliary_feature_profile()
        except Exception as exc:
            log_suppressed(logger, "auxiliary_feature_profile", exc)
            return False
        if not profile or profile.get("trigger") != "low_missiles":
            return False
        if self._analyzer.game_state not in (GameState.GAME_BATTLE,
                                             GameState.GAME_BATTLE_EJECT):
            return False
        if time.time() < self._ignore_until:
            self._aux_low_streak = 0
            return False
        at = int(profile.get("missiles_at", 0))
        if incoming_edge:
            if not profile.get("on_incoming"):
                return False
            why = "incoming missile"
        else:
            missiles = self._analyzer.get_ammo_missiles()
            seq = self._analyzer.get_ammo_missiles_read_seq()
            if missiles is None or seq is None or seq == self._aux_last_seq:
                return False
            self._aux_last_seq = seq
            self._aux_low_streak = self._aux_low_streak + 1 if missiles <= at else 0
            if self._aux_low_streak < 2:
                return False
            why = "missiles=%d at or under %d" % (missiles, at)
        self._aux_pressed = True
        logger.info("\033[93m✨ Auxiliary feature: %s, pressing it once this life\033[0m", why)
        self._ctrl.activate_auxiliary_feature()
        return True

    def tick_events(self) -> None:
        """Fire the ammo event handlers whose analyzer events are set."""
        self.tick_special_weapon()
        self.tick_auxiliary_feature()
        if self._analyzer.low_flares_event.is_set():
            self.handle_low_flares()
        if self._analyzer.no_missiles_event.is_set():
            self.handle_no_missiles()


class EnemyPresenceHandler:
    """Disengage when ENEMY_CLOSE_BY has shown no red for the idle window.

    Owns: `enemy_last_seen_ts`. The clock is armed on GAME_BATTLE entry and
    re-armed by the respawn flow — the latter is an explicit `arm()` call from
    the tick loop rather than a shared variable both concerns write
    (ADR 060 Phase 2 rule 2).

    Ordering note: runs after the ammo handlers and before target tracking,
    matching the extracted block's position.
    """

    def __init__(self, analyzer, ctrl, *, disengage_after_s: float = 30.0):
        self._analyzer = analyzer
        self._ctrl = ctrl
        self._disengage_after_s = disengage_after_s
        self._last_seen_ts = 0.0   # 0 = not in battle yet

    def arm(self):
        """Start (or restart) the idle clock — battle entry and post-respawn."""
        self._last_seen_ts = time.time()

    def on_state_change(self, new_state, _prev_state=None):
        if new_state == GameState.GAME_BATTLE:
            self.arm()   # assume enemy present on battle entry

    @property
    def last_seen_ts(self) -> float:
        return self._last_seen_ts

    def tick(self, frame, current_game_state) -> bool:
        if current_game_state != GameState.GAME_BATTLE or self._last_seen_ts <= 0:
            return False
        if self._analyzer.detect_enemy_red(frame):
            self._last_seen_ts = time.time()
        elif (time.time() - self._last_seen_ts >= self._disengage_after_s
                and self._ctrl.is_mission_running()):
            logger.info("\033[93m↩ No enemy in ENEMY_CLOSE_BY for %.0fs — disengaging\033[0m",
                        self._disengage_after_s)
            self._last_seen_ts = time.time()  # reset to avoid re-triggering
            self._ctrl.disengage_roll_right()
        return False


class BoundaryPerceptionHandler:
    """ADR 139 D5: map-boundary detection, respawn-settle suppression,
    median filtering, blind-frame capture, crossing/approach instrumentation,
    and per-turn range/bearing analytics — extracted from
    `BehaviorTreeHandler.tick()`, which had grown to mix this perception
    concern with snapshot assembly, tree ticking, and actuation gating.
    Naming matches the file's `EnemyPresenceHandler`/`UnknownAnomalyRecorder`/
    `HealthDropoutRecorder`/`RespawnHealthStallRecorder` precedent.

    Owned exclusively by one `BehaviorTreeHandler` instance — not a
    general-purpose collaborator, so its private state is reached directly
    by that owner where a property is not worth the indirection (matching
    how `BehaviorTreeHandler` itself is written).
    """

    def __init__(self, analyzer, minimap_cfg=None, stats_tracker=None):
        self._analyzer = analyzer
        # Same seam ADR 070's evade-entry event uses (BehaviorTreeHandler
        # docstring, "the Controller holds no stats tracker") — optional, so
        # every existing test construction (__new__ + hand-set attributes)
        # is unaffected.
        self._stats = stats_tracker
        minimap_cfg = minimap_cfg or {}
        # ADR 028 revision 4 / Design 010 instrumentation.
        self._rtb_active = False
        # True only once OCR has confirmed the CURRENT colour trigger, so
        # 'back inside' is not announced for a crossing never announced.
        self._rtb_confirmed = False
        self._boundary_crossings = 0
        self._boundary_approaches = 0
        self._boundary_near_since = 0.0
        self._rtb_false_positives = 0
        # ADR 106: evidence for the map-clustering question. Capped per session
        # — the folder is gitignored, but a bad night should not write hundreds
        # of 2 MB frames to the operator's disk.
        self._rtb_capture_dir = str(
            minimap_cfg.get("boundary_capture_dir", "test_screenshots/unknown_anomalies"))
        self._rtb_capture_max = int(minimap_cfg.get("boundary_capture_max", 20))
        self._captures: "dict[str, int]" = {}
        self._approach_capture_max = int(
            minimap_cfg.get("boundary_approach_capture_max", 10))
        self._boundary_reading = None
        self._turn_dists = []
        # ADR 125: bearing to the boundary during a turn, for heading change.
        self._turn_bearings = []
        self._respawn_settle_until = 0.0
        self._boundary_respawn_settle_s = float(
            minimap_cfg.get("boundary_respawn_settle_s", 5.0))
        # ADR 113: the last few readings, for the median filter. Bounded by
        # both length and age — a reading either side of a 30 s blind gap tells
        # you nothing about the same approach.
        self._boundary_recent = collections.deque(maxlen=3)
        self._boundary_median_age_s = float(minimap_cfg.get("boundary_median_age_s", 5.0))
        # ADR 117: blind-frame evidence. Off by default in the sense that a cap
        # of 0 disables it — it is a diagnostic, not a permanent cost.
        self._blind_capture_max = int(minimap_cfg.get("blind_capture_max", 40))
        self._blind_capture_interval_s = float(
            minimap_cfg.get("blind_capture_interval_s", 45.0))
        self._blind_capture_next_ts = 0.0
        # ADR 117: frames declined because no minimap was drawn. Counted rather
        # than silently dropped — if this dominates, the capture is being asked
        # for during a screen that has no minimap and the gate above is the bug.
        self._blind_no_minimap_skips = 0
        # ADR 117 D8 (2026-09-20, superseded same day by D9): three real
        # blind captures that session all showed a minimap with terrain but
        # no real boundary line — a raw pixel-count floor was tried first,
        # but visualizing the actual matched pixels (same day) found
        # rocky/dirt terrain trivially clears any pixel-count floor, since
        # terrain hue falls in the same HSV range as the boundary. D9
        # replaced the count with a shape-aware check
        # (Analyzer.get_last_boundary_had_thin_component): terrain is
        # unambiguously too THICK (34.5-50.2 px) to pass, where a real
        # fragmented line is thin (1.4-9.2 px) even when too short to
        # be formally detected.
        self._blind_no_boundary_line_skips = 0
        self._boundary_near_frac = float(minimap_cfg.get("boundary_near_frac", 0.25))
        self._boundary_turn_min_dist = 1.0
        # ~30 s of lead-up at a 1.5 s tick. Bounded: a session must not grow a
        # trace buffer, and only the approach matters, not the whole mission.
        self._boundary_trace = collections.deque(
            maxlen=int(minimap_cfg.get("boundary_trace_ticks", 20)))
        self._session_start = time.time()
        self._instrument_fail_count = 0

    @property
    def reading(self):
        """This tick's filtered boundary reading (dist, forward[, lateral])
        or None — read by `BehaviorTreeHandler._start_boundary_turn`."""
        return self._boundary_reading

    def perceive(self, frame, now, is_respawning) -> tuple:
        """Detect the boundary, suppress a stale post-respawn reading,
        median-filter it, and maybe capture a blind frame. Returns
        `(dist, forward, lateral, near)` for this tick's snapshot — every
        element is None when there is no usable reading right now.

        ADR 107: read BEFORE the snapshot, so the tree acts on THIS frame
        rather than the previous tick's.
        """
        try:
            reading = self._analyzer.detect_map_boundary(frame)
        except Exception as exc:
            log_suppressed(logger, "detect_map_boundary", exc)
            reading = None
        # ADR 117: the RAW verdict, before the respawn settle and the median
        # filter. Only a raw None is detector blindness; a reading that exists
        # and is then suppressed is a decision we already understand, and
        # capturing it as "blind" pollutes the corpus with frames whose answer
        # is already known.
        boundary_raw = reading
        # A respawn SETTLE, not just a respawn gate. The overlay is still on
        # screen after the FSM clears is_respawning — measured 2026-09-04
        #, one tick after respawn=False went away: dist=0.073 fwd=+0.032
        # (bearing 0.44, so the entry gate passed it) with the banner colour
        # trigger firing on the same frame. An aircraft does not respawn 0.07R
        # from the edge, so the reading is false however well-formed it looks.
        if is_respawning:
            self._respawn_settle_until = now + self._boundary_respawn_settle_s
        if reading is not None and (
                is_respawning or now < self._respawn_settle_until):
            # DURING the respawn as well as after it. The first version only
            # suppressed in the elif — it armed the deadline while respawning
            # and let that tick's reading straight through, which is backwards:
            # the respawn screen is the least trustworthy frame there is.
            # Measured 2026-09-04, respawn=True with dist=0.093 on the
            # same tick.
            logger.debug("BOUNDARY: reading suppressed — %s",
                         "respawning" if is_respawning
                         else f"{self._respawn_settle_until - now:.1f}s of settle left")
            reading = None
        self._boundary_reading = self._median_boundary(reading, now)
        # ADR 117: capture what BLINDNESS looks like.
        #
        # Measured 2026-09-04: the detector produced a reading on 514 of 2204
        # ticks — 23%. The crossing had its last reading 14 s
        # earlier. Every frame the corpus holds is one where detection
        # SUCCEEDED, because approach frames are written on a reading, so the
        # failure case has never been looked at.
        #
        # Rate-limited and capped: blindness is the common case, so an
        # unthrottled capture would write thousands of frames and crowd out the
        # evidence that already works.
        # IN BATTLE ONLY. The first 20 frames captured were 11 lobby, loading
        # and post-match screens to 1 usable minimap: outside battle there is no
        # minimap to read, so None is not blindness and the frame is not
        # evidence. Measured on the same session, readability is 56% in
        # GAME_BATTLE against 24% outside it — the 23% figure that motivated
        # this capture was an average across screens with no minimap on them.
        in_battle = getattr(self._analyzer, "game_state", None) == GameState.GAME_BATTLE
        #
        # GAME_BATTLE is not enough on its own. Killcam, transition and
        # cinematic frames are in battle with no HUD drawn, and 11 of the 40
        # blind frames captured on 2026-09-05 were exactly that — 27.5% of the
        # budget spent on frames that cannot answer the question. The timer is
        # NOT advanced when a frame is skipped, so the next tick that does have
        # a minimap is captured rather than waiting out another interval.
        self.maybe_capture_blind(frame, now, boundary_raw, in_battle, is_respawning)
        # ADR 122: readings are (dist, forward, lateral). Tolerate a 2-tuple so
        # a stub or an older recording does not crash the tick — lateral is
        # then None and the turn falls back to its fixed direction.
        if self._boundary_reading:
            dist = self._boundary_reading[0]
            forward = self._boundary_reading[1]
            lateral = (self._boundary_reading[2]
                      if len(self._boundary_reading) > 2 else None)
        else:
            dist = forward = lateral = None
        # ADR 120: the nearest reading still in the median window. The turn's
        # RELEASE reads this, so a filtered value cannot claim the aircraft is
        # clear while a recent reading says it is at the edge.
        near = dist
        if self._boundary_recent:
            recent_min = min(r[0] for _, r in self._boundary_recent)
            if near is None or recent_min < near:
                near = recent_min
        return dist, forward, lateral, near

    def _median_boundary(self, reading, now):
        """Median-of-3 over recent boundary readings. ADR 113.

        A single tick is not evidence. Measured over 636 readings on
        2026-09-04: 16% of consecutive ticks moved more than 0.15R and 3% moved
        more than 0.40R. At the 1179-1455 KPH in those traces a 0.40R step is
        not reachable at any plausible minimap scale, so that tail is the
        detector changing its mind, not the aircraft moving. BoundaryTurn
        consumed those raw, which is how its release logged
        "0.50R -> 0.57R (closest 0.05R, receded)" ten seconds before a
        confirmed crossing.

        Takes the median of the last three by DISTANCE and returns that
        reading's own pair, so dist and fwd stay consistent — averaging them
        independently would synthesise a bearing no frame reported. On the same
        data this cuts jumps over 0.15R from 16% to 6% and over 0.40R from 3%
        to 1%, while the median tick-to-tick move drops 0.042R to 0.015R.

        With fewer than three fresh readings it returns the raw one rather than
        going blind. That is the pre-ADR-113 behaviour, so this is never worse
        than it was; it just is not better for the 23% of ticks after a gap.
        """
        if reading is not None:
            self._boundary_recent.append((now, reading))
        while (self._boundary_recent
               and now - self._boundary_recent[0][0] > self._boundary_median_age_s):
            self._boundary_recent.popleft()
        if reading is None or len(self._boundary_recent) < 3:
            return reading
        last3 = [r for _, r in self._boundary_recent]
        filtered = sorted(last3, key=lambda r: r[0])[1]
        if filtered is not reading:
            logger.debug("BOUNDARY: median-of-3 %.3f -> %.3f",
                         reading[0], filtered[0])
        return filtered

    def instrument_boundary(self, frame, now, snap=None, selection=None,
                            had_secondary_weapon_active=False):
        """Count map-boundary approaches and crossings. Design 010.

        INSTRUMENTATION ONLY — nothing steers on this. It exists because the
        question "did the navigator change reduce boundary crossings?" is
        currently unanswerable: there is no detector, so no soak of any length
        can measure the outcome. Counting them is the prerequisite for tuning
        anything, including whether a guard is needed at all.
        """
        try:
            # The banner only means anything while the aircraft is flying.
            # Live 2026-08-30: the colour test fired one tick after an
            # eject, on the fireball — bright red, centre screen, exactly where
            # the banner sits. EJECTED's dark plate does not match, but the
            # explosion does. Gate on actually being in battle and not ejecting
            # rather than chase a threshold the fireball would eventually beat.
            flying = (snap is not None
                      and snap.game_state == GameState.GAME_BATTLE
                      and selection not in (TACTIC_EJECT, TACTIC_RESPAWN_WAIT)
                      and not snap.is_respawning)
            crossed = self._analyzer.detect_return_to_battle(frame) if flying else False
            # ADR 107: already read for the snapshot this tick.
            reading = getattr(self, "_boundary_reading", None)
            if reading is None and snap is None:
                reading = self._analyzer.detect_map_boundary(frame)

            # Every tick goes into the buffer, crossing or not. The buffer is
            # the point: a crossing logged on its own says it happened, not why.
            self._boundary_trace.append({
                "t": round(now - self._session_start, 1),
                "dist": None if reading is None else round(reading[0], 3),
                "fwd": None if reading is None else round(reading[1], 3),
                "tactic": selection,
                "rings": None if snap is None else
                         [snap.ring_short, snap.ring_mid, snap.ring_long],
                "friendly": None if snap is None else snap.friendly_contacts,
                "alt": None if snap is None or snap.altitude is None
                       else round(snap.altitude),
                "alt_rate": None if snap is None or snap.altitude_rate is None
                            else round(snap.altitude_rate, 1),
                "outside": crossed,
            })

            if crossed and not self._rtb_active:
                # Announce NOTHING yet. The colour test is a trigger, not a
                # verdict: measured 2026-09-01, 6 triggers in 84 minutes and only
                # 1 survived OCR. Counting and warning here produced five
                # WARNING/retraction pairs that each read as a real excursion,
                # and — because the count was decremented back — every one of
                # them announced itself as "crossing 1 this session". The count
                # and the warning now live where the arbiter is.
                logger.debug("BOUNDARY: colour trigger — awaiting OCR verdict")
                # The trace is dumped only once OCR CONFIRMS the crossing.
                # Measured 2026-08-30: 26 colour triggers in 26 minutes, all 26
                # retracted, and the false positives reach red_frac 0.773 —
                # REDDER than the real banner at 0.390 — so no threshold
                # separates them. Explosions simply fill the region. Dumping 20
                # records per trigger would put ~180 unnecessary multi-KB
                # WARNING lines into a three-hour soak.
                pending = list(self._boundary_trace)
                # Captured HERE, on the main tick thread, from THIS tick's
                # snap — not read fresh inside _on_rtb_confirmed, which runs
                # later on an OCR pool thread and would see whatever the
                # background ammo-OCR happens to have written by then
                # (possibly after a respawn cleared it), not the count at
                # the moment of the actual crossing.
                _missiles = None if snap is None else snap.missiles
                self._analyzer.confirm_return_to_battle_async(
                    frame,
                    # _f/_m/_hs bind THIS frame/missile-count/secondary-
                    # weapon-flag rather than whatever the names refer to
                    # when the pool thread eventually runs the callback.
                    lambda ok, text, _f=frame, _m=_missiles, _hs=had_secondary_weapon_active:
                        self._on_rtb_confirmed(ok, text, pending, _f, _m, _hs))
            elif not crossed and self._rtb_active:
                if self._rtb_confirmed:
                    logger.info("🗺  MAP BOUNDARY: back inside")
                else:
                    logger.debug("BOUNDARY: colour trigger cleared (unconfirmed)")
                self._rtb_confirmed = False
            self._rtb_active = crossed

            if reading is None:
                self._boundary_near_since = 0.0
                logger.debug("BOUNDARY: no reading")
                return
            # ADR 127: index, do not unpack. ADR 122 widened the reading to
            # (dist, forward, lateral) and this line kept destructuring two,
            # so every readable tick raised ValueError into the broad handler
            # below — 1880 times in one session — and the instrumentation was
            # silently dead for 8.5 hours of soak.
            dist, forward = reading[0], reading[1]
            # Per-tick at DEBUG so the thresholds can be calibrated from the
            # distribution rather than only from the ticks that happen to
            # precede a crossing.
            logger.debug("BOUNDARY: dist=%.3f fwd=%+.3f", dist, forward)
            near = forward > 0 and dist <= self._boundary_near_frac
            if near and not self._boundary_near_since:
                self._boundary_near_since = now
                self._boundary_approaches += 1
                logger.info(
                    "🗺  MAP BOUNDARY: ahead at %.2fR (approach %d this session)",
                    dist, self._boundary_approaches)
                # ADR 108: capture the APPROACH, not only the crossing. Every
                # frame in the corpus so far was taken at the moment of a
                # crossing, so all of them show the line at the centre — which
                # says nothing about whether it is tracked at the 0.3-0.5R range
                # where a turn would have to act. One frame per approach, capped
                # with the crossing captures, named so the two are separable.
                self._capture_boundary_frame(
                    frame, "approach", str(self._boundary_approaches))
            elif not near:
                self._boundary_near_since = 0.0
        except Exception as e:
            # ADR 127: the FIRST failure is loud. A per-tick path that swallows
            # at DEBUG turns a total outage into silence: approach counting,
            # approach frames and the boundary trace were all dead and the only
            # symptom was that a DEBUG line stopped appearing. Repeats stay at
            # DEBUG so a persistent fault cannot flood the log.
            self._instrument_fail_count = getattr(
                self, "_instrument_fail_count", 0) + 1
            if self._instrument_fail_count == 1:
                logger.error(
                    "\033[91mBOUNDARY INSTRUMENTATION FAILED (first "
                    "occurrence, further ones at DEBUG): %s: %s\033[0m",
                    type(e).__name__, e)
            else:
                logger.debug("Boundary instrumentation failed: %s", e)

    def maybe_capture_blind(self, frame, now, boundary_raw,
                            in_battle, is_respawning) -> bool:
        """Capture a frame the detector read nothing on (ADR 117). True if saved.

        Extracted from the tick body so the gate below is reachable by a test.
        It was inline, and the no-minimap case it now handles is exactly the
        kind of condition that inline code hides.
        """
        if (boundary_raw is not None
                or not in_battle
                or is_respawning
                or now < self._blind_capture_next_ts):
            return False
        if not self._analyzer.minimap_present(frame):
            # NOT a timer advance: a killcam frame must not spend the interval
            # that the next real minimap needs. Counted so a run dominated by
            # skips is visible rather than looking like a quiet session.
            self._blind_no_minimap_skips += 1
            if (self._blind_no_minimap_skips in (1, 10, 100)
                    or self._blind_no_minimap_skips % 500 == 0):
                logger.debug("MAP BOUNDARY: blind capture skipped — no minimap "
                             "drawn (%d so far)", self._blind_no_minimap_skips)
            return False
        # ADR 117 D9: a minimap is present but nothing on it is thin enough
        # to plausibly be a boundary line — genuinely no line on screen (the
        # aircraft isn't near an edge, or only thick terrain shares the
        # boundary hue), not a detector miss. Same not-a-timer-advance
        # reasoning as the no-minimap skip above: this is the common case,
        # and must not spend the interval a genuine fragmented-line miss
        # would need.
        if not self._analyzer.get_last_boundary_had_thin_component():
            self._blind_no_boundary_line_skips += 1
            if (self._blind_no_boundary_line_skips in (1, 10, 100)
                    or self._blind_no_boundary_line_skips % 500 == 0):
                logger.debug(
                    "MAP BOUNDARY: blind capture skipped — no boundary line "
                    "(%d so far)", self._blind_no_boundary_line_skips)
            return False
        self._blind_capture_next_ts = now + self._blind_capture_interval_s
        self._capture_boundary_frame(
            frame, "blind", f"{self._captures.get('blind', 0) + 1}")
        return True

    def _capture_boundary_frame(self, frame, kind: str, seq: str) -> None:
        """Write one boundary frame (ADR 106 crossings, ADR 108 approaches).

        Shares the cap with the crossing captures deliberately: the disk budget
        is for boundary evidence as a whole, and approaches outnumber crossings
        roughly eight to one, so an uncapped approach stream would crowd out the
        rarer and more valuable frames.

        Never raises: it runs on the tick path and on an OCR pool thread, and
        losing evidence must not cost anything else.
        """
        # SEPARATE budgets per kind, not one shared counter. ADR 108 D4 argued
        # for a shared cap "because approaches outnumber crossings roughly eight
        # to one and would otherwise crowd out the rarer frames" — and then used
        # a single FIFO counter, which hands priority to whichever event arrives
        # first, i.e. the frequent one. Measured 2026-09-04: 18 approach frames
        # saved, 0 crossing frames, 125 suppressed, across a session with six
        # confirmed crossings. Not one of the frames the map question needs.
        cap = (self._rtb_capture_max if kind == "rtb"
               else self._blind_capture_max if kind == "blind"
               else self._approach_capture_max)
        if frame is None or cap <= 0:
            return
        if self._captures.get(kind, 0) >= cap:
            logger.debug("MAP BOUNDARY: %s capture cap (%d) reached this session",
                         kind, cap)
            return
        try:
            import cv2
            from datetime import datetime
            from pathlib import Path
            out_dir = Path(self._rtb_capture_dir)
            if not capture_budget.admit(out_dir, "Map boundary capture"):
                return
            out_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = out_dir / f"{kind}_{stamp}_{seq}.png"
            if not cv2.imwrite(str(path), frame):
                logger.warning("MAP BOUNDARY: screenshot write failed: %s", path)
                return
            self._captures[kind] = self._captures.get(kind, 0) + 1
            logger.info("🗺  MAP BOUNDARY: %s frame saved to %s", kind, path)
        except Exception as e:
            logger.warning("MAP BOUNDARY: screenshot capture failed: %s: %s",
                           type(e).__name__, e)

    def _capture_rtb_frame(self, frame) -> None:
        """Save the frame behind a CONFIRMED crossing (ADR 106).

        The WHOLE frame, not the minimap crop: the question is whether crossings
        cluster on particular maps, and a map is identifiable from its terrain
        and the scoreboard, not from a 320 px disc.

        Confirmed only — the colour trigger runs at 94% false positives, so
        capturing on it would bury the frames that matter.
        """
        self._capture_boundary_frame(frame, "rtb",
                                     f"crossing{self._boundary_crossings}")

    def _on_rtb_confirmed(self, detected, text, trace=None, frame=None,
                          missiles=None, had_secondary_weapon_active=False):
        """OCR verdict on the banner. The colour test is the cheap trigger; this
        is the arbiter of the COUNT, so a false positive does not silently
        inflate the crossings figure the tuning depends on.

        Never raises — it runs on an OCR pool thread, where an exception would
        be swallowed anyway.
        """
        try:
            if detected:
                self._boundary_crossings += 1
                self._rtb_confirmed = True
                logger.warning(
                    "\033[93m🗺  MAP BOUNDARY: crossed — RETURN TO BATTLE "
                    "(confirmed crossing %d this session, banner %r)\033[0m",
                    self._boundary_crossings, text)
                if trace:
                    logger.warning(
                        "🗺  MAP BOUNDARY trace (last %d ticks before the "
                        "crossing): %s", len(trace), json.dumps(trace))
                self._capture_rtb_frame(frame)
                # Operator directive: track how many of these crossings
                # happen with primary missiles still aboard — same "still
                # armed, not an ammo-exhaustion story" shape as
                # crash_with_missiles (RespawnHandler.tick_detect above).
                # `missiles is None` (OCR never resolved that tick) counts
                # the same as `> 0`, matching crash_with_missiles' own
                # treatment of an unknown read as not-empty. But
                # `had_secondary_weapon_active` is a HARD exclusion, not
                # folded into the missiles value: once ADR 136 heatdive has
                # switched weapons, AMMO_MISSILE reads the secondary
                # (heatseeker) rack, not the primary one
                # (Controller.is_secondary_weapon_active's own docstring) —
                # a known-wrong reading, not an unknown one, so it must not
                # fall through to the "unknown counts as armed" rule above.
                if (self._stats is not None
                        and not had_secondary_weapon_active
                        and (missiles is None or missiles > 0)):
                    try:
                        self._stats.on_event(
                            "return_to_battle_with_missiles", time.time())
                    except Exception:
                        logger.debug(
                            "stats.on_event(return_to_battle_with_missiles) "
                            "failed", exc_info=True)
                return
            # Nothing to retract any more — the count was never incremented.
            self._rtb_false_positives += 1
            logger.info(
                "🗺  MAP BOUNDARY: colour trigger not confirmed (read %r) — "
                "%d confirmed crossing(s), %d unconfirmed trigger(s) this session",
                text, self._boundary_crossings, self._rtb_false_positives)
        except Exception:
            pass

    def record_turn_tick(self, selection, dist, forward, lateral) -> None:
        """ADR 107/125: per-tick boundary-turn range/bearing tracking, logged
        once the turn ends (selection moves away from BoundaryTurn).

        Called AFTER the tree's selection, so each buffered record and this
        summary carry the tactic actually chosen on the way out.
        """
        # ADR 107: the condition is the closed loop, so the actuation must end
        # when the selection does. Without this the thread runs to its own cap
        # regardless — measured 2026-09-03, every turn burning the full 12 s and
        # restarting, four back to back on one approach.
        if selection == TACTIC_BOUNDARY_TURN:
            if dist is not None:
                self._turn_dists.append(dist)
                # ADR 125: the BEARING to the boundary, which is the thing a
                # turn is supposed to change and the one thing nothing measures.
                # The attitude sampler reports PITCH (derived from altitude
                # rate); range says where the aircraft ended up. Neither answers
                # "did the aircraft rotate", and two hypotheses have already
                # been disproved for want of it.
                #
                # The minimap is heading-up, so the bearing to a fixed boundary
                # point rotates with the aircraft. atan2(lateral, forward) is
                # therefore a heading-change proxy that needs no new sensor.
                if lateral is not None and forward is not None:
                    self._turn_bearings.append(
                        math.degrees(math.atan2(lateral, forward)))
            return
        if not self._turn_dists:
            return
        # ADR 107 V9: the RANGE half of the same question the controller's
        # attitude summary answers. Logged on every turn, not only on the
        # crossings — the ~60 turns a session that do NOT end in a crossing
        # are where the evidence is, and until now none of them left a trace.
        _d = self._turn_dists
        logger.info(
            "🗺  BOUNDARY TURN range: %.2fR → %.2fR (closest %.2fR, "
            "%d ticks, %s)", _d[0], _d[-1], min(_d), len(_d),
            "receded" if _d[-1] > min(_d) + 1e-9 else "never receded")
        _brg = self._turn_bearings
        if len(_brg) >= 2:
            # Unwrapped, so a turn through the +/-180 seam is not read as a
            # 350-degree swing in the opposite direction.
            total = 0.0
            for a, b in zip(_brg, _brg[1:], strict=False):
                d = (b - a + 180.0) % 360.0 - 180.0
                total += d
            logger.info(
                "🗺  BOUNDARY TURN bearing: %+.0f deg → %+.0f deg "
                "(net %+.0f deg, path %.0f deg, %d samples)",
                _brg[0], _brg[-1], total,
                sum(abs((b - a + 180.0) % 360.0 - 180.0)
                    for a, b in zip(_brg, _brg[1:], strict=False)), len(_brg))
        else:
            logger.info("🗺  BOUNDARY TURN bearing: n/a (%d samples)",
                        len(_brg))
        self._turn_dists = []
        self._turn_bearings = []


class BehaviorTreeHandler:
    """ADR 024 Phase 3 behavior tree: tactic selection + 3.1a geometry cutover.

    mode: off | shadow | active.
    - **shadow**: build one frozen AnalyzerSnapshot per tick, tick the
      selector, log the selected tactic — actuate nothing.
    - **active**: same, plus an Engage selection actuates ring-engage
      geometry (Design 003 / ADR 028, FR-005) through the mission-agnostic
      EngageNavigator: steer via orient_nose_to_target with coarse gains,
      orbit via the open-loop roll cadence. This absorbs the retired
      EngageNavHandler; one minimap scan per tick serves both the snapshot
      and the actuation. With an ammo handler wired (3.1b), the Eject leaf
      actuates via AmmoEventsHandler.fire_eject on the DEBOUNCED
      missiles_empty_confirmed verdict — never the raw zero read (the
      2026-08-08 shadow-session gate) — and the Disengage leaf fires
      disengage_roll_right with legacy fire-once-and-reset semantics.
      Evade stays selection-only: threshold unset, no Controller tactic.

    Arbitration with target tracking is unchanged: steer intents share
    orient_nose_to_target's single cooldown timestamp, so the fine tracking
    loop wins whenever both want the roll axis.

    Owns: the tree, the snapshot writer, the minimap-based `enemy_absent`
    clock (ring-occupancy replacement for the legacy ENEMY_CLOSE_BY timer),
    the EngageNavigator, and the orbit cadence timer.
    """

    def __init__(self, analyzer, ctrl, bt_cfg, j20_cfg=None, minimap_cfg=None,
                 ammo_events=None, stats_tracker=None, jet_profile_cfg=None,
                 trace_writer=None):
        self._analyzer = analyzer
        self._ctrl = ctrl
        # Design 012: optional BtTraceWriter, recording the same
        # selection-change edge the BT[...] log line and DEBUG status dump
        # already fire on. None when --record-session was not passed.
        self._trace_writer = trace_writer
        self._mode = str(bt_cfg.get("mode", "off")).lower()
        # Design 011 (ACS Mode) step 1: read once at startup, not per tick —
        # the airframe does not change mid-session. Unknown/missing active
        # profile defaults to has_padlock: true, the safe default matching
        # every profile actually shipped today.
        _jp = jet_profile_cfg or {}
        _active_profile = str(_jp.get("active", "j20"))
        _profiles = _jp.get("profiles", {}) or {}
        self._has_padlock = bool(
            (_profiles.get(_active_profile, {}) or {}).get("has_padlock", True))
        self._enemy_last_seen_ts = 0.0
        # ADR 028 revision 4 / Design 010 instrumentation.
        self._friendly_components = None
        # ADR 139 D5: boundary detection, respawn-settle suppression, median
        # filtering, blind-frame capture, and crossing/approach/turn
        # instrumentation all live on this collaborator now — see
        # BoundaryPerceptionHandler above.
        self._boundary = BoundaryPerceptionHandler(
            analyzer, minimap_cfg, stats_tracker=stats_tracker)
        self._last_selection = "none"
        self._ammo_events = ammo_events
        # Design 017: re-arms flown by hand, confirmed live (_watch_hand_rearm). The line
        # tells scripts/airspace-record.py this log's hand re-arms are its own lines, so it
        # replays the tick lines only for logs written before the watch.
        self._hand_rearms = HandRearmWatch()
        logger.info("RESUPPLY: hand re-arm watch on (GAME_BATTLE_MANUAL, rack by weapon name)")
        # ADR 070: the evade entry event is emitted from the actuator wrapper —
        # the Controller holds no stats tracker, so this is the only seam.
        self._stats = stats_tracker
        j20_cfg = j20_cfg or {}
        self._dry_run = bool(j20_cfg.get("attack_mode_dry_run", False))
        self._nav = EngageNavigator(j20_cfg, minimap_cfg)
        self._ctl_cfg = {
            "deadband": self._nav.deadband_norm,
            "kp": float(j20_cfg.get("coarse_kp", 0.5)),
            "min_hold_sec": float(j20_cfg.get("coarse_min_hold_s", 0.15)),
            "max_hold_sec": float(j20_cfg.get("coarse_max_hold_s", 0.6)),
            "cooldown_sec": float(j20_cfg.get("coarse_cooldown_s", 2.0)),
        }
        self._orbit_hold_s = float(j20_cfg.get("orbit_roll_hold_s", 0.3))
        self._orbit_interval_s = float(j20_cfg.get("orbit_roll_interval_s", 2.0))
        self._last_orbit_roll_ts = 0.0
        self._last_nav_mode = self._nav.mode
        # HLDD 015 normal-battle priority shadow: the last roll the minimap
        # navigation commanded ({ts, kind, dir, err, mode}), read and cleared by
        # TrackingHudHandler later in the same tick.
        self.last_nav_roll: "dict | None" = None
        # HLDD 013 Phase 1: TACTIC_ATTACK_SUPPORT's fallback roll — own tuning,
        # not self._ctl_cfg, since that dict is EngageNavigator's combat gain
        # and splatting it here would silently ignore these config keys.
        attack_support_cfg = bt_cfg.get("attack_support", {}) or {}
        self._seek_center_enabled = bool(
            attack_support_cfg.get("seek_center_enabled", False))
        self._seek_center_trigger_frac = float(
            attack_support_cfg.get("seek_center_trigger_frac", 0.55))
        self._seek_center_cfg = {
            "deadband": float(
                attack_support_cfg.get("seek_center_deadzone_deg", 15.0)) / 90.0,
            "kp": float(attack_support_cfg.get("seek_center_kp", 0.3)),
            "min_hold_sec": float(
                attack_support_cfg.get("seek_center_min_hold_s", 0.15)),
            "max_hold_sec": float(
                attack_support_cfg.get("seek_center_max_hold_s", 0.6)),
            "cooldown_sec": float(
                attack_support_cfg.get("seek_center_cooldown_s", 2.0)),
        }
        # Rear-sector commit state (HLDD 013 Actuation): its own instance,
        # copied from EngageNavigator._steer_intent's mechanism rather than
        # shared with self._nav's, so an unrelated mode switch on one cannot
        # reset the other.
        self._seek_center_committed_sign: "float | None" = None
        self._seek_center_shadow_count = 0
        # ADR 073 Phase 3.2a: while the Climb leaf is disabled it stays OUT of
        # the selector (a selection-only leaf would pre-empt Engage actuation —
        # not shadow). Instead an independent instance of the same condition is
        # evaluated against the same frozen snapshot and transitions are
        # logged as would-select evidence.
        climb_cfg = bt_cfg.get("climb", {}) or {}
        self._climb_shadow = None
        self._climb_emergency_fn = None
        self._climb_hard_emergency_fn = None
        self._climb_last_hard_emergency_ts_fn = None
        self._climb_emergency_update_fn = None
        self._climb_terrain_ahead_fn = None
        self._climb_pullout_lowest_fn = None
        self._climb_pullout_fresh_fn = None
        self._terrain_ahead_prev = False
        # HLDD 001 Phase 1: evidence capture on the FALSE->TRUE edge of the
        # terrain-ahead trigger, same shape as _capture_crash_frame — cap-
        # gated rather than a separate enabled flag, since capture is a
        # no-op anyway whenever terrain_avoidance.enabled is false (the
        # trigger itself never flips terrain_ahead_active in that case).
        # Live trial 2026-09-16: a 20-frame budget with no cooldown emptied
        # in 42 minutes, then a single ~5-minute dogfight (banked/rolling
        # near real terrain, re-triggering the edge every 10-25s as cloud
        # and attitude fluctuated) burned most of what was left — a session
        # can now run 6+ hours. capture_cooldown_s bounds how often ONE
        # episode can spend the budget; capture_max is raised alongside it
        # so a long session still has budget left for a LATER, different
        # occurrence instead of exhausting on the first cluster.
        _terrain_capture_cfg = climb_cfg.get("terrain_avoidance", {}) or {}
        self._terrain_capture_max = int(_terrain_capture_cfg.get("capture_max", 40))
        self._terrain_capture_cooldown_s = float(
            _terrain_capture_cfg.get("capture_cooldown_s", 20.0))
        self._terrain_last_capture_ts = 0.0
        self._terrain_capture_dir = str(
            _terrain_capture_cfg.get("capture_dir", "test_screenshots/terrain_ahead"))
        self._terrain_captures = 0
        # HLDD 001 Phase 1 overlay: the live HUD shows this trigger's reading.
        # Wired late by set_hud_renderer(); None means no HUD.
        self._hud = None
        # HLDD 001 Phase 2 (shadow): the looming measurement and the grab it
        # needs for its second frame. Both None until set_terrain_loom().
        self._loom = None
        self._warning_agreement = None
        self._loom_grab_fn = None
        self._shapes = None
        # Design 020 Phase 4: None until set_terrain_service(). ADR 174: the round
        # edge for its per-round arm, and the mission stats' intake for the tag.
        self._terrain = None
        self._terrain_round_note = None
        self._terrain_in_battle = False
        self._escape = None              # ADR 214: set_terrain_escape
        self._golden = None              # Design 017 phase 5b (shadow): set_golden_paths
        self._golden_follower = None     # ADR 205: set_golden_follower
        self._golden_follow_pending = None   # this tick's fix for the follower, stepped in tick
        self._terrain_turn_side = None
        self._terrain_hud_cfg = (
            bool(_terrain_capture_cfg.get("enabled", False)),
            float(_terrain_capture_cfg.get("sky_min_frac", 0.55)),
            bool(_terrain_capture_cfg.get("shadow", True)),
        )
        self._climb_shadow_active = False
        self._climb_shadow_since = 0.0
        self._climb_band = (climb_cfg.get("enter_below_alt"),
                            climb_cfg.get("exit_above_alt"))
        self._climb_confirm = int(climb_cfg.get("confirm_reads", 1))
        # ADR 075: armed altitude-sustain band and the evade fuel reserve. The
        # start_fn wrapper picks the sustain target when the aircraft is above
        # the emergency band — the leaf is shared, the targets are not.
        _sustain_cfg = climb_cfg.get("sustain", {}) or {}
        self._sustain_enabled = bool(_sustain_cfg.get("enabled", False))
        self._sustain_exit_alt = _sustain_cfg.get("exit_above_alt")
        self._sustain_max_s = float(_sustain_cfg.get("max_climb_s", 90.0))
        self._climb_fuel_reserve = float(climb_cfg.get("fuel_reserve_pct", 0.0))
        # ADR 083 d1/d2: predictive exit lead, sustain climbs only.
        self._climb_exit_lead_s = float(climb_cfg.get("exit_lead_s", 0.0))
        self._last_altitude: "float | None" = None
        if not climb_tactic_enabled(bt_cfg):
            self._climb_shadow = make_climb_condition(
                *self._climb_band, confirm_reads=self._climb_confirm)
        if self.enabled:
            # ADR 024 3.1b: in active mode with an ammo handler wired, the
            # Eject and Disengage leaves actuate their Controller tactics.
            actuators = {}
            if self.active and ammo_events is not None:
                actuators.update({
                    # HLDD 015: is_running must cover whichever strategy
                    # fire_eject actually started — ctrl.is_ejecting alone
                    # would read as "not running" for the whole duration of
                    # a pursue_and_engage encounter (a separate flag), which
                    # would let the tree re-invoke fire_eject every tick
                    # instead of recognizing the leaf as already active.
                    TACTIC_EJECT: (ammo_events.fire_eject,
                                   lambda: ctrl.is_ejecting() or ctrl.is_pursuing()),
                    TACTIC_DISENGAGE: (self._start_disengage,
                                       ctrl.is_disengage_running),
                })
            # ADR 070: MissileEvade actuates when active and enabled; disabled
            # leaves the leaf selection-only (the shadow pattern), so agreement
            # can be checked against the flare-burst log before keys are pressed.
            me_cfg = bt_cfg.get("missile_evade", {}) or {}
            if self.active and bool(me_cfg.get("enabled", False)):
                actuators[TACTIC_MISSILE_EVADE] = (self._start_missile_evade,
                                                   ctrl.is_missile_evading)
            # ADR 073 3.2b / ADR 139 D2: Climb actuates when active and
            # enabled — the leaf is only inserted in that case (see
            # `climb_tactic_enabled` / `_build_climb_slot` in
            # behavior_tree.py, the single shared predicate), so there is no
            # in-tree selection-only variant to wire.
            if self.active and climb_tactic_enabled(bt_cfg):
                actuators[TACTIC_CLIMB] = (self._start_climb, ctrl.is_climbing,
                                          self._update_climb)
            # ADR 107 / ADR 139 D2: BoundaryTurn actuates when active and
            # configured. Like Climb the leaf is only built when configured
            # (`boundary_tactic_enabled` / `_build_boundary_slot`), so there
            # is no selection-only variant to wire.
            if self.active and boundary_tactic_enabled(bt_cfg):
                actuators[TACTIC_BOUNDARY_TURN] = (self._start_boundary_turn,
                                                   ctrl.is_boundary_turning)
            # ADR 174 revised: the terrain service's turn flies the same bank-and-pull.
            # Selected only while the service supplies a side (map arm, live runs).
            if self.active:
                actuators[TACTIC_TERRAIN_TURN] = (self._start_terrain_turn,
                                                  ctrl.is_boundary_turning)
            # ADR 147: the mission in play's own altitude doctrine (mission_acs
            # levels off at 3000 m, below the tree's floor). getattr so a
            # controller-less handler (mode off, tests) simply has none.
            # ADR 171: BoundaryTurn sooner at speed (_boundary_speed_scale).
            _bcfg = bt_cfg.get("boundary", {}) or {}
            self._boundary_speed_ref = float(_bcfg.get("speed_ref_kph") or 0.0)
            self._boundary_speed_max = float(_bcfg.get("max_speed_scale") or 1.0)
            self._boundary_scale_last = 1.0
            self._tree = build_tree(
                bt_cfg, actuators=actuators or None,
                regroup_enabled=bool((minimap_cfg or {}).get("regroup_enabled", False)),
                alt_floor_override_fn=getattr(ctrl, "altitude_floor_override_m", None),
                sustain_suppressed_fn=getattr(ctrl, "sustain_climb_suppressed", None),
                boundary_scale_fn=(self._boundary_speed_scale
                                   if self._boundary_speed_ref > 0 else None))
            self._writer = make_snapshot_writer()
            self._climb_emergency_fn = getattr(self._tree, "climb_emergency_fn", None)
            self._climb_hard_emergency_fn = getattr(
                self._tree, "climb_hard_emergency_fn", None)
            self._climb_last_hard_emergency_ts_fn = getattr(
                self._tree, "climb_last_hard_emergency_ts_fn", None)
            self._climb_emergency_update_fn = getattr(
                self._tree, "climb_emergency_update_fn", None)
            self._climb_terrain_ahead_fn = getattr(
                self._tree, "climb_terrain_ahead_fn", None)
            self._climb_pullout_lowest_fn = getattr(
                self._tree, "climb_pullout_lowest_fn", None)
            self._climb_pullout_fresh_fn = getattr(
                self._tree, "climb_pullout_fresh_fn", None)

    def set_hud_renderer(self, hud_renderer) -> None:
        """Wire in the HudRenderer so live_hud.png shows the terrain reading.

        HLDD 001 Phase 1, "Overlay". Late-bound like Controller's own
        set_hud_renderer: main builds the renderer before this handler. The
        overlay stays off when the trigger is disabled or the crop is absent.
        """
        self._hud = hud_renderer
        enabled, sky_min_frac, shadow = self._terrain_hud_cfg
        crops = getattr(self._analyzer, "crops", None) or {}
        if hud_renderer is None or not enabled or "TERRAIN_FORWARD" not in crops:
            return
        hud_renderer.set_terrain_source(
            self._analyzer.terrain_sky_mask, crops["TERRAIN_FORWARD"],
            sky_min_frac, shadow)

    def set_warning_agreement(self, agreement) -> None:
        """Code Review 019 cycle 25: the tracker LOOM and SHAPE switching on
        are noted in, and whose verdict rides on the snapshot."""
        self._warning_agreement = agreement

    def set_terrain_service(self, service, round_note=None) -> None:
        """Design 020 Phase 4: the terrain service, logged each battle tick. ADR 174:
        `round_note` (the mission stats' event intake) tags each round's arm."""
        self._terrain = service if service is not None and service.enabled else None
        self._terrain_round_note = round_note
        self._terrain_in_battle = False

    def set_terrain_escape(self, escape) -> None:
        """ADR 214: the known-air way out, drawn per round at the terrain service's round edge.
        Live only, as the terrain service is."""
        self._escape = escape if escape is not None and escape.enabled else None

    def set_golden_paths(self, golden) -> None:
        """Design 017 phase 5b (shadow): the golden paths, logged as GOLDENPATH: on the ticks of
        a resupply run that have a terrain fix. Live only, as the terrain service is."""
        self._golden = golden if golden is not None and golden.enabled else None

    def set_golden_follower(self, follower) -> None:
        """ADR 205: the follower, deciding on each resupply-run fix in the rounds its trial draws.
        Live only, with the golden paths."""
        self._golden_follower = follower

    def _observe_golden(self, map_name: str, reading, altitude, heading=None) -> None:
        """Feed the fix to the golden paths' track; during a resupply run, log the ring headed
        for and the best path into it, and queue the fix for the follower (ADR 205), which
        `tick` steps once this tick's padlock state is known. `heading` is the compass reading."""
        golden = self._golden
        if golden is None or reading.fix is None:
            return
        try:
            fix = reading.fix
            golden.note_fix(map_name, fix.t, fix.x, fix.z)
            follower = self._golden_follower
            if not self._ctrl.resupply_run_active():
                self._golden_follow_pending = None
                if follower is not None:
                    self._golden_follow_act(follower.reset())
                return
            seen = golden.observe(map_name, fix.x, fix.z, altitude)
            if seen is not None:
                logger.debug("GOLDENPATH: %s", seen.log_text(map_name))
            if seen is not None and self._ctrl.golden_follow_arm() is not None:
                # ADR 210, revised 2026-12-07: the lowest ring within the descent's reach, not
                # the ring ahead: a search circles, and the ring ahead changed every few seconds.
                pick = descent_ring(golden.arena(map_name), fix.x, fix.z,
                                    self._ctrl.ring_descent_reach_m())
                ring, ring_alt, ring_m = pick if pick is not None else (None, None, math.inf)
                self._ctrl.set_ring_height(ring, ring_alt, ring_m,
                                           closing=bool(getattr(reading, "way_out", None)),
                                           ground=self._descent_ground(reading))
            if follower is not None and self._ctrl.golden_follow_arm() is not None:
                # ADR 206 D8: the map's way-out table rides along, for the ring return's side guard.
                self._golden_follow_pending = (seen, fix.x, fix.z, heading,
                                               getattr(reading, "way_out", None))
        except Exception as exc:
            log_suppressed(logger, "golden_path", exc)

    def _descent_ground(self, reading) -> "float | None":
        """CR-020-05: the ground the ring descent must stay over: the highest of the reading's
        ground under the fix and the terrain service's ground along the track for its decide
        window. None when neither is known."""
        heights = [getattr(reading, "ground", None)]
        terrain = self._terrain
        if terrain is not None and hasattr(terrain, "ground_ahead"):
            try:
                heights.append(terrain.ground_ahead(time.time()))
            except Exception as exc:
                log_suppressed(logger, "ring_descent_ground", exc)
        heights = [float(h) for h in heights if h is not None]
        return max(heights) if heights else None

    def _step_golden_follower(self) -> None:
        """ADR 205: the follower's step on this tick's queued fix. Called after
        note_padlock_center_dot, so the padlock state is this tick's: with the padlock camera on
        or unconfirmed the compass reads the camera, not the nose, and no heading is used."""
        pending, self._golden_follow_pending = self._golden_follow_pending, None
        follower = self._golden_follower
        if pending is None or follower is None:
            return
        try:
            seen, x, z, heading, way_out = pending
            if self._ctrl.padlock_state() is not False:
                heading = None
            self._golden_follow_act(follower.step(seen, x, z, heading, way_out=way_out))
        except Exception as exc:
            log_suppressed(logger, "golden_follow", exc)

    def _golden_follow_act(self, step) -> None:
        """Log the follower's step; on the follow arm, hand its roll error to the controller.
        The control arm logs what it would have steered."""
        if step is None:
            return
        arm = self._ctrl.golden_follow_arm()
        text = step.log_text()
        if step.state in ("follow", "return"):
            logger.debug("GOLDENFOLLOW[%s]: %s", arm, text)
        else:
            logger.info("GOLDENFOLLOW[%s]: %s", arm, text)
        if arm != FOLLOW:
            return
        if step.state in ("release", "return-end"):
            self._ctrl.clear_golden_follow()
        else:
            # ADR 206 D8: the ring return flies only while no marker is on screen.
            self._ctrl.set_golden_follow(
                step.steer.error_norm if step.steer.kind == "steer" else None,
                target_alt=step.target_alt, aim_m=step.steer.distance_m, down_ok=step.down_ok,
                blind_only=step.leg == "ring")

    def _terrain_round_edge(self, current_game_state) -> None:
        """ADR 174: draw the round's arm where ADR 165 opens a round, on entering a
        battle state from outside one; moves between battle states do not count."""
        terrain = self._terrain
        if terrain is None:
            return
        in_battle = current_game_state in _BATTLE_STATES
        if in_battle and not self._terrain_in_battle:
            terrain.reset_identity()          # a new battle may be on another map
            arm = terrain.new_round()
            if arm is not None:
                logger.info("MAP TRIAL: round %d — %s arm (ADR 174, share %.2f)",
                            terrain.rounds, arm, terrain.trial_share)
                if self._terrain_round_note is not None:
                    try:
                        self._terrain_round_note("map_arm_" + arm, time.time())
                    except Exception as exc:
                        log_suppressed(logger, "map_trial_note", exc)
            escape = self._escape
            esc_arm = escape.new_round() if escape is not None else None
            if esc_arm is not None:
                logger.info("KNOWN AIR TRIAL: round %d — %s arm (ADR 214, share %.2f)%s",
                            escape.trial.rounds, esc_arm, escape.trial.share,
                            ": the map arm's way out is replaced" if esc_arm == "escape" else "")
                if self._terrain_round_note is not None:
                    try:
                        self._terrain_round_note("escape_arm_" + esc_arm, time.time())
                    except Exception as exc:
                        log_suppressed(logger, "known_air_trial_note", exc)
        self._terrain_in_battle = in_battle

    def _observe_terrain(self, frame, current_game_state, altitude, altitude_rate,
                         hud_horizontal=None) -> "str | None":
        """One TERRAIN: line on a battle tick of a map the service has data for.
        Returns what to fly this tick (ADR 174 revised, `map` arm only): "climb", "left",
        "right" or None.

        Gated as the heading is: a battle state with health being read, the proof
        that the minimap is up. The compass's north bearing turns the crop north-up;
        the padlock camera turns the minimap but not its centre, so it does not gate
        the fix (it only makes the heading not the aircraft's).
        """
        terrain = self._terrain
        if terrain is None or not terrain.enabled or current_game_state not in _BATTLE_STATES:
            return None
        map_name = getattr(self._analyzer, "match_map", None)
        if not self._analyzer.game_battle_alive:
            return None
        crops = getattr(self._analyzer, "crops", None) or {}
        if frame is None or "MINIMAP" not in crops:
            return None
        try:
            started = time.monotonic()
            heading = self._analyzer.read_compass_heading(frame)
            bearing = None if heading is None else (360.0 - heading) % 360.0
            crop = get_crop(frame, *crops["MINIMAP"][:4])
            # Design 020, 2026-11-27: a battle the lobby never named (a session started into a
            # match already loading) logged nothing all round. ADR 219: a round started across the
            # game's half-hourly map rotation flies the new map under the lobby's old name, and read
            # weak all round. The minimap says which map in both cases.
            map_name = terrain.map_for(map_name, crop, bearing)
            if map_name is None:
                return None
            reading = terrain.observe(map_name, crop, bearing, altitude, altitude_rate, time.time(),
                                      hud_horizontal=hud_horizontal)
            if reading is None:
                return None
            warns = terrain.warns(reading)
            # ADR 222: the rock under this fix, for a `rock` round's chase-hold bypass.
            # Guarded on its own: it must never cost the tick its terrain act.
            fix = getattr(reading, "fix", None)
            _set_rock = getattr(self._ctrl, "set_rock_under_m", None)
            _rock_under = getattr(terrain, "rock_under", None)
            if fix is not None and callable(_set_rock) and callable(_rock_under):
                try:
                    _set_rock(_rock_under(map_name, fix.x, fix.z, altitude), time.time())
                except Exception as exc:
                    log_suppressed(logger, "terrain_rock_under", exc)
            escape = self._escape
            if escape is not None and escape.flies():
                act = self._escape_act(terrain, escape, map_name, reading, altitude, altitude_rate)
            else:
                act = terrain.action(reading)
            logger.debug("TERRAIN: %s arm=%s%s act=%s ms=%.0f", reading.log_text(map_name),
                         terrain.arm or "off", " WARN" if warns else "", act or "-",
                         (time.monotonic() - started) * 1000.0)
            self._observe_golden(map_name, reading, altitude, heading)
            return act
        except Exception as exc:
            log_suppressed(logger, "terrain_service", exc)
            return None

    def _escape_act(self, terrain, escape, map_name, reading, altitude, altitude_rate) -> "str | None":
        """ADR 214: in an `escape` round the known-air way out replaces the map arm's own. It
        decides on the measured warning, or wherever the map arm would act, and falls back to the
        map arm's act. A manoeuvre holds the airframe from the chase for `hold_s`."""
        fallback = terrain.map_act(reading)
        if not escape.warning(reading) and fallback is None:
            return None
        now = time.time()
        try:
            decision = escape.decide(map_name, terrain.escape_paths(altitude, altitude_rate, now),
                                     fallback)
        except Exception as exc:
            # CR-020-06: D1, the escape never flies less than the map arm. A scoring that fails
            # (a record whose arrays disagree in shape) flies the map arm's act, with its hold.
            log_suppressed(logger, "terrain_escape", exc)
            decision = EscapeDecision(fallback, "fallback", f"scoring failed ({exc!r})")
        act = decision.act
        # The hold before the climb request: the pursuit's thread starts the climb on
        # climb_wanted, and the objective hold-off reads the hold at that moment.
        if act is not None:
            hold = getattr(self._ctrl, "hold_terrain_escape", None)
            if hold is not None:
                hold(now + escape.hold_s)
        terrain.note_act(act)
        (logger.info if act is not None else logger.debug)("ESCAPE: %s (ADR 214)",
                                                          decision.log_text())
        return act

    def set_terrain_loom(self, loom, grab_fn) -> None:
        """Wire in the Phase 2 looming measurement (HLDD 001, shadow only).

        `grab_fn` returns a fresh frame on the main-loop thread. Live runs
        only: a replay capture would hand out its next scripted screenshot,
        so main does not wire this in replay or capture mode.
        """
        self._loom = loom if loom is not None and loom.enabled else None
        self._loom_grab_fn = grab_fn
        shapes = TerrainShapes(self._loom, self._loom.shapes_cfg) if self._loom else None
        self._shapes = shapes if shapes is not None and shapes.enabled else None
        if self._hud is not None and self._loom is not None:
            self._hud.set_loom_source(self._loom.path_box_pct, self._loom.tau_warn_s,
                                      self._loom.path_open_below,
                                      self._loom.path_open_sides)

    def _grab_loom_timed(self):
        """One grab and the time at its midpoint."""
        t0 = time.monotonic()
        frame = self._loom_grab_fn()
        return frame, (t0 + time.monotonic()) / 2

    def _grab_loom_pairs(self, count: int):
        """([(first, second, seconds between them), ...], seconds spent waiting
        on a frozen picture). Up to `count` pairs from consecutive frames, so
        `count` pairs cost `count` + 1 grabs. Stops early when a grab fails.

        The game sometimes holds one picture for longer than the pair
        interval (measured 2026-10-03: 20 percent of pairs, frozen 0.13 to
        0.17 s). When the next grab shows the same view, wait for the
        picture to change and start that pair again from the changed frame:
        the moment of change is observed, so the interval stays known.
        Stretching the pair would not do, because how long the first picture
        had already been on screen is unknown. The wait is budgeted per
        tick (`same_frame_wait_s`). A view that never changes (a static
        screen) is returned as it is and reads `same-frame`.
        """
        interval = self._loom.pair_interval_s
        budget = self._loom.same_frame_wait_s
        waited = 0.0
        pairs = []
        anchor, t_anchor = self._grab_loom_timed()
        while anchor is not None and len(pairs) < count:
            time.sleep(interval)
            nxt, t_nxt = self._grab_loom_timed()
            if nxt is None:
                break
            if self._loom.same_view(anchor, nxt) and waited < budget:
                wait_started = time.monotonic()
                changed = None
                while time.monotonic() - wait_started < budget - waited:
                    time.sleep(0.02)
                    probe, t_probe = self._grab_loom_timed()
                    if probe is None:
                        break
                    if not self._loom.same_view(nxt, probe):
                        changed = (probe, t_probe)
                        break
                waited += time.monotonic() - wait_started
                if changed is not None:
                    anchor, t_anchor = changed
                    time.sleep(interval)
                    nxt, t_nxt = self._grab_loom_timed()
                    if nxt is None:
                        break
            pairs.append((anchor, nxt, t_nxt - t_anchor))
            anchor, t_anchor = nxt, t_nxt
        return pairs, waited

    def _read_heading(self, frame, current_game_state) -> str:
        """This tick's compass heading for the BT line (Design 017 phase 4, shadow).

        Read only in a battle state with health being read, as the looming
        and shape detectors are: the state lags the screen, and health is the
        proof that the battle HUD, and so the minimap, is up. With the padlock
        camera on or unconfirmed the minimap follows the camera, so what the
        compass gives is not the aircraft's heading and is not logged as one.
        """
        if current_game_state not in _BATTLE_STATES or not self._analyzer.game_battle_alive:
            return fmt_heading(None)
        if self._ctrl.padlock_state() is not False:
            return fmt_heading(None, "padlock")
        try:
            heading = self._analyzer.read_compass_heading(frame)
        except Exception as exc:
            log_suppressed(logger, "read_compass_heading", exc)
            return fmt_heading(None)
        return fmt_heading(heading, None if heading is not None else "unread")

    def _weapon_name(self) -> "str | None":
        """The selected weapon's name as the panel read it (ADR 180), None while unread."""
        try:
            weapon = self._analyzer.selected_weapon()
        except Exception as exc:
            log_suppressed(logger, "selected_weapon", exc)
            return None
        return " ".join(str(getattr(weapon, "name", "") or "").split()) or None

    @staticmethod
    def _weapon_field(name: "str | None") -> str:
        """`name` for the BT line, spaces as '_', '-' while unread. A rack switch moves the
        missile count as a re-arm does, and the name tells them apart (HandRearmWatch)."""
        return "_".join(name.split()) if name else "-"

    def _watch_hand_rearm(self, current_game_state, is_respawning: bool,
                          weapon_name: "str | None") -> None:
        """Design 017: confirm a re-arm flown by hand as wingman confirms its own, so a ring the
        operator takes becomes a ring site. Wingman logs `RESUPPLY: confirmed ammo` only from its
        own pursuit; 2026-12-01 03:46 and 03:47 the operator re-armed twice by hand at a ring
        wingman had confirmed once, and the record never learned it."""
        if current_game_state != GameState.GAME_BATTLE_MANUAL or is_respawning:
            self._hand_rearms.reset()
            return
        try:
            # The count before its read id: a read stored between the two is then
            # counted late, never twice.
            ammo = self._analyzer.get_ammo_missiles()
            read_id = self._analyzer.get_ammo_missiles_read_seq()
        except Exception as exc:
            log_suppressed(logger, "hand_rearm", exc)
            return
        if not isinstance(ammo, int) or isinstance(ammo, bool):
            ammo = None
        if not isinstance(read_id, int):
            read_id = None
        now = time.time()
        rearm = self._hand_rearms.observe(ammo, weapon_name, read_id=read_id, at=now)
        if rearm is not None:
            rose = now if rearm.rose_at is None else rearm.rose_at
            logger.info("RESUPPLY: confirmed by hand ammo=%d was=%d wpn=%s rose=%.1fs",
                        rearm.now, rearm.was, self._weapon_field(rearm.weapon), now - rose)

    def _measure_loom(self, current_game_state):
        """This tick's looming readings, in order; empty when none was taken.

        Grabs its own frames `pair_interval_s` apart: the tick's frame is up
        to a tick old by now and the next one is 1.5 s away, too far apart to
        track (HLDD 001 Phase 2, "Frames"). `pairs_per_tick` readings come
        from consecutive frames. Same gates as the sky test: a battle state,
        and the padlock camera confirmed off (ADR 142). One more: health is
        being read, which is the proof that the battle HUD is on screen. The
        state lags the screen: on 2026-10-03 the round-end MVP card was read
        as terrain for 20 s while the state still said battle.
        """
        self._shape_reading = None
        if (self._loom is None or self._loom_grab_fn is None
                or current_game_state not in _BATTLE_STATES
                or self._ctrl.padlock_state() is not False
                or not self._analyzer.game_battle_alive):
            return []
        readings = []
        try:
            started = time.monotonic()
            pairs, waited = self._grab_loom_pairs(self._loom.pairs_per_tick)
            for k, (first, second, dt) in enumerate(pairs, start=1):
                reading = self._loom.measure(first, second, dt)
                readings.append(reading)
                logger.debug(
                    "LOOM: pair=%d/%d status=%s dt=%.3fs scale=%s tau=%s on_course=%s "
                    "pts=%d/%d fixed=%s hud=%.1f%% waited=%.0fms cost=%.0fms",
                    k, len(pairs), reading.status, reading.dt,
                    "n/a" if reading.scale is None else f"{reading.scale:.4f}",
                    fmt_tau(reading), reading.on_course, reading.inliers,
                    reading.tracked,
                    "n/a" if reading.fixed is None
                    else f"({reading.fixed[0]:.0f},{reading.fixed[1]:.0f})",
                    100.0 * reading.hud_frac, waited * 1000.0,
                    (time.monotonic() - started) * 1000.0)
            if self._shapes is not None and pairs:
                self._shape_reading = self._measure_shapes(pairs)
        except Exception as exc:
            log_suppressed(logger, "terrain_loom", exc)
        return readings

    def _measure_shapes(self, pairs):
        """The tick's shapes, from the longest run of consecutive frames.

        A frozen picture restarts a pair from a later frame, which breaks the
        run; the frames after the last break are the ones that follow on.
        """
        started = time.monotonic()
        frames = [pairs[-1][0], pairs[-1][1]]
        span = pairs[-1][2]
        for first, second, dt in reversed(pairs[:-1]):
            if second is not frames[0]:
                break
            frames.insert(0, first)
            span += dt
        reading = self._shapes.measure(frames, span, pairs[-1][2])
        logger.debug(
            "SHAPE: status=%s frames=%d span=%.3fs shapes=%d dots=%d verdict=%s "
            "middle=[%s] way_out=%s cost=%.0fms",
            reading.status, reading.frames, reading.span_s, len(reading.shapes),
            reading.tracked, fmt_shape(reading), fmt_middle(reading),
            reading.avoid or "-", (time.monotonic() - started) * 1000.0)
        return reading

    def _capture_terrain_frame(self, frame, now: "float | None" = None) -> None:
        """Save the tick's frame at a terrain-ahead FALSE->TRUE edge.

        HLDD 001 Phase 1's own Testing/Evidence-capture plan called for this
        from the start, so a live shadow trial's firings could be inspected
        rather than judged from log text and timing correlation alone — the
        same reasoning ADR 137 D5 already gave for crash_with_missiles
        (`_capture_crash_frame`), whose shape this mirrors: capped per
        session, never raises, logs cap-reached explicitly rather than
        going silently quiet.

        `capture_cooldown_s` (added after the first live trial): one
        maneuvering episode can re-cross the FALSE->TRUE edge many times in
        a few minutes as attitude/cloud cover fluctuates — measured
        2026-09-16, 5 captures in one ~5-minute dogfight. The cooldown
        bounds how much of the session budget one episode can spend, so a
        LATER, different occurrence later in a long session still has room.
        Checked before the cap, not after: a capture inside the cooldown
        should not consume budget it doesn't need to.
        """
        if frame is None or self._terrain_capture_max <= 0:
            return
        if now is None:
            now = time.time()
        since_last = now - self._terrain_last_capture_ts
        if since_last < self._terrain_capture_cooldown_s:
            logger.debug("Terrain capture: cooldown (%.0fs of %.0fs) — not saving",
                         since_last, self._terrain_capture_cooldown_s)
            return
        if self._terrain_captures >= self._terrain_capture_max:
            logger.debug("Terrain capture: session cap (%d) reached — not saving",
                         self._terrain_capture_max)
            return
        try:
            import cv2
            from pathlib import Path
            out_dir = Path(self._terrain_capture_dir)
            if not capture_budget.admit(out_dir, "Terrain capture"):
                return
            out_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            path = out_dir / f"terrain_{stamp}_{self._terrain_captures}.png"
            if not cv2.imwrite(str(path), frame):
                logger.warning("Terrain capture: write failed: %s", path)
                return
            self._terrain_captures += 1
            self._terrain_last_capture_ts = now
            logger.info("🏔  Terrain capture: frame saved to %s", path)
        except Exception as e:
            logger.warning("Terrain capture: failed: %s: %s", type(e).__name__, e)

    def _boundary_speed_scale(self) -> float:
        """ADR 171: BoundaryTurn's distances times the speed over speed_ref_kph, from
        1 to max_speed_scale: a jet at 2,000 KPH covers 0.50R in seconds, and the
        J-20 crossed 16 times with the turn already running (2026-11-02). Read by the
        tree every tick; a stale speed keeps the last value."""
        try:
            snap = self._analyzer.get_telemetry() if self._analyzer is not None else None
            if snap is not None and snap.speed_fresh() and snap.speed.stable_value:
                self._boundary_scale_last = min(
                    self._boundary_speed_max,
                    max(1.0, float(snap.speed.stable_value) / self._boundary_speed_ref))
        except Exception as exc:
            log_suppressed(logger, "boundary_speed_scale", exc)
        return self._boundary_scale_last

    def _start_boundary_turn(self) -> None:
        """BoundaryTurn start_fn. ADR 122: tell the turn which side the edge is
        on, so it rolls away from it rather than always right.

        Reads the CURRENT tick's reading — the turn is started from the same
        tick that selected it, so this is the reading the decision was made on.
        A 2-tuple (older stub or recording) leaves lateral None and the turn
        keeps its fixed direction.
        """
        lat = None
        reading = self._boundary.reading
        if reading and len(reading) > 2:
            lat = reading[2]
        self._ctrl.boundary_turn_mode(lateral=lat)

    def _start_terrain_turn(self) -> None:
        """TerrainTurn start_fn (ADR 174 revised): bank and pull to the side the terrain
        service chose this tick. boundary_turn_mode rolls LEFT for a positive lateral."""
        side = getattr(self, "_terrain_turn_side", None)
        if side not in ("left", "right"):
            return
        # ADR 181: not while the chase has its target in view. ADR 214: a known-air escape
        # turns anyway, for its hold.
        escaping = getattr(self._ctrl, "terrain_escape_active", None)
        if self._ctrl.pursuit_holds_target() is True and not (escaping is not None
                                                             and escaping() is True):
            self._ctrl.note_hold_target_withheld("terrain turn")
            return
        max_s = self._terrain.turn_max_s if self._terrain is not None else 3.0
        logger.info("Controller: terrain turn %s (Design 020 way out, ADR 174)", side)
        self._ctrl.boundary_turn_mode(max_s=max_s, lateral=1.0 if side == "left" else -1.0)

    def _start_climb(self) -> None:
        """Climb leaf start_fn (ADR 075): pick the band the selection came from.

        Below the emergency enter threshold (or with altitude unknown) this is
        a terrain-avoidance climb: Controller defaults, no fuel held back —
        terrain outranks the evade reserve. Otherwise the sustain band selected
        it: climb to the operating altitude with the evade fuel reserve
        honoured, so the burner is released once fuel drops to the reserve.

        Also reads THIS tick's ADR 086 emergency verdict — but the HARD
        variant (``climb_hard_emergency_fn``: ttg or terrain only), not the
        broad one BoundaryTurn's yields_to_fn also reads. Live 2026-09-20,
        first session after the altitude floor shipped: a fresh respawn at
        1109m (well below the 4000m floor, no dive or terrain in progress —
        alt_rate was `n/a` at the moment emergency latched) triggered the
        aggressive actuation (airbrake held, afterburner suppressed —
        correct for "recovering from a 807 m/s dive," ADR 137's original
        case) with nothing to brake from. Climbing at max pitch with no
        thrust bled speed to a stall, the nose fell through to -82 degrees,
        and the aircraft spent the next ~40s in a repeated stall/dive/
        recover cycle (screenshot
        test_screenshots/terrain_ahead/terrain_20260920_064104_6.png;
        one recovery bottomed out at 431m with ttg=5s). See ADR 141 D2 for
        the same hard-vs-broad split already applied to BoundaryTurn's
        yield, and D6 for this incident — the floor should win selection
        (still the broad signal, via ClimbCondition itself) but climb like
        an ordinary sustain-band climb, afterburner and all, unless a real
        dive or terrain hazard is also present.
        """
        alt = self._last_altitude
        emergency_enter = self._climb_band[0]
        is_sustain = (self._sustain_enabled
                      and self._sustain_exit_alt is not None
                      and alt is not None
                      and (emergency_enter is None or alt >= float(emergency_enter)))
        emergency = (bool(self._climb_hard_emergency_fn())
                    if self._climb_hard_emergency_fn is not None else False)
        if is_sustain:
            self._ctrl.climb_mode(target_alt=float(self._sustain_exit_alt),
                                  max_s=self._sustain_max_s,
                                  fuel_floor_pct=self._climb_fuel_reserve,
                                  exit_lead_s=self._climb_exit_lead_s,
                                  emergency=emergency)
        else:
            self._ctrl.climb_mode(emergency=emergency)

    def _update_climb(self, _snapshot) -> None:
        """Climb leaf update_fn (ADR 137 D9): called every tick Climb is
        already RUNNING — the channel ``_start_climb`` above has no
        equivalent of, since it only fires once on selection. Pushes THIS
        tick's emergency verdict into the running actuator thread so a
        mid-hold escalation or de-escalation is no longer stuck at whatever
        value was true when the hold started (ADR 137 "Third Live Trial").

        Reads the same HARD signal ``_start_climb`` now uses (ADR 141 D6) —
        a mid-hold escalation must mean "a dive or terrain hazard just
        appeared," not "the broad floor flag happened to still be set,"
        or a hold that started calmly (floor-only) would suddenly cut its
        own afterburner and pull the airbrake mid-climb for no new reason.
        """
        if self._climb_hard_emergency_fn is not None:
            self._ctrl.set_climb_emergency(bool(self._climb_hard_emergency_fn()))

    def _push_climb_emergency(self) -> None:
        """Push this tick's HARD verdict into a running climb hold, whatever leaf
        the tree selects (ADR 148 amendment, 2026-10-02). `_update_climb`
        only runs while Climb is selected; once Idle won, the hold kept a stale
        emergency and flew 30 s to its cap instead of handing the chase back."""
        is_climbing = getattr(self._ctrl, "is_climbing", None)
        if (self._climb_hard_emergency_fn is not None and callable(is_climbing)
                and is_climbing()):
            self._ctrl.set_climb_emergency(bool(self._climb_hard_emergency_fn()))

    def _start_disengage(self) -> None:
        """Disengage leaf start_fn: fire the roll, then re-arm the absence
        clock — the legacy handler's fire-once-and-reset semantics, so the
        next disengage requires a fresh full absence window.
        """
        self._ctrl.disengage_roll_right()
        self._enemy_last_seen_ts = time.time()

    def _start_missile_evade(self) -> None:
        """MissileEvade leaf start_fn (ADR 070): start the hold and count the
        event. The stats call sits after the start so a duplicate-suppressed
        trigger (d8) still counts the EVENT — the quantity V5 compares against
        flare_burst_count."""
        self._ctrl.missile_evade_mode()
        if self._stats is not None:
            self._stats.on_event("missile_evade", time.time())

    def arm_absence_clock(self) -> None:
        """Restart the enemy-absence clock — called by the respawn flow, the
        3.1b analogue of EnemyPresenceHandler.arm()."""
        self._enemy_last_seen_ts = time.time()

    def climb_last_hard_emergency_ts(self) -> float:
        """ADR 143: last time the hard (ttg/terrain) climb emergency was
        active — 0.0 if Climb isn't wired (tactic disabled) or has never
        fired. Read by RespawnHandler to classify a died-armed death as a
        likely terrain crash rather than enemy fire."""
        if self._climb_last_hard_emergency_ts_fn is None:
            return 0.0
        return float(self._climb_last_hard_emergency_ts_fn())

    @property
    def enabled(self) -> bool:
        return self._mode in ("shadow", "active")

    @property
    def active(self) -> bool:
        return self._mode == "active"

    def on_state_change(self, new_state, prev_state=None):
        """Arm the absence clock on battle entry; reset the navigator on exit."""
        if new_state == GameState.GAME_BATTLE:
            self._enemy_last_seen_ts = time.time()
        if prev_state in _BATTLE_STATES and new_state not in _BATTLE_STATES:
            self._nav.reset()
            self._last_orbit_roll_ts = 0.0
            self._last_nav_mode = self._nav.mode

    def tick(self, frame, current_game_state, game_state) -> bool:
        if not self.enabled:
            return False
        now = time.time()
        components = self._analyzer.detect_enemy_map_components(frame)
        # ADR 028 revision 4: scanned every tick but consumed only when no enemy
        # is on the minimap, so it costs one extra mask over an already-decoded
        # crop and never competes with an enemy contact.
        self._friendly_components = self._analyzer.detect_friendly_map_components(frame)
        rings = bin_rings(components or [])
        if (rings[RING_SHORT].count or rings[RING_MID].count or rings[RING_LONG].count):
            self._enemy_last_seen_ts = now
        absent_s = now - self._enemy_last_seen_ts if self._enemy_last_seen_ts else 0.0
        snapshot_obj = self._analyzer.get_telemetry()
        altitude = None
        altitude_rate = None
        if snapshot_obj is not None and snapshot_obj.altitude_fresh():
            altitude = snapshot_obj.altitude.stable_value
            altitude_rate = getattr(snapshot_obj.altitude, "rate", None)
        # Code Review 019 cycle 32 (HLDD 001 part 2): the raw latest altitude and
        # speed and the flight-path angle for the pull-out trigger, each None
        # unless fresh (pitch_angle_deg needs both signals fresh).
        altitude_now = speed_kph = path_deg = None
        if snapshot_obj is not None:
            if snapshot_obj.altitude_fresh():
                altitude_now = snapshot_obj.altitude.value
            if snapshot_obj.speed_fresh():
                speed_kph = snapshot_obj.speed.value
            path_deg = snapshot_obj.pitch_angle_deg()
        # Stored for _start_climb, which runs inside tree.tick() below and
        # needs the altitude the selection was made against (ADR 075).
        self._last_altitude = altitude
        # Design 020 / ADR 174: the round's arm, then this tick's fix and path,
        # before the snapshot so a map warning can start the climb this tick.
        self._terrain_round_edge(current_game_state)
        # Design 020 Phase 2: the freshest altitude, carried to now at its rate, not the
        # smoothed one. Measured 2026-11-08 07:42:36 in a -166 m/s dive: HUD 278 m on the
        # operator's screenshot, smoothed 627 m, and the way out came a tick too late.
        terrain_alt = altitude
        if snapshot_obj is not None:
            try:
                fresh = snapshot_obj.altitude_ahead(0.0)
                if fresh is not None:
                    terrain_alt = fresh
            except Exception as exc:
                log_suppressed(logger, "terrain_fresh_altitude", exc)
        # ADR 174 revision 3: how fast the track is flown, from the HUD, not the fixes.
        hud_horizontal = None
        if speed_kph is not None and path_deg is not None:
            hud_horizontal = speed_kph / 3.6 * math.cos(math.radians(path_deg))
        terrain_act = self._observe_terrain(frame, current_game_state, terrain_alt, altitude_rate,
                                            hud_horizontal)
        self._terrain_turn_side = terrain_act if terrain_act in ("left", "right") else None
        is_respawning, _, _ = self._analyzer.get_respawn_cache_result()
        incoming, _, _ = self._analyzer.get_incoming_cache_result()
        missiles_empty_confirmed = False
        if self.active and self._ammo_events is not None:
            missiles_empty_confirmed = (
                self._ammo_events.consume_missiles_empty_confirmed())
        # ADR 107 / ADR 139 D5: read, suppress, and median-filter the boundary
        # BEFORE the snapshot, so the tree acts on THIS frame rather than the
        # previous tick's — see BoundaryPerceptionHandler.perceive().
        _b_dist, _b_fwd, _b_lat, _b_near = self._boundary.perceive(
            frame, now, is_respawning)
        # ADR 128: refresh the missile-evade afterburner deadline every tick,
        # not only on a NEW alert. The requirement is "held until incoming has
        # not appeared for N seconds", so a detection that persists across
        # ticks must extend the burn rather than let it lapse mid-alert.
        try:
            self._ctrl.note_incoming(bool(incoming), now)
        except Exception as exc:
            log_suppressed(logger, "note_incoming", exc)
        # ADR 134: cruise afterburner. Tree-independent for the same reason
        # note_incoming is — it only touches one key and would rarely tick if
        # it had to compete with Engage/AttackSupport for tree priority.
        try:
            self._ctrl.note_afterburner_cruise(
                current_game_state, self._ctrl.is_mission_running())
        except Exception as exc:
            log_suppressed(logger, "note_afterburner_cruise", exc)
        # Phase 1 (operator directive): stall prevention. Same
        # tree-independent shape as note_afterburner_cruise above.
        try:
            self._ctrl.note_stall_prevention(current_game_state)
        except Exception as exc:
            log_suppressed(logger, "note_stall_prevention", exc)
        # ADR 140 D4/D6: drives Controller's padlock_state() tri-state.
        # Run BEFORE the terrain read below (reordered by ADR 142) so
        # padlock_state() reflects THIS tick's frame, not the previous
        # one, when the terrain gate consults it. Same battle-state gate
        # as the terrain reading, same reason: the center-dot crop would
        # read whatever a lobby/loading screen happens to show otherwise.
        if current_game_state in _BATTLE_STATES:
            try:
                self._ctrl.note_padlock_center_dot(
                    frame, is_respawning=bool(is_respawning), now=now)
            except Exception:
                logger.debug("note_padlock_center_dot failed", exc_info=True)
        # ADR 205: the golden-path follower steps here, with this tick's padlock state.
        self._step_golden_follower()
        # HLDD 001 Phase 1: forward sky-occlusion reading, same "perceive
        # before the snapshot" placement as boundary perception above.
        # Unlike the boundary/minimap detectors, this one has no natural
        # "not present here" signal of its own — TERRAIN_FORWARD crops
        # whatever is on screen, menu chrome included, and would read a
        # confident low sky-fraction off a lobby popup exactly as it would
        # off a real cliff face. Gated to the battle states (matching the
        # tracker/HUD sensing gate above) so shadow-mode logging and any
        # eventual live false-positive-rate measurement reflect actual
        # flight, not menu noise. Cheap no-op whenever TERRAIN_FORWARD
        # isn't configured. Whether the reading actually forces a climb is
        # gated separately, inside ClimbCondition
        # (behavior_tree.climb.terrain_avoidance.enabled).
        #
        # ADR 142: also skipped whenever padlock_state() is not confirmed
        # False (True = engaged, None = unconfirmed) — the padlock camera
        # re-points the capture away from forward-looking on its own ~6s
        # cadence (ADR 136's _padlock_loop), which would otherwise feed a
        # reading aimed at an enemy, not the terrain ahead, straight into
        # ClimbCondition. Gates on `is not False`, not `is True`: an
        # unconfirmed camera state is exactly the case this exists to
        # distrust, not to assume forward-looking. `None` already means
        # the right thing downstream — ClimbCondition.update_emergency's
        # terrain block resets its confirm-reads streak on a missing
        # reading, the same conservative handling an ordinary OCR gap
        # already gets — so no change is needed there.
        _terrain_sky_frac = None
        if (current_game_state in _BATTLE_STATES
                and self._ctrl.padlock_state() is False):
            try:
                _terrain_sky_frac = self._analyzer.detect_terrain_ahead(frame)
            except Exception as exc:
                log_suppressed(logger, "detect_terrain_ahead", exc)
                _terrain_sky_frac = None
        snap = AnalyzerSnapshot(
            health=game_state.get("health"),
            missiles=self._analyzer.get_ammo_missiles(),
            flares=self._analyzer.get_ammo_flares(),
            ring_short=rings[RING_SHORT].count,
            ring_mid=rings[RING_MID].count,
            ring_long=rings[RING_LONG].count,
            enemy_absent_seconds=absent_s,
            altitude=altitude,
            is_respawning=bool(is_respawning),
            incoming_detected=bool(incoming),
            mission_running=self._ctrl.is_mission_running(),
            game_state=current_game_state,
            missiles_empty_confirmed=missiles_empty_confirmed,
            fuel_pct=self._analyzer.get_afterburner_fuel_pct(),
            altitude_rate=altitude_rate,
            friendly_contacts=len(self._friendly_components or []),
            boundary_dist=_b_dist,
            boundary_near=_b_near,
            boundary_lateral=_b_lat,
            boundary_forward=_b_fwd,
            has_padlock=self._has_padlock,
            terrain_sky_frac=_terrain_sky_frac,
            terrain_warnings_agree=(self._warning_agreement is not None
                                    and current_game_state in _BATTLE_STATES
                                    and self._warning_agreement.agreeing(now)),
            terrain_map_warning=terrain_act == "climb",
            terrain_turn=self._terrain_turn_side,
            altitude_now=altitude_now,
            speed_kph=speed_kph,
            path_deg=path_deg,
        )
        self._writer.set("snapshot", snap)
        # Anomaly 007: refresh Climb's ttg emergency verdict unconditionally,
        # before the tree is ticked — BoundaryTurn's yields_to_fn (ADR 107
        # D4) needs this to be current even on ticks where BoundaryTurn wins
        # and py-trees would otherwise never tick Climb's own condition at
        # all. See ClimbCondition.update_emergency.
        if self._climb_emergency_update_fn is not None:
            try:
                self._climb_emergency_update_fn(snap, now)
            except Exception as exc:
                log_suppressed(logger, "climb_emergency_update_fn", exc)
        self._push_climb_emergency()
        # Code Review 019 cycle 36: the live pull-out alarm's lowest point, every
        # tick, for the controller's objective hold-off.
        _set_pullout = getattr(self._ctrl, "set_pullout_lowest_m", None)
        if self._climb_pullout_lowest_fn is not None and callable(_set_pullout):
            _set_pullout(self._climb_pullout_lowest_fn())
        # ADR 222: and this tick's lowest point, firing or not, for a `rock` round.
        _set_fresh = getattr(self._ctrl, "set_pullout_fresh_m", None)
        if self._climb_pullout_fresh_fn is not None and callable(_set_fresh):
            _set_fresh(self._climb_pullout_fresh_fn())
        # HLDD 001 Phase 1: capture evidence on the FALSE->TRUE edge, right
        # after the update above refreshes terrain_ahead_active for THIS
        # tick and before the tree consumes it — mirrors the emergency
        # update's own "perceive before select" placement. Edge-detected
        # (not "while true") so one occurrence saves one frame, not one per
        # tick it stays latched.
        if self._climb_terrain_ahead_fn is not None:
            terrain_ahead_now = bool(self._climb_terrain_ahead_fn())
            if terrain_ahead_now and not self._terrain_ahead_prev:
                self._capture_terrain_frame(frame, now)
            self._terrain_ahead_prev = terrain_ahead_now
        if self._hud is not None and current_game_state in _BATTLE_STATES:
            self._hud.set_terrain_reading(
                _terrain_sky_frac, self._terrain_ahead_prev, now)
        self._tree.tick()
        selection = selected_tactic(self._tree)
        if selection != self._last_selection:
            logger.info("BT[%s]: tactic %s → %s", self._mode, self._last_selection, selection)
            if logger.isEnabledFor(logging.DEBUG):
                # Research 013: live-status view. Gated on the selection edge,
                # not every tick — the ascii dump is for "what just changed
                # and why," not a per-tick flood.
                logger.debug("BT[%s]: tree status\n%s", self._mode, tree_status_text(self._tree))
            if self._trace_writer is not None:
                # Design 012: same edge, structured sink — the JSONL a
                # recorded session's video is cross-referenced against.
                self._trace_writer.record(self._last_selection, selection,
                                          tree_status_dict(self._tree))
            self._last_selection = selection
        # HLDD 001 Phase 2 (shadow): measured after the tree has acted, so the
        # two grabs it waits between never delay this tick's decision.
        loom_readings = self._measure_loom(current_game_state)
        if self._loom is not None:
            # Each reading advances the confirm streak in order; a tick with
            # none resets it, once.
            loom_warn = False
            loom_was = self._loom.warn
            for loom_reading in loom_readings or [None]:
                loom_warn = self._loom.update(loom_reading) or loom_warn
            if loom_warn and not loom_was and self._warning_agreement is not None:
                self._warning_agreement.note("LOOM")
            if self._hud is not None and current_game_state in _BATTLE_STATES:
                self._hud.set_loom_reading(
                    loom_readings[-1] if loom_readings else None, loom_warn, time.time())
        shape_reading = getattr(self, "_shape_reading", None)
        if self._shapes is not None:
            shape_was = self._shapes.warn
            shape_warn = self._shapes.update(shape_reading)
            if shape_warn and not shape_was and self._warning_agreement is not None:
                self._warning_agreement.note("SHAPE")
            if self._hud is not None and current_game_state in _BATTLE_STATES:
                self._hud.set_shape_reading(shape_reading, shape_warn, time.time())
        weapon_name = self._weapon_name()
        logger.debug(
            "BT[%s]: selected=%s missiles=%s rings=%d/%d/%d absent=%.0fs "
            "respawn=%s alt=%s alt_rate=%s ttg=%s fuel=%s mission=%s padlock=%s "
            "sky=%s tau=%s shape=%s hdg=%s wpn=%s",
            self._mode, selection, snap.missiles, snap.ring_short, snap.ring_mid,
            snap.ring_long, absent_s, snap.is_respawning, altitude,
            _fmt_rate(altitude_rate), _fmt_ttg(altitude, altitude_rate),
            snap.fuel_pct, snap.mission_running, self._ctrl.padlock_state(),
            _fmt_sky(snap.terrain_sky_frac), fmt_taus(loom_readings),
            fmt_shape(shape_reading), self._read_heading(frame, current_game_state),
            self._weapon_field(weapon_name),
        )
        self._watch_hand_rearm(current_game_state, snap.is_respawning, weapon_name)
        if self._climb_shadow is not None:
            # Outside GAME_BATTLE the Idle leaf would own selection, and the
            # freeze-on-None policy would otherwise carry a stale would-select
            # through the lobby — force-release there instead of evaluating.
            if snap.game_state == GameState.GAME_BATTLE:
                would = self._climb_shadow(snap)
            else:
                would = False
                if self._climb_shadow_active:
                    # Drop the closure's frozen hysteresis state too, or the
                    # next battle would open on last battle's verdict.
                    self._climb_shadow = make_climb_condition(
                        *self._climb_band, confirm_reads=self._climb_confirm)
            if would != self._climb_shadow_active:
                if would:
                    self._climb_shadow_since = now
                    logger.info(
                        "BT[shadow-climb]: would_select=True alt=%s "
                        "selected=%s respawn=%s", altitude, selection,
                        snap.is_respawning)
                else:
                    logger.info(
                        "BT[shadow-climb]: would_select=False alt=%s held=%.0fs",
                        altitude, now - self._climb_shadow_since)
                self._climb_shadow_active = would
        # After the selection, so each buffered record carries the tactic that
        # was actually chosen on that tick — the question a crossing trace has
        # to answer is what wingman was doing on the way out.
        #
        # Operator directive: same "AMMO_MISSILE reads the secondary
        # (heatseeker) rack once heatdive has switched weapons" concern
        # RespawnHandler.tick_detect already guards crash_with_missiles
        # with (ctrl.is_secondary_weapon_active(), read there before
        # stop_eject_sequence() clears it). instrument_boundary's own
        # `flying` gate already excludes TACTIC_EJECT/is_respawning, but
        # not the narrower window where an eject aborted (Anomaly 003) and
        # a later tactic was already selected while the flag had not yet
        # been cleared — so this is read explicitly here too, not assumed
        # covered by that gate.
        self._boundary.instrument_boundary(
            frame, now, snap, selection,
            had_secondary_weapon_active=self._ctrl.is_secondary_weapon_active())
        # SAF-001: never command flight outside GAME_BATTLE. In
        # GAME_BATTLE_MANUAL the selector already yields Idle, but the gate is
        # stated here too so a future leaf cannot reintroduce commanded flight
        # while the operator has taken over.
        _may_fly = (self.active and snap.mission_running
                    and snap.game_state == GameState.GAME_BATTLE)
        # ADR 107 / ADR 139 D5: the condition is the closed loop, so the
        # actuation must end when the selection does. Without this the
        # thread runs to its own cap regardless — measured 2026-09-03, every
        # turn burning the full 12 s and restarting, four back to back on one
        # approach. Per-tick range/bearing tracking, logged as a summary once
        # the turn ends, lives on BoundaryPerceptionHandler now.
        self._boundary.record_turn_tick(selection, _b_dist, _b_fwd, _b_lat)
        if (selection not in (TACTIC_BOUNDARY_TURN, TACTIC_TERRAIN_TURN)
                and self._ctrl.is_boundary_turning()):
            self._ctrl.stop_boundary_turn()
        if _may_fly and selection in (TACTIC_ENGAGE, TACTIC_REGROUP):
            # Regroup: enemy components are empty by the condition that selected
            # the leaf, so the navigator falls through to the friendly centroid.
            self._actuate_engage(components, altitude, now)
        elif _may_fly and selection == TACTIC_CLIMB:
            # ADR 028 revision 5. Climb owns the PITCH axis (ADR 073); the
            # navigator commands only roll (ADR 028: "this policy only commands
            # the roll axis"). The selector's one-tactic-at-a-time model forced
            # an either/or the axes do not require, and Climb takes ~43% of
            # battle ticks — so for nearly half of every battle nothing steered
            # horizontally at all.
            #
            # Measured 2026-08-30: a confirmed boundary crossing ran entirely
            # under Climb with friendly icons visible the whole way (4, 3, 3, 1)
            # and the boundary closing 0.29R to 0.02R. Regroup had a signal and
            # was outranked by a tactic that was not using the roll axis.
            #
            # Orbit is suppressed here: it is a sustained roll hold, and holding
            # roll through a climb is a different manoeuvre from correcting
            # heading during one.
            self._actuate_engage(components, altitude, now, steer_only=True)
        elif _may_fly and selection == TACTIC_ATTACK_SUPPORT:
            # HLDD 013 Phase 1: the fallback slot every other tactic already
            # outranks — nothing else is steering at all on this tick.
            self._actuate_seek_center(_b_dist, _b_fwd, _b_lat)
        return False

    def _actuate_engage(self, components, altitude, now, steer_only: bool = False):
        """3.1a: the Engage selection drives ring-engage geometry (ported from
        the retired EngageNavHandler; log labels kept for parser continuity).

        ADR 171 (operator, 2026-11-01): "when padlock turns off steer towards
        targets and if padlock is on steering continues existing trajectory". The
        rings are read off a view the padlock camera turns away from the nose, so
        until it is confirmed off nothing is commanded and nothing reaches the
        navigator's smoothing. 40 to 46% of the J-20's Engage rolls on 2026-11-01
        came with it unconfirmed. Unknown is untrusted, as `padlock_state` says.
        Only where the padlock is in use: acs never presses it.
        """
        if (self._ctrl.padlock_state() is not False
                and not self._ctrl.is_padlock_blocked()):
            logger.debug("EngageNav: holding the trajectory, padlock camera not "
                         "confirmed off (ADR 171)")
            return
        intent = self._nav.update(
            components, altitude, now,
            friendly_components=getattr(self, "_friendly_components", None),
        )
        if intent.mode != self._last_nav_mode:
            logger.info(
                "EngageNav: mode %s → %s (%s)",
                self._last_nav_mode, intent.mode, intent.reason,
            )
            self._last_nav_mode = intent.mode
        logger.debug(
            "EngageNav: mode=%s kind=%s reason=%s err=%s alt=%s",
            intent.mode, intent.kind, intent.reason, intent.error_norm, altitude,
        )
        if intent.kind == "steer":
            if self._dry_run:
                logger.info(
                    "EngageNav[dry-run]: would roll err=%.2f (%s)",
                    intent.error_norm, intent.mode,
                )
            else:
                cmd = self._ctrl.orient_nose_to_target(intent.error_norm, **self._ctl_cfg)
                if cmd is not None:
                    logger.debug("EngageNav: roll_%s err=%.2f", cmd, intent.error_norm)
                    self.last_nav_roll = {"ts": time.time(), "kind": "steer", "dir": cmd,
                                          "err": intent.error_norm, "mode": intent.mode}
        elif intent.kind == "orbit":
            if steer_only:
                # Concurrent with a climb: correcting heading is compatible with
                # a pitch manoeuvre, holding a roll through one is not.
                logger.debug("EngageNav: orbit suppressed during climb")
                return
            if now - self._last_orbit_roll_ts >= self._orbit_interval_s:
                self._last_orbit_roll_ts = now
                if self._dry_run:
                    logger.info(
                        "EngageNav[dry-run]: would orbit roll_%s hold=%.2fs",
                        intent.direction, self._orbit_hold_s,
                    )
                elif intent.direction == "left":
                    self._ctrl.roll_left(hold_seconds=self._orbit_hold_s, block=False)
                    logger.debug("EngageNav: orbit roll_left")
                else:
                    self._ctrl.roll_right(hold_seconds=self._orbit_hold_s, block=False)
                    logger.debug("EngageNav: orbit roll_right")
                if not self._dry_run:
                    self.last_nav_roll = {"ts": time.time(), "kind": "orbit",
                                          "dir": intent.direction, "err": None,
                                          "mode": intent.mode}

    def _seek_center_error_norm(self, bearing_deg: float) -> float:
        """Rear-sector commit/release for the reciprocal boundary bearing
        (HLDD 013 Actuation), ported from EngageNavigator._steer_intent —
        its own instance (self._seek_center_committed_sign), reusing only
        self._nav's configured thresholds, not its state, since the two must
        not reset each other on an unrelated mode switch.
        """
        abs_bearing = abs(bearing_deg)
        if self._seek_center_committed_sign is not None:
            if abs_bearing < self._nav.rear_release_deg:
                self._seek_center_committed_sign = None
            else:
                return self._seek_center_committed_sign
        if abs_bearing >= self._nav.rear_commit_deg:
            self._seek_center_committed_sign = 1.0 if bearing_deg >= 0 else -1.0
            return self._seek_center_committed_sign
        return max(-1.0, min(1.0, bearing_deg / 90.0))

    def _actuate_seek_center(self, dist, fwd, lat):
        """TACTIC_ATTACK_SUPPORT actuation (HLDD 013 Phase 1): roll away from
        the nearest map-boundary point on a tick where nothing else steers at
        all. Shadow-only until seek_center_enabled — logs what it would
        command instead, rate-limited like ADR 117 D9's blind-skip counters.
        """
        if lat is None or dist is None or dist > self._seek_center_trigger_frac:
            return
        # Reciprocal steering error in vector space — negate both components
        # before atan2, not bearing-plus-180 with manual wrap handling (same
        # reason MinimapEma smooths in (x, y) rather than on the angle).
        bearing_deg = math.degrees(math.atan2(-lat, -fwd))
        error_norm = self._seek_center_error_norm(bearing_deg)
        if not self._seek_center_enabled:
            self._seek_center_shadow_count += 1
            n = self._seek_center_shadow_count
            if n in (1, 10, 100) or n % 500 == 0:
                logger.info(
                    "SEEK CENTER[shadow]: would roll err=%.2f dist=%.2f (%d so far)",
                    error_norm, dist, n)
            return
        cmd = self._ctrl.orient_nose_to_target(error_norm, **self._seek_center_cfg)
        if cmd is not None:
            logger.debug("SEEK CENTER: roll_%s err=%.2f dist=%.2f", cmd, error_norm, dist)


class WaitingFallbackHandler:
    """GAME_WAITING confirmation: CANCEL scan, queue-diff fallback, PLAY re-click.

    Owns: `game_waiting_since`, `last_cancel_scan_ts`, `last_play_reclick_ts`,
    `play_ever_absent`, and the fallback score/consecutive counters.

    Ordering note (preserved from the tick loop): this runs after the FSM
    state-change block and before the GAME_END_B / GAME_STARTING_STALLED
    guards. It only acts in GAME_WAITING.
    """

    def __init__(self, analyzer, ctrl, mission_cfg, *, live_capture=None,
                 timeout_s: float = 180.0, cancel_scan_interval_s: float = 3.0,
                 lobby_manual=lambda: False):
        self._analyzer = analyzer
        self._ctrl = ctrl
        self._live_capture = live_capture
        # SAF-001.5: true while the operator holds the lobby; no PLAY re-click.
        self._lobby_manual = lobby_manual
        self._timeout_s = timeout_s
        self._cancel_scan_interval_s = cancel_scan_interval_s

        self._enabled = bool(mission_cfg.get("waiting_fallback_enabled", True))
        self._diff_threshold = float(mission_cfg.get("waiting_fallback_diff_threshold", 0.08))
        self._score_threshold = int(mission_cfg.get("waiting_fallback_score_threshold", 4))
        self._consecutive_required = int(
            mission_cfg.get("waiting_fallback_consecutive_required", 2))
        self._min_elapsed_s = float(mission_cfg.get("waiting_fallback_min_elapsed_s", 6.0))
        # Re-click interval when PLAY was absent (matchmaking may be active) vs
        # when PLAY stayed visible the whole time (the click clearly missed).
        self._reclick_interval = float(mission_cfg.get("play_reclick_interval", 45.0))
        self._reclick_missed_interval = float(
            mission_cfg.get("play_reclick_missed_interval", 10.0))

        self._waiting_since = 0.0
        self._last_cancel_scan_ts = 0.0
        self._last_reclick_ts = 0.0
        self._play_ever_absent = False
        self._score = 0
        self._consecutive = 0

    # -- state --------------------------------------------------------------

    def _reset_fallback(self):
        self._score = 0
        self._consecutive = 0

    def on_state_change(self, new_state, _prev_state=None):
        if new_state == GameState.GAME_WAITING:
            now = time.time()
            self._waiting_since = now
            self._last_cancel_scan_ts = now   # first scan after the interval, not immediately
            self._last_reclick_ts = now       # don't re-click immediately either
            self._play_ever_absent = False
        else:
            self._waiting_since = 0.0
        self._reset_fallback()

    @property
    def waiting_since(self) -> float:
        return self._waiting_since

    # -- tick ---------------------------------------------------------------

    def tick(self, frame, current_game_state) -> bool:
        """Returns True when the tick loop should `continue`."""
        if current_game_state != GameState.GAME_WAITING or self._waiting_since <= 0:
            return False
        # Code Review 019: the matchmaking panel's mode and map, read once.
        note_matchmaking = getattr(self._analyzer, "note_matchmaking_frame", None)
        if callable(note_matchmaking):
            note_matchmaking(frame)

        elapsed_waiting = time.time() - self._waiting_since
        # ADR 196 D8: "Matchmaking in progress. Unable to join." refused the
        # READY click, so nothing is queueing for us. Its dimmed lobby is what
        # QUEUE_FALLBACK took for matchmaking on 2026-11-19 22:00:47, and
        # GAME_STARTING then sat 150 s behind the dialog (no popup scan there).
        if self._analyzer.join_refused_recently():
            logger.info("GAME_WAITING: the READY was refused (Unable to join) — "
                        "back to GAME_LOBBY, not matchmaking (ADR 196 D8)")
            self._analyzer.trigger_event("waiting_timeout")
            self._waiting_since = 0.0
            self._reset_fallback()
            return True
        if elapsed_waiting > self._timeout_s:
            logger.warning(
                "GAME_WAITING timeout after %.0fs — CANCEL never detected; returning to GAME_LOBBY",
                elapsed_waiting)
            self._analyzer.trigger_event("waiting_timeout")
            self._waiting_since = 0.0
            self._reset_fallback()
            return False

        if time.time() - self._last_cancel_scan_ts < self._cancel_scan_interval_s:
            return False
        self._last_cancel_scan_ts = time.time()

        if self._analyzer.scan_region_for_cancel(frame):
            logger.info(
                "\033[92m✓ CANCEL detected (%.1fs) — matchmaking confirmed → GAME_STARTING\033[0m",
                elapsed_waiting)
            self._analyzer.trigger_event("cancel_detected")  # on_enter_GAME_STARTING fires game-starting loop
            self._reset_fallback()
            if self._live_capture is not None:
                # on_event("cancel_detected") already fired inside trigger_event via the
                # FSM_TRANSITION subscriber. Evaluate twice here with the explicit
                # pre-transition state so the debounce completes on this exact CANCEL
                # frame — relying on the subscriber's ordering is error-prone because
                # post-transition callbacks run before it.
                _now = time.time()
                self._live_capture.evaluate(frame, "GAME_WAITING", _now)
                self._live_capture.evaluate(frame, "GAME_WAITING", _now + 1e-6)
            return False

        crop = next((c for c in ("PLAY", "READY") if c in self._analyzer.crops), None)
        visible_crop = self._analyzer.scan_region_for_play_button(frame) if crop else None
        play_visible = visible_crop is not None
        if not play_visible:
            self._play_ever_absent = True

        self._score, self._consecutive, fallback_triggered, _ = update_waiting_fallback(
            self._analyzer,
            frame,
            elapsed_waiting,
            play_visible,
            self._score,
            self._consecutive,
            enabled=self._enabled,
            diff_threshold=self._diff_threshold,
            score_threshold=self._score_threshold,
            consecutive_required=self._consecutive_required,
            min_elapsed_s=self._min_elapsed_s,
            logger=logger,
        )

        if fallback_triggered:
            logger.info(
                "\033[92m✓ GAME_WAITING confirmed via QUEUE_FALLBACK (%.1fs) — "
                "matchmaking confirmed → GAME_STARTING\033[0m",
                elapsed_waiting,
            )
            self._analyzer.trigger_event("cancel_detected")
            self._reset_fallback()
            return True   # the extracted block ended in `continue`

        effective_interval = (self._reclick_interval if self._play_ever_absent
                              else self._reclick_missed_interval)
        if crop and time.time() - self._last_reclick_ts >= effective_interval:
            # Only re-click if PLAY/READY is actually visible — clicking PLAY while
            # matchmaking is in progress cancels it. If PLAY isn't visible the game
            # is still processing the previous click; leave it alone.
            if self._lobby_manual():
                # SAF-001.5: the PLAY on screen is the operator's to click.
                logger.debug("GAME_WAITING: CANCEL not found (%.1fs) — lobby manual, "
                             "not re-clicking", elapsed_waiting)
                self._last_reclick_ts = time.time()
            elif visible_crop == "READY" and self._analyzer.squad_leave_pending():
                # The red X is armed; a READY click now re-raises the dialog
                # it needs out of the way.
                logger.info(
                    "GAME_WAITING: CANCEL not found (%.1fs) and READY visible — "
                    "not re-clicking (squad leave pending)", elapsed_waiting)
                self._last_reclick_ts = time.time()
            elif visible_crop:
                reason = "click missed" if not self._play_ever_absent else "returned from matchmaking"
                logger.info(
                    "GAME_WAITING: CANCEL not found (%.1fs) and %s visible — re-clicking (%s)",
                    elapsed_waiting, visible_crop, reason)
                self._last_reclick_ts = time.time()
                self._play_ever_absent = False  # reset: treat next window as a fresh click
                self._ctrl.click_crop(self._analyzer.crops[visible_crop], block=False,
                                      count=1, region_name=visible_crop)
            else:
                logger.debug(
                    "GAME_WAITING: CANCEL not found (%.1fs) but PLAY not visible — "
                    "matchmaking in progress, waiting",
                    elapsed_waiting)
                self._last_reclick_ts = time.time()  # reset timer to avoid spamming OCR
        elif crop:
            logger.debug(
                "GAME_WAITING: CANCEL not found (%.1fs) — waiting %.1fs before re-click (%s)",
                elapsed_waiting, effective_interval - (time.time() - self._last_reclick_ts),
                "click missed" if not self._play_ever_absent else "returned from matchmaking")
        return False


class UnknownAnomalyRecorder:
    """ADR 074: archive screenshots of unclassifiable GAME_UNKNOWN episodes.

    A GAME_UNKNOWN state that persists past ``screenshot_after_s`` means the
    screen is showing something neither the classifier nor any calibrated
    popup crop recognises — the 2026-08-15 "Event refresh" stranding was
    diagnosed only because a screenshot happened to be taken afterwards.
    This recorder captures that evidence automatically: timestamped frames
    saved under ``dir`` for later triage and popup-crop calibration
    (``make add-crops``), so each new stranding variant can be added to
    stall handling instead of being lost when the session ends.

    Normal startup classification (~4 s in GAME_UNKNOWN) never triggers a
    capture. Follows the ADR 060 handler contract; owns only its own state.
    """

    def __init__(self, cfg: "dict | None", clock=time.time):
        import cv2  # heavy import kept local: recorder is constructed once
        self._cv2 = cv2
        cfg = cfg or {}
        self._after_s = float(cfg.get("screenshot_after_s", 30.0))
        self._recapture_s = float(cfg.get("recapture_interval_s", 120.0))
        self._max_per_episode = int(cfg.get("max_per_episode", 5))
        self._dir = str(cfg.get("dir", "test_screenshots/unknown_anomalies"))
        # Grace period after the FIRST dismissal attempt of an episode. Measured
        # from the first attempt, not the latest, so a popup that is detected and
        # re-clicked every cycle without clearing still gets captured as evidence
        # that handling failed.
        self._dismiss_grace_s = float(cfg.get("dismiss_grace_s", 20.0))
        # ADR 093: the screenshot cap used to silence the WARNING too, so the
        # 2026-08-24 livelock stopped complaining at 511s and ran another 100
        # minutes in silence. Captures stay capped — the fifth frame of an
        # unchanging screen adds nothing — but the complaint continues on a
        # doubling interval for as long as the condition holds.
        self._stuck_warn_interval_s = float(cfg.get("stuck_warn_interval_s", 300.0))
        self._stuck_warn_max_s = float(cfg.get("stuck_warn_max_interval_s", 1800.0))
        self._last_stuck_warn_ts = 0.0
        self._stuck_warns = 0
        self._clock = clock
        self._unknown_since = 0.0
        self._captured = 0
        self._last_capture_ts = 0.0
        # ADR 087: a classified state whose defining crops all read empty is
        # just as unclassifiable as GAME_UNKNOWN, but produced no evidence
        # because the capture was gated on the state name.
        self._blackout_since = 0.0
        self._blackout_last_ts = 0.0
        # LOBBY_STALL re-emits every 10s while the blackout lasts; allow three
        # missed beats before calling the episode over.
        self._blackout_idle_s = 30.0
        self._first_dismiss_ts = 0.0
        self._dismiss_attempts = 0
        self._dismiss_popups: "list[str]" = []
        self._cleared_popups: "list[str]" = []

    def on_state_change(self, current_game_state, _prev_game_state) -> None:
        if current_game_state == GameState.GAME_UNKNOWN:
            self._unknown_since = self._clock()
            self._captured = 0
            self._last_capture_ts = 0.0
        else:
            self._unknown_since = 0.0
        # ADR 087: any state change means classification is producing fresh
        # answers again, so a blackout episode cannot span it.
        self._blackout_since = 0.0
        self._blackout_last_ts = 0.0
        self._last_stuck_warn_ts = 0.0
        self._stuck_warns = 0
        # Dismissal history belongs to the episode: leaving GAME_UNKNOWN means
        # handling worked (or was never needed), so it must not carry forward.
        self._first_dismiss_ts = 0.0
        self._dismiss_attempts = 0
        self._dismiss_popups = []
        self._cleared_popups = []

    def note_lobby_stall(self) -> None:
        """Record a lobby blackout beat (ADR 087).

        The analyzer re-emits LOBBY_STALL every 10s while no lobby crop
        matches. A gap longer than ``_blackout_idle_s`` means the scan
        recovered, so the next beat opens a fresh episode.

        The clock starts at the FIRST beat, not at the true start of the
        blackout, so ``stuck_for`` understates the stall by the analyzer's own
        10s threshold. That is deliberate: it keeps this handler independent
        of that constant, and erring late never produces a spurious capture.
        """
        now = self._clock()
        if (self._blackout_since == 0.0
                or now - self._blackout_last_ts > self._blackout_idle_s):
            self._blackout_since = now
            self._captured = 0
            self._last_capture_ts = 0.0
            self._last_stuck_warn_ts = 0.0
            self._stuck_warns = 0
        self._blackout_last_ts = now

    def _blackout_active(self, now: float) -> bool:
        return (self._blackout_since != 0.0
                and now - self._blackout_last_ts <= self._blackout_idle_s)

    def note_dismiss_attempt(self, popup: str) -> None:
        """Record that popup dismissal was attempted during this episode.

        Called from the LOBBY_POPUP_CLICK handler. Suppresses the capture for
        ``dismiss_grace_s`` so a popup that IS handled never produces an
        anomaly screenshot; if the stall outlives the grace window the capture
        proceeds and names the popups that failed to clear it.
        """
        now = self._clock()
        if self._first_dismiss_ts == 0.0:
            self._first_dismiss_ts = now
        self._dismiss_attempts += 1
        if popup not in self._dismiss_popups:
            self._dismiss_popups.append(popup)

    def note_popup_absent(self) -> None:
        """Record that a popup scan completed with nothing on screen.

        Distinguishes "the dismissal failed" from "the dismissal worked but the
        screen is still unclassifiable". Without this the recorder infers
        failure from the state alone and mislabels a slow classification as a
        failed dismissal (observed live 2026-08-20).
        """
        if self._first_dismiss_ts:
            self._cleared_popups = list(self._dismiss_popups)
            self._first_dismiss_ts = 0.0
            self._dismiss_popups = []

    def _warn_still_stuck(self, now: float, episode: str, stuck_for: float) -> None:
        """Keep complaining after the screenshot cap (ADR 093).

        Silence must mean healthy. The interval doubles up to a ceiling so a
        multi-hour stall neither spams the log nor goes quiet.
        """
        interval = min(self._stuck_warn_interval_s * (2 ** self._stuck_warns),
                       self._stuck_warn_max_s)
        if self._last_stuck_warn_ts and now - self._last_stuck_warn_ts < interval:
            return
        self._last_stuck_warn_ts = now
        self._stuck_warns += 1
        logger.warning(
            "ADR093: %s STILL stuck after %.0fs (%.0f min) — screenshot cap "
            "%d reached, no further captures. Recovery has not worked.",
            episode, stuck_for, stuck_for / 60.0, self._max_per_episode)

    def tick(self, frame, current_game_state) -> "str | None":
        """Capture when GAME_UNKNOWN has persisted past the threshold.

        Returns the saved path (for tests/logging), else None. Never raises —
        a capture failure must not take down the tick loop.
        """
        if frame is None:
            return None
        now = self._clock()
        if current_game_state == GameState.GAME_UNKNOWN:
            if self._unknown_since == 0.0:
                # Startup enters GAME_UNKNOWN without a state-change callback —
                # arm the clock on first sight instead.
                self._unknown_since = now
                return None
            stuck_for = now - self._unknown_since
            episode = "GAME_UNKNOWN"
        elif self._blackout_active(now):
            # ADR 087: classified, but every defining crop reads empty.
            stuck_for = now - self._blackout_since
            episode = "%s blackout" % current_game_state.name
        else:
            return None
        if stuck_for < self._after_s:
            return None
        if self._captured >= self._max_per_episode:
            self._warn_still_stuck(now, episode, stuck_for)
            return None
        # Handling was attempted and may still be taking effect — a popup that
        # clears is not an anomaly, so hold the capture until the grace window
        # from the FIRST attempt expires.
        if self._first_dismiss_ts:
            grace_left = self._dismiss_grace_s - (now - self._first_dismiss_ts)
            if grace_left > 0:
                logger.debug(
                    "ADR074 anomaly: capture deferred %.0fs — dismissal of %s "
                    "attempted %dx, waiting to see if it clears",
                    grace_left, ", ".join(self._dismiss_popups) or "popup",
                    self._dismiss_attempts)
                return None
        if self._last_capture_ts and now - self._last_capture_ts < self._recapture_s:
            return None
        try:
            from datetime import datetime
            from pathlib import Path
            out_dir = Path(self._dir)
            if not capture_budget.admit(out_dir, "ADR074 anomaly capture"):
                return None
            out_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            slug = "unknown" if episode == "GAME_UNKNOWN" else "blackout"
            path = out_dir / f"{slug}_{stamp}_stuck{int(stuck_for)}s.png"
            if not self._cv2.imwrite(str(path), frame):
                logger.warning("ADR074 anomaly: screenshot write failed: %s", path)
                return None
        except Exception as e:
            logger.warning("ADR074 anomaly: screenshot capture failed: %s: %s",
                           type(e).__name__, e)
            return None
        self._captured += 1
        self._last_capture_ts = now
        if self._first_dismiss_ts:
            handling = ("dismissal of %s attempted %dx and did NOT clear it"
                        % (", ".join(self._dismiss_popups), self._dismiss_attempts))
        elif self._cleared_popups:
            handling = ("dismissal of %s cleared the popup (%dx) but GAME_UNKNOWN "
                        "persisted — cause is NOT popup handling"
                        % (", ".join(self._cleared_popups), self._dismiss_attempts))
        else:
            handling = "no calibrated popup crop matched — nothing to dismiss"
        logger.warning(
            "ADR074 anomaly: %s stuck for %.0fs (%s) — screenshot %d/%d "
            "saved to %s", episode, stuck_for, handling, self._captured,
            self._max_per_episode, path)
        return str(path)

class HealthDropoutRecorder:
    """ADR 080 d2: capture full frames during live-flight health OCR dropouts.

    An episode is one continuous confirmed-read gap past ``capture_after_s``
    while telemetry is live (stale telemetry means a death/menu gap — never
    captured). One frame per episode plus one recapture per
    ``recapture_interval_s`` for long episodes, capped per session. Mirrors
    the ADR 074 anomaly recorder contract: never raises, capture failure
    must not take down the tick loop.
    """

    def __init__(self, cfg: "dict | None", analyzer, clock=time.time):
        import cv2  # heavy import kept local: recorder is constructed once
        self._cv2 = cv2
        cfg = cfg or {}
        self._enabled = bool(cfg.get("enabled", True))
        self._after_s = float(cfg.get("capture_after_s", 5.0))
        self._recapture_s = float(cfg.get("recapture_interval_s", 60.0))
        self._max_per_session = int(cfg.get("max_per_session", 12))
        self._dir = str(cfg.get("dir", "test_screenshots/health_dropouts"))
        self._analyzer = analyzer
        self._clock = clock
        self._captured_total = 0
        self._episode_captured = False
        self._last_capture_ts = 0.0

    def tick(self, frame, current_game_state) -> "str | None":
        """Capture when a live-telemetry health gap has persisted past the
        threshold. Returns the saved path (for tests/logging), else None."""
        if not self._enabled or frame is None:
            return None
        if current_game_state != GameState.GAME_BATTLE:
            self._episode_captured = False
            return None
        gap = self._analyzer.health_confirmed_gap_s()
        if gap is None or gap < self._after_s:
            # A confirmed read (or no anchor yet) closed the episode.
            self._episode_captured = False
            return None
        if not self._analyzer.telemetry_hud_live():
            return None   # death/menu gap — not a dropout
        if self._captured_total >= self._max_per_session:
            return None
        now = self._clock()
        if self._episode_captured and now - self._last_capture_ts < self._recapture_s:
            return None
        try:
            from datetime import datetime
            from pathlib import Path
            out_dir = Path(self._dir)
            if not capture_budget.admit(out_dir, "ADR080 dropout capture"):
                return None
            out_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = out_dir / f"dropout_{stamp}_gap{int(gap)}s.png"
            if not self._cv2.imwrite(str(path), frame):
                logger.warning("ADR080 dropout: screenshot write failed: %s", path)
                return None
        except Exception as e:
            logger.warning("ADR080 dropout: screenshot capture failed: %s: %s",
                           type(e).__name__, e)
            return None
        self._captured_total += 1
        self._episode_captured = True
        self._last_capture_ts = now
        logger.info(
            "ADR080 dropout: health unconfirmed %.0fs with live telemetry — "
            "frame %d/%d saved to %s",
            gap, self._captured_total, self._max_per_session, path)
        return str(path)


class RespawnHealthStallRecorder:
    """ADR 137 D7: capture frames while health stays unconfirmed after a
    respawn, specifically the window `HealthDropoutRecorder` excludes.

    That recorder gates on `telemetry_hud_live()` and skips a "death/menu
    gap" on purpose — this window (mission not yet running, in GAME_BATTLE,
    health unconfirmed) *is* that gap. Investigating a live incident
    (2026-09-11) found every stall of this kind followed an ADR 136 heatdive
    death, with health OCR reading zero digits — not slowly, but completely
    — for the rest of the life; several ran long enough that the match
    itself ended before `mission_j20` ever restarted. This exists to show
    what the health crop actually looks like during that stretch, before
    guessing at a fix.

    `capture_after_s` must sit above ADR 062's documented normal respawn
    gap (+4 to +8s, corroborated by the shadow-detector session summary's
    own `fire_deltas_s`) — 8.0 fired on ordinary respawns; retuned to 30.0
    to target only the 60-153s extreme outliers this was actually built
    for (see ADR 137 D7 for the retuning record).
    """

    def __init__(self, cfg: "dict | None", analyzer, ctrl, clock=time.time):
        cfg = cfg or {}
        self._enabled = bool(cfg.get("enabled", True))
        self._after_s = float(cfg.get("capture_after_s", 30.0))
        self._recapture_s = float(cfg.get("recapture_interval_s", 20.0))
        self._max_per_session = int(cfg.get("max_per_session", 12))
        self._dir = str(cfg.get("dir", "test_screenshots/respawn_health_stalls"))
        self._analyzer = analyzer
        self._ctrl = ctrl
        self._clock = clock
        self._captured_total = 0
        self._episode_captured = False
        self._last_capture_ts = 0.0

    def tick(self, frame, current_game_state) -> "str | None":
        """Capture when health has stayed unconfirmed past the threshold
        while GAME_BATTLE is active but mission_j20 has not yet restarted.
        Returns the saved path (for tests/logging), else None."""
        if not self._enabled or frame is None:
            return None
        if current_game_state != GameState.GAME_BATTLE or self._ctrl.is_mission_running():
            # Mission running again, or state moved on — the episode is
            # over one way or another.
            self._episode_captured = False
            return None
        gap = self._analyzer.health_confirmed_gap_s()
        if gap is None or gap < self._after_s:
            self._episode_captured = False
            return None
        if self._captured_total >= self._max_per_session:
            return None
        now = self._clock()
        if self._episode_captured and now - self._last_capture_ts < self._recapture_s:
            return None
        try:
            import cv2  # heavy import kept local: recorder is constructed once
            from pathlib import Path
            out_dir = Path(self._dir)
            if not capture_budget.admit(out_dir, "ADR137 respawn stall capture"):
                return None
            out_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            path = out_dir / f"stall_{stamp}_gap{int(gap)}s.png"
            if not cv2.imwrite(str(path), frame):
                logger.warning("ADR137 respawn stall: screenshot write failed: %s", path)
                return None
        except Exception as e:
            logger.warning("ADR137 respawn stall: screenshot capture failed: %s: %s",
                           type(e).__name__, e)
            return None
        self._captured_total += 1
        self._episode_captured = True
        self._last_capture_ts = now
        logger.info(
            "ADR137 respawn stall: health unconfirmed %.0fs, mission not yet "
            "restarted — frame %d/%d saved to %s",
            gap, self._captured_total, self._max_per_session, path)
        return str(path)
