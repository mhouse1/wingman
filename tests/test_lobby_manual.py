"""SAF-001.5: Enter outside a battle hands the operator the game; Enter again
gives it back (operator, 2026-11-30).

While it holds, wingman clicks and presses nothing but still reads the screen,
so a match the operator starts moves the FSM on, and a battle that begins is
the operator's round under SAF-001.4. Nothing the operator types at the game's
window ends it but an Enter on its own (operator, 2026-12-25).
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
from wingman import input_linux
from wingman.analyzer import GameStateAnalyzer
from wingman.controller import Controller
from wingman.crop_region import CropCoords
from wingman.keybindings import MANUAL_TAKEOVER_KEY
from wingman.lobby_manual import ENTER_REPEAT_S, MESSAGE_S, LobbyManual
from wingman.state import BATTLE_STATES, GameEvent, GameState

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
    ctrl.lobby_manual._last_enter -= 1.0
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
    ctrl.lobby_manual._clock = lambda: now[0]
    for i in range(25):                       # one second of auto-repeat
        now[0] = 100.0 + i * 0.04
        ctrl._handle_maneuver_key_press(ENTER)
    assert ctrl.lobby_manual_active()
    now[0] += 0.6                             # released, then pressed again
    ctrl._handle_maneuver_key_press(ENTER)
    assert not ctrl.lobby_manual_active()


@pytest.mark.parametrize("state", sorted(set(GameState) - BATTLE_STATES, key=lambda s: s.name))
def test_enter_starts_lobby_manual_in_every_state_but_a_battle(monkeypatch, state):
    """The operator goes by the screen, not by the state wingman takes it for. The lobby
    shows in GAME_WAITING until CANCEL does, and in GAME_STARTING for the six reads ADR 102
    takes to see PLAY come back (2026-12-01 05:45:50 and 05:46:09). Enter was ignored on
    the end-of-round screen three times from 2026-12-17 to 2026-12-25."""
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
    # GAME_WAITING's re-click: `stop` in lobby_errands.build, which asks lobby manual (ADR 270).
    assert "lobby_manual=errands.leaves_play," in MAIN_SRC
    loop = MAIN_SRC.index("def _lobby_escape_loop(")
    assert MAIN_SRC.index("if ctrl.lobby_manual_active():", loop) < MAIN_SRC.index(
        "ctrl.press_escape(", loop), "the 45 s ESC must check the hold first"
    errand = MAIN_SRC.index("errands.due(solo)\n")
    assert MAIN_SRC.index("and not ctrl.lobby_manual_active()):", errand) < MAIN_SRC.index(
        "errands.start_due(", errand)
    safe = MAIN_SRC.index("_safe = (analyzer.game_state == GameState.GAME_LOBBY")
    assert "and not ctrl.lobby_manual_active())" in MAIN_SRC[safe:safe + 300], \
        "a guard's exit must not end the session under the operator's hands"
    close = MAIN_SRC.index("close_hit = close_recovery.tick(")
    assert "not ctrl.lobby_manual_active()" in MAIN_SRC[close:close + 200]
    assert "grab_page = _frames_until_held(ctrl, grab_frame)" in MAIN_SRC   # the end screens
    assert "or cycle.waits_for(ctrl.lobby_manual_active())" in MAIN_SRC     # ADR 202's restart


def test_no_click_goes_out_in_lobby_manual_whichever_caller_asks(monkeypatch):
    """Every caller looks before it clicks, and Enter can come while it looks: a look is a
    second of OCR on a busy machine."""
    ctrl, _ = _ctrl(monkeypatch)
    ctrl._simulate_os_input = True
    clicked = []
    monkeypatch.setattr(ctrl, "_record_action_intent",
                        lambda _kind, **what: clicked.append(what["region_name"]))
    crop = CropCoords(0.1, 0.1, 0.2, 0.2)
    ctrl.click_crop(crop, block=True, region_name="PLAY")
    ctrl.lobby_manual.enter(GameState.GAME_LOBBY)
    for name in ("PLAY", "click_to_continue", "REVEAL_ALL"):
        ctrl.click_crop(crop, block=True, region_name=name)
    assert clicked == ["PLAY"]
    ctrl.end_lobby_manual("the test")
    ctrl.click_crop(crop, block=True, region_name="READY")
    assert clicked == ["PLAY", "READY"]


# -- typing in the party chat ---------------------------------------------------------------
# Enter is also the key that sends a message, and the message's letters are hotkeys.

class _Desk:
    """A lobby-manual toggle with a clock and a keyboard of its own."""

    def __init__(self):
        self.now, self.typed_at, self.log = 1000.0, 0.0, []
        self.toggle = LobbyManual(lambda: self.typed_at, lambda: self.log.append("on"),
                                  lambda: self.log.append("off"), clock=lambda: self.now)

    def enter(self, after=2.0):
        self.now += after
        self.toggle.enter(GameState.GAME_LOBBY)
        return self.toggle.active()

    def types(self, after=2.0):
        self.now += after
        self.typed_at = self.now


def test_an_enter_that_sends_a_message_keeps_lobby_manual():
    desk = _Desk()
    assert desk.enter()
    for _message in range(3):
        desk.types()
        assert desk.enter(), "it sent a message"
    assert not desk.enter(), "on its own it ends the hold"
    assert desk.log == ["on", "off"]


def test_the_enter_that_sends_the_first_message_starts_lobby_manual():
    """Chat is opened with the mouse, so a message is often typed before any Enter. What
    was typed before the hold says nothing about the Enter that ends it."""
    desk = _Desk()
    desk.types()
    assert desk.enter()
    assert not desk.enter()


def test_text_typed_long_ago_is_no_message_waiting_for_enter():
    """It was sent with the mouse, or dropped. The next Enter must work the first time."""
    desk = _Desk()
    desk.enter()
    desk.types()
    assert not desk.enter(after=MESSAGE_S + 1)
    desk.enter()
    desk.types()
    assert desk.enter(after=MESSAGE_S - 1)


def test_the_repeats_of_a_held_enter_neither_send_nor_end():
    desk = _Desk()
    desk.enter()
    desk.types()
    assert desk.enter()
    for _repeat in range(25):
        assert desk.enter(after=ENTER_REPEAT_S / 10)
    assert not desk.enter(after=ENTER_REPEAT_S * 2)


@pytest.mark.parametrize("state", sorted(BATTLE_STATES, key=lambda s: s.name) + [None])
def test_the_toggle_is_not_asked_in_a_battle(state):
    desk = _Desk()
    assert desk.toggle.enter(state) is False
    assert not desk.toggle.active()


GAME, DESKTOP = ":3", ":0"
CTRL_ALT = (1 << 2) | (1 << 3)
HOTKEYS = ("n", "z", "x", "b", "v", "o", "home", "end", "backspace")


class _HotkeyBackend:
    """The keyboard shim as the listener uses it: `press` is a key the operator presses at
    a display, through the real delivery rule to the real handler."""

    def __init__(self):
        self.handlers = {}

    def on_press_key(self, key, callback, suppress=False):
        self.handlers[key] = callback

    def add_hotkey(self, key, callback):
        self.handlers[key] = callback

    def press(self, key, display=GAME, state=0):
        if len(key) == 1 or key == "backspace":
            input_linux._note_text(display, 1, state, {1})
        delivered = key in self.handlers and input_linux.should_deliver_hotkey(display, key, state)
        if delivered:
            self.handlers[key](input_linux._XKeyEvent(key, False, display, state))
        return delivered


@pytest.fixture
def lobby(monkeypatch):
    """A controller in the lobby with its hotkeys registered, on the nested lane."""
    monkeypatch.setattr(input_linux, "_injection_display", GAME)
    monkeypatch.setattr(input_linux, "_injected_keys",
                        {k.lower() for k in controller_module.INJECTABLE_KEYS})
    ctrl, analyzer = _ctrl(monkeypatch)
    keys = _HotkeyBackend()
    monkeypatch.setattr(controller_module, "keyboard_module", keys)
    ctrl._exit_event = threading.Event()
    ctrl.register_hotkeys()
    ctrl.press = keys.press
    return ctrl


def _enter(ctrl):
    """Enter, a second after everything before it: another press, not the key's repeat."""
    ctrl.lobby_manual._last_enter -= 1.0
    for name in input_linux._text_typed_ts:
        input_linux._text_typed_ts[name] -= 1.0
    return ctrl.press("enter")


def test_the_chat_of_2026_12_25_leaves_the_operator_the_lobby(lobby):
    """10:50 to 10:54, letter for letter where the log has them. Manual went on and off five
    times, by an `n` three times and by a sent message twice, and the Backspace at the end
    cost the operator a restart. Once Enter has turned it on, all of it is typing."""
    _enter(lobby)                                                     # 10:50:08
    for typed in ("bb", "v", None, "b", "oo", None, "no", "o", None, "n", "o", None, "n",
                  "b", "oooooo", "n", None, "n", "o", "v", "o", None, "ob", "ov", "o", None,
                  "n", "o"):
        if typed is None:
            _enter(lobby)
        else:
            assert not any(lobby.press(key) for key in typed), typed
        assert lobby.lobby_manual_active()
    assert not lobby.press("backspace")                               # 10:54:41
    assert not lobby._exit_event.is_set() and not lobby.operator_stop_requested()
    assert not lobby.finish_round_requested()
    _enter(lobby)                                                     # sends what was typed
    assert lobby.lobby_manual_active()
    _enter(lobby)
    assert not lobby.lobby_manual_active(), "Enter on its own gives the lobby back"


@pytest.mark.parametrize("key", HOTKEYS)
def test_no_other_key_at_the_game_answers_in_lobby_manual(lobby, key):
    assert input_linux.should_deliver_hotkey(GAME, key, 0), "the control: without the hold"
    _enter(lobby)
    assert not input_linux.should_deliver_hotkey(GAME, key, 0)
    _enter(lobby)
    assert input_linux.should_deliver_hotkey(GAME, key, 0)


@pytest.mark.parametrize("key", HOTKEYS)
def test_ctrl_alt_still_reaches_every_hotkey_in_lobby_manual(lobby, key):
    """From the desktop as ever, and at the game's window too: nobody types with it."""
    _enter(lobby)
    for display in (GAME, DESKTOP):
        assert input_linux.should_deliver_hotkey(display, key, CTRL_ALT)
    assert not input_linux.should_deliver_hotkey(DESKTOP, key, 0)


@pytest.mark.parametrize("key", ["enter", "up", "down", "left", "right"])
def test_the_takeover_keys_answer_in_lobby_manual(lobby, key):
    """SAF-001: a key that takes the aircraft is never filtered."""
    _enter(lobby)
    assert input_linux.should_deliver_hotkey(GAME, key, 0)


def test_the_on_screen_lane_keeps_the_same_rule(lobby, monkeypatch):
    """make r NESTED=0: one display, and the chat is typed on it."""
    monkeypatch.setattr(input_linux, "_injection_display", None)
    assert input_linux.should_deliver_hotkey(DESKTOP, "n", 0)
    _enter(lobby)
    assert not input_linux.should_deliver_hotkey(DESKTOP, "n", 0)
    assert input_linux.should_deliver_hotkey(DESKTOP, "enter", 0)


def test_once_wingman_has_stopped_backspace_closes_the_game_again(lobby):
    """ADR 169: in standby a bare Backspace or 'z' closes everything. ctrl+alt+Backspace
    pressed in lobby manual leads there with the hold still on."""
    _enter(lobby)
    assert lobby.press("backspace", state=CTRL_ALT)
    assert lobby.operator_stop_requested()
    lobby._last_exit_press = 0.0              # a second press, not the key's repeat
    assert lobby.press("backspace") and lobby._close_all_event.is_set()


def test_a_failing_predicate_leaves_the_hotkeys_working():
    def _boom():
        raise RuntimeError("boom")
    input_linux.set_lobby_manual(_boom, ("enter",))
    assert input_linux.should_deliver_hotkey(GAME, "n", 0)
