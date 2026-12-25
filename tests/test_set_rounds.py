"""`make rounds N` sets session_cycle.rounds in config.local.yaml, never the tracked config."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = _ROOT / "scripts" / "set-rounds.py"
_SHIPPED = "session_cycle:\n  enabled: true\n  rounds: 30  # about 3.5 h\n  wait_s: 120\n"


def _run(tmp_path, *args, shipped=_SHIPPED):
    config = tmp_path / "config.yaml"
    config.write_text(shipped, encoding="utf-8")
    result = subprocess.run([sys.executable, str(_SCRIPT), *args, "--config", str(config)],
                            capture_output=True, text=True)
    assert config.read_text(encoding="utf-8") == shipped, "the tracked config must not change"
    return result


def _overlay(tmp_path):
    return tmp_path / "config.local.yaml"


def test_a_machine_with_no_overlay_gets_one(tmp_path):
    result = _run(tmp_path, "12")
    assert result.returncode == 0 and "12 rounds" in result.stdout and "was 30" in result.stdout
    assert yaml.safe_load(_overlay(tmp_path).read_text()) == {"session_cycle": {"rounds": 12}}


def test_only_the_number_changes_and_comments_stay(tmp_path):
    before = ("# mine\naccept_invite: true\n\n# why 8\nsession_cycle:\n  # short\n"
              "  wait_s: 60\n  rounds: 8  # trial\n\n# teams\nteams:\n  enabled: true\n")
    _overlay(tmp_path).write_text(before, encoding="utf-8")
    assert _run(tmp_path, "30").returncode == 0
    assert _overlay(tmp_path).read_text() == before.replace("rounds: 8", "rounds: 30")


def test_the_key_joins_a_section_that_lacks_it(tmp_path):
    _overlay(tmp_path).write_text(
        "session_cycle:\n    wait_s: 60\nother:\n  rounds: 3\n", encoding="utf-8")
    assert _run(tmp_path, "5").returncode == 0
    assert yaml.safe_load(_overlay(tmp_path).read_text()) == {
        "session_cycle": {"rounds": 5, "wait_s": 60}, "other": {"rounds": 3}}


def test_a_layout_it_cannot_edit_is_refused_and_left_alone(tmp_path):
    before = "session_cycle: {rounds: 8}\n"
    _overlay(tmp_path).write_text(before, encoding="utf-8")
    result = _run(tmp_path, "30")
    assert result.returncode != 0 and "by hand" in result.stderr
    assert _overlay(tmp_path).read_text() == before


@pytest.mark.parametrize("bad", ["0", "abc", "2.5", ""])
def test_a_bad_count_is_refused(tmp_path, bad):
    assert _run(tmp_path, bad).returncode != 0
    assert not _overlay(tmp_path).exists()


def test_no_number_prints_the_value_in_force_and_writes_nothing(tmp_path):
    assert "30 rounds" in _run(tmp_path).stdout
    assert not _overlay(tmp_path).exists()
    _overlay(tmp_path).write_text("session_cycle:\n  rounds: 8\n", encoding="utf-8")
    assert "8 rounds" in _run(tmp_path).stdout


def test_it_says_so_when_the_cycle_is_off(tmp_path):
    out = _run(tmp_path, "5", shipped=_SHIPPED.replace("true", "false")).stdout
    assert "enabled is off" in out


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
def test_make_rounds_takes_the_number_as_a_word(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(_SHIPPED, encoding="utf-8")

    def make(*words):
        return subprocess.run(["make", *words, f"CONFIG={config}"], cwd=_ROOT,
                              capture_output=True, text=True, timeout=120)

    assert make("rounds", "7").returncode == 0
    assert yaml.safe_load(_overlay(tmp_path).read_text()) == {"session_cycle": {"rounds": 7}}
    # A second word is refused, and a word that is a target of its own does not run.
    assert make("rounds", "7", "8").returncode != 0
    refused = make("rounds", "status-of-nothing")
    assert refused.returncode != 0 and "whole number" in refused.stderr
