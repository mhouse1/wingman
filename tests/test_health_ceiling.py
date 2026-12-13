"""ADR 233 (Code Review 009 R2): a restore the raw reads agree on passes the health ceiling.

ADR 030's ceiling is the most of the last ten accepted readings, so it falls as
health drains and stays down. A restore then lands far above it. In 98 sessions
(2026-12-03 to 12-11) every read of a restored value was rejected until the next
reset: 26 runs of 3 or more, 808 s in all, the longest 107 s (Anomaly 023). One was
a respawn the respawn screen detector missed: 298 rejected for 87 s against a
ceiling of 148, with the aircraft flying and wingman reading it dead
(2026-12-06 02:21:56).
"""

import copy
from collections import deque

import pytest
import yaml

from constants import CONFIG_PATH
from wingman.analyzer import (GameState, GameStateAnalyzer, HEALTH_SPIKE_FACTOR,
                              HEALTH_WINDOW_SIZE, _apply_health_ceiling_filter)


def _filter(value, window, ceiling, last, raw=None):
    return _apply_health_ceiling_filter(value, window, ceiling, HEALTH_WINDOW_SIZE,
                                        HEALTH_SPIKE_FACTOR, last, raw)


def _raw(*reads):
    return deque(reads, maxlen=3)


def test_a_one_off_spike_is_still_rejected():
    window = deque([148] * 10, maxlen=10)
    assert _filter(298, window, 148, 148, _raw(148, 148, 298)) == (148, 148)
    assert list(window) == [148] * 10


def test_a_restore_every_raw_read_agrees_on_is_accepted():
    window = deque([148] * 10, maxlen=10)
    assert _filter(298, window, 148, 148, _raw(298, 298, 298)) == (298, 298)
    assert list(window) == [298]
    assert _filter(150, window, 298, 298, _raw(298, 298, 150)) == (150, 298)


def test_a_raw_window_not_yet_full_does_not_vouch():
    """After a respawn reset the raw window refills from empty."""
    window = deque([148] * 10, maxlen=10)
    assert _filter(298, window, 148, 148, _raw(298, 298)) == (148, 148)


def test_without_the_raw_window_the_old_rule_holds():
    window = deque([148] * 10, maxlen=10)
    assert _filter(298, window, 148, 148) == (148, 148)


@pytest.fixture
def analyzer():
    with CONFIG_PATH.open("r", encoding="utf-8") as fh:
        cfg = copy.deepcopy(yaml.safe_load(fh))
    cfg.setdefault("respawn_detection", {})["mode"] = "shadow"
    a = GameStateAnalyzer(cfg)
    a.state = GameState.GAME_BATTLE.name
    try:
        yield a
    finally:
        a.cleanup()


def _feed(a, *values):
    for v in values:
        a._process_health_reading(v)


def _drained_to_148(a):
    _feed(a, *[298] * 11)                  # the ceiling sets at 298
    _feed(a, *[148] * 12)                  # ten accepted 148s: the ceiling falls to 148
    assert a.get_health() == 148
    assert a._health_ceiling == 148


def test_a_health_restore_mid_life_is_read_on_its_third_read(analyzer):
    _drained_to_148(analyzer)
    _feed(analyzer, 298, 298)              # unconfirmed, then rejected over 148 x 1.5
    assert analyzer.get_health() == 148
    _feed(analyzer, 298)                   # the raw window agrees: a restore
    assert analyzer.get_health() == 298
    assert analyzer._health_ceiling == 298


def test_a_respawn_the_screen_detector_missed_comes_back_alive(analyzer):
    """The 2026-12-06 02:21 case: died with the ceiling at 148, respawned at 298."""
    _drained_to_148(analyzer)
    _feed(analyzer, 12, 12, 0, 0, 0)
    assert analyzer.get_health() == 0
    assert not analyzer.game_battle_alive
    _feed(analyzer, 298, 298, 298)
    assert analyzer.get_health() == 298
    assert analyzer.game_battle_alive
