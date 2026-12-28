"""ADR 256: `make alpha`, `make bravo`, `make charlie`, `make delta`, `make epsilon` and `make
foxtrot`, a team's seats from one command.

    team.py start TEAM [--host H] [--no-deploy]

The team's seats come from `teams.roster` in the merged config: the leader flies on this
machine, and each member on a fleet peer of its own (Design 023's `fleet.pull.hosts`), the
one the roster names for it (ADR 267). A roster that names none means the only peer there
is, and `--host` names it, or another, for a team of two. Before anything starts, every
machine is checked: no wingman session, no `make r` loop and no wingman unit may be running
on any, each peer's own overlay must seat the team as this one does, with `teams.enabled` on,
and each machine must have a Proton build and its account's game folder where its own make
looks for them. A running session is never stopped.

Then this tree goes to each peer (`fleet.py deploy`; `--no-deploy` skips it), so every seat
flies the same code: a member's session applies it as it starts. Each member starts on its
peer in a systemd user unit, `wingman-<target>-<time>`, through the desktop launcher, as `make
<target>` there would. Last, the leader's make target goes to stdout, and the Makefile runs
it here in the foreground. Every seat gets the team's name in WINGMAN_TEAM, because an
account may sit in more than one team (D12).

Everything but that target goes to stderr. Like fleet.py, the output names hosts, targets
and states, never an address or a path outside the repository.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from wingman import fleet, machine_state, teams  # noqa: E402
from wingman.config_local import merge, read_overlay  # noqa: E402
from wingman.config_schema import assert_valid_config, schema_default  # noqa: E402

CONFIG = REPO / "wingman" / "config.yaml"

# The make target that flies each account (the Makefile's per-account run targets).
ACCOUNT_TARGETS = {"acct1": "r", teams.MAIN_ACCOUNT: "r1", "acct2": "r2", "acct3": "r3",
                   "acct4": "r4"}

# The Makefile's variable for the Wine prefix each of those targets launches the game in.
PREFIX_VARS = {"acct1": "WINE_PREFIX", teams.MAIN_ACCOUNT: "MAIN_PREFIX",
               "acct2": "ACCT2_PREFIX", "acct3": "ACCT3_PREFIX", "acct4": "ACCT4_PREFIX"}

# The peer's name drops out of mDNS in bursts (2026-12-23), so ssh is tried again, 5 s
# apart, for two minutes before the peer counts as unreachable. A failed try itself takes
# seconds (the name lookup), so the limit is a time, not a count.
PEER_WAIT_S = 120.0
PEER_RETRY_S = 5.0
SSH_UNREACHABLE = 255
START_SETTLE_S = 5.0          # a unit that fails at once (a launcher lock) is gone by then

# What counts as a running session on any machine. The patterns are bracketed so that
# no command line that carries them matches itself.
TEAM_TARGETS = machine_state.TEAM_TARGETS
UNIT_PATTERNS = " ".join(f"'wingman-{t}*.service'" for t in ("r", *TEAM_TARGETS))
BUSY_CHECK = r"""
pgrep -af '[w]ingman[.]main' | sed 's/^/proc /'
pgrep -af '[m]ake( .*)? r[1-4]?( |$)' | sed 's/^/proc /'
systemctl --user list-units UNIT_PATTERNS --state=active --no-legend --plain \
  </dev/null 2>/dev/null | sed 's/^/unit /'
true
""".replace("UNIT_PATTERNS", UNIT_PATTERNS)

# The peer's own overlay must seat the account as a member of the team, or the member flies
# solo while the leader's tries fail; and seat the whole team as this machine does, or the
# member turns its leader's invite down or readies before the party is full (ADR 267). Read
# with PyYAML alone: the peer's tree is the one it had before this deploy, which may predate
# this script.
ROSTER_CHECK = r"""
import sys
import yaml
team, account, leader, *members = sys.argv[1:]

def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return (yaml.safe_load(fh) or {}).get("teams") or {}
    except FileNotFoundError:
        return {}

shipped, local = load("wingman/config.yaml"), load("wingman/config.local.yaml")
enabled = local.get("enabled", shipped.get("enabled", False))
roster = {**(shipped.get("roster") or {}), **(local.get("roster") or {})}
names = {**(shipped.get("names") or {}), **(local.get("names") or {})}
entry = roster.get(team) or {}
seated = {entry.get("member"), *(entry.get("members") or {})} - {None}
if not enabled:
    print("refuse teams.enabled is off in its config.local.yaml")
elif account not in seated:
    print(f"refuse its config.local.yaml does not seat {account} as team {team}'s member")
elif entry.get("leader") != leader or seated != set(members):
    print(f"refuse its config.local.yaml gives team {team} other seats than this machine's")
elif not names.get(leader):
    print(f"refuse its config.local.yaml has no in-game name for {leader} in teams.names")
"""

# What `make rN` needs to launch the account's game, or the seats started before this one fly
# without it. Nothing else looks before the start: preflight only warns, and on 2026-12-25 a
# new machine passed the checks above with no folder for its account and only an ARM Proton
# build. The machine's own make says where it looks, so its tree and its PROTON_ROOT count.
# The e_machine field of an ELF file, bytes 18 and 19, is b7 00 for ARM.
GAME_CHECK = r"""
paths=$(ASK </dev/null 2>/dev/null)
proton=$(sed -n 's/^proton //p' <<<"$paths")
prefix=$(sed -n 's/^prefix //p' <<<"$paths")
if [ -z "$proton" ] || [ -z "$prefix" ]; then
  echo 'refuse its make did not say where it looks for Proton and the game folder'
else
  if [ ! -f "$proton/toolmanifest.vdf" ]; then
    echo "refuse it has no Proton build where make looks (${proton##*/}): start the game" \
      "once in Heroic, or set PROTON_ROOT (Job Aid 010, Step 4)"
  elif [ "$(uname -m)" = x86_64 ] &&
       [ "$(od -An -tx1 -j18 -N2 "$proton/files/bin/wineserver" 2>/dev/null)" = ' b7 00' ]; then
    echo "refuse its Proton build ${proton##*/} is for ARM, and it is an x86_64 machine" \
      "(Job Aid 010, Step 4)"
  fi
  if [ ! -f "$prefix/user.reg" ]; then
    echo "refuse it has no game folder ${prefix##*/} for ACCOUNT (Job Aid 014, Step 1)"
  fi
fi
"""


class TeamError(ValueError):
    """A reason not to start the leader. Nothing has been started when it is raised, but for
    the members its message names."""


def say(msg: str) -> None:
    print(f"team: {msg}", file=sys.stderr, flush=True)


def load_config(config_path: Path = CONFIG) -> dict:
    """The shipped config merged with this machine's overlay, validated as a live run
    validates it (CR-018-16)."""
    with open(config_path, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    overlay = read_overlay(config_path)
    merged = merge(cfg, overlay) if overlay else cfg
    assert_valid_config(merged, source=str(config_path))
    return merged


class Seats(NamedTuple):
    """A team's seats: the leader's account, and each member's with the fleet peer the roster
    names for it, or None."""

    team: str
    leader: str
    members: "dict[str, str | None]"


class Crew(NamedTuple):
    """One member's account and the machine it flies on."""

    account: str
    host: fleet.PullHost

    @property
    def target(self) -> str:
        return ACCOUNT_TARGETS[self.account]


def seats(cfg: dict, team: str) -> Seats:
    """`team`'s seats in `teams.roster`, or TeamError when a session started from them would
    not fly as that team."""
    section = cfg.get("teams") or {}
    roster = section.get("roster") or {}
    if team not in roster:
        listed = ", ".join(sorted(roster)) or "none"
        raise TeamError(f"teams.roster has no team {team!r} (it lists: {listed}); the roster "
                        "is the operator's, in wingman/config.local.yaml")
    entry = roster[team] or {}
    leader, members = entry.get(teams.LEADER), teams.members_of(entry)
    if not members:
        raise TeamError(f"team {team} has no member")
    for role, account in [(teams.LEADER, leader), *((teams.MEMBER, m) for m in members)]:
        if account not in ACCOUNT_TARGETS:
            raise TeamError(f"team {team}'s {role} {account!r} is no account a make target "
                            f"flies (known: {', '.join(sorted(ACCOUNT_TARGETS))})")
    if leader in members:
        raise TeamError(f"team {team} seats {leader} twice")
    if teams.find_seat(section, leader, team, warn=False) is None:
        raise TeamError(f"{leader} does not take team {team}'s leader seat: a member has no "
                        "name in teams.names")
    if not section.get("enabled", schema_default("teams.enabled")):
        raise TeamError("teams.enabled is off here, so the seats would fly solo")
    return Seats(team, leader, members)


def crew(cfg: dict, seats_: Seats, only: "str | None") -> "list[Crew]":
    """Each member with the machine it flies on: the one `only` names, else the one the
    roster names for it, else the only fleet peer there is."""
    fcfg = fleet.from_config(cfg)
    if not fcfg.enabled or not fcfg.pull_hosts:
        raise TeamError("a member flies on a fleet peer, and this machine has none: "
                        "fleet.enabled and fleet.pull.hosts in wingman/config.local.yaml "
                        "(Design 023)")
    if only and len(seats_.members) > 1:
        raise TeamError(f"HOST= names one machine, and team {seats_.team} has "
                        f"{len(seats_.members)} members: name each one's in teams.roster")
    found = []
    for account, named in seats_.members.items():
        if only or named:
            found.append(Crew(account, fcfg.host(only or named)))
        elif len(fcfg.pull_hosts) > 1:
            names = ", ".join(h.name for h in fcfg.pull_hosts)
            raise TeamError(f"fleet.pull.hosts lists {names}: name {account}'s in teams.roster "
                            f"(members: {{{account}: <name>}}), or with HOST=")
        else:
            found.append(Crew(account, fcfg.pull_hosts[0]))
    for i, member in enumerate(found):
        never = machine_state.not_on(member.target, member.host.name)
        if never:
            raise TeamError(f"team {seats_.team} seats it on {member.host.name}, but {never}")
        for other in found[:i]:
            if other.host.name == member.host.name:
                raise TeamError(f"team {seats_.team} puts {other.account} and {member.account} "
                                f"both on {member.host.name}: a machine flies one seat")
    return found


def ancestors(pid: "int | None" = None) -> "set[int]":
    """`pid` and every process above it: this command's own make and shell, which the busy
    check must not count."""
    pid = os.getpid() if pid is None else pid
    seen = set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            status = Path(f"/proc/{pid}/status").read_text()
        except OSError:
            break
        ppid = [line.split()[1] for line in status.splitlines() if line.startswith("PPid:")]
        pid = int(ppid[0]) if ppid else 0
    return seen


def own_unit(cgroup: "str | None" = None) -> "str | None":
    """The wingman unit this command runs in, which the busy check must not count either: the
    launcher starts a team in a unit of its own (Design 024)."""
    if cgroup is None:
        try:
            cgroup = Path("/proc/self/cgroup").read_text()
        except OSError:
            return None
    found = re.search(r"/(wingman-[^/\n]+[.]service)", cgroup)
    return found.group(1) if found else None


def busy(output: str, own: "set[int]" = frozenset(), unit: "str | None" = None) -> "list[str]":
    """What BUSY_CHECK found running, less the processes in `own` and the unit `unit`."""
    found = []
    for line in output.splitlines():
        kind, _, rest = line.partition(" ")
        if kind == "proc":
            pid, _, cmd = rest.strip().partition(" ")
            if pid.isdigit() and int(pid) not in own:
                found.append(f"process {pid}: {cmd[:80]}")
        elif kind == "unit" and rest.strip() and rest.split()[0] != unit:
            found.append(f"unit {rest.split()[0]}")
    return found


def refusals(output: str) -> "list[str]":
    return [line[len("refuse "):] for line in output.splitlines() if line.startswith("refuse ")]


def _checkout(host: fleet.PullHost) -> str:
    return '"$HOME"/' + shlex.quote(host.checkout_on_peer(REPO))


def game_check(account: str, *, in_unit: bool) -> str:
    """GAME_CHECK for `account`. `in_unit` asks make in a systemd user unit and a login shell,
    where unit_command launches it: a PROTON_ROOT in environment.d reaches a unit but not an
    ssh login, and one in ~/.bashrc reaches neither."""
    rule = (f"wingman-game-paths: ; $(info proton $(PROTON_ROOT))"
            f"$(info prefix $({PREFIX_VARS[account]}))@:")
    ask = shlex.join(["make", "-s", "--no-print-directory", f"--eval={rule}",
                      "wingman-game-paths"])
    if in_unit:
        ask = ("systemd-run --user --quiet --collect --wait --pipe "
               f"--property=WorkingDirectory=\"$PWD\" /bin/bash -lc {shlex.quote(ask)}")
    return GAME_CHECK.strip().replace("ASK", ask).replace("ACCOUNT", account)


def desktop_check(*, in_unit: bool) -> str:
    """The machine's own word on whether anything would draw its game (ADR 272): `refuse` lines
    from scripts/nested-display.py. `in_unit` asks where unit_command launches it, because an
    ssh login does not name the desktop. A tree without the command says nothing, and so does
    not refuse."""
    ask = "uv run --active python scripts/nested-display.py check"
    if in_unit:
        ask = ("systemd-run --user --quiet --collect --wait --pipe "
               f"--property=WorkingDirectory=\"$PWD\" /bin/bash -lc {shlex.quote(ask)}")
    return f"{ask} </dev/null 2>/dev/null | grep '^refuse '"


def peer_check_script(member: Crew, seats_: Seats) -> str:
    """The peer's check, as one bash script for its login shell (uv is on PATH only there)."""
    args = shlex.join([seats_.team, member.account, seats_.leader, *seats_.members])
    return "\n".join([
        f"cd {_checkout(member.host)} 2>/dev/null || {{ echo 'refuse its checkout is missing'; exit 0; }}",
        BUSY_CHECK.strip(),
        "test -x scripts/wingman-desktop-launcher.sh "
        "|| echo 'refuse its tree has no scripts/wingman-desktop-launcher.sh'",
        f"uv run --active python - {args} "
        "2>/dev/null <<'PY' || echo 'refuse its overlay could not be read'",
        ROSTER_CHECK.strip(),
        "PY",
        game_check(member.account, in_unit=True),
        desktop_check(in_unit=True),
        "exit 0",
    ]) + "\n"


def unit_name(target: str, now: "float | None" = None) -> str:
    """A unit name of this start's own. A game or an airspace build that outlives its unit
    (KillMode=process) keeps the unit loaded, and systemd refuses a second start under that
    name (measured 2026-12-25)."""
    return f"wingman-{target}-{time.strftime('%H%M%S', time.localtime(now))}"


def unit_command(target: str, unit: str, team: "str | None" = None) -> str:
    """The shell command that starts `target`'s desktop launcher in `unit`, from the checkout.
    KillMode=process: the unit's end must not kill a game that wingman left open on purpose, or
    the airspace build that `make r` leaves running."""
    seat = f"--setenv={shlex.quote(f'WINGMAN_TEAM={team}')} " if team else ""
    return (f"systemd-run --user --quiet --collect --unit={unit} {seat}"
            f"--property=KillMode=process --property=WorkingDirectory=\"$PWD\" /bin/bash -lc "
            f"{shlex.quote(f'scripts/wingman-desktop-launcher.sh {target}')} </dev/null")


def start_script(member: Crew, team: "str | None", unit: str) -> str:
    """Starts the member's target on its peer in a systemd user unit, for its team, through
    the desktop launcher (its lock refuses a second launcher), and says whether the unit is
    still running a moment later. The check just before found no unit running, so one that is
    running when this starts is this command's own, from a try whose ssh link dropped after
    the start. `unit` is therefore named once a start, not once a try."""
    return "\n".join([
        f"cd {_checkout(member.host)} || exit 1",
        f"systemctl --user is-active --quiet {unit} </dev/null || "
        f"{unit_command(member.target, unit, team)} || exit 1",
        f"sleep {START_SETTLE_S:g}",
        f"systemctl --user is-active --quiet {unit} </dev/null || exit 1",
    ]) + "\n"


def run_on_peer(host: fleet.PullHost, script: str, *, runner=subprocess.run,
                sleep=time.sleep, clock=time.monotonic, wait_s: float = PEER_WAIT_S):
    """`script` in the peer's login shell, over the operator's own ssh login, tried again
    for `wait_s` while ssh cannot reach the peer. Its output carries no address."""
    cmd = ["ssh", *fleet.ssh_options(), host.address, "bash", "-l", "-s"]
    deadline = clock() + wait_s
    tries = 0
    while True:
        proc = runner(cmd, input=script, capture_output=True, text=True, timeout=120)
        tries += 1
        if proc.returncode != SSH_UNREACHABLE:
            return proc
        if clock() >= deadline:
            raise TeamError(f"{host.name} did not answer ssh (exit {SSH_UNREACHABLE}) in "
                            f"{wait_s:.0f}s, {tries} tries")
        if tries == 1:
            say(f"{host.name} does not answer; trying again for {wait_s:.0f}s")
        sleep(PEER_RETRY_S)


def here_reasons(seats_: Seats, runner=subprocess.run, *,
                 in_unit: bool = False) -> "tuple[list[str], list[str]]":
    """What keeps the leader from flying here: what runs, and what its game lacks. `make
    <team>` flies the leader in its own environment, the launcher window in a unit."""
    script = "\n".join([BUSY_CHECK + game_check(seats_.leader, in_unit=in_unit),
                        desktop_check(in_unit=in_unit)]) + "\n"
    proc = runner(["bash", "-s"], input=script, capture_output=True, text=True,
                  timeout=60, cwd=str(REPO))
    return busy(proc.stdout, ancestors(), own_unit()), refusals(proc.stdout)


def check_here(seats_: Seats, runner=subprocess.run) -> None:
    running, refused = here_reasons(seats_, runner)
    if running:
        raise TeamError("a session is running here, and it is never stopped for a team: "
                        + "; ".join(running))
    if refused:
        raise TeamError(f"this machine cannot fly team {seats_.team}'s leader {seats_.leader}: "
                        + "; ".join(refused))


def peer_reasons(member: Crew, seats_: Seats, **kw) -> "tuple[list[str], list[str]]":
    """What keeps `member` from flying on its peer: what runs there, and what its overlay, its
    tree or its game refuses."""
    host = member.host
    proc = run_on_peer(host, peer_check_script(member, seats_), **kw)
    if proc.returncode != 0:
        raise TeamError(f"{host.name}'s check failed (exit {proc.returncode}): "
                        f"{fleet.first_error_line(proc.stderr)}")
    return busy(proc.stdout), refusals(proc.stdout)


def check_peer(member: Crew, seats_: Seats, **kw) -> None:
    running, refused = peer_reasons(member, seats_, **kw)
    if running or refused:
        raise TeamError(f"{member.host.name} cannot fly team {seats_.team}'s member {member.account}: "
                        + "; ".join(running + refused))


def deploy(host: fleet.PullHost, runner=subprocess.run) -> None:
    """This tree to the peer, so the member's session applies it as it starts."""
    proc = runner([sys.executable, str(REPO / "scripts" / "fleet.py"), "deploy", "--host",
                   host.name], cwd=str(REPO), stdout=sys.stderr, stderr=sys.stderr, check=False)
    if proc.returncode != 0:
        raise TeamError(f"the deploy to {host.name} failed, so the member would fly older "
                        "code than the leader; DEPLOY=0 starts the team without it")


def start_member(member: Crew, team: str, flying: "list[Crew]", **kw) -> None:
    """Start `member`. TeamError when it does not come up, naming the members `flying`
    already: they are left alone, and hold their lobbies for a leader that never comes."""
    unit = unit_name(member.target)
    try:
        proc = run_on_peer(member.host, start_script(member, team, unit), **kw)
        why = "" if proc.returncode == 0 else (f"unit {unit} is not running (see its journal "
                                               "there)")
    except (TeamError, OSError, subprocess.TimeoutExpired) as exc:
        why = str(exc)
    if not why:
        say(f"member {member.account} started on {member.host.name} as unit {unit}")
        return
    left = "".join(f"; {m.account} is flying on {m.host.name} (make {m.target}): "
                   "stop it by z in its own game before you start the team again"
                   for m in flying)
    raise TeamError(f"member {member.account} did not start on {member.host.name}: {why}{left}")


def start(argv=None, *, runner=subprocess.run, sleep=time.sleep, clock=time.monotonic,
          config_path: Path = CONFIG) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("start")
    p.add_argument("team")
    p.add_argument("--host")
    p.add_argument("--no-deploy", action="store_true")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(config_path)
        seats_ = seats(cfg, args.team)
        members = crew(cfg, seats_, args.host)
        leader_target = ACCOUNT_TARGETS[seats_.leader]
        say(f"team {seats_.team}: leader {seats_.leader} (make {leader_target}) here, "
            + ", ".join(f"member {m.account} (make {m.target}) on {m.host.name}"
                        for m in members))
        check_here(seats_, runner)
        for member in members:
            check_peer(member, seats_, runner=runner, sleep=sleep, clock=clock)
        if not args.no_deploy:
            for member in members:
                deploy(member.host, runner)
        for i, member in enumerate(members):
            start_member(member, seats_.team, members[:i], runner=runner, sleep=sleep,
                         clock=clock)
    except (TeamError, ValueError, OSError, subprocess.TimeoutExpired,
            yaml.YAMLError) as exc:      # ValueError: ConfigError and FleetConfigError
        say(f"not started: {exc}")
        return 1
    say("z or Ctrl-C here stops only the leader; a member stops by z in its own game.")
    print(leader_target, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(start())
