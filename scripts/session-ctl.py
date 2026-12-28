"""Design 024: what each machine flies, what may start, and a start, from one command.

    session-ctl.py status                       one line a machine (`make sessions`)
    session-ctl.py plan                         the machines, teams and pilots, as JSON
    session-ctl.py check [TEAM...]              every reason a team cannot start, as JSON lines
    session-ctl.py watch                        a JSON line whenever a machine changes
    session-ctl.py start TARGET [--host H] [--no-deploy]
                                                a team here, or r to r4 here or on a peer
    session-ctl.py finish [--team T | --host H] finish one session or every seat of a team
    session-ctl.py carry-on [--team T | --host H]
                                                take back a pending finish
    session-ctl.py stop-now --host H            close a session now
    session-ctl.py log [--host H]               follow INFO and higher log lines
    session-ctl.py terminal [--host H]          open a system terminal
    session-ctl.py settings [--host H]          a machine's settings and code, as JSON lines
    session-ctl.py action ACTION [--host H]     run one fixed diagnostic or setting action

The launcher window (scripts/launcher.py) runs these and decides nothing of its own. A session
starts in a systemd user unit of its own through scripts/wingman-desktop-launcher.sh, so it
outlives this command and the window. `start` prints the unit's output until wingman runs, and
exits 1 with the reason when it does not.

A peer is reached over the operator's own ssh login. Its state comes from its own python3
running wingman/machine_state.py, sent over that connection, so a peer with an older tree
answers too. The output names hosts, never an address: ssh's own words carry one, so they are
put into ours.

`watch` runs as long as the window is open, so it stays small: scripts/team.py, which loads OpenCV
through wingman/teams.py, is imported only by the commands that read the roster.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import shlex
import shutil
import select
import subprocess
import sys
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from wingman import code_version, fleet, launcher_model, machine_state  # noqa: E402
from wingman import session_control  # noqa: E402
from wingman.config_local import merge, read_overlay  # noqa: E402
from wingman.config_schema import assert_valid_config  # noqa: E402

SILENT_S = 15.0                      # a peer that prints nothing for this long does not answer
RETRY_S, RETRY_MAX_S = 5.0, 60.0
ONCE_S = 12.0                        # one reading of a peer, the connection included
LOG_LINES = 200
ACTION_TARGETS = {
    "preflight": ["preflight"],
    "fleet-check": ["fleet-check"],
    "session-report": ["session-report", "LOG=wingman.log"],
    "invite": ["invite"],
    "hud": ["hud"],
}
LOCAL_ONLY_ACTIONS = launcher_model.LOCAL_ONLY
# ValueError: TeamError, ConfigError and FleetConfigError.
ERRORS = (ValueError, OSError, subprocess.SubprocessError, yaml.YAMLError)
_print_lock = threading.Lock()


def out(text: str) -> None:
    """One line, whole and at once. A reader that has gone (the window was closed) must not end a
    start halfway."""
    with _print_lock:
        try:
            print(text, flush=True)
        except BrokenPipeError:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())


class Fleet:
    """The merged config, this machine's fleet name and its peers."""

    def __init__(self, config_path: Path = REPO / "wingman" / "config.yaml"):
        cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        self.cfg = merge(cfg, read_overlay(config_path) or {})
        assert_valid_config(self.cfg, source=str(config_path))
        fcfg = fleet.from_config(self.cfg)
        self.here = fcfg.name
        self.peers = list(fcfg.pull_hosts) if fcfg.enabled else []

    def peer(self, name: "str | None") -> "fleet.PullHost | None":
        """The peer called `name`, or None for this machine."""
        if name in (None, self.here):
            return None
        for host in self.peers:
            if host.name == name:
                return host
        raise ValueError(f"no machine {name!r} (known: "
                             + ", ".join([self.here, *(h.name for h in self.peers)]) + ")")


# -- the machines ------------------------------------------------------------------------------

def ssh_trouble(stderr: str) -> str:
    """ssh's failure without the address its own message carries."""
    text = (stderr or "").lower()
    for sign, words in (("permission denied", "it refused the ssh login"),
                        ("host key", "its ssh host key is not accepted"),
                        ("resolve", "its name is not found on the network"),
                        ("refused", "it refused the ssh connection"),
                        ("timed out", "the connection timed out"),
                        ("no route", "it is not on the network"),
                        ("python3", "it has no python3")):
        if sign in text:
            return words
    return "ssh failed"


def probe_command(host: fleet.PullHost, mode: str) -> "list[str]":
    return ["ssh", *fleet.ssh_options(), "-o", "ServerAliveInterval=5", "-o",
            "ServerAliveCountMax=2", host.address, "python3", "-", mode]


def read_peer(host: fleet.PullHost, runner=subprocess.run) -> dict:
    """One reading of a peer."""
    source = Path(machine_state.__file__).read_text()
    try:
        proc = runner(probe_command(host, "once"), input=source, capture_output=True, text=True,
                      timeout=ONCE_S)
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        why = ssh_trouble(proc.stderr)
    except subprocess.TimeoutExpired:
        why = "the connection timed out"
    except (OSError, ValueError):
        why = "its answer could not be read"
    return {"state": launcher_model.NO_ANSWER, "why": why}


def read_all(fl: Fleet, runner=subprocess.run) -> "dict[str, dict]":
    with ThreadPoolExecutor(max_workers=max(1, len(fl.peers))) as pool:
        peers = list(pool.map(lambda h: read_peer(h, runner), fl.peers))
    return {fl.here: machine_state.read(),
            **{h.name: state for h, state in zip(fl.peers, peers, strict=True)}}


class PeerWatch(threading.Thread):
    """One ssh connection to a peer that prints its state; opened again, ever more slowly, when
    it ends or falls silent."""

    def __init__(self, host: fleet.PullHost, emit, stop: threading.Event):
        super().__init__(daemon=True, name=f"watch-{host.name}")
        self.host, self.emit, self.stop_event, self.proc = host, emit, stop, None

    def run(self) -> None:
        wait_s = RETRY_S
        while not self.stop_event.is_set():
            answered, why = self._connection()
            wait_s = RETRY_S if answered else min(wait_s * 2, RETRY_MAX_S)
            if self.stop_event.is_set():
                return
            self.emit(self.host.name, {"state": launcher_model.NO_ANSWER, "why": why})
            self.stop_event.wait(timeout=wait_s)

    def _connection(self) -> "tuple[bool, str]":
        self.proc = proc = subprocess.Popen(
            probe_command(self.host, "watch"), text=True, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        answered, silent = False, False

        def give_up():
            nonlocal silent
            silent = True
            proc.kill()
        timer = threading.Timer(SILENT_S, give_up)
        timer.start()
        try:
            proc.stdin.write(Path(machine_state.__file__).read_text())
            proc.stdin.close()
            for line in proc.stdout:
                timer.cancel()
                timer = threading.Timer(SILENT_S, give_up)
                timer.start()
                self.emit(self.host.name, json.loads(line))
                answered = True
        except (OSError, ValueError):
            pass
        finally:
            timer.cancel()
            self.close()
        return answered, ("it stopped answering" if silent or answered
                          else ssh_trouble(proc.stderr.read()))

    def close(self) -> None:
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait()


def cmd_watch(fl: Fleet) -> int:
    stop, last = threading.Event(), {}

    def emit(host: str, reading: dict) -> None:
        if last.get(host) != reading:
            last[host] = reading
            out(json.dumps({"host": host, **reading}))
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    parent = os.getppid()
    watches = [PeerWatch(h, emit, stop) for h in fl.peers]
    for w in watches:
        w.start()
    with contextlib.suppress(KeyboardInterrupt):
        # The window's own crash sends no signal: this process then gets another parent.
        machine_state.watch(lambda reading: emit(fl.here, reading),
                            stopped=lambda: stop.is_set() or os.getppid() != parent,
                            sleep=lambda s: stop.wait(timeout=s))
    stop.set()
    for w in watches:
        w.close()
    return 0


def cmd_status(fl: Fleet) -> int:
    with ThreadPoolExecutor(max_workers=1) as pool:
        states, own = pool.submit(read_all, fl), {line["host"]: line for line in read_own(fl)}
    for host, state in states.result().items():
        code = launcher_model.version(host, own[host]["version"], fl.here)
        out(f"{host}: {launcher_model.describe(state)}"
            + ("" if state["state"] == launcher_model.NO_ANSWER else f" · {code.text}")
            + (" · the session flies older code" if code.older else ""))
    return 0


# -- the teams ---------------------------------------------------------------------------------

def plan(fl: Fleet) -> dict:
    """What the window lists: names, seats and machines, and no address."""
    import team
    teams = []
    roster = (fl.cfg.get("teams") or {}).get("roster") or {} if fl.peers else {}
    for name in roster:
        entry = {"name": name, "seats": [], "problem": None}
        try:
            seats = team.seats(fl.cfg, name)
            crew = team.crew(fl.cfg, seats, None)
            entry["seats"] = [{"target": team.ACCOUNT_TARGETS[seats.leader], "host": fl.here},
                              *({"target": m.target, "host": m.host.name} for m in crew)]
            if name not in team.TEAM_TARGETS:
                entry["problem"] = f"the Makefile has no target {name}"
        except (team.TeamError, ValueError) as exc:
            entry["problem"] = str(exc)
        teams.append(entry)
    return {"here": fl.here, "hosts": [fl.here, *(h.name for h in fl.peers)], "teams": teams,
            "pilots": list(machine_state.TARGETS)}


def check_team(fl: Fleet, name: str, runner=subprocess.run) -> "list[dict]":
    """Every machine's reasons not to start `name`, where `make <team>` stops at the first. One
    try a peer: the operator is looking at the window."""
    import team
    try:
        seats = team.seats(fl.cfg, name)
        crew = team.crew(fl.cfg, seats, None)
    except (team.TeamError, ValueError) as exc:
        return [{"host": fl.here, "kind": "refused", "text": str(exc)}]

    def ask_here():
        # A session here is not told: the window shows this machine's state itself.
        try:
            _, refused = team.here_reasons(seats, runner, in_unit=True)
        except (OSError, subprocess.SubprocessError):
            refused = ["this machine's check did not run"]
        return [{"host": fl.here, "kind": "refused", "text": t} for t in refused]

    def ask(member):
        host = member.host.name
        try:
            running, refused = team.peer_reasons(member, seats, runner=runner, wait_s=0.0)
        except (team.TeamError, OSError, subprocess.SubprocessError):
            return [{"host": host, "kind": "no-answer", "text": "it does not answer"}]
        return [*({"host": host, "kind": "busy", "text": t} for t in running),
                *({"host": host, "kind": "refused", "text": t} for t in refused)]
    with ThreadPoolExecutor(max_workers=len(crew) + 1) as pool:
        here = pool.submit(ask_here)
        peers = list(pool.map(ask, crew))
    return [reason for found in (here.result(), *peers) for reason in found]


def cmd_check(fl: Fleet, names: "list[str]") -> int:
    names = names or [t["name"] for t in plan(fl)["teams"] if not t["problem"]]
    refused = False
    with ThreadPoolExecutor(max_workers=max(1, len(names))) as pool:
        for name, reasons in zip(names, pool.map(lambda n: check_team(fl, n), names), strict=True):
            out(json.dumps({"team": name, "reasons": reasons}))
            refused = refused or bool(reasons)
    return 1 if refused else 0


# -- the settings and the code -----------------------------------------------------------------

# Read by the peer's own python from its own files, so a peer whose tree is older answers too.
SETTINGS_SCRIPT = """uv run --active --no-sync python - 2>/dev/null <<'PY'
import json, yaml
from wingman.config_local import merge, read_overlay
path = "wingman/config.yaml"
cfg = merge(yaml.safe_load(open(path, encoding="utf-8")), read_overlay(path))
print(json.dumps({"settings": {k: cfg.get(k) for k in ("accept_invite", "hud", "session_cycle")}}))
PY
"""
NOT_TOLD = (OSError, subprocess.SubprocessError, ValueError, LookupError, TypeError, AttributeError)


def peer_script() -> str:
    """What a peer runs to tell its settings and its code, each a JSON line of its own."""
    return (f"{SETTINGS_SCRIPT}python3 - 2>/dev/null <<'PY'\n"
            f"{Path(code_version.__file__).read_text(encoding='utf-8')}PY\n")


def settings_of(cfg: dict) -> dict:
    """The settings the window's buttons change, by the button's action: as the next session on
    that machine reads them. `rounds` is 0 while no session restarts."""
    cycle = cfg.get("session_cycle") or {}
    return {"rounds": cycle.get("rounds") if cycle.get("enabled") else 0,
            "invite": cfg.get("accept_invite"), "hud": (cfg.get("hud") or {}).get("write_live_png")}


def _own(fl: Fleet, host: str, runner=subprocess.run) -> dict:
    """What `host` tells of itself: `settings` and `version`, without what it does not tell."""
    peer, told = fl.peer(host), {}
    if peer is None:
        with contextlib.suppress(*NOT_TOLD):
            told["version"] = code_version.read(REPO)
        return {"settings": settings_of(fl.cfg), **told}
    with contextlib.suppress(*NOT_TOLD):
        for line in _remote_script(peer, peer_script(), runner=runner).stdout.splitlines():
            with contextlib.suppress(ValueError):      # a line of the login shell's own
                told.update(json.loads(line))
        told["settings"] = settings_of(told.pop("settings"))
    return told


def read_own(fl: Fleet, host: "str | None" = None, runner=subprocess.run):
    """Yields each machine's `settings`, and in `version` how its code stands to the code here
    (code_version.compare), as it answers. Either is None when the machine does not tell it."""
    hosts = [host] if host else [fl.here, *(h.name for h in fl.peers)]
    with ThreadPoolExecutor(max_workers=len(hosts) + 1) as pool:
        here = pool.submit(_own, fl, fl.here)
        asked = {here if h == fl.here else pool.submit(_own, fl, h, runner): h for h in hosts}
        for done in as_completed(asked):
            told, version = done.result(), None
            with contextlib.suppress(*NOT_TOLD):
                version = code_version.compare(REPO, here.result()["version"], told["version"])
            yield {"host": asked[done], "settings": told.get("settings"), "version": version}


def cmd_settings(fl: Fleet, host: "str | None") -> int:
    for line in read_own(fl, host):
        out(json.dumps(line))
    return 0


def control_local(command: str) -> dict:
    if machine_state.read()["state"] == machine_state.FREE:
        return {"ok": False, "error": "no Wingman session is running"}
    try:
        return session_control.request(command, allow_pending=command == "finish")
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}


def control_peer(host: fleet.PullHost, command: str, runner=subprocess.run) -> dict:
    import team
    script = (f"cd {team._checkout(host)} 2>/dev/null || exit 1\n"
              f"python3 scripts/session-control.py {command}\n")
    try:
        proc = runner(["ssh", *fleet.ssh_options(), host.address, "bash", "-l", "-s"],
                      input=script, capture_output=True, text=True, timeout=ONCE_S)
    except (OSError, subprocess.SubprocessError):
        return {"ok": False, "error": "the machine does not answer"}
    if proc.returncode:
        return {"ok": False, "error": ssh_trouble(proc.stderr)}
    try:
        value = json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {"ok": False, "error": "the machine returned no session-control answer"}
    return value if isinstance(value, dict) else {
        "ok": False, "error": "the machine returned an invalid session-control answer"}


def control_machine(fl: Fleet, host_name: str, command: str,
                    runner=subprocess.run) -> dict:
    peer = fl.peer(host_name)
    return control_local(command) if peer is None else control_peer(peer, command, runner)


def cmd_control(fl: Fleet, command: str, host_name: "str | None",
                team_name: "str | None", runner=subprocess.run) -> int:
    import team
    if team_name:
        try:
            seats = team.seats(fl.cfg, team_name)
            hosts = list(dict.fromkeys(
                [fl.here, *(member.host.name for member in team.crew(fl.cfg, seats, None))]))
        except (team.TeamError, ValueError) as exc:
            out(json.dumps({"team": team_name, "ok": False, "error": str(exc)}))
            return 1
    else:
        hosts = [host_name or fl.here]
    with ThreadPoolExecutor(max_workers=max(1, len(hosts))) as pool:
        results = list(pool.map(lambda name: control_machine(fl, name, command, runner), hosts))
    ok = True
    for host, response in zip(hosts, results, strict=True):
        out(json.dumps({"host": host, **response}))
        ok = ok and response.get("ok") is True
    return 0 if ok else 1


def _safe_output(fl: Fleet, text: str) -> str:
    for host in fl.peers:
        text = text.replace(host.address, host.name)
    return text


def _log_level(line: str) -> bool:
    return any(f"[{level}]" in line for level in ("INFO", "WARNING", "ERROR", "CRITICAL"))


def _tail_stream(stream, limit: int) -> "tuple[deque[str], int]":
    stream.seek(0, os.SEEK_END)
    end, position, data = stream.tell(), stream.tell(), b""
    while position > 0 and data.count(b"\n") <= limit:
        size = min(8192, position)
        position -= size
        stream.seek(position)
        data = stream.read(size) + data
    lines = deque(data.decode("utf-8", errors="replace").splitlines()[-limit:], maxlen=limit)
    return lines, end


def _last_lines(path: Path, limit: int) -> "deque[str]":
    """Read only the last `limit` lines from a potentially large log."""
    with path.open("rb") as stream:
        lines, _ = _tail_stream(stream, limit)
    return lines


class _Following:
    """Whether to go on following a log: not after SIGTERM, nor once nobody reads our output. A
    peer's follower gets no signal when the ssh connection that started it closes, only a closed
    pipe, and `out` passes over that, so followers stayed on the peers (2026-12-28)."""

    def __enter__(self):
        # A flag, not an Event: a second SIGTERM inside Event.set() waits for its lock for ever.
        self.ended = False
        self._previous = signal.signal(signal.SIGTERM, self._end)
        # A copy, because `out` points stdout at /dev/null once its reader has gone.
        self._output = os.dup(sys.stdout.fileno())
        self._poll = select.poll()
        self._poll.register(self._output, 0)           # 0: errors and hang-ups only
        return self

    def __exit__(self, *_exc):
        os.close(self._output)
        signal.signal(signal.SIGTERM, self._previous)

    def _end(self, *_signal):
        self.ended = True

    def wait(self, seconds: float, source: "int | None" = None) -> bool:
        """Whether `source` has something to read, or has closed, within `seconds`."""
        if source is not None:
            self._poll.register(source, select.POLLIN)
        ready = {fd for fd, _events in self._poll.poll(seconds * 1000)}
        self.ended = self.ended or self._output in ready
        return source in ready


def _new_lines(stream) -> "list[str]":
    """Every whole line written since the last call. One still being written is left for the next."""
    data = stream.read()
    whole = data.rfind(b"\n") + 1
    stream.seek(whole - len(data), os.SEEK_CUR)
    return data[:whole].decode("utf-8", errors="replace").splitlines()


def _follow_log(path: Path, fl: Fleet) -> int:
    if not path.is_file():
        out(f"log: {path.name} is not present on this machine")
        return 1
    try:
        with _Following() as following:
            while not following.ended:                 # once a file: the log rotates
                _follow_file(path, fl, following)
    except FileNotFoundError:
        out(f"log: {path.name} disappeared while being followed")
        return 1
    return 0


def _follow_file(path: Path, fl: Fleet, following: _Following) -> None:
    """The last lines of the file at `path` and those written to it, until another takes its place."""
    with path.open("rb") as stream:
        identity = os.fstat(stream.fileno()).st_ino
        lines, offset = _tail_stream(stream, LOG_LINES)
        stream.seek(offset)
        rotated = False
        while True:
            for line in lines:
                if _log_level(line):
                    out(_safe_output(fl, line))
            if rotated or following.ended:
                return
            following.wait(0.2)
            with contextlib.suppress(FileNotFoundError):
                rotated = os.stat(path).st_ino != identity
            lines = _new_lines(stream)                 # after the look, so a rotated file's last too


def _remote_script(host: fleet.PullHost, script: str, *, runner=subprocess.run,
                   timeout: float = ONCE_S) -> subprocess.CompletedProcess:
    import team
    body = f"cd {team._checkout(host)} 2>/dev/null || exit 1\n{script}"
    return runner(["ssh", *fleet.ssh_options(), host.address, "bash", "-l", "-s"],
                  input=body, capture_output=True, text=True, timeout=timeout)


def _stream_peer(fl: Fleet, host: fleet.PullHost, script: str) -> int:
    proc = None
    try:
        with _Following() as following:
            proc = subprocess.Popen(
                ["ssh", *fleet.ssh_options(), host.address, "bash", "-l", "-s"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            proc.stdin.write(script.encode())
            proc.stdin.close()
            # Read past Python's own buffer: lines waiting in it do not show as something to read,
            # and stayed there until the peer wrote again (2026-12-28).
            source, pending = proc.stdout.fileno(), b""
            while not following.ended:
                if not following.wait(0.5, source):
                    continue
                data = os.read(source, 65536)
                *lines, pending = (pending + data).split(b"\n")
                if not data and pending:
                    lines.append(pending)
                for line in lines:
                    out(_safe_output(fl, line.decode("utf-8", errors="replace")))
                if not data:
                    break
            if following.ended and proc.poll() is None:
                proc.terminate()
            return proc.wait(timeout=3.0)
    except (OSError, subprocess.SubprocessError):
        out(f"{host.name} does not answer")
        return 1
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def cmd_log(fl: Fleet, host_name: "str | None") -> int:
    peer = fl.peer(host_name)
    if peer is None:
        return _follow_log(REPO / "wingman.log", fl)
    import team
    return _stream_peer(fl, peer,
                        f"cd {team._checkout(peer)} || exit 1\n"
                        "uv run --active --no-sync python scripts/session-ctl.py log\n")


def cmd_terminal(fl: Fleet, host_name: "str | None") -> int:
    import team
    terminal = shutil.which("x-terminal-emulator")
    if terminal is None:
        out("terminal: x-terminal-emulator is not installed")
        return 1
    peer = fl.peer(host_name)
    if peer is None:
        command = f"cd {shlex.quote(str(REPO))} && exec bash -l"
        args = [terminal, "-e", "bash", "-lc", command]
    else:
        command = f"cd {team._checkout(peer)} && exec bash -l"
        # One word: ssh joins its words with spaces, and the peer's own shell splits them again.
        args = [terminal, "-e", "ssh", "-t", *fleet.ssh_options(), peer.address,
                f"bash -l -c {shlex.quote(command)}"]
    try:
        subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        out(f"terminal: could not open the terminal ({exc})")
        return 1
    out(json.dumps({"ok": True, "host": peer.name if peer else fl.here}))
    return 0


def _open_local(command: list[str], description: str) -> int:
    try:
        subprocess.Popen(command, cwd=str(REPO), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as exc:
        out(f"{description}: could not start ({exc})")
        return 1
    out(f"{description}: opened")
    return 0


def _make_action(name: str, value: "str | None") -> list[str]:
    if name == "rounds":
        if not value or not value.isascii() or not value.isdecimal() or int(value) < 1:
            raise ValueError("rounds must be a whole number of 1 or more")
        return ["rounds", value]
    if name not in ACTION_TARGETS:
        raise ValueError(f"unknown action {name!r}")
    if value:
        raise ValueError(f"{name} takes no value")
    return ACTION_TARGETS[name]


def _run_action(fl: Fleet, host_name: "str | None", name: str, value: "str | None") -> int:
    peer = fl.peer(host_name)
    is_local = peer is None
    if name in LOCAL_ONLY_ACTIONS:
        if not is_local:
            out(f"{name}: this action is for {fl.here} only")
            return 1
        if name == "screenshot":
            if not shutil.which("x-terminal-emulator"):
                out("screenshot: x-terminal-emulator is not installed")
                return 1
            return _open_local(["x-terminal-emulator", "-e", "bash", "-lc",
                                f"cd {shlex.quote(str(REPO))} && make screenshot"],
                               "screenshot")
        if name == "show":
            proc = subprocess.run(["make", "show"], cwd=str(REPO), capture_output=True,
                                  text=True, timeout=60)
            for line in (*proc.stdout.splitlines(), *proc.stderr.splitlines()):
                out(_safe_output(fl, line))
            return proc.returncode
        if name == "hud-picture":
            image = REPO / str(fl.cfg["hud"]["output_path"])
            if not image.is_file():
                out("hud-picture: live_hud.png is not present")
                return 1
            opener = shutil.which("xdg-open")
            if opener is None:
                out("hud-picture: xdg-open is not installed")
                return 1
            return _open_local([opener, str(image)], "hud-picture")
        if name == "dashboard":
            opener = shutil.which("xdg-open")
            if opener is None:
                out("dashboard: xdg-open is not installed")
                return 1
            return _open_local([opener, "http://127.0.0.1:3001"], "dashboard")
        proc = subprocess.run(["make", "team-report"], cwd=str(REPO), capture_output=True,
                              text=True, timeout=300)
        for line in (*proc.stdout.splitlines(), *proc.stderr.splitlines()):
            out(_safe_output(fl, line))
        return proc.returncode

    make_args = _make_action(name, value)
    if is_local:
        proc = subprocess.run(["make", *make_args], cwd=str(REPO),
                              capture_output=True, text=True, timeout=300)
    else:
        script = "make " + shlex.join(make_args) + "\n"
        try:
            proc = _remote_script(peer, script, timeout=300)
        except (OSError, subprocess.SubprocessError):
            out(f"{peer.name} does not answer")
            return 1
    for line in (*proc.stdout.splitlines(), *proc.stderr.splitlines()):
        out(_safe_output(fl, line))
    return proc.returncode


# -- a start -----------------------------------------------------------------------------------

FLYING_MARK = "@flying"


def follow_script(unit: str) -> str:
    """Prints `unit`'s output until wingman runs in it (exit 0) or the unit ends (exit 1).
    The match is on a whole argument: make's recipe shell carries the words from the start."""
    return f"""
journalctl --user -u {unit} -f -o cat --no-tail </dev/null 2>/dev/null &
J=$!
trap 'kill $J 2>/dev/null' EXIT
while systemctl --user is-active --quiet {unit} </dev/null; do
  if grep -qzx 'wingman[.]main' $(sed 's|$|/cmdline|;s|^|/proc/|' \\
      "/sys/fs/cgroup$(systemctl --user show {unit} -p ControlGroup --value </dev/null)/cgroup.procs" \\
      2>/dev/null) /dev/null 2>/dev/null; then
    echo "{FLYING_MARK}"
    exit 0
  fi
  sleep 1
done
sleep 1
exit 1
"""


def follow(cmd: "list[str]", script: str) -> int:
    """Runs `script` and passes its lines on; 0 once wingman runs, else its exit status."""
    proc = subprocess.Popen(cmd, text=True, errors="replace", stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=str(REPO))
    proc.stdin.write(script)
    proc.stdin.close()
    for line in proc.stdout:
        if line.strip() == FLYING_MARK:
            proc.wait()
            return 0
        if line.strip():
            out(line.rstrip())
    return proc.wait()


def refuse_start(fl: Fleet, target: str, host: str, states: "dict[str, dict]") -> None:
    """TeamError when `host` is not free, or an account of this start flies elsewhere."""
    never = machine_state.not_on(target, host)
    if never:
        raise ValueError(never)
    state = states[host]
    if state["state"] != machine_state.FREE:
        raise ValueError(launcher_model.machine_reason(host, state))
    flown = [target]
    if target in machine_state.TEAM_TARGETS:
        import team
        seats = team.seats(fl.cfg, target)
        flown = [team.ACCOUNT_TARGETS[a] for a in (seats.leader, *seats.members)]
    for t in flown:
        reason = launcher_model.elsewhere(t, host, states)
        if reason:
            raise ValueError(reason)


def start(fl: Fleet, target: str, host: "str | None", deploy: bool) -> int:
    import team
    peer = fl.peer(host)
    name = peer.name if peer else fl.here
    if target in team.TEAM_TARGETS and peer:
        raise team.TeamError("a team starts from its leader's machine, not on a peer")
    refuse_start(fl, target, name, read_all(fl))
    unit = team.unit_name(target)
    if peer is None:
        proc = subprocess.run(["bash", "-c", team.unit_command(target, unit)], cwd=str(REPO),
                              capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise team.TeamError(f"systemd did not start {unit}: "
                                 f"{fleet.first_error_line(proc.stderr)}")
        out(f"starting {target} as unit {unit}")
        rc = follow(["bash", "-s"], follow_script(unit))
    else:
        if deploy:
            out(f"pushing this tree to {name}")
            team.deploy(peer)
        account = next(a for a, t in team.ACCOUNT_TARGETS.items() if t == target)
        proc = team.run_on_peer(peer, team.start_script(team.Crew(account, peer), None,
                                                        unit), wait_s=0.0)
        if proc.returncode == 0:
            out(f"starting {target} on {name} as unit {unit}")
        # A unit that ended at once is followed too: its output says why.
        rc = follow(["ssh", *fleet.ssh_options(), peer.address, "bash", "-l", "-s"],
                    follow_script(unit))
        if rc == team.SSH_UNREACHABLE and proc.returncode == 0:
            out(f"the link to {name} dropped; the session there goes on without it")
            return 0
    if rc == 0:
        out(f"{target} is flying on {name}")
        return 0
    out(f"not started: {target} on {name} ended before wingman ran")
    return 1


def arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("status", "plan", "watch"):
        sub.add_parser(name)
    sub.add_parser("check").add_argument("teams", nargs="*")
    for name in ("finish", "carry-on", "stop-now"):
        control = sub.add_parser(name)
        group = control.add_mutually_exclusive_group()
        group.add_argument("--team")
        group.add_argument("--host")
    for name in ("log", "terminal", "settings"):
        command = sub.add_parser(name)
        command.add_argument("--host")
    action = sub.add_parser("action")
    action.add_argument("name", choices=sorted((*ACTION_TARGETS, "rounds",
                                                *LOCAL_ONLY_ACTIONS)))
    action.add_argument("--host")
    action.add_argument("--value")
    s = sub.add_parser("start")
    s.add_argument("target", choices=[*machine_state.TARGETS, *machine_state.TEAM_TARGETS])
    s.add_argument("--host")
    s.add_argument("--no-deploy", action="store_true")
    return parser


def main(argv=None) -> int:
    args = arguments().parse_args(argv)
    try:
        fl = Fleet()
        if args.cmd == "plan":
            out(json.dumps(plan(fl)))
            return 0
        if args.cmd == "start":
            return start(fl, args.target, args.host, not args.no_deploy)
        if args.cmd == "check":
            return cmd_check(fl, args.teams)
        if args.cmd in ("finish", "carry-on", "stop-now"):
            return cmd_control(fl, args.cmd, args.host, args.team)
        if args.cmd == "log":
            return cmd_log(fl, args.host)
        if args.cmd == "settings":
            return cmd_settings(fl, args.host)
        if args.cmd == "terminal":
            return cmd_terminal(fl, args.host)
        if args.cmd == "action":
            return _run_action(fl, args.host, args.name, args.value)
        return {"status": cmd_status, "watch": cmd_watch}[args.cmd](fl)
    except ERRORS as exc:
        # The one config error that quotes an address (fleet._check_address).
        out("not started: " + re.sub(r"address '.*?' is not", "its address is not", str(exc))
            if args.cmd == "start" else
            "error: " + re.sub(r"address '.*?' is not", "its address is not", str(exc)))
        return 2


if __name__ == "__main__":
    sys.exit(main())
