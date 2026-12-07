"""The manual-mode sound cue (operator, 2026-12-06).

At 10:05:11 and 10:06:13 the operator pressed Enter before a battle. The second
press turned lobby manual off again and wingman flew the round, and only the log
said so. The cue plays when manual mode starts, so the operator hears whether
a key took.
"""

import dataclasses
import logging
import threading

import pytest

import wingman.controller as controller_module
import wingman.cue as cue
from tests.perception_fake import PerceptionFake
from wingman.controller import Controller
from wingman.controller_config import ControllerConfig
from wingman.keybindings import MANUAL_TAKEOVER_KEY
from wingman.state import GameState

ENTER = MANUAL_TAKEOVER_KEY
CUE = "scripts/Submarine_Sonar_Ping_-_Sound_Effect_HD.mp3"


# -- the player ----------------------------------------------------------------

class _Runs(list):
    def __init__(self):
        super().__init__()
        self.done = threading.Event()


@pytest.fixture
def played(monkeypatch):
    """Commands the cue would run, with no process started."""
    runs = _Runs()
    done = runs.done

    def fake_run(cmd, **kwargs):
        runs.append(cmd)
        done.set()

    monkeypatch.setattr(cue.subprocess, "run", fake_run)
    monkeypatch.setattr(cue.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(cue, "_warned", set())
    return runs


def test_the_shipped_cue_file_exists():
    assert cue.resolve(CUE).is_file()


def test_a_cue_plays_the_file_through_the_first_player_found(played):
    assert cue.play_cue(CUE, "test")
    assert played.done.wait(2.0)
    assert played == [["pw-play", "--volume=0.5", str(cue.resolve(CUE))]]


def test_an_unset_path_plays_nothing(played):
    assert not cue.play_cue("", "test")
    assert played == []


def test_a_missing_file_warns_once_and_plays_nothing(played, caplog):
    with caplog.at_level(logging.WARNING, logger="wingman.cue"):
        assert not cue.play_cue("scripts/no-such-cue.mp3", "test")
        assert not cue.play_cue("scripts/no-such-cue.mp3", "test")
    assert played == []
    assert caplog.text.count("not found") == 1


def test_no_player_plays_nothing(played, monkeypatch):
    monkeypatch.setattr(cue.shutil, "which", lambda name: None)
    assert not cue.play_cue(CUE, "test")
    assert played == []


# -- where the controller plays it --------------------------------------------

class _Analyzer(PerceptionFake):
    def __init__(self, state, takes=True):
        self.game_state = state
        self.takes = takes

    def trigger_event(self, name):
        return self.takes


def _ctrl(monkeypatch, state, manual_cue=CUE, takes=True):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    cues = []
    monkeypatch.setattr(controller_module, "play_cue",
                        lambda path, why: cues.append((path, why)) or bool(path))
    config = dataclasses.replace(ControllerConfig(disable_hotkeys=True), manual_cue=manual_cue)
    ctrl = Controller((0, 0, 1920, 1200), analyzer=_Analyzer(state, takes), config=config)
    return ctrl, cues


def test_enter_in_the_lobby_pings(monkeypatch):
    ctrl, cues = _ctrl(monkeypatch, GameState.GAME_LOBBY)
    ctrl._handle_maneuver_key_press(ENTER)
    assert ctrl.lobby_manual_active()
    assert cues == [(CUE, "lobby manual")]


def test_enter_that_ends_lobby_manual_is_silent(monkeypatch):
    """The 10:06:13 press: the ping marks manual starting, not every Enter."""
    ctrl, cues = _ctrl(monkeypatch, GameState.GAME_STARTING)
    ctrl._handle_maneuver_key_press(ENTER)
    ctrl._last_lobby_enter_ts -= 1.0          # a second press, not the key's repeat
    ctrl._handle_maneuver_key_press(ENTER)
    assert not ctrl.lobby_manual_active()
    assert cues == [(CUE, "lobby manual")]


def test_a_takeover_in_battle_pings(monkeypatch):
    ctrl, cues = _ctrl(monkeypatch, GameState.GAME_BATTLE)
    ctrl._handle_maneuver_key_press(ENTER)
    assert cues == [(CUE, "GAME_BATTLE_MANUAL")]


def test_a_takeover_the_fsm_refuses_is_silent(monkeypatch):
    """No ping unless the FSM is in GAME_BATTLE_MANUAL: a ping that lies is
    worse than none."""
    ctrl, cues = _ctrl(monkeypatch, GameState.GAME_BATTLE, takes=False)
    ctrl._handle_maneuver_key_press(ENTER)
    assert cues == []


def test_the_default_config_is_silent(monkeypatch):
    """Tests, replay and capture build ControllerConfig without the live path."""
    assert ControllerConfig().manual_cue == ""
    ctrl, cues = _ctrl(monkeypatch, GameState.GAME_LOBBY, manual_cue="")
    ctrl._handle_maneuver_key_press(ENTER)
    assert cues == [("", "lobby manual")]     # play_cue("") plays nothing
