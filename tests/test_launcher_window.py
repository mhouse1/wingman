"""The launcher's real window (Design 024), its buttons pressed on the test display.

On 2026-12-25 the session report opened in a dialog 250 px wide, scrolled to its end and all
selected. The same review found a Terminal button that could not work and a log window without a
title bar. No test had opened the window.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

DRIVE = Path(__file__).with_name("launcher_window_drive.py")


@pytest.fixture(scope="module")
def steps(tmp_path_factory):
    """What each step showed. The window gets no session bus: the operator's own launcher answers
    to the same name there, and a portal started for the test would take their portal's folder."""
    if not os.environ.get("DISPLAY"):
        pytest.skip("no X display")
    runtime = tmp_path_factory.mktemp("run")
    runtime.chmod(0o700)
    env = {**os.environ, "GDK_BACKEND": "x11", "XDG_RUNTIME_DIR": str(runtime),
           "XDG_CONFIG_HOME": str(runtime), "DBUS_SESSION_BUS_ADDRESS": "disabled:",
           "GSETTINGS_BACKEND": "memory", "GTK_A11Y": "none", "GDK_DEBUG": "no-portals"}
    env.pop("WAYLAND_DISPLAY", None)
    has_gtk = subprocess.run([sys.executable, "-c", (
        "import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1'); "
        "from gi.repository import Adw, Gtk; raise SystemExit(not Gtk.init_check())")],
        env=env, capture_output=True, timeout=30)
    if has_gtk.returncode:
        pytest.skip("GTK 4 and libadwaita are not here")
    proc = subprocess.run([sys.executable, str(DRIVE)], env=env, capture_output=True, text=True,
                          timeout=60, cwd=DRIVE.parent.parent)
    assert not re.search("Traceback|launcher_theme:|exceeds", proc.stderr), proc.stderr
    return {found["step"]: found for found in map(json.loads, proc.stdout.splitlines())}


def test_the_whole_window_is_in_view_and_its_buttons_keep_their_places(steps):
    """A session that started, ended or failed used to move every button below it."""
    window = steps["the window"]
    assert window["needs"] <= window["has"]
    assert window["idle"] and window["before"] == window["after"] and window["before"][0]
    assert window["missing icons"] == []


@pytest.mark.parametrize("button, colour", [
    ("Finish round", ["finish"]), ("Start", ["go"]), ("Stop now", ["stop"]), ("Log", ["quiet"]),
    ("R3", ["pilot", "r3"]), ("R4", ["flying", "pilot", "r4"]), ("Live log", ["tool", "watch"]),
    ("Screenshot", ["pictures", "tool"]), ("Preflight", ["checks", "tool"]),
    ("Dashboard", ["reports", "tool"]), ("Rounds", ["settings", "tool"])])
def test_a_button_has_the_colour_of_what_it_is(steps, button, colour):
    assert set(colour) <= set(steps["the window"]["colours"][button])


def test_a_setting_shows_how_it_stands_and_follows_a_press(steps):
    """Operator, 2026-12-26: "the settings button should also display the current state so we dont
    have to click it to see the status"."""
    before, after, impulse, veda = steps["settings"]["shown"]
    assert set(impulse.values()) == {"?"} and veda == after
    assert before == {"rounds": "30", "invite": "On", "hud": "Off"}
    assert after == {**before, "invite": "Off"} and steps["settings"]["same button"]
    assert steps["settings"]["hint"].startswith("Party invites are rejected. Press to accept them")


def test_each_machine_shows_how_far_its_code_is_from_the_code_here(steps):
    """Operator, 2026-12-26: "show which version of wingman is on the systems", then "it might be
    having the same version but different commits ahead or behind"."""
    told = steps["versions"]
    assert told["shown"] == [["952df88 + 1 file", "same"], ["2 commits behind", "behind"]]
    assert told["row"].endswith("Battle · older code")
    veda, impulse = told["hints"]
    assert veda.startswith("veda is flying\nveda: commit 952df88")
    assert "    aim & <fire>\n    gun\n" in impulse        # a toggle reads its hint as markup


def test_a_start_here_asks_every_machine_for_its_code_again(steps):
    """It sends each of them this code (fleet.py session-start), so what they show has changed."""
    assert steps["a start"]["asked"] == ["impulse", "impulse", None]


def test_a_flying_teams_details_show_every_seat(steps):
    """The dialog took its height before it was filled, and showed the first seat only."""
    team = steps["a flying team"]
    assert team["buttons"] == 2 and team["last ends"] <= team["height"]


def test_a_report_can_be_read(steps):
    report = steps["report"]
    assert report["width"] >= 900 and report["height"] >= 600
    assert report["monospace"] and report["scroll"] == 0 and not report["selected"]
    assert report["says"] == "Done" and report["lines"] == 62


def test_a_report_that_finds_a_problem_is_shown_whole(steps):
    """It used to become three cut lines in the main window, under "Cannot ask the machines"."""
    assert steps["a failing report"]["says"] == "Found a problem (exit 1)"
    assert steps["a failing report"]["text"].splitlines() == [
        "[FAIL] rrsync   missing", "[PASS] others   fine"]


def test_the_log_follows_its_end_and_can_be_closed(steps):
    """Past 2,000 lines the old one raised an error on every line."""
    log = steps["log"]
    assert log["lines"] == 2000 and log["text"].endswith("[INFO] line 2299\n")
    assert log["title bar"]


def test_a_blocked_teams_details_are_its_reasons(steps):
    details = steps["a blocked team"]
    assert "veda is flying R4" in details["text"] and details["buttons"] == []


def test_a_flying_session_does_not_move_the_window_under_the_eye(steps):
    assert steps["redraws"]["scroll"] == 100
    assert steps["redraws"]["width"] <= 620
    assert steps["redraws"]["same button"]
    assert steps["redraws"]["focus kept"]
    assert f"round {steps['redraws']['round']} ·" in steps["redraws"]["text"]


def test_a_control_that_fails_says_which(steps):
    assert steps["a finish that failed"]["says"] == [
        "Finish round failed", "veda: the machine does not answer"]


def test_a_pressed_finish_answers_at_once(steps):
    """The session's next state takes up to 2 s to arrive, and the button looked unpressed."""
    finish = steps["a finish that failed"]
    assert finish["at once"] == ["Finishing…", False] and finish["can be pressed again"]
