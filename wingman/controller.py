import contextlib
import ctypes
import functools
import logging
import math
import queue
import random
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable, NamedTuple

import cv2
from mss import mss

from .state import BATTLE_STATES, GameState, ROUND_START_STATES
from .perception import Perception
from .telemetry import STEEP_DIVE_MIN_SIN_DEFAULT, path_is_misread
from .config_schema import schema_default
from . import keybindings as _keybindings
from . import round_trial
from .actuator import Actuator
from .agreement_trial import AgreementTrial
from .hold_model import HoldModel, PictureClock
from .hold_tactic import HoldTactic
from .hotkeys import register_hotkeys as _register_hotkeys
from .controller_config import ControllerConfig
from .cue import play_cue
from .suppressed import log_suppressed
from .clear_path import PathGoal
from .gun_damage import GunDamageLog
from .lead_ring import LeadRingWatch, RingAimTrial, crosshair
from .rocket_lead import RocketLead
from .aimed_ability import AimedAbility, AimView
from .special_weapon import resolve_profile
from .pursuit_hold import HOLD as _HOLD_ARM, PursuitHoldTrial
from .round_trial import RoundTrial
from .pursuit_goal import GoalInputs, PursuitGoalRecord, goal as _pursuit_goal
from .golden_follow import FOLLOW, GoldenFollowTrial, PathAltitude, RingDescent
from .start_climb import StartClimbTrial
from .lead_aim import TargetLead
from .closing_brake import ClosingBrake
from .turn_brake import TurnBrake
from .moving_to_emote import MovingToEmote, hold_and_check
from .target_range import TargetRangeReader
from .weapon_range import WeaponRangeSwitch
from .crop_region import CropCoords, crop_centre
from .icon_steering import IconPoints, IconSteeringConfig, find_ring_icons
from .jet_name import mission_for_jet, profile_for_jet
from .air_superiority import find_control_point_marker, find_control_point_ring_icons
from .objective_tally import AIR_SUPERIORITY as TALLY_AIR_SUPERIORITY
from .objective_tally import RESUPPLY as TALLY_RESUPPLY
from .objective_tally import ObjectiveTally
from .priority_target import find_priority_marker, find_priority_ring_icons
from .resupply import (
    ControlledDescent,
    MissileUrgency,
    RESUPPLY_MIN_MISSILES_SPENT,
    ResupplyMarkerMemory,
    ResupplyPassWatch,
    find_resupply_marker,
    find_resupply_ring_icons,
    marker_nearer_than_target,
    resupply_preempts,
)
from .input_linux import (  # noqa: F401  — re-exported: conftest.py, move_game_window.py and tests import these from here
    _WINGMAN_XAUTH,
    _XKEY_ALIASES,
    _ensure_xauthority,
    _linux_click,
    _linux_key_event,
    _LinuxXTestKeyboard,
    _XKeyEvent,
    describe_key_source,
    maybe_install_linux_keyboard,
)

try:
    import keyboard as keyboard_module
except Exception:
    keyboard_module = None

logger = logging.getLogger(__name__)
# ADR 222: the arms of the pull-out floor trial.
PULLOUT_ROCK = "rock"
PULLOUT_FIXED = "fixed"
_RESUPPLY_SAMPLE_DIR = Path("tests/test-output/target_tracking")
# Who has the roll in place of the resupply run's own steering, for its log lines: a golden path
# (ADR 205) or the ring return (ADR 206 D8). scripts/airspace-shadow.py reads the path's lines.
_FOLLOW_ROLL_WHO = {"path": ("the golden-path follower", "ADR 205"),
                    "ring": ("the ring return", "ADR 206 D8")}

# Module-level so tests can monkeypatch `controller.keyboard_module` in one place.
keyboard_module = maybe_install_linux_keyboard(keyboard_module)

# ADR 098: the focus guard. Set by Controller.__init__ from config; None means
# no guard (every injection allowed), which is also the default.
focus_guard = None


def set_focus_guard(guard) -> None:
    """Install the process-wide focus guard (ADR 098)."""
    global focus_guard
    focus_guard = guard


def _press_key(key, owner: str = "") -> bool:
    """Inject a key press unless the focus guard forbids it (ADR 098).

    Returns True if the key was actually pressed. Callers keep their hold loop,
    their release, and their finally blocks either way: gating the control flow
    instead collapses a two-second hold into zero and, at the disengage-roll
    site, skipped the stop_search_and_destroy_loop() cleanup that a started loop
    depends on. Releasing a key that was never pressed is a harmless no-op.

    CR-018-09: the focus-gated press of the Actuator, kept under this name for
    its callers and tests.
    """
    return _actuator.press(key, owner, focus_gate=True)


def _may_inject(what: str = "key") -> bool:
    """Gate for every injection call site. Never raises.

    Gating happens HERE rather than at the 17 individual press sites: one place
    cannot be forgotten when a new tactic adds a keypress. Observation paths
    (on_press_key, add_hotkey, XRecord) are deliberately NOT gated — they read
    the operator's own keys and must keep working while focus is elsewhere,
    which is exactly when the operator is most likely to want the exit hotkey.
    """
    guard = focus_guard
    if guard is None:
        return True
    try:
        return guard.may_inject(what)
    except Exception:                        # noqa: BLE001 - never break the loop
        return True


# CR-018-09 Phase 1: every key press and release goes through this object. The
# lambdas read the module globals on each call, so tests that monkeypatch
# `keyboard_module` or `_may_inject` still intercept every press.
# Phase 2 (2026-09-27): the throttle is leased; see Actuator and _THROTTLE_YIELDS.
# The pitch keys too (2026-10-24): on 2026-10-23 another owner's release lifted
# the climb's nose-up 713 times (533 the pursuit's ADR 148 yield, 180 the spawn
# guard's hand-off), each costing the climb the rest of its 1.5 s pulse. Once
# one of them left a terrain pull-out 84 ms of its first pulse, and the
# aircraft hit the hillside about 4 s later, still 16 deg nose-down.
# The roll keys too (ADR 163): the missile evade holds roll-right through a pursuit,
# and the pursuit's yield releases its own tracking roll, which may be the same key.
_actuator = Actuator(lambda: keyboard_module, lambda what: _may_inject(what),
                     leased_keys=(_keybindings.AFTERBURNER_KEY,
                                  _keybindings.NOSE_UP_KEY, _keybindings.NOSE_DOWN_KEY,
                                  _keybindings.ROLL_LEFT_KEY, _keybindings.ROLL_RIGHT_KEY,
                                  # ADR 185: the flare roll and the evade both hold `;`.
                                  _keybindings.BARREL_ROLL_KEY))


def keys_wingman_holds() -> "tuple[str, ...]":
    """Keys wingman pressed and has not released (ADR 237 marks them in a takeover recording)."""
    return tuple(_actuator.held())


def flight_keys_held() -> "tuple[str, ...]":
    """The flight control keys (i, k, j, l) wingman holds down now (ADR 239)."""
    held = _actuator.held()
    return tuple(k for k in _keybindings.FLIGHT_CONTROL_KEYS if k in held)


def _press_special(ctrl, key: str, label: str, until, alongside):
    """Press `key` for a special weapon hold; return the release check to poll.

    With `alongside` (ADR 239) the key goes down only while one of those keys is
    down, and the Actuator lifts it with the last of them; the returned check then
    names "flight keys up" once it has, so the hold's thread ends there."""
    if ctrl._simulate_os_input:
        ctrl._record_action_intent("key_press", key=key, action=label)
        return until
    if not alongside:
        _press_key(key, owner=label)
        return until
    _actuator.press_alongside(key, label, alongside, focus_gate=True)

    def _until():
        if label not in _actuator.held().get(key, ()):
            return "flight keys up"
        return until()

    return _until

# A failed key RELEASE is the start of a stuck-key incident, and the key does not
# come back when this process dies: on Linux XTest key state lives in the X
# SERVER and survives for the whole session; on Windows the injected key stays
# down in the OS input queue until something releases it. The consequence is the
# same on both — uncommanded flight input the operator cannot clear — so the
# ERROR is unconditional and only the mechanism named in it is platform-specific.
_LATCH_NOTE = ("key may stay latched in the X server for this session"
               if sys.platform != "win32"
               else "key may stay held down in the Windows input queue")


class _Writer(NamedTuple):
    """Something that commands flight input over time (CR-018-10).

    ``stop`` takes the reason ("manual takeover", "shutdown"). ``threads``
    returns the thread handles to wait for at shutdown. ``spawned_by`` names
    the Controller methods whose threads this entry stops, which is what
    tests/test_flight_writers.py checks every thread this module starts against.
    """
    name: str
    stop: "Callable[[str], None]"
    threads: "Callable[[], tuple]"
    spawned_by: "tuple[str, ...]" = ()


# Shared by every thread cleanup() waits for. The stops are all set before the
# first join, so the threads wind down in parallel and the slowest one decides.
_WRITER_JOIN_BUDGET_S = 4.0


# Key bindings and the emote list live in keybindings.py so they are findable
# without reading the controller. Re-exported here because callers and tests
# import them from this module.
from .keybindings import (                                          # noqa: F401
    AFTERBURNER_KEY,
    AIRBRAKE_KEY,
    ALT_FLIGHT_KEYS,
    MANUAL_TAKEOVER_KEY,
    AUTO_MISSION_KEY,
    FULL_MAP_KEY,
    CANCEL_MISSION_KEY,
    CAPTURE_SCREEN_SHOT,
    DEPLOY_FLARES_KEY,
    EMOTES,
    FINISH_ROUND_THEN_EXIT,
    FIRE_ACTIVE_WEAPON,
    FIRE_MACHINE_GUN,
    GOOD_LUCK_EMOTE_KEY,
    MOVING_TO_EMOTE_KEY,
    MISSION_J20_KEY,
    MISSION_ACS_KEY,
    NOSE_DOWN_KEY,
    NOSE_UP_KEY,
    PADLOCK_CAMERA,
    ROLL_LEFT_KEY,
    ROLL_RIGHT_KEY,
    SIMULATE_RESPAWN_KEY,
    SPECIAL_ABILITY,
    SWITCH_WEAPON,
    TOGGLE_WEAPON_LOOP_KEY,
    AUXILIARY_FEATURE_KEY,
    YAW_LEFT,
    BARREL_ROLL_KEY,
    FLIGHT_CONTROL_KEYS,
    _WATCHED_MANEUVER_KEYS,
)

# SAF-001: the manual-takeover keys. These must always reach the hotkey handler,
# including on the injection display where wingman presses them itself —
# SAF-001.1's echo discrimination, not a display filter, decides whether a press
# was wingman's own.
TAKEOVER_KEYS = ((MANUAL_TAKEOVER_KEY, NOSE_UP_KEY, NOSE_DOWN_KEY,
                  ROLL_LEFT_KEY, ROLL_RIGHT_KEY) + tuple(ALT_FLIGHT_KEYS))

# SAF-001.5: an Enter this soon after the previous one is auto-repeat, not a
# second press. The same half second the other toggle hotkeys debounce with.
LOBBY_ENTER_REPEAT_S = 0.5

# AUTO_MISSION_KEY ('n'): how often and how long the key reads the screen for a
# lit PLAY or READY. A lobby still loading shows the button greyed for up to
# about 3 s (2026-12-06 frames, ADR 209 D5).
LOBBY_KEY_POLL_S = 0.3
LOBBY_KEY_SCAN_S = 5.0

# SAF-001.5: the states in which the game shows the lobby screen, where Enter
# turns lobby manual on. Not GAME_LOBBY alone: after the operator cancels
# matchmaking the FSM reads GAME_STARTING for the ~6 s ADR 102 takes to see PLAY
# come back, and GAME_WAITING lasts until CANCEL shows. Enter there claimed the
# round (SAF-001.4), the claim lapsed in GAME_LOBBY, and wingman clicked PLAY
# under the operator (2026-12-01 05:45:50 and 05:46:09; three Enters in
# GAME_WAITING after them were ignored). A battle that begins under the hold is
# still the operator's round, so the claim loses nothing here.
LOBBY_MANUAL_STATES = frozenset({
    GameState.GAME_LOBBY,
    GameState.GAME_WAITING,
    GameState.GAME_STARTING,
    GameState.GAME_STARTING_STALLED,
})

# SAF-007: every key wingman injects anywhere must be in this list, or it is
# left pressed when the process dies. ADR 099 gives it a second job — these are
# the keys the hotkey listener must IGNORE on the injection display, because
# there they are wingman's own keystrokes rather than the operator's.
INJECTABLE_KEYS = (
    NOSE_UP_KEY, NOSE_DOWN_KEY, ROLL_LEFT_KEY, ROLL_RIGHT_KEY,
    YAW_LEFT, AFTERBURNER_KEY, AIRBRAKE_KEY, AUXILIARY_FEATURE_KEY,
    DEPLOY_FLARES_KEY, FIRE_MACHINE_GUN, FIRE_ACTIVE_WEAPON,
    PADLOCK_CAMERA, SPECIAL_ABILITY, GOOD_LUCK_EMOTE_KEY,
    MOVING_TO_EMOTE_KEY, SWITCH_WEAPON,
    'escape',
)


def _tap_emote(ctrl: "Controller") -> None:
    """ADR 245: press the "Moving to" emote for `ctrl`. Recorded as an intent. Unless
    input is simulated, a thread of its own holds the key for hold_s through the
    Actuator (whose veto refuses it in a takeover), looks for the bubble
    check_after_s later and presses again without one, so the steering cycle
    does not wait."""
    ctrl._record_action_intent("key_tap", key=MOVING_TO_EMOTE_KEY, action="moving_to_emote")
    if ctrl._simulate_os_input or not keyboard_module:
        return
    emote, capture = ctrl._moving_to_emote, ctrl._capture
    threading.Thread(
        target=hold_and_check, name="moving_to_emote", daemon=True,
        args=(lambda: _actuator.press(MOVING_TO_EMOTE_KEY, "moving_to_emote", focus_gate=True),
              lambda: _actuator.release(MOVING_TO_EMOTE_KEY, "moving_to_emote"),
              emote.hold_s, capture.grab_from_thread if capture is not None else None,
              emote.check_after_s, emote.retries)).start()


def _emote_tick(ctrl: "Controller", goal: "str | None", resupply_marker=None,
                priority_marker=None) -> None:
    """ADR 245, every pursuit cycle, from the goal the pursuit steers by
    (`pursuit_goal.goal`, the PURSUITGOAL line): an objective to mark is a
    "target", the "resupply" marker or a "priority" (marked) objective; follow,
    climb-out and search mark nothing. Also whether the tracker has forgotten
    its target (ACQUIRING: a fresh lock comes next), and how far the objective
    is from the crosshair: the tracker's marker for a target, else that goal's
    marker (frame pixels). In a pursuit only the pursuit loop
    updates the tracker, so its mode and observation are this cycle's. And the
    range reader's count of switches to another aircraft (D15)."""
    kind = goal if goal in ("target", "resupply", "priority") else None
    point = resupply_marker if kind == "resupply" else priority_marker
    tracker = ctrl._target_tracker
    mode = getattr(getattr(tracker, "mode", None), "name", None)
    ex = ey = None
    if kind == "target":
        last = getattr(tracker, "last_observation", None)
        obs = (last() if callable(last) else None) or {}
        ex, ey = obs.get("error_norm"), obs.get("error_norm_y")
    elif kind is not None and point is not None:
        half_w, half_h = ctrl.region[2] / 2.0, ctrl.region[3] / 2.0
        ex, ey = (point.x - half_w) / half_w, (point.y - half_h) / half_h
    aim = max(abs(ex), abs(ey)) if ex is not None and ey is not None else None
    identity = getattr(ctrl._target_range, "identity", None)   # D15: a switch by range
    ctrl._moving_to_emote.tick(kind, time.time(),
                               forgot=mode in ("ACQUIRING", "SEARCHING"), aim=aim,
                               switches=getattr(identity, "switches", None))

# The steering axis each tracking key moves and its sign for wingman/hold_model.py:
# +1 is the key that lowers a positive tracker error (target right of, or below,
# the centre).
_HOLD_AXIS_KEYS = {
    ROLL_RIGHT_KEY: ("roll", 1), ROLL_LEFT_KEY: ("roll", -1),
    NOSE_DOWN_KEY: ("pitch", 1), NOSE_UP_KEY: ("pitch", -1),
}
# The hold functions press and let go in milliseconds; a wait this long means
# an injection call is stuck, and the caller moves on without the lock.
_HOLD_LOCK_TIMEOUT_S = 2.0


def _hold_state(method):
    """Run a method that changes the tracking holds under `Controller._hold_lock`.

    The timed release (`tracking.hold_model`) lets a key go from a timer thread
    while the steering loop, a cancel or a takeover may be changing the same
    hold. Without the lock a release landing between another thread's press and
    its state write leaves a key down that nothing knows about.
    """
    @functools.wraps(method)
    def locked(self, *args, **kwargs):
        if not self._hold_lock.acquire(timeout=_HOLD_LOCK_TIMEOUT_S):
            logger.warning("Controller: %s skipped, hold lock busy for %.1fs",
                           method.__name__, _HOLD_LOCK_TIMEOUT_S)
            return None
        try:
            return method(self, *args, **kwargs)
        finally:
            self._hold_lock.release()
    return locked


# Region name constants — used as log labels in click_grid_region and elsewhere.
# Defining them as constants means the string is written once; a rename is a
# single-line change here rather than a grep-and-replace across the codebase.
REGION_GOOD_LUCK         = "good_luck"
REGION_EVENT_REFRESH     = "event_refresh"
REGION_PLAY_BUTTON       = "PLAY"
REGION_CLICK_TO_CONTINUE = "click_to_continue"
REGION_REVEAL_ALL        = "REVEAL_ALL"
REGION_TAP_HERE          = "TAP_HERE_TO_CONTINUE"
REGION_UNLOCK_CLOSE      = "UNLOCK_CLOSE"
REGION_FINAL_CONTINUE    = "FINAL_CONTINUE"

def _summarise_turn(samples) -> str:
    """One line describing what the airframe did during a boundary turn.

    Reports the RANGE of each channel rather than its start and end: a turn that
    swung the nose through 90 degrees and came back reads as no change on
    endpoints alone, and that is precisely the ambiguity ADR 107 V9 needs
    resolved.
    """
    usable = [s for s in samples if s[0] is not None]
    if not usable:
        return "attitude n/a (no fresh telemetry during the turn)"
    pitch = [s[0] for s in usable]
    spd = [s[1] for s in usable if s[1] is not None]
    alt = [s[2] for s in usable if s[2] is not None]
    parts = [f"nose {min(pitch):+.0f}..{max(pitch):+.0f}deg "
             f"(swing {max(pitch) - min(pitch):.0f})"]
    if spd:
        parts.append(f"speed {min(spd):.0f}..{max(spd):.0f}")
    if alt:
        parts.append(f"alt {min(alt):.0f}..{max(alt):.0f}")
    # n is DISTINCT telemetry readings, not loop ticks — a turn shorter than the
    # ~3 s telemetry cadence can only ever produce one, and "swing 0, n=1" means
    # "not measured", not "did not rotate".
    parts.append(f"n={len(usable)}")
    return ", ".join(parts)


def _side_of(err: "float | None") -> "str | None":
    """The side a horizontal error points to, or None for no error."""
    if err is None or err == 0:
        return None
    return "left" if err < 0 else "right"


def _down_pulse_s(angle: "float | None", limit: "float | None", routine_s: float,
                  configured_s: float) -> float:
    """A routine climb's nose-down pulse, sized to how far past the pitch limit
    the path is (ADR 171): `routine_s` at the limit, one more `routine_s` per 15
    deg past it, never past the configured pulse. Under its own limits the J-20
    needed both ends: 1.5 s pulses stacked from +33 to -24 deg, and 0.5
    s ones left it at +72 deg and coasting to a stall. Unknown angle or
    limit: `routine_s`. Where routine and configured are the same, so is this."""
    if angle is None or limit is None or angle <= limit:
        return routine_s
    return min(max(configured_s, routine_s), routine_s * (1.0 + (angle - limit) / 15.0))


def _path_goal(resupply_marker, priority_marker, priority_kind, target_obs):
    """What the pursuit flies at this cycle, for the clear-path planner (Code
    Review 019 step 3d): the marker that has the steering, else the tracked
    target, else nothing. Each argument is None unless it has the steering."""
    if resupply_marker is not None:
        return PathGoal("resupply", float(resupply_marker.x), float(resupply_marker.y),
                        (int(resupply_marker.width), int(resupply_marker.height)))
    if priority_marker is not None:
        return PathGoal("crown" if priority_kind == "priority_target" else "control point",
                        float(priority_marker.x), float(priority_marker.y),
                        (int(priority_marker.width), int(priority_marker.height)))
    if target_obs is not None and target_obs.get("centroid_x") is not None:
        return PathGoal("target", float(target_obs["centroid_x"]),
                        float(target_obs["centroid_y"]))
    return None


def _alarm_clip(plan) -> "str | None":
    """The black-box clip a plan asks for, or None (Code Review 019 cycles 5
    and 7): ESCAPE on any goal, DETOUR on an objective, and the wall behind the
    resupply marker under the planner's `wall_warn_s`, so the pickups that
    survive a close wall are seen as well as the ones that do not.

    Not DETOUR on a target: none of the clips labelled on 2026-10-15 showed
    terrain the chase was in danger from, and they took most of the budget."""
    if plan is None:
        return None
    if plan.mode == "ESCAPE" or (plan.mode == "DETOUR" and plan.goal.kind != "target"):
        return "%s-%s" % (plan.mode.lower(), plan.goal.kind.replace(" ", "-"))
    if plan.wall_close and plan.goal.kind == "resupply":
        return "wall-resupply"
    return None


def _fmt_marker_size(marker) -> str:
    """`WxH` of this cycle's own sighting of a marker, `-` without one.

    Code Review 019 step 3b: a marker drawn larger as the aircraft closes may
    give the goal's own time to contact, which the logs could not show while
    they carried its size only at the last sighting."""
    if marker is None:
        return "-"
    return "%dx%d" % (int(marker.width), int(marker.height))


def _last_known_side(last_lock_ts: "float | None", last_lock_err: "float | None",
                     icon_points: "IconPoints | None") -> "str | None":
    """HLDD 015 blind search: the side of whichever was seen last, the lock or
    the ring icon's points; None when neither gives a side."""
    icon_side = None
    if icon_points is not None and icon_points.turn_pts != 0:
        icon_side = "left" if icon_points.turn_pts < 0 else "right"
    icon_ts = icon_points.last_icon_ts if icon_points is not None else None
    if icon_side is not None and icon_ts is not None \
            and (last_lock_ts is None or icon_ts > last_lock_ts):
        return icon_side
    return _side_of(last_lock_err) or icon_side


def _resume_delay(resume_delay_s: float, last_err: "float | None",
                  centre_err: "float | None",
                  centre_delay_s: "float | None") -> "tuple[float, bool]":
    """How long a miss after a lock waits before the search resumes, and whether
    the near-centre extension applied (see Controller.roll_on_miss)."""
    near_centre = (last_err is not None and centre_err is not None
                   and centre_delay_s is not None and abs(last_err) <= centre_err)
    return (max(resume_delay_s, centre_delay_s) if near_centre else resume_delay_s), near_centre


class _EngagementTally:
    """Counters behind the one-line `PURSUIT SUMMARY` / `DIVE SUMMARY` INFO log
    (action item 001, Cycle 7, 2026-09-24).

    Why: the pursuit's outcome — did it get a lock, how soon, did a missile
    leave — could only be rebuilt from DEBUG `TRACKPICK` lines plus `Ammo
    missiles:` transitions, and the rebuild is unreliable (a rack switch reads as
    a 6-to-2 "launch"; INFO-level sessions carry no `TRACKPICK` at all). One line
    per engagement, at INFO, makes the metric durable and comparable across
    sessions. Measured motivation: the same tracker gave 5% locked scans in one
    session and 15% in the next, so per-session outcomes need a denominator that
    is logged, not reconstructed.

    `scan()` is called once per loop cycle with the tracker's `visible` and the
    raw missile-ammo reading. The ammo figures are raw HUD readings, so across a
    rack switch `ammo_last` belongs to the other rack — the line says whether
    this loop pressed the switch (a press made by the caller before the loop
    started is not counted). Logging only: nothing here feeds a decision.
    """

    def __init__(self, clock=time.time) -> None:
        self._clock = clock
        self._t0 = clock()
        self.scans = 0
        self.locked = 0
        self.first_lock_s: "float | None" = None
        self.ammo_first: "int | None" = None
        self.ammo_last: "int | None" = None
        # HLDD 015 icon shadow: steering ticks with no lock, those with a ring
        # icon, and seconds the icon law would have been steering. Reported
        # only once icon_tick() has run, so the line is unchanged without it.
        self.icon_enabled = False
        self.icon_unlocked = 0
        self.icon_seen = 0
        self.icon_steer_s = 0.0
        self._icon_prev: "tuple[float, str] | None" = None
        # Seconds the machine gun was held on a centred target; reported only
        # when the pursuit's gun_on_centre is on.
        self.gun_enabled = False
        self.gun_s = 0.0

    def icon_tick(self, unlocked: bool, has_icon: bool, rung: str) -> None:
        now = self._clock()
        self.icon_enabled = True
        if self._icon_prev is not None and self._icon_prev[1] == "icon":
            self.icon_steer_s += now - self._icon_prev[0]
        self._icon_prev = (now, rung)
        if unlocked:
            self.icon_unlocked += 1
            self.icon_seen += bool(has_icon)

    def scan(self, visible, ammo) -> None:
        self.scans += 1
        if visible:
            self.locked += 1
            if self.first_lock_s is None:
                self.first_lock_s = self._clock() - self._t0
        if ammo is not None:
            if self.ammo_first is None:
                self.ammo_first = ammo
            self.ammo_last = ammo

    def line(self, kind: str, end: str, switched: bool) -> str:
        share = 100.0 * self.locked / self.scans if self.scans else 0.0
        first = "-" if self.first_lock_s is None else "%.1fs" % self.first_lock_s
        ammo = "-" if self.ammo_first is None else "%d->%d" % (self.ammo_first, self.ammo_last)
        line = ("%s SUMMARY: end=%s dur=%.1fs scans=%d locked=%d (%.0f%%) "
                "first_lock=%s ammo=%s switched=%s"
                % (kind, end, self._clock() - self._t0, self.scans, self.locked,
                   share, first, ammo, "yes" if switched else "no"))
        if self.icon_enabled:
            line += " icon=%d/%d icon_steer=%.1fs" % (
                self.icon_seen, self.icon_unlocked, self.icon_steer_s)
        if self.gun_enabled:
            line += " gun=%.1fs" % self.gun_s
        return line


class Controller:
    def __init__(
        self,
        region,
        *,
        config: "ControllerConfig | None" = None,
        analyzer=None,
        capture=None,
        exit_event=None,
        on_auto_mission_key=None,
        crops: "dict[str, CropCoords] | None" = None,
    ):
        """Wire the controller.

        Collaborators are explicit arguments; every tuned value lives in
        `config` (Future 002 A-02 — this signature was 21 parameters, four of
        them raw `*_cfg` dicts appended one per feature).

        The config fields are unpacked to locals below under their historical
        names. That is deliberate: it confines this change to the signature and
        keeps the ~460-line body — and the behaviour the gates cover — byte
        identical, so the parameter-object change cannot hide a semantic one.
        """
        self.config = config if config is not None else ControllerConfig()
        _c = self.config
        fire_button = _c.fire_button
        fire_hold_seconds = _c.fire_hold_seconds
        weapon_loop_interval = _c.weapon_loop_interval
        target_painting_mode = _c.target_painting_mode
        simulate_os_input = _c.simulate_os_input
        disable_hotkeys = _c.disable_hotkeys
        capture_with_overlay = _c.capture_with_overlay
        starting_max_wait_s = _c.starting_max_wait_s
        good_luck_wait_s = _c.good_luck_wait_s
        good_luck_bypass_on_alive = _c.good_luck_bypass_on_alive
        capture_stale_inject_s = _c.capture_stale_inject_s
        j20_turn_guard_s = _c.j20_turn_guard_s
        telemetry_cfg = _c.telemetry
        missile_evade_cfg = _c.missile_evade
        climb_cfg = _c.climb
        afterburner_cruise_cfg = _c.afterburner_cruise
        stall_prevention_cfg = _c.stall_prevention
        fuel_cfg = _c.fuel
        padlock_center_cfg = _c.padlock_center_indicator

        # region is (left, top, width, height)
        self.region = region
        self.fire_button = fire_button
        self.fire_hold_seconds = float(fire_hold_seconds or 0.0)
        self._firing_lock = threading.Lock()
        self._mission_lock = threading.Lock()
        self._mission_complete = threading.Event()
        self._mission_cancel = threading.Event()
        # CR-018-19: the cancel token. cancel_mission() bumps the generation, and
        # an automatic launch captures it before starting the mission's thread;
        # see _claim_mission_cancel.
        self._mission_generation = 0
        self._mission_generation_lock = threading.Lock()
        self._exit_event = exit_event  # Event to signal program exit
        # ADR 094: deferred exit. Set by the FINISH_ROUND_THEN_EXIT hotkey and
        # read by the main loop at its safe point. An Event rather than a bool
        # because the hotkey toggles it from the listener thread.
        self._finish_round_event = threading.Event()
        # ADR 099: set only by the Backspace hotkey. exit_requested cannot stand
        # in for this — SIGTERM and the startup-stall exit set that too, and the
        # stall path deliberately leaves the game up for inspection.
        self._operator_stop_event = threading.Event()
        # ADR 099: second Backspace, pressed during standby, closes MetalStorm
        # and the nested display. Separate from the stop event so the first
        # press cannot be mistaken for the second.
        self._close_all_event = threading.Event()
        self._last_exit_press = 0.0
        # Set once the backspace hotkey is actually registered below — None
        # if registration was skipped (disable_hotkeys, no keyboard access).
        self._exit_script_hotkey = None
        self._finish_round_hotkey = None
        self._last_mission = None
        self._last_mission_lock = threading.Lock()
        # CR-018-15: read and commanded only through the Perception port.
        self._analyzer: "Perception | None" = analyzer
        # CR-018-09 Phase 2: the Actuator's throttle leases ask this controller.
        _actuator.set_hold_policy(self._owner_may_hold)
        # ADR 224: and every press passes SAF-001's rule there, whoever presses.
        _actuator.set_press_veto(self._press_veto)
        self._capture = capture
        self._on_auto_mission_key = on_auto_mission_key
        self._last_auto_mission_key_ts = 0.0
        # Battle-state guard arm timestamp for the double-press force (see
        # _on_auto_mission_hotkey).
        self._auto_mission_force_armed_ts = 0.0
        # The AUTO_MISSION_KEY's screen read, on a thread of its own so the key
        # listener is not held for its OCR.
        self._lobby_key_scan: "threading.Thread | None" = None
        self._crops: "dict[str, CropCoords]" = crops or {}
        self._auto_respawn_restart = True  # cleared by manual End press; restored when a mission starts
        # SAF-001.4 (operator, 2026-10-30): a takeover by MANUAL_TAKEOVER_KEY
        # (Enter) holds the aircraft for the rest of the round: a respawn keeps
        # it in GAME_BATTLE_MANUAL. Set ahead of the battle, it claims the coming
        # round (take_claimed_round). Cleared by the handback key and when the
        # round is over or never began (note_round_state).
        self._manual_round_hold = threading.Event()
        # SAF-001.5 (operator, 2026-11-30): Enter in GAME_LOBBY hands the
        # operator the lobby — wingman clicks nothing there until Enter again.
        # If a battle begins first, it becomes the round hold above.
        self._lobby_manual_hold = threading.Event()
        self._last_lobby_enter_ts = 0.0   # every Enter the toggle saw, for auto-repeat
        self._last_battle_enter_ts = 0.0  # every Enter in battle, for auto-repeat (SAF-001.4)
        self._game_battle_since = 0.0  # timestamp of last GAME_BATTLE entry; used by grace period guard
        self._ready_button_region = 0  # grid region number for the ready-button click; 0 = not configured
        self._popup_last_clicked: "dict[str, float]" = {}  # popup name → timestamp of last click

        # Padlock camera cooldown: set when the key is pressed manually
        self._padlock_cooldown_until = 0.0
        # ADR 136 / ADR 140: last-known padlock state — PADLOCK_CAMERA is a
        # pure toggle with no on/off argument, so this is the only way to
        # know which way a press just flipped it. None = Unknown (never
        # confirmed, or confidence lost since the last press). Driven by
        # ADR 140's three signals: stop_eject_sequence (respawn) sets False,
        # any padlock_camera() call or manual press sets None, and the
        # mission/weapon/center-dot fusion in note_padlock_center_dot sets
        # False. Never set True by anything today — no positive detector
        # exists yet (ADR 140 Non-Goal 1).
        self._padlock_engaged: "bool | None" = None
        # ADR 140 D4: wall-clock timestamp the current all-three-true
        # streak (mission running, secondary weapon active, center dot
        # detected) started, or None while any leg is false.
        self._padlock_dot_streak_since: "float | None" = None
        self._padlock_dot_confirm_s = float(padlock_center_cfg.get("confirm_seconds", 2.0))
        # Operator directive, 2026-09-20: a real dive
        # pressed this correction 13 times in a row, once per tick, for the
        # whole rest of the dive — the toggle is a fixed-cost action (either
        # it worked or camera state is genuinely stuck some other way), not
        # something that gets more likely to succeed by repeating it
        # forever. Capped per dive, reset alongside _eject_weapon_switched
        # (both the dive-start and stop_eject_sequence reset sites).
        self._padlock_unknown_correction_max = int(
            padlock_center_cfg.get("max_correction_attempts", 3))
        self._padlock_unknown_correction_attempts = 0

        # Target tracking: timestamp of last orient_nose_to_target command
        self._last_orient_ts: float = 0.0
        # HLDD 005 pitch axis (2026-09-21): independent cooldown timestamp,
        # separate from roll's _last_orient_ts above — a roll command in
        # flight must never delay a pitch command or vice versa, since the
        # two act on different keys and can legitimately overlap.
        self._last_pitch_orient_ts: float = 0.0
        # HLDD 005 Sustained-Hold Actuation (2026-09-23): hold a key until the
        # tracked condition changes instead of computing a bounded tap —
        # Controller.boundary_turn_mode's own shape, applied to tracking.
        # Gated by tracking.sustained_hold_enabled (default False): both
        # orient_nose_to_target and orient_pitch_to_target keep their exact
        # existing tap-and-cooldown behavior when this is False, so nothing
        # here changes anything until a live trial enables it. Held-key state
        # only, no config value — the config value that matters is the one
        # flag below.
        self._sustained_hold_enabled = bool((_c.tracking or {}).get("sustained_hold_enabled", False))
        self._roll_held: "str | None" = None
        # ADR 176 (shadow): the steer guard's last (withhold_down, flip_roll), for edge logging.
        self._steer_guard_verdict: "tuple[bool, bool] | None" = None
        # Which of "search" (no target — operator directive, hold
        # ROLL_LEFT_KEY until one reappears) or "target" (holding toward a
        # real, currently-visible target) the roll hold above is for — needed
        # so reacquisition after a search hold is always a fresh decision,
        # never a silent no-op because the physical key already happens to
        # match. Pitch has no search default (operator specified roll only),
        # so pitch does not need an equivalent.
        self._roll_hold_reason: "str | None" = None
        self._pitch_held: "str | None" = None
        # CR-018-01: lead time for the sustained pitch hold's early release.
        # A hold is let go when the error, extrapolated this far ahead at its
        # measured rate, is inside the deadband or past centre — the nose
        # coasts the rest of the way instead of overshooting. Measured before
        # (2026-09-25 session): 63% of HOLD[pitch] endings were a direct
        # up/down reversal. 0 restores release-only-inside-the-deadband.
        # Named guess: about one pursuit steering tick plus the key's lag.
        self._pitch_lead_s = max(0.0, float((_c.tracking or {}).get("pitch_lead_s", 0.15)))
        # (timestamp, error_norm_y) of the previous pitch sample, for the rate.
        self._pitch_last_sample: "tuple[float, float] | None" = None
        # tracking.hold_model (wingman/hold_model.py): the picture answers a
        # steering key about a quarter of a second late, so a target hold is
        # timed from the error and the key time not yet in the picture, and a
        # timer lets the key go. Off, the holds end as before: in the deadband,
        # or on pitch_lead_s above.
        _hm = (_c.tracking or {}).get("hold_model") or {}

        def _hm_get(key):
            return _hm.get(key, schema_default("tracking.hold_model." + key))
        self._hold_min_pulse_s = max(0.0, float(_hm_get("min_pulse_s")))
        self._hold_models: "dict[str, HoldModel]" = {}
        if bool(_hm_get("enabled")):
            _lag = float(_hm_get("lag_s"))
            self._hold_models = {
                axis: HoldModel(
                    rate, _lag, learn_rate=bool(_hm_get("learn_%s_rate" % axis)),
                    rate_min=rate * float(_hm_get("learn_rate_min")),
                    rate_max=rate * float(_hm_get("learn_rate_max")))
                for axis, rate in (("roll", float(_hm_get("roll_rate"))),
                                   ("pitch", float(_hm_get("pitch_rate"))))
            }
        # Guards _roll_held, _roll_hold_reason, _pitch_held and the timers
        # below (see _hold_state). Re-entrant: the hold methods call each other.
        self._hold_lock = threading.RLock()
        self._hold_timers: "dict[str, threading.Timer | None]" = {"roll": None, "pitch": None}
        # ADR 136: TargetTracker reference, wired in from main.py after both
        # objects exist (Controller cannot construct it — it needs the
        # Analyzer-independent HSV/contour config TrackingHudHandler owns).
        # None until set_target_tracker() is called; the eject heatdive loop
        # no-ops when it is None.
        self._target_tracker = None
        # HLDD 005 fix (2026-09-21): HudRenderer reference, wired in from
        # main.py alongside set_target_tracker — same reason (Controller
        # doesn't own or construct it; TrackingHudHandler does). None until
        # set_hud_renderer() is called; the eject heatdive loop simply skips
        # HUD rendering when it is None, same fail-open shape as a missing
        # target tracker.
        self._hud_renderer = None
        # Code Review 019 step 3a: terrain perception on the pursuit's own
        # frames (clear_path.PathPerception), wired from main.py for live runs.
        # None: the pursuit takes no view and the HUD keeps the main tick's.
        self._path_perception = None
        # Cycle 11: relative depth from a monocular model (depth_view.DepthPerception),
        # wired from main.py for live runs. Shadow: logged and drawn only.
        self._depth_perception = None
        # Step 3e: which goals the planner's aim steers, by kind ("resupply",
        # "control point", "crown", "target"). Off in the schema.
        _steer = (getattr(_c, "clear_path", None) or {}).get("steer") or {}
        self._clear_path_steer = {
            kind: bool(_steer.get(key, schema_default(f"clear_path.steer.{key}")))
            for kind, key in (("resupply", "resupply"), ("control point", "control_point"),
                              ("crown", "crown"), ("target", "target"))}
        self._path_steer_logged = 0.0
        self._path_steer_mode: "str | None" = None
        # Cycle 9: the airbrake on the approach to the resupply marker
        # (`approach_brake`), dosed on each fresh speed reading. Off in the schema.
        _brake = getattr(_c, "approach_brake", None) or {}
        self._approach_brake_cfg = {
            key: _brake.get(key, schema_default(f"approach_brake.{key}"))
            for key in ("enabled", "resupply", "control_point", "crown", "cap_kph",
                        "target_kph", "resupply_cap_kph", "resupply_target_kph",
                        "decel_kph_s", "max_dose_s", "dive", "dive_path_deg",
                        "dive_below_m")}
        # Code Review 019 cycle 27: the last dive the brake was armed for, for its log.
        self._dive_brake_state: "tuple[float, float] | None" = None
        # Cycle 27b: True while the dose in hand was started for a dive, and why
        # the dive goal last ended, for the release line.
        self._dive_dose_running = False
        self._dive_brake_end_why = "no braked objective has the steering"
        self._approach_brake_held = False
        self._approach_brake_until = 0.0
        self._approach_brake_read_ts: "float | None" = None
        self._descent_flying = False   # ADR 171: a controlled descent has the pitch
        # ADR 171: a routine climb under a jet's own limits has put the burner out,
        # at the pitch limit or over its speed cap; cruise lets go until this clears.
        self._climb_burner_cut = False
        # ADR 136: True once switch_weapon() has fired for the current eject —
        # the shared AMMO_MISSILE crop then reads the secondary loadout, not
        # the primary rack, so ADR 088's rearm-abort check must stop trusting
        # it (see eject_and_dive/_eject_descent_control). Reset every dive.
        self._eject_weapon_switched = False
        # True only while an eject_and_dive is running with its weapon switch
        # deliberately deferred (mission_acs's pursuit cap). Set at the start
        # of every dive, cleared when it ends; the ADR 088 rearm-abort checks
        # read it because a loaded rack is expected there, not a rearm.
        self._eject_defer_switch = False

        # Weapon loop state (configurable via config or start_weapon_loop)
        self._weapon_loop_active = False
        self._weapon_loop_thread = None
        self._weapon_loop_stop = threading.Event()
        self._weapon_loop_interval = float(weapon_loop_interval or 0.5)  # Firing interval from config or default
        self._starting_max_wait_s = float(starting_max_wait_s)
        # Suppress key injection when the last good frame is older than this:
        # with capture stalled (display loss, KVM switch) the game may no longer
        # be on screen, so presses land in whatever window is focused.
        self._capture_stale_inject_s = float(capture_stale_inject_s)
        # ADR 132: the post-spawn turn guard. A monotonic deadline, not an
        # Event: the guard is a WINDOW, and a flag someone forgets to clear
        # leaves the aircraft unable to turn for the rest of the round.
        self._j20_turn_guard_s = float(j20_turn_guard_s)
        self._turn_guard_until = 0.0
        # Post-"Good Luck" settle before launching the mission. Interruptible:
        # a battle-alive signal ends it early (2026-08-05).
        self._good_luck_wait_s = float(good_luck_wait_s)
        self._good_luck_bypass_on_alive = bool(good_luck_bypass_on_alive)
        # ADR 189: what the GAME_STARTING loop watches for, and how often it looks.
        self._starting_signal = _c.starting_signal
        self._starting_probe_interval_s = max(0.1, float(_c.starting_health_probe_interval_s))

        # Search-and-destroy loop state (padlock + weapon fire; used during disengage)
        self._sdl_stop: threading.Event | None = None
        # ADR 118: start and stop of the search-and-destroy loops must not
        # interleave. The start assigns both Thread objects and only then
        # starts them, so a concurrent stop could join a thread that had never
        # been started.
        self._sdl_lifecycle_lock = threading.Lock()
        self._sdl_lifecycle_timeout_s = 2.0
        # ADR 128: afterburner held while a missile is inbound.
        self._ab_evade_active = threading.Event()
        # CR-018-07: set by takeover and cleanup, which had no way to end the
        # hold — it re-pressed the throttle over the operator's release.
        self._ab_evade_stop = threading.Event()
        self._ab_evade_thread = None
        # CR-018-10 Phase B: the first tactic on the shared lifecycle; it wraps
        # the two events above, which the rest of the controller still reads.
        self._ab_evade = HoldTactic("afterburner evade", running=self._ab_evade_active,
                                    stop=self._ab_evade_stop)
        self._ab_evade_until = 0.0
        _me = (config.get("missile_evade", {}) or {}) if isinstance(config, dict) else {}
        _me = getattr(config, "missile_evade", None) or _me or {}
        self._ab_evade_clear_s = float(_me.get("afterburner_clear_s", 4.0))
        self._ab_evade_max_s = float(_me.get("afterburner_max_s", 20.0))
        # FR-011 / ADR 164: roll-right held through each flare burst and
        # flare_roll_after_s past its last flare. The bursts it waits for arrive
        # on the queue, each as the event its burst sets after the last flare.
        self._flare_roll = HoldTactic("flare roll")
        self._flare_roll_bursts: "queue.SimpleQueue[threading.Event]" = queue.SimpleQueue()
        # ADR 203: `q` held for a hold_to_empty ability until its fuel reads empty.
        self._special_hold = HoldTactic("special hold")
        self._flare_roll_after_s = float(_me.get(
            "flare_roll_after_s",
            schema_default("behavior_tree.missile_evade.flare_roll_after_s")))
        self._flare_roll_max_s = float(_me.get(
            "flare_roll_max_s", schema_default("behavior_tree.missile_evade.flare_roll_max_s")))
        self._sdl_padlock_thread: threading.Thread | None = None
        self._sdl_weapon_thread: threading.Thread | None = None
        # ADR 144: boresight engagement — the weapon-fire loop without the
        # padlock camera. Deliberately its OWN state (event, thread, lifecycle
        # lock) rather than a flag on the search-and-destroy fields above, so
        # the two engagement modes cannot interfere and either can be started
        # without touching the other.
        self._boresight_stop: threading.Event | None = None
        self._boresight_thread: threading.Thread | None = None
        self._boresight_lifecycle_lock = threading.Lock()
        self._boresight_lifecycle_timeout_s = 2.0
        self._target_painting_mode = target_painting_mode
        self._simulate_os_input = bool(simulate_os_input)
        self._disable_hotkeys = bool(disable_hotkeys)
        self._capture_with_overlay = bool(capture_with_overlay)
        self._manual_cue = _c.manual_cue
        self._action_intents: list[dict] = []
        self._action_intents_lock = threading.Lock()

        # Eject-and-dive cancellation: set by End key to abort the dive thread early
        self._eject_stop = threading.Event()
        # Why _eject_stop was set — logged with the cancellation so the ADR044/045
        # validators can tell a respawn-triggered stop (success) from a manual one.
        self._eject_stop_reason: str = ""
        # Set while eject_and_dive thread is running; cleared by the thread's finally block.
        self._ejecting = threading.Event()
        # Handle to the current eject thread so cleanup() can join it briefly
        # and let its finally block release keys before the process exits.
        self._eject_thread: "threading.Thread | None" = None
        # HLDD 015: set while pursue_and_engage's own thread is running,
        # cleared by its finally block — same shape as self._ejecting, kept
        # as its own flag rather than reusing self._ejecting since the two
        # are mutually exclusive alternatives, not variants of one sequence
        # (pursue_and_engage's own fall-through calls eject_and_dive, which
        # then sets self._ejecting fresh for that separate, later sequence).
        self._pursuing = threading.Event()
        self._pursuing_thread: "threading.Thread | None" = None
        # ADR 148: set while a HARD-emergency climb hold (dive recovery, terrain) is
        # flying the airframe inside a pursuit. The pursuit lives in
        # GAME_BATTLE_EJECT, where a climb hold used to release itself after 0.25 s, so
        # the recovery was a 0.3 s nudge every 1.5 s and both chases in the 2026-09-25
        # session flew into the ground. Read by _run_climb_hold's state check and
        # by the pursuit loop, which yields pitch and roll while it is set.
        self._pursuit_recovery = threading.Event()
        # Handle to the current disengage_roll_right maneuver thread
        # (ADR 024 3.1b — liveness for the Disengage leaf).
        self._disengage_thread: "threading.Thread | None" = None
        # Stop event for the disengage roll hold — deliberately separate from
        # _mission_cancel (the roll must outlive the cancel it issues itself,
        # see disengage_roll_right's own comment) but must still yield to a
        # manual takeover. Set by release_for_manual_takeover(); cleared at
        # the start of each new disengage_roll_right() call.
        self._disengage_stop = threading.Event()
        # ADR 070: set SYNCHRONOUSLY by missile_evade_mode() before the thread
        # spawns (d8 — the duplicate-start guard is a design property, closed
        # in the caller's thread before any concurrency exists), cleared by the
        # thread's finally block.
        self._missile_evading = threading.Event()
        self._me_thread: "threading.Thread | None" = None
        # Stop event for the evade hold loop — set in cleanup() so shutdown
        # releases the three keys via the thread's own finally (repo rule:
        # stoppable daemon threads).
        self._me_stop = threading.Event()
        # ADR 163 D5: why the evade was stopped from outside, for its exit line
        # (None reads as "stopped": shutdown or takeover).
        self._me_stop_reason: "str | None" = None
        # Tracks which eject-sequence keys are currently physically held, so
        # _eject_key() calls are idempotent (a cleanup release of an
        # already-released key is a no-op) and _programmatic_key_counts stays
        # balanced regardless of which exit path a given eject run takes.
        self._eject_held_keys: set = set()

        # ADR 038 closed-loop eject verification parameters (telemetry: block).
        _tel_cfg = telemetry_cfg or {}
        _ecl = _tel_cfg.get("eject_closed_loop", {}) or {}
        self._eject_cl_enabled = bool(_ecl.get("enabled", True))
        self._eject_cl_check_interval_s = float(_ecl.get("check_interval_s", 1.5))
        self._eject_nose_hold_s = float(_ecl.get("legacy_nose_hold_s", 5.0))
        self._eject_cl_confirm_consecutive = max(1, int(_ecl.get("confirm_consecutive", 2)))
        # ADR 069: the descent CRITERION is the raw altitude rate — speed-free,
        # so it cannot be corrupted by the smoothing lag that saturated the
        # angle metric (d1). Thresholds from 624 archived eject windows.
        self._eject_cl_descent_target_mps = float(_ecl.get("descent_target_mps", 100.0))
        self._eject_cl_descent_floor_mps = float(_ecl.get("descent_floor_mps", 50.0))
        # ADR 069 d2: rotation is a bounded impulse followed by a mandatory
        # observation gap — the controller never holds the key while waiting to
        # see what the last input did.
        self._eject_cl_rotation_pulse_s = float(_ecl.get("rotation_pulse_s", 2.0))
        self._eject_cl_observe_after_pulse_s = float(
            _ecl.get("observe_after_pulse_s", 3.5))
        # ADR 069 d5: actuation budget counted in PULSES, plus a wall-clock
        # backstop for the whole sequence. Held seconds stop being a meaningful
        # quantity once the key is only ever pulsed.
        self._eject_cl_max_rotation_pulses = int(_ecl.get("max_rotation_pulses", 4))
        self._eject_cl_max_s = float(_ecl.get("eject_max_s", 120.0))
        # ADR 058 d12 / ADR 068 d1 (carried forward): continuous nose-down hold
        # after which a CLIMB is read as over-rotation. 0 disables.
        self._eject_cl_over_rotation_after_s = float(_ecl.get("over_rotation_after_s", 6.0))
        # ADR 069 d1 (revised): the flight-path angle IS the criterion — the
        # dive must reach the target, and rotation resumes once it sags past
        # the floor. The band between them is the anti-flapping deadband.
        self._eject_cl_target_dive_angle_deg = float(
            _ecl.get("target_dive_angle_deg", 75.0))
        self._eject_cl_dive_angle_floor_deg = float(
            _ecl.get("dive_angle_floor_deg", 60.0))
        # ADR 136: switch to the secondary heat-seeker loadout and run
        # tracking-guided roll + fire alongside the (unmodified) descent
        # control, while the airframe is being sacrificed anyway. Default
        # off — enabling it changes nothing about eject's own triggering or
        # descent mechanics, only what else happens during the dive.
        self._eject_cl_heatdive_enabled = bool(_ecl.get("heatdive_enabled", False))
        # ADR 136 D4: off by default — the detector this gates
        # (TargetTracker.detect_padlock_off) turned out to be tracking what
        # a live capture comparison showed is most likely a flight-path
        # marker that drifts around the screen with attitude, not a
        # fixed padlock indicator (2026-09-09). Left disabled, blindly
        # toggling PADLOCK_CAMERA up to 3x against a signal that isn't
        # actually padlock state was worse than doing nothing. D1-D3 (the
        # dive itself) are unaffected either way.
        self._eject_cl_heatdive_padlock_verify = bool(_ecl.get("heatdive_padlock_verify", False))
        # HLDD 015: missiles-empty alternative to eject_and_dive. Own
        # top-level config block, not nested under eject_closed_loop — see
        # ControllerConfig.pursuit_mode. Hard-gated false in shipped config;
        # see pursue_and_engage's own docstring for the precondition this
        # flag must not be flipped ahead of.
        _pm = _c.pursuit_mode or {}
        self._pursuit_mode_enabled = bool(_pm.get("enabled", False))
        # 0 (or negative) means NO time cap (operator, 2026-09-24, after the 20 s
        # cap had been dropping a working pursuit into a dive on every life): the
        # pursuit keeps searching and pursuing until the ammo is exhausted or a
        # respawn, takeover or shutdown stops it. The code default stays 20.0 so
        # a config that never sets the key behaves as it always did.
        self._pursuit_max_duration_s = float(_pm.get("pursuit_max_duration_s", 20.0))
        self._pursuit_padlock_verify = bool(_pm.get("pursuit_padlock_verify", False))
        # ADR 200: no HUD, no pursuit; no recent HUD, no start key.
        self._pursuit_no_hud_stop_s = float(
            _pm.get("no_hud_stop_s", schema_default("pursuit_mode.no_hud_stop_s")))
        self._start_key_hud_window_s = float(_pm.get(
            "start_key_hud_window_s", schema_default("pursuit_mode.start_key_hud_window_s")))
        # ADR 148: the longest a dive-recovery climb may keep flying a pursuit before the
        # chase resumes (the tree starts a new one at once if the emergency is still on).
        # 0 turns the feature off: a climb hold then releases in GAME_BATTLE_EJECT as it
        # did before, and the chase never yields. A named guess: the 2026-09-25 dives
        # needed a pull-out from about 3200 m at 120 to 180 m/s.
        self._pursuit_recovery_max_s = max(0.0, float(_pm.get("recovery_max_s", 30.0)))
        # get_ammo_missiles() reads the AMMO_MISSILE HUD region, which does
        # not update to the post-switch_weapon secondary loadout instantly —
        # measured live (2026-09-23): 1.79s and 9.1s after switch_weapon
        # completed, across two separate encounters, before the analyzer's
        # own "Ammo missiles: 2" log line first appeared. Without this grace
        # period, pursue_and_engage's own ammo==0 check (below) trusted the
        # very first reading — always still the pre-switch value at that
        # point — and fell through to eject_and_dive within ~230ms on every
        # single trigger, before the tracking loop ever got a real chance to
        # run. Margin over both measured samples, not a large-N guarantee —
        # a longer run of live trials should correct it if it proves wrong.
        self._pursuit_ammo_grace_s = float(_pm.get("ammo_zero_grace_s", 12.0))
        # Action item 001 (2026-09-24): how long a miss tick after a valid
        # lock holds the roll axis neutral before the ROLL_LEFT search default
        # resumes. Measured (wingman.log 2026-09-24, over 1 s): a lock
        # acquired at 38.251 was rejected on the next two ROI scans, and each
        # of those miss ticks re-pressed ROLL_LEFT, so the aircraft kept
        # rotating left while the target crossed screen centre (frame 16,
        # err about 0) and reached err=+0.366 by the next lock (frame 17).
        # Named guess, not measured beyond that one 1.07s reacquisition gap.
        # Shared by the eject dive's heatdive roll loop since 2026-09-24
        # (operator request; the same immediate-resume showed there: all 13
        # target holds in a 15 min session ended `-> left/search`).
        self._pursuit_search_resume_delay_s = float(_pm.get("search_resume_delay_s", 2.0))
        # Near-centre extension of the above (operator, 2026-09-24): when the
        # last visible target error was within centre_err the aircraft is
        # already on the target, so the neutral hold is centre_delay_s instead.
        # Measured basis and rationale: roll_on_miss's docstring. Named guesses.
        self._pursuit_search_resume_centre_err = float(_pm.get("search_resume_centre_err", 0.15))
        self._pursuit_search_resume_centre_delay_s = float(
            _pm.get("search_resume_centre_delay_s", 6.0))
        # Operator, 2026-09-28: the pursuit holds FIRE_MACHINE_GUN while the
        # tracked target is centred (_pursuit_gun_tick).
        self._pursuit_gun_on_centre = bool(
            _pm.get("gun_on_centre", schema_default("pursuit_mode.gun_on_centre")))
        self._pursuit_gun_centre_err = float(
            _pm.get("gun_centre_err", schema_default("pursuit_mode.gun_centre_err")))
        self._gun_held_since: "float | None" = None
        self._gun_fired_s = 0.0
        # Operator, 2026-11-13: and only while the target is under
        # gun_max_range_km, read off its nameplate (target_range.py). 0 = no gate.
        self._gun_max_range_km = float(
            _pm.get("gun_max_range_km", schema_default("pursuit_mode.gun_max_range_km")))
        self._gun_range_max_age_s = float(
            _pm.get("gun_range_max_age_s", schema_default("pursuit_mode.gun_range_max_age_s")))
        self._gun_cooldown_max_range_km = float(
            _pm.get("gun_cooldown_max_range_km",
                    schema_default("pursuit_mode.gun_cooldown_max_range_km")))
        self._gun_range_limit_logged = None
        self._target_range = (TargetRangeReader()
                              if self._pursuit_gun_on_centre and self._gun_max_range_km > 0
                              else None)
        self._gun_cluster: "tuple[float, float] | None" = None
        # Design 021 Phase 1 (shadow): the gun lead ring and the damage text,
        # read and logged on each pursuit steering tick; nothing flies on them.
        _gl = _pm.get("gun_lead") or {}

        def _gl_get(key):
            return _gl.get(key, schema_default("pursuit_mode.gun_lead." + key))
        self._lead_ring: "LeadRingWatch | None" = None
        self._gun_damage: "GunDamageLog | None" = None
        self._lead_search_max_km = float(_gl_get("search_max_km"))
        self._gun_ring_px: "float | None" = None
        if self._target_range is not None and bool(_gl_get("enabled")):
            self._lead_ring = LeadRingWatch(_gl_get("search_px"), _gl_get("min_score"),
                                            _gl_get("crosshair_pct"))
            self._gun_damage = GunDamageLog()
            self._target_range.damage_log = self._gun_damage
        # ADR 179: in a share of rounds the chase brakes when it closes fast on
        # a target that is near. It needs the range reader.
        _cb = _pm.get("closing_brake") or {}

        def _cb_get(key):
            return _cb.get(key, schema_default("pursuit_mode.closing_brake." + key))
        self._closing_brake = ClosingBrake(
            float(_cb_get("share")) if self._target_range is not None else 0.0,
            _cb_get("on_km"), _cb_get("on_mps"), _cb_get("off_mps"),
            _cb_get("max_hold_s"), _cb_get("cooldown_s"))
        self._closing_brake_min_kph = float(_cb_get("min_kph"))
        self._closing_brake_holds = False       # the airbrake is down for it
        self._closing_brake_since = 0.0
        self._closing_brake_count = 0
        self._closing_brake_held_s = 0.0
        self._closing_brake_read_ts: "float | None" = None
        # Operator, 2026-11-21: in a share of rounds the airbrake turns the jet
        # tighter onto an aim point far off the crosshair at gun range.
        _tb = _pm.get("turn_brake") or {}

        def _tb_get(key):
            return _tb.get(key, schema_default("pursuit_mode.turn_brake." + key))
        self._turn_brake = TurnBrake(
            float(_tb_get("share")) if self._target_range is not None else 0.0,
            _tb_get("on_err"), _tb_get("off_err"), _tb_get("max_km"),
            _tb_get("max_hold_s"), _tb_get("cooldown_s"), _tb_get("on_target_err"))
        self._turn_brake_min_kph = float(_tb_get("min_kph"))
        self._turn_burner_below_kph = float(_tb_get("burner_below_kph"))
        if self._turn_burner_below_kph > self._turn_brake_min_kph:
            raise ValueError("turn_brake.burner_below_kph must not exceed min_kph")
        self._turn_burn_wanted = False
        self._turn_burner_held = False
        self._turn_burner_since = 0.0
        self._turn_burner_count = 0
        self._turn_burner_held_s = 0.0
        self._turn_brake_holds = False          # the airbrake is down for it
        self._turn_brake_since = 0.0
        self._turn_brake_count = 0
        self._turn_brake_held_s = 0.0
        self._moving_to_emote = MovingToEmote.from_pursuit_mode(_pm, lambda: _tap_emote(self))
        # Design 021 Phase 5: where the tracked target is going, logged and drawn
        # on the HUD; ADR 247's `lead` rounds steer on it (lead_aim.py).
        self._target_lead = TargetLead.from_pursuit_mode(_pm, self._target_range is not None)
        # Design 021 Phase 3: in a share of rounds the chase steers the crosshair
        # onto the ring and fires while it is within fire_px of it.
        self._ring_aim_trial = RingAimTrial(
            float(_gl_get("steer_share")) if self._lead_ring is not None else 0.0)
        self._ring_fire_px = float(_gl_get("fire_px"))
        self._ring_memory_s = float(_gl_get("ring_memory_s"))
        self._ring_min_dots = int(_gl_get("ring_min_dots"))
        self._ring_steer_max_km = float(_gl_get("steer_max_km"))
        # The tracked target's range the shadow searched on this tick; None
        # without a fresh reading of it.
        self._lead_km: "float | None" = None
        # The ring's distance from the crosshair, px at 1200 high, while the
        # chase aims at it this picture; None while it aims at the marker.
        self._ring_aim_px: "float | None" = None
        self._ring_aim_was = False
        # The same distance while a ring of the tracked target is in use, in any
        # round. ADR 182 (operator, 2026-11-15): "as long as the gun lead is being
        # displayed it should activate"; fire_while_ring_shows turns that on.
        self._ring_shown_px: "float | None" = None
        self._gun_fire_while_ring = bool(_gl_get("fire_while_ring_shows"))
        # Operator, 2026-11-21: "as long as the circle is on screen it should
        # activate gun". A gun firing on the ring keeps firing until no ring of
        # the target has been seen for fire_hold_s, across the detector's misses
        # (13:26:26.75 to 27.16: three missed pictures, ring on screen).
        self._ring_fire_hold_s = float(_gl_get("fire_hold_s"))
        # Picture time of the newest sighting of the target's ring (confirmed,
        # or seen with ring_min_dots dots), and of the picture in hand.
        self._ring_seen_ts: "float | None" = None
        self._ring_pic_ts: "float | None" = None
        # Phase 3's measure, by arm: new pictures under 1.2 km with a tracked
        # target, and of them those with a confirmed ring within fire_px.
        self._ring_on_tally: "dict[str, list[int]]" = {}
        self._ring_tally_ts: "float | None" = None
        # ADR 181 (operator, 2026-11-15): in a `hold` round nothing takes the
        # airframe from a chase that has its target in view: no flare roll, no
        # missile evade, no crash recovery and no terrain turn.
        _ht = _pm.get("hold_target") or {}
        self._pursuit_hold_trial = PursuitHoldTrial(float(_ht.get(
            "share", schema_default("pursuit_mode.hold_target.share"))))
        self._hold_target_view_s = float(_ht.get(
            "view_s", schema_default("pursuit_mode.hold_target.view_s")))
        # What the rule withheld this session, by kind, and when each was last logged.
        self._hold_target_withheld: "dict[str, int]" = {}
        self._hold_target_log_ts: "dict[str, float]" = {}
        # ADR 214 (operator, 2026-12-08): until this wall-clock time a known-air terrain escape
        # holds the airframe; neither ADR 181's hold nor an objective in view takes it back.
        self._terrain_escape_until = 0.0
        self._escape_kept_log_ts = 0.0
        # ADR 180 (operator, 2026-11-15): while the selected weapon's class fires
        # hold_on_lead (the rocket pod), `f` is held while the weapon's lead
        # diamond is on the crosshair, not tapped.
        _rl = _pm.get("rocket_lead") or {}

        def _rl_get(key):
            return _rl.get(key, schema_default("pursuit_mode.rocket_lead." + key))
        self._rocket_lead: "RocketLead | None" = None
        if bool(_rl_get("enabled")):
            self._rocket_lead = RocketLead(_rl_get("min_score"), _rl_get("search_px"),
                                           _rl_get("memory_s"))
        self._weapon_fire_logged: "str | None" = None
        self._rocket_fire_px = float(_rl_get("fire_px"))
        self._rocket_steer = bool(_rl_get("steer"))
        self._rocket_crosshair_pct = tuple(_gl_get("crosshair_pct"))
        # The diamond's distance from the crosshair, px at 1200 high, on this
        # picture; None without a confirmed diamond.
        self._rocket_aim_px: "float | None" = None
        self._rocket_aim_was = False
        self._rocket_held_since: "float | None" = None
        self._rocket_holds = 0
        self._rocket_held_s = 0.0
        # ADR 186: an ability fired on its lead diamond (the F-106's nuke), on any
        # jet whose glyph names it. It aims the pursuit ahead of every other source
        # and presses `q` once the diamond is on the crosshair.
        self._special_weapon_cfg = dict(_c.special_weapon or {})
        self._aimed_ability = AimedAbility(self._special_weapon_cfg,
                                           self._rocket_crosshair_pct)
        self._ability_view: "AimView | None" = None
        self._ability_view_was = False
        self._ability_presses = 0
        # SWITCH_WEAPON is a toggle, so a rack is switched away from only after this many
        # consecutive ammo==0 reads (ADR 144 D4); at engage_interval_s (~0.3 s), 3 is about
        # one second. Named guess. ADR 246: also for a far target on a short-range weapon.
        self._pursuit_empty_confirm_reads = max(1, int(_pm.get("empty_confirm_reads", 3)))
        self._weapon_range = WeaponRangeSwitch.from_weapon(_c.weapon)
        # CR-018-01: the pursuit loop steers every steer_interval_s and reads
        # ammo / fires / renders the HUD every engage_interval_s. Before, one
        # 0.2 s wait plus a blocking 0.1 s fire press set both, and steering
        # ran at about 2.7 Hz (median TRACKPICK interval 0.353 s, one
        # session). The engage cadence keeps the old ~0.3 s so
        # empty_confirm_reads above still spans about a second — the switch
        # key is a toggle, and a faster read would confirm a misread sooner.
        self._pursuit_steer_interval_s = max(0.02, float(_pm.get("steer_interval_s", 0.1)))
        self._pursuit_engage_interval_s = max(
            self._pursuit_steer_interval_s, float(_pm.get("engage_interval_s", 0.3)))
        # Review 018 / action item 001 dive guard (operator, 2026-09-25): the
        # chase may not command nose-down below the doctrine floor plus this
        # margin, or while time to ground is under dive_guard_ttg_s. Six of
        # eight unplanned deaths in a 52 min session followed a chase
        # dive through the 3000 m floor. Roll, fire and the search roll are
        # untouched. 0 turns each term off.
        self._pursuit_dive_guard_margin_m = float(_pm.get("dive_guard_margin_m", 500.0))
        self._pursuit_dive_guard_ttg_s = float(_pm.get("dive_guard_ttg_s", 60.0))
        _tree_floor = (_c.climb or {}).get("alt_floor_m")
        # The floor when no mission flies its own (ADR 147/149 override that).
        self._tree_alt_floor_m = None if _tree_floor is None else float(_tree_floor)
        self._dive_guard_reason: "str | None" = None   # last verdict, for change logging
        # Dive guard pull-out (operator, 2026-09-25 after the dive):
        # withholding nose-down did not stop that dive (-103 m/s at the guard,
        # -175 m/s 3 s later, rolling only), so the tree's hard emergency took
        # the airframe at ttg 20 s and its nose-up threw the target out of the
        # frame. While the ttg term holds and the descent is steeper than
        # dive_guard_level_rate_mps, the chase taps nose-up for
        # dive_guard_pullout_pulse_s every dive_guard_pullout_interval_s, a
        # gentle pull-out well before the tree's 30 s emergency. Roll and fire
        # carry on. Named guesses; pulse 0 turns the pull-out off.
        self._dive_guard_pullout_pulse_s = float(_pm.get("dive_guard_pullout_pulse_s", 0.4))
        self._dive_guard_pullout_interval_s = float(
            _pm.get("dive_guard_pullout_interval_s", 1.0))
        self._dive_guard_level_rate_mps = float(_pm.get("dive_guard_level_rate_mps", 30.0))
        # Look-down search (operator, 2026-09-26; config.yaml pursuit_mode). A
        # positive search_floor_m replaces floor + margin as the guard's altitude
        # term; the search taps nose-down above it while the roll searches.
        self._pursuit_search_floor_m = float(_pm.get("search_floor_m", 0.0))
        # Operator, 2026-09-26: pursuit via the icons comes before dive safety.
        # False switches off, for the whole pursuit, the dive guard (no
        # withheld nose-down, no pull-out pulses), ADR 148's recovery flying
        # through the pursuit, and the ADR 086 emergency climb starting inside
        # one. To be redesigned later around a predicted trajectory. The
        # altitude-floor climb (ADR 147) is untouched.
        self._pursuit_dive_safety = bool(_pm.get("dive_safety", True))
        # Operator, 2026-10-02: that redesign. With dive_safety off, a HARD emergency
        # (predicted time to ground; terrain ahead once out of shadow) still flies ADR 148's airbrake
        # and nose-up recovery through the pursuit, and only while it holds.
        self._pursuit_crash_recovery = bool(_pm.get(
            "crash_recovery", schema_default("pursuit_mode.crash_recovery")))
        self._dive_recovery_suppressed_log_ts = 0.0
        # Operator, 2026-10-08: the crash recovery flies only once the pursuit
        # has nothing in view. The pursuit loop stamps each cycle in which it
        # steers at a visible target or resupply marker; the climb reads the age.
        _clear_view = _pm.get(
            "crash_recovery_clear_view_s",
            schema_default("pursuit_mode.crash_recovery_clear_view_s"))
        self._pursuit_recovery_clear_view_s = (
            None if _clear_view is None else max(0.0, float(_clear_view)))
        # 2026-10-20: a control point's or the crown's marker is held this long
        # through the scan's misses, so the objective keeps the steering it has.
        self._objective_marker_hold_s = max(0.0, float(_pm.get(
            "objective_marker_hold_s",
            schema_default("pursuit_mode.objective_marker_hold_s"))))
        self._pursuit_objective_ts = 0.0
        self._pursuit_objective_kind = ""
        self._recovery_held_log_ts = 0.0
        self._search_look_down_pulse_s = float(_pm.get("search_look_down_pulse_s", 0.0))
        self._search_look_down_interval_s = float(_pm.get("search_look_down_interval_s", 1.0))
        self._search_look_down_min_deg = float(_pm.get("search_look_down_min_deg", -20.0))
        self._search_look_down_next_ts = 0.0
        # Operator, 2026-10-02: "currently it continuously flies left when no
        # targets are sighted, modify it to fly up to 7000 altitude or until
        # target sighted". Where the blind search would roll, it climbs with the
        # roll released until the altitude reaches search_climb_alt_m; then the
        # roll search resumes until a target is next seen. 0 = off.
        self._search_climb_alt_m = float(_pm.get(
            "search_climb_alt_m", schema_default("pursuit_mode.search_climb_alt_m")))
        self._search_climb_max_deg = float(_pm.get(
            "search_climb_max_deg", schema_default("pursuit_mode.search_climb_max_deg")))
        self._search_climb_reached = False
        self._search_climbing = False
        # HLDD 015 Icon-Directed Search (2026-09-26), shadow stage: score the
        # game's ring icon each steering tick and log the keys the law would
        # hold (ICONPTS). Presses nothing; the search above keeps flying.
        self._icon_cfg = IconSteeringConfig.from_dict(_pm.get("icon_steering"))
        _resupply_cfg = _pm.get("resupply_priority") or {}
        self._resupply_priority_enabled = bool(_resupply_cfg.get(
            "enabled", schema_default("pursuit_mode.resupply_priority.enabled")))
        self._resupply_priority_actuate = (
            self._resupply_priority_enabled and bool(_resupply_cfg.get(
                "actuate", schema_default("pursuit_mode.resupply_priority.actuate"))))
        # Operator, 2026-10-02: the resupply point sits near terrain, so a
        # confirmed rearm is followed at once by a nose-up hold this long, with
        # the roll released. 0 = off.
        self._resupply_rearm_climb_s = float(_resupply_cfg.get(
            "rearm_climb_s",
            schema_default("pursuit_mode.resupply_priority.rearm_climb_s")))
        # Operator, 2026-10-13: the climb-out holds the afterburner too. True
        # while it has its lease on AFTERBURNER_KEY (owner `rearm_climb`).
        self._rearm_ab_held = False
        # ADR 159 for the climb-out (2026-11-08): in a steep or fast dive it holds
        # the airbrake instead of the afterburner. True while it holds it.
        self._rearm_brake_held = False
        # The climb-out at the pass (Action Item 003): started when the marker
        # the pursuit was flying at is lost while moving outward, without
        # waiting for the missile count. `enabled` watches and logs; `actuate`
        # lets it start the climb-out.
        _pass_cfg = _resupply_cfg.get("pass_trigger") or {}

        def _pass_get(key):
            return _pass_cfg.get(
                key, schema_default("pursuit_mode.resupply_priority.pass_trigger." + key))
        self._resupply_pass_enabled = self._resupply_priority_enabled and bool(_pass_get("enabled"))
        self._resupply_pass_actuate = self._resupply_pass_enabled and bool(_pass_get("actuate"))
        self._resupply_pass_missing_s = float(_pass_get("missing_s"))
        self._resupply_pass_min_off_px = float(_pass_get("min_off_centre_px"))
        self._resupply_pass_min_outward_px = float(_pass_get("min_outward_px"))
        self._resupply_pass_lined_up_px = float(_pass_get("lined_up_px"))
        self._resupply_pass_min_size_px = float(_pass_get("min_size_px"))
        # The resupply point is flown through, so its marker is held closer to
        # the centre than a target is: at the target's 0.05 the marker was
        # parked at the edge of a 48 by 30 px box, about its own ring's size
        # (2026-10-13). Both axes, marker steering only.
        self._resupply_deadband = float(_resupply_cfg.get(
            "deadband", schema_default("pursuit_mode.resupply_priority.deadband")))
        # Operator, 2026-10-09: steer to the priority target, the crown objective
        # the game marks with a yellow icon and, off screen, a pin on the ring.
        # `enabled` scans for both and logs; `actuate` lets them steer.
        _priority_cfg = _pm.get("priority_target") or {}
        self._priority_target_enabled = bool(_priority_cfg.get(
            "enabled", schema_default("pursuit_mode.priority_target.enabled")))
        self._priority_target_actuate = (
            self._priority_target_enabled and bool(_priority_cfg.get(
                "actuate", schema_default("pursuit_mode.priority_target.actuate"))))
        # Same day: the control points A, B and C of air superiority while the
        # enemy holds them (red), marked the same two ways.
        _airsup_cfg = _pm.get("air_superiority") or {}
        self._air_superiority_enabled = bool(_airsup_cfg.get(
            "enabled", schema_default("pursuit_mode.air_superiority.enabled")))
        self._air_superiority_actuate = (
            self._air_superiority_enabled and bool(_airsup_cfg.get(
                "actuate", schema_default("pursuit_mode.air_superiority.actuate"))))
        # Operator, 2026-10-09: how many objectives wingman flew through, printed
        # at the end of the round. The pursuit thread writes it; the main loop
        # reads it at the round's end.
        _tally_cfg = _pm.get("objective_tally") or {}
        self._objective_tally = ObjectiveTally(
            near_px=_tally_cfg.get("near_px"), centre_px=_tally_cfg.get("centre_px"))
        self._objective_tally_lock = threading.Lock()
        # Design 017 phase 5b: a resupply run is under way (seeking a marker, or the missiles
        # spent), set by the pursuit loop each cycle and read by the tick's GOLDENPATH: shadow.
        self._resupply_run_active = False
        # ADR 205: the golden-path follower's trial and its newest command (seq, monotonic
        # time, error_norm or None, and ADR 206's path altitude, aim distance and down_ok),
        # set by the tick on each fix; the roll is applied once by the pursuit loop, the
        # altitude by PathAltitude on each new flight-path sample. Off until main configures
        # it (live only).
        self._golden_follow_trial: "GoldenFollowTrial | None" = None
        self._golden_follow_cmd = None
        self._golden_follow_seq = 0
        # ADR 206 D4: the roll also while the run seeks with nothing on screen.
        self._golden_follow_unseen = bool(
            schema_default("terrain_service.golden_paths.follow.roll_without_marker"))
        self._golden_follow_max_age_s = float(
            schema_default("terrain_service.golden_paths.follow.max_fix_age_s"))
        self._golden_follow_tap = {
            "kp": float(schema_default("terrain_service.golden_paths.follow.kp")),
            "min_hold_sec": float(schema_default("terrain_service.golden_paths.follow.min_hold_s")),
            "max_hold_sec": float(schema_default("terrain_service.golden_paths.follow.max_hold_s"))}
        self._golden_alt: "PathAltitude | None" = None
        self._golden_alt_pulse_s = float(schema_default("terrain_service.golden_paths.follow.alt_pulse_s"))
        # ADR 210: the ring descent, and the height of the ring it aims for, which the tick hands
        # it on each fix of a resupply run: (ring, height or None, distance m, map closing,
        # monotonic time, ground under and ahead or None (CR-020-05)). The ring is the lowest
        # within `_ring_descent_reach_m` (revised 2026-12-07, golden_follow.descent_ring).
        self._ring_descent: "RingDescent | None" = None
        self._ring_descent_reach_m = float(
            schema_default("terrain_service.golden_paths.follow.ring_descent_max_ring_m"))
        self._ring_descent_pulse_s = float(
            schema_default("terrain_service.golden_paths.follow.ring_descent_pulse_s"))
        self._ring_height: "tuple | None" = None
        # The resupply_candidate_*.png written when a marker first appears.
        self._resupply_save_candidate_frames = bool(_resupply_cfg.get(
            "save_candidate_frames",
            schema_default("pursuit_mode.resupply_priority.save_candidate_frames")))
        # Operator, 2026-10-02: the resupply icon counts when it appears in
        # the tracker's acquisition region, so both read the same key.
        self._resupply_region_pct = tuple(float(v) for v in (_c.tracking or {}).get(
            "acquisition_region_pct", schema_default("tracking.acquisition_region_pct")))
        # The lost lock (its last-seen time) whose centre wait the icon cut
        # short, so ICONWAIT logs once per lost lock.
        self._icon_wait_cut_ts: "float | None" = None
        # Timestamp of the altitude sample the last look-down tap acted on.
        self._search_look_down_sample_ts: "float | None" = None
        # Set by _pursuit_dive_guard: the ttg term tripped, and the rate it saw.
        self._dive_guard_ttg_tripped = False
        self._dive_guard_rate: "float | None" = None
        self._dive_guard_next_pullout_ts = 0.0
        # ADR 068 d1: True once ANY descending sample has been seen during the
        # CURRENT rotation attempt. The over-rotation guard requires it —
        # rotating past vertical means passing THROUGH a dive, so a flight path
        # that has only ever climbed is under-rotated, not over-rotated.
        self._eject_descended_since_press = False
        self._eject_tel_stale_after_s = float(_tel_cfg.get("stale_after_s", 6.0))
        # Anomaly 003 (2026-09-13): the "holding until respawn" wait below
        # otherwise depends entirely on respawn OCR or an ADR 061 observed
        # death — both proven unreliable during the exact transition that
        # triggers this hold in the first place. N consecutive fresh
        # telemetry reads is independent evidence the aircraft is alive and
        # flying, good enough to resume without either. 0 disables (falls
        # back to the pre-existing behaviour: wait for OCR or eject_max_s).
        self._eject_telemetry_confirm_polls = int(_ecl.get("telemetry_confirm_polls", 4))
        # True while AFTERBURNER is deliberately engaged by the descent
        # controller (ADR 069 d8 — burner is gated on descending flight).
        self._eject_ab_engaged = False
        # Cumulative time NOSE_DOWN has actually been held during the current
        # eject, used only by the over-rotation guard's "held long enough to
        # have over-rotated" test. None means "not inside an eject".
        self._eject_nose_held_total_s: "float | None" = None
        # Timestamp NOSE_DOWN was most recently pressed, or None when it is up.
        self._eject_nose_down_since: "float | None" = None
        # Why the descent controller returned: established / rate_target /
        # pulses_exhausted / over_rotation / no_telemetry / timeout / cancelled.
        self._eject_phase_exit_reason: str = ""
        self._eject_steep_min_sin = float(_tel_cfg.get("steep_dive_min_sin",
                                                       STEEP_DIVE_MIN_SIN_DEFAULT))
        self._eject_level_max_sin = float(_tel_cfg.get("level_max_sin", 0.15))

        # ADR 070 d10: MISSILE_EVADE_MODE tuning, constructor-injected from the
        # behavior_tree.missile_evade config block (the Controller takes no
        # config dict, and the ADR 024 actuator contract calls start_fn with no
        # arguments — so the values can only arrive here). `enabled` is read by
        # BehaviorTreeHandler, not by us.
        _me_cfg = missile_evade_cfg or {}
        self._me_clear_s = float(_me_cfg.get("clear_seconds", 3.0))
        self._me_min_clear_samples = int(_me_cfg.get("min_clear_samples", 2))
        self._me_max_hold_s = float(_me_cfg.get("max_hold_s", 15.0))
        # ADR 070 d12: the TACTICAL limit — a normal exit, distinct from the
        # max_hold_s fault backstop above. Beyond ~5 s the manoeuvre is only
        # bleeding energy (2026-08-12 evidence: a 14 s hold traded 620 KPH for
        # altitude and ended slow, high and nearly level).
        self._me_max_manoeuvre_s = float(_me_cfg.get("max_manoeuvre_s", 6.0))
        # ADR 070 d13: optional NOSE_DOWN in the hold, making the manoeuvre a
        # descending break instead of the zoom climb the base triple produces.
        # Off by default — it is the unproven variant, not the shipped one.
        self._me_pitch_down = bool(_me_cfg.get("pitch_down", False))

        # ADR 134: cruise afterburner — hold AB whenever fuel is above a
        # floor and no higher-priority tactic (eject/evade/climb) needs the
        # key. No thread and no Event: this is evaluated synchronously once
        # per tick from note_afterburner_cruise(), so a plain bool is enough.
        _cruise_cfg = afterburner_cruise_cfg or {}
        self._cruise_ab_enabled = bool(_cruise_cfg.get("enabled", False))
        self._cruise_ab_min_fuel_pct = float(_cruise_cfg.get("min_fuel_pct", 40.0))
        self._cruise_ab_rearm_fuel_pct = float(_cruise_cfg.get("rearm_fuel_pct", 90.0))
        self._cruise_ab_confirm_reads = max(1, int(_cruise_cfg.get("confirm_reads", 2)))
        self._cruise_ab_active = False
        self._cruise_ab_low_streak = 0
        # Phase 1 (operator directive): stall prevention — if speed drops
        # below a floor, release the airbrake and hold the afterburner,
        # regardless of what tactic currently owns the airframe. Same
        # tree-independent, every-tick shape as note_afterburner_cruise
        # above (ADR 134 D9's precedent), for the same reason: it would
        # rarely tick if it had to compete with Engage/AttackSupport for
        # selector priority.
        _stall_cfg = stall_prevention_cfg or {}
        self._stall_prevention_enabled = bool(_stall_cfg.get("enabled", False))
        self._stall_min_speed_kph = float(_stall_cfg.get("min_speed_kph", 300.0))
        self._stall_confirm_reads = max(1, int(_stall_cfg.get("confirm_reads", 2)))
        self._stall_active = False
        self._stall_low_streak = 0
        # ADR 137: True for the duration of an emergency climb's airbrake
        # hold. Cruise-afterburner (D9, below) yields to this specifically —
        # measured live 2026-09-09: cruise re-pressed AFTERBURNER_KEY inside
        # 10 of 18 emergency-climb windows in one session, cancelling the
        # airbrake's own deceleration each time. Everything else D9 already
        # overrides (climb's OWN fuel logic, evade, eject) is unaffected.
        self._climb_emergency_active = False
        # ADR 137 D9: the tree's CURRENT-tick emergency verdict, refreshed
        # every tick a Climb selection is already RUNNING (BehaviorTreeHandler
        # ._update_climb -> set_climb_emergency). Distinct from
        # `_climb_emergency_active` above: that one is write-only from
        # `_run_climb_hold`'s own perspective and read by
        # note_afterburner_cruise; this one is the loop-READABLE input the
        # poll loop re-checks each iteration, closing the gap where a
        # mid-hold escalation or de-escalation was previously invisible to an
        # already-running hold (ADR 137 "Third Live Trial").
        self._climb_emergency_requested = False

        # ADR 073 Phase 3.2b — CLIMB tactic hold (NOSE_UP + AFTERBURNER).
        # The mission-start prologue climb (3.2c) is retired: the ADR 075
        # sustain band selects Climb from the tree whenever the armed aircraft
        # is below operating altitude, so mission_j20 no longer climbs itself.
        _cl_cfg = climb_cfg or {}
        self.climb_tactic_enabled = bool(_cl_cfg.get("enabled", False))
        self._climb_exit_alt = _cl_cfg.get("exit_above_alt")
        self._climb_confirm_reads = max(1, int(_cl_cfg.get("confirm_reads", 2)))
        self._climb_max_s = float(_cl_cfg.get("max_climb_s", 15.0))
        # ADR 075: afterburner fuel discipline. The game recharges fuel only
        # while the key is UP; at 0% the burner is off and a held key blocks
        # the recharge, so every burner hold releases at its floor and re-arms
        # only after the margin refills.
        _fuel_cfg = fuel_cfg or {}
        self._fuel_rearm_margin = float(_fuel_cfg.get("rearm_margin_pct", 5.0))
        # Pulse-and-observe pitch control (3.2c live finding 2026-08-15
        # 60 s of HELD nose-up looped the aircraft, alt oscillating
        # 1650-2400 with zero net gain). NOSE_UP is applied in bounded pulses
        # and re-applied only when the telemetry climb RATE decays — the
        # eject dive controller's pattern, inverted. AFTERBURNER stays held.
        self._climb_pulse_s = float(_cl_cfg.get("pitch_pulse_s", 1.5))
        # ADR 144: mission_acs's block. Which mission battle entry launches
        # comes from the same ControllerConfig; unknown names fall back to j20
        # (the schema already restricts the YAML to j20/acs, ADR 160).
        self._default_mission = str(getattr(config, "default_mission", "j20"))
        # ADR 171: the jet on record names the mission when it has a profile. The
        # source is wired by main; a lane without one flies the default.
        self._jet_profiles = dict(getattr(config, "jet_profiles", None) or {})
        self._jet_source = None
        # ADR 171 mission trial: the round's arm goes to the session summary's
        # event intake, wired by main (set_round_note).
        self._round_note = None
        self._mission_rng = random.Random()
        # ADR 172: off until main wires the shipped share (set_agreement_trial).
        self._agreement_trial = AgreementTrial(0.0)
        self._agreement_trial_log_ts = 0.0
        # ADR 171: mission_j20's rearm cycle.
        _j20 = getattr(config, "j20", None) or {}

        def _j20_get(key):
            return _j20.get(key, schema_default("j20_mission." + key))

        self._j20_resupply_return = bool(_j20_get("resupply_return"))
        self._j20_descent_angle_deg = float(_j20_get("descent_angle_deg"))
        self._j20_descent_tolerance_deg = float(_j20_get("descent_tolerance_deg"))
        self._j20_descent_pulse_s = float(_j20_get("descent_pulse_s"))
        self._j20_descent_max_s = float(_j20_get("descent_max_s"))
        self._j20_descent_alt_m = float(_j20_get("descent_alt_m"))
        self._j20_descent_min_pull_kph = float(_j20_get("descent_min_pull_kph"))
        self._j20_descent_observe_s = float(_j20_get("descent_observe_s"))
        self._j20_resume_alt_m = float(_j20_get("resume_alt_m"))
        self._j20_ceiling_alt_m = float(_j20_get("ceiling_alt_m"))
        self._j20_ceiling_path_deg = float(_j20_get("ceiling_path_deg"))
        self._j20_ceiling_pulse_s = float(_j20_get("ceiling_pulse_s"))
        self._j20_ceiling_pushing = False
        self._j20_ceiling_sample_ts: "float | None" = None
        # ADR 171: what a routine climb may do while this mission is in play. A
        # hard emergency keeps the configured limits: see `_climb_limits_in_play`.
        self._own_climb_limits = {"j20": (float(_j20_get("climb_max_pitch_deg")),
                                          float(_j20_get("climb_max_rate")),
                                          float(_j20_get("climb_pulse_s")))}
        # ADR 171: the burner's speed limit while the mission flies (max, rearm).
        self._own_burner_caps = {"j20": (float(_j20_get("burner_max_kph")),
                                         float(_j20_get("burner_rearm_kph")))}
        self._burner_speed_capped = False
        self._j20_climb_back_max_s = float(_j20_get("climb_back_max_s"))
        # ADR 171 mission trial: the share of J-20 rounds drawn to fly acs.
        self._j20_acs_share = float(_j20_get("acs_share"))

        _acs = getattr(config, "acs", None) or {}
        self._acs_climb_alt_m = float(_acs.get("climb_alt_m", 3000))
        self._acs_climb_max_s = float(_acs.get("climb_max_s", 90.0))
        self._acs_nose_angle_deg = float(_acs.get("nose_angle_deg", -10))
        self._acs_angle_tolerance_deg = float(_acs.get("angle_tolerance_deg", 4.0))
        self._acs_angle_confirm_reads = max(1, int(_acs.get("angle_confirm_reads", 2)))
        self._acs_angle_pulse_s = float(_acs.get("angle_pulse_s", 0.6))
        self._acs_angle_max_s = float(_acs.get("angle_max_s", 20.0))
        self._acs_tick_s = float(_acs.get("tick_s", 0.5))
        self._acs_lock_timeout_s = float(_acs.get("lock_timeout_s", 5.0))
        # Operator, 2026-09-26: a tracker lock or a ring icon during the climb or
        # the nose-angle step ends the script and starts the pursuit at once.
        # Measured before it: after the respawn the script climbed to 3000 m
        # and held -10 deg (nose-up pulses 3 s apart) while the tracker
        # had acquired targets twice, 12 s apart.
        self._acs_yield_to_target = bool(_acs.get("yield_to_target", False))
        # ADR 191: seconds of each life spent level, looking for a target, before
        # mission_acs climbs. The tree's floor climb took the nose up from the
        # spawn whether or not a target was in view; now only a hard terrain or
        # time-to-ground emergency climbs inside the window. 0 = no window.
        self._acs_target_watch_s = max(0.0, float(_acs.get(
            "target_watch_s", schema_default("acs_mission.target_watch_s"))))
        # ADR 191 D7: whether the spawn guard spawns an acs life level (D4). Off:
        # lives that went straight to the pursuit died on terrain 8 times in 34
        # with it, against 5 in 106 on the three sessions before it.
        self._acs_spawn_watch_only = bool(_acs.get(
            "spawn_watch_only", schema_default("acs_mission.spawn_watch_only")))
        self._start_watch_until = 0.0
        self._start_watch_armed_ts = 0.0
        self._start_watch_refused_log_ts = 0.0
        # ADR 204: the start climb is skipped, in this round's `skip` arm, when the
        # terrain service's level path is clear; and a start climb cut short by a
        # target brings the nose into a band before the pursuit.
        def _acs_num(key):
            return float(_acs.get(key, schema_default("acs_mission." + key)))
        self._start_climb_trial = StartClimbTrial(_acs_num("start_skip_share"))
        self._acs_start_level_horizon_s = _acs_num("start_level_horizon_s")
        self._acs_start_terrain_wait_s = _acs_num("start_terrain_wait_s")
        self._acs_start_fix_max_age_s = _acs_num("start_fix_max_age_s")
        self._acs_recover_min_deg = _acs_num("recover_nose_min_deg")
        self._acs_recover_max_deg = _acs_num("recover_nose_max_deg")
        self._acs_recover_max_s = _acs_num("recover_nose_max_s")
        # While the nose is brought into the band, ordinary climbs are held off
        # until this time (time.time()); a hard emergency is not.
        self._nose_recover_until = 0.0
        self._nose_recover_refused_log_ts = 0.0
        # ADR 147: the altitude doctrine mission_acs flies. The tree's hard
        # floor (behavior_tree.climb.alt_floor_m) sits above this mission's
        # level-off altitude, so the tree restarted the climb the script had
        # just stopped and the aircraft kept rising. Set, this is the floor
        # while acs is in play AND the armed sustain climb stands aside for
        # it; unset leaves the tree's own doctrine untouched.
        _acs_floor = _acs.get("alt_floor_m")
        self._acs_alt_floor_m = None if _acs_floor is None else float(_acs_floor)
        # The same evade-fuel reserve the tree's sustain climb honours, so the
        # scripted climb does not burn the afterburner fuel a missile alert
        # would need (ADR 075). Unset means no reserve, as for the tree.
        self._acs_fuel_reserve_pct = float(_cl_cfg.get("fuel_reserve_pct", 0.0))
        # ADR 147: the missions that fly their own altitude doctrine, keyed by
        # the name _set_last_mission records. A mission is in here only when its
        # block sets alt_floor_m; absent, the tree's floor and sustain band stand
        # for it, as for every other mission.
        self._own_altitude_floors_m = {}
        if self._acs_alt_floor_m is not None:
            self._own_altitude_floors_m["acs"] = self._acs_alt_floor_m
        self._climb_observe_s = float(_cl_cfg.get("pulse_observe_s", 2.5))
        self._climb_min_rate = float(_cl_cfg.get("min_climb_rate", 30.0))
        # ADR 076 d3: over-rotation ceiling. The spawn guard can hand the
        # climb an aircraft that is ALREADY pitching up, so the pulse
        # controller must be able to rotate back down, not just decline to
        # add more nose-up. None disables (unset in config).
        self._climb_max_rate = _cl_cfg.get("max_climb_rate")
        # ADR 081 d1: pitch ceiling. Near vertical the climb RATE decays
        # (speed bleeds), so the rate floor pulses more nose-up exactly when
        # over-rotated — the angle is the direct variable and outranks the
        # rate logic. ~10° of forward margin below vertical keeps a forward
        # velocity component (no trading through vertical into reversed
        # flight). None disables.
        self._climb_max_pitch_deg = _cl_cfg.get("max_pitch_deg")
        # ADR 086 d1 / SAF-010: the climb must hand the airframe back inside a
        # flyable pitch band. Releasing NOSE_UP, NOSE_DOWN and AFTERBURNER
        # together leaves it ballistic at the exit attitude — measured
        # 2026-08-21, a climb ending at +73 deg coasted 1500 m further, stalled
        # at 24 KPH and hit the ground with missiles still racked. None
        # disables the push (pre-ADR-086 behaviour).
        self._climb_pitch_lead_s = float(_cl_cfg.get("pitch_lead_s", 3.0))
        # ADR 159: the emergency climb's airbrake is for a steep dive only. A
        # flight path steeper than this brakes; shallower, the nose-up carries
        # the afterburner. None: the emergency climb never brakes.
        self._climb_brake_below_deg = _cl_cfg.get(
            "emergency_airbrake_below_deg",
            schema_default("behavior_tree.climb.emergency_airbrake_below_deg"))
        # Code Review 019 cycle 21 (ADR 159 amendment): a dive this fast brakes
        # at any angle until the speed is down to the release; None: off.
        self._climb_brake_above_kph = _cl_cfg.get(
            "emergency_airbrake_above_kph",
            schema_default("behavior_tree.climb.emergency_airbrake_above_kph"))
        self._climb_brake_release_kph = _cl_cfg.get(
            "emergency_airbrake_release_kph",
            schema_default("behavior_tree.climb.emergency_airbrake_release_kph"))
        # Code Review 019 cycle 36: a live pull-out alarm whose predicted lowest
        # point is under this (m) breaks the objective hold-off, as two agreeing
        # warnings do; None: never. The tree pushes the lowest point every tick.
        self._pullout_bypass_below_m = (_cl_cfg.get("pullout") or {}).get(
            "bypass_holdoff_below_m",
            schema_default("behavior_tree.climb.pullout.bypass_holdoff_below_m"))
        self._pullout_lowest_m: "float | None" = None
        # ADR 222 (Anomaly 021): the HUD altitude is mesh y, so over high rock that
        # fixed floor lies under the ground. In a `rock` round the bypass also measures
        # the tree's lowest point from the rock under the latest fix. ADR 231: main sets the share.
        _po_cfg = _cl_cfg.get("pullout") or {}
        self.pullout_rock_trial = RoundTrial(
            float(_po_cfg.get("rock_share",
                              schema_default("behavior_tree.climb.pullout.rock_share"))),
            PULLOUT_ROCK, PULLOUT_FIXED, label="pullout rock_share")
        self._pullout_rock_margin_m = float(_po_cfg.get(
            "rock_margin_m", schema_default("behavior_tree.climb.pullout.rock_margin_m")))
        self._pullout_rock_max_age_s = float(_po_cfg.get(
            "rock_max_age_s", schema_default("behavior_tree.climb.pullout.rock_max_age_s")))
        self._pullout_fresh_m: "float | None" = None
        self._rock_under_m: "float | None" = None
        self._rock_under_ts = 0.0
        # What the last bypass measured, for its log line.
        self._pullout_bypass_note = ""
        self._pullout_bypass_rock = False
        # ADR 088: abort a dive whose premise (empty rack) has expired.
        self._eject_abort_on_rearm = bool(_ecl.get("abort_on_rearm", True))
        # ADR 107: duration cap for the boundary turn. Bounded for the same
        # reason the climb is — an unbounded hold on two flight axes is a
        # failure nobody can interrupt.
        self._boundary_turn_max_s = float(
            (_cl_cfg.get("boundary_turn_max_s") or 12.0))
        self._climb_exit_pitch_deg = _cl_cfg.get("exit_pitch_deg")
        self._climb_exit_pulse_s = float(_cl_cfg.get("exit_push_pulse_s", 1.0))
        self._climb_exit_max_pulses = int(_cl_cfg.get("exit_push_max_pulses", 3))
        # ADR 107: BoundaryTurn owns roll AND pitch. ADR 101's roll-only turn
        # measured zero distance gain over a full 8 s budget (2026-09-03,
        # closest == final), because Climb held the nose up and banking without
        # pulling does not change the flight path.
        self._boundary_turning = threading.Event()
        self._boundary_turn_thread: "threading.Thread | None" = None
        self._boundary_turn_stop = threading.Event()
        self._climbing = threading.Event()
        self._climb_thread: "threading.Thread | None" = None
        self._climb_stop = threading.Event()
        # ADR 076 d1/d2 — spawn-attitude guard: hold NOSE_UP from death
        # detection through the respawn screen so the aircraft's first frames
        # of life are already pitching up (spawn-into-terrain anomaly).
        _sg_cfg = _cl_cfg.get("spawn_guard", {}) or {}
        self._spawn_guard_enabled = bool(_sg_cfg.get("enabled", False))
        self._sg_max_hold_s = float(_sg_cfg.get("max_hold_s", 90.0))
        self._sg_release_overlap_s = float(_sg_cfg.get("release_overlap_s", 2.5))
        # ADR 078: pulsed application — a continuous hold looped the live
        # aircraft at spawn (2026-08-17, 180-and-out-of-map).
        self._sg_pulse_s = float(_sg_cfg.get("pulse_s", 1.5))
        self._sg_observe_s = float(_sg_cfg.get("observe_s", 1.0))
        self._spawn_guarding = threading.Event()
        self._sg_stop = threading.Event()
        self._sg_watch_only = False          # ADR 191 D4
        self._sg_thread: "threading.Thread | None" = None
        # Stamped by notify_spawn_alive(); read by the guard thread (float
        # store is atomic under the GIL, same pattern as the cooldown stamps).
        self._sg_alive_deadline: "float | None" = None

        # Tracks how many programmatic presses are in flight, per key.
        # keyboard.KeyboardEvent has no is_injected attribute, so the getattr guard
        # in the maneuver hooks always falls back to False and cannot distinguish
        # machine-generated from human-generated key events. Incrementing a key's
        # count before keyboard.press() and decrementing after keyboard.release()
        # lets the hooks skip cancel logic for keys the mission pressed itself --
        # keyed per-key (not one global count) so wingman holding NOSE_DOWN during
        # an eject correction doesn't also swallow a player pressing ROLL_RIGHT to
        # manually take over (observed in production: the player's manual-takeover
        # keys could be silently ignored for the whole multi-second nose-down hold,
        # exactly the moments they'd most want to grab control).
        self._programmatic_key_counts: dict = {}
        self._programmatic_key_lock = threading.Lock()
        # Per-key deadline until which a maneuver-key press is still treated as
        # ours. Covers auto-repeat KeyPress events emitted while we held the key
        # but delivered by the XRecord listener AFTER we released it
        # (see _eject_key / _arm_release_grace).
        #
        # 1.0 s, not "a few ms": XRecord delivery lag scales with X-server load,
        # not with our release timing. In the 2026-08-14 soak session a
        # wingman roll_left release took 1.1 s to execute and a queued 'j'
        # repeat was delivered 391 ms AFTER the release — past the old 0.15 s
        # window — cancelling the mission into GAME_BATTLE_MANUAL mid-flight
        # with auto-restart suppressed. The cost is bounded and per-key: only
        # THE key wingman itself just released is deaf for 1 s; a genuine
        # takeover still lands via any other maneuver key, repeated presses
        # (the observed human pattern is 3+ taps over ~1.3 s), or the same key
        # after 1 s. SAF-001's 2.0 s cessation bound is still met.
        self._prog_release_grace_until: dict = {}
        self._prog_release_grace_s = 1.0

        # Optional callback fired immediately when Good Luck OCR succeeds, with the
        # captured frame.  Used by live capture mode to record the fixture at the
        # moment of detection rather than 13s later when the FSM trigger fires.
        self._on_good_luck_frame = None

        # Optional callback fired immediately when the player presses a maneuver key
        # to trigger manual takeover (GAME_BATTLE → GAME_BATTLE_MANUAL).  The frame
        # is captured BEFORE the FSM transition so the screenshot still shows the
        # GAME_BATTLE HUD — used by live capture mode for P2_020.
        self._on_manual_takeover_frame = None

    def register_hotkeys(self) -> None:
        """Register the operator hotkeys (CR-018-13).

        ``main`` calls this once, straight after construction, so building a
        Controller has no global side effect. It reads this module's
        ``keyboard_module`` at call time, so a test that swaps the backend gets
        the handlers registered on its stub.
        """
        _register_hotkeys(self, keyboard_module)

    def _release_manual_if_active(self) -> bool:
        """Operator hands the aircraft back (SAF-001). True if it was in manual.

        Manual is exited by respawn under the default config
        (mission.manual_takeover.persist_through_respawn: false), but the
        operator still needs a way out that does not require dying first. The
        auto-mission key is that way: it already means "wingman, take it", and
        it is registered as a handback key alongside MISSION_J20_KEY (Home,
        ADR 212) so it is delivered while manual is active.
        """
        try:
            if not self._manual_takeover_active():
                return False
            logger.info("\033[93mController: auto-mission key — returning control "
                        "to wingman (leaving GAME_BATTLE_MANUAL)\033[0m")
            self._manual_round_hold.clear()
            self._analyzer.trigger_event("manual_release")
            self.set_auto_respawn_restart(True)
            return True
        except Exception:
            logger.exception("Controller: manual release failed")
            return False

    def manual_held_for_round(self) -> bool:
        """SAF-001.4: True while an Enter takeover holds the aircraft for the
        rest of the round, so a respawn keeps GAME_BATTLE_MANUAL.

        @relation(SAF-001.4, scope=function)
        """
        return self._manual_round_hold.is_set()

    def end_manual_round_hold(self, reason: str) -> None:
        """SAF-001.4: the round is over (the FSM left battle), so the Enter
        hold ends and the next round starts under wingman.

        The takeover switched the respawn restart off, and it ends with the
        hold. Left off, it outlived the round: on 2026-12-05 at 04:47:57 and
        04:57:35 the next start stalled into GAME_UNKNOWN, where the health-alive
        restart is what launches the mission, and that restart read the takeover's
        switch. Both lives flew with no mission, straight out of the arena."""
        if self._manual_round_hold.is_set():
            self._manual_round_hold.clear()
            self._auto_respawn_restart = True
            logger.info("Controller: the Enter manual hold ends — %s", reason)

    def _enter_hands_back(self, display: "str | None" = None, state: int = 0) -> None:
        """SAF-001.4: a second Enter in GAME_BATTLE_MANUAL hands the aircraft
        back, as the handback key (Home, ADR 212) does: the hold ends, the FSM returns to
        GAME_BATTLE and the mission starts.

        @relation(SAF-001.4, scope=function)
        """
        logger.info("\033[93mController: Enter again — returning control to "
                    "wingman (leaving GAME_BATTLE_MANUAL) [%s]\033[0m",
                    describe_key_source(display, state))
        self.end_manual_round_hold("a second Enter handed the aircraft back")
        if self._analyzer is not None and not self._analyzer.trigger_event("manual_force_battle"):
            logger.warning("Controller: unable to force GAME_BATTLE via FSM trigger")
        if self.is_mission_running() and not self.is_mission_teardown_in_progress():
            return
        self._start_default_mission()

    def take_claimed_round(self) -> bool:
        """SAF-001.4: if Enter claimed this round, take the aircraft now.

        True means the round is the operator's and no mission may start. An
        Enter from before the battle has nothing to take over until the FSM
        reaches GAME_BATTLE, so it runs here, at the first instant it can.

        @relation(SAF-001.4, scope=function)
        """
        self._lobby_hold_takes_the_round()
        if not self._manual_round_hold.is_set():
            return False
        if self._analyzer is not None and self._analyzer.game_state == GameState.GAME_BATTLE:
            logger.info("Controller: Enter was pressed before the battle — "
                        "taking the aircraft at battle entry")
            self._handle_maneuver_key_press(MANUAL_TAKEOVER_KEY)
        return True

    def note_round_state(self, new_state: GameState) -> None:
        """SAF-001.4: what one FSM transition means for the Enter hold. Called
        by the main loop's state-change pass, in order, for every transition.

        Entering battle takes a claimed round: the starting loop has already
        done so on its route, and this covers GAME_UNKNOWN's. A claim outlives a
        stall (a battle can still follow it), and every other state outside
        battle means the round is over or never began.
        """
        if new_state == GameState.GAME_BATTLE:
            self.take_claimed_round()
        elif new_state not in BATTLE_STATES and new_state not in ROUND_START_STATES:
            self.end_manual_round_hold(f"the round is over or never began ({new_state.name})")

    def lobby_manual_active(self) -> bool:
        """SAF-001.5: True while the operator holds the lobby (Enter on the
        lobby screen). The lobby scan, the escape loop, the squadron visit and
        the GAME_WAITING re-click ask this before acting.

        @relation(SAF-001.5, scope=function)
        """
        return self._lobby_manual_hold.is_set()

    def end_lobby_manual(self, reason: str) -> None:
        """SAF-001.5: wingman has the lobby again."""
        if self._lobby_manual_hold.is_set():
            self._lobby_manual_hold.clear()
            logger.info("\033[93mController: lobby manual ends — %s; wingman "
                        "resumes\033[0m", reason)
            # Scan the lobby now, not at the quick-scan's next tick, so PLAY is
            # clicked within one OCR batch of the operator's Enter.
            if self._analyzer is not None:
                self._analyzer.wake_lobby_scan()

    def _lobby_hold_takes_the_round(self) -> None:
        """SAF-001.5: a battle began while the operator held the lobby, so the
        round is theirs under SAF-001.4's hold."""
        if self._lobby_manual_hold.is_set():
            self._lobby_manual_hold.clear()
            self._manual_round_hold.set()
            logger.info("\033[93mController: the battle began during lobby manual — "
                        "the round is yours (SAF-001.4). '%s' hands the aircraft "
                        "back.\033[0m", MISSION_J20_KEY)

    def _toggle_lobby_manual(self, game_state) -> bool:
        """SAF-001.5: Enter on the lobby screen (LOBBY_MANUAL_STATES) starts lobby
        manual; Enter again, in any state before a battle, ends it. True when the
        press was the toggle's.

        A press within LOBBY_ENTER_REPEAT_S of the previous one is the key's
        auto-repeat (X repeats a held key at about 25 Hz) and changes nothing.
        The clock restarts on every press, so a held key toggles once.

        @relation(SAF-001.5, scope=function)
        """
        holding = self._lobby_manual_hold.is_set()
        if not (game_state in LOBBY_MANUAL_STATES
                or (holding and game_state is not None
                    and game_state not in BATTLE_STATES)):
            return False
        now = time.time()
        last, self._last_lobby_enter_ts = self._last_lobby_enter_ts, now
        if now - last < LOBBY_ENTER_REPEAT_S:
            return True
        if holding:
            self.end_lobby_manual(f"Enter again in {game_state.name}")
        else:
            self._lobby_manual_hold.set()
            logger.info("\033[93mController: Enter — lobby manual (SAF-001.5): wingman "
                        "clicks nothing in the lobby until Enter again. A battle you "
                        "start is yours; '%s' hands it back.\033[0m", MISSION_J20_KEY)
            play_cue(self._manual_cue, "lobby manual")
        return True

    def _on_auto_mission_hotkey(self, _e=None):
        """AUTO_MISSION_KEY handler: read the screen now and click PLAY/READY.

        Outside a battle state the key starts `_scan_for_lobby_button`, which
        reads fresh frames until a lit PLAY or READY shows and hands it to the
        lobby scan to click. It looks at the screen, not at the FSM: at 08:25 on
        2026-12-06 the FSM said GAME_STARTING with the lobby's READY on screen,
        and the key did nothing. Until then it clicked the PLAY position without
        reading anything in GAME_LOBBY, did nothing in GAME_WAITING and
        GAME_STARTING, and held the lobby scan's own click off for 10 s.

        From a battle state (GAME_BATTLE, GAME_BATTLE_EJECT) a single press is
        REFUSED: the key can be hit by accident mid-flight (it was 'm', the
        game's own map key, until 2026-10-04), and forcing the FSM to GAME_LOBBY
        from a live battle sets the lobby quick-scan pressing ESC against the
        running game (2026-08-17 incident). A second press within 2 s still
        forces it, the deliberate stuck-state recovery. In GAME_BATTLE_MANUAL a
        single press hands the aircraft back (SAF-001).
        """
        now = time.time()
        if now - self._last_auto_mission_key_ts < 0.5:  # debounce: ignore key-repeat
            return
        self._last_auto_mission_key_ts = now
        if self._analyzer is None:
            return
        # SAF-001.5: this key means "wingman, run unattended".
        self.end_lobby_manual(f"'{AUTO_MISSION_KEY}' started unattended mode")
        current_state = self._analyzer.game_state
        # SAF-001: in manual this key means "wingman, take it back" — a single
        # press, because the operator is deliberately flying and asking. The
        # double-press guard below exists for the OTHER battle states, where the key
        # can be an accidental game binding mid-flight.
        if current_state == GameState.GAME_BATTLE_MANUAL:
            self._release_manual_if_active()
            return
        if current_state in (GameState.GAME_BATTLE, GameState.GAME_BATTLE_EJECT):
            if now - self._auto_mission_force_armed_ts > 2.0:
                self._auto_mission_force_armed_ts = now
                logger.info(
                    "Controller: '%s' pressed during %s — ignored (press again "
                    "within 2s to force GAME_LOBBY)",
                    AUTO_MISSION_KEY, current_state.name)
                return
            logger.info(
                "Controller: '%s' pressed twice during %s — forcing GAME_LOBBY",
                AUTO_MISSION_KEY, current_state.name)
        if self._on_auto_mission_key is not None:
            self._on_auto_mission_key()
        # Matchmaking is left alone unless the screen shows the lobby; any other
        # state is the stuck-state recovery, forced to GAME_LOBBY at once.
        if current_state not in (GameState.GAME_LOBBY, GameState.GAME_WAITING,
                                 GameState.GAME_STARTING):
            logger.info("Controller: '%s' key pressed — forcing GAME_LOBBY (was %s)",
                        AUTO_MISSION_KEY, current_state.name)
            self._analyzer.trigger_event("manual_reset")
        if self._lobby_key_scan is not None and self._lobby_key_scan.is_alive():
            return
        self._lobby_key_scan = threading.Thread(
            target=self._scan_for_lobby_button, args=(current_state,),
            name="lobby-key-scan", daemon=True)
        self._lobby_key_scan.start()

    def _scan_for_lobby_button(self, pressed_in: GameState) -> None:
        """AUTO_MISSION_KEY: read fresh frames `LOBBY_KEY_POLL_S` apart, for up
        to `LOBBY_KEY_SCAN_S`, until one shows a lit PLAY or READY (ADR 209 D5:
        a greyed one does not take a click) or UNREADY. A lit button takes the
        FSM to GAME_LOBBY if it is elsewhere and goes to the lobby scan, its
        retry hold lifted, so the scan clicks it within one OCR batch and under
        all its rules (finish round, squadron errand, join refused)."""
        if self._capture is None:
            logger.info("Controller: '%s' — no capture to read the screen with",
                        AUTO_MISSION_KEY)
            return
        started = time.time()
        greyed = False
        while time.time() - started < LOBBY_KEY_SCAN_S:
            try:
                frame = self._capture.grab_from_thread()
            except Exception as exc:
                log_suppressed(logger, "lobby_key_scan_grab", exc)
                frame = None
            # A failed read (None, CR-020-03) shows nothing here, as before.
            seen = (self._analyzer.read_after_round(frame) if frame is not None else None) or frozenset()
            if "UNREADY" in seen:
                logger.info("Controller: '%s' — UNREADY on screen: already ready, "
                            "waiting for the squad", AUTO_MISSION_KEY)
                return
            lit = [b for b in ("PLAY", "READY")
                   if b in seen and self._analyzer.lobby_button_lit(frame, b)]
            if lit:
                state = self._analyzer.game_state
                if state != GameState.GAME_LOBBY:
                    logger.info("Controller: '%s' — %s on screen in %s: the lobby is "
                                "up, forcing GAME_LOBBY", AUTO_MISSION_KEY, lit[0], state.name)
                    self._analyzer.trigger_event("manual_reset")
                logger.info("Controller: '%s' — %s lit on screen %.1fs after the press; "
                            "the lobby scan clicks it now", AUTO_MISSION_KEY, lit[0],
                            time.time() - started)
                self._analyzer.offer_lobby_frame(frame, clear_retry=True)
                return
            greyed = greyed or bool(seen & {"PLAY", "READY"})
            if self._exit_event is not None and self._exit_event.wait(LOBBY_KEY_POLL_S):
                return
            if self._exit_event is None:
                time.sleep(LOBBY_KEY_POLL_S)
        logger.info("Controller: '%s' — no lit PLAY or READY on screen in %.0fs%s "
                    "(pressed in %s); nothing clicked", AUTO_MISSION_KEY, LOBBY_KEY_SCAN_S,
                    " (greyed)" if greyed else "", pressed_in.name)

    def _record_action_intent(self, action_type: str, **payload):
        intent = {
            "timestamp": time.time(),
            "action_type": action_type,
            **payload,
        }
        with self._action_intents_lock:
            self._action_intents.append(intent)

    def get_action_intents(self) -> list[dict]:
        with self._action_intents_lock:
            return list(self._action_intents)

    def set_on_good_luck_frame(self, callback) -> None:
        """Register callback fired when Good Luck OCR is detected with frame payload."""
        self._on_good_luck_frame = callback

    def set_on_manual_takeover_frame(self, callback) -> None:
        """Register callback fired before manual takeover FSM transition with frame payload."""
        self._on_manual_takeover_frame = callback

    def _handle_maneuver_key_press(self, key_name: str, is_injected: bool = False,
                                   display: "str | None" = None,
                                   state: int = 0) -> bool:
        """Handle manual maneuver-key takeover logic.

        Returns True when the key press triggered mission cancel/manual takeover,
        claimed the coming round or toggled lobby manual, otherwise False.

        @relation(SAF-001, scope=function)
        @relation(SAF-001.1, scope=function)
        @relation(SAF-001.2, scope=function)
        @relation(SAF-001.4, scope=function)
        """
        if is_injected:
            return False
        # _programmatic_key_counts guards against is_injected being unreliable for keys
        # wingman actually injects (i/j/k/l). Keyed per-key, not one global flag: wingman
        # holding NOSE_DOWN during an eject correction must not also swallow the player
        # pressing a *different* maneuver key (e.g. ROLL_RIGHT) to take over. Arrow keys
        # are never injected, so skipping this check for them lets the user trigger manual
        # takeover during continuous key holds (afterburner, roll) without needing to find
        # a gap between mission key presses.
        # Arrow keys and the dedicated takeover key are never injected, so the
        # echo guard has nothing to protect against — and running them through
        # it would let a stale count swallow a deliberate takeover.
        if key_name not in ALT_FLIGHT_KEYS and key_name != MANUAL_TAKEOVER_KEY:
            with self._programmatic_key_lock:
                if self._programmatic_key_counts.get(key_name, 0) > 0:
                    return False
                # Trailing window after our own release: the X server auto-repeats
                # XTest-injected keys (measured ~25 Hz), and a repeat emitted while
                # we still held the key can be delivered by the XRecord listener a
                # few ms after the release drops the count to zero.
                if time.time() < self._prog_release_grace_until.get(key_name, 0.0):
                    logger.debug(
                        "Controller: maneuver key '%s' ignored — within post-release "
                        "grace of wingman's own key release (stale auto-repeat)",
                        key_name,
                    )
                    return False
        # The grace protects against stale keystrokes, and Enter cannot be one
        # for the same reason it skips the echo guard above. Applied to Enter it
        # dropped 12 of 73 presses, nearly all as a round began, which is when
        # the operator reaches for it (2026-10-30 to 11-01, SAF-001.4).
        if (key_name != MANUAL_TAKEOVER_KEY and self._game_battle_since
                and time.time() - self._game_battle_since < 2.0):
            logger.debug(
                "Controller: Maneuver key '%s' ignored — within 2s grace period of battle or eject entry",
                key_name,
            )
            return False
        # SAF-001.4: Enter in a battle state takes the aircraft for the rest of
        # the round whether or not wingman is flying this instant, so that
        # wingman does not take it back later in the round. In GAME_UNKNOWN it
        # claims the coming round. SAF-001.5: on the lobby screen
        # (LOBBY_MANUAL_STATES) it toggles lobby manual, and while that holds,
        # Enter before a battle ends it.
        game_state = self._analyzer.game_state if self._analyzer is not None else None
        # A climb, evade, or spawn-guard hold is commanded flight even with no
        # mission thread (the tree selects them with mission=False after a
        # respawn cancels the mission) — SAF-001's takeover must fire for
        # them too. So is a pursuit: mission_acs releases the
        # mission lock when they hand the aircraft to pursue_and_engage, and
        # before the pursuit counted here, Enter did nothing for the whole
        # pursuit and worked only after a respawn (operator, 2026-09-27 run).
        commanded_flight = (self.is_mission_running() or self._ejecting.is_set()
                            or self._pursuing.is_set()
                            or self._climbing.is_set() or self._missile_evading.is_set()
                            or self._spawn_guarding.is_set())
        # Never while wingman is flying: stopping commanded flight comes first.
        if (key_name == MANUAL_TAKEOVER_KEY and not commanded_flight
                and self._toggle_lobby_manual(game_state)):
            return True
        if key_name == MANUAL_TAKEOVER_KEY and game_state in BATTLE_STATES:
            # Enter is a toggle in battle (SAF-001.4): the first takes the
            # aircraft, the next hands it back. A press this soon after the
            # previous one is the key's auto-repeat (X repeats a held key at
            # about 25 Hz), and must not undo the press that took it.
            now = time.time()
            last, self._last_battle_enter_ts = self._last_battle_enter_ts, now
            if now - last < LOBBY_ENTER_REPEAT_S:
                return True
            if (game_state == GameState.GAME_BATTLE_MANUAL
                    and self._manual_round_hold.is_set()):
                self._enter_hands_back(display, state)
                return True
        round_hold = (key_name == MANUAL_TAKEOVER_KEY
                      and game_state in (GameState.GAME_BATTLE,
                                         GameState.GAME_BATTLE_EJECT,
                                         GameState.GAME_BATTLE_MANUAL))
        round_claim = key_name == MANUAL_TAKEOVER_KEY and game_state in ROUND_START_STATES
        if round_claim and not self._manual_round_hold.is_set():
            self._manual_round_hold.set()
            logger.info("\033[93mController: Enter — manual claimed for the coming "
                        "round (SAF-001.4): no mission will start. '%s' hands the "
                        "aircraft back once the battle begins.\033[0m", MISSION_J20_KEY)
        if not round_hold and not commanded_flight:
            if round_claim:
                return True
            logger.debug("Controller: maneuver key '%s' ignored — no commanded flight "
                         "(no mission, eject, pursuit, climb, evade or spawn guard) [%s]",
                         key_name, describe_key_source(display, state))
            return False

        # The source is logged with the takeover, not separately: a takeover
        # whose origin has to be reconstructed from a nearby line is a takeover
        # whose origin is lost as soon as the log rotates.
        logger.info("Controller: maneuver key '%s' pressed - entering "
                    "GAME_BATTLE_MANUAL (manual takeover) [%s]",
                    key_name, describe_key_source(display, state))
        if round_hold and not self._manual_round_hold.is_set():
            self._manual_round_hold.set()
            logger.info("\033[93mController: Enter — manual held until the round ends; a "
                        "respawn keeps it (SAF-001.4). Enter again or '%s' hands the aircraft back.\033[0m",
                        MISSION_J20_KEY)
        self._auto_respawn_restart = False
        self._eject_stop_reason = "manual_takeover"
        self._eject_stop.set()
        # SAF-001: cease ALL commanded flight — the FSM transition alone does
        # not stop the tactic hold threads (2026-08-17 session: the climb hold
        # kept pulsing nose-up 45 s into GAME_BATTLE_MANUAL). The events are
        # re-cleared by the next climb_mode/missile_evade_mode/spawn-guard
        # start.
        self._climb_stop.set()
        self._me_stop.set()
        self._sg_stop.set()
        self.cancel_mission()
        if self._analyzer is not None:
            try:
                if self._analyzer.game_state in (GameState.GAME_BATTLE, GameState.GAME_BATTLE_EJECT):
                    # Capture the pre-transition frame for live capture (P2_020).
                    # Frame is grabbed BEFORE trigger_event so the screenshot still
                    # shows the GAME_BATTLE HUD.
                    _mt_frame = None
                    if self._on_manual_takeover_frame is not None and self._capture is not None:
                        try:
                            _mt_frame = self._capture.grab_from_thread()
                        except Exception:
                            logger.exception("Controller: failed to capture manual takeover frame")
                    if self._analyzer.trigger_event("manual_takeover"):
                        play_cue(self._manual_cue, "GAME_BATTLE_MANUAL")
                    if _mt_frame is not None and self._on_manual_takeover_frame is not None:
                        try:
                            self._on_manual_takeover_frame(_mt_frame)
                        except Exception:
                            logger.exception("Controller: _on_manual_takeover_frame callback failed")
            except Exception:
                # SAF-001: takeover is a safety transition. The flight-input
                # stop above has already run, so swallowing keeps the aircraft
                # safe — but a silent swallow here would hide a failed
                # trigger_event("manual_takeover"), leaving the FSM in
                # GAME_BATTLE while the operator believes they have control.
                logger.exception(
                    "Controller: manual-takeover FSM transition failed after flight input was stopped")
        return True


    def nose_up(self, hold_seconds: float = 2.5, block: bool = True, ignore_cancel: bool = False):
        """Nose-up maneuver: presses and holds the configured nose-up key.

        Args:
            hold_seconds: How long to hold the key (default 2.5 seconds)
            ignore_cancel: Pass True for callers running after self._mission_cancel
                            is already set for the whole call's duration — same
                            rationale as roll_left/roll_right's own parameter
                            (ADR 136 precedent). Default False changes nothing
                            for the ambient tracking caller (HLDD 005).
        """
        # Use generic executor to perform the key press
        self._execute_key_press(NOSE_UP_KEY, hold_seconds=hold_seconds, block=block,
                                 action_name='nose_up', ignore_cancel=ignore_cancel)

    def nose_down(self, hold_seconds: float = 2.5, block: bool = True, ignore_cancel: bool = False):
        """Nose-down maneuver: presses and holds the configured nose-down key.

        Args:
            hold_seconds: How long to hold the key (default 2.5 seconds)
            ignore_cancel: See nose_up's own docstring.
        """
        # Use generic executor to perform the key press
        self._execute_key_press(NOSE_DOWN_KEY, hold_seconds=hold_seconds, block=block,
                                 action_name='nose_down', ignore_cancel=ignore_cancel)

    def afterburner(self, hold_seconds: float = 2.5, block: bool = True):
        """Afterburner: presses and holds the configured afterburner key.

        Args:
            hold_seconds: How long to hold the key (default 2.5 seconds)
        """
        # Use generic executor to perform the key press
        self._execute_key_press(AFTERBURNER_KEY, hold_seconds=hold_seconds, block=block, action_name='afterburner')

    def _inc_programmatic_key(self, key: str) -> None:
        with self._programmatic_key_lock:
            self._programmatic_key_counts[key] = self._programmatic_key_counts.get(key, 0) + 1

    def _dec_programmatic_key(self, key: str) -> None:
        with self._programmatic_key_lock:
            remaining = self._programmatic_key_counts.get(key, 0) - 1
            if remaining <= 0:
                self._programmatic_key_counts.pop(key, None)
            else:
                self._programmatic_key_counts[key] = remaining

    def _execute_key_press(self, key: str, hold_seconds: float = 2.5, block: bool = True, action_name: str | None = None, ignore_cancel: bool = False):
        """Generic key press executor used by maneuvers.

        Args:
            key: key name to press/release
            hold_seconds: duration to hold the key
            block: if True, run in current thread; otherwise spawn a daemon thread
            action_name: optional label for logging
        """
        label = action_name or key

        # SAF-001: in GAME_BATTLE_MANUAL the operator owns the aircraft. Flares
        # are the sole exception — they are a defensive reflex the operator
        # cannot reasonably win, and they command no flight axis.
        #
        # Enforced HERE rather than at each caller because the callers are many
        # (mission threads, tactic holds, weapon and padlock loops, recovery
        # paths) and a missed one leaves wingman holding a control surface.
        # Observed 2026-08-30: after takeover the aircraft climbed 550 m to
        # 7655 m on its own with 'e', 'p' and 'k' still held down, because the
        # transition stopped the SELECTION but not the presses already in
        # flight. The operator could not fly.
        if key != DEPLOY_FLARES_KEY and self._manual_takeover_active():
            logger.debug("Controller: %s suppressed — GAME_BATTLE_MANUAL", label)
            return

        # Add color coding for specific actions
        color_start = ""
        color_end = ""
        if action_name == "deploy_flares":
            color_start = "\033[93m"  # Yellow
            color_end = "\033[0m"
        elif action_name == "padlock_camera":
            color_start = "\033[94m"  # Blue
            color_end = "\033[0m"
        elif action_name == "fire_active_weapon":
            color_start = "\033[95m"  # Magenta
            color_end = "\033[0m"

        complete_color_start = color_start
        complete_color_end = color_end
        if action_name == "fire_active_weapon":
            complete_color_start = ""
            complete_color_end = ""

        logger.debug("%sController: %s - pressing '%s' key for %s seconds%s", color_start, label, key, hold_seconds, color_end)

        def _do_press():
            try:
                if self._simulate_os_input:
                    self._record_action_intent("key_press", key=key, hold_seconds=float(hold_seconds), action=label)
                    start = time.time()
                    while (time.time() - start) < hold_seconds:
                        if not ignore_cancel:
                            if self._mission_cancel.wait(timeout=0.05):
                                logger.debug("Controller: %s cancelled", label)
                                break
                        else:
                            time.sleep(0.05)
                    self._record_action_intent("key_release", key=key, action=label)
                    logger.debug("%sController: %s complete%s", complete_color_start, label, complete_color_end)
                    return
                if not keyboard_module:
                    logger.error("Controller: keyboard library not available for %s", label)
                    return
                logger.debug("Controller: using keyboard library for '%s' press", key)
                self._inc_programmatic_key(key)
                release_span = 0.0  # measured below; finally must not NameError
                try:
                    _press_key(key, owner=label)
                    start = time.time()
                    while (time.time() - start) < hold_seconds:
                        if not ignore_cancel:
                            if self._mission_cancel.wait(timeout=0.05):
                                logger.debug("Controller: %s cancelled", label)
                                break
                        else:
                            time.sleep(0.05)
                    release_started = time.time()
                    try:
                        _actuator.release(key, label)
                    except Exception:
                        logger.exception("Controller: failed to release '%s' key", key)
                    release_span = time.time() - release_started
                    logger.debug("%sController: %s complete%s", complete_color_start, label, complete_color_end)
                finally:
                    # Same stale-auto-repeat window as _eject_key: the X server
                    # repeats XTest-held keys, and queued repeats can land
                    # SECONDS after the release under load. Arm before dropping
                    # the count, scaled by the measured release latency.
                    self._arm_release_grace(key, span_s=release_span)
                    self._dec_programmatic_key(key)
            except Exception:
                logger.exception("Controller: %s failed", label)

        if block:
            _do_press()
        else:
            t = threading.Thread(target=_do_press, daemon=True)
            t.start()

    def airbrake(self, hold_seconds: float = 1.0, block: bool = True):
        """Apply airbrake by holding the configured airbrake key."""
        self._execute_key_press(AIRBRAKE_KEY, hold_seconds=hold_seconds, block=block, action_name='airbrake')

    def arm_turn_guard(self, seconds: "float | None" = None) -> None:
        """Suppress commanded left/right turns for `seconds` (ADR 132).

        Armed when mission_j20 starts — battle entry and every respawn restart
        go through it — so the aircraft flies the heading it spawned on for the
        first few seconds of a life. Spawn points face into the arena, so
        straight ahead is away from the edge and toward the middle.

        A DEADLINE, not a flag. The guard is a window; a boolean somebody
        forgets to clear leaves the aircraft unable to turn for the rest of the
        round, which is a far worse failure than the circling it prevents.
        """
        span = self._j20_turn_guard_s if seconds is None else float(seconds)
        if span <= 0:
            self._turn_guard_until = 0.0
            return
        self._turn_guard_until = time.monotonic() + span
        logger.info("\033[93m⟲ TURN GUARD: left/right turns suppressed for "
                    "%.0fs — flying the spawn heading (ADR 132)\033[0m", span)

    def is_turn_guarded(self) -> bool:
        """True while the post-spawn turn guard is active. Never raises.

        Fails OPEN — an unreadable guard reports "not guarded" and the turn
        proceeds. This runs on the tactic threads, so an exception here would
        take BoundaryTurn down entirely, and an aircraft that cannot turn at all
        is a far worse outcome than the few seconds of circling this prevents.
        """
        try:
            return time.monotonic() < self._turn_guard_until
        except AttributeError:          # partially built Controller
            return False

    def clear_turn_guard(self) -> None:
        """Drop the guard early (mission cancelled, manual takeover)."""
        self._turn_guard_until = 0.0

    def _turn_blocked(self, what: str) -> bool:
        """Gate for every COMMANDED turn. Logged, because a suppressed turn that
        leaves no trace looks exactly like a tactic that failed to fire."""
        if not self.is_turn_guarded():
            return False
        logger.info("Controller: %s suppressed — turn guard active for another "
                    "%.1fs (ADR 132)", what,
                    max(0.0, self._turn_guard_until - time.monotonic()))
        return True

    def set_target_tracker(self, tracker) -> None:
        """Wire in the TargetTracker instance (ADR 136).

        Called once from main.py after both objects exist — Controller
        cannot construct its own tracker (Design 005's TargetTracker is
        owned and configured alongside TrackingHudHandler). Until this is
        called, the eject heatdive loop stays a no-op.
        """
        self._target_tracker = tracker

    def set_jet_source(self, source) -> None:
        """Wire in the jet on record: () -> the name read off the lobby, or None
        (ADR 167, ADR 168). Late-bound: main builds the record after the
        Controller. One record, so the launch and the round's tag cannot disagree."""
        self._jet_source = source

    def special_weapon_profile(self) -> "dict | None":
        """The jet on record's `special_weapon` section ({ability, trigger,
        flares_at}), or None for a jet without one or a round whose jet was not read
        (ADR 173). The J-20's flare reload at 1 (operator, 2026-11-02) is one."""
        profile = profile_for_jet(self._jet_on_record(), self._jet_profiles) or {}
        section = profile.get("special_weapon")
        return dict(section) if section else None

    def set_round_note(self, note) -> None:
        """Wire in the session summary's event intake, (event_name, ts) -> None, so a
        round is tagged with the mission its trial drew (ADR 171). Late-bound, as
        set_jet_source."""
        self._round_note = note

    def set_hud_renderer(self, hud_renderer) -> None:
        """Wire in the HudRenderer instance (HLDD 005 fix, 2026-09-21).

        Called once from main.py, same pattern and same call site as
        set_target_tracker — Controller doesn't own or construct the
        renderer either (TrackingHudHandler does). Lets the eject heatdive
        loop write to the same live_hud.png the ambient tracking path uses,
        instead of leaving it frozen for the whole dive: TrackingHudHandler
        .tick() — the only other caller of maybe_render — is gated to
        GAME_BATTLE/GAME_BATTLE_MANUAL, and the dive runs entirely inside
        GAME_BATTLE_EJECT, which that gate excludes. Until this is called,
        the heatdive loop simply skips HUD rendering.
        """
        self._hud_renderer = hud_renderer

    def set_depth_perception(self, perception) -> None:
        """Code Review 019 cycle 11: the depth view the pursuit hands its
        pictures to (shadow), or None."""
        self._depth_perception = perception

    def set_terrain_service(self, service) -> None:
        """ADR 174 revision 2: the terrain service, so that its climb is not refused
        for a path that is already climbing (`_map_climb_wanted`)."""
        self._terrain_service = service

    def _steer_guard_shadow(self) -> None:
        """Design 020 Phase 7 (ADR 176), shadow: project the pitch and roll the chase holds
        this tick through the terrain service and log what a steer guard would have done.
        Flies nothing. One DEBUG line per tick with a command, one INFO line per change of
        verdict, so the offline pass can count crashes 3 to 15 s after each verdict."""
        service = getattr(self, "_terrain_service", None)
        if service is None or not getattr(service, "steer_guard_enabled", False):
            return
        pitch, roll = self._pitch_held, self._roll_held
        if pitch is None and roll is None:
            if self._steer_guard_verdict is not None:
                self._steer_guard_verdict = None
            return
        altitude = rate = None
        if self._analyzer is not None:
            try:
                snap = self._analyzer.get_telemetry()
                if snap is not None and snap.altitude_fresh():
                    altitude = snap.altitude_ahead(0.0)
                    rate = snap.altitude.rate
            except Exception:
                return
        try:
            verdict = service.steer_check(pitch, roll, altitude, rate, time.time())
        except Exception:
            logger.exception("Controller: steer guard check failed")
            return
        if verdict is None:
            return
        logger.debug("STEERGUARD: %s", verdict.log_text())
        now_verdict = (verdict.withhold_down, verdict.flip_roll)
        if now_verdict != self._steer_guard_verdict:
            if any(now_verdict):
                logger.info("Controller: STEER GUARD would %s (shadow, ADR 176): %s",
                            " and ".join(w for w, on in (("withhold nose-down", verdict.withhold_down),
                                                         ("flip the roll", verdict.flip_roll)) if on),
                            verdict.log_text())
            elif self._steer_guard_verdict is not None and any(self._steer_guard_verdict):
                logger.info("Controller: STEER GUARD clear again (shadow, ADR 176): %s",
                            verdict.log_text())
            self._steer_guard_verdict = now_verdict

    def _map_climb_wanted(self) -> bool:
        service = getattr(self, "_terrain_service", None)
        try:
            return bool(service is not None and service.climb_wanted())
        except Exception:
            logger.exception("Controller: terrain service climb check failed")
            return False

    def set_warning_agreement(self, agreement) -> None:
        """Code Review 019 cycle 25: the terrain-warning tracker; while it
        agrees, the crash recovery is not held off for a goal in view."""
        self._warning_agreement = agreement

    def set_agreement_trial(self, trial: AgreementTrial) -> None:
        """ADR 172: the trial that, in its `holdoff` rounds, keeps the agreement
        from breaking off a resupply approach."""
        self._agreement_trial = trial

    def agreement_trial_new_round(self) -> None:
        """A round has started (ADR 172), from the flare handler's state change, as
        for ADR 165: draw its arm, log it, and tag the round for the summary."""
        trial = getattr(self, "_agreement_trial", None)
        arm = trial.new_round() if trial is not None else None
        if arm is None:
            return
        logger.info("TERRAIN TRIAL: round %d — %s arm (ADR 172, share %.2f)",
                    trial.rounds, arm, trial.share)
        if self._round_note is not None:
            try:
                self._round_note("agree_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "agreement_trial_note", exc)

    def closing_brake_new_round(self) -> None:
        """A round has started: draw ADR 179's arm for it, log it, and tag the
        round for the summary."""
        brake = getattr(self, "_closing_brake", None)
        arm = brake.new_round() if brake is not None else None
        if arm is None:
            return
        logger.info("CLOSEBRAKE TRIAL: round %d — %s arm (ADR 179, share %.2f)",
                    brake.rounds, arm, brake.share)
        if self._round_note is not None:
            try:
                self._round_note("brake_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "closing_brake_note", exc)

    def _closing_brake_note(self) -> None:
        """ADR 179, every pursuit cycle in both arms: pass the tracked target's
        newest range reading on, for the closing speed and the encounter tally.
        Its failure must not cost the steering tick."""
        brake = self._closing_brake
        if not brake.enabled or self._target_range is None or self._gun_cluster is None:
            return
        try:
            reading = self._target_range.latest(self._gun_cluster, self._gun_range_max_age_s)
            if reading is not None and reading.ts != self._closing_brake_read_ts:
                self._closing_brake_read_ts = reading.ts
                brake.note(reading.km, reading.ts)
        except Exception as exc:
            log_suppressed(logger, "closing_brake_note", exc)

    def _closing_brake_goal(self, target_steers: bool) -> "str | None":
        """ADR 179: "closing target" while a `brake` round should hold the
        airbrake: the target steers, its range closes fast, and a fresh speed
        reading is at `min_kph` or more."""
        brake = self._closing_brake
        if not brake.enabled:
            return None
        try:
            if not target_steers:
                brake.stop("the target no longer has the steering")
                return None
            if not brake.wants(time.monotonic()):
                return None
            speed, _ts = self._speed_reading()
            if speed is None or speed < self._closing_brake_min_kph:
                brake.stop("no fresh speed" if speed is None else "%.0f KPH" % speed)
                return None
            return "closing target"
        except Exception as exc:
            log_suppressed(logger, "closing_brake_goal", exc)
            return None

    def turn_brake_new_round(self) -> None:
        """A round has started: draw the turn brake's arm, log it and tag the round."""
        brake = getattr(self, "_turn_brake", None)
        arm = brake.new_round() if brake is not None else None
        if arm is None:
            return
        logger.info("TURNBRAKE TRIAL: round %d — %s arm (share %.2f)",
                    brake.rounds, arm, brake.share)
        if self._round_note is not None:
            try:
                self._round_note("turn_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "turn_brake_note", exc)

    def _turn_brake_goal(self, target_steers: bool, err: "float | None",
                         err_y: "float | None", picture_ts: "float | None") -> "str | None":
        """Operator, 2026-11-21: "tight turn" while a `brake` round should hold
        the airbrake: the target steers, the aim point (ring or marker) is far
        off the crosshair with the target near, and a fresh speed reading is at
        `min_kph` or more. Tallies the trial's measure in both arms."""
        brake = self._turn_brake
        if not brake.enabled:
            return None
        try:
            km = None
            if self._target_range is not None and self._gun_cluster is not None:
                reading = self._target_range.latest(self._gun_cluster,
                                                    self._gun_range_max_age_s)
                km = reading.km if reading is not None else None
            if not target_steers:
                err = err_y = None
            if not brake.update(err, err_y, km, time.monotonic(), picture_ts):
                return None
            # Operator, 2026-11-21: "the braking to turn fast only works if speed
            # is high ... you can also engage afterburner to turn faster". Over
            # min_kph the airbrake, under burner_below_kph the afterburner, and
            # between them neither.
            speed, _ts = self._speed_reading()
            if speed is None:
                brake.stop("no fresh speed")
                return None
            if speed >= self._turn_brake_min_kph:
                return "tight turn"
            if speed < self._turn_burner_below_kph:
                self._turn_burn_wanted = True
            return None
        except Exception as exc:
            log_suppressed(logger, "turn_brake_goal", exc)
            return None

    def gun_aim_new_round(self) -> None:
        """A round has started: draw Design 021 Phase 3's arm for it, log it,
        and tag the round for the summary (as ADR 172 does)."""
        trial = getattr(self, "_ring_aim_trial", None)
        arm = trial.new_round() if trial is not None else None
        if arm is None:
            return
        logger.info("GUNAIM TRIAL: round %d — %s arm (Design 021 Phase 3, share %.2f)",
                    trial.rounds, arm, trial.share)
        if self._round_note is not None:
            try:
                self._round_note("gun_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "gun_aim_trial_note", exc)

    def lead_aim_new_round(self) -> None:
        """A round has started: draw ADR 247's arm, log it and tag the round."""
        self._target_lead.new_round(self._round_note)

    def pursuit_hold_new_round(self) -> None:
        """A round has started: draw ADR 181's arm for it, log it, and tag the
        round for the summary."""
        trial = getattr(self, "_pursuit_hold_trial", None)
        arm = trial.new_round() if trial is not None else None
        if arm is None:
            return
        logger.info("PURSUIT HOLD: round %d — %s arm (ADR 181, share %.2f)",
                    trial.rounds, arm, trial.share)
        if self._round_note is not None:
            try:
                self._round_note("hold_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "pursuit_hold_note", exc)

    def pursuit_holds_target(self) -> bool:
        """ADR 181: True while, in a `hold` round, a pursuit has had its target
        with the steering within `hold_target.view_s`. Nothing then takes the
        airframe from the chase: not the flare roll, the missile evade, the crash
        recovery or the terrain turn. A resupply marker, a control point or the
        crown with the steering is not a target."""
        trial = getattr(self, "_pursuit_hold_trial", None)
        if trial is None or trial.arm != _HOLD_ARM or not self._pursuing.is_set():
            return False
        return (self._pursuit_objective_kind == "target"
                and time.time() - self._pursuit_objective_ts < self._hold_target_view_s)

    def hold_terrain_escape(self, until: float) -> None:
        """ADR 214: a known-air escape holds the airframe until `until` (time.time())."""
        self._terrain_escape_until = max(self._terrain_escape_until, float(until))

    def terrain_escape_active(self) -> bool:
        """ADR 214: True while a known-air escape holds the airframe from the chase."""
        return time.time() < self._terrain_escape_until

    def note_hold_target_withheld(self, what: str) -> None:
        """Count and log something ADR 181 withheld for the target in view, at most
        once every 5 s for each kind, so the trade can be counted from the log."""
        now = time.time()
        if now - self._hold_target_log_ts.get(what, 0.0) < 5.0:
            return
        self._hold_target_log_ts[what] = now
        self._hold_target_withheld[what] = self._hold_target_withheld.get(what, 0) + 1
        logger.info("PURSUIT HOLD: %s withheld — the chase stays on its target (ADR 181)",
                    what)

    def _agreement_breaks_holdoff(self, objective: "str | None") -> bool:
        """Code Review 019 cycle 25: whether two agreeing terrain warnings set aside
        the hold-off for `objective` now. ADR 172: not for the resupply marker in a
        `holdoff` round."""
        agreement = getattr(self, "_warning_agreement", None)
        if agreement is None or not agreement.live():
            return False
        trial = getattr(self, "_agreement_trial", None)
        if trial is None or trial.agreement_breaks_holdoff(objective):
            return True
        now = time.time()
        if now - getattr(self, "_agreement_trial_log_ts", 0.0) >= 5.0:
            self._agreement_trial_log_ts = now
            logger.info("Controller: two terrain warnings agree with the %s in view — "
                        "this round's trial arm keeps the hold-off (ADR 172)", objective)
        return False

    def set_path_perception(self, perception) -> None:
        """Wire in the terrain perception the pursuit runs on its own frames
        (Code Review 019 step 3a, `clear_path.PathPerception`). Live runs only:
        main.py does not wire it for the replay and capture lanes, whose grabs
        hand out scripted screenshots. Shadow: it logs and draws."""
        self._path_perception = perception

    def _planned_aim(self, kind: str, marker, picture_ts: float, perception):
        """Where the steering points for `marker` (Code Review 019 step 3e).

        The planner's aim when it detours or escapes on a picture at most
        0.6 s older than this one, moved with the marker since; the marker
        itself otherwise, and always while steering is off for this kind.
        BLIND keeps the marker: whether a marker the planner cannot vouch for
        is still flown at is the approach decision (CR-019-12), not the
        planner's. Returns (x, y) and the plan followed, or None.
        """
        here = (float(marker.x), float(marker.y))
        if perception is None or not self._clear_path_steer.get(kind, False):
            return here, None
        view = perception.last
        plan = None if view is None else view.plan
        if (plan is None or plan.goal.kind != kind or plan.mode not in ("DETOUR", "ESCAPE")
                or not 0.0 <= picture_ts - view.picture_ts <= 0.6):
            if self._path_steer_mode is not None:
                logger.info("PATH STEER: %s straight at the marker again", kind)
                self._path_steer_mode = None
            return here, None
        aim = (plan.aim[0] + here[0] - plan.goal.x, plan.aim[1] + here[1] - plan.goal.y)
        if plan.label != self._path_steer_mode and time.time() - self._path_steer_logged >= 2.0:
            logger.info("PATH STEER: %s via %s, aim (%.0f,%.0f) for the marker at (%.0f,%.0f)%s",
                        kind, plan.label, aim[0], aim[1], here[0], here[1],
                        "" if plan.blocker_tau is None
                        else ", blocker closing in %.1f s" % plan.blocker_tau)
            self._path_steer_logged = time.time()
        self._path_steer_mode = plan.label
        return aim, plan

    def _path_own_state(self) -> "tuple[float | None, float | None]":
        """Airspeed (KPH, the fresh raw reading) and flight-path angle (degrees)
        from one telemetry snapshot, for the clear-path log (Code Review 019
        cycle 8: the two climb-out deaths seen and on 2026-10-15
        passed the marker at 1,134 and 1,233 KPH). None for what is not read."""
        if self._analyzer is None:
            return None, None
        try:
            snap = self._analyzer.get_telemetry()
        except Exception:
            return None, None
        if snap is None:
            return None, None
        speed = (float(snap.speed.value)
                 if snap.speed_fresh() and snap.speed.value is not None else None)
        return speed, snap.pitch_angle_deg()

    def _path_view_renderer(self, obs, health, missiles, flares, steering_target,
                            steering_label, steering_stale, render_state: dict):
        """The perception worker's callback for one pursuit picture: draw the HUD
        from the picture the view was taken on, with that cycle's steering. Its
        arguments are bound now, so a later cycle cannot change what is drawn."""
        hud = self._hud_renderer
        if hud is None:
            return None

        def _on_view(frame, view):
            # Cycle 11: the depth view's newest reading goes on the HUD with it.
            depth = getattr(self._depth_perception, "last", None)
            if depth is not None:
                view = replace(view, depth=depth)
            if hud.maybe_render(frame, obs, "PURSUIT_MODE", health, missiles, flares,
                                steering_target=steering_target,
                                steering_label=steering_label,
                                steering_stale=steering_stale,
                                path_view=view) is not None:
                render_state["ts"] = time.monotonic()
            # Cycles 5 and 7: a clip round each planner alarm, to label it from the screen.
            reason = _alarm_clip(getattr(view, "plan", None))
            if reason is not None:
                hud.note_alarm(reason)
        return _on_view

    def roll_left(self, hold_seconds: float = 0.3, block: bool = True, ignore_cancel: bool = False):
        """Roll left by holding the configured roll-left key."""
        if self._turn_blocked("roll_left"):
            return
        self._execute_key_press(ROLL_LEFT_KEY, hold_seconds=hold_seconds, block=block,
                                 action_name='roll_left', ignore_cancel=ignore_cancel)

    def roll_right(self, hold_seconds: float = 0.3, block: bool = True, ignore_cancel: bool = False):
        """Roll right by holding the configured roll-right key."""
        if self._turn_blocked("roll_right"):
            return
        self._execute_key_press(ROLL_RIGHT_KEY, hold_seconds=hold_seconds, block=block,
                                 action_name='roll_right', ignore_cancel=ignore_cancel)

    def orient_nose_to_target(
        self,
        error_norm: float,
        *,
        deadband: float = 0.05,
        kp: float = 0.30,
        min_hold_sec: float = 0.08,
        max_hold_sec: float = 0.35,
        cooldown_sec: float = 0.15,
        ignore_cancel: bool = False,
        sustained_hold: bool = False,
        seen_at: "float | None" = None,
    ) -> "str | None":
        """Apply roll correction toward a target.

        Args:
            error_norm: Normalized horizontal error in [-1, 1].
                        Negative = target left of center → roll left.
                        Positive = target right of center → roll right.
            deadband:   No-action zone around zero.
            kp:         Proportional gain; hold_sec = kp * abs(error_norm).
                        Ignored when sustained_hold is True.
            min_hold_sec / max_hold_sec: Clamp bounds on the roll hold duration.
                        Ignored when sustained_hold is True.
            cooldown_sec: Minimum interval between consecutive roll commands.
                        Ignored when sustained_hold is True.
            ignore_cancel: Pass True for callers running after self._mission_cancel
                            is already set for the whole call's duration (e.g. ADR
                            136's eject heatdive loop) — otherwise the hold is cut
                            to near-zero on the very first _mission_cancel.wait()
                            poll, since the event is already set (measured live,
                            2026-09-09: 0-11ms instead of the requested hold).
                            Has no effect when sustained_hold is True — see
                            _sustained_roll_hold's own note on why.
            sustained_hold: HLDD 005 Sustained-Hold Actuation (2026-09-23).
                            False (default): the original bounded-tap behavior
                            below, byte-identical. True: hold the key until
                            error_norm re-enters the deadband or changes sign,
                            the same shape Controller.boundary_turn_mode
                            already uses — see _sustained_roll_hold.
            seen_at:    time.monotonic() at which the picture error_norm was
                        read from was first grabbed (PictureClock); None for a
                        picture grabbed just now. Only tracking.hold_model
                        reads it, under sustained_hold.

        Returns:
            'left', 'right', or None if suppressed by deadband (both modes)
            or cooldown (tap mode only).
        """
        if sustained_hold:
            return self._sustained_roll_hold(error_norm, deadband, seen_at)
        if abs(error_norm) <= deadband:
            return None
        now = time.time()
        if now - self._last_orient_ts < cooldown_sec:
            return None
        hold = float(min(max(kp * abs(error_norm), min_hold_sec), max_hold_sec))
        self._last_orient_ts = now
        if error_norm < 0:
            self.roll_left(hold_seconds=hold, block=False, ignore_cancel=ignore_cancel)
            return "left"
        self.roll_right(hold_seconds=hold, block=False, ignore_cancel=ignore_cancel)
        return "right"

    def orient_pitch_to_target(
        self,
        error_norm_y: float,
        *,
        deadband: float = 0.05,
        kp: float = 0.30,
        min_hold_sec: float = 0.08,
        max_hold_sec: float = 0.35,
        cooldown_sec: float = 0.15,
        ignore_cancel: bool = False,
        sustained_hold: bool = False,
        seen_at: "float | None" = None,
        down_allowed: bool = True,
    ) -> "str | None":
        """Apply pitch correction toward a target (HLDD 005, 2026-09-21).

        Independent instance of orient_nose_to_target's control law, on the
        vertical axis: own cooldown timestamp (_last_pitch_orient_ts, not
        _last_orient_ts), own keys (NOSE_UP_KEY/NOSE_DOWN_KEY) — a roll
        command in flight never delays a pitch command or vice versa.

        Must never be called by the ADR 136 heatdive consumer.
        `eject_and_dive`'s own descent control (`_eject_descent_control`,
        ADR 069) already holds exclusive ownership of NOSE_UP_KEY/
        NOSE_DOWN_KEY for the whole dive, and ADR 058's dive-confirmation
        criterion depends on a cumulative real-hold-time measurement that
        assumes it is the only thing pressing that key — see HLDD 005's
        Safety and Gating Rules for the full reasoning. This method exists
        for the ambient tracking path and pursue_and_engage only. This
        restriction applies identically whether sustained_hold is set —
        holding NOSE_UP_KEY/NOSE_DOWN_KEY indefinitely is a *worse* second
        writer on that key than a bounded tap ever was, not a better one.

        Args:
            error_norm_y: Normalized vertical error in [-1, 1].
                          Negative = target above center → nose up.
                          Positive = target below center → nose down.
            deadband:   No-action zone around zero.
            kp:         Proportional gain; hold_sec = kp * abs(error_norm_y).
                        Ignored when sustained_hold is True.
            min_hold_sec / max_hold_sec: Clamp bounds on the pitch hold duration.
                        Ignored when sustained_hold is True.
            cooldown_sec: Minimum interval between consecutive pitch commands.
                        Ignored when sustained_hold is True.
            ignore_cancel: See orient_nose_to_target's own docstring — same
                            rationale, independent of that method's own flag.
                            Has no effect when sustained_hold is True.
            sustained_hold: See orient_nose_to_target's own docstring — same
                            mechanism, vertical axis. No search default: a
                            miss tick under sustained hold releases to
                            neutral here (release_pitch_hold), the operator
                            directive behind ROLL_LEFT_KEY's search hold was
                            roll-axis only.
            seen_at:    See orient_nose_to_target's own docstring.
            down_allowed: False while the caller's dive guard is active. Only
                        tracking.hold_model reads it, and refuses nose-down
                        whatever the error's sign.

        Returns:
            'up', 'down', or None if suppressed by deadband (both modes)
            or cooldown (tap mode only).
        """
        if sustained_hold:
            return self._sustained_pitch_hold(error_norm_y, deadband, seen_at, down_allowed)
        if abs(error_norm_y) <= deadband:
            return None
        now = time.time()
        if now - self._last_pitch_orient_ts < cooldown_sec:
            return None
        hold = float(min(max(kp * abs(error_norm_y), min_hold_sec), max_hold_sec))
        self._last_pitch_orient_ts = now
        if error_norm_y < 0:
            self.nose_up(hold_seconds=hold, block=False, ignore_cancel=ignore_cancel)
            return "up"
        self.nose_down(hold_seconds=hold, block=False, ignore_cancel=ignore_cancel)
        return "down"

    def _press_tracking_key(self, key: str, action: str) -> None:
        """Press and hold one tracking key indefinitely (Sustained-Hold
        Actuation, HLDD 005 2026-09-23) — the same low-level primitive and
        programmatic-key bracketing `boundary_turn_mode` already uses for
        its own held roll/pitch keys (`_climb_key` plus
        `_inc_programmatic_key`), applied here instead of a bounded tap.
        No `ignore_cancel`: unlike `_execute_key_press` (what `roll_left`/
        `roll_right`/`nose_up`/`nose_down` use), `_climb_key` never polls
        `_mission_cancel` at all, so there is nothing to ignore — every
        caller of this method already runs after `cancel_mission()`, same
        as `boundary_turn_mode` itself.
        """
        if key in _WATCHED_MANEUVER_KEYS:
            self._inc_programmatic_key(key)
        self._climb_key(key, press=True, action=action)
        self._note_hold_key(key, pressed=True)

    def _release_tracking_key(self, key: str, action: str) -> None:
        """Release a key `_press_tracking_key` pressed."""
        self._climb_key(key, press=False, action=action)
        self._note_hold_key(key, pressed=False)
        if key in _WATCHED_MANEUVER_KEYS:
            self._arm_release_grace(key)
            self._dec_programmatic_key(key)

    def _note_hold_key(self, key: str, pressed: bool) -> None:
        """Tell the axis's hold model a tracking key went down or came up. Every
        hold on the axis counts, the search roll and the icon's included: the
        nose is still moving from them when a target takes the axis."""
        axis, sign = _HOLD_AXIS_KEYS.get(key, (None, 0))
        model = self._hold_models.get(axis)
        if model is not None:
            model.key(sign if pressed else 0, time.monotonic())

    def _hold_plan(self, axis: str, error: float, deadband: float,
                   seen_at: "float | None"):
        """The hold model's plan for `error` on `axis`, or None with the model
        off (tracking.hold_model.enabled)."""
        model = self._hold_models.get(axis)
        if model is None:
            return None
        now = time.monotonic()
        return model.plan(error, now if seen_at is None else seen_at, now,
                          deadband=deadband, min_pulse_s=self._hold_min_pulse_s)

    def _cancel_hold_timer(self, axis: str) -> None:
        """Drop the axis's timed release. Called under _hold_lock."""
        timer = self._hold_timers.get(axis)
        if timer is not None:
            timer.cancel()
            self._hold_timers[axis] = None

    def _arm_hold_timer(self, axis: str, seconds: float) -> None:
        """Let the axis's target hold go `seconds` from now unless a later
        steering tick decides again first. Called under _hold_lock.

        A timer and not the next tick: a tick comes every 0.17 s at best and
        the hold a small error needs is shorter than that."""
        self._cancel_hold_timer(axis)
        timer = threading.Timer(seconds, self._hold_timer_fired, args=(axis, seconds))
        timer.daemon = True
        timer.name = "hold-release-%s" % axis
        self._hold_timers[axis] = timer
        timer.start()

    def _hold_timer_fired(self, axis: str, seconds: float) -> None:
        timer = threading.current_thread()
        if not self._hold_lock.acquire(timeout=_HOLD_LOCK_TIMEOUT_S):
            logger.warning("Controller: timed %s release skipped, hold lock busy", axis)
            return
        try:
            if self._hold_timers.get(axis) is not timer:
                return      # a later decision replaced or cancelled this one
            self._hold_timers[axis] = None
            why = "timed %.2fs" % seconds
            if axis == "roll":
                self.release_roll_hold(why=why)
            else:
                self.release_pitch_hold(why=why)
        finally:
            self._hold_lock.release()

    @_hold_state
    def _sustained_roll_hold(self, error_norm: float, deadband: float,
                             seen_at: "float | None" = None) -> "str | None":
        """Sustained-hold roll state machine (HLDD 005, 2026-09-23) — the
        `sustained_hold=True` branch of `orient_nose_to_target`. Holds a key
        until `error_norm` re-enters the deadband or changes sign, instead
        of computing a bounded tap; see that method's docstring for the
        public contract and this design's own HLDD section for why.

        With tracking.hold_model on, the model decides instead: the hold ends
        once the travel already commanded covers the error (`lead`), and a
        timer lets the key go after the time the rest needs (`timed`).
        """
        plan = self._hold_plan("roll", error_norm, deadband, seen_at)
        if plan is None:
            if abs(error_norm) <= deadband:
                self.release_roll_hold(why="deadband err=%+.3f" % error_norm)
                return None
            desired = "left" if error_norm < 0 else "right"
            why = "target err=%+.3f" % error_norm
        else:
            if plan.sign == 0:
                self.release_roll_hold(
                    why="deadband err=%+.3f" % error_norm if abs(error_norm) <= deadband
                    else "lead err=%+.3f pred=%+.3f" % (error_norm, plan.predicted))
                return None
            desired = "left" if plan.sign < 0 else "right"
            why = "target err=%+.3f pred=%+.3f hold=%.2fs rate=%.2f" % (
                error_norm, plan.predicted, plan.seconds, self._hold_models["roll"].rate_per_s)
        if not (self._roll_held == desired and self._roll_hold_reason == "target"):
            # Not already holding the right key for the right reason.
            prev = (self._roll_held, self._roll_hold_reason)
            if self._roll_held is not None:
                self._release_tracking_key(
                    ROLL_LEFT_KEY if self._roll_held == "left" else ROLL_RIGHT_KEY,
                    "tracking_roll")
            self._press_tracking_key(
                ROLL_LEFT_KEY if desired == "left" else ROLL_RIGHT_KEY, "tracking_roll")
            self._roll_held = desired
            self._roll_hold_reason = "target"
            self._log_roll_hold(prev, why)
        if plan is not None:
            self._arm_hold_timer("roll", plan.seconds)
        return desired

    # A pitch sample older than this gives no usable rate (the ambient tick
    # runs at the main loop's 1.5 s; a pursuit steers every ~0.1 s).
    _PITCH_RATE_MAX_GAP_S = 0.5
    # Closer samples than this give a rate dominated by pixel noise.
    _PITCH_RATE_MIN_GAP_S = 0.02

    @_hold_state
    def _sustained_pitch_hold(self, error_norm_y: float, deadband: float,
                              seen_at: "float | None" = None,
                              down_allowed: bool = True) -> "str | None":
        """Pitch's own instance of `_sustained_roll_hold` — no hold-reason
        state, since pitch has no search default to distinguish from.

        CR-018-01 lead release: when the previous sample is between
        _PITCH_RATE_MIN_GAP_S and _PITCH_RATE_MAX_GAP_S old the error rate is
        known, and a hold is released
        once the error extrapolated `_pitch_lead_s` ahead is inside the
        deadband or past centre. No key is pressed in that case either: the
        error is already closing fast enough on its own.

        With tracking.hold_model on, the model decides instead of the
        two-sample rate (which reads zero on a repeated picture, and during
        the lag after a press): a timer lets the key go after the time the
        rest of the error needs (`timed`). `down_allowed` False is the
        caller's dive guard, applied to the key the model chose and not to the
        error's sign."""
        plan = self._hold_plan("pitch", error_norm_y, deadband, seen_at)
        if plan is not None:
            if plan.sign == 0:
                self.release_pitch_hold(
                    why="deadband err_y=%+.3f" % error_norm_y
                    if abs(error_norm_y) <= deadband
                    else "lead err_y=%+.3f pred=%+.3f" % (error_norm_y, plan.predicted))
                return None
            if plan.sign > 0 and not down_allowed:
                self.release_pitch_hold(
                    why="dive guard pred=%+.3f" % plan.predicted)
                return None
            return self._hold_pitch_toward(
                "up" if plan.sign < 0 else "down",
                "target err_y=%+.3f pred=%+.3f hold=%.2fs rate=%.2f" % (
                    error_norm_y, plan.predicted, plan.seconds,
                    self._hold_models["pitch"].rate_per_s),
                plan.seconds)
        now = time.time()
        prev_sample = self._pitch_last_sample
        self._pitch_last_sample = (now, error_norm_y)
        if abs(error_norm_y) <= deadband:
            self.release_pitch_hold(why="deadband err_y=%+.3f" % error_norm_y)
            return None
        if self._pitch_lead_s > 0 and prev_sample is not None:
            dt = now - prev_sample[0]
            if self._PITCH_RATE_MIN_GAP_S <= dt <= self._PITCH_RATE_MAX_GAP_S:
                rate = (error_norm_y - prev_sample[1]) / dt
                predicted = error_norm_y + rate * self._pitch_lead_s
                if abs(predicted) <= deadband or predicted * error_norm_y < 0:
                    self.release_pitch_hold(
                        why="lead err_y=%+.3f pred=%+.3f" % (error_norm_y, predicted))
                    return None
        return self._hold_pitch_toward(
            "up" if error_norm_y < 0 else "down", "target err_y=%+.3f" % error_norm_y)

    def _hold_pitch_toward(self, desired: str, why: str,
                           seconds: "float | None" = None) -> str:
        """Hold the pitch key for `desired`, letting go of the other first, and
        with `seconds` let it go by timer. Called under _hold_lock."""
        if self._pitch_held != desired:
            prev = self._pitch_held
            if self._pitch_held is not None:
                self._release_tracking_key(
                    NOSE_UP_KEY if self._pitch_held == "up" else NOSE_DOWN_KEY,
                    "tracking_pitch")
            self._press_tracking_key(
                NOSE_UP_KEY if desired == "up" else NOSE_DOWN_KEY, "tracking_pitch")
            self._pitch_held = desired
            logger.debug("HOLD[pitch]: %s -> %s (%s)", prev, desired, why)
        if seconds is not None:
            self._arm_hold_timer("pitch", seconds)
        return desired

    @_hold_state
    def engage_roll_search(self, side: str = "left") -> None:
        """No target visible: hold the roll key for `side` until one reappears
        (operator directive, HLDD 005 Sustained-Hold Actuation, 2026-09-23)
        — a search default, not neutral, so the nose keeps sweeping
        instead of flying straight with nothing scanning for a new contact.
        `side` is the side the target or icon was last seen on (HLDD 015,
        2026-09-26: the fixed left search rolled past contacts on screen);
        left when nothing has been seen.
        Callers invoke this only when sustained_hold is in use; harmless to
        call otherwise since it only ever touches roll-hold state this
        design's own methods manage.

        Relabels rather than re-presses when that key is already held
        for a target — the physical key does not change, only why it is
        held — but always sets the reason to "search" so a later
        reacquisition (`_sustained_roll_hold` finding `_roll_hold_reason !=
        "target"`) is forced to treat the next real target as a fresh
        decision rather than a silent no-op.
        """
        side = "right" if side == "right" else "left"
        other = "left" if side == "right" else "right"
        self._cancel_hold_timer("roll")     # a search hold is not timed
        prev = (self._roll_held, self._roll_hold_reason)
        if self._roll_held == other:
            self._release_tracking_key(
                ROLL_RIGHT_KEY if other == "right" else ROLL_LEFT_KEY, "tracking_roll")
            self._roll_held = None
        if self._roll_held is None:
            self._press_tracking_key(
                ROLL_RIGHT_KEY if side == "right" else ROLL_LEFT_KEY, "tracking_roll")
            self._roll_held = side
        self._roll_hold_reason = "search"
        self._log_roll_hold(prev, "search %s" % side)

    def roll_on_miss(self, last_seen_ts: "float | None", resume_delay_s: float,
                     last_err: "float | None" = None,
                     centre_err: "float | None" = None,
                     centre_delay_s: "float | None" = None,
                     side: "str | None" = None) -> None:
        """No target this tick. Within `resume_delay_s` of the last tick one
        was visible, release the roll axis to neutral instead of resuming the
        search; only after that long unseen (or if none was ever seen) does
        `engage_roll_search` take over, toward `side` (the last known side;
        None searches left).

        Action item 001 (2026-09-24). `visible` is False on every
        TargetTracker LOST_GRACE tick too, and the tracker's own grace window
        is only ~0.4s, so without this a one-tick detection dropout right
        after a lock re-pressed ROLL_LEFT immediately (measured: wingman.log
        2026-09-24, over 1 s, target at screen centre in frame 16, at
        err=+0.366 by frame 17). Neutral rather than "keep the last
        direction": a target that has vanished would otherwise be chased with
        open-loop roll for the whole delay.

        Near-centre extension (operator, 2026-09-24: "it had more than enough
        time locked onto target but kept forcing left turn, it should have
        stopped left turn and focused on target"). When the last visible error
        was within `centre_err` the aircraft is already pointing at the target,
        so the wait is `centre_delay_s` (if longer) — spinning left after that
        only turns it away again. Measured on a 50 min session with the
        2.0 s delay in place: the search resumed with the target last seen
        within +-0.15 of centre in 6 of 10 pursuit cases and 23 of 41 dive
        cases. All three of last_err, centre_err and centre_delay_s must be
        given for it to apply.
        """
        delay, near_centre = _resume_delay(resume_delay_s, last_err, centre_err, centre_delay_s)
        if last_seen_ts is not None and time.time() - last_seen_ts < delay:
            self.release_roll_hold(
                why="miss within %.1fs of last lock%s"
                    % (delay, ", target was near centre" if near_centre else ""))
        else:
            self.engage_roll_search(side or "left")

    @_hold_state
    def release_roll_hold(self, why: str = "release") -> None:
        """Release whatever roll key Sustained-Hold Actuation is holding,
        search or target, for any reason. Safe no-op if nothing is held."""
        self._cancel_hold_timer("roll")
        if self._roll_held is None:
            return
        prev = (self._roll_held, self._roll_hold_reason)
        self._release_tracking_key(
            ROLL_LEFT_KEY if self._roll_held == "left" else ROLL_RIGHT_KEY,
            "tracking_roll")
        self._roll_held = None
        self._roll_hold_reason = None
        self._log_roll_hold(prev, why)

    def _log_roll_hold(self, prev: "tuple[str | None, str | None]", why: str) -> None:
        """One debug line per roll-hold state change (never per tick). The
        press/release path itself logs nothing on success, so before this the
        log could not say what the roll axis did — 2026-09-24's over-rotation
        had to be inferred from screenshots."""
        cur = (self._roll_held, self._roll_hold_reason)
        if cur != prev:
            logger.debug("HOLD[roll]: %s/%s -> %s/%s (%s)",
                         prev[0], prev[1], cur[0], cur[1], why)

    @_hold_state
    def release_pitch_hold(self, why: str = "release") -> None:
        """Release whatever pitch key Sustained-Hold Actuation is holding.
        Safe no-op if nothing is held.

        Logs one `HOLD[pitch]: <dir> -> None (<why>)` line whatever the path,
        so every press line has a matching end and a hold's length is the gap
        between the two. Before, only deadband and lead releases logged: a
        miss, dive-guard, yield or loop-exit release was silent, and 2 of 19
        holds in the 2026-09-25 session had no recorded end (one
        nose-down hold ran into a dive recovery)."""
        self._cancel_hold_timer("pitch")
        if self._pitch_held is None:
            return
        prev = self._pitch_held
        self._release_tracking_key(
            NOSE_UP_KEY if self._pitch_held == "up" else NOSE_DOWN_KEY,
            "tracking_pitch")
        self._pitch_held = None
        logger.debug("HOLD[pitch]: %s -> None (%s)", prev, why)

    @_hold_state
    def hold_roll_for_icon(self, side: "str | None", why: str) -> None:
        """HLDD 015 step 3: hold ROLL_LEFT or ROLL_RIGHT for the icon (reason
        "icon"), or release the roll (None: wings level). Same held-key state as
        Sustained-Hold Actuation, so a lock (`_sustained_roll_hold`, which
        treats any reason but "target" as a fresh decision) takes over cleanly."""
        if side is None:
            self.release_roll_hold(why=why)
            return
        self._cancel_hold_timer("roll")     # the icon's hold is not timed
        if self._roll_held == side and self._roll_hold_reason == "icon":
            return
        prev = (self._roll_held, self._roll_hold_reason)
        if self._roll_held is not None and self._roll_held != side:
            self._release_tracking_key(
                ROLL_LEFT_KEY if self._roll_held == "left" else ROLL_RIGHT_KEY,
                "tracking_roll")
            self._roll_held = None
        if self._roll_held is None:
            self._press_tracking_key(
                ROLL_LEFT_KEY if side == "left" else ROLL_RIGHT_KEY, "tracking_roll")
            self._roll_held = side
        self._roll_hold_reason = "icon"
        self._log_roll_hold(prev, why)

    @_hold_state
    def hold_pitch_for_icon(self, desired: "str | None", why: str) -> None:
        """HLDD 015 step 2b: hold NOSE_DOWN ("down"), NOSE_UP ("up") or neither
        (None) for the icon's points, on the same held-key primitives and
        `_pitch_held` state Sustained-Hold Actuation uses, so the tracker, the
        dive recovery and loop exit all release it the usual way. Clears the
        tracker's pitch-rate sample: its lead estimate must not difference an
        error against a sample taken before the icon took the axis."""
        if desired is None:
            self.release_pitch_hold(why=why)
            return
        self._cancel_hold_timer("pitch")    # the icon's hold is not timed
        if self._pitch_held == desired:
            return
        prev = self._pitch_held
        if prev is not None:
            self._release_tracking_key(
                NOSE_UP_KEY if prev == "up" else NOSE_DOWN_KEY, "tracking_pitch")
        self._press_tracking_key(
            NOSE_UP_KEY if desired == "up" else NOSE_DOWN_KEY, "tracking_pitch")
        self._pitch_held = desired
        self._pitch_last_sample = None
        logger.debug("HOLD[pitch]: %s -> %s (%s)", prev, desired, why)

    def release_tracking_holds(self, why: str = "release") -> None:
        """Release both axes' Sustained-Hold Actuation keys — called from
        cancel_mission()/release_for_manual_takeover() so a mid-hold
        cancellation or manual takeover never leaves a tracking-commanded
        key pinned down under the operator's own input."""
        self.release_roll_hold(why=why)
        self.release_pitch_hold(why=why)
        self.release_gun_hold(why=why)
        self.release_rocket_hold(why=why)
        self._rearm_afterburner(False)
        self._rearm_airbrake(False)
        self._pitch_last_sample = None

    # A climb-out started at the pass is this rearm's: the count that shows the
    # rearm 1.4 s later (median, up to 4 s), and its confirmation, start no
    # second one inside this long.
    _REARM_CLIMB_ONCE_S = 8.0

    def _start_rearm_climb_out(self, why: str, yielding: bool) -> float:
        """Start the climb-out after a resupply: nose-up and afterburner at
        once, the roll released. Returns the time it ends. While the dive
        recovery has the airframe nothing is pressed; the steering loop takes
        it up when the recovery hands back, if the time is not over."""
        logger.info("RESUPPLY: rearm climb-out, nose up and afterburner for %.1fs (%s)",
                    self._resupply_rearm_climb_s, why)
        self._approach_brake_off("rearm climb-out")
        if not yielding:
            self.release_roll_hold(why="rearm climb-out")
            self.hold_pitch_for_icon("up", "rearm climb-out")
            self._rearm_climb_throttle(True)
        return time.time() + self._resupply_rearm_climb_s

    # The approach brake's switch for each objective it can brake for.
    _BRAKE_GOAL_KEYS = {"resupply": "resupply", "control point": "control_point",
                        "crown": "crown", "dive": "dive"}

    def _dive_brake_goal(self) -> "str | None":
        """Code Review 019 cycle 27 (envelope protection, part 1): "dive" while
        the flight path points `dive_path_deg` or more below level under
        `dive_below_m`, for a pursuit cycle no objective's marker steers.

        Over 31,589 HUD samples of 2026-10-17/18 a kill-card crash followed
        within 8 s 0.8 to 3.1% of the time while climbing, at any speed; in a
        dive of -10 to -30 deg 3.1% under 600 KPH and 11.8% at 1,100 and over;
        steeper than -30 deg 6.4% and 37.1%. The nose comes up a median
        21 deg/s at 400-599 KPH and 3 to 5 deg/s at 1,000-1,399 (cycle 21), so a
        fast dive has lost the pitch it needs to pull out. The approach brake,
        the same dose on objective approaches, cut the crashes after a rearm
        climb-out from 31% to 19% in its A/B. None when the path or the
        altitude has no fresh reading.

        Cycle 27b: a dose started for a dive runs its course while the path
        still points below level, or while the readings are stale; its time,
        a reading at the target and the vetoes still end it. Live on
        2026-10-18 a 3.0 s dose at 1,533 KPH let go after 1.5 s when the path
        read -10 deg, with the speed still 1,502 KPH: the path is an average
        over the OCR cadence and wanders across the threshold in a dive.
        """
        cfg = self._approach_brake_cfg
        if not cfg.get("dive") or self._analyzer is None:
            return None
        # ADR 171: at any height. dive_below_m is for a chase; every fast J-20 dive
        # of 2026-11-01 began above it, at 2,059 to 2,978 KPH.
        if self._descent_flying:
            return "dive"
        running = self._approach_brake_held and self._dive_dose_running
        try:
            snap = self._analyzer.get_telemetry()
        except Exception:
            snap = None
        path = alt = None
        if snap is not None and snap.altitude_fresh():
            path = snap.pitch_angle_deg()
            alt = snap.altitude.stable_value
        if path is None or alt is None:
            return "dive" if running else None
        if path <= float(cfg["dive_path_deg"]) and alt < float(cfg["dive_below_m"]):
            self._dive_brake_state = (path, alt)
            return "dive"
        if running and path < 0.0:
            self._dive_brake_state = (path, alt)
            return "dive"
        self._dive_brake_end_why = ("no longer a dive (path %+.0f deg at %.0f m)"
                                    % (path, alt))
        return None

    def _approach_brake_tick(self, goal: "str | None") -> None:
        """Code Review 019 cycle 9 (operator, 2026-10-15): the airbrake on the
        approach to an objective, one pursuit cycle. `goal` names the objective
        whose marker has the steering ("resupply", "control point" or "crown"),
        None when none has it or a climb-out or a recovery runs; each has its own
        switch. Cycle 13: overnight on 2026-10-15/16, 29 of 68 control-point
        fly-throughs were followed by a death within 10 s, 59 of the 68 over 850
        KPH, 10 of the 16 classified deaths terrain; after the braked resupply
        passes none of the classified deaths was terrain.

        Four of the five climb-out deaths seen on 2026-10-15 passed the marker at
        1,134 to 1,299 KPH, with cruise holding the afterburner. The speed is read
        about every 3 s and the airbrake takes 500 to 600 KPH off in that time
        (ADR 159), so braking to a threshold would overshoot by hundreds of KPH.
        Each fresh reading above `cap_kph` starts a dose instead, (reading -
        target_kph) / decel_kph_s seconds, at most `max_dose_s`; a fresh reading at
        or below `target_kph` ends one early.
        """
        cfg = self._approach_brake_cfg
        now = time.time()
        # Operator, 2026-11-21: the turn brake, held for as long as the goal is
        # given (the TurnBrake decides), with the same vetoes.
        if goal == "tight turn":
            veto = self._approach_brake_veto(now)
            if veto is not None:
                self._turn_brake.stop(veto)
                self._approach_brake_off(veto)
                return
            if self._closing_brake_holds:
                self._closing_brake_holds = False
                self._closing_brake_held_s += max(0.0, now - self._closing_brake_since)
                self._closing_brake.stop("handed to the turn brake")
            if not self._turn_brake_holds:
                self._turn_brake_holds = True
                self._turn_brake_since = now
                self._turn_brake_count += 1
                logger.info("TURNBRAKE: airbrake on — the aim point is far off the crosshair")
            self._dive_dose_running = False
            self._approach_brake_until = now + 1.0
            self._approach_brake_on()
            return
        if self._turn_brake_holds:
            self._turn_brake_holds = False
            self._turn_brake_held_s += max(0.0, now - self._turn_brake_since)
            why = self._turn_brake.why_off or "the turn brake's goal ended"
            self._turn_brake.stop("handed to the %s brake" % goal if goal else why)
            if goal is not None:
                logger.info("TURNBRAKE: airbrake handed to the %s brake", goal)
            else:
                self._approach_brake_off("turn brake: " + why)
        # ADR 179: the chase closing fast on a near target. Held for as long as
        # the goal is given, not dosed on the speed; the vetoes are the same.
        if goal == "closing target":
            veto = self._approach_brake_veto(now)
            if veto is not None:
                self._approach_brake_off(veto)
                return
            if not self._closing_brake_holds:
                self._closing_brake_holds = True
                self._closing_brake_since = now
                self._closing_brake_count += 1
                closing = self._closing_brake.closing_mps()
                logger.info("CLOSEBRAKE: airbrake on — the target is closing at %s m/s",
                            "?" if closing is None else "%.0f" % closing)
            self._dive_dose_running = False
            self._approach_brake_until = now + 1.0
            self._approach_brake_on()
            return
        if self._closing_brake_holds:
            if goal is not None and self._approach_brake_held:
                # Another brake wants the key: hand it over held, not released
                # and pressed again in the same millisecond (live 04:24:37, a
                # fast dive took it 0.2 s after the closing brake went on).
                self._closing_brake_holds = False
                self._closing_brake_held_s += max(0.0, now - self._closing_brake_since)
                self._closing_brake.stop("handed to the %s brake" % goal)
                logger.info("CLOSEBRAKE: airbrake handed to the %s brake", goal)
            else:
                self._approach_brake_off(self._closing_brake.why_off
                                         or "the target no longer has the steering")
        if not cfg["enabled"]:
            return
        armed = goal is not None and bool(cfg.get(self._BRAKE_GOAL_KEYS.get(goal, ""), False))
        unarmed = (self._dive_brake_end_why if self._dive_dose_running
                   else "no braked objective has the steering")
        veto = (None if armed else unarmed) or self._approach_brake_veto(now)
        if veto is not None:
            self._approach_brake_off(veto)
            return
        cap, target = self._approach_brake_limits(goal)
        reading, read_ts = self._speed_reading()
        if reading is not None and read_ts != self._approach_brake_read_ts:
            self._approach_brake_read_ts = read_ts
            if reading > cap:
                dose = min(float(cfg["max_dose_s"]),
                           (reading - target) / float(cfg["decel_kph_s"]))
                self._approach_brake_until = now + dose
                self._dive_dose_running = goal == "dive"
                if goal == "dive" and self._dive_brake_state is not None:
                    where = "in a dive (%+.0f deg at %.0f m)" % self._dive_brake_state
                else:
                    where = "on the %s approach" % goal
                logger.info("SPEEDCAP: %.0f KPH over the %.0f KPH cap %s: airbrake "
                            "for %.1f s", reading, cap, where, dose)
                self._approach_brake_on()
            elif self._approach_brake_held and reading <= target:
                self._approach_brake_off("%.0f KPH reached" % reading)
                return
        if self._approach_brake_held and now >= self._approach_brake_until:
            self._approach_brake_off("dose given")

    def _approach_brake_limits(self, goal: "str | None") -> "tuple[float, float]":
        """The cap and target for this goal. The resupply approach has its own
        (2026-10-24): over 25 logs the pull-out trigger broke the resupply
        hold-off in 143 dives, at a median 1,003 KPH, the reading before at 834
        (over 850 in 46%, over 700 in 82%). At 938 m and -38 deg a pull-out
        bottoms out at -79 m from 1,000 KPH and 403 m from 700."""
        cfg = self._approach_brake_cfg
        if goal == "resupply":
            return (float(cfg.get("resupply_cap_kph", cfg["cap_kph"])),
                    float(cfg.get("resupply_target_kph", cfg["target_kph"])))
        return float(cfg["cap_kph"]), float(cfg["target_kph"])

    def _approach_brake_veto(self, now: float) -> "str | None":
        """Why the approach brake may not hold now, or None: a takeover, a climb
        or an eject owns the airframe, or a missile evade wants the speed."""
        if self._manual_takeover_active():
            return "manual takeover"
        if self._climbing.is_set():
            return "a climb has the airframe"
        if self._ejecting.is_set():
            return "eject"
        if self._missile_evading.is_set() or now < self._ab_evade_until:
            return "missile evade"
        return None

    def _approach_brake_on(self) -> None:
        """Hold the airbrake for the approach. Cruise yields first and its burner
        comes up at once (ADR 151 D4): the two cancel each other (ADR 137)."""
        if self._approach_brake_held:
            return
        self._approach_brake_held = True
        _actuator.reevaluate(AFTERBURNER_KEY)
        self._climb_key(AIRBRAKE_KEY, press=True, action="approach_brake")

    def _approach_brake_off(self, why: str) -> None:
        """Let the approach brake go, if it holds; cruise's burner comes back on
        its next tick. While the emergency climb holds the airbrake the key is
        that climb's (ADR 137), so it is left down for the climb to release."""
        self._approach_brake_until = 0.0
        self._dive_dose_running = False
        self._dive_brake_end_why = "no braked objective has the steering"
        if getattr(self, "_closing_brake_holds", False):
            self._closing_brake_holds = False
            self._closing_brake_held_s += max(0.0, time.time() - self._closing_brake_since)
        if getattr(self, "_turn_brake_holds", False):
            self._turn_brake_holds = False
            self._turn_brake_held_s += max(0.0, time.time() - self._turn_brake_since)
            self._turn_brake.stop(why)
        if not getattr(self, "_approach_brake_held", False):
            return
        self._approach_brake_held = False
        if not self._climb_emergency_active:
            self._climb_key(AIRBRAKE_KEY, press=False, action="approach_brake")
        logger.info("SPEEDCAP: airbrake released (%s)", why)

    def _speed_reading(self) -> "tuple[float | None, float | None]":
        """The fresh raw speed reading (KPH) and when it was accepted, from one
        telemetry snapshot; (None, None) without one."""
        if self._analyzer is None:
            return None, None
        try:
            snap = self._analyzer.get_telemetry()
        except Exception:
            return None, None
        if snap is None or not snap.speed_fresh() or snap.speed.value is None:
            return None, None
        return float(snap.speed.value), snap.speed.ts

    def _rearm_climb_dive(self) -> bool:
        """ADR 159 for the rearm climb-out: True while the path is a dive the
        emergency climb would brake, steeper than ``emergency_airbrake_below_deg``
        or below level at ``emergency_airbrake_above_kph`` or more (held down to
        the release speed). An unknown angle keeps the current state.

        2026-11-08, logs of 11-01 to 11-08: a climb-out started in a dive steeper
        than -20 deg was followed by a crash 18% of the time (-20 to -40, n=62) and
        28% (steeper, n=18) when the pass started it, against 4% from a shallower
        path; it lit the afterburner at once. Stormbreak, 00:19:28.9: from -42 deg
        and 826 KPH, with the approach brake just let go, the nose went on to -61
        deg under nose-up and afterburner before the emergency climb braked."""
        if self._analyzer is None:
            return False
        try:
            snap = self._analyzer.get_telemetry()
        except Exception:
            return self._rearm_brake_held
        angle = snap.pitch_angle_deg() if snap is not None else None
        if angle is None:
            return self._rearm_brake_held
        if angle >= 0:
            return False
        limit = self._climb_brake_below_deg
        if limit is not None and angle < float(limit):
            return True
        above, release = self._climb_brake_above_kph, self._climb_brake_release_kph
        speed = snap.speed.value if snap.speed_fresh() else None
        if above is None or speed is None:
            return False
        if self._rearm_brake_held and release is not None:
            return speed > float(release)
        return speed >= float(above)

    def _rearm_climb_throttle(self, climbing_out: bool) -> None:
        """The climb-out's throttle: the airbrake in a dive the emergency climb
        would brake (`_rearm_climb_dive`), else the afterburner. The burner comes
        down before the airbrake goes up (ADR 137: they cancel each other)."""
        brake = climbing_out and self._rearm_climb_dive()
        self._rearm_afterburner(climbing_out and not brake)
        self._rearm_airbrake(brake)

    def _rearm_airbrake(self, hold: bool) -> None:
        """The climb-out's hold on the airbrake (owner `rearm_climb`, which yields
        to a takeover and to the emergency climb)."""
        if hold and self._may_hold_key(AIRBRAKE_KEY, requester="rearm_climb"):
            if not self._rearm_brake_held:
                self._rearm_brake_held = True     # the evade's burner yields first (ADR 128 D9)
                _actuator.reevaluate(AFTERBURNER_KEY)
                self._climb_key(AIRBRAKE_KEY, press=True, action="rearm_climb")
                logger.info("RESUPPLY: rearm climb-out in a steep or fast dive: airbrake "
                            "on, afterburner off (ADR 159)")
        elif self._rearm_brake_held:
            self._climb_key(AIRBRAKE_KEY, press=False, action="rearm_climb")
            self._rearm_brake_held = False

    def _turn_burner(self, hold: bool, why: str = "") -> None:
        """Operator, 2026-11-21: the turn assist's lease on the afterburner, taken
        while a `brake` round's far aim point is flown under burner_below_kph and
        given back otherwise. The key is leased (ADR 151): giving it back lifts it
        only if cruise or another holder does not still want it."""
        if hold and self._may_hold_key(AFTERBURNER_KEY, requester="turn_burner"):
            self._climb_key(AFTERBURNER_KEY, press=True, action="turn_burner")
            if not self._turn_burner_held:
                self._turn_burner_held = True
                self._turn_burner_since = time.time()
                self._turn_burner_count += 1
                logger.info("TURNBRAKE: afterburner on — the aim point is far off the "
                            "crosshair at low speed")
        elif self._turn_burner_held:
            self._turn_burner_held = False
            self._turn_burner_held_s += max(0.0, time.time() - self._turn_burner_since)
            self._climb_key(AFTERBURNER_KEY, press=False, action="turn_burner")
            logger.info("TURNBRAKE: afterburner released (%s)",
                        why or self._turn_brake.why_off or "the turn no longer wants it")

    def _rearm_afterburner(self, hold: bool) -> None:
        """The rearm climb-out's lease on the afterburner: taken and renewed
        while `hold`, given back otherwise. The key is leased (ADR 151), so
        giving it back lifts it only if cruise or another holder does not
        still want it."""
        if hold and self._may_hold_key(AFTERBURNER_KEY, requester="rearm_climb"):
            self._climb_key(AFTERBURNER_KEY, press=True, action="rearm_climb")
            self._rearm_ab_held = True
        elif self._rearm_ab_held:
            self._climb_key(AFTERBURNER_KEY, press=False, action="rearm_climb")
            self._rearm_ab_held = False

    # Once firing, the gun keeps going until the target is this many times
    # gun_centre_err out, so a target sitting on the edge does not chatter the key.
    _GUN_RELEASE_FACTOR = 1.5

    def _pursuit_gun_tick(self, visible: bool, err: "float | None",
                          err_y: "float | None") -> None:
        """Hold FIRE_MACHINE_GUN while the tracked target is at the centre of
        the screen (operator, 2026-09-28: "turn on machine gun 'a' when target
        reaches center of screen"), on every pursuit steering tick.

        Centred means within gun_centre_err on both axes, the tracker's error in
        half-frame units, the same box the steering deadband leaves alone. The
        key is held, not tapped, and let go once the target is
        _GUN_RELEASE_FACTOR times that far out, or not visible; every other
        release (takeover, cancel, loop exit, dive recovery) comes through
        release_tracking_holds.

        ADR 182 (operator, 2026-11-15): "as long as the gun lead is being
        displayed it should activate, it is wingman's job to align the center of
        the screen to the gun lead". While a lead ring of the tracked target is
        in use (ADR 178 D2), the gun holds wherever the ring is; the chase
        steers the crosshair onto it."""
        if not self._pursuit_gun_on_centre:
            return
        factor = self._GUN_RELEASE_FACTOR if self._gun_held_since is not None else 1.0
        ring_px = self._ring_aim_px
        shown_px = self._ring_shown_px if self._gun_fire_while_ring else None
        if shown_px is not None:
            # ADR 182 D6 (operator, 2026-11-15): also while a resupply run, a
            # resupply search or an objective has the steering. `visible` is the
            # chase's (False then); the ring in use already needs the tracked
            # target in view on the picture (_ring_aim).
            ring_px = shown_px
            centred = True
        elif ring_px is not None:
            # Design 021 Phase 3: while the chase aims at the lead ring, the gun
            # holds while the ring is within fire_px of the crosshair.
            centred = bool(visible) and ring_px <= self._ring_fire_px * factor
        else:
            limit = self._pursuit_gun_centre_err * factor
            centred = (bool(visible) and err is not None and err_y is not None
                       and abs(err) <= limit and abs(err_y) <= limit)
        if (not centred and self._gun_held_since is not None
                and self._gun_fire_while_ring and self._ring_fire_hold_s > 0
                and self._ring_seen_ts is not None and self._ring_pic_ts is not None
                and self._ring_pic_ts - self._ring_seen_ts <= self._ring_fire_hold_s):
            # Operator, 2026-11-21: the ring is still on screen; the detector
            # missed it on this picture.
            centred = True
            ring_fire = True
        else:
            ring_fire = centred and (shown_px is not None or ring_px is not None)
        # Operator, 2026-11-13: only under gun_max_range_km, read off the
        # tracked nameplate. No fresh reading of this nameplate is out of range.
        # Operator, 2026-11-21: "the gun should always fire if ring is on
        # screen even if range is unknown": the game draws the ring only in gun
        # range, so firing on the ring skips the range rule.
        in_range, rng, km = True, "", None
        if self._target_range is not None:
            reading = self._target_range.latest(self._gun_cluster, self._gun_range_max_age_s)
            km = reading.km if reading is not None else None
            in_range = ring_fire or (km is not None and km < self._gun_range_limit_km())
            rng = (" range=%.2fkm" % km if km is not None else " range=none")
        if centred and in_range and self._gun_held_since is None:
            self._press_tracking_key(FIRE_MACHINE_GUN, "pursuit_gun")
            self._gun_held_since = time.time()
            if self._gun_damage is not None:
                profile = profile_for_jet(self._jet_on_record(), self._jet_profiles) or {}
                self._gun_damage.burst_open(
                    km if self._target_range is not None else None, self._gun_ring_px,
                    arm=self._ring_aim_trial.arm,
                    aim="ring" if ring_px is not None else self._target_lead.source,
                    gun_step_max=profile.get("gun_step_max"))
            if shown_px is not None:
                logger.debug("HOLD[gun]: None -> fire (lead ring showing ring_px=%.0f%s)",
                             shown_px, rng)
            elif ring_px is not None:
                logger.debug("HOLD[gun]: None -> fire (ring on the crosshair ring_px=%.0f%s)",
                             ring_px, rng)
            else:
                logger.debug("HOLD[gun]: None -> fire (target centred err=%+.3f err_y=%+.3f%s)",
                             err, err_y, rng)
        elif not (centred and in_range) and self._gun_held_since is not None:
            self.release_gun_hold(
                why="target lost" if not visible or err is None or err_y is None
                else ("ring off the crosshair ring_px=%.0f" % ring_px if ring_px is not None
                      else "off centre err=%+.3f err_y=%+.3f" % (err, err_y)) if not centred
                else "out of range" + rng)

    def _gun_range_limit_km(self) -> float:
        """The range under which the gun opens: gun_max_range_km, or
        gun_cooldown_max_range_km on a jet whose special-weapon glyph is the gun
        cool-down (ADR 173 D2c, operator 2026-11-15: such a jet can fire sooner,
        before the lead ring shows, and cool the gun with `q`)."""
        limit = self._gun_max_range_km
        try:
            if (self._analyzer is not None
                    and self._analyzer.special_weapon_glyph() == "gun_cooldown"):
                limit = max(limit, self._gun_cooldown_max_range_km)
        except Exception as exc:
            log_suppressed(logger, "gun_range_limit", exc)
        if limit != self._gun_range_limit_logged:
            self._gun_range_limit_logged = limit
            logger.info("Gun range limit: %.1f km%s", limit,
                        " (gun cool-down jet)" if limit > self._gun_max_range_km else "")
        return limit

    def _gun_lead_shadow(self, frame, obs: dict, picture_ts: float) -> None:
        """Design 021 Phase 1 (shadow): look for the lead ring around the tracked
        marker while the target reads under search_max_km, and have the range
        reader's worker read the damage text while a burst is open or settling.
        Logs only; its failure must not cost the steering tick."""
        if self._lead_ring is None:
            return
        try:
            self._gun_ring_px = None
            self._lead_km = None
            if obs.get("visible") and self._gun_cluster is not None:
                reading = self._target_range.latest(self._gun_cluster,
                                                    self._gun_range_max_age_s)
                self._lead_km = reading.km if reading is not None else None
                # Operator, 2026-11-21: "the gun should always fire if ring is on
                # screen even if range is unknown": searched without a reading too.
                if reading is None or reading.km < self._lead_search_max_km:
                    ring = self._lead_ring.observe(
                        frame, (obs["centroid_x"], obs["centroid_y"]),
                        reading.km if reading is not None else None,
                        picture_ts, self._gun_held_since is not None)
                    if ring is not None:
                        self._gun_ring_px = self._lead_ring.cross_px(frame.shape, ring)
                    # Phase 3's measure: how often the ring sits on the crosshair
                    # under 1.2 km, by arm; each picture once.
                    if (reading is not None and reading.km < 1.2
                            and picture_ts != self._ring_tally_ts):
                        self._ring_tally_ts = picture_ts
                        tally = self._ring_on_tally.setdefault(
                            self._ring_aim_trial.arm or "off", [0, 0])
                        tally[0] += 1
                        tally[1] += (self._gun_ring_px is not None
                                     and self._gun_ring_px * 1200.0 / frame.shape[0]
                                     <= self._ring_fire_px)
            if self._gun_damage is not None:
                if self._gun_damage.reading_wanted():
                    self._target_range.submit_damage(frame)
                self._gun_damage.tick()
        except Exception as exc:
            log_suppressed(logger, "gun_lead_shadow", exc)

    def _own_travel_px(self, frame_shape):
        """For TargetProjection: how far the chase's own keys moved the marker
        between two pictures, px on x and y (the hold models' key history, rate
        and lag; zero on an axis without a model)."""
        h, w = frame_shape[:2]

        def travel(t0: float, t1: float) -> "tuple[float, float]":
            out = []
            for axis, half in (("roll", w / 2.0), ("pitch", h / 2.0)):
                model = self._hold_models.get(axis)
                out.append(0.0 if model is None else model.rate_per_s * model.key_time(
                    t0 - model.lag_s, t1 - model.lag_s) * half)
            return out[0], out[1]
        return travel

    def _target_projection_shadow(self, frame, obs: dict, picture_ts: float) -> None:
        """Design 021 Phase 5 (shadow) on this picture, with the range, the ring
        and the chase's own travel (TargetLead.shadow). Its failure must not cost
        the steering tick."""
        if self._target_lead.projection is None:
            return
        try:
            tracked = bool(obs.get("visible")) and self._gun_cluster is not None
            reading = (self._target_range.latest(self._gun_cluster, self._gun_range_max_age_s)
                       if tracked else None)
            self._target_lead.shadow(
                frame.shape[0], obs, picture_ts, tracked,
                reading.km if reading is not None else None,
                self._lead_ring.seen_at(picture_ts) if self._lead_ring is not None else None,
                self._own_travel_px(frame.shape))
        except Exception as exc:
            log_suppressed(logger, "target_projection_shadow", exc)

    def _ring_aim(self, frame, visible, picture_ts: float
                  ) -> "tuple[float, float] | None":
        """Design 021 Phase 3 (D4): in a `ring` round, the steering error of the
        lead ring against the crosshair, in the tracker's half-frame units, while
        a ring of this target was confirmed within ring_memory_s; None otherwise,
        and the chase steers at the marker as before. Sets `_ring_aim_px` while
        the chase aims at the ring, and `_ring_shown_px` while a ring of this
        target is in use in any round, for the fire rule (ADR 182). Its failure
        must not cost the steering tick."""
        self._ring_shown_px = None
        if self._lead_ring is None:
            self._ring_aim_px = None
            return None
        self._ring_pic_ts = picture_ts
        aim = None
        try:
            # Rev 2: only where the game draws the ring. Past it, the shape
            # match can take an objective's dashed circle for one (19:53).
            # Operator, 2026-11-21: and with no range reading (ring_min_dots
            # dots to the marker still say it is this target's ring).
            if (visible and (self._lead_km is None
                             or self._lead_km < self._ring_steer_max_km)):
                frame_shape = frame.shape
                ring = self._lead_ring.aim_ring(picture_ts, self._ring_memory_s,
                                                self._ring_min_dots)
                if (self._lead_ring.seen_at(picture_ts) is not None
                        and self._lead_ring.seen_dots >= self._ring_min_dots):
                    self._ring_seen_ts = picture_ts
                elif ring is not None and self._lead_ring.latest_ts is not None:
                    self._ring_seen_ts = max(self._ring_seen_ts or 0.0,
                                             self._lead_ring.latest_ts)
                if ring is not None:
                    h, w = frame_shape[:2]
                    cx, cy = crosshair(frame_shape, self._lead_ring.crosshair_pct)
                    self._ring_shown_px = math.hypot(ring.x - cx, ring.y - cy) * 1200.0 / h
                    if self._ring_aim_trial.arm == "ring":
                        aim = (max(-1.0, min(1.0, (ring.x - cx) / (w / 2.0))),
                               max(-1.0, min(1.0, (ring.y - cy) / (h / 2.0))))
                        self._ring_aim_px = self._ring_shown_px
        except Exception as exc:
            log_suppressed(logger, "ring_aim", exc)
            aim = None
            self._ring_shown_px = None
        if aim is None:
            self._ring_aim_px = None
        if (aim is not None) != self._ring_aim_was:
            self._ring_aim_was = aim is not None
            logger.debug("GUNAIM: %s", "ring (ring_px=%.0f)" % self._ring_aim_px
                         if aim is not None else "marker")
        return aim

    def _active_weapon_fire(self) -> str:
        """How FIRE_ACTIVE_WEAPON fires the selected weapon (ADR 180 D1/D2): the
        fire mode of its class in `weapon.classes`, from its name on the weapon
        panel. "tap" for a name in no class, without a fresh read, and with the
        rocket rule off: the rule every weapon had before."""
        if self._rocket_lead is None or self._analyzer is None:
            return "tap"
        try:
            weapon = self._analyzer.selected_weapon()
        except Exception as exc:
            log_suppressed(logger, "selected_weapon", exc)
            return "tap"
        return getattr(weapon, "fire", None) or "tap"

    def _weapon_holds_on_lead(self) -> bool:
        """True while the selected weapon is fired by holding `f` on its lead
        diamond (the rocket pod), not by tapping."""
        return self._active_weapon_fire() == "hold_on_lead"

    def _pursuit_aim(self, frame, obs: dict, visible, picture_ts: float
                     ) -> "tuple[tuple[float, float] | None, str | None]":
        """The ACS pursuit's aim sources, highest precedence first (ADR 186). Each
        sees every picture, because each keeps its own two-picture confirmation;
        the first with an aim wins. Returns ((err, err_y), source name) in the
        tracker's half-frame units, or (None, None) for the marker itself.

        - ability: a special ability fired on its lead diamond (the nuke, ADR 186);
        - rocket: the selected weapon's lead diamond (the rocket pod, ADR 180);
        - ring: the gun's lead ring in a `ring` round (Design 021 Phase 3, D4);
        - lead: the projected point in a `lead` round, any weapon (ADR 247).

        A new aimed weapon is one more source here and one fire rule beside
        `_pursuit_gun_tick`."""
        sources = (
            ("ability", lambda: self._ability_aim(frame, picture_ts)),
            ("rocket", lambda: self._rocket_view(frame, obs, picture_ts)),
            ("ring", lambda: self._ring_aim(frame, visible, picture_ts)),
        )
        chosen: "tuple[tuple[float, float] | None, str | None]" = (None, None)
        for name, source in sources:
            aim = source()
            if chosen[0] is None and aim is not None:
                chosen = (aim, name)
        lead = self._target_lead.aim(frame, obs, picture_ts, self._rocket_crosshair_pct,
                                     chosen[0] is not None or self._ring_shown_px is not None)
        return chosen if lead is None else (lead, "lead")

    def _special_ability(self) -> "tuple[dict | None, bool | None]":
        """(the jet's resolved special-weapon profile, the icon's READY) for the
        aimed abilities; (None, None) when either cannot be read."""
        try:
            jet = self.special_weapon_profile()
            glyph = None if jet else self._analyzer.special_weapon_glyph()
            profile = resolve_profile(jet, glyph, self._special_weapon_cfg)
            if not AimedAbility.applies(profile):
                return profile, None
            return profile, self._analyzer.special_weapon_ready()
        except Exception as exc:
            log_suppressed(logger, "special_ability", exc)
            return None, None

    def _ability_aim(self, frame, picture_ts: float) -> "tuple[float, float] | None":
        """ADR 186: with a lead_aligned ability READY, the diamond nearest the
        crosshair is the aim. Sets `_ability_view` for the fire rule. Its failure
        must not cost the steering tick."""
        view = None
        if self._analyzer is not None and self._aimed_ability.enabled:
            try:
                profile, ready = self._special_ability()
                view = self._aimed_ability.view(frame, picture_ts, profile, ready)
            except Exception as exc:
                log_suppressed(logger, "ability_aim", exc)
                view = None
        self._ability_view = view
        if (view is not None) != self._ability_view_was:
            self._ability_view_was = view is not None
            logger.debug("ABILITYAIM: %s", "diamond at (%.0f,%.0f) diamond_px=%.0f score=%.2f" % (
                view.diamond.x, view.diamond.y, view.px, view.diamond.score)
                if view is not None else "none")
        return None if view is None else (view.err, view.err_y)

    def _pursuit_ability_tick(self) -> bool:
        """ADR 186: press `q` once the lead_aligned ability's diamond is within
        `special_weapon.aimed.fire_px` of the crosshair, with the icon READY.
        Returns True when `q` went out."""
        if self._analyzer is None or not self._aimed_ability.enabled:
            return False
        try:
            if self._analyzer.game_state not in (GameState.GAME_BATTLE,
                                                 GameState.GAME_BATTLE_EJECT):
                return False
            profile, ready = self._special_ability()
            if not AimedAbility.applies(profile):
                return False
            view = self._ability_view
            if not self._aimed_ability.press_now(time.time(), ready, view):
                return False
        except Exception as exc:
            log_suppressed(logger, "ability_tick", exc)
            return False
        ability = profile.get("ability") or "special_weapon"
        logger.info("\033[93m✨ Special weapon %s: lead diamond on the crosshair "
                    "(diamond_px=%.0f score=%.2f), icon READY\033[0m",
                    ability, view.px, view.diamond.score)
        self.activate_special_weapon()
        self._ability_presses += 1
        try:
            self._analyzer.note_special_weapon_press()
        except Exception as exc:
            log_suppressed(logger, "note_special_weapon_press", exc)
        if self._round_note is not None:
            try:
                self._round_note("special_weapon_used", time.time())
            except Exception as exc:
                log_suppressed(logger, "round_note", exc)
        return True

    def _rocket_view(self, frame, obs: dict, picture_ts: float
                     ) -> "tuple[float, float] | None":
        """ADR 180: with a weapon selected that is held on its lead (the rocket
        pod) and a target in view, look for the lead diamond near the marker. Sets `_rocket_aim_px` for the fire rule; returns
        the diamond's steering error against the crosshair, in the tracker's
        half-frame units, when `steer` is on, else None. Its failure must not
        cost the steering tick."""
        rl = self._rocket_lead
        if rl is None:
            return None
        aim = px = None
        try:
            if self._weapon_holds_on_lead() and obs.get("visible"):
                d = rl.observe(frame, (obs["centroid_x"], obs["centroid_y"]), picture_ts)
                if d is not None:
                    h, w = frame.shape[:2]
                    cx, cy = crosshair(frame.shape, self._rocket_crosshair_pct)
                    px = math.hypot(d.x - cx, d.y - cy) * 1200.0 / h
                    if self._rocket_steer:
                        aim = (max(-1.0, min(1.0, (d.x - cx) / (w / 2.0))),
                               max(-1.0, min(1.0, (d.y - cy) / (h / 2.0))))
            else:
                rl.reset()
        except Exception as exc:
            log_suppressed(logger, "rocket_view", exc)
            aim = px = None
        self._rocket_aim_px = px
        if (px is not None) != self._rocket_aim_was:
            self._rocket_aim_was = px is not None
            logger.debug("ROCKETAIM: %s", "diamond (diamond_px=%.0f)" % px
                         if px is not None else "none")
        return aim

    def _pursuit_rocket_tick(self, visible: bool) -> bool:
        """ADR 180 (operator, 2026-11-15: "fire rockets by holding down the 'f'
        FIRE_ACTIVE_WEAPON key"): with a hold_on_lead weapon selected, hold
        FIRE_ACTIVE_WEAPON while the lead diamond is within fire_px of the
        crosshair, and let go once it is 1.5 times that far out or lost. Returns
        True while such a weapon is selected; `fire_active_weapon` taps nothing
        then."""
        if not self._weapon_holds_on_lead():
            self.release_rocket_hold(why="the selected weapon is tapped")
            return False
        factor = self._GUN_RELEASE_FACTOR if self._rocket_held_since is not None else 1.0
        px = self._rocket_aim_px
        on = bool(visible) and px is not None and px <= self._rocket_fire_px * factor
        if on and self._rocket_held_since is None:
            self._press_tracking_key(FIRE_ACTIVE_WEAPON, "pursuit_rockets")
            self._rocket_held_since = time.time()
            self._rocket_holds += 1
            logger.debug("HOLD[rockets]: None -> fire (diamond_px=%.0f)", px)
        elif not on and self._rocket_held_since is not None:
            self.release_rocket_hold(
                why="target lost" if not visible else "no diamond" if px is None
                else "diamond off the crosshair diamond_px=%.0f" % px)
        return True

    def release_rocket_hold(self, why: str = "release") -> None:
        """Release FIRE_ACTIVE_WEAPON if the rocket rule is holding it; no-op
        otherwise. Logs the hold's length."""
        if self._rocket_held_since is None:
            return
        held = time.time() - self._rocket_held_since
        self._rocket_held_since = None
        self._rocket_held_s += held
        self._release_tracking_key(FIRE_ACTIVE_WEAPON, "pursuit_rockets")
        logger.debug("HOLD[rockets]: fire -> None after %.1fs (%s)", held, why)

    def release_gun_hold(self, why: str = "release") -> None:
        """Release the machine gun if the pursuit is holding it; no-op
        otherwise. Logs the burst's length."""
        if self._gun_held_since is None:
            return
        held = time.time() - self._gun_held_since
        self._gun_held_since = None
        if self._gun_damage is not None:
            self._gun_damage.burst_close()
        self._gun_fired_s += held
        self._release_tracking_key(FIRE_MACHINE_GUN, "pursuit_gun")
        logger.debug("HOLD[gun]: fire -> None after %.1fs (%s)", held, why)

    def deploy_flares(self, hold_seconds: float = 0.05, block: bool = True, ignore_cancel: bool = False):
        """Deploy flares (short press of the configured flares key)."""
        self._execute_key_press(DEPLOY_FLARES_KEY, hold_seconds=hold_seconds, block=block, action_name='deploy_flares', ignore_cancel=ignore_cancel)

    def activate_auxiliary_feature(self, block: bool = False, ignore_cancel: bool = True):
        """Press AUXILIARY_FEATURE_KEY once (was the wing sweep). What it does depends
        on the jet: on the KF-21 it sends the drone into defense mode (operator,
        2026-11-16). The same 0.1 s tap as activate_special_weapon, and the same
        `ignore_cancel`, because a pursuit runs with the mission cancelled. The
        caller logs the press."""
        self._execute_key_press(AUXILIARY_FEATURE_KEY, hold_seconds=0.1, block=block,
                                action_name='activate_auxiliary_feature',
                                ignore_cancel=ignore_cancel)

    def auxiliary_feature_profile(self) -> "dict | None":
        """The jet on record's `auxiliary_feature` section ({trigger, missiles_at}),
        or None for a jet without one or a round whose jet was not read."""
        profile = profile_for_jet(self._jet_on_record(), self._jet_profiles) or {}
        section = profile.get("auxiliary_feature")
        return dict(section) if section else None

    def flares_wait_for_special_grey(self) -> bool:
        """ADR 198: True when the jet on record drops flares only while its special
        weapon's icon is greyed out (the KF-21); False for any other jet, or a
        round whose jet was not read."""
        profile = profile_for_jet(self._jet_on_record(), self._jet_profiles) or {}
        return bool(profile.get("flares_only_when_special_grey"))

    def press_escape(self, hold_seconds: float = 0.05, block: bool = False):
        """Press Escape once, used by safety-recovery handlers."""
        self._execute_key_press(
            'escape',
            hold_seconds=hold_seconds,
            block=block,
            action_name='escape_recovery',
            ignore_cancel=True,
        )

    def padlock_camera(self, hold_seconds: float = 0.1, block: bool = True, ignore_cancel: bool = False):
        """Toggle padlock camera by pressing the configured padlock camera key.

        ADR 140 D3: PADLOCK_CAMERA is a pure toggle with no on/off argument,
        so every press — this is the one choke point every programmatic
        caller (the auto-cycle loop, ensure_padlock_off's retries,
        padlock_target_switch) presses through — leaves the real in-game
        state unknown until re-confirmed.
        """
        # ADR 144: mission_acs never uses the padlock camera. This is the one
        # place every programmatic press goes through, so it is the backstop;
        # the two callers that act on their own are gated where they start.
        if self.is_padlock_blocked():
            logger.debug("Controller: padlock_camera skipped — mission_acs does not use padlock")
            return
        self._padlock_engaged = None
        self._execute_key_press(PADLOCK_CAMERA, hold_seconds=hold_seconds, block=block,
                                 action_name='padlock_camera', ignore_cancel=ignore_cancel)

    def is_padlock_blocked(self) -> bool:
        """True while mission_acs is the mission in play (ADR 144).

        That mission engages by boresight and does not use the padlock camera,
        so none of the padlock logic runs for it. Every other mission is
        untouched: this is False unless the last-launched mission is acs.
        """
        with self._last_mission_lock:
            return self._last_mission == "acs"

    def _own_altitude_floor_in_play_m(self) -> "float | None":
        """The floor of the mission in play, if it flies its own altitude doctrine.

        ADR 147 (mission_acs): each such
        mission sets ``<name>_mission.alt_floor_m``; every other mission, and a
        mission whose block omits the key, gets None.

        Read by the behavior tree once or twice a tick, so the lock is taken with
        a timeout: no doctrine override for a tick beats a stalled main loop.
        """
        if not self._own_altitude_floors_m:
            return None
        if not self._last_mission_lock.acquire(timeout=1.0):
            logger.warning("Controller: last-mission lock timeout - no mission "
                           "altitude override this tick")
            return None
        try:
            return self._own_altitude_floors_m.get(self._last_mission)
        finally:
            self._last_mission_lock.release()

    def altitude_floor_override_m(self) -> "float | None":
        """The hard altitude floor for the mission in play, or None (ADR 147).

        None means the tree's configured floor stands. Only the scripted
        mission sets one (mission_acs): it levels off at its ``climb_alt_m``,
        below that floor.
        """
        return self._own_altitude_floor_in_play_m()

    def sustain_climb_suppressed(self) -> bool:
        """True when the armed sustain climb must stand aside (ADR 147).

        The sustain band is the adaptive doctrine's climb toward the operating
        altitude; mission_acs is deliberately not
        that doctrine and flies its own level-off, so the band would only undo it.
        """
        return self._own_altitude_floor_in_play_m() is not None

    def padlock_target_switch(self, presses: int = 2, delay_between: float = 0.35) -> None:
        """Press padlock N times to cycle to a new target, then pause the auto-padlock loop briefly.

        Called after every 2 missiles fired to spread shots across enemy jets rather than
        concentrating all missiles on one target.
        """
        def _run():
            for i in range(presses):
                if i > 0:
                    time.sleep(delay_between)
                self.padlock_camera(hold_seconds=0.1, block=True)
            # Give the padlock loop a short rest so it doesn't immediately re-lock the old target
            self._padlock_cooldown_until = max(self._padlock_cooldown_until, time.time() + 2.0)
        threading.Thread(target=_run, daemon=True).start()

    def fire_machine_gun(self, hold_seconds: float = 1.0, block: bool = True):
        """Fire machine gun by holding the configured machine-gun key."""
        self._execute_key_press(FIRE_MACHINE_GUN, hold_seconds=hold_seconds, block=block, action_name='fire_machine_gun')

    def fire_active_weapon(self, hold_seconds: float = 0.1, block: bool = True, ignore_cancel: bool = False):
        """Activate the currently selected weapon (short press).

        ADR 180 D2: every loop that taps `f` at an interval comes through here
        (the pursuit, the heatdive, boresight and search-and-destroy), so this is
        where the tap stops for a weapon whose class is not fired by tapping. The
        rocket pod's `f` is held by `_pursuit_rocket_tick`; a tap would fire it
        blind (38 rockets in 23 s, 2026-11-15 14:08)."""
        fire = self._active_weapon_fire()
        if fire != self._weapon_fire_logged:
            self._weapon_fire_logged = fire
            logger.info("Controller: FIRE_ACTIVE_WEAPON is %s for the selected weapon "
                        "(ADR 180)", "tapped" if fire == "tap" else
                        "held on the lead diamond, not tapped")
        if fire != "tap":
            return
        self._execute_key_press(FIRE_ACTIVE_WEAPON, hold_seconds=hold_seconds, block=block,
                                 action_name='fire_active_weapon', ignore_cancel=ignore_cancel)

    def switch_weapon(self, hold_seconds: float = 0.1, block: bool = True, ignore_cancel: bool = False):
        """Switch to the secondary weapon loadout (short press, ADR 136).

        The secondary loadout is a fixed two heat-seeking missiles; the game
        redraws the same AMMO_MISSILE HUD region for whichever weapon is
        selected, so Analyzer.get_ammo_missiles() reads it for free once
        switched — no separate ammo source exists or is needed.
        """
        self._execute_key_press(SWITCH_WEAPON, hold_seconds=hold_seconds, block=block,
                                 action_name='switch_weapon', ignore_cancel=ignore_cancel)

    def reload_flares(self, block: bool = False, ignore_cancel: bool = False):
        """Press SPECIAL_ABILITY to reload flares. `ignore_cancel`, as deploy_flares
        takes it: in a pursuit the mission is cancelled, and the press was dropped
        ("reload_flares cancelled", 2026-11-02, the J-20 at 1 flare)."""
        logger.info("\033[93m🔥 Reloading flares via SPECIAL_ABILITY key\033[0m")
        self._execute_key_press(SPECIAL_ABILITY, hold_seconds=0.1, block=block,
                                action_name='reload_flares', ignore_cancel=ignore_cancel)

    def activate_special_weapon(self, block: bool = False, ignore_cancel: bool = True):
        """Press SPECIAL_ABILITY once (ADR 145; ADR 173 for every jet).

        The same key and the same 0.1 s tap as reload_flares; what the ability
        does depends on the airframe. The tap length is hard-coded, as it is for
        every other tap wingman makes (fire, padlock, weapon switch): long
        enough for the game to register it. The caller logs the press, with the
        ability and its trigger (ADR 173 D6).

        `ignore_cancel`, as the flares take it: a pursuit runs with the mission
        cancelled, and the J-20's reload press was dropped there on 2026-11-02.
        Goes through _execute_key_press, which suppresses every key except
        flares during manual takeover (SAF-001).
        """
        self._execute_key_press(SPECIAL_ABILITY, hold_seconds=0.1, block=block,
                                action_name='activate_special_weapon',
                                ignore_cancel=ignore_cancel)

    def hold_special_weapon(self, until, max_s: float, label: str = "special_weapon",
                            cap_reason: str = "cap", alongside=None) -> bool:
        """ADR 203: hold SPECIAL_ABILITY until `until()` names a reason to let go or
        `max_s` passes (a timed hold, ADR 207, names it in `cap_reason`). With
        `alongside` (ADR 239) `q` is down only while one of those keys is: the
        Actuator lifts it with the last of them, and the hold ends there.

        Let go too on manual takeover (SAF-001), on leaving battle, on exit, and on
        the flight writers' stop. Returns True when the hold started; False when
        one is already held or the aircraft is not wingman's to fly.

        @relation(SAF-001, scope=function)
        """
        if self._special_hold.is_running():
            return False
        refusal = self._special_hold_refusal()
        if refusal is not None:
            logger.info("Controller: special weapon hold not started — %s", refusal)
            return False

        def _body():
            self._run_special_hold(until, float(max_s), label, cap_reason, alongside)

        return self._special_hold.start(_body, thread_name="SpecialHold")

    def special_hold_active(self) -> bool:
        """True while hold_special_weapon holds `q` (ADR 203)."""
        return self._special_hold.is_running()

    def flight_keys_held(self) -> "tuple[str, ...]":
        """ADR 239: the flight control keys wingman holds down now."""
        return flight_keys_held()

    def _special_hold_refusal(self) -> "str | None":
        if self._manual_takeover_active():
            return "manual takeover"
        if getattr(self._analyzer, "game_state", None) not in (
                GameState.GAME_BATTLE, GameState.GAME_BATTLE_EJECT):
            return "not in battle"
        return None

    def _run_special_hold(self, until, max_s: float, label: str,
                          cap_reason: str = "cap", alongside=None) -> None:
        """Thread body for hold_special_weapon: press, wait for a reason, release."""
        key = SPECIAL_ABILITY
        started = time.time()
        reason = cap_reason
        self._inc_programmatic_key(key)
        try:
            until = _press_special(self, key, label, until, alongside)
            while time.time() - started < max_s:
                try:
                    why = until()
                except Exception as exc:
                    log_suppressed(logger, "special_hold_until", exc)
                    why = None
                if why:
                    reason = why
                    break
                refusal = self._special_hold_refusal()
                if refusal is not None:
                    reason = refusal
                    break
                if self._exit_event is not None and self._exit_event.is_set():
                    reason = "exit"
                    break
                if self._special_hold.stop_event.wait(timeout=0.05):
                    reason = "stopped"
                    break
        except Exception:
            logger.exception("Controller: special weapon hold failed")
        finally:
            release_started = time.time()
            if self._simulate_os_input:
                self._record_action_intent("key_release", key=key, action=label)
            else:
                try:
                    _actuator.release(key, label)
                except Exception:
                    logger.error("Controller: release of %r failed ending the special "
                                 "weapon hold — %s", key, _LATCH_NOTE)
            release_span = time.time() - release_started
            self._arm_release_grace(key, span_s=release_span)
            self._dec_programmatic_key(key)
        logger.info("\033[93m✨ Special weapon released (%s, %.1fs held)\033[0m",
                    reason, time.time() - started)

    def _eject_key(self, press: bool, key: str, note: str = "eject_and_dive") -> None:
        """Press or release a key inside the eject sequence, honoring replay simulation.

        NOSE_DOWN_KEY/NOSE_UP_KEY are also watched by the maneuver-key hotkey
        listener as a manual-takeover signal, and is_injected is unreliable for
        them (see _programmatic_key_counts comment in __init__). Without this,
        a corrective re-press issued past the 2s grace period is indistinguishable
        from the player taking over and self-cancels the eject (observed in
        production logs: every closed-loop correction triggered a spurious
        "manual takeover" ~0.2-0.5s after the re-press). Held-state is tracked
        locally so redundant calls (e.g. the cleanup path releasing a key a
        correction already released) don't double up the per-key counter.
        AFTERBURNER_KEY is not a watched maneuver key, so it bypasses this.

        Release ordering is load-bearing. Measured on this host (3.0 s XTest-held
        key, XRecord listening exactly as _LinuxXTestKeyboard does): the X server
        auto-repeats XTest-injected keys and emits 60 KeyPress events, one every
        ~40 ms, every one with send_event=False -- indistinguishable from human
        input. So the guard must not drop while the key is still physically down.
        Dropping the counter before the release (as this did) left the guard at
        zero for the whole duration of keyboard_module.release(), which opens a
        fresh X Display connection per call (_linux_key_event) -- a multi-ms
        window against a 40 ms repeat period, and the observed cause of three
        spurious "manual takeover" self-cancels in the 2026-07-30 session
        (log 1464/2739/7711, each 2-5 ms after a phase-end release).
        Physical release first, then a short drain before the guard drops, so
        repeats already queued in the XRecord pipeline cannot be misread as the
        player. This covers every release site by construction, including the
        phase-end releases that sit outside _eject_guard_hold().
        """
        # Accounted before the simulate/no-keyboard early returns so the budget
        # behaves identically in replay and unit tests.
        if key == NOSE_DOWN_KEY:
            self._account_nose_hold(press)
        if self._simulate_os_input:
            self._record_action_intent("key_press" if press else "key_release", key=key, action=note)
            return
        if not keyboard_module:
            return
        guarded = key in (NOSE_DOWN_KEY, NOSE_UP_KEY)
        if not guarded:
            try:
                if press:
                    _actuator.press(key, note, focus_gate=False)
                else:
                    _actuator.release(key, note)
            except Exception:
                logger.error("Controller: %s of %r failed during %s%s",
                             "press" if press else "release", key, note,
                             "" if press else f" — {_LATCH_NOTE}")
            return

        if press == (key in self._eject_held_keys):
            return  # already in that state -- avoid double counting
        if press:
            self._eject_held_keys.add(key)
            self._inc_programmatic_key(key)
            try:
                _press_key(key, owner=note)
            except Exception:
                logger.error("Controller: press of %r failed during %s", key, note)
            return

        self._eject_held_keys.discard(key)
        _release_started = time.time()
        try:
            _actuator.release(key, note)
        except Exception:
            logger.error("Controller: release of %r failed during %s — %s",
                         key, note, _LATCH_NOTE)
        finally:
            # Arm the suppression window BEFORE dropping the count so there is no
            # instant where neither guard is active. Scaled by release latency —
            # queued repeats drain for seconds under X load (2026-08-14).
            self._arm_release_grace(key, span_s=time.time() - _release_started)
            self._dec_programmatic_key(key)

    def _account_nose_hold(self, press: bool) -> None:
        """Accumulate real NOSE_DOWN hold time for the current eject sequence.

        Idempotent: repeated presses/releases of an already-held/already-released
        key do not double-count. No-op outside an eject (total is None).

        @relation(SAF-005, scope=function)
        """
        if self._eject_nose_held_total_s is None:
            return
        now = time.time()
        if press:
            if self._eject_nose_down_since is None:
                self._eject_nose_down_since = now
        elif self._eject_nose_down_since is not None:
            self._eject_nose_held_total_s += now - self._eject_nose_down_since
            self._eject_nose_down_since = None

    def _eject_nose_held_s(self) -> float:
        """Cumulative seconds NOSE_DOWN has actually been held this eject.

        Under ADR 069 this no longer gates actuation (the budget is counted in
        pulses); it feeds the over-rotation guard's "held long enough to have
        rotated past vertical" test.
        """
        if self._eject_nose_held_total_s is None:
            return 0.0
        held = self._eject_nose_held_total_s
        if self._eject_nose_down_since is not None:
            held += time.time() - self._eject_nose_down_since
        return held

    def _arm_release_grace(self, key: str, span_s: float = 0.0) -> None:
        """Suppress maneuver-key takeover for this key after our own release.

        The X server stops auto-repeating the moment the release lands, but
        DELIVERY of repeats already queued in the XRecord pipeline scales with
        X-server load, not with our timing. The 2026-08-14 soak session
        is the sizing case: a 0.15 s roll_left hold took 2.7 s to release, and
        its queued 'j' repeats were still being delivered 3.2 s AFTER the
        release — three of them fired manual takeover in a row.

        `span_s` is the measured duration of the physical release call — the
        cheapest live proxy for X-server load. The window is the fixed floor
        (fast healthy releases) or 3x the release latency (loaded server, e.g.
        3 x 2.56 s = 7.7 s covers the observed 3.2 s straggler with margin).
        Per-key cost only: a human takeover still lands via any other maneuver
        key or repeated presses.
        """
        window = max(self._prog_release_grace_s, 3.0 * span_s)
        with self._programmatic_key_lock:
            self._prog_release_grace_until[key] = time.time() + window

    @contextlib.contextmanager
    def _eject_guard_hold(self):
        """Keep the maneuver-key hotkey guard up across a release/re-press dance.

        _eject_key's own bracketing now covers each individual press/release
        (including a post-release drain), but the dance briefly has NO key held
        at all between the release and the re-press. This keeps the guard raised
        across that whole gap, without holding it up for the full multi-
        correction phase (which would also block a genuine manual takeover for
        many seconds). Reserves both NOSE_DOWN_KEY and NOSE_UP_KEY -- the
        straight-reissue and reversal branches touch different keys and either
        can run once inside.
        """
        for key in (NOSE_DOWN_KEY, NOSE_UP_KEY):
            self._inc_programmatic_key(key)
        try:
            yield
        finally:
            for key in (NOSE_DOWN_KEY, NOSE_UP_KEY):
                self._arm_release_grace(key)
                self._dec_programmatic_key(key)

    def _eject_telemetry(self):
        """One atomic telemetry snapshot for eject verification, or None."""
        if self._analyzer is None:
            return None
        get_snapshot = getattr(self._analyzer, "get_telemetry", None)
        if get_snapshot is None:
            return None
        try:
            return get_snapshot()
        except Exception:
            logger.exception("Controller: eject telemetry snapshot failed")
            return None

    def _eject_descent_control(self) -> bool:
        """Impulse rotation and ballistic descent (ADR 069).

        Returns True when cancelled (respawn or ADR 088 d1 rearm). The outcome is left in
        self._eject_phase_exit_reason.

        Two alternating regimes, one criterion:

        - **Rotate** — command a bounded NOSE_DOWN pulse, release it, then wait
          a full observation gap before judging. The controller never holds the
          key while waiting to see what the last input did. Continuous holding
          rotates the airframe past its velocity vector into a high-drag mush:
          measured 2026-08-10, held descents averaged -59 m/s against -130 m/s
          hands-off over the same eject (ADR 069 Fault B).
        - **Ballistic** — once the descent RATE holds at target across distinct
          samples, nose-down stays released and the aircraft is left to convert
          altitude into speed. This is the phase that actually descends.

        The criterion is the raw altitude rate, never the flight-path angle:
        the angle ratio saturates at 90 degrees exactly when the aircraft is
        accelerating hardest, which is precisely during a good dive (Fault A).

        @relation(SAF-012, scope=function)
        """
        start = time.time()
        pulses = 0
        established = False
        last_sample_ts: "float | None" = None
        last_fresh_wall = time.time()
        at_target_streak = 0
        below_floor_streak = 0
        climb_streak = 0
        self._eject_descended_since_press = False

        while True:
            if self._eject_stop.wait(timeout=self._eject_cl_check_interval_s):
                self._eject_phase_exit_reason = "cancelled"
                return True

            if time.time() - start >= self._eject_cl_max_s:
                logger.warning(
                    "Controller: eject_and_dive — descent control timeout (%.0fs) "
                    "— releasing", self._eject_cl_max_s)
                self._eject_phase_exit_reason = "timeout"
                return False

            # ADR 088: the eject fires on an EMPTY rack, but the game rearms on
            # a timer and the dive outlives that timer. Observed 2026-08-22
            # — missiles went 0 -> 1 thirteen seconds into a dive
            # started because the count was 0, and the aircraft flew a usable
            # missile into the ground. Re-check the premise while acting on it.
            # ADR 136: once heatdive has switched weapons, AMMO_MISSILE reads
            # the secondary loadout, not the rack this check was written for —
            # skip it rather than false-abort on the heat-seeker count.
            # Also skipped while a weapon switch is deliberately deferred
            # (eject_and_dive's defer_switch_until_empty): the rack is loaded
            # by design there, not rearmed.
            if (self._eject_abort_on_rearm and not self._eject_weapon_switched
                    and not self._eject_defer_switch
                    and self._analyzer is not None):
                try:
                    _mis = self._analyzer.get_ammo_missiles()
                except Exception:
                    _mis = None
                if isinstance(_mis, int) and _mis > 0:
                    logger.warning(
                        "Controller: eject_and_dive — ABORT, %d missile(s) "
                        "rearmed mid-descent (ADR 088)", _mis)
                    self._eject_phase_exit_reason = "rearmed"
                    self._eject_stop_reason = "rearmed"
                    return True

            snap = self._eject_telemetry()
            rate = None
            sample_ts = None
            angle = None
            if snap is not None:
                angle = snap.pitch_angle_deg()
                if snap.altitude_fresh():
                    rate = snap.altitude.rate
                    sample_ts = snap.altitude.ts

            # No NEW evidence: tolerate a gap, never act on missing data
            # (ADR 038). Past the telemetry staleness horizon, stop flying
            # blind — release and let the sequence proceed on its own.
            if rate is None or sample_ts is None or sample_ts == last_sample_ts:
                if time.time() - last_fresh_wall >= self._eject_tel_stale_after_s:
                    logger.info(
                        "Controller: eject_and_dive — telemetry lost during descent "
                        "— releasing nose-down")
                    self._eject_phase_exit_reason = (
                        "established" if established else "no_telemetry")
                    return False
                continue
            last_sample_ts = sample_ts
            last_fresh_wall = time.time()
            if rate < 0:
                # Evidence the flight path actually rotated downward this
                # attempt — the precondition for reading a later climb as
                # over-rotation (ADR 068 d1, carried forward).
                self._eject_descended_since_press = True

            # ADR 069 d8: burner is gated on STEEP descending flight. Engaged
            # while shallow it accelerates the aircraft ACROSS the map, which
            # is the arena-exit failure (Roadmap 001 M1).
            self._eject_manage_afterburner(rate, angle)

            # ADR 069 d1 (revised): the criterion is the ANGLE, with the rate
            # as a fallback only when the angle is unavailable.
            #
            # Rate alone is satisfied by SPEED, not by attitude: measured
            # 2026-08-10, a -47 degree dive accelerating to 1576 KPH held
            # -187 to -309 m/s — three times the 100 m/s target — while the
            # flight path stayed shallow. That descends fast and flies 7 km
            # ACROSS the arena doing it; the same altitude at -75 degrees costs
            # 2 km. The original decision made rate the criterion to escape the
            # saturated angle, but d6 in this same ADR fixed the angle, so d1
            # was compensating for a defect that no longer exists.
            if angle is not None:
                at_target = angle <= -self._eject_cl_target_dive_angle_deg
                shallow = angle > -self._eject_cl_dive_angle_floor_deg
            else:
                at_target = rate <= -self._eject_cl_descent_target_mps
                shallow = rate > -self._eject_cl_descent_floor_mps

            if at_target:
                below_floor_streak = 0
                climb_streak = 0
                at_target_streak += 1
                if not established and at_target_streak >= self._eject_cl_confirm_consecutive:
                    established = True
                    self._eject_phase_exit_reason = "established"
                    self._eject_key(False, NOSE_DOWN_KEY)
                    logger.info(
                        "Controller: eject_and_dive — dive established "
                        "(nose %s, %.0f m/s, %d pulse(s), %.1fs) — ballistic, "
                        "nose-down released",
                        f"{angle:+.0f}deg" if angle is not None else "?",
                        rate, pulses, time.time() - start)
                continue

            at_target_streak = 0

            if established:
                # Between the target and the floor is a deliberate deadband:
                # the aircraft is steep enough to be left alone, and pulsing at
                # every degree of sag is what produced the ADR 068 limit cycle.
                # Only a SUSTAINED shallow reading resumes rotation.
                if shallow:
                    below_floor_streak += 1
                    if below_floor_streak < self._eject_cl_confirm_consecutive:
                        continue
                    logger.info(
                        "Controller: eject_and_dive — dive shallow (nose %s, "
                        "%.0f m/s, %d consecutive) — resuming rotation",
                        f"{angle:+.0f}deg" if angle is not None else "?",
                        rate, below_floor_streak)
                    established = False
                    below_floor_streak = 0
                else:
                    below_floor_streak = 0
                    continue

            # --- rotation needed ------------------------------------------
            # Over-rotation guard (ADR 068 d1/d5, carried forward): a climb
            # AFTER an observed descent, with the key held long enough to have
            # rotated past vertical, means further nose-down deepens the error.
            if (rate > 0
                    and self._eject_descended_since_press
                    and self._eject_cl_over_rotation_after_s > 0
                    and self._eject_nose_held_s() >= self._eject_cl_over_rotation_after_s):
                climb_streak += 1
                if climb_streak >= self._eject_cl_confirm_consecutive:
                    logger.warning(
                        "Controller: eject_and_dive — climbing (%.0f m/s, %d consecutive) "
                        "after a prior descent — over-rotated, releasing", rate, climb_streak)
                    self._eject_phase_exit_reason = "over_rotation"
                    return False
                continue
            climb_streak = 0

            if pulses >= self._eject_cl_max_rotation_pulses:
                logger.warning(
                    "Controller: eject_and_dive — rotation pulses exhausted (%d) "
                    "at %.0f m/s — proceeding ballistic", pulses, rate)
                self._eject_phase_exit_reason = "pulses_exhausted"
                return False

            pulses += 1
            logger.info(
                "Controller: eject_and_dive — rotation pulse %d/%d "
                "(rate %.0f m/s, nose %s)",
                pulses, self._eject_cl_max_rotation_pulses, rate,
                f"{angle:+.0f}deg" if angle is not None else "?")
            if self._eject_pulse_nose_down():
                self._eject_phase_exit_reason = "cancelled"
                return True
            # The pulse consumed real time; the next sample must be a fresh one.
            last_fresh_wall = time.time()

    def _eject_pulse_nose_down(self) -> bool:
        """One bounded NOSE_DOWN impulse plus its observation gap (ADR 069 d2).

        Returns True if the eject was cancelled during the pulse. The gap is
        mandatory: acting again before the aircraft has had a full telemetry
        refresh to respond is what produced the 18 s limit cycle.
        """
        with self._eject_guard_hold():
            self._eject_key(True, NOSE_DOWN_KEY)
            cancelled = self._eject_stop.wait(timeout=self._eject_cl_rotation_pulse_s)
            self._eject_key(False, NOSE_DOWN_KEY)
        if cancelled:
            return True
        return self._eject_stop.wait(timeout=self._eject_cl_observe_after_pulse_s)

    def _eject_manage_afterburner(self, rate: "float | None",
                                  angle: "float | None" = None) -> None:
        """Engage AFTERBURNER only while STEEPLY descending (ADR 069 d8).

        Burner during shallow or climbing flight is what carries the aircraft
        out of the arena; during a steep dive it accelerates the descent
        (speed climbed 481 to 1286 KPH across the 2026-08-10 ballistic phase).
        Gated on the angle when available for the same reason the dive
        criterion is: a shallow dive at 1500 KPH satisfies any rate test while
        crossing the map. Missing telemetry changes nothing — never act on
        absent data.
        """
        if rate is None:
            return
        if angle is not None:
            descending = angle <= -self._eject_cl_dive_angle_floor_deg
        else:
            descending = rate <= -self._eject_cl_descent_floor_mps
        # ADR 139 D4: explicit consolidation-point call — always True today
        # (eject's afterburner press is unconditional; see `_may_hold_key`),
        # kept visible for the same reason as the other call sites.
        if (descending and not self._eject_ab_engaged
                and self._may_hold_key(AFTERBURNER_KEY, requester="eject")):
            self._eject_key(True, AFTERBURNER_KEY)
            self._eject_ab_engaged = True
            logger.info("Controller: eject_and_dive — descending (%.0f m/s) — "
                        "afterburner engaged", rate)
        elif not descending and self._eject_ab_engaged:
            self._eject_key(False, AFTERBURNER_KEY)
            self._eject_ab_engaged = False
            logger.info("Controller: eject_and_dive — descent shallow (%.0f m/s) — "
                        "afterburner released to avoid crossing the arena", rate)

    def ensure_padlock_off(self, max_attempts: int = 3) -> bool:
        """ADR 136: verify, don't assume, that padlock is off before the
        tracking-guided roll starts.

        With padlock engaged the camera follows the locked target rather
        than the aircraft's own nose, so error_norm from TargetTracker no
        longer reflects where the nose is actually pointed and
        orient_nose_to_target's roll correction would be steering blind.
        PADLOCK_CAMERA is a pure toggle (no on/off argument, ADR 136
        research 2026-09-09) — the only reliable way to know which state a
        press leaves it in is to look at the screen, not to count presses.

        Returns True once TargetTracker.detect_padlock_off confirms off,
        False if it can't be confirmed within max_attempts (fails open —
        does not block the dive, the operator's padlock report was about a
        correctness gap, not a hard safety one).
        """
        if self._target_tracker is None or self._capture is None:
            return False
        for _attempt in range(max_attempts):
            try:
                frame = self._capture.grab_from_thread()
                off = self._target_tracker.detect_padlock_off(frame)
            except Exception:
                logger.exception("Controller: padlock-off check failed")
                off = False
            if off:
                self._padlock_engaged = False
                logger.info(
                    "Controller: padlock-off confirmed (attempt %d/%d, ADR 136)",
                    _attempt + 1, max_attempts)
                return True
            self.padlock_camera(hold_seconds=0.1, block=True, ignore_cancel=True)
            time.sleep(0.2)  # let the HUD settle before the next screen check
        logger.warning(
            "Controller: could not confirm padlock off after %d attempts (ADR 136)",
            max_attempts)
        return False

    def resupply_run_active(self) -> bool:
        """A resupply run is under way: the pursuit is seeking a marker or the missiles are spent
        (Design 017 phase 5b). Read from the main loop; set by the pursuit loop each cycle."""
        return self._resupply_run_active

    # -- ADR 205: the golden-path follower ------------------------------------------

    def set_start_climb_share(self, share: float) -> None:
        """ADR 211: this session's learned start-climb share; main sets it live only."""
        self._start_climb_trial = StartClimbTrial(share)

    def set_turn_brake_share(self, share: float) -> None:
        """ADR 236: this session's learned turn-brake share, live only; an off trial stays off."""
        self._turn_brake.share = share if self._turn_brake.enabled else 0.0

    def configure_golden_follow(self, cfg: "dict | None") -> None:
        """ADR 205: the follower's trial and roll tap; main calls it live only, else it is off."""
        cfg = cfg or {}

        def num(key):
            return float(cfg.get(key, schema_default("terrain_service.golden_paths.follow." + key)))
        self._golden_follow_trial = GoldenFollowTrial(num("share"))
        self._golden_follow_max_age_s = num("max_fix_age_s")
        self._golden_follow_tap = {"kp": num("kp"), "min_hold_sec": num("min_hold_s"),
                                   "max_hold_sec": num("max_hold_s")}
        self._golden_alt = PathAltitude(
            tolerance_deg=num("alt_tolerance_deg"), max_up_deg=num("alt_max_up_deg"),
            max_down_deg=num("alt_max_down_deg"), min_gap_s=num("alt_min_gap_s"),
            floor_m=num("alt_floor_m"))
        self._golden_alt_pulse_s = num("alt_pulse_s")
        self._golden_follow_unseen = bool(cfg.get(
            "roll_without_marker",
            schema_default("terrain_service.golden_paths.follow.roll_without_marker")))
        self._ring_descent = None
        self._ring_descent_reach_m = num("ring_descent_max_ring_m")
        if bool(cfg.get("ring_descent",
                        schema_default("terrain_service.golden_paths.follow.ring_descent"))):
            self._ring_descent = RingDescent(
                margin_m=num("ring_descent_margin_m"),
                start_above_m=num("ring_descent_start_above_m"),
                ttg_s=num("ring_descent_ttg_s"), max_down_deg=num("ring_descent_max_down_deg"),
                min_gap_s=num("ring_descent_min_gap_s"),
                min_pull_kph=num("ring_descent_min_pull_kph"),
                max_s=num("ring_descent_max_s"), max_ring_m=num("ring_descent_max_ring_m"))
            self._ring_descent_pulse_s = num("ring_descent_pulse_s")

    def golden_follow_new_round(self) -> None:
        """A round has started: draw its arm, log it, and tag the round."""
        self._golden_follow_cmd = None
        trial = self._golden_follow_trial
        arm = trial.new_round() if trial is not None else None
        if arm is None:
            return
        logger.info("GOLDEN FOLLOW TRIAL: round %d — %s arm (ADR 206%s, share %.2f)",
                    trial.rounds, arm,
                    ", ring descent ADR 210" if self._ring_descent is not None else "",
                    trial.share)
        if self._round_note is not None:
            try:
                self._round_note("follow_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "golden_follow_note", exc)

    def golden_follow_arm(self) -> "str | None":
        """This round's arm, or None while the trial is off."""
        trial = self._golden_follow_trial
        return None if trial is None else trial.arm

    def set_golden_follow(self, error_norm: "float | None", target_alt: "float | None" = None,
                          aim_m: "float | None" = None, down_ok: bool = False,
                          blind_only: bool = False) -> None:
        """The follower's roll error from the newest fix (None: on course, no tap). The pursuit
        loop applies each one once, in place of the resupply run's own roll. ADR 206: the
        path's altitude at the aim point, how far the aim is, and whether the altitude may be
        followed down (the path leg). D8: `blind_only` marks the ring return, applied only while
        no marker is on screen. Main loop."""
        self._golden_follow_seq += 1
        self._golden_follow_cmd = (self._golden_follow_seq, time.monotonic(), error_norm,
                                   target_alt, aim_m, bool(down_ok), bool(blind_only))

    def clear_golden_follow(self) -> None:
        """The follower let go: the run's own steering has the roll and the pitch again."""
        self._golden_follow_cmd = None
        if self._golden_alt is not None:
            self._golden_alt.reset()

    def _golden_follow_pitch(self, cmd, guard: bool) -> "str | None":
        """ADR 206 D3: "up", "down" or "hold" while the path's altitude has the pitch, None while
        the run's own pitch flies (the entry leg above the path). The dive guard turns a
        "down" into "hold"."""
        law = self._golden_alt
        if law is None or cmd is None or len(cmd) < 6 or cmd[3] is None:
            return None
        snap = self._telemetry_snapshot()
        alt = snap.altitude.stable_value if snap is not None else None
        angle = snap.pitch_angle_deg() if snap is not None else None
        sample_ts = snap.altitude.ts if snap is not None else None
        action, want = law.update(time.time(), alt, angle, sample_ts, cmd[3], cmd[4], cmd[5])
        if action == "down" and guard:
            action = "hold"
            logger.info("GOLDENFOLLOW: altitude down pulse withheld by the dive guard (ADR 206)")
        elif action in ("up", "down"):
            logger.info("GOLDENFOLLOW: altitude %s pulse: %.0f m, the path %.0f m at %.0f m, "
                        "flight path %+.0f deg, wanted %+.0f (ADR 206)", action, alt, cmd[3],
                        cmd[4] or 0.0, angle, want)
        return action

    def ring_descent_reach_m(self) -> float:
        """ADR 210: how far off a ring may be for the descent to aim for it."""
        return self._ring_descent_reach_m

    def set_ring_height(self, ring, ring_alt: "float | None", ring_m: float,
                        closing: bool = False, ground: "float | None" = None) -> None:
        """ADR 210: the ring the descent aims for (the lowest within reach, revised 2026-12-07),
        its height (None when no ring qualifies), how far it is, whether the map says the path
        ahead meets the ground, and (CR-020-05) the highest ground under the aircraft and along
        its track, None when the map cannot say. Main loop, each fix of a resupply run; the
        pursuit loop reads it. One tuple, so the pursuit loop never pairs a ring with another
        fix's ground."""
        self._ring_height = (ring, ring_alt, float(ring_m), bool(closing), time.monotonic(),
                             None if ground is None else float(ground))

    def _ring_descent_step(self, blind: bool) -> "str | None":
        """ADR 210: the ring descent's action this tick, "down", "up" or "hold", or None while no
        descent flies. `blind`: the run seeks with every rack empty and nothing on screen to steer
        at. The control arm runs the same law and logs it, and presses nothing."""
        law = self._ring_descent
        arm = self.golden_follow_arm()
        if law is None or arm is None:
            return None
        h = self._ring_height
        fresh = (h is not None and time.monotonic() - h[4] <= self._golden_follow_max_age_s
                 and h[2] <= law.max_ring_m)
        was = law.active
        alt = rate = angle = None
        if not blind or not fresh:
            law.stop("a marker or a target in view, or the racks re-armed" if fresh
                     else "no ring height")
            action = None
        else:
            snap = self._telemetry_snapshot()
            sample_ts = speed = None
            if snap is not None:
                alt, rate = snap.altitude.stable_value, snap.altitude.rate
                angle, sample_ts = snap.pitch_angle_deg(), snap.altitude.ts
                speed = snap.speed.value if snap.speed_fresh() else None
            action = law.update(time.time(), alt, rate, angle, sample_ts, speed, h[1],
                                closing=h[3], ground=h[5])
        if law.active and not was:
            logger.info("RINGDESCENT[%s]: start ring=%s at %s (ADR 210)", arm, h[0], law.started)
        elif was and not law.active:
            logger.info("RINGDESCENT[%s]: over (%s)", arm, law.ended)
        if action in ("down", "up"):
            logger.info("RINGDESCENT[%s]: %s pulse at %s m, %s m/s, path %s deg, "
                        "fastest %.0f m/s (ADR 210)", arm, action,
                        "n/a" if alt is None else "%.0f" % alt,
                        "n/a" if rate is None else "%+.0f" % rate,
                        "n/a" if angle is None else "%+.0f" % angle,
                        law.fastest_mps(alt or 0.0))
        return action if arm == FOLLOW else None

    def _golden_follow_fresh(self):
        """The newest command if it is no older than max_fix_age_s, else None."""
        cmd = self._golden_follow_cmd
        if cmd is None or time.monotonic() - cmd[1] > self._golden_follow_max_age_s:
            return None
        return cmd

    def padlock_state(self) -> "bool | None":
        """ADR 140: last-known padlock-engaged state.

        `False` means confirmed off (respawn, or the fused center-dot
        signal below). `None` means Unknown — never confirmed, or
        confidence lost since the last PADLOCK_CAMERA press. Never `True`
        today: no positive "padlock is on" detector exists yet (ADR 140
        Non-Goal 1). Callers that need "definitely safe to trust the
        forward view" must check `padlock_state() is False` explicitly,
        not `!= True` — Unknown is untrusted.
        """
        return self._padlock_engaged

    def note_padlock_center_dot(self, frame, is_respawning: bool = False,
                                now: "float | None" = None) -> None:
        """ADR 140 D4: fused, corroborated padlock-off confirmation.

        Called once per tick (tick_handlers.py, battle-state-gated to
        BATTLE_STATES — GAME_BATTLE/GAME_BATTLE_MANUAL/GAME_BATTLE_EJECT —
        mirroring the HLDD 001 terrain-ahead call site). Advances a
        continuous both-true streak — not respawning, and
        TargetTracker.detect_padlock_center_dot reading positive — and
        only sets state False once that streak has held for
        padlock_center_indicator.confirm_seconds (default 2.0) of wall
        clock, reset by any single tick where either leg is false. Never
        sets True (see Non-Goals) and never raises — a detector failure
        here must not affect flight.

        ADR 140 D4 originally (2026-09-17) gated on is_mission_running()
        AND is_secondary_weapon_active(). The third live trial (2026-09-18)
        found is_secondary_weapon_active() false through nearly all of
        ordinary combat, and is_mission_running() separately false for the
        ENTIRE duration of any eject dive — not just the aborted case: the
        mission lock releases the instant eject_and_dive calls
        cancel_mission(), so a normal, uninterrupted eject leaves
        is_mission_running() false from start to respawn. The raw detector
        read correctly (confirmed against real operator screenshots) in
        every blocked context checked, so the corroborating legs were
        suppressing a working signal, not protecting against a broken one.
        is_secondary_weapon_active() dropped first (Open Question 5 option
        a); is_mission_running() then replaced with the caller-supplied
        is_respawning (Open Question 5 option b, chosen after option a's
        own live validation still showed eject dives — a large share of
        real playtime — going unconfirmed) — "not GAME_LOBBY" is already
        the call site's own BATTLE_STATES gate, so only "not respawning"
        needed adding explicitly. GAME_BATTLE_EJECT now correctly stays
        eligible to confirm, matching the operator's own two live examples
        (`screenshot_20260918_072721.png` through `_072849.png`,
        `screenshot_20260918_080219.png` through `_080530.png`) of eject
        dives the previous gate excluded despite a correctly-reading dot.
        """
        now = time.time() if now is None else now
        if self._target_tracker is None:
            self._padlock_dot_streak_since = None
            return
        try:
            detected = bool(self._target_tracker.detect_padlock_center_dot(frame))
        except Exception:
            logger.debug("Controller: detect_padlock_center_dot failed", exc_info=True)
            detected = False
        # ADR 140 Open Question 1: the first live trial could only infer the
        # raw per-tick reading indirectly from the fused end state — this
        # logs it directly, every tick, so a future session can correlate it
        # against real padlock_camera() presses without that inference step.
        # mission/secondary_weapon are logged for diagnostic continuity even
        # though D4 no longer gates on either (see docstring).
        logger.debug(
            "Controller: padlock center-dot raw=%s mission=%s secondary_weapon=%s "
            "respawning=%s",
            detected, self.is_mission_running(), self.is_secondary_weapon_active(),
            is_respawning)
        all_true = detected and not is_respawning
        if not all_true:
            self._padlock_dot_streak_since = None
        elif self._padlock_dot_streak_since is None:
            self._padlock_dot_streak_since = now
        else:
            streak_s = now - self._padlock_dot_streak_since
            if streak_s >= self._padlock_dot_confirm_s and self._padlock_engaged is not False:
                logger.info(
                    "Controller: padlock-off confirmed via center-dot fusion "
                    "(ADR 140, %.1fs streak)", streak_s)
            if streak_s >= self._padlock_dot_confirm_s:
                self._padlock_engaged = False
        self._maybe_correct_padlock_unknown()

    def _maybe_correct_padlock_unknown(self) -> None:
        """ADR 140 D6: actively correct an Unknown reading for as long as
        secondary weapons stay switched in, not just once at dive start.

        orient_nose_to_target's roll correction (the whole reason ADR 136
        D4 wanted padlock verified off in the first place) needs the
        camera following the aircraft's own nose, not a locked target —
        useless if padlock is actually on and this design has no way to
        know that from Unknown alone. Pressing corrects the *ambiguous*
        case; it is never used to try to turn padlock ON (no signal in
        this design ever asserts that — Non-Goal 1) and never presses
        while state is already confirmed `False`, only while it is
        genuinely Unknown. `ignore_cancel=True` matches ADR 136 D1's own
        precedent for actions that must work during a dive:
        `eject_and_dive` calls `cancel_mission()` immediately, and without
        it a press here would be cut to a near-zero-duration tap by the
        same cancel check, unreliable to register in-game.

        Fixed 2026-09-18 (operator-caught live): a real timing bug —
        gating solely on a `now + confirm_seconds` timer let this press
        again mid-streak, while `_padlock_dot_streak_since` was already
        accumulating toward its own confirmation. That press flips the
        real in-game toggle, destroying a streak that was on track to
        succeed on its own, for no reason (state hadn't confirmed yet, so
        the old check saw "still Unknown, cooldown elapsed" and pressed
        anyway). The correct gate is not time since the last press, it is
        whether the state has genuinely been *re-checked* since — a
        streak actively building (`_padlock_dot_streak_since is not
        None`) means this tick's check already saw something promising,
        and must be left alone to keep accumulating or to fail on its
        own; only a check that found *nothing* building (no streak in
        progress) means another press is warranted. Each call to this
        method already corresponds to exactly one fresh check (it only
        ever runs once per tick, after that tick's own detection), so no
        separate cooldown timer is needed on top of the streak gate.
        """
        # ADR 144: mission_acs keeps the secondary weapon selected for its
        # whole life, which would make this press to "correct" the padlock on
        # every life. It does not use the padlock camera at all.
        if self.is_padlock_blocked():
            return
        if not self.is_secondary_weapon_active():
            return
        if self._padlock_engaged is not None:
            return
        if self._padlock_dot_streak_since is not None:
            return   # a streak is actively building — let it be checked, not interrupted
        if self._padlock_unknown_correction_attempts >= self._padlock_unknown_correction_max:
            if self._padlock_unknown_correction_attempts == self._padlock_unknown_correction_max:
                # Logged exactly once per dive (bumped past max right below,
                # so this branch cannot fire again until the next reset) —
                # operator directive 2026-09-20: a press that never confirms
                # after this many tries is not going to on the next one
                # either, and silently going quiet must not read as "it
                # worked," the same reasoning ADR 137 D5 already gave for
                # crash_with_missiles' own capture cap.
                logger.warning(
                    "Controller: padlock still unknown after %d correction "
                    "attempt(s) — giving up for this dive (ADR 140 D6)",
                    self._padlock_unknown_correction_max)
                self._padlock_unknown_correction_attempts += 1
            return
        self._padlock_unknown_correction_attempts += 1
        logger.info(
            "Controller: padlock unknown during secondary-weapon use — "
            "pressing to correct (%d/%d, ADR 140 D6)",
            self._padlock_unknown_correction_attempts, self._padlock_unknown_correction_max)
        self.padlock_camera(hold_seconds=0.1, block=True, ignore_cancel=True)

    def _eject_heatdive_loop(self, stop_event: threading.Event,
                             defer_switch_until_empty: bool = False) -> None:
        """ADR 136: roll toward the tracked target and fire heat-seekers.

        Runs on its own thread alongside eject_and_dive's existing,
        unmodified NOSE_DOWN descent control — this method never touches
        pitch. Stops on either `stop_event` (set by eject_and_dive itself,
        right after the dive ends for any reason) or `self._eject_stop`
        (set by external cancellation — manual takeover, survival hold,
        shutdown), whichever comes first, so it never outlives the dive it
        belongs to.

        defer_switch_until_empty: eject_and_dive did not press SWITCH_WEAPON
        (mission_acs's pursuit cap, ADR 144 D4). The dive fires whatever is
        selected and this loop presses the key once, when that weapon's ammo has
        read 0 for `pursuit_mode.empty_confirm_reads` consecutive cycles — the
        same rule pursue_and_engage applies, for the same reason (the key is a
        toggle, so one misread 0 must not swap away a loaded rack). Until the
        HUD count catches up with that switch it still shows the old rack's 0,
        so for `ammo_zero_grace_s` after it the loop fires regardless.
        """
        logger.info("Controller: eject heatdive loop started")
        # Convergence telemetry (2026-09-21): the ambient path already logs
        # "Tracker: roll_%s err=..." whenever it actually issues a command,
        # but this loop — the one axis actually live today — logged nothing
        # about its own outcome at all, which is exactly the data tuning
        # kp/deadband/hold needs. `last_err`/`last_cmd` carry the previous
        # cycle's reading and the command it produced forward one iteration,
        # so this cycle's fresh reading can be reported against it: did that
        # roll pulse actually shrink |error|, or not. Reset per dive — no
        # carry-over from a previous encounter.
        last_err: "float | None" = None
        last_cmd: "str | None" = None
        last_seen_ts: "float | None" = None
        last_visible_err: "float | None" = None
        zero_reads = 0
        switched_at: "float | None" = None
        tally = _EngagementTally()
        picture_clock = PictureClock()
        try:
            while not stop_event.is_set() and not self._eject_stop.is_set():
                try:
                    frame = self._capture.grab_from_thread()
                    picture_ts = picture_clock.seen(frame, time.monotonic())
                    obs = self._target_tracker.update(frame)
                    # ADR 180: the lead diamond of a weapon that is held on it,
                    # for the fire rule below. The dive steers on its own error.
                    self._rocket_view(frame, obs, picture_ts)
                    err = obs.get("error_norm")
                    cmd = None
                    if obs.get("visible") and err is not None:
                        last_seen_ts = time.time()
                        last_visible_err = err
                        # ignore_cancel: eject_and_dive already called
                        # cancel_mission() before this loop ever started, so
                        # self._mission_cancel stays set for the whole dive —
                        # without this every hold is cut to near-zero on the
                        # first _mission_cancel.wait() poll (measured live,
                        # 2026-09-09: 0-11ms instead of the requested hold).
                        cmd = self.orient_nose_to_target(
                            err, ignore_cancel=True, sustained_hold=self._sustained_hold_enabled,
                            seen_at=picture_ts)
                    elif self._sustained_hold_enabled:
                        # HLDD 005 Sustained-Hold Actuation (2026-09-23): a
                        # miss tick under the old tap model needed no action —
                        # the previous tap had already self-released. Under a
                        # held key, a miss must be handled explicitly or the
                        # last-commanded key stays down.
                        #
                        # 2026-09-24, operator: "it had more than enough time
                        # locked onto target but kept forcing left turn, it
                        # should have stopped left turn and focused on target".
                        # Measured (wingman.log over 15 min, this loop): all 13
                        # target holds ended with `-> left/search` the instant
                        # the lock dropped — even with the target last seen on
                        # the RIGHT (err +0.2 to +0.5), i.e. turning away from
                        # it. roll_on_miss holds neutral for the resume delay
                        # after a lock and only then falls back to the ROLL_LEFT
                        # search default (still immediate if nothing was ever
                        # seen this dive).
                        self.roll_on_miss(
                            last_seen_ts, self._pursuit_search_resume_delay_s,
                            last_visible_err, self._pursuit_search_resume_centre_err,
                            self._pursuit_search_resume_centre_delay_s,
                            side=_side_of(last_visible_err))
                    if err is not None:
                        if last_err is not None:
                            converging = abs(err) < abs(last_err)
                            logger.debug(
                                "HEATDIVE[roll]: err=%+.3f (was %+.3f after roll_%s, %s) mode=%s",
                                err, last_err, last_cmd or "none",
                                "converging" if converging else "diverging",
                                obs.get("mode"),
                            )
                        last_err = err
                        last_cmd = cmd
                    ammo = None
                    flares = None
                    health = None
                    if self._analyzer is not None:
                        try:
                            ammo = self._analyzer.get_ammo_missiles()
                        except Exception:
                            ammo = None
                        try:
                            flares = self._analyzer.get_ammo_flares()
                        except Exception:
                            flares = None
                        try:
                            health = self._analyzer.get_health()
                        except Exception:
                            health = None
                    tally.scan(obs.get("visible"), ammo)
                    # Deferred weapon switch (ADR 144 D4, 2026-09-24): see this
                    # method's docstring and pursue_and_engage's identical rule.
                    if defer_switch_until_empty and not self._eject_weapon_switched:
                        if ammo == 0:
                            zero_reads += 1
                        elif ammo is not None:
                            zero_reads = 0
                        if zero_reads >= self._pursuit_empty_confirm_reads:
                            logger.info(
                                "Controller: eject heatdive — selected weapon empty "
                                "(%d consecutive zero reads), switching to the "
                                "secondary", zero_reads)
                            self.switch_weapon(hold_seconds=0.1, block=True, ignore_cancel=True)
                            self._eject_weapon_switched = True
                            switched_at = time.time()
                            ammo = None
                    # Fire whenever ammo is unreadable (fail open, matching
                    # the pre-ADR-136 default of just firing) or still > 0.
                    # ADR 136 D1 step 4: no lock/tone detection — the game
                    # decides when a held trigger actually releases a shot.
                    # Also fire while the count is still the pre-switch rack's
                    # (a deferred switch just happened): a stale 0 there is not
                    # an empty secondary.
                    # ADR 180: the rocket pod's `f` is held on the lead diamond;
                    # the tap below stands aside for it (fire_active_weapon).
                    self._pursuit_rocket_tick(obs.get("visible"))
                    if (ammo is None or ammo > 0
                            or (switched_at is not None
                                and time.time() - switched_at < self._pursuit_ammo_grace_s)):
                        self.fire_active_weapon(hold_seconds=0.1, block=True, ignore_cancel=True)
                    # HLDD 005 fix (2026-09-21): otherwise live_hud.png goes
                    # dark for the whole dive — TrackingHudHandler.tick(), the
                    # only other caller of maybe_render, is gated to
                    # GAME_BATTLE/GAME_BATTLE_MANUAL and this loop only ever
                    # runs during GAME_BATTLE_EJECT. State name is hardcoded,
                    # not read from the FSM: this loop cannot run in any other
                    # state by construction (started after eject_started,
                    # stopped before eject_complete). maybe_render's own lock
                    # already makes concurrent calls from two threads safe,
                    # and in practice the two callers never overlap anyway —
                    # GAME_BATTLE and GAME_BATTLE_EJECT are mutually exclusive
                    # FSM states.
                    if self._hud_renderer is not None:
                        self._hud_renderer.maybe_render(
                            frame, obs, "GAME_BATTLE_EJECT", health, ammo, flares)
                except Exception:
                    logger.exception("Controller: eject heatdive loop cycle failed")
                if stop_event.wait(timeout=0.2) or self._eject_stop.is_set():
                    break
        finally:
            # HLDD 005 Sustained-Hold Actuation (2026-09-23): loop exit, for
            # any reason, must release a held roll key — no-op when
            # sustained_hold was never enabled (nothing is ever held then).
            self.release_roll_hold()
            self.release_rocket_hold(why="heatdive loop exit")
            logger.info(tally.line(
                "DIVE",
                ("external:%s" % (self._eject_stop_reason or "unknown"))
                if self._eject_stop.is_set() else "dive-end",
                switched_at is not None))
            logger.info("Controller: eject heatdive loop stopped")

    def eject_and_dive(self, on_complete=None, weapon_already_switched: bool = False,
                       defer_switch_until_empty: bool = False):
        """Cancel mission, hold NOSE_DOWN + AFTERBURNER simultaneously.

        NOSE_DOWN is held until telemetry confirms a steep dive and then kept
        held through the descent (ADR 068 — the game auto-levels on release);
        the hold ends on respawn, the over-rotation guard, the nose budget, or
        the legacy timer when telemetry never arrives.
        AFTERBURNER is held until respawn is detected (or a 120s safety timeout);
        a speed trend that fails to rise after engagement triggers a bounded re-press.
        on_complete: optional callable invoked in the finally block after all keys are released.
        weapon_already_switched: True when the caller (pursue_and_engage, on
        either of its fall-through paths — HLDD 015 D3) already pressed
        SWITCH_WEAPON for this encounter. Skips both the reset below and the
        switch_weapon() call inside _run() (the heatdive tracking/roll/fire
        thread still starts as usual). Without this, every pursuit-mode
        fall-through pressed the key a second time ~0.3s after the first —
        confirmed live, 2026-09-23: every eject cycle that session logged two
        switch_weapon presses in immediate succession, and the secondary
        weapon was never observed selected in game, consistent with a
        toggle-style binding being pressed back to primary.

        defer_switch_until_empty: mission_acs's pursuit hit its cap with the
        original weapon still loaded (ADR 144 D4, revised 2026-09-24 after a
        'v' screenshot showed the dive running on the 2/2
        secondary with the 6/6 primary untouched). Presses no SWITCH_WEAPON at
        the start and leaves `_eject_weapon_switched` alone; the heatdive loop
        fires the selected weapon and switches once when it is empty. The dive
        itself is unchanged: the two ADR 088 rearm-abort checks, whose premise
        is an EMPTY rack, are skipped while the switch is deferred — otherwise
        a loaded rack would read as "rearmed" and abort the dive, which would
        be a change to what the dive does, not to when the weapon switches.

        No-ops (with a debug log) if an eject sequence is already in progress —
        callers should not start a second _run() thread racing the first over the
        same NOSE_DOWN/AFTERBURNER key state.
        """
        if self._ejecting.is_set():
            logger.debug("Controller: eject_and_dive already in progress — ignoring duplicate trigger")
            return
        if defer_switch_until_empty:
            logger.info("\033[91m🚀 PURSUIT CAP — cancelling mission and ejecting with the "
                        "current weapon still loaded (switch deferred until it is empty)\033[0m")
        else:
            logger.info("\033[91m🚀 MISSILES EMPTY — cancelling mission and ejecting\033[0m")
        self.cancel_mission()
        self._eject_stop_reason = ""
        self._eject_stop.clear()
        # CR-019-02: check AFTER the clear. Standby, exit and takeover each set
        # their own flag before they set _eject_stop, so either this sees the
        # flag or their stop lands after the clear — no window between them.
        blocked = self._airframe_handed_back()
        if blocked:
            self._eject_stop_reason = blocked
            self._eject_stop.set()
            logger.warning("Controller: eject_and_dive refused — %s", blocked)
            return
        self._eject_held_keys.clear()
        self._eject_phase_exit_reason = ""
        self._eject_defer_switch = bool(defer_switch_until_empty)
        if not weapon_already_switched and not defer_switch_until_empty:
            # ADR 136: once heatdive switches to the secondary loadout, the
            # AMMO_MISSILE crop no longer reads the primary rack — reset each
            # dive so a stale True from a previous eject can't suppress a real
            # ADR 088 rearm-abort next time. Skipped when weapon_already_switched
            # is True — see this method's own docstring.
            self._eject_weapon_switched = False
        # ADR 140 D6: fresh correction budget for this dive.
        self._padlock_unknown_correction_attempts = 0
        # Opens nose-hold accounting for this sequence (None = not in an eject).
        # The rotation-evidence flag is NOT reset here — the descent controller
        # owns its scoping (CR-014-13).
        self._eject_nose_held_total_s = 0.0
        self._eject_nose_down_since = None
        # ADR 069 d8: burner starts DISENGAGED and is gated on descending
        # flight; pressing it while still climbing is what crosses the arena.
        self._eject_ab_engaged = False
        # Reset the grace-period timestamp so buffered/held flight keys (e.g. 'k' on key-repeat
        # from normal gameplay) cannot cancel the eject within the first 2 seconds of starting it.
        self._game_battle_since = time.time()
        # Force health state to dead so the False→True transition fires when
        # health is detected again after respawn, triggering mission restart.
        # Synthetic reset (ADR 061): must not count as an observed death.
        if self._analyzer is not None:
            self._analyzer.mark_health_dead_synthetic()

        def _run():
            heatdive_thread = None
            heatdive_stop = None
            self._ejecting.set()
            try:
                if not self._simulate_os_input and not keyboard_module:
                    logger.error("Controller: keyboard library not available for eject_and_dive")
                    return
                # Wait for the mission thread to fully exit before touching
                # flight keys so its _execute_key_press finally block cannot
                # release a key we just pressed.
                mission_exit_deadline = time.time() + 2.0
                while self.is_mission_running() and time.time() < mission_exit_deadline:
                    time.sleep(0.05)
                logger.info(
                    "Controller: eject_and_dive — descent control engaged "
                    "(impulse rotation, target %.0f m/s)",
                    self._eject_cl_descent_target_mps)

                # ADR 136: switch to heat-seekers and start tracking-guided
                # roll/fire alongside the descent control below — the pitch
                # loop itself is completely untouched by this addition.
                if self._eject_cl_heatdive_enabled and self._target_tracker is not None:
                    if not weapon_already_switched and not defer_switch_until_empty:
                        # ignore_cancel: cancel_mission() already ran above,
                        # before this thread even started (same reason as the
                        # heatdive loop's own presses — see _eject_heatdive_loop).
                        self.switch_weapon(hold_seconds=0.1, block=True, ignore_cancel=True)
                        # ADR 136: AMMO_MISSILE now reads the secondary loadout,
                        # not the primary rack — ADR 088's rearm-abort check below
                        # must not mistake that for a primary rearm (measured
                        # live, 2026-09-09: false "2 missile(s) rearmed" abort on
                        # both trials, ~8s into every heatdive-enabled dive).
                        self._eject_weapon_switched = True
                    # ADR 136 D4: padlock must be OFF for the roll below to
                    # mean anything — with it on, the camera (and error_norm)
                    # tracks the locked target, not the aircraft's nose. Gated
                    # off by default (heatdive_padlock_verify) pending a
                    # correct on-screen signal — see _eject_cl_heatdive_padlock_verify.
                    if self._eject_cl_heatdive_padlock_verify:
                        self.ensure_padlock_off()
                    heatdive_stop = threading.Event()
                    heatdive_thread = threading.Thread(
                        target=self._eject_heatdive_loop,
                        args=(heatdive_stop, defer_switch_until_empty), daemon=True)
                    heatdive_thread.start()

                # ADR 069: one controller owns the whole descent — rotation
                # pulses, the ballistic phase, afterburner gating, and the
                # wall-clock backstop. The old post-release watcher (re-entry
                # bookkeeping, separate afterburner verification, a second
                # 120 s deadline) is subsumed: there is no "post-release"
                # regime any more, because release IS the descent.
                if self._eject_cl_enabled:
                    cancelled = self._eject_descent_control()
                else:
                    self._eject_key(True, NOSE_DOWN_KEY)
                    self._eject_key(True, AFTERBURNER_KEY)
                    self._eject_ab_engaged = True
                    cancelled = self._eject_stop.wait(timeout=self._eject_nose_hold_s)

                if cancelled:
                    # A respawn-triggered stop is a successful eject, not an
                    # anomaly — the reason lets the ADR044/045 validators tell
                    # them apart.
                    logger.info(
                        "Controller: eject_and_dive — cancelled during descent (reason=%s)",
                        self._eject_stop_reason or "unknown")
                else:
                    # Descent control finished on its own terms (established and
                    # telemetry lost, pulses spent, over-rotation, or timeout).
                    # Keep the burner on if we are still descending and simply
                    # wait out the remaining respawn window.
                    logger.info(
                        "Controller: eject_and_dive — descent control ended (%s) "
                        "— holding until respawn", self._eject_phase_exit_reason or "unknown")
                    # ADR 136 D5: stop the heatdive roll/fire loop HERE, not only
                    # in the outer finally — _eject_heatdive_loop's own docstring
                    # already promised "right after the dive ends for any
                    # reason", but until now nothing actually set heatdive_stop
                    # on this natural-completion path; only the finally block
                    # did, which runs after the ENTIRE hold-until-respawn wait
                    # below. Measured live 2026-09-12: descent control gave up on
                    # a transient telemetry loss ("no_telemetry", assuming the
                    # aircraft had died), telemetry then recovered and the
                    # aircraft kept flying for 31s with no pitch input at all,
                    # while the heatdive loop kept re-acquiring targets and
                    # rolling toward them the whole time — an uncontrolled plane
                    # visibly twitching its roll axis with no dive, no pitch,
                    # and no coordinated maneuver, until the operator took
                    # manual control. The cancelled branch above needs no
                    # equivalent fix: self._eject_stop is already set there,
                    # which _eject_heatdive_loop's own loop condition already
                    # checks directly.
                    if heatdive_thread is not None:
                        heatdive_stop.set()
                        heatdive_thread.join(timeout=2.0)
                    # ADR 088 d1: the hold outlives the rearm timer just as the
                    # descent does, so it needs the same re-check. Polled rather
                    # than a single wait — with one wait, 4 of 85 dives still
                    # completed carrying missiles (2026-08-22 session),
                    # because the rack refilled AFTER descent control ended.
                    _hold_deadline = time.time() + self._eject_cl_max_s
                    _telemetry_confirm_streak = 0
                    while not self._eject_stop.wait(
                            timeout=self._eject_cl_check_interval_s):
                        if time.time() >= _hold_deadline:
                            break
                        # Anomaly 003: independent of the rearm check below —
                        # runs every iteration, not gated on
                        # _eject_abort_on_rearm. See the __init__ comment on
                        # _eject_telemetry_confirm_polls for why this exists.
                        if (self._eject_telemetry_confirm_polls > 0
                                and self._analyzer is not None):
                            try:
                                _snap = self._analyzer.get_telemetry()
                            except Exception:
                                _snap = None
                            if _snap is not None and _snap.altitude_fresh():
                                _telemetry_confirm_streak += 1
                            else:
                                _telemetry_confirm_streak = 0
                            if _telemetry_confirm_streak >= self._eject_telemetry_confirm_polls:
                                logger.warning(
                                    "Controller: eject_and_dive — ABORT hold, "
                                    "telemetry confirms aircraft alive and "
                                    "flying (%d consecutive fresh reads, "
                                    "Anomaly 003) — resuming normal control "
                                    "without a respawn confirmation",
                                    _telemetry_confirm_streak)
                                self._eject_stop_reason = "telemetry_confirmed_alive"
                                break
                        if not (self._eject_abort_on_rearm
                                and not self._eject_weapon_switched
                                and not self._eject_defer_switch
                                and self._analyzer is not None):
                            continue
                        try:
                            _mis = self._analyzer.get_ammo_missiles()
                        except Exception:
                            _mis = None
                        if isinstance(_mis, int) and _mis > 0:
                            logger.warning(
                                "Controller: eject_and_dive — ABORT during hold, "
                                "%d missile(s) rearmed (ADR 088 d1)", _mis)
                            self._eject_stop_reason = "rearmed"
                            break
            finally:
                # ADR 136: the dive's own natural-completion paths never set
                # self._eject_stop (only external cancellation does), so the
                # heatdive loop must be told explicitly rather than inferring
                # its stop condition from that event alone. Belt-and-braces
                # here (Event.set()/Thread.join() are both idempotent) — ADR
                # 136 D5 added the real fix at the point descent control
                # itself ends, so this no longer has to be the FIRST place
                # the natural-completion path stops the heatdive loop, only
                # a guaranteed last one.
                if heatdive_thread is not None:
                    heatdive_stop.set()
                    heatdive_thread.join(timeout=2.0)
                self._ejecting.clear()
                self._eject_defer_switch = False
                self._eject_nose_held_total_s = None
                self._eject_nose_down_since = None
                if self._simulate_os_input:
                    self._record_action_intent("key_release", key=AFTERBURNER_KEY, action="eject_and_dive")
                    self._record_action_intent("key_release", key=NOSE_DOWN_KEY, action="eject_and_dive")
                else:
                    self._eject_key(False, AFTERBURNER_KEY)
                    self._eject_key(False, NOSE_DOWN_KEY)
                    # A measure-correct-measure reversal may have been
                    # mid-tap when the sequence was cancelled; _eject_key is a
                    # no-op if NOSE_UP was already released.
                    self._eject_key(False, NOSE_UP_KEY)
                logger.info("Controller: eject_and_dive complete")
                if on_complete is not None:
                    try:
                        on_complete()
                    except Exception:
                        logger.exception("Controller: eject_and_dive on_complete callback failed")

        self._eject_thread = threading.Thread(target=_run, daemon=True)
        self._eject_thread.start()

    def _pursuit_dive_guard(self, target_visible: bool = False) -> "str | None":
        """Why the chase may not command nose-down right now, or None.

        Review 018 / action item 001 (2026-09-25 and entries).
        Trips below the floor in play (the mission's own under ADR 147/149,
        else behavior_tree.climb.alt_floor_m) plus `dive_guard_margin_m`, or
        when altitude over descent rate is under `dive_guard_ttg_s`. Fails open
        on unreadable telemetry: the guard only withholds nose-down, and an
        unreadable altitude is not evidence the aircraft is low. A single low
        misread trips it for a tick, which costs one withheld nose-down.
        Logs once per change of verdict.

        The two terms are evaluated independently: `_dive_guard_ttg_tripped`
        and `_dive_guard_rate` record the ttg term's verdict for
        `_dive_guard_pullout`, even when the altitude term also holds.

        target_visible (operator, 2026-09-26: "when target is detected turn off
        altitude floor"; then, after the capture: "it shouldnt have nosed
        up"): both terms are skipped while the tracker sees a target, so the chase
        neither withholds nose-down nor pulls out. The ttg term counts altitude
        above 0 m, so at 2,400 m any descent past 40 m/s tripped it: measured once,
       32 s to ground at 2,373 m, six pull-out pulses, nose to +90 deg
        and the target lost for 12 s. ADR 086's recovery (30 s, flying through the
        pursuit under ADR 148) stays the backstop.
        """
        reason = None
        self._dive_guard_ttg_tripped = False
        self._dive_guard_rate = None
        if not self._pursuit_dive_safety:
            return None
        margin = self._pursuit_dive_guard_margin_m
        ttg_limit = self._pursuit_dive_guard_ttg_s
        snap = None
        if (margin > 0 or ttg_limit > 0 or self._pursuit_search_floor_m > 0) \
                and self._analyzer is not None:
            try:
                snap = self._analyzer.get_telemetry()
            except Exception:
                snap = None
        if snap is not None and snap.altitude_fresh():
            alt = snap.altitude.stable_value
            rate = snap.altitude.rate
            floor = self._own_altitude_floor_in_play_m()
            if floor is None:
                floor = self._tree_alt_floor_m
            self._dive_guard_rate = rate
            if alt is not None and ttg_limit > 0 and rate is not None and rate < 0 \
                    and alt / -rate < ttg_limit and not target_visible:
                self._dive_guard_ttg_tripped = True
                reason = "time to ground %.0f s under %.0f s" % (alt / -rate, ttg_limit)
            if self._pursuit_search_floor_m > 0:
                limit = self._pursuit_search_floor_m
            elif margin > 0 and floor is not None:
                limit = floor + margin
            else:
                limit = None
            if alt is not None and limit is not None and alt < limit and not target_visible:
                reason = "altitude %.0f m below %.0f m" % (alt, limit)
        if (reason is None) != (self._dive_guard_reason is None):
            if reason is not None:
                logger.info("Controller: DIVE GUARD — nose-down withheld (%s)", reason)
            else:
                logger.info("Controller: DIVE GUARD — nose-down allowed again")
        self._dive_guard_reason = reason
        return reason

    def _dive_guard_pullout(self) -> bool:
        """Tap nose-up if the dive guard's ttg term holds and the descent is
        steeper than `dive_guard_level_rate_mps`; True when a tap was sent.

        Uses the verdict of the `_pursuit_dive_guard` call made this tick.
        Skipped while the chase itself is holding nose-up (a tap on the same
        key would release that hold) and between taps, so the telemetry has
        time to show the effect. The tap is the bounded nose_up press, so the
        takeover gate and programmatic-key bracketing apply as for any press.
        """
        if (self._dive_guard_pullout_pulse_s <= 0 or not self._dive_guard_ttg_tripped
                or self._dive_guard_rate is None
                or self._dive_guard_rate >= -self._dive_guard_level_rate_mps
                or self._pitch_held == "up"):
            return False
        now = time.time()
        if now < self._dive_guard_next_pullout_ts:
            return False
        self._dive_guard_next_pullout_ts = now + max(
            self._dive_guard_pullout_interval_s, self._dive_guard_pullout_pulse_s)
        logger.info("Controller: DIVE GUARD — pull-out pulse %.1fs (descending %.0f m/s)",
                    self._dive_guard_pullout_pulse_s, -self._dive_guard_rate)
        self.nose_up(hold_seconds=self._dive_guard_pullout_pulse_s, block=False,
                     ignore_cancel=True)
        return True

    def _search_look_down(self) -> bool:
        """Tap nose-down while the search roll is running; True when a tap was sent.

        Operator, 2026-09-26: the fight is mostly below the pursuit, which searched
        level at 3000 to 4000 m and could not see it. The caller has already
        checked that the roll is searching and the dive guard is clear, so the
        aircraft is above `search_floor_m` with time to ground to spare. Pulses
        rather than holds, like `_dive_guard_pullout`: the flight-path angle lands
        about every 3 s, and a held key overshoots on a lagging reading (ADR
        068/069). No fresh angle means no tap, and none once the angle is at or
        steeper than `search_look_down_min_deg`.

        At most one tap per new altitude sample (the `mission_acs` angle step's
        rule). Tapping every interval put about 3 taps into each 3 s reading, and
        the first live pursuit (2026-09-26) overshot to -36 deg against a
        -20 deg limit, then the ttg pull-out threw it to +57 deg. Two taps on one
        +12 deg sample are logged 1 s apart.
        """
        if self._search_look_down_pulse_s <= 0 or self._analyzer is None:
            return False
        now = time.time()
        if now < self._search_look_down_next_ts:
            return False
        try:
            snap = self._analyzer.get_telemetry()
        except Exception:
            return False
        angle = snap.pitch_angle_deg() if snap is not None else None
        if angle is None or angle <= self._search_look_down_min_deg:
            return False
        sample_ts = snap.altitude.ts
        if sample_ts is not None and sample_ts == self._search_look_down_sample_ts:
            return False
        self._search_look_down_sample_ts = sample_ts
        self._search_look_down_next_ts = now + max(
            self._search_look_down_interval_s, self._search_look_down_pulse_s)
        logger.debug("LOOKDOWN: nose-down pulse %.2fs (angle %+.0f deg, alt %s)",
                     self._search_look_down_pulse_s, angle,
                     "n/a" if snap.altitude.stable_value is None
                     else "%.0f m" % snap.altitude.stable_value)
        self.nose_down(hold_seconds=self._search_look_down_pulse_s, block=False,
                       ignore_cancel=True)
        return True

    def _icon_rung(self, frame, points: IconPoints, *, visible: bool, yielding: bool,
                   last_seen_ts: "float | None", last_err: "float | None",
                   find=None) -> dict:
        """HLDD 015 Icon-Directed Search: update the points from this tick's
        frame and say which rung the design is on. Runs before the roll
        decision, so step 2a (`icon_steering.wings_level`) can act on it;
        `_icon_report` logs it after the dive guard.

        Rungs, in priority order: `recovery` (ADR 148 owns both axes; points
        zeroed), `track` (the tracker has a labelled target; points zeroed),
        `wait` (inside roll_on_miss's neutral wait after a lock; points still
        update; active points end the near-centre extension but not the base
        delay), `icon` (an active axis, with or without an icon this tick),
        `hold` (an icon within blind_search_after_s: neutral while points
        build), `blind` (today's search, which would roll toward `side=`).

        `find` replaces `find_ring_icons`: resupply mode passes the finder for
        the yellow resupply pin, so the same law flies toward the resupply
        point instead of an enemy.
        """
        cfg = self._icon_cfg
        icons: "list" = []
        icon = None
        add = (0, 0)
        if yielding:
            rung = "recovery"
            points.reset()
        elif visible:
            rung = "track"
            points.reset()
        else:
            icons = (find or find_ring_icons)(frame, cfg)
            icon, add = points.scan(icons)
            wait_s, _near = _resume_delay(
                self._pursuit_search_resume_delay_s, last_err,
                self._pursuit_search_resume_centre_err,
                self._pursuit_search_resume_centre_delay_s)
            since = None if last_seen_ts is None else time.time() - last_seen_ts
            active = points.intent()[0] != "none"
            # Active points end the near-centre extension, never the base
            # delay (2026-09-27, cycle 11). Over 30 logs, 696 of 798 lost locks
            # came back within the base 2 s; the extension to 6 s ran 864 times
            # and got 97 back, while 378 went on to the icon anyway and 216
            # ended in a death. The kill waited out all 6 s with the
            # next enemy's icon on the ring.
            if since is not None and since < wait_s and not (
                    active and since >= self._pursuit_search_resume_delay_s):
                rung = "wait"
            elif since is not None and since < wait_s:
                rung = "icon"
                if self._icon_wait_cut_ts != last_seen_ts:
                    self._icon_wait_cut_ts = last_seen_ts
                    logger.debug(
                        "ICONWAIT: centre wait cut at %.1fs of %.1fs, pts=(%+.1f,%+.1f)",
                        since, wait_s, points.turn_pts, points.pitch_pts)
            elif active:
                rung = "icon"
            elif points.icon_seen_within(cfg.blind_search_after_s):
                rung = "hold"
            else:
                rung = "blind"
        return {"rung": rung, "icon": icon, "n": len(icons), "add": add}

    def _icon_report(self, points: IconPoints, tally: _EngagementTally, state: dict,
                     guard: "str | None", act: str) -> None:
        """One ICONPTS line per steering tick: the rung, the points, the keys
        the dominant-intent law would hold and what was actually done (`act`:
        `level` when step 2a released the roll for the icon, `-` otherwise).

        `withheld` says why the law's nose-down would not be pressed: `guard`
        (the dive guard tripped this tick), `angle` (flight path at or past
        icon_min_path_deg) or `angle-none` (no fresh angle). The share of
        `angle-none` decides whether "no angle, no push" is workable.
        """
        rung, icon, add = state["rung"], state["icon"], state["add"]
        intent, keys = points.intent() if rung == "icon" else ("none", ())
        withheld = state.get("withheld")
        if withheld is None:
            withheld = self._icon_down_withheld(guard) if intent == "down" else "-"
        tally.icon_tick(unlocked=rung not in ("recovery", "track"),
                        has_icon=icon is not None, rung=rung)
        if logger.isEnabledFor(logging.DEBUG):
            icon_desc = ("-" if icon is None else "(%.0f,%.0f,%.0fdeg,h%d)"
                         % (icon.x, icon.y, icon.angle_deg, icon.hue))
            logger.debug(
                "ICONPTS: rung=%s icon=%s n=%d add=(%+d,%+d) pts=(%+.1f,%+.1f) "
                "intent=%s keys=%s withheld=%s side=%s act=%s",
                rung, icon_desc, state["n"], add[0], add[1], points.turn_pts,
                points.pitch_pts, intent, "+".join(keys) or "-", withheld,
                points.blind_side(), act)

    def _search_climb_active(self, last_seen_ts: "float | None",
                             last_err: "float | None") -> bool:
        """Whether the blind search climbs this tick instead of rolling.

        Not within the search resume delay of a lock (the roll stays neutral
        there, as before), not once search_climb_alt_m has been reached since a
        target was last seen, and not without a fresh altitude: the roll search
        flies then. Logs the start of a climb and reaching the altitude."""
        if self._search_climb_alt_m <= 0 or self._search_climb_reached \
                or self._analyzer is None:
            return False
        delay, _near = _resume_delay(
            self._pursuit_search_resume_delay_s, last_err,
            self._pursuit_search_resume_centre_err,
            self._pursuit_search_resume_centre_delay_s)
        if last_seen_ts is not None and time.time() - last_seen_ts < delay:
            return False
        try:
            snap = self._analyzer.get_telemetry()
        except Exception:
            return False
        if snap is None or not snap.altitude_fresh() or snap.altitude.stable_value is None:
            return False
        alt = snap.altitude.stable_value
        if alt >= self._search_climb_alt_m:
            self._search_climb_reached = True
            logger.info("Controller: SEARCH CLIMB — %.0f m reached, the roll search resumes",
                        alt)
            return False
        if not self._search_climbing:
            logger.info("Controller: SEARCH CLIMB — no target, climbing from %.0f m to %.0f m",
                        alt, self._search_climb_alt_m)
        return True

    def _icon_down_withheld(self, guard: "str | None") -> str:
        """Why the icon's nose-down may not be pressed this tick: `guard` (the
        dive guard tripped; never while `pursuit_mode.dive_safety` is off),
        `angle` (flight path at or past icon_min_path_deg, when set),
        `angle-none` (no fresh angle, when a limit is set or
        require_fresh_angle is on), `alt` (the altitude
        push_floor_lookahead_s ahead is below push_floor_m), `alt-none` (a
        floor is set and there is no fresh altitude), `descent` (ADR 171: a
        controlled descent has the push), or `-`."""
        if guard:
            return "guard"
        # ADR 171: the push is the descent's, so the law turns toward the icon's
        # side instead. Left with "down", it held the wings level for a push it
        # never got: all 332 icon ticks, an enemy at 130 deg, and the aircraft
        # flew straight out of the arena (2026-11-02).
        if self._descent_flying:
            return "descent"
        floor = self._icon_cfg.push_floor_m
        if floor is not None:
            alt = self._read_floor_altitude()
            if alt is None:
                return "alt-none"
            if alt < floor:
                return "alt"
        limit = self._icon_cfg.icon_min_path_deg
        if limit is not None or self._icon_cfg.require_fresh_angle:
            angle = self._telemetry_path_angle_deg()
            if angle is None:
                return "angle-none"
            if limit is not None and angle <= limit:
                return "angle"
        return "-"

    def _icon_fast_descent(self) -> bool:
        """True while a fresh altitude rate says the jet is descending faster
        than `turn_level_descent_mps` (HLDD 015 cycle 5). False on no reading:
        the turn is not held back on missing data."""
        limit = self._icon_cfg.turn_level_descent_mps
        if limit <= 0 or self._analyzer is None:
            return False
        try:
            snap = self._analyzer.get_telemetry()
        except Exception:
            return False
        if snap is None or not snap.altitude_fresh() or snap.altitude.rate is None:
            return False
        return snap.altitude.rate < -limit

    def _telemetry_path_angle_deg(self) -> "float | None":
        """Flight-path angle from telemetry, or None when there is no fresh one."""
        if self._analyzer is None:
            return None
        try:
            snap = self._analyzer.get_telemetry()
        except Exception:
            return None
        return snap.pitch_angle_deg() if snap is not None else None

    def pursuit_mode_enabled(self) -> bool:
        """True when the missiles-empty trigger should call pursue_and_engage
        instead of eject_and_dive (HLDD 015). Read by AmmoEventsHandler
        .fire_eject(), the single choke point both strategies share."""
        return self._pursuit_mode_enabled

    # The objectives the pursuit follows by a marker in view and a pin on the
    # ring: what each is called in the log, in the DEBUG line and on the HUD.
    _MARKED_OBJECTIVES = {
        "priority_target": ("PRIORITY TARGET", "PRIORITY", "PRIORITY TARGET"),
        "air_superiority": ("AIR SUPERIORITY", "AIRSUP", "CONTROL POINT"),
    }

    def _scan_marked_objective(self, frame, crown_marker_only: bool = False
                               ) -> "tuple[str | None, object, list]":
        """This cycle's marked objective: (kind, marker, pins).

        A marker in view comes before any pin, of either kind (operator,
        2026-10-09: "it flies towards the A mark because it is a target on
        screen and closer rather than steer towards B"). The crown is looked
        for before the control points; the two are different game modes.

        `crown_marker_only`: what is still looked for with every rack empty.
        Flying through the crown takes no missile; its pin and the control
        points wait for the rearm.
        """
        region = self._resupply_region_pct
        if self._priority_target_enabled:
            behind_crown: list = []
            marker = find_priority_marker(frame, region_pct=region, occluded=behind_crown)
            if marker is None and behind_crown:
                self._note_objective_behind_terrain(behind_crown, "PRIORITY", "priority target")
            if marker is not None:
                return "priority_target", marker, []
        if crown_marker_only:
            return None, None, []
        if self._air_superiority_enabled:
            behind: list = []
            marker = find_control_point_marker(frame, region_pct=region, occluded=behind)
            if marker is None and behind:
                self._note_objective_behind_terrain(behind)
            if marker is not None:
                return "air_superiority", marker, []
        if self._priority_target_enabled:
            pins = find_priority_ring_icons(frame)
            if pins:
                return "priority_target", None, pins
        if self._air_superiority_enabled:
            pins = find_control_point_ring_icons(frame)
            if pins:
                return "air_superiority", None, pins
        return None, None, []

    def _note_objective_behind_terrain(self, markers: list, tag: str = "AIRSUP",
                                       what: str = "control point") -> None:
        """Log, at most once every 5 s for each kind, that an objective's marker
        in view is drawn behind terrain and is not flown at (operator,
        2026-10-16; the crown 2026-10-30)."""
        now = time.time()
        stamps = self.__dict__.setdefault("_behind_terrain_log_ts", {})
        if now - stamps.get(tag, 0.0) < 5.0:
            return
        stamps[tag] = now
        nearest = max(markers, key=lambda m: m.width * m.height)
        logger.info("%s: %s at (%.0f,%.0f) is behind terrain (fill %.2f): "
                    "not flown at; another objective, the target or the search climb instead",
                    tag, what, nearest.x, nearest.y, nearest.fill)

    def _tally_objective_seen(self, kind: str, marker, frame) -> None:
        """Tell the round's tally that `kind`'s marker is in view this scan.

        Its size and its distance from the screen centre are scaled to 1200 px
        of frame height, the scale the tally's sizes are in. A frame with no
        size to read is taken as 1920 x 1200: a count must never cost the
        steering cycle it rides in.
        """
        try:
            frame_height, frame_width = int(frame.shape[0]), int(frame.shape[1])
        except (AttributeError, IndexError, TypeError, ValueError):
            frame_height, frame_width = 1200, 1920
        scale = 1200.0 / max(1, frame_height)
        size_px = max(marker.width, marker.height) * scale
        off_centre_px = math.hypot(marker.x - frame_width / 2,
                                   marker.y - frame_height / 2) * scale
        with self._objective_tally_lock:
            self._objective_tally.see(kind, size_px, time.time(), off_centre_px)

    def log_round_objectives(self) -> None:
        """Close the round's count of objectives flown through and start the
        next round's (operator, 2026-10-09). Called by the main loop at the
        round's end; a second call in the same round logs nothing. The round's
        line goes to DEBUG: the operator wants only the session's totals
        printed, in the Wingman Session Summary (`objective_session_counts`)."""
        if not self._objective_tally_lock.acquire(timeout=2.0):
            logger.warning("Controller: objective tally busy — round line skipped")
            return
        try:
            line = self._objective_tally.end_round()
        finally:
            if self._objective_tally_lock.locked():
                self._objective_tally_lock.release()
        if line:
            logger.debug("%s", line)

    def objective_session_counts(self) -> "dict[str, int] | None":
        """The objectives flown through since wingman started, by kind, for the
        Wingman Session Summary. None when the tally could not be read."""
        if not self._objective_tally_lock.acquire(timeout=2.0):
            logger.warning("Controller: objective tally busy — session totals skipped")
            return None
        try:
            return self._objective_tally.session_counts()
        finally:
            if self._objective_tally_lock.locked():
                self._objective_tally_lock.release()

    def _marked_objective_actuates(self, kind: "str | None") -> bool:
        return {"priority_target": self._priority_target_actuate,
                "air_superiority": self._air_superiority_actuate}.get(kind, False)

    def _note_pursuit_objective(self, kind: "str | None") -> None:
        """The pursuit loop's report, every steering cycle: what it is flying at
        and can see ("target", "resupply marker", "control point" or "priority
        target"), or None."""
        if kind:
            self._pursuit_objective_kind = kind
            self._pursuit_objective_ts = time.time()

    def _pursuit_objective_in_view(self) -> "str | None":
        """What the pursuit had in view within `crash_recovery_clear_view_s`, or
        None once it has been gone that long (operator, 2026-10-08: the crash
        recovery executes only after the target or the resupply disappears)."""
        clear_s = self._pursuit_recovery_clear_view_s
        if not clear_s or not self._pursuing.is_set():
            return None
        if time.time() - self._pursuit_objective_ts < clear_s:
            return self._pursuit_objective_kind
        return None

    def _j20_cycle_in_play(self) -> bool:
        """True when a pursuit starting now belongs to mission_j20's cycle (ADR 171):
        it comes down to where ACS flies before it attacks, and ends at the rearm.
        Every other mission's pursuit stays as it was, and runs until respawn."""
        if not self._j20_resupply_return:
            return False
        with self._last_mission_lock:
            return self._last_mission == "j20"

    def _telemetry_snapshot(self):
        """The telemetry, or None when it has no fresh altitude. A failed read is no
        reading."""
        try:
            snap = self._analyzer.get_telemetry() if self._analyzer is not None else None
        except Exception:
            return None
        return snap if snap is not None and snap.altitude_fresh() else None

    def _start_descent(self) -> "ControlledDescent | None":
        """The way down to ``descent_alt_m``, or None for an aircraft already there.
        An unknown altitude gets the descent: it holds off the chase until it knows."""
        snap = self._telemetry_snapshot()
        if (snap is not None and snap.altitude.stable_value is not None
                and snap.altitude.stable_value <= self._j20_descent_alt_m):
            return None
        logger.info("DESCENT: to %.0f m at %+.0f deg, the roll ACS's, then level at %+.0f deg "
                    "(ADR 171)", self._j20_descent_alt_m, self._j20_descent_angle_deg,
                    self._acs_nose_angle_deg)
        return ControlledDescent(
            target_alt_m=self._j20_descent_alt_m, angle_deg=self._j20_descent_angle_deg,
            tolerance_deg=self._j20_descent_tolerance_deg,
            level_angle_deg=self._acs_nose_angle_deg,
            max_s=self._j20_descent_max_s, now=time.time(),
            min_pull_kph=self._j20_descent_min_pull_kph,
            min_gap_s=self._j20_descent_observe_s)

    def _descent_step(self, descent: ControlledDescent) -> "str | None":
        """`descent.update` on this tick's telemetry."""
        snap = self._telemetry_snapshot()
        if snap is None:
            return descent.update(time.time(), None, None, None)
        alt, angle = snap.altitude.stable_value, snap.pitch_angle_deg()
        if alt is not None and angle is not None:
            self._dive_brake_state = (angle, alt)   # for the SPEEDCAP line
        speed = snap.speed.value if snap.speed_fresh() else None
        return descent.update(time.time(), alt, angle, snap.altitude.ts, speed)

    def _resume_after_rearm(self) -> None:
        """Back to the mission after a rearm (ADR 171). restart_last_mission refuses
        an airframe that has been handed back; the End key's choice of no automatic
        restart is honoured here, as the disengage restart honours it."""
        if not self._auto_respawn_restart:
            logger.info("Controller: rearmed with auto restart off, no mission restart")
            return
        self.restart_last_mission(climb_back=True)

    def pursuit_recovery_active(self) -> bool:
        """True while a hard-emergency climb hold is flying the airframe inside a
        pursuit (ADR 148). The pursuit loop yields pitch and roll for as long as this
        holds, so the recovery is the only writer of those axes."""
        return self._pursuit_recovery.is_set() and self._pursuing.is_set()

    def is_pursuing(self) -> bool:
        """True while a pursue_and_engage sequence is in progress (HLDD 015),
        including the window after it falls through into eject_and_dive —
        see is_ejecting() for that half. Behavior-tree callers that need
        "is the missiles-empty response still running, whichever strategy"
        should check both."""
        return self._pursuing.is_set()

    def _stop_holds_for_pursuit(self) -> None:
        """HLDD 015 (2026-09-26): end a climb or boundary turn that was already
        running when the pursuit started, and wait for its finally to release its
        keys BEFORE the pursuit presses any. Otherwise it flies on against the
        pursuit (NOSE_UP against the icon push) and its closing releases drop the
        pursuit's own held keys: a boundary turn begun 1 s before the
        acs yield released NOSE_DOWN, and the aircraft flew level for 54 s with
        the push still logged as held.

        A hard-emergency climb is handed over instead (ADR 148): the hold already
        flies a pursuit when its emergency starts inside one, and the chase yields
        while it does. Stopped here, one started a moment before the chase was
        lost: 2026-12-02 03:18:45, the map warning's climb began 0.24 s before the
        ADR 204 nose step timed out into the chase, the chase stopped it, and the
        next climb came 1.4 s later at 65 m over the ground. 29 times in 41 logs."""
        for name, stop, thread in (
                ("boundary turn", self._boundary_turn_stop, self._boundary_turn_thread),
                ("climb", self._climb_stop, self._climb_thread)):
            if thread is None or not thread.is_alive():
                continue
            if name == "climb" and self._emergency_climb_carries_into_pursuit(thread):
                continue
            stop.set()
            thread.join(timeout=1.5)
            logger.info("Controller: pursuit took the airframe — %s stopped%s", name,
                        " (still releasing after 1.5s)" if thread.is_alive() else "")

    def _emergency_climb_carries_into_pursuit(self, thread) -> bool:
        """True when the running climb is a hard emergency that now flies the new
        pursuit as its recovery (ADR 148), so the pursuit must not stop it.

        Waits for the hold's own poll (every 0.25 s) to take the recovery or to end,
        so the chase never steers under it: the hold sets `_pursuit_recovery` itself
        and clears it when it ends, the only writer of that flag. A hold that has
        done neither within the wait is stopped as before."""
        if not (self._climb_emergency_requested and self._pursuit_crash_recovery
                and self._pursuit_recovery_max_s > 0):
            return False
        deadline = time.time() + 1.0
        while (thread.is_alive() and not self._pursuit_recovery.is_set()
               and time.time() < deadline):
            time.sleep(0.02)
        if self._pursuit_recovery.is_set():
            logger.info("Controller: pursuit start — the hard-emergency climb keeps the "
                        "airframe and the chase yields until it hands back (ADR 148)")
            return True
        if not thread.is_alive():
            logger.info("Controller: pursuit start — the emergency climb ended on its own")
            return True
        return False

    def pursue_and_engage(self, on_complete=None, weapon_already_switched: bool = False,
                          defer_switch_until_empty: bool = False):
        """HLDD 015: switch to secondary weapons and pursue with both
        tracking axes instead of diving — the missiles-empty alternative to
        eject_and_dive.

        weapon_already_switched: True when the caller already pressed
        SWITCH_WEAPON for this life. Skips both the flag reset and the
        switch_weapon() press below — the key is a toggle, so a second press
        would put the primary loadout back. Same parameter, same meaning as
        eject_and_dive's. The default (False) is the missiles-empty path and
        is unchanged.

        defer_switch_until_empty: mission_acs's hand-off (ADR 144 D4, revised
        2026-09-24). Pursue with whatever weapon is selected and press
        SWITCH_WEAPON when its ammo has read 0 for
        `pursuit_mode.empty_confirm_reads` consecutive cycles. Nothing is
        pressed at the start and the flag is not reset (it is the only record
        of whether a switch already happened this life). After that switch
        the ammo==0 fall-through applies exactly as in the default path, with
        its grace period measured from the switch rather than from the start,
        since the HUD count lags a switch (see _pursuit_ammo_grace_s). The
        toggle is why the confirmation matters: one misread 0 would swap away
        a rack that still has missiles, and the only undo is a second press.

        In both modes, every later rack that goes from a count to zero presses
        SWITCH_WEAPON again (operator, 2026-10-05): a resupply refills the
        rack that is not selected without the HUD showing it. A rack that
        shows no count after it is selected presses nothing, and the ammo==0
        handling above applies to it, its grace measured from that switch.

        Why this can use pitch and eject_and_dive's own heatdive addition
        cannot: nothing here runs _eject_descent_control, so nothing else is
        contending for NOSE_UP_KEY/NOSE_DOWN_KEY. eject_and_dive's heatdive
        loop must stay roll-only forever, not just until validated, because
        the descent controller's cumulative NOSE_DOWN hold-time accounting
        (ADR 058) assumes it is the only writer of that key; this method
        avoids the conflict by never starting that controller at all rather
        than trying to coordinate two writers on the same axis.

        Hard-gated (HLDD 015 Safety and Gating Rules): pursuit_mode.enabled
        must stay false in shipped config until Design 005's Two-Axis
        Rollout reaches a live-validated pitch channel on the ambient path.
        This method is fully wired specifically so it CAN be validated the
        same shadow-first way as everything else in this codebase, not so
        it can be flipped on ahead of that precondition. This docstring is
        not the enforcement mechanism — the config flag defaulting false is.

        Termination (HLDD 015 D3), all via the loop below:
        - secondary ammo confirmed at 0 -> falls through to eject_and_dive.
          The airframe is now exactly the "empty, worth trading for a
          rearmed one" case ADR 106/109 already designed the dive for.
        - pursuit_max_duration_s elapsed first (only when it is above 0;
          0 means no cap, the shipped setting since 2026-09-24) -> same
          fall-through, a bounded worst case so a target-never-found
          encounter cannot fly the empty airframe indefinitely. With no cap
          nothing bounds the pursuit in time: it ends on ammo, respawn,
          takeover or shutdown, and no behavior-tree tactic (boundary turn
          included) acts inside GAME_BATTLE_EJECT, so a long search is
          unguarded against the arena edge; see HLDD 015, open question 3.
        - respawn / manual takeover / shutdown (self._eject_stop) -> stops
          immediately, no fall-through — mirrors eject_and_dive's own
          external-cancellation path exactly, same shared event.

        No-ops (with a debug log) if a pursuit sequence is already running —
        same reentrancy shape as eject_and_dive's own self._ejecting guard.
        Falls back to eject_and_dive directly, without ever touching
        self._pursuing, if no TargetTracker is wired: pursuing with nothing
        to pursue is not a smaller version of this feature, it is nothing.
        """
        if self._pursuing.is_set():
            logger.debug("Controller: pursue_and_engage already in progress — ignoring duplicate trigger")
            return
        if self._target_tracker is None:
            logger.warning(
                "Controller: pursue_and_engage — no TargetTracker wired, "
                "falling back to eject_and_dive")
            self.eject_and_dive(on_complete=on_complete)
            return
        if defer_switch_until_empty:
            logger.info(
                "\033[92m🎯 PURSUIT — current weapon stays selected until it "
                "runs out, both axes (HLDD 015)\033[0m")
        else:
            logger.info(
                "\033[92m🎯 MISSILES EMPTY — pursuing with secondary weapons, "
                "both axes (HLDD 015)\033[0m")
        self.cancel_mission()
        self._eject_stop_reason = ""
        self._eject_stop.clear()
        # CR-019-02: same check-after-clear as eject_and_dive.
        blocked = self._airframe_handed_back()
        if blocked:
            self._eject_stop_reason = blocked
            self._eject_stop.set()
            logger.warning("Controller: pursue_and_engage refused — %s", blocked)
            return
        # Shared with eject_and_dive's own reset of the same state — both
        # strategies switch to the same secondary loadout and must not carry
        # a stale flag/budget from whichever one ran last. Kept as-is when the
        # caller already switched: that flag is the only record of it. Also
        # kept as-is when the switch is deferred, for the same reason.
        if not weapon_already_switched and not defer_switch_until_empty:
            self._eject_weapon_switched = False
        self._padlock_unknown_correction_attempts = 0

        def _run():
            self._pursuing.set()
            fall_through = False
            tally: "_EngagementTally | None" = None
            end_reason = "external"
            switched_here = False
            # ADR 171: mission_j20 comes down to where ACS flies before it attacks,
            # and takes the aircraft back after a rearm. Decided once: the mission
            # in play for this pursuit.
            j20_cycle = self._j20_cycle_in_play()
            descent: "ControlledDescent | None" = None
            handback_due = False   # rearmed, waiting out the climb-out
            handback = False       # the rearm ended the pursuit
            no_hud_stop = False    # ADR 200: no HUD ended it
            try:
                mission_exit_deadline = time.time() + 2.0
                while self.is_mission_running() and time.time() < mission_exit_deadline:
                    time.sleep(0.05)
                if not self._pursuit_dive_safety:
                    self._stop_holds_for_pursuit()

                # ignore_cancel: cancel_mission() already ran above, before
                # this thread even started — same reasoning as
                # eject_and_dive's own heatdive branch and
                # _eject_heatdive_loop's own presses.
                if not weapon_already_switched and not defer_switch_until_empty:
                    self.switch_weapon(hold_seconds=0.1, block=True, ignore_cancel=True)
                    self._eject_weapon_switched = True
                    switched_here = True
                if self._pursuit_padlock_verify:
                    self.ensure_padlock_off()

                logger.info("Controller: pursue_and_engage — tracking engaged, both axes free")
                start = time.time()
                tally = _EngagementTally()
                tally.gun_enabled = self._pursuit_gun_on_centre
                self._gun_fired_s = 0.0
                with self._objective_tally_lock:
                    self._objective_tally.note_round_activity()
                icon_points = IconPoints(self._icon_cfg) if self._icon_cfg.enabled else None
                # Resupply mode steers by the yellow resupply pin with points of
                # its own, so an enemy's direction never leaks into the search.
                # The pins keep the push below the horizon: push_cone_deg is for
                # an enemy's icon (operator, 2026-11-03).
                pin_cfg = replace(self._icon_cfg, push_cone_deg=None)
                resupply_points = IconPoints(pin_cfg) if self._icon_cfg.enabled else None
                # So does the priority target's pin (operator, 2026-10-09).
                priority_points = IconPoints(pin_cfg) if self._icon_cfg.enabled else None
                # 2026-10-20: A, 20 px off the centre and steered at,
                # was missed by the scan for about 0.6 s; the resupply's 0.5 s of
                # memory ran out, the resupply marker took the steering, and A,
                # found again a cycle later, never got it back. In the logs of
                # 10-15 to 10-20 85% of such misses lasted under 1.5 s.
                priority_marker_memory = ResupplyMarkerMemory(
                    hold_s=self._objective_marker_hold_s)
                priority_state = None     # "marker" or "pin" while one is being followed
                priority_kind = None      # whose: "priority_target" or "air_superiority"
                priority_last_ts = 0.0
                priority_error_logged = False
                marked_kept_steering = False   # the marked objective's marker had the steering last cycle
                resupply_wait_logged = False   # this wait for the marked objective is logged
                missile_urgency = MissileUrgency(self._pursuit_empty_confirm_reads)
                missile_priority = missile_urgency.snapshot()
                resupply_seeking = False
                self._resupply_run_active = False
                follow_applied_seq = 0       # ADR 205: the newest follower command applied
                follow_has_roll = False
                follow_roll_kind = None      # ADR 206 D8: "path" or "ring", while it has the roll
                resupply_marker_memory = ResupplyMarkerMemory()
                rack_id = (0 if defer_switch_until_empty
                           and not self._eject_weapon_switched else 1)
                icon_error_logged = False
                resupply_error_logged = False
                resupply_samples_saved = 0
                last_resupply_marker_visible = False
                last_seen_ts = None
                last_visible_err = None
                zero_reads = 0
                # Operator, 2026-10-05: "anytime any weapon goes from a number to
                # zero it presses 'g'". `rack_loaded` is that number: the selected
                # rack has shown a count above zero since it was selected. The
                # deferred start presumes it, as it always has. A resupply refills
                # both racks (a saved frame of 2026-10-02 shows 2/2 and 2/2), and
                # the HUD shows only the selected one, so the other rack can be
                # full again with nothing to say so: over 33 s, a resupply
                # with the full secondary selected changed no count, and when the
                # secondary ran out the reloaded primary was never selected.
                rack_loaded = rack_id == 0
                rearm_climb_until = 0.0   # nose-up after a rearm ends at this time
                rearm_climb_signed = False   # this rearm's climb-out has been started
                rearm_climb_started = 0.0   # when the last climb-out started
                pass_watch = (ResupplyPassWatch(
                    missing_s=self._resupply_pass_missing_s,
                    min_off_centre_px=self._resupply_pass_min_off_px,
                    min_outward_px=self._resupply_pass_min_outward_px,
                    lined_up_px=self._resupply_pass_lined_up_px,
                    min_size_px=self._resupply_pass_min_size_px)
                    if self._resupply_pass_enabled else None)
                self._search_climb_reached = False
                self._search_climbing = False
                switched_at = start if switched_here or weapon_already_switched else None
                yielding = False   # ADR 148: a dive-recovery climb owns pitch and roll
                goal_record = PursuitGoalRecord()   # ADR 228: PURSUITGOAL: lines
                # the dive recovery, (ADR 163) the missile evade or (ADR 164) the flare roll
                yield_owner = None
                self._dive_guard_reason = None
                self._dive_guard_next_pullout_ts = 0.0
                self._pursuit_objective_ts = 0.0   # nothing in view yet
                next_engage_ts = 0.0   # CR-018-01: first cycle engages at once
                if j20_cycle:
                    descent = self._start_descent()
                # A grab often returns the picture of the grab before; the
                # steering is told when its picture was first seen.
                picture_clock = PictureClock()
                # Code Review 019 step 3a: the terrain on the pursuit's own
                # pictures, and the HUD drawn from the picture it was taken on.
                # The measurement runs on the perception's own worker thread: on
                # this one its median 46 ms slowed the steering cycle from 0.165 s
                # to 0.210 s (2026-10-15). Written by the worker, read here.
                path_perception = self._path_perception
                if path_perception is not None and not path_perception.enabled:
                    path_perception = None
                if path_perception is not None:
                    path_perception.reset()
                    path_perception.start()
                path_render = {"ts": 0.0}   # monotonic time of the last render with a view
                path_error_logged = False
                last_health = last_ammo = last_flares = None
                while not self._eject_stop.wait(timeout=self._pursuit_steer_interval_s):
                    if (self._pursuit_max_duration_s > 0
                            and time.time() - start >= self._pursuit_max_duration_s):
                        logger.info(
                            "Controller: pursue_and_engage — max duration "
                            "(%.0fs) reached, falling through to eject_and_dive",
                            self._pursuit_max_duration_s)
                        fall_through = True
                        end_reason = "cap"
                        break
                    # ADR 200: no HUD for no_hud_stop_s (counted from the pursuit's
                    # own start too) is no battle: stop, and press nothing.
                    if self._pursuit_no_hud_stop_s > 0:
                        hud_age = self.hud_seen_age_s()
                        no_hud_s = (None if hud_age is None
                                    else min(time.time() - start, hud_age))
                        if no_hud_s is not None and no_hud_s >= self._pursuit_no_hud_stop_s:
                            logger.warning(
                                "Controller: pursue_and_engage — no HUD speed or altitude "
                                "for %.0fs, this is no battle: pursuit stopped, no more "
                                "'f' (ADR 200)", no_hud_s)
                            end_reason = "no_hud"
                            no_hud_stop = True
                            break
                    try:
                        frame = self._capture.grab_from_thread()
                        picture_ts = picture_clock.seen(frame, time.monotonic())
                        obs = self._target_tracker.update(frame)
                        visible = obs.get("visible")
                        err = obs.get("error_norm")
                        err_y = obs.get("error_norm_y")
                        # The gun's range gate reads the tracked nameplate's
                        # range on its own thread (operator, 2026-11-13).
                        self._gun_cluster = obs.get("cluster") if visible else None
                        if self._target_range is not None and self._gun_cluster is not None:
                            self._target_range.submit(frame, self._gun_cluster, picture_ts)
                        self._gun_lead_shadow(frame, obs, picture_ts)
                        self._target_projection_shadow(frame, obs, picture_ts)
                        self._closing_brake_note()
                        # Where the crosshair goes on this picture: the marker, or
                        # the first aim source with an aim (ADR 186). Every rule
                        # that outranks the chase acts on it as on the marker.
                        aim, _aim_source = self._pursuit_aim(frame, obs, visible, picture_ts)
                        if aim is not None:
                            err, err_y = aim
                        # ADR 148: while a hard-emergency climb is flying the airframe
                        # (a dive the chase followed, or a search roll that spiralled),
                        # the chase writes neither axis: the recovery is the only writer,
                        # and the search roll is released so the wings can come level.
                        # Tracking and firing carry on; steering resumes when it ends.
                        # ADR 163: a missile evade flies it the same way, from its first
                        # key to its last. ADR 193: the flare roll does not. It holds
                        # only the barrel roll (`;`) and the chase keeps steering on
                        # j/l and i/k through it (operator, 2026-11-19: "the jet can
                        # roll while still steering towards targets"). Yielding to it
                        # (ADR 164) flew a 22 s roll straight into a cliff at 03:17:42
                        # with the nuke READY, because the LOCK WARNING never cleared.
                        owner = ("dive recovery" if self.pursuit_recovery_active()
                                 else "missile evade" if self._missile_evading.is_set()
                                 else None)
                        if owner != yield_owner:
                            if owner is not None:
                                self.release_tracking_holds(why=f"yield to {owner}")
                                # ADR 179: the airbrake's release names it too
                                # (live 04:24:52, the flare roll).
                                self._closing_brake.stop(f"yield to {owner}")
                                logger.info(
                                    "Controller: pursue_and_engage — yielding pitch and "
                                    "roll to the %s (%s)", owner,
                                    {"dive recovery": "ADR 148",
                                     "missile evade": "ADR 163"}[owner])
                            else:
                                logger.info(
                                    "Controller: pursue_and_engage — %s over, "
                                    "steering resumes", yield_owner)
                            yield_owner = owner
                            yielding = owner is not None
                        # ADR 171: above where ACS flies, the descent has the pitch.
                        # A target or a marker below the nose is what took this
                        # aircraft to 2,978 KPH (2026-11-01), so nothing may
                        # pull it down until it is level. The roll stays ACS's, at
                        # the target and the ring icons: held level for 60 s the
                        # aircraft flew out of the arena (2026-11-02). A
                        # yield comes first: a recovery or an evade outranks it.
                        descent_action = None
                        if descent is not None and not yielding and not rearm_climb_until:
                            descent_action = self._descent_step(descent)
                            if descent_action is None:
                                logger.info("DESCENT: over (%s), the ACS pursuit has "
                                            "the aircraft, %d pull(s) withheld while slow",
                                            descent.ended, descent.pulls_withheld)
                                descent = None
                        self._descent_flying = descent_action is not None
                        # Through a yield too: with the chase back in play during a
                        # recovery, a target in view ended the recovery after 0.5 s,
                        # three times in 4 s (2026-11-01).
                        steering_held = descent is not None
                        detected_resupply_marker = None
                        if (self._resupply_priority_enabled
                                and (missile_priority.missiles_spent > 0
                                 or missile_priority.empty or resupply_seeking)):
                            try:
                                resupply_behind: list = []
                                detected_resupply_marker = find_resupply_marker(
                                    frame, region_pct=self._resupply_region_pct,
                                    occluded=resupply_behind)
                                if detected_resupply_marker is None and resupply_behind:
                                    self._note_objective_behind_terrain(
                                        resupply_behind, "RESUPPLY", "resupply marker")
                            except Exception:
                                if not resupply_error_logged:
                                    logger.exception(
                                        "Controller: resupply marker scan failed")
                                    resupply_error_logged = True
                        marker_visible = detected_resupply_marker is not None
                        resupply_priority_eligible = (
                            missile_priority.empty
                            or missile_priority.missiles_spent
                            >= RESUPPLY_MIN_MISSILES_SPENT)
                        resupply_marker, resupply_marker_stale = (
                            resupply_marker_memory.resolve(
                                detected_resupply_marker, time.monotonic(),
                                seeking=(resupply_seeking
                                         or resupply_priority_eligible)))
                        if (self._resupply_save_candidate_frames
                                and marker_visible and not last_resupply_marker_visible
                                and resupply_samples_saved < 2):
                            sample_path = _RESUPPLY_SAMPLE_DIR / (
                                f"resupply_candidate_{time.time_ns()}_"
                                f"{resupply_samples_saved}.png")
                            try:
                                _RESUPPLY_SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
                                if cv2.imwrite(str(sample_path), frame):
                                    resupply_samples_saved += 1
                                    logger.info(
                                        "RESUPPLY: candidate frame saved=%s marker=(%.0f,%.0f)",
                                        sample_path, detected_resupply_marker.x,
                                        detected_resupply_marker.y)
                                else:
                                    logger.warning(
                                        "RESUPPLY: failed to save candidate frame %s",
                                        sample_path)
                            except Exception:
                                if not resupply_error_logged:
                                    logger.exception(
                                        "Controller: resupply candidate frame save failed")
                                    resupply_error_logged = True
                        last_resupply_marker_visible = marker_visible
                        if marker_visible:
                            self._tally_objective_seen(
                                TALLY_RESUPPLY, detected_resupply_marker, frame)
                        enemy_strength = (0.0 if icon_points is None else
                                          math.hypot(icon_points.turn_pts,
                                                     icon_points.pitch_pts))
                        # Same date: with every rack empty the pursuit searches
                        # for resupply instead of targets. Nameplates and
                        # opponent icons are not steered at and the gun stays
                        # off until a confirmed rearm; without the icon in view
                        # the search manoeuvre below flies.
                        resupply_search = (self._resupply_priority_actuate
                                           and missile_priority.empty)
                        # Operator, 2026-10-09: the marked objectives, the crown
                        # (the priority target) and the control points of air
                        # superiority the enemy holds. A marker in view is flown
                        # at as the resupply marker is; off screen, the pin on
                        # the ring feeds the icon law in place of the red icons.
                        # The resupply comes first, unless the marked objective
                        # already has the steering (below). With every rack
                        # empty the crown's marker in view is still flown at,
                        # and nothing else of the two is looked for: on
                        # 2026-10-10 the racks were confirmed empty
                        # with the crown dead ahead, 55 px across, the search
                        # took the roll and the aircraft went by it.
                        priority_marker = None
                        priority_marker_stale = False
                        priority_pins = []
                        priority_detected = None    # this cycle's own sighting
                        if self._priority_target_enabled or self._air_superiority_enabled:
                            try:
                                _kind, _marker, priority_pins = (
                                    self._scan_marked_objective(
                                        frame, crown_marker_only=resupply_search))
                                priority_detected = _marker
                                if _kind is not None:
                                    priority_kind = _kind
                                if _marker is not None:
                                    self._tally_objective_seen(_kind, _marker, frame)
                                priority_marker, priority_marker_stale = (
                                    priority_marker_memory.resolve(
                                        _marker, time.monotonic(),
                                        # A control point's held marker is not
                                        # carried into the resupply search.
                                        seeking=(not resupply_search
                                                 or priority_kind == "priority_target")))
                            except Exception:
                                if not priority_error_logged:
                                    logger.exception(
                                        "Controller: marked objective scan failed")
                                    priority_error_logged = True
                        # A marker last seen at close range and now gone was
                        # flown through (operator, 2026-10-09). One the search
                        # has stopped looking for is not gone.
                        with self._objective_tally_lock:
                            if resupply_search:
                                self._objective_tally.drop_approaches(
                                    (TALLY_AIR_SUPERIORITY,))
                            self._objective_tally.tick(time.time())
                        priority_actuate = self._marked_objective_actuates(priority_kind)
                        priority_name, priority_tag, priority_hud = (
                            self._MARKED_OBJECTIVES.get(
                                priority_kind, self._MARKED_OBJECTIVES["priority_target"]))
                        # Against a visible target the marker has the steering
                        # when it is the nearer of the two to the screen centre,
                        # the rule the resupply marker follows (2026-10-02).
                        # With every rack empty no target is steered at, so
                        # none is weighed against it.
                        # ADR 194: the crown is not weighed against a target at
                        # all. The chase centres its target, so the target won
                        # every later comparison: on 2026-11-19 at 04:54 an F-14
                        # 13 km out won by 7 px, and the crown was in view for
                        # 17 s, grew from 16 to 49 px and was flown past. A
                        # control point keeps the nearer-to-centre rule.
                        priority_in_reach = (
                            priority_marker is not None
                            and not (not resupply_search
                                     and priority_kind != "priority_target"
                                     and bool(visible) and err is not None
                                     and not marker_nearer_than_target(
                                         priority_marker, err, err_y,
                                         frame.shape[1], frame.shape[0])))
                        resupply_proposed = resupply_preempts(
                            priority=missile_priority,
                            marker_visible=resupply_marker is not None)
                        # Operator, 2026-10-02: while weapons remain, go for
                        # whichever is nearer the screen centre, the resupply
                        # icon or a visible target. Firing carries on either way.
                        target_nearer = (
                            resupply_proposed and not missile_priority.empty
                            and bool(visible) and err is not None
                            and not marker_nearer_than_target(
                                resupply_marker, err, err_y,
                                frame.shape[1], frame.shape[0]))
                        if target_nearer:
                            resupply_proposed = False
                        # Operator, 2026-10-15: "it should have prioritized the
                        # objective that's already in view". The
                        # pursuit had flown at control point C for 4.4 s, its
                        # marker 35 px across and 280 px from the centre; the
                        # resupply marker came into view 26 px across at the
                        # left edge, took the steering, and C slid off the
                        # bottom of the screen. While weapons remain, the
                        # marked objective that had the steering last cycle
                        # keeps it while its marker is in view; the resupply
                        # waits for it to be flown through or lost. With every
                        # rack empty the rearm still comes first. The resupply
                        # already keeps the steering it has, by
                        # `not resupply_control` below.
                        resupply_waits = (resupply_proposed and marked_kept_steering
                                          and priority_in_reach
                                          and not missile_priority.empty)
                        if resupply_waits:
                            resupply_proposed = False
                            if not resupply_wait_logged:
                                logger.info(
                                    "%s: marker at (%.0f,%.0f) keeps the steering; "
                                    "resupply marker at (%.0f,%.0f) waits",
                                    priority_tag, priority_marker.x, priority_marker.y,
                                    resupply_marker.x, resupply_marker.y)
                        resupply_wait_logged = resupply_waits
                        resupply_control = (self._resupply_priority_actuate
                                            and resupply_proposed
                                            and not steering_held)
                        # Action Item 003: the marker lost while moving outward
                        # is the pass, and the climb-out starts there.
                        if pass_watch is not None:
                            passed = pass_watch.update(
                                time.monotonic(), detected_resupply_marker,
                                steering=resupply_control,
                                active=not yielding and not rearm_climb_until,
                                frame_width=frame.shape[1], frame_height=frame.shape[0])
                            if passed is not None:
                                pass_text = (
                                    "marker passed: last seen %.1fs ago, %.0f px off the "
                                    "centre, %+.0f px outward" % (
                                        passed.since_seen_s, passed.off_centre_px,
                                        passed.outward_px))
                                if (self._resupply_pass_actuate
                                        and self._resupply_priority_actuate
                                        and self._resupply_rearm_climb_s > 0):
                                    rearm_climb_until = self._start_rearm_climb_out(
                                        pass_text, yielding)
                                    rearm_climb_started = time.time()
                                else:
                                    logger.info("RESUPPLY: pass seen, shadow (%s)", pass_text)
                        if resupply_proposed and not resupply_seeking:
                            logger.info(
                                "RESUPPLY: urgency overtook pursuit at spent=%d; "
                                "rearm focus begins (%s)",
                                missile_priority.missiles_spent,
                                "actuating" if self._resupply_priority_actuate else "shadow")
                        resupply_seeking = resupply_seeking or resupply_proposed
                        priority_proposed = priority_in_reach and not resupply_control
                        priority_control = (priority_actuate and priority_proposed
                                            and not steering_held)
                        # Read on the next cycle: the objective being flown at
                        # keeps the steering while its marker is in view.
                        marked_kept_steering = priority_control
                        # The pin steers only while the tracker has no target.
                        priority_search = (
                            priority_actuate and priority_points is not None
                            and not resupply_control and not resupply_search
                            and not priority_control and not bool(visible)
                            and (bool(priority_pins)
                                 or priority_points.intent()[0] != "none"
                                 or priority_points.icon_seen_within(
                                     self._icon_cfg.blind_search_after_s)))
                        if (priority_points is not None and not priority_search
                                and (bool(visible) or yielding or priority_control)):
                            # As the red icons' points do on a lock or a recovery.
                            priority_points.reset()
                        priority_now = ("marker" if priority_proposed
                                        else "pin" if priority_pins or priority_search
                                        else None)
                        if priority_now is not None:
                            priority_last_ts = time.time()
                            if priority_state is None:
                                logger.info(
                                    "%s: %s (%s)", priority_name,
                                    "marker in view at (%.0f,%.0f)" % (
                                        priority_marker.x, priority_marker.y)
                                    if priority_now == "marker" else
                                    "pin on the ring at %+.0f deg" % priority_pins[0].angle_deg
                                    if priority_pins else "pin's direction held",
                                    "steering to it" if priority_actuate else "shadow")
                            priority_state = priority_now
                        elif (priority_state is not None
                              and time.time() - priority_last_ts >= 2.0):
                            logger.info("%s: out of view for 2.0s", priority_name)
                            priority_state = None
                        control_visible = (bool(visible) and not resupply_control
                                           and not resupply_search and not priority_control)
                        # ADR 210: with every rack empty and nothing on screen to steer at, the
                        # follow arm comes down to the lowest ring's height within reach, wings level,
                        # through ADR 171's descent pitch. A recovery, an evade or the climb-out
                        # after a re-arm comes first, and its state waits for them.
                        ring_descending = False
                        if descent_action is None and not yielding and not rearm_climb_until:
                            ring_action = self._ring_descent_step(
                                resupply_search and not resupply_control
                                and not priority_control and not bool(visible))
                            if ring_action is not None:
                                descent_action = ring_action
                                ring_descending = True
                        # What the crash recovery waits on: the thing this cycle
                        # steers at, when it can see it. A control point or the
                        # crown with the steering counts as the resupply marker
                        # does: on 2026-10-12 the recovery took the
                        # airframe with A 12 px off the centre, one second after
                        # A took the steering from the target it had waited on.
                        # A held marker steers but is not in view: the recovery
                        # does not wait on one the scan has lost (2026-10-20).
                        self._note_pursuit_objective(
                            "resupply marker" if resupply_control
                            else priority_hud.lower()
                            if priority_control and not priority_marker_stale
                            else "target" if control_visible and not steering_held else None)
                        icon_state = None
                        # In resupply mode the icon law runs on the resupply pin:
                        # no lock to wait out, so no last-seen time either.
                        steer_points = (resupply_points if resupply_search
                                        else priority_points if priority_search
                                        else icon_points)
                        search_seen_ts = None if resupply_search else last_seen_ts
                        search_seen_err = None if resupply_search else last_visible_err
                        if (steer_points is not None and not resupply_control
                                and not priority_control):
                            try:
                                icon_state = self._icon_rung(
                                    frame, steer_points, visible=control_visible,
                                    yielding=yielding, last_seen_ts=search_seen_ts,
                                    last_err=search_seen_err,
                                    # The priority pins were found above.
                                    find=(find_resupply_ring_icons if resupply_search
                                          else (lambda _frame, _cfg, _pins=priority_pins: _pins)
                                          if priority_search else None))
                            except Exception:
                                if not icon_error_logged:
                                    logger.exception("Controller: icon shadow tick failed")
                                    icon_error_logged = True
                        # HLDD 015 step 2a: with an icon on the ring or the points
                        # active, the wings stay level instead of the fixed left
                        # roll (a bank without a pull does not turn, ADR 101).
                        # Nothing new is pressed; `wait` and `blind` keep
                        # roll_on_miss exactly as before.
                        wings_level = (icon_state is not None
                                       and (self._icon_cfg.wings_level
                                            or self._icon_cfg.actuate_pitch)
                                       and icon_state["rung"] in ("icon", "hold"))
                        # Dive guard, every steering tick: a target below the
                        # nose (err_y > 0) is not followed nose-down when low or
                        # when the ground is close (pitch goes neutral instead),
                        # and a steep descent is pulled toward level. Decided
                        # before the roll so the icon law below knows it.
                        guard = None if yielding else self._pursuit_dive_guard(
                            target_visible=control_visible)
                        # The icon law's move, decided once for roll and pitch.
                        # A refused push turns toward the icon instead of flying
                        # straight (2026-09-27, IconPoints.intent).
                        icon_withheld = "-"
                        icon_intent = ("none", ())
                        hud_steering_target = None
                        hud_steering_label = None
                        hud_steering_stale = False
                        if icon_state is not None and icon_state["rung"] == "icon":
                            if steer_points.intent()[0] == "down":
                                icon_withheld = self._icon_down_withheld(guard)
                            icon_intent = steer_points.intent(
                                down_allowed=icon_withheld == "-")
                        # ADR 171: in the descent the turn is a bank alone, and the pitch
                        # stays the descent's. Any pull zoomed the J-20: held, -20 to +51
                        # deg in 5 s; 3 s of it from -22 deg, the nose on to
                        # +68 and 5,396 to 7,067 m. A bank alone turned it at
                        # about 20 deg/s with the path level.
                        if descent_action is not None and icon_intent[0] == "turn":
                            icon_intent = ("bank", tuple(k for k in icon_intent[1]
                                                         if k.startswith("ROLL_")))
                        # The climb-out after a rearm owns both axes until it ends.
                        climbing_out = False
                        if rearm_climb_until:
                            if time.time() < rearm_climb_until:
                                climbing_out = not yielding
                            else:
                                rearm_climb_until = 0.0
                                self.release_pitch_hold(why="rearm climb-out over")
                        # The afterburner is held with the nose-up and let go with it,
                        # or the airbrake in a steep or fast dive (ADR 159).
                        self._rearm_climb_throttle(climbing_out)
                        # ADR 171: not before the climb-out is over. The resupply
                        # point sits near terrain, and that nose-up is what pulls
                        # the aircraft away from it (operator, 2026-10-02).
                        if handback_due and not rearm_climb_until:
                            handback = True
                            end_reason = "rearmed"
                            break
                        # Code Review 019 cycles 9 and 13: the airbrake while an
                        # objective's marker has the steering; none in a climb-out
                        # or recovery.
                        brake_goal = None
                        self._turn_burn_wanted = False
                        if not yielding and not rearm_climb_until:
                            if resupply_control:
                                brake_goal = "resupply"
                            elif priority_control:
                                brake_goal = ("crown" if priority_kind == "priority_target"
                                              else "control point")
                            else:
                                # Cycle 27: a fast dive with no objective steering,
                                # the chase included. ADR 179 rev 3: the chase
                                # closing fast on a near target first. The dive
                                # goal is set in any dive of -10 deg under 3 km,
                                # braking or not, and cut the closing brake at
                                # 726 KPH (live 04:37:29); both hold the same key.
                                # Operator, 2026-11-21: the turn brake before the
                                # closing brake; both hold the same key.
                                turn_goal = self._turn_brake_goal(
                                    control_visible, err, err_y, picture_ts)
                                brake_goal = (turn_goal
                                              or self._closing_brake_goal(control_visible)
                                              or self._dive_brake_goal())
                        self._approach_brake_tick(brake_goal)
                        self._turn_burner(self._turn_burn_wanted)
                        # Code Review 019 step 3e: the planner's aim in place of the
                        # marker while it detours or escapes (when steering is on).
                        resupply_aim, resupply_plan = (None, None)
                        if resupply_control and resupply_marker is not None:
                            resupply_aim, resupply_plan = self._planned_aim(
                                "resupply", resupply_marker, picture_ts, path_perception)
                        search_climbing = False
                        # ADR 205: on the follow arm the golden-path follower has the roll in
                        # place of the run's own (the marker in view, or the search for it).
                        # What outranks that steering outranks it too; the pitch stays the run's.
                        # ADR 206 D4: also while the run seeks with nothing on screen to steer
                        # at: no marker, no target (a target in view keeps the chase, ADR 181)
                        # and no marked objective. On the trial's follow arm to 2026-12-01 the
                        # follower was locked out on 66 such ticks in 8 stretches it never
                        # steered, and on 88 more inside stretches it did.
                        follow_unseen = (self._golden_follow_unseen and resupply_seeking
                                         and not bool(visible) and not priority_control)
                        follow_cmd = (self._golden_follow_fresh()
                                      if (resupply_control or resupply_search or follow_unseen)
                                      and not yielding and not steering_held
                                      and not climbing_out else None)
                        # ADR 206 D8: the ring return flies only while no marker is on screen;
                        # a marker being flown at (the resupply's or a marked objective's) has
                        # the steering (Anomaly 017).
                        follow_kind = (None if follow_cmd is None
                                       else "ring" if len(follow_cmd) > 6 and follow_cmd[6]
                                       else "path")
                        if follow_kind == "ring" and (resupply_control or priority_control):
                            follow_cmd = follow_kind = None
                        if follow_has_roll and follow_kind != follow_roll_kind:
                            follow_has_roll = False
                            logger.info("Controller: pursue_and_engage — %s let go of the roll (%s)",
                                        *_FOLLOW_ROLL_WHO[follow_roll_kind])
                        # ADR 228: one choice of rung for both axes (pursuit_goal.goal).
                        roll_in = GoalInputs(
                            climbing_out=bool(climbing_out), follow=follow_cmd is not None,
                            resupply=bool(resupply_control), priority=bool(priority_control),
                            target=bool(control_visible) and err is not None,
                            yielding=bool(yielding), steering_held=bool(steering_held),
                            sustained=bool(self._sustained_hold_enabled))
                        roll_goal = _pursuit_goal("roll", roll_in)
                        _emote_tick(self, roll_goal, resupply_marker, priority_marker)   # ADR 245
                        if roll_goal == "climb_out":
                            self.release_roll_hold(why="rearm climb-out")
                        elif roll_goal == "follow":
                            if not follow_has_roll:
                                follow_has_roll = True
                                follow_roll_kind = follow_kind
                                who, adr = _FOLLOW_ROLL_WHO[follow_kind]
                                logger.info("Controller: pursue_and_engage — %s has the roll (%s)",
                                            who, adr)
                                self.release_roll_hold(why=f"{who} ({adr})")
                            if follow_cmd[0] != follow_applied_seq:
                                follow_applied_seq = follow_cmd[0]
                                if follow_cmd[2] is not None:
                                    self.orient_nose_to_target(
                                        follow_cmd[2], cooldown_sec=0.0, ignore_cancel=True,
                                        **self._golden_follow_tap)
                        elif roll_goal == "resupply":
                            hud_steering_target = resupply_aim
                            hud_steering_label = ("RESUPPLYING" if resupply_plan is None
                                                  else "RESUPPLYING via " + resupply_plan.label)
                            hud_steering_stale = resupply_marker_stale
                            if self._approach_brake_held:
                                hud_steering_label += " + AIRBRAKE"
                            error_x = ((resupply_aim[0] - frame.shape[1] / 2)
                                       / (frame.shape[1] / 2))
                            self.orient_nose_to_target(
                                error_x, deadband=self._resupply_deadband,
                                ignore_cancel=True,
                                sustained_hold=self._sustained_hold_enabled,
                                seen_at=picture_ts)
                        elif roll_goal == "priority":
                            hud_steering_target = (priority_marker.x, priority_marker.y)
                            hud_steering_label = priority_hud
                            hud_steering_stale = priority_marker_stale
                            if self._approach_brake_held:
                                hud_steering_label += " + AIRBRAKE"
                            error_x = ((priority_marker.x - frame.shape[1] / 2)
                                       / (frame.shape[1] / 2))
                            self.orient_nose_to_target(
                                error_x, ignore_cancel=True,
                                sustained_hold=self._sustained_hold_enabled,
                                seen_at=picture_ts)
                        elif roll_goal == "target":
                            last_seen_ts = time.time()
                            last_visible_err = err
                            self._search_climb_reached = False
                            if not yielding:
                                self.orient_nose_to_target(
                                    err, ignore_cancel=True,
                                    sustained_hold=self._sustained_hold_enabled,
                                    seen_at=picture_ts)
                        elif roll_goal == "search":
                            if wings_level:
                                # Step 3: the law's roll ("turn", or "up" with a
                                # side) when actuate_turn is on; otherwise, and for
                                # "down" or the hold rung, the wings stay level.
                                icon_roll = None
                                if self._icon_cfg.actuate_turn and icon_state["rung"] == "icon":
                                    _keys = icon_intent[1]
                                    if "ROLL_LEFT" in _keys:
                                        icon_roll = "left"
                                    elif "ROLL_RIGHT" in _keys:
                                        icon_roll = "right"
                                # Operator, 2026-09-26 (cycle 5): in a fast dive the
                                # turn keeps pulling with the wings level, so the pull
                                # points up; the bank resumes once the descent eases.
                                if icon_roll is not None and self._icon_fast_descent():
                                    icon_roll = None
                                    icon_state["dive_level"] = True
                                icon_state["roll"] = icon_roll
                                self.hold_roll_for_icon(
                                    icon_roll, "icon %s: %s" % (
                                        icon_state["rung"],
                                        "bank %s (HLDD 015 step 3)" % icon_roll if icon_roll
                                        else "wings level (HLDD 015 step 2a)"))
                            elif descent_action is not None:
                                # ADR 171: with nothing to steer at, wings level: the
                                # search roll under a pushed nose is a spiral.
                                self.release_roll_hold(why="descent")
                            elif (not resupply_search
                                  and self._search_climb_active(search_seen_ts, search_seen_err)):
                                search_climbing = True
                                self.release_roll_hold(why="search climb")
                            else:
                                self.roll_on_miss(
                                    search_seen_ts, self._pursuit_search_resume_delay_s,
                                    search_seen_err, self._pursuit_search_resume_centre_err,
                                    self._pursuit_search_resume_centre_delay_s,
                                    side=_last_known_side(
                                        search_seen_ts, search_seen_err, steer_points))
                        self._search_climbing = search_climbing
                        golden_pitch = (self._golden_follow_pitch(follow_cmd, guard)
                                        if follow_has_roll and not climbing_out else None)
                        pitch_in = roll_in._replace(
                            follow=golden_pitch is not None,
                            target=bool(control_visible) and err_y is not None)
                        pitch_goal = _pursuit_goal("pitch", pitch_in)
                        goal_record.note(roll_in, roll_goal, pitch_in, pitch_goal)
                        if pitch_goal == "climb_out":
                            self.hold_pitch_for_icon("up", "rearm climb-out")
                        elif pitch_goal == "follow":
                            # ADR 206 D3: the path's altitude has the pitch with the roll.
                            self.release_pitch_hold(why="golden path altitude (ADR 206)")
                            if golden_pitch == "down":
                                self.nose_down(hold_seconds=self._golden_alt_pulse_s,
                                               block=False, ignore_cancel=True)
                            elif golden_pitch == "up":
                                self.nose_up(hold_seconds=self._golden_alt_pulse_s,
                                             block=False, ignore_cancel=True)
                        elif pitch_goal == "resupply":
                            error_y = ((resupply_aim[1] - frame.shape[0] / 2)
                                       / (frame.shape[0] / 2))
                            if error_y > 0 and guard:
                                self.release_pitch_hold(
                                    why="dive guard resupply err_y=%+.3f" % error_y)
                            else:
                                self.orient_pitch_to_target(
                                    error_y, deadband=self._resupply_deadband,
                                    ignore_cancel=True,
                                    sustained_hold=self._sustained_hold_enabled,
                                    seen_at=picture_ts, down_allowed=not guard)
                        elif pitch_goal == "priority":
                            error_y = ((priority_marker.y - frame.shape[0] / 2)
                                       / (frame.shape[0] / 2))
                            if error_y > 0 and guard:
                                self.release_pitch_hold(
                                    why="dive guard priority target err_y=%+.3f" % error_y)
                            else:
                                self.orient_pitch_to_target(
                                    error_y, ignore_cancel=True,
                                    sustained_hold=self._sustained_hold_enabled,
                                    seen_at=picture_ts, down_allowed=not guard)
                        elif pitch_goal == "target":
                            if not yielding:
                                if err_y > 0 and guard:
                                    self.release_pitch_hold(
                                        why="dive guard err_y=%+.3f" % err_y)
                                else:
                                    self.orient_pitch_to_target(
                                        err_y, ignore_cancel=True,
                                        sustained_hold=self._sustained_hold_enabled,
                                        seen_at=picture_ts, down_allowed=not guard)
                        elif pitch_goal == "search":
                            # ADR 171: the descent has the pitch, except while the icon
                            # law turns: a bank without its pull does not turn.
                            icon_turning = (wings_level and self._icon_cfg.actuate_turn
                                            and icon_intent[0] == "turn")
                            if descent_action is not None and not icon_turning:
                                self.release_pitch_hold(why="descent")
                                pulse_s = (self._ring_descent_pulse_s if ring_descending
                                           else self._j20_descent_pulse_s)
                                if descent_action == "down" and not guard:
                                    self.nose_down(hold_seconds=pulse_s,
                                                   block=False, ignore_cancel=True)
                                elif descent_action == "up":
                                    self.nose_up(hold_seconds=pulse_s,
                                                 block=False, ignore_cancel=True)
                            elif wings_level and self._icon_cfg.actuate_pitch:
                                # HLDD 015 step 2b: the icon's points own pitch on
                                # the icon and hold rungs, and the look-down taps
                                # stop there. "down" is withheld by the guard or
                                # the angle rule; "turn" stays in shadow.
                                intent = icon_intent[0]
                                withheld = icon_withheld
                                icon_state["withheld"] = withheld
                                why = "icon %s%s" % (
                                    intent, "" if withheld == "-" else ", withheld: " + withheld)
                                # Held, never tapped: the flight keys only act
                                # when held (operator, 2026-09-26).
                                desired = {"down": "down", "up": "up"}.get(intent)
                                if intent == "turn" and self._icon_cfg.actuate_turn:
                                    desired = "up"      # bank and pull (step 3)
                                if desired == "down" and withheld != "-":
                                    desired = None
                                self.hold_pitch_for_icon(desired, why)
                                icon_state["pitch"] = desired or "-"
                            elif search_climbing:
                                # Held, never tapped (above), and only below the
                                # climb angle: a held key overshoots on the angle
                                # reading's lag, and no reading means no hold.
                                angle = self._telemetry_path_angle_deg()
                                self.hold_pitch_for_icon(
                                    "up" if angle is not None
                                    and angle < self._search_climb_max_deg else None,
                                    "search climb angle %s" % (
                                        "n/a" if angle is None else "%+.0f" % angle))
                            else:
                                self.release_pitch_hold(why="no target")
                                # Step 2a keeps the look-down taps where the search
                                # roll would have run them, so only the roll changes.
                                if guard is None and (self._roll_hold_reason == "search"
                                                      or wings_level):
                                    self._search_look_down()
                        self._pursuit_gun_tick(control_visible, err, err_y)
                        self._pursuit_rocket_tick(control_visible)
                        self._pursuit_ability_tick()
                        # ADR 176 (shadow): what the map says about the command just held.
                        self._steer_guard_shadow()
                        if icon_state is not None:
                            try:
                                act = "level" if wings_level else "-"
                                if icon_state.get("dive_level"):
                                    act = "divelevel"
                                if icon_state.get("roll"):
                                    act = "bank" + icon_state["roll"]
                                if icon_state.get("pitch") not in (None, "-"):
                                    act += "+" + icon_state["pitch"]
                                self._icon_report(steer_points, tally, icon_state, guard, act)
                            except Exception:
                                if not icon_error_logged:
                                    logger.exception("Controller: icon shadow tick failed")
                                    icon_error_logged = True
                        if guard:
                            self._dive_guard_pullout()
                        # Code Review 019 step 3a: this picture goes to the terrain
                        # perception's worker, which draws the HUD under the picture
                        # its view came from, with this cycle's steering on it.
                        # Shadow: nothing steers on it, and its failure must not
                        # cost the cycle.
                        # Only while health is being read: the state lags the screen,
                        # and on 2026-10-15 the view was taken of the round-end
                        # MVP card (the main tick's detectors had this gate already).
                        path_health = True
                        if path_perception is not None and self._analyzer is not None:
                            try:
                                path_health = bool(self._analyzer.game_battle_alive)
                            except Exception:
                                path_health = True
                        if path_perception is not None and not path_health:
                            path_perception.skip_no_health()
                        elif path_perception is not None:
                            try:
                                path_perception.submit(
                                    frame, picture_ts,
                                    self._path_view_renderer(
                                        obs, last_health, last_ammo, last_flares,
                                        hud_steering_target, hud_steering_label,
                                        hud_steering_stale, path_render),
                                    goal=_path_goal(
                                        resupply_marker if resupply_control else None,
                                        (priority_marker if priority_control else None),
                                        priority_kind, obs if control_visible else None),
                                    own=self._path_own_state())
                            except Exception:
                                if not path_error_logged:
                                    logger.exception("Controller: pursuit terrain view failed")
                                    path_error_logged = True
                        # Cycle 11: the depth view takes the same pictures (shadow).
                        if self._depth_perception is not None and path_health:
                            try:
                                self._depth_perception.submit(frame, picture_ts)
                            except Exception as exc:
                                log_suppressed(logger, "depth_view_submit", exc)
                        # CR-018-01: ammo, weapon switch, fire and HUD run on their own
                        # ~0.3 s cadence (the old loop period); only steering runs faster.
                        if time.time() < next_engage_ts:
                            continue
                        next_engage_ts = time.time() + self._pursuit_engage_interval_s
                        ammo = None
                        ammo_read_seq = None
                        flares = None
                        health = None
                        if self._analyzer is not None:
                            try:
                                ammo = self._analyzer.get_ammo_missiles()
                            except Exception:
                                ammo = None
                            # After the count, so a read landing between the two
                            # calls recounts the old value, never the new one.
                            try:
                                ammo_read_seq = self._analyzer.get_ammo_missiles_read_seq()
                            except Exception:
                                ammo_read_seq = None
                            if not isinstance(ammo_read_seq, int):
                                ammo_read_seq = None
                            try:
                                flares = self._analyzer.get_ammo_flares()
                            except Exception:
                                flares = None
                            try:
                                health = self._analyzer.get_health()
                            except Exception:
                                health = None
                        tally.scan(visible, ammo)
                        priority_ammo_reading = ammo
                        priority_rack_id = rack_id
                        # Every rack that goes from a count to zero presses
                        # SWITCH_WEAPON (operator, 2026-10-05). Only a run of
                        # consecutive 0 reads counts — SWITCH_WEAPON is a
                        # toggle, so one misread 0 would swap away a rack that
                        # still has missiles. None (unreadable) leaves the run
                        # as it is, matching the fail-open fire rule below. A
                        # rack that has shown no count since it was selected
                        # presses nothing: the stale 0 the HUD holds after a
                        # switch, and two empty racks, are not "a number to
                        # zero", so the toggle cannot ping-pong. ADR 246: a far
                        # target on a short-range weapon presses it too.
                        if ammo is not None and ammo > 0:
                            rack_loaded = True
                            zero_reads = 0
                        elif ammo == 0 and rack_loaded:
                            zero_reads += 1
                        emptied = rack_loaded and zero_reads >= self._pursuit_empty_confirm_reads
                        far = self._weapon_range.tick(self, start, rack_id, ammo,
                                                      missile_priority, emptied)
                        if emptied or far:
                            logger.info(
                                "Controller: pursue_and_engage — %s, switching to the %s",
                                far or "selected weapon empty (%d consecutive zero reads)"
                                % zero_reads, "primary" if rack_id == 1 else "secondary")
                            self.switch_weapon(
                                hold_seconds=0.1, block=True, ignore_cancel=True)
                            # The tally needs three OCR reads to confirm a
                            # count and this switch takes about a second, so
                            # the rack's last missiles are credited here.
                            if emptied:
                                missile_priority = missile_urgency.rack_emptied(rack_id)
                            rack_id = 1 - rack_id
                            # The flag says which rack AMMO_MISSILE reads.
                            self._eject_weapon_switched = rack_id == 1
                            rack_loaded = False
                            zero_reads = 0
                            switched_at = time.time()
                            switched_here = True
                            # The count just read is the old rack's; the HUD needs a
                            # moment to show the new one, so it is not acted on.
                            ammo = None
                        terminal_zero = False
                        if ammo == 0 and not rack_loaded:
                            grace_from = switched_at if switched_at is not None else start
                            terminal_zero = (
                                time.time() - grace_from >= self._pursuit_ammo_grace_s)
                        if self._resupply_priority_enabled and ammo == 0:
                            logger.debug(
                                "RESUPPLY AMMO: rack=%s switch_pending=%s "
                                "terminal_zero=%s grace=%.1fs",
                                rack_id, rack_loaded, terminal_zero,
                                self._pursuit_ammo_grace_s)
                        was_empty = missile_priority.empty
                        priority_ammo = priority_ammo_reading
                        post_switch_grace = (
                            switched_at is not None
                            and priority_rack_id == rack_id
                            and time.time() - switched_at < self._pursuit_ammo_grace_s)
                        if post_switch_grace and priority_ammo == 0:
                            priority_ammo = None
                        missile_priority = missile_urgency.observe(
                            priority_ammo, priority_rack_id,
                            terminal_zero=(terminal_zero and priority_rack_id == rack_id),
                            resupply_seeking=resupply_seeking,
                            read_id=ammo_read_seq)
                        if missile_priority.rearmed:
                            logger.info(
                                "RESUPPLY: confirmed ammo=%s; urgency reset, "
                                "resuming target pursuit",
                                ammo)
                            resupply_seeking = False
                            resupply_marker_memory.clear()
                            with self._objective_tally_lock:
                                self._objective_tally.note_rearm(time.time())
                            for _points in (icon_points, resupply_points):
                                if _points is not None:
                                    _points.reset()
                            if j20_cycle:
                                logger.info("RESUPPLY: rearmed, the mission takes the "
                                            "aircraft back after the climb-out (ADR 171)")
                                handback_due = True
                        # The climb-out starts on the first read that shows the
                        # rearm, not on the confirmation three reads later, and
                        # presses at once instead of on the next steering tick
                        # (operator, 2026-10-13: "immediate nose up with full
                        # afterburner for 3 seconds after resupply"). Measured
                        # over 52 rearms: the confirmation came a median 4.6 s
                        # after the marker was last seen, the first count above
                        # zero 1.5 s after it, and in 70 spells with every rack
                        # empty no such count went back to zero. One climb-out
                        # per rearm: the confirmation does not start a second.
                        rearm_sign = missile_priority.rearm_seen or missile_priority.rearmed
                        if (rearm_sign and not rearm_climb_signed
                                and self._resupply_priority_actuate
                                and self._resupply_rearm_climb_s > 0):
                            since_start = time.time() - rearm_climb_started
                            if since_start < self._REARM_CLIMB_ONCE_S:
                                # The pass started it; this line is the lead it had.
                                logger.info(
                                    "RESUPPLY: count %s read %.1fs after the climb-out "
                                    "started at the pass", priority_ammo, since_start)
                            else:
                                rearm_climb_until = self._start_rearm_climb_out(
                                    "rearm confirmed" if missile_priority.rearmed
                                    else "count %s read, not confirmed yet" % priority_ammo,
                                    yielding)
                                rearm_climb_started = time.time()
                        rearm_climb_signed = rearm_sign
                        if missile_priority.empty and not was_empty:
                            logger.info(
                                "RESUPPLY: missiles exhausted; maximum urgency reached%s",
                                "; searching for resupply, targets ignored until rearm"
                                if self._resupply_priority_actuate else "")
                            # The search climb may have taken it back up.
                            if (j20_cycle and descent is None
                                    and self._resupply_priority_actuate):
                                descent = self._start_descent()
                        self._resupply_run_active = bool(resupply_seeking or missile_priority.empty)
                        if (self._resupply_priority_enabled
                                and (missile_priority.missiles_spent > 0
                                     or missile_priority.empty)):
                            marker_text = ("-" if resupply_marker is None else
                                           "(%.0f,%.0f)" % (resupply_marker.x,
                                                             resupply_marker.y))
                            logger.debug(
                                "RESUPPLY: spent=%d empty=%s marker=%s weight=%.1f "
                                "opponent=%.1f proposed=%s seeking=%s mode=%s "
                                "marker_stale=%s target_nearer=%s search=%s pin=%s size=%s",
                                missile_priority.missiles_spent,
                                missile_priority.empty, marker_text,
                                missile_priority.missiles_spent * self._icon_cfg.points_scale,
                                enemy_strength, resupply_proposed, resupply_seeking,
                                "actuate" if self._resupply_priority_actuate else "shadow",
                                resupply_marker_stale, target_nearer, resupply_search,
                                "-" if not resupply_search or icon_state is None
                                or icon_state.get("icon") is None
                                else "%.0f" % icon_state["icon"].angle_deg,
                                _fmt_marker_size(detected_resupply_marker))
                        if priority_marker is not None or priority_pins or priority_search:
                            # Also when a nearer target keeps the steering.
                            logger.debug(
                                "%s: marker=%s stale=%s pin=%s proposed=%s "
                                "control=%s search=%s mode=%s size=%s", priority_tag,
                                "-" if priority_marker is None else "(%.0f,%.0f)" % (
                                    priority_marker.x, priority_marker.y),
                                priority_marker_stale,
                                "-" if not priority_pins
                                else "%+.0f" % priority_pins[0].angle_deg,
                                priority_proposed, priority_control, priority_search,
                                "actuate" if priority_actuate else "shadow",
                                _fmt_marker_size(priority_detected))
                        if terminal_zero and not self._resupply_priority_actuate:
                                logger.info(
                                    "Controller: pursue_and_engage — ammo exhausted, "
                                    "falling through to eject_and_dive")
                                fall_through = True
                                end_reason = "ammo"
                                break
                        # Fail open on an unreadable count, matching ADR 136
                        # D1 step 4's own reasoning for the heatdive loop.
                        # ADR 180: the tap itself stands aside for a weapon
                        # that is held on its lead (fire_active_weapon).
                        if ((ammo is None or ammo > 0)
                                and not (self._resupply_priority_actuate
                                         and missile_priority.empty)):
                            self.fire_active_weapon(hold_seconds=0.1, block=False, ignore_cancel=True)
                        # Design 021: a missile left the rail when the count fell.
                        # The 'f' key is pressed about once a second whether or not
                        # one launches (990 presses in the first 4 minutes live),
                        # so the press would mark nearly every gun burst mixed.
                        if (self._gun_damage is not None and ammo is not None
                                and last_ammo is not None and ammo < last_ammo):
                            self._gun_damage.missile_fired()
                        last_health, last_ammo, last_flares = health, ammo, flares
                        # With the pursuit's own view the HUD is drawn above, from the
                        # picture the view was taken on. This render is the fallback
                        # for when no new picture has come for 2 s.
                        if self._hud_renderer is not None and (
                                path_perception is None
                                or time.monotonic() - path_render["ts"] > 2.0):
                            self._hud_renderer.maybe_render(
                                frame, obs, "PURSUIT_MODE", health, ammo, flares,
                                steering_target=hud_steering_target,
                                steering_label=hud_steering_label,
                                steering_stale=hud_steering_stale)
                    except Exception:
                        logger.exception("Controller: pursue_and_engage loop cycle failed")
            finally:
                # HLDD 005 Sustained-Hold Actuation (2026-09-23): loop exit,
                # for any reason, must release both axes — no-op when
                # sustained_hold was never enabled. Before the fall_through
                # branch below: eject_and_dive owns the airframe from here
                # if this pursuit is handing off to it, and must not inherit
                # a roll/pitch key this loop was holding.
                self.release_tracking_holds(why="pursuit loop exit")
                self._resupply_run_active = False
                self._golden_follow_cmd = None
                self._descent_flying = False
                self._approach_brake_off("pursuit loop exit")
                self._turn_burner(False, why="pursuit loop exit")
                # A marker in view when the pursuit ends was not flown through.
                with self._objective_tally_lock:
                    self._objective_tally.drop_approaches()
                if self._path_perception is not None:
                    try:
                        self._path_perception.stop()
                        _path_line = self._path_perception.end()
                        if _path_line:
                            logger.info(_path_line)
                    except Exception as exc:
                        log_suppressed(logger, "clear_path_summary", exc)
                if self._depth_perception is not None:
                    try:
                        _depth_line = self._depth_perception.end()
                        if _depth_line:
                            logger.info(_depth_line)
                    except Exception as exc:
                        log_suppressed(logger, "depth_view_summary", exc)
                if self._rocket_holds:
                    logger.info("ROCKETS: %d hold(s) of `f` on the lead diamond, %.1fs "
                                "held, this session (ADR 180)", self._rocket_holds,
                                self._rocket_held_s)
                if tally is not None:
                    tally.gun_s = self._gun_fired_s
                    logger.info(tally.line(
                        "PURSUIT",
                        end_reason if fall_through or handback or no_hud_stop
                        else "external:%s" % (self._eject_stop_reason or "unknown"),
                        switched_here))
                self._pursuing.clear()
                # CR-019-02: a respawn, takeover or shutdown that stopped the
                # loop after it broke for ammo or the cap wins over the dive.
                if fall_through and self._eject_stop.is_set():
                    logger.info(
                        "Controller: pursue_and_engage — %s arrived as the pursuit "
                        "ended; not handing off to eject_and_dive",
                        self._eject_stop_reason or "external stop")
                    fall_through = False
                if handback and self._eject_stop.is_set():
                    logger.info(
                        "Controller: pursue_and_engage — %s arrived as the pursuit "
                        "ended; not handing back to the mission",
                        self._eject_stop_reason or "external stop")
                    handback = False
                if fall_through:
                    # weapon_already_switched: both fall-through reasons
                    # (ammo exhausted, max duration) happen only after the
                    # switch_weapon() call above already ran for this
                    # encounter — see eject_and_dive's own docstring for why
                    # this must not press the key a second time. Not so when
                    # the switch was deferred: a max-duration fall-through can
                    # land while the original weapon is still selected. It used
                    # to hand eject_and_dive `False` there, so the dive pressed
                    # SWITCH_WEAPON with the primary still loaded (operator,
                    # 2026-09-24, 'v' screenshot: 6/6 primary untouched,
                    # R-74 secondary selected; five such presses in that log).
                    # Now the dive is told the switch is still deferred, and its
                    # heatdive loop makes it once the weapon is empty.
                    # `switched_here` too: a pursuit that switched twice ends on
                    # the primary with the flag down, and its switching is done.
                    _switched = self._eject_weapon_switched or switched_here
                    self.eject_and_dive(
                        on_complete=on_complete,
                        weapon_already_switched=(_switched if defer_switch_until_empty else True),
                        defer_switch_until_empty=(defer_switch_until_empty and not _switched))
                else:
                    if handback:
                        logger.info("Controller: pursue_and_engage — rearmed, handing "
                                    "the aircraft back to the mission (ADR 171)")
                    elif no_hud_stop:
                        logger.info("Controller: pursue_and_engage — ended with no HUD "
                                    "(ADR 200)")
                    else:
                        logger.info(
                            "Controller: pursue_and_engage — stopped externally "
                            "(reason=%s)", self._eject_stop_reason or "unknown")
                    if on_complete is not None:
                        try:
                            on_complete()
                        except Exception:
                            logger.exception(
                                "Controller: pursue_and_engage on_complete callback failed")
                    # After on_complete: the tree's climb and the mission's loops
                    # both need GAME_BATTLE.
                    if handback:
                        self._resume_after_rearm()

        self._pursuing_thread = threading.Thread(target=_run, daemon=True)
        self._pursuing_thread.start()

    def start_search_and_destroy_loop(self):
        """Start background padlock + weapon-fire loops.

        Loops stop when either _sdl_stop is set (explicit stop) or
        _mission_cancel is set (any cancellation signal), whichever comes first.
        """
        # ADR 118: serialised against stop_search_and_destroy_loop. Timeout
        # rather than a bare `with`, per the main-loop lock rule — this is
        # called from mission threads and from the tick path.
        if not self._sdl_lifecycle_lock.acquire(timeout=self._sdl_lifecycle_timeout_s):
            logger.warning("Controller: search_and_destroy_loop start — lifecycle "
                           "lock busy, skipping start")
            return
        try:
            self._start_search_and_destroy_locked()
        finally:
            if self._sdl_lifecycle_lock.locked():
                self._sdl_lifecycle_lock.release()

    def _start_search_and_destroy_locked(self):
        """The body of the start, with the lifecycle lock already held."""
        padlock_alive = (self._sdl_padlock_thread is not None
                         and self._sdl_padlock_thread.is_alive())
        weapon_alive = (self._sdl_weapon_thread is not None
                        and self._sdl_weapon_thread.is_alive())
        if self._sdl_stop is not None and not self._sdl_stop.is_set() and (padlock_alive or weapon_alive):
            logger.debug("Controller: search_and_destroy_loop already running")
            return

        self._sdl_stop = threading.Event()
        stop = self._sdl_stop

        def _padlock_loop():
            logger.info("Controller: search_and_destroy padlock loop started")
            try:
                while not stop.is_set() and not self._mission_cancel.is_set():
                    if time.time() >= self._padlock_cooldown_until:
                        self.padlock_camera(hold_seconds=0.1, block=True)
                    for _ in range(60):  # 6 s interruptible
                        if stop.wait(timeout=0.1) or self._mission_cancel.is_set():
                            break
            finally:
                logger.info("Controller: search_and_destroy padlock loop stopped")

        def _weapon_loop():
            logger.info("Controller: search_and_destroy weapon loop started")
            try:
                while not stop.is_set() and not self._mission_cancel.is_set():
                    should_fire = True
                    if self._target_painting_mode and self._analyzer is not None:
                        # CR-018-15: the public read, which takes the same lock
                        # (1.0 s timeout, None on timeout). A timeout still fires,
                        # as the private read here did.
                        missiles = self._analyzer.get_ammo_missiles()
                        if missiles == 1 and self._analyzer.game_state != GameState.GAME_BATTLE_MANUAL:
                            logger.debug("Controller: target_painting suppressing fire (ammo_missiles=1)")
                            should_fire = False
                    if should_fire:
                        self.fire_active_weapon(hold_seconds=0.1, block=True)
                    steps = max(1, int(self._weapon_loop_interval / 0.1))
                    for _ in range(steps):
                        if stop.wait(timeout=0.1) or self._mission_cancel.is_set():
                            break
            finally:
                logger.info("Controller: search_and_destroy weapon loop stopped")

        self._sdl_padlock_thread = threading.Thread(target=_padlock_loop, daemon=True)
        self._sdl_weapon_thread = threading.Thread(target=_weapon_loop, daemon=True)
        self._sdl_padlock_thread.start()
        self._sdl_weapon_thread.start()
        logger.info("Controller: search_and_destroy_loop started")

    def stop_search_and_destroy_loop(self):
        """Stop the search-and-destroy padlock + weapon-fire loops.

        ADR 118: serialised against the start, and each join is guarded by
        `is_alive()`. Measured 2026-09-05 — a stop landed between the
        start's thread ASSIGNMENT and its `.start()`, so the join raised
        `RuntimeError: cannot join thread before it is started` and took
        mission_j20 down with it.
        """
        if not self._sdl_lifecycle_lock.acquire(timeout=self._sdl_lifecycle_timeout_s):
            logger.warning("Controller: search_and_destroy_loop stop — lifecycle "
                           "lock busy, leaving the loops running")
            return
        try:
            if self._sdl_stop is None or self._sdl_stop.is_set():
                logger.debug("Controller: search_and_destroy_loop not running")
                return
            self._sdl_stop.set()
            for name in ("_sdl_padlock_thread", "_sdl_weapon_thread"):
                t = getattr(self, name)
                # is_alive() is False both for a finished thread and for one
                # that was never started, and join() is only valid for the
                # former — so ask before joining rather than after.
                if t is not None and t.is_alive():
                    t.join(timeout=1.0)
                setattr(self, name, None)
            logger.info("Controller: search_and_destroy_loop stopped")
        finally:
            if self._sdl_lifecycle_lock.locked():
                self._sdl_lifecycle_lock.release()

    def start_boresight_engage_loop(self):
        """Start the boresight-engage weapon-fire loop (ADR 144).

        The other engagement mode beside search_and_destroy: the same
        weapon-fire cadence (mission.weapon_loop_interval) with NO padlock
        loop, so the camera is never toggled and the nose stays the aim point.
        Which mode runs is the mission's choice — mission_j20 starts
        search_and_destroy, mission_acs starts this.

        Independent of search_and_destroy by construction: its own stop event,
        thread and lifecycle lock, no shared state and no call into it. Both
        may be started or stopped in either order without one affecting the
        other. It does not stop a running search_and_destroy loop either — the
        caller that wants "boresight only" simply never starts that one.

        Not carried over from the search_and_destroy weapon loop: the
        target_painting_mode fire suppression. That is J20's painting doctrine
        (hold the last primary missile); this mode fires the loadout it is
        given.

        Loops stop when either _boresight_stop is set (explicit stop) or
        _mission_cancel is set (any cancellation signal), whichever comes first.
        """
        # ADR 118 discipline, as for search_and_destroy: start and stop are
        # serialised, with a timeout because this is called from mission
        # threads and must not wedge one on a busy lock.
        if not self._boresight_lifecycle_lock.acquire(timeout=self._boresight_lifecycle_timeout_s):
            logger.warning("Controller: boresight_engage_loop start — lifecycle "
                           "lock busy, skipping start")
            return
        try:
            self._start_boresight_engage_locked()
        finally:
            if self._boresight_lifecycle_lock.locked():
                self._boresight_lifecycle_lock.release()

    def _start_boresight_engage_locked(self):
        """The body of the start, with the lifecycle lock already held."""
        thread = self._boresight_thread
        if (self._boresight_stop is not None and not self._boresight_stop.is_set()
                and thread is not None and thread.is_alive()):
            logger.debug("Controller: boresight_engage_loop already running")
            return

        self._boresight_stop = threading.Event()
        stop = self._boresight_stop

        def _weapon_loop():
            logger.info("Controller: boresight_engage weapon loop started")
            try:
                while not stop.is_set() and not self._mission_cancel.is_set():
                    self.fire_active_weapon(hold_seconds=0.1, block=True)
                    steps = max(1, int(self._weapon_loop_interval / 0.1))
                    for _ in range(steps):
                        if stop.wait(timeout=0.1) or self._mission_cancel.is_set():
                            break
            finally:
                logger.info("Controller: boresight_engage weapon loop stopped")

        self._boresight_thread = threading.Thread(target=_weapon_loop, daemon=True)
        self._boresight_thread.start()
        logger.info("Controller: boresight_engage_loop started (no padlock)")

    def stop_boresight_engage_loop(self):
        """Stop the boresight-engage weapon-fire loop.

        Serialised against the start, and the join is guarded by `is_alive()`,
        for the reason ADR 118 gives for search_and_destroy: a thread assigned
        but not yet started cannot be joined.
        """
        if not self._boresight_lifecycle_lock.acquire(timeout=self._boresight_lifecycle_timeout_s):
            logger.warning("Controller: boresight_engage_loop stop — lifecycle "
                           "lock busy, leaving the loop running")
            return
        try:
            if self._boresight_stop is None or self._boresight_stop.is_set():
                logger.debug("Controller: boresight_engage_loop not running")
                return
            self._boresight_stop.set()
            t = self._boresight_thread
            if t is not None and t.is_alive():
                t.join(timeout=1.0)
            self._boresight_thread = None
            logger.info("Controller: boresight_engage_loop stopped")
        finally:
            if self._boresight_lifecycle_lock.locked():
                self._boresight_lifecycle_lock.release()

    def disengage_roll_right(self, duration: float = 10.0):
        """Cancel mission maneuvers then hold ROLL_RIGHT_KEY for `duration` seconds.

        search_and_destroy_loop() keeps running during the roll so the aircraft
        continues tracking and firing at any enemy that comes into view.
        Called when no enemy is detected in ENEMY_CLOSE_BY for 30+ seconds.
        """
        # ADR 132: also presses the roll key directly rather than through
        # roll_right(), so it needs its own check.
        if self._turn_blocked("disengage roll"):
            return
        logger.info("\033[93m↩ No enemy for 30s — cancelling mission and rolling right for %.0fs\033[0m", duration)
        self.cancel_mission()
        self._disengage_stop.clear()

        def _run():
            if not keyboard_module:
                logger.error("Controller: keyboard library not available for disengage_roll_right")
                return
            if self._disengage_stop.is_set():
                return
            self.start_search_and_destroy_loop()
            # ROLL_RIGHT is a watched maneuver key: without the programmatic
            # bracket + release grace, its auto-repeats (and the trailing
            # repeats delivered just after release) read as the PLAYER pressing
            # 'l' — and the mission this method restarts at the end gets
            # immediately self-cancelled into manual takeover.
            self._inc_programmatic_key(ROLL_RIGHT_KEY)
            try:
                _press_key(ROLL_RIGHT_KEY, owner="disengage_roll")
                # NOT _interruptible_sleep on _mission_cancel: cancel_mission()
                # above set it, and reacting to it here would abort the roll
                # after milliseconds and leave the aircraft flying straight
                # out of the arena (observed 2026-07-28, an 8 ms
                # "roll"). The roll must outlive the cancel it issued.
                #
                # SAF-001 (2026-09-09): that guard had no manual-takeover
                # awareness at all — this thread held ROLL_RIGHT via the raw
                # _press_key primitive, bypassing _execute_key_press's takeover
                # gate entirely, and start_search_and_destroy_loop() above ran
                # unconditionally. Enter mid-roll left wingman rolling the
                # aircraft and re-arming padlock/weapon fire for up to the
                # full duration while the operator believed they had control.
                # _disengage_stop is dedicated to exactly this — set only by
                # release_for_manual_takeover(), never by a plain mission
                # cancel — so it can interrupt the roll without reintroducing
                # the bug above.
                deadline = time.time() + duration
                while time.time() < deadline:
                    if self._exit_event is not None and self._exit_event.is_set():
                        break
                    if self._disengage_stop.wait(timeout=0.1):
                        break
            finally:
                _release_started = time.time()
                try:
                    _actuator.release(ROLL_RIGHT_KEY, "disengage_roll")
                except Exception:
                    logger.error("Controller: release of %r failed ending disengage roll — %s",
                                 ROLL_RIGHT_KEY, _LATCH_NOTE)
                self._arm_release_grace(ROLL_RIGHT_KEY,
                                        span_s=time.time() - _release_started)
                self._dec_programmatic_key(ROLL_RIGHT_KEY)
                if not self.is_mission_running():
                    self.stop_search_and_destroy_loop()
            logger.info("Controller: disengage_roll_right complete")
            # The cancelled mission thread may still be tearing down — its
            # lock releases a few ms after cancel. Wait for it (bounded), or
            # the not-running check races and the restart is silently skipped,
            # leaving no mission, no loops, and an uncommanded aircraft.
            teardown_deadline = time.time() + 5.0
            while self.is_mission_running() and time.time() < teardown_deadline:
                time.sleep(0.1)
            with self._last_mission_lock:
                last_mission = self._last_mission
            if self._auto_respawn_restart and last_mission and not self.is_mission_running():
                logger.info("Controller: restarting mission after disengage")
                self.restart_last_mission()
            elif self.is_mission_running():
                logger.warning(
                    "Controller: disengage restart skipped — mission still running "
                    "after %.0fs teardown wait", 5.0)

        self._disengage_thread = threading.Thread(target=_run, daemon=True)
        self._disengage_thread.start()

    def is_disengage_running(self) -> bool:
        """True while a disengage_roll_right maneuver thread is alive
        (ADR 024 3.1b — the Disengage leaf's is_running_fn)."""
        thread = self._disengage_thread
        return thread is not None and thread.is_alive()

    def is_ejecting(self) -> bool:
        """True while an eject_and_dive sequence is in progress
        (ADR 024 3.1b — the Eject leaf's is_running_fn)."""
        return self._ejecting.is_set()

    def eject_flight_active(self) -> bool:
        """True while an eject-state strategy is actually flying the airframe:
        the descent (`eject_descent_active`) or a pursuit (`is_pursuing`).

        The Anomaly 003 detector reads this, not `eject_descent_active` alone.
        It ends a recording session when GAME_BATTLE_EJECT has lasted 40 s with
        nothing flying, and a pursuit has no descent, so once the pursuit lost its
        20 s cap (2026-09-24) any pursuit over 40 s would have looked "stuck" and
        ended a `make rd v` session."""
        return self.eject_descent_active() or self.is_pursuing()

    def eject_descent_active(self) -> bool:
        """True only while `_eject_descent_control` is still actively flying
        the dive — False once it has exited for any reason (including the
        passive "holding until respawn" phase) or no eject is in progress.

        Anomaly 003 (2026-09-13 live test): a stuck-detector gated on raw
        `is_ejecting()`/GAME_BATTLE_EJECT dwell false-positived on a
        legitimately long, still-actively-diving eject (ttg=10s, health
        critical, visibly banking in the recorded video) — nothing was
        wrong, the dive just took longer than the detector's threshold.
        `_eject_phase_exit_reason` is set the instant descent control gives
        up for any reason, which is the actual moment nothing is flying the
        aircraft anymore — the correct thing to gate a stuck-detector on,
        not entry into GAME_BATTLE_EJECT itself.
        """
        return self._ejecting.is_set() and not self._eject_phase_exit_reason

    def is_secondary_weapon_active(self) -> bool:
        """True once ADR 136 heatdive has pressed SWITCH_WEAPON this dive.

        AMMO_MISSILE then reads the secondary (heatseeker) rack, not the
        primary one — a caller comparing that reading against "still armed"
        must know it may not mean what it usually means. Cleared by
        `stop_eject_sequence()` (respawn or match end both restore the
        primary loadout in-game), not just by the next dive starting.
        """
        return self._eject_weapon_switched

    def missile_evade_mode(self):
        """Hold AFTERBURNER + ROLL_RIGHT + YAW_LEFT until incoming clears (ADR 070).

        Non-blocking: performs the duplicate check, sets _missile_evading, spawns
        the daemon thread, and returns. Idempotent while the thread is alive — a
        second detection during an active evade extends it via the clear timer
        rather than starting a second thread (d8).

        Termination (d5): incoming absent for _me_clear_s wall-clock seconds AND
        at least _me_min_clear_samples FRESH negative cache updates since the
        last positive — a negative carrying a timestamp already counted is the
        same stale cache entry read twice and is ignored, so a stalled analyzer
        cannot end the evade early. Unconditional release at _me_max_hold_s (d6).
        The mission is NOT cancelled (d7): engage-geometry suppression comes from
        selection priority, and the padlock/weapon loops keep running.

        @relation(FR-006, scope=function)
        """
        if self._missile_evading.is_set():
            logger.debug("Controller: missile_evade_mode already in progress — extending")
            return
        # ADR 070 d11: eject owns the airframe. Selection priority (d1) only
        # stops an evade STARTING when Eject is already selected; this covers
        # the same instant from the Controller side.
        if self._ejecting.is_set():
            logger.info("Controller: missile_evade suppressed — eject in progress")
            return
        # ADR 181: nor while the chase has its target in view.
        if self.pursuit_holds_target():
            self.note_hold_target_withheld("missile evade")
            return
        # ADR 163 D5: nor while a hard-emergency climb flies. A dive emergency
        # ends a flying evade (climb_mode), and the next alert must not take the
        # airframe straight back: the climb's own check would end the climb.
        if self._climbing.is_set() and self._climb_emergency_requested:
            logger.info("Controller: missile_evade suppressed — emergency climb in progress")
            return
        # d8: flag set in the caller's thread, before any concurrency exists,
        # so is_missile_evading() never under-reports after a start.
        self._missile_evading.set()
        self._me_stop_reason = None
        self._me_stop.clear()
        logger.info("\033[95m🌀 MISSILE EVADE — holding %s\033[0m",
                    " + ".join(self._missile_evade_key_labels()))

        def _run():
            try:
                if not self._simulate_os_input and not keyboard_module:
                    logger.error("Controller: keyboard library not available for missile_evade_mode")
                    return
                self._run_missile_evade_hold()
            finally:
                self._missile_evading.clear()

        self._me_thread = threading.Thread(target=_run, daemon=True)
        self._me_thread.start()

    def _missile_evade_keys(self) -> tuple:
        """Keys held for the duration of an evade, in press order (ADR 070 d3/d13).

        NOSE_DOWN joins only under the d13 pitch_down variant. Both it and
        ROLL_RIGHT are watched maneuver keys and get the d4 bracket.
        """
        keys = [AFTERBURNER_KEY, ROLL_RIGHT_KEY, YAW_LEFT]
        if self._me_pitch_down:
            keys.append(NOSE_DOWN_KEY)
        return tuple(keys)

    def _missile_evade_key_labels(self) -> list:
        labels = ["afterburner", "roll right", "yaw left"]
        if self._me_pitch_down:
            labels.append("nose down")
        return labels

    def _run_missile_evade_hold(self):
        """Thread body for missile_evade_mode: press, poll, release (ADR 070).

        @relation(SAF-001, scope=function)
        @relation(SAF-006, scope=function)
        """
        entry_ts = time.time()
        # d5: seed the last positive with the detection timestamp that
        # triggered the tactic, so the timer is well-defined from the first
        # poll. Analyzer absent (unit tests) → seed with entry time; no cache
        # means no fresh samples, so only the cap or a stop ends the hold —
        # "no perception" is never read as "clear".
        seed_ts = entry_ts
        if self._analyzer is not None:
            try:
                seed_ts = self._analyzer.get_incoming_cache_timestamp() or entry_ts
            except Exception:
                logger.exception("Controller: missile_evade seed read failed")
        last_positive_ts = seed_ts
        last_counted_ts = seed_ts
        fresh_negatives = 0
        exit_reason = "stopped"

        # d4: ROLL_RIGHT (and NOSE_DOWN under d13) are watched maneuver keys —
        # held via XTest they auto-repeat ~40 ms with send_event=False, and each
        # repeat would read as the player pressing the key and cancel the
        # mission into manual takeover. Same bracket as disengage_roll_right.
        # 'e' and ';' are unwatched and need none.
        hold_keys = self._missile_evade_keys()
        guarded_keys = tuple(k for k in hold_keys if k in _WATCHED_MANEUVER_KEYS)
        ab_held = AFTERBURNER_KEY in hold_keys

        def _set_burner(pressed: bool):
            # ADR 075: burner-only press/release inside the hold. 'e' is not a
            # watched maneuver key, so no programmatic bracket is needed.
            if self._simulate_os_input:
                self._record_action_intent(
                    "key_press" if pressed else "key_release",
                    key=AFTERBURNER_KEY, action="missile_evade")
            elif keyboard_module:
                try:
                    if pressed:
                        _actuator.press(AFTERBURNER_KEY, "missile_evade",
                                        focus_gate=False)
                    else:
                        _actuator.release(AFTERBURNER_KEY, "missile_evade")
                except Exception:
                    logger.exception(
                        "Controller: missile_evade burner %s failed",
                        "press" if pressed else "release")

        for _key in guarded_keys:
            self._inc_programmatic_key(_key)
        try:
            for _key in hold_keys:
                if self._simulate_os_input:
                    self._record_action_intent("key_press", key=_key, action="missile_evade")
                else:
                    try:
                        _press_key(_key, owner="missile_evade")
                    except Exception:
                        logger.exception("Controller: missile_evade press failed for '%s'", _key)

            # NOT _interruptible_sleep: the hold must be independent of mission
            # cancellation (d7 — the tactic never touches mission state).
            # _me_stop is the shutdown path; _exit_event covers program exit.
            while not self._me_stop.wait(timeout=0.1):
                if self._exit_event is not None and self._exit_event.is_set():
                    break
                # ADR 070 d11: yield the airframe the instant an eject begins.
                # Selection priority is NOT symmetric in time — it prevents an
                # evade STARTING under a selected Eject, but ConditionTactic.
                # terminate is a no-op and this thread self-terminates on its
                # own clear timer, so an eject that starts AFTER the evade had
                # nothing to stop it. Observed 2026-08-12: the evade
                # held roll-right + yaw-left + burner for 4.8 s INTO an eject,
                # which climbed to +55deg while its descent controller pulsed
                # nose-down against it (alt 7596 -> 9347 m) and its burner gate,
                # which only engages while descending, stayed shut for 32 s.
                # Releasing here also prevents the reverse corruption: this
                # thread's finally releasing AFTERBURNER out from under a
                # running eject, whose _eject_ab_engaged flag would still read
                # True and never re-press it.
                if self._ejecting.is_set():
                    logger.info("Controller: missile_evade — eject started, "
                                "releasing keys to the eject sequence")
                    exit_reason = "eject_preempt"
                    break
                # SAF-001 backstop (the climb-hold analogue): release when the
                # operator owns the airframe (GAME_BATTLE_MANUAL) or the FSM
                # has left battle altogether. GAME_BATTLE_EJECT stays with the
                # d11 _ejecting handoff above, which owns that transition.
                if self._analyzer is not None:
                    _st = getattr(self._analyzer, "game_state", None)
                    if isinstance(_st, GameState) and _st not in (
                            GameState.GAME_BATTLE, GameState.GAME_BATTLE_EJECT):
                        logger.info("Controller: missile_evade — game state %s, "
                                    "releasing keys", _st.name)
                        exit_reason = "state_exit"
                        break
                # ADR 075: at 0% the burner is off AND a held key blocks the
                # game's recharge — release it (manoeuvre keys stay held) and
                # re-press once the rearm margin refills. The evade may burn
                # the climb tactic's reserve; only empty forces a release.
                fuel = self._read_fuel_pct()
                # ADR 139 D4: explicit consolidation-point call — always True
                # today (missile_evade's own fuel gate and the state_exit
                # backstop above are its real conditions; see
                # `_may_hold_key`), kept visible for the same reason as the
                # climb call site.
                if fuel is not None and self._may_hold_key(
                        AFTERBURNER_KEY, requester="missile_evade"):
                    if ab_held and fuel <= 0:
                        _set_burner(False)
                        ab_held = False
                        logger.info(
                            "Controller: missile_evade — fuel empty, releasing "
                            "afterburner to allow recharge (manoeuvre keys held)")
                    elif not ab_held and fuel >= self._fuel_rearm_margin:
                        _set_burner(True)
                        ab_held = True
                        logger.info(
                            "Controller: missile_evade — fuel %d%% — "
                            "afterburner re-engaged", fuel)
                now = time.time()
                if now - entry_ts >= self._me_max_hold_s:
                    logger.warning(
                        "Controller: missile_evade max hold (%.0fs) reached — "
                        "releasing (last incoming ts %.3f). Detector fault, "
                        "not a normal exit.",
                        self._me_max_hold_s, last_positive_ts)
                    exit_reason = "max_hold"
                    break
                # ADR 070 d12: the manoeuvre has run its useful course. A NORMAL
                # exit at INFO — distinct from the max_hold backstop above,
                # which means the detector is stuck. Conflating the two would
                # log "detector fault" on every genuinely long engagement and
                # poison the logs the effectiveness work reads.
                if now - entry_ts >= self._me_max_manoeuvre_s:
                    logger.info(
                        "Controller: missile_evade — manoeuvre limit (%.1fs) "
                        "reached, releasing while incoming is still present",
                        self._me_max_manoeuvre_s)
                    exit_reason = "manoeuvre_limit"
                    break
                if self._analyzer is None:
                    continue
                try:
                    detected, _, _ = self._analyzer.get_incoming_cache_result()
                    cache_ts = self._analyzer.get_incoming_cache_timestamp()
                except Exception:
                    logger.exception("Controller: missile_evade cache poll failed")
                    continue
                if detected:
                    # A fresh positive extends the evade (d8): the clear timer
                    # is measured from the last positive and simply moves on.
                    if cache_ts > last_positive_ts:
                        last_positive_ts = cache_ts
                        last_counted_ts = max(last_counted_ts, cache_ts)
                    fresh_negatives = 0
                elif cache_ts > last_counted_ts:
                    # Fresh negative — the cache TIMESTAMP advanced, not merely
                    # the result. An unchanged timestamp is a stale entry read
                    # twice and must not count (d5).
                    last_counted_ts = cache_ts
                    fresh_negatives += 1
                if (fresh_negatives >= self._me_min_clear_samples
                        and (now - last_positive_ts) >= self._me_clear_s):
                    exit_reason = "clear"
                    break
            if exit_reason == "stopped" and self._me_stop_reason is not None:
                exit_reason = self._me_stop_reason
        finally:
            _release_started = time.time()
            for _key in reversed(hold_keys):
                if self._simulate_os_input:
                    self._record_action_intent("key_release", key=_key, action="missile_evade")
                elif keyboard_module:
                    try:
                        _actuator.release(_key, "missile_evade")
                    except Exception:
                        logger.error("Controller: release of %r failed ending missile evade — %s",
                                     _key, _LATCH_NOTE)
            _release_span = time.time() - _release_started
            # Physical release first, THEN the grace + counter drop, so repeats
            # already queued in the XRecord pipeline cannot be misread as the
            # player (the _eject_key release-ordering finding). Grace scaled by
            # release latency (2026-08-14 delayed-echo finding).
            for _key in guarded_keys:
                self._arm_release_grace(_key, span_s=_release_span)
                self._dec_programmatic_key(_key)
        logger.info("Controller: missile_evade complete (%s, %.1fs)",
                    exit_reason, time.time() - entry_ts)

    def is_missile_evading(self) -> bool:
        """True while a missile_evade_mode hold is in progress
        (ADR 070 — the MissileEvade leaf's is_running_fn)."""
        return self._missile_evading.is_set()

    def flare_roll(self, flares_done: threading.Event) -> bool:
        """Hold the barrel roll (`;`, ADR 185) through a flare burst and flare_roll_after_s past the
        later of its last flare and the last sight of the incoming warning
        (FR-011, ADR 164; ADR 184: "holds the roll until no more incoming missile
        detected for 2 seconds", with a target in view too).

        @relation(FR-011, scope=function)

        Called by the flare handler on every alert edge, with the event its burst
        sets once the last flare is out. The roll is a continuous barrel roll about
        the aircraft's own axis: it does not change the trajectory, and the turning
        aircraft is harder for the missile to hit. Inside a pursuit the chase keeps
        steering on j/l and i/k while it is held (ADR 193; ADR 164 had it yield).

        A burst while the roll is held extends it to flare_roll_after_s past that
        burst's last flare instead of starting a second hold, so through a volley
        the roll lasts until the alerts stop. It runs whether or not the missile
        evade flies, in either trial arm: both hold roll-right, and the roll keys
        are leased (ADR 163 D3), so the first to let go does not lift the other's.

        Returns True when the roll holds for this burst.
        """
        if self._flare_roll.is_running():
            self._flare_roll_bursts.put(flares_done)
            return True
        refusal = self._flare_roll_refusal()
        if refusal is not None:
            logger.info("Controller: flare roll not started — %s", refusal)
            return False
        # A burst queued while the last hold was letting go would otherwise count
        # as this hold's.
        while True:
            try:
                self._flare_roll_bursts.get_nowait()
            except queue.Empty:
                break
        self._flare_roll_bursts.put(flares_done)
        logger.info("\033[95m🌀 FLARE ROLL — holding the barrel roll until %.1fs after the "
                    "flares\033[0m", self._flare_roll_after_s)
        self._flare_roll.start(self._run_flare_roll, thread_name="FlareRoll")
        return True

    def _flare_roll_refusal(self) -> "str | None":
        """Why the flare roll may not hold roll-right now, or None.

        The ends every held flight key has: the operator's aircraft (SAF-001), no
        aircraft to fly, an eject (ADR 070 d11), and a hard-emergency climb, whose
        pull-up a roll would turn sideways (ADR 163 D5).
        """
        if self._manual_takeover_active():
            return "manual takeover"
        if getattr(self._analyzer, "game_state", None) not in (
                GameState.GAME_BATTLE, GameState.GAME_BATTLE_EJECT):
            return "not in battle"
        if self._ejecting.is_set():
            return "eject in progress"
        # Operator, 2026-11-16: the roll holds on every incoming warning, with a
        # target in view too, so ADR 181 no longer withholds it.
        if self.pursuit_recovery_active() or (self._climbing.is_set()
                                              and self._climb_emergency_requested):
            return "emergency climb"
        return None

    def _run_flare_roll(self) -> None:
        """Thread body for flare_roll: press, wait out the bursts, release.

        @relation(SAF-001, scope=function)
        """
        started = time.time()
        pending: "list[threading.Event]" = []
        release_at = 0.0
        reason = "flares done"
        # ADR 185: the barrel roll is `;`. j/l only bank the jet into a turn and
        # it stops at knife-edge. A watched key would need the bracket and release
        # grace, or its auto-repeats read as the operator taking over (ADR 070 d4).
        key = BARREL_ROLL_KEY
        watched = key in _WATCHED_MANEUVER_KEYS
        if watched:
            self._inc_programmatic_key(key)
        try:
            if self._simulate_os_input:
                self._record_action_intent("key_press", key=key,
                                           action="flare_roll")
            else:
                _press_key(key, owner="flare_roll")
            while True:
                now = time.time()
                while True:
                    try:
                        pending.append(self._flare_roll_bursts.get_nowait())
                    except queue.Empty:
                        break
                for burst in [b for b in pending if b.is_set()]:
                    pending.remove(burst)
                    release_at = max(release_at, now + self._flare_roll_after_s)
                # Operator, 2026-11-16: and until the warning has been gone 2 s.
                seen = self._incoming_last_seen()
                if seen > 0.0:
                    release_at = max(release_at, seen + self._flare_roll_after_s)
                if not pending and now >= release_at:
                    break
                if pending and now - started >= self._flare_roll_max_s and now >= release_at:
                    reason = "cap"
                    logger.warning("Controller: flare roll hit its %.0fs cap with a burst "
                                   "still unreported", self._flare_roll_max_s)
                    break
                refusal = self._flare_roll_refusal()
                if refusal is not None:
                    reason = refusal
                    break
                if self._exit_event is not None and self._exit_event.is_set():
                    reason = "exit"
                    break
                if self._flare_roll.stop_event.wait(timeout=0.05):
                    reason = "stopped"
                    break
        except Exception:
            logger.exception("Controller: flare roll failed")
        finally:
            _release_started = time.time()
            if self._simulate_os_input:
                self._record_action_intent("key_release", key=key,
                                           action="flare_roll")
            else:
                try:
                    _actuator.release(key, "flare_roll")
                except Exception:
                    logger.error("Controller: release of %r failed ending the flare roll — %s",
                                 key, _LATCH_NOTE)
            if watched:
                self._arm_release_grace(key, span_s=time.time() - _release_started)
                self._dec_programmatic_key(key)
        logger.info("Controller: flare roll released (%s, %.1fs)", reason,
                    time.time() - started)

    def _incoming_last_seen(self) -> float:
        """The analyzer's last sight of the incoming warning, or 0.0."""
        try:
            return float(self._analyzer.incoming_last_seen_ts() or 0.0)
        except Exception as exc:
            log_suppressed(logger, "incoming_last_seen_ts", exc)
            return 0.0

    def is_flare_rolling(self) -> bool:
        """True while the flare roll holds roll-right (FR-011)."""
        return self._flare_roll.is_running()

    def is_boundary_turning(self) -> bool:
        """True while the ADR 107 turn owns the airframe."""
        return self._boundary_turning.is_set()

    def stop_boundary_turn(self) -> None:
        """End a running boundary turn (ADR 107).

        Called when the leaf is no longer selected. The thread's own finally
        does the key release and the SAF-010 handback, so this only has to ask.
        """
        self._boundary_turn_stop.set()

    def boundary_turn_mode(self, max_s: "float | None" = None,
                           lateral: "float | None" = None):
        """Bank and pull away from the arena edge (ADR 107).

        Holds ROLL_RIGHT and NOSE_UP together. Roll alone was ADR 101, and it
        was measured inert: on 2026-09-03 a full 8 s of held roll left the
        aircraft at its closest approach, because Climb owned pitch and a bank
        without a pull does not turn the flight path.

        ADR 122: direction is CHOSEN from `lateral`, the across-track offset of
        the nearest boundary point — roll away from the side it is on. When
        `lateral` is None the old fixed right roll stands.

        The previous claim here was that "direction is arbitrary and that is
        safe... a turn the wrong way releases as soon as the aircraft starts
        receding. Picking wrong costs seconds, not the aircraft." **That
        reasoning is wrong in its own terms.** A turn the wrong way does not
        recede — it closes faster, so the release condition it relies on is
        exactly the one it cannot meet, and the turn holds while flying into
        the edge. At 600-1400 KPH those "seconds" are hundreds of metres.

        It also matched the measurement: ADR 107 recorded a median range gain
        of +0.00R over 61 turns, which is what a coin flip between "away" and
        "into" produces.

        Non-blocking and idempotent while the thread is alive (the ADR 070 d8
        pattern). Suppressed while an eject or missile evade owns the airframe —
        selection priority prevents most overlaps, this covers the same instant
        from the Controller side.
        """
        # ADR 132: the circling this guard exists to stop. On spawn the
        # detector often reads an edge immediately, BoundaryTurn banks, and the
        # aircraft orbits instead of flying into the arena. Checked here rather
        # than only in roll_right() because this tactic presses the roll key
        # through _climb_key and would bypass that gate entirely.
        if self._turn_blocked("boundary turn"):
            return
        if self._boundary_turning.is_set():
            logger.debug("Controller: boundary turn already in progress")
            return
        if self._ejecting.is_set():
            logger.info("Controller: boundary turn suppressed — eject in progress")
            return
        if self._missile_evading.is_set():
            logger.info("Controller: boundary turn suppressed — missile evade")
            return
        cap_s = float(max_s) if max_s is not None else self._boundary_turn_max_s
        self._boundary_turning.set()
        self._boundary_turn_stop.clear()
        logger.info("\033[93m🗺  BOUNDARY TURN — banking and pulling away from "
                    "the edge (cap %.0fs)\033[0m", cap_s)

        # Positive lateral means the nearest boundary point is to the RIGHT, so
        # roll LEFT to turn away from it.
        roll_key = ROLL_RIGHT_KEY
        if lateral is not None and lateral > 0:
            roll_key = ROLL_LEFT_KEY
        logger.debug("Controller: boundary turn rolling %s (lateral=%s)",
                     "left" if roll_key == ROLL_LEFT_KEY else "right",
                     "n/a" if lateral is None else f"{lateral:+.3f}")

        def _run():
            guarded = tuple(k for k in (roll_key, NOSE_UP_KEY)
                            if k in _WATCHED_MANEUVER_KEYS)
            for _k in guarded:
                self._inc_programmatic_key(_k)
            started = time.time()
            # ADR 107 V9: two sessions say a commanded turn does not move the
            # aircraft away from the edge, and nothing records whether the
            # AIRFRAME responded at all — only whether the range did. Sample the
            # attitude so "the turn does not work" can be separated into "the
            # keys did not arrive", "the aircraft did not rotate" and "it
            # rotated and the range did not follow".
            samples = []
            _last_ts = [None]
            # ADR 171: on a jet that goes vertical under a held pull the turn lets
            # the pull go at the mission's pitch limit and takes it again 10 deg
            # under it. The roll carries on. None for every other mission.
            # The limit is an addition to a safety tactic: if it cannot be read,
            # the turn flies with its full pull rather than not at all.
            try:
                pull_limit = self._boundary_pull_limit()
            except Exception as exc:
                log_suppressed(logger, "boundary_pull_limit", exc)
                pull_limit = None
            pulling = True
            try:
                # Stopping the climb first: two writers on pitch with different
                # targets is the interaction ADR 107 D8 refuses to ship.
                self._climb_stop.set()
                self._climb_key(roll_key, press=True, action="boundary")
                self._climb_key(NOSE_UP_KEY, press=True, action="boundary")
                while not self._boundary_turn_stop.wait(timeout=0.25):
                    if self._exit_event is not None and self._exit_event.is_set():
                        break
                    if self._ejecting.is_set() or self._missile_evading.is_set():
                        logger.info("Controller: boundary turn yielding — "
                                    "defensive tactic took the airframe")
                        break
                    try:
                        _snap = self._analyzer.get_telemetry()
                        # Sample on a NEW telemetry reading, not on the loop
                        # tick. Telemetry lands every ~3 s and this loop runs at
                        # 0.25 s, so a timer-driven sampler records the same
                        # reading a dozen times: on 2026-09-04 a 7.5 s turn
                        # reported "swing 0, n=12" from ONE reading, which reads
                        # as "the aircraft did not rotate" and is not what it
                        # measured.
                        # Key on when the READING was accepted, not on
                        # taken_at_s: get_telemetry() stamps that with
                        # time.time() on every call, so it changes every tick
                        # and can never deduplicate. Measured 2026-09-04 — a
                        # 3.0 s turn still reported n=11 identical samples.
                        _ts = (getattr(_snap.speed, "ts", None),
                               getattr(_snap.altitude, "ts", None))
                        if _ts != _last_ts[0]:
                            _last_ts[0] = _ts
                            samples.append((_snap.pitch_angle_deg(),
                                            getattr(_snap.speed, "value", None),
                                            _snap.altitude.stable_value))
                            _angle = samples[-1][0]
                            if pull_limit is not None and _angle is not None:
                                if pulling and _angle >= pull_limit:
                                    self._climb_key(NOSE_UP_KEY, press=False,
                                                    action="boundary")
                                    pulling = False
                                    logger.info("Controller: boundary turn — path %+.0f deg "
                                                "at the pitch limit, pull let go (ADR 171)",
                                                _angle)
                                elif not pulling and _angle < pull_limit - 10.0:
                                    self._climb_key(NOSE_UP_KEY, press=True,
                                                    action="boundary")
                                    pulling = True
                    except Exception:
                        pass          # instrumentation never ends a manoeuvre
                    if time.time() - started >= cap_s:
                        logger.info("Controller: boundary turn — %.0fs cap reached",
                                    cap_s)
                        break
            except Exception:
                logger.exception("Controller: boundary turn failed")
            finally:
                _release_started = time.time()
                self._climb_key(roll_key, press=False, action="boundary")
                self._climb_key(NOSE_UP_KEY, press=False, action="boundary")
                # ADR 086 d1 / SAF-010: the same flyable handback the climb
                # owes. Releasing a nose-up hold and going neutral leaves the
                # airframe ballistic at the exit attitude — a climb that ended
                # at +73 deg coasted 1500 m, stalled at 24 KPH and hit the
                # ground. This tactic holds nose-up too, so it owes the push.
                self._climb_exit_push()
                self._climb_key(NOSE_DOWN_KEY, press=False, action="boundary")
                _span = time.time() - _release_started
                for _k in guarded:
                    self._arm_release_grace(_k, span_s=_span)
                    self._dec_programmatic_key(_k)
                self._boundary_turning.clear()
                logger.info("Controller: boundary turn complete (%.1fs) — %s",
                            time.time() - started, _summarise_turn(samples))

        self._boundary_turn_thread = threading.Thread(target=_run, daemon=True)
        self._boundary_turn_thread.start()

    def climb_mode(self, target_alt: "float | None" = None,
                   max_s: "float | None" = None,
                   fuel_floor_pct: float = 0.0,
                   exit_lead_s: float = 0.0,
                   emergency: bool = False):
        """Hold NOSE_UP + AFTERBURNER until altitude recovers (ADR 073 3.2b).

        Non-blocking and idempotent while the thread is alive (the ADR 070
        d8 pattern). Suppressed while an eject or missile evade owns the
        airframe — selection priority prevents most overlaps, but this covers
        the same instant from the Controller side (d11 analogue). A hard
        emergency is the exception to the evade (ADR 163 D5): it ends the
        evade and climbs, once nothing else here refuses the climb.

        ``target_alt``/``max_s`` default to the emergency band's
        ``exit_above_alt``/``max_climb_s``; the mission-start prologue passes
        its own operating-altitude target (3.2c).

        ``emergency`` (ADR 086 d2 forced-climb case, live-measured 2026-09-09:
        a -419 m/s dive accelerated to -807 m/s and crashed ~9s after Climb
        took over, using the routine pulse/observe cadence): removes the
        observe gap between pitch pulses so nose-up re-applies every poll tick
        instead of waiting ``pulse_observe_s``, and, while the flight path is
        steeper than ``emergency_airbrake_below_deg``, holds AIRBRAKE_KEY
        instead of AFTERBURNER_KEY (ADR 137: holding both cancels the
        airbrake's own deceleration). Shallower than that the nose-up carries
        the afterburner like any other climb (ADR 159) — see
        ``_run_climb_hold``.

        Termination: ``confirm_reads`` consecutive FRESH telemetry reads at or
        above the target (a fresh read = the stable value's timestamp
        advanced; a stalled analyzer can never end the climb early — the d5
        lesson), an eject or evade starting mid-climb, or the unconditional
        duration backstop. The mission is never touched.

        @relation(FR-007, scope=function)
        """
        if self._climbing.is_set():
            logger.debug("Controller: climb_mode already in progress")
            return
        if self._ejecting.is_set():
            logger.info("Controller: climb suppressed — eject in progress")
            return
        # ADR 191 D6: a watch-only spawn guard holds ordinary climbs off from the
        # respawn to the hand-off as well: on 2026-11-18 13:21:47 the floor climb
        # pressed nose-up for 0.9 s before the watch had opened.
        _respawn_watch = self._sg_watch_only and self._spawn_guarding.is_set()
        if not emergency and (_respawn_watch or self.start_watch_remaining_s() > 0.0):
            # ADR 191: the life's opening seconds look for a target level; only a
            # hard terrain or time-to-ground emergency takes the nose up in them.
            now = time.time()
            if now - self._start_watch_refused_log_ts >= 5.0:
                self._start_watch_refused_log_ts = now
                logger.info("Controller: climb held off — looking for a target for "
                            "%.1fs more before climbing (ADR 191)",
                            self.start_watch_remaining_s())
            return
        if not emergency and time.time() < self._nose_recover_until:
            # ADR 204: the start climb's overshoot is being taken back; the 3000 m
            # floor would restart the climb under the nose-down pulses.
            now = time.time()
            if now - self._nose_recover_refused_log_ts >= 5.0:
                self._nose_recover_refused_log_ts = now
                logger.info("Controller: climb held off — bringing the nose back to "
                            "%+.0f to %+.0f deg first (ADR 204)",
                            self._acs_recover_max_deg, self._acs_recover_min_deg)
            return
        evading = self._missile_evading.is_set()
        if evading and not emergency:
            logger.info("Controller: climb suppressed — missile evade in progress")
            return
        if (self._pursuing.is_set() and not self._pursuit_dive_safety
                and not (emergency and self._pursuit_crash_recovery)):
            # Operator, 2026-09-26: the pursuit owns the airframe; a dive
            # recovery would take pitch and roll from the icons and the tracker.
            # The floor climb too (HLDD 015, 2026-09-26): inside a pursuit
            # it left at its first state check (173 of 173 in the log)
            # and only ran its exit push, whose NOSE_DOWN release dropped the
            # pursuit's own held key: 54 s of level flight while it logged a push.
            now = time.time()
            if now - self._dive_recovery_suppressed_log_ts >= 10.0:
                self._dive_recovery_suppressed_log_ts = now
                logger.info("Controller: %s suppressed — the pursuit owns "
                            "the airframe (pursuit_mode.dive_safety off)",
                            "dive recovery" if emergency else "climb")
            return
        if self._pursuing.is_set() and not self._pursuit_dive_safety and emergency:
            # The hand-back rule at the start too (2026-10-02): a fresh path at
            # or above level overrides the tree's lagging mean, or every tick of that
            # lag would start a hold, tap the airbrake and hand straight back.
            _path = self._telemetry_path_angle_deg()
            # ADR 174 revision 2: the map sees the ground ahead rising faster than
            # the path climbs (a canyon wall), so its climb is not refused here.
            if _path is not None and _path >= 0.0 and self._map_climb_wanted():
                # Not "starts": the objective hold-off below can still hold it.
                logger.info("Controller: crash recovery allowed on a climbing path (%+.0f deg) — "
                            "the map's ground rises faster (ADR 174)", _path)
            elif _path is not None and _path >= 0.0:
                now = time.time()
                if now - self._dive_recovery_suppressed_log_ts >= 10.0:
                    self._dive_recovery_suppressed_log_ts = now
                    logger.info("Controller: crash recovery not started — path %+.0f deg "
                                "is level or climbing", _path)
                return
            # Operator, 2026-10-08: "change the climb to execute only after target
            # or resupply disappears". 460 of 657 recoveries in four days started
            # with one of them in view, and 310 of 316 targets were gone at the
            # hand-back.
            _objective = self._pursuit_objective_in_view()
            # ADR 181 (operator, 2026-11-15): in a `hold` round the chase stays on
            # its target whatever the terrain warnings say. The two overrides
            # below still break off a resupply or objective run.
            _held = self.pursuit_holds_target()
            if _held and _objective is None:
                _objective = "target"
            # Code Review 019 cycle 25 (operator, 2026-10-18): two agreeing
            # terrain warnings break off the chase or objective run anyway; in an
            # ADR 172 `holdoff` round, not the resupply approach.
            if _objective is not None and self._agreement_breaks_holdoff(_objective):
                if _held:
                    self.note_hold_target_withheld(
                        "crash recovery (two terrain warnings agree)")
                else:
                    logger.info("Controller: crash recovery starts with the %s in view — "
                                "two terrain warnings agree", _objective)
                    _objective = None
            # Code Review 019 cycle 36: so does a severe pull-out alarm.
            if _objective is not None and self._pullout_breaks_holdoff():
                if _held:
                    # ADR 192 (operator, 2026-11-18): a predicted impact pulls up
                    # even with the target in view. Withheld here, it preceded 15
                    # of 21 terrain deaths on 2026-11-18. A pull-up, not a turn:
                    # the terrain turn and the missile evade stay held (ADR 181).
                    # ADR 222: in a `rock` round, measured from the rock.
                    logger.info("Controller: crash recovery breaks the chase hold — a "
                                "pull-out would bottom out %s (%s)", self._pullout_bypass_note,
                                "ADR 222" if self._pullout_bypass_rock else "ADR 192")
                    _objective = None
                else:
                    logger.info("Controller: crash recovery starts with the %s in view — a "
                                "pull-out would bottom out %s (%s)", _objective,
                                self._pullout_bypass_note,
                                "ADR 222" if self._pullout_bypass_rock else "HLDD 001 part 2")
                    _objective = None
            # ADR 214 D4 (operator, 2026-12-08: "chases too"): the known-air escape's own
            # climb starts with the objective in view; its hold keeps it from the hand-back.
            # Live, 2026-12-08 22:32:16 to 22:32:24 on Crucible: six escape climbs held off
            # below for the target, and the aircraft flew level into rising ground.
            if (_objective is not None and self.terrain_escape_active()
                    and self._map_climb_wanted()):
                logger.info("Controller: climb starts with the %s in view — the known-air "
                            "escape holds the airframe (ADR 214)", _objective)
                _objective = None
            if _objective is not None and self._map_climb_wanted():
                # ADR 174: every map climb held off is logged, unthrottled, so the trade
                # (a pickup or a kill against a crash) can be counted. 2026-11-08 19:36:53
                # and 19:38:16, Stormbreak: two held off for the resupply marker, both
                # crashed 4 to 7 s later. The throttled line below logged one in four.
                logger.info("Controller: map climb held off — the pursuit has the %s in view "
                            "(ADR 174)", _objective)
                return
            if _objective is not None:
                now = time.time()
                if now - self._recovery_held_log_ts >= 10.0:
                    self._recovery_held_log_ts = now
                    logger.info("Controller: crash recovery held off — the pursuit has "
                                "the %s in view", _objective)
                return
        if self._climb_waits_for_target(emergency):
            return
        exit_alt = target_alt if target_alt is not None else self._climb_exit_alt
        if exit_alt is None:
            logger.warning("Controller: climb_mode disabled — exit_above_alt unset")
            return
        if evading and not self._end_missile_evade_for_climb():
            return
        cap_s = float(max_s) if max_s is not None else self._climb_max_s
        # ADR 137 D9: seed the loop-readable verdict with the same one-time
        # value _start_climb already computed, before the poll loop's first
        # iteration ever reads it. BehaviorTreeHandler._update_climb refreshes
        # this every subsequent tick the hold stays RUNNING.
        self._climb_emergency_requested = bool(emergency)
        self._climbing.set()
        # Code Review 019 cycle 9: the approach brake lets go before the climb
        # presses anything; the emergency climb takes the airbrake itself.
        self._approach_brake_off("climb")
        self._climb_stop.clear()
        logger.info("\033[95m⬆️  CLIMB — holding nose up + afterburner%s "
                    "(target alt %.0f, cap %.0fs)\033[0m",
                    " (EMERGENCY, airbrake only in a steep dive)" if emergency else "",
                    float(exit_alt), cap_s)

        def _run():
            try:
                if not self._simulate_os_input and not keyboard_module:
                    logger.error("Controller: keyboard library not available for climb_mode")
                    return
                self._run_climb_hold(float(exit_alt), cap_s,
                                     fuel_floor_pct=float(fuel_floor_pct),
                                     exit_lead_s=float(exit_lead_s),
                                     emergency=bool(emergency))
            finally:
                self._pursuit_recovery.clear()
                self._climbing.clear()

        self._climb_thread = threading.Thread(target=_run, daemon=True)
        self._climb_thread.start()

    def _climb_limits_in_play(self) -> tuple:
        """(max_pitch_deg, max_rate, pulse_s) for a routine climb by the mission in
        play.

        ADR 171: the configured 80 deg, 450 m/s and 1.5 s were set on lesser jets.
        The J-20 goes vertical inside them, one pulse took it to +66 deg,
        and it coasts from there to 7,000 to 9,500 m and a stall. A hard emergency
        keeps the configured limits whatever the mission: a pull-up from terrain
        must not be capped at a cruise climb. The lock has a timeout, as for the
        altitude floor: the configured limits for one climb beat a stalled hold.
        """
        configured = (self._climb_max_pitch_deg, self._climb_max_rate, self._climb_pulse_s)
        if not self._last_mission_lock.acquire(timeout=1.0):
            return configured
        try:
            return self._own_climb_limits.get(self._last_mission, configured)
        finally:
            self._last_mission_lock.release()

    def _burner_speed_cap_holds(self, speed: "float | str | None" = "poll") -> bool:
        """ADR 171: True while the mission in play caps the burner on speed and the
        aircraft is over it, from a read at or over its max until one at or under its
        rearm speed; a stale or missing read keeps the last verdict. An incoming
        missile lifts it (ADR 088). `speed` is a reading the caller already has (None:
        none yet); by default this reads a fresh one, as the cruise tick does. The
        climb passes its own sample, so its poll is not read twice. The lock has a
        short timeout: this runs on the cruise tick and in the climb's poll."""
        caps = getattr(self, "_own_burner_caps", None)
        if not caps:
            return False
        if not self._last_mission_lock.acquire(timeout=0.05):
            return self._burner_speed_capped
        try:
            cap = caps.get(self._last_mission)
        finally:
            self._last_mission_lock.release()
        if cap is None:
            self._burner_speed_capped = False
            return False
        if speed == "poll":
            speed = None
            try:
                snap = self._analyzer.get_telemetry() if self._analyzer is not None else None
                if snap is not None and snap.speed_fresh():
                    speed = snap.speed.stable_value
            except Exception:
                speed = None
        if speed is not None:
            if speed >= cap[0]:
                self._burner_speed_capped = True
            elif speed <= cap[1]:
                self._burner_speed_capped = False
        return self._burner_speed_capped and not self._incoming_now()

    def _boundary_pull_limit(self) -> "float | None":
        """The pitch a boundary turn's pull may reach, for a mission with climb
        limits of its own (ADR 171), else None.

        On the J-20 the held pull went vertical: nose +0 to +90 deg in a
        9.1 s turn, 3,364 m to 5,413 m, and the aircraft was lost 5 s after it.
        """
        if not self._last_mission_lock.acquire(timeout=1.0):
            return None
        try:
            own = self._own_climb_limits.get(self._last_mission)
        finally:
            self._last_mission_lock.release()
        return None if own is None else float(own[0])

    def _climb_waits_for_target(self, emergency: bool) -> bool:
        """True when a climb asked for between missions waits for the target
        in view (Code Review 019 cycle 18; operator, 2026-10-16: "it should not
        climb if targets are in view").

        After a respawn the tree's altitude floor (ADR 141, 3000 m for acs)
        selected Climb about 1.5 s before mission_acs restarted on the health
        return, on 66 of 66 respawns; the pursuit the mission then handed to
        stopped it, but it had already put the nose at +90 deg.
        Only while acs is the mission in play with ``yield_to_target`` on, no
        mission and no pursuit running, and never for a hard emergency (a
        predicted impact or terrain ahead): those climb whatever is in view.
        The tree asks again every tick the climb is not running, so the climb
        starts once the target is gone.
        """
        if emergency or not self._acs_yield_to_target:
            return False
        if self._pursuing.is_set() or self.is_mission_running():
            return False
        if not self._last_mission_lock.acquire(timeout=1.0):
            return False
        try:
            acs_in_play = self._last_mission == "acs"
        finally:
            self._last_mission_lock.release()
        if not acs_in_play:
            return False
        reason = self._target_in_view()
        if not reason:
            return False
        now = time.time()
        if now - self.__dict__.get("_climb_wait_log_ts", 0.0) >= 5.0:
            self._climb_wait_log_ts = now
            logger.info("Controller: climb waits — target in view (%s) before the "
                        "mission restarts", reason)
        return True

    def _end_missile_evade_for_climb(self) -> bool:
        """End a flying missile evade for a hard-emergency climb (ADR 163 D5).

        The dive emergency takes the airframe from the evade the way an eject
        does (ADR 070 d11), from the climb's side. In the trial session of
        2026-10-26, 3 of 78 evades began in a descent at 1,200-1,600 m; the
        evade's burner and roll-right, with no pitch input, steepened it to -58
        and -90 deg while the climb was refused 3 or 4 times, and each one
        crashed. Waits for the evade's finally to release its keys,
        so the climb hold's own evade check does not end the climb at its first
        poll. True once no evade flies; False when it is still releasing after
        0.5 s, and the tree asks again on its next tick.
        """
        thread = self._me_thread
        logger.info("Controller: climb — hard emergency ends the missile evade (ADR 163)")
        self._me_stop_reason = "dive_emergency"
        self._me_stop.set()
        if thread is not None:
            thread.join(timeout=0.5)
        if self._missile_evading.is_set():
            logger.warning("Controller: climb suppressed — the missile evade is still "
                           "releasing after 0.5s")
            return False
        return True

    def set_climb_emergency(self, value: bool) -> None:
        """ADR 137 D9: push the tree's CURRENT-tick emergency verdict into
        the running climb hold. Called every tick Climb is already RUNNING
        (``BehaviorTreeHandler._update_climb``); ``_run_climb_hold``'s poll
        loop re-reads this each iteration, the same "self-owned attribute,
        read live every poll" idiom its fuel/telemetry reads already use, so
        a mid-hold escalation or de-escalation is no longer stuck at
        whatever value was true when the hold started.
        """
        self._climb_emergency_requested = bool(value)

    def set_pullout_lowest_m(self, value: "float | None") -> None:
        """Code Review 019 cycle 36: the tree's live pull-out alarm, every tick:
        the predicted lowest point (m) of a pull-out, None while not firing."""
        self._pullout_lowest_m = None if value is None else float(value)

    def set_pullout_fresh_m(self, value: "float | None") -> None:
        """ADR 222: the tree's predicted lowest point (m) on this tick, firing or
        not; None on a tick that computed none."""
        self._pullout_fresh_m = None if value is None else float(value)

    def set_rock_under_m(self, value: "float | None", ts: float) -> None:
        """ADR 222: the rock (mesh m) under the terrain service's latest fix, and
        when it was read (time.time())."""
        self._rock_under_m = None if value is None else float(value)
        self._rock_under_ts = float(ts)

    def pullout_rock_new_round(self) -> None:
        """A round has started: draw ADR 222's arm for it, log it, and tag the
        round for the summary."""
        trial = getattr(self, "pullout_rock_trial", None)
        arm = trial.new_round() if trial is not None else None
        if arm is None:
            return
        logger.info("PULL-OUT TRIAL: round %d — %s arm (ADR 222, share %.2f)",
                    trial.rounds, arm, trial.share)
        if self._round_note is not None:
            try:
                self._round_note("pullout_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "pullout_rock_note", exc)

    def _pullout_breaks_holdoff(self) -> bool:
        """True while a live pull-out alarm predicts a lowest point under
        `bypass_holdoff_below_m`: the recovery flies with an objective in view.

        Over 401 missions of 2026-10-17/18 the objective hold-off acted within
        10 s before 55% of the kill-card crashes and touched 65% of those the
        trigger warns 2 s ahead; its alarms under 300 m were followed by a crash
        24% of the time during the hold-off (21% otherwise), 1.0 a mission.

        ADR 222: in a `rock` round, also while this tick's lowest point lies under
        the rock under a fresh fix plus `rock_margin_m`, whether or not the alarm
        fires. Over rock up to 300 m less the margin both arms agree.
        `_pullout_bypass_note` and `_pullout_bypass_rock` say which, for the log.
        """
        low = self._pullout_lowest_m
        limit = self._pullout_bypass_below_m
        if limit is None:
            return False
        if low is not None and low < float(limit):
            self._pullout_bypass_note, self._pullout_bypass_rock = f"at {low:.0f} m", False
            return True
        floor = self._pullout_rock_floor_m()
        fresh = self._pullout_fresh_m
        if floor is not None and fresh is not None and fresh < floor:
            self._pullout_bypass_note = (f"at {fresh:.0f} m, under the rock ({self._rock_under_m:.0f} m) "
                                         f"plus {self._pullout_rock_margin_m:.0f} m")
            self._pullout_bypass_rock = True
            return True
        return False

    def _pullout_rock_floor_m(self) -> "float | None":
        """ADR 222: in a `rock` round with a rock read within `rock_max_age_s`, the
        higher of `bypass_holdoff_below_m` and the rock plus `rock_margin_m`; else
        None."""
        trial = getattr(self, "pullout_rock_trial", None)
        if trial is None or trial.arm != PULLOUT_ROCK or self._pullout_bypass_below_m is None:
            return None
        rock = self._rock_under_m
        if rock is None or time.time() - self._rock_under_ts > self._pullout_rock_max_age_s:
            return None
        return max(float(self._pullout_bypass_below_m), rock + self._pullout_rock_margin_m)

    def note_incoming(self, detected: bool, now: "float | None" = None) -> None:
        """Refresh the missile-evade afterburner deadline. ADR 128.

        Called every tick, not only on a NEW detection: the requirement is
        "until incoming has not appeared for N seconds", so the deadline has to
        be pushed out by each sighting, and a detection that persists across
        several ticks must extend the burn rather than start a second one.
        """
        if not detected:
            return
        now = time.time() if now is None else now
        self._ab_evade_until = now + self._ab_evade_clear_s
        self._start_afterburner_evade()

    def _start_afterburner_evade(self) -> None:
        """Hold the afterburner while a missile is inbound. ADR 128.

        @relation(FR-008, scope=function)

        Idempotent while the thread is alive (the ADR 070 d8 pattern): a second
        detection refreshes `_ab_evade_until` rather than starting a rival hold
        on the same key.

        The hold is BOUNDED twice — by the quiet deadline and by an absolute
        cap — for the reason the climb is. AFTERBURNER_KEY is not a watched
        maneuver key, so a stuck press would not surface as a takeover; it
        would just be a throttle nobody could release.

        SAF-001 (CR-018-07): it neither starts nor keeps holding while the
        operator has the aircraft (OCR keeps reporting incoming in manual), and
        `_ab_evade_stop` ends it from takeover and cleanup. Nor under an airbrake
        holding a dive, which it would cancel (ADR 137): the emergency climb's
        (CR-018-08, D8) or the rearm climb-out's (CR-022-01, D9).
        """
        if self._ab_evade.is_running():
            return
        if not self._may_hold_key(AFTERBURNER_KEY, requester="afterburner_evade"):
            logger.debug("Controller: afterburner evade refused — %s",
                         self._afterburner_evade_refusal())
            return

        def _run():
            started = time.time()
            burned = 0.0
            try:
                self._climb_key(AFTERBURNER_KEY, press=True, action="evade")
                last_press = time.time()
                while not (self._exit_event.is_set()
                           or self._ab_evade_stop.is_set()):
                    now = time.time()
                    burned = now - started
                    if now >= self._ab_evade_until:
                        break
                    # ADR 139 D4 consolidation point, checked every poll so a
                    # takeover ends the hold within one poll even if the stop
                    # event never arrives.
                    if not self._may_hold_key(AFTERBURNER_KEY,
                                              requester="afterburner_evade"):
                        logger.info("Controller: afterburner evade ended — %s",
                                    self._afterburner_evade_refusal())
                        break
                    # RE-PRESS once a second: harmless on a held key, and a backstop to
                    # the lease (ADR 151), which keeps a climb's release off the burn.
                    if now - last_press >= 1.0:
                        self._climb_key(AFTERBURNER_KEY, press=True,
                                        action="evade")
                        last_press = now
                    if burned >= self._ab_evade_max_s:
                        logger.warning(
                            "Controller: afterburner evade hit its %.0fs cap "
                            "with the alert still live", self._ab_evade_max_s)
                        break
                    if self._ab_evade_stop.wait(timeout=0.1):
                        break
            except Exception:
                logger.exception("Controller: afterburner evade failed")
            finally:
                # HoldTactic clears the running flag after this returns.
                self._climb_key(AFTERBURNER_KEY, press=False, action="evade")
                logger.info(
                    "\033[95m🔥 Afterburner evade released after %.1fs\033[0m",
                    burned)

        logger.info("\033[95m🔥 INCOMING — afterburner held until %.0fs clear"
                    "\033[0m", self._ab_evade_clear_s)
        # Sets the running flag and clears the stop event before the thread
        # exists (the ADR 070 d8 pattern), so a second detection this tick
        # refreshes the deadline instead of starting a rival hold.
        self._ab_evade.start(_run, thread_name="AfterburnerEvade")
        self._ab_evade_thread = self._ab_evade.thread

    def _afterburner_evade_refusal(self) -> str:
        """Why `_may_hold_key` refused the evade, for its log line only."""
        if self._manual_takeover_active():
            return "manual takeover"
        if getattr(self, "_rearm_brake_held", False) and not self._climb_emergency_active:
            return "rearm climb-out airbrake (ADR 128 D9)"
        return "emergency climb airbrake (ADR 137)"

    def is_afterburner_evading(self) -> bool:
        """True while the missile-evade afterburner hold owns the throttle."""
        return self._ab_evade_active.is_set()

    def note_afterburner_cruise(self, game_state: "GameState", mission_running: bool) -> None:
        """Hold afterburner in a hysteresis band between two fuel levels. ADR 134 D9.

        Called every tick, not a Selector leaf — it only touches one key and
        would rarely tick if it competed with Engage/AttackSupport for tree
        priority, the same reasoning behind ADR 128's note_incoming().

        D9: overrides climb, missile evade and eject rather than deferring to
        them. Each of those already toggles AFTERBURNER_KEY on its own
        schedule — climb has its own fuel floor/rearm, evade has its own fuel
        gating, eject's dive-descent control deliberately cuts the burner —
        and deferring to "is this tactic active" (D3's original design) meant
        cruise sat out any of THEIR internal off-phases too, not just their
        on-phases. Measured live 2026-09-07: fuel sat near 100% for a third of
        one session because Climb kept re-selecting near the ground and
        blocking cruise even while Climb itself wasn't holding the key.
        Operator's explicit call: speed should stay up regardless of tactic
        state, eject included — so this presses every tick it may hold, not
        just on the press/release edge, which is what lets it win the key
        back within one tick of any other subsystem releasing it rather than
        waiting for that subsystem to fully deselect.

        Fuel recharges while the key is up (ADR 075). D8's hysteresis: burn
        from wherever fuel is down to min_fuel_pct, then let it recharge up
        to rearm_fuel_pct before holding again — re-arming at just above the
        floor (D4's original design) meant the aircraft barely left the floor
        before diving back through it.

        The only things this still yields to are SAF-001 (manual takeover)
        and being outside GAME_BATTLE / an inactive mission — those are not
        tactic state, they're "wingman should not be commanding flight input
        at all right now." GAME_BATTLE_EJECT is its own FSM state, not
        GAME_BATTLE (eject_started transitions to it), and `mission_running`
        reads False throughout an eject — the mission thread isn't running,
        eject is a separate procedure that was never gated on it either (see
        `fire_eject`'s own actuator wiring). Both were live-observed
        (2026-09-07) still silently blocking cruise after D9 removed the
        `is_ejecting()` check specifically — the override was right, the
        state/mission gate just needed the same exception.
        """
        if not self._cruise_ab_enabled:
            return
        # Code Review 019 cycle 9: the approach brake pauses cruise without ending
        # it. The burner is lifted when the brake goes on (they cancel each
        # other, ADR 137) and comes back on the first tick after it lets go,
        # instead of waiting for the fuel to refill to rearm_fuel_pct.
        if getattr(self, "_approach_brake_held", False):
            return
        # ADR 171, operator 2026-11-02, the one exception to D9 for a jet with limits
        # of its own: while its routine climb has the burner out at the pitch limit,
        # cruise lets go too and takes it back on the first tick after. Re-pressed
        # every tick, it relit the J-20's burner 8 s after the climb's cut, and the
        # climb went on to 6,281 m at 1,299 KPH and a 233 KPH stall.
        # ADR 171: and over the mission's burner speed cap, the operator's
        # delegation of 2026-11-02: cruise held the J-20's burner at 2,000+ KPH after
        # a climb ended and it zoomed from 5,536 to 7,197 m.
        if getattr(self, "_climb_burner_cut", False) or self._burner_speed_cap_holds():
            if self._cruise_ab_active:
                self._climb_key(AFTERBURNER_KEY, press=False, action="cruise")
            return

        may_hold = (
            # ADR 139 D4: the manual-takeover / climb-emergency arbitration
            # moved into the shared `_may_hold_key` gate; the ADR 137
            # "one exception to D9" reasoning it encodes is unchanged.
            self._may_hold_key(AFTERBURNER_KEY, requester="cruise")
            and (
                (mission_running and game_state == GameState.GAME_BATTLE)
                or game_state == GameState.GAME_BATTLE_EJECT
            )
        )
        if not may_hold:
            if self._cruise_ab_active:
                self._climb_key(AFTERBURNER_KEY, press=False, action="cruise")
                self._cruise_ab_active = False
                self._cruise_ab_low_streak = 0
                logger.info(
                    "\033[96m🔥 Cruise afterburner released — yielded control\033[0m")
            return

        fuel = self._read_fuel_pct()
        if fuel is None:
            # Stale/missing OCR — hold current state, don't flap on it, but
            # still re-assert an existing hold in case another subsystem
            # dropped the key this same tick.
            if self._cruise_ab_active:
                self._climb_key(AFTERBURNER_KEY, press=True, action="cruise")
            return

        if not self._cruise_ab_active:
            if fuel >= self._cruise_ab_rearm_fuel_pct:
                self._cruise_ab_active = True
                self._cruise_ab_low_streak = 0
                logger.info(
                    "\033[96m🔥 CRUISE — afterburner held (fuel %d%% >= %.0f%%)"
                    "\033[0m", fuel, self._cruise_ab_rearm_fuel_pct)
        else:
            if fuel <= self._cruise_ab_min_fuel_pct:
                self._cruise_ab_low_streak += 1
                if self._cruise_ab_low_streak >= self._cruise_ab_confirm_reads:
                    self._climb_key(AFTERBURNER_KEY, press=False, action="cruise")
                    self._cruise_ab_active = False
                    self._cruise_ab_low_streak = 0
                    logger.info(
                        "\033[96m🔥 Cruise afterburner released — fuel %d%% "
                        "at/below floor %.0f%%\033[0m", fuel,
                        self._cruise_ab_min_fuel_pct)
            else:
                self._cruise_ab_low_streak = 0

        if self._cruise_ab_active:
            # Re-assert every tick, not only on the transition — a harmless
            # repeat press when this already holds the key, and the reason
            # climb/evade/eject dropping it behind cruise's back gets undone
            # within one tick instead of staying dropped (D9).
            self._climb_key(AFTERBURNER_KEY, press=True, action="cruise")

    def is_afterburner_cruising(self) -> bool:
        """True while the cruise-afterburner hold owns the throttle."""
        return self._cruise_ab_active

    def _read_speed_kph(self) -> "float | None":
        """Fresh raw (unsmoothed) speed reading, or None when unreadable.

        Raw, not `stable_value` — a near-stall needs to be caught on the
        actual current reading, not a multi-sample average lagging behind a
        fast-changing number.
        """
        if self._analyzer is None:
            return None
        try:
            snap = self._analyzer.get_telemetry()
        except Exception:
            return None
        if snap is None or not snap.speed_fresh():
            return None
        return None if snap.speed.value is None else float(snap.speed.value)

    def note_stall_prevention(self, game_state: "GameState") -> None:
        """Release AIRBRAKE_KEY and hold AFTERBURNER_KEY while speed is
        below the configured floor. Phase 1 (operator directive).

        Tree-independent, every-tick call (see the `__init__` note above) —
        deliberately takes precedence over whatever tactic currently holds
        the airframe, including Climb's own emergency airbrake hold: a
        near-stall is a physical fact about the aircraft's energy state, not
        a tactical decision, and matters regardless of what else is
        happening. Routed through `_may_hold_key` (requester=
        "stall_prevention", unconditionally True) for the same
        single-arbitration-point discipline every other key hold uses, even
        though this one has no gate of its own to express.
        """
        if not self._stall_prevention_enabled:
            return
        if self._manual_takeover_active():
            return
        if game_state not in (GameState.GAME_BATTLE, GameState.GAME_BATTLE_MANUAL,
                              GameState.GAME_BATTLE_EJECT):
            if self._stall_active:   # 2026-12-21 03:29:51: else 'e' stays held into the lobby
                self._stall_active, self._stall_low_streak = False, 0
                self._climb_key(AFTERBURNER_KEY, press=False, action="stall_prevention")
            return
        if not self._may_hold_key(AIRBRAKE_KEY, requester="stall_prevention"):
            return

        speed = self._read_speed_kph()
        if speed is None:
            # Stale OCR: keep the state; re-assert a hold another subsystem dropped.
            if self._stall_active:
                self._climb_key(AIRBRAKE_KEY, press=False, action="stall_prevention")
                self._climb_key(AFTERBURNER_KEY, press=True, action="stall_prevention")
            return

        if not self._stall_active:
            if speed < self._stall_min_speed_kph:
                self._stall_low_streak += 1
                if self._stall_low_streak >= self._stall_confirm_reads:
                    self._stall_active = True
                    self._stall_low_streak = 0
                    self._climb_key(AIRBRAKE_KEY, press=False, action="stall_prevention")
                    self._climb_key(AFTERBURNER_KEY, press=True, action="stall_prevention")
                    logger.warning(
                        "\033[91m⚠ STALL PREVENTION — speed %d KPH below %.0f "
                        "KPH — airbrake released, afterburner held (operator "
                        "directive)\033[0m", speed, self._stall_min_speed_kph)
            else:
                self._stall_low_streak = 0
        else:
            if speed >= self._stall_min_speed_kph:
                self._stall_active = False
                self._stall_low_streak = 0
                self._climb_key(AFTERBURNER_KEY, press=False, action="stall_prevention")
                logger.info(
                    "Controller: stall prevention — speed recovered to %d "
                    "KPH — afterburner released", speed)
            else:
                # Re-assert every tick, as note_afterburner_cruise does (D9), so
                # a key something else dropped this tick is back within one.
                self._climb_key(AIRBRAKE_KEY, press=False, action="stall_prevention")
                self._climb_key(AFTERBURNER_KEY, press=True, action="stall_prevention")

    def is_stall_prevention_active(self) -> bool:
        """True while stall prevention owns the airbrake/afterburner keys."""
        return self._stall_active

    # CR-018-09 Phase 2: who may hold the throttle, as data. Each Actuator owner
    # lists the conditions it yields to; docs/architecture.md "Flight-input
    # precedence" is the prose of this table. The Actuator's leases read it through
    # _owner_may_hold, and _may_hold_key maps its requester names onto it. An owner
    # not listed yields to nothing.
    _THROTTLE_YIELDS = {
        # ADR 134 D9, ADR 137; and Code Review 019 cycle 9, the approach brake,
        # which pauses cruise rather than ending it (note_afterburner_cruise).
        # ADR 171: and a routine climb's burner cut at a jet's own pitch limit,
        # another pause (operator, 2026-11-02).
        "cruise": ("manual_takeover", "climb_emergency", "approach_brake",
                   "climb_burner_cut"),
        "evade": ("manual_takeover", "climb_emergency", "rearm_brake"),  # ADR 128 D7 to D9
        "climb": (),                  # stops on its own stop event (registry)
        "missile_evade": (),          # own fuel gate; yields to eject by entry guard
        "eject_and_dive": (),         # its descent control cuts the burner itself
        "stall_prevention": (),       # operator directive: a near-stall is physical
        # The pursuit's climb-out after a rearm (operator, 2026-10-13). The
        # emergency climb may want the airbrake; the pursuit yields to it anyway.
        "rearm_climb": ("manual_takeover", "climb_emergency"),
        # Operator, 2026-11-21: the chase's afterburner to turn tighter onto a
        # far aim point at low speed. Any airbrake holder outranks it.
        "turn_burner": ("manual_takeover", "climb_emergency", "approach_brake"),
    }
    # The requester names ADR 139 D4 introduced, onto Actuator owners.
    _REQUESTER_OWNER = {
        "cruise": "cruise", "afterburner_evade": "evade", "climb": "climb",
        "missile_evade": "missile_evade", "eject": "eject_and_dive",
        "stall_prevention": "stall_prevention", "rearm_climb": "rearm_climb",
        "turn_burner": "turn_burner",
    }

    def _yield_condition(self, name: str) -> bool:
        if name == "manual_takeover":
            return self._manual_takeover_active()
        if name == "climb_emergency":
            return bool(self._climb_emergency_active)
        if name == "approach_brake":
            return bool(getattr(self, "_approach_brake_held", False))
        if name == "climb_burner_cut":
            return bool(getattr(self, "_climb_burner_cut", False))
        if name == "rearm_brake":
            return bool(getattr(self, "_rearm_brake_held", False))
        raise ValueError(f"unknown yield condition {name!r}")

    def _owner_may_hold(self, key: str, owner: str) -> bool:
        """May ``owner`` hold ``key`` right now (the Actuator's policy).

        Only the throttle has yields. A pitch or roll lease always counts: its
        owners give the axis up by releasing (ADR 148, ADR 163), not by a policy
        turning."""
        if key != AFTERBURNER_KEY:
            return True
        return not any(self._yield_condition(c)
                       for c in self._THROTTLE_YIELDS.get(owner, ()))

    def _may_hold_key(self, key: str, requester: str) -> bool:
        """ADR 139 D4's single arbitration point for the shared throttle and
        airbrake keys, now a lookup into ``_THROTTLE_YIELDS`` (CR-018-09 Phase 2).

        ADR 139 D4 replicated each site's gate rather than normalizing them; the
        table keeps those gates exactly, with the two later decisions: CR-018-07
        (the afterburner evade yields to a takeover) and CR-018-08 (and to an
        emergency climb). Every condition is key-independent.
        """
        try:
            owner = self._REQUESTER_OWNER[requester]
        except KeyError:
            raise ValueError(f"_may_hold_key: unknown requester {requester!r}") from None
        return self._owner_may_hold(key, owner)

    def _climb_key(self, key: str, press: bool, action: str = "climb"):
        """Press/release one climb-family key, honoring simulate mode."""
        if self._simulate_os_input:
            self._record_action_intent(
                "key_press" if press else "key_release", key=key, action=action)
            return
        if not keyboard_module:
            return
        try:
            if press:
                _actuator.press(key, action, focus_gate=False)
            else:
                _actuator.release(key, action)
        except Exception:
            if press:
                logger.exception("Controller: %s press failed for '%s'", action, key)

    def start_spawn_guard(self):
        """ADR 076 d1: hold NOSE_UP from death detection until the spawn
        hands off — the aircraft's first frames of life are already pitching
        up, closing the reaction gap no perception-gated tactic can close.

        Called by the respawn flow when it latches a death. Non-blocking and
        idempotent while the thread is alive (the ADR 070 d8 pattern). Inert
        by construction while the respawn screen is up: flight keys do
        nothing while the aircraft does not exist.
        """
        if not self._spawn_guard_enabled:
            return
        # SAF-001: a respawn in manual (SAF-001.4: an Enter takeover holds
        # through deaths) is the operator's life. The guard used to start
        # anyway and press nose-up once before its own state check ended it
        # 0.3 s later (2026-12-06 07:31:27, 07:32:00). GAME_BATTLE_EJECT is
        # not refused: an eject death hands back to GAME_BATTLE as the eject
        # thread ends, and the guard then runs for wingman's life.
        if getattr(self._analyzer, "game_state", None) == GameState.GAME_BATTLE_MANUAL:
            logger.info("Controller: spawn guard not started — manual takeover, "
                        "no nose-up (SAF-001)")
            return
        if self._spawn_guarding.is_set():
            logger.debug("Controller: spawn guard already in progress")
            return
        self._spawn_guarding.set()
        self._sg_stop.clear()
        self._sg_alive_deadline = None
        # ADR 191 D4: an acs life with a target watch spawns level. The guard
        # still runs, to find the moment the aircraft is in the world and open
        # the watch there, but presses nothing: its pulses had the nose at +90
        # and the speed at 285 kph 2.4 s after the hand-off (2026-11-18 12:10:48).
        self._sg_watch_only = self._acs_spawn_watch_only and self._target_watch_applies()
        if self._sg_watch_only:
            logger.info("\033[95m🛫 SPAWN GUARD — watch only, no nose-up: the life "
                        "looks for a target first (ADR 191)\033[0m")
            # ADR 191 D5: a climb the last life started still holds NOSE_UP
            # through the respawn screen, so the new life spawns pitching up
            # (2026-11-18 12:59:53: an 11.2 s climb stopped only at the hand-off,
            # +90 deg 1.5 s later). Whatever it was for, that life is over.
            if self._climbing.is_set():
                logger.info("Controller: spawn guard — ending the last life's climb "
                            "so the next one spawns level (ADR 191)")
                self._climb_stop.set()
        else:
            logger.info("\033[95m🛫 SPAWN GUARD — holding nose up until the "
                        "respawn hands off (cap %.0fs)\033[0m", self._sg_max_hold_s)

        def _run():
            try:
                if not self._simulate_os_input and not keyboard_module:
                    logger.error("Controller: keyboard library not available for spawn guard")
                    return
                self._run_spawn_guard()
            finally:
                self._spawn_guarding.clear()

        self._sg_thread = threading.Thread(target=_run, daemon=True)
        self._sg_thread.start()

    def is_spawn_guarding(self) -> bool:
        return self._spawn_guarding.is_set()

    def notify_spawn_alive(self):
        """ADR 076 d2: health returned in battle — start the guard's
        release-overlap window (covers the tree's re-selection latency so
        pitch input never gaps between guard and Climb tactic)."""
        if self._spawn_guarding.is_set() and self._sg_alive_deadline is None:
            self._sg_alive_deadline = time.time() + self._sg_release_overlap_s
            logger.info("Controller: spawn guard — alive, releasing in %.1fs",
                        self._sg_release_overlap_s)

    def _run_spawn_guard(self):
        """Thread body for the spawn-attitude guard (ADR 076 d1/d2, revised
        ADR 078: pulsed application + telemetry handoff).

        Applies NOSE_UP in ``pulse_s``/``observe_s`` pulses under the
        programmatic bracket ('i' is a watched manual-takeover key) — a
        continuous hold looped the live aircraft at spawn (2026-08-17:
        alive detection lags the spawn instant by seconds, and held nose-up
        at spawn speed rolled a 180 and flew out of the map). Pulses bound
        the rotation; on the inert respawn screen the duty cycle costs
        nothing.

        Releases on the first of: a FRESH telemetry sample (advancing
        stable-value timestamp = the HUD is rendering = the aircraft exists
        — beats health-confirm by ~1.5-2 s, ADR 078 d2), the alive handoff
        (notify_spawn_alive + overlap, the fallback when telemetry never
        freshens), an eject or evade starting, the FSM leaving GAME_BATTLE,
        manual takeover (the SAF-001 handler sets _sg_stop), program exit,
        or the unconditional max-hold backstop.

        The physical key-up is ownership-aware: if a climb hold is active at
        release time the OS-level release is skipped — the climb thread owns
        the key state and its own finally block releases it; releasing here
        would yank a pulse in progress (the ADR 076 d2 rule).

        @relation(SAF-001, scope=function)
        @relation(SAF-009, scope=function)
        """
        entry_ts = time.time()
        exit_reason = "stopped"
        bracketed = NOSE_UP_KEY in _WATCHED_MANEUVER_KEYS
        nose_held = False
        pulse_until = 0.0
        observe_until = 0.0
        # ADR 078 d2 baseline: any telemetry timestamp NEWER than this means
        # the HUD came back — the aircraft spawned.
        baseline_ts = self._telemetry_stable_ts()
        if bracketed:
            self._inc_programmatic_key(NOSE_UP_KEY)
        try:
            while True:
                now = time.time()
                # Pulse state machine first, so the very first iteration
                # presses immediately (observe_until starts at 0).
                if nose_held and now >= pulse_until:
                    self._climb_key(NOSE_UP_KEY, press=False, action="spawn_guard")
                    nose_held = False
                    observe_until = now + self._sg_observe_s
                elif self._sg_watch_only:
                    pass                       # ADR 191 D4: no nose-up
                elif not nose_held and now >= observe_until:
                    self._climb_key(NOSE_UP_KEY, press=True, action="spawn_guard")
                    nose_held = True
                    pulse_until = now + self._sg_pulse_s
                if self._sg_stop.wait(timeout=0.25):
                    break
                if self._exit_event is not None and self._exit_event.is_set():
                    exit_reason = "exit"
                    break
                # ADR 076 d4: eject and evade own the airframe outright.
                if self._ejecting.is_set() or self._missile_evading.is_set():
                    exit_reason = "tactic_preempt"
                    break
                if self._analyzer is not None:
                    _st = getattr(self._analyzer, "game_state", None)
                    if isinstance(_st, GameState) and _st != GameState.GAME_BATTLE:
                        exit_reason = "state_exit"
                        break
                # ADR 078 d2: fresh telemetry = the aircraft exists. Release
                # now; the Climb tactic takes pitch with its rate ceiling.
                fresh_ts = self._telemetry_stable_ts()
                if (fresh_ts is not None
                        and (baseline_ts is None or fresh_ts > baseline_ts)):
                    exit_reason = "telemetry_handoff"
                    break
                now = time.time()
                deadline = self._sg_alive_deadline
                if deadline is not None and now >= deadline:
                    exit_reason = "alive_handoff"
                    break
                if now - entry_ts >= self._sg_max_hold_s:
                    # SAF-009: the cap firing means no alive/state signal ever
                    # arrived — a perception fault, not a normal exit.
                    logger.warning(
                        "Controller: spawn guard max hold (%.0fs) reached — "
                        "releasing without handoff", self._sg_max_hold_s)
                    exit_reason = "max_hold"
                    break
        finally:
            _release_started = time.time()
            # Always end the lease (ADR 151 D6): the key stays down while a
            # climb still holds it. Skipping this release when a climb ran, as
            # the guard did before the pitch keys were leased, left its lease
            # behind and latched nose-up (2026-10-24, the aircraft
            # looped from +16 to -90 deg).
            self._climb_key(NOSE_UP_KEY, press=False, action="spawn_guard")
            _release_span = time.time() - _release_started
            if bracketed:
                self._arm_release_grace(NOSE_UP_KEY, span_s=_release_span)
                self._dec_programmatic_key(NOSE_UP_KEY)
        if exit_reason == "telemetry_handoff" and self._target_watch_applies():
            # ADR 191: the aircraft is in the world; its target watch starts now.
            self.arm_start_watch("respawn")
        logger.info("Controller: spawn guard complete (%s, %.1fs)",
                    exit_reason, time.time() - entry_ts)

    def _telemetry_stable_ts(self) -> "float | None":
        """Timestamp of the analyzer's current telemetry stable value, or
        None when unavailable (no analyzer, no snapshot, stale double)."""
        if self._analyzer is None:
            return None
        get_telemetry = getattr(self._analyzer, "get_telemetry", None)
        if get_telemetry is None:
            return None
        try:
            snap = get_telemetry()
        except Exception:
            return None
        if snap is None or not snap.altitude_fresh():
            return None
        alt_signal = snap.altitude
        if alt_signal is None or alt_signal.stable_value is None:
            return None
        return alt_signal.ts

    def _run_climb_hold(self, exit_alt: float, cap_s: float,
                        fuel_floor_pct: float = 0.0,
                        exit_lead_s: float = 0.0,
                        emergency: bool = False):
        """Thread body for climb_mode: pulse-and-observe pitch, poll altitude.

        AFTERBURNER is held while fuel stays above ``fuel_floor_pct``
        (ADR 075): the sustain climb passes the evade reserve (so a missile
        alert always finds burner fuel waiting), the emergency climb passes 0
        (terrain outranks the reserve). At the floor the key is released —
        holding at 0% blocks the game's recharge — and re-pressed only after
        the rearm margin refills. Unknown fuel changes nothing (freeze
        policy). NOSE_UP is applied in ``pitch_pulse_s`` pulses and re-applied
        only after ``pulse_observe_s`` AND only while the telemetry climb rate
        is below ``min_climb_rate`` or unknown — a continuously held nose-up
        LOOPS the aircraft instead of climbing it (2026-08-15 evidence:
        60 s held, altitude oscillated 1650-2400 with zero net gain). The
        eject dive controller's pulse/observe pattern, inverted.

        ``emergency`` (live-measured 2026-09-09: a dive that reached -807 m/s
        outran the routine cadence and crashed): removes the
        ``pulse_observe_s`` gap between pulses — each pulse still ends and
        reassesses rate/ceiling before the next one starts (so a recovered
        rate or a hit pitch ceiling still stops or reverses it; the
        oscillation risk above is a continuously HELD key with no
        reassessment, not a tightened pulse cadence), it just no longer waits
        idle between pulses. While the flight path is steeper than
        ``emergency_airbrake_below_deg`` it also holds AIRBRAKE_KEY in place
        of the afterburner, to shed the dive's speed directly rather than only
        fighting it with pitch. Shallower than that, or with no angle yet, the
        nose-up carries the afterburner (ADR 159, operator 2026-10-05): braking
        a shallow dive took 1100 KPH to 250 KPH in 6 s, and 47 of 54 stall
        trips in one session followed it.

        @relation(SAF-001, scope=function)
        @relation(SAF-008, scope=function)
        """
        entry_ts = time.time()
        exit_reason = "stopped"
        last_counted_ts = 0.0
        confirm_streak = 0
        pitch_held: "str | None" = None
        pulse_until = 0.0
        observe_until = 0.0
        last_rate = None
        last_angle = None   # ADR 081: flight-path angle from the same sample
        last_speed = None   # cycle 21: speed (KPH) from the same sample
        prev_angle = None   # ADR 086 d7: previous sample, for the pitch rate
        prev_angle_ts = None
        pitch_rate = None   # deg/s between the last two angle samples
        ab_held = False
        above_target = False   # ADR 083 d3: latches on the first at-target read
        alt: "float | None" = None   # freshest known altitude, for the pitch
                                      # gate below — deliberately NOT the
                                      # above_target latch (see its use site)
        # ADR 137 D9: the loop's OWN last-applied emergency state — refreshed
        # each iteration against `self._climb_emergency_requested`, which
        # BehaviorTreeHandler._update_climb keeps current for as long as this
        # hold stays RUNNING. Before D9 this hold only ever saw the value
        # frozen into the `emergency` parameter at thread start.
        emergency_now = bool(emergency)
        routine_max_pitch, routine_max_rate, routine_pulse_s = self._climb_limits_in_play()
        own_limits = ((routine_max_pitch, routine_max_rate, routine_pulse_s)
                      != (self._climb_max_pitch_deg, self._climb_max_rate, self._climb_pulse_s))
        # ADR 148: when a hard-emergency hold first finds itself in GAME_BATTLE_EJECT
        # with a pursuit flying, this is the time it started flying through it. None
        # until then. Once set the hold stays in that mode until it finishes, the
        # pursuit or the state ends, or recovery_max_s runs out, even if the emergency
        # itself clears first: releasing the moment the descent stops would hand a
        # low aircraft straight back to a chase that dives.
        recovery_since: "float | None" = None

        # NOSE_UP and NOSE_DOWN (ADR 076 d3 ceiling) are watched maneuver
        # keys — same programmatic bracket as the evade hold (d4), held
        # across all pulses so XTest auto-repeats are never read as a manual
        # takeover.
        def _at_pitch_ceiling() -> bool:
            """True when the nose is at, or is predicted to reach, the ceiling.

            ADR 086 d7. Telemetry lands roughly every 3s while a lit burner
            rotates the airframe at ~11deg/s, so testing the CURRENT angle
            against the ceiling always reacts a full sample too late: a
            relight at +57deg was at +90deg before the next read (2026-08-21
            ). Same lead-prediction pattern ADR 083 d1 applies to
            altitude, for the same reason.

            Falls back to the current angle when no rate is known yet.
            """
            limit = self._climb_max_pitch_deg if emergency_now else routine_max_pitch
            if limit is None or last_angle is None:
                return False
            ceiling = float(limit)
            if last_angle >= ceiling:
                return True
            if pitch_rate is None or pitch_rate <= 0:
                return False
            return last_angle + pitch_rate * self._climb_pitch_lead_s >= ceiling

        def _steep_dive(angle: "float | None") -> bool:
            """True when the path is steep enough for the airbrake (ADR 159).

            An unknown angle is not a steep dive: the nose-up then carries the
            afterburner, which is what the operator asked for.
            """
            limit = self._climb_brake_below_deg
            return limit is not None and angle is not None and angle < float(limit)

        def _brake_release_why(angle: float, speed: "float | None") -> str:
            """The release line's reason: the dive ended, or it is neither steep
            nor fast any more (a release reads one or the other, never both)."""
            if angle >= 0:
                return "path %+.0f deg is no longer a dive" % angle
            if speed is None or self._climb_brake_above_kph is None:
                return "path %+.0f deg is no longer a steep dive" % angle
            return ("path %+.0f deg is no longer a steep dive and %.0f KPH is slow "
                    "enough" % (angle, speed))

        def _fast_dive(angle: "float | None", braking: bool) -> bool:
            """True while a dive is too fast to pull out of (Code Review 019
            cycle 21). Over the emergency climbs of 2026-10-17 the nose came up
            a median 21 deg/s at 400-599 KPH, 7 at 800-999, 5 at 1000-1199 and
            3 at 1200-1399, while the burner the nose-up carries in a dive
            shallower than the steep-dive limit added speed (1067 to 1459 KPH
           ). Braking starts at or above
            ``emergency_airbrake_above_kph`` and, once on, holds while the speed
            stays above ``emergency_airbrake_release_kph``: well clear of the
            stall the old any-dive rule caused (ADR 159: 1116 KPH to 266).
            """
            above = self._climb_brake_above_kph
            if above is None or angle is None or angle >= 0 or last_speed is None:
                return False
            release = self._climb_brake_release_kph
            floor = float(release) if (braking and release is not None) else float(above)
            return last_speed > floor if braking else last_speed >= floor

        guarded_keys = tuple(k for k in (NOSE_UP_KEY, NOSE_DOWN_KEY, AFTERBURNER_KEY)
                             if k in _WATCHED_MANEUVER_KEYS)
        for _key in guarded_keys:
            self._inc_programmatic_key(_key)
        try:
            fuel = self._read_fuel_pct()
            # The hold's own `last_angle` is None until its first fresh sample,
            # up to 3 s away, so the start reads the path the HUD already has.
            _entry_angle = self._telemetry_path_angle_deg() if emergency_now else None
            if _steep_dive(_entry_angle):
                # ADR 137: airbrake and afterburner cancel each other out
                # (operator observation, 2026-09-09 — drag vs. thrust working
                # against each other) — while the airbrake is held the
                # afterburner stays off regardless of fuel level. The
                # fuel-floor/incoming-missile logic below is skipped for the
                # same reason, including the ADR 088 missile override:
                # outrunning a missile is moot if holding afterburner also
                # cancels the airbrake that is trying to keep the aircraft off
                # the ground in the first place.
                self._climb_key(AIRBRAKE_KEY, press=True, action="climb_emergency")
                self._climb_emergency_active = True
                # Phase 2: cruise or the evade may hold a throttle lease; they
                # yield to this, so the burn goes now, not on their next tick.
                _actuator.reevaluate(AFTERBURNER_KEY)
                logger.info("Controller: climb — EMERGENCY: path %+.0f deg is a steep "
                            "dive: airbrake held, afterburner suppressed "
                            "(cruise-afterburner yields too)", _entry_angle)
            elif own_limits and not emergency_now and self._burner_speed_cap_holds(None):
                # ADR 171: over the jet's burner speed cap, no burner; the poll
                # below lights it once the speed is back under the rearm speed.
                self._climb_burner_cut = True
                logger.info("Controller: climb — over the burner's speed cap, starting "
                            "without afterburner (ADR 171)")
            elif fuel is None or fuel > fuel_floor_pct:
                self._climb_key(AFTERBURNER_KEY, press=True)
                ab_held = True
            else:
                logger.info(
                    "Controller: climb — fuel %d%% at/below floor %.0f%% — "
                    "starting without afterburner", fuel, fuel_floor_pct)

            while not self._climb_stop.wait(timeout=0.25):
                if self._exit_event is not None and self._exit_event.is_set():
                    break
                # ADR 137 D9: re-read the tree's CURRENT verdict every
                # iteration instead of only ever acting on the value frozen in
                # at thread start — the "Third Live Trial" gap, where an
                # already-running hold never learned its emergency status had
                # changed mid-hold. Measured live twice, 2026-09-10/.
                _requested_emergency = self._climb_emergency_requested
                if _requested_emergency != emergency_now:
                    # The pulse cadence follows `emergency_now` at once. The
                    # airbrake follows it through the steep-dive rule just
                    # below: an escalation brakes only a steep dive, and a
                    # de-escalation always lets go (ADR 159).
                    if _requested_emergency:
                        logger.warning(
                            "Controller: climb — emergency ESCALATED mid-hold "
                            "(ADR 137 D9) — nose-up pulses with no observe gap")
                    else:
                        logger.warning(
                            "Controller: climb — emergency CLEARED mid-hold "
                            "(ADR 137 D9) — resuming normal fuel-floor logic")
                    emergency_now = _requested_emergency
                # Brake only in a steep dive (ADR 159, operator 2026-10-05:
                # "when it applies nose up it should activate afterburner to
                # prevent stall"). The rule before this one braked whenever the
                # path pointed down (ADR 148 amendment, 2026-10-02), and that
                # was the stall: over 6 s, 1116 KPH at -22 deg, 624 at
                # -31, 266 at +3. Steeper than `emergency_airbrake_below_deg`
                # the airbrake goes on and the burner off; shallower it comes
                # off and the fuel logic below lights the burner.
                # No angle keeps the current state: a `Nose: n/a`
                # read at 18 kph near vertical put the airbrake back on.
                if last_angle is None:
                    _braking = emergency_now and self._climb_emergency_active
                else:
                    _braking = emergency_now and (
                        _steep_dive(last_angle)
                        or _fast_dive(last_angle, self._climb_emergency_active))
                if _braking != self._climb_emergency_active:
                    if _braking:
                        # Airbrake and afterburner cancel each other out (ADR
                        # 137 D1/D3), so the burner comes down before the
                        # airbrake goes up.
                        if ab_held:
                            self._climb_key(AFTERBURNER_KEY, press=False)
                            ab_held = False
                        self._climb_key(AIRBRAKE_KEY, press=True,
                                        action="climb_emergency")
                        self._climb_emergency_active = True
                        _actuator.reevaluate(AFTERBURNER_KEY)   # as at the start
                        logger.info("Controller: climb — path %+.0f deg %s: airbrake "
                                    "on, afterburner off", last_angle,
                                    "is a steep dive" if _steep_dive(last_angle)
                                    else "at %.0f KPH is too fast to pull out of" % last_speed)
                    else:
                        self._climb_key(AIRBRAKE_KEY, press=False,
                                        action="climb_emergency")
                        self._climb_emergency_active = False
                        # A still-requested emergency reaches here only on a
                        # known angle; no angle keeps the brake (above).
                        logger.info("Controller: climb — %s: airbrake released, "
                                    "afterburner allowed",
                                    _brake_release_why(last_angle, last_speed)
                                    if emergency_now else "emergency cleared")
                # ADR 171: under a jet's own limits a routine climb's burner goes
                # out at the pitch limit, and the relight below waits until the
                # nose is back under it (ADR 086 d6). Lit, it carried 11 of 31
                # routine J-20 climbs past 45 deg through the pushes, and 7 of
                # them past 6,500 m (2026-11-02). Incoming keeps it (ADR 088).
                if (own_limits and not emergency_now and ab_held
                        and not self._climb_emergency_active and not self._incoming_now()):
                    if _at_pitch_ceiling():
                        cut_why = "path %s at the pitch limit" % (
                            "n/a" if last_angle is None else "%+.0f deg" % last_angle)
                    elif self._burner_speed_cap_holds(last_speed):
                        cut_why = "%s over the burner's speed cap" % (
                            "n/a" if last_speed is None else "%.0f KPH" % last_speed)
                    else:
                        cut_why = None
                    if cut_why:
                        self._climb_key(AFTERBURNER_KEY, press=False)
                        ab_held = False
                        self._climb_burner_cut = True
                        # Cruise's lease yields to the cut (its policy): lift the key
                        # now, not on cruise's next tick (1.5 s).
                        _actuator.reevaluate(AFTERBURNER_KEY)
                        logger.info("Controller: climb — %s, afterburner cut (ADR 171)", cut_why)
                # ADR 075 burner gate: release at the floor (a held key at 0%
                # blocks recharge; the sustain floor keeps the evade reserve),
                # re-press only after the rearm margin refills. ADR 137:
                # entirely skipped while the airbrake is held — see above.
                fuel = self._read_fuel_pct()
                # ADR 139 D4: explicit consolidation-point call — always True
                # today (climb has no manual-takeover check of its own; see
                # `_may_hold_key`), kept visible so a future change to the
                # shared gate is not silently bypassed here.
                if (fuel is not None and not self._climb_emergency_active
                        and self._may_hold_key(AFTERBURNER_KEY, requester="climb")):
                    _incoming = self._incoming_now()
                    if ab_held and fuel <= fuel_floor_pct and not _incoming:
                        self._climb_key(AFTERBURNER_KEY, press=False)
                        ab_held = False
                        logger.info(
                            "Controller: climb — fuel %d%% reached floor %.0f%% "
                            "— afterburner released (recharge/reserve)",
                            fuel, fuel_floor_pct)
                    elif not ab_held and _incoming and fuel > 0:
                        # ADR 088: outrunning a missile outranks every reserve
                        # policy. Overrides the ADR 075 floor and the ADR 083 d3
                        # above-target cut, down to (not including) empty —
                        # at 0% the burner produces no thrust and a held key
                        # blocks recharge, so that ADR 075 limit still stands.
                        self._climb_key(AFTERBURNER_KEY, press=True)
                        ab_held = True
                        logger.info(
                            "Controller: climb — INCOMING, afterburner forced on "
                            "(fuel %d%%, reserve floor %.0f%% overridden)",
                            fuel, fuel_floor_pct)
                    elif (not ab_held
                            and not above_target   # ADR 083 d3: never relight above target
                            # ADR 086 d6: nor while over-angled. ADR 083 d3
                            # found "the pitch ceiling fighting a lit burner"
                            # is what strands high-angle stretches; the target
                            # gate only closes that for the above-target case.
                            # Below target and over the ceiling is the same
                            # trap: relighting at +64deg drove 64->90deg and a
                            # speed collapse 1241->392 (2026-08-21).
                            and not _at_pitch_ceiling()   # ADR 086 d7
                            and not (own_limits and not emergency_now
                                     and self._burner_speed_cap_holds(last_speed))   # ADR 171
                            and fuel >= fuel_floor_pct + self._fuel_rearm_margin):
                        self._climb_key(AFTERBURNER_KEY, press=True)
                        ab_held = True
                        logger.info(
                            "Controller: climb — %s — afterburner re-engaged",
                            "back under its limits" if self._climb_burner_cut
                            else "fuel recovered to %d%%" % fuel)
                        self._climb_burner_cut = False
                # Yield the airframe to higher-priority tactics that started
                # after this hold (the ADR 070 d11 time-asymmetry).
                if self._ejecting.is_set():
                    logger.info("Controller: climb — eject started, releasing keys")
                    exit_reason = "eject_preempt"
                    break
                if self._missile_evading.is_set():
                    logger.info("Controller: climb — missile evade started, releasing keys")
                    exit_reason = "evade_preempt"
                    break
                # SAF-001 backstop: the takeover handler stops this hold, but
                # the FSM can leave GAME_BATTLE without it (a forced state
                # reset, a match end) — a climb must never keep flying an
                # airframe the state machine says wingman no longer owns.
                if self._analyzer is not None:
                    _st = getattr(self._analyzer, "game_state", None)
                    if isinstance(_st, GameState) and _st != GameState.GAME_BATTLE:
                        # ADR 148: a pursuit lives in GAME_BATTLE_EJECT and DOES own
                        # the airframe, so a dive recovery there is wingman flying
                        # it, not flying something wingman lost. Only that one case
                        # is exempt; the operator's takeover moves the state to
                        # GAME_BATTLE_MANUAL and the pursuit ends, so SAF-001 stands.
                        # pursuit_mode.crash_recovery (operator, 2026-10-02) keeps this
                        # with dive_safety off, for the hard emergency only. It hands
                        # the chase back once the emergency has cleared AND the path
                        # points up: clearing alone would return a still-falling
                        # aircraft to a chase that dives (the latch's reason below).
                        _recovering = (_st == GameState.GAME_BATTLE_EJECT
                                       and self._pursuing.is_set()
                                       and (self._pursuit_dive_safety
                                            or self._pursuit_crash_recovery)
                                       and self._pursuit_recovery_max_s > 0
                                       and (recovery_since is not None or emergency_now))
                        # Operator, 2026-10-02: a fresh path at or above level
                        # hands back whatever the tree's 3-read mean still says; that
                        # lag kept holds pulling to +90 deg at 132-245 kph. With no
                        # angle, the cleared emergency and a climbing rate still do.
                        _climbing_now = (last_angle >= 0.0 if last_angle is not None
                                         else (not emergency_now and last_rate is not None
                                               and last_rate >= 0.0))
                        # Operator, 2026-10-08: the recovery flies only while the
                        # pursuit has nothing in view, so a target, a resupply
                        # marker, a control point or the crown that comes into
                        # view takes the airframe back.
                        _objective = (self._pursuit_objective_in_view()
                                      if _recovering and recovery_since is not None
                                      and not self._pursuit_dive_safety else None)
                        # Code Review 019 cycle 25: not while two terrain warnings
                        # agree (live: the agreement's recovery was handed
                        # back after 0.3 s for the resupply marker, and restarted).
                        # ADR 172: in a `holdoff` round the resupply marker takes it.
                        if (_objective is not None
                                and self._agreement_breaks_holdoff(_objective)):
                            _objective = None
                        # Code Review 019 cycle 36: nor while a severe pull-out
                        # alarm stands.
                        if _objective is not None and self._pullout_breaks_holdoff():
                            _objective = None
                        # ADR 181: in a `hold` round a target in view takes the
                        # airframe back whatever the warnings say.
                        # ADR 192: not while that severe pull-out alarm stands.
                        if (_recovering and recovery_since is not None
                                and self.pursuit_holds_target()
                                and not self._pullout_breaks_holdoff()):
                            _objective = "target"
                        # ADR 214: nor while a known-air escape holds the airframe.
                        if _objective is not None and self.terrain_escape_active():
                            if time.time() - self._escape_kept_log_ts >= 5.0:
                                self._escape_kept_log_ts = time.time()
                                logger.info("Controller: climb — the %s is in view, kept "
                                            "climbing: the known-air escape holds (ADR 214)",
                                            _objective)
                            _objective = None
                        if _objective is not None:
                            logger.info(
                                "Controller: climb — the pursuit has the %s in view "
                                "after %.1fs, handing the airframe back to the chase",
                                _objective, time.time() - recovery_since)
                            exit_reason = "objective_in_view"
                            break
                        # ADR 174 revision 2: a path pointing up is not clear while
                        # the map still says climb (the wall rises faster than it).
                        if (_recovering and recovery_since is not None
                                and _climbing_now
                                and not self._pursuit_dive_safety
                                and not self._map_climb_wanted()):
                            logger.info(
                                "Controller: climb — crash no longer predicted after "
                                "%.1fs (path %s), handing the airframe back to the chase",
                                time.time() - recovery_since,
                                "n/a" if last_angle is None else "%+.0f deg" % last_angle)
                            exit_reason = "crash_cleared"
                            break
                        if _recovering and recovery_since is None:
                            recovery_since = time.time()
                            self._pursuit_recovery.set()
                            logger.info(
                                "Controller: climb — hard emergency inside a pursuit: "
                                "flying through %s and the chase yields (ADR 148, cap %.0fs)",
                                _st.name, self._pursuit_recovery_max_s)
                        elif _recovering and (time.time() - recovery_since
                                              >= self._pursuit_recovery_max_s):
                            logger.warning(
                                "Controller: climb — pursuit recovery cap (%.0fs) reached, "
                                "handing the airframe back to the chase",
                                self._pursuit_recovery_max_s)
                            exit_reason = "recovery_cap"
                            break
                        if not _recovering:
                            logger.info("Controller: climb — game state %s, releasing keys",
                                        _st.name)
                            exit_reason = "state_exit"
                            break
                now = time.time()
                if now - entry_ts >= cap_s:
                    logger.warning(
                        "Controller: climb max duration (%.0fs) reached — "
                        "releasing without altitude confirmation", cap_s)
                    exit_reason = "max_climb"
                    break

                # Pitch pulse state machine (never blocks the poll cadence).
                # ADR 081 d1 first: at or above max_pitch_deg the aircraft is
                # over-angled and the RATE floor gives the wrong answer (near
                # vertical, speed bleeds, the rate decays, and the floor
                # would pulse MORE nose-up — the fly-backwards-out-of-map
                # mechanism, stall observed at speed 26 / 9250 m). Then
                # ADR 076 d3 two-sided rate authority: below min_climb_rate
                # → nose-up; above max_climb_rate → nose-down; between the
                # bands no input. Unknown angle/rate keeps legacy behavior.
                if pitch_held is not None and now >= pulse_until:
                    self._climb_key(pitch_held, press=False)
                    pitch_held = None
                    # ADR 137: no idle gap between pulses — the next loop
                    # tick re-checks rate/ceiling and re-pulses at once.
                    #
                    # Operator-caught live (crash, nose oscillating
                    # +90/-90/+90 until impact): that rule assumes the
                    # re-check has real telemetry to act on. Right after a
                    # fresh respawn, `last_angle` is still None for the
                    # first several seconds (the telemetry_handoff gap) —
                    # with Phase 1's altitude floor forcing an EMERGENCY
                    # climb the instant a respawn lands below it, this
                    # hold's very first pulses routinely land in that blind
                    # window. Two back-to-back blind NOSE_UP pulses (1.5s
                    # each, zero gap) ran before this incident's first real
                    # telemetry sample arrived, by which point the aircraft
                    # was already AT the pitch ceiling — nothing had been
                    # there yet to check it against. `_at_pitch_ceiling()`
                    # (ADR 086 d7) cannot protect against an angle it has
                    # never been given. Blind pulsing still has to happen (a
                    # genuinely low respawn still needs to climb), but it
                    # must not compound blind — give a real sample a chance
                    # to land before committing to a second one, same as the
                    # non-emergency gap already does. Once telemetry is live
                    # (`last_angle is not None`), the zero-gap rule is
                    # unchanged.
                    observe_until = (
                        now if emergency_now and last_angle is not None
                        else now + self._climb_observe_s)
                elif pitch_held is None and now >= observe_until:
                    if _at_pitch_ceiling():   # ADR 086 d7 (was: current angle only)
                        pitch_held = NOSE_DOWN_KEY
                    elif last_rate is None or last_rate < self._climb_min_rate:
                        # HLDD 001 / live 2026-09-17: once this hold has
                        # already confirmed the target altitude is met, an
                        # unknown or low rate must not keep defaulting to
                        # MORE nose-up — measured live (7157m -> 1241m in
                        # ~6s) when a terrain-ahead escalation mid-hold
                        # (ADR 137 D9) kept re-pulsing nose-up with no
                        # observe gap while rate stayed unknown, well after
                        # altitude had already reached the target.
                        #
                        # Deliberately checks the FRESHEST altitude here,
                        # not the `above_target` latch the afterburner cut
                        # above uses — that latch is one-way by design (ADR
                        # 083 d3: "removing the energy source is the
                        # physical fix for a zoom climb", so the burner
                        # should never relight once cut). Pitch input has
                        # the opposite requirement: live 2026-09-18 measured
                        # a real, severe dive (6025m -> 294m in ~12s, nose
                        # pinned near -90 degrees) where the hold's very
                        # first sample was still fractionally above the
                        # 5000m sustain target, latching above_target True
                        # before the dive had even shown up in telemetry —
                        # every nose-up pulse for the rest of that fatal
                        # dive was then suppressed by the same one-way
                        # latch, with only the single pre-telemetry pulse
                        # ever firing (confirmed via
                        # "Controller: climb pitch pulse" log count: 1,
                        # at the very start, none after). Re-deriving the
                        # comparison from the current `alt` each time — not
                        # a latch — means nose-up resumes the moment the
                        # aircraft is genuinely back below target, which is
                        # exactly when it is needed most.
                        if not (alt is not None and alt >= exit_alt):
                            pitch_held = NOSE_UP_KEY
                    elif last_rate > float(
                            (self._climb_max_rate if emergency_now else routine_max_rate)
                            or float("inf")):
                        pitch_held = NOSE_DOWN_KEY
                    if pitch_held is not None:
                        self._climb_key(pitch_held, press=True)
                        if emergency_now:
                            pulse_s = self._climb_pulse_s
                        elif pitch_held == NOSE_DOWN_KEY:
                            pulse_s = _down_pulse_s(last_angle, routine_max_pitch,
                                                    routine_pulse_s, self._climb_pulse_s)
                        else:
                            pulse_s = routine_pulse_s
                        pulse_until = now + pulse_s
                        logger.debug(
                            "Controller: climb pitch pulse (%s, rate=%s, angle=%s)",
                            "up" if pitch_held == NOSE_UP_KEY else "down",
                            last_rate, last_angle)

                if self._analyzer is None:
                    continue
                try:
                    snap = self._analyzer.get_telemetry()
                except Exception:
                    logger.exception("Controller: climb telemetry poll failed")
                    continue
                if snap is None or not snap.altitude_fresh():
                    continue   # blind: neither counts nor resets (freeze)
                alt_signal = snap.altitude
                alt = alt_signal.stable_value
                sig_ts = alt_signal.ts
                if alt is None or sig_ts is None or sig_ts <= last_counted_ts:
                    continue   # stale sample already counted (d5)
                last_counted_ts = sig_ts
                _angle_fn = getattr(snap, "pitch_angle_deg", None)
                _new_angle = _angle_fn() if callable(_angle_fn) else None
                # Code Review 019 cycle 35: a path that clamps or turns faster
                # than an airframe can is a misread, and so are its rate and its
                # predicted altitude. Acting on them pushed the nose down in dive
                # recoveries: of 144 nose-down pulses in emergency climbs on five
                # logs of 2026-10-18, 80 came at a clamped +90 deg (rates of +330
                # to +412 m/s, the rebound of an altitude misread), and 25 of the
                # 61 crashes during an emergency climb had one. The sample is
                # skipped; the last plausible one keeps steering.
                if _new_angle is not None and path_is_misread(
                        _new_angle, prev_angle,
                        None if prev_angle_ts is None else sig_ts - prev_angle_ts,
                        getattr(getattr(snap, "speed", None), "stable_value", None)):
                    # ADR 171: under a jet's own limits, a routine climb's steep
                    # misread is the altitude catching up after a freeze, at the
                    # climb's steepest. Skipped, it blinded the limit: of 25
                    # crossings of 6,500 m on 2026-11-02, the 13 after one peaked
                    # at a median 8,611 m and 7 passed 9,000 m; the 12 without,
                    # 7,396 m and none. It counts as the limit, so the routine
                    # pulse pushes. Emergencies keep the skip (above).
                    steep = (own_limits and not emergency_now
                             and routine_max_pitch is not None
                             and _new_angle >= float(routine_max_pitch))
                    if steep:
                        last_angle = float(routine_max_pitch)
                    logger.debug(
                        "Controller: climb — path %+.0f deg (rate %s) after %s is a "
                        "misread, %s", _new_angle,
                        getattr(alt_signal, "rate", None),
                        "n/a" if prev_angle is None else f"{prev_angle:+.0f} deg",
                        "taken as the limit (ADR 171)" if steep else "held")
                    continue
                # ADR 171: a stalled altitude reading gives a rate of exactly 0, and
                # the law takes that for "not climbing" and pulls up. On the J-20,
                # which climbs at 300 m/s, that pull went vertical twice
                # ("up, rate=0.0, angle=0.0"). A zero straight
                # after a climbing read is skipped like a misread.
                if (own_limits and getattr(alt_signal, "rate", None) == 0.0
                        and last_rate is not None and last_rate > self._climb_min_rate):
                    logger.debug("Controller: climb — rate 0 straight after %+.0f m/s is a "
                                 "stalled reading, held", last_rate)
                    continue
                last_rate = getattr(alt_signal, "rate", None)
                # ADR 086 d7: pitch rate across consecutive angle samples.
                if _new_angle is not None:
                    if prev_angle is not None and prev_angle_ts is not None:
                        _dt = sig_ts - prev_angle_ts
                        if _dt > 0:
                            pitch_rate = (_new_angle - prev_angle) / _dt
                    prev_angle, prev_angle_ts = _new_angle, sig_ts
                last_angle = _new_angle
                _speed_signal = getattr(snap, "speed", None)
                last_speed = getattr(_speed_signal, "stable_value", None)
                # ADR 083 d3: at or above target, thrust stops — one fresh
                # read, no debounce. Removing the energy source is the
                # physical fix for a zoom climb; the pitch ceiling fighting
                # a lit burner is what left 59% of high-angle stretches
                # stalled (2026-08-19). Independent of the ADR 075 fuel
                # gate, which keeps its floor/rearm behaviour below target.
                if alt >= exit_alt and not above_target:
                    above_target = True
                    if ab_held and self._incoming_now():
                        # ADR 088: this is the cut observed stranding an evade
                        # (2026-08-22, burner cut 1.7s after the
                        # manoeuvre limit released with incoming still present).
                        logger.info(
                            "Controller: climb — reached target alt %.0f but "
                            "INCOMING — holding afterburner", exit_alt)
                    elif ab_held:
                        self._climb_key(AFTERBURNER_KEY, press=False)
                        ab_held = False
                        logger.info(
                            "Controller: climb — reached target alt %.0f "
                            "— afterburner cut", exit_alt)
                # ADR 083 d1: compare the PREDICTED altitude at the next
                # sample. Telemetry lands every ~3 s and a burner climb
                # covers ~1350 m in that time, so testing the current value
                # against the target builds ~2700 m of overshoot into the
                # exit (measured median 2401 m). Releasing a sample early
                # lets momentum carry the aircraft to the target instead of
                # past it. Unknown rate contributes nothing (freeze policy)
                # and the confirm_reads debounce still applies.
                predicted = alt
                if exit_lead_s > 0.0 and last_rate is not None:
                    predicted = alt + (last_rate * exit_lead_s)
                if predicted >= exit_alt:
                    confirm_streak += 1
                    if confirm_streak >= self._climb_confirm_reads:
                        exit_reason = "altitude_recovered"
                        break
                else:
                    confirm_streak = 0
        finally:
            _release_started = time.time()
            # Roll first: the SAF-010 exit push below is a pitch manoeuvre, and
            # flying it while still rolling is not the flyable handback ADR 086
            # specifies. Balance the bracket only if this loop actually took it,
            # or the programmatic count goes negative and every later operator
            # press of 'l' is mistaken for an echo.
            self._climb_key(NOSE_UP_KEY, press=False)
            self._climb_key(AFTERBURNER_KEY, press=False)
            self._climb_burner_cut = False
            # Only a hold that braked lets the airbrake go: most emergency
            # holds never press it now (ADR 159), and the key is not leased.
            if self._climb_emergency_active:
                self._climb_key(AIRBRAKE_KEY, press=False, action="climb_emergency")
                self._climb_emergency_active = False
            # ADR 086 d1 / SAF-010: nose down into the flyable band BEFORE
            # going neutral. Burner off first (above), so the push is not
            # fighting thrust — the ADR 083 d3 finding.
            #
            # Operator-caught live (crash, nose oscillating
            # +90/-90/+90 until impact): this hold's own exit_above_alt can
            # be reached while a broader emergency floor (Phase 1's altitude
            # floor) is still below — the tree re-selects Climb and a fresh
            # hold starts pushing NOSE_UP again within one tick. The
            # unconditional push here ran anyway, so the very next hold
            # immediately fought its own nose-down with a fresh nose-up —
            # logged as a swing from +10deg to -24deg in 1.5s, then
            # continued oscillating for ~24s while speed bled to 9-12 KPH
            # near the ground, ending in a crash. `self.
            # _climb_emergency_requested` is still fresh here — `self.
            # _climbing` (this hold's own is_running_fn) is not cleared
            # until AFTER this whole function returns (climb_mode's `_run()`
            # wrapper), so BehaviorTreeHandler._update_climb keeps
            # refreshing it every tick right up to this point. If it is
            # still true, a new hold is about to start regardless of what
            # this push does — skip it rather than fight the hold that is
            # seconds (often one tick) from undoing it.
            if self._climb_emergency_requested:
                logger.info(
                    "Controller: climb exit push skipped — emergency still "
                    "active, a fresh hold is about to restart (2026-09-19)")
            else:
                self._climb_exit_push()
            self._climb_key(NOSE_DOWN_KEY, press=False)
            _release_span = time.time() - _release_started
            for _key in guarded_keys:
                self._arm_release_grace(_key, span_s=_release_span)
                self._dec_programmatic_key(_key)
        logger.info("Controller: climb complete (%s, %.1fs)",
                    exit_reason, time.time() - entry_ts)

    def is_climbing(self) -> bool:
        """True while a climb_mode hold is in progress
        (ADR 073 3.2b — the Climb leaf's is_running_fn)."""
        return self._climbing.is_set()

    def _incoming_now(self) -> bool:
        """True while an incoming-missile alert is on screen (ADR 088).

        Cheap cache read — the analyzer already maintains this for the evade
        tactic; this is a second consumer, not a second detector.

        @relation(SAF-013, scope=function)
        """
        if self._analyzer is None:
            return False
        try:
            detected, _, _ = self._analyzer.get_incoming_cache_result()
            return bool(detected)
        except Exception:
            return False   # a diagnostic read must never break the climb loop

    def _climb_exit_push(self) -> str:
        """Nose into the flyable band before the climb releases (ADR 086 d1).

        Bounded exactly as ADR 069 bounds the eject rotation — impulse plus
        observation gap, a pulse budget — because that ADR established that a
        continuously held pitch input mushes the airframe rather than rotating
        it. Stops on the first sample showing the angle inside the band.

        Blind operation is deliberate: with no telemetry this runs ONE pulse
        and returns. An unverified small nose-down is safer than an unverified
        ballistic climb, which is what the pre-ADR-086 exit left behind.

        Operator-caught live (screenshot_20260919_002537 and later): the
        original check was `angle <= target`, satisfied by ANY angle at or
        below the band — including a steep NEGATIVE angle, i.e. an actual
        dive, not the intended "gentle nose-down to a moderate climb angle"
        landing. Measured: two nose-down pulses swung the aircraft from a
        steep climb straight through level into a real -38deg dive in about
        a second; the old check accepted -38 <= +20 as success and released
        control right as the aircraft was diving. The flyable band is
        `[0, target]`, not "anything at or below target" — an angle below
        zero is an overshoot, and this now corrects it with nose-up instead
        of reporting success.

        Returns the exit reason, for the caller's log line.

        @relation(SAF-010, scope=function)
        """
        target = self._climb_exit_pitch_deg
        if target is None:
            return "disabled"
        if self._pursuing.is_set() and not self._pursuit_dive_safety:
            # HLDD 015: the pursuit flies the attitude from here, and a pulse's
            # release would drop a NOSE_DOWN the pursuit holds (the keyboard
            # library keeps one state per key, not one per tactic).
            return "pursuit"
        target = float(target)
        pulses = 0
        pitch_key = NOSE_DOWN_KEY
        while pulses < max(1, self._climb_exit_max_pulses):
            snap = self._eject_telemetry()
            angle = None
            if snap is not None:
                fn = getattr(snap, "pitch_angle_deg", None)
                angle = fn() if callable(fn) else None
            if angle is not None and 0.0 <= angle <= target:
                if pulses:
                    logger.info("Controller: climb exit — nose at %+.0fdeg "
                                "(band %+.0f) after %d pulse(s)",
                                angle, target, pulses)
                return "in_band"
            if angle is not None and angle < 0.0 and pitch_key == NOSE_DOWN_KEY:
                # Overshot past level into a dive — never push further down.
                pitch_key = NOSE_UP_KEY
                logger.warning(
                    "Controller: climb exit — overshot into a dive "
                    "(%+.0fdeg) — correcting with nose-up", angle)
            self._climb_key(pitch_key, press=True)
            interrupted = self._climb_stop.wait(timeout=self._climb_exit_pulse_s)
            self._climb_key(pitch_key, press=False)
            pulses += 1
            if interrupted or (self._exit_event is not None
                               and self._exit_event.is_set()):
                return "interrupted"
            if angle is None:
                # Blind: one pulse only, then hand back.
                logger.info("Controller: climb exit — no telemetry, "
                            "single %.1fs nose-down pulse applied",
                            self._climb_exit_pulse_s)
                return "blind_single_pulse"
            # Observation gap: never act again before the airframe has had a
            # telemetry refresh to respond (ADR 069 d2).
            if self._climb_stop.wait(timeout=self._climb_exit_pulse_s):
                return "interrupted"
        logger.warning("Controller: climb exit — pitch budget (%d pulses) "
                       "exhausted, releasing anyway", self._climb_exit_max_pulses)
        return "budget_exhausted"

    def _read_floor_altitude(self) -> "float | None":
        """The altitude push_floor_m is checked against: the last reading
        carried push_floor_lookahead_s ahead at the measured descent rate
        (`TelemetrySnapshot.altitude_ahead`), or None when unreadable.

        Cycle 12 (2026-09-27): the smoothed altitude this replaced trailed fast
        dives by hundreds of metres. Scored on every icon push logged in three
        sessions against the HUD altitude interpolated between readings, it
        missed all 72 push ticks below the floor, where this misses none; four
        terrain deaths followed such a push."""
        if self._analyzer is None:
            return None
        try:
            snap = self._analyzer.get_telemetry()
        except Exception:
            return None
        if snap is None:
            return None
        return snap.altitude_ahead(self._icon_cfg.push_floor_lookahead_s)

    def _read_fuel_pct(self) -> "int | None":
        """Fresh afterburner fuel percentage, or None when unreadable (ADR 075)."""
        if self._analyzer is None:
            return None
        try:
            return self._analyzer.get_afterburner_fuel_pct()
        except Exception:
            return None

    def start_weapon_loop(self, interval: float | None = None):
        """Start continuously firing the active weapon in a loop.

        Args:
            interval: Time between shots in seconds (default 0.2)
        """
        if self._weapon_loop_active:
            logger.debug("Controller: weapon loop already running")
            return

        if interval is not None:
            self._weapon_loop_interval = float(interval)

        self._weapon_loop_active = True
        self._weapon_loop_stop.clear()

        def _loop():
            logger.info("Controller: weapon loop started (interval=%.2fs)", self._weapon_loop_interval)
            try:
                while True:
                    try:
                        self._execute_key_press(
                            FIRE_ACTIVE_WEAPON,
                            hold_seconds=0.1,
                            block=True,
                            action_name="fire_active_weapon",
                            ignore_cancel=True,
                        )
                    except Exception as e:
                        logger.warning("Controller: weapon loop fire failed: %s", e)
                    if self._weapon_loop_stop.wait(timeout=self._weapon_loop_interval):
                        break
            except Exception:
                logger.exception("Controller: weapon loop error")
            finally:
                self._weapon_loop_active = False
                logger.info("Controller: weapon loop stopped")

        self._weapon_loop_thread = threading.Thread(target=_loop, daemon=True)
        self._weapon_loop_thread.start()

    def stop_weapon_loop(self):
        """Stop the continuous weapon firing loop."""
        if not self._weapon_loop_active:
            logger.debug("Controller: weapon loop not running")
            return

        logger.info("Controller: stopping weapon loop")
        self._weapon_loop_stop.set()
        self._weapon_loop_active = False
        if self._weapon_loop_thread:
            self._weapon_loop_thread.join(timeout=2.0)
            self._weapon_loop_thread = None

    def toggle_weapon_loop(self, _event=None):
        """Toggle the weapon loop on/off. Bound to hotkey 'x'.

        Accepts the key event the listener passes. On Linux, add_hotkey routes
        to on_press_key, whose callbacks are invoked as cb(event) — so the
        no-argument form raised "takes 1 positional argument but 2 were given"
        on every press and the toggle never fired (2026-08-07 log). Kept
        optional so direct calls still work.
        """
        logger.debug("Controller: toggle_weapon_loop called (current state: %s)", self._weapon_loop_active)
        if self._weapon_loop_active:
            logger.info("Controller: toggling weapon loop OFF")
            self.stop_weapon_loop()
        else:
            logger.info("Controller: toggling weapon loop ON")
            self.start_weapon_loop()

    def _interruptible_sleep(self, seconds: float, check_interval: float = 1.0) -> bool:
        """Sleep in intervals and exit early when mission cancellation is requested.

        Returns:
            True if full duration elapsed, False if interrupted by cancellation.
        """
        remaining = float(seconds)
        while remaining > 0:
            interval = min(check_interval, remaining)
            if self._mission_cancel.wait(timeout=interval):
                return False
            remaining -= interval
        return True

    def mission_j20(self, token: "int | None" = None, climb_back: bool = False):
        """Fully adaptive J20 mission (ADR 075): the behavior tree owns every
        in-battle decision — sustained climb to operating altitude while armed,
        engage geometry, missile evade, eject. The mission thread contributes
        only the search-and-destroy loops (padlock + weapon fire, which keep
        running through climbs and evades) and holds the mission-running state
        until cancelled. No scripted maneuver, afterburner schedule, or fixed
        mission window remains; the mission ends via cancel — respawn restart,
        eject, manual takeover, or match end.

        While it runs, it holds the nose down above ``ceiling_alt_m``
        (`_j20_ceiling_tick`): this jet coasts out of its climb into a stall.

        The cycle (ADR 171): at the switch to the secondary the pursuit comes down
        to where ACS flies, levels off and attacks as ACS does. With every rack empty
        it rearms and ends, and restarts this mission with ``climb_back``, which holds
        the search-and-destroy loops back until the tree's climb has the aircraft at
        operating altitude (`_j20_climb_back`).
        Compatible Jets: J20
        """
        # Check if mission is already running
        acquired = self._mission_lock.acquire(blocking=False)
        if not acquired:
            logger.warning("\033[91mController: mission_j20 already in progress, skipping (lock held)\033[0m")
            return
        if not self._claim_mission_cancel("mission_j20", token):
            if self._mission_lock.locked():
                self._mission_lock.release()
            return

        logger.info("\033[92mController: mission_j20 - starting mission sequence (lock acquired)\033[0m")
        # ADR 132: fly the spawn heading first. Battle entry and every respawn
        # restart come through here, which is why the guard is armed at the
        # mission rather than wired to a respawn event — one arm point covers
        # both cases and cannot drift apart from them. ADR 171: a return from a
        # rearm is neither, and the heading it left the resupply on says nothing
        # about the arena.
        if not climb_back:
            self.arm_turn_guard()
        self._mission_complete.clear()

        def _mission_runner():
            try:
                if not climb_back or self._j20_climb_back():
                    self.start_search_and_destroy_loop()
                    logger.info(
                        "Controller: mission_j20 - adaptive mission running "
                        "(S&D loops up, behavior tree owns tactics)")
                    while not self._mission_cancel.wait(timeout=0.5):
                        if self._mission_exit_requested():
                            logger.info("Controller: mission_j20 - exit requested")
                            break
                        self._j20_ceiling_tick()
                logger.info("Controller: mission_j20 - cancelled, stopping loops")
                self.stop_search_and_destroy_loop()
            except Exception:
                logger.exception("Controller: mission_j20 failed")
                self.stop_search_and_destroy_loop()
            finally:
                self._mission_complete.set()
                if self._mission_lock.locked():
                    self._mission_lock.release()
                    logger.info("\033[91mController: mission_j20 - lock released\033[0m")

        mission_a = threading.Thread(target=_mission_runner, daemon=True)
        mission_a.start()
        self._await_mission("mission_j20", mission_a)

    def _j20_ceiling_tick(self) -> None:
        """Bring the nose down above ``ceiling_alt_m`` while the aircraft still rises
        (ADR 171). One mission tick.

        The J-20 coasts out of its climb: of the climbs meant to end at 5000 m on
        2026-11-01, the late ones let go at up to 7,011 m and +757 m/s and went on to
        8,114 m, 9,395 m at most, and stalled at the top, 127 to 290 KPH. It then
        falls. This ends a routine climb there, and pulses the nose down: one
        ``ceiling_pulse_s`` per new sample, never a hold. All four holds of the first
        version overshot on the lagging path, one of them 4.5 s from +8 deg, and each
        ended in a dive, -269 to -435 m/s (: -58 deg at 1,614 KPH). Nothing is
        pressed while another tactic owns the axis or on a stale reading (rules 6
        and 7).
        """
        snap = self._telemetry_snapshot()
        alt = None if snap is None else snap.altitude.stable_value
        angle = None if snap is None else snap.pitch_angle_deg()
        over = (alt is not None and angle is not None
                and alt > self._j20_ceiling_alt_m and angle > self._j20_ceiling_path_deg)
        # The climb is the zoom: the altitude reading froze at 3,006 m for
        # 5 s, the hold pulled on to 8,100 m, and the aircraft was at 79 KPH 6 s
        # later. Above the ceiling it has done its work. Never a hard emergency.
        if over and self.is_climbing() and not self._climb_emergency_requested:
            logger.info("Controller: mission_j20 - over the ceiling at %.0f m in a climb, "
                        "ending it (ADR 171)", alt)
            self._climb_stop.set()
        if not over:
            self._j20_ceiling_pushing = False
            return
        if (self.is_climbing() or self.is_spawn_guarding() or self.is_missile_evading()
                or self.is_boundary_turning()
                or snap.altitude.ts == self._j20_ceiling_sample_ts):
            return
        self._j20_ceiling_sample_ts = snap.altitude.ts
        if not self._j20_ceiling_pushing:
            logger.info("Controller: mission_j20 - over the ceiling at %.0f m, path %+.0f "
                        "deg: nose down until level (ADR 171)", alt, angle)
            self._j20_ceiling_pushing = True
        self.nose_down(hold_seconds=self._j20_ceiling_pulse_s, block=False)

    def _j20_climb_back(self) -> bool:
        """After a rearm: the primary rack, then up to ``resume_alt_m`` (ADR 171).

        True when search and destroy should resume, False on a cancel or exit
        request. The tree flies the climb, as it does after a respawn: an armed
        aircraft under its floor with a mission running. So this writes no pitch;
        it only holds the loops back, and for no longer than ``climb_back_max_s``.

        The pursuit ends with the primary selected when the secondary showed a
        count, and with the secondary when it never did. SWITCH_WEAPON is a toggle
        and `_eject_weapon_switched` says which, so this presses at most once.
        """
        if self._eject_weapon_switched:
            logger.info("Controller: mission_j20 - rearmed on the secondary, "
                        "switching to the primary")
            self.switch_weapon(hold_seconds=0.1, block=True)
            self._eject_weapon_switched = False
        logger.info("Controller: mission_j20 - rearmed, climbing back to %.0f m "
                    "before search and destroy resumes", self._j20_resume_alt_m)
        return bool(self._scripted_wait_for_altitude(
            "mission_j20", self._j20_resume_alt_m, 0.5, lambda: None,
            max_s=self._j20_climb_back_max_s))

    def mission_acs(self, preempt: bool = False, token: "int | None" = None):
        """ACS_MISSION (ADR 144, ADR 160, docs/missions/acs.md).

        Four steps, run once per life. Battle entry and every respawn restart
        come through here — the same single entry point mission_j20 has — so
        "nose up on battle starting or respawn" needs no respawn wiring of its
        own:

          1. nose up             climb_mode toward ``climb_alt_m``
          2. weapon              no press: the weapon selected at spawn stays
                                 selected until it runs out (operator,
                                 2026-09-24), then the secondary is switched
                                 in once — see below
          3. level off           at ``climb_alt_m``, pulse the nose to
                                 ``nose_angle_deg``
          4. pursuit mode        pursue_and_engage (HLDD 015), with its switch
                                 deferred until the selected weapon is empty

        Unlike mission_j20 this is a script, not the adaptive doctrine, and its
        engagement mode is boresight_engage ONLY: the weapon-fire loop without
        the padlock camera (start_boresight_engage_loop). search_and_destroy is
        never started by this mission. The loop fires whichever weapon is
        selected — the spawn weapon, since nothing switches it — and ends at
        the pursuit hand-off, where pursue_and_engage fires for itself. The
        SWITCH_WEAPON key is a toggle, so it is pressed at most once per life:
        by the missiles-empty response (AmmoEventsHandler) if the rack runs
        dry while this mission still holds the lock, or by pursue_and_engage
        (defer_switch_until_empty) if it runs dry during pursuit.
        The behavior tree still ticks while the mission holds the lock, so its
        emergency climb can outrank the script — by design (ADR 141 floor).

        Step 4 hands the airframe to pursue_and_engage, which cancels this
        mission (it must, to own both tracking axes). The mission therefore
        ENDS at step 4 rather than running until cancelled; pursuit's own
        end-of-encounter falls through to eject_and_dive (HLDD 015 D3), and the
        respawn that follows restarts this mission via restart_last_mission.

        ``preempt`` is for the operator's hotkey: a mission already holding the
        lock is cancelled to take the aircraft, rather than the keypress being
        a silent no-op (the ADR 111 lesson). Automatic launches leave it False
        and skip when a mission is running, exactly as mission_j20 does.

        Compatible Jets: any (ADR 160; written for the Su-30)
        """
        if preempt and self._mission_lock.locked():
            logger.info("\033[93mController: mission_acs - cancelling the "
                        "running mission to take over\033[0m")
            self.cancel_mission()
            acquired = self._mission_lock.acquire(
                timeout=self._acs_lock_timeout_s)
        else:
            acquired = self._mission_lock.acquire(blocking=False)
        if not acquired:
            logger.warning("\033[91mController: mission_acs already in progress, skipping (lock held)\033[0m")
            return
        if not self._claim_mission_cancel("mission_acs", token):
            if self._mission_lock.locked():
                self._mission_lock.release()
            return

        logger.info("\033[92mController: mission_acs - starting mission sequence (lock acquired)\033[0m")
        # ADR 132: same reasoning as mission_j20 — the aircraft spawns on a
        # heading that points into the arena, and one arm point at the mission
        # covers both battle entry and every respawn restart.
        self.arm_turn_guard()
        self._mission_complete.clear()
        handed_off = False

        def _mission_runner():
            nonlocal handed_off
            try:
                handed_off = self._run_acs_sequence()
                if handed_off:
                    logger.info("Controller: mission_acs - pursuit mode has the "
                                "aircraft, mission ending")
                else:
                    # The script could not finish (no tracker, wrong FSM state).
                    # Holding the lock keeps the mission-running state that the
                    # tree's flight gates read, and a cancel (respawn, takeover,
                    # match end) still ends it — the same tail mission_j20 has.
                    logger.info("Controller: mission_acs - script ended without "
                                "pursuit, holding until cancelled")
                    while not self._mission_cancel.wait(timeout=0.5):
                        if self._mission_exit_requested():
                            logger.info("Controller: mission_acs - exit requested")
                            break
                    logger.info("Controller: mission_acs - cancelled")
            except Exception:
                logger.exception("Controller: mission_acs failed")
            finally:
                # Every exit path — cancel, exception, exit request, hand-off —
                # ends the fire loop with the mission that owns it: one outliving its
                # mission keeps pressing the fire key into the next life.
                try:
                    self.stop_boresight_engage_loop()
                except Exception:
                    logger.exception("Controller: mission_acs - boresight_engage stop failed")
                if not handed_off:
                    # The climb may still be holding NOSE_UP. After a hand-off
                    # it is already stopped, and pursuit owns the airframe, so
                    # only the abandoned-script exits stop it here.
                    self._climb_stop.set()
                self._mission_complete.set()
                if self._mission_lock.locked():
                    self._mission_lock.release()
                    logger.info("\033[91mController: mission_acs - lock released\033[0m")

        mission_a = threading.Thread(target=_mission_runner, daemon=True)
        mission_a.start()
        self._await_mission("mission_acs", mission_a)

    # ADR 191: a watch armed this recently belongs to the life the mission is
    # starting in (the respawn hand-off precedes the restart by about 2.7 s).
    _START_WATCH_SAME_LIFE_S = 10.0

    def _target_watch_applies(self) -> bool:
        """True when the life now starting is an acs life with a target watch."""
        if self._acs_target_watch_s <= 0.0 or not self._acs_yield_to_target:
            return False
        # Reached from the main loop's respawn flow: never wait on the lock.
        if not self._last_mission_lock.acquire(timeout=1.0):
            return False
        try:
            return self._last_mission == "acs"
        finally:
            if self._last_mission_lock.locked():
                self._last_mission_lock.release()

    def start_watch_remaining_s(self) -> float:
        """Seconds left in this life's target watch (ADR 191), 0.0 outside it."""
        return max(0.0, self._start_watch_until - time.time())

    def arm_start_watch(self, reason: str) -> None:
        """Start this life's target watch (ADR 191): the next target_watch_s
        seconds fly level unless a hard emergency climbs.

        A floor climb the tree already started is stopped: at the spawn it is
        ordinary (no terrain or dive yet), and it is what took the nose up from
        every spawn (2026-11-18 10:33:35, Climb selected at 561 m 3 s before the
        mission started). An emergency climb is left running.
        """
        if self._acs_target_watch_s <= 0.0 or not self._acs_yield_to_target:
            return
        self._start_watch_armed_ts = time.time()
        self._start_watch_until = self._start_watch_armed_ts + self._acs_target_watch_s
        logger.info("Controller: target watch — level for %.1fs looking for a "
                    "target before any climb (%s, ADR 191)",
                    self._acs_target_watch_s, reason)
        if self._climbing.is_set() and not (self._climb_emergency_active
                                            or self._climb_emergency_requested):
            self._climb_stop.set()

    def end_start_watch(self) -> None:
        self._start_watch_until = 0.0

    def _acs_watch_for_target(self) -> "str | None":
        """Look for a target until the watch ends; the reason, or None (ADR 191).

        Always looks at least once, so with no window (or one that ran out during
        the respawn's hand-off) this is the single start-of-mission check it
        replaces. Ends early on a cancel or exit request.
        """
        # A respawn armed it at the spawn guard's hand-off, about 2.7 s before the
        # restart; that window may have run out, and the life has had its watch.
        if time.time() - self._start_watch_armed_ts > self._START_WATCH_SAME_LIFE_S:
            self.arm_start_watch("battle entry")
        while True:
            reason = self._target_in_view()
            if reason:
                return reason
            remaining = self.start_watch_remaining_s()
            if remaining <= 0.0:
                return None
            if self._mission_cancel.wait(timeout=min(self._acs_tick_s, remaining)):
                return None
            if self._mission_exit_requested():
                return None

    def _run_acs_sequence(self) -> bool:
        """The four mission_acs steps. True when pursuit mode was activated.

        False means the sequence stopped short — cancelled, exit requested, or
        pursuit could not start — and the caller decides what holding means.
        """
        # No climb with a target already in view (operator, 2026-10-16: "it
        # should not climb if targets are in view"). The yield in step 3 first
        # looked after the climb had begun: the crown was in view
        # from the spawn, the climb held the nose up for 1.6 s, the crown went
        # under the airframe and the pursuit reached it 19 s later.
        # ADR 191: look for a target for the life's first target_watch_s seconds,
        # level, and climb only if none showed: terrain ahead is what hides one.
        watch_start = time.time()
        reason = self._acs_watch_for_target() if self._acs_yield_to_target else None
        # ADR 204: with no target, the terrain service's level path decides, in a
        # `skip` round, whether the climb is needed at all. The watch stays armed
        # through it, so the floor climb does not start while it waits for a fix.
        level_clear = False
        if not reason and self._acs_yield_to_target:
            reason, level_clear = self._acs_start_terrain_verdict(watch_start)
        self.end_start_watch()
        if self._mission_cancel.is_set() or self._mission_exit_requested():
            return False
        if reason:
            logger.info("Controller: mission_acs - target in view (%s) at the start, "
                        "no climb: going straight to the pursuit (+%.1fs)",
                        reason, time.time() - watch_start)
            return self._acs_activate_pursuit()
        if level_clear:
            return self._acs_activate_pursuit()
        if self._acs_yield_to_target:
            logger.info("Controller: mission_acs - no target in %.1fs, terrain may "
                        "be hiding it: climbing", time.time() - watch_start)

        # Step 1: nose up. climb_mode is non-blocking and idempotent, so the
        # steps below happen while the climb is already under way.
        logger.info("Controller: mission_acs - step 1/4: nose up, climbing to %.0f m",
                    self._acs_climb_alt_m)
        self._acs_start_climb()

        # Step 2: NO weapon switch here (operator, 2026-09-24: "not switch
        # weapons until it runs out"; ADR 144 D4). The weapon selected at spawn
        # stays selected and the fire loop below fires it. The switch to the
        # secondary happens once that rack is empty, in whichever path is
        # running then: AmmoEventsHandler's missiles-empty response while this
        # mission still holds the lock, or pursue_and_engage's own deferred
        # switch after step 4. _eject_weapon_switched is left exactly as it is:
        # False means AMMO_MISSILE still reads the rack that is firing, which is
        # what ADR 088's rearm-abort and the crash_with_missiles check assume.
        if self._eject_weapon_switched:
            logger.info("Controller: mission_acs - step 2/4: secondary weapon "
                        "already selected this life, nothing to do")
        else:
            logger.info("Controller: mission_acs - step 2/4: keeping the selected "
                        "weapon, switching to the secondary only when it runs out")

        # Engagement: boresight only, never search_and_destroy — that loop's
        # padlock camera is exactly what this mission does not want.
        logger.info("Controller: mission_acs - boresight engage on "
                    "(weapon-fire loop, no padlock)")
        self.start_boresight_engage_loop()

        # Step 3: climb to the level-off altitude, then set the nose angle.
        # With yield_to_target, a lock, a ring icon or an objective's marker in
        # view (_target_in_view) ends either wait early and the script goes
        # straight to the pursuit.
        reached = self._acs_wait_for_altitude()
        if not reached:
            return False
        if reached == "target" and self._acs_recover_max_s > 0.0:
            # ADR 204: the climb a target cut short hands over nose-high (a median
            # +43 deg, 2026-11-23 to 25), and the chase then overshot to -30 deg
            # or below in 84 of 455. Ordinary climbs are held off before the
            # stop, or the 3000 m floor restarts one in between.
            self._nose_recover_until = time.time() + self._acs_recover_max_s + 2.5
            try:
                self._acs_stop_climb()
                self._acs_recover_nose()
            finally:
                self._nose_recover_until = 0.0
            if self._mission_cancel.is_set() or self._mission_exit_requested():
                return False
            return self._acs_activate_pursuit()
        self._acs_stop_climb()
        if reached != "target":
            logger.info("Controller: mission_acs - step 3/4: %.0f m reached, "
                        "setting nose angle to %+.0f deg",
                        self._acs_climb_alt_m, self._acs_nose_angle_deg)
            self._acs_set_nose_angle()
        if self._mission_cancel.is_set() or self._mission_exit_requested():
            return False

        # Step 4: pursuit mode.
        return self._acs_activate_pursuit()

    def _acs_start_climb(self) -> None:
        self.climb_mode(target_alt=self._acs_climb_alt_m,
                        max_s=self._acs_climb_max_s,
                        fuel_floor_pct=self._acs_fuel_reserve_pct)

    def _acs_wait_for_altitude(self) -> bool:
        """Block until a FRESH altitude reads at or above the level-off target.

        See _scripted_wait_for_altitude; acs's numbers and log label.
        """
        return self._scripted_wait_for_altitude(
            "mission_acs", self._acs_climb_alt_m, self._acs_tick_s,
            self._acs_start_climb,
            interrupt=self._target_in_view if self._acs_yield_to_target else None)

    def _acs_stop_climb(self) -> None:
        """End whichever climb hold is running (see _scripted_stop_climb)."""
        self._scripted_stop_climb("mission_acs")

    def _acs_set_nose_angle(self) -> bool:
        """Pulse the nose toward ``nose_angle_deg``. True once within tolerance.

        See _scripted_set_nose_angle; acs's numbers and log label.
        """
        return self._scripted_set_nose_angle(
            "mission_acs", target=self._acs_nose_angle_deg,
            tolerance_deg=self._acs_angle_tolerance_deg,
            confirm_reads=self._acs_angle_confirm_reads,
            pulse_s=self._acs_angle_pulse_s, max_s=self._acs_angle_max_s,
            tick_s=self._acs_tick_s,
            interrupt=self._target_in_view if self._acs_yield_to_target else None)

    def start_climb_new_round(self) -> None:
        """A round has started: draw ADR 204's arm for it, log it, and tag the
        round for the summary."""
        trial = getattr(self, "_start_climb_trial", None)
        arm = trial.new_round() if trial is not None else None
        if arm is None:
            return
        logger.info("START CLIMB TRIAL: round %d — %s arm (ADR 204, share %.2f)",
                    trial.rounds, arm, trial.share)
        if self._round_note is not None:
            try:
                self._round_note("start_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "start_climb_note", exc)

    def _start_level_verdict(self) -> "tuple[bool | None, str]":
        """ADR 204: the terrain service's level-path verdict from here, now. Never
        raises: a failed check is no evidence (None)."""
        service = getattr(self, "_terrain_service", None)
        if service is None or not hasattr(service, "level_clear"):
            return None, "no terrain service"
        try:
            altitude = None
            snap = self._analyzer.get_telemetry() if self._analyzer is not None else None
            if snap is not None and snap.altitude_fresh():
                altitude = snap.altitude.stable_value
            return service.level_clear(altitude, time.time(), self._acs_start_level_horizon_s,
                                       self._acs_start_fix_max_age_s)
        except Exception:
            logger.exception("Controller: level-path check failed")
            return None, "check failed"

    def _acs_start_terrain_verdict(self, watch_start: float) -> "tuple[str | None, bool]":
        """ADR 204: after a watch with no target, whether the climb can be skipped.
        Returns (target reason, level_clear): a target that appears while waiting for
        a fix wins; level_clear True only in a `skip` round with a clear level path.

        A `climb` round climbs as before, at once; its verdict is logged so the two
        arms can be compared on the lives where the skip would have applied. A `skip`
        round with no verdict yet flies level up to start_terrain_wait_s more, with
        the watch kept armed (ordinary climbs held off) and the target still looked for."""
        trial = self._start_climb_trial
        verdict, why = self._start_level_verdict()
        if not trial.skips():
            if trial.arm is not None:
                logger.info("Controller: mission_acs - START CLIMB: %s arm, climbing; the "
                            "level path %s (%s)", trial.arm,
                            {True: "is clear", False: "is not clear",
                             None: "is unknown"}[verdict], why)
            return None, False
        deadline = watch_start + self._acs_target_watch_s + self._acs_start_terrain_wait_s
        while verdict is None:
            remaining = deadline - time.time()
            if remaining <= 0.0:
                break
            self._start_watch_until = time.time() + remaining
            if self._mission_cancel.wait(timeout=min(self._acs_tick_s, remaining)):
                return None, False
            if self._mission_exit_requested():
                return None, False
            reason = self._target_in_view()
            if reason:
                return reason, False
            verdict, why = self._start_level_verdict()
        if verdict:
            logger.info("Controller: mission_acs - START CLIMB: skip arm, no climb: %s; "
                        "going to the pursuit (+%.1fs, ADR 204)", why, time.time() - watch_start)
            return None, True
        logger.info("Controller: mission_acs - START CLIMB: skip arm, climbing: the level "
                    "path %s (%s, +%.1fs)", "is not clear" if verdict is False else "is unknown",
                    why, time.time() - watch_start)
        return None, False

    def _acs_recover_nose(self) -> "bool | str":
        """ADR 204: bring the flight path into recover_nose_min_deg..max_deg before the
        pursuit takes a start climb a target cut short. Pulses as the -10 deg step does,
        on new samples only, for at most recover_nose_max_s; no target interrupt, since
        a target in view is what ended the climb."""
        lo, hi = self._acs_recover_min_deg, self._acs_recover_max_deg
        angle = None
        try:
            snap = self._analyzer.get_telemetry() if self._analyzer is not None else None
            if snap is not None and snap.altitude_fresh():
                angle = snap.pitch_angle_deg()
        except Exception:
            angle = None
        if angle is not None and lo <= angle <= hi:
            logger.info("Controller: mission_acs - nose %+.0f deg already in %+.0f to %+.0f "
                        "after the climb, no correction (ADR 204)", angle, hi, lo)
            return True
        logger.info("Controller: mission_acs - climb cut short by a target with the nose at "
                    "%s: bringing it to %+.0f to %+.0f deg before the pursuit (ADR 204)",
                    "n/a" if angle is None else f"{angle:+.0f} deg", hi, lo)
        return self._scripted_set_nose_angle(
            "mission_acs", target=(lo + hi) / 2.0, tolerance_deg=(hi - lo) / 2.0,
            confirm_reads=1, pulse_s=self._acs_angle_pulse_s,
            max_s=self._acs_recover_max_s, tick_s=self._acs_tick_s, interrupt=None)

    # What _target_in_view calls an objective's marker in view.
    _OBJECTIVE_IN_VIEW = {"priority_target": "crown", "air_superiority": "control point"}

    def _target_in_view(self) -> "str | None":
        """What ends a scripted wait for the pursuit: "lock" when the tracker's
        last scan had a target, "icon" when a fresh frame has a ring icon,
        "crown" or "control point" when it has that objective's marker in view
        (operator, 2026-10-16: "it should not climb if targets are in view"),
        else None. A marker drawn behind terrain is not in view, and a pin at
        the screen's edge is not either. Never raises: a failed check is no
        evidence of a target."""
        try:
            tracker = self._target_tracker
            if tracker is not None and hasattr(tracker, "last_observation"):
                obs = tracker.last_observation()
                if obs and obs.get("visible"):
                    return "lock"
            objectives = self._priority_target_enabled or self._air_superiority_enabled
            if self._capture is None or not (self._icon_cfg.enabled or objectives):
                return None
            frame = self._capture.grab_from_thread()
            if self._icon_cfg.enabled and find_ring_icons(frame, self._icon_cfg):
                return "icon"
            if objectives:
                kind, marker, _pins = self._scan_marked_objective(frame)
                if marker is not None:
                    return self._OBJECTIVE_IN_VIEW[kind]
        except Exception:
            logger.debug("Controller: target-in-view check failed", exc_info=True)
        return None

    def _acs_activate_pursuit(self) -> bool:
        """Step 4: hand the airframe to pursue_and_engage. True when started.

        See _scripted_activate_pursuit.
        """
        return self._scripted_activate_pursuit("mission_acs", "4/4")

    # --- The scripted hand-off steps, extracted from mission_acs (then
    # mission_su30) by ADR 149 for mission_f111, which ADR 160 removed. They
    # take the log label and the numbers the mission reads from its block.

    def _scripted_wait_for_altitude(self, label: str, target_m: float,
                                    tick_s: float, start_climb,
                                    interrupt=None,
                                    max_s: "float | None" = None) -> "bool | str":
        """Block until a FRESH altitude reads at or above ``target_m``.

        False on cancel or exit request. With ``interrupt`` (a callable returning
        a reason or None), returns "target" as soon as it gives a reason. With
        ``max_s``, returns "timeout" once that long has gone by. Never commands on a stale read: an
        altitude that has aged out says nothing about where the aircraft is
        (ADR 038), so the wait simply continues — the climb already running
        keeps its own telemetry-gated cap.
        """
        last_state = None
        deadline = None if max_s is None else time.time() + max_s
        while not self._mission_cancel.is_set():
            if self._mission_exit_requested():
                return False
            if deadline is not None and time.time() >= deadline:
                logger.warning("Controller: %s - %.0f m not reached in %.0fs, "
                               "going on", label, target_m, max_s)
                return "timeout"
            reason = interrupt() if interrupt is not None else None
            if reason:
                logger.info("Controller: %s - target in view (%s) during the climb, "
                            "going straight to the pursuit", label, reason)
                return "target"
            snap = (self._analyzer.get_telemetry()
                    if self._analyzer is not None else None)
            fresh = snap is not None and snap.altitude_fresh()
            alt = snap.altitude.stable_value if fresh else None
            if alt is None:
                if last_state != "blind":
                    logger.info("Controller: %s - no fresh altitude, "
                                "climb continues", label)
                    last_state = "blind"
            elif alt >= target_m:
                logger.info("Controller: %s - altitude %.0f m at or "
                            "above %.0f m", label, alt, target_m)
                return True
            else:
                if last_state != "climb":
                    logger.info("Controller: %s - climbing (%.0f m of "
                                "%.0f m)", label, alt, target_m)
                    last_state = "climb"
                # Re-issued every tick: idempotent while its thread is alive
                # (ADR 070 d8), and a climb that hit its cap or was suppressed
                # by an evade must not be the end of the script.
                start_climb()
            self._mission_cancel.wait(timeout=tick_s)
        return False

    def _scripted_stop_climb(self, label: str) -> None:
        """End whichever climb hold is running — this mission's or the tree's.

        Waits for the hold to release its keys: the nose-angle step must not
        start pulsing NOSE_DOWN against a hold that is still pressing NOSE_UP.
        """
        self._climb_stop.set()
        deadline = time.time() + 2.0
        while self._climbing.is_set() and time.time() < deadline:
            time.sleep(0.05)
        if self._climbing.is_set():
            logger.warning("Controller: %s - climb hold still running "
                           "2s after the stop request", label)

    def _scripted_set_nose_angle(self, label: str, *, target: float,
                                 tolerance_deg: float, confirm_reads: int,
                                 pulse_s: float, max_s: float,
                                 tick_s: float, interrupt=None) -> "bool | str":
        """Pulse the nose toward ``target`` degrees. True once within tolerance.

        False on cancel, exit request or the ``max_s`` bound; the caller
        proceeds to pursuit on a timeout, whose own pitch loop corrects the
        rest, and stops on a cancel.

        The angle is the flight-path angle (altitude rate over speed), refreshed
        about every 3 s, so this acts on NEW samples only and pulses instead of
        holding: a held key on a lagging reading overshoots (ADR 068/069).

        One pitch writer at a time: while any climb hold is running — the
        ADR 141 altitude-floor emergency in particular — this presses nothing,
        the same rule the spawn guard follows.
        """
        start = time.time()
        last_ts = None
        in_band = 0
        yielded = False
        while not self._mission_cancel.wait(timeout=tick_s):
            if self._mission_exit_requested():
                return False
            reason = interrupt() if interrupt is not None else None
            if reason:
                logger.info("Controller: %s - target in view (%s) during the "
                            "nose-angle step, going straight to the pursuit",
                            label, reason)
                return "target"
            if time.time() - start >= max_s:
                logger.warning("Controller: %s - nose angle %+.0f deg "
                               "not confirmed within %.0fs, continuing to pursuit",
                               label, target, max_s)
                return False
            if self._climbing.is_set():
                if not yielded:
                    logger.info("Controller: %s - a climb hold owns the "
                                "pitch axis, nose-angle step waiting", label)
                    yielded = True
                continue
            yielded = False
            snap = (self._analyzer.get_telemetry()
                    if self._analyzer is not None else None)
            if snap is None or not snap.altitude_fresh():
                continue
            ts = snap.altitude.ts
            if ts is None or ts == last_ts:
                continue
            angle = snap.pitch_angle_deg()
            if angle is None:
                continue
            last_ts = ts
            err = angle - target
            if abs(err) <= tolerance_deg:
                in_band += 1
                if in_band >= confirm_reads:
                    logger.info("Controller: %s - nose angle %+.0f deg "
                                "(target %+.0f), confirmed over %d reads",
                                label, angle, target, in_band)
                    return True
                continue
            in_band = 0
            direction = "down" if err > 0 else "up"
            logger.info("Controller: %s - nose angle %+.0f deg, "
                        "target %+.0f: pulsing nose %s", label, angle, target,
                        direction)
            if err > 0:
                self.nose_down(hold_seconds=pulse_s, block=True)
            else:
                self.nose_up(hold_seconds=pulse_s, block=True)
        return False

    def _scripted_activate_pursuit(self, label: str, step: str) -> bool:
        """Hand the airframe to pursue_and_engage. True when started.

        Goes through the same FSM seam AmmoEventsHandler.fire_eject does —
        eject_started on the way in, eject_complete when the encounter ends —
        because pursuit is a behavior inside GAME_BATTLE_EJECT (HLDD 015 D1):
        that state is what makes the tree yield the airframe and what routes a
        respawn to stop_eject_sequence. Starting pursuit from GAME_BATTLE
        without it would leave the tree steering roll against the tracker.
        """
        if self._target_tracker is None:
            # pursue_and_engage would fall back to eject_and_dive here. A
            # missing tracker is a wiring fault, and diving an armed aircraft
            # because of one is not what "activate pursuit mode" asks for.
            logger.error("\033[91mController: %s - no TargetTracker "
                         "wired, pursuit mode cannot start\033[0m", label)
            return False
        analyzer = self._analyzer
        if analyzer is not None and not analyzer.trigger_event("eject_started"):
            logger.warning("Controller: %s - FSM refused eject_started "
                           "(state %s), pursuit mode not started",
                           label, getattr(analyzer, "game_state", None))
            return False

        def _on_complete():
            if (analyzer is not None
                    and analyzer.game_state == GameState.GAME_BATTLE_EJECT):
                analyzer.trigger_event("eject_complete")

        logger.info("Controller: %s - step %s: activating pursuit mode", label, step)
        # Pursuit fires for itself every cycle. Ending the boresight loop first
        # leaves exactly one writer on the fire key, rather than doubling its
        # cadence for the moment the two overlap. Only here, after the FSM has
        # accepted the hand-off: a mission that could not start pursuit keeps
        # its engagement loop while it holds.
        self.stop_boresight_engage_loop()
        # The weapon is not switched here (ADR 144 D4, revised 2026-09-24):
        # pursuit switches once, when the selected weapon has run out.
        self.pursue_and_engage(on_complete=_on_complete,
                               defer_switch_until_empty=True)
        return True

    def click_grid_region(self, region_num: int, grid_rows: int = 8, grid_cols: int = 8, block: bool = False, count: int = 6, region_name: str = None):
        """Move the mouse to the center of a grid region and left-click it.

        Args:
            region_num: 1-based region number (row-major, left-to-right top-to-bottom).
            grid_rows: Number of grid rows (default 8).
            grid_cols: Number of grid columns (default 8).
            block: If True run in the calling thread; otherwise spawn a daemon thread.
            count: Number of times to click the region. When count > 1 a final click on
                   the ready button (lobby/continue button) is also performed.
            region_name: Human-readable name for the region, used in log messages.
        """
        def _do_click():
            if self._simulate_os_input:
                label = region_name if region_name else str(region_num)
                self._record_action_intent(
                    "click_grid_region",
                    region_num=int(region_num),
                    region_name=label,
                    count=int(count),
                    grid_rows=int(grid_rows),
                    grid_cols=int(grid_cols),
                )
                return
            try:
                if self._capture is None:
                    logger.error("Controller: click_grid_region - no capture reference")
                    return
                region = self._capture.region
                cap_w, cap_h = region[2], region[3]
                cell_w = cap_w / grid_cols
                cell_h = cap_h / grid_rows
                row_idx = (region_num - 1) // grid_cols
                col_idx = (region_num - 1) % grid_cols
                label = region_name if region_name else str(region_num)

                if sys.platform != "win32":
                    # Linux: compute absolute coords from game window offset
                    offset = None
                    for _attempt in range(3):
                        offset = self._capture.game_screen_offset
                        if offset is not None:
                            break
                        time.sleep(0.05)
                    if offset is None:
                        logger.error("click_grid_region: game window offset not known yet (3 retries)")
                        return
                    game_ox, game_oy = offset
                    abs_x = int(game_ox + (col_idx + 0.5) * cell_w)
                    abs_y = int(game_oy + (row_idx + 0.5) * cell_h)
                    logger.info("\033[93m📋 Clicking %s at (%d, %d) [game offset %d,%d] x%d\033[0m",
                                label, abs_x, abs_y, game_ox, game_oy, count)
                    if _may_inject("click"):
                        _linux_click(abs_x, abs_y, count)
                    if count > 1 and self._ready_button_region:
                        rbn = self._ready_button_region
                        row_rb = (rbn - 1) // grid_cols
                        col_rb = (rbn - 1) % grid_cols
                        x_rb = int(game_ox + (col_rb + 0.5) * cell_w)
                        y_rb = int(game_oy + (row_rb + 0.5) * cell_h)
                        logger.info("\033[93m📋 Clicking ready_button at (%d, %d)\033[0m", x_rb, y_rb)
                        _linux_click(x_rb, y_rb)
                        if self._analyzer is not None:
                            self._analyzer.trigger_event("manual_reset")
                            logger.info("\033[93m📋 Ready button (region %d) clicked → GAME_LOBBY\033[0m", self._ready_button_region)
                    return

                # Windows: use win32api
                with mss() as sct:
                    monitors = sct.monitors
                    monitor_index = self._capture.monitor_index
                    if monitor_index < 1 or monitor_index >= len(monitors):
                        logger.error("Controller: click_grid_region - monitor index %d out of range", monitor_index)
                        return
                    mon = monitors[monitor_index]
                    abs_left = mon["left"] + region[0]
                    abs_top = mon["top"] + region[1]
                abs_x = int(abs_left + (col_idx + 0.5) * cell_w)
                abs_y = int(abs_top + (row_idx + 0.5) * cell_h)
                logger.info("\033[93m📋 Clicking %s at (%d, %d) [monitor %d offset %d,%d] x%d\033[0m",
                            label, abs_x, abs_y, monitor_index, mon["left"], mon["top"], count)
                def _raw_click(x, y):
                    ctypes.windll.user32.SetCursorPos(x, y)
                    time.sleep(0.05)
                    ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTDOWN
                    time.sleep(0.05)
                    ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTUP

                for i in range(count):
                    _raw_click(abs_x, abs_y)
                    if i < count - 1:
                        time.sleep(0.5)

                if count > 1 and self._ready_button_region:
                    rbn = self._ready_button_region
                    row_rb = (rbn - 1) // grid_cols
                    col_rb = (rbn - 1) % grid_cols
                    x_rb = int(abs_left + (col_rb + 0.5) * cell_w)
                    y_rb = int(abs_top + (row_rb + 0.5) * cell_h)
                    logger.info("\033[93m📋 Clicking ready_button at (%d, %d)\033[0m", x_rb, y_rb)
                    _raw_click(x_rb, y_rb)
                    if self._analyzer is not None:
                        self._analyzer.trigger_event("manual_reset")
                        logger.info("\033[93m📋 Ready button (region %d) clicked → GAME_LOBBY\033[0m", self._ready_button_region)
            except Exception:
                logger.exception("Controller: click_grid_region failed")

        if block:
            _do_click()
        else:
            threading.Thread(target=_do_click, daemon=True).start()

    def popup_click_allowed(self, popup: str, cooldown: float = 30.0) -> bool:
        """Return True if `popup` has not been clicked within `cooldown` seconds."""
        last = self._popup_last_clicked.get(popup, 0.0)
        return time.time() - last >= cooldown

    def record_popup_click(self, popup: str) -> None:
        """Record that `popup` was just clicked (starts its cooldown)."""
        self._popup_last_clicked[popup] = time.time()

    def click_crop(self, coords: "CropCoords", block: bool = False, count: int = 1,
                   region_name: str = None, detach_pointer: bool = False):
        """Move the mouse to the centre of a named crop region and left-click it.

        Uses percentage-coordinate CropCoords (from crop_region.py) to derive
        the absolute screen position via crop_centre().

        Args:
            coords: CropCoords percentage-coordinate bounding box for the target region.
            block: If True run in the calling thread; otherwise spawn a daemon thread.
            count: Number of times to click the region (0.5s apart when count > 1).
            region_name: Human-readable label used in log messages.
            detach_pointer: Linux only: hold the host pointer away for the click
                even with the operator's mouse at rest over the window (ADR 213).
        """
        def _do_click():
            if self._simulate_os_input:
                label = region_name or f"({coords.x1:.2f},{coords.y1:.2f})"
                self._record_action_intent(
                    "click_crop",
                    region_name=label,
                    count=int(count),
                    coords={"x1": coords.x1, "y1": coords.y1, "x2": coords.x2, "y2": coords.y2},
                )
                return
            try:
                if self._capture is None:
                    logger.error("Controller: click_crop - no capture reference")
                    return
                region = self._capture.region
                cap_w, cap_h = region[2], region[3]
                label = region_name or f"({coords.x1:.2f},{coords.y1:.2f})"

                if sys.platform != "win32":
                    # Linux: compute absolute coords from game window offset
                    offset = None
                    for _attempt in range(3):
                        offset = self._capture.game_screen_offset
                        if offset is not None:
                            break
                        time.sleep(0.05)
                    if offset is None:
                        logger.error("click_crop: game window offset not known yet (3 retries)")
                        return
                    game_ox, game_oy = offset
                    abs_x, abs_y = crop_centre(coords, cap_w, cap_h, game_ox, game_oy)
                    logger.info("\033[93m📋 Clicking %s at (%d, %d) [game offset %d,%d] x%d\033[0m",
                                label, abs_x, abs_y, game_ox, game_oy, count)
                    if _may_inject("click"):
                        _linux_click(abs_x, abs_y, count, detach=detach_pointer)
                    return

                # Windows: use win32api
                with mss() as sct:
                    monitors = sct.monitors
                    monitor_index = self._capture.monitor_index
                    if monitor_index < 1 or monitor_index >= len(monitors):
                        logger.error("Controller: click_crop - monitor index %d out of range", monitor_index)
                        return
                    mon = monitors[monitor_index]
                    abs_left = mon["left"] + region[0]
                    abs_top = mon["top"] + region[1]
                abs_x, abs_y = crop_centre(coords, cap_w, cap_h, abs_left, abs_top)
                logger.info("\033[93m📋 Clicking %s at (%d, %d) [monitor %d offset %d,%d] x%d\033[0m",
                            label, abs_x, abs_y, monitor_index, mon["left"], mon["top"], count)

                def _raw_click(x, y):
                    ctypes.windll.user32.SetCursorPos(x, y)
                    time.sleep(0.05)
                    ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTDOWN
                    time.sleep(0.05)
                    ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTUP

                for i in range(count):
                    _raw_click(abs_x, abs_y)
                    if i < count - 1:
                        time.sleep(0.5)
            except Exception:
                logger.exception("Controller: click_crop failed")

        if block:
            _do_click()
        else:
            threading.Thread(target=_do_click, daemon=True).start()

    def mission_token(self) -> int:
        """The cancel generation now. An automatic launch takes this BEFORE it
        starts the mission's thread and passes it as ``token`` (CR-018-19)."""
        with self._mission_generation_lock:
            return self._mission_generation

    def _claim_mission_cancel(self, name: str, token: "int | None") -> bool:
        """Mission entry: clear the stale cancel flag, unless a cancel arrived
        after the mission was requested. CR-018-19 (carried from CR-016-01).

        Every mission used to clear ``_mission_cancel`` on entry, so a cancel
        issued between the launch and the new thread reaching that line was
        swallowed and the mission flew anyway. With a token from the launch,
        a newer generation means exactly that cancel: refuse. ``token=None``
        is an operator launch, which keeps the old meaning: the operator's
        press is newer than any cancel before it. This is the only place the
        flag is cleared.
        """
        with self._mission_generation_lock:
            if token is not None and token != self._mission_generation:
                logger.info("Controller: %s - cancelled before it started "
                            "(requested at generation %d, now %d), not starting",
                            name, token, self._mission_generation)
                return False
            self._mission_cancel.clear()
            return True

    def _await_mission(self, name: str, thread: threading.Thread) -> None:
        """The shared tail of a mission method: wait for the runner, join it."""
        while not self._mission_complete.wait(timeout=0.05):
            if self._mission_exit_requested():
                logger.info("Controller: exit requested, aborting mission wait")
                self.cancel_mission()
                break
        thread.join(timeout=2.0)
        # Small delay to let keyboard library settle after key presses
        time.sleep(0.2)
        logger.info("\033[91mController: %s - method exiting\033[0m", name)

    def cancel_mission(self):
        """Request cancellation of any running mission.

        Sets the cancel flag which maneuvers poll and stops the standalone
        weapon loop. search_and_destroy_loop self-terminates when it sees
        _mission_cancel. Mission completion/lock release are finalized by
        the mission runner thread.
        """
        logger.info("\033[91mController: cancel_mission called\033[0m")
        # Under the token lock, so a mission entry either sees this cancel's
        # generation or clears before it and then sees the flag (CR-018-19).
        with self._mission_generation_lock:
            self._mission_generation += 1
            self._mission_cancel.set()
        self.stop_weapon_loop()
        # HLDD 005 Sustained-Hold Actuation (2026-09-23): a held roll/pitch
        # key does not self-expire the way a bounded tap did — a
        # cancellation mid-hold must let go of it explicitly, the same as
        # every other held-key state this method's callers already expect
        # cancel_mission() to clean up.
        self.release_tracking_holds(why="cancel_mission")

    def _mission_exit_requested(self) -> bool:
        """True when a mission loop should abort for a real program exit.

        @relation(FR-009, scope=function)

        `_exit_event` stays set for the rest of the process once the FIRST
        Backspace fires (ADR 099) — the main loop needs it to break out into
        standby, and nothing ever clears it. But standby deliberately keeps
        hotkeys alive so the operator can restart the mission by hand while
        MetalStorm keeps running, and 'u'/'y' start a fresh mission thread
        that immediately saw the stale flag and self-cancelled within one
        poll tick (measured 2026-09-06, over 2 min: every hotkey-started
        mission_j20 during standby logged "exit requested, aborting mission
        wait" ~50ms after "adaptive mission running", so it never actually
        ran). `_operator_stop_event` is the same signal `__init__` already
        uses to tell a real exit apart from the Backspace/standby path — SIGTERM
        and the startup-stall exit set `_exit_event` without it.
        """
        return bool(self._exit_event is not None and self._exit_event.is_set()
                    and not self._operator_stop_event.is_set())

    def close_all_requested(self) -> bool:
        """True once the operator's SECOND Backspace has arrived (ADR 099)."""
        return self._close_all_event.is_set()

    def wait_for_close_all(self, timeout=None) -> bool:
        """Block until the second Backspace, or `timeout`. True if it arrived."""
        return self._close_all_event.wait(timeout=timeout)

    def release_hotkeys(self) -> None:
        """Deregister keyboard hooks. Split out of cleanup() so standby can keep
        listening for the second Backspace after the session has ended."""
        if keyboard_module:
            try:
                keyboard_module.unhook_all()
                logger.info("Controller: all keyboard hooks deregistered")
            except ImportError as exc:
                logger.warning("Controller: keyboard unhook skipped — %s", exc)
            except Exception:
                logger.exception("Controller: keyboard unhook failed")

    def _manual_takeover_active(self) -> bool:
        """True while the operator holds the aircraft (SAF-001). Never raises —
        it gates every key press, so a failure here must not stop flares."""
        try:
            return (self._analyzer is not None
                    and self._analyzer.game_state == GameState.GAME_BATTLE_MANUAL)
        except Exception:
            return False

    def _press_veto(self, key: str, owner: str) -> "str | None":  # noqa: ARG002 - the Actuator's veto signature
        """The Actuator's press veto (ADR 224): in a takeover no key but flares
        goes down, whichever writer asks. The writers' own checks stay; this is
        the one a new writer cannot forget. Flares are exempt by key, as in
        `_execute_key_press`: a defensive reflex that commands no flight axis.

        @relation(SAF-001, scope=function)
        """
        if key != DEPLOY_FLARES_KEY and self._manual_takeover_active():
            return "manual takeover (SAF-001)"
        return None

    def _flight_writers(self) -> "tuple[_Writer, ...]":
        """Every writer of flight input, in the order takeover and shutdown stop it.

        CR-018-10: this one list replaces the two that release_for_manual_takeover()
        and cleanup() kept by hand. Those drifted three times: _disengage_stop was
        missing from takeover until 2026-09-09 and from cleanup until CR-019-04, and
        the afterburner evade was missing from both until CR-018-07. A thread this
        class starts must be listed here or exempted, with a reason, in
        tests/test_flight_writers.py.

        Built on every call, so the thread handles are the current ones.
        """
        def _set(event):
            return lambda _reason: event.set()

        def _stop_eject(reason):
            self._eject_stop_reason = reason
            self._eject_stop.set()

        return (
            # The pursuit loop waits on _eject_stop too, so one stop ends both.
            _Writer("eject and pursuit", _stop_eject,
                    lambda: (self._eject_thread, self._pursuing_thread),
                    ("eject_and_dive", "pursue_and_engage")),
            _Writer("missile evade", _set(self._me_stop),
                    lambda: (self._me_thread,), ("missile_evade_mode",)),
            _Writer("climb", _set(self._climb_stop),
                    lambda: (self._climb_thread,), ("climb_mode",)),
            # ADR 107: it holds two flight axes.
            _Writer("boundary turn", _set(self._boundary_turn_stop),
                    lambda: (self._boundary_turn_thread,), ("boundary_turn_mode",)),
            _Writer("spawn guard", _set(self._sg_stop),
                    lambda: (self._sg_thread,), ("start_spawn_guard",)),
            # Only takeover and shutdown set this, never a plain mission cancel;
            # see disengage_roll_right.
            _Writer("disengage roll", _set(self._disengage_stop),
                    lambda: (self._disengage_thread,), ("disengage_roll_right",)),
            _Writer("afterburner evade", self._ab_evade.stop,
                    lambda: (self._ab_evade.thread,), ("_start_afterburner_evade",)),
            _Writer("flare roll", self._flare_roll.stop,
                    lambda: (self._flare_roll.thread,), ("flare_roll",)),
            # ADR 203: `q`, not a flight axis, but a held key all the same.
            _Writer("special weapon hold", self._special_hold.stop,
                    lambda: (self._special_hold.thread,), ("hold_special_weapon",)),
            # Missions, and the weapon loop they start, end on _mission_cancel.
            _Writer("missions and weapon loop", lambda _reason: self.cancel_mission(),
                    lambda: (),
                    ("mission_j20", "mission_acs", "start_weapon_loop",
                     "_start_default_mission",
                     "restart_last_mission",
                     "start_acs_mission")),
            # Explicit, independent of cancel_mission()'s own call: the blanket
            # INJECTABLE_KEYS release physically lets go of every key but does not
            # know about _roll_held/_pitch_held/_roll_hold_reason. Without this,
            # a takeover could leave that state claiming a key is held after the X
            # server released it (HLDD 005 Sustained-Hold Actuation, 2026-09-23).
            _Writer("tracking holds",
                    lambda reason: self.release_tracking_holds(why=reason),
                    lambda: ()),
            _Writer("search and destroy",
                    lambda _reason: self.stop_search_and_destroy_loop(), lambda: (),
                    ("_start_search_and_destroy_locked",)),
            _Writer("boresight engage",
                    lambda _reason: self.stop_boresight_engage_loop(), lambda: (),
                    ("_start_boresight_engage_locked",)),
        )

    def _stop_flight_writers(self, reason: str) -> None:
        """Tell every flight writer to stop. One failure does not skip the rest."""
        for writer in self._flight_writers():
            try:
                writer.stop(reason)
            except Exception:
                logger.exception("Controller: stopping %s failed during %s",
                                 writer.name, reason)

    def _join_flight_writers(self, budget_s: float) -> None:
        """Wait, within one shared budget, for the writers' threads to finish."""
        deadline = time.time() + budget_s
        for writer in self._flight_writers():
            for thread in writer.threads():
                if (thread is None or not thread.is_alive()
                        or thread is threading.current_thread()):
                    continue
                thread.join(timeout=max(0.0, deadline - time.time()))
                if thread.is_alive():
                    logger.warning("Controller: %s thread still running after its stop",
                                   writer.name)

    def release_for_manual_takeover(self) -> None:
        """Hand the aircraft to the operator: stop every writer, release every
        key (SAF-001).

        The FSM transition alone is not enough. Tactic holds and loops run in
        their own threads with their own budgets, and a key already pressed
        stays pressed — the X server holds key state, not this process. Called
        from the GAME_BATTLE_MANUAL entry hook so it runs however takeover was
        reached.
        """
        self._stop_flight_writers("manual takeover")
        if keyboard_module and not self._simulate_os_input:
            # CR-018-09: name what wingman was holding, before the sweep drops it.
            held = _actuator.held()
            _actuator.release_all(INJECTABLE_KEYS, "Controller: takeover", _LATCH_NOTE)
            logger.info("Controller: manual takeover — all injectable keys released "
                        "(held by wingman: %s)",
                        ", ".join(f"{k} by {'/'.join(o)}" for k, o in sorted(held.items()))
                        or "none")

    def operator_stop_requested(self) -> bool:
        """True when the operator stopped the session with Backspace (ADR 099).

        Distinct from `exit_requested`, which SIGTERM and the startup-stall exit
        also set. Only a deliberate operator stop tears the session down.
        """
        return self._operator_stop_event.is_set()

    def finish_round_requested(self) -> bool:
        """True while a deferred finish-round-then-exit is pending (ADR 094)."""
        return self._finish_round_event.is_set()

    def request_finish_round(self, requested: bool = True) -> None:
        """Set or clear the deferred exit. Exposed for tests and future callers."""
        self._finish_round_event.set() if requested else self._finish_round_event.clear()

    def hud_altitude_age_s(self) -> "tuple[bool, float | None]":
        """(known, seconds since the HUD's altitude was last read) (ADR 200).

        The altitude is on the HUD whenever the aircraft flies and nowhere on the
        lobby, the matchmaking panel or the respawn screen. ``known`` is False
        when there is no telemetry to ask (no analyzer, or its lock timed out):
        the callers then fail open. The age is None when no altitude was ever read.
        """
        if self._analyzer is None:
            return False, None
        try:
            snap = self._analyzer.get_telemetry()
        except Exception:
            return False, None
        if snap is None:
            return False, None
        return True, snap.altitude.age_s(snap.taken_at_s)

    def hud_seen_age_s(self) -> "float | None":
        """Seconds since the HUD showed a plausible speed or altitude (ADR 195),
        for the pursuit's no-HUD stop (ADR 200). None when there is no analyzer
        to ask: the caller then fails open.

        The raw reading, before the plausibility filter: a filter that rejects or
        clears its altitude still saw the HUD digits. `hud_altitude_age_s` returns
        None after such a clear, which the stop took for "no altitude since the
        pursuit began" and ended live chases (2026-12-21 04:36:20 and 04:47:13,
        after misreads of 76291 and 71067 m).
        """
        if self._analyzer is None:
            return None
        try:
            return float(self._analyzer.hud_telemetry_age_s())
        except Exception:
            return None

    def start_key_has_hud(self, key: str) -> bool:
        """True when a start key may start a mission: the HUD was read lately (ADR 200).

        A 'u' or 'o' typed into the party chat in matchmaking started the pursuit
        there (2026-11-20 09:25:49 and 09:26:11), and the pursuit tapped 'f' into
        the chat box 211 times. A 0 window turns the check off.
        """
        window = self._start_key_hud_window_s
        if window <= 0:
            return True
        known, age = self.hud_altitude_age_s()
        if not known or (age is not None and age <= window):
            return True
        logger.info(
            "Controller: '%s' key pressed with no HUD altitude for %s — ignored "
            "(typed into the chat? ADR 200; press it once the HUD shows)",
            key, "the whole session" if age is None else "%.0fs" % age)
        return False

    def is_mission_running(self) -> bool:
        """Return True when a mission thread currently holds the mission lock."""
        return self._mission_lock.locked()

    def is_mission_teardown_in_progress(self) -> bool:
        """True while a CANCELLED mission thread still holds the mission lock.

        Distinguishes "a mission is genuinely flying" (lock held, cancel clear)
        from "the lock is held only because a cancelled thread is unwinding"
        (lock held, cancel set — clears when the next mission starts). Callers
        deciding whether to retry a restart need the difference: retrying
        against teardown is correct; retrying against a live mission loops.
        """
        return self._mission_lock.locked() and self._mission_cancel.is_set()

    def capture_frame_age_s(self):
        """Seconds since the capture last produced a frame, or None if unknown.

        None means either no capture is wired, no frame has arrived yet, or the
        capture object does not track freshness (replay/test doubles) — callers
        must treat None as "no staleness evidence", not as stale.
        """
        age_fn = getattr(self._capture, "seconds_since_last_frame", None)
        return age_fn() if age_fn is not None else None

    def start_game_starting_loop(self):
        """Public orchestration entrypoint for the GAME_STARTING loop."""
        self._start_game_starting_loop()

    def is_auto_respawn_restart_enabled(self) -> bool:
        """Return whether automatic respawn restart is currently enabled."""
        return self._auto_respawn_restart

    def set_auto_respawn_restart(self, enabled: bool) -> None:
        """Enable or disable automatic restart after respawn."""
        self._auto_respawn_restart = bool(enabled)

    def stop_eject_sequence(self, reason: str = "respawn_detected") -> None:
        """Cancel an in-progress eject-and-dive sequence if one is active."""
        self._eject_stop_reason = reason
        self._eject_stop.set()
        # Every caller of this method represents a moment the game itself
        # restores the primary loadout — a respawn or a match ending — so
        # the "AMMO_MISSILE currently reads secondary" ambiguity clears here,
        # not only at the next dive's own start. Previously this only reset
        # at trigger_eject_and_dive(), so it could read stale-True for an
        # entire following life with no further eject in it.
        self._eject_weapon_switched = False
        self._eject_defer_switch = False
        # ADR 140 D2: same reasoning applies to padlock state — a respawn
        # (this method's every real caller, tick_handlers.py) restores a
        # forward/chase camera, the highest-confidence signal this design
        # has, needing no visual confirmation.
        self._padlock_engaged = False
        self._padlock_dot_streak_since = None
        # ADR 140 D6: same reasoning — a respawn or match end also ends
        # whatever dive was accumulating correction attempts.
        self._padlock_unknown_correction_attempts = 0

    def _set_last_mission(self, mission_name: str):
        with self._last_mission_lock:
            self._last_mission = mission_name
        self._auto_respawn_restart = True
        self._game_battle_since = time.time()
        if self._analyzer is not None:
            self._analyzer.note_battle_event()
            logger.info("Controller: mission '%s' started → GAME_BATTLE", mission_name)

    def _start_game_starting_loop(self):
        """Background loop active in GAME_STARTING state.

        Every 5 seconds: press GOOD_LUCK_EMOTE_KEY and scan the good_luck region for 'Good Luck'.
        Once detected, wait good_luck_wait_s (interruptible on battle-alive
        evidence) then launch mission_j20.

        @relation(FR-003, scope=function)
        """
        # Clear any stale cancel from prior states (mirrors the mission_j20 pattern).
        # cancel_mission() is called on on_enter_GAME_LOBBY; without this clear the loop
        # would see the flag already set and exit immediately. No token: the loop
        # ends on its own when the FSM leaves GAME_STARTING.
        self._claim_mission_cancel("game_starting_loop", None)

        if self._starting_signal == "hud":
            threading.Thread(target=self._game_starting_hud_loop, daemon=True).start()
            return

        good_luck_event = threading.Event()
        ocr_running = threading.Event()

        def _do_ocr_scan():
            """Run Good Luck OCR in background; sets good_luck_event on detection."""
            try:
                time.sleep(0.5)  # Allow 'Good Luck' screen to appear before capturing
                if self._capture is None:
                    return

                frame = self._capture.grab_from_thread()
                if self._analyzer is not None and self._analyzer.scan_region_for_good_luck(frame):
                    good_luck_event.set()
                    if self._on_good_luck_frame is not None:
                        try:
                            self._on_good_luck_frame(frame)
                        except Exception:
                            logger.exception("Controller: on_good_luck_frame callback error")
            except Exception:
                logger.exception("Controller: game_starting OCR scan error")
            finally:
                ocr_running.clear()

        def _in_starting():
            return (self._analyzer is not None
                    and self._analyzer.game_state == GameState.GAME_STARTING
                    and not self._mission_cancel.is_set())

        def _loop():
            logger.info("Controller: game_starting loop started - pressing '%s' key every 5s until 'Good Luck' detected", GOOD_LUCK_EMOTE_KEY)
            loop_start = time.time()
            max_wait = self._starting_max_wait_s  # safety timeout: GAME_STARTING → GAME_STARTING_STALLED if Good Luck never detected
            health_scan_armed = False
            try:
                while _in_starting():
                    # Press GOOD_LUCK_EMOTE_KEY every interval — unless capture has
                    # gone stale (display loss / pipeline stall): the game may no
                    # longer be on screen, so the press would land in whatever
                    # window is focused. The loop itself keeps running so the
                    # Good-Luck timeout can still move the FSM to stalled.
                    frame_age = self.capture_frame_age_s()
                    if (frame_age is not None
                            and frame_age > self._capture_stale_inject_s):
                        logger.warning(
                            "Controller: game_starting - no frame for %.1fs "
                            "(limit %.0fs) - suppressing '%s' press",
                            frame_age, self._capture_stale_inject_s, GOOD_LUCK_EMOTE_KEY)
                    elif self._simulate_os_input:
                        self._record_action_intent("key_tap", key=GOOD_LUCK_EMOTE_KEY, action="game_starting_loop")
                        logger.info("Controller: game_starting - simulated '%s' key tap", GOOD_LUCK_EMOTE_KEY)
                    elif keyboard_module:
                        # Bracket + grace so the XRecord echo of OUR OWN press is
                        # recognizable as programmatic. The start hotkey (then
                        # 'u', the same key; Home since ADR 212) used to
                        # dismiss echoes by FSM state (== GAME_STARTING), which
                        # also ate GENUINE resume presses whenever the FSM was
                        # wedged in GAME_STARTING (2026-08-01: five human
                        # presses in 3s all logged as "XTest echo ... ignoring").
                        self._inc_programmatic_key(GOOD_LUCK_EMOTE_KEY)
                        try:
                            _actuator.tap(GOOD_LUCK_EMOTE_KEY, "game_starting_loop")
                        finally:
                            self._arm_release_grace(GOOD_LUCK_EMOTE_KEY)
                            self._dec_programmatic_key(GOOD_LUCK_EMOTE_KEY)
                        logger.info("Controller: game_starting - pressed '%s' key", GOOD_LUCK_EMOTE_KEY)

                    # Start async OCR scan if one isn't already running
                    if self._capture is not None and not ocr_running.is_set():
                        ocr_running.set()
                        threading.Thread(target=_do_ocr_scan, daemon=True).start()

                    # 5-second interruptible wait; breaks early on Good Luck detection or state change.
                    # After 10 s gate: also arm health scan and check game_battle_alive each tick.
                    for _ in range(50):  # 50 * 0.1s = 5s
                        if good_luck_event.wait(timeout=0.1) or not _in_starting():
                            break
                        if not health_scan_armed and time.time() - loop_start >= 10.0:
                            health_scan_armed = True
                            if self._analyzer is not None:
                                self._analyzer.arm_starting_health_scan()
                                logger.info("Controller: game_starting health-scan fallback armed (10s gate)")
                        if health_scan_armed and self._analyzer is not None and self._analyzer.game_battle_alive:
                            logger.info(
                                "\033[92mController: game_battle_alive detected in GAME_STARTING "
                                "— launching mission immediately\033[0m")
                            self._analyzer.trigger_event("good_luck_detected")
                            if not self.take_claimed_round():
                                self._start_default_mission()
                            return

                    if not _in_starting():
                        # If cancel fired while FSM is still GAME_STARTING, push it to
                        # stalled — but not on program exit: shutdown cancels the
                        # mission too, and firing starting_timeout then only stamps a
                        # spurious STALLED warning into the log tail (observed
                        # 2026-08-17, Backspace during matchmaking).
                        if (self._mission_cancel.is_set()
                                and not (self._exit_event is not None
                                         and self._exit_event.is_set())
                                and self._analyzer is not None
                                and self._analyzer.game_state == GameState.GAME_STARTING):
                            self._analyzer.trigger_event("starting_timeout")
                        return

                    if time.time() - loop_start > max_wait:
                        logger.warning("Controller: game_starting timed out after %ds without 'Good Luck'", max_wait)
                        if self._analyzer is not None:
                            self._analyzer.trigger_event("starting_timeout")
                        return

                    if good_luck_event.is_set():
                        good_luck_wait = self._good_luck_wait_s
                        logger.info("\033[92mController: 'Good Luck' detected - waiting %ds before starting '%s' mission\033[0m", good_luck_wait, MISSION_J20_KEY)
                        # The wait is interruptible: game_battle_alive means the
                        # aircraft is already in the world, so there is nothing left
                        # to wait for. Previously this polled only _in_starting(),
                        # so no signal could shorten it — and nothing scanned the
                        # screen during the window at all (2026-08-05 review).
                        gl_start = time.time()
                        bypassed = False
                        for _ in range(int(good_luck_wait * 10)):  # N * 0.1s = Ns
                            if not _in_starting():
                                return
                            if (self._good_luck_bypass_on_alive
                                    and self._analyzer is not None
                                    and self._analyzer.game_battle_alive):
                                logger.info(
                                    "\033[92mController: game_battle_alive after %.1fs of the %ds "
                                    "Good-Luck wait — bypassing the remainder\033[0m",
                                    time.time() - gl_start, good_luck_wait)
                                bypassed = True
                                break
                            self._mission_cancel.wait(timeout=0.1)   # clear here: _in_starting() checked it
                        if not bypassed:
                            logger.info(
                                "Controller: Good-Luck wait ran the full %ds without a "
                                "battle-alive signal", good_luck_wait)
                        if _in_starting():
                            self._analyzer.trigger_event("good_luck_detected")
                            if not self.take_claimed_round():
                                logger.info("Controller: game_starting - launching %s mission",
                                            self.launch_mission_name().upper())
                                self._start_default_mission()
                        return
            except Exception:
                logger.exception("Controller: game_starting loop error")
            finally:
                if self._analyzer is not None:
                    self._analyzer.disarm_starting_health_scan()
                logger.info("Controller: game_starting loop stopped")

        threading.Thread(target=_loop, daemon=True).start()

    def _game_starting_hud_loop(self) -> None:
        """GAME_STARTING under mission.starting_signal: hud (ADR 189).

        Presses nothing. Grabs a frame every starting_health_probe_interval_s and
        offers it to the analyzer's HUD probe, which reads health, speed and
        altitude from it; launches the mission the moment the probe confirms the
        HUD. The probe is armed at once: its confirmation flag is fresh per arm,
        so the 10 s gate the Good-Luck loop keeps (ADR 032, against a stale
        game_battle_alive) has nothing to guard here.

        The 'u' loop it replaces sent the Good Luck emote to the whole match
        every 5 s, and its launch waited on health anyway: in 1,412 November
        launches the Good Luck timer was either cut short by health (801) or ran
        out a median 0.7 s before health showed (611).

        @relation(FR-003, scope=function)
        """
        if self._analyzer is None:
            return
        interval = self._starting_probe_interval_s
        max_wait = self._starting_max_wait_s
        loop_start = time.time()

        def _in_starting():
            return (self._analyzer.game_state == GameState.GAME_STARTING
                    and not self._mission_cancel.is_set())

        logger.info(
            "Controller: game_starting loop started - watching the HUD (health, speed, "
            "altitude) every %.1fs; no '%s' press (ADR 189)", interval, MISSION_J20_KEY)
        self._analyzer.arm_starting_health_scan()
        try:
            while _in_starting():
                if self._capture is not None:
                    self._analyzer.probe_starting_frame(self._capture.grab_from_thread())
                deadline = time.time() + interval
                while time.time() < deadline:
                    if self._analyzer.starting_battle_confirmed or not _in_starting():
                        break
                    self._mission_cancel.wait(timeout=0.05)
                if self._analyzer.starting_battle_confirmed and _in_starting():
                    logger.info(
                        "\033[92mController: HUD up %.1fs into GAME_STARTING — "
                        "launching mission\033[0m", time.time() - loop_start)
                    self._analyzer.trigger_event("good_luck_detected")
                    if not self.take_claimed_round():
                        logger.info("Controller: game_starting - launching %s mission",
                                    self.launch_mission_name().upper())
                        self._start_default_mission()
                    return
                if not _in_starting():
                    break
                if time.time() - loop_start > max_wait:
                    logger.warning(
                        "Controller: game_starting timed out after %ds without the HUD",
                        max_wait)
                    self._analyzer.trigger_event("starting_timeout")
                    return
            # Left GAME_STARTING without the HUD. As in the Good-Luck loop: a
            # cancel while the FSM still says GAME_STARTING goes to stalled, except
            # on program exit (2026-08-17).
            if (self._mission_cancel.is_set()
                    and not (self._exit_event is not None and self._exit_event.is_set())
                    and self._analyzer.game_state == GameState.GAME_STARTING):
                self._analyzer.trigger_event("starting_timeout")
        except Exception:
            logger.exception("Controller: game_starting HUD loop error")
        finally:
            self._analyzer.disarm_starting_health_scan()
            logger.info("Controller: game_starting loop stopped")

    def _jet_on_record(self) -> "str | None":
        """The jet read off the lobby, or None. A failed read is no reading."""
        if self._jet_source is None:
            return None
        try:
            return self._jet_source()
        except Exception as exc:
            log_suppressed(logger, "jet_source", exc)
            return None

    def launch_mission_name(self) -> str:
        """The mission a launch flies: the one the jet's profile names, else
        mission.default_mission (ADR 171)."""
        return (mission_for_jet(self._jet_on_record(), self._jet_profiles)
                or self._default_mission)

    def _start_default_mission(self):
        """Record and launch the mission for the jet on record (launch_mission_name).

        The one place battle entry chooses between missions, so the two
        GAME_STARTING launch paths, the restart fallback and the 'u' hotkey
        (ADR 145) cannot disagree. Resolves the mission method at call time, not
        import time. An unknown name falls back to j20.

        A respawn does not come through here: it restarts the last mission, which
        is right, since a jet changes only in the lobby.
        """
        missions = {"j20": self.mission_j20, "acs": self.mission_acs}
        name = self.launch_mission_name()
        name = name if name in missions else "j20"
        # ADR 171 mission trial: a J-20 round drawn to fly acs, so the two missions'
        # round scores can be set against each other. Drawn here, once a round: a
        # respawn restarts the last mission and keeps the round's arm.
        arm = None
        if name == "j20" and self._j20_acs_share > 0.0:
            arm = round_trial.draw(self._mission_rng, self._j20_acs_share, "acs", "j20")
            name = arm
        logger.info("Controller: jet %s flies mission %s (ADR 171%s)",
                    self._jet_on_record() or "not read", name,
                    "" if arm is None else ", the mission trial's arm")
        if arm is not None and self._round_note is not None:
            try:
                self._round_note("mission_arm_" + arm, time.time())
            except Exception as exc:
                log_suppressed(logger, "mission_trial_note", exc)
        self._set_last_mission(name)
        # CR-018-19: taken before the thread starts, so a cancel that lands
        # before the mission reaches its entry is not swallowed there.
        token = self.mission_token()
        threading.Thread(target=missions[name], kwargs={"token": token},
                         daemon=True).start()

    def _airframe_handed_back(self) -> "str | None":
        """Why wingman must not start flying on its own right now, or None.

        CR-019-01/02: the automatic starters — the respawn and disengage
        restarts, eject_and_dive, pursue_and_engage — each run late on their
        own thread and used to start after Backspace (standby), an exit, or a
        manual takeover had already stopped everything. Operator hotkeys do
        not come through here, so restarting by hand still works.
        """
        if self._operator_stop_event.is_set():
            return "operator stop (standby)"
        if self._exit_event is not None and self._exit_event.is_set():
            return "exit requested"
        if self._manual_takeover_active() or self._manual_round_hold.is_set():
            return "manual takeover"
        if self._lobby_manual_hold.is_set():
            return "lobby manual"
        return None

    def restart_last_mission(self, climb_back: bool = False):
        """Restart the most recently started mission, defaulting to the configured mission when none recorded.

        Returns:
            True  — mission was successfully restarted (or started as the default).
            False — mission is currently running (lock held), or the airframe
                    has been handed back (`_airframe_handed_back`); restart skipped.
        """
        blocked = self._airframe_handed_back()
        if blocked:
            logger.warning("Controller: automatic mission restart refused — %s", blocked)
            return False
        if self.is_mission_running():
            logger.warning("\033[91mController: cannot restart mission - previous mission still in progress (lock held)\033[0m")
            return False

        with self._last_mission_lock:
            mission = self._last_mission
        token = self.mission_token()   # CR-018-19: before any thread starts

        if mission == "j20":
            logger.info("Controller: restarting last mission (J20)")
            # climb_back: this is the return from a rearm (ADR 171), not a new life.
            threading.Thread(target=self.mission_j20,
                             kwargs={"token": token, "climb_back": climb_back},
                             daemon=True).start()
            return True
        if mission == "acs":
            logger.info("Controller: restarting last mission (ACS)")
            threading.Thread(target=self.mission_acs, kwargs={"token": token},
                             daemon=True).start()
            return True

        # No prior mission recorded — reached GAME_BATTLE via GAME_UNKNOWN (Good Luck
        # not detected, stalled start). Default to the configured mission (j20
        # unless mission.default_mission says otherwise) rather than doing nothing.
        logger.info("Controller: no prior mission recorded — defaulting to %s",
                    self.launch_mission_name().upper())
        self._start_default_mission()
        return True

    def cleanup(self, keep_hotkeys: bool = False):
        """Stop injection activity, release held keys, deregister hooks.

        `keep_hotkeys=True` tears down every hotkey except Backspace itself
        and 'z' (ADR 169), so standby is equivalent to a `make g` session
        (MetalStorm running with no wingman attached) plus a listener for the
        close signal — not the operator's own flight. Every other injected
        key, mission hotkey and takeover key is gone; only the second
        Backspace or 'z' still does anything. Everything else still runs: the writers stop and
        every injectable key is released, so nothing wingman was holding
        survives into the operator's manual flight.

        Before this, standby kept EVERY hotkey live — 'u' still restarted
        the J20 mission, maneuver keys still cancelled it, etc. — because
        `keep_hotkeys=True` simply skipped `unhook_all()` entirely. Observed
        2026-09-11: pressing 'u' during standby silently re-engaged the
        mission 5.5s before a second Backspace closed everything, which is
        not "MetalStorm is yours to fly" — it is wingman still partly
        attached. Re-registering just Backspace, from the same closure
        `__init__` already built (`self._exit_script_hotkey`), needs no
        change to that hotkey's own first/second-press logic.

        Order matters: XTest-injected key state lives in the X SERVER, not this
        client, so it survives process exit — and daemon threads die without
        running their finally blocks. Exiting mid-eject (NOSE_DOWN held, or the
        120s afterburner hold) therefore left 'k'/'e' logically pressed for the
        whole X session. Stop the writers first, then release every key this
        controller can inject, unconditionally (releasing an un-pressed key is
        a no-op).

        @relation(SAF-007, scope=function)
        """
        # 1. Stop the writers so nothing re-presses after our releases, then wait
        #    for their finally blocks: those release each writer's own keys with
        #    the echo grace, and the boundary turn's does the SAF-010 push.
        self._stop_flight_writers("shutdown")
        self._join_flight_writers(_WRITER_JOIN_BUDGET_S)
        # The pursuit's terrain worker (Code Review 019) presses nothing; the
        # pursuit's own end stops it, and this stops it when that end did not run.
        if self._path_perception is not None:
            try:
                self._path_perception.stop(timeout=0.5)
            except Exception as exc:
                log_suppressed(logger, "clear_path_stop", exc)
        if self._closing_brake.enabled:
            try:
                logger.info("CLOSEBRAKE: %s; %d holds, %.1f s", self._closing_brake.summary(),
                            self._closing_brake_count, self._closing_brake_held_s)
            except Exception as exc:
                log_suppressed(logger, "closing_brake_summary", exc)
        if self._turn_brake.enabled:
            try:
                logger.info("TURNBRAKE: %s; %d holds, %.1f s; afterburner %d holds, %.1f s",
                            self._turn_brake.summary(), self._turn_brake_count,
                            self._turn_brake_held_s, self._turn_burner_count,
                            self._turn_burner_held_s)
            except Exception as exc:
                log_suppressed(logger, "turn_brake_summary", exc)
        for line in self._target_lead.summary_lines():
            logger.info(line)
        if self._lead_ring is not None:
            try:
                logger.info("LEADRING: %s", self._lead_ring.summary())
                if self._ring_on_tally:
                    logger.info("GUNAIM: ring within %.0f px under 1.2 km: %s", self._ring_fire_px,
                                "; ".join("%s arm %d of %d pictures" % (a, t[1], t[0])
                                          for a, t in sorted(self._ring_on_tally.items())))
                if self._gun_damage is not None:
                    self._gun_damage.flush()
                    logger.info("GUNHIT: %s", self._gun_damage.summary())
            except Exception as exc:
                log_suppressed(logger, "gun_lead_summary", exc)
        if self._target_range is not None:
            try:
                self._target_range.stop(timeout=0.5)
            except Exception as exc:
                log_suppressed(logger, "target_range_stop", exc)
        if self._depth_perception is not None:
            try:
                self._depth_perception.stop(timeout=1.0)
            except Exception as exc:
                log_suppressed(logger, "depth_view_stop", exc)

        # 2. Belt-and-braces: release every injectable key.
        if keyboard_module and not self._simulate_os_input:
            # SAF-007: every key wingman injects anywhere must be in this
            # list. 'escape' (press_escape recovery) and MISSION_J20_KEY (the
            # game_starting loop's press_and_release) were missing until the
            # 2026-08-14 audit — a key is stuck if the process dies inside
            # even a press_and_release call.
            # Last-chance safety net on shutdown: this is the release that stops
            # a key surviving the process. A failure is never silent.
            _actuator.release_all(INJECTABLE_KEYS, "Controller: cleanup", _LATCH_NOTE)
            logger.info("Controller: all injectable keys released")

        # 3. Deregister hooks last so the guards above stay active meanwhile.
        if keep_hotkeys:
            if keyboard_module and self._exit_script_hotkey is not None:
                try:
                    keyboard_module.unhook_all()
                    keyboard_module.on_press_key(
                        'backspace', self._exit_script_hotkey, suppress=False)
                    if self._finish_round_hotkey is not None:
                        keyboard_module.on_press_key(
                            FINISH_ROUND_THEN_EXIT, self._finish_round_hotkey,
                            suppress=False)
                    logger.info(
                        "Controller: standby — every hotkey released except "
                        "Backspace and '%s' (equivalent to a wingman-less "
                        "MetalStorm session); either one closes MetalStorm",
                        FINISH_ROUND_THEN_EXIT)
                except Exception:
                    logger.exception(
                        "Controller: failed to narrow hotkeys down to "
                        "Backspace for standby — hooks left as they were")
            else:
                logger.info("Controller: keyboard hooks kept for standby — press "
                            "Backspace again to close MetalStorm")
        elif keyboard_module:
            try:
                keyboard_module.unhook_all()
                logger.info("Controller: all keyboard hooks deregistered")
            except ImportError as exc:
                # keyboard requires root on Linux; not an error if privileges weren't granted.
                logger.warning("Controller: keyboard unhook skipped — %s", exc)
            except Exception:
                logger.exception("Controller: failed to unhook keyboard hooks")
