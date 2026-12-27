"""Design 023: the fleet link's file channel (Phase 1a) and its code deploy (Phase 1b).

Phase 1a, the outbox and the pull:
- A peer copies each finished session's run and stats files, and its complete log, into its
  outbox (`fleet.outbox`), which sits outside the checkout (`fill_outbox`).
- VEDA, the collector, pulls each peer's outbox with rsync over SSH (`pull_command`). The key it
  uses reads that outbox and nothing else (`authorized_keys_line`). The files land in
  `fleet/<host>/` in VEDA's checkout.

Phase 1b, the deploy:
- VEDA writes its working tree as a commit (`snapshot`) and pushes it to each peer's checkout as
  `refs/fleet/deploy` (`push_command`, `data_push_commands`).
- A peer checks that commit out at its own session start (`apply`). If `wingman.main` does not
  import afterwards, it goes back to the tree it had.

Standard library only: `scripts/fleet.py`, the Makefile and `machine_card.py` use this module.
Nothing here runs a network command unless `fleet.enabled` is on. `snapshot_tree` is the
exception that the machine card calls on every host, and it writes only to the local
repository's object store.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from wingman.config_schema import schema_default

DEPLOY_REF = "refs/fleet/deploy"        # what VEDA pushed; a peer applies it
SNAPSHOT_REF = "refs/fleet/snapshot"    # this checkout's last snapshot commit
PREVIOUS_REF = "refs/fleet/previous"    # the tree a peer had before its last apply
REJECTED_FILE = "fleet-rejected-tree"   # in the git dir: a pushed tree that failed to import

# Each run of the outbox step writes a file's name here, so a pruned file is never copied again.
# It sits beside the outbox, not inside it, so the pull key cannot read it.
LEDGER_SUFFIX = "-ledger.json"

# docs/performance/current/run_<start>[_<prefix>][_stats].json, and the rotated logs.
RUN_FILE = re.compile(r"^run_\d{8}_\d{6}(?:_[A-Za-z0-9]+)*\.json$")
ROTATED_LOG = re.compile(r"^wingman_\d{8}_\d{6}(?:_\d+)?\.log$")

# A host's fleet name becomes a folder under fleet/ and a value in every Postgres key.
HOST_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
# fleet/incoming/ holds the data a peer was pushed (INCOMING), so no host may be called that.
RESERVED_HOST_NAMES = frozenset({"incoming"})

COMMIT_IDENTITY = {
    # The snapshot commit goes only to the peers' refs/fleet/deploy, never to a branch.
    # A fixed identity keeps the operator's address out of it.
    "GIT_AUTHOR_NAME": "wingman fleet", "GIT_AUTHOR_EMAIL": "fleet@localhost",
    "GIT_COMMITTER_NAME": "wingman fleet", "GIT_COMMITTER_EMAIL": "fleet@localhost",
}

Runner = Callable[..., subprocess.CompletedProcess]


class FleetConfigError(ValueError):
    """`fleet:` holds a value the fleet steps cannot use safely."""


# -- configuration ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PullHost:
    """A peer VEDA pulls from and deploys to."""

    name: str                    # the fleet name: fleet/<name>/ and `host` in Postgres
    address: str                 # an ssh destination: [user@]host, or a Host alias in ~/.ssh/config
    checkout: "str | None"       # the peer's checkout, relative to its login's home; None: as here

    def checkout_on_peer(self, repo: Path) -> str:
        """The peer's checkout path, relative to the home of the login that runs wingman there."""
        if self.checkout:
            return self.checkout
        try:
            return str(Path(repo).resolve().relative_to(Path.home()))
        except ValueError:
            raise FleetConfigError(
                f"fleet.pull.hosts: {self.name}: this checkout is outside the home folder, so "
                "the peer's path cannot be inferred; set `checkout` for it") from None


@dataclass(frozen=True)
class FleetConfig:
    enabled: bool
    name: str
    outbox: Path
    outbox_days: float
    pull_hosts: "tuple[PullHost, ...]"
    pull_key: Path
    bwlimit_kbps: int
    interval_min: float

    @property
    def role(self) -> str:
        """`off`; `collector`, which pulls from peers (VEDA); or `peer`."""
        if not self.enabled:
            return "off"
        return "collector" if self.pull_hosts else "peer"

    @property
    def learns(self) -> bool:
        """Whether this host runs the steps that learn from its own sessions (`trial-shares`,
        `airspace-build`). Every host but a peer does: a peer flies VEDA's learned data, which
        the deploy carries (Design 023, until Phase 4)."""
        return self.role != "peer"

    def host(self, name: str) -> PullHost:
        for h in self.pull_hosts:
            if h.name == name:
                return h
        raise FleetConfigError(f"fleet.pull.hosts names no host {name!r}")


def _expand(path: str) -> Path:
    return Path(os.path.expanduser(path))


def _check_address(name: str, address: str) -> str:
    # The address goes to ssh and rsync as an argument. One that starts with "-" would be read as
    # an option, and whitespace or a colon would split it.
    if (not isinstance(address, str) or not address or address.startswith("-")
            or re.search(r"[\s:'\"`$;|&<>\\]", address)):
        raise FleetConfigError(f"fleet.pull.hosts: {name}: address {address!r} is not an ssh "
                               "destination ([user@]host or a Host alias)")
    return address


def _check_checkout(name: str, checkout) -> "str | None":
    if checkout is None:
        return None
    if (not isinstance(checkout, str) or not checkout or checkout.startswith(("/", "-", "~"))
            or ".." in Path(checkout).parts or re.search(r"[\s:'\"`$;|&<>\\]", checkout)):
        raise FleetConfigError(f"fleet.pull.hosts: {name}: checkout {checkout!r} must be a path "
                               "relative to the peer login's home")
    return checkout


def check_host_name(name: str) -> str:
    if not isinstance(name, str) or not HOST_NAME.match(name):
        raise FleetConfigError(f"fleet: host name {name!r} must be lower case letters, digits "
                               "and hyphens, at most 32")
    if name in RESERVED_HOST_NAMES:
        raise FleetConfigError(f"fleet: host name {name!r} is reserved")
    return name


def from_config(cfg: dict, hostname: "str | None" = None) -> FleetConfig:
    """The `fleet:` section of a merged config, with the schema's defaults (CR-018-16)."""
    fleet = cfg.get("fleet") or {}
    pull = fleet.get("pull") or {}

    def get(key):
        return fleet.get(key, schema_default(f"fleet.{key}"))

    def pget(key):
        return pull.get(key, schema_default(f"fleet.pull.{key}"))

    name = get("name") or (hostname or socket.gethostname()).split(".")[0].lower()
    hosts = []
    for i, entry in enumerate(pget("hosts") or []):
        if not isinstance(entry, dict):
            raise FleetConfigError(f"fleet.pull.hosts[{i}]: expected a mapping")
        unknown = set(entry) - {"name", "address", "checkout"}
        if unknown:
            raise FleetConfigError(f"fleet.pull.hosts[{i}]: unknown keys {sorted(unknown)}")
        hname = check_host_name(entry.get("name"))
        hosts.append(PullHost(name=hname,
                              address=_check_address(hname, entry.get("address")),
                              checkout=_check_checkout(hname, entry.get("checkout"))))
    names = [h.name for h in hosts]
    if len(set(names)) != len(names):
        raise FleetConfigError("fleet.pull.hosts: a name appears twice")
    return FleetConfig(
        enabled=bool(get("enabled")),
        name=check_host_name(name),
        outbox=_expand(get("outbox")),
        outbox_days=float(get("outbox_days")),
        pull_hosts=tuple(hosts),
        pull_key=_expand(pget("key")),
        bwlimit_kbps=int(pget("bwlimit_kbps")),
        interval_min=float(pget("interval_min")),
    )


# -- the outbox (a peer) -----------------------------------------------------------------------

def ledger_path(outbox: Path) -> Path:
    outbox = Path(outbox)
    return outbox.parent / f"{outbox.name}{LEDGER_SUFFIX}"


def _read_ledger(outbox: Path) -> "dict | None":
    try:
        data = json.loads(ledger_path(outbox).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("copied"), dict):
        return None
    return data


def _write_ledger(outbox: Path, ledger: dict) -> None:
    path = ledger_path(outbox)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(ledger, indent=0, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def rotated_log_name(log: Path) -> str:
    """The name `_rotate_previous_log` (wingman/main.py) gives this log at the next start:
    `<stem>_<last-write-time><suffix>`. The outbox copies a finished log under it, so VEDA sees
    the same one file per session that the peer's own logs/ holds."""
    stamp = datetime.fromtimestamp(log.stat().st_mtime).strftime("%Y%m%d_%H%M%S")
    return f"{log.stem}_{stamp}{log.suffix}"


def _copy_in(src: Path, outbox: Path, rel: str, staging: Path) -> None:
    """Copy into the outbox in one rename, so a pull never sees half a file. The staging folder
    sits beside the outbox, on its file system, out of the pull key's reach."""
    dest = outbox / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=staging, prefix=".copy-")
    os.close(fd)
    try:
        shutil.copy2(src, tmp)          # keeps the modification time
        os.replace(tmp, dest)           # the entry time (ctime) is now
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def outbox_candidates(repo: Path, *, backfill: bool, current_log: bool) -> "list[tuple[Path, str]]":
    """(source, name in the outbox) for every finished file the outbox may take.

    - Run and stats files from docs/performance/current, and with `backfill` from release too.
    - Rotated logs from logs/, which are complete by construction.
    - With `current_log`, wingman.log under the name its rotation will give it. Only the step that
      runs after wingman exits passes it: the log is then complete.
    """
    repo = Path(repo)
    out: "list[tuple[Path, str]]" = []
    dirs = [repo / "docs" / "performance" / "current"]
    if backfill:
        dirs.append(repo / "docs" / "performance" / "release")
    for d in dirs:
        if d.is_dir():
            out += [(p, f"performance/{p.name}") for p in sorted(d.iterdir())
                    if p.is_file() and RUN_FILE.match(p.name)]
    logs = repo / "logs"
    if logs.is_dir():
        out += [(p, f"logs/{p.name}") for p in sorted(logs.iterdir())
                if p.is_file() and ROTATED_LOG.match(p.name)]
    live = repo / "wingman.log"
    if current_log and live.is_file() and live.stat().st_size > 0:
        out.append((live, f"logs/{rotated_log_name(live)}"))
    return out


def fill_outbox(repo: Path, outbox: Path, *, now: "float | None" = None, backfill: bool = False,
                current_log: bool = False) -> "list[str]":
    """Copy every finished file the outbox has not had before; the names copied.

    The ledger's `since` is when the outbox was first filled. A file last written before it goes
    only by `backfill` (`make fleet-backfill`, once), so switching the fleet on does not copy a
    host's whole history behind the operator's back.
    """
    now = time.time() if now is None else now
    outbox = Path(outbox)
    ledger = _read_ledger(outbox) or {"since": now, "copied": {}}
    since = 0.0 if backfill else float(ledger.get("since", now))
    copied: dict = ledger["copied"]
    staging = outbox.parent / f"{outbox.name}-staging"
    outbox.mkdir(parents=True, exist_ok=True)
    done = []
    for src, rel in outbox_candidates(repo, backfill=backfill, current_log=current_log):
        if rel in copied:
            continue
        try:
            if src.stat().st_mtime < since:
                continue
            _copy_in(src, outbox, rel, staging)
        except OSError as exc:
            print(f"fleet outbox: could not copy {rel}: {exc}")
            continue
        copied[rel] = now
        done.append(rel)
    _write_ledger(outbox, ledger)
    return done


def prune_outbox(outbox: Path, days: float, *, now: "float | None" = None) -> "list[str]":
    """Remove files that entered the outbox more than `days` ago; their names.

    The entry time is the ctime, because the copy keeps the source's mtime: a backfilled file from
    August stays its full 14 days."""
    now = time.time() if now is None else now
    outbox = Path(outbox)
    gone = []
    if not outbox.is_dir():
        return gone
    for path in sorted(outbox.rglob("*")):
        try:
            if path.is_file() and now - path.stat().st_ctime > days * 86400:
                path.unlink()
                gone.append(path.relative_to(outbox).as_posix())
        except OSError:
            continue
    return gone


# -- the pull (VEDA) ---------------------------------------------------------------------------

# An interrupted transfer keeps its part out of sight, and a finished one renames its files into
# place together at the end, so a reader never takes a half-copied file for a whole one.
RSYNC_PARTIAL_DIR = ".rsync-partial"
RSYNC_SAFE = (f"--partial-dir={RSYNC_PARTIAL_DIR}", "--delay-updates")
RSYNC_HOLDING_DIR = ".~tmp~"          # --delay-updates' holding folder


def ssh_options(*, key: "Path | None" = None, connect_timeout_s: int = 5) -> "list[str]":
    """ssh's options for every fleet step: no prompt, a short connect timeout, and with `key` that
    key alone."""
    opts = ["-o", "BatchMode=yes", "-o", f"ConnectTimeout={connect_timeout_s}"]
    if key is not None:
        opts = ["-i", str(key), "-o", "IdentitiesOnly=yes"] + opts
    return opts


def _ssh_e(opts: "list[str]") -> str:
    import shlex
    return shlex.join(["ssh", *opts])


def pull_command(host: PullHost, dest: Path, key: Path, bwlimit_kbps: int) -> "list[str]":
    """rsync of the peer's outbox into `dest`. The key's authorized_keys line roots rrsync at the
    outbox, so the source path is the outbox itself. No --delete: the peer prunes its own outbox,
    and VEDA keeps its copies."""
    return ["rsync", "-a", *RSYNC_SAFE, "--compress", f"--bwlimit={int(bwlimit_kbps)}",
            "--timeout=60", "--out-format=%n",
            "-e", _ssh_e(ssh_options(key=key)),
            f"{host.address}:./", f"{Path(dest)}/"]


def first_error_line(stderr: "str | None") -> str:
    """A failed transfer's cause: the first line ssh, rsync or git printed. rsync's last line is
    only its generic exit report ("unexplained error (code 255)")."""
    lines = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip()]
    return lines[0][:200] if lines else "no error output"


def pulled_files(rsync_stdout: str) -> "list[str]":
    """The files an rsync run with --out-format=%n transferred (folders end with a slash)."""
    return [line for line in rsync_stdout.splitlines() if line and not line.endswith("/")]


@dataclass(frozen=True)
class PullResult:
    host: str
    ok: bool
    files: "tuple[str, ...]"
    message: str


def pull_status_path(repo: Path, host: str) -> Path:
    return Path(repo) / "fleet" / f".pull-{host}.json"


def pull(host: PullHost, repo: Path, cfg: FleetConfig, *, runner: Runner = subprocess.run,
         timeout_s: float = 600.0, now: "Callable[[], float]" = time.time) -> PullResult:
    """Pull one peer's outbox into fleet/<host>/. A peer that is off fails within ssh's connect
    timeout; the result says so and the caller goes on to the next peer."""
    dest = Path(repo) / "fleet" / host.name
    dest.mkdir(parents=True, exist_ok=True)
    cmd = pull_command(host, dest, cfg.pull_key, cfg.bwlimit_kbps)
    try:
        proc = runner(cmd, capture_output=True, text=True, timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired) as exc:
        result = PullResult(host.name, False, (), f"{type(exc).__name__}")
    else:
        files = tuple(pulled_files(proc.stdout or ""))
        if proc.returncode == 0:
            result = PullResult(host.name, True, files, f"{len(files)} new files")
        else:
            result = PullResult(host.name, False, files,
                                f"rsync exit {proc.returncode}: {first_error_line(proc.stderr)}")
    status = pull_status_path(repo, host.name)
    previous = read_pull_status(repo, host.name) or {}
    record = {"at": now(), "ok": result.ok, "files": len(result.files),
              "message": result.message,
              "last_ok": now() if result.ok else previous.get("last_ok")}
    status.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
    return result


def read_pull_status(repo: Path, host: str) -> "dict | None":
    try:
        return json.loads(pull_status_path(repo, host).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def outbox_on_peer(cfg: FleetConfig) -> str:
    """The peer's outbox as its authorized_keys command names it: relative to the login's home,
    where sshd runs the command, so the line names no home path."""
    try:
        return str(cfg.outbox.relative_to(Path.home()))
    except ValueError:
        return str(cfg.outbox)


def authorized_keys_line(public_key: str, outbox: str) -> str:
    """The line a peer's ~/.ssh/authorized_keys needs for VEDA's pull key: read-only rsync rooted
    at the outbox, with no shell, no forwarding and no pty (`restrict`)."""
    key = " ".join(public_key.split()[:2])       # type and key; the comment is dropped
    return f'restrict,command="rrsync -ro {outbox}" {key} wingman-fleet-pull'


# -- the deploy (Phase 1b) ---------------------------------------------------------------------

def _git(repo: Path, *args: str, env: "dict | None" = None, timeout: float = 60.0,
         check: bool = True, runner: Runner = subprocess.run, strip: bool = True) -> str:
    proc = runner(["git", *args], cwd=str(repo), env=env, capture_output=True, text=True,
                  timeout=timeout)
    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, ["git", *args], proc.stdout,
                                            proc.stderr)
    return (proc.stdout or "").strip() if strip else (proc.stdout or "")


def _rev(repo: Path, rev: str) -> "str | None":
    out = _git(repo, "rev-parse", "-q", "--verify", rev, check=False)
    return out or None


def snapshot_tree(repo: Path) -> str:
    """The hash of the working tree as it is on disk: every tracked file and every untracked file
    that .gitignore does not exclude. It goes through a throwaway copy of the index, so the
    checkout's own index, branch and files do not change."""
    repo = Path(repo)
    index = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-path", "index"))
    with tempfile.TemporaryDirectory(prefix="wingman-fleet-") as tmp:
        scratch = Path(tmp) / "index"
        if index.exists():
            # Its stat cache makes the add fast. copy2 keeps its time: under a newer one git trusts
            # the cache for a file edited again in the second that the index was written.
            shutil.copy2(index, scratch)
        env = {**os.environ, "GIT_INDEX_FILE": str(scratch)}
        _git(repo, "add", "-A", env=env, timeout=120.0)
        return _git(repo, "write-tree", env=env)


def snapshot(repo: Path) -> "tuple[str, str]":
    """(commit, tree): the working tree as a commit on top of HEAD, kept as refs/fleet/snapshot.

    The same tree on the same HEAD gives back the same commit, so a push of an unchanged tree
    sends nothing."""
    repo = Path(repo)
    tree = snapshot_tree(repo)
    head = _rev(repo, "HEAD")
    last = _rev(repo, SNAPSHOT_REF)
    if last:
        last_tree = _rev(repo, f"{last}^{{tree}}")
        last_parent = _rev(repo, f"{last}^1") if head else None
        if last_tree == tree and last_parent == head:
            return last, tree
    args = ["commit-tree", tree, "-m", "fleet snapshot (Design 023)"]
    if head:
        args[2:2] = ["-p", head]
    commit = _git(repo, *args, env={**os.environ, **COMMIT_IDENTITY})
    _git(repo, "update-ref", SNAPSHOT_REF, commit)
    return commit, tree


def push_command(host: PullHost, repo: Path, commit: str) -> "list[str]":
    """git push of a snapshot commit to the peer's refs/fleet/deploy, over the operator's own SSH
    login (GIT_SSH_COMMAND from `push_env`). A peer's session never sees the push: it applies the
    ref at its next session start."""
    return ["git", "push", "--force", "--quiet", f"{host.address}:{host.checkout_on_peer(repo)}",
            f"{commit}:{DEPLOY_REF}"]


def push_env() -> dict:
    return {**os.environ, "GIT_SSH_COMMAND": _ssh_e(ssh_options())}


# The data a peer flies that git does not carry: the maps (Design 020) with the airspace records
# built from them (Design 017), the trial shares (ADR 211), and the pictures that a session matches
# the special weapon's symbol and the INCOMING warning against. An entry that ends in a slash is a
# folder. `special_weapon/` itself is not one: beside `glyphs/` it holds each host's own captures.
# Every file config.yaml names must be under one of these (tests/test_fleet.py).
DEPLOY_DATA = ("test_screenshots/terrain/", "test_screenshots/trials/",
               "test_screenshots/special_weapon/glyphs/", "test_screenshots/INCOMING.png")
# Where the push leaves that data in the peer's checkout (fleet/ is ignored). The peer copies it
# into place at its own session start (`apply_data`), so a running session's data never changes.
INCOMING = "fleet/incoming"


def data_push_commands(host: PullHost, repo: Path, bwlimit_kbps: int) -> "list[list[str]]":
    """rsync of DEPLOY_DATA to the peer's incoming folder. No --delete: a file VEDA drops stays on
    the peer, which flies only the paths its config names."""
    remote = host.checkout_on_peer(repo)
    cmds = []
    for rel in DEPLOY_DATA:
        source = _rsync_source(Path(repo), rel)
        if source:
            cmds.append(["rsync", "-a", *RSYNC_SAFE, "--compress", "--mkpath",
                         f"--bwlimit={int(bwlimit_kbps)}", "--timeout=60",
                         "-e", _ssh_e(ssh_options()),
                         source, f"{host.address}:{remote}/{INCOMING}/{_rsync_folder(rel)}"])
    return cmds


def _rsync_source(root: Path, rel: str) -> "str | None":
    """What rsync copies for the DEPLOY_DATA entry `rel` under `root`, or None when it is not there.
    A folder keeps its slash, which Path drops, so rsync copies its contents and not the folder."""
    path = root / rel
    if rel.endswith("/"):
        return f"{path}/" if path.is_dir() else None
    return str(path) if path.is_file() else None


def _rsync_folder(rel: str) -> str:
    """The folder that `rel` lands in. A file's ends in a slash too, or rsync could take a folder
    that is missing for the file's new name."""
    return rel if rel.endswith("/") else f"{Path(rel).parent}/"


def data_apply_commands(repo: Path) -> "list[list[str]]":
    """At a peer's session start: copy what VEDA pushed into place, leaving out a transfer still
    under way."""
    repo = Path(repo)
    cmds = []
    for rel in DEPLOY_DATA:
        source = _rsync_source(repo / INCOMING, rel)
        if source:
            cmds.append(["rsync", "-a", "--mkpath", f"--exclude={RSYNC_PARTIAL_DIR}/",
                         f"--exclude={RSYNC_HOLDING_DIR}/", "--out-format=%n",
                         source, f"{repo / _rsync_folder(rel)}/"])
    return cmds


def apply_data(repo: Path, runner: Runner = subprocess.run) -> "tuple[int, bool]":
    """(files copied into place, whether every copy succeeded)."""
    copied, ok = 0, True
    for cmd in data_apply_commands(repo):
        try:
            proc = runner(cmd, capture_output=True, text=True, timeout=1800)
        except (OSError, subprocess.TimeoutExpired):
            ok = False
            continue
        ok &= proc.returncode == 0
        copied += len(pulled_files(proc.stdout or ""))
    return copied, ok


def _git_dir(repo: Path) -> Path:
    return Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-dir"))


def _blob(repo: Path, tree: str, path: str) -> "str | None":
    return _rev(repo, f"{tree}:{path}")


@dataclass(frozen=True)
class ApplyResult:
    outcome: str            # none, current, rejected-before, applied, rolled-back
    tree: "str | None"
    overwritten: "tuple[str, ...]" = ()
    message: str = ""


# What the apply step runs on a pushed tree before it keeps it: the import a live start does, then
# the config load a live start does, with the peer's own config.local.yaml over the pushed
# config.yaml. A tree whose config its own schema refuses would stop every session on the peer.
START_CHECK = ("import wingman.main as m; "
               "m.load_config('wingman/config.yaml', local_overlay=True)")


def import_check(repo: Path, python: str, runner: Runner = subprocess.run,
                 timeout_s: float = 300.0) -> "tuple[bool, str]":
    """(whether the pushed tree starts, the last line of its error)."""
    try:
        proc = runner([python, "-c", START_CHECK], cwd=str(repo), capture_output=True,
                      text=True, timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, type(exc).__name__
    tail = ((proc.stderr or "").strip().splitlines() or [""])[-1]
    return proc.returncode == 0, tail[:200]


def _uv_sync(repo: Path, runner: Runner) -> bool:
    try:
        proc = runner(["uv", "sync", "--all-groups"], cwd=str(repo), capture_output=True,
                      text=True, timeout=1800)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def apply(repo: Path, *, python: str, runner: Runner = subprocess.run,
          log: Callable[[str], None] = print) -> ApplyResult:
    """At a peer's session start: check out refs/fleet/deploy when its tree is not the one on disk.

    - Detached and forced. Files with local changes are named first, and kept in
      refs/fleet/previous with the rest of the tree as it was.
    - `uv sync --all-groups` only when uv.lock changed.
    - If `wingman.main` then does not import, or its config does not load with this peer's
      overlay (`START_CHECK`), the previous tree comes back, and the pushed tree is not tried
      again until VEDA pushes another.
    """
    repo = Path(repo)
    target = _rev(repo, DEPLOY_REF)
    if not target:
        return ApplyResult("none", None, message="nothing pushed yet")
    target_tree = _rev(repo, f"{target}^{{tree}}")
    rejected_file = _git_dir(repo) / REJECTED_FILE
    try:
        rejected = rejected_file.read_text(encoding="utf-8").strip()
    except OSError:
        rejected = ""
    if rejected and rejected == target_tree:
        return ApplyResult("rejected-before", target_tree,
                           message="this pushed tree failed its import check before")
    current, current_tree = snapshot(repo)
    if current_tree == target_tree:
        return ApplyResult("current", target_tree)

    # NUL-separated "XY path" entries; a rename's source follows it as an entry of its own.
    status = _git(repo, "status", "--porcelain", "-z", "--untracked-files=all", strip=False)
    changed, entries = [], iter(status.split("\0"))
    for entry in entries:
        if len(entry) > 3:
            changed.append(entry[3:])
            if entry[0] in "RC":
                next(entries, None)
    changed = tuple(changed)
    if changed:
        log(f"fleet apply: overwriting {len(changed)} locally changed files: "
            + ", ".join(changed[:20]) + (" ..." if len(changed) > 20 else ""))
    _git(repo, "update-ref", PREVIOUS_REF, current)
    lock_changed = _blob(repo, current_tree, "uv.lock") != _blob(repo, target_tree, "uv.lock")
    _git(repo, "checkout", "--quiet", "--detach", "-f", target, timeout=300.0)
    if lock_changed and not _uv_sync(repo, runner):
        log("fleet apply: uv sync failed")
    ok, why = import_check(repo, python, runner)
    if ok:
        return ApplyResult("applied", target_tree, changed)

    log(f"fleet apply: the pushed tree does not start ({why}); going back")
    _git(repo, "checkout", "--quiet", "--detach", "-f", current, timeout=300.0)
    if lock_changed:
        _uv_sync(repo, runner)
    rejected_file.write_text(target_tree + "\n", encoding="utf-8")
    return ApplyResult("rolled-back", current_tree, changed, why)
