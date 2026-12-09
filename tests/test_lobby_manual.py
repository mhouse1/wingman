"""SAF-001.5: Enter on the lobby screen hands the operator the lobby; Enter
again gives it back (operator, 2026-11-30).

While it holds, wingman clicks nothing in the lobby but still reads the screen,
so a match the operator starts moves the FSM on, and a battle that begins is
the operator's round under SAF-001.4.
"""

import concurrent.futures
import pathlib
import threading
import time
import types

import numpy as np
import pytest
import yaml

import wingman.controller as controller_module
from constants import CONFIG_PATH
from tests.perception_fake import PerceptionFake
from wingman import analyzer as analyzer_module
from wingman.analyzer import GameStateAnalyzer
from wingman.controller import Controller
from wingman.keybindings import MANUAL_TAKEOVER_KEY
from wingman.state import GameEvent, GameState

ENTER = MANUAL_TAKEOVER_KEY
MAIN_SRC = pathlib.Path("wingman/main.py").read_text(encoding="utf-8")


def _cfg():
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))


class _Analyzer(PerceptionFake):
    def __init__(self, state):
        self.game_state = state
        self.trigger_calls = []

    def trigger_event(self, name):
        self.trigger_calls.append(name)
        return True


def _ctrl(monkeypatch, state=GameState.GAME_LOBBY, analyzer=None):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    cfg = _cfg()
    analyzer = analyzer if analyzer is not None else _Analyzer(state)
    return Controller((0, 0, cfg["region"]["width"], cfg["region"]["height"]),
                      analyzer=analyzer), analyzer


def _press_later(ctrl):
    """An Enter well clear of the previous one: a second press, not a repeat."""
    ctrl._last_lobby_enter_ts -= 1.0
    return ctrl._handle_maneuver_key_press(ENTER)


# -- the toggle ---------------------------------------------------------------

def test_enter_in_the_lobby_starts_lobby_manual(monkeypatch):
    ctrl, analyzer = _ctrl(monkeypatch)
    assert ctrl._handle_maneuver_key_press(ENTER) is True
    assert ctrl.lobby_manual_active()
    assert analyzer.trigger_calls == []
    assert not ctrl.manual_held_for_round(), "no battle yet, so no round hold"
    assert ctrl._auto_respawn_restart is True
    assert ctrl._airframe_handed_back() == "lobby manual"


def test_enter_again_resumes_wingman(monkeypatch):
    ctrl, _ = _ctrl(monkeypatch)
    ctrl._handle_maneuver_key_press(ENTER)
    assert _press_later(ctrl) is True
    assert not ctrl.lobby_manual_active()
    assert ctrl._airframe_handed_back() is None


def test_enter_again_wakes_the_lobby_scan(monkeypatch):
    """2026-12-05 07:09:00.843: Enter resumed wingman and READY was clicked
    0.69 s later, all of it the quick-scan's one-second wait. Ending the hold
    wakes the scan; starting it does not."""
    ctrl, analyzer = _ctrl(monkeypatch)
    ctrl._handle_maneuver_key_press(ENTER)
    assert analyzer.__dict__.get("lobby_scan_wakes", 0) == 0
    _press_later(ctrl)
    assert analyzer.lobby_scan_wakes == 1


def test_a_held_enter_toggles_once(monkeypatch):
    """X repeats a held key at about 25 Hz. Every repeat restarts the clock, so a
    long hold is one press however long it lasts."""
    ctrl, _ = _ctrl(monkeypatch)
    now = [100.0]
    monkeypatch.setattr(controller_module, "time", types.SimpleNamespace(time=lambda: now[0]))
    for i in range(25):                       # one second of auto-repeat
        now[0] = 100.0 + i * 0.04
        ctrl._handle_maneuver_key_press(ENTER)
    assert ctrl.lobby_manual_active()
    now[0] += 0.6                             # released, then pressed again
    ctrl._handle_maneuver_key_press(ENTER)
    assert not ctrl.lobby_manual_active()


@pytest.mark.parametrize("state", [GameState.GAME_WAITING, GameState.GAME_STARTING,
                                   GameState.GAME_STARTING_STALLED])
def test_enter_on_the_lobby_screen_starts_lobby_manual_in_any_lobby_state(monkeypatch, state):
    """The game shows the lobby in all of these: GAME_WAITING until CANCEL shows,
    GAME_STARTING for the six reads ADR 102 takes to see PLAY come back after the
    operator cancels matchmaking (2026-12-01 05:45:50 and 05:46:09)."""
    ctrl, analyzer = _ctrl(monkeypatch, state)
    assert ctrl._handle_maneuver_key_press(ENTER) is True
    assert ctrl.lobby_manual_active()
    assert not ctrl.manual_held_for_round()
    assert analyzer.trigger_calls == []
    assert _press_later(ctrl) is True
    assert not ctrl.lobby_manual_active()
    assert not ctrl.manual_held_for_round()


@pytest.mark.parametrize("state", [GameState.GAME_WAITING, GameState.GAME_STARTING,
                                   GameState.GAME_STARTING_STALLED, GameState.GAME_UNKNOWN])
def test_enter_before_the_battle_ends_the_hold_and_claims_nothing(monkeypatch, state):
    """The operator clicked PLAY themselves; Enter again means "wingman, take it",
    not SAF-001.4's claim on the coming round."""
    ctrl, analyzer = _ctrl(monkeypatch)
    ctrl._handle_maneuver_key_press(ENTER)
    analyzer.game_state = state
    assert _press_later(ctrl) is True
    assert not ctrl.lobby_manual_active()
    assert not ctrl.manual_held_for_round()
    assert analyzer.trigger_calls == []


def test_enter_in_the_lobby_still_stops_commanded_flight(monkeypatch):
    """SAF-001 comes first: a mission up while the FSM reads GAME_LOBBY is
    stopped by Enter, not toggled around."""
    ctrl, _ = _ctrl(monkeypatch)
    ctrl._mission_lock.acquire(blocking=False)
    try:
        assert ctrl._handle_maneuver_key_press(ENTER) is True
        assert ctrl._mission_cancel.is_set()
        assert not ctrl.lobby_manual_active()
    finally:
        if ctrl._mission_lock.locked():
            ctrl._mission_lock.release()


def test_an_injected_enter_is_ignored(monkeypatch):
    ctrl, _ = _ctrl(monkeypatch)
    assert ctrl._handle_maneuver_key_press(ENTER, is_injected=True) is False
    assert not ctrl.lobby_manual_active()


def test_the_auto_mission_key_ends_the_hold(monkeypatch):
    """'n' means "wingman, run unattended"."""
    ctrl, _ = _ctrl(monkeypatch)
    ctrl._handle_maneuver_key_press(ENTER)
    ctrl._on_auto_mission_hotkey()
    assert not ctrl.lobby_manual_active()


@pytest.mark.parametrize("key", ["home", "o"])
def test_the_mission_keys_end_the_hold(monkeypatch, key):
    """Both force GAME_BATTLE; a hold left in place would turn their battle into
    the operator's round and take the aircraft straight back."""
    from wingman.keybindings import MISSION_ACS_KEY, MISSION_J20_KEY
    assert key in (MISSION_J20_KEY, MISSION_ACS_KEY)

    class _Keyboard:
        def __init__(self):
            self.keys = {}

        def on_press_key(self, k, callback, suppress=False):
            self.keys[k] = callback

        def add_hotkey(self, _k, _callback):
            pass

    kb = _Keyboard()
    ctrl, analyzer = _ctrl(monkeypatch)
    monkeypatch.setattr(controller_module, "keyboard_module", kb)
    monkeypatch.setattr(ctrl, "_start_default_mission", lambda: None)
    monkeypatch.setattr(ctrl, "mission_acs", lambda **_kw: None)
    monkeypatch.setattr(ctrl, "start_key_has_hud", lambda _key: True)
    ctrl.register_hotkeys()
    ctrl._handle_maneuver_key_press(ENTER)
    kb.keys[key](None)
    assert not ctrl.lobby_manual_active()
    assert not ctrl.manual_held_for_round()


# -- a match the operator starts ------------------------------------------------

def _real_lobby_ctrl(monkeypatch):
    analyzer = GameStateAnalyzer(_cfg())
    ctrl, _ = _ctrl(monkeypatch, analyzer=analyzer)
    assert analyzer.trigger_event("unknown_to_lobby_detected")
    return ctrl, analyzer


def _run_starting_loop(ctrl, analyzer, monkeypatch, done):
    """The real GAME_STARTING loop, with Good Luck read on its first scan."""
    monkeypatch.setattr(ctrl, "_starting_signal", "good_luck")
    monkeypatch.setattr(ctrl, "_capture",
                        types.SimpleNamespace(grab_from_thread=lambda: object()))
    monkeypatch.setattr(analyzer, "scan_region_for_good_luck", lambda _frame: True)
    monkeypatch.setattr(ctrl, "_good_luck_wait_s", 0.2)
    ctrl._start_game_starting_loop()
    deadline = time.time() + 5.0
    while not done() and time.time() < deadline:
        time.sleep(0.02)


def test_a_battle_begun_in_lobby_manual_is_the_operators_round(monkeypatch):
    ctrl, analyzer = _real_lobby_ctrl(monkeypatch)
    launched = []
    monkeypatch.setattr(ctrl, "_start_default_mission", lambda: launched.append(1))
    try:
        ctrl._handle_maneuver_key_press(ENTER)
        assert analyzer.trigger_event("cancel_detected")      # the operator's PLAY
        ctrl.note_round_state(analyzer.game_state)
        assert ctrl.lobby_manual_active(), "no battle yet: still the lobby hold"
        _run_starting_loop(ctrl, analyzer, monkeypatch,
                           lambda: analyzer.game_state == GameState.GAME_BATTLE_MANUAL)
        assert analyzer.game_state == GameState.GAME_BATTLE_MANUAL
        assert launched == []
        assert ctrl.manual_held_for_round()
        assert not ctrl.lobby_manual_active()
    finally:
        analyzer.cleanup()


def test_the_hold_outlives_a_match_that_never_starts(monkeypatch):
    """ADR 102: PLAY came back. The operator is still in the lobby they took."""
    ctrl, analyzer = _real_lobby_ctrl(monkeypatch)
    try:
        ctrl._handle_maneuver_key_press(ENTER)
        assert analyzer.trigger_event("cancel_detected")
        ctrl.note_round_state(analyzer.game_state)
        assert analyzer.trigger_event("starting_play_visible")
        ctrl.note_round_state(analyzer.game_state)
        assert analyzer.game_state == GameState.GAME_LOBBY
        assert ctrl.lobby_manual_active()
        assert not ctrl.manual_held_for_round()
    finally:
        analyzer.cleanup()


# -- the lobby quick-scan -------------------------------------------------------

class _Pool:
    """Runs each OCR task at once and hands back its finished future."""

    def submit(self, fn, *args):
        future = concurrent.futures.Future()
        try:
            future.set_result(fn(*args))
        except Exception as e:                       # pragma: no cover - surfaced by result()
            future.set_exception(e)
        return future


def _scan_rig(monkeypatch, visible):
    """A real analyzer in GAME_LOBBY whose OCR reads true for the crops in
    `visible`. Returns it and the list the quick-scan's events land in."""
    analyzer = GameStateAnalyzer(_cfg())
    assert analyzer.trigger_event("unknown_to_lobby_detected")
    # By words, so a crop sharing them reads the same (CANCEL and
    # STALL_EXIT_TO_DESKTOP both read "CANCEL"), as real OCR would.
    shown = {tuple(analyzer.crops[c].text or []) for c in visible}

    def read(_image, tokens):
        return (tuple(tokens) in shown, 0.0, None)

    monkeypatch.setattr(analyzer_module, "_process_text_region", read)
    monkeypatch.setattr(GameStateAnalyzer, "ocr_executor", property(lambda _self: _Pool()))
    events = []
    for event in (GameEvent.LOBBY_PLAY_CLICK, GameEvent.LOBBY_POPUP_CLICK,
                  GameEvent.STALL_RECOVERY_ACTION, GameEvent.LOBBY_STALL):
        analyzer.subscribe(event, lambda *a, _e=event: events.append(_e), name="test")
    return analyzer, events


def _run_scan(analyzer, seconds=1.4):
    """Run the real quick-scan loop. It ticks once a second, the first at 1 s."""
    region = _cfg()["region"]
    # Lit: ADR 209 D5 clicks no greyed button, and a black frame reads greyed.
    analyzer._click_to_latest_frame = np.full((region["height"], region["width"], 3), 255,
                                              dtype=np.uint8)
    analyzer._click_to_frame_ts = time.time()
    thread = threading.Thread(target=analyzer._run_game_lobby_quick_scan, daemon=True)
    thread.start()
    time.sleep(seconds)
    analyzer._lobby_quick_scan_stop.set()
    thread.join(timeout=5.0)


def _scan_once(monkeypatch, visible, lobby_manual):
    """One real quick-scan cycle over GAME_LOBBY, with `visible` the crops that
    read true. Returns the analyzer and the events the cycle emitted."""
    analyzer, events = _scan_rig(monkeypatch, visible)
    analyzer.set_lobby_manual(lambda: lobby_manual)
    _run_scan(analyzer)
    return analyzer, events


def test_the_rig_clicks_play_without_lobby_manual(monkeypatch):
    """The control: the same cycle with no hold clicks PLAY."""
    analyzer, events = _scan_once(monkeypatch, {"PLAY"}, lobby_manual=False)
    try:
        assert GameEvent.LOBBY_PLAY_CLICK in events
        assert analyzer.game_state == GameState.GAME_WAITING
    finally:
        analyzer.cleanup()


def test_a_greyed_play_is_not_clicked(monkeypatch):
    """ADR 209 D5: at 09:06 on 2026-12-06 the scan clicked READY on a lobby still
    loading; the click was lost, QUEUE_FALLBACK took it for a search, and ADR 102
    walked it back 50 s later."""
    analyzer, events = _scan_rig(monkeypatch, {"PLAY"})
    region = _cfg()["region"]
    try:
        analyzer._click_to_latest_frame = np.full((region["height"], region["width"], 3), 188,
                                                  dtype=np.uint8)
        analyzer._click_to_frame_ts = time.time()
        thread = threading.Thread(target=analyzer._run_game_lobby_quick_scan, daemon=True)
        thread.start()
        time.sleep(1.4)
        analyzer._lobby_quick_scan_stop.set()
        thread.join(timeout=5.0)
        assert GameEvent.LOBBY_PLAY_CLICK not in events
        assert GameEvent.LOBBY_STALL not in events, "a greyed lobby is not a stall"
        assert analyzer.game_state == GameState.GAME_LOBBY
    finally:
        analyzer.cleanup()


def test_a_woken_scan_clicks_play_before_its_tick(monkeypatch):
    """wake_lobby_scan() starts the next cycle at once: PLAY is clicked well
    inside the one-second tick the loop would otherwise wait out."""
    analyzer, events = _scan_rig(monkeypatch, {"PLAY"})
    region = _cfg()["region"]
    # Lit: ADR 209 D5 clicks no greyed button, and a black frame reads greyed.
    analyzer._click_to_latest_frame = np.full((region["height"], region["width"], 3), 255,
                                              dtype=np.uint8)
    analyzer._click_to_frame_ts = time.time()
    thread = threading.Thread(target=analyzer._run_game_lobby_quick_scan, daemon=True)
    try:
        thread.start()
        analyzer.wake_lobby_scan()
        deadline = time.time() + 0.5
        while GameEvent.LOBBY_PLAY_CLICK not in events and time.time() < deadline:
            time.sleep(0.01)
        assert GameEvent.LOBBY_PLAY_CLICK in events
    finally:
        analyzer.cleanup()
        thread.join(timeout=5.0)
    assert not thread.is_alive()


def test_lobby_manual_clicks_neither_play_nor_a_popup(monkeypatch):
    analyzer, events = _scan_once(monkeypatch, {"PLAY", "INVITED"}, lobby_manual=True)
    try:
        assert events == []
        assert analyzer.game_state == GameState.GAME_LOBBY
    finally:
        analyzer.cleanup()


def test_enter_during_the_read_stops_the_click(monkeypatch):
    """2026-12-06 10:17:48.78: Enter started lobby manual while a scan cycle was
    reading, and READY was clicked 0.25 s later. The hold was read only before
    the OCR batch."""
    analyzer, events = _scan_rig(monkeypatch, {"PLAY"})
    entered = []
    real_read = analyzer_module._process_text_region

    def read_then_enter(image, tokens):
        entered.append(True)            # the operator presses Enter mid-batch
        return real_read(image, tokens)

    monkeypatch.setattr(analyzer_module, "_process_text_region", read_then_enter)
    analyzer.set_lobby_manual(lambda: bool(entered))
    try:
        _run_scan(analyzer)
        assert entered, "the rig never read a crop"
        assert GameEvent.LOBBY_PLAY_CLICK not in events
        assert analyzer.game_state == GameState.GAME_LOBBY
    finally:
        analyzer.cleanup()


def test_lobby_manual_still_follows_the_operators_match(monkeypatch):
    """CANCEL is the operator's PLAY taking: the FSM has to reach GAME_STARTING,
    or a battle they start never becomes their round."""
    analyzer, events = _scan_once(monkeypatch, {"CANCEL"}, lobby_manual=True)
    try:
        assert analyzer.game_state == GameState.GAME_STARTING
        assert events == []
    finally:
        analyzer.cleanup()


@pytest.mark.parametrize("enter", [False, True])
def test_enter_with_play_back_in_game_starting_keeps_the_lobby(monkeypatch, enter):
    """2026-12-01 05:45:50: the operator cancelled matchmaking and pressed Enter
    with PLAY on screen. The FSM still read GAME_STARTING (ADR 102 waits for six
    PLAY reads), so Enter claimed the round instead, the claim lapsed when the
    FSM reached GAME_LOBBY, and the quick-scan clicked PLAY 3 s later. The
    control, with no Enter, still walks back and clicks."""
    monkeypatch.setattr(analyzer_module, "STARTING_PLAY_CONFIRM_READS", 1)
    analyzer, events = _scan_rig(monkeypatch, {"PLAY"})
    try:
        assert analyzer.trigger_event("cancel_detected")
        assert analyzer.game_state == GameState.GAME_STARTING
        ctrl, _ = _ctrl(monkeypatch, analyzer=analyzer)
        analyzer.set_lobby_manual(ctrl.lobby_manual_active)
        if enter:
            assert ctrl._handle_maneuver_key_press(ENTER) is True
            assert not ctrl.manual_held_for_round(), "no claim to lapse"
        _run_scan(analyzer, seconds=2.4)               # the walk-back, then a lobby cycle
        ctrl.note_round_state(GameState.GAME_LOBBY)     # the main loop's pass
        if enter:
            assert events == []
            assert analyzer.game_state == GameState.GAME_LOBBY, \
                "ADR 102 still walks the FSM back under the hold"
            assert ctrl.lobby_manual_active()
        else:
            assert GameEvent.LOBBY_PLAY_CLICK in events
    finally:
        analyzer.cleanup()


def test_an_operator_menu_is_no_stall(monkeypatch):
    """Nothing calibrated on screen is the operator in a menu, not a blackout
    for the ESC ceiling and the stall dismissals to act on."""
    analyzer, _ = _scan_once(monkeypatch, set(), lobby_manual=False)
    try:
        assert analyzer.lobby_blackout_active(), "the control: no hold counts a blackout"
    finally:
        analyzer.cleanup()
    analyzer, _ = _scan_once(monkeypatch, set(), lobby_manual=True)
    try:
        assert not analyzer.lobby_blackout_active()
    finally:
        analyzer.cleanup()


# -- the main loop's lobby actions ------------------------------------------------

def test_main_wires_lobby_manual_to_every_lobby_action():
    assert "analyzer.set_lobby_manual(ctrl.lobby_manual_active)" in MAIN_SRC
    assert "lobby_manual=ctrl.lobby_manual_active," in MAIN_SRC     # GAME_WAITING re-click
    loop = MAIN_SRC.index("def _lobby_escape_loop(")
    assert MAIN_SRC.index("if ctrl.lobby_manual_active():", loop) < MAIN_SRC.index(
        "ctrl.press_escape(", loop), "the 45 s ESC must check the hold first"
    squadron = MAIN_SRC.index("squadron.due()\n")
    assert MAIN_SRC.index("and not ctrl.lobby_manual_active()):", squadron) < MAIN_SRC.index(
        "squadron.start(", squadron)
    safe = MAIN_SRC.index("_safe = (analyzer.game_state == GameState.GAME_LOBBY")
    assert "and not ctrl.lobby_manual_active())" in MAIN_SRC[safe:safe + 300], \
        "a guard's exit must not end the session under the operator's hands"
    close = MAIN_SRC.index("close_hit = close_recovery.tick(")
    assert "not ctrl.lobby_manual_active()" in MAIN_SRC[close:close + 200]
