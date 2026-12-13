"""Party-invite accept/decline policy (`accept_invite`).

The trap this guards: ACCEPT and REJECT are two buttons in the *same* dialog and
the INVITED crop sits on ACCEPT, so "don't accept" is not "don't click" — an
undismissed invite dialog covers the lobby and strands the FSM.
"""

import logging
import pathlib
import subprocess
import sys

import cv2
import numpy as np
import pytest
import yaml

from wingman.config_schema import validate_config
from wingman.main import _invite_click_target, _save_invite_screenshot

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_CROPS = {"INVITED": object(), "REJECT": object(), "PLAY": object()}


def test_declining_clicks_reject():
    assert _invite_click_target(False, _CROPS) == "REJECT"


def test_accepting_clicks_the_invited_crop():
    """The INVITED crop is the ACCEPT button, which is why accepting reuses it."""
    assert _invite_click_target(True, _CROPS) == "INVITED"


@pytest.mark.parametrize("accept, missing", [(False, "REJECT"), (True, "INVITED")])
def test_missing_crop_yields_no_click_rather_than_the_other_button(accept, missing):
    """Falling back to the opposite button would silently invert the operator's
    decision — a worse failure than leaving the dialog up."""
    crops = {k: v for k, v in _CROPS.items() if k != missing}
    assert _invite_click_target(accept, crops) is None


def test_decline_never_resolves_to_the_accept_button():
    """Belt and braces on the direction that actually matters: with REJECT
    absent, declining must not degrade into accepting."""
    for crops in ({}, {"INVITED": object()}, {"PLAY": object()}):
        assert _invite_click_target(False, crops) != "INVITED"


# ---------------------------------------------------------------------------
# Screenshot of the squad an accepted invite joined
# ---------------------------------------------------------------------------

_LOG = logging.getLogger("test_invite_policy")


def test_accepted_invite_screenshot_lands_in_the_invite_folder(tmp_path):
    frame = np.full((40, 60, 3), 128, dtype=np.uint8)
    path = _save_invite_screenshot(frame, _LOG, directory=tmp_path / "invite")
    assert path is not None and path.parent == tmp_path / "invite"
    assert path.name.startswith("invite_") and path.suffix == ".png"
    assert cv2.imread(str(path)).shape == frame.shape


def test_a_failed_screenshot_never_raises(tmp_path):
    """It runs on the thread that readies up after ACCEPT; raising would skip READY."""
    assert _save_invite_screenshot(None, _LOG, directory=tmp_path / "invite") is None


# ---------------------------------------------------------------------------
# Shipped configuration
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def shipped_cfg():
    return yaml.safe_load((_ROOT / "wingman" / "config.yaml").read_text(encoding="utf-8"))


def test_shipped_config_declines_by_default(shipped_cfg):
    assert shipped_cfg["accept_invite"] is False


def test_reject_crop_is_calibrated(shipped_cfg):
    """Declining is the default, so the crop it needs must actually exist —
    otherwise every invite takes the no-click branch."""
    reject = shipped_cfg["crops"]["REJECT"]
    (x1, y1), (x2, y2) = reject["coords"]
    assert 0.0 <= x1 < x2 <= 1.0
    assert 0.0 <= y1 < y2 <= 1.0


def test_accept_invite_is_declared_in_the_schema(shipped_cfg):
    """A key main.py reads must be in the schema or setting it fails startup."""
    cfg = dict(shipped_cfg, accept_invite=True)
    assert validate_config(cfg) == []
    assert any("accept_invite" in e for e in validate_config(dict(shipped_cfg, accept_invite="yes")))


def test_make_invite_toggles_the_local_overlay_and_never_the_tracked_config(tmp_path):
    """CR-018-16: toggling used to rewrite the tracked config, which turned this
    suite red the first time the operator used it (CR-018-11)."""
    config_path = tmp_path / "config.yaml"
    shipped = "accept_invite: false # policy\nother: unchanged\n"
    config_path.write_text(shipped, encoding="utf-8")
    local = tmp_path / "config.local.yaml"

    command = [sys.executable, str(_ROOT / "scripts" / "toggle-invite.py"), "--config", str(config_path)]
    accepted = subprocess.run(command, check=True, capture_output=True, text=True)
    assert accepted.stdout.strip() == "Party invites: ACCEPT"
    assert yaml.safe_load(local.read_text(encoding="utf-8")) == {"accept_invite": True}

    rejected = subprocess.run(command, check=True, capture_output=True, text=True)
    assert rejected.stdout.strip() == "Party invites: REJECT"
    # Back at the shipped value, the override is gone rather than duplicated.
    assert not yaml.safe_load(local.read_text(encoding="utf-8"))

    assert config_path.read_text(encoding="utf-8") == shipped


def test_the_toggle_keeps_other_local_settings(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text("accept_invite: false\n", encoding="utf-8")
    (tmp_path / "config.local.yaml").write_text("loop_interval_sec: 2.0\n", encoding="utf-8")
    command = [sys.executable, str(_ROOT / "scripts" / "toggle-invite.py"), "--config", str(config_path)]
    subprocess.run(command, check=True, capture_output=True, text=True)
    assert yaml.safe_load((tmp_path / "config.local.yaml").read_text(encoding="utf-8")) == {
        "loop_interval_sec": 2.0, "accept_invite": True}


# ---------------------------------------------------------------------------
# A click that did not take (2026-12-10 07:11:45)
# ---------------------------------------------------------------------------

from wingman.main import INVITE_RECLICK_S, _POPUP_COOLDOWN_S, _invite_still_up  # noqa: E402


def test_a_dialog_still_up_after_accept_is_not_reported_accepted(caplog):
    with caplog.at_level("INFO", logger=_LOG.name):
        assert _invite_still_up(True, _LOG) is True
    assert "ACCEPT did not take" in caplog.text
    assert "accepted" not in caplog.text


def test_a_closed_dialog_carries_on_to_ready():
    assert _invite_still_up(False, _LOG) is False


def test_a_failed_read_carries_on_as_before(caplog):
    """No evidence either way: the accept must not be stranded by a failed read."""
    with caplog.at_level("INFO", logger=_LOG.name):
        assert _invite_still_up(None, _LOG) is False
    assert "could not read" in caplog.text


def test_the_invite_is_clicked_again_well_inside_the_30s_popup_cooldown():
    """34 s passed between the 07:11:45 click that missed and the one that took."""
    assert _POPUP_COOLDOWN_S["INVITED"] == INVITE_RECLICK_S
    assert INVITE_RECLICK_S < 30.0


def test_the_reclick_waits_out_a_stale_frame_of_the_closed_dialog():
    """The quick-scan reads frames up to 3 s old and the dialog closes within
    1.5 s of a click that takes: a sooner re-click could hit the lobby behind a
    dialog that already closed."""
    assert INVITE_RECLICK_S >= 3.0 + 1.5


def test_main_checks_the_dialog_closed_before_saving_or_readying():
    src = (_ROOT / "wingman" / "main.py").read_text(encoding="utf-8")
    body = src[src.index("def _click_ready_after_invite"):]
    check = body.index("_invite_still_up(analyzer.invite_dialog_shown(new_frame)")
    assert check < body.index("_save_invite_screenshot(new_frame")
    assert check < body.index("scan_region_for_play_button(new_frame)")


def test_main_gives_the_invite_its_own_cooldown():
    src = (_ROOT / "wingman" / "main.py").read_text(encoding="utf-8")
    handler = src[src.index("def _handle_lobby_popup"):]
    handler = handler[:handler.index("ctrl.record_popup_click(popup)")]
    assert "_POPUP_COOLDOWN_S.get(popup)" in handler
    assert "cooldown=cooldown_s" in handler
