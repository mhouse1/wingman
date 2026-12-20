"""ADR 238 (Design 022 Phase 7): the game's score popup, read as events."""

import logging
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

from wingman import score_popup
from wingman.config_schema import schema_default
from wingman.score_popup import (POPUP_BOX, PopupTracker, ScorePopupReader, is_assist,
                                 is_kill_bonus, label_kind, parse_popup, read_popup, stack_kind,
                                 start_score_popup)

REPO = Path(__file__).resolve().parent.parent
_FIXTURES = Path(__file__).parent / "fixtures"


def _item(text, top, height, conf=0.9, left=0.04, width=0.1):
    """An OCR item, its box in fractions of the frame from POPUP_BOX's corner."""
    box = [[left, top], [left + width, top], [left + width, top + height], [left, top + height]]
    return box, text, conf


def _total(text, conf=0.9):
    return _item(text, 0.026, 0.035, conf)          # where the 2026-11-04 totals sat


def _line(text, top, left=0.065):
    return _item(text, top, 0.02, left=left)


@pytest.mark.parametrize("text, kind", [
    ("DESTROYED", "DESTROYED"), ("CAPTURED Point C", "CAPTURED"), ("DLFENdEd Polnt 0", "DEFENDED"),
    ("OLFENDEo Pointio", "DEFENDED"), ("holdino Point @", "HOLDING"), ("capturbd Point C", "CAPTURED"),
    ("ASSIST", "ASSIST"), ("Point 8", ""), ("et Mastel", ""), ("", "")])
def test_labels_are_matched_loosely_on_their_first_word(text, kind):
    assert label_kind(text) == kind


@pytest.mark.parametrize("text, bonus", [
    ("KILL STREAK x2", True), ("KILL SIREAK x2", True), ("FFirst Blood", True), ("Revenge", True),
    ("Savior", True), ("Double Kill", True), ("Iouble KKill", True), ("Triple Kill", True),
    ("Priority Kill", True), ("Avenger", True), ("DESTROYED", False), ("Missile Evader", False),
    ("Target Secured", False), ("Suppression Assist", False), ("Point 8", False), ("RE", False), ("VG", False),
    ("KD A", False), ("Net Master", False), ("Wild Goose", False), ("SC0 RE", False),
    ("ASSIST ION", False), ("HOLDING Point B", False), ("", False)])
def test_kill_bonuses_are_matched_on_their_letters(text, bonus):
    assert is_kill_bonus(text) is bonus


@pytest.mark.parametrize("label, kind", [
    # 2026-12-13 08:04: the bonus lines sit over DESTROYED, and a read may get only them.
    ("KILL SIREAK x2 | DESTROYED X", "DESTROYED"), ("KILL STREAK x2", "DESTROYED"),
    ("FFirst Blood", "DESTROYED"), ("Savior | Revenge", "DESTROYED"),
    ("CAPTURED Point C | HOLDING", "CAPTURED"), ("Point 8 | DLFENdEd", "DEFENDED"),
    ("ASSIST", "ASSIST"), ("RE | VG", ""), ("", ""),
    # 2026-12-13: a kill made while defending, an Avenger stack, the assist variants.
    ("DEFENDED Point B | DESTROYED XJec", "DESTROYED"), ("Avenger | Revenge | DESTROYED Bloodline", "DESTROYED"),
    ("Suppression Assist", "ASSIST"), ("Syppression Assista", "ASSIST"), ("SuppressioniASsist", "ASSIST"),
    ("Wingmu | ASSIST Biggest", "ASSIST"), ("Target Secured | Wild Goose", ""), ("Missile Evader", ""),
    ("CAPTURED Point A | Suppression Assist", "CAPTURED")])
def test_a_stack_is_a_kill_when_any_line_is_one(label, kind):
    assert stack_kind(label) == kind


@pytest.mark.parametrize("text, assist", [
    ("ASSIST Stuka", True), ("Suppression Assist", True), ("supppression AAssist", True),
    ("Z4SSIST' Luckyshpt", True), ("Missile Evader", False), ("Wild Goose", False), ("", False)])
def test_assists_are_matched_on_any_word(text, assist):
    assert is_assist(text) is assist


def test_the_total_is_where_the_popup_puts_it_and_the_label_its_stack():
    items = [_total("+350"), _line("CAPTURED Point 8", 0.074, left=0.056)]
    assert parse_popup(items) == (350, "CAPTURED Point 8")
    items = [_line("Savior", 0.1), _total("+475"), _line("KILL STREAK x2", 0.074),
             _line("DESTROYED Su-27", 0.126)]
    assert parse_popup(items) == (475, "KILL STREAK x2 | Savior | DESTROYED Su-27")
    # Pixels in, with the crop's size to the frame given: the same answer.
    px = [([[x * 1920, y * 1200] for x, y in box], text, conf) for box, text, conf in items]
    assert parse_popup(px, frame_w=1920, frame_h=1200) == parse_popup(items)


def test_enemy_labels_and_hud_text_are_never_the_total():
    # 2026-12-13 09:02, the second version's first live step: "F-14" over an enemy
    # was the tallest item with digits, so it read as a total of 14.
    enemy = [_item("[Ace] Casper13", 0.067, 0.021, left=0.156), _item("5.4km", 0.090, 0.022, left=0.178),
             _item("F-14", 0.115, 0.027, left=0.181), _item("Gansteri@X", 0.146, 0.024, left=0.001),
             _item("7.4km", 0.170, 0.022, left=0.010), _item("68% FUEL", 0.194, 0.017, left=0.105)]
    assert parse_popup(enemy) == (None, "")
    assert parse_popup([_item("14", 0.115, 0.027, left=0.181)]) == (None, "")   # not where a total sits
    assert parse_popup([_item("14", 0.03, 0.015)]) == (None, "")                # too small for one


def test_lines_join_only_while_they_stack_under_the_total():
    items = [_total("+50"), _line("ASSIST Stuka", 0.074), _item("Gansteri@X", 0.098, 0.024, left=0.001),
             _item("67% FUEL", 0.194, 0.017, left=0.105)]
    assert parse_popup(items) == (50, "ASSIST Stuka")        # the name is out of line, the fuel too far


def test_a_kills_bonus_stack_joins_though_its_lines_sit_further_apart():
    # 2026-12-13 15:11: each bonus line has a medal icon, so the lines start 0.053-0.055 apart.
    items = [_item("110", 0.029, 0.030, left=0.052), _item("Avenger", 0.076, 0.022, left=0.078),
             _item("Revenge", 0.129, 0.021, left=0.076), _item("DESTROYED Bloodline", 0.184, 0.017, left=0.071)]
    assert parse_popup(items) == (110, "Avenger | Revenge | DESTROYED Bloodline")
    # 14:59: the fuel line 0.045 under the last line is not one of them.
    items = [_total("+405"), _item("Target Secured", 0.076, 0.023, left=0.076),
             _item("Wild Goose", 0.129, 0.022, left=0.078), _item("43% FUEL", 0.196, 0.015, left=0.106)]
    assert parse_popup(items) == (405, "Target Secured | Wild Goose")


def test_a_misread_plus_beside_the_total_is_not_a_line():
    # 2026-12-13 15:06: "+110" read as "7" and "110" side by side.
    items = [_item("7", 0.036, 0.020, left=0.039), _item("110", 0.029, 0.035, left=0.047),
             _item("Kvengel", 0.078, 0.020, left=0.074)]
    assert parse_popup(items) == (110, "Kvengel")


def test_a_misread_plus_leaves_the_last_digits():
    assert parse_popup([_total("4 101")]) == (101, "")
    assert parse_popup([_total("~180"), _line("DESTROYED", 0.074)]) == (180, "DESTROYED")


def test_no_number_is_no_total_and_low_confidence_is_ignored():
    assert parse_popup([_line("CAPTURED Point C", 0.074)]) == (None, "")
    assert parse_popup([_total("+350", conf=0.1)]) == (None, "")


def test_a_line_under_a_total_has_a_lower_confidence_floor():
    # 2026-12-13 09:04: "DESTROYED slljeatleeum" at 0.10, a red name over mist.
    kill = _item("DESTROYED slljeatleeum", 0.077, 0.02, conf=0.10, left=0.071)
    assert parse_popup([_total("+150"), kill]) == (150, "DESTROYED slljeatleeum")
    junk = _item("LeEI Felu %", 0.077, 0.02, conf=0.05, left=0.071)
    assert parse_popup([_total("+760"), junk]) == (760, "")


def test_a_step_counts_once_two_reads_agree():
    tr = PopupTracker(confirm_reads=2, gap_s=2.5)
    assert tr.update(0.0, 100, "DESTROYED") is None
    ev = tr.update(1.0, 100, "")
    assert (ev.step, ev.total, ev.kind, ev.label) == (100, 100, "DESTROYED", "DESTROYED")
    assert tr.update(2.0, 100, "DESTROYED") is None          # the same total again
    assert tr.update(3.0, 125, "HOLDING Point A") is None
    ev = tr.update(4.0, 125, "HOLDING Point A")
    assert (ev.step, ev.total, ev.kind) == (25, 125, "HOLDING")


def test_one_misread_makes_no_step():
    tr = PopupTracker(confirm_reads=2)
    tr.update(0.0, 350, "CAPTURED")
    tr.update(1.0, 350, "CAPTURED")
    assert tr.update(2.0, 850, "CAPTURED") is None
    assert tr.update(3.0, 350, "CAPTURED") is None
    assert tr.update(4.0, 375, "CAPTURED") is None
    assert tr.update(5.0, 375, "CAPTURED").step == 25


def test_a_step_over_max_step_is_a_misread_plus():
    tr = PopupTracker(confirm_reads=2, max_step=1000)
    tr.update(0.0, 375, "")
    tr.update(1.0, 375, "")
    tr.update(2.0, 4375, "")
    assert tr.update(3.0, 4375, "") is None
    assert tr.update(4.0, 400, "") is None
    assert tr.update(5.0, 400, "").step == 25


def test_a_gap_ends_the_streak_and_the_next_total_is_a_whole_step():
    tr = PopupTracker(confirm_reads=2, gap_s=2.5)
    tr.update(0.0, 200, "DESTROYED")
    tr.update(1.0, 200, "DESTROYED")
    tr.update(2.0, None)
    tr.update(4.0, None)                                        # gone 4 s: the streak is over
    tr.update(5.0, 300, "DESTROYED")
    assert tr.update(6.0, 300, "DESTROYED").step == 300


def test_a_long_unread_spell_ends_the_streak_too():
    tr = PopupTracker(confirm_reads=2, gap_s=2.5)
    tr.update(0.0, 200, "")
    tr.update(1.0, 200, "")
    tr.update(30.0, 250, "DESTROYED")                           # after a respawn, not read
    assert tr.update(31.0, 250, "DESTROYED").step == 250


def test_a_lower_total_without_a_gap_starts_a_new_streak():
    tr = PopupTracker(confirm_reads=2, gap_s=2.5)
    tr.update(0.0, 425, "CAPTURED")
    tr.update(1.0, 425, "CAPTURED")
    tr.update(2.0, 100, "DESTROYED")
    assert tr.update(3.0, 100, "DESTROYED").step == 100


class _Reader:
    """The reader with its OCR answers scripted and its thread not started."""

    def __init__(self, answers, active=True):
        self.now = 100.0
        self.answers = list(answers)
        self.crops = []
        self.active = active
        self.reader = ScorePopupReader(self._read, lambda: self.active, min_interval_s=1.0,
                                       clock=lambda: self.now)
        self.reader._thread = object()          # offer() takes frames only from a started reader

    def _read(self, crop):
        self.crops.append(crop.shape)
        return self.answers.pop(0)


def test_offer_crops_the_popup_at_most_once_a_second_in_battle():
    rig = _Reader([])
    frame = np.zeros((1200, 1920, 3), np.uint8)
    rig.reader.offer(frame, 100.0)
    rig.now += 0.5
    rig.reader.offer(frame, 100.5)
    crop, _ = rig.reader._pending
    x1, y1, x2, y2 = POPUP_BOX
    assert crop.shape == (int(y2 * 1200) - int(y1 * 1200), int(x2 * 1920) - int(x1 * 1920), 3)
    assert rig.reader._taken_at == 100.0
    rig.active = False
    rig.now += 1.0
    rig.reader._pending = None
    rig.reader.offer(frame, 101.5)
    assert rig.reader._pending is None


def test_process_logs_each_step_and_stop_the_counts(caplog):
    rig = _Reader([(100, "DESTROYED Su-27"), (100, ""), None, (150, "ASSIST"), (150, "ASSIST")])
    crop = np.zeros((10, 10, 3), np.uint8)
    with caplog.at_level(logging.INFO, logger="wingman.score_popup"):
        for t in range(5):
            rig.reader.process(crop, 100.0 + t)
        rig.reader._thread = None
        rig.reader.stop()
    lines = [r.getMessage() for r in caplog.records]
    assert "SCOREPOP: +100 DESTROYED (total +100) 'DESTROYED Su-27' [SHADOW] (ADR 238)" in lines
    assert "SCOREPOP: +50 ASSIST (total +150) 'ASSIST' [SHADOW] (ADR 238)" in lines
    assert ("SCOREPOPS: 2 event(s) in 4 reads: DESTROYED 1 (+100), ASSIST 1 (+50) (ADR 238)"
            in lines)


def test_each_step_saves_its_crop_under_the_capture_budget(tmp_path, monkeypatch):
    admitted = []
    monkeypatch.setattr(score_popup.capture_budget, "admit",
                        lambda d, label: admitted.append((Path(d), label)) or True)
    reader = ScorePopupReader(lambda crop: (100, "KILL STREAK x2"), lambda: True,
                              audit_dir=tmp_path / "popups")
    crop = np.full((20, 30, 3), 255, np.uint8)
    reader._clock = lambda: 1765612801.25               # the wall clock names the crop
    reader.process(crop, 5000.0)                        # the capture's clock is another
    assert not list(tmp_path.glob("popups/*.png"))             # one read: no step yet
    reader.process(crop, 5001.0)
    saved = list((tmp_path / "popups").glob("*.png"))
    assert admitted == [(tmp_path / "popups", "Score popup crops")]
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(1765612801.25))
    assert len(saved) == 1 and saved[0].name == f"{stamp}_250_DESTROYED_100.png"
    assert cv2.imread(str(saved[0])).shape == (20, 30, 3)


def test_a_refused_budget_saves_nothing_and_no_dir_saves_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(score_popup.capture_budget, "admit", lambda d, label: False)
    reader = ScorePopupReader(lambda crop: (100, "DESTROYED"), lambda: True, audit_dir=tmp_path)
    crop = np.zeros((20, 30, 3), np.uint8)
    reader.process(crop, 1.0)
    assert reader.process(crop, 2.0).kind == "DESTROYED"
    assert not list(tmp_path.glob("*.png"))
    assert ScorePopupReader(lambda crop: None, lambda: True)._audit_dir is None


def test_the_thread_reads_offered_pictures_and_stops():
    seen = []
    reader = ScorePopupReader(lambda crop: seen.append(crop.shape) or (None, ""), lambda: True,
                              min_interval_s=0.1)
    reader.start()
    reader.offer(np.zeros((600, 960, 3), np.uint8), 1.0)
    for _ in range(200):
        if seen:
            break
        time.sleep(0.01)
    reader.stop()
    assert seen and reader._thread is None


def test_off_by_default_on_in_the_shipped_config_and_not_without_an_observer_hook():
    assert schema_default("score_popup.enabled") is False
    assert start_score_popup({}, object(), None) is None
    cfg = yaml.safe_load((REPO / "wingman" / "config.yaml").read_text(encoding="utf-8"))
    assert cfg["score_popup"]["enabled"] is True
    assert start_score_popup(cfg, object(), None) is None      # replay: no add_frame_observer


def test_start_attaches_the_reader_to_the_capture(monkeypatch):
    monkeypatch.setattr(ScorePopupReader, "start", lambda self: None)
    observers = []
    capture = type("Cap", (), {"add_frame_observer": lambda self, fn: observers.append(fn)})()
    reader = start_score_popup({"score_popup": {"enabled": True, "min_interval_s": 2.0}},
                               capture, analyzer=None)
    assert observers == [reader.offer] and reader._min_interval_s == 2.0
    assert reader._audit_dir is None                            # the schema default: not saved
    reader = start_score_popup({"score_popup": {"enabled": True, "audit_dir": "x/popups"}},
                               capture, analyzer=None)
    assert reader._audit_dir == Path("x/popups")


def test_main_starts_it_with_the_shadow_readers_and_stops_it():
    src = (REPO / "wingman" / "main.py").read_text(encoding="utf-8")
    assert "start_score_popup(cfg, cap, analyzer) if live else None" in src
    assert src.count("score_popup.stop()") == 1


# -- real OCR on the 2026-11-04 demonstration's popups ---------------------------
# Cut with POPUP_BOX from test_screenshots/demonstrations/20261104/frames/: 153741_492
# (+350 CAPTURED Point C), 153606_501 (+760, its DEFENDED line unreadable at 960 px)
# and 154347_065 (+125 DESTROYED, the kill's popup). score_popup_enemy_label_f14.png is the
# second version's first live step (2026-12-13 09:02, 1920x1200): no popup, an enemy's "F-14".
# From the same round: score_popup_destroyed_250.png and score_popup_destroyed_150_mist.png
# (its red name over mist reads at 0.10), and score_popup_scoreboard_2430.png, the end-of-round
# scoreboard, up while the state is still GAME_BATTLE. score_popup_avenger_stack_110.png
# (15:11: Avenger, Revenge, DESTROYED Bloodline, each line with a medal icon) and
# score_popup_target_secured_405.png (14:59: Target Secured, Wild Goose; no kill).

def _frame(name, size):
    """A black frame of `size` with the fixture pasted where POPUP_BOX takes it."""
    h, w = size
    frame = np.zeros((h, w, 3), np.uint8)
    x1, y1, x2, y2 = POPUP_BOX
    box = (int(x1 * w), int(y1 * h), int(x2 * w), int(y2 * h))
    crop = cv2.imread(str(_FIXTURES / name))
    frame[box[1]:box[3], box[0]:box[2]] = cv2.resize(
        crop, (box[2] - box[0], box[3] - box[1]), interpolation=cv2.INTER_LINEAR)
    return frame


@pytest.fixture(scope="module")
def reader():
    easyocr = pytest.importorskip("easyocr")
    return easyocr.Reader(["en"], gpu=False, verbose=False)


@pytest.mark.slow
@pytest.mark.parametrize("name, size, total, kind", [
    ("score_popup_captured_350.png", (600, 960), 350, "CAPTURED"),
    ("score_popup_captured_350.png", (1200, 1920), 350, "CAPTURED"),
    ("score_popup_defended_760.png", (600, 960), 760, None),
    # Not at 1920: blown up from 960 px its DESTROYED line reads at 0.15, under _MIN_CONF.
    ("score_popup_destroyed_125.png", (600, 960), 125, "DESTROYED"),
    ("score_popup_enemy_label_f14.png", (1200, 1920), None, None),
    ("score_popup_destroyed_250.png", (1200, 1920), 250, "DESTROYED"),
    ("score_popup_destroyed_150_mist.png", (1200, 1920), 150, "DESTROYED"),
    ("score_popup_scoreboard_2430.png", (1200, 1920), None, None),
    ("score_popup_avenger_stack_110.png", (1200, 1920), 110, "DESTROYED"),
    ("score_popup_target_secured_405.png", (1200, 1920), 405, "")])
def test_real_popups_read_their_total_and_label(reader, name, size, total, kind):
    frame = _frame(name, size)
    h, w = size
    x1, y1, x2, y2 = POPUP_BOX
    got_total, label = read_popup(reader, frame[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)])
    assert got_total == total
    if kind is not None:
        assert stack_kind(label) == kind
    if name == "score_popup_avenger_stack_110.png":
        assert "DESTROYED" in label.split(" | ")[-1]
    assert score_popup.parse_popup([]) == (None, "")
