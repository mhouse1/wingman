"""ADR 084: real-OCR verification of the stall-recovery crops.

Guards calibration drift. The gate logic in tests/test_stall_recovery.py decides
WHEN to act; this decides whether the crop can see the screen at all. A crop
that stops matching fails silently in production — the stall simply never
recovers — so it needs a test that runs OCR for real.

Marked @pytest.mark.slow so it is excluded from the default `make test` run.

Usage: uv run pytest tests/test_stall_crops_ocr.py -m slow -v
"""

from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

from wingman.analyzer import _process_crop_region
from constants import CONFIG_PATH

pytestmark = pytest.mark.slow

SCREENSHOT_DIR = Path("test_screenshots")

# (crop name, screenshot, the exact string OCR is expected to yield)
STALL_CASES = [
    ("STALL_AIRCRAFT",        "STALL_AIRCRAFT.png",        "AIRCRAFT"),
    ("STALL_EXIT_TO_DESKTOP", "STALL_EXIT_TO_DESKTOP.png", "CANCEL"),
    ("STALL_MULTI_PLAYER",    "STALL_MULTI_PLAYER.png",    "X"),
    ("STALL_RETRY",           "STALL_RETRY.png",           "RETRY"),
    # ADR 093: the PROFILE overlay that livelocked a session for 110 minutes.
    ("STALL_PROFILE",         "STALL_PROFILE.png",         "PROFILE"),
    # Anomaly 004: parts-distribution overlay opened on a normal round-end.
    ("STALL_PARTS_CONFIRM",   "STALL_PARTS_CONFIRM.png",   "CONFIRM"),
    # Anomaly 004: the same overlay's title, on the operator's frame of
    # 2026-11-10 (the second jet, then CONFIRM).
    ("STALL_PARTS_SELECT",    "STALL_PARTS_SELECT.png",    "RECEIVEPARTS"),
    # Anomaly 005: reward-crate screen at session start, same parts flow.
    ("STALL_PARTS_CRATE",     "STALL_PARTS_CRATE.png",     "PARTS"),
    # ADR 196 D7: the same crate with a "+300 SILVER" card (2026-11-19 05:14).
    ("STALL_PARTS_CRATE",     "STALL_PARTS_CRATE_SILVER.png", "SILVER"),
    # The same crate with a "+1 IDEAL MANEUVERING TOKEN" card, after a CHOOSE
    # REWARDS pick (2026-12-04 18:00, the stuck frame of 18:04:32).
    ("STALL_PARTS_CRATE",     "STALL_PARTS_CRATE_TOKEN.png", "IDEALMANEUVER"),
    # And a "+225 TOKEN DOUBLERS" card (2026-12-04 18:35, the stuck frame of 18:39:55).
    ("STALL_PARTS_CRATE",     "STALL_PARTS_CRATE_DOUBLERS.png", "+225TOKEN"),
    # And a jet-parts card, the jet's name over "READY TO UPGRADE! +75" (2026-12-10
    # 09:00, acct1, the stuck frame of 09:09:19): the crop runs down to that line.
    ("STALL_PARTS_CRATE",     "STALL_PARTS_CRATE_UPGRADE.png", "UPGRADE"),
    # ADR 196 D9: the daily-reward window's COLLECT row (2026-11-20 02:44).
    ("EVENT_COLLECT",         "EVENT_COLLECT.png",         "COLLECT"),
    # Anomaly 006: the CHOOSE REWARDS overlay. The reference frame is a
    # half-resolution capture (2026-10-02) scaled back up to 1920x1200.
    ("STALL_CHOOSE_REWARDS",  "STALL_CHOOSE_REWARDS.png",  "CHOOSEREWARDS"),
    # Squad-leave confirmation, scanned only after the STALL_MULTI_PLAYER
    # red-X click (2026-09-10: some squads confirm with a second dialog).
    ("LEAVE",                 "LEAVE.png",                 "LEAVE"),
    # The INVITE PLAYERS screen a blind end-of-round click opened (2026-10-11).
    ("STALL_INVITE_PLAYERS",  "STALL_INVITE_PLAYERS.png",  "INVITEPLAYERS"),
    # The SELECT GAME MODE screen REVEAL_ALL's blind second click opened
    # from the lobby's mode tile (2026-12-04 15:57, the operator's 'v' frame).
    ("STALL_SELECT_GAME_MODE", "STALL_SELECT_GAME_MODE.png", "SELECTGAMEMODE"),
    # ADR 093 rev 2026-12-01: the game's "Update Required" dialog after server
    # maintenance. Half-resolution capture scaled up to 1920x1200, with the
    # Starform ID and client line blanked.
    ("STALL_UPDATE_REQUIRED", "STALL_UPDATE_REQUIRED.png", "UPDATEREQUIRED"),
    # ADR 093 rev 2026-12-04: the in-lobby "NEW UPDATES AVAILABLE! ... RELOAD NOW"
    # prompt, the stuck frame of 2026-12-04 16:52:47 (the lobby behind it is blurred).
    ("STALL_UPDATE_RELOAD",   "STALL_UPDATE_RELOAD.png",   "NEWUPDATESAVAILABLE"),
]


def _config():
    with CONFIG_PATH.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _load(name):
    path = SCREENSHOT_DIR / name
    if not path.exists():
        pytest.skip(f"{path} not present")
    img = cv2.imread(str(path))
    if img is None:
        pytest.skip(f"{path} unreadable")
    if not np.any(img):
        pytest.skip(f"{path} is an all-black placeholder")
    return img


def _coords(cfg, crop):
    c = cfg["crops"][crop]["coords"]
    return (c[0][0], c[0][1], c[1][0], c[1][1])


@pytest.mark.parametrize("crop,screenshot,expected", STALL_CASES)
def test_stall_crop_detects_its_marker(crop, screenshot, expected):
    cfg = _config()
    tokens = cfg["crops"][crop].get("text") or []
    assert tokens, f"{crop} has no text matchers — coords alone never match"
    detected, _, text = _process_crop_region(_load(screenshot), _coords(cfg, crop), tokens)
    assert detected, f"{crop} failed to detect on {screenshot} (OCR read {text!r})"
    assert expected in (text or ""), f"{crop} read {text!r}, expected to contain {expected!r}"


@pytest.mark.parametrize("crop,screenshot,_expected", STALL_CASES)
def test_stall_crop_does_not_fire_on_a_clean_lobby(crop, screenshot, _expected):
    """A crop that matches the ordinary lobby would act during healthy play.

    The gate should prevent that anyway, but a crop this loose is worth pinning
    independently — STALL_MULTI_PLAYER matches the single character 'X'. Verified
    2026-08-20: the red squad-exit X is absent from ordinary lobby frames, so
    this crop does discriminate rather than relying on the gate alone.
    """
    cfg = _config()
    lobby = SCREENSHOT_DIR / "NEW_FLIGHT_PASS.png"   # a normal lobby frame
    if not lobby.exists():
        pytest.skip("no lobby reference screenshot")
    img = cv2.imread(str(lobby))
    if img is None or not np.any(img):
        pytest.skip("lobby reference unusable")
    detected, _, text = _process_crop_region(
        img, _coords(cfg, crop), cfg["crops"][crop].get("text") or [])
    assert not detected, f"{crop} fired on an ordinary lobby frame (read {text!r})"
