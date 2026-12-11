"""MetalStorm's "Update Required" dialog ends the session (ADR 093 rev 2026-12-01).

On 2026-12-01 the servers went down for maintenance during matchmaking and came
back with a client update. By 12:45 the game showed "Update Required ...
DOWNLOAD" over the login screen, read as GAME_UNKNOWN, and the session sat there
until the operator stopped it at 17:38. Only a game update clears the dialog, so
wingman ends the session, closes the game, and exits without the ADR 202 code so
make r does not relaunch into the same dialog.

The pixels are tested in tests/test_stall_crops_ocr.py (slow, real OCR); these
pin the gate and the wiring.
"""

import re
import time
from pathlib import Path

import yaml

from wingman import analyzer as analyzer_module
from wingman.analyzer import GameState

CONFIG = yaml.safe_load(Path("wingman/config.yaml").read_text())
CROP = "STALL_UPDATE_REQUIRED"
MAIN_SRC = Path("wingman/main.py").read_text()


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
    assert "UPDATEREQUIRED" in crop["text"]
    (x1, y1), (x2, y2) = crop["coords"]
    assert 0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0


def test_it_is_scanned_first_in_an_unknown_stall():
    """The batch stops at the first hit; this screen has no other way out."""
    assert analyzer_module.STALL_RECOVERY_CROPS[0] == CROP
    stub = _Stub(CROPS, stall_since=time.time() - 60)
    assert _targets(stub, GameState.GAME_UNKNOWN)[0] == CROP


def test_it_waits_for_the_stall_dwell():
    stub = _Stub(CROPS, stall_since=time.time() - 2)
    assert CROP not in _targets(stub, GameState.GAME_UNKNOWN)


def test_it_is_never_scanned_in_a_battle():
    """Ending the session has no safe-point check of its own, so the gate is it."""
    stub = _Stub(CROPS, stall_since=time.time() - 60)
    for state in analyzer_module.BATTLE_STATES:
        assert CROP not in _targets(stub, state), state


def test_the_handler_sets_the_flag_and_clicks_nothing():
    handler = MAIN_SRC[MAIN_SRC.index("def _handle_stall_recovery"):]
    branch = handler[handler.index('if crop == "STALL_UPDATE_REQUIRED":'):]
    branch = branch[:branch.index("return") + len("return")]
    assert "update_required.set()" in branch
    for call in ("ctrl.", "click_crop(", "press_escape("):
        assert call not in branch, "DOWNLOAD starts the update; that is the operator's"
    # Before the cooldown, which would otherwise swallow repeat detections.
    assert handler.index('if crop == "STALL_UPDATE_REQUIRED":') < \
        handler.index("popup_click_allowed")


def test_the_loop_breaks_and_the_shutdown_closes_the_game_without_cycling():
    assert re.search(r"if update_required\.is_set\(\):\n(.*\n){1,6}?\s+"
                     r"update_required_exit = True\n\s+break", MAIN_SRC)
    close = MAIN_SRC[MAIN_SRC.index("elif update_required_exit:"):]
    close = close[:close.index("elif finish_round_exit:")]
    assert "_close_session()" in close
    assert "should_restart" not in close and "cycle_restart" not in close
