"""Research 017 step 1: the game's own frame rate for each match.

MetalStorm saves its last match's average frame rate, bad frames and ping in
the prefix's registry; wingman logs them as ``GAME STATS:`` so the frame-rate
pass mark (a vision model sharing the Intel chip must leave the game at 50 FPS
or more) is measured a match at a time, from the game's own figures.
"""

import logging
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from wingman.game_stats import (PREFIX_ENV, GameStatsWatcher, LastMatchStats, match_logged,
                                note_match, parse_last_match_stats)

# Account 1's lines on 2026-10-19 after the last Su-30 match, copied from its
# user.reg: the real key names and hash suffixes, and Wine's hex(4) doubles
# continued over two lines. The Google Analytics section is a decoy holding a
# key of the same name, which must not be read.
REAL = r'''WINE REGISTRY Version 2
;; All keys relative to REGISTRY\\User\\S-1-5-21-0-0-1000-1000

#arch=win64

[Software\\Google\\GoogleAnalytics\\google.pcc.games.test.starforminc.metalstorm] 1790329374
#time=1dcba78c213cbe8
"air-combat-settings--default_lastMatchAvFps_h2984942035"=hex(4):00,00,00,00,00,00,00,00

[Software\\Starform\\Metalstorm] 1792431165
#time=1dd5fefda287130
"air-combat-hangar-default_desktopHangarSortMethod_h807392999"=hex:54,72,6f,70,\
  68,69,65,73,00
"air-combat-settings--default_lastMatchAvFps_h2984942035"=hex(4):00,00,00,a0,\
  21,b6,4b,40
"air-combat-settings--default_lastMatchAvgPing_h3649036353"=hex(4):00,00,00,00,\
  00,00,30,40
"air-combat-settings--default_lastMatchPercentBadFrames_h393952115"=hex(4):00,\
  00,00,a0,0a,ec,84,3f
"air-combat-settings--default_musicVolume_h1560083537"=hex(4):00,00,00,00,00,\
  00,00,00

[Software\\Wine] 1774238072
'''
# The main prefix's average on the same day: 60.01 FPS.
SIXTY = "hex(4):00,00,00,e0,\\\n  38,01,4e,40"


def _next_match(text: str) -> str:
    return text.replace("hex(4):00,00,00,a0,\\\n  21,b6,4b,40", SIXTY)


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _write(path: Path, text: str, mtime: float) -> None:
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))


def test_reads_the_three_figures_from_the_real_format():
    stats = parse_last_match_stats(REAL)
    assert stats == LastMatchStats(pytest.approx(55.42, abs=0.01),
                                   pytest.approx(0.0102, abs=0.0001), 16.0)


def test_only_the_metalstorm_section_counts():
    decoy_only = REAL.split("[Software\\\\Starform\\\\Metalstorm]")[0]
    assert parse_last_match_stats(decoy_only) is None


def test_a_missing_figure_reads_as_none():
    no_ping = REAL.replace('"air-combat-settings--default_lastMatchAvgPing_h3649036353"',
                           '"something-else"')
    assert parse_last_match_stats(no_ping) is None


def test_each_match_is_logged_once_and_the_first_reading_is_the_last_session(tmp_path, caplog):
    reg = tmp_path / "user.reg"
    _write(reg, REAL, 1.0)
    clock = _Clock()
    watcher = GameStatsWatcher(str(tmp_path), interval_s=15.0, clock=clock)
    with caplog.at_level(logging.INFO, logger="wingman.game_stats"):
        assert watcher.maybe_poll().avg_fps == pytest.approx(55.42, abs=0.01)
        _write(reg, _next_match(REAL), 2.0)
        assert watcher.maybe_poll() is None            # not due yet
        clock.t += 15.0
        assert watcher.maybe_poll().avg_fps == pytest.approx(60.01, abs=0.01)
        _write(reg, _next_match(REAL), 3.0)            # re-saved, same figures
        clock.t += 15.0
        assert watcher.maybe_poll() is None
    lines = [r.getMessage() for r in caplog.records if "GAME STATS" in r.getMessage()]
    assert len(lines) == 2
    assert "before this session avg_fps=55.4" in lines[0]
    assert "last match avg_fps=60.0" in lines[1]


@pytest.mark.parametrize("before", [REAL, "WINE REGISTRY Version 2\n"], ids=["used", "new"])
def test_only_a_match_of_this_session_reaches_the_round_record(before, tmp_path, monkeypatch,
                                                               caplog):
    """The first reading is the session before's. In a new prefix there is none, and the first
    match's figures are this session's."""
    monkeypatch.setattr("wingman.game_stats.time.time", lambda: 5000.0)
    reg, clock, got = tmp_path / "user.reg", _Clock(), []
    _write(reg, before, 1.0)
    watcher = GameStatsWatcher(str(tmp_path), clock=clock,
                               on_match=lambda stats, at: got.append((round(stats.avg_fps), at)))
    watcher.maybe_poll()
    assert got == []
    _write(reg, _next_match(REAL), 2.0)
    clock.t += 60.0
    with caplog.at_level(logging.INFO, logger="wingman.game_stats"):
        watcher.maybe_poll()
    assert got == [(60, 5000.0)]
    logged = match_logged("2026-12-27 01:00:00,000 [INFO] " + caplog.messages[-1])
    assert logged == LastMatchStats(60.0, 0.0102, 16.0)
    assert match_logged("GAME STATS: before this session avg_fps=1.0 bad_frames=0.1 ping_ms=9") is None


@pytest.mark.parametrize("at, index", [
    (1290.0, 0),        # 10 s before wingman saw the round end: a third of the readings
    (1325.0, 0),        # 25 s after it
    (1360.0, 0),        # and in the next round's first minute
    (1450.0, 1),        # the round being flown
    (1030.0, None),     # no round had been flown yet
])
def test_a_matchs_figures_go_on_its_own_round(at, index):
    rounds = [{"start_ts": 1000.0, "duration_s": 300.0}, {"start_ts": 1340.0, "duration_s": None}]
    note_match(LastMatchStats(41.26, 0.05951, 33.7), at, rounds)
    assert [i for i, r in enumerate(rounds) if "game" in r] == ([] if index is None else [index])
    if index is not None:
        assert rounds[index]["game"] == {"avg_fps": 41.3, "bad_frames": 0.0595, "ping_ms": 34}


def test_a_match_near_no_round_goes_nowhere_and_a_round_keeps_its_first_figures():
    rounds = [{"start_ts": 1000.0, "duration_s": 300.0}]
    note_match(LastMatchStats(50.0, 0.0, 20.0), 1900.0, rounds)     # the operator's own match
    assert "game" not in rounds[0]
    note_match(LastMatchStats(40.0, 0.0, 20.0), 1310.0, rounds)
    note_match(LastMatchStats(50.0, 0.0, 20.0), 1340.0, rounds)
    assert rounds[0]["game"]["avg_fps"] == 40.0


def test_a_live_session_records_them():
    main = Path(__file__).resolve().parent.parent / "wingman" / "main.py"
    assert "GameStatsWatcher.from_env(stats_tracker.record_game_stats)" in main.read_text("utf-8")


def test_an_unchanged_file_is_not_parsed_again(tmp_path, monkeypatch):
    reg = tmp_path / "user.reg"
    _write(reg, REAL, 1.0)
    clock = _Clock()
    watcher = GameStatsWatcher(str(tmp_path), clock=clock)
    watcher.maybe_poll()
    calls = []
    monkeypatch.setattr("wingman.game_stats.parse_last_match_stats",
                        lambda text: calls.append(1))
    clock.t += 60.0
    assert watcher.maybe_poll() is None
    assert calls == []


def test_no_prefix_means_off(monkeypatch):
    monkeypatch.delenv(PREFIX_ENV, raising=False)
    watcher = GameStatsWatcher.from_env()
    assert not watcher.enabled
    assert watcher.maybe_poll() is None


def test_an_unreadable_prefix_warns_once_and_never_raises(tmp_path, caplog):
    clock = _Clock()
    watcher = GameStatsWatcher(str(tmp_path / "missing"), clock=clock)
    with caplog.at_level(logging.WARNING, logger="wingman.game_stats"):
        assert watcher.maybe_poll() is None
        clock.t += 60.0
        assert watcher.maybe_poll() is None
    assert sum("cannot read" in r.getMessage() for r in caplog.records) == 1


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
@pytest.mark.parametrize("target, prefix, tag", [
    ("r", "Metalstorm-acct1", "acct1"),
    ("r1", "Metalstorm", None),
    ("r2", "Metalstorm-acct2", "acct2"),
    ("r3", "Metalstorm-acct3", "acct3"),
    ("r4", "Metalstorm-acct4", "acct4")])
def test_the_run_targets_tell_wingman_the_accounts_prefix(target, prefix, tag):
    """A target's WINE_PREFIX is target-specific; it has to reach r's recipe, the
    one that logs to wingman.log. The tag and the prefix belong together: the
    dashboard names a session's pilot from its tag (Makefile, 2026-10-31)."""
    root = Path(__file__).resolve().parent.parent
    out = subprocess.run(["make", "-n", target, "GAME_LAUNCH_DEPS="], cwd=root,
                         capture_output=True, text=True, timeout=60).stdout
    run = [line for line in out.splitlines() if "-m wingman.main" in line]
    assert len(run) == 1, out
    assert "--log-file wingman.log" in run[0]
    assert 'WINGMAN_WINE_PREFIX="' in run[0]
    assert Path(run[0].split('WINGMAN_WINE_PREFIX="')[1].split('"')[0]).name == prefix
    # r2 to r4 add their tag after r's own, and the last one wins in the shell.
    tags = [word.split("=")[1] for word in run[0].split() if word.startswith("WINGMAN_ACCOUNT=")]
    assert (tags[-1] if tags else None) == tag


ACCT1_REG = Path.home() / "Games/Heroic/Prefixes/Metalstorm-acct1/user.reg"


@pytest.mark.skipif(not ACCT1_REG.exists(), reason="no account 1 prefix on this machine")
def test_the_live_account_prefix_parses():
    """The whole real file, chat and all, not only the copied lines above."""
    stats = parse_last_match_stats(ACCT1_REG.read_text(encoding="utf-8", errors="replace"))
    if stats is None:
        pytest.skip("account 1 has no match figures yet")
    assert 5.0 < stats.avg_fps < 500.0
    assert 0.0 <= stats.ping_ms < 2000.0
