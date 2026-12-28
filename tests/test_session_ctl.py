"""scripts/session-ctl.py (Design 024). Nothing here reaches a peer or starts a session."""

import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
ADDRESS = "operator@peer-address.example"          # must never reach the output
FREE = {"state": "free"}


def _script(name, path):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ctl = _script("session_ctl", "session-ctl.py")
import team  # noqa: E402  (session-ctl.py put scripts/ on the path)


@pytest.fixture
def fl(tmp_path):
    (tmp_path / "config.yaml").write_text((REPO / "wingman" / "config.yaml").read_text())
    names = {"main": "🄼🄾🄱🄸🅄🅂1", "acct1": "🄼🄾🄱🄸🅄🅂0", "acct2": "🄼🄾🄱🄸🅄🅂2",
             "acct3": "🄼🄾🄱🄸🅄🅂3"}
    (tmp_path / "config.local.yaml").write_text(yaml.safe_dump({
        "teams": {"enabled": True, "names": names,
                  "roster": {"alpha": {"leader": "acct1", "member": "acct3"},
                             "bravo": {"leader": "main"},
                             "echo": {"leader": "main", "member": "acct2"}}},
        "fleet": {"enabled": True, "name": "veda", "pull": {"hosts": [
            {"name": "impulse", "address": ADDRESS, "checkout": "dev/wingman"}]}}},
        allow_unicode=True))
    return ctl.Fleet(tmp_path / "config.yaml")


def test_the_plan_names_machines_and_seats_and_no_address(fl):
    plan = ctl.plan(fl)
    assert ADDRESS not in json.dumps(plan) and "peer-address" not in json.dumps(plan)
    assert (plan["here"], plan["hosts"]) == ("veda", ["veda", "impulse"])
    teams = {t["name"]: t for t in plan["teams"]}
    assert teams["alpha"]["seats"] == [{"target": "r", "host": "veda"},
                                       {"target": "r3", "host": "impulse"}]
    assert "has no member" in teams["bravo"]["problem"]
    assert teams["echo"]["problem"] == "the Makefile has no target echo"


def test_a_peer_lists_itself_and_no_team(fl):
    fl.peers = []
    plan = ctl.plan(fl)
    assert plan["hosts"] == ["veda"] and plan["teams"] == [] and plan["pilots"]


def test_the_check_gives_every_reason_and_tries_a_peer_once(fl):
    calls = []

    def runner(cmd, **kw):
        if cmd[0] != "ssh":       # this machine; its session is in its state, so not told here
            assert "systemd-run" in kw["input"]        # the window starts the leader in a unit
            return subprocess.CompletedProcess(
                cmd, 0, "unit wingman-r4-1.service loaded\nrefuse it has no game folder\n", "")
        calls.append(cmd)
        return subprocess.CompletedProcess(
            cmd, 0, "unit wingman-r2-1.service loaded\nrefuse its overlay is old\n", "")
    assert ctl.check_team(fl, "alpha", runner) == [
        {"host": "veda", "kind": "refused", "text": "it has no game folder"},
        {"host": "impulse", "kind": "busy", "text": "unit wingman-r2-1.service"},
        {"host": "impulse", "kind": "refused", "text": "its overlay is old"}]

    def dead(cmd, **kw):
        if cmd[0] != "ssh":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 255, "", f"ssh: connect to {ADDRESS}")
    calls.clear()
    assert ctl.check_team(fl, "alpha", dead) == [
        {"host": "impulse", "kind": "no-answer", "text": "it does not answer"}]
    assert len(calls) == 1


def test_a_team_finish_requests_every_machine_in_parallel(fl, monkeypatch, capsys):
    calls = []

    def request(fl, host, command, runner):
        calls.append((host, command))
        return {"ok": True, "request": command}

    monkeypatch.setattr(ctl, "control_machine", request)
    assert ctl.cmd_control(fl, "finish", None, "alpha") == 0
    assert set(calls) == {("veda", "finish"), ("impulse", "finish")}
    assert {json.loads(line)["host"] for line in capsys.readouterr().out.splitlines()} == {
        "veda", "impulse"}


def test_peer_control_reports_no_address(fl):
    def runner(cmd, **kwargs):
        assert ADDRESS in cmd
        assert "finish" in kwargs["input"]
        return subprocess.CompletedProcess(cmd, 0, '{"ok":true,"request":"finish"}\n', "")
    response = ctl.control_peer(fl.peers[0], "finish", runner)
    assert response == {"ok": True, "request": "finish"}
    assert ADDRESS not in json.dumps(response)


def test_log_tail_reads_only_recent_lines_and_hides_debug(tmp_path):
    log = tmp_path / "wingman.log"
    log.write_text("".join(f"2026-12-25 [INFO] line {i}\n" for i in range(300))
                   + "2026-12-25 [DEBUG] internal\n")
    lines = ctl._last_lines(log, 3)
    assert list(lines) == [
        "2026-12-25 [INFO] line 298",
        "2026-12-25 [INFO] line 299",
        "2026-12-25 [DEBUG] internal",
    ]
    assert not ctl._log_level(lines[-1]) and ctl._log_level(lines[0])


@pytest.mark.parametrize("name, value, expected", [
    ("rounds", "8", ["rounds", "8"]),
    ("preflight", None, ["preflight"]),
    ("session-report", None, ["session-report", "LOG=wingman.log"]),
])
def test_launcher_make_actions_are_allowlisted(name, value, expected):
    assert ctl._make_action(name, value) == expected


def test_round_setting_rejects_non_integer_values():
    with pytest.raises(ValueError, match="whole number"):
        ctl._make_action("rounds", "2; touch bad")


def test_local_debug_actions_say_why_they_are_unavailable_on_a_peer(fl, capsys):
    assert ctl._run_action(fl, "impulse", "show", None) == 1
    assert capsys.readouterr().out.strip() == "show: this action is for veda only"


def test_terminal_command_opens_a_shell_in_the_selected_checkout(fl, monkeypatch, capsys):
    opened = []
    monkeypatch.setattr(ctl.shutil, "which", lambda _name: "/usr/bin/x-terminal-emulator")
    monkeypatch.setattr(ctl.subprocess, "Popen", lambda args, **kwargs: opened.append(args))
    assert ctl.cmd_terminal(fl, "impulse") == 0
    assert opened and opened[0][0] == "/usr/bin/x-terminal-emulator"
    assert ADDRESS in opened[0]
    assert ADDRESS not in capsys.readouterr().out


def test_the_terminal_on_a_peer_opens_in_its_checkout(fl, monkeypatch, tmp_path):
    """ssh joins its words with spaces and the peer's shell splits them again, so `bash -l -c cd X`
    went nowhere and the shell opened in the home folder (2026-12-25, on impulse)."""
    opened = []
    monkeypatch.setattr(ctl.shutil, "which", lambda _name: "/usr/bin/x-terminal-emulator")
    monkeypatch.setattr(ctl.subprocess, "Popen", lambda args, **kwargs: opened.append(args))
    assert ctl.cmd_terminal(fl, "impulse") == 0
    after_address = opened[0][opened[0].index(ADDRESS) + 1:]
    (tmp_path / "dev" / "wingman").mkdir(parents=True)
    monkeypatch.undo()
    shell = subprocess.run(["bash", "-c", " ".join(after_address)], input="pwd\n", text=True,
                           capture_output=True, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                           timeout=20)
    assert shell.stdout.strip() == str(tmp_path / "dev" / "wingman")


def test_a_peers_log_is_followed_from_its_checkout(fl, tmp_path, monkeypatch, capfd):
    """An ssh login starts in the home folder, where uv finds no project and no script (2026-12-28)."""
    tools, checkout = tmp_path / "bin", tmp_path / "dev" / "wingman"
    tools.mkdir()
    for name, body in (("ssh", 'cd "$HOME" && exec bash -s'), ("uv", 'echo "$PWD: $*"')):
        (tools / name).write_text(f"#!/bin/bash\n{body}\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")

    assert ctl.cmd_log(fl, "impulse") == 1             # no checkout there: nothing is run
    assert "session-ctl.py log" not in capfd.readouterr().out
    checkout.mkdir(parents=True)
    assert ctl.cmd_log(fl, "impulse") == 0
    assert capfd.readouterr().out.splitlines() == [
        f"{checkout}: run --active --no-sync python scripts/session-ctl.py log"]


FOLLOW = """import importlib.util, sys
s = importlib.util.spec_from_file_location('c', 'scripts/session-ctl.py')
c = importlib.util.module_from_spec(s); s.loader.exec_module(c)
class Fl: peers = []
sys.exit(c._follow_log(c.Path(sys.argv[1]), Fl))
"""


@pytest.fixture
def follower(tmp_path):
    """A follower of a log of one line, already printed, and that log."""
    log = tmp_path / "wingman.log"
    log.write_text("[INFO] first\n")
    proc = subprocess.Popen([sys.executable, "-c", FOLLOW, str(log)], cwd=REPO, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout.readline() == "[INFO] first\n"
    yield proc, log
    proc.kill()
    proc.communicate()


def test_a_follower_keeps_up_with_a_busy_log_and_a_new_file(follower):
    """It read five lines a second, and a flying session writes about thirty (2026-12-28)."""
    proc, log = follower
    started = time.monotonic()
    with log.open("a") as stream:
        stream.write("[DEBUG] tick\n" * 100 + "[INFO] second\n[INFO] thi")
        stream.flush()
        assert proc.stdout.readline() == "[INFO] second\n"
        stream.write("rd\n")                            # a line written in two halves is one line
    assert proc.stdout.readline() == "[INFO] third\n"
    log.rename(log.with_suffix(".old"))
    log.write_text("[INFO] fourth\n")
    assert proc.stdout.readline() == "[INFO] fourth\n"
    assert time.monotonic() - started < 10             # 20 s at five lines a second


@pytest.mark.parametrize("busy", [False, True], ids=["quiet log", "busy log"])
def test_a_follower_ends_when_nobody_reads_it(follower, busy):
    """All a peer's follower learns when the launcher closes its log window."""
    proc, log = follower
    proc.stdout.close()
    if busy:
        with log.open("a") as stream:
            stream.write("[INFO] more\n" * 50)
    assert proc.wait(timeout=10) == 0
    assert proc.stderr.read() == ""


def test_a_follower_ends_on_sigterm(follower):
    """uv and the process group each send one, and a second inside the first hung a follower."""
    proc, _log = follower
    for _ in range(5):
        proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=10) == 0


def test_a_peers_lines_are_passed_on_as_they_arrive(tmp_path):
    """Lines that came together stayed in a buffer until the peer wrote again (2026-12-28)."""
    (tmp_path / "ssh").write_text("#!/bin/bash\nprintf 'one\\ntwo\\nthree\\n'; exec sleep 15\n")
    (tmp_path / "ssh").chmod(0o755)
    code = FOLLOW.replace("c._follow_log(c.Path(sys.argv[1]), Fl)",
                          "c._stream_peer(Fl, c.fleet.PullHost('impulse', 'nowhere', None), '')")
    proc = subprocess.Popen([sys.executable, "-c", code], cwd=REPO, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env={**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin"})
    started = time.monotonic()
    try:
        assert [proc.stdout.readline() for _ in range(3)] == ["one\n", "two\n", "three\n"]
        assert time.monotonic() - started < 10         # not when the peer's sleep ends
        proc.stdout.close()                            # the window has gone, without a signal
        proc.wait(timeout=10)
    finally:
        proc.kill()
        proc.communicate()


@pytest.mark.parametrize("tool", ctl.launcher_model.TOOLS, ids=lambda t: t.action)
def test_every_tool_button_runs_a_command_this_script_takes(tool):
    """The Terminal button ran `action terminal`, which is no action (2026-12-25)."""
    value = "8" if tool.action == "rounds" else None
    args = ctl.arguments().parse_args(ctl.launcher_model.tool_command(tool.action, "veda", value))
    assert args.host == "veda" and getattr(args, "name", args.cmd) == tool.action
    assert getattr(args, "value", None) == value


def _peer_shell(home, banner=""):
    """Runs a script for a peer here, as its login shell would."""
    def runner(cmd, **kw):
        script = kw["input"].replace("uv run --active --no-sync python", sys.executable)
        return subprocess.run(["bash", "-s"], input=f"echo {banner!r}\n{script}", text=True,
                              capture_output=True, timeout=20,
                              env={"HOME": str(home), "PATH": os.environ["PATH"]})
    return runner


@pytest.fixture
def two_checkouts(tmp_path, monkeypatch):
    """This machine's checkout and a peer's clone of it, each with a config of its own."""
    def git(repo, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                       cwd=repo, check=True, capture_output=True)
    here, there = tmp_path / "here", tmp_path / "dev" / "wingman"
    (here / "wingman").mkdir(parents=True)
    for name in ("__init__.py", "config.yaml", "config_local.py", "main.py"):
        (here / "wingman" / name).write_text((REPO / "wingman" / name).read_text())
    (here / ".gitignore").write_text("config.local.yaml\n__pycache__/\n")
    git(here, "init", "-q")
    git(here, "add", "-A")
    git(here, "commit", "-q", "-m", "first")
    git(tmp_path, "clone", "-q", str(here), str(there))
    (there / "wingman" / "config.local.yaml").write_text(
        "accept_invite: true\nhud: {write_live_png: false}\n"
        "session_cycle: {enabled: true, rounds: 8}\n")
    monkeypatch.setattr(ctl, "REPO", here)
    return here, there


def test_a_peer_tells_its_settings_and_how_its_code_stands_to_this_ones(
        fl, tmp_path, two_checkouts):
    """The script runs here as it does on a peer, in a checkout with an overlay of its own. A login
    shell may print a line of its own first."""
    here, there = two_checkouts
    told = next(iter(ctl.read_own(fl, "impulse", _peer_shell(tmp_path, "Welcome"))))
    assert (told["host"], told["settings"]) == (
        "impulse", {"rounds": 8, "invite": True, "hud": False})
    assert told["version"]["differ"] == 0 and told["version"]["subject"] == "first"
    (here / "wingman" / "new.py").write_text("x = 1")
    told = next(iter(ctl.read_own(fl, "impulse", _peer_shell(tmp_path))))
    assert told["version"]["behind"] == {"commits": [], "files": ["wingman/new.py"]}
    assert ADDRESS not in json.dumps(told)


@pytest.mark.parametrize("damage, settings, version", [
    ("config.yaml", None, True), ("main.py", True, None)])
def test_a_peer_that_cannot_tell_one_of_them_still_tells_the_other(
        fl, tmp_path, two_checkouts, damage, settings, version):
    (two_checkouts[1] / "wingman" / damage).unlink()
    told = next(iter(ctl.read_own(fl, "impulse", _peer_shell(tmp_path))))
    assert (told["settings"] and True, told["version"] and True) == (settings, version)


def test_a_peer_that_does_not_answer_tells_nothing_and_hides_its_address(fl, two_checkouts):
    def silent(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 255, "", ADDRESS)
    assert list(ctl.read_own(fl, "impulse", silent)) == [
        {"host": "impulse", "settings": None, "version": None}]


def test_this_machine_tells_its_own_and_make_sessions_prints_it(
        fl, two_checkouts, monkeypatch, capsys):
    assert ctl.cmd_settings(fl, "veda") == 0
    told = json.loads(capsys.readouterr().out)
    assert told["settings"]["rounds"] == (
        fl.cfg["session_cycle"]["rounds"] if fl.cfg["session_cycle"]["enabled"] else 0)
    (two_checkouts[0] / "wingman" / "new.py").write_text("x = 1")
    fl.peers = []
    monkeypatch.setattr(ctl, "read_all", lambda _fl: {"veda": FREE})
    assert ctl.cmd_status(fl) == 0
    assert capsys.readouterr().out == f"veda: free · {told['version']['commit']} + 1 file\n"


@pytest.mark.parametrize("stderr, why", [
    (f"ssh: Could not resolve hostname {ADDRESS}: Name or service not known",
     "its name is not found on the network"),
    (f"{ADDRESS}: Permission denied (publickey).", "it refused the ssh login"),
    (f"ssh: connect to host {ADDRESS} port 22: Connection timed out", "the connection timed out"),
    (f"something new about {ADDRESS}", "ssh failed"),
])
def test_sshs_trouble_is_told_without_the_address(fl, stderr, why):
    def runner(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 255, "", stderr)
    assert ctl.read_peer(fl.peers[0], runner) == {"state": "no-answer", "why": why}


@pytest.mark.parametrize("states, target, host, says", [
    ({"veda": {"state": "flying", "target": "r1"}, "impulse": FREE}, "r3", "veda",
     "veda is flying R1"),
    ({"veda": FREE, "impulse": {"state": "flying", "target": "r3"}}, "r3", "veda",
     "R3 is on impulse already"),
    ({"veda": FREE, "impulse": {"state": "starting", "target": "r3"}}, "alpha", "veda",
     "R3 is on impulse already"),
    ({"veda": FREE, "impulse": {"state": "no-answer", "why": "ssh failed"}}, "r3", "impulse",
     "impulse does not answer"),
    ({"veda": FREE, "impulse": FREE}, "r4", "impulse", None),
    ({"veda": FREE, "third": FREE}, "r4", "third", None),
    ({"veda": FREE, "impulse": FREE}, "r4", "veda", None),
    ({"veda": FREE, "impulse": FREE}, "alpha", "veda", None),
])
def test_a_start_is_refused_here_as_the_window_refuses_it(fl, states, target, host, says):
    if says is None:
        ctl.refuse_start(fl, target, host, states)
        return
    with pytest.raises(ValueError, match=says):
        ctl.refuse_start(fl, target, host, states)


def test_a_start_is_refused_where_its_pilot_is_not_kept(fl, monkeypatch):
    monkeypatch.setitem(ctl.machine_state.ONLY_ON, "r4", ("veda", "impulse"))
    with pytest.raises(ValueError, match="R4 flies on veda and impulse only"):
        ctl.refuse_start(fl, "r4", "third", {"veda": FREE, "third": FREE})


def test_a_local_start_runs_the_launcher_in_a_unit_and_follows_it(fl, monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(ctl, "read_all", lambda _fl: {"veda": FREE, "impulse": FREE})
    monkeypatch.setattr(ctl.subprocess, "run", lambda cmd, **kw: ran.append(cmd) or
                        subprocess.CompletedProcess(cmd, 0, "", ""))
    monkeypatch.setattr(ctl, "follow", lambda cmd, script: ran.append(cmd) or 0)
    assert ctl.start(fl, "alpha", None, True) == 0
    assert "scripts/wingman-desktop-launcher.sh alpha" in ran[0][2]
    assert "KillMode=process" in ran[0][2] and ran[1] == ["bash", "-s"]
    assert "alpha is flying on veda" in capsys.readouterr().out


def test_a_pilot_on_a_peer_gets_the_tree_first_and_no_team(fl, monkeypatch, capsys):
    steps = []
    monkeypatch.setattr(ctl, "read_all", lambda _fl: {"veda": FREE, "impulse": FREE})
    monkeypatch.setattr(team, "deploy", lambda host: steps.append(f"deploy {host.name}"))
    monkeypatch.setattr(team, "run_on_peer", lambda host, script, **kw: steps.append(script) or
                        subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(ctl, "follow", lambda cmd, script: 1)
    assert ctl.start(fl, "r3", "impulse", True) == 1
    assert steps[0] == "deploy impulse"
    assert "launcher.sh r3" in steps[1] and "WINGMAN_TEAM" not in steps[1]
    said = capsys.readouterr().out
    assert "not started: r3 on impulse ended before wingman ran" in said
    assert "peer-address" not in said


def test_follow_passes_the_lines_on_and_reads_the_mark(capsys):
    assert ctl.follow(["bash", "-s"], f"echo launching; echo {ctl.FLYING_MARK}") == 0
    assert ctl.follow(["bash", "-s"], "echo ERROR: no game; exit 1") == 1
    assert capsys.readouterr().out.splitlines() == ["launching", "ERROR: no game"]
    script = ctl.follow_script("wingman-r3-1")
    assert subprocess.run(["bash", "-n"], input=script, text=True).returncode == 0
    assert "grep -qzx 'wingman[.]main'" in script      # a whole argument, not the recipe's text


def test_a_reader_that_has_gone_does_not_end_a_start():
    """The window may be closed while a start is under way."""
    code = ("import importlib.util, time\n"
            "s = importlib.util.spec_from_file_location('c', 'scripts/session-ctl.py')\n"
            "c = importlib.util.module_from_spec(s); s.loader.exec_module(c)\n"
            "import sys; sys.stdin.readline()\n"
            "c.out('one'); c.out('two'); sys.stderr.write('went on')\n")
    proc = subprocess.Popen([sys.executable, "-c", code], cwd=REPO, text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    proc.stdout.close()
    proc.stdin.write("\n")
    proc.stdin.close()
    assert proc.stderr.read() == "went on" and proc.wait(timeout=30) == 0
