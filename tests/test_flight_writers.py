"""CR-018-10: takeover and shutdown stop the flight writers from one registry.

Before this, release_for_manual_takeover() and cleanup() each kept their own
list of writers to stop, and the lists drifted three times: the disengage roll
was missing from takeover until 2026-09-09 and from cleanup until CR-019-04, and
the afterburner evade was missing from both until CR-018-07. cleanup() also
waited for only three of the hold threads.

The structural test is the point: a new thread in controller.py fails it until
it is added to Controller._flight_writers() or exempted here with a reason.
"""

import ast
import logging
import pathlib
import threading
import time
import types

import pytest

import wingman.controller as controller_module
from wingman.analyzer import GameState
from wingman.controller import Controller
from wingman.controller_config import ControllerConfig

# Threads that are not flight writers, or end without their own stop.
_EXEMPT = {
    "_execute_key_press": "a bounded tap of hold_seconds that ends on _mission_cancel, "
                          "and refuses non-flare keys in GAME_BATTLE_MANUAL at entry",
    "execute_key_press": "the input layer's bounded tap, behind Controller._execute_key_press "
                         "(Code Review 023 R1); the same reason",
    "padlock_target_switch": "two padlock taps through _execute_key_press",
    "click_grid_region": "a mouse click, not flight input",
    "click_crop": "a mouse click, not flight input",
    "_start_game_starting_loop": "the lobby 'u' loop and its OCR scans; it exits when "
                                 "the FSM leaves GAME_STARTING and holds no flight key",
    "_on_auto_mission_hotkey": "the 'n' key's screen read (_scan_for_lobby_button): "
                               "OCR for at most LOBBY_KEY_SCAN_S, ends on the exit "
                               "event, presses no key and clicks nothing itself",
    "_tap_emote": "ADR 245's 'Moving to' emote: holds '1', no flight key, for hold_s "
                  "(at most 1 s), then saves one picture; ends by itself, its press is "
                  "vetoed in a takeover, and takeover and cleanup release '1' as an "
                  "INJECTABLE_KEY",
}


def _real_ctrl(monkeypatch, state=GameState.GAME_BATTLE):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    return Controller(
        (0, 0, 1920, 1200),
        analyzer=types.SimpleNamespace(game_state=state),
        exit_event=threading.Event(),
        config=ControllerConfig(simulate_os_input=True, disable_hotkeys=True),
    )


# The hotkey handlers start mission threads for the controller (CR-018-13).
# Code Review 023 R1: and the input layer, whose tap runs on its own thread.
_SCANNED = ("wingman/controller.py", "wingman/hotkeys.py", "wingman/input_layer.py")


def _hold_tactic_attrs(tree):
    """Controller attributes built as HoldTactic(...) (CR-018-10 Phase B)."""
    attrs = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                and getattr(node.value.func, "id", None) == "HoldTactic"):
            for t in node.targets:
                if isinstance(t, ast.Attribute):
                    attrs.add(t.attr)
    return attrs


def _is_thread_start(node, tactic_attrs):
    """A threading.Thread( call, or self.<tactic>.start( on a HoldTactic, which
    starts the tactic's thread inside wingman/hold_tactic.py."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    if node.func.attr == "Thread":
        return True
    target = node.func.value
    return (node.func.attr == "start" and isinstance(target, ast.Attribute)
            and target.attr in tactic_attrs)


def _thread_sites():
    """(file:line, enclosing function names) for every place a thread starts."""
    sites = []
    for path in _SCANNED:
        tree = ast.parse(pathlib.Path(path).read_text())
        tactic_attrs = _hold_tactic_attrs(tree)
        parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
        for node in ast.walk(tree):
            if _is_thread_start(node, tactic_attrs):
                chain, n = [], node
                while n in parents:
                    n = parents[n]
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        chain.append(n.name)
                sites.append((f"{path}:{node.lineno}", tuple(chain)))
    return sites


def test_every_thread_the_controller_starts_is_registered_or_exempt(monkeypatch):
    ctrl = _real_ctrl(monkeypatch)
    covered = {m for w in ctrl._flight_writers() for m in w.spawned_by} | set(_EXEMPT)
    missing = [f"{line}: {'/'.join(reversed(chain))}"
               for line, chain in _thread_sites()
               if not covered.intersection(chain)]
    assert missing == [], (
        "a thread with no registry entry: add it to Controller._flight_writers(), "
        f"or to _EXEMPT here with the reason it needs no stop: {missing}")


def test_every_name_the_registry_claims_exists(monkeypatch):
    """A renamed method would otherwise leave a stale name covering nothing."""
    ctrl = _real_ctrl(monkeypatch)
    defined = {name for _, chain in _thread_sites() for name in chain}
    for writer in ctrl._flight_writers():
        for method in writer.spawned_by:
            assert method in defined, f"{writer.name}: no thread is started in {method}"


def test_takeover_stops_every_writer(monkeypatch):
    ctrl = _real_ctrl(monkeypatch)
    calls = []
    monkeypatch.setattr(ctrl, "cancel_mission", lambda: calls.append("cancel_mission"))
    monkeypatch.setattr(ctrl, "release_tracking_holds",
                        lambda why=None: calls.append(f"tracking:{why}"))
    for name in ("stop_search_and_destroy_loop", "stop_boresight_engage_loop"):
        monkeypatch.setattr(ctrl, name, lambda n=name: calls.append(n))
    ctrl.release_for_manual_takeover()
    for event in ("_eject_stop", "_me_stop", "_climb_stop", "_boundary_turn_stop",
                  "_sg_stop", "_disengage_stop", "_ab_evade_stop"):
        assert getattr(ctrl, event).is_set(), event
    assert ctrl._eject_stop_reason == "manual takeover"
    assert calls == ["cancel_mission", "tracking:manual takeover",
                     "stop_search_and_destroy_loop", "stop_boresight_engage_loop"]


def test_one_failing_stop_does_not_skip_the_rest(monkeypatch):
    ctrl = _real_ctrl(monkeypatch)
    stopped = []

    def _boom():
        raise RuntimeError("loop lock wedged")

    monkeypatch.setattr(ctrl, "stop_search_and_destroy_loop", _boom)
    monkeypatch.setattr(ctrl, "stop_boresight_engage_loop", lambda: stopped.append("boresight"))
    ctrl.release_for_manual_takeover()
    assert stopped == ["boresight"]


def test_cleanup_waits_for_a_hold_it_used_to_abandon(monkeypatch):
    """cleanup() used to join only the eject, boundary-turn and missile-evade
    threads (and the afterburner evade from CR-018-07). A climb hold was left to
    daemon death, so its finally, which releases its keys with the echo grace,
    could be cut off by process exit."""
    ctrl = _real_ctrl(monkeypatch)
    finished = threading.Event()

    def _hold():
        try:
            ctrl._climb_stop.wait(timeout=10.0)
            time.sleep(0.2)                   # the finally's own work
        finally:
            finished.set()

    ctrl._climb_thread = threading.Thread(target=_hold, daemon=True)
    ctrl._climb_thread.start()
    ctrl.cleanup()
    assert finished.is_set(), "cleanup() returned before the climb hold's finally ran"


def test_a_thread_that_ignores_its_stop_cannot_hang_shutdown(monkeypatch, caplog):
    ctrl = _real_ctrl(monkeypatch)
    monkeypatch.setattr(controller_module, "_WRITER_JOIN_BUDGET_S", 0.3)
    release = threading.Event()
    stuck = threading.Thread(target=lambda: release.wait(timeout=10.0), daemon=True)
    stuck.start()
    ctrl._sg_thread = stuck
    t0 = time.time()
    try:
        with caplog.at_level(logging.WARNING, logger="wingman.controller"):
            ctrl.cleanup()
        assert time.time() - t0 < 2.0
        assert "spawn guard thread still running after its stop" in caplog.text
    finally:
        release.set()


# --- ADR 261: the release that ends a session (SAF-007) ------------------------------

class _Keyboard:
    """Records the keys sent to it; what is down is what outlives the process."""

    def __init__(self):
        self.down, self.sent = set(), []

    def press(self, key):
        self.sent.append(("press", key))
        self.down.add(key)

    def release(self, key):
        self.sent.append(("release", key))
        self.down.discard(key)

    def unhook_all(self):
        self.sent.append(("unhook", None))


def _live_ctrl(monkeypatch):
    """A controller that sends its keys, to a keyboard that only records them."""
    ctrl = _real_ctrl(monkeypatch)
    keyboard = _Keyboard()
    monkeypatch.setattr(controller_module, "keyboard_module", keyboard)
    ctrl._simulate_os_input = False
    return ctrl, keyboard


def _press(key="k", owner="test"):
    return controller_module._actuator.press(key, owner, focus_gate=False)


def test_the_release_covers_every_key_and_refuses_the_next_press(monkeypatch, caplog):
    """A thread that outlives its stop could put a key back down behind the release, and
    XTest key state lives in the X server: nothing would lift it again."""
    caplog.set_level(logging.INFO)
    ctrl, keyboard = _live_ctrl(monkeypatch)
    assert _press() and keyboard.down == {"k"}
    ctrl.release_every_key("cleanup")
    assert not keyboard.down
    released = {key for what, key in keyboard.sent if what == "release"}
    assert released == set(controller_module.INJECTABLE_KEYS)
    assert "all injectable keys released (cleanup)" in caplog.text
    assert not _press() and not keyboard.down, "a writer that outlived its stop pressed again"
    assert "wingman is stopping (cleanup)" in caplog.text


def test_a_simulated_session_sends_no_release(monkeypatch):
    ctrl, keyboard = _live_ctrl(monkeypatch)
    ctrl._simulate_os_input = True
    ctrl.release_every_key("cleanup")
    assert keyboard.sent == []


@pytest.mark.parametrize("error", [KeyboardInterrupt(), RuntimeError("join")],
                         ids=["ctrl-c", "error"])
def test_nothing_in_the_wait_for_the_writers_can_skip_the_release(monkeypatch, error):
    """The wait can take _WRITER_JOIN_BUDGET_S, time enough for an impatient second Ctrl-C."""
    ctrl, keyboard = _live_ctrl(monkeypatch)
    _press()

    def interrupted(_budget_s):
        raise error

    monkeypatch.setattr(ctrl, "_join_flight_writers", interrupted)
    with pytest.raises(type(error)):
        ctrl.cleanup()
    assert not keyboard.down


def test_the_keys_are_up_before_anything_else_cleanup_does(monkeypatch):
    """The readers' stops and the summaries follow it, and none of them can skip the rest:
    the lines for the chase used to run bare, between the wait and the release."""
    ctrl, keyboard = _live_ctrl(monkeypatch)
    _press()
    seen = []

    class _Reader:
        def __init__(self, name):
            self.name = name

        def stop(self, timeout):
            seen.append((self.name, set(keyboard.down)))
            raise RuntimeError(f"{self.name} is wedged")

    ctrl._path_perception = _Reader("clear path")
    ctrl._target_range = _Reader("target range")
    ctrl._depth_perception = _Reader("depth view")
    monkeypatch.setattr(type(ctrl._target_lead), "summary_lines",
                        lambda _self: 1 / 0)
    ctrl.cleanup()
    assert seen == [("clear path", set()), ("target range", set()), ("depth view", set())]
    assert keyboard.sent[-1] == ("unhook", None), "the hooks go last"


def test_what_the_operator_holds_is_asked_in_one_place(monkeypatch):
    """The loops that must not steer, and a session that ends on a failure (ADR 260)."""
    ctrl = _real_ctrl(monkeypatch)
    assert ctrl.operator_holds() is None and ctrl._airframe_handed_back() is None
    ctrl._analyzer.game_state = GameState.GAME_BATTLE_MANUAL
    assert ctrl.operator_holds() and ctrl._airframe_handed_back() == ctrl.operator_holds()
