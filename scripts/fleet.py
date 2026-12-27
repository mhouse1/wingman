"""Design 023: the fleet link between VEDA and its peers, from the command line and `make r`.

    fleet.py check                    each peer: resolves, answers, key, clock, release, tree
    fleet.py pull [--host H]          VEDA: pull each peer's outbox, then ingest new files
    fleet.py status                   VEDA: each peer's last pull, latest session and parity
    fleet.py backfill                 a peer, once: copy its history into the outbox
    fleet.py deploy [--host H]        VEDA: push the working tree and its data to the peers
    fleet.py apply                    a peer: check out what VEDA pushed
    fleet.py session-start            `make r`, before each game launch (ADR 273)
    fleet.py session-end --status N   `make r`, after each wingman exit
    fleet.py learns                   exit 1 on a fleet peer, which flies VEDA's learned data
    fleet.py authorized-key           the line a peer's authorized_keys needs for the pull key
    fleet.py install-timer            VEDA: a systemd user timer that runs `make fleet-pull`

Every command reads `fleet:` from wingman/config.yaml merged with the untracked
config.local.yaml. With `fleet.enabled` off, the `make r` steps print nothing and change
nothing, so a clone or a test behaves as before.

Its output names hosts and states, never an address, a path outside the repository or a key:
it is pasted into notes and documents. Standard library and PyYAML only.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from wingman import fleet  # noqa: E402
from wingman.config_local import merge, read_overlay  # noqa: E402
from wingman.config_schema import ConfigError, assert_valid_config, validate_config  # noqa: E402

CONFIG = REPO / "wingman" / "config.yaml"
FLEET_DIR = REPO / "fleet"
DEPLOY_LOG = FLEET_DIR / "deploy.log"
DEPLOY_LOCK = FLEET_DIR / ".deploy.lock"
CYCLE_STATUS = 75              # ADR 202: the session cycle's exit status
QUICK_PULL_S = 120.0           # the pull in `make r` once a session is over
TIMER_PULL_S = 900.0
TIMER_NAME = "wingman-fleet-pull"


# The steps that put a pushed tree in place hold the overlay to the tree on disk for its fleet
# section only. The overlay may already carry a key that only the pushed tree declares: on
# 2026-12-23 Impulse's `teams` was refused by its old schema, so session-start never applied the
# tree that declares it. The pushed tree's START_CHECK then loads the whole overlay itself.
APPLY_COMMANDS = ("session-start", "apply")


def load(config_path: Path = CONFIG, *, fleet_only: bool = False) -> fleet.FleetConfig:
    """The fleet config of this machine: the shipped config merged with its overlay, validated as
    a live run validates it (CR-018-16). With `fleet_only`, refused only for a problem in the
    fleet section, and then with every problem listed."""
    with open(config_path, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    overlay = read_overlay(config_path)
    merged = merge(cfg, overlay) if overlay else cfg
    if not fleet_only or any(problem.startswith(("fleet.", "fleet:"))
                             for problem in validate_config(merged)):
        assert_valid_config(merged, source=str(config_path))
    return fleet.from_config(merged)


def say(msg: str) -> None:
    print(f"fleet: {msg}", flush=True)


def _need(cfg: fleet.FleetConfig, role: str, what: str) -> bool:
    if cfg.role == role:
        return True
    hint = {"off": "fleet.enabled is off in wingman/config.local.yaml",
            "peer": "this host is a peer (fleet.pull.hosts is empty)",
            "collector": "this host is the collector (it pulls from fleet.pull.hosts)"}[cfg.role]
    say(f"{what} runs on the {role} only: {hint}")
    return False


def _hosts(cfg: fleet.FleetConfig, only: "str | None") -> "list[fleet.PullHost]":
    return [cfg.host(only)] if only else list(cfg.pull_hosts)


def _ingest() -> None:
    """The Design 018 ingest, which loads only on VEDA with the stack up."""
    subprocess.run([sys.executable, str(REPO / "scripts" / "round-scores.py"), "after-session"],
                   cwd=str(REPO), check=False)


# -- pull and status (VEDA) --------------------------------------------------------------------

def cmd_pull(cfg, host=None, ingest=True, timeout_s=TIMER_PULL_S) -> int:
    if not _need(cfg, "collector", "pull"):
        return 0 if cfg.role == "off" else 1
    new = 0
    for h in _hosts(cfg, host):
        result = fleet.pull(h, REPO, cfg, timeout_s=timeout_s)
        say(f"pull {h.name}: {'ok' if result.ok else 'failed'}, {result.message}")
        new += len(result.files)
    if new and ingest:
        _ingest()
    return 0


def _latest_run(folder: Path) -> "Path | None":
    runs = sorted(p for p in folder.glob("run_*.json") if not p.name.endswith("_stats.json"))
    return runs[-1] if runs else None


def _run_tree(path: "Path | None") -> "str | None":
    if path is None:
        return None
    try:
        return ((json.loads(path.read_text(encoding="utf-8")).get("host") or {}).get("tree"))
    except (OSError, ValueError, AttributeError):
        return None


def _age(seconds: "float | None") -> str:
    if seconds is None:
        return "never"
    if seconds < 3600:
        return f"{seconds / 60:.0f} min ago"
    return f"{seconds / 3600:.1f} h ago"


def cmd_status(cfg) -> int:
    if not _need(cfg, "collector", "status"):
        return 0 if cfg.role == "off" else 1
    try:
        mine = fleet.snapshot_tree(REPO)
    except Exception:
        mine = None
    now = time.time()
    for h in cfg.pull_hosts:
        st = fleet.read_pull_status(REPO, h.name) or {}
        last = st.get("at")
        line = (f"{h.name}: last pull {_age(now - last if last else None)}"
                f" ({'ok' if st.get('ok') else st.get('message', 'none')})")
        if st.get("last_ok") and not st.get("ok"):
            line += f", last good pull {_age(now - st['last_ok'])}"
        perf = FLEET_DIR / h.name / "performance"
        run = _latest_run(perf) if perf.is_dir() else None
        if run is None:
            line += "; no session pulled yet"
        else:
            stem = run.stem[len("run_"):]
            prefix = stem[16:] or "main"
            sessions = sum(1 for p in perf.glob("run_*.json") if not p.name.endswith("_stats.json"))
            tree = _run_tree(run)
            parity = ("same tree as here" if tree and tree == mine
                      else "no tree in its card" if not tree else "a different tree")
            line += f"; {sessions} sessions, latest {stem[:15]} on {prefix}, {parity}"
        line += "; heartbeat n/a until Phase 3"
        say(line)
    return 0


# -- check -------------------------------------------------------------------------------------

def _ssh(address: str, command: str, key: "Path | None" = None, timeout: float = 15.0):
    return subprocess.run(["ssh", *fleet.ssh_options(key=key), address, command],
                          capture_output=True, text=True, timeout=timeout)


def _resolves(address: str) -> bool:
    try:
        out = subprocess.run(["ssh", "-G", address], capture_output=True, text=True,
                             timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    name = next((ln.split(None, 1)[1] for ln in out.splitlines()
                 if ln.startswith("hostname ")), address.rsplit("@", 1)[-1])
    try:
        socket.getaddrinfo(name, 22)
        return True
    except OSError:
        return False


def _local_release() -> str:
    for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
        if line.startswith("VERSION_ID="):
            return line.split("=", 1)[1].strip().strip('"')
    return ""


def check_host(cfg: fleet.FleetConfig, h: fleet.PullHost) -> "list[tuple[str, bool]]":
    """Each check and whether it passed. Values stay out of the result: it is printed."""
    out: "list[tuple[str, bool]]" = []

    def run(name, fn):
        try:
            ok = bool(fn())
        except (OSError, subprocess.SubprocessError, ValueError):
            ok = False
        out.append((name, ok))
        return ok

    if not run("name resolves", lambda: _resolves(h.address)):
        return out
    if not run("operator's ssh login answers", lambda: _ssh(h.address, "true").returncode == 0):
        return out
    key = cfg.pull_key
    run("pull key lists the outbox", lambda: key.exists() and subprocess.run(
        ["rsync", "--list-only", "-e", fleet._ssh_e(fleet.ssh_options(key=key)),
         f"{h.address}:./"], capture_output=True, text=True, timeout=30).returncode == 0)
    run("pull key runs nothing else", lambda: key.exists() and _ssh(
        h.address, "cat /etc/hostname", key=key).returncode != 0)

    def clock():
        t0 = time.time()
        proc = _ssh(h.address, "date +%s.%N%n%z")
        t1 = time.time()
        stamp, zone = proc.stdout.split()
        return (abs(float(stamp) - (t0 + t1) / 2) <= 0.1 + (t1 - t0) / 2
                and zone == time.strftime("%z"))
    run("clock within 100 ms, same zone", clock)
    run("same Ubuntu release", lambda: _ssh(
        h.address, ". /etc/os-release && echo $VERSION_ID").stdout.strip() == _local_release())
    checkout = shlex.quote(h.checkout_on_peer(REPO))

    def tree():
        mine = fleet.snapshot_tree(REPO)
        proc = _ssh(h.address, f"git -C {checkout} rev-parse 'HEAD^{{tree}}' && "
                               f"git -C {checkout} status --porcelain | wc -l")
        theirs, dirty = proc.stdout.split()
        return theirs == mine and dirty == "0"
    run("same tree as here, no local changes", tree)
    return out


def cmd_check(cfg) -> int:
    if cfg.role == "off":
        say("fleet.enabled is off in wingman/config.local.yaml; nothing to check")
        return 1
    if not cfg.pull_hosts:
        say("this host is a peer: run `make fleet-check` on VEDA")
        return 1
    failed = 0
    for h in cfg.pull_hosts:
        for name, ok in check_host(cfg, h):
            say(f"{h.name}: {'pass' if ok else 'FAIL'}  {name}")
            failed += not ok
    if not cfg.pull_key.exists():
        say(f"the pull key is missing: ssh-keygen -t ed25519 -N '' -C wingman-fleet-pull "
            f"-f {shlex.quote(str(cfg.pull_key))}")
    return 1 if failed else 0


def cmd_authorized_key(cfg) -> int:
    pub = Path(str(cfg.pull_key) + ".pub")
    if not pub.exists():
        say(f"no public key beside fleet.pull.key; make one with: ssh-keygen -t ed25519 -N '' "
            f"-C wingman-fleet-pull -f {shlex.quote(str(cfg.pull_key))}")
        return 1
    print(fleet.authorized_keys_line(pub.read_text(encoding="utf-8"), fleet.outbox_on_peer(cfg)))
    return 0


# -- the outbox (a peer) -----------------------------------------------------------------------

def cmd_backfill(cfg) -> int:
    if not _need(cfg, "peer", "backfill"):
        return 1
    done = fleet.fill_outbox(REPO, cfg.outbox, backfill=True)
    say(f"backfill: {len(done)} files into the outbox; each stays {cfg.outbox_days:g} days")
    return 0


def outbox_step(cfg, *, current_log: bool) -> None:
    done = fleet.fill_outbox(REPO, cfg.outbox, current_log=current_log)
    gone = fleet.prune_outbox(cfg.outbox, cfg.outbox_days)
    if done or gone:
        say(f"outbox: {len(done)} files in, {len(gone)} pruned")


# -- deploy (Phase 1b) -------------------------------------------------------------------------

def cmd_deploy(cfg, host=None) -> int:
    if not _need(cfg, "collector", "deploy"):
        return 0 if cfg.role == "off" else 1
    FLEET_DIR.mkdir(exist_ok=True)
    with open(DEPLOY_LOCK, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            say("deploy: another deploy is running; skipped")
            return 0
        commit, tree = fleet.snapshot(REPO)
        failed = 0
        for h in _hosts(cfg, host):
            try:
                proc = subprocess.run(fleet.push_command(h, REPO, commit), cwd=str(REPO),
                                      env=fleet.push_env(), capture_output=True, text=True,
                                      timeout=600)
            except (OSError, subprocess.TimeoutExpired, fleet.FleetConfigError) as exc:
                say(f"deploy {h.name}: push failed ({type(exc).__name__}); skipped")
                failed += 1
                continue
            if proc.returncode != 0:
                say(f"deploy {h.name}: push failed (git exit {proc.returncode}: "
                    f"{fleet.first_error_line(proc.stderr)}); skipped")
                failed += 1
                continue
            data_failed = []
            for cmd in fleet.data_push_commands(h, REPO, cfg.bwlimit_kbps):
                folder = Path(cmd[-2]).name                 # the source: .../terrain/
                try:
                    run = subprocess.run(cmd, capture_output=True, text=True, timeout=7200)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    data_failed.append(f"{folder} ({type(exc).__name__})")
                    continue
                if run.returncode != 0:
                    data_failed.append(f"{folder} (rsync exit {run.returncode}: "
                                       f"{fleet.first_error_line(run.stderr)})")
            data = "copied" if not data_failed else "failed: " + "; ".join(data_failed)
            say(f"deploy {h.name}: tree {tree[:12]} pushed; data {data}; "
                "applies at its next session start")
            failed += bool(data_failed)
    return 1 if failed else 0


def spawn_deploy() -> None:
    """The deploy at VEDA's session start, detached so wingman starts at once. Its output goes to
    fleet/deploy.log."""
    FLEET_DIR.mkdir(exist_ok=True)
    with open(DEPLOY_LOG, "a") as out:
        out.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} session start\n")
        out.flush()
        subprocess.Popen(["nice", "-n", "15", sys.executable, str(Path(__file__).resolve()),
                          "deploy"], cwd=str(REPO), stdout=out, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)


def cmd_apply(cfg) -> int:
    if not _need(cfg, "peer", "apply"):
        return 0 if cfg.role == "off" else 1
    copied, ok = fleet.apply_data(REPO)
    if copied or not ok:
        say(f"apply: {copied} data files into place" + ("" if ok else "; a copy failed"))
    result = fleet.apply(REPO, python=sys.executable, log=say)
    if result.outcome in ("applied", "rolled-back", "rejected-before"):
        say(f"apply: {result.outcome}, tree {(result.tree or '')[:12]}"
            + (f" ({result.message})" if result.message else ""))
    return 0


# -- the make r steps --------------------------------------------------------------------------

def cmd_session_start(cfg) -> int:
    """Before each game launch (ADR 273). VEDA pushes its tree, detached; a peer applies the last
    push, so that the game opens with the pushed code."""
    if cfg.role == "collector":
        spawn_deploy()
    elif cfg.role == "peer":
        cmd_apply(cfg)
    return 0


def cmd_session_end(cfg, status: int) -> int:
    """After each wingman exit. A peer copies the finished session to its outbox. VEDA, when the
    loop ends, pulls before the after-session ingest that follows in the recipe."""
    if cfg.role == "peer":
        outbox_step(cfg, current_log=True)
    elif cfg.role == "collector" and status != CYCLE_STATUS:
        cmd_pull(cfg, ingest=False, timeout_s=QUICK_PULL_S)
    return 0


def cmd_learns(cfg) -> int:
    return 0 if cfg.learns else 1


# -- the timer (VEDA) --------------------------------------------------------------------------

def timer_units(repo: Path, interval_min: float, uv_dir: "str | None") -> "tuple[str, str]":
    path = f"{uv_dir}:/usr/local/bin:/usr/bin:/bin" if uv_dir else "/usr/local/bin:/usr/bin:/bin"
    service = (
        "[Unit]\nDescription=wingman fleet pull (Design 023)\n\n"
        "[Service]\nType=oneshot\n"
        f"WorkingDirectory={repo}\n"
        f"Environment=PATH={path}\n"
        "ExecStart=/usr/bin/make --no-print-directory fleet-pull\n"
        "Nice=10\n")
    timer = (
        "[Unit]\nDescription=wingman fleet pull every few minutes (Design 023)\n\n"
        "[Timer]\nOnBootSec=5min\n"
        f"OnUnitActiveSec={max(1, round(interval_min))}min\n\n"
        "[Install]\nWantedBy=timers.target\n")
    return service, timer


def cmd_install_timer(cfg) -> int:
    if not _need(cfg, "collector", "install-timer"):
        return 1
    units = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user"
    units.mkdir(parents=True, exist_ok=True)
    uv = shutil.which("uv")
    service, timer = timer_units(REPO, cfg.interval_min, str(Path(uv).parent) if uv else None)
    (units / f"{TIMER_NAME}.service").write_text(service, encoding="utf-8")
    (units / f"{TIMER_NAME}.timer").write_text(timer, encoding="utf-8")
    for cmd in (["systemctl", "--user", "daemon-reload"],
                ["systemctl", "--user", "enable", "--now", f"{TIMER_NAME}.timer"]):
        if subprocess.run(cmd, check=False).returncode != 0:
            say(f"install-timer: `{' '.join(cmd)}` failed")
            return 1
    say(f"install-timer: {TIMER_NAME}.timer pulls every {cfg.interval_min:g} min")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    p = sub.add_parser("pull")
    p.add_argument("--host")
    p.add_argument("--no-ingest", action="store_true")
    sub.add_parser("status")
    sub.add_parser("backfill")
    d = sub.add_parser("deploy")
    d.add_argument("--host")
    sub.add_parser("apply")
    sub.add_parser("session-start")
    e = sub.add_parser("session-end")
    e.add_argument("--status", type=int, required=True)
    sub.add_parser("learns")
    sub.add_parser("authorized-key")
    sub.add_parser("install-timer")
    args = parser.parse_args(argv)

    quiet = args.command in ("session-start", "session-end", "learns")
    try:
        cfg = load(fleet_only=args.command in APPLY_COMMANDS)
    except (ConfigError, fleet.FleetConfigError, OSError, yaml.YAMLError) as exc:
        # The make r steps never stop a session over the fleet; `learns` keeps today's behaviour.
        print(f"fleet: the fleet config does not load: {exc}", file=sys.stderr)
        return 0 if quiet else 2
    try:
        if args.command == "check":
            return cmd_check(cfg)
        if args.command == "pull":
            return cmd_pull(cfg, host=args.host, ingest=not args.no_ingest)
        if args.command == "status":
            return cmd_status(cfg)
        if args.command == "backfill":
            return cmd_backfill(cfg)
        if args.command == "deploy":
            return cmd_deploy(cfg, host=args.host)
        if args.command == "apply":
            return cmd_apply(cfg)
        if args.command == "session-start":
            return cmd_session_start(cfg)
        if args.command == "session-end":
            return cmd_session_end(cfg, args.status)
        if args.command == "learns":
            return cmd_learns(cfg)
        if args.command == "authorized-key":
            return cmd_authorized_key(cfg)
        if args.command == "install-timer":
            return cmd_install_timer(cfg)
    except Exception as exc:
        if not quiet:
            raise
        print(f"fleet: {args.command} failed (ignored): {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
