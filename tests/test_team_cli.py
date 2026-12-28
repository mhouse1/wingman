"""ADR 256: `make alpha`, `make bravo`, `make charlie` and `make delta` (scripts/team.py), a
team's seats from one command. Nothing here reaches a peer or starts a session: ssh, the deploy
and the local busy check go to a recording runner."""

import fnmatch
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
THIRD = "operator@third-peer-address.example"
# ADR 267: a team of three, a seat a machine.
DELTA = {"delta": {"leader": "acct1", "members": {"acct2": "impulse", "acct3": "third"}}}
EPSILON = {"epsilon": {"leader": "main", "members": {"acct4": "impulse", "acct3": "third"}}}
FOXTROT = {"foxtrot": {"leader": "acct1", "members": {"acct4": "impulse", "acct2": "third"}}}
TWO_PEERS = [{"name": "impulse", "address": ADDRESS, "checkout": "dev/wingman"},
             {"name": "third", "address": THIRD, "checkout": "dev/wingman"}]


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


def test_the_game_check_looks_in_the_prefix_each_target_flies():
    text = (REPO / "Makefile").read_text()
    assert re.search(r"^WINE_PREFIX +\?= \$\(ACCT1_PREFIX\)$", text, re.M)      # make r
    assert set(team.PREFIX_VARS) == set(team.ACCOUNT_TARGETS)
    for account, target in team.ACCOUNT_TARGETS.items():
        if target != "r":
            assert f"\n{target}: WINE_PREFIX := $({team.PREFIX_VARS[account]})\n" in text


@pytest.mark.parametrize("name, leader, member", [("alpha", "r", "r3"), ("bravo", "r1", "r2"),
                                                  ("charlie", "r4", "r3")])
def test_a_teams_seats_come_from_the_roster(name, leader, member):
    """acct3 is the member of alpha and of charlie."""
    seats = team.seats(_cfg(), name)
    assert team.ACCOUNT_TARGETS[seats.leader] == leader
    assert [team.ACCOUNT_TARGETS[m] for m in seats.members] == [member]


def test_deltas_seats_are_r_r2_and_r3_a_machine_each():
    """Operator, 2026-12-25: "delta team which runs 'make r' , r2, r3 a 3 member team"."""
    cfg = _cfg(roster=DELTA, hosts=TWO_PEERS)
    seats = team.seats(cfg, "delta")
    assert team.ACCOUNT_TARGETS[seats.leader] == "r"
    assert [(m.target, m.host.name) for m in team.crew(cfg, seats, None)] == [
        ("r2", "impulse"), ("r3", "third")]


def test_epsilons_seats_are_r1_here_r4_on_impulse_and_r3_on_the_third_machine():
    """Operator, 2026-12-26: "team Epsilon made up of r1 on veda, r4 on impulse, r3 on" the
    third machine."""
    cfg = _cfg(roster=EPSILON, hosts=TWO_PEERS)
    seats = team.seats(cfg, "epsilon")
    assert team.ACCOUNT_TARGETS[seats.leader] == "r1"
    assert [(m.target, m.host.name) for m in team.crew(cfg, seats, None)] == [
        ("r4", "impulse"), ("r3", "third")]


def test_foxtrots_seats_are_r_here_r4_on_impulse_and_r2_on_the_third_machine():
    """Operator, 2026-12-28: "implement team foxtrot with R on veda, R4 on impulse, R2 on" the
    third machine."""
    cfg = _cfg(roster=FOXTROT, hosts=TWO_PEERS)
    seats = team.seats(cfg, "foxtrot")
    assert team.ACCOUNT_TARGETS[seats.leader] == "r"
    assert [(m.target, m.host.name) for m in team.crew(cfg, seats, None)] == [
        ("r4", "impulse"), ("r2", "third")]


def test_a_team_seats_r4_on_the_third_machine_unless_it_is_kept_elsewhere(monkeypatch):
    """Operator, 2026-12-28: R4 flies there too. It was on VEDA and impulse only."""
    cfg = _cfg(roster={"epsilon": {"leader": "main", "members": {"acct4": "third",
                                                                "acct3": "impulse"}}},
               hosts=TWO_PEERS)
    crew = team.crew(cfg, team.seats(cfg, "epsilon"), None)
    assert ("r4", "third") in [(m.target, m.host.name) for m in crew]
    monkeypatch.setitem(team.machine_state.ONLY_ON, "r4", ("veda", "impulse"))
    with pytest.raises(team.TeamError, match="on third, but R4 flies on veda and impulse only"):
        team.crew(cfg, team.seats(cfg, "epsilon"), None)


def test_the_makefile_keeps_r4_to_no_machine():
    """ONLY_ON's other half, until 2026-12-28. A rule in one place alone would not hold."""
    assert team.machine_state.ONLY_ON == {}
    assert "\nr4: ensure-virtual-desktop r\n" in (REPO / "Makefile").read_text()


@pytest.mark.parametrize("cfg, team_name, says", [
    (_cfg(), "delta", "no team 'delta' (it lists: alpha, bravo, charlie)"),
    (_cfg(roster={"alpha": {"leader": "acct9", "member": "acct3"}}), "alpha",
     "leader 'acct9' is no account"),
    (_cfg(roster={"alpha": {"leader": "acct1"}}), "alpha", "team alpha has no member"),
    (_cfg(roster={"delta": {"leader": "acct1", "members": {"acct2": "impulse", "r3": "third"}}}),
     "delta", "member 'r3' is no account"),
    (_cfg(roster={"alpha": {"leader": "acct1", "member": "acct1"}}), "alpha", "twice"),
    (_cfg(names={}), "alpha", "acct1 does not take team alpha's leader seat"),
    (_cfg(enabled=False), "alpha", "teams.enabled is off here"),
])
def test_a_team_that_would_not_fly_as_one_is_refused(cfg, team_name, says):
    with pytest.raises(team.TeamError, match=re.escape(says)):
        team.seats(cfg, team_name)


# -- the peer ----------------------------------------------------------------------------------

def _hosts(cfg, team_name="alpha", only=None):
    return [m.host.name for m in team.crew(cfg, team.seats(cfg, team_name), only)]


def _crew(cfg, team_name="alpha"):
    seats = team.seats(cfg, team_name)
    return team.crew(cfg, seats, None)[0], seats


def test_the_member_flies_on_the_one_fleet_peer():
    assert _hosts(_cfg()) == ["impulse"]


def test_a_machine_with_no_fleet_peer_is_refused():
    with pytest.raises(team.TeamError, match="fleet.pull.hosts"):
        _hosts(_cfg(fleet_on=False))
    with pytest.raises(team.TeamError, match="fleet.pull.hosts"):
        _hosts(_cfg(hosts=[]))


def test_with_two_peers_the_roster_or_host_names_the_members():
    with pytest.raises(team.TeamError, match=re.escape(
            "fleet.pull.hosts lists impulse, third: name acct3's in teams.roster "
            "(members: {acct3: <name>}), or with HOST=")):
        _hosts(_cfg(hosts=TWO_PEERS))
    assert _hosts(_cfg(hosts=TWO_PEERS), only="third") == ["third"]
    named = _cfg(hosts=TWO_PEERS, roster={"alpha": {"leader": "acct1",
                                                    "members": {"acct3": "impulse"}}})
    assert _hosts(named) == ["impulse"]
    assert _hosts(named, only="third") == ["third"]             # HOST= wins for one evening
    with pytest.raises(ValueError, match="names no host 'nope'"):
        _hosts(_cfg(hosts=TWO_PEERS), only="nope")


def test_a_team_of_three_needs_a_machine_a_member_and_takes_no_host():
    cfg = _cfg(roster=DELTA, hosts=TWO_PEERS)
    with pytest.raises(team.TeamError, match="HOST= names one machine, and team delta has 2"):
        _hosts(cfg, "delta", only="third")
    with pytest.raises(ValueError, match="names no host 'third'"):
        _hosts(_cfg(roster=DELTA), "delta")                     # not in fleet.pull.hosts yet
    both = {"delta": {"leader": "acct1", "members": {"acct2": "third", "acct3": "third"}}}
    with pytest.raises(team.TeamError, match="acct2 and acct3 both on third"):
        _hosts(_cfg(roster=both, hosts=TWO_PEERS), "delta")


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


def test_the_busy_check_leaves_out_the_unit_it_runs_in():
    """The launcher starts a team in a unit, and team.py runs inside it (Design 024)."""
    unit = team.own_unit("0::/user.slice/user@1000.service/app.slice/wingman-alpha-101010.service\n")
    assert unit == "wingman-alpha-101010.service"
    out = f"unit {unit} loaded active running\nunit wingman-r3-090909.service loaded active\n"
    assert team.busy(out, unit=unit) == ["unit wingman-r3-090909.service"]
    assert team.own_unit("0::/user.slice/app-gnome-org.wingman.Launcher-1.scope\n") is None


def test_the_busy_check_asks_for_every_targets_units_and_not_the_fleet_timers():
    asked = re.search(r"list-units (.*) --state", team.BUSY_CHECK).group(1)
    globs = [g.strip("'") for g in asked.split()]
    for target in (*team.ACCOUNT_TARGETS.values(), *team.TEAM_TARGETS):
        name = team.unit_name(target) + ".service"
        assert any(fnmatch.fnmatch(name, g) for g in globs), name
    assert not any(fnmatch.fnmatch("wingman-fleet-pull.service", g) for g in globs)


def test_two_starts_of_one_target_get_two_units():
    """A game that outlives its unit keeps the unit loaded, and systemd refuses its name."""
    assert team.unit_name("r3", 0) != team.unit_name("r3", 60)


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

def test_the_desktop_check_passes_on_refusals_only(tmp_path):
    """ADR 272. A tree without the command prints argparse's complaint, which refuses nothing."""
    (tmp_path / "scripts").mkdir()
    script = tmp_path / "scripts" / "nested-display.py"
    env = {**os.environ, "PATH": f"{_fake_bin(tmp_path)}:{os.environ['PATH']}"}
    for body, expected in (("print('noise'); print('refuse no monitor')", ["no monitor"]),
                           ("import sys; sys.exit('invalid choice')", [])):
        script.write_text(body)
        for in_unit in (False, True):
            proc = subprocess.run(["bash", "-s"], input=team.desktop_check(in_unit=in_unit) + "\n",
                                  capture_output=True, text=True, cwd=tmp_path, env=env)
            assert team.refusals(proc.stdout) == expected


def _fake_bin(tmp_path, pgrep_out="", units=""):
    """`uv`, `pgrep`, `systemctl` and `systemd-run` for the peer script: uv runs this
    interpreter, the next two print what a busy peer would, and the last runs its command as
    the user manager would, with the PROTON_ROOT of environment.d."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tools = {
        "uv": f'#!/bin/sh\nshift 3\nexec "{sys.executable}" "$@"\n',
        "pgrep": f"#!/bin/sh\ncase \"$2\" in *ingman*) printf '%s\\n' '{pgrep_out}';; esac\n",
        "systemctl": f"#!/bin/sh\nprintf '%s\\n' '{units}'\n",
        "systemd-run": ("#!/bin/sh\nwhile [ \"$1\" != /bin/bash ]; do shift; done\n"
                        "[ -z \"$UNIT_PROTON\" ] || export PROTON_ROOT=\"$UNIT_PROTON\"\n"
                        "exec \"$@\"\n"),
    }
    for name, body in tools.items():
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return bin_dir


PROTON_DIR = ".var/app/com.heroicgameslauncher.hgl/config/heroic/tools/proton"
ELF = {"x86": b"\x7fELF".ljust(18, b"\0") + b"\x3e\0", "arm": b"\x7fELF".ljust(18, b"\0") + b"\xb7\0"}


def _give_game(home, builds=(("GE-Proton-latest", "x86"),), accounts=("acct1", "acct2", "acct3")):
    for name, arch in builds:
        server = home / PROTON_DIR / name / "files" / "bin" / "wineserver"
        server.parent.mkdir(parents=True)
        server.write_bytes(ELF[arch])
        (home / PROTON_DIR / name / "toolmanifest.vdf").touch()
    for account in accounts:
        prefix = home / "Games" / "Heroic" / "Prefixes" / f"Metalstorm-{account}"
        prefix.mkdir(parents=True)
        (prefix / "user.reg").touch()


def _game_env(home, **extra):
    """This run's environment, less what a `make test` or its operator set for make."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("MAKEFLAGS", "MAKELEVEL", "MFLAGS", "PROTON_ROOT", "WINE_PREFIX")
           and not k.endswith("_PREFIX")}
    return {**env, "HOME": str(home), **extra}


def _peer_home(tmp_path, overlay):
    home = tmp_path / "home"
    co = home / "dev" / "wingman"
    (co / "wingman").mkdir(parents=True)
    shutil.copy(REPO / "Makefile", co / "Makefile")
    (co / "scripts").mkdir()
    launcher = co / "scripts" / "wingman-desktop-launcher.sh"
    launcher.write_text("#!/bin/sh\n")
    launcher.chmod(0o755)
    (co / "wingman" / "config.yaml").write_text(yaml.safe_dump({"teams": {"enabled": False}}))
    if overlay is not None:
        (co / "wingman" / "config.local.yaml").write_text(yaml.safe_dump(overlay))
    return home


def _run_peer_script(tmp_path, overlay, team_name="alpha", cfg=None, game=None, unit_proton="",
                     **busy):
    if shutil.which("make") is None:
        pytest.skip("make not installed")
    home = _peer_home(tmp_path, overlay)
    _give_game(home, **(game or {}))
    script = team.peer_check_script(*_crew(cfg or _cfg(), team_name))
    env = _game_env(home, UNIT_PROTON=unit_proton and str(home / PROTON_DIR / unit_proton),
                    PATH=f"{_fake_bin(tmp_path, **busy)}{os.pathsep}{os.environ['PATH']}")
    proc = subprocess.run(["bash", "-s"], input=script, capture_output=True, text=True,
                          env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return team.busy(proc.stdout) + team.refusals(proc.stdout)


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_the_peer_check_passes_a_free_peer_whose_overlay_seats_the_member(tmp_path):
    overlay = {"teams": {"enabled": True, "names": {"acct1": "x"},
                         "roster": {"alpha": {"leader": "acct1", "member": "acct3"}}}}
    assert _run_peer_script(tmp_path, overlay) == []


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
@pytest.mark.parametrize("entry, says", [
    ({"leader": "acct1", "members": {"acct3": "any", "acct2": "name"}}, None),
    # The two ways an overlay from before ADR 267, or one half edited, lets the team down.
    ({"leader": "acct1", "member": "acct2"}, "gives team delta other seats than this machine's"),
    ({"leader": "main", "members": {"acct2": "a", "acct3": "b"}}, "other seats"),
    ({"leader": "acct1", "member": "acct3"}, "does not seat acct2 as team delta's member"),
])
def test_the_peer_check_wants_the_same_three_seats_on_every_machine(tmp_path, entry, says):
    """A member that knows of two seats readies as soon as the leader's in, and one that knows
    another leader rejects the invite."""
    overlay = {"teams": {"enabled": True, "names": {"acct1": "x"}, "roster": {"delta": entry}}}
    found = _run_peer_script(tmp_path, overlay, "delta",
                             cfg=_cfg(roster=DELTA, hosts=TWO_PEERS))
    assert found == [] if says is None else (len(found) == 1 and says in found[0]), found


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
@pytest.mark.parametrize("overlay, says", [
    ({"teams": {"enabled": True, "roster": {"bravo": {"leader": "main", "member": "acct2"}}}},
     "does not seat acct3 as team alpha's member"),
    ({"teams": {"roster": {"alpha": {"leader": "acct1", "member": "acct3"}}}},
     "teams.enabled is off"),
    ({"teams": {"enabled": True, "roster": {"alpha": {"leader": "acct1", "member": "acct3"}}}},
     "has no in-game name for acct1 in teams.names"),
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
    overlay = {"teams": {"enabled": True, "names": {"acct1": "x"},
                         "roster": {"alpha": {"leader": "acct1", "member": "acct3"}}}}
    found = _run_peer_script(tmp_path, overlay, pgrep_out="77 python -m wingman.main",
                             units="wingman-r2.service loaded active running")
    assert found == ["process 77: python -m wingman.main", "unit wingman-r2.service"]


ALPHA = {"teams": {"enabled": True, "names": {"acct1": "x"},
                   "roster": {"alpha": {"leader": "acct1", "member": "acct3"}}}}
NO_PROTON = "no Proton build where make looks (GE-Proton-latest)"


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
@pytest.mark.parametrize("game, unit_proton, says", [
    ({"builds": []}, "", [NO_PROTON]),
    ({"builds": [("Proton-CachyOS-latest", "x86")]}, "", []),
    # A build under its own name counts once PROTON_ROOT names it where a unit sees it.
    ({"builds": [("GE-Proton11-19-x86_64", "x86")]}, "", [NO_PROTON]),
    ({"builds": [("GE-Proton11-19-x86_64", "x86")]}, "GE-Proton11-19-x86_64", []),
    ({"accounts": ["acct1", "acct2"]}, "", ["no game folder Metalstorm-acct3 for acct3"]),
    # The third machine on 2026-12-25: its folder missing, and only an ARM build.
    ({"builds": [("GE-Proton11-7-aarch64", "arm")], "accounts": []}, "",
     [NO_PROTON, "no game folder Metalstorm-acct3 for acct3"]),
])
def test_the_peer_check_refuses_a_peer_whose_game_would_not_launch(
        tmp_path, game, unit_proton, says):
    found = _run_peer_script(tmp_path, ALPHA, game=game, unit_proton=unit_proton)
    assert len(found) == len(says) and all(s in f for s, f in zip(says, found, strict=True)), found
    assert str(tmp_path) not in "".join(found)


@pytest.mark.skipif(os.uname().machine != "x86_64", reason="an ARM build is wrong only on x86_64")
def test_an_arm_proton_build_is_refused_even_when_proton_root_names_it(tmp_path):
    found = _run_peer_script(tmp_path, ALPHA, game={"builds": [("GE-Proton11-7-aarch64", "arm")]},
                             unit_proton="GE-Proton11-7-aarch64")
    assert len(found) == 1 and "GE-Proton11-7-aarch64 is for ARM" in found[0]


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
def test_a_machine_whose_make_does_not_answer_is_refused(tmp_path):
    proc = subprocess.run(["bash", "-s"], input=team.game_check("acct3", in_unit=False),
                          capture_output=True, text=True, cwd=tmp_path, timeout=60,
                          env=_game_env(tmp_path))
    assert "did not say where it looks" in proc.stdout       # no Makefile in this folder


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
def test_the_leaders_own_machine_is_checked_for_its_game_too(tmp_path):
    """In this command's own environment, where make flies the leader."""
    _give_game(tmp_path, accounts=["acct3"])
    env = _game_env(tmp_path)

    def runner(cmd, **kw):
        for elsewhere in (team.BUSY_CHECK, team.desktop_check(in_unit=False)):
            kw["input"] = kw["input"].replace(elsewhere, "")   # this machine's, not this test's
        return subprocess.run(cmd, env=env, **kw)
    seats = team.seats(_cfg(), "alpha")
    assert team.here_reasons(seats, runner) == (
        [], ["it has no game folder Metalstorm-acct1 for acct1 (Job Aid 014, Step 1)"])
    with pytest.raises(team.TeamError, match="this machine cannot fly team alpha's leader acct1"):
        team.check_here(seats, runner)


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_the_start_script_runs_the_launcher_in_its_own_unit():
    script = team.start_script(_crew(_cfg(), "charlie")[0], "charlie", "wingman-r3-101010")
    assert subprocess.run(["bash", "-n"], input=script, text=True).returncode == 0
    assert '--unit=wingman-r3-101010 ' in script and "--collect" in script
    assert "--setenv=WINGMAN_TEAM=charlie " in script      # r3 flies for alpha too
    # A try whose ssh link dropped after the start must not start a second unit.
    assert "systemctl --user is-active --quiet wingman-r3-101010 </dev/null || systemd-run" in script
    assert "/bin/bash -lc 'scripts/wingman-desktop-launcher.sh r3'" in script
    # systemd's default would kill a game left open on purpose with the unit (Design 024).
    assert "--property=KillMode=process " in script
    assert ADDRESS not in script


# -- the whole command -------------------------------------------------------------------------

class Runner:
    """Records each command; answers the peer's check, the deploy and the start."""

    def __init__(self, here="", peer_out="", deploy_rc=0, start_rc=0, unreachable=0,
                 fails_on=None):
        self.calls, self.here, self.peer_out = [], here, peer_out
        self.deploy_rc, self.start_rc, self.unreachable = deploy_rc, start_rc, unreachable
        self.fails_on = fails_on            # the one address `peer_out` and `start_rc` are for
        self.on = []                        # the machine each command went to

    def kinds(self):
        return [kind for kind, _ in self.calls]

    def steps(self):
        return list(zip(self.kinds(), self.on, strict=True))

    def __call__(self, cmd, **kw):
        on = "here"
        if cmd[:2] == ["bash", "-s"]:
            kind, rc, out = "here", 0, self.here
        elif cmd[0] == "ssh":
            assert cmd[-4] in (ADDRESS, THIRD) and cmd[-3:] == ["bash", "-l", "-s"]
            on = {ADDRESS: "impulse", THIRD: "third"}[cmd[-4]]
            bad = self.fails_on in (None, cmd[-4])
            if self.unreachable:
                self.unreachable -= 1
                kind, rc, out = "unreachable", 255, ""
            elif "wingman-desktop-launcher.sh r" in kw["input"]:
                kind, rc, out = "start", self.start_rc if bad else 0, ""
            else:
                kind, rc, out = "peer", 0, self.peer_out if bad else ""
        elif cmd[1].endswith("fleet.py") and cmd[2] == "deploy":
            assert cmd[3] == "--host" and cmd[4] in ("impulse", "third") and len(cmd) == 5
            kind, rc, out, on = "deploy", self.deploy_rc, "", cmd[4]
        else:
            raise AssertionError(f"unexpected command {cmd}")
        self.calls.append((kind, kw.get("input", "")))
        self.on.append(on)
        return subprocess.CompletedProcess(cmd, rc, out, "")


class Clock:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _start(tmp_path, capsys, runner, *args, team_name="bravo", cfg=None):
    config = tmp_path / "config.yaml"
    shutil.copy(REPO / "wingman" / "config.yaml", config)
    (tmp_path / "config.local.yaml").write_text(yaml.safe_dump(cfg or _cfg(), allow_unicode=True))
    clock = Clock()
    rc = team.start(["start", team_name, *args], runner=runner, sleep=clock.sleep, clock=clock,
                    config_path=config)
    out, err = capsys.readouterr()
    assert ADDRESS not in out + err and THIRD not in out + err and "peer-address" not in out + err
    return rc, out, err, clock.sleeps


def test_a_team_starts_its_member_on_the_peer_and_hands_the_leader_to_make(tmp_path, capsys):
    runner = Runner()
    rc, out, err, _ = _start(tmp_path, capsys, runner)
    assert rc == 0
    assert out == "r1\n"                               # the Makefile runs it here
    assert runner.kinds() == ["here", "peer", "deploy", "start"]
    assert "team bravo: leader main (make r1) here, member acct2 (make r2) on impulse" in err
    assert "member acct2 started on impulse as unit wingman-r2" in err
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
    assert " - charlie acct3 acct4 acct3 " in peer_check        # its seat, the leader, the members
    assert "--setenv=WINGMAN_TEAM=charlie " in start and "launcher.sh r3" in start


def test_delta_checks_both_peers_before_it_deploys_and_starts_either(tmp_path, capsys):
    runner = Runner()
    rc, out, err, _ = _start(tmp_path, capsys, runner, team_name="delta",
                             cfg=_cfg(roster=DELTA, hosts=TWO_PEERS))
    assert (rc, out) == (0, "r\n")
    assert runner.steps() == [("here", "here"), ("peer", "impulse"), ("peer", "third"),
                              ("deploy", "impulse"), ("deploy", "third"),
                              ("start", "impulse"), ("start", "third")]
    assert ("team delta: leader acct1 (make r) here, member acct2 (make r2) on impulse, "
            "member acct3 (make r3) on third") in err
    starts = [script for kind, script in runner.calls if kind == "start"]
    assert "launcher.sh r2" in starts[0] and "launcher.sh r3" in starts[1]
    assert all("--setenv=WINGMAN_TEAM=delta " in script for script in starts)


def test_a_busy_third_machine_starts_nothing_anywhere(tmp_path, capsys):
    runner = Runner(peer_out="proc 9 python -m wingman.main\n", fails_on=THIRD)
    rc, out, err, _ = _start(tmp_path, capsys, runner, team_name="delta",
                             cfg=_cfg(roster=DELTA, hosts=TWO_PEERS))
    assert (rc, out) == (1, "") and runner.kinds() == ["here", "peer", "peer"]
    assert "third cannot fly team delta's member acct3: process 9" in err


def test_a_member_that_does_not_start_names_the_one_already_flying(tmp_path, capsys):
    """The first member is up and holds its lobby for a leader that never comes. Nothing stops
    a session but its operator, so the refusal says where it is."""
    runner = Runner(start_rc=1, fails_on=THIRD)
    rc, out, err, _ = _start(tmp_path, capsys, runner, team_name="delta",
                             cfg=_cfg(roster=DELTA, hosts=TWO_PEERS))
    assert (rc, out) == (1, "") and runner.kinds()[-2:] == ["start", "start"]
    assert re.search(r"member acct3 did not start on third: unit wingman-r3-\d+ is not running", err)
    assert "acct2 is flying on impulse (make r2): stop it by z in its own game" in err


def test_deploy_0_starts_the_team_without_the_deploy(tmp_path, capsys):
    runner = Runner()
    rc, out, _, _ = _start(tmp_path, capsys, runner, "--no-deploy", team_name="alpha")
    assert (rc, out) == (0, "r\n")
    assert runner.kinds() == ["here", "peer", "start"]


@pytest.mark.parametrize("runner, reached, says", [
    (Runner(here="proc 9 python -m wingman.main"), ["here"], "a session is running here"),
    (Runner(here="refuse it has no game folder X for main\n"), ["here"],
     "this machine cannot fly team bravo's leader main: it has no game folder X"),
    (Runner(peer_out="refuse it has no game folder X for acct2\n"), ["here", "peer"],
     "impulse cannot fly team bravo's member acct2: it has no game folder X"),
    (Runner(peer_out="proc 9 make -C /x r2\n"), ["here", "peer"],
     "impulse cannot fly team bravo's member acct2: process 9"),
    (Runner(peer_out="refuse its config.local.yaml does not seat acct2\n"), ["here", "peer"],
     "does not seat acct2"),
    (Runner(deploy_rc=1), ["here", "peer", "deploy"], "DEPLOY=0 starts the team without it"),
    (Runner(start_rc=1), ["here", "peer", "deploy", "start"],
     "member acct2 did not start on impulse: unit wingman-r2-"),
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

def test_make_alpha_to_foxtrot_hand_the_printed_leader_to_make():
    text = (REPO / "Makefile").read_text()
    recipe = text.split("\nalpha bravo charlie delta epsilon foxtrot:\n", 1)[1].split("\n\n", 1)[0]
    assert "scripts/team.py start $@" in recipe
    assert "$(if $(filter 0,$(DEPLOY)),--no-deploy,)" in recipe
    assert "$(if $(HOST),--host $(HOST),)" in recipe
    assert "|| exit $$?" in recipe                      # a refusal runs no leader
    assert "exec $(CYCLE_MAKE) --no-print-directory $$leader WINGMAN_TEAM=$@ " in recipe
    assert "$(MAKE)" not in recipe                      # make -n must start nothing
    assert re.search(r"^\.PHONY: .*\balpha bravo charlie delta epsilon foxtrot\b", text, re.M)


@pytest.mark.skipif(shutil.which("make") is None, reason="make not installed")
@pytest.mark.parametrize("name", ["alpha", "delta", "epsilon", "foxtrot"])
def test_make_n_of_a_team_starts_nothing(name):
    proc = subprocess.run(["make", "-n", name], capture_output=True, text=True, timeout=60,
                          cwd=REPO)
    assert proc.returncode == 0
    assert f"team.py start {name}" in proc.stdout
    assert f"WINGMAN_TEAM={name}" in proc.stdout
    assert "team: " not in proc.stdout + proc.stderr   # team.py did not run
