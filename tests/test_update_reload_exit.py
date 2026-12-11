"""MetalStorm's reload prompt ends the session for a relaunch (ADR 093 rev 2026-12-04).

On 2026-12-04 at 16:48 the game raised "NEW UPDATES AVAILABLE! We need to reload
to apply the latest changes ... RELOAD NOW" over the lobby, mid-session. The
FSM read GAME_UNKNOWN, the stall scan found none of its crops, and the session
sat there until the liveness guard's hard limit, which left the game open on
the dialog and exited 0, so make r3 did not relaunch.

A fresh launch loads the update, so wingman now clicks nothing, closes the game
and exits with the ADR 202 code. The pixels are tested in
tests/test_stall_crops_ocr.py (slow, real OCR); these pin the relaunch rule, the
gate and the wiring.
"""

import re
import time
from pathlib import Path

import yaml

from wingman import analyzer as analyzer_module
from wingman.session_cycle import SessionCycle
from wingman.state import BATTLE_STATES, GameState

CONFIG = yaml.safe_load(Path("wingman/config.yaml").read_text())
CROP = "STALL_UPDATE_RELOAD"
MAIN_SRC = Path("wingman/main.py").read_text()


def _cycle(enabled=True, rounds_finished=0):
    cycle = SessionCycle(enabled=enabled, rounds=30, wait_s=120.0)
    for _ in range(rounds_finished):
        cycle.note_state(GameState.GAME_BATTLE, False)
        cycle.note_state(GameState.GAME_END_B, False)
    return cycle


# --- when a relaunch is allowed ---------------------------------------------

def test_a_reload_after_a_finished_round_relaunches():
    assert _cycle(rounds_finished=9).relaunch_for_reload(stop_requested=False)


def test_a_reload_before_any_round_does_not_relaunch():
    """The prompt came back after a relaunch, so another would loop."""
    assert not _cycle(rounds_finished=0).relaunch_for_reload(stop_requested=False)


def test_a_reload_with_the_cycle_off_does_not_relaunch():
    """No make loop waits on the exit code (or the operator turned it off)."""
    assert not _cycle(enabled=False, rounds_finished=9).relaunch_for_reload(False)


def test_the_operators_own_stop_wins():
    assert not _cycle(rounds_finished=9).relaunch_for_reload(stop_requested=True)


def test_the_cycles_own_pending_stop_still_relaunches():
    cycle = _cycle(rounds_finished=29)
    cycle.note_state(GameState.GAME_BATTLE, False)
    assert cycle.note_state(GameState.GAME_END_B, False)   # round 30: the cycle's stop
    assert cycle.relaunch_for_reload(stop_requested=True)


# --- the crop and its gate --------------------------------------------------

class _Stub:
    """Only what _stall_recovery_targets touches."""
    def __init__(self, crops, stall_since=0.0, after_s=15.0):
        self.crops = crops
        self._lobby_blackout_since = 0.0
        self._liveness_stalled = False
        self._stall_state_since = stall_since
        self._stall_action_after_s = after_s
        self._unready_since = 0.0
        self._squad_lobby_since = 0.0


def _targets(stub, state):
    return analyzer_module.GameStateAnalyzer._stall_recovery_targets(stub, state)


CROPS = {c: {} for c in analyzer_module.STALL_RECOVERY_CROPS}


def test_the_crop_is_calibrated_with_its_title():
    crop = CONFIG["crops"][CROP]
    assert "NEWUPDATESAVAILABLE" in crop["text"]
    (x1, y1), (x2, y2) = crop["coords"]
    assert 0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0


def test_it_is_scanned_right_after_update_required():
    """The batch stops at the first hit; no other stall crop may pre-empt it."""
    assert analyzer_module.STALL_RECOVERY_CROPS[:2] == ("STALL_UPDATE_REQUIRED", CROP)
    stub = _Stub(CROPS, stall_since=time.time() - 60)
    assert _targets(stub, GameState.GAME_UNKNOWN)[1] == CROP


def test_it_is_never_scanned_in_a_battle():
    stub = _Stub(CROPS, stall_since=time.time() - 60)
    for state in BATTLE_STATES:
        assert CROP not in _targets(stub, state), state


# --- the wiring -------------------------------------------------------------

def test_the_handler_sets_the_flag_and_clicks_nothing():
    handler = MAIN_SRC[MAIN_SRC.index("def _handle_stall_recovery"):]
    branch = handler[handler.index(f'if crop == "{CROP}":'):]
    branch = branch[:branch.index("return") + len("return")]
    assert "update_reload.set()" in branch
    for call in ("ctrl.", "click_crop(", "press_escape("):
        assert call not in branch, "RELOAD NOW applies the update; wingman clicks nothing"
    assert handler.index(f'if crop == "{CROP}":') < handler.index("popup_click_allowed")


def test_the_loop_asks_the_cycle_and_breaks_either_way():
    block = MAIN_SRC[MAIN_SRC.index("if update_reload.is_set():"):]
    block = block[:block.index("break") + len("break")]
    assert "cycle.relaunch_for_reload(ctrl.finish_round_requested())" in block
    assert re.search(r"update_reload_exit = True\n", block)
    assert re.search(r"else:\n(.*\n){1,8}?\s+update_required_exit = True\n", block)


def test_the_shutdown_closes_the_game_and_cycles():
    close = MAIN_SRC[MAIN_SRC.index("elif update_reload_exit:"):]
    close = close[:close.index("elif standby_armed:")]
    assert "_close_session()" in close
    assert "cycle_restart = _cycle_wait(cycle, exit_requested, logger)" in close
