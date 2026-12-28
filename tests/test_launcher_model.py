"""What the launcher window shows (Design 024), without a display."""

import ast
import subprocess
import sys
import time
from pathlib import Path

import pytest

from wingman import launcher_model as lm
from wingman import machine_state

REPO = Path(__file__).resolve().parent.parent


def _seat(target, host):
    return {"target": target, "host": host}


def _plan(**extra):
    teams = {"alpha": [_seat("r", "veda"), _seat("r3", "impulse")],
             "delta": [_seat("r", "veda"), _seat("r2", "impulse"), _seat("r3", "xps")], **extra}
    return {"here": "veda", "hosts": ["veda", "impulse", "xps"],
            "pilots": ["r", "r1", "r2", "r3", "r4"],
            "teams": [{"name": n, "seats": s, "problem": None} for n, s in teams.items()]}


def _model(checks=True, **states):
    model = lm.Model(_plan())
    for host in ("veda", "impulse", "xps"):
        model.set_state({"host": host, **states.get(host, {"state": "free"})})
    if checks:
        for team in ("alpha", "delta"):
            model.set_check({"team": team, "reasons": []})
    return model


def _rows(rows):
    return {r.key.split(":")[1]: r for r in rows}


def test_with_every_machine_free_every_team_and_pilot_can_start():
    model = _model()
    rows = _rows(model.team_rows())
    assert [rows[t].action for t in ("alpha", "delta")] == ["start", "start"]
    assert rows["delta"].subtitle == "R here · R2 on impulse · R3 on xps"
    assert not any(b.reason for h in model.hosts for b in model.pilot_buttons(h)
                   if b.target != "r4")
    assert model.flying_rows() == [] and model.subtitle() == "0 of 3 machines flying"


def test_nothing_starts_before_the_machines_and_the_checks_have_answered():
    model = lm.Model(_plan())
    assert _rows(model.team_rows())["alpha"].subtitle == "asking veda"
    assert all(b.reason for b in model.pilot_buttons("impulse"))
    assert _rows(_model(checks=False).team_rows())["alpha"].action == "wait"


def test_a_new_team_in_the_roster_is_a_new_row():
    model = _model()
    model.set_plan(_plan(echo=[_seat("r4", "veda")]))
    assert list(_rows(model.team_rows())) == ["alpha", "delta", "echo"]


def test_the_two_silent_refusals_of_2026_12_25_are_shown():
    """Delta at 17:43:54, the lock; and at 17:44:42, Impulse's roster."""
    model = _model()
    model.set_check({"team": "delta", "reasons": [
        {"host": "impulse", "kind": "refused", "text": "its config.local.yaml does not seat acct2"}]})
    row = _rows(model.team_rows())["delta"]
    assert row.subtitle == "impulse: its config.local.yaml does not seat acct2"
    assert row.mark == "warning" and row.action == "wait" and row.details == (row.subtitle,)

    start = model.begin("alpha")
    start.lines += ["starting alpha as unit wingman-alpha-1",
                    "Another Wingman launcher is already running; wait for it to exit before "
                    "starting another.", "wingman-alpha-1.service: Failed with result 'exit-code'.",
                    "not started: alpha on veda ended before wingman ran"]
    model.finished(start, 1)
    row = _rows(model.team_rows())["alpha"]
    assert row.subtitle.startswith("Did not start: Another Wingman launcher is already running")
    assert row.action == "start"                                 # and it can be tried again


@pytest.mark.parametrize("lines, says", [
    (["team: team alpha: leader", "team: not started: impulse did not answer ssh",
      "make: *** [Makefile:889: alpha] Error 1"], "impulse did not answer ssh"),
    (["ERROR: PROTON_ROOT has no toolmanifest.vdf", "installed builds: none",
      "make[1]: *** [Makefile:9: launch-game] Error 1"],
     "ERROR: PROTON_ROOT has no toolmanifest.vdf"),
    (["status=75; first=1; \\", "exit $status", "last words"], "last words"),
    ([], "it ended without a word"),
])
def test_the_reason_is_found_in_what_a_start_printed(lines, says):
    assert lm.reason_of([*lines, "not started: r on veda ended before wingman ran"][:len(lines) or 0]
                        ) == says


def test_a_flying_team_is_one_row_and_its_machines_are_taken():
    since = time.time() - 60
    model = _model(veda={"state": "flying", "target": "r", "team": "alpha", "since": since},
                   impulse={"state": "flying", "target": "r3", "team": "alpha", "since": since})
    (row,) = model.flying_rows()
    assert row.title == "Team Alpha" and row.mark == "flying"
    assert row.subtitle.startswith("R here No control socket; press z in that game's window")
    assert "alpha" not in _rows(model.team_rows())
    assert _rows(model.team_rows())["delta"].details == (
        "veda is flying Team Alpha", "impulse is flying Team Alpha",
        "R3 is on impulse already, and an account flies on one machine")
    assert model.subtitle() == "2 of 3 machines flying"


def test_a_live_control_snapshot_shows_round_and_offers_finish_or_carry_on():
    model = _model(veda={"state": "flying", "target": "r", "team": "alpha",
                         "session": {"round": 4, "state": "GAME_BATTLE",
                                     "finish_pending": True}},
                   impulse={"state": "flying", "target": "r3", "team": "alpha",
                            "session": {"round": 4, "state": "GAME_BATTLE"}})
    (row,) = model.flying_rows()
    assert row.action == "carry-on"
    assert "round 4" in row.subtitle and "closes after this round" in row.subtitle
    model.set_state({"host": "veda", "state": "flying", "target": "r4", "session": {
        "state": "GAME_STARTING", "finish_pending": True}})
    assert "closing from the lobby" in _rows(model.flying_rows())["veda"].subtitle


def test_a_flying_row_names_the_jet_it_flies():
    """Operator, 2026-12-27: "so the launcher reports which jet it is currently flying as"."""
    def session(jet, state="GAME_BATTLE"):
        return {"round": 4, "state": state, "jet": jet}
    model = _model(veda={"state": "flying", "target": "r1", "session": session("YF-23 BLACK WIDOW")})
    assert model.flying_rows()[0].subtitle == "Flying · YF-23 BLACK WIDOW · round 4 · Battle"
    assert lm.describe(model.states["veda"]) == "flying R1 · YF-23 BLACK WIDOW · round 4 · Battle"

    model = _model(
        veda={"state": "flying", "target": "r", "team": "alpha", "session": session("F-14 TOMCAT")},
        impulse={"state": "flying", "target": "r3", "team": "alpha", "session": session("A-4 SKYHAWK")})
    (row,) = model.flying_rows()
    assert row.subtitle.startswith("R here F-14 TOMCAT · round 4 · Battle · "
                                   "R3 on impulse A-4 SKYHAWK · round 4 · Battle")
    assert "A-4 SKYHAWK" in row.details[1]


@pytest.mark.parametrize("session, said", [
    ({"jet": "A-4 SKYHAWK", "state": "GAME_WAITING"}, "A-4 SKYHAWK · Waiting"),
    ({"jet": None, "state": "GAME_WAITING"}, "Waiting"),              # the read takes a moment
    ({"jet": None, "state": "GAME_BATTLE"}, "jet not read · Battle"),
    ({"jet": "A-4 SKYHAWK", "state": "GAME_LOBBY"}, "Lobby"),         # the last round's jet
    ({"jet": "A-4 SKYHAWK", "phase": "waiting"}, "between sessions"),
    ({"state": "GAME_BATTLE"}, "Battle")])                            # a session with older code
def test_the_jet_is_named_only_while_it_is_known(session, said):
    model = _model(veda={"state": "flying", "target": "r1", "session": session})
    assert model.flying_rows()[0].subtitle == f"Flying · {said}"


def test_team_details_offer_per_seat_control_and_track_closures():
    model = _model()
    model.set_state({"host": "xps", "state": "flying", "target": "r3", "team": "delta",
                     "session": {"finish_pending": True}})
    model.set_state({"host": "veda", "state": "flying", "target": "r", "team": "delta",
                     "session": {"finish_pending": True}})
    model.set_state({"host": "impulse", "state": "flying", "target": "r2", "team": "delta",
                     "session": {"finish_pending": True}})
    model.set_state({"host": "xps", "state": "free"})

    row = _rows(model.flying_rows())["delta"]
    assert "Finishing, 1 of 3 closed" in row.subtitle
    assert row.details == (
        "R on veda: flying Team Delta (R) · finish pending",
        "R2 on impulse: flying Team Delta (R2) · finish pending",
        "R3 on xps: free",
    )
    assert row.seats == (("veda", "carry-on"), ("impulse", "carry-on"), ("xps", ""))


def test_a_starting_machine_offers_a_queued_finish():
    model = _model(veda={"state": "starting", "target": "r"})
    row = _rows(model.flying_rows())["veda"]
    assert row.action == "finish"


def test_a_team_short_of_a_seat_says_which():
    model = _model(veda={"state": "flying", "target": "r", "team": "delta"},
                   impulse={"state": "flying", "target": "r2", "team": "delta"})
    (row,) = model.flying_rows()
    assert row.mark == "warning" and "R3 is not flying on xps" in row.subtitle


def test_an_account_that_flies_elsewhere_is_refused():
    model = _model(impulse={"state": "flying", "target": "r3", "team": None})
    buttons = {b.target: b.reason for b in model.pilot_buttons("veda")}
    assert buttons["r3"] == "R3 is on impulse already, and an account flies on one machine"
    assert not buttons["r2"]
    assert model.pilot_note("impulse") == "impulse is flying R3"


def test_a_machine_that_does_not_answer_has_a_row_and_blocks_its_teams():
    model = _model(xps={"state": "no-answer", "why": "the connection timed out"})
    assert _rows(model.flying_rows())["xps"].subtitle == "No answer: the connection timed out"
    rows = _rows(model.team_rows())
    assert rows["alpha"].action == "start"
    assert rows["delta"].subtitle == "xps does not answer: the connection timed out"


def test_a_start_reserves_its_machines_until_it_ends():
    model = _model()
    start = model.begin("alpha")
    start.lines.append("team: checking impulse")
    rows = _rows(model.team_rows())
    assert rows["alpha"].subtitle == "team: checking impulse" and rows["alpha"].action == ""
    assert rows["delta"].subtitle == "veda is starting Team Alpha"
    assert model.pilot_buttons("impulse")[0].reason and not model.pilot_buttons("xps")[1].reason
    model.finished(start, 0)
    assert _rows(model.team_rows())["delta"].action == "start"


def test_a_pilots_failure_is_told_under_the_pilots():
    model = _model()
    start = model.begin("r2", "impulse")
    model.finished(start, 1)
    assert model.pilot_note("impulse") == "R2 did not start: it ended without a word"
    assert model.pilot_note("veda") == ""


def test_a_machine_that_comes_free_asks_for_the_checks_again():
    model = _model(impulse={"state": "flying", "target": "r3"})
    assert model.set_state({"host": "impulse", "state": "free"})
    assert not model.set_state({"host": "impulse", "state": "free"})
    assert not model.set_state({"host": "stranger", "state": "free"})


def test_the_window_and_its_watch_load_no_analyzer_opencv_or_torch():
    """Design 024's budget: scripts/launcher.py and `session-ctl.py watch` stay small."""
    launcher = ast.parse((REPO / "scripts" / "launcher.py").read_text())
    imported = {f"{n.module}.{a.name}" for n in ast.walk(launcher)
                if isinstance(n, ast.ImportFrom) and n.module == "wingman" for a in n.names}
    assert imported == {"wingman.launcher_model", "wingman.launcher_theme",
                        "wingman.machine_state"}
    code = ("import importlib.util, sys\n"
            "s = importlib.util.spec_from_file_location('ctl', 'scripts/session-ctl.py')\n"
            "s.loader.exec_module(importlib.util.module_from_spec(s))\n"
            "print([m for m in ('cv2', 'numpy', 'torch', 'easyocr', 'wingman.analyzer') "
            "if m in sys.modules])\n")
    proc = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True,
                          timeout=60)
    assert proc.stdout.strip() == "[]", proc.stderr


def test_a_blocked_or_failed_team_offers_its_reasons_and_no_seat_to_finish():
    """2026-12-25: Bravo's Details, on a row that read "veda is flying R4", offered to finish R4's
    round, and what a failed start had printed was never shown."""
    model = _model(veda={"state": "flying", "target": "r4", "session": {"phase": "active"}})
    row = _rows(model.team_rows())["alpha"]
    assert row.details == ("veda is flying R4",) and row.seats == ()
    model = _model()
    run = model.begin("alpha")
    run.lines += ["not started: impulse is on battery"]
    model.finished(run, 1)
    row = _rows(model.team_rows())["alpha"]
    assert "Did not start: impulse is on battery" in row.details and row.seats == ()


def test_stop_now_needs_a_session_that_answers():
    model = _model(veda={"state": "flying", "target": "r4", "session": {"phase": "active"}},
                   impulse={"state": "flying", "target": "r", "session": {"phase": "shutdown"}})
    assert [model.can_stop_now(h) for h in ("veda", "impulse", "xps", None)] == [True] + [False] * 3


def test_a_line_of_the_log_loses_its_colours_and_nothing_else():
    assert lm.plain("21:02 [INFO] \x1b[96m🎮 GAME_LOBBY → GAME_WAITING\x1b[0m [x]") == (
        "21:02 [INFO] 🎮 GAME_LOBBY → GAME_WAITING [x]")


@pytest.mark.parametrize("lines, toast", [
    ([], ""),
    (['{"ok": true, "host": "veda"}'], ""),                     # an opened terminal
    (["", "\x1b[92mParty invites: REJECT\x1b[0m"], "Party invites: REJECT"),
    (["one", "two"], None),
    (["x" * 200], None),
])
def test_a_short_answer_passes_by_and_a_long_one_is_a_dialog(lines, toast):
    assert lm.as_toast(lines) == toast


@pytest.mark.parametrize("want, room, side", [(1100, 3840, 1100), (1100, 1000, 900), (760, 0, 760)])
def test_a_window_fits_the_screen(want, room, side):
    assert lm.fitted(want, room) == side


def test_a_machine_that_flies_something_else_is_busy_and_no_fault():
    """Four amber triangles stood in the window whenever a session flew."""
    flying = {"state": "flying", "target": "r4"}
    rows = _rows(_model(veda=flying).team_rows())
    assert {r.mark for r in rows.values()} == {"busy"} and rows["alpha"].action == "wait"
    model = _model(veda=flying, xps={"state": "no-answer"})
    assert _rows(model.team_rows())["delta"].mark == "warning"
    model = _model(veda=flying)
    model.set_check({"team": "alpha", "reasons": [
        {"host": "impulse", "kind": "refused", "text": "it is on battery"}]})
    assert _rows(model.team_rows())["alpha"].mark == "warning"
    model.finished(model.begin("delta"), 1)
    assert _rows(model.team_rows())["delta"].mark == "warning"


def test_every_row_names_its_pilots():
    model = _model(veda={"state": "flying", "target": "r", "team": "delta"},
                   impulse={"state": "flying", "target": "r2", "team": "delta"})
    assert [(p.label, p.host, p.up) for p in _rows(model.flying_rows())["delta"].pilots] == [
        ("R", "veda", True), ("R2", "impulse", True), ("R3", "xps", False)]
    assert [p.target for p in _rows(model.team_rows())["alpha"].pilots] == ["r", "r3"]
    model = _model(impulse={"state": "flying", "target": "r3"}, xps={"state": "starting"})
    rows = _rows(model.flying_rows())
    assert [p.label for p in rows["impulse"].pilots] == ["R3"] and rows["xps"].pilots == ()


def test_a_pilots_button_names_the_account_and_who_flies():
    buttons = _model(veda={"state": "flying", "target": "r4"}).pilot_buttons("veda")
    assert [b.note for b in buttons] == ["acct1", "main", "acct2", "acct3", "flying"]
    assert [b.target for b in buttons if b.flying] == ["r4"]


def test_every_pilot_is_offered_on_every_machine():
    """Operator, 2026-12-28: R4 on the third machine too. It was on VEDA and impulse only."""
    model = _model()
    assert not any(b.reason for host in model.hosts for b in model.pilot_buttons(host))


def test_a_pilot_kept_to_named_machines_is_off_on_the_others(monkeypatch):
    monkeypatch.setitem(machine_state.ONLY_ON, "r4", ("veda", "impulse"))
    model = _model()
    on = {h: {b.target: b for b in model.pilot_buttons(h)} for h in model.hosts}
    for host in ("veda", "impulse"):
        assert on[host]["r4"].reason == "" and on[host]["r4"].note == "acct4"
    assert on["xps"]["r4"].reason == "R4 flies on veda and impulse only"
    assert on["xps"]["r4"].note == "not here"
    assert not any(b.reason for t, b in on["xps"].items() if t != "r4")
    model = _model(xps={"state": "flying", "target": "r3"})
    assert model.pilot_buttons("xps")[4].reason == "R4 flies on veda and impulse only"
    assert model.pilot_note("xps") == "xps is flying R3"             # still said for the others
    model.set_plan(_plan(echo=[_seat("r", "veda"), _seat("r4", "xps")]))
    assert _rows(model.team_rows())["echo"].subtitle == "R4 flies on veda and impulse only"
    assert _rows(model.team_rows())["echo"].mark == "warning"


def test_the_machine_switch_marks_how_each_machine_is():
    model = _model(veda={"state": "flying", "target": "r"}, xps={"state": "no-answer"})
    assert model.host_marks() == [("veda", "flying"), ("impulse", ""), ("xps", "warning")]
    assert {mark for _, mark in lm.Model(_plan()).host_marks()} == {""}


@pytest.mark.parametrize("line, tone", [
    ("2026-12-26 01:30:00,000 [ERROR] lost", "bad"), ("[FAIL] rrsync   missing", "bad"),
    ("2026-12-26 01:30:00,000 [WARNING] STALL PREVENTION", "warn"), ("[WARN] battery", "warn"),
    ("[PASS] others   fine", "good"), ("[INFO] Game state: GAME_LOBBY", "good"),
    ("2026-12-26 01:30:00,000 [INFO] no error here", "")])
def test_a_line_is_shown_in_the_colour_of_what_it_says(line, tone):
    assert lm.tone(line) == tone


def test_a_setting_reads_as_the_next_session_will():
    model = _model()
    assert model.setting("hud", "veda").text == "…"
    model.set_settings({"host": "veda", "settings": {"rounds": 30, "invite": True, "hud": False}})
    model.set_settings({"host": "impulse", "settings": {"rounds": 0, "invite": None, "hud": True}})
    model.set_settings({"host": "xps", "settings": None})
    assert {h: [model.setting(a, h)[:2] for a in ("rounds", "invite", "hud")]
            for h in model.hosts} == {
        "veda": [("30", "on"), ("On", "on"), ("Off", "off")],
        "impulse": [("Off", "off"), ("?", "unknown"), ("On", "on")],
        "xps": [("?", "unknown")] * 3}
    assert {"rounds", "invite", "hud"} == lm.SETTINGS


def _code(**over):
    """code_version.compare's answer for a machine with the same code."""
    nothing = {"commits": [], "files": []}
    return {"number": "1.10.0", "commit": "952df88", "at": 1.0, "subject": "a <b> & c", "sent": 2.0,
            "differ": 0, "behind": nothing, "waiting": {"at": None, "files": []}, "ahead": nothing,
            "changed": [], "refused": False, "unflown": None, **over}


def _part(commits=0, files=0):
    return {"commits": [f"commit {n}" for n in range(commits)],
            "files": [f"wingman/{n}.py" for n in range(files)]}


SENT = {"at": 3.0, "files": ["wingman/aim.py", "wingman/gun.py"]}


@pytest.mark.parametrize("over, text, look", [
    ({}, "same code", "same"),
    ({"differ": 1, "behind": _part(0, 1)}, "1 file behind", "behind"),
    ({"differ": 5, "behind": _part(2, 5)}, "2 commits behind", "behind"),
    ({"differ": 3, "ahead": _part(0, 3)}, "3 files ahead", "ahead"),
    ({"differ": 1, "ahead": _part(1, 1)}, "1 commit ahead", "ahead"),
    ({"differ": 4, "behind": _part(0, 3), "ahead": _part(1, 1)}, "3 behind · 1 ahead", "ahead"),
    ({"differ": 2, "waiting": SENT}, "new code at next start", "waiting"),
    ({"differ": 3, "waiting": SENT, "behind": _part(0, 1)}, "1 file behind", "behind"),
    ({"differ": 3, "waiting": SENT, "ahead": _part(0, 1)}, "1 file ahead", "ahead"),
    ({"differ": 2}, "other code", "behind")])
def test_a_machine_says_how_far_its_code_is_from_the_code_here(over, text, look):
    """Operator, 2026-12-26: "it might be having the same version but different commits ahead or
    behind"."""
    model = _model()
    assert model.version("impulse").text == "…"
    model.set_settings({"host": "impulse", "settings": None, "version": _code(**over)})
    said = model.version("impulse")
    assert (said.text, said.look, said.older) == (text, look, False)
    assert "on commit 952df88" in said.hint and "Wingman 1.10.0" in said.hint
    sends = "A start from this window sends the code on veda there"
    assert (sends in said.hint) == bool(over)
    assert ("It replaces what only impulse has" in said.hint) == ("ahead" in over)
    assert (f"Sent {lm.when(3.0)}, in place at its next start, 2 files:\n    wingman/aim.py"
            in said.hint) == ("waiting" in over)


def test_a_hint_names_what_is_missing_and_stays_short():
    model = _model()
    model.set_settings({"host": "impulse", "settings": None, "version": _code(
        differ=11, behind=_part(1, 11), refused=True)})
    lines = model.version("impulse").hint.splitlines()
    assert lines[1:3] == ["Behind, 1 commit:", "    commit 0"]
    assert lines[3] == "Behind, 11 files:" and lines[12] == "    and 3 more"
    assert any("did not start with the code sent last" in ln for ln in lines)


def test_this_machine_shows_its_commit_and_what_is_not_committed():
    model = _model()
    model.set_settings({"host": "veda", "settings": None, "version": _code(
        sent=None, changed=["wingman/a.py", "Makefile"])})
    here = model.version("veda")
    assert here[:2] == ("952df88 + 2 files", "same") and "Not committed, 2 files:" in here.hint
    assert "a <b> & c" in here.hint and "A start from" not in here.hint
    model.set_settings({"host": "veda", "settings": None, "version": _code(sent=None)})
    assert model.version("veda").text == "952df88"


def test_a_peers_own_window_shows_when_its_code_was_sent():
    model = lm.Model({**_plan(), "here": "impulse", "hosts": ["impulse"], "teams": []})
    model.set_settings({"host": "impulse", "settings": None, "version": _code(changed=["Makefile"])})
    assert model.subtitle() == f"impulse · sent {lm.when(2.0)} + 1 file"


def test_a_machine_that_does_not_tell_its_code_is_not_called_the_same():
    model = _model()
    model.set_settings({"host": "impulse", "settings": None, "version": None})
    assert model.version("impulse")[:2] == ("?", "unknown")


@pytest.mark.parametrize("team", [None, "alpha"])
def test_a_session_that_flies_older_code_says_so_in_its_row(team):
    flying = {"state": "flying", "target": "r", "team": team, "since": 1.0,
              "session": {"phase": "active", "round": 3, "state": "GAME_BATTLE"}}
    model = _model(veda=flying)
    model.set_settings({"host": "veda", "settings": None, "version": _code(unflown=[])})
    assert "older code" not in model.flying_rows()[0].subtitle
    model.set_settings({"host": "veda", "settings": None, "version": _code(unflown=["wingman/a.py"])})
    assert "round 3 · Battle · older code" in model.flying_rows()[0].subtitle
    assert "Not in the session that flies there, 1 file:" in model.version("veda").hint
