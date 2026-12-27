"""ADR 274: whether a desktop draws, asked over its own socket. `_Desktop` answers as GNOME
Shell does to the one window the probe opens."""

import socket
import struct
import threading
import time

import pytest

from wingman.frame_probe import count_frames

_ALL = ("wl_compositor", "wl_shm", "xdg_wm_base")


class _Desktop:
    """Answers on `path`: lists `interfaces`, configures the window, then draws `frames` frames."""

    def __init__(self, path, frames=100, interfaces=_ALL, error=False, silent=False):
        self.frames, self.interfaces, self.error, self.silent = frames, interfaces, error, silent
        self.requests, self.ponged = [], False
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen(1)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _event(self, sender, opcode, body=b""):
        self.conn.sendall(struct.pack("<II", sender, ((8 + len(body)) << 16) | opcode) + body)

    def _serve(self):
        self.conn, _ = self.server.accept()
        buffer, bound, configured = b"", {}, False
        with self.conn:
            while True:
                try:
                    data = self.conn.recv(65536)
                except OSError:
                    return
                if not data:
                    return
                buffer += data
                while not self.silent and len(buffer) >= 8:
                    target, word = struct.unpack_from("<II", buffer)
                    body, buffer = buffer[8:word >> 16], buffer[word >> 16:]
                    opcode = word & 0xFFFF
                    self.requests.append((target, opcode))
                    if (target, opcode) == (1, 1):
                        registry = struct.unpack("<I", body)[0]
                        for name, interface in enumerate(self.interfaces, 1):
                            text = interface.encode() + b"\0"
                            text += b"\0" * (-len(text) % 4)
                            self._event(registry, 0, struct.pack("<II", name, len(interface) + 1)
                                        + text + struct.pack("<I", 1))
                    elif (target, opcode) == (1, 0):
                        self._event(struct.unpack("<I", body)[0], 0, struct.pack("<I", 0))
                    elif target == 2:                               # bind
                        bound[self.interfaces[struct.unpack_from("<I", body)[0] - 1]] = \
                            struct.unpack("<I", body[-4:])[0]
                    elif (target, opcode) == (bound.get("xdg_wm_base"), 2):
                        self.window, self.surface = struct.unpack("<II", body)
                    elif (target, opcode) == (bound.get("xdg_wm_base"), 3):
                        self.ponged = body == struct.pack("<I", 77)
                    elif (target, opcode) == (getattr(self, "surface", None), 6) and not configured:
                        configured = True
                        if self.error:
                            self._event(1, 0, struct.pack("<III", 1, 0, 0))
                        self._event(bound["xdg_wm_base"], 0, struct.pack("<I", 77))
                        self._event(self.window, 0, struct.pack("<I", 5))
                    elif (target, opcode) == (getattr(self, "surface", None), 3) and self.frames:
                        self.frames -= 1
                        self._event(struct.unpack("<I", body)[0], 0, struct.pack("<I", 0))


def test_a_desktop_that_draws_is_known_at_once(tmp_path):
    desktop = _Desktop(tmp_path / "s")
    began = time.monotonic()
    assert count_frames(str(tmp_path / "s"), 10, 5.0) == 10
    assert time.monotonic() - began < 2.0                   # the frames end it, not the time
    assert desktop.ponged


@pytest.mark.parametrize("how, frames", [({"frames": 2}, 2), ({"frames": 0}, 0),
                                         ({"silent": True}, 0)])
def test_one_that_stopped_drawing_is_given_its_time_and_no_more(tmp_path, how, frames):
    _Desktop(tmp_path / "s", **how)
    began = time.monotonic()
    assert count_frames(str(tmp_path / "s"), 10, 0.3) == frames
    assert time.monotonic() - began < 2.0


@pytest.mark.parametrize("how", [{"interfaces": _ALL[:2]}, {"error": True}])
def test_one_that_cannot_be_asked_gives_no_answer(tmp_path, how):
    _Desktop(tmp_path / "s", **how)
    assert count_frames(str(tmp_path / "s"), 10, 2.0) is None


def test_no_desktop_gives_no_answer(tmp_path):
    assert count_frames(str(tmp_path / "none"), 10, 1.0) is None
