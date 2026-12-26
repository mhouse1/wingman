"""ADR 256: `make alpha`, `make bravo` and `make charlie`, a team's two seats from one command.

    team.py start TEAM [--host H] [--no-deploy]

The team's seats come from `teams.roster` in the merged config: the leader flies on this
machine, the member on the fleet peer (Design 023's `fleet.pull.hosts`; `--host` names it
when the list has more than one). Before anything starts, both machines are checked: no
wingman session, no `make r` loop and no wingman unit may be running on either, and the
peer's own overlay must seat that account as the team's member with `teams.enabled` on. A
running session is never stopped.

Then this tree goes to the peer (`fleet.py deploy`; `--no-deploy` skips it), so both seats
fly the same code: the member's session applies it as it starts. The member starts on the
peer in a systemd user unit, `wingman-<target>`, through the desktop launcher, as `make
<target>` there would. Last, the leader's make target goes to stdout, and the Makefile runs
it here in the foreground. Both seats get the team's name in WINGMAN_TEAM, because an account
may sit in more than one team (D12).

Everything but that target goes to stderr. Like fleet.py, the output names hosts, targets
and states, never an address or a path outside the repository.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from wingman import fleet, teams  # noqa: E402
from wingman.config_local import merge, read_overlay  # noqa: E402
from wingman.config_schema import assert_valid_config, schema_default  # noqa: E402

CONFIG = REPO / "wingman" / "config.yaml"

# The make target that flies each account (the Makefile's per-account run targets).
ACCOUNT_TARGETS = {"acct1": "r", teams.MAIN_ACCOUNT: "r1", "acct2": "r2", "acct3": "r3",
                   "acct4": "r4"}

# The peer's name drops out of mDNS in bursts (2026-12-23), so ssh is tried again, 5 s
# apart, for two minutes before the peer counts as unreachable. A failed try itself takes
# seconds (the name lookup), so the limit is a time, not a count.
PEER_WAIT_S = 120.0
PEER_RETRY_S = 5.0
SSH_UNREACHABLE = 255
START_SETTLE_S = 5.0          # a unit that fails at once (a launcher lock) is gone by then

# What counts as a running session on either machine. The patterns are bracketed so that
# no command line that carries them matches itself.
BUSY_CHECK = r"""
pgrep -af '[w]ingman[.]main' | sed 's/^/proc /'
pgrep -af '[m]ake( .*)? r[1-4]?( |$)' | sed 's/^/proc /'
systemctl --user list-units 'wingman-r*.service' --state=active --no-legend --plain \
  </dev/null 2>/dev/null | sed 's/^/unit /'
true
"""

# The peer's own overlay must seat the account as the team's member, or the member flies
# solo while the leader's tries fail. Read with PyYAML alone: the peer's tree is the one
# it had before this deploy, which may predate this script.
ROSTER_CHECK = r"""
import sys
import yaml
team, account = sys.argv[1], sys.argv[2]

def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return (yaml.safe_load(fh) or {}).get("teams") or {}
    except FileNotFoundError:
        return {}

shipped, local = load("wingman/config.yaml"), load("wingman/config.local.yaml")
enabled = local.get("enabled", shipped.get("enabled", False))
roster = {**(shipped.get("roster") or {}), **(local.get("roster") or {})}
if not enabled:
    print("refuse teams.enabled is off in its config.local.yaml")
elif (roster.get(team) or {}).get("member") != account:
    print(f"refuse its config.local.yaml does not seat {account} as team {team}'s member")
"""


class TeamError(Exception):
    """A reason not to start the team; nothing has been started when it is raised."""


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


class Seats:
    """A team's two seats: each one's account and the make target that flies it."""

    def __init__(self, team: str, leader: str, member: str):
        self.team, self.leader, self.member = team, leader, member
        self.leader_target = ACCOUNT_TARGETS[leader]
        self.member_target = ACCOUNT_TARGETS[member]


def seats(cfg: dict, team: str) -> Seats:
    """`team`'s seats in `teams.roster`, or TeamError when a session started from them would
    not fly as that team."""
    section = cfg.get("teams") or {}
    roster = section.get("roster") or {}
    if team not in roster:
        listed = ", ".join(sorted(roster)) or "none"
        raise TeamError(f"teams.roster has no team {team!r} (it lists: {listed}); the roster "
                        "is the operator's, in wingman/config.local.yaml")
    pair = roster[team] or {}
    accounts = {}
    for role in (teams.LEADER, teams.MEMBER):
        account = pair.get(role)
        if account not in ACCOUNT_TARGETS:
            raise TeamError(f"team {team}'s {role} {account!r} is no account a make target "
                            f"flies (known: {', '.join(sorted(ACCOUNT_TARGETS))})")
        accounts[role] = account
    if accounts[teams.LEADER] == accounts[teams.MEMBER]:
        raise TeamError(f"team {team} seats {accounts[teams.LEADER]} twice")
    for role, account in accounts.items():
        seat = teams.find_seat(section, account, team, warn=False)
        if seat is None or seat.role != role:
            raise TeamError(f"{account} does not take team {team}'s {role} seat: the member "
                            "has no name in teams.names")
    if not section.get("enabled", schema_default("teams.enabled")):
        raise TeamError("teams.enabled is off here, so the seats would fly solo")
    return Seats(team, accounts[teams.LEADER], accounts[teams.MEMBER])


def peer(cfg: dict, only: "str | None") -> fleet.PullHost:
    """The machine the member flies on: the fleet peer, or the one `only` names."""
    fcfg = fleet.from_config(cfg)
    if not fcfg.enabled or not fcfg.pull_hosts:
        raise TeamError("the member flies on the fleet peer, and this machine has none: "
                        "fleet.enabled and fleet.pull.hosts in wingman/config.local.yaml "
                        "(Design 023)")
    if only:
        return fcfg.host(only)
    if len(fcfg.pull_hosts) > 1:
        names = ", ".join(h.name for h in fcfg.pull_hosts)
        raise TeamError(f"fleet.pull.hosts lists {names}: name the member's with HOST=")
    return fcfg.pull_hosts[0]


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


def busy(output: str, own: "set[int]" = frozenset()) -> "list[str]":
    """What BUSY_CHECK found running, less the processes in `own`."""
    found = []
    for line in output.splitlines():
        kind, _, rest = line.partition(" ")
        if kind == "proc":
            pid, _, cmd = rest.strip().partition(" ")
            if pid.isdigit() and int(pid) not in own:
                found.append(f"process {pid}: {cmd[:80]}")
        elif kind == "unit" and rest.strip():
            found.append(f"unit {rest.split()[0]}")
    return found


def refusals(output: str) -> "list[str]":
    return [line[len("refuse "):] for line in output.splitlines() if line.startswith("refuse ")]


def _checkout(host: fleet.PullHost) -> str:
    return '"$HOME"/' + shlex.quote(host.checkout_on_peer(REPO))


def peer_check_script(host: fleet.PullHost, seats_: Seats) -> str:
    """The peer's check, as one bash script for its login shell (uv is on PATH only there)."""
    return "\n".join([
        f"cd {_checkout(host)} 2>/dev/null || {{ echo 'refuse its checkout is missing'; exit 0; }}",
        BUSY_CHECK.strip(),
        "test -x scripts/wingman-desktop-launcher.sh "
        "|| echo 'refuse its tree has no scripts/wingman-desktop-launcher.sh'",
        f"uv run --active python - {shlex.quote(seats_.team)} {shlex.quote(seats_.member)} "
        "2>/dev/null <<'PY' || echo 'refuse its overlay could not be read'",
        ROSTER_CHECK.strip(),
        "PY",
        "exit 0",
    ]) + "\n"


def unit_name(target: str) -> str:
    return f"wingman-{target}"


def start_script(host: fleet.PullHost, seats_: Seats) -> str:
    """Starts the member's target on the peer in a systemd user unit, for its team, through
    the desktop launcher (its lock refuses a second launcher), and says whether the unit is
    still running a moment later. The check just before found no unit running, so one that is
    running when this starts is this command's own, from a try whose ssh link dropped after
    the start."""
    target = seats_.member_target
    unit = unit_name(target)
    return "\n".join([
        f"cd {_checkout(host)} || exit 1",
        f"systemctl --user is-active --quiet {unit} </dev/null || "
        f"systemd-run --user --quiet --collect --unit={unit} "
        f"--setenv={shlex.quote(f'WINGMAN_TEAM={seats_.team}')} "
        f"--property=WorkingDirectory=\"$PWD\" /bin/bash -lc "
        f"{shlex.quote(f'scripts/wingman-desktop-launcher.sh {target}')} </dev/null || exit 1",
        f"sleep {START_SETTLE_S:g}",
        f"systemctl --user is-active --quiet {unit} </dev/null || exit 1",
    ]) + "\n"


def run_on_peer(host: fleet.PullHost, script: str, *, runner=subprocess.run,
                sleep=time.sleep, clock=time.monotonic):
    """`script` in the peer's login shell, over the operator's own ssh login, tried again
    for PEER_WAIT_S while ssh cannot reach the peer. Its output carries no address."""
    cmd = ["ssh", *fleet.ssh_options(), host.address, "bash", "-l", "-s"]
    deadline = clock() + PEER_WAIT_S
    tries = 0
    while True:
        proc = runner(cmd, input=script, capture_output=True, text=True, timeout=120)
        tries += 1
        if proc.returncode != SSH_UNREACHABLE:
            return proc
        if clock() >= deadline:
            raise TeamError(f"{host.name} did not answer ssh (exit {SSH_UNREACHABLE}) in "
                            f"{PEER_WAIT_S:.0f}s, {tries} tries")
        if tries == 1:
            say(f"{host.name} does not answer; trying again for {PEER_WAIT_S:.0f}s")
        sleep(PEER_RETRY_S)


def check_here(runner=subprocess.run) -> None:
    proc = runner(["bash", "-s"], input=BUSY_CHECK, capture_output=True, text=True,
                  timeout=60, cwd=str(REPO))
    found = busy(proc.stdout, ancestors())
    if found:
        raise TeamError("a session is running here, and it is never stopped for a team: "
                        + "; ".join(found))


def check_peer(host: fleet.PullHost, seats_: Seats, **kw) -> None:
    proc = run_on_peer(host, peer_check_script(host, seats_), **kw)
    if proc.returncode != 0:
        raise TeamError(f"{host.name}'s check failed (exit {proc.returncode}): "
                        f"{fleet.first_error_line(proc.stderr)}")
    found = busy(proc.stdout) + refusals(proc.stdout)
    if found:
        raise TeamError(f"{host.name} cannot fly team {seats_.team}'s member: "
                        + "; ".join(found))


def deploy(host: fleet.PullHost, runner=subprocess.run) -> None:
    """This tree to the peer, so the member's session applies it as it starts."""
    proc = runner([sys.executable, str(REPO / "scripts" / "fleet.py"), "deploy", "--host",
                   host.name], cwd=str(REPO), stdout=sys.stderr, stderr=sys.stderr, check=False)
    if proc.returncode != 0:
        raise TeamError(f"the deploy to {host.name} failed, so the member would fly older "
                        "code than the leader; DEPLOY=0 starts the team without it")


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
        host = peer(cfg, args.host)
        say(f"team {seats_.team}: leader {seats_.leader} (make {seats_.leader_target}) here, "
            f"member {seats_.member} (make {seats_.member_target}) on {host.name}")
        check_here(runner)
        check_peer(host, seats_, runner=runner, sleep=sleep, clock=clock)
        if not args.no_deploy:
            deploy(host, runner)
        proc = run_on_peer(host, start_script(host, seats_), runner=runner,
                           sleep=sleep, clock=clock)
        if proc.returncode != 0:
            raise TeamError(f"the member did not start on {host.name}: unit "
                            f"{unit_name(seats_.member_target)} is not running (see its "
                            "journal there)")
    except (TeamError, ValueError, OSError, subprocess.TimeoutExpired,
            yaml.YAMLError) as exc:      # ValueError: ConfigError and FleetConfigError
        say(f"not started: {exc}")
        return 1
    say(f"member started on {host.name} as unit {unit_name(seats_.member_target)}. z or "
        f"Ctrl-C here stops only the leader; the member stops by z in its own game.")
    print(seats_.leader_target, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(start())
