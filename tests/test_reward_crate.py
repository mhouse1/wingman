"""The reward crate's '?' finds the crate screen whatever the reward card says.

2026-12-11 20:32 (acct2): after a CHOOSE REWARDS pick the crate screen showed an
"F-100 KILL CHAIN BLUEPRINT" card. STALL_PARTS_CRATE knew the screen only by the
card's words, matched none, and the lobby sat there until the 900 s liveness
limit ended the session. Operator, 2026-12-12: stuck there, one click on the
screen shows the lobby.
"""

from concurrent.futures import Future
from pathlib import Path

import cv2
import numpy as np
import pytest

from wingman.analyzer import _read_stall_crop
from wingman.crop_region import CropCoords
from wingman.reward_crate import (
    CRATE_MARK_THRESHOLD, SEARCH_BOX, _MARK_ROWS, crate_mark_score, crate_mark_seen,
)

_FIXTURES = Path(__file__).parent / "fixtures"
_SCREENSHOTS = Path(__file__).resolve().parent.parent / "test_screenshots"
# The fixtures are SEARCH_BOX cut from a 1920 x 1200 frame: x 1170-1390, y 625-925.
_BOX_X, _BOX_Y = 1170, 625


def _frame_with(fixture: str, dx: int = 0, dy: int = 0, fill: int = 0):
    frame = np.full((1200, 1920, 3), fill, dtype=np.uint8)
    box = cv2.imread(str(_FIXTURES / fixture))
    h, w = box.shape[:2]
    frame[_BOX_Y + dy:_BOX_Y + dy + h, _BOX_X + dx:_BOX_X + dx + w] = box
    return frame


def test_the_sprite_is_a_rectangle():
    assert len({len(row) for row in _MARK_ROWS}) == 1
    assert set("".join(_MARK_ROWS)) == {".", "#"}


def test_the_search_box_matches_the_fixtures():
    x1, y1, x2, y2 = SEARCH_BOX
    assert (round(x1 * 1920), round(y1 * 1200)) == (_BOX_X, _BOX_Y)
    box = cv2.imread(str(_FIXTURES / "reward_crate_mark_box.png"))
    assert box.shape[:2] == (round((y2 - y1) * 1200), round((x2 - x1) * 1920))


def test_the_blueprint_crate_is_seen():
    seen, score = crate_mark_seen(_frame_with("reward_crate_mark_box.png"))
    assert seen and score >= 0.95, score


def test_it_is_seen_at_half_resolution():
    frame = cv2.resize(_frame_with("reward_crate_mark_box.png"), (960, 600),
                       interpolation=cv2.INTER_AREA)
    assert crate_mark_score(frame) >= 0.95


@pytest.mark.parametrize("dx,dy", [(-20, 0), (20, 0), (0, -20), (0, 20)])
def test_it_is_seen_a_little_off_its_place(dx, dy):
    assert crate_mark_seen(_frame_with("reward_crate_mark_box.png", dx, dy))[0]


@pytest.mark.parametrize("fixture", ["reward_crate_choose_rewards_box.png",
                                     "reward_crate_lobby_box.png"])
def test_choose_rewards_and_the_lobby_are_not_the_crate(fixture):
    """CHOOSE REWARDS hides the '?' behind its card band; the lobby has a jet there."""
    assert crate_mark_score(_frame_with(fixture)) < 0.5


@pytest.mark.parametrize("frame", [
    None,
    np.zeros((1200, 1920, 3), np.uint8),
    np.full((1200, 1920, 3), 255, np.uint8),
    np.zeros((60, 96, 3), np.uint8),
    np.zeros((1200, 1920), np.uint8),
], ids=["none", "black", "white", "tiny", "grey"])
def test_frames_with_nothing_to_match_score_zero(frame):
    assert crate_mark_score(frame) == 0.0


def test_noise_is_not_the_crate():
    rng = np.random.default_rng(7)
    frame = rng.integers(0, 256, size=(1200, 1920, 3), dtype=np.uint8)
    assert not crate_mark_seen(frame)[0]


# --- the stall scan's read ---------------------------------------------------

class _Executor:
    def __init__(self, result=(False, None, ""), error=None):
        self.calls = 0
        self._result, self._error = result, error

    def submit(self, fn, *args):
        self.calls += 1
        if self._error:
            raise self._error
        future = Future()
        future.set_result(self._result)
        return future


_CRATE_CROP = CropCoords(0.0901, 0.325, 0.2641, 0.375, text=["PARTS"])


def test_the_scan_sees_the_crate_by_its_mark_without_ocr():
    executor = _Executor()
    read = _read_stall_crop(executor, "STALL_PARTS_CRATE",
                            _frame_with("reward_crate_mark_box.png"), _CRATE_CROP)
    assert read[0] is True and "? mark" in read[1]
    assert executor.calls == 0


def test_without_the_mark_the_card_words_still_count():
    executor = _Executor(result=(True, "100UNIVERSALPARTS", "+100UNIVERSALPARTS"))
    read = _read_stall_crop(executor, "STALL_PARTS_CRATE",
                            _frame_with("reward_crate_lobby_box.png"), _CRATE_CROP)
    assert read == (True, "+100UNIVERSALPARTS")
    assert executor.calls == 1


def test_other_crops_do_not_look_for_the_mark():
    executor = _Executor()
    read = _read_stall_crop(executor, "STALL_CHOOSE_REWARDS",
                            _frame_with("reward_crate_mark_box.png"), _CRATE_CROP)
    assert read == (False, "")
    assert executor.calls == 1


def test_a_failed_read_is_none(caplog):
    executor = _Executor(error=RuntimeError("cannot schedule new futures after shutdown"))
    # at_level, not bare caplog: test_host_context and test_reaction_segments call
    # logging.disable(CRITICAL) on import, and only at_level re-enables capture.
    with caplog.at_level("WARNING", logger="wingman.analyzer"):
        assert _read_stall_crop(executor, "STALL_PROFILE",
                                np.zeros((1200, 1920, 3), np.uint8), _CRATE_CROP) is None
    assert "Stall recovery: 'STALL_PROFILE' scan failed" in caplog.text


# --- the archived reference frames (local; skipped where they are absent) ----

def _reference_frames():
    return sorted(p for p in _SCREENSHOTS.glob("*.png")) if _SCREENSHOTS.is_dir() else []


def test_every_archived_crate_screen_and_no_other_reference_frame():
    """Measured 2026-12-12 over 5,618 archived frames: the crate screens and reward
    summaries scored 0.975 to 0.976, and the best of everything else 0.565 (an
    end-of-round PERFORMANCE panel). CRATE_MARK_THRESHOLD sits between."""
    frames = _reference_frames()
    crates = [p for p in frames if p.stem.startswith("STALL_PARTS_CRATE") or p.stem == "REVEAL_ALL"]
    if len(crates) < 6:
        pytest.skip("archived crate frames not present")
    for path in frames:
        img = cv2.imread(str(path))
        if img is None or not np.any(img):
            continue
        seen, score = crate_mark_seen(img)
        assert seen == (path in crates), f"{path.name}: score {score:.3f}"
    assert 0.6 < CRATE_MARK_THRESHOLD < 0.95
