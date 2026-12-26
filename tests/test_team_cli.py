"""ADR 256: `make alpha`, `make bravo` and `make charlie` (scripts/team.py), a team's two
seats from one command. Nothing here reaches a peer or starts a session: ssh, the deploy and the local
busy check go to a recording runner."""

import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
ADDRESS = "operator@peer-address.example"     # must never reach the output


def _script():
    spec = importlib.util.spec_from_file_location("team_cli", REPO / "scripts" / "team.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


team = _script()


def _cfg(roster=None, enabled=True, hosts=None, fleet_on=True, names=None):
    names = names if names is not None else {"main": "🄼🄾🄱🄸🅄🅂1", "acct1": "🄼🄾🄱🄸🅄🅂0",
                                             "acct2": "🄼🄾🄱🄸🅄🅂2", "acct3": "🄼🄾🄱🄸🅄🅂3",
                                             "acct4": "Dan"}
    roster = roster if roster is not None else {"alpha": {"leader": "acct1", "member": "acct3"},
                                                "bravo": {"leader": "main", "member": "acct2"},
                                                "charlie": {"leader": "acct4", "member": "acct3"}}
    hosts = hosts if hosts is not None else [{"name": "impulse", "address": ADDRESS,
                                              "checkout": "dev/wingman"}]
    return {"teams": {"enabled": enabled, "names": names, "roster": roster},
            "fleet": {"enabled": fleet_on, "pull": {"hosts": hosts}}}


# -- the seats ---------------------------------------------------------------------------------

def test_each_account_maps_to_the_make_target_that_flies_it():
    """The table agrees with the Makefile: `make r` tags acct1, r1 clears the tag (main),
    r2 to r4 add their own."""
    text = (REPO / "Makefile").read_text()
    assert "\nWINGMAN_ACCOUNT_ENV := WINGMAN_ACCOUNT=acct1\n" in text
    assert team.ACCOUNT_TARGETS["acct1"] == "r"
    assert "\nr1: WINGMAN_ACCOUNT_ENV :=\n" in text
    assert team.ACCOUNT_TARGETS["main"] == "r1"
    for n in (2, 3, 4):
        assert f"\nr{n}: WINGMAN_ENV += WINGMAN_ACCOUNT=acct{n}\n" in text
        assert team.ACCOUNT_TARGETS[f"acct{n}"] == f"r{n}"


@pytest.mark.parametrize("name, leader, member", [("alpha", "r", "r3"), ("bravo", "r1", "r2"),
                                                  ("charlie", "r4", "r3")])
def test_a_teams_seats_come_from_the_roster(name, leader, member):
    """acct3 is the member of alpha and of charlie."""
    seats = team.seats(_cfg(), name)
    assert (seats.leader_target, seats.member_target) == (leader, member)


@pytest.mark.parametrize("cfg, team_name, says", [
    (_cfg(), "delta", "no team 'delta' (it lists: alpha, bravo, charlie)"),
    (_cfg(roster={"alpha": {"leader": "acct9", "member": "acct3"}}), "alpha",
     "leader 'acct9' is no account"),
    (_cfg(roster={"alpha": {"leader": "acct1"}}), "alpha", "member None is no account"),
    (_cfg(roster={"alpha": {"leader": "acct1", "member": "acct1"}}), "alpha", "twice"),
    (_cfg(names={}), "alpha", "acct1 does not take team alpha's leader seat"),
    (_cfg(enabled=False), "alpha", "teams.enabled is off here"),
])
def test_a_team_that_would_not_fly_as_one_is_refused(cfg, team_name, says):
    with pytest.raises(team.TeamError, match=re.escape(says)):
        team.seats(cfg, team_name)


# -- the peer ----------------------------------------------------------------------------------

def test_the_member_flies_on_the_one_fleet_peer():
    assert team.peer(_cfg(), None).name == "impulse"


def test_a_machine_with_no_fleet_peer_is_refused():
    with pytest.raises(team.TeamError, match="fleet.pull.hosts"):
        team.peer(_cfg(fleet_on=False), None)
    with pytest.raises(team.TeamError, match="fleet.pull.hosts"):
        team.peer(_cfg(hosts=[]), None)


def test_two_peers_need_host_to_name_the_members():
    hosts = [{"name": "impulse", "address": ADDRESS}, {"name": "other", "address": "o"}]
    with pytest.raises(team.TeamError, match="name the member's with HOST="):
        team.peer(_cfg(hosts=hosts), None)
    assert team.peer(_cfg(hosts=hosts), "other").name == "other"
    with pytest.raises(ValueError, match="names no host 'nope'"):
        team.peer(_cfg(hosts=hosts), "nope")


# -- the busy check ----------------------------------------------------------------------------

def test_the_busy_check_counts_sessions_loops_and_units_but_not_this_command():
    out = ("proc 101 python -m wingman.main --log-file wingman.log\n"
           "proc 202 make -C /x r3\n"
           "proc 303 make r1 GAME_LAUNCH_DEPS=\n"
           "unit wingman-r2.service loaded active running wingman-r2\n"
           "unit \n")
    assert team.busy(out, {303}) == ["process 101: python -m wingman.main --log-file wingman.log",
                                     "process 202: make -C /x r3", "unit wingman-r2.service"]
    assert team.busy("") == []


def test_this_commands_own_processes_are_its_ancestors():
    own = team.ancestors()
    assert os.getpid() in own and os.getppid() in own


def test_the_busy_patterns_match_a_session_and_a_loop_and_not_their_neighbours():
    wingman_re, make_re = re.findall(r"pgrep -af '([^']+)'", team.BUSY_CHECK)
    assert re.search(wingman_re, "uv run --active python -m wingman.main --log-file x")
    for cmd in ("make r", "make r1 GAME_LAUNCH_DEPS=", "make -C /home/u/wingman r3",
                "make --no-print-directory r2 v"):
        assert re.search(make_re, cmd), cmd
    for cmd in ("make alpha", "make bravo HOST=impulse", "make rr-path1-gate", "make test",
                "uv run --active python scripts/team.py start alpha",
                f"bash -s {team.BUSY_CHECK}"):
        assert not re.search(make_re, cmd) and not re.search(wingman_re, cmd), cmd


# -- the scripts the peer runs ------------------------------------------------------------------

def _fake_bin(tmp_path, pgrep_out="", units=""):
    """`uv`, `pgrep` and `systemctl` for the peer script: uv runs this interpreter, the other
    two print what a busy peer would."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tools = {
        "uv": f'#!/bin/sh\nshift 3\nexec "{sys.executable}" "$@"\n',
        "pgrep": f"#!/bin/sh\ncase \"$2\" in *ingman*) printf '%s\\n' '{pgrep_out}';; esac\n",
        "systemctl": f"#!/bin/sh\nprintf '%s\\n' '{units}'\n",
    }
    for name, body in tools.items():
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def _peer_home(tmp_path, overlay):
    home = tmp_path / "home"
    co = home / "dev" / "wingman"
    (co / "wingman").mkdir(parents=True)
    (co / "scripts").mkdir()
    launcher = co / "scripts" / "wingman-desktop-launcher.sh"
    launcher.write_text("#!/bin/sh\n")
    launcher.chmod(0o755)
    (co / "wingman" / "config.yaml").write_text(yaml.safe_dump({"teams": {"enabled": False}}))
    if overlay is not None:
        (co / "wingman" / "config.local.yaml").write_text(yaml.safe_dump(overlay))
    return home


def _run_peer_script(tmp_path, overlay, team_name="alpha", **busy):
    home = _peer_home(tmp_path, overlay)
    cfg = _cfg()
    script = team.peer_check_script(team.peer(cfg, None), team.seats(cfg, team_name))
    env = {**os.environ, "HOME": str(home),
           "PATH": f"{_fake_bin(tmp_path, **busy)}{os.pathsep}{os.environ['PATH']}"}
    proc = subprocess.run(["bash", "-s"], input=script, capture_output=True, text=True,
                          env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return team.busy(proc.stdout) + team.refusals(proc.stdout)


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_the_peer_check_passes_a_free_peer_whose_overlay_seats_the_member(tmp_path):
    overlay = {"teams": {"enabled": True, "roster": {"alpha": {"leader": "acct1",
                                                               "member": "acct3"}}}}
    assert _run_peer_script(tmp_path, overlay) == []


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
@pytest.mark.parametrize("overlay, says", [
    ({"teams": {"enabled": True, "roster": {"bravo": {"leader": "main", "member": "acct2"}}}},
     "does not seat acct3 as team alpha's member"),
    ({"teams": {"roster": {"alpha": {"leader": "acct1", "member": "acct3"}}}},
     "teams.enabled is off"),
    (None, "teams.enabled is off"),
])
def test_the_peer_check_refuses_a_peer_whose_overlay_would_fly_the_member_solo(
        tmp_path, overlay, says):
    """2026-12-23: bravo was commented out of Impulse's overlay, so its member would have
    flown solo while the leader's tries failed."""
    found = _run_peer_script(tmp_path, overlay)
    assert len(found) == 1 and says in found[0]


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_the_peer_check_refuses_a_peer_with_a_session_running(tmp_path):
    overlay = {"teams": {"enabled": True, "roster": {"alpha": {"leader": "acct1",
                                                               "member": "acct3"}}}}
    found = _run_peer_script(tmp_path, overlay, pgrep_out="77 python -m wingman.main",
                             units="wingman-r2.service loaded active running")
    assert found == ["process 77: python -m wingman.main", "unit wingman-r2.service"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_the_start_script_runs_the_launcher_in_its_own_unit():
    host = team.peer(_cfg(), None)
    script = team.start_script(host, team.seats(_cfg(), "charlie"))
    assert subprocess.run(["bash", "-n"], input=script, text=True).returncode == 0
    assert '--unit=wingman-r3' in script and "--collect" in script
    assert "--setenv=WINGMAN_TEAM=charlie " in script      # r3 flies for alpha too
    # A try whose ssh link dropped after the start must not start a second unit.
    assert "systemctl --user is-active --quiet wingman-r3 </dev/null || systemd-run" in script
    assert "/bin/bash -lc 'scripts/wingman-desktop-launcher.sh r3'" in script
    assert "systemctl --user is-active --quiet wingman-r3" in script
    assert ADDRESS not in script


# -- the whole command -------------------------------------------------------------------------

class Runner:
    """Records each command; answers the peer's check, the deploy and the start."""

    def __init__(self, here="", peer_out="", deploy_rc=0, start_rc=0, unreachable=0):
        self.calls, self.here, self.peer_out = [], here, peer_out
        self.deploy_rc, self.start_rc, self.unreachable = deploy_rc, start_rc, unreachable

    def kinds(self):
        return [kind for kind, _ in self.calls]

    def __call__(self, cmd, **kw):
        if cmd[:2] == ["bash", "-s"]:
            kind, rc, out = "here", 0, self.here
        elif cmd[0] == "ssh":
            assert cmd[-4:] == [ADDRESS, "bash", "-l", "-s"]
            if self.unreachable:
                self.unreachable -= 1
                kind, rc, out = "unreachable", 255, ""
            elif "systemd-run" in kw["input"]:
                kind, rc, out = "start", self.start_rc, ""
            else:
                kind, rc, out = "peer", 0, self.peer_out
        elif cmd[1].endswith("fleet.py") and cmd[2] == "deploy":
            assert cmd[3:] == ["--host", "impulse"]
            kind, rc, out = "deploy", self.deploy_rc, ""
        else:
            raise AssertionError(f"unexpected command {cmd}")
        self.calls.append((kind, kw.get("input", "")))
        return subprocess.CompletedProcess(cmd, rc, out, "")


class Clock:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _start(tmp_path, capsys, runner, *args, team_name="bravo"):
    config = tmp_path / "config.yaml"
    shutil.copy(REPO / "wingman" / "config.yaml", config)
    (tmp_path / "config.local.yaml").write_text(yaml.safe_dump(_cfg(), allow_unicode=True))
    clock = Clock()
    rc = team.start(["start", team_name, *args], runner=runner, sleep=clock.sleep, clock=clock,
                    config_path=config)
    out, err = capsys.readouterr()
    assert ADDRESS not in out + err and "peer-address" not in out + err
    return rc, out, err, clock.sleeps


def test_a_team_starts_its_member_on_the_peer_and_hands_the_leader_to_make(tmp_path, capsys):
    runner = Runner()
    rc, out, err, _ = _start(tmp_path, capsys, runner)
    assert rc == 0
    assert out == "r1\n"                               # the Makefile runs it here
    assert runner.kinds() == ["here", "peer", "deploy", "start"]
    assert "team bravo: leader main (make r1) here, member acct2 (make r2) on impulse" in err
    assert "member started on impulse as unit wingman-r2" in err
    assert "wingman-desktop-launcher.sh r2" in runner.calls[-1][1]


def test_charlie_leads_with_r4_here_and_flies_r3_on_the_peer(tmp_path, capsys):
    """Operator, 2026-12-24: "'make charlie' where it flies 'make r4' on veda and 'make r3' on
    impulse"."""
    runner = Runner()
    rc, out, err, _ = _start(tmp_path, capsys, runner, team_name="charlie")
    assert (rc, out) == (0, "r4\n")
    assert runner.kinds() == ["here", "peer", "deploy", "start"]
    assert "team charlie: leader acct4 (make r4) here, member acct3 (make r3) on impulse" in err
    peer_check, start = runner.calls[1][1], runner.calls[-1][1]
    assert " - charlie acct3 " in peer_check
    assert "--setenv=WINGMAN_TEAM=charlie " in start and "launcher.sh r3" in start


def test_deploy_0_starts_the_team_without_the_deploy(tmp_path, capsys):
    runner = Runner()
    rc, out, _, _ = _start(tmp_path, capsys, runner, "--no-deploy", team_name="alpha")
    assert (rc, out) == (0, "r\n")
    assert runner.kinds() == ["here", "peer", "start"]


@pytest.mark.parametrize("runner, reached, says", [
    (Runner(here="proc 9 python -m wingman.main"), ["here"], "a session is running here"),
    (Runner(peer_out="proc 9 make -C /x r2\n"), ["here", "peer"],
     "impulse cannot fly team bravo's member: process 9"),
    (Runner(peer_out="refuse its config.local.yaml does not seat acct2\n"), ["here", "peer"],
     "does not seat acct2"),
    (Runner(deploy_rc=1), ["here", "peer", "deploy"], "DEPLOY=0 starts the team without it"),
    (Runner(start_rc=1), ["here", "peer", "deploy", "start"], "unit wingman-r2 is not running"),
])
def test_a_refusal_starts_no_leader_and_nothing_after_it(tmp_path, capsys, runner, reached, says):
    rc, out, err, _ = _start(tmp_path, capsys, runner)
    assert rc == 1 and out == ""                       # make runs no leader
    assert runner.kinds() == reached
    assert "team: not started: " in err and says in err


def test_a_peer_that_drops_out_of_mdns_is_tried_again(tmp_path, capsys):
    runner = Runner(unreachable=3)
    rc, out, err, sleeps = _start(tmp_path, capsys, runner)
    assert (rc, out) == (0, "r1\n")
    assert runner.kinds() == ["here", "unreachable", "unreachable", "unreachable", "peer",
                              "deploy", "start"]
    assert sleeps == [team.PEER_RETRY_S] * 3
    assert "impulse does not answer; trying again" in err


def test_a_peer_that_never_answers_is_refused_after_two_minutes(tmp_path, capsys):
    runner = Runner(unreachable=10**6)
    rc, out, err, sleeps = _start(tmp_path, capsys, runner)
    tries = int(team.PEER_WAIT_S / team.PEER_RETRY_S) + 1
    assert (rc, out) == (1, "")
    assert runner.kinds() == ["here"] + ["unreachable"] * tries
    assert sum(sleeps) == team.PEER_WAIT_S
    assert f"impulse did not answer ssh (exit 255) in 120s, {tries} tries" in err


# -- the make targets --------------------------------------------------------------------------

def test_make_alpha_bravo_and_charlie_hand_the_printed_leader_to_make():
    text = (REPO / "Makefile").read_text()
    recipe = text.split("\nalpha bravo charlie:\n", 1)[1].split("\n\n", 1)[0]
    assert "scripts/team.py start $@" in recipe
    assert "$(if $(filter 0,$(DEPLOY)),--no-deploy,)" in recipe
    assert "$(if $(HOST),--host $(HOST),)" in recipe
    assert "|| exit $$?" in recipe                      # a refusal runs no leader
    assert "exec $(CYCLE_MAKE) --no-print-directory $$leader WINGMAN_TEAM=$@ " in recipe
    assert "$(MAKE)" not in recipe                      # make -n must start nothing
    assert re.search(r"^\.PHONY: .*\balpha bravo charlie\b", text, re.M)


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
@pytest.mark.parametrize("name", ["alpha", "charlie"])
def test_make_n_of_a_team_starts_nothing(name):
    proc = subprocess.run(["make", "-n", name], capture_output=True, text=True, timeout=60,
                          cwd=REPO)
    assert proc.returncode == 0
    assert f"team.py start {name}" in proc.stdout
    assert f"WINGMAN_TEAM={name}" in proc.stdout
    assert "team: " not in proc.stdout + proc.stderr   # team.py did not run
