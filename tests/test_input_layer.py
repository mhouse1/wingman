"""The input layer (Code Review 023 R1): wingman's key bookkeeping above the Actuator.

Built here with no Controller at all, which is the point of R1: a behaviour can be
written against the layer and the Perception port, without `ctrl`.
"""

import threading
import time
from unittest import mock

import pytest

from wingman import controller as controller_module
from wingman.controller import Controller
from wingman.input_layer import InputLayer
from wingman.keybindings import AFTERBURNER_KEY, DEPLOY_FLARES_KEY, NOSE_UP_KEY


def _layer(*, simulate=False, takeover=False, yields=(), keyboard=None, actuator=None,
           press_key=None):
    cancel = threading.Event()
    return InputLayer(
        keyboard=lambda: keyboard,
        actuator=lambda: actuator,
        press_key=press_key or (lambda key, owner: None),
        takeover_active=lambda: takeover,
        yield_condition=lambda name: name in yields,
        mission_cancel=lambda: cancel,
        simulate=simulate)


def test_simulate_mode_records_intents_instead_of_pressing():
    layer = _layer(simulate=True)
    layer.climb_key(AFTERBURNER_KEY, press=True, action="cruise")
    layer.execute_key_press(NOSE_UP_KEY, hold_seconds=0.0, action_name="nose_up")
    kinds = [(i["action_type"], i["key"], i["action"]) for i in layer.action_intents_snapshot()]
    assert kinds == [("key_press", AFTERBURNER_KEY, "cruise"),
                     ("key_press", NOSE_UP_KEY, "nose_up"),
                     ("key_release", NOSE_UP_KEY, "nose_up")]


def test_a_tap_brackets_its_key_as_wingmans_own_and_then_arms_the_grace():
    seen = []
    actuator = mock.MagicMock()
    layer = _layer(keyboard=object(), actuator=actuator)
    layer.release_grace_s = 5.0
    layer.execute_key_press(NOSE_UP_KEY, hold_seconds=0.0, action_name="nose_up",
                            ignore_cancel=True)
    layer._press_key = lambda key, owner: seen.append((key, owner, layer.own_press(key)))
    layer.execute_key_press(NOSE_UP_KEY, hold_seconds=0.0, action_name="nose_up")
    assert seen == [(NOSE_UP_KEY, "nose_up", "held")]
    actuator.release.assert_called_with(NOSE_UP_KEY, "nose_up")
    assert layer.own_press(NOSE_UP_KEY) == "grace"
    assert layer.programmatic_key_counts == {}


def test_own_press_is_none_for_a_key_wingman_never_touched():
    assert _layer().own_press("j") is None


def test_the_grace_ends():
    layer = _layer()
    layer.release_grace_s = 0.0
    layer.arm_release_grace("j")
    time.sleep(0.01)
    assert layer.own_press("j") is None


def test_a_takeover_refuses_every_tap_but_flares():
    layer = _layer(simulate=True, takeover=True)
    layer.execute_key_press(NOSE_UP_KEY, hold_seconds=0.0)
    layer.execute_key_press(DEPLOY_FLARES_KEY, hold_seconds=0.0)
    assert {i["key"] for i in layer.action_intents_snapshot()} == {DEPLOY_FLARES_KEY}


def test_no_keyboard_presses_nothing():
    actuator = mock.MagicMock()
    layer = _layer(keyboard=None, actuator=actuator)
    layer.climb_key(AFTERBURNER_KEY, press=True)
    layer.execute_key_press(NOSE_UP_KEY, hold_seconds=0.0)
    actuator.press.assert_not_called()
    actuator.release.assert_not_called()


def test_the_throttle_yields_by_its_table():
    layer = _layer(yields=("approach_brake",))
    assert layer.may_hold_key(AFTERBURNER_KEY, "cruise") is False      # cruise yields to it
    assert layer.may_hold_key(AFTERBURNER_KEY, "afterburner_evade") is True
    assert layer.may_hold_key(NOSE_UP_KEY, "cruise") is True            # only the throttle yields
    with pytest.raises(ValueError):
        layer.may_hold_key(AFTERBURNER_KEY, "nobody")


# --- the Controller forwards to it ----------------------------------------------------

def test_the_controller_keeps_its_names_as_the_layers(monkeypatch):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    ctrl = Controller.__new__(Controller)             # no __init__: built on first use
    ctrl._simulate_os_input = True
    assert ctrl.input_layer.simulate is True
    ctrl._climb_key(AFTERBURNER_KEY, press=True, action="cruise")
    assert ctrl.get_action_intents()[0]["action"] == "cruise"
    ctrl._inc_programmatic_key("j")
    assert ctrl._programmatic_key_counts == {"j": 1} == ctrl.input_layer.programmatic_key_counts


def test_the_layer_asks_the_controllers_takeover_check(monkeypatch):
    """Tests and the SAF-001 path patch Controller._manual_takeover_active; the layer
    reads it through the callable, so a patch still reaches every tap."""
    ctrl = Controller.__new__(Controller)
    ctrl._simulate_os_input = True
    monkeypatch.setattr(ctrl, "_manual_takeover_active", lambda: True)
    ctrl._execute_key_press(NOSE_UP_KEY, hold_seconds=0.0)
    assert ctrl.get_action_intents() == []


def test_the_layer_knows_nothing_of_the_controller():
    """ADR 251 D3: given its inputs, it imports neither the controller nor the analyzer."""
    import ast
    import pathlib
    tree = ast.parse(pathlib.Path("wingman/input_layer.py").read_text(encoding="utf-8"))
    imported = {(n.module or "") for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not any(m.split(".")[-1] in ("controller", "analyzer", "hotkeys") for m in imported)
