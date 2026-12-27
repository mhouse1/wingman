"""Whether a Wayland desktop draws (ADR 274).

A desktop can answer on its socket and no longer draw. The nested display then waits a second
for every frame, and the game runs at one frame a second. `count_frames` opens a window of 64
pixels, asks to be told of each frame, and counts what it is told: a desktop that draws answers
about 60 times a second, and one that had stopped answered twice in 8 s (Anomaly 034).

It speaks the few Wayland requests this takes itself, so it needs the standard library only.
`wingman/headless_desktop.py` is the only caller.
"""

import array
import socket
import struct
import tempfile
import time

SIDE = 64                       # the window's, in pixels
_DISPLAY = 1                    # wl_display's object id, the same in every connection
_XRGB8888 = 1


class _Refused(Exception):
    """The desktop sent a protocol error, or lacks what the window needs."""


class _Window:
    """One connection with one window on it. `frames` counts the frames it was told of."""

    def __init__(self, sock):
        self.sock, self.frames = sock, 0
        self.last_id, self.names, self.unread = _DISPLAY, {}, b""
        self.surface = self.shell = self.shell_surface = self.buffer = self.callback = None
        self.registry = self._new(_DISPLAY, 1)              # wl_display.get_registry
        self.listed = self._new(_DISPLAY, 0)                # wl_display.sync

    def _send(self, target: int, opcode: int, body: bytes = b"", fd: "int | None" = None):
        message = struct.pack("<II", target, ((8 + len(body)) << 16) | opcode) + body
        rights = [] if fd is None else [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                         array.array("i", [fd]))]
        self.sock.sendmsg([message], rights)

    def _new(self, target: int, opcode: int, *rest: int, fd: "int | None" = None) -> int:
        """Send a request whose first argument is the object it makes; that object's id."""
        self.last_id += 1
        self._send(target, opcode, struct.pack(f"<I{len(rest)}i", self.last_id, *rest), fd)
        return self.last_id

    def _bind(self, interface: str) -> int:
        if interface not in self.names:
            raise _Refused(interface)
        self.last_id += 1
        text = interface.encode() + b"\0"
        body = struct.pack("<II", self.names[interface], len(text)) + text + b"\0" * (-len(text) % 4)
        self._send(self.registry, 0, body + struct.pack("<II", 1, self.last_id))
        return self.last_id

    def _open(self):
        compositor, shm = self._bind("wl_compositor"), self._bind("wl_shm")
        self.shell = self._bind("xdg_wm_base")
        size = SIDE * SIDE * 4
        with tempfile.TemporaryFile() as pixels:        # uv's Python has no os.memfd_create
            pixels.truncate(size)
            pool = self._new(shm, 0, size, fd=pixels.fileno())
        self.buffer = self._new(pool, 0, 0, SIDE, SIDE, SIDE * 4, _XRGB8888)
        self.surface = self._new(compositor, 0)
        self.shell_surface = self._new(self.shell, 2, self.surface)     # get_xdg_surface
        self._new(self.shell_surface, 1)                                # get_toplevel
        self._send(self.surface, 6)                                     # commit

    def _draw(self):
        self._send(self.surface, 1, struct.pack("<Iii", self.buffer, 0, 0))     # attach
        self._send(self.surface, 2, struct.pack("<4i", 0, 0, SIDE, SIDE))       # damage
        self.callback = self._new(self.surface, 3)                              # frame
        self._send(self.surface, 6)                                             # commit

    def _take(self, sender: int, opcode: int, body: bytes):
        if (sender, opcode) == (_DISPLAY, 0):
            raise _Refused(body)
        if (sender, opcode) == (self.registry, 0):
            name, length = struct.unpack_from("<II", body)
            self.names[body[8:7 + length].decode()] = name
        elif sender == self.listed:
            self._open()
        elif sender == self.shell:
            self._send(self.shell, 3, body)                 # ping, answered with pong
        elif sender == self.shell_surface:
            self._send(self.shell_surface, 4, body)         # configure, acknowledged
            if self.callback is None:
                self._draw()
        elif sender == self.callback:
            self.frames += 1
            self._draw()

    def read(self):
        """Take what the desktop has sent. Raises on a timeout and when it has gone."""
        data = self.sock.recv(65536)
        if not data:
            raise _Refused("closed")
        self.unread += data
        while len(self.unread) >= 8:
            sender, word = struct.unpack_from("<II", self.unread)
            length = word >> 16
            if length < 8 or len(self.unread) < length:
                break
            body, self.unread = self.unread[8:length], self.unread[length:]
            self._take(sender, word & 0xFFFF, body)


def count_frames(path: str, wanted: int, within_s: float) -> "int | None":
    """How many frames the desktop on `path` drew of a small window, up to `wanted`, in
    `within_s` at most. 0 for one that never answers, None for one that cannot be asked."""
    deadline = time.monotonic() + within_s
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(within_s)
        window = None
        try:
            sock.connect(path)
            window = _Window(sock)
            while window.frames < wanted:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                sock.settimeout(left)
                window.read()
        except TimeoutError:
            pass
        except (OSError, _Refused, struct.error):
            return None
        return window.frames if window else 0
