"""The input layer: wingman's key bookkeeping above the Actuator (Code Review 023 R1).

Every behaviour that presses a key needs the same few things, and until R1 they
lived on `Controller`, so a behaviour moved out of the class still needed `ctrl`
(CR-023-02). They live here now:

- the programmatic-key counts and the post-release grace, which tell the
  operator's hotkey guard that a key event is wingman's own echo
  (`own_press`);
- the simulate-mode intents, recorded instead of pressing when
  `simulate_os_input` is on;
- the bounded tap (`execute_key_press`) and the held climb-family key
  (`climb_key`);
- the throttle arbitration (`THROTTLE_YIELDS`, `may_hold_key`), which the
  Actuator's leases ask through `owner_may_hold`.

The layer knows nothing of `Controller` or the analyzer (ADR 251 D3): it is
given its inputs as callables. They are read on every call, so a test that
swaps `controller.keyboard_module` or patches `Controller._manual_takeover_active`
still reaches every press. `Controller` keeps forwarding methods and attribute
names to it until the tests move (Future 003 §5.1).

The code was moved from `controller.py` without a change of behaviour; it logs
under the controller's logger, with the controller's messages, so log readers
see the same lines.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from .keybindings import AFTERBURNER_KEY, DEPLOY_FLARES_KEY

# The lines are the controller's own, moved here by Code Review 023 R1.
logger = logging.getLogger("wingman.controller")


class InputLayer:
    """Key bookkeeping, simulate-mode intents and throttle arbitration for one controller."""

    # CR-018-09 Phase 2: who may hold the throttle, as data. Each Actuator owner
    # lists the conditions it yields to; docs/architecture.md "Flight-input
    # precedence" is the prose of this table. The Actuator's leases read it through
    # owner_may_hold, and may_hold_key maps its requester names onto it. An owner
    # not listed yields to nothing.
    THROTTLE_YIELDS = {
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
    REQUESTER_OWNER = {
        "cruise": "cruise", "afterburner_evade": "evade", "climb": "climb",
        "missile_evade": "missile_evade", "eject": "eject_and_dive",
        "stall_prevention": "stall_prevention", "rearm_climb": "rearm_climb",
        "turn_burner": "turn_burner",
    }

    def __init__(self, *, keyboard: Callable, actuator: Callable, press_key: Callable,
                 takeover_active: Callable[[], bool], yield_condition: Callable[[str], bool],
                 mission_cancel: Callable[[], threading.Event], simulate: bool = False):
        """
        Args:
            keyboard: returns the keyboard backend, or None when there is none.
            actuator: returns the Actuator every press and release goes through.
            press_key: `press_key(key, owner)`, the focus-gated press (ADR 098).
            takeover_active: True while the operator holds the aircraft (SAF-001).
            yield_condition: whether a `THROTTLE_YIELDS` condition holds now.
            mission_cancel: returns the event that ends a bounded tap early.
            simulate: record intents instead of pressing (`simulate_os_input`).
        """
        self._keyboard = keyboard
        self._actuator = actuator
        self._press_key = press_key
        self._takeover_active = takeover_active
        self._yield_condition = yield_condition
        self._mission_cancel = mission_cancel
        self.simulate = bool(simulate)
        self.action_intents: list[dict] = []
        self.action_intents_lock = threading.Lock()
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
        self.programmatic_key_counts: dict = {}
        self.programmatic_key_lock = threading.Lock()
        # Per-key deadline until which a maneuver-key press is still treated as
        # ours. Covers auto-repeat KeyPress events emitted while we held the key
        # but delivered by the XRecord listener AFTER we released it
        # (see _eject_key / arm_release_grace).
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
        self.release_grace_until: dict = {}
        self.release_grace_s = 1.0

    # --- simulate-mode intents ----------------------------------------------------

    def record_action_intent(self, action_type: str, **payload) -> None:
        intent = {
            "timestamp": time.time(),
            "action_type": action_type,
            **payload,
        }
        with self.action_intents_lock:
            self.action_intents.append(intent)

    def action_intents_snapshot(self) -> list[dict]:
        with self.action_intents_lock:
            return list(self.action_intents)

    # --- wingman's own key events -------------------------------------------------

    def inc_programmatic_key(self, key: str) -> None:
        with self.programmatic_key_lock:
            self.programmatic_key_counts[key] = self.programmatic_key_counts.get(key, 0) + 1

    def dec_programmatic_key(self, key: str) -> None:
        with self.programmatic_key_lock:
            remaining = self.programmatic_key_counts.get(key, 0) - 1
            if remaining <= 0:
                self.programmatic_key_counts.pop(key, None)
            else:
                self.programmatic_key_counts[key] = remaining

    def arm_release_grace(self, key: str, span_s: float = 0.0) -> None:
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
        window = max(self.release_grace_s, 3.0 * span_s)
        with self.programmatic_key_lock:
            self.release_grace_until[key] = time.time() + window

    def own_press(self, key: str) -> "str | None":
        """Why a press of `key` now is wingman's own echo: "held" while wingman holds
        it, "grace" in the trailing window after wingman released it, else None.

        The trailing window: the X server auto-repeats XTest-injected keys (measured
        ~25 Hz), and a repeat emitted while we still held the key can be delivered by
        the XRecord listener a few ms after the release drops the count to zero."""
        with self.programmatic_key_lock:
            if self.programmatic_key_counts.get(key, 0) > 0:
                return "held"
            if time.time() < self.release_grace_until.get(key, 0.0):
                return "grace"
        return None

    def takeover_active(self) -> bool:
        """True while the operator holds the aircraft (SAF-001)."""
        return self._takeover_active()

    # --- presses ------------------------------------------------------------------

    def climb_key(self, key: str, press: bool, action: str = "climb") -> None:
        """Press/release one climb-family key, honoring simulate mode."""
        if self.simulate:
            self.record_action_intent(
                "key_press" if press else "key_release", key=key, action=action)
            return
        if not self._keyboard():
            return
        try:
            if press:
                self._actuator().press(key, action, focus_gate=False)
            else:
                self._actuator().release(key, action)
        except Exception:
            if press:
                logger.exception("Controller: %s press failed for '%s'", action, key)

    def execute_key_press(self, key: str, hold_seconds: float = 2.5, block: bool = True,
                          action_name: str | None = None, ignore_cancel: bool = False) -> None:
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
        if key != DEPLOY_FLARES_KEY and self.takeover_active():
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

        def _hold():
            start = time.time()
            while (time.time() - start) < hold_seconds:
                if not ignore_cancel:
                    if self._mission_cancel().wait(timeout=0.05):
                        logger.debug("Controller: %s cancelled", label)
                        break
                else:
                    time.sleep(0.05)

        def _do_press():
            try:
                if self.simulate:
                    self.record_action_intent("key_press", key=key, hold_seconds=float(hold_seconds), action=label)
                    _hold()
                    self.record_action_intent("key_release", key=key, action=label)
                    logger.debug("%sController: %s complete%s", complete_color_start, label, complete_color_end)
                    return
                if not self._keyboard():
                    logger.error("Controller: keyboard library not available for %s", label)
                    return
                logger.debug("Controller: using keyboard library for '%s' press", key)
                self.inc_programmatic_key(key)
                release_span = 0.0  # measured below; finally must not NameError
                try:
                    self._press_key(key, owner=label)
                    _hold()
                    release_started = time.time()
                    try:
                        self._actuator().release(key, label)
                    except Exception:
                        logger.exception("Controller: failed to release '%s' key", key)
                    release_span = time.time() - release_started
                    logger.debug("%sController: %s complete%s", complete_color_start, label, complete_color_end)
                finally:
                    # Same stale-auto-repeat window as _eject_key: the X server
                    # repeats XTest-held keys, and queued repeats can land
                    # SECONDS after the release under load. Arm before dropping
                    # the count, scaled by the measured release latency.
                    self.arm_release_grace(key, span_s=release_span)
                    self.dec_programmatic_key(key)
            except Exception:
                logger.exception("Controller: %s failed", label)

        if block:
            _do_press()
        else:
            t = threading.Thread(target=_do_press, daemon=True)
            t.start()

    # --- throttle arbitration -----------------------------------------------------

    def owner_may_hold(self, key: str, owner: str) -> bool:
        """May ``owner`` hold ``key`` right now (the Actuator's policy).

        Only the throttle has yields. A pitch or roll lease always counts: its
        owners give the axis up by releasing (ADR 148, ADR 163), not by a policy
        turning."""
        if key != AFTERBURNER_KEY:
            return True
        return not any(self._yield_condition(c)
                       for c in self.THROTTLE_YIELDS.get(owner, ()))

    def may_hold_key(self, key: str, requester: str) -> bool:
        """ADR 139 D4's single arbitration point for the shared throttle and
        airbrake keys, now a lookup into ``THROTTLE_YIELDS`` (CR-018-09 Phase 2).

        ADR 139 D4 replicated each site's gate rather than normalizing them; the
        table keeps those gates exactly, with the two later decisions: CR-018-07
        (the afterburner evade yields to a takeover) and CR-018-08 (and to an
        emergency climb). Every condition is key-independent.
        """
        try:
            owner = self.REQUESTER_OWNER[requester]
        except KeyError:
            raise ValueError(f"_may_hold_key: unknown requester {requester!r}") from None
        return self.owner_may_hold(key, owner)
