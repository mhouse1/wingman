"""ADR 247: the chase aims ahead of a moving target, with every weapon."""

import logging
import math
import random
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

import wingman.controller as controller_module
from wingman.controller import Controller
from wingman.controller_config import ControllerConfig
from wingman.hud import HudRenderer
from wingman.lead_aim import LEAD_ARM, MARKER_ARM, LeadSmoother, TargetLead
from wingman.target_projection import Projection, TargetProjection
from wingman.target_range import RangeReading, TargetRangeReader

_FRAME = np.zeros((1200, 1920, 3), dtype=np.uint8)
_PCT = (0.5, 0.5)                   # the crosshair at (960, 600)


def _p(lx, ly, marker=(900.0, 600.0), offset=(14.0, 4.0)):
    """A projection whose lead is (lx, ly) px, at 1200 high."""
    return Projection(x=marker[0] + offset[0] + lx, y=marker[1] + offset[1] + ly,
                      vx=0.0, vy=0.0, km=2.0, lx=lx, ly=ly)


# -- the cut and the smoothing -----------------------------------------------------

def test_a_short_lead_is_steered_on_whole():
    x, y, raw, cut = LeadSmoother(120, 0.0).point(_p(60, -20), 1.0, 1200)
    assert (x, y) == pytest.approx((974.0, 584.0))
    assert raw == pytest.approx(math.hypot(60, 20)) and not cut


def test_a_long_lead_is_cut_with_its_direction_kept():
    """The operator's screenshot of 2026-12-21 03:47:57: an F-15 crossing to the
    right at 3.4 km. A 300 px lead to the right is steered on at 120 px, still to
    the right and at the same slope."""
    x, y, raw, cut = LeadSmoother(120, 0.0).point(_p(300, 40), 1.0, 1200)
    assert cut and raw == pytest.approx(math.hypot(300, 40))
    lx, ly = x - 914.0, y - 604.0
    assert lx > 0 and math.hypot(lx, ly) == pytest.approx(120.0)
    assert ly / lx == pytest.approx(40 / 300)


def test_the_cut_scales_with_the_frame():
    """600 px high: a 150 px lead there is 300 px at 1200 high, cut to 120, which
    is 60 px on this frame."""
    proj = Projection(x=457.0 + 150, y=302.0, vx=0.0, vy=0.0, km=2.0, lx=150.0, ly=0.0)
    x, y, raw, cut = LeadSmoother(120, 0.0).point(proj, 1.0, 600)
    assert raw == pytest.approx(300.0) and cut
    assert (x, y) == pytest.approx((517.0, 302.0))


def test_the_lead_is_smoothed_over_picture_time_and_a_repeat_changes_nothing():
    s = LeadSmoother(120, 0.3)
    s.point(_p(0, 0), 1.0, 1200)
    x = s.point(_p(100, 0), 1.1, 1200)[0]
    assert x == pytest.approx(914.0 + 100.0 * (1.0 - math.exp(-0.1 / 0.3)))
    assert s.point(_p(-100, 0), 1.1, 1200)[0] == pytest.approx(x)     # the same picture


def test_a_long_gap_or_a_reset_starts_the_smoothing_again():
    s = LeadSmoother(120, 0.3)
    s.point(_p(0, 0), 1.0, 1200)
    assert s.point(_p(100, 0), 2.0, 1200)[0] == pytest.approx(1014.0)
    s.reset()
    assert s.point(_p(-50, 0), 2.1, 1200)[0] == pytest.approx(864.0)


# -- the aim source ----------------------------------------------------------------

def _lead(arm, smooth_s=0.0):
    t = TargetLead(TargetProjection([0.5, 0.4], [14, 4], 0.4), 0.5, 120.0, smooth_s)
    t.trial.arm = arm
    return t


def _obs(proj):
    return {"visible": True, "centroid_x": 900.0, "centroid_y": 600.0, "projection": proj}


def test_a_lead_round_steers_the_crosshair_onto_the_cut_point():
    t = _lead(LEAD_ARM)
    obs = _obs(_p(300, 0))
    aim = t.aim(_FRAME, obs, 1.0, _PCT, False)
    assert aim == pytest.approx(((1034.0 - 960.0) / 960.0, (604.0 - 600.0) / 600.0))
    assert obs["lead_aim"] == pytest.approx((1034.0, 604.0))
    assert t.source == LEAD_ARM


def test_a_marker_round_steers_as_before_and_counts_what_it_would_have_had():
    t = _lead(MARKER_ARM)
    obs = _obs(_p(300, 0))
    assert t.aim(_FRAME, obs, 1.0, _PCT, False) is None
    assert t.aim(_FRAME, obs, 1.0, _PCT, False) is None              # the same picture
    assert "lead_aim" not in obs and t.source == MARKER_ARM
    t.trial.rounds = 1
    assert t.summary_lines() == [
        "LEADAIM: 1 rounds drawn; lead arm 0 pictures with a lead (median 0 px, cut on 0); "
        "marker arm 1 pictures with a lead (median 300 px, cut on 1); cut at 120 px"]


def test_a_lead_the_game_draws_outranks_the_projection():
    t = _lead(LEAD_ARM)
    obs = _obs(_p(300, 0))
    assert t.aim(_FRAME, obs, 1.0, _PCT, True) is None
    assert t.source == MARKER_ARM and "lead_aim" not in obs


def test_no_projection_means_no_lead_and_needs_no_frame():
    assert _lead(LEAD_ARM).aim(None, {"visible": True}, 1.0, _PCT, False) is None


def test_the_switch_is_logged_once_each_way(caplog):
    t = _lead(LEAD_ARM)
    with caplog.at_level(logging.DEBUG, logger="wingman.lead_aim"):
        t.aim(_FRAME, _obs(_p(300, 0)), 1.0, _PCT, False)
        t.aim(_FRAME, _obs(_p(300, 0)), 1.1, _PCT, False)
        t.aim(_FRAME, {"visible": True}, 1.2, _PCT, False)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("LEADAIM:")]
    assert lines == ["LEADAIM: lead (lead_px=300 cut to 120)", "LEADAIM: marker"]


def test_a_failure_costs_the_tick_nothing():
    t = _lead(LEAD_ARM)
    assert t.aim(object(), _obs(_p(300, 0)), 1.0, _PCT, False) is None   # no .shape
    assert t.source == MARKER_ARM


# -- the trial ---------------------------------------------------------------------

def test_each_round_draws_an_arm_logs_it_and_tags_the_round(caplog):
    t = TargetLead(TargetProjection([0.5, 0.4], [14, 4], 0.4), 0.5, 120.0, 0.3,
                   rng=random.Random(1))
    notes = []
    with caplog.at_level(logging.INFO, logger="wingman.lead_aim"):
        t.new_round(lambda event, ts: notes.append(event))
    assert t.trial.arm in (LEAD_ARM, MARKER_ARM)
    assert notes == ["lead_arm_" + t.trial.arm]
    assert ("LEADAIM TRIAL: round 1 — %s arm (ADR 247, share 0.50)" % t.trial.arm
            in caplog.text)


def test_without_a_range_reader_there_is_no_projection_and_no_trial():
    t = TargetLead.from_pursuit_mode({"target_projection": {"aim_share": 0.5}}, ranged=False)
    assert t.projection is None and not t.trial.enabled
    t.new_round(lambda event, ts: pytest.fail("a round was tagged"))
    assert t.trial.arm is None


def test_the_schema_default_keeps_the_trial_off():
    t = TargetLead.from_pursuit_mode({}, ranged=True)
    assert t.projection is not None and not t.trial.enabled


def test_the_shared_config_runs_the_trial_in_half_the_rounds():
    cfg = yaml.safe_load((Path(__file__).parents[1] / "wingman" / "config.yaml").read_text())
    tp = cfg["pursuit_mode"]["target_projection"]
    assert (tp["aim_share"], tp["aim_max_px"], tp["aim_smooth_s"]) == (0.5, 120, 0.3)
    t = TargetLead.from_pursuit_mode(cfg["pursuit_mode"], ranged=True)
    assert t.trial.share == 0.5


# -- the chase ---------------------------------------------------------------------

def _ctrl(monkeypatch, arm):
    monkeypatch.setattr(controller_module, "keyboard_module", None)
    ctrl = Controller((0, 0, 1920, 1200), exit_event=threading.Event(),
                      config=ControllerConfig(simulate_os_input=True, disable_hotkeys=True))
    ctrl._gun_range_max_age_s = 1.5
    ctrl._target_range = TargetRangeReader()
    ctrl._target_lead = TargetLead(TargetProjection([0.5, 0.4], [10, 4], 0.4), 0.5, 120.0, 0.0)
    ctrl._target_lead.trial.arm = arm
    ctrl._lead_ring = None
    ctrl._gun_cluster = (900.0, 500.0)
    ctrl._target_range._latest = RangeReading(km=1.0, text="1.0km", cluster=(900.0, 500.0),
                                              ts=time.monotonic(), cost_ms=20.0)
    return ctrl


def _chase_obs(x):
    return {"visible": True, "centroid_x": float(x), "centroid_y": 600.0,
            "cluster": (900.0, 500.0)}


@pytest.mark.parametrize("arm", [LEAD_ARM, MARKER_ARM])
def test_the_chase_steers_on_the_lead_only_in_a_lead_round(monkeypatch, arm):
    """A target crossing right at 100 px a second, 1 km out: the point leads it by
    50 px, and in a `lead` round the chase aims the crosshair there."""
    ctrl = _ctrl(monkeypatch, arm)
    ctrl._target_projection_shadow(_FRAME, _chase_obs(900), 1.0)
    obs = _chase_obs(920)
    ctrl._target_projection_shadow(_FRAME, obs, 1.2)
    aim, source = ctrl._pursuit_aim(_FRAME, obs, True, 1.2)
    if arm == LEAD_ARM:
        cx, cy = 0.4997 * 1920, 0.508 * 1200          # gun_lead.crosshair_pct
        assert source == "lead"
        assert aim == pytest.approx(((980.0 - cx) / 960.0, (604.0 - cy) / 600.0))
        assert ctrl._target_lead.source == LEAD_ARM
    else:
        assert (aim, source) == (None, None)
    ctrl._target_range.stop()


def test_the_round_start_draws_the_lead_arm(monkeypatch):
    ctrl = _ctrl(monkeypatch, None)
    ctrl._target_lead.trial._rng = random.Random(0)
    notes = []
    ctrl._round_note = lambda event, ts: notes.append(event)
    ctrl.lead_aim_new_round()
    assert notes == ["lead_arm_" + ctrl._target_lead.trial.arm]
    ctrl._target_range.stop()


# -- the HUD -----------------------------------------------------------------------

def test_the_hud_draws_the_point_the_chase_steers_on(tmp_path):
    """In a `lead` round the diamond sits at the cut point, not at the far
    projected point."""
    frame = np.full((1200, 1920, 3), 60, dtype=np.uint8)
    obs = {"mode": "redmass", "visible": True, "centroid_x": 700.0, "centroid_y": 504.0,
           "error_norm": -0.27, "error_norm_y": -0.17}
    plain = HudRenderer(str(tmp_path / "plain.png"), interval_sec=0.0)
    plain.maybe_render(frame, dict(obs), "PURSUIT_MODE", 100, 4, 2).join(timeout=5)
    proj = Projection(x=1100.0, y=504.0, vx=400.0, vy=0.0, km=2.0, lx=386.0, ly=0.0)
    drawn = HudRenderer(str(tmp_path / "lead.png"), interval_sec=0.0)
    drawn.maybe_render(frame, dict(obs, projection=proj, lead_aim=(820.0, 504.0)),
                       "PURSUIT_MODE", 100, 4, 2).join(timeout=5)
    a, b = cv2.imread(str(tmp_path / "plain.png")), cv2.imread(str(tmp_path / "lead.png"))
    changed = np.argwhere(np.any(a != b, axis=2))
    # live_hud.png is half size: the diamond is at (410, 252) and its label ends
    # by x 490; nothing is drawn at the far point (550, 252).
    assert len(changed) > 50 and changed[:, 1].max() < 520
    assert (b[252, 415:419] > 200).all(axis=1).any()
