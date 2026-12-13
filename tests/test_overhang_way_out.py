"""ADR 232: under an overhang, a climb's start flies the terrain service's way out instead.

2026-12-11 04:55:44 on Crucible: the emergency climb started under the rim (the rock's top
1,390 m above a HUD 462 m), pulled the nose up, and the aircraft hit the underside 9 s later.
In December 22 of 52 emergency climbs started in an overhang's gap were followed by a crash
within 10 s, against 370 of 3,182 in open air. Pinned here:

- the way out read from a reading, and the climb kept where climbing is the way out;
- the trial is off by default and on at 0.5 in the shipped config;
- only a fresh reading with a fix, in the gap and not inside the rock, counts;
- in a `way_out` round the climb gives way to the turn or to holding course; in a `climb`
  round it flies; both log OVERHANG: once an episode;
- the round edge draws, logs and tags the arm; the stats file tags the round `overhang`;
- the handler's climb start asks the trial first, and climbs when it does not replace it.
"""

import logging
import random
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import yaml

from tests import test_mission_stats as ms
from wingman.config_schema import schema_default, validate_config
from wingman.overhang_way_out import CLIMB, WAY_OUT, OverhangWayOut, way_out_side
from wingman.tick_handlers import BehaviorTreeHandler

_CFG = yaml.safe_load((Path(__file__).parents[1] / "wingman" / "config.yaml").read_text())
_FIX = SimpleNamespace(x=-98.0, z=-1075.0, t=0.0)


def _reading(under=True, best=None, outs=None, inside=False, fix=_FIX):
    return SimpleNamespace(fix=fix, under_overhang=under, inside_ground=inside, ground=1390.0,
                           way_out=outs, way_out_best=best)


def _trial(arm, reading=None, now=100.0):
    trial = OverhangWayOut(1.0 if arm == WAY_OUT else 1e-9, rng=random.Random(0))
    assert trial.new_round() == arm
    if reading is not None:
        trial.note(reading, now)
    return trial


def _ctrl(turning=False):
    ctrl = MagicMock()
    ctrl.is_boundary_turning.return_value = turning
    return ctrl


def test_the_way_out_comes_from_the_reading_and_holding_course_when_it_has_none():
    assert way_out_side(_reading(outs=None)) == "hold"
    assert way_out_side(_reading(outs={"hold": 2.0}, best="hold")) == "hold"
    assert way_out_side(_reading(outs={"hold": 2.0}, best="left+climb")) == "left"
    assert way_out_side(_reading(outs={"hold": 2.0}, best="right")) == "right"
    assert way_out_side(_reading(outs={"hold": 2.0}, best="climb")) == CLIMB


def test_off_by_default_and_flown_in_half_the_rounds_in_the_shipped_config():
    assert schema_default("terrain_service.overhang_way_out.share") == 0.0
    assert OverhangWayOut.from_cfg({}) is None
    assert validate_config(_CFG) == []
    trial = OverhangWayOut.from_cfg(_CFG["terrain_service"])
    assert trial is not None and trial.share == 0.5 and trial.max_age_s == 2.0


def test_only_a_fresh_reading_with_a_fix_in_the_gap_counts():
    trial = _trial(WAY_OUT, _reading(), now=100.0)
    assert trial.under_overhang(101.9) is not None
    assert trial.under_overhang(102.1) is None                  # older than max_age_s
    trial.note(_reading(fix=None, under=False), 101.0)            # no compass: says nothing
    assert trial.under_overhang(101.5) is not None
    trial.note(_reading(under=False), 101.0)
    assert trial.under_overhang(101.5) is None                   # out from under the rim
    trial.note(_reading(inside=True), 101.0)
    assert trial.under_overhang(101.5) is None                   # a fix inside the rock


def test_a_way_out_round_turns_instead_of_climbing(caplog):
    trial = _trial(WAY_OUT, _reading(outs={"hold": 1.2}, best="right"))
    turned = []
    with caplog.at_level(logging.INFO, logger="wingman.overhang_way_out"):
        assert trial.replaces_climb(_ctrl(), turned.append, 100.5) is True
    assert turned == ["right"]
    assert any("way_out arm: the way out is right, flown instead" in r.getMessage()
               for r in caplog.records)


def test_a_running_turn_is_not_restarted_and_the_line_comes_once_an_episode(caplog):
    trial = _trial(WAY_OUT, _reading(outs={"hold": 1.2}, best="left"))
    turned = []
    with caplog.at_level(logging.INFO, logger="wingman.overhang_way_out"):
        assert trial.replaces_climb(_ctrl(turning=True), turned.append, 100.5) is True
        assert trial.replaces_climb(_ctrl(turning=True), turned.append, 101.0) is True
    assert turned == []
    assert sum("OVERHANG:" in r.getMessage() for r in caplog.records) == 1


def test_holding_course_withholds_the_climb_and_flies_nothing():
    trial = _trial(WAY_OUT, _reading(outs=None))
    turned = []
    assert trial.replaces_climb(_ctrl(), turned.append, 100.5) is True
    assert turned == []


def test_the_climb_flies_where_climbing_is_the_way_out_or_in_the_climb_arm(caplog):
    turned = []
    best_climb = _trial(WAY_OUT, _reading(outs={"hold": 0.8}, best="climb"))
    assert best_climb.replaces_climb(_ctrl(), turned.append, 100.5) is False
    control = _trial(CLIMB, _reading(outs={"hold": 1.2}, best="right"))
    with caplog.at_level(logging.INFO, logger="wingman.overhang_way_out"):
        assert control.replaces_climb(_ctrl(), turned.append, 100.5) is False
    assert turned == []
    assert any("climb arm: the way out is right, the climb flies" in r.getMessage()
               for r in caplog.records)


def test_open_air_or_a_stale_reading_changes_nothing_and_logs_nothing(caplog):
    with caplog.at_level(logging.INFO, logger="wingman.overhang_way_out"):
        assert _trial(WAY_OUT, _reading(under=False)).replaces_climb(_ctrl(), print, 100.5) is False
        assert _trial(WAY_OUT, _reading()).replaces_climb(_ctrl(), print, 103.0) is False
        assert _trial(WAY_OUT).replaces_climb(_ctrl(), print, 100.5) is False
    assert not any("OVERHANG:" in r.getMessage() for r in caplog.records)


def test_the_round_edge_draws_logs_and_tags_the_arm(caplog, tmp_path):
    trial = OverhangWayOut(1.0, rng=random.Random(0))
    notes = []
    with caplog.at_level(logging.INFO, logger="wingman.overhang_way_out"):
        assert trial.start_round(lambda name, ts: notes.append(name)) == WAY_OUT
    assert notes == ["overhang_arm_way_out"]
    assert "OVERHANG TRIAL: round 1 — way_out arm (ADR 232, share 1.00)" in [
        r.getMessage() for r in caplog.records]
    t = ms._tracker(tmp_path)
    t._startup_done = True
    ms._enter_battle(t, ts=100.0)
    t.on_event("overhang_arm_way_out", 100.1)
    ms._leave_battle(t, ts=400.0)
    assert t.finalize()["missions"][0]["tags"] == {"overhang": "way_out"}


def _handler(ctrl, overhang):
    with open(Path(__file__).parents[1] / "wingman" / "config.yaml", encoding="utf-8") as f:
        bt_cfg = yaml.safe_load(f)["behavior_tree"]
    handler = BehaviorTreeHandler(MagicMock(), ctrl, bt_cfg)
    handler.set_terrain_service(SimpleNamespace(enabled=True, turn_max_s=3.0), None, overhang)
    return handler


def test_the_handlers_climb_start_asks_the_trial_first():
    ctrl = _ctrl()
    ctrl.pursuit_holds_target.return_value = False
    trial = _trial(WAY_OUT)
    handler = _handler(ctrl, trial)
    trial.note(_reading(outs={"hold": 1.2}, best="left"), time.time())
    handler._start_climb()
    assert not ctrl.climb_mode.called
    assert ctrl.boundary_turn_mode.call_args.kwargs == {"max_s": 3.0, "lateral": 1.0}
    trial.note(_reading(under=False), time.time())
    handler._start_climb()
    assert ctrl.climb_mode.called


def test_without_a_terrain_service_there_is_no_trial():
    handler = _handler(_ctrl(), None)
    handler.set_terrain_service(None, None, _trial(WAY_OUT))
    assert handler._overhang is None
