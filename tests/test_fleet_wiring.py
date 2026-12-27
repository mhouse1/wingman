"""Design 023: the fleet in the files a live run imports, and in `make r`.

The config keys and their defaults, the tick summary and the card in the run file, the RESOURCE
line's CPU figures, the terrain gate on data (ADR 249), and the Makefile's fleet steps.
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from wingman import fleet, machine_card, session_control
from wingman.config_schema import ConfigError, assert_valid_config, schema_default
from wingman.main import _terrain_service_config
from wingman.performance import PerformanceTracker, tick_summary
from wingman.resource_monitor import ResourceSampler

logging.disable(logging.CRITICAL)
REPO = Path(__file__).resolve().parent.parent


def _shipped() -> dict:
    return yaml.safe_load((REPO / "wingman" / "config.yaml").read_text(encoding="utf-8"))


# -- configuration ----------------------------------------------------------------------------

def test_the_shipped_config_leaves_the_fleet_off():
    """Tests, replays and clones run none of it; each host turns it on in its overlay."""
    cfg = fleet.from_config(_shipped(), hostname="anyhost")
    assert cfg.role == "off" and cfg.learns
    assert cfg.pull_hosts == ()


def test_the_defaults_live_in_the_schema():
    cfg = fleet.from_config({"fleet": {"enabled": True}}, hostname="anyhost")
    assert cfg.outbox == Path(schema_default("fleet.outbox")).expanduser()
    assert cfg.outbox_days == schema_default("fleet.outbox_days") == 14
    assert cfg.bwlimit_kbps == schema_default("fleet.pull.bwlimit_kbps") == 2000
    assert cfg.interval_min == schema_default("fleet.pull.interval_min") == 15
    assert cfg.name == "anyhost" and cfg.role == "peer"


def test_a_collector_lists_its_peers_and_their_checkouts():
    cfg = fleet.from_config({"fleet": {"enabled": True, "name": "veda", "pull": {"hosts": [
        {"name": "impulse", "address": "peer-alias", "checkout": "src/wingman"}]}}})
    assert cfg.role == "collector"
    assert cfg.host("impulse").checkout == "src/wingman"


def test_a_peer_entry_with_an_unknown_key_or_a_bad_address_is_refused():
    with pytest.raises(fleet.FleetConfigError):
        fleet.from_config({"fleet": {"pull": {"hosts": [{"name": "x", "address": "a",
                                                          "port": 22}]}}})
    with pytest.raises(fleet.FleetConfigError):
        fleet.from_config({"fleet": {"pull": {"hosts": [{"name": "x",
                                                          "address": "-oProxyCommand=x"}]}}})


def test_the_schema_refuses_a_misspelt_fleet_key():
    cfg = _shipped()
    cfg["fleet"] = {"enabled": True, "outbox_day": 3}
    with pytest.raises(ConfigError):
        assert_valid_config(cfg)


# -- the run file -----------------------------------------------------------------------------

def test_the_tick_summary_counts_the_ticks_that_overran_the_interval():
    summary = tick_summary([1.0, 1.2, 1.4, 1.6, 2.0], 1.5)
    assert summary["n"] == 5 and summary["overruns"] == 2
    assert summary["interval_s"] == 1.5 and summary["max_s"] == 2.0
    assert summary["median_s"] == 1.4
    assert tick_summary([], 1.5) is None


def test_the_run_file_carries_the_tick_and_the_card(tmp_path):
    tracker = PerformanceTracker(
        {"performance": {"round_histogram": {"enabled": True, "output_dir": str(tmp_path)}}},
        version="test")
    for seconds in (1.0, 1.7):
        tracker.record_tick(seconds, 1.5)
    tracker.set_host_context(hostname="h", tree="abc", card_hash="123",
                             **{"cpu_temp_c_end": 60.0})
    tracker._write_run_file(crops={"incoming": [0.4]}, reaction=[], rounds=1, end_ts=time.time())
    data = json.loads(next((tmp_path / "current").glob("run_*.json")).read_text())
    assert data["tick"]["n"] == 2 and data["tick"]["overruns"] == 1
    assert data["host"]["tree"] == "abc" and data["host"]["cpu_temp_c_end"] == 60.0


def test_the_resource_line_carries_the_cpu_temperature_and_frequency():
    line = ResourceSampler({"enabled": True, "interval_s": 0.0}).maybe_sample()
    assert re.search(r" cpu_temp_c=\S+ cpu_mhz=\S+$", line), line


def test_main_logs_the_cards_hash_and_never_the_card():
    """Log lines get quoted into tracked documents; the card describes the operator's machine."""
    src = (REPO / "wingman" / "main.py").read_text(encoding="utf-8")
    logged = [line.strip() for line in src.splitlines()
              if "logger." in line and "machine_card" in line]
    assert logged == ["logger.info(machine_card.log_line(card))"]


def test_every_tick_reaches_the_tracker_with_a_control_socket_or_without_one():
    """Design 023's tick timing. The main loop hands it over through Design 024's session control."""
    src = (REPO / "wingman" / "main.py").read_text(encoding="utf-8")
    assert "control.record_tick(tracker, elapsed, loop_interval_sec)" in src
    live = session_control.SessionControl(
        {}, finish=lambda: None, carry_on=lambda: None, stop_now=lambda: None)
    for control in (live, session_control.NoSessionControl()):
        ticks = []
        tracker = SimpleNamespace(record_tick=lambda *a, ticks=ticks: ticks.append(a))
        control.record_tick(tracker, 0.4, 1.5)
        assert ticks == [(0.4, 1.5)]


# -- the terrain gate on data (ADR 249) -------------------------------------------------------

def test_the_terrain_service_runs_wherever_its_map_data_is(tmp_path):
    (tmp_path / "maps").mkdir()
    (tmp_path / "maps" / "m.png").write_bytes(b"png")
    (tmp_path / "maps" / "h.npz").write_bytes(b"npz")
    shipped = {"enabled": True, "trial_share": 0.5,
               "maps": {"CANYON": {"minimap": "maps/m.png", "height": "maps/h.npz"}}}
    assert _terrain_service_config(shipped, tmp_path) == shipped
    (tmp_path / "maps" / "h.npz").unlink()
    assert _terrain_service_config(shipped, tmp_path) == dict(shipped, enabled=False)
    assert _terrain_service_config({"enabled": True}, tmp_path)["enabled"] is False


def test_the_card_names_the_maps_whose_data_is_on_disk(tmp_path):
    (tmp_path / "a.png").write_bytes(b"x")
    (tmp_path / "a.npz").write_bytes(b"x")
    cfg = {"terrain_service": {"maps": {
        "HAVE": {"minimap": "a.png", "height": "a.npz"},
        "MISSING": {"minimap": "a.png", "height": "b.npz"}}}}
    assert machine_card.terrain_maps(cfg, tmp_path) == ["HAVE"]


# -- make r and the fleet targets -------------------------------------------------------------

def _recipe(target: str) -> str:
    text = (REPO / "Makefile").read_text(encoding="utf-8")
    body = text.split(f"\n{target}:", 1)[1]
    return body.split("\n\n", 1)[0]


def test_make_r_runs_the_fleet_steps_around_each_wingman_launch():
    recipe = _recipe("r")
    start = recipe.index("scripts/fleet.py session-start || true;")
    game = recipe.index("$(CYCLE_MAKE) --no-print-directory $(GAME_LAUNCH_DEPS)")     # ADR 273
    launch = recipe.index("-m wingman.main")
    status = recipe.index("status=$$?;", launch)
    end = recipe.index("scripts/fleet.py session-end --status $$status || true;")
    ingest = recipe.index("scripts/round-scores.py after-session")
    assert start < game < launch < status < end < ingest     # the pull lands before the ingest
    assert "$(MAKE)" not in recipe                     # make -n must not start wingman


@pytest.mark.parametrize("target", ["trial-shares", "airspace-build"])
def test_the_learning_steps_skip_on_a_fleet_peer(target):
    recipe = _recipe(target)
    assert "scripts/fleet.py learns" in recipe and "skipped on a fleet peer" in recipe


@pytest.mark.parametrize("target", ["fleet-pull", "fleet-deploy", "install-fleet-timer"])
def test_the_collectors_targets_refuse_other_hosts(target):
    text = (REPO / "Makefile").read_text(encoding="utf-8")
    assert re.search(rf"^{target}: require-veda$", text, re.M)


def test_the_pulled_files_stay_out_of_git():
    assert "fleet/" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
