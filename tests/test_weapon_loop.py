"""The 'x' weapon loop runs only in a battle state.

2026-12-25 05:17:28: an 'x' typed into the party chat in GAME_STARTING turned the
loop on, and it tapped 'f' about once a second for 57 s.
"""

import threading
import time

import pytest

import wingman.controller as controller_module
from tests.perception_fake import PerceptionFake
from wingman.controller import Controller
from wingman.controller_config import ControllerConfig
from wingman.keybindings import FIRE_ACTIVE_WEAPON
from wingman.state import BATTLE_STATES, GameState
from wingman.weapon_loop import WeaponLoop

NO_BATTLE = sorted(set(GameState) - BATTLE_STATES, key=lambda s: s.name)


class _Rig:
    def __init__(self, state):
        self.state = state
        self.shots = 0
        self.fired = threading.Event()
        self.loop = WeaponLoop(self._fire, lambda: self.state, 0.01)

    def _fire(self):
        self.shots += 1
        self.fired.set()


def _wait_until(check, timeout=5.0):
    end = time.monotonic() + timeout
    while not check() and time.monotonic() < end:
        time.sleep(0.005)
    return check()


@pytest.mark.parametrize("state", NO_BATTLE, ids=lambda s: s.name)
def test_x_starts_nothing_outside_a_battle(state):
    rig = _Rig(state)
    rig.loop.toggle()
    assert rig.loop.active is False
    assert rig.loop._thread is None
    assert rig.shots == 0


@pytest.mark.parametrize("state", sorted(BATTLE_STATES, key=lambda s: s.name),
                         ids=lambda s: s.name)
def test_x_fires_in_a_battle_and_the_next_x_stops_it(state):
    rig = _Rig(state)
    rig.loop.toggle()
    assert rig.fired.wait(5.0)
    rig.loop.toggle()
    assert rig.loop.active is False
    shots = rig.shots
    time.sleep(0.05)
    assert rig.shots == shots


def test_the_loop_ends_when_the_battle_does_and_can_start_again():
    rig = _Rig(GameState.GAME_BATTLE)
    rig.loop.toggle()
    assert rig.fired.wait(5.0)
    rig.state = GameState.GAME_LOBBY
    assert _wait_until(lambda: not rig.loop.active)
    shots = rig.shots
    time.sleep(0.05)
    assert rig.shots == shots

    rig.fired.clear()
    rig.state = GameState.GAME_BATTLE
    rig.loop.toggle()
    assert rig.fired.wait(5.0)
    rig.loop.stop()


@pytest.mark.parametrize("state, fires", [(GameState.GAME_LOBBY, False),
                                          (GameState.GAME_STARTING, False),
                                          (GameState.GAME_BATTLE, True)])
def test_the_controller_gives_the_loop_its_state_and_its_key(monkeypatch, state, fires):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    analyzer = PerceptionFake()
    analyzer.game_state = state
    ctrl = Controller((0, 0, 1920, 1200), analyzer=analyzer,
                      config=ControllerConfig(weapon_loop_interval=0.01))
    pressed, fired = [], threading.Event()

    def execute(key, **_kwargs):
        pressed.append(key)
        fired.set()

    monkeypatch.setattr(ctrl.input_layer, "execute_key_press", execute)
    ctrl.toggle_weapon_loop()
    if fires:
        assert fired.wait(5.0)
        ctrl.cancel_mission()
        assert set(pressed) == {FIRE_ACTIVE_WEAPON}
    assert ctrl.weapon_loop.active is False
    assert bool(pressed) is fires
