"""The operator's keys through every takeover (Design 022 Phase 7, ADR 237).

While the FSM is in GAME_BATTLE_MANUAL, the recorder reads which keys and
pointer buttons are down on the nested display and writes each change to
``<dir>/<session>/input.csv``:

    time,event,key,wingman
    1797160906.574,takeover,,
    1797160906.574,kdown,enter,0
    1797160906.902,kup,enter,0
    1797160911.120,kdown,space,1
    ...
    1797161086.010,handback,,

``time`` is the Unix time, ``event`` is ``takeover``, ``kdown``, ``kup``,
``bdown``, ``bup`` or ``handback``, and ``key`` is wingman's name for the key
(``enter``, ``space``, ``k``, ``button1``). ``wingman`` is 1 when wingman
itself held the key as it went down: during a takeover it still presses
``space`` for its flare bursts. Keys already down when a takeover starts are
written at its start. Nothing is written outside a takeover, and a session with
no takeover makes no folder.

It reads the server's key table (``query_keymap``) the way ADR 157's
``StuckModifierGuard`` does, on a connection of its own, and leaves the
SAF-001 takeover listener (XRecord) alone. A tap shorter than one poll
(``poll_s``) can be missed.
"""

import csv
import logging
import threading
import time
from pathlib import Path

from .config_schema import schema_default
from .performance import account_tag

logger = logging.getLogger(__name__)

FIELDS = ("time", "event", "key", "wingman")
_BUTTONS = 3


class TakeoverRecorder:
    """Write the inputs that go down and up during each takeover (ADR 237).

    ``read_down`` returns the inputs down now: keycodes, and ``buttonN`` for
    pointer buttons. ``key_name`` names one. ``wingman_holds`` returns the names
    of the keys wingman holds. Only ``sample`` and the thread call these.
    """

    def __init__(self, out_root, manual_fn, read_down, key_name, wingman_holds=None,
                 *, session=None, clock=time.time, poll_s=0.02, idle_s=0.1):
        self._out_root = Path(out_root)
        self._manual_fn = manual_fn
        self._read_down = read_down
        self._key_name = key_name
        self._wingman_holds = wingman_holds or (lambda: ())
        self._session = session or _session_name(clock())
        self._clock = clock
        self._poll_s = float(poll_s)
        self._idle_s = float(idle_s)
        self._manual = False
        self._down = frozenset()
        self._own = set()
        self._file = None
        self._writer = None
        self._failed = False
        self.path = None
        self.rows = 0
        self.takeovers = 0
        self._stop = threading.Event()
        self._thread = None

    def sample(self) -> bool:
        """Look at the display once. Returns whether a takeover is on."""
        if not self._is_manual():
            if self._manual:
                self._end_takeover()
            return False
        now = self._clock()
        down = frozenset(self._read_down())
        if not self._manual:
            self._manual = True
            self.takeovers += 1
            self._write(now, "takeover", "", "")
            pressed, released = down, frozenset()
        else:
            pressed, released = down - self._down, self._down - down
        for code in sorted(pressed, key=str):
            self._press(now, code)
        for code in sorted(released, key=str):
            self._release(now, code)
        self._down = down
        return True

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="takeover-record")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)
        if self._manual:
            self._end_takeover()
        if self._file is not None:
            self._file.close()
            self._file = self._writer = None
        if self.takeovers:
            logger.info("TAKEOVER RECORD: %d takeover(s), %d rows in %s (ADR 237)",
                        self.takeovers, self.rows, self.path)

    def _run(self) -> None:
        interval = self._idle_s
        while not self._stop.wait(timeout=interval):
            try:
                interval = self._poll_s if self.sample() else self._idle_s
            except Exception as e:
                # The nested server going away is the usual cause; the binding
                # reconnects on the next sample.
                interval = self._idle_s
                if not self._failed:
                    self._failed = True
                    logger.warning("TAKEOVER RECORD: could not read the keys (%s: %s); "
                                   "trying again", type(e).__name__, e)

    def _is_manual(self) -> bool:
        try:
            return bool(self._manual_fn())
        except Exception:
            # main resolves the analyzer at call time; before it exists, no takeover.
            return False

    def _press(self, now, code) -> None:
        name = self._key_name(code)
        own = name in set(self._wingman_holds())
        if own:
            self._own.add(code)
        self._write(now, _kind(code, "down"), name, int(own))

    def _release(self, now, code) -> None:
        own = code in self._own
        self._own.discard(code)
        self._write(now, _kind(code, "up"), self._key_name(code), int(own))

    def _end_takeover(self) -> None:
        self._write(self._clock(), "handback", "", "")
        self._manual = False
        self._down = frozenset()
        self._own.clear()

    def _write(self, now, event, key, own) -> None:
        if self._writer is None:
            folder = self._out_root / self._session
            folder.mkdir(parents=True, exist_ok=True)
            self.path = folder / "input.csv"
            new = not self.path.exists()
            # Open for the session, closed in stop().
            self._file = open(self.path, "a", newline="", encoding="utf-8",  # noqa: SIM115
                              buffering=1)
            self._writer = csv.writer(self._file)
            if new:
                self._writer.writerow(FIELDS)
            logger.info("TAKEOVER RECORD: writing the operator's keys to %s (ADR 237)",
                        self.path)
        self._writer.writerow(("%.3f" % now, event, key, own))
        self.rows += 1


def _kind(code, edge: str) -> str:
    return ("b" if isinstance(code, str) and code.startswith("button") else "k") + edge


def _session_name(now: float) -> str:
    tag = account_tag()
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
    return f"{stamp}_{tag}" if tag else stamp


class _XInputs:
    """Keys and buttons down on one X display, on a connection of its own."""

    def __init__(self, display_name: str):
        self._display_name = display_name
        self._d = None
        self._names = {}

    def _display(self):
        if self._d is None:
            from Xlib import display as _xdisplay
            from .input_linux import _ensure_xauthority
            _ensure_xauthority()
            self._d = _xdisplay.Display(self._display_name)
        return self._d

    def down(self) -> set:
        from Xlib import X as _X
        try:
            d = self._display()
            keymap = d.query_keymap()
            mask = d.screen().root.query_pointer().mask
        except Exception:
            self.close()
            raise
        down = {kc for kc in range(8, 256) if keymap[kc >> 3] & (1 << (kc & 7))}
        for n in range(1, _BUTTONS + 1):
            if mask & getattr(_X, f"Button{n}Mask"):
                down.add(f"button{n}")
        return down

    def name(self, code) -> str:
        if isinstance(code, str):
            return code
        if code not in self._names:
            self._names[code] = _wingman_key_name(self._display().keycode_to_keysym(code, 0),
                                                  code)
        return self._names[code]

    def close(self) -> None:
        d, self._d = self._d, None
        if d is not None:
            try:
                d.close()
            except Exception as e:
                logger.debug("TAKEOVER RECORD: closing the display failed: %s", e)


def _wingman_key_name(keysym: int, keycode: int) -> str:
    """Wingman's name for a keysym (``enter``, ``space``, ``;``, ``k``)."""
    from Xlib import XK as _XK
    from .input_linux import _XKEY_ALIASES
    x_name = next((n[3:] for n in dir(_XK)
                   if n.startswith("XK_") and getattr(_XK, n) == keysym), None)
    if x_name is None:
        return f"keycode{keycode}"
    ours = {}
    for name, alias in _XKEY_ALIASES.items():
        ours.setdefault(alias, name)
    return ours.get(x_name, x_name.lower() if len(x_name) == 1 else x_name)


def start_takeover_recorder(cfg, display_name, manual_fn, wingman_holds=None):
    """Start the recorder on ``display_name`` if ``demonstration.enabled``. ADR 237."""
    section = (cfg or {}).get("demonstration") or {}
    if not bool(section.get("enabled", schema_default("demonstration.enabled"))):
        return None
    if wingman_holds is None:
        from .controller import keys_wingman_holds as wingman_holds
    inputs = _XInputs(display_name)
    recorder = TakeoverRecorder(
        section.get("dir", schema_default("demonstration.dir")), manual_fn,
        inputs.down, inputs.name, wingman_holds,
        poll_s=float(section.get("poll_s", schema_default("demonstration.poll_s"))))
    recorder.start()
    logger.info("TAKEOVER RECORD: the operator's keys on %s are written through each "
                "takeover, under %s (ADR 237)", display_name, recorder._out_root)
    return recorder
