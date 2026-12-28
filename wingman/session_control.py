"""Local session-control socket for the Wingman launcher (Design 024, Phase 2)."""

from __future__ import annotations

import json
import logging
import os
import socket
import stat
import struct
import threading
import contextlib
from pathlib import Path

logger = logging.getLogger(__name__)

MAX_REQUEST_BYTES = 4096
SOCKET_NAME = "control.sock"
PENDING_NAME = "finish.request"
REQUESTS = frozenset(("status", "finish", "carry-on", "stop-now"))


def runtime_dir() -> Path:
    configured = os.environ.get("XDG_RUNTIME_DIR")
    return Path(configured) / "wingman" if configured else Path(f"/run/user/{os.getuid()}/wingman")


def socket_path() -> Path:
    return runtime_dir() / SOCKET_NAME


def pending_path() -> Path:
    return runtime_dir() / PENDING_NAME


def write_pending_finish() -> None:
    """Leave one finish request for a session that has not opened its socket yet."""
    directory = runtime_dir()
    _prepare_directory(directory)
    path = pending_path()
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump({"request": "finish", "uid": os.getuid()}, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            temporary.unlink()
        raise


def consume_pending_finish() -> bool:
    """Consume the one-shot finish request, rejecting files not owned by this login."""
    path = pending_path()
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise PermissionError(f"unsafe pending finish request at {path}")
        value = json.loads(path.read_text(encoding="utf-8"))
        path.unlink()
    except FileNotFoundError:
        return False
    if value != {"request": "finish", "uid": os.getuid()}:
        raise ValueError(f"malformed pending finish request at {path}")
    return True


def request(command: str, *, timeout: float = 2.0, allow_pending: bool = False) -> dict:
    """Send one fixed request to the local session; optionally queue finish before startup.

    @relation(SAF-016, scope=function)
    """
    if command not in REQUESTS:
        raise ValueError(f"unknown session-control request {command!r}")
    endpoint = socket_path()
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout)
    try:
        client.connect(str(endpoint))
    except (FileNotFoundError, ConnectionRefusedError):
        client.close()
        if allow_pending and command == "finish":
            write_pending_finish()
            return {"ok": True, "queued": True, "request": command}
        raise
    try:
        client.sendall(json.dumps({"request": command}).encode("utf-8") + b"\n")
        response = bytearray()
        while len(response) <= MAX_REQUEST_BYTES:
            chunk = client.recv(1024)
            if not chunk:
                break
            response.extend(chunk)
            if b"\n" in chunk:
                break
        if len(response) > MAX_REQUEST_BYTES:
            raise ValueError("session-control response is too large")
        line = bytes(response).split(b"\n", 1)[0]
        value = json.loads(line.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("session-control response is not an object")
        return value
    finally:
        client.close()


def start_live_session(*, live_run, cycle, ctrl, analyzer, tracker, exit_requested,
                       jet, tree_hash=None):
    """Start control for a live session; replay and capture runs have no desktop endpoint.
    `jet` returns the name of the jet on record, or None."""
    if not live_run:
        return NoSessionControl()
    from . import machine_state

    account = os.environ.get("WINGMAN_ACCOUNT") or "main"
    target = machine_state.TARGET_OF_ACCOUNT.get(account, "r1")

    def finish():
        ctrl.request_finish_round(True)
        logger.info("SESSION CONTROL: finish requested from the launcher (Design 024)")
        analyzer.stop_if_lobby_on_screen()

    def carry_on():
        ctrl.request_finish_round(False)
        logger.info("SESSION CONTROL: pending finish taken back (Design 024)")

    def stop_now():
        exit_requested.set()
        logger.warning("SESSION CONTROL: stop now requested (Design 024)")

    def snapshot():
        state = analyzer.game_state
        return {
            "account": account,
            "target": target,
            "team": os.environ.get("WINGMAN_TEAM") or None,
            "seat": account,
            "jet": jet(),
            "state": getattr(state, "name", str(state)),
            "round": cycle.finished + (1 if cycle._in_round else 0),
            "rounds_completed": cycle.finished,
            "cycle_rounds": cycle.rounds,
            "finish_pending": ctrl.finish_round_requested(),
            "operator_holds": ctrl.operator_holds(),
            "started_at": tracker.run_id,
            "tree_hash": tree_hash,
        }

    try:
        control = SessionControl(
            snapshot(), finish=finish, carry_on=carry_on, stop_now=stop_now,
            on_wait_finish=exit_requested.set, snapshot_source=snapshot)
        if control.start():
            finish()
    except (OSError, ValueError):
        logger.exception("SESSION CONTROL: could not open the launcher socket")
        return NoSessionControl()
    return control


class NoSessionControl:
    """No-op shutdown participant for replay and capture runs."""

    stop_now_requested = False

    def publish_current(self):
        pass

    def record_tick(self, tracker, seconds, interval_s):
        tracker.record_tick(seconds, interval_s)

    def set_phase(self, _phase):
        pass

    def defer_shutdown_stop(self, _defer):
        pass

    def begin_shutdown(self, relaunch):
        pass

    def prepare_relaunch_wait(self, _relaunch):
        pass

    def end_reason(self, reason):
        return reason

    def stop_after_shutdown(self):
        pass

    def stop(self):
        pass


def _prepare_directory(directory: Path) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise PermissionError(f"unsafe session-control directory {directory}")
    os.chmod(directory, 0o700)


class SessionControl:
    """Serve one session's fixed commands and latest main-loop snapshot."""

    def __init__(self, snapshot, *, finish, carry_on, stop_now, on_wait_finish=None,
                 snapshot_source=None):
        self._snapshot = dict(snapshot)
        self._snapshot_lock = threading.Lock()
        self._finish = finish
        self._carry_on = carry_on
        self._stop_now = stop_now
        self._on_wait_finish = on_wait_finish or (lambda: None)
        self._snapshot_source = snapshot_source
        self._phase = "active"
        self._defer_shutdown_stop = False
        self._stop = threading.Event()
        self._stop_now_requested = threading.Event()
        self._server: "socket.socket | None" = None
        self._thread: "threading.Thread | None" = None
        self._directory = runtime_dir()

    def start(self) -> bool:
        """Bind the private endpoint and return whether a startup finish was queued."""
        _prepare_directory(self._directory)
        endpoint = self._directory / SOCKET_NAME
        if endpoint.exists() or endpoint.is_symlink():
            self._remove_stale_socket(endpoint)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            server.bind(str(endpoint))
            os.chmod(endpoint, 0o600)
            server.listen(8)
            server.settimeout(0.25)
        except BaseException:
            server.close()
            raise
        self._server = server
        try:
            self.publish(self._snapshot)
            thread = threading.Thread(target=self._serve, name="session-control", daemon=True)
            thread.start()
            self._thread = thread
            pending = consume_pending_finish()
        except BaseException:
            self.stop()
            raise
        if pending:
            logger.info("SESSION CONTROL: consumed a finish requested before startup")
        return pending

    def publish(self, snapshot: dict) -> None:
        """Replace the in-memory snapshot; called only from the main-loop thread."""
        current = dict(snapshot)
        current["pid"] = os.getpid()
        current["phase"] = self._phase
        if not self._snapshot_lock.acquire(timeout=0.05):
            logger.warning("SESSION CONTROL: status snapshot lock timed out; skipping this update")
            return
        try:
            self._snapshot = current
        finally:
            self._snapshot_lock.release()

    def publish_current(self) -> None:
        if self._snapshot_source is not None:
            self.publish(self._snapshot_source())

    def record_tick(self, tracker, seconds, interval_s) -> None:
        tracker.record_tick(seconds, interval_s)
        self.publish_current()

    def set_phase(self, phase: str) -> None:
        if phase not in ("active", "shutdown", "waiting"):
            raise ValueError(f"unknown session-control phase {phase!r}")
        self._phase = phase
        snapshot = dict(self._snapshot)
        snapshot["phase"] = phase
        self.publish(snapshot)

    def defer_shutdown_stop(self, defer: bool) -> None:
        """Keep the socket alive for a relaunch wait, whose stop it must still hear."""
        self._defer_shutdown_stop = bool(defer)

    def begin_shutdown(self, relaunch: bool) -> None:
        self.set_phase("shutdown")
        self.defer_shutdown_stop(relaunch)

    def end_reason(self, reason):
        if self.stop_now_requested:
            from .session_end import STOP_NOW
            return STOP_NOW
        return reason

    @property
    def stop_now_requested(self) -> bool:
        return self._stop_now_requested.is_set()

    def prepare_relaunch_wait(self, relaunch: bool) -> None:
        if relaunch:
            self.set_phase("waiting")

    def stop(self) -> None:
        """Stop accepting commands and remove this session's endpoint."""
        self._stop.set()
        if self._server is not None:
            self._server.close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            if self._thread.is_alive():
                raise RuntimeError("session-control thread did not stop within 1 s")
            self._thread = None
        for path in (self._directory / SOCKET_NAME,):
            with contextlib.suppress(FileNotFoundError):
                path.unlink()

    def stop_after_shutdown(self) -> None:
        """Stop at shutdown unless the session still owns its relaunch wait."""
        if not self._defer_shutdown_stop:
            self.stop()

    @staticmethod
    def _remove_stale_socket(path: Path) -> None:
        info = path.lstat()
        if info.st_uid != os.getuid() or not stat.S_ISSOCK(info.st_mode):
            raise PermissionError(f"refusing to replace unsafe session-control path {path}")
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.settimeout(0.2)
            probe.connect(str(path))
        except (ConnectionRefusedError, FileNotFoundError):
            path.unlink()
        else:
            raise FileExistsError(f"a session-control socket is already active at {path}")
        finally:
            probe.close()

    def _serve(self) -> None:
        assert self._server is not None
        while not self._stop.is_set():
            try:
                client, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                if not self._stop.is_set():
                    logger.exception("SESSION CONTROL: socket accept failed")
                return
            with client:
                try:
                    client.settimeout(1.0)
                    response = self._handle(client)
                    client.sendall(json.dumps(response).encode("utf-8") + b"\n")
                except json.JSONDecodeError:
                    client.sendall(b'{"ok":false,"error":"malformed JSON"}\n')
                except (UnicodeError, ValueError) as exc:
                    client.sendall(json.dumps({"ok": False, "error": str(exc)}).encode("utf-8")
                                   + b"\n")
                except OSError:
                    logger.exception("SESSION CONTROL: invalid client request")

    def _handle(self, client: socket.socket) -> dict:
        """Authenticate and dispatch one local request.

        @relation(SAF-016, scope=function)
        """
        if not hasattr(socket, "SO_PEERCRED"):
            return {"ok": False, "error": "peer credential checks are unavailable"}
        credentials = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        _, uid, _ = struct.unpack("3i", credentials)
        if uid != os.getuid():
            return {"ok": False, "error": "request is not from the Wingman login"}
        payload = bytearray()
        while len(payload) <= MAX_REQUEST_BYTES:
            chunk = client.recv(1024)
            if not chunk or b"\n" in chunk:
                payload.extend(chunk.split(b"\n", 1)[0])
                break
            payload.extend(chunk)
        if len(payload) > MAX_REQUEST_BYTES:
            return {"ok": False, "error": "request is too large"}
        value = json.loads(payload.decode("utf-8"))
        if not isinstance(value, dict) or set(value) != {"request"}:
            return {"ok": False, "error": "request must contain only a request name"}
        command = value["request"]
        if not isinstance(command, str) or command not in REQUESTS:
            return {"ok": False, "error": "unknown request"}
        if command == "status":
            if not self._snapshot_lock.acquire(timeout=0.5):
                return {"ok": False, "error": "the status snapshot is busy"}
            try:
                snapshot = dict(self._snapshot)
            finally:
                self._snapshot_lock.release()
            phase = self._phase
            snapshot["phase"] = phase
            return {"ok": True, "status": snapshot}
        phase = self._phase
        if phase == "shutdown":
            return {"ok": False, "error": "the session is already shutting down"}
        if command == "carry-on" and phase == "waiting":
            return {"ok": False, "error": "the game has closed; carry on is no longer available"}
        if command == "finish":
            self._finish()
            if phase == "waiting":
                self._on_wait_finish()
            return {"ok": True, "request": command}
        if command == "carry-on":
            self._carry_on()
            return {"ok": True, "request": command}
        self._stop_now_requested.set()
        self._stop_now()
        if phase == "waiting":
            self._on_wait_finish()
        return {"ok": True, "request": command}


__all__ = [
    "NoSessionControl", "PENDING_NAME", "REQUESTS", "SessionControl", "consume_pending_finish",
    "start_live_session",
    "pending_path", "request", "runtime_dir", "socket_path", "write_pending_finish",
]
