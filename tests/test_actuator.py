"""CR-018-09 Phase 1: every key wingman injects goes through the Actuator.

Phase 1 changes no behaviour. What it adds is one place: the structural check
below fails the moment a module presses a key without it, which is how the
five-path state of CR-018-09 came about.
"""

import ast
import logging
import pathlib
import threading
import unittest.mock as mock

import pytest

import wingman.controller as controller
from wingman.actuator import Actuator
from wingman.controller import Controller
from wingman.hold_tactic import HoldTactic
from wingman.keybindings import (
    AFTERBURNER_KEY, NOSE_DOWN_KEY, NOSE_UP_KEY, ROLL_LEFT_KEY, ROLL_RIGHT_KEY,
)

_RAW_KEY_CALLS = {"press", "release", "press_and_release", "send", "write"}
_WINGMAN = pathlib.Path(__file__).resolve().parent.parent / "wingman"


def _allow(_what):
    return True


def _deny(_what):
    return False


# --- structure ---------------------------------------------------------------

def test_no_module_but_the_actuator_calls_the_keyboard_backend():
    """AST, like the config drift guard: `keyboard_module.press` or `.release`
    anywhere else — called directly or picked by a conditional — is a press
    path that skips whatever the Actuator applies."""
    offenders = []
    # Anchored to this file: a relative "wingman" from any other directory
    # globbed nothing, and the guard passed (CR-021-03).
    paths = sorted(_WINGMAN.glob("*.py"))
    assert paths, f"no modules under {_WINGMAN}: the guard would scan nothing"
    for path in paths:
        if path.name == "actuator.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Attribute) and node.attr in _RAW_KEY_CALLS
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "keyboard_module"):
                offenders.append(f"{path}:{node.lineno} keyboard_module.{node.attr}")
    assert offenders == [], offenders


def test_every_press_names_its_owner():
    """The owner is what Phase 2's leases and the takeover log are keyed on. A
    press without one would be the anonymous writer this review is about."""
    missing, seen = [], 0
    # Code Review 023 R1: the input layer presses too, through the callables the
    # controller gives it (`self._press_key(...)`, `self._actuator().press(...)`).
    for name in ("controller.py", "input_layer.py"):
        tree = ast.parse((_WINGMAN / name).read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if ((isinstance(f, ast.Name) and f.id == "_press_key")
                    or (isinstance(f, ast.Attribute) and f.attr == "_press_key")):
                seen += 1
                if not any(k.arg == "owner" for k in node.keywords):
                    missing.append(f"{name}: _press_key at line {node.lineno}")
            elif isinstance(f, ast.Attribute) and f.attr in ("press", "release", "tap"):
                target = f.value
                if isinstance(target, ast.Call):        # self._actuator()
                    target = target.func
                named = (isinstance(target, ast.Name) and target.id == "_actuator") or (
                    isinstance(target, ast.Attribute) and target.attr == "_actuator")
                if named:
                    seen += 1
                    if len(node.args) < 2 and not any(k.arg == "owner" for k in node.keywords):
                        missing.append(f"{name}: _actuator.{f.attr} at line {node.lineno}")
    assert seen, "found no press at all: the scan is looking in the wrong place"
    assert missing == [], missing


# --- the Actuator itself -----------------------------------------------------

def test_a_focus_gated_press_the_guard_refuses_presses_nothing():
    kb = mock.MagicMock()
    act = Actuator(lambda: kb, _deny)
    assert act.press("f", "flares", focus_gate=True) is False
    kb.press.assert_not_called()
    assert act.held() == {}


def test_an_ungated_press_ignores_the_guard():
    """_climb_key's presses never had the focus gate. Phase 1 keeps that."""
    kb = mock.MagicMock()
    act = Actuator(lambda: kb, _deny)
    assert act.press(AFTERBURNER_KEY, "cruise", focus_gate=False) is True
    kb.press.assert_called_once_with(AFTERBURNER_KEY)


def test_releases_are_never_gated():
    kb = mock.MagicMock()
    act = Actuator(lambda: kb, _deny)
    act.release("k", "eject")
    kb.release.assert_called_once_with("k")


def test_the_backend_is_looked_up_on_every_call():
    """Tests swap controller.keyboard_module; a reference captured at import
    would let a test press a REAL key into the X server (CR-016-01)."""
    backends = {"kb": mock.MagicMock()}
    act = Actuator(lambda: backends["kb"], _allow)
    first = backends["kb"]
    backends["kb"] = mock.MagicMock()
    act.press("e", "cruise", focus_gate=False)
    first.press.assert_not_called()
    backends["kb"].press.assert_called_once_with("e")


def test_no_backend_means_no_press():
    act = Actuator(lambda: None, _allow)
    assert act.press("e", "cruise", focus_gate=False) is False
    act.release("e", "cruise")
    act.tap("u", "game_starting_loop")


def test_errors_reach_the_caller_unchanged():
    """Each site keeps its own handling in Phase 1, so the Actuator must not
    swallow what the backend raised."""
    kb = mock.MagicMock()
    kb.release.side_effect = OSError("X connection lost")
    act = Actuator(lambda: kb, _allow)
    with pytest.raises(OSError):
        act.release("e", "cruise")


def test_held_tracks_owners_and_a_release_forgets_the_key():
    kb = mock.MagicMock()
    act = Actuator(lambda: kb, _allow)
    act.press(AFTERBURNER_KEY, "cruise", focus_gate=False)
    act.press(AFTERBURNER_KEY, "afterburner_evade", focus_gate=False)
    act.press(ROLL_RIGHT_KEY, "missile_evade", focus_gate=True)
    assert act.held() == {AFTERBURNER_KEY: ("afterburner_evade", "cruise"),
                          ROLL_RIGHT_KEY: ("missile_evade",)}
    act.release(ROLL_RIGHT_KEY, "missile_evade")
    assert ROLL_RIGHT_KEY not in act.held()


def test_dropping_another_owners_key_is_logged(caplog):
    """The re-press race: the X server keeps one state per key, so one writer's
    release ends every writer's hold. Phase 1 does not change that; it makes
    each occurrence countable before Phase 2 does."""
    kb = mock.MagicMock()
    act = Actuator(lambda: kb, _allow)
    act.press(AFTERBURNER_KEY, "afterburner_evade", focus_gate=False)
    with caplog.at_level(logging.DEBUG, logger="wingman.actuator"):
        act.release(AFTERBURNER_KEY, "climb")
    assert "climb released 'e' while afterburner_evade held it" in caplog.text


def test_release_all_keeps_going_past_a_failed_key(caplog):
    kb = mock.MagicMock()
    kb.release.side_effect = [None, OSError("boom"), None]
    act = Actuator(lambda: kb, _allow)
    act.press("e", "cruise", focus_gate=False)
    with caplog.at_level(logging.ERROR, logger="wingman.actuator"):
        act.release_all(("i", "k", "e"), "Controller: takeover", "latched")
    assert [c.args[0] for c in kb.release.call_args_list] == ["i", "k", "e"]
    assert "Controller: takeover release of 'k' failed — latched" in caplog.text
    assert act.held() == {}


# --- wired into the controller -----------------------------------------------

@pytest.fixture
def fresh_actuator(monkeypatch):
    kb = mock.MagicMock()
    monkeypatch.setattr(controller, "keyboard_module", kb)
    monkeypatch.setattr(controller, "_actuator",
                        Actuator(lambda: controller.keyboard_module,
                                 lambda what: controller._may_inject(what)))
    return kb


def _bare_ctrl():
    c = Controller.__new__(Controller)
    c._simulate_os_input = False
    return c


def test_climb_key_presses_through_the_actuator(fresh_actuator):
    c = _bare_ctrl()
    c._climb_key(AFTERBURNER_KEY, press=True, action="cruise")
    fresh_actuator.press.assert_called_once_with(AFTERBURNER_KEY)
    assert controller._actuator.held() == {AFTERBURNER_KEY: ("cruise",)}
    c._climb_key(AFTERBURNER_KEY, press=False, action="cruise")
    fresh_actuator.release.assert_called_once_with(AFTERBURNER_KEY)
    assert controller._actuator.held() == {}


def test_takeover_names_what_wingman_was_holding(fresh_actuator, caplog):
    """SAF-001 diagnostics: the takeover line says which writer held which key
    at the moment the operator took the aircraft."""
    c = Controller.__new__(Controller)
    c._simulate_os_input = False
    for name in ("_eject_stop", "_me_stop", "_climb_stop", "_boundary_turn_stop",
                 "_sg_stop", "_disengage_stop", "_ab_evade_stop"):
        setattr(c, name, threading.Event())
    c._ab_evade = HoldTactic("afterburner evade", stop=c._ab_evade_stop)
    c._flare_roll = HoldTactic("flare roll")
    c._special_hold = HoldTactic("special hold")
    c._eject_stop_reason = None
    c.cancel_mission = lambda: None
    c.release_tracking_holds = lambda why=None: None
    c.stop_search_and_destroy_loop = lambda: None
    c.stop_boresight_engage_loop = lambda: None
    c._climb_key(AFTERBURNER_KEY, press=True, action="afterburner_evade")
    with caplog.at_level(logging.INFO, logger="wingman.controller"):
        c.release_for_manual_takeover()
    assert "(held by wingman: e by afterburner_evade)" in caplog.text
    assert controller._actuator.held() == {}


# --- Phase 2: the throttle is leased --------------------------------------------
#
# Measured before Phase 2 (2026-09-27 run, first 30 min): `climb` dropped the
# `e` that `cruise` was holding 18 times and `stall_prevention` and `cruise` dropped
# each other's 11 times. Each drop left the burner off until the holder's next tick.

def _leased(kb, may_hold=None):
    act = Actuator(lambda: kb, _allow, leased_keys=(AFTERBURNER_KEY,))
    if may_hold is not None:
        act.set_hold_policy(may_hold)
    return act


def test_one_owners_release_keeps_the_key_down_for_another():
    kb = mock.MagicMock()
    act = _leased(kb)
    act.press(AFTERBURNER_KEY, "cruise", focus_gate=False)
    act.press(AFTERBURNER_KEY, "climb", focus_gate=False)
    act.release(AFTERBURNER_KEY, "climb")
    kb.release.assert_not_called()
    assert act.held() == {AFTERBURNER_KEY: ("cruise",)}
    act.release(AFTERBURNER_KEY, "cruise")
    kb.release.assert_called_once_with(AFTERBURNER_KEY)
    assert act.held() == {}


def test_a_holder_that_must_yield_does_not_keep_the_key_down():
    kb = mock.MagicMock()
    act = _leased(kb, may_hold=lambda _k, owner: owner != "cruise")
    act.press(AFTERBURNER_KEY, "cruise", focus_gate=False)
    act.press(AFTERBURNER_KEY, "climb", focus_gate=False)
    act.release(AFTERBURNER_KEY, "climb")
    kb.release.assert_called_once_with(AFTERBURNER_KEY)


def test_reevaluate_lifts_the_key_when_every_holder_must_yield():
    kb = mock.MagicMock()
    allowed = {"cruise": True}
    act = _leased(kb, may_hold=lambda _k, owner: allowed.get(owner, True))
    act.press(AFTERBURNER_KEY, "cruise", focus_gate=False)
    act.reevaluate(AFTERBURNER_KEY)
    kb.release.assert_not_called()
    allowed["cruise"] = False
    act.reevaluate(AFTERBURNER_KEY)
    kb.release.assert_called_once_with(AFTERBURNER_KEY)
    assert act.held() == {AFTERBURNER_KEY: ("cruise",)}, \
        "the lease stays; cruise re-presses when it may again"


def test_unleased_keys_keep_phase_one_semantics():
    """One key at a time: an unleased key's release still lifts it for everyone."""
    kb = mock.MagicMock()
    act = _leased(kb)
    act.press(ROLL_RIGHT_KEY, "tracking_roll", focus_gate=False)
    act.release(ROLL_RIGHT_KEY, "disengage_roll")
    kb.release.assert_called_once_with(ROLL_RIGHT_KEY)


def test_production_leases_the_throttle_the_pitch_and_the_roll_keys():
    """The roll keys since ADR 163: the missile evade holds roll-right through a
    pursuit whose yield releases its own tracking roll. And `;` since ADR 185: the
    flare roll and the evade both hold it."""
    assert controller._actuator._leased == {AFTERBURNER_KEY, NOSE_UP_KEY, NOSE_DOWN_KEY,
                                            ROLL_LEFT_KEY, ROLL_RIGHT_KEY,
                                            controller.BARREL_ROLL_KEY}


@pytest.fixture
def leased_ctrl(monkeypatch):
    kb = mock.MagicMock()
    monkeypatch.setattr(controller, "keyboard_module", kb)
    act = Actuator(lambda: controller.keyboard_module,
                   lambda what: controller._may_inject(what),
                   leased_keys=(AFTERBURNER_KEY,))
    monkeypatch.setattr(controller, "_actuator", act)
    c = Controller.__new__(Controller)
    c._simulate_os_input = False
    c._analyzer = None
    c._climb_emergency_active = False
    act.set_hold_policy(c._owner_may_hold)
    return c, kb


def test_a_climb_ending_no_longer_drops_the_cruise_burn(leased_ctrl):
    c, kb = leased_ctrl
    c._climb_key(AFTERBURNER_KEY, press=True, action="cruise")
    c._climb_key(AFTERBURNER_KEY, press=True, action="climb")
    c._climb_key(AFTERBURNER_KEY, press=False, action="climb")
    kb.release.assert_not_called()


@pytest.fixture
def pitch_ctrl(leased_ctrl, monkeypatch):
    c, kb = leased_ctrl
    act = Actuator(lambda: controller.keyboard_module,
                   lambda what: controller._may_inject(what),
                   leased_keys=(AFTERBURNER_KEY, NOSE_UP_KEY, NOSE_DOWN_KEY))
    act.set_hold_policy(c._owner_may_hold)
    monkeypatch.setattr(controller, "_actuator", act)
    return c, kb


def test_the_pursuits_yield_no_longer_drops_the_climbs_nose_up(pitch_ctrl):
    """2026-10-24: the climb pressed nose-up at .808 and the pursuit's
    ADR 148 yield released its own nose-up at .892, lifting the climb's too."""
    c, kb = pitch_ctrl
    c._climb_key(NOSE_UP_KEY, press=True, action="tracking_pitch")
    c._climb_key(NOSE_UP_KEY, press=True, action="climb")
    c._climb_key(NOSE_UP_KEY, press=False, action="tracking_pitch")
    kb.release.assert_not_called()
    c._climb_key(NOSE_UP_KEY, press=False, action="climb")
    kb.release.assert_called_once_with(NOSE_UP_KEY)


def test_the_spawn_guard_hand_off_keeps_the_climbs_nose_up(pitch_ctrl):
    c, kb = pitch_ctrl
    c._climb_key(NOSE_UP_KEY, press=True, action="spawn_guard")
    c._climb_key(NOSE_UP_KEY, press=True, action="climb")
    c._climb_key(NOSE_UP_KEY, press=False, action="spawn_guard")
    kb.release.assert_not_called()


def test_an_emergency_does_not_lift_a_pitch_lease(pitch_ctrl):
    """The throttle yields are the throttle's: a pitch holder in their table
    (rearm_climb) keeps its key through an emergency climb."""
    c, kb = pitch_ctrl
    c._climb_key(NOSE_UP_KEY, press=True, action="rearm_climb")
    c._climb_key(NOSE_UP_KEY, press=True, action="climb")
    c._climb_emergency_active = True
    c._climb_key(NOSE_UP_KEY, press=False, action="climb")
    kb.release.assert_not_called()


def test_an_emergency_lifts_the_cruise_burn_at_once(leased_ctrl):
    """ADR 137: the airbrake and the burner cancel each other. Cruise yields to the
    emergency, so its lease must not hold the key down until its next tick."""
    c, kb = leased_ctrl
    c._climb_key(AFTERBURNER_KEY, press=True, action="cruise")
    c._climb_emergency_active = True
    controller._actuator.reevaluate(AFTERBURNER_KEY)
    kb.release.assert_called_once_with(AFTERBURNER_KEY)


def test_the_climb_reevaluates_the_throttle_where_the_emergency_starts():
    src = (_WINGMAN / "controller.py").read_text(encoding="utf-8")
    hold = src[src.index("    def _run_climb_hold"):]
    hold = hold[:hold.index("\n    def ", 10)]
    # The start and the steep-dive rule in the poll loop (ADR 159 folded the mid-hold
    # escalation into that rule): every place the airbrake goes on re-evaluates the
    # throttle.
    assert hold.count("self._climb_emergency_active = True") == 2
    # Those two, and ADR 171's burner cut at a jet's own pitch limit, which cruise
    # yields to by the same table.
    assert hold.count("_actuator.reevaluate(AFTERBURNER_KEY)") == 3


def test_the_policy_table_is_what_may_hold_key_answers():
    """ADR 139 D4's requester gates, unchanged, now read from one table."""
    c = Controller.__new__(Controller)
    c._analyzer = None
    c._climb_emergency_active = True
    for requester, yields in (("cruise", True), ("afterburner_evade", True),
                              ("climb", False), ("missile_evade", False),
                              ("eject", False), ("stall_prevention", False)):
        assert c._may_hold_key(AFTERBURNER_KEY, requester) is (not yields), requester


# --- ADR 224: the press veto and atomic decisions -----------------------------

def _vetoing(kb, why="manual takeover (SAF-001)", allow=("space",)):
    act = Actuator(lambda: kb, _allow)
    act.set_press_veto(lambda key, _owner: None if key in allow else why)
    return act


def test_a_vetoed_press_presses_nothing_and_says_so(caplog):
    kb = mock.MagicMock()
    act = _vetoing(kb)
    with caplog.at_level(logging.WARNING, logger="wingman.actuator"):
        assert act.press(NOSE_UP_KEY, "spawn_guard", focus_gate=False) is False
    kb.press.assert_not_called()
    assert act.held() == {}
    assert "refused spawn_guard pressing 'i' — manual takeover (SAF-001)" in caplog.text


def test_a_vetoed_tap_presses_nothing():
    kb = mock.MagicMock()
    _vetoing(kb).tap("f", "fire_active_weapon")
    kb.press_and_release.assert_not_called()


def test_the_veto_lets_flares_through():
    kb = mock.MagicMock()
    assert _vetoing(kb).press("space", "deploy_flares", focus_gate=True) is True
    kb.press.assert_called_once_with("space")


def test_a_release_is_never_vetoed():
    """A vetoed release is a latched key."""
    kb = mock.MagicMock()
    _vetoing(kb).release(NOSE_UP_KEY, "climb")
    kb.release.assert_called_once_with(NOSE_UP_KEY)


def test_a_broken_veto_fails_open():
    """The veto guards flight keys; a rule that raises must not stop the flares."""
    kb = mock.MagicMock()
    act = Actuator(lambda: kb, _allow)

    def _boom(_key, _owner):
        raise RuntimeError("no analyzer")
    act.set_press_veto(_boom)
    assert act.press("space", "deploy_flares", focus_gate=False) is True


def test_refusals_are_counted_and_the_log_is_rate_limited(caplog):
    kb = mock.MagicMock()
    now = [100.0]
    act = Actuator(lambda: kb, _allow, clock=lambda: now[0])
    act.set_press_veto(lambda _k, _o: "manual takeover (SAF-001)")
    with caplog.at_level(logging.WARNING, logger="wingman.actuator"):
        for _ in range(5):
            act.press(NOSE_UP_KEY, "tracking_pitch", focus_gate=False)
        now[0] += 11.0
        act.press(NOSE_UP_KEY, "tracking_pitch", focus_gate=False)
    lines = [r.getMessage() for r in caplog.records if "refused" in r.getMessage()]
    assert len(lines) == 2
    assert "(4 more refused since the last line)" in lines[1]
    assert act.refusals() == {(NOSE_UP_KEY, "tracking_pitch"): 1}


class _LockCheckingKeyboard:
    """A backend that records whether the Actuator's lock was held at each call."""

    def __init__(self):
        self.act = None
        self.calls = []

    def press(self, key):
        self.calls.append(("press", key, self.act._lock.locked()))

    def release(self, key):
        self.calls.append(("release", key, self.act._lock.locked()))


@pytest.mark.parametrize("leased", [(), (AFTERBURNER_KEY,)])
def test_the_backend_is_called_inside_the_lease_decision(leased):
    """ADR 224: a release that decided "no other holder" cannot lift a key another
    owner pressed in between, because the decision and the X call are one step."""
    kb = _LockCheckingKeyboard()
    act = Actuator(lambda: kb, _allow, leased_keys=leased)
    kb.act = act
    act.press(AFTERBURNER_KEY, "cruise", focus_gate=False)
    act.release(AFTERBURNER_KEY, "cruise")
    act.press(AFTERBURNER_KEY, "cruise", focus_gate=False)
    act.set_hold_policy(lambda _k, _o: False)
    act.reevaluate(AFTERBURNER_KEY)
    act.release_all((AFTERBURNER_KEY,), "test", "latched")
    assert kb.calls and all(locked for _, _, locked in kb.calls), kb.calls


def test_a_concurrent_press_survives_another_owners_release():
    """The race this closes: cruise presses while climb's release is deciding.
    With the decision and the X call atomic, whichever runs second wins cleanly:
    the key ends down with cruise's lease, or cruise's press comes after the lift."""
    kb = mock.MagicMock()
    state = {"down": False}
    kb.press.side_effect = lambda _k: state.__setitem__("down", True)
    kb.release.side_effect = lambda _k: state.__setitem__("down", False)
    act = Actuator(lambda: kb, _allow, leased_keys=(AFTERBURNER_KEY,))
    for _ in range(200):
        act.press(AFTERBURNER_KEY, "climb", focus_gate=False)
        t = threading.Thread(target=act.press, args=(AFTERBURNER_KEY, "cruise"),
                             kwargs={"focus_gate": False})
        t.start()
        act.release(AFTERBURNER_KEY, "climb")
        t.join()
        held = AFTERBURNER_KEY in act.held()
        assert state["down"] is held, "the lease table and the X key agree"
        act.release(AFTERBURNER_KEY, "cruise")


# --- ADR 224: the controller's rule -----------------------------------------

def _veto_ctrl(state):
    import types
    from wingman.lobby_manual import LobbyManual
    c = Controller.__new__(Controller)
    c._simulate_os_input = False
    c._analyzer = types.SimpleNamespace(game_state=state)
    c.lobby_manual = LobbyManual(lambda: 0.0, lambda: None, lambda: None)
    return c


def test_the_controllers_veto_refuses_every_key_but_flares_in_a_takeover():
    from wingman.analyzer import GameState
    from wingman.keybindings import DEPLOY_FLARES_KEY
    c = _veto_ctrl(GameState.GAME_BATTLE_MANUAL)
    for key in (NOSE_UP_KEY, NOSE_DOWN_KEY, ROLL_LEFT_KEY, ROLL_RIGHT_KEY,
                AFTERBURNER_KEY, "f", "a", "q"):
        assert c._press_veto(key, "anyone") == "manual takeover (SAF-001)", key
    assert c._press_veto(DEPLOY_FLARES_KEY, "deploy_flares") is None
    for state in (GameState.GAME_BATTLE, GameState.GAME_BATTLE_EJECT, GameState.GAME_LOBBY):
        assert _veto_ctrl(state)._press_veto(NOSE_UP_KEY, "climb") is None, state


def test_the_controllers_veto_refuses_every_key_in_lobby_manual():
    """SAF-001.5. 2026-12-25 05:17: the weapon loop tapped `f` into the party chat for 57 s."""
    from wingman.analyzer import GameState
    for state in (GameState.GAME_LOBBY, GameState.GAME_STARTING, GameState.GAME_END_B):
        c = _veto_ctrl(state)
        assert c._press_veto("f", "weapon loop") is None
        c.lobby_manual.enter(state)
        for key in ("f", "escape", NOSE_UP_KEY, AFTERBURNER_KEY):
            assert c._press_veto(key, "anyone") == "lobby manual (SAF-001.5)", (key, state)
        c.lobby_manual.end("the test")
        assert c._press_veto("f", "weapon loop") is None


def test_a_climb_key_writer_without_its_own_check_is_refused_in_a_takeover(fresh_actuator):
    """2026-12-06 07:31:27: the spawn guard started on a death inside a takeover
    and pressed nose-up before its own state check ended it. `_climb_key` has no
    takeover refusal of its own; the Actuator's veto is the one it cannot miss."""
    from wingman.analyzer import GameState
    c = _veto_ctrl(GameState.GAME_BATTLE_MANUAL)
    controller._actuator.set_press_veto(c._press_veto)
    c._climb_key(NOSE_UP_KEY, press=True, action="spawn_guard")
    fresh_actuator.press.assert_not_called()
    c._analyzer.game_state = GameState.GAME_BATTLE
    c._climb_key(NOSE_UP_KEY, press=True, action="spawn_guard")
    fresh_actuator.press.assert_called_once_with(NOSE_UP_KEY)


def test_constructing_a_controller_installs_the_veto(monkeypatch):
    import types
    from wingman.analyzer import GameState
    from wingman.controller_config import ControllerConfig
    monkeypatch.setattr(controller, "keyboard_module", None)
    ctrl = Controller((0, 0, 1920, 1200),
                      analyzer=types.SimpleNamespace(game_state=GameState.GAME_BATTLE),
                      exit_event=threading.Event(),
                      config=ControllerConfig(simulate_os_input=True, telemetry={}))
    assert controller._actuator._veto == ctrl._press_veto
