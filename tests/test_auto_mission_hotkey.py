"""AUTO_MISSION_KEY battle-state guard (2026-08-17 incident).

The key was 'm' when this was written and is 'n' since 2026-10-04, when it
moved off the game's full-map key; the incident and the guard are the same.

A single 'm' press during a battle state must NOT force GAME_LOBBY: at
04:15:41 on 2026-08-17, 'm' pressed mid-manual-flight forced the FSM to
GAME_LOBBY, clicked PLAY into the battlefield, and left the lobby quick-scan
pressing ESC against the running game. A deliberate double press within 2 s
keeps the stuck-state recovery available.

GAME_BATTLE_MANUAL is the one carve-out, and it postdates that incident.
'm' is registered as a handback key alongside 'u' (main.py, SAF-001), so in
manual it means "wingman, take it back" and acts on the first press. The two
are not in tension: the guarded path is the destructive one (force GAME_LOBBY
and click PLAY into a live battlefield), while handback only returns to
GAME_BATTLE, which the operator undoes by pressing the takeover key again.
"""

import threading
import time

import wingman.controller as controller_module
from wingman.controller_config import ControllerConfig
from wingman.analyzer import GameState
from wingman.controller import Controller
from tests.perception_fake import PerceptionFake


class _FakeKeyboard:
    def press(self, key):
        pass

    def release(self, key):
        pass


class _FakeFSMAnalyzer(PerceptionFake):
    def __init__(self, state):
        self.game_state = state
        self.triggered = []

    def trigger_event(self, name):
        self.triggered.append(name)
        if name == "manual_reset":
            self.game_state = GameState.GAME_LOBBY
        elif name == "manual_release":
            self.game_state = GameState.GAME_BATTLE
        return True


def _make_ctrl(monkeypatch, analyzer):
    monkeypatch.setattr(controller_module, "keyboard_module", _FakeKeyboard())
    return Controller(
        (0, 0, 1920, 1200),
        analyzer=analyzer,
        exit_event=threading.Event(),
        capture=None,
        config=ControllerConfig(
            disable_hotkeys=True,
        )
    )


def test_single_press_in_battle_is_refused(monkeypatch):
    """GAME_BATTLE_MANUAL is deliberately absent — see the handback test."""
    for state in (GameState.GAME_BATTLE, GameState.GAME_BATTLE_EJECT):
        analyzer = _FakeFSMAnalyzer(state)
        ctrl = _make_ctrl(monkeypatch, analyzer)
        ctrl._on_auto_mission_hotkey()
        assert analyzer.triggered == [], (
            f"single press forced lobby from {state.name}")


def test_single_press_in_manual_hands_control_back(monkeypatch):
    """SAF-001: in manual the key means "wingman, take it" and acts at once.

    Waiting for a second press would leave the operator flying an aircraft they
    have already asked to give up. The recovery it costs is still reachable —
    this press lands in GAME_BATTLE, where the double-press guard applies.
    """
    analyzer = _FakeFSMAnalyzer(GameState.GAME_BATTLE_MANUAL)
    ctrl = _make_ctrl(monkeypatch, analyzer)
    ctrl._on_auto_mission_hotkey()
    assert analyzer.triggered == ["manual_release"]
    assert ctrl._auto_respawn_restart is True, (
        "handback must re-arm auto respawn, or wingman flies but never restarts")


def test_double_press_in_battle_forces_lobby(monkeypatch):
    analyzer = _FakeFSMAnalyzer(GameState.GAME_BATTLE)
    ctrl = _make_ctrl(monkeypatch, analyzer)
    ctrl._on_auto_mission_hotkey()
    assert analyzer.triggered == []
    # Step past the 0.5 s key-repeat debounce but stay inside the 2 s
    # double-press window.
    ctrl._last_auto_mission_key_ts = time.time() - 0.6
    ctrl._on_auto_mission_hotkey()
    assert analyzer.triggered == ["manual_reset"]


def test_double_press_window_expires(monkeypatch):
    analyzer = _FakeFSMAnalyzer(GameState.GAME_BATTLE)
    ctrl = _make_ctrl(monkeypatch, analyzer)
    ctrl._on_auto_mission_hotkey()
    ctrl._last_auto_mission_key_ts = time.time() - 0.6
    ctrl._auto_mission_force_armed_ts = time.time() - 2.5   # stale arm
    ctrl._on_auto_mission_hotkey()
    assert analyzer.triggered == [], "expired double-press window still forced lobby"


def test_non_battle_press_forces_lobby_immediately(monkeypatch):
    analyzer = _FakeFSMAnalyzer(GameState.GAME_UNKNOWN)
    ctrl = _make_ctrl(monkeypatch, analyzer)
    ctrl._on_auto_mission_hotkey()
    assert analyzer.triggered == ["manual_reset"]


def test_press_during_matchmaking_preserves_startup_sequence(monkeypatch):
    for state in (GameState.GAME_WAITING, GameState.GAME_STARTING):
        analyzer = _FakeFSMAnalyzer(state)
        ctrl = _make_ctrl(monkeypatch, analyzer)
        clicked = []
        ctrl._crops = {"PLAY": (0, 0, 1, 1)}
        ctrl.click_crop = lambda *args, _clicked=clicked, **kwargs: _clicked.append(args)

        ctrl._on_auto_mission_hotkey()

        assert analyzer.game_state == state
        assert analyzer.triggered == []
        assert clicked == []


def test_key_repeat_debounce_ignored_outright(monkeypatch):
    analyzer = _FakeFSMAnalyzer(GameState.GAME_BATTLE)
    ctrl = _make_ctrl(monkeypatch, analyzer)
    ctrl._on_auto_mission_hotkey()
    ctrl._on_auto_mission_hotkey()   # <0.5 s later: key repeat
    assert analyzer.triggered == []


# --- The key reads the screen (2026-12-06) ------------------------------------
#
# At 08:25 the FSM said GAME_STARTING while the lobby showed READY: an earlier
# READY click had landed on a greyed button. The operator pressed 'n' and the key
# did nothing ("leaving matchmaking sequence undisturbed"); READY was clicked 19 s
# later, after ADR 102's walk-back. In GAME_LOBBY the key clicked the PLAY
# position without reading anything, then held the lobby scan's click off 10 s.

class _Capture:
    def __init__(self, frames):
        self.frames = list(frames)

    def grab_from_thread(self):
        return self.frames.pop(0) if self.frames else None


class _ScreenAnalyzer(_FakeFSMAnalyzer):
    """Frames are dicts: {"seen": {...}, "lit": bool}."""

    def read_after_round(self, frame):
        return frozenset(frame["seen"]) if frame else frozenset()

    def lobby_button_lit(self, frame, crop):
        return bool(frame and frame.get("lit"))


def _press(monkeypatch, state, frames):
    analyzer = _ScreenAnalyzer(state)
    ctrl = _make_ctrl(monkeypatch, analyzer)
    ctrl._capture = _Capture(frames)
    ctrl._exit_event = None
    monkeypatch.setattr(controller_module, "LOBBY_KEY_POLL_S", 0.0)
    clicked = []
    ctrl.click_crop = lambda *a, **k: clicked.append(a)
    ctrl._on_auto_mission_hotkey()
    if ctrl._lobby_key_scan is not None:
        ctrl._lobby_key_scan.join(timeout=5.0)
    return analyzer, clicked


def test_a_lit_ready_on_screen_is_clicked_whatever_the_fsm_says(monkeypatch):
    lobby = {"seen": {"READY"}, "lit": True}
    analyzer, clicked = _press(monkeypatch, GameState.GAME_STARTING, [lobby])
    assert analyzer.triggered == ["manual_reset"]
    assert analyzer.offered_lobby_frames == [(lobby, True)], \
        "the lobby scan gets the frame, its retry hold lifted"
    assert clicked == [], "the click is the lobby scan's, under its rules"


def test_in_the_lobby_the_key_reads_the_screen_and_clicks_nothing_blind(monkeypatch):
    lobby = {"seen": {"PLAY"}, "lit": True}
    analyzer, clicked = _press(monkeypatch, GameState.GAME_LOBBY, [lobby])
    assert analyzer.triggered == []
    assert analyzer.offered_lobby_frames == [(lobby, True)]
    assert clicked == []


def test_a_greyed_button_is_waited_for_until_it_lights(monkeypatch):
    greyed = {"seen": {"READY"}, "lit": False}
    lit = {"seen": {"READY"}, "lit": True}
    analyzer, _ = _press(monkeypatch, GameState.GAME_LOBBY, [greyed, greyed, lit])
    assert analyzer.offered_lobby_frames == [(lit, True)]


def test_matchmaking_with_no_lobby_on_screen_is_left_alone(monkeypatch):
    monkeypatch.setattr(controller_module, "LOBBY_KEY_SCAN_S", 0.05)
    searching = {"seen": set(), "lit": False}
    analyzer, clicked = _press(monkeypatch, GameState.GAME_WAITING, [searching] * 1000)
    assert analyzer.triggered == []
    assert "offered_lobby_frames" not in analyzer.__dict__
    assert clicked == []


def test_unready_on_screen_needs_no_click(monkeypatch):
    analyzer, _ = _press(monkeypatch, GameState.GAME_LOBBY,
                         [{"seen": {"UNREADY"}, "lit": False}])
    assert "offered_lobby_frames" not in analyzer.__dict__
