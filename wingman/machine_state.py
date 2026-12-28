"""What this machine is doing for wingman, read from /proc (Design 024, Phase 1).

    python3 machine_state.py [once|watch]

One JSON line a reading: `state` is free, starting or flying, with the make `target` (r to
r4), the `team` and `since`, the epoch second its oldest process started. `watch` prints a
line when something changes and at least every BEAT_S seconds, and ends when nobody reads it.

scripts/session-ctl.py runs it here, and sends this file over ssh to a peer's own python3, so
a peer answers whatever tree it has. Standard library only, and no import from wingman.
"""

import json
import os
import socket
import sys
import time

FREE, STARTING, FLYING = "free", "starting", "flying"
TARGETS = ("r", "r1", "r2", "r3", "r4")
TEAM_TARGETS = ("alpha", "bravo", "charlie", "delta", "epsilon", "foxtrot")
# The targets kept to named machines, as {"r4": ("veda",)}; the window, session-ctl.py and the
# teams refuse them elsewhere. None now: R4 was, until the operator let it fly on every machine
# (2026-12-28).
ONLY_ON = {}
# WINGMAN_ACCOUNT as the Makefile sets it; `make r1` sets none, which is the main account.
TARGET_OF_ACCOUNT = {"acct1": "r", "": "r1", "main": "r1", "acct2": "r2", "acct3": "r3",
                     "acct4": "r4"}
TEST_RUN_FLAGS = ("--replay", "--capture-path")      # the ADR 044 and ADR 045 gates
POLL_S = 2.0
BEAT_S = 5.0


def not_on(target, host):
    """Why `target` never starts on `host`, or None."""
    homes = ONLY_ON.get(target)
    if not homes or host in homes:
        return None
    return f"{target.upper()} flies on {' and '.join(homes)} only"


def classify(args, env):
    """(state, target, team) of one process, or None when it is no part of a session. `env` is
    called only for a process that is one."""
    if "wingman.main" in args:
        if any(a.startswith(TEST_RUN_FLAGS) for a in args):
            return None
        e = env()
        return (FLYING, TARGET_OF_ACCOUNT.get(e.get("WINGMAN_ACCOUNT", "")),
                e.get("WINGMAN_TEAM") or None)
    if args and os.path.basename(args[0]) == "make" and "-n" not in args:
        for arg in args[1:]:
            if arg in TEAM_TARGETS:
                return (STARTING, None, arg)
            if arg in TARGETS:
                named = [a.split("=", 1)[1] for a in args if a.startswith("WINGMAN_TEAM=")]
                return (STARTING, arg, (named[0] if named else env().get("WINGMAN_TEAM")) or None)
    return None


def _read(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return b""


def _env(pid, proc):
    pairs = (p.split(b"=", 1) for p in _read(f"{proc}/{pid}/environ").split(b"\0") if b"=" in p)
    return {k.decode(errors="replace"): v.decode(errors="replace") for k, v in pairs
            if k.startswith(b"WINGMAN_")}


def _started(pid, proc):
    """The epoch second `pid` started, or None: field 22 of its stat, in ticks since boot."""
    boot = [ln.split()[1] for ln in _read(f"{proc}/stat").splitlines() if ln.startswith(b"btime")]
    fields = _read(f"{proc}/{pid}/stat").rpartition(b")")[2].split()
    if not boot or len(fields) < 20:
        return None
    return int(int(boot[0]) + int(fields[19]) / os.sysconf("SC_CLK_TCK"))


def _session_status(pids):
    """The main-loop snapshot of the session that answers on this login's socket, or None when it
    is none of `pids`."""
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    path = os.path.join(runtime, "wingman", "control.sock")
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        client.settimeout(0.2)
        client.connect(path)
        client.sendall(b'{"request":"status"}\n')
        response = bytearray()
        while len(response) <= 4096:
            chunk = client.recv(1024)
            if not chunk or b"\n" in chunk:
                response.extend(chunk.split(b"\n", 1)[0])
                break
            response.extend(chunk)
        value = json.loads(bytes(response).decode("utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    finally:
        client.close()
    snapshot = value.get("status") if isinstance(value, dict) and value.get("ok") else None
    return snapshot if isinstance(snapshot, dict) and snapshot.get("pid") in pids else None


def read(proc="/proc"):
    """This login's session as one dict."""
    found = []
    for name in os.listdir(proc):
        if not name.isdigit():
            continue
        raw = _read(f"{proc}/{name}/cmdline")
        if b"wingman.main" not in raw and b"make" not in raw:
            continue
        try:
            if os.stat(f"{proc}/{name}").st_uid != os.getuid():
                continue
        except OSError:
            continue
        args = [a.decode(errors="replace") for a in raw.split(b"\0") if a]
        hit = classify(args, lambda pid=name: _env(pid, proc))
        if hit:
            found.append((*hit, _started(name, proc), int(name)))
    if not found:
        return {"state": FREE}
    flying = [f for f in found if f[0] == FLYING]
    pick = flying or found
    reading = {"state": pick[0][0],
               "target": next((f[1] for f in pick if f[1]), None),
               "team": next((f[2] for f in (*pick, *found) if f[2]), None),
               "since": min((f[3] for f in found if f[3]), default=None)}
    if pick[0][0] == FLYING:
        # `make rN` runs wingman through `uv run`, whose own arguments name wingman.main too: the
        # one that answers is the python under it, not the first process found.
        snapshot = _session_status({f[4] for f in flying})
        if snapshot is not None:
            reading["session"] = snapshot
    return reading


def watch(emit, stopped=lambda: False, sleep=time.sleep, clock=time.monotonic, reader=read):
    """`emit` a reading when it changes and at least every BEAT_S, until `stopped`."""
    last, at = None, 0.0
    while not stopped():
        now = reader()
        if now != last or clock() - at >= BEAT_S:
            emit(now)
            last, at = now, clock()
        sleep(POLL_S)


def main(argv):
    def emit(reading):
        print(json.dumps(reading), flush=True)
    if argv[:1] == ["watch"]:
        try:
            watch(emit)
        except (BrokenPipeError, KeyboardInterrupt):
            os._exit(0)
    emit(read())


if __name__ == "__main__":
    main(sys.argv[1:])
