"""ADR 230: scripts/fast-pullout-lead.py scores the fast check against the live trigger."""

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _script():
    spec = importlib.util.spec_from_file_location("fast_pullout_lead",
                                                  REPO / "scripts" / "fast-pullout-lead.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_LOG = """\
2026-12-11 01:00:00,000 [INFO] FASTPULLOUT: on — the pull-out check on every new picture, floor 600m, reaction 0.75s [SHADOW - not actuating] (ADR 230)
2026-12-11 01:00:01,000 [INFO] \x1b[96m🎮 Game state: GAME_STARTING → GAME_BATTLE\x1b[0m
2026-12-11 01:00:10,000 [INFO] FASTPULLOUT: would fire — lowest point 530m under the 600m floor (alt=800m 720KPH path -30deg vz -100m/s; 6 readings over 1.00s, the newest 0.05s old) [SHADOW - not actuating] (ADR 230)
2026-12-11 01:00:10,100 [DEBUG] FASTPULLOUT: est alt=800 spd=720 path=-30.0 vz=-100.0 lowest=530 reads=6 span=1.00 age=0.05
2026-12-11 01:00:10,300 [DEBUG] FASTPULLOUT: est alt=770 spd=720 path=-30.0 vz=-100.0 lowest=500 reads=6 span=1.00 age=0.05
2026-12-11 01:00:12,000 [WARNING] BT: PULL-OUT WOULD NOT CLEAR — lowest point 400m under the 600m floor (alt=700m 720KPH path -30deg ttg=7s) — climb forced (HLDD 001 part 2)
2026-12-11 01:00:15,000 [DEBUG] RespawnLatency: OCR edge — since_confirmed=1.0s no_digits_for=0.5s
2026-12-11 01:00:20,000 [INFO] DEATH CARD: no kill card on 5 read(s) of the respawn screen: a crash or self-inflicted
2026-12-11 01:00:40,000 [WARNING] BT: PULL-OUT WOULD NOT CLEAR — lowest point 500m under the 600m floor (alt=900m 720KPH path -30deg ttg=9s) — climb forced (HLDD 001 part 2)
2026-12-11 01:00:50,000 [DEBUG] RespawnLatency: OCR edge — since_confirmed=1.0s no_digits_for=0.0s
2026-12-11 01:00:55,000 [INFO] DEATH CARD: killed by 'x' with 'y' (the card on 3 of 4 reads)
2026-12-11 01:01:01,000 [INFO] \x1b[96m🎮 Game state: GAME_BATTLE → GAME_END_B\x1b[0m
"""


@pytest.fixture
def events(tmp_path):
    log = tmp_path / "wingman_test.log"
    log.write_text(_LOG, encoding="utf-8")
    return _script().parse_log(str(log))


def test_a_log_is_read_from_the_fast_checks_first_line(events):
    assert events.on_t is not None and events.floor_m == 600.0 and events.reaction_s == 0.75
    assert len(events.fast) == 1 and len(events.live) == 2 and len(events.ests) == 2
    assert events.rounds == 1 and events.battle_s == pytest.approx(60.0)


def test_only_a_death_without_a_kill_card_is_a_crash(events):
    mod = _script()
    crash = mod.crashes(events)
    assert len(crash) == 1
    assert crash[0] == pytest.approx(events.on_t + 14.5)      # the edge minus no_digits_for


def test_leads_and_precision(events):
    mod = _script()
    crash = mod.crashes(events)
    fast = mod.score(events.fast, crash, lookback_s=10.0, after_s=10.0)
    live = mod.score(events.live, crash, lookback_s=10.0, after_s=10.0)
    assert fast["warned"] == {0.0: 1, 1.0: 1, 2.0: 1, 4.0: 1} and fast["hits"] == 1
    assert fast["leads"] == [pytest.approx(4.5)]
    # The live trigger warned 2.5 s ahead; its second alarm preceded no crash.
    assert live["warned"] == {0.0: 1, 1.0: 1, 2.0: 1, 4.0: 0} and live["hits"] == 1
    assert live["alarms"] == 2


def test_the_sweep_rescores_the_estimate_lines(events):
    mod = _script()
    assert mod.sweep_alarms(events.ests, 600.0, 0.75) == [events.ests[0][0]]
    assert mod.sweep_alarms(events.ests, 300.0, 0.75) == []


def test_the_report_names_the_fast_check_first(events):
    mod = _script()
    text = mod.report([events], lookback_s=10.0, after_s=10.0, sweep=True)
    assert "the fast check first in 1, a median +2.0 s" in text
    assert "Fewest alarms at the live trigger's 2 s coverage" in text


def test_logs_without_the_fast_check_are_skipped(tmp_path, capsys):
    log = tmp_path / "old.log"
    log.write_text("2026-12-01 01:00:00,000 [INFO] nothing here\n", encoding="utf-8")
    assert _script().main([str(log)]) == 1
    assert "No log with the fast check on" in capsys.readouterr().out
