"""ADR 208: the "Click to Continue" poller looks every second once a battle's
health readout has gone blank, and every five seconds otherwise."""
import copy

import pytest
import yaml

from constants import CONFIG_PATH
from wingman.analyzer import (CLICK_TO_FAST_AFTER_BLANK_S, CLICK_TO_INTERVAL_S,
                              GameState, GameStateAnalyzer)

NOW = 10_000.0
RECENT = NOW - 1.0          # the last scan, one second ago


@pytest.fixture
def analyzer():
    with CONFIG_PATH.open("r", encoding="utf-8") as fh:
        a = GameStateAnalyzer(copy.deepcopy(yaml.safe_load(fh)))
    try:
        yield a
    finally:
        a.cleanup()


def _in(analyzer, state, blank_for):
    analyzer.state = state.name
    analyzer._health_no_digits_since = 0.0 if blank_for is None else NOW - blank_for


def test_a_scan_is_due_every_interval_whatever_the_screen(analyzer):
    _in(analyzer, GameState.GAME_BATTLE, blank_for=None)
    assert analyzer._click_to_scan_due(NOW, NOW - CLICK_TO_INTERVAL_S)
    assert not analyzer._click_to_scan_due(NOW, RECENT)


def test_a_blank_battle_hud_makes_it_due_every_wake(analyzer):
    _in(analyzer, GameState.GAME_BATTLE, blank_for=CLICK_TO_FAST_AFTER_BLANK_S)
    assert analyzer._click_to_scan_due(NOW, RECENT)


def test_a_hud_only_just_blank_waits_for_the_interval(analyzer):
    """One empty read is OCR noise as often as a round's end."""
    _in(analyzer, GameState.GAME_BATTLE, blank_for=CLICK_TO_FAST_AFTER_BLANK_S / 2)
    assert not analyzer._click_to_scan_due(NOW, RECENT)


@pytest.mark.parametrize("state", [GameState.GAME_LOBBY, GameState.GAME_END_B,
                                   GameState.GAME_STARTING])
def test_outside_a_battle_a_stale_blank_does_not_hurry_it(analyzer, state):
    _in(analyzer, state, blank_for=60.0)
    assert not analyzer._click_to_scan_due(NOW, RECENT)


# -- ADR 209: the click-through's reads and its handoff to the lobby scan -------

class _Done:
    def __init__(self, value):
        self._value = value

    def result(self, timeout=None):
        return self._value


class _Pool:
    """An OCR pool whose read of a crop says whether its text is in `shows`."""

    def __init__(self, shows):
        self.shows = shows
        self.read = []

    def submit(self, _fn, _region, texts):
        self.read.append(tuple(texts))
        return _Done((any(t in self.shows for t in texts), 1.0, ""))

    def shutdown(self, wait=True, cancel_futures=False):
        pass


def test_read_after_round_names_every_crop_the_frame_shows(analyzer):
    import numpy as np
    from wingman.analyzer import AFTER_ROUND_CROPS
    pool = _Pool(shows={*analyzer.crops["PLAY"].text, *analyzer.crops["FINAL_CONTINUE"].text})
    analyzer._ocr_executor = pool
    analyzer._ocr_executor_initialized = True
    frame = np.zeros((1440, 2560, 3), dtype=np.uint8)

    seen = analyzer.read_after_round(frame)

    assert "PLAY" in seen and "FINAL_CONTINUE" in seen and "click_to" not in seen
    assert len(pool.read) == len(AFTER_ROUND_CROPS), "one batch, every crop"


def test_read_after_round_without_a_frame_reads_nothing(analyzer):
    """ADR 217 (CR-020-03): no frame is a failed read (None), not a frame that
    shows nothing (an empty set), which the watcher counts as summary evidence."""
    assert analyzer.read_after_round(None) is None


def test_read_after_round_that_fails_reads_nothing(analyzer):
    import numpy as np

    class _Broken(_Pool):
        def submit(self, *_a, **_k):
            raise RuntimeError("pool shut down")

    analyzer._ocr_executor = _Broken(shows=set())
    analyzer._ocr_executor_initialized = True

    assert analyzer.read_after_round(np.zeros((1440, 2560, 3), dtype=np.uint8)) is None


def test_read_after_round_of_a_blank_frame_is_an_empty_set(analyzer):
    import numpy as np
    analyzer._ocr_executor = _Pool(shows=set())
    analyzer._ocr_executor_initialized = True

    assert analyzer.read_after_round(np.zeros((1440, 2560, 3), dtype=np.uint8)) == frozenset()


def test_an_offered_frame_is_the_lobby_scans_next_and_wakes_it(analyzer):
    frame = object()
    analyzer._lobby_quick_scan_wake.clear()

    analyzer.offer_lobby_frame(frame)

    assert analyzer._click_to_latest_frame is frame
    assert analyzer._click_to_frame_ts > NOW
    assert analyzer._lobby_quick_scan_wake.is_set()


def _lobby_frame(analyzer, crop, grey):
    import numpy as np
    from wingman.crop_region import get_crop
    frame = np.zeros((1200, 1920, 3), dtype=np.uint8)
    region = get_crop(frame, *analyzer.crops[crop][:4])
    region[...] = grey                 # get_crop returns a view of the frame
    return frame


@pytest.mark.parametrize("crop", ["PLAY", "READY"])
def test_a_lit_button_is_lit_and_a_greyed_one_is_not(analyzer, crop):
    """2026-12-06 frames: p90 grey 255 lit, 188 greyed while the lobby loads."""
    assert analyzer.lobby_button_lit(_lobby_frame(analyzer, crop, 255), crop)
    assert not analyzer.lobby_button_lit(_lobby_frame(analyzer, crop, 188), crop)


def test_no_frame_or_crop_is_not_lit(analyzer):
    assert not analyzer.lobby_button_lit(None, "PLAY")
    assert not analyzer.lobby_button_lit(_lobby_frame(analyzer, "PLAY", 255), "NO_SUCH_CROP")


def test_the_archived_lobbies_read_lit_where_present(analyzer):
    import cv2
    from constants import PROJECT_ROOT
    path = PROJECT_ROOT / "test_screenshots/integration_test/P1_000_LOBBY_PLAY.png"
    frame = cv2.imread(str(path)) if path.exists() else None
    if frame is None or frame.mean() < 3:
        pytest.skip("archived lobby screenshot not present")
    assert analyzer.lobby_button_lit(frame, "PLAY")
