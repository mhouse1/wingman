"""Design 017 phase 5, offline: the held-out gain estimate (scripts/airspace-gain.py)."""

import datetime as dt
import importlib.util
import sys
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("airspace_gain", Path("scripts/airspace-gain.py"))
gn = importlib.util.module_from_spec(_SPEC)
sys.modules["airspace_gain"] = gn
_SPEC.loader.exec_module(gn)

SITES = {"crucible": [(0.0, 0.0), (3000.0, 0.0), (20000.0, 0.0)]}


def _t(day: int, k: int) -> float:
    return dt.datetime(2026, 11, day, 12, 0, 0).timestamp() + 60.0 * k


def _runs(day, site, sector, outcomes, start=(1000.0, 0.0)):
    return [{"arena": "crucible", "site": site, "sector": sector, "outcome": o, "t": _t(day, k),
             "log": f"wingman_{day}.log", "start": start} for k, o in enumerate(outcomes)]


def test_a_run_is_scored_only_from_the_other_days():
    runs = _runs(20, 0, 2, ["clean"] * 8) + _runs(21, 0, 2, ["crash"] * 8)
    ev = gn.evaluate(runs, SITES)
    day20 = [r for r in ev if r["day"] == "2026-11-20"]
    day21 = [r for r in ev if r["day"] == "2026-11-21"]
    # day 20's clean runs are judged by day 21's crashes, and the other way round
    assert all(r["held_out_score"] < 0.3 for r in day20)
    assert all(r["held_out_score"] > 0.7 for r in day21)


def test_a_side_with_too_few_runs_on_the_other_days_takes_its_rings_score():
    runs = (_runs(20, 0, 2, ["clean"] * (gn.MIN_RUNS - 1)) + _runs(20, 0, 5, ["crash"] * 6, )
            + _runs(21, 0, 2, ["crash"]))
    r21, = [r for r in gn.evaluate(runs, SITES) if r["day"] == "2026-11-21"]
    sc = gn.gp.side_scores([r for r in runs if r["t"] < _t(21, 0)], "crucible")
    assert r21["held_out_score"] == pytest.approx(sc["site"][0])
    assert r21["side_known"] is True                      # side 5 is known, so a choice existed
    assert r21["best_side"] is False


def test_a_ring_out_of_reach_does_not_count_as_a_better_choice():
    # ring 2 is all clean but 19 km further than ring 0 from where the run began
    runs = _runs(20, 0, 2, ["crash"] * 6) + _runs(20, 2, 2, ["clean"] * 6) + _runs(21, 0, 2, ["crash"])
    r21, = [r for r in gn.evaluate(runs, SITES) if r["day"] == "2026-11-21"]
    assert r21["best_ring"] is True and r21["reach_best"] == pytest.approx(r21["same_site_best"])
    # ring 1 is 2 km further: in reach
    runs = _runs(20, 0, 2, ["crash"] * 6) + _runs(20, 1, 2, ["clean"] * 6) + _runs(21, 0, 2, ["crash"])
    r21, = [r for r in gn.evaluate(runs, SITES) if r["day"] == "2026-11-21"]
    assert r21["best_ring"] is False and r21["reach_best"] > r21["same_site_best"]


def _ev(site, best_side, outcome):
    return {"arena": "crucible", "site": site, "side_known": True, "best_side": best_side, "outcome": outcome}


def test_within_ring_compares_the_best_side_only_against_its_own_ring():
    # ring 0 is easy and ring 1 hard; every best-side run is at ring 0, so the crude rates favour the
    # best side, but within each ring it does no better: ring 1 has no best-side runs and drops out
    ev = ([_ev(0, True, "clean")] * 6 + [_ev(0, True, "crash")] * 2
          + [_ev(0, False, "clean")] * 6 + [_ev(0, False, "crash")] * 2
          + [_ev(1, False, "crash")] * 20)
    yes_n, yes, no_n, no = gn.realised(ev, "best_side", among="side_known")
    assert yes > no
    obs, exp, z, odds = gn.within_ring(ev)
    assert obs == pytest.approx(exp) and z == pytest.approx(0.0) and odds == pytest.approx(1.0)


def test_calibration_bins_the_held_out_score():
    ev = [{"held_out_score": 0.1, "outcome": "crash"}, {"held_out_score": 0.6, "outcome": "clean"},
          {"held_out_score": 0.6, "outcome": "killed"}]
    rows = {(lo, hi): (n, rate) for lo, hi, n, rate in gn.calibration(ev)}
    assert rows[(0.0, 0.25)] == (1, 0.0)
    assert rows[(0.55, 1.01)] == (2, 0.5)
